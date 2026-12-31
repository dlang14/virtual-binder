"""Tests for the hosted app's Lambdas (hosted/vb_hosted): auth and group guards, daily limits, CSV upload, builds,
API routes, admin revoke and the page builder. In-memory storage only: no AWS, no network, fake cards and users.

Run:  python3 -m unittest discover -s tests -v
"""
import base64
import contextlib
import csv
import io
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.parse
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hosted"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from vb_hosted import auth, csvupload, keys, lookups  # noqa: E402
from vb_hosted.api import App  # noqa: E402
from vb_hosted.builder import Builder  # noqa: E402
from vb_hosted.builds import Builds  # noqa: E402
from vb_hosted.limits import DailyLimits  # noqa: E402
from vb_hosted.rest import HttpError  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import Conflict, MemoryDirectory, MemoryObjects, MemorySecrets, MemoryTable, RecordingInvoker  # noqa: E402
from test_manage import PAGES, ROW  # noqa: E402
from manage import COLUMNS, row_keys  # noqa: E402

CLIENT = "client-1"
DAY = 1_795_000_000   # a fixed UTC instant (2026-11-17)


def claims(sub="sub-user", groups="[USER]", token_use="access", client=CLIENT):
    c = {"sub": sub, "username": sub, "token_use": token_use, "client_id": client}
    if groups is not None:
        c["cognito:groups"] = groups
    return c


def event(method, path, body=None, query=None, raw=None, ctype="application/json", **who):
    e = {"rawPath": path, "requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": claims(**who)}}},
         "headers": {"content-type": ctype} if ctype else {}, "queryStringParameters": query or {}}
    if body is not None or raw is not None:
        e["body"] = raw if raw is not None else json.dumps(body)
    return e


def export_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


class Clock:
    def __init__(self, t=DAY):
        self.t = t

    def __call__(self):
        return self.t


# ---- auth ----
class Auth(unittest.TestCase):
    def test_groups_in_every_shape_api_gateway_sends(self):
        for raw in ("[ADMIN USER]", '["ADMIN","USER"]', "ADMIN,USER", ["ADMIN", "USER"], "[ADMIN, USER]"):
            self.assertEqual(auth.parse_groups(raw), {"ADMIN", "USER"}, raw)
        self.assertEqual(auth.parse_groups(None), frozenset())
        self.assertEqual(auth.parse_groups("[]"), frozenset())

    def test_a_user_access_token_for_our_client(self):
        p = auth.principal(event("GET", "/api/me"), CLIENT)
        self.assertEqual((p.sub, p.is_admin), ("sub-user", False))
        self.assertTrue(auth.principal(event("GET", "/api/me", groups="[ADMIN]"), CLIENT).is_admin)

    def test_refuses_missing_wrong_or_groupless_tokens(self):
        cases = [(event("GET", "/x", sub=""), 401), (event("GET", "/x", token_use="id"), 401),
                 (event("GET", "/x", client="other-client"), 401), (event("GET", "/x", groups=None), 403),
                 (event("GET", "/x", groups="[FRIENDS]"), 403), ({"requestContext": {}}, 401)]
        for e, status in cases:
            with self.assertRaises(HttpError) as cm:
                auth.principal(e, CLIENT)
            self.assertEqual(cm.exception.status, status)

    def test_require_admin(self):
        auth.require_admin(auth.Principal("a", "a", frozenset({"ADMIN"})))
        with self.assertRaises(HttpError) as cm:
            auth.require_admin(auth.Principal("u", "u", frozenset({"USER"})))
        self.assertEqual(cm.exception.status, 403)


# ---- daily limits ----
class Limits(unittest.TestCase):
    USER = auth.Principal("u1", "u1", frozenset({"USER"}))
    ADMIN = auth.Principal("a1", "a1", frozenset({"ADMIN"}))

    def setUp(self):
        self.clock = Clock()
        self.limits = DailyLimits(MemoryTable(), {"refresh": 3, "trade": 100}, self.clock)

    def test_a_user_gets_three_refreshes_a_day(self):
        for n in (1, 2, 3):
            self.assertEqual(self.limits.consume(self.USER, "refresh").used, n)
        with self.assertRaises(HttpError) as cm:
            self.limits.consume(self.USER, "refresh")
        self.assertEqual(cm.exception.status, 429)
        self.assertIn("3 price refreshes", str(cm.exception))
        self.assertEqual(self.limits.usage(self.USER)["refresh"].to_json(), {"used": 3, "limit": 3, "remaining": 0})

    def test_the_count_resets_on_the_next_utc_day(self):
        for _ in range(3):
            self.limits.consume(self.USER, "refresh")
        self.clock.t += 86400
        self.assertEqual(self.limits.consume(self.USER, "refresh").used, 1)

    def test_an_admin_has_no_limit_but_is_still_counted(self):
        for _ in range(10):
            self.limits.consume(self.ADMIN, "refresh")
        self.assertEqual(self.limits.usage(self.ADMIN)["refresh"].to_json(), {"used": 10, "limit": None, "remaining": None})

    def test_users_are_counted_separately(self):
        other = auth.Principal("u2", "u2", frozenset({"USER"}))
        for _ in range(3):
            self.limits.consume(self.USER, "refresh")
        self.assertEqual(self.limits.consume(other, "refresh").used, 1)

    def test_check_does_not_count(self):
        self.limits.check(self.USER, "trade")
        self.assertEqual(self.limits.usage(self.USER)["trade"].used, 0)


# ---- CSV upload ----
class Upload(unittest.TestCase):
    def test_a_pricecharting_export_is_kept_exactly_as_uploaded(self):
        graded = dict(ROW, id="1002", **{"grading-company": "PSA", "condition-string": "9", "notes": ""})
        text = export_csv([ROW, graded])
        up = csvupload.parse("\ufeff" + text, 1_000_000, 100)
        self.assertEqual(up.text, text)   # BOM dropped, nothing else touched
        self.assertEqual((up.rows, up.cards, up.sets), (2, 6, 1))

    def test_the_real_sample_file_parses(self):
        with open(os.path.join(ROOT, "data", "sample-collection.csv"), encoding="utf-8") as f:
            self.assertGreater(csvupload.parse(f.read(), 1_000_000, 5000).rows, 0)

    def test_a_header_only_export_is_an_empty_collection(self):
        self.assertEqual(csvupload.parse(",".join(COLUMNS) + "\n", 1000, 10).rows, 0)

    def test_refuses_what_the_build_would_choke_on(self):
        bad_price = export_csv([dict(ROW, **{"price-in-pennies": "$9.00"})])
        cases = [("", 400, "empty"), ("name,set\nPikachu,Base\n", 400, "missing columns"), (bad_price, 400, "row 2"),
                 (export_csv([ROW] * 3), 413, "more than 2 rows"), ("x" * 50 + "\n", 413, "larger than"),
                 (export_csv([dict(ROW, id="")]), 400, "no id")]
        for text, status, msg in cases:
            with self.assertRaises(HttpError, msg=msg) as cm:
                csvupload.parse(text, 40 if status == 413 and "larger" in msg else 1_000_000, 2)
            self.assertEqual(cm.exception.status, status, msg)
            self.assertIn(msg.split()[0], str(cm.exception), msg)

    def test_blank_lines_are_skipped(self):
        text = export_csv([ROW]) + ",,,,,,,,,,,,,,,\n"
        self.assertEqual(csvupload.parse(text, 1_000_000, 10).rows, 1)


# ---- builds: one at a time per user, changes fold into one more ----
class BuildQueue(unittest.TestCase):
    def setUp(self):
        self.table, self.inv, self.clock = MemoryTable(), RecordingInvoker(), Clock()
        self.builds = Builds(self.table, self.inv, self.clock)

    def test_first_request_starts_a_build_the_rest_queue_one_more(self):
        self.assertEqual(self.builds.request("u1", "change")["state"], "running")
        self.builds.request("u1", "change")
        self.builds.request("u1", "change")
        self.assertEqual(self.inv.calls, [{"sub": "u1", "mode": "change"}])
        self.assertEqual(self.table.build_finish("u1", {"ok": True}, 1), "change")   # one more build
        self.assertIsNone(self.table.build_finish("u1", {"ok": True}, 2))
        self.assertEqual(self.builds.status("u1")["state"], "idle")
        self.assertEqual(self.builds.status("u1")["builds"], 2)

    def test_a_queued_full_build_wins(self):
        self.builds.request("u1", "change")
        self.builds.request("u1", "full")
        self.builds.request("u1", "change")
        self.assertEqual(self.table.build_finish("u1", {"ok": True}, 1), "full")

    def test_a_build_that_could_not_start_does_not_stay_running(self):
        def boom(payload):
            raise RuntimeError("lambda down")
        builds = Builds(self.table, RecordingInvoker(boom), self.clock)
        with self.assertRaises(HttpError) as cm:
            builds.request("u1", "full")
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(builds.status("u1")["state"], "idle")

    def test_a_stuck_build_is_restarted(self):
        self.builds.request("u1", "change")
        self.clock.t += 21 * 60
        self.builds.request("u1", "full")
        self.assertEqual(len(self.inv.calls), 2)


