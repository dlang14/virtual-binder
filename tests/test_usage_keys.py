"""Tests for per-key (primary and backup) JustTCG quota tracking: the client, the usage log, the builder and the admin routes. Fake data only."""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "hosted"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_hosted import CLIENT, DAY, ROW, Clock, FakeBuild, event, export_csv  # noqa: E402
from test_usage import KEY, USERS, H, quota  # noqa: E402
from pricing import Condition, JustTcgClient  # noqa: E402
from pricing.justtcg import DAILY, MONTHLY  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from vb_hosted import keys  # noqa: E402
from vb_hosted.api import App  # noqa: E402
from vb_hosted.builder import Builder  # noqa: E402
from vb_hosted.builds import Builds  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import MemoryDirectory, MemoryObjects, MemorySecrets, MemoryTable, RecordingInvoker  # noqa: E402
from vb_hosted.usage import QUOTA, Usage, slot_runs  # noqa: E402

PRIMARY, BACKUP = "PRIMARY-KEY-111", "BACKUP-KEY-222"


class Api:
    """Answers by x-api-key: script[key] is a list of (status, body) in order; the last one repeats."""

    def __init__(self, script):
        self.script, self.calls = {k: list(v) for k, v in script.items()}, []

    def __call__(self, url, headers=None, body=None, **kw):
        key = headers["x-api-key"]
        self.calls.append(key)
        steps = self.script[key]
        status, data = steps.pop(0) if len(steps) > 1 else steps[0]
        return HttpResult(status, data, {})


def ok(daily, monthly):
    return 200, {"data": [{"tcgplayerId": "1", "name": "X", "variants": []}], "_metadata": quota(daily, monthly)}


def client(api, backup=BACKUP):
    return JustTcgClient(PRIMARY, request=api, pace=0, sleep=lambda s: None, backup_api_key=backup, warn=lambda m: None)


class ClientQuotas(unittest.TestCase):
    def test_a_normal_run_reports_only_the_primary(self):
        c = client(Api({PRIMARY: [ok(1, 10)]}))
        c.fetch([("1", Condition.NM)])
        usage = c.key_usage()
        self.assertEqual(list(usage), ["primary"])
        self.assertEqual((usage["primary"]["requests"], usage["primary"]["cards"], usage["primary"]["quota"]["apiRequestsUsed"]), (1, 1, 10))
        self.assertEqual(c.quota["apiRequestsUsed"], 10)

    def test_a_failover_keeps_the_primarys_spent_quota_and_the_backups_fresh_one(self):
        for code, field in ((DAILY, "apiDailyRequestsUsed"), (MONTHLY, "apiRequestsUsed")):
            api = Api({PRIMARY: [ok(95, 900), (429, {"code": code})], BACKUP: [ok(3, 20)]})
            c = client(api)
            c.fetch([("1", Condition.NM)])
            c.fetch([("2", Condition.NM)])   # the primary says no; the backup answers
            c.fetch([("3", Condition.NM)])
            usage = c.key_usage()
            self.assertEqual((usage["primary"]["requests"], usage["backup"]["requests"]), (2, 2))
            self.assertEqual((usage["primary"]["cards"], usage["backup"]["cards"]), (1, 2))
            self.assertEqual(usage["primary"]["quota"][field], 100 if code == DAILY else 1000)
            self.assertEqual(usage["primary"]["quota"]["apiDailyRequestsRemaining" if code == DAILY else "apiRequestsRemaining"], 0)
            self.assertEqual((usage["backup"]["quota"]["apiDailyRequestsUsed"], usage["backup"]["quota"]["apiRequestsUsed"]), (3, 20))
            self.assertEqual(c.quota, usage["backup"]["quota"])   # the key in use
            self.assertEqual(c.requests_made, 4)

    def test_a_rejected_primary_keeps_its_last_quota_untouched(self):
        c = client(Api({PRIMARY: [ok(5, 50), (401, {})], BACKUP: [ok(1, 2)]}))
        c.fetch([("1", Condition.NM)])
        c.fetch([("2", Condition.NM)])
        self.assertEqual(c.key_usage()["primary"]["quota"]["apiDailyRequestsUsed"], 5)
        self.assertEqual(c.key_usage()["backup"]["quota"]["apiDailyRequestsUsed"], 1)

    def test_the_usage_file_has_both_keys_and_no_key_value(self):
        import build
        c = client(Api({PRIMARY: [ok(95, 900), (429, {"code": DAILY})], BACKUP: [ok(3, 20)]}))
        c.fetch([("1", Condition.NM)])
        c.fetch([("2", Condition.NM)])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "u.json")
            build.write_usage(path, c)
            with open(path) as f:
                text = f.read()
        for k in (PRIMARY, BACKUP):
            self.assertNotIn(k, text)
        out = json.loads(text)
        self.assertEqual((out["requests"], out["cards"], out["quota"]["apiDailyRequestsRemaining"]), (3, 2, 0))
        self.assertEqual((out["backup"]["requests"], out["backup"]["cards"], out["backup"]["quota"]["apiRequestsUsed"]), (1, 1, 20))


