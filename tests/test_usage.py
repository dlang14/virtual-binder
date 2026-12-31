"""Tests for JustTCG usage tracking (hosted/vb_hosted/usage.py, the builder's logging, the admin routes). Fake data only."""
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "hosted"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_hosted import CLIENT, DAY, ROW, Clock, FakeBuild, event, export_csv  # noqa: E402
from pricing import Condition, JustTcgClient  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from vb_hosted import keys  # noqa: E402
from vb_hosted.api import App  # noqa: E402
from vb_hosted.builder import Builder  # noqa: E402
from vb_hosted.builds import Builds  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import Conflict, MemoryDirectory, MemoryObjects, MemorySecrets, MemoryTable, RecordingInvoker  # noqa: E402
from vb_hosted.usage import QUOTA, Usage, reconcile, runs_key  # noqa: E402

H = 3600
KEY = "tcg_not_a_real_key"


def quota(daily, monthly, plan="Free Tier"):
    return {"apiPlan": plan, "apiDailyLimit": 100, "apiDailyRequestsUsed": daily, "apiDailyRequestsRemaining": 100 - daily,
            "apiRequestLimit": 1000, "apiRequestsUsed": monthly, "apiRequestsRemaining": 1000 - monthly, "apiRateLimit": 10}


USERS = [{"sub": "u1", "email": "me@example.test"}, {"sub": "u2", "email": "friend@example.test"}]


class Log(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.objects = MemoryObjects(self.clock)
        self.u = Usage(self.objects, self.clock)

    def test_per_user_today_month_triggers_and_last_run(self):
        self.u.record("u1", "nightly", 13, 255, quota(13, 79), DAY - 30 * H)   # earlier this month
        self.u.record("u1", "manual", 13, 255, quota(13, 92), DAY - H)
        self.u.record("u2", "upload", 2, 30, quota(15, 94), DAY)
        self.u.record("u1", "card-change", 0, 0, quota(15, 94), DAY)          # no requests: quota only
        r = self.u.report(USERS)
        u1, u2 = (next(x for x in r["users"] if x["sub"] == s) for s in ("u1", "u2"))
        self.assertEqual((u1["today"], u1["month"], u1["byTrigger"]), (13, 26, {"nightly": 13, "manual": 13}))
        self.assertEqual(u1["last"], {"at": DAY - H, "trigger": "manual", "requests": 13, "cards": 255})
        self.assertEqual((u2["today"], u2["month"], u2["name"]), (2, 2, "friend@example.test"))
        self.assertEqual((r["app"], r["nightly"]["month"], r["nightly"]["today"]), ({"today": 15, "month": 28}, 13, 0))
        self.assertEqual(r["quota"]["daily"], {"limit": 100, "used": 15, "remaining": 85, "resetSince": False})
        self.assertEqual((r["quota"]["plan"], r["quota"]["monthly"]["used"], r["quota"]["perMinute"]), ("Free Tier", 94, 10))

    def test_one_file_per_utc_month_and_unknown_users_still_show(self):
        self.u.record("gone", "nightly", 1, 5, {}, DAY)
        self.assertEqual(self.objects.keys("shared/justtcg/runs/"), [runs_key("2026-11")])
        self.assertEqual(self.u.report(USERS)["users"][0]["name"], "(not in the user pool)")

    def test_newest_quota_wins(self):
        self.u.record("u1", "manual", 1, 1, quota(5, 50), DAY)
        self.u.record("u1", "manual", 1, 1, quota(3, 48), DAY - 60)   # a build that finished late with an older report
        self.assertEqual(self.u.quota()["quota"]["apiRequestsUsed"], 50)

    def test_daily_counter_shows_reset_after_midnight_utc(self):
        self.u.record("u1", "manual", 13, 255, quota(13, 79), DAY - 20 * H)
        self.clock.t = DAY + 6 * H   # a later UTC day
        d = self.u.report(USERS)["quota"]["daily"]
        self.assertEqual((d["used"], d["remaining"], d["resetSince"]), (0, 100, True))

    def test_concurrent_appends_are_retried(self):
        put, lost = self.objects.put, []

        def racing(key, data, ctype, if_match=None, if_absent=False):
            if key.startswith("shared/justtcg/runs/") and not lost:
                lost.append(1)
                put(key, json.dumps({"runs": [{"sub": "u2", "trigger": "nightly", "requests": 3, "cards": 50, "at": DAY}]}).encode(), ctype)
            return put(key, data, ctype, if_match, if_absent)
        self.objects.put = racing
        self.u.record("u1", "nightly", 13, 255, {}, DAY)
        self.assertEqual(sorted(r["sub"] for r in self.u.runs("2026-11")), ["u1", "u2"])

    def test_gives_up_loudly_after_retries(self):
        def always(*a, **kw):
            raise Conflict("x")
        self.objects.put = always
        with self.assertRaises(Conflict):
            self.u.record("u1", "nightly", 1, 1, {}, DAY)


class Reconcile(unittest.TestCase):
    def run_(self, at, req, monthly, daily=None):
        return {"sub": "u1", "trigger": "manual", "requests": req, "cards": 0, "at": at, "monthly": monthly, "daily": daily}

    def test_growth_beyond_the_apps_requests_is_outside_usage(self):
        runs = [self.run_(DAY - 3 * H, 13, 66), self.run_(DAY - 2 * H, 13, 81), self.run_(DAY - H, 13, 94)]   # +2 outside
        snap = {"at": DAY, "quota": quota(30, 99)}                                                            # +5 outside
        c = reconcile(runs, snap, "2026-11-18")
        self.assertEqual((c["outsideMonth"], c["jtMonth"], c["appMonth"]), (7, 99, 39))
        self.assertEqual((c["jtToday"], c["appToday"], c["outsideToday"]), (30, 39, -9))

    def test_a_counter_reset_starts_a_new_billing_period(self):
        runs = [self.run_(DAY - 3 * H, 13, 990), self.run_(DAY - 2 * H, 13, 13), self.run_(DAY - H, 13, 26)]
        c = reconcile(runs, None, "2026-11-18")
        self.assertEqual((c["outsideMonth"], c["jtMonth"], c["appMonth"], c["since"]), (0, 26, 26, DAY - 2 * H))

    def test_nothing_reported_yet(self):
        self.assertEqual(reconcile([], None, "2026-11-18")["jtMonth"], None)


class Capture(unittest.TestCase):
    def test_client_counts_cards_and_keeps_the_quota(self):
        def req(url, headers=None, body=None, **kw):
            return HttpResult(200, {"data": [], "_metadata": quota(4, 40)}, {})
        c = JustTcgClient(KEY, request=req, pace=0, sleep=lambda s: None)
        c.fetch([(str(i), Condition.NM) for i in range(25)])
        self.assertEqual((c.requests_made, c.cards_sent, c.quota["apiRequestsUsed"]), (2, 25, 40))

    def test_build_writes_the_usage_file_without_the_key(self):
        import build
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "u.json")
            build.write_usage(path, SimpleNamespace(requests_made=3, cards_sent=41, quota=quota(3, 70), _key=KEY))
            with open(path) as f:
                text = f.read()
            self.assertNotIn(KEY, text)
            self.assertEqual(json.loads(text)["cards"], 41)
            build.write_usage(path, None)
            with open(path) as f:
                self.assertEqual(json.load(f)["requests"], 0)