# ---- the API ----
class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cache = os.path.join(self.tmp.name, "catalog")
        os.makedirs(cache)
        for name, data in PAGES.items():
            with open(os.path.join(cache, name), "w", encoding="utf-8") as f:
                json.dump(data, f)
        self.clock = Clock()
        self.table, self.objects, self.inv = MemoryTable(), MemoryObjects(self.clock), RecordingInvoker()
        self.directory = MemoryDirectory([
            {"username": "sub-admin", "sub": "sub-admin", "email": "admin@example.test", "status": "CONFIRMED", "enabled": True, "groups": ["ADMIN"]},
            {"username": "sub-user", "sub": "sub-user", "email": "friend@example.test", "status": "FORCE_CHANGE_PASSWORD", "enabled": True, "groups": ["USER"]},
        ])
        self.app = App(Settings(client_id=CLIENT, refresh_daily_limit=3), self.table, self.objects,
                       self.directory, self.inv, self.clock, catalog_cache=cache)

    def call(self, *a, **kw):
        r = self.app.handle(event(*a, **kw))
        return r["statusCode"], json.loads(r["body"])

    def finish_builds(self, sub="sub-user"):
        while self.table.build_finish(sub, {"ok": True}, 0):
            pass

    def test_health_needs_no_sign_in_everything_else_does(self):
        self.assertEqual(self.app.handle({"rawPath": "/api/health", "requestContext": {"http": {"method": "GET"}}})["statusCode"], 200)
        self.assertEqual(self.app.handle({"rawPath": "/api/me", "requestContext": {"http": {"method": "GET"}}})["statusCode"], 401)
        self.assertEqual(self.call("GET", "/api/nope")[0], 404)

    def test_me_shows_groups_and_limits(self):
        status, me = self.call("GET", "/api/me")
        self.assertEqual(status, 200)
        self.assertEqual((me["isAdmin"], me["hasCollection"]), (False, False))
        self.assertEqual(me["limits"]["refresh"], {"used": 0, "limit": 3, "remaining": 3})
        _, admin = self.call("GET", "/api/me", sub="sub-admin", groups="[ADMIN]")
        self.assertEqual((admin["isAdmin"], admin["limits"]["refresh"]["limit"]), (True, None))

    def test_upload_replaces_the_collection_keeps_the_raw_file_and_starts_a_full_build(self):
        text = export_csv([ROW])
        status, out = self.call("POST", "/api/collection/upload", {"filename": "export.csv", "csv": text})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["rows"], out["cards"], out["build"]["state"]), (1, 3, "running"))
        self.assertEqual(self.objects.get(keys.collection("sub-user")).data.decode(), text)
        self.assertEqual(len(self.objects.keys("uploads/sub-user/")), 1)
        self.assertEqual(self.inv.calls, [{"sub": "sub-user", "mode": "full"}])
        self.assertEqual(out["limits"]["refresh"]["used"], 1)

    def test_an_upload_starts_an_image_fill_that_costs_no_extra_refresh(self):
        self.call("POST", "/api/collection/upload", {"filename": "export.csv", "csv": export_csv([ROW])})
        status, out = self.call("GET", "/api/build/status")
        self.assertEqual((status, out["images"]["state"]), (200, "running"))
        self.assertEqual(self.call("GET", "/api/me")[1]["limits"]["refresh"]["used"], 1)
        self.finish_builds()
        job = self.table.fill_get("sub-user")["job"]
        self.assertEqual(self.call("POST", "/api/refresh", {})[0], 403)   # USER: nightly refresh only
        self.assertEqual(self.table.fill_get("sub-user")["job"], job)
        self.assertEqual(self.call("GET", "/api/me")[1]["limits"]["refresh"]["used"], 1)
        self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])}, sub="sub-admin", groups="[ADMIN]")
        self.finish_builds("sub-admin")
        job = self.table.fill_get("sub-admin")["job"]
        self.assertEqual(self.call("POST", "/api/refresh", {}, sub="sub-admin", groups="[ADMIN]")[0], 200)
        self.assertEqual(self.table.fill_get("sub-admin")["job"], job)   # a refresh starts no new fill

    def test_a_bad_upload_costs_nothing(self):
        status, out = self.call("POST", "/api/collection/upload", {"csv": "a,b\n1,2\n"})
        self.assertEqual(status, 400)
        self.assertIn("PriceCharting", out["error"])
        self.assertEqual(self.call("GET", "/api/me")[1]["limits"]["refresh"]["used"], 0)
        self.assertEqual(self.objects.keys(""), [])

    def test_refresh_is_admin_only_and_unlimited_uploads_still_count_for_users(self):
        status, out = self.call("POST", "/api/refresh", {})
        self.assertEqual((status, out["error"]), (403, "admins only"))
        self.assertEqual(self.inv.calls, [])
        for _ in range(3):
            self.assertEqual(self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])})[0], 200)
            self.finish_builds()
            self.clock.t += 1   # one upload file per second
        status, out = self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])})
        self.assertEqual(status, 429)
        self.assertIn("reset at midnight UTC", out["error"])
        for _ in range(6):
            self.assertEqual(self.call("POST", "/api/refresh", {}, sub="sub-admin", groups="[ADMIN]")[0], 200)

    def test_writes_must_be_json(self):
        admin = {"sub": "sub-admin", "groups": "[ADMIN]"}
        self.assertEqual(self.call("POST", "/api/refresh", raw="x=1", ctype="application/x-www-form-urlencoded", **admin)[0], 415)
        self.assertEqual(self.call("POST", "/api/refresh", raw="{nope", **admin)[0], 400)
        e = event("POST", "/api/refresh", raw=base64.b64encode(b"{}").decode(), **admin)
        e["isBase64Encoded"] = True
        self.assertEqual(self.app.handle(e)["statusCode"], 200)

    def test_view_builds_a_new_accounts_empty_page_then_links_to_it(self):
        status, out = self.call("GET", "/api/collection/view")
        self.assertEqual((status, out["url"], out["build"]["state"]), (200, None, "running"))
        self.assertEqual(self.inv.calls, [{"sub": "sub-user", "mode": "change"}])
        self.call("GET", "/api/collection/view")
        self.assertEqual(len(self.inv.calls), 1)   # no second build while one runs
        self.objects.put(keys.view("sub-user"), b"window.BINDER_DATA={};", "text/javascript")
        self.assertTrue(self.call("GET", "/api/collection/view")[1]["url"].startswith("memory://users/sub-user/binder-data.js"))

    def test_a_card_by_id_needs_sign_in_and_comes_with_its_printings(self):
        status, out = self.call("GET", "/api/catalog/card", query={"id": "ts-1"})
        self.assertEqual((status, out["id"], out["name"]), (200, "ts-1", "Testmon"))
        self.assertEqual(self.call("GET", "/api/catalog/card", query={"id": "nope-99"})[0], 404)

    def test_set_images_for_a_classic_set_need_sign_in_and_come_from_the_original_print(self):
        status, out = self.call("GET", "/api/catalog/set-images", query={"set": "tc"})
        self.assertEqual(status, 200)
        self.assertEqual(out, {"images": {}})   # no printed number is known for the test set's cards

    def test_search_add_edit_remove_through_the_local_service(self):
        status, found = self.call("GET", "/api/catalog/search", query={"q": "Testmon", "set": "Test Set"})
        self.assertEqual((status, [c["id"] for c in found["results"]]), (200, ["ts-1", "ts-2"]))
        status, added = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "LP", "qty": 2})
        self.assertEqual(status, 200, added)
        rows = list(csv.DictReader(io.StringIO(self.objects.get(keys.collection("sub-user")).data.decode())))
        self.assertEqual([(r["product-name"], r["quantity"], r["notes"]) for r in rows], [("Testmon #1", "2", "LP")])
        self.assertIn("9", self.objects.get(keys.SHARED_IDS).data.decode())   # the TCGplayer id, shared for everyone's builds
        self.assertEqual(self.inv.calls[-1], {"sub": "sub-user", "mode": "change"})
        self.finish_builds()
        key = urllib.parse.quote(row_keys(rows)[0], safe="")
        status, _ = self.call("PATCH", "/api/collection/entries/" + key, {"qty": 3})
        self.assertEqual(status, 200)
        status, out = self.call("DELETE", "/api/collection/entries/" + key, ctype=None)
        self.assertEqual((status, out["removed"]), (200, urllib.parse.unquote(key)))
        status, _ = self.call("DELETE", "/api/collection/entries/" + key, ctype=None, sub="sub-admin", groups="[ADMIN]")
        self.assertEqual(status, 404)   # the admin has no such row: users never see each other's collection

    def test_an_add_keeps_ids_a_build_saved_meanwhile(self):
        real = self.objects.put
        def put(key, data, *a, **kw):
            if key == keys.collection("sub-user"):   # a build finishes between the add's read of the ids and its save
                real(keys.SHARED_IDS, json.dumps({"cards": {"built": {"id": "77", "at": 1}}}).encode(), "application/json")
            return real(key, data, *a, **kw)
        self.objects.put = put
        self.assertEqual(self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "NM", "qty": 1})[0], 200)
        self.assertEqual({c["id"] for c in json.loads(self.objects.get(keys.SHARED_IDS).data)["cards"].values()}, {"9", "77"})

    def test_a_bulk_add_is_one_change_and_one_build(self):
        cards = [{"cardId": "ts-1", "condition": "NM", "qty": 1}, {"cardId": "nope-1", "condition": "NM", "qty": 1}, {"cardId": "ts-2", "condition": "LP", "qty": 2}]
        status, out = self.call("POST", "/api/collection/entries/bulk", {"cards": cards})
        self.assertEqual((status, out["added"], ["error" in r for r in out["results"]]), (200, 2, [False, True, False]), out)
        rows = list(csv.DictReader(io.StringIO(self.objects.get(keys.collection("sub-user")).data.decode())))
        self.assertEqual([(r["product-name"], r["quantity"]) for r in rows], [("Testmon #1", "1"), ("Testmon ex #2", "2")])
        self.assertEqual(self.inv.calls, [{"sub": "sub-user", "mode": "change"}])

    def test_a_bulk_add_with_nothing_to_save_starts_no_build(self):
        bulk = lambda *ids: self.call("POST", "/api/collection/entries/bulk", {"cards": [{"cardId": i, "condition": "NM"} for i in ids]})
        self.assertEqual((bulk("nope-1")[1]["added"], bulk()[0], bulk(*["ts-1"] * 21)[0]), (0, 400, 400))
        self.assertEqual(self.inv.calls, [])

    def spend(self, requests, sub="sub-user", trigger="card-change", at=None):
        self.app.usage.record(sub, trigger, requests, requests * 20, {}, at or self.clock())

    def test_changes_are_never_refused_however_many_requests_are_spent(self):
        self.spend(65)
        for _ in range(3):
            self.assertEqual(self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "NM", "qty": 1})[0], 200)
        self.assertEqual(self.call("GET", "/api/me")[1]["limits"]["requests"], {"used": 65, "limit": 65, "remaining": 0})

    def test_requests_count_todays_own_ones_not_the_nightly_refresh_or_yesterdays(self):
        self.spend(2)
        self.spend(5, trigger="upload")
        self.spend(19, trigger="nightly")
        self.spend(9, at=self.clock() - 86400)
        self.spend(4, sub="sub-admin", trigger="manual")
        self.assertEqual(self.call("GET", "/api/me")[1]["limits"]["requests"], {"used": 7, "limit": 65, "remaining": 58})
        usage, _ = self.admin_usage()
        self.assertEqual(usage["sub-user"]["requests"], {"used": 7, "limit": 65, "remaining": 58})
        self.assertEqual(usage["sub-admin"]["requests"], {"used": 4, "limit": None, "remaining": None})

    def test_an_unreadable_request_log_leaves_the_count_out_and_nothing_fails(self):
        self.app.usage.runs = lambda month: 1 / 0
        import contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            status, me = self.call("GET", "/api/me")
            self.assertEqual((status, "requests" in me["limits"], me["limits"]["refresh"]["limit"]), (200, False, 3))
            self.assertEqual(self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])})[0], 200)

    def test_builds_know_whether_the_user_is_an_admin(self):
        card = {"cardId": "ts-1", "condition": "NM", "qty": 1}
        self.call("POST", "/api/collection/entries", card)
        self.call("POST", "/api/collection/entries", card, sub="sub-admin", groups="[ADMIN]")
        self.assertEqual([self.table.build_status(s)["unlimited"] for s in ("sub-user", "sub-admin")], [False, True])

    def test_a_refused_change_starts_no_build(self):
        status, _ = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "XX", "qty": 1})
        self.assertEqual((status, self.inv.calls), (400, []))

    def test_two_tabs_changing_at_once_do_not_lose_a_row(self):
        self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "NM", "qty": 1})
        real = self.app._service

        def racing(*a, **kw):   # another tab saves while this request is working
            self.objects.put(keys.collection("sub-user"), self.objects.get(keys.collection("sub-user")).data + b"", "text/csv")
            return real(*a, **kw)
        self.app._service = racing
        status, out = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "LP", "qty": 1}, sub="sub-user")
        self.assertEqual(status, 200, out)   # same bytes: same etag, so no conflict
        self.objects.put(keys.collection("sub-user"), b"id\n", "text/csv")

        def racing2(*a, **kw):
            self.objects.put(keys.collection("sub-user"), b"id,other\n", "text/csv")
            return real(*a, **kw)
        self.app._service = racing2
        status, out = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "LP", "qty": 1}, sub="sub-admin", groups="[ADMIN]")
        self.assertEqual(status, 200)   # the admin's own file, untouched by the race on the user's file
        self.objects.put(keys.collection("sub-admin"), b"x", "text/csv")
        self.app._service = lambda *a, **kw: (self.objects.put(keys.collection("sub-admin"), b"y", "text/csv"), real(*a, **kw))[1]
        status, out = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "LP", "qty": 1}, sub="sub-admin", groups="[ADMIN]")
        self.assertEqual(status, 409)
        self.assertEqual(self.objects.get(keys.collection("sub-admin")).data, b"y")

    def test_binders_are_saved_per_user(self):
        store = {"binders": [{"id": "b1", "name": "Eeveelutions", "slots": []}], "active": "b1"}
        self.assertEqual(self.call("PUT", "/api/binders", {"store": store})[0], 200)
        self.assertEqual(self.call("GET", "/api/binders")[1]["store"], store)
        self.assertIsNone(self.call("GET", "/api/binders", sub="sub-admin", groups="[ADMIN]")[1]["store"])
        self.assertEqual(self.call("PUT", "/api/binders", {"store": "nope"})[0], 400)

    def test_pokedex_picks_are_saved_per_user(self):
        self.assertEqual(self.call("GET", "/api/picks"), (200, {"picks": None}))
        picks = {"1": "123|NM|", "25": "456|LP|holo", "150": ""}   # "" clears a default pick
        self.assertEqual(self.call("PUT", "/api/picks", {"picks": picks}), (200, {"saved": True}))
        self.assertEqual(self.call("GET", "/api/picks")[1]["picks"], picks)
        self.assertIsNone(self.call("GET", "/api/picks", sub="sub-admin", groups="[ADMIN]")[1]["picks"])
        self.assertEqual(self.call("PUT", "/api/picks", {"picks": {}})[0], 200)
        self.assertEqual(self.call("GET", "/api/picks")[1]["picks"], {})

    def test_bad_pokedex_picks_are_refused(self):
        for bad in ("nope", ["1"], {"bulbasaur": "1"}, {"0": "1"}, {"1": 5}, {"1": "x" * 401},
                    {str(i): "k" for i in range(1, 1102)}):
            status, out = self.call("PUT", "/api/picks", {"picks": bad})
            self.assertEqual(status, 400, bad if not isinstance(bad, dict) or len(bad) < 5 else "too many")
        self.assertEqual(self.call("GET", "/api/picks")[1]["picks"], None)
        self.assertEqual(self.call("PUT", "/api/picks", {"picks": {"1": "a"}}, sub="sub-none", groups="[]")[0], 403)

    def test_me_for_a_new_user_with_no_collection(self):
        status, me = self.call("GET", "/api/me")
        self.assertEqual((status, me["hasCollection"], me["build"]["state"]), (200, False, "idle"))

    def test_me_still_answers_when_the_collection_lookup_fails(self):
        def denied(key):   # what S3 says for a missing key when the role can't list the bucket
            raise RuntimeError("AccessDenied: not authorized to perform s3:ListBucket")
        self.objects.exists = denied
        with contextlib.redirect_stderr(io.StringIO()) as err:
            status, me = self.call("GET", "/api/me")
        self.assertEqual(status, 200, me)
        self.assertIsNone(me["hasCollection"])
        self.assertEqual((me["groups"], me["limits"]["refresh"]["limit"]), (["USER"], 3))
        self.assertIn("AccessDenied", err.getvalue())   # logged, not hidden

    def test_a_new_user_can_add_a_card_to_an_empty_collection(self):
        self.assertIsNone(self.objects.get(keys.collection("sub-user")))
        status, out = self.call("POST", "/api/collection/entries", {"cardId": "ts-1", "condition": "NM", "qty": 1})
        self.assertEqual(status, 200, out)
        rows = list(csv.DictReader(io.StringIO(self.objects.get(keys.collection("sub-user")).data.decode())))
        self.assertEqual([(r["product-name"], r["quantity"]) for r in rows], [("Testmon #1", "1")])
        self.assertEqual(self.inv.calls, [{"sub": "sub-user", "mode": "change"}])
        self.assertTrue(self.call("GET", "/api/me")[1]["hasCollection"])

    def test_admin_routes_are_admin_only(self):
        for method, path in (("GET", "/api/admin/users"), ("POST", "/api/admin/users/sub-admin/disable")):
            status, out = self.call(method, path, {} if method == "POST" else None)
            self.assertEqual((status, out["error"]), (403, "admins only"), path)
        self.assertTrue(self.directory.users["sub-admin"]["enabled"])
        status, out = self.call("GET", "/api/admin/users", sub="sub-admin", groups="[ADMIN]")
        self.assertEqual(status, 200)
        self.assertEqual([u["email"] for u in out["users"]], ["admin@example.test", "friend@example.test"])
        self.assertEqual(out["me"], "sub-admin")

    def admin_usage(self):
        status, out = self.call("GET", "/api/admin/users", sub="sub-admin", groups="[ADMIN]")
        self.assertEqual(status, 200, out)
        return {u["sub"]: u["usage"] for u in out["users"]}, out

    def test_admin_list_shows_a_new_users_usage_as_zero_of_the_limits(self):
        usage, out = self.admin_usage()
        self.assertEqual(usage["sub-user"], {"refresh": {"used": 0, "limit": 3, "remaining": 3},
                                             "trade": {"used": 0, "limit": 100, "remaining": 100},
                                             "requests": {"used": 0, "limit": 65, "remaining": 65}})
        self.assertEqual(out["day"], time.strftime("%Y-%m-%d", time.gmtime(self.clock.t)))

    def test_admin_list_counts_todays_refreshes(self):
        self.assertEqual(self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])})[0], 200)   # a refresh
        self.finish_builds()
        self.clock.t += 1
        self.assertEqual(self.call("POST", "/api/collection/upload", {"csv": export_csv([ROW])})[0], 200)
        self.finish_builds()
        usage, _ = self.admin_usage()
        self.assertEqual(usage["sub-user"]["refresh"], {"used": 2, "limit": 3, "remaining": 1})
        self.clock.t += 86400   # a new UTC day
        usage, _ = self.admin_usage()
        self.assertEqual(usage["sub-user"]["refresh"], {"used": 0, "limit": 3, "remaining": 3})

    def test_admin_list_shows_admins_as_unlimited_but_still_counts_them(self):
        for _ in range(5):
            self.assertEqual(self.call("POST", "/api/refresh", {}, sub="sub-admin", groups="[ADMIN]")[0], 200)
            self.finish_builds("sub-admin")
        usage, _ = self.admin_usage()
        self.assertEqual(usage["sub-admin"]["refresh"], {"used": 5, "limit": None, "remaining": None})
        self.assertEqual(usage["sub-admin"]["requests"], {"used": 0, "limit": None, "remaining": None})

    def test_revoking_access_disables_signs_out_and_blocks_the_live_token(self):
        self.assertEqual(self.call("GET", "/api/me")[0], 200)
        status, out = self.call("POST", "/api/admin/users/sub-user/disable", {}, sub="sub-admin", groups="[ADMIN]")
        self.assertEqual((status, out["enabled"]), (200, False))
        self.assertFalse(self.directory.users["sub-user"]["enabled"])
        self.assertEqual(self.directory.signed_out, ["sub-user"])
        status, out = self.call("GET", "/api/me")   # the user's access token is still unexpired
        self.assertEqual((status, out["error"]), (403, "your access has been turned off"))
        self.assertEqual(self.call("POST", "/api/admin/users/sub-user/enable", {}, sub="sub-admin", groups="[ADMIN]")[0], 200)
        self.assertTrue(self.directory.users["sub-user"]["enabled"])
        self.assertEqual(self.call("GET", "/api/me")[0], 200)

    def test_an_admin_cannot_lock_themselves_out_or_touch_unknown_users(self):
        self.assertEqual(self.call("POST", "/api/admin/users/sub-admin/disable", {}, sub="sub-admin", groups="[ADMIN]")[0], 400)
        self.assertEqual(self.call("POST", "/api/admin/users/nobody/disable", {}, sub="sub-admin", groups="[ADMIN]")[0], 404)
        self.assertEqual(self.call("POST", "/api/admin/users/..%2F/disable", {}, sub="sub-admin", groups="[ADMIN]")[0], 404)

    def test_unexpected_errors_do_not_leak_details(self):
        self.table.profile_disabled = lambda sub: 1 / 0
        with contextlib.redirect_stderr(io.StringIO()):
            status, out = self.call("GET", "/api/me")
        self.assertEqual((status, out), (500, {"error": "unexpected error"}))