class Stored(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.objects = MemoryObjects(self.clock)
        self.u = Usage(self.objects, self.clock)

    def raw(self):
        return json.loads(self.objects.get(QUOTA).data)

    def test_a_legacy_single_key_file_is_the_primary(self):
        self.objects.put(QUOTA, json.dumps({"quota": quota(40, 300), "at": DAY - H}).encode(), "application/json")
        self.assertEqual(self.u.quota()["quota"]["apiRequestsUsed"], 300)
        self.assertIsNone(self.u.quota("backup"))
        r = self.u.report(USERS)
        self.assertEqual((r["quota"]["monthly"]["used"], r["backup"]["quota"], r["backup"]["configured"]), (300, None, False))
        self.assertEqual(r["backup"]["reconcile"]["jtMonth"], None)

    def test_each_key_is_stored_without_overwriting_the_other(self):
        self.u.record("u1", "nightly", 12, 200, quota(95, 900), DAY - H, backup={"requests": 3, "cards": 40, "quota": quota(3, 20, "Pro")})
        self.assertEqual((self.raw()["quota"]["apiRequestsUsed"], self.raw()["backup"]["quota"]["apiRequestsUsed"]), (900, 20))
        self.u.record("u1", "manual", 1, 10, quota(96, 901), DAY)   # primary only: the backup stays
        self.assertEqual((self.raw()["quota"]["apiRequestsUsed"], self.raw()["backup"]["quota"]["apiPlan"], self.raw()["at"]), (901, "Pro", DAY))
        self.u.record("u1", "check", 1, 0, None, DAY, backup={"requests": 1, "quota": quota(4, 21, "Pro")})   # backup only: the primary stays
        self.assertEqual((self.raw()["quota"]["apiRequestsUsed"], self.raw()["backup"]["quota"]["apiRequestsUsed"]), (901, 21))
        r = self.u.report(USERS)
        self.assertEqual((r["quota"]["plan"], r["backup"]["quota"]["plan"], r["backup"]["configured"]), ("Free Tier", "Pro", True))

    def test_an_older_report_never_replaces_a_newer_one_for_the_same_key(self):
        self.u.record("u1", "manual", 0, 0, quota(9, 90), DAY, backup={"quota": quota(5, 50)})
        self.u.record("u1", "manual", 0, 0, quota(1, 10), DAY - H, backup={"quota": quota(1, 10)})
        self.assertEqual((self.raw()["quota"]["apiRequestsUsed"], self.raw()["backup"]["quota"]["apiRequestsUsed"]), (90, 50))

    def test_runs_count_both_keys_and_reconcile_per_key(self):
        self.u.record("u1", "nightly", 10, 200, quota(10, 110), DAY - 2 * H)
        self.u.record("u1", "nightly", 12, 220, quota(95, 119), DAY - H, backup={"requests": 3, "cards": 40, "quota": quota(3, 3)})
        runs = self.u.runs("2026-11")
        self.assertEqual((runs[1]["requests"], runs[1]["backup"]["requests"], runs[1]["backup"]["monthly"]), (12, 3, 3))
        r = self.u.report(USERS, backup_configured=True)
        self.assertEqual(r["app"]["month"], 22)   # both keys' requests count as the app's
        self.assertEqual(r["reconcile"]["outsideMonth"], 0)   # 110 -> 119 is the primary's own 9 of the run's 12
        self.assertEqual((r["backup"]["reconcile"]["jtMonth"], r["backup"]["reconcile"]["appMonth"]), (3, 3))
        self.assertEqual([x["requests"] for x in slot_runs(runs, "primary")], [10, 9])
        self.assertEqual([x["requests"] for x in slot_runs(runs, "backup")], [3])

    def test_runs_from_before_the_backup_key_are_the_primarys(self):
        run = {"sub": "u1", "trigger": "nightly", "requests": 4, "cards": 9, "at": DAY, "daily": 4, "monthly": 44}
        self.assertEqual(slot_runs([run], "primary"), [run])
        self.assertEqual(slot_runs([run], "backup"), [])


class BackupUsageBuild(FakeBuild):
    def __init__(self, root):
        super().__init__(root)

    def __call__(self, args, **kw):
        out = super().__call__(args, **kw)
        with open(args[args.index("--usage-file") + 1], "w") as f:
            json.dump({"requests": 5, "cards": 90, "quota": quota(100, 900), "at": DAY,
                       "backup": {"requests": 2, "cards": 30, "quota": quota(2, 12)}}, f)
        return out


class BuilderLogsBothKeys(unittest.TestCase):
    def test_a_failed_over_build_is_logged_with_both_quotas(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "vb")
        table, objects = MemoryTable(), MemoryObjects()
        builder = Builder(Settings(justtcg_secret_arn="arn:jt", justtcg_backup_secret_arn="arn:bk"), table, objects,
                          MemorySecrets({"arn:jt": PRIMARY, "arn:bk": BACKUP}), root=root, run=BackupUsageBuild(root), clock=lambda: DAY)
        objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        Builds(table, RecordingInvoker(), lambda: DAY).request("u1", "full", "nightly")
        builder.handle("u1", "full")
        u = Usage(objects)
        self.assertEqual((u.quota()["quota"]["apiDailyRequestsUsed"], u.quota("backup")["quota"]["apiRequestsUsed"]), (100, 12))
        [run] = u.runs("2026-11")
        self.assertEqual((run["requests"], run["backup"]["requests"], run["backup"]["cards"]), (5, 2, 30))
        for k in objects.keys(""):
            for secret in (PRIMARY, BACKUP):
                self.assertNotIn(secret.encode(), objects.get(k).data, k)


class AdminRoutes(unittest.TestCase):
    def make(self, secrets, script):
        self.clock = Clock()
        self.table, self.objects, self.inv = MemoryTable(), MemoryObjects(self.clock), RecordingInvoker()
        self.api = Api(script)
        directory = MemoryDirectory([{"username": "sub-admin", "sub": "sub-admin", "email": "a@example.test", "status": "CONFIRMED", "enabled": True, "groups": ["ADMIN"]}])
        self.app = App(Settings(client_id=CLIENT, justtcg_secret_arn="arn:jt", justtcg_backup_secret_arn="arn:bk"), self.table, self.objects, directory,
                       self.inv, self.clock, catalog_cache=tempfile.mkdtemp(), secrets=MemorySecrets(secrets), request=self.api)

    def call(self, method, path, body=None):
        r = self.app.handle(event(method, path, body, sub="sub-admin", groups="[ADMIN]"))
        return r["statusCode"], json.loads(r["body"])

    def games(self, daily, monthly, plan):
        return 200, {"data": [], "_metadata": quota(daily, monthly, plan)}

    def test_check_now_checks_both_keys_and_shows_both(self):
        self.make({"arn:jt": PRIMARY, "arn:bk": BACKUP}, {PRIMARY: [self.games(7, 80, "Free Tier")], BACKUP: [self.games(1, 5, "Backup Tier")]})
        status, out = self.call("GET", "/api/admin/justtcg")
        self.assertEqual((status, out["quota"], out["backup"]["configured"], out["backup"]["quota"], self.api.calls), (200, None, True, None, []))
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual((status, out["checked"], out["errors"]), (200, True, {}))
        self.assertEqual((out["quota"]["monthly"]["used"], out["quota"]["plan"]), (80, "Free Tier"))
        self.assertEqual((out["backup"]["quota"]["monthly"]["used"], out["backup"]["quota"]["plan"]), (5, "Backup Tier"))
        self.assertEqual(sorted(self.api.calls), sorted([PRIMARY, BACKUP]))
        self.assertEqual(out["users"][0]["byTrigger"], {"check": 2})
        self.assertEqual(out["app"]["month"], 2)
        text = json.dumps(out)
        for k in (PRIMARY, BACKUP):
            self.assertNotIn(k, text)
        self.clock.t += 30   # both keys were just checked
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual((out["checked"], len(self.api.calls)), (False, 2))

    def test_a_key_that_fails_doesnt_stop_the_other_check(self):
        self.make({"arn:jt": PRIMARY, "arn:bk": BACKUP}, {PRIMARY: [(401, {"error": "bad key"})], BACKUP: [self.games(1, 5, "Free Tier")]})
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual((status, out["checked"], list(out["errors"])), (200, True, ["primary"]))
        self.assertIn("HTTP 401", out["errors"]["primary"])
        self.assertEqual((out["quota"], out["backup"]["quota"]["monthly"]["used"]), (None, 5))
        self.make({"arn:jt": PRIMARY, "arn:bk": BACKUP}, {PRIMARY: [self.games(7, 80, "Free Tier")], BACKUP: [(429, {"code": MONTHLY})]})
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual((status, out["quota"]["monthly"]["used"], list(out["errors"]), out["backup"]["quota"]), (200, 80, ["backup"], None))

    def test_every_key_failing_is_a_502_naming_each(self):
        self.make({"arn:jt": PRIMARY, "arn:bk": BACKUP}, {PRIMARY: [(401, {})], BACKUP: [(429, {})]})
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual(status, 502)
        self.assertIn("primary key", out["error"])
        self.assertIn("backup key", out["error"])

    def test_without_a_backup_only_the_primary_is_checked(self):
        for secrets in ({"arn:jt": PRIMARY}, {"arn:jt": PRIMARY, "arn:bk": PRIMARY}, {"arn:jt": PRIMARY, "arn:bk": ""}):   # unset, same key, empty
            self.make(secrets, {PRIMARY: [self.games(7, 80, "Free Tier")]})
            self.assertFalse(self.call("GET", "/api/admin/justtcg")[1]["backup"]["configured"])
            status, out = self.call("POST", "/api/admin/justtcg/check", {})
            self.assertEqual((status, out["checked"], out["backup"], self.api.calls), (200, True, {"configured": False, "quota": None, "reconcile": out["backup"]["reconcile"]}, [PRIMARY]))
            self.assertEqual(out["quota"]["monthly"]["used"], 80)

    def test_a_backup_secret_that_cant_be_read_doesnt_break_viewing(self):
        self.make({"arn:jt": PRIMARY}, {})
        self.app.secrets.get = lambda arn: (_ for _ in ()).throw(RuntimeError("denied")) if arn == "arn:bk" else None
        import contextlib, io
        with contextlib.redirect_stderr(io.StringIO()):
            status, out = self.call("GET", "/api/admin/justtcg")
        self.assertEqual((status, out["backup"]["configured"]), (200, False))

    def test_the_old_single_key_check_still_fails_the_same_way(self):
        self.make({"arn:jt": PRIMARY}, {PRIMARY: [(401, {})]})
        status, out = self.call("POST", "/api/admin/justtcg/check", {})
        self.assertEqual((status, out["error"]), (502, "JustTCG didn't report usage (HTTP 401)"))
        self.make({}, {})
        self.assertEqual(self.call("POST", "/api/admin/justtcg/check", {})[0], 503)


if __name__ == "__main__":
    unittest.main()