class UsageBuild(FakeBuild):
    """FakeBuild that also writes the --usage-file the real build writes."""

    def __init__(self, root, requests=13):
        super().__init__(root)
        self.requests = requests

    def __call__(self, args, **kw):
        out = super().__call__(args, **kw)
        with open(args[args.index("--usage-file") + 1], "w") as f:
            json.dump({"requests": self.requests, "cards": 255, "quota": quota(13, 79), "at": DAY}, f)
        return out


class BuilderLogging(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "vb")
        self.table, self.objects, self.inv = MemoryTable(), MemoryObjects(), RecordingInvoker()
        self.builder = Builder(Settings(justtcg_secret_arn="arn:jt"), self.table, self.objects, MemorySecrets({"arn:jt": KEY}),
                               root=self.root, run=UsageBuild(self.root), clock=lambda: DAY)
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")

    def build(self, mode, trigger=""):
        Builds(self.table, self.inv, lambda: DAY).request("u1", mode, trigger)
        return self.builder.handle("u1", mode)

    def test_full_builds_are_logged_with_their_trigger(self):
        self.build("full", "nightly")
        self.build("full", "manual")
        runs = Usage(self.objects).runs("2026-11")
        self.assertEqual([(r["sub"], r["trigger"], r["requests"], r["cards"]) for r in runs], [("u1", "nightly", 13, 255), ("u1", "manual", 13, 255)])
        self.assertEqual(json.loads(self.objects.get(QUOTA).data)["quota"]["apiRequestsUsed"], 79)

    def test_change_builds_are_card_changes(self):
        self.build("change")
        self.assertEqual(Usage(self.objects).runs("2026-11")[0]["trigger"], "card-change")

    def caps(self):
        """(requests, searches) the last build was allowed."""
        args = self.builder.run.calls[-1].args
        return tuple(int(args[args.index(f) + 1]) for f in ("--max-justtcg-requests", "--max-justtcg-searches"))

    def spend(self, requests, trigger="card-change", sub="u1"):
        Usage(self.objects, lambda: DAY).record(sub, trigger, requests, requests, {}, DAY)

    def test_a_build_spends_at_most_what_the_user_has_left_today(self):
        self.builder.run.requests = 0
        for spent, change, full in ((0, (3, 2), (30, 10)), (40, (3, 2), (25, 10)), (23, (2, 1), (2, 1)), (1, (1, 0), (1, 0)), (1, (0, 0), (0, 0)), (9, (0, 0), (0, 0))):
            self.spend(spent)   # 0, 40, 63, 64, 65, 74 so far
            self.build("change")
            self.assertEqual(self.caps(), change, spent)
            self.build("full", "upload")
            self.assertEqual(self.caps(), full, spent)

    def test_the_nightly_refresh_admins_and_other_users_dont_share_the_limit(self):
        self.builder.run.requests = 0
        self.spend(500, trigger="nightly")
        self.spend(500, sub="u2")
        self.build("change")
        self.assertEqual(self.caps(), (3, 2))   # neither counts against u1
        self.spend(65)
        self.build("full", "nightly")
        self.assertEqual(self.caps(), (30, 10))
        self.build("change")
        self.assertEqual(self.caps(), (0, 0))
        self.table.build_set_unlimited("u1", True)
        self.build("change")
        self.assertEqual(self.caps(), (3, 2))

    def test_the_key_is_never_written_to_the_bucket(self):
        self.build("full", "manual")
        for k in self.objects.keys(""):
            self.assertNotIn(KEY.encode(), self.objects.get(k).data, k)

    def test_a_logging_failure_doesnt_fail_the_build(self):
        put = self.objects.put
        self.objects.put = lambda key, *a, **kw: (_ for _ in ()).throw(RuntimeError()) if key.startswith("shared/justtcg/") else put(key, *a, **kw)
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()):
            [r] = self.build("full", "manual")
        self.assertTrue(r["ok"])