# ---- the page builder ----
class FakeBuild:
    """Stands in for `python3 scripts/build.py`: writes what the real build writes, records how it was called."""

    def __init__(self, root, code=0, out="12 rows in collection.csv\n", lefts=None, need=10):
        self.root, self.code, self.out, self.calls = root, code, out, []
        self.lefts, self.need = list(lefts or []), need   # image-less cards still unchecked after each build

    def __call__(self, args, cwd, env, capture_output, text, timeout):
        csv_path = args[2]
        with open(csv_path, encoding="utf-8") as f:
            rows = f.read()
        images = os.path.join(self.root, "data", "cache", "images.json")
        before = None
        if os.path.exists(images):
            with open(images, encoding="utf-8") as f:
                before = f.read()
        self.calls.append(SimpleNamespace(args=args, env=env, csv=rows, images=before,
                                          history=sorted(os.listdir(os.path.join(self.root, "data", "history", "collection")))))
        if self.code == 0:
            with open(os.path.join(self.root, "binder-data.js"), "w", encoding="utf-8") as f:
                f.write("window.BINDER_DATA = " + json.dumps({"rows": rows.count("\n")}) + ";")
            if "--no-history" not in args:
                with open(os.path.join(self.root, "data", "history", "collection", "2026-11-17.json"), "w") as f:
                    f.write("{}")
            cache = os.path.join(self.root, "data", "cache")
            for name in ("dexset_en_base1.json", "pc_123.json", "completion_sets.json"):
                with open(os.path.join(cache, name), "w") as f:
                    f.write("[]")
            if "0" != args[args.index("--fill-images") + 1]:
                with open(images, "w") as f:
                    f.write(json.dumps({"rows": {"found": rows.count("\n")}}))
        out = self.out
        if self.lefts and "--fill-images" in args and args[args.index("--fill-images") + 1] != "0":
            left = self.lefts.pop(0)
            out += (f"image fill: {self.need - left} found, 0 from cache, 0 not in any source, 0 skipped (checked recently), "
                    f"0 failed, {left} left for next time (1 card-database and 1 PriceCharting lookups)\n")
        return SimpleNamespace(returncode=self.code, stdout=out, stderr="")


class PageBuilder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "vb")
        self.table, self.objects = MemoryTable(), MemoryObjects()
        self.run = FakeBuild(self.root)
        self.secrets = MemorySecrets({"arn:jt": "jt-secret", "arn:pp": "pp-secret"})
        self.builder = Builder(Settings(justtcg_secret_arn="arn:jt", pkmnprices_secret_arn="arn:pp", full_max_justtcg=30),
                               self.table, self.objects, self.secrets, root=self.root, run=self.run)

    def start(self, sub, mode):
        self.table.build_try_start(sub, mode, 0, 1200)
        return self.builder.handle(sub, mode)

    def test_a_full_build_of_an_uploaded_collection(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.table.build_set_trigger("u1", "upload")
        [r] = self.start("u1", "full")
        self.assertEqual((r["ok"], r["mode"]), (True, "full"))
        call = self.run.calls[0]
        self.assertNotIn("--no-pc-photos", call.args)
        self.assertEqual(call.args[call.args.index("--fill-images") + 1], "60")
        self.assertEqual(call.args[call.args.index("--max-pc-photos") + 1], "40")
        self.assertEqual(call.args[call.args.index("--fill-seconds") + 1], "150")
        self.assertEqual(call.args[call.args.index("--max-justtcg-requests") + 1], "30")
        self.assertNotIn("--price-new-only", call.args)
        self.assertNotIn("--refresh-prices", call.args)
        self.assertIn(b"BINDER_DATA", self.objects.get(keys.view("u1")).data)
        self.assertEqual(self.objects.keys(keys.history("u1")), ["users/u1/history/2026-11-17.json"])
        self.assertEqual(self.table.build_status("u1")["state"], "idle")

    def test_a_change_build_prices_only_new_cards_with_a_small_budget(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.start("u1", "change")
        args = self.run.calls[0].args
        self.assertIn("--price-new-only", args)
        self.assertNotIn("--refresh-prices", args)
        self.assertEqual(args[args.index("--max-justtcg-requests") + 1], "3")
        self.assertEqual(args[args.index("--max-justtcg-searches") + 1], "2")   # one is always left for the batch of prices
        self.assertIn("--no-pc-photos", args)
        self.assertEqual(args[args.index("--fill-images") + 1], "0")   # images found earlier only

    def test_nightly_and_manual_full_builds_always_refetch_prices(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        for trigger in ("nightly", "manual"):
            self.run.calls.clear()
            self.table.build_set_trigger("u1", trigger)
            self.start("u1", "full")
            args = self.run.calls[0].args
            self.assertIn("--refresh-prices", args, trigger)
            self.assertNotIn("--price-new-only", args)

    def test_found_images_are_kept_per_user_for_the_next_build(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.start("u1", "full")
        saved = self.objects.get(keys.images("u1")).data
        self.start("u2", "full")
        self.start("u1", "change")
        self.assertIsNone(self.run.calls[1].images)              # u2 never sees u1's file
        self.assertEqual(self.run.calls[2].images, saved.decode())  # u1's next build starts from it
        self.assertEqual(self.objects.get(keys.images("u1")).data, saved)
        with tarfile.open(fileobj=io.BytesIO(self.objects.get(keys.SHARED_CACHE).data), mode="r:gz") as tar:
            self.assertNotIn("images.json", tar.getnames())

    def test_api_keys_go_only_into_the_build_environment(self):
        self.start("u1", "change")
        env = self.run.calls[0].env
        self.assertEqual((env["JUSTTCG_API_KEY"], env["PKMNPRICES_API_KEY"]), ("jt-secret", "pp-secret"))
        self.assertNotIn("jt-secret", json.dumps(self.table.builds) + repr(self.objects.items))

    def test_a_rejected_price_key_warning_reaches_the_log_once(self):
        warning = "pricing warning: JustTCG rejected the API key (HTTP 401); it looks expired or invalid."
        self.run.out = f"12 rows in collection.csv\n{warning}\n{warning}\n"
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.start("u1", "change")
        self.assertEqual(log.getvalue().count(warning), 1)
        self.assertNotIn("jt-secret", log.getvalue())

    def test_the_backup_key_is_optional_and_only_goes_into_the_build_environment(self):
        self.start("u1", "change")
        self.assertNotIn("JUSTTCG_BACKUP_API_KEY", self.run.calls[0].env)   # no backup secret configured
        self.builder.s = Settings(justtcg_secret_arn="arn:jt", justtcg_backup_secret_arn="arn:jt2", pkmnprices_secret_arn="arn:pp")
        self.builder.secrets = MemorySecrets({"arn:jt": "jt-secret", "arn:jt2": "jt-backup", "arn:pp": "pp-secret"})
        self.builder._keys = None
        self.start("u1", "change")
        self.assertEqual(self.run.calls[-1].env["JUSTTCG_BACKUP_API_KEY"], "jt-backup")
        self.assertNotIn("jt-backup", json.dumps(self.table.builds) + repr(self.objects.items))
        self.builder.secrets = MemorySecrets({"arn:jt": "jt-secret"})   # secret named but not filled in yet
        self.builder._keys = None
        self.start("u1", "change")
        self.assertNotIn("JUSTTCG_BACKUP_API_KEY", self.run.calls[-1].env)

    def test_only_nightly_builds_prefer_the_backup_key(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.builder.s = Settings(justtcg_secret_arn="arn:jt", justtcg_backup_secret_arn="arn:jt2", pkmnprices_secret_arn="arn:pp")
        self.builder.secrets = MemorySecrets({"arn:jt": "jt-secret", "arn:jt2": "jt-backup", "arn:pp": "pp-secret"})
        self.builder._keys = None
        for trigger, mode, prefer in (("nightly", "full", True), ("manual", "full", False), ("upload", "full", False),
                                      ("nightly", "change", False)):
            self.table.build_set_trigger("u1", trigger)
            self.start("u1", mode)
            self.assertEqual(self.run.calls[-1].env.get("JUSTTCG_PREFER_BACKUP"), "1" if prefer else None, (trigger, mode))

    def test_no_key_set_yet_means_no_key_in_the_environment(self):
        self.builder.secrets = MemorySecrets({})
        os.environ["JUSTTCG_API_KEY"] = "stray"
        self.addCleanup(os.environ.pop, "JUSTTCG_API_KEY", None)
        self.start("u1", "change")
        self.assertNotIn("JUSTTCG_API_KEY", self.run.calls[0].env)

    def test_a_warm_container_never_shows_one_user_another_users_cards(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.objects.put(keys.history("u1") + "2026-11-01.json", b"{}", "application/json")
        self.start("u1", "full")
        self.start("u2", "change")   # u2 has no collection yet
        second = self.run.calls[1]
        self.assertNotIn("Otherchu", second.csv)
        self.assertEqual(second.csv.splitlines(), [",".join(COLUMNS)])
        self.assertIn("--no-history", second.args)
        self.assertEqual(second.history, [])
        self.assertEqual(self.objects.keys(keys.history("u2")), [])
        self.assertNotIn(b"Otherchu", self.objects.get(keys.view("u2")).data)

    def test_the_users_value_history_is_restored_for_the_value_tab(self):
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")
        self.objects.put(keys.history("u1") + "2026-11-01.json", b"{}", "application/json")
        self.objects.put(keys.history("u1") + "../../escape.json", b"{}", "application/json")
        self.start("u1", "full")
        self.assertEqual(self.run.calls[0].history, ["2026-11-01.json"])

    def test_only_the_shared_cache_is_shared(self):
        self.start("u1", "change")
        with tarfile.open(fileobj=io.BytesIO(self.objects.get(keys.SHARED_CACHE).data), mode="r:gz") as tar:
            self.assertEqual(tar.getnames(), ["dexset_en_base1.json"])
        fresh = Builder(self.builder.s, self.table, self.objects, self.secrets, root=os.path.join(self.tmp.name, "vb2"), run=FakeBuild(os.path.join(self.tmp.name, "vb2")))
        fresh.table.build_try_start("u2", "change", 0, 1200)
        fresh.handle("u2", "change")
        self.assertIn("dexset_en_base1.json", os.listdir(os.path.join(self.tmp.name, "vb2", "data", "cache")))

    def test_shared_cache_files_keep_their_age_so_old_ones_are_asked_for_again(self):
        old = 1_700_000_000
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("dex_en_mep.json")
            info.size, info.mtime = 2, old
            tar.addfile(info, io.BytesIO(b"{}"))
        self.objects.put(keys.SHARED_CACHE, buf.getvalue(), "application/gzip")
        path = os.path.join(self.root, "data", "cache", "dex_en_mep.json")
        for _ in range(2):   # and it's saved back with that age, for the next container
            self.start("u1", "change")
            self.assertEqual(int(os.path.getmtime(path)), old)
            with tarfile.open(fileobj=io.BytesIO(self.objects.get(keys.SHARED_CACHE).data), mode="r:gz") as tar:
                self.assertEqual(int(tar.getmember("dex_en_mep.json").mtime), old)
                self.assertGreater(tar.getmember("dexset_en_base1.json").mtime, old)
            os.remove(path)
            self.builder._cache_etag = None

    # ---- builds that overlap: the nightly refresh starts everyone's at once ----
    @staticmethod
    def prices(**at):
        """The price cache with one record per card, each stored at the given time."""
        return {"version": 1, "items": {k: {"at": t, "v": {"stored": t}} for k, t in at.items()}}

    def shared_prices(self):
        with tarfile.open(fileobj=io.BytesIO(self.objects.get(keys.SHARED_CACHE).data), mode="r:gz") as tar:
            return {k: v["at"] for k, v in json.load(tar.extractfile("justtcg_prices.json"))["items"].items()}

    def another_builder(self, name, prices, ids=None, meanwhile=None):
        """A builder in its own container whose build writes these prices and ids, after what happens meanwhile."""
        root = os.path.join(self.tmp.name, name)
        fake, seen = FakeBuild(root), []
        def run(*a, **kw):
            path = os.path.join(root, "data", "cache", "justtcg_prices.json")
            old = {}
            if os.path.exists(path):
                with open(path) as f:
                    old = json.load(f)["items"]
            seen.append({k: v["at"] for k, v in old.items()})
            if meanwhile:
                meanwhile()
            with open(path, "w") as f:
                json.dump({"version": 1, "items": {**old, **prices["items"]}}, f)
            if ids:
                with open(os.path.join(root, "data", "tcgplayer_ids.json"), "w") as f:
                    json.dump(ids, f)
            return fake(*a, **kw)
        b = Builder(self.builder.s, self.table, self.objects, self.secrets, root=root, run=run)
        b.seen = seen
        return b

    def build(self, b, sub, mode="full"):
        self.table.build_try_start(sub, mode, 0, 1200)
        [r] = b.handle(sub, mode)
        self.assertTrue(r["ok"], r)

    def test_builds_that_overlap_keep_each_others_newest_prices(self):
        self.build(self.another_builder("first", self.prices(mine=100, theirs=100, both=100)), "u0")
        theirs = self.another_builder("theirs", self.prices(theirs=205, both=205), {"cards": {"b": {"id": "2", "at": 5}}})
        mine = self.another_builder("mine", self.prices(mine=201, both=201), {"cards": {"a": {"id": "1", "at": 5}}},
                                    meanwhile=lambda: self.build(theirs, "u2"))   # starts first, finishes last
        self.build(mine, "u1")
        self.assertEqual(self.shared_prices(), {"mine": 201, "theirs": 205, "both": 205})
        self.assertEqual(set(json.loads(self.objects.get(keys.SHARED_IDS).data)["cards"]), {"a", "b"})
        self.build(theirs, "u2", "change")   # and the other user's next build starts from their own new prices
        self.assertEqual(theirs.seen[-1], {"mine": 201, "theirs": 205, "both": 205})

    def test_a_save_that_loses_a_race_is_merged_again_and_never_fails_the_build(self):
        real, races = self.objects.put, []
        def put(key, data, ctype, if_match=None, if_absent=False):
            if key == keys.SHARED_CACHE and len(races) < self.lose:
                races.append(key)
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                    body = json.dumps(self.prices(**{f"other{len(races)}": 300})).encode()
                    info = tarfile.TarInfo("justtcg_prices.json")
                    info.size, info.mtime = len(body), 300
                    tar.addfile(info, io.BytesIO(body))
                real(key, buf.getvalue(), ctype)
            return real(key, data, ctype, if_match=if_match, if_absent=if_absent)
        self.objects.put = put
        self.addCleanup(setattr, lookups.save, "__defaults__", lookups.save.__defaults__)
        lookups.save.__defaults__ = (lambda s: None,)
        self.lose = 2
        self.build(self.another_builder("a", self.prices(mine=400)), "u1")
        self.assertEqual(self.shared_prices(), {"mine": 400, "other1": 300, "other2": 300})
        self.lose, out = 10 ** 6, io.StringIO()
        with contextlib.redirect_stdout(out):
            self.build(self.another_builder("b", self.prices(mine=500)), "u1")   # every try loses: the page is still saved
        self.assertIn("shared lookups not saved", out.getvalue())
        self.assertEqual(self.table.build_status("u1")["state"], "idle")

    def test_an_older_copy_of_a_shared_file_never_replaces_a_newer_one(self):
        def packed(name, body, mtime):
            d = tempfile.mkdtemp(dir=self.tmp.name)
            with open(os.path.join(d, name), "w") as f:
                f.write(body)
            os.utime(os.path.join(d, name), (mtime, mtime))
            return lookups.pack(d)
        here = tempfile.mkdtemp(dir=self.tmp.name)
        path = os.path.join(here, "dex_en_mep.json")
        for body, mtime, want in (("first", 1000, "first"), ("older", 900, "first"), ("newer", 1100, "newer")):
            lookups.unpack(packed("dex_en_mep.json", body, mtime), here, merge=True)
            with open(path) as f:
                self.assertEqual(f.read(), want)
        self.assertEqual(os.path.getmtime(path), 1100)
        lookups.unpack(packed("images.json", "{}", 2000), here, merge=True)
        self.assertEqual(os.listdir(here), ["dex_en_mep.json"])   # a user's own files are never taken from the shared cache

    def test_merged_ids_keep_hand_pinned_ones_and_drop_misses_since_found(self):
        a = {"cards": {"pinned": {"id": "1", "source": "manual", "at": 1}, "moved": {"id": "2", "at": 1}}, "misses": {"found": {"at": 9}, "gone": {"at": 9}}}
        b = {"cards": {"pinned": {"id": "9", "source": "tcgdex", "at": 5}, "moved": {"id": "3", "at": 5}, "found": {"id": "4", "at": 2}}, "misses": {}}
        for x, y in ((a, b), (b, a)):
            out = json.loads(lookups.merge_ids(json.dumps(x).encode(), json.dumps(y).encode()))
            self.assertEqual({k: v["id"] for k, v in out["cards"].items()}, {"pinned": "1", "moved": "3", "found": "4"})
            self.assertEqual(set(out["misses"]), {"gone"})
        self.assertEqual(set(json.loads(lookups.merge_ids(json.dumps(a).encode(), b""))["cards"]), {"pinned", "moved"})
        self.assertEqual(set(json.loads(lookups.merge_ids(json.dumps(a).encode(), b"not json"))["cards"]), {"pinned", "moved"})

    def test_a_failed_build_reports_its_last_line_and_keeps_the_old_page(self):
        self.objects.put(keys.view("u1"), b"old page", "text/javascript")
        self.builder.run = FakeBuild(self.root, code=1, out="12 rows\nTraceback...\nValueError: bad row\n")
        [r] = self.start("u1", "full")
        self.assertEqual((r["ok"], r["message"]), (False, "ValueError: bad row"))
        self.assertEqual(self.objects.get(keys.view("u1")).data, b"old page")
        self.assertEqual(self.table.build_status("u1")["ok"], False)

    def test_pending_prices_are_reported(self):
        self.builder.run = FakeBuild(self.root, out="pricing: 4 row(s) wait on a price\n")
        self.assertEqual(self.start("u1", "change")[0]["pending"], 4)

    def test_changes_queued_during_a_build_run_in_the_same_invocation(self):
        self.table.build_try_start("u1", "change", 0, 1200)
        self.table.build_queue_again("u1", "full")
        results = self.builder.handle("u1", "change")
        self.assertEqual([r["mode"] for r in results], ["change", "full"])

    def test_a_crash_is_a_failed_build_not_a_stuck_one(self):
        def crash(*a, **kw):
            raise OSError("disk full")
        self.builder.run = crash
        with contextlib.redirect_stderr(io.StringIO()):
            [r] = self.start("u1", "change")
        self.assertFalse(r["ok"])
        self.assertEqual(self.table.build_status("u1")["state"], "idle")

    def test_refuses_a_malformed_user_id(self):
        with self.assertRaises(ValueError):
            self.builder.handle("../u1", "full")


class ImageFillJob(unittest.TestCase):
    """An upload's image fill: "images" builds under the build lock until every image-less card is checked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "vb")
        self.clock, self.table, self.objects = Clock(), MemoryTable(), MemoryObjects()
        self.invoked, self.left = [], 1e9
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")

    def builder(self, lefts, need=20):
        self.run = FakeBuild(self.root, lefts=lefts, need=need)
        return Builder(Settings(), self.table, self.objects, MemorySecrets({}), root=self.root, run=self.run, clock=self.clock,
                       invoke_self=self.invoked.append)

    def upload(self, b, job="job-1"):
        self.table.fill_start("u1", job, int(self.clock()))
        self.table.build_try_start("u1", "full", int(self.clock()), 1200)
        return b.handle("u1", "full", lambda: self.left)

    def modes(self):
        return ["images" if "--skip-failed-for" in c.args else "change" if "--price-new-only" in c.args else "full" for c in self.run.calls]

    def test_an_upload_keeps_looking_until_every_card_is_checked(self):
        b = self.builder([16, 8, 0])
        self.upload(b)
        self.assertEqual(self.modes(), ["full", "images", "images"])
        args = self.run.calls[1].args
        self.assertEqual(args[args.index("--max-justtcg-requests") + 1], "0")   # no price requests
        self.assertNotIn("--max-pc-photos", args)
        f = self.table.fill_get("u1")
        self.assertEqual((f["state"], f["need"], f["checked"], f["found"], f["chunks"]), ("done", 20, 20, 20, 2))
        self.assertEqual(self.table.build_status("u1")["state"], "idle")
        self.assertEqual(self.invoked, [])

    def test_near_the_timeout_it_hands_over_to_a_new_invocation(self):
        b = self.builder([16, 8, 0])
        self.left = 100
        self.upload(b)
        self.assertEqual(self.modes(), ["full"])
        self.assertEqual(self.invoked, [{"sub": "u1", "mode": ""}])
        self.assertEqual(self.table.fill_get("u1")["rounds"], 2)
        self.left = 1e9
        b.handle("u1", "", lambda: self.left)    # the continuation
        self.assertEqual(self.modes(), ["full", "images", "images"])
        self.assertEqual(self.table.fill_get("u1")["state"], "done")

    def test_stops_after_the_round_limit(self):
        b = self.builder([8, 7, 6])
        self.left = 100
        self.upload(b)
        for _ in range(5):
            b.handle("u1", "", lambda: self.left)
        f = self.table.fill_get("u1")
        self.assertEqual((f["state"], f["reason"], f["rounds"]), ("stopped", "limit", 4))
        self.assertEqual(len(self.invoked), 3)

    def test_stops_when_a_build_makes_no_progress(self):
        b = self.builder([8, 6, 6], need=10)
        self.upload(b)
        f = self.table.fill_get("u1")
        self.assertEqual((f["state"], f["reason"], f["checked"]), ("stopped", "no progress", 4))
        self.assertEqual(self.modes(), ["full", "images"])

    def test_waits_while_another_invocation_holds_the_build_lock(self):
        b = self.builder([8, 0])
        self.table.fill_start("u1", "job-1", int(self.clock()))
        self.table.build_try_start("u1", "change", int(self.clock()), 1200)   # someone else is building
        self.assertEqual(b.handle("u1", "", lambda: self.left), [])
        self.assertEqual(self.table.fill_get("u1")["state"], "running")

    def test_a_card_change_during_the_fill_runs_first(self):
        b = self.builder([16, 8, 0])
        real = b.build_once

        def once(sub, mode):
            r = real(sub, mode)
            if mode == "images" and "change" not in self.modes():
                self.table.build_queue_again(sub, "change")
            return r
        b.build_once = once
        self.upload(b)
        self.assertEqual(self.modes(), ["full", "images", "change", "images"])
        self.assertEqual(self.table.fill_get("u1")["state"], "done")

    def test_refresh_without_an_upload_starts_no_fill(self):
        b = self.builder([5])
        self.table.build_try_start("u1", "full", int(self.clock()), 1200)
        b.handle("u1", "full", lambda: self.left)
        self.assertEqual(self.modes(), ["full"])
        self.assertEqual(self.table.fill_get("u1"), {})

    def test_a_failed_build_ends_the_fill(self):
        self.run = FakeBuild(self.root, code=1, out="Traceback\n")
        b = Builder(Settings(), self.table, self.objects, MemorySecrets({}), root=self.root, run=self.run, clock=self.clock)
        self.upload(b)
        self.assertEqual((self.table.fill_get("u1")["state"], len(self.run.calls)), ("stopped", 1))

    def test_a_newer_upload_replaces_the_job(self):
        self.table.fill_start("u1", "old", 0)
        self.table.fill_start("u1", "new", 1)
        self.assertFalse(self.table.fill_update("u1", "old", {"state": "done"}))
        self.assertEqual(self.table.fill_get("u1")["state"], "running")

    def test_status_shows_progress_and_a_stalled_fill(self):
        builds = Builds(self.table, RecordingInvoker(), self.clock)
        self.assertIsNone(builds.status("u1")["images"])
        self.table.fill_start("u1", "job-1", int(self.clock()))
        self.table.fill_update("u1", "job-1", {"need": 52, "checked": 30, "found": 21})
        img = builds.status("u1")["images"]
        self.assertEqual((img["state"], img["need"], img["checked"], img["found"]), ("running", 52, 30, 21))
        self.clock.t += 21 * 60
        self.assertEqual(builds.status("u1")["images"]["state"], "paused")

    def test_a_refresh_waiting_behind_an_image_build_shows_as_queued(self):
        builds = Builds(self.table, RecordingInvoker(), self.clock)
        self.table.build_try_start("u1", "images", int(self.clock()), 1200)
        self.assertEqual(builds.status("u1")["queued"], False)
        builds.request("u1", "full")
        s = builds.status("u1")
        self.assertEqual((s["state"], s["mode"], s["queued"]), ("running", "images", True))


class Storage(unittest.TestCase):
    def test_conditional_puts(self):
        o = MemoryObjects()
        etag = o.put("k", b"1", "text/plain", if_absent=True)
        with self.assertRaises(Conflict):
            o.put("k", b"2", "text/plain", if_absent=True)
        with self.assertRaises(Conflict):
            o.put("k", b"2", "text/plain", if_match="stale")
        o.put("k", b"2", "text/plain", if_match=etag)
        self.assertEqual(o.get("k").data, b"2")

    def test_settings_from_env(self):
        s = Settings.from_env({"USER_POOL_CLIENT_ID": "c", "REFRESH_DAILY_LIMIT": "5", "REQUEST_DAILY_LIMIT": ""})
        self.assertEqual((s.client_id, s.refresh_daily_limit, s.request_daily_limit), ("c", 5, 65))


try:
    import botocore.exceptions
    from vb_hosted import aws
except ImportError:   # boto3 isn't needed for anything else; `uv run` installs it (dev group)
    aws = None


@unittest.skipIf(aws is None, "boto3 not installed")
class S3MissingKeys(unittest.TestCase):
    def objects(self, error_code):
        class Client:
            def _fail(self, op):
                raise botocore.exceptions.ClientError({"Error": {"Code": error_code, "Message": "x"}}, op)

            def get_object(self, **kw):
                self._fail("GetObject")

            def head_object(self, **kw):
                self._fail("HeadObject")
        o = object.__new__(aws.S3Objects)
        o.bucket, o.s3 = "bucket", Client()
        return o

    def test_a_missing_key_reads_as_nothing(self):
        self.assertIsNone(self.objects("NoSuchKey").get("users/u/collection.csv"))
        self.assertFalse(self.objects("404").exists("users/u/collection.csv"))
        self.assertFalse(self.objects("NotFound").exists("users/u/collection.csv"))

    def test_access_denied_is_not_mistaken_for_missing(self):
        for code in ("AccessDenied", "403"):
            with self.assertRaises(botocore.exceptions.ClientError):
                self.objects(code).get("users/u/collection.csv")
            with self.assertRaises(botocore.exceptions.ClientError):
                self.objects(code).exists("users/u/collection.csv")




class FriendsBinders(unittest.TestCase):
    def setUp(self):
        self.table = MemoryTable()
        self.objects = MemoryObjects()
        self.clock = Clock()
        self.directory = MemoryDirectory([
            {"username": "u-alice", "sub": "sub-alice", "email": "alice@example.test", "name": "Alice Trainer", "status": "CONFIRMED", "enabled": True, "groups": ["USER"]},
            {"username": "u-bob", "sub": "sub-bob", "email": "bob@example.test", "name": "", "status": "CONFIRMED", "enabled": True, "groups": ["ADMIN"]},
            {"username": "u-off", "sub": "sub-off", "email": "off@example.test", "name": "Disabled User", "status": "CONFIRMED", "enabled": False, "groups": ["USER"]},
            {"username": "u-nogrp", "sub": "sub-nogrp", "email": "nogrp@example.test", "name": "No Group", "status": "CONFIRMED", "enabled": True, "groups": []},
        ])
        self.app = App(Settings("t", "b", "p", CLIENT, "fn"), self.table, self.objects, self.directory, RecordingInvoker(), self.clock)

    def call(self, method, path, body=None, sub="sub-bob", groups="[ADMIN]"):
        r = self.app.handle(event(method, path, body=body, sub=sub, groups=groups))
        return r["statusCode"], json.loads(r["body"])

    def put_view(self, sub, entries, sets=None, generated="2026-12-20 08:00 UTC"):
        payload = {"generated": generated, "sets": sets or [{"key": "Pokemon Base Set", "name": "Base Set"}], "entries": entries}
        raw = ("// Generated\nwindow.BINDER_DATA = " + json.dumps(payload) + ";\n").encode("utf-8")
        self.objects.put(keys.view(sub), raw, "application/javascript")

    def sample_entry(self, key="100|Raw|0", pc_id="100", name="Charizard", cents=50000, img="https://img.test/zard.png", number="4"):
        return {
            "key": key, "pcId": pc_id, "product": f"{name} #{number}", "console": "Pokemon Base Set",
            "name": name, "variant": "Holo", "number": number, "grade": "Raw", "graded": False,
            "condition": "Near Mint", "notes": "secret purchase note", "folder": "vault",
            "qty": 2, "unitCents": cents, "valueCents": cents * 2, "costCents": 12345,
            "dateEntered": "2026-01-01",
            "images": [{"img": img, "thumb": img, "source": "db"}],
            "species": [6],
            "price": {"cond": "NM", "state": "priced", "cents": cents},
            "match": {"rarity": "Holo Rare"},
        }

    def test_default_private_and_toggle_share_on_off(self):
        self.put_view("sub-alice", [self.sample_entry()])
        st, _ = self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Private Default", "layout": 3, "pages": [[{"k": "100|Raw|0"}]]},
            {"id": "b2", "name": "Explicit False", "layout": 3, "shared": False, "pages": [[{"k": "100|Raw|0"}]]},
            {"id": "b3", "name": "Bad String", "layout": 3, "shared": "true", "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")
        self.assertEqual(st, 200)

        st, body = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual((st, body["binders"]), (200, []))

        # Toggle b1 to shared=True (sharePrices defaults to False)
        st, _ = self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Shared Zards", "layout": 3, "shared": True, "pages": [[{"k": "100|Raw|0"}, {"dex": 133}, None]]},
            {"id": "b2", "name": "Still Private", "layout": 3, "shared": False, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")
        self.assertEqual(st, 200)

        st, body = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual(len(body["binders"]), 1)
        b = body["binders"][0]
        self.assertEqual((b["ownerName"], b["ownerEmail"], b["name"]), ("Alice Trainer", "alice@example.test", "Shared Zards"))
        self.assertEqual((b["cardCount"], b["placeholderCount"], b["sharePrices"]), (1, 1, False))
        self.assertNotIn("valueCents", b)
        self.assertNotIn("sub-alice", json.dumps(body))

        st, _ = self.call("GET", f"/api/friends/binders/{b['ownerId']}/b2", sub="sub-bob")
        self.assertEqual(st, 404)

        # Unsharing b1 immediately removes it from list and detail
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Shared Zards", "layout": 3, "shared": False, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")
        st, body = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual((st, body["binders"]), (200, []))
        st, _ = self.call("GET", f"/api/friends/binders/{b['ownerId']}/b1", sub="sub-bob")
        self.assertEqual(st, 404)

    def test_share_prices_false_strips_all_prices_and_true_includes_market_prices_only(self):
        self.put_view("sub-alice", [self.sample_entry(cents=50000)])
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "No Prices", "layout": 3, "shared": True, "sharePrices": False, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")

        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual(st, 200)
        oid = listed["binders"][0]["ownerId"]
        self.assertFalse(listed["binders"][0]["sharePrices"])
        self.assertNotIn("valueCents", listed["binders"][0])

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/b1", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertFalse(detail["binder"]["sharePrices"])
        self.assertNotIn("valueCents", detail["binder"])
        card = detail["binder"]["pages"][0][0]["card"]
        for forbidden in ("unitCents", "valueCents", "price", "costCents", "notes", "folder", "dateEntered"):
            self.assertNotIn(forbidden, card)

        # Opt in to sharePrices=True -> market prices included, private fields still stripped
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "With Prices", "layout": 3, "shared": True, "sharePrices": True, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")

        st, listed2 = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual((st, listed2["binders"][0]["sharePrices"], listed2["binders"][0]["valueCents"]), (200, True, 50000))
        st, detail2 = self.call("GET", f"/api/friends/binders/{oid}/b1", sub="sub-bob")
        self.assertEqual((st, detail2["binder"]["sharePrices"], detail2["binder"]["valueCents"]), (200, True, 50000))
        card2 = detail2["binder"]["pages"][0][0]["card"]
        self.assertEqual((card2["unitCents"], card2["valueCents"], card2["price"]["cents"]), (50000, 100000, 50000))
        for private_field in ("costCents", "notes", "folder", "dateEntered"):
            self.assertNotIn(private_field, card2)

    def test_shared_cards_carry_what_the_friends_tab_filters_by(self):
        fire = {**self.sample_entry(), "types": ["Fire"], "category": "Pokemon"}
        item = {**self.sample_entry(key="200|Raw|0", pc_id="200", name="Potion", number="94"), "types": [], "category": "Trainer"}
        old = self.sample_entry(key="300|Raw|0", pc_id="300", name="Blastoise", number="2")   # a page built without types
        self.put_view("sub-alice", [fire, item, old])
        pages = [[{"k": "200|Raw|0"}, None, {"k": "100|Raw|0"}, {"k": "300|Raw|0"}]]
        from vb_hosted import friends as friends_mod
        oid = friends_mod.owner_id("sub-alice")
        for prices in (False, True):
            self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
                {"id": "b1", "name": "Mixed", "layout": 3, "shared": True, "sharePrices": prices, "pages": pages},
            ], "allCards": {"shared": True, "sharePrices": prices}}}, sub="sub-alice", groups="[USER]")
            for bid in ("b1", "__all__"):
                st, detail = self.call("GET", f"/api/friends/binders/{oid}/{bid}", sub="sub-bob")
                cards = {s["card"]["name"]: s["card"] for pg in detail["binder"]["pages"] for s in pg if s}
                self.assertEqual((st, set(cards)), (200, {"Charizard", "Potion", "Blastoise"}))
                self.assertEqual({n: (c["types"], c["category"]) for n, c in cards.items()},
                                 {"Charizard": (["Fire"], "Pokemon"), "Potion": ([], "Trainer"), "Blastoise": ([], "")})
                self.assertEqual({(c["console"], c["setName"], c["rarity"], c["graded"]) for c in cards.values()},
                                 {("Pokemon Base Set", "Base Set", "Holo Rare", False)})
                for c in cards.values():   # Near Mint, LP, ... comes with the price, so it isn't there to filter by without it
                    self.assertEqual("price" in c, prices)
                    self.assertEqual((c.get("price") or {}).get("cond"), "NM" if prices else None)

    def test_live_updates_and_data_isolation(self):
        secret_card = self.sample_entry(key="999|Raw|0", pc_id="999", name="Secret Unshared Card", cents=99999)
        self.put_view("sub-alice", [self.sample_entry(cents=50000), secret_card])
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Fire Binder", "layout": 3, "shared": True, "sharePrices": True, "pages": [[{"k": "100|Raw|0"}, {"dex": 6}, None]]},
        ]}}, sub="sub-alice", groups="[USER]")

        _, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        oid = listed["binders"][0]["ownerId"]

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/b1", sub="sub-bob")
        self.assertEqual(st, 200)
        raw_json = json.dumps(detail)
        self.assertNotIn("Secret Unshared Card", raw_json)
        self.assertNotIn("costCents", raw_json)
        self.assertNotIn("secret purchase note", raw_json)
        self.assertNotIn("sub-alice", raw_json)
        card = detail["binder"]["pages"][0][0]["card"]
        self.assertEqual((card["name"], card["unitCents"], card["setName"]), ("Charizard", 50000, "Base Set"))
        self.assertEqual(detail["binder"]["pages"][0][1], {"dex": 6})

        # Owner updates binder name/layout AND card price in S3 -> friend sees live updates immediately
        self.put_view("sub-alice", [self.sample_entry(cents=75000), secret_card])
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Updated Fire Binder", "layout": 4, "shared": True, "sharePrices": True, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")

        st, detail2 = self.call("GET", f"/api/friends/binders/{oid}/b1", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual((detail2["binder"]["name"], detail2["binder"]["layout"], detail2["binder"]["valueCents"]),
                         ("Updated Fire Binder", 4, 75000))
        self.assertEqual(len(detail2["binder"]["pages"][0]), 16)

    def test_shareable_all_cards_default_binder(self):
        c1 = self.sample_entry(key="100|Raw|0", pc_id="100", name="Charizard", cents=50000, number="4")
        c2 = self.sample_entry(key="200|Raw|0", pc_id="200", name="Blastoise", cents=20000, number="2")
        self.put_view("sub-alice", [c1, c2])
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": None, "binders": []}}, sub="sub-alice", groups="[USER]")

        # Private by default
        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual((st, listed["binders"]), (200, []))
        from vb_hosted import friends as friends_mod
        oid = friends_mod.owner_id("sub-alice")
        st, _ = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual(st, 404)

        # Share All Cards without prices
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "allCards": {"shared": True, "sharePrices": False},
        }}, sub="sub-alice", groups="[USER]")

        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual(len(listed["binders"]), 1)
        b = listed["binders"][0]
        self.assertEqual((b["id"], b["name"], b["cardCount"], b["sharePrices"], b["isAllCards"]),
                         ("__all__", "All cards", 2, False, True))
        self.assertNotIn("valueCents", b)

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual((detail["binder"]["id"], detail["binder"]["layout"], detail["binder"]["cardCount"], detail["binder"]["sharePrices"]),
                         ("__all__", 4, 2, False))
        self.assertNotIn("valueCents", detail["binder"])
        self.assertNotIn("unitCents", detail["binder"]["pages"][0][0]["card"])

        # Share All Cards with prices + live collection update (3rd card added)
        c3 = self.sample_entry(key="300|Raw|0", pc_id="300", name="Venusaur", cents=30000, number="15")
        self.put_view("sub-alice", [c1, c2, c3])
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "allCards": {"shared": True, "sharePrices": True},
        }}, sub="sub-alice", groups="[USER]")

        st, detail2 = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual((detail2["binder"]["cardCount"], detail2["binder"]["sharePrices"], detail2["binder"]["valueCents"]),
                         (3, True, 200000))   # qty=2 each: (50k + 20k + 30k) * 2
        self.assertEqual(detail2["binder"]["pages"][0][0]["card"]["name"], "Charizard")
        self.assertNotIn("costCents", json.dumps(detail2))
        self.assertNotIn("secret purchase note", json.dumps(detail2))

        # Non-GET on __all__ returns 405
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            st_m, _ = self.call(method, f"/api/friends/binders/{oid}/__all__", {"name": "Nope"}, sub="sub-bob")
            self.assertEqual(st_m, 405, method)

        # Unsharing All Cards hides it immediately
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "allCards": {"shared": False, "sharePrices": False},
        }}, sub="sub-alice", groups="[USER]")
        st, _ = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual(st, 404)

    def test_wishlist_save_dedupe_validation_and_zero_rebuild(self):
        before_builds = len(self.app.builds.invoker.calls)
        st, out = self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "wishlist": {
                "shared": False,
                "sharePrices": True,   # cleared when shared is False
                "items": [
                    {"id": "base1-4", "name": "Charizard", "setId": "base1", "setName": "Base Set", "number": "4",
                     "image": "https://assets.tcgdex.net/en/base/base1/4/low.webp", "printing": "", "tcgplayerId": "42382"},
                    {"id": "base1-4", "name": "Charizard dup", "setId": "base1", "setName": "Base Set", "number": "4",
                     "image": "https://assets.tcgdex.net/en/base/base1/4/low.webp", "printing": ""},
                    {"id": "base1-4", "name": "Charizard", "setId": "base1", "setName": "Base Set", "number": "4",
                     "image": "javascript:alert(1)", "printing": "Shadowless Holo"},
                    {"id": "", "name": "Missing id"},
                ],
            },
        }}, sub="sub-alice", groups="[USER]")
        self.assertEqual((st, out), (200, {"saved": True}))
        self.assertEqual(len(self.app.builds.invoker.calls), before_builds)

        st, got = self.call("GET", "/api/binders", sub="sub-alice", groups="[USER]")
        self.assertEqual(st, 200)
        wl = got["store"]["wishlist"]
        self.assertEqual((wl["shared"], wl["sharePrices"]), (False, False))
        self.assertEqual(len(wl["items"]), 2)
        self.assertEqual((wl["items"][0]["id"], wl["items"][0]["tcgplayerId"]), ("base1-4", "42382"))
        self.assertEqual((wl["items"][1]["printing"], wl["items"][1]["image"]), ("Shadowless Holo", ""))

        # Invalid wishlist shape -> 400
        st_bad, _ = self.call("PUT", "/api/binders", {"store": {"binders": [], "wishlist": "nope"}}, sub="sub-alice", groups="[USER]")
        self.assertEqual(st_bad, 400)
        # Over limit -> 400
        too_many = [{"id": f"c-{i}", "name": f"Card {i}"} for i in range(1001)]
        st_over, _ = self.call("PUT", "/api/binders", {"store": {"binders": [], "wishlist": {"items": too_many}}}, sub="sub-alice", groups="[USER]")
        self.assertEqual(st_over, 400)

    def test_shareable_wishlist_binder_and_public_card_id(self):
        from vb_hosted import friends as friends_mod
        oid = friends_mod.owner_id("sub-alice")

        # Private by default (even with no collection view uploaded)
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "wishlist": {
                "shared": False, "sharePrices": False,
                "items": [{"id": "base1-4", "name": "Charizard", "setId": "base1", "setName": "Base Set",
                           "number": "4", "image": "https://assets.tcgdex.net/en/base/base1/4/low.webp", "tcgplayerId": "42382"}],
            },
        }}, sub="sub-alice", groups="[USER]")
        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual((st, listed["binders"]), (200, []))
        st, _ = self.call("GET", f"/api/friends/binders/{oid}/__wishlist__", sub="sub-bob")
        self.assertEqual(st, 404)

        # Share wishlist without prices (works even with no S3 collection view)
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "wishlist": {
                "shared": True, "sharePrices": False,
                "items": [{"id": "base1-4", "name": "Charizard", "setId": "base1", "setName": "Base Set",
                           "number": "4", "image": "https://assets.tcgdex.net/en/base/base1/4/low.webp", "tcgplayerId": "42382"}],
            },
        }}, sub="sub-alice", groups="[USER]")
        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual(len(listed["binders"]), 1)
        b = listed["binders"][0]
        self.assertEqual((b["id"], b["name"], b["cardCount"], b["sharePrices"], b["isWishlist"]),
                         ("__wishlist__", "Wishlist", 1, False, True))
        self.assertNotIn("valueCents", b)

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/__wishlist__", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertEqual((detail["binder"]["id"], detail["binder"]["isWishlist"], detail["binder"]["sharePrices"], detail["binder"]["cardCount"]),
                         ("__wishlist__", True, False, 1))
        self.assertEqual(detail["binder"]["items"][0]["id"], "base1-4")
        self.assertEqual(detail["binder"]["items"][0]["tcgplayerId"], "42382")

        # Share wishlist with prices enabled
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "wishlist": {
                "shared": True, "sharePrices": True,
                "items": [{"id": "base1-4", "name": "Charizard", "setId": "base1", "setName": "Base Set", "number": "4"}],
            },
        }}, sub="sub-alice", groups="[USER]")
        st, detail2 = self.call("GET", f"/api/friends/binders/{oid}/__wishlist__", sub="sub-bob")
        self.assertEqual((st, detail2["binder"]["sharePrices"]), (200, True))

        # Non-GET on __wishlist__ returns 405
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            st_m, _ = self.call(method, f"/api/friends/binders/{oid}/__wishlist__", {"name": "Nope"}, sub="sub-bob")
            self.assertEqual(st_m, 405, method)

        # Unsharing hides it immediately
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "wishlist": {"shared": False, "sharePrices": False, "items": []},
        }}, sub="sub-alice", groups="[USER]")
        st, _ = self.call("GET", f"/api/friends/binders/{oid}/__wishlist__", sub="sub-bob")
        self.assertEqual(st, 404)

        # Regular shared binder cards expose cardId and setId for 1-click Add to wishlist
        c1 = self.sample_entry(key="100|Raw|0", pc_id="100", name="Charizard", cents=50000, number="4")
        c1["match"] = {"id": "base1-4", "set": "base1", "rarity": "Rare Holo"}
        self.put_view("sub-alice", [c1])
        self.call("PUT", "/api/binders", {"store": {
            "version": 1, "active": None, "binders": [],
            "allCards": {"shared": True, "sharePrices": False},
        }}, sub="sub-alice", groups="[USER]")
        st, ac = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual(st, 200)
        card = ac["binder"]["pages"][0][0]["card"]
        self.assertEqual((card["cardId"], card["setId"]), ("base1-4", "base1"))

    def test_excludes_self_disabled_and_groupless_and_falls_back_to_email(self):
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "bb", "binders": [
            {"id": "bb", "name": "Bob Binder", "layout": 3, "shared": True, "pages": [[]]},
        ]}}, sub="sub-bob", groups="[ADMIN]")
        self.table.put_binders("sub-off", json.dumps({"binders": [{"id": "o1", "name": "Off", "layout": 3, "shared": True, "pages": [[]]}]}), 1)
        self.table.put_binders("sub-nogrp", json.dumps({"binders": [{"id": "n1", "name": "NoGrp", "layout": 3, "shared": True, "pages": [[]]}]}), 1)

        st, bob_view = self.call("GET", "/api/friends/binders", sub="sub-bob", groups="[ADMIN]")
        self.assertEqual(st, 200)
        self.assertEqual([(b["name"], b["mine"]) for b in bob_view["binders"]], [("Bob Binder", True)])

        st, alice_view = self.call("GET", "/api/friends/binders", sub="sub-alice", groups="[USER]")
        self.assertEqual(st, 200)
        self.assertEqual(len(alice_view["binders"]), 1)
        self.assertEqual((alice_view["binders"][0]["ownerName"], alice_view["binders"][0]["ownerEmail"], alice_view["binders"][0]["mine"]),
                         ("bob@example.test", "bob@example.test", False))

    def test_own_shared_binders_are_listed_and_previewable(self):
        self.put_view("sub-alice", [self.sample_entry(cents=50000)])
        self.put_view("sub-bob", [self.sample_entry(name="Blastoise", cents=20000)])
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Alice Shared", "layout": 3, "shared": True, "pages": [[{"k": "100|Raw|0"}]]},
        ]}}, sub="sub-alice", groups="[USER]")
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "m1", "binders": [
            {"id": "m1", "name": "Bob Priced", "layout": 3, "shared": True, "sharePrices": True, "pages": [[{"k": "100|Raw|0"}]]},
            {"id": "m2", "name": "Bob Private", "layout": 3, "shared": False, "pages": [[{"k": "100|Raw|0"}]]},
            {"id": "m3", "name": "Bob NoPrices", "layout": 3, "shared": True, "pages": [[{"k": "100|Raw|0"}]]},
        ], "allCards": {"shared": True, "sharePrices": False}}}, sub="sub-bob")

        st, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        self.assertEqual(st, 200)
        mine = {b["id"]: b for b in listed["binders"] if b["mine"]}
        self.assertEqual(set(mine), {"__all__", "m1", "m3"})
        self.assertEqual([b["id"] for b in listed["binders"] if not b["mine"]], ["b1"])
        self.assertEqual((mine["m1"]["valueCents"], mine["m1"]["ownerName"]), (20000, "bob@example.test"))
        self.assertNotIn("valueCents", mine["m3"])
        self.assertNotIn("sub-bob", json.dumps(listed))

        oid = mine["m1"]["ownerId"]
        st, detail = self.call("GET", f"/api/friends/binders/{oid}/m1", sub="sub-bob")
        self.assertEqual((st, detail["mine"], detail["binder"]["name"], detail["binder"]["valueCents"]), (200, True, "Bob Priced", 20000))
        self.assertEqual(detail["binder"]["pages"][0][0]["card"]["unitCents"], 20000)

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/m3", sub="sub-bob")
        self.assertEqual(st, 200)
        self.assertNotIn("unitCents", detail["binder"]["pages"][0][0]["card"])
        self.assertNotIn("costCents", json.dumps(detail))

        st, detail = self.call("GET", f"/api/friends/binders/{oid}/__all__", sub="sub-bob")
        self.assertEqual((st, detail["mine"], detail["binder"]["isAllCards"], detail["binder"]["cardCount"]), (200, True, True, 1))

        st, _ = self.call("GET", f"/api/friends/binders/{oid}/m2", sub="sub-bob")
        self.assertEqual(st, 404)
        st, alice_detail = self.call("GET", f"/api/friends/binders/{oid}/m1", sub="sub-alice", groups="[USER]")
        self.assertEqual((st, alice_detail["mine"]), (200, False))

    def test_friends_endpoints_are_strictly_read_only_and_own_writes_are_isolated(self):
        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Alice Original", "layout": 3, "shared": True, "pages": [[]]},
        ]}}, sub="sub-alice", groups="[USER]")
        _, listed = self.call("GET", "/api/friends/binders", sub="sub-bob")
        oid = listed["binders"][0]["ownerId"]

        for method in ("POST", "PUT", "PATCH", "DELETE"):
            st1, _ = self.call(method, "/api/friends/binders", {"store": {"binders": []}}, sub="sub-bob")
            st2, _ = self.call(method, f"/api/friends/binders/{oid}/b1", {"name": "Hacked"}, sub="sub-bob")
            self.assertEqual(st1, 405, method)
            self.assertEqual(st2, 405, method)

        self.call("PUT", "/api/binders", {"store": {"version": 1, "active": "b1", "binders": [
            {"id": "b1", "name": "Bob Own", "layout": 3, "shared": False, "pages": [[]]},
        ]}}, sub="sub-bob")
        st, alice_after = self.call("GET", "/api/binders", sub="sub-alice", groups="[USER]")
        self.assertEqual(st, 200)
        self.assertEqual(alice_after["store"]["binders"][0]["name"], "Alice Original")


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(aws is None, "boto3 not installed")
class DynamoFill(unittest.TestCase):
    def test_fill_update_only_touches_the_current_job(self):
        calls = []

        class Table:
            def update_item(self, **kw):
                calls.append(kw)
                if kw["ExpressionAttributeValues"][":job"] != "job-1":
                    raise botocore.exceptions.ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "UpdateItem")
                return {}
        t = object.__new__(aws.DynamoTable)
        t.t = Table()
        self.assertTrue(t.fill_update("u1", "job-1", {"state": "done", "checked": 52}))
        self.assertFalse(t.fill_update("u1", "job-0", {"state": "done"}))
        kw = calls[0]
        self.assertEqual(kw["Key"], {"PK": "USER#u1", "SK": "FILL"})
        self.assertEqual(kw["UpdateExpression"], "SET #state = :v0, #checked = :v1")
        self.assertEqual(kw["ConditionExpression"], "#job = :job")
        self.assertEqual(set(kw["ExpressionAttributeNames"]), {"#state", "#checked", "#job"})