class AdminRoutes(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.table, self.objects, self.inv = MemoryTable(), MemoryObjects(self.clock), RecordingInvoker()
        self.calls = []

        def req(url, headers=None, **kw):
            self.calls.append((url, headers))
            return HttpResult(200, {"data": [], "_metadata": quota(7, 80)}, {})
        directory = MemoryDirectory([{"username": "sub-admin", "sub": "sub-admin", "email": "a@example.test", "status": "CONFIRMED", "enabled": True, "groups": ["ADMIN"]}])
        self.app = App(Settings(client_id=CLIENT, justtcg_secret_arn="arn:jt"), self.table, self.objects, directory, self.inv, self.clock,
                       catalog_cache=tempfile.mkdtemp(), secrets=MemorySecrets({"arn:jt": KEY}), request=req)

    def call(self, *a, **kw):
        r = self.app.handle(event(*a, **kw))
        return r["statusCode"], r["body"]

    def test_admins_only(self):
        self.assertEqual(self.call("GET", "/api/admin/justtcg")[0], 403)
        self.assertEqual(self.call("POST", "/api/admin/justtcg/check", {})[0], 403)
        self.assertEqual(self.calls, [])

    def test_viewing_costs_no_request(self):
        status, body = self.call("GET", "/api/admin/justtcg", sub="sub-admin", groups="[ADMIN]")
        self.assertEqual((status, json.loads(body)["quota"], self.calls), (200, None, []))

    def test_check_now_is_one_light_call_once_a_minute_and_hides_the_key(self):
        status, body = self.call("POST", "/api/admin/justtcg/check", {}, sub="sub-admin", groups="[ADMIN]")
        out = json.loads(body)
        self.assertEqual((status, out["checked"], out["quota"]["monthly"]["used"]), (200, True, 80))
        self.assertEqual(self.calls, [("https://api.justtcg.com/v1/games", {"x-api-key": KEY})])
        self.assertNotIn(KEY, body)
        self.assertEqual(out["users"][0]["byTrigger"], {"check": 1})
        self.clock.t += 30
        out = json.loads(self.call("POST", "/api/admin/justtcg/check", {}, sub="sub-admin", groups="[ADMIN]")[1])
        self.assertEqual((out["checked"], len(self.calls)), (False, 1))


if __name__ == "__main__":
    unittest.main()
