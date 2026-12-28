"""Tests for trades between friends (hosted/vb_hosted/trades.py): offers, counters, answers, handing over, and moving
the cards between two collection CSVs. In-memory storage only: no AWS, no network, made-up people and cards.

Run:  python3 -m unittest discover -s tests -v
"""
import csv
import io
import json
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hosted"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from vb_hosted import friends, keys  # noqa: E402
from vb_hosted.api import App  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import Conflict, MemoryDirectory, MemoryObjects, MemoryTable, RecordingInvoker  # noqa: E402
from test_hosted import CLIENT, DAY, Clock, event  # noqa: E402
from manage import COLUMNS, row_keys  # noqa: E402


def row(pc_id, product, console, cents, qty=1, notes="", folder="", date="2026-01-01", cost="0", grader="", cond="Normal wear", cert=""):
    return {"id": pc_id, "product-name": product, "console-name": console, "price-in-pennies": str(cents * qty), "include-string": "Ungraded",
            "condition-string": cond, "condition-id": "1", "sku": "", "notes": notes, "cost-basis-in-pennies": cost, "quantity": str(qty),
            "date-entered": date, "date-purchased": "", "grading-company": grader, "grading-cert-id": cert, "folder": folder}


ALICE = [row("100", "Charizard #4", "Pokemon Base Set", 50000, qty=2, notes="LP - corner whitening", folder="vault", cost="4000"),
         row("101", "Blastoise #2", "Pokemon Base Set", 22793),
         row("102", "Mewtwo #10", "Pokemon Base Set", 3000, grader="PSA", cond="9", cert="12345678")]
BOB = [row("200", "Pikachu ex #238", "Pokemon Surging Sparks", 20601),
       row("201", "Mew ex #152", "Pokemon 30th Celebration", 6545, notes="secret: paid 40")]


def to_csv(rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def read_csv(objects, sub):
    return list(csv.DictReader(io.StringIO(objects.get(keys.collection(sub)).data.decode())))


def entries_for(rows):
    """What build.py makes of these rows: one entry per row, keyed by the row key, priced per card."""
    out = []
    for r, k in zip(rows, row_keys(rows)):
        qty, name, number = int(r["quantity"]), r["product-name"].split(" #")[0], r["product-name"].split("#")[-1]
        wear = {"LP - corner whitening": "LP"}.get(r["notes"], "NM")
        unit = int(r["price-in-pennies"]) // qty
        out.append({"key": k, "pcId": r["id"], "product": r["product-name"], "console": r["console-name"], "name": name, "variant": "",
                    "number": number, "grade": f"{r['grading-company']} {r['condition-string']}".strip() if r["grading-company"] else "Raw",
                    "graded": bool(r["grading-company"]), "condition": r["condition-string"], "notes": r["notes"], "qty": qty,
                    "unitCents": unit, "valueCents": unit * qty, "images": [{"img": f"https://img.test/{r['id']}.png", "thumb": "", "source": "db"}],
                    "species": [], "price": {"cond": wear, "state": "priced", "cents": unit}, "match": {"id": "c" + r["id"], "set": "s", "rarity": "Rare"}})
    return out


class TradesTest(unittest.TestCase):
    def setUp(self):
        self.table, self.objects, self.clock, self.invoker = MemoryTable(), MemoryObjects(), Clock(DAY), RecordingInvoker()
        self.directory = MemoryDirectory([
            {"username": "u-alice", "sub": "sub-alice", "email": "alice@example.test", "name": "Alice", "status": "CONFIRMED", "enabled": True, "groups": ["USER"]},
            {"username": "u-bob", "sub": "sub-bob", "email": "bob@example.test", "name": "Bob", "status": "CONFIRMED", "enabled": True, "groups": ["USER"]},
            {"username": "u-off", "sub": "sub-off", "email": "off@example.test", "name": "Off", "status": "CONFIRMED", "enabled": False, "groups": ["USER"]},
        ])
        self.app = App(Settings("t", "b", "p", CLIENT, "fn"), self.table, self.objects, self.directory, self.invoker, self.clock)
        for sub, rows in (("sub-alice", ALICE), ("sub-bob", BOB)):
            self.objects.put(keys.collection(sub), to_csv(rows), "text/csv")
            self.put_view(sub, rows)
        self.akeys, self.bkeys = row_keys(ALICE), row_keys(BOB)
        # Bob shares one binder holding only the Pikachu, prices hidden; Alice shares nothing.
        self.table.put_binders("sub-bob", json.dumps({"binders": [{"id": "b1", "name": "Chase", "layout": 3, "shared": True,
                                                                   "pages": [[{"k": self.bkeys[0]}]]}]}), 0)

    def put_view(self, sub, rows):
        data = {"generated": "2026-12-28 08:00 UTC", "sets": [], "entries": entries_for(rows)}
        self.objects.put(keys.view(sub), ("window.BINDER_DATA = " + json.dumps(data) + ";").encode(), "application/javascript")

    def call(self, method, path, body=None, sub="sub-alice"):
        r = self.app.handle(event(method, path, body=body if body is not None or method == "GET" else {}, sub=sub, groups="[USER]"))
        return r["statusCode"], json.loads(r["body"])

    def offer(self, give=None, get=None, sub="sub-alice", to="sub-bob", **extra):
        body = {"to": friends.owner_id(to), "give": give if give is not None else [{"key": self.akeys[0], "count": 1}],
                "get": get if get is not None else [{"key": self.bkeys[0], "count": 1}], **extra}
        return self.call("POST", "/api/trades", body, sub=sub)

    # ---- offering ----
    def test_an_offer_waits_on_the_sender_and_needs_the_receiver(self):
        st, t = self.offer(note="  Saturday   at the shop ")
        self.assertEqual(st, 200, t)
        self.assertEqual((t["status"], t["section"], t["needsYou"], t["youSent"]), ("offered", "waiting", False, True))
        self.assertEqual(t["note"], "Saturday at the shop")
        self.assertEqual(t["friend"]["name"], "Bob")
        self.assertEqual((t["giveCents"], t["getCents"]), (50000, 20601))
        self.assertEqual(t["youGive"][0]["wear"], "LP")
        self.assertEqual(self.call("GET", "/api/trades/count", sub="sub-bob")[1], {"needsYou": 1, "updatedAt": DAY})
        self.assertEqual(self.call("GET", "/api/trades/count")[1], {"needsYou": 0, "updatedAt": DAY})
        st, bobs = self.call("GET", "/api/trades", sub="sub-bob")
        b = bobs["trades"][0]
        self.assertEqual((b["section"], b["youSent"], b["youGive"][0]["name"], b["youGet"][0]["name"]), ("needs", False, "Pikachu ex", "Charizard"))
        self.assertNotIn("sub-", json.dumps(bobs))   # never a user id

    def test_you_can_only_ask_for_cards_a_friend_shares(self):
        st, body = self.offer(get=[{"key": self.bkeys[1], "count": 1}])
        self.assertEqual(st, 403, body)
        self.table.put_binders("sub-bob", json.dumps({"binders": [], "allCards": {"shared": True}}), 0)
        self.assertEqual(self.offer(get=[{"key": self.bkeys[1], "count": 1}])[0], 200)

    def test_bad_offers(self):
        cases = [(dict(give=[], get=[]), 400), (dict(give=[{"key": self.akeys[0], "count": 3}]), 400),
                 (dict(give=[{"key": self.akeys[0], "count": 0}]), 400), (dict(give=[{"key": "nope|Raw||x||1"}]), 409),
                 (dict(to="sub-off"), 404), (dict(to="sub-alice"), 404), (dict(note="x" * 301), 400)]
        for kw, status in cases:
            self.assertEqual(self.offer(**kw)[0], status, kw)
        self.assertEqual(self.call("GET", "/api/trades")[1]["trades"], [])

    def test_people_and_friend_binder_prices(self):
        st, out = self.call("GET", "/api/trades/people")
        self.assertEqual([p["name"] for p in out["people"]], ["Bob"])
        oid = friends.owner_id("sub-bob")
        st, shared = self.call("GET", f"/api/friends/binders/{oid}/b1")
        self.assertNotIn("unitCents", shared["binder"]["pages"][0][0]["card"])   # Bob hides prices in Friends
        st, fb = self.call("GET", f"/api/trades/binders/{oid}/b1")
        self.assertEqual(fb["binder"]["pages"][0][0]["card"]["unitCents"], 20601)   # the trade builder always shows them
        self.assertEqual(self.call("GET", f"/api/trades/binders/{oid}/{friends.WISHLIST_ID}")[0], 404)

    # ---- answering ----
    def test_only_the_receiver_accepts_or_declines(self):
        tid = self.offer()[1]["id"]
        self.assertEqual(self.call("POST", f"/api/trades/{tid}/accept")[0], 409)
        self.assertEqual(self.call("POST", f"/api/trades/{tid}/decline")[0], 409)
        st, t = self.call("POST", f"/api/trades/{tid}/decline", sub="sub-bob")
        self.assertEqual((st, t["status"], t["section"]), (200, "declined", "history"))
        self.assertEqual(self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")[0], 409)

    def test_a_counter_replaces_the_offer_and_keeps_its_cards_allowed(self):
        tid = self.offer()[1]["id"]
        # Bob sends it back asking for Alice's Blastoise as well: Alice shares nothing, but her Charizard was in the offer.
        st, c = self.offer(sub="sub-bob", to="sub-alice", give=[{"key": self.bkeys[0], "count": 1}],
                           get=[{"key": self.akeys[0], "count": 1}], counterOf=tid)
        self.assertEqual(st, 200, c)
        self.assertEqual(self.offer(sub="sub-bob", to="sub-alice", give=[], get=[{"key": self.akeys[1], "count": 1}], counterOf=c["id"])[0], 403)
        old = self.call("GET", f"/api/trades/{tid}")[1]
        self.assertEqual((old["status"], old["replacedBy"]), ("countered", c["id"]))
        mine = self.call("GET", f"/api/trades/{c['id']}")[1]
        self.assertEqual((mine["section"], mine["counterOf"], mine["youSent"]), ("needs", tid, False))
        self.assertEqual(self.offer(counterOf=tid)[0], 409)   # the old offer can't be changed again

    def test_either_person_can_cancel_until_the_cards_move(self):
        tid = self.offer()[1]["id"]
        self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")
        st, t = self.call("POST", f"/api/trades/{tid}/cancel")
        self.assertEqual((st, t["status"]), (200, "cancelled"))
        self.assertEqual(self.call("POST", f"/api/trades/{tid}/handed-over", sub="sub-bob")[0], 409)

    # ---- handing over and moving the cards ----
    def test_the_second_hand_over_moves_the_cards(self):
        tid = self.offer(give=[{"key": self.akeys[0], "count": 1}, {"key": self.akeys[2], "count": 1}])[1]["id"]
        self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")
        st, t = self.call("POST", f"/api/trades/{tid}/handed-over", sub="sub-bob")
        self.assertEqual((t["status"], t["handed"]["you"] is not None, t["section"]), ("accepted", True, "accepted"))
        alice_view = self.call("GET", f"/api/trades/{tid}")[1]
        self.assertEqual((alice_view["section"], alice_view["needsYou"]), ("needs", True))
        self.assertEqual(self.invoker.calls, [])
        self.clock.t += 3600
        st, t = self.call("POST", f"/api/trades/{tid}/handed-over")
        self.assertEqual((st, t["status"], t["section"]), (200, "completed", "history"), t)
        a, b = read_csv(self.objects, "sub-alice"), read_csv(self.objects, "sub-bob")
        zard = [r for r in a if r["id"] == "100"][0]   # one of two Charizards left; per-card amounts kept
        self.assertEqual((zard["quantity"], zard["price-in-pennies"], zard["cost-basis-in-pennies"], zard["notes"]), ("1", "50000", "2000", "LP - corner whitening"))
        self.assertFalse([r for r in a if r["id"] == "102"])   # the graded Mewtwo went
        got = [r for r in a if r["id"] == "200"][0]
        self.assertEqual((got["quantity"], got["notes"], got["cost-basis-in-pennies"], got["date-entered"], got["folder"]), ("1", "", "20601", time.strftime("%Y-%m-%d", time.gmtime(self.clock.t)), ""))
        self.assertFalse([r for r in b if r["id"] == "200"])
        bz = [r for r in b if r["id"] == "100"][0]   # wear kept, the private note and folder dropped, cost basis = trade price
        self.assertEqual((bz["notes"], bz["folder"], bz["cost-basis-in-pennies"], bz["price-in-pennies"]), ("LP", "", "50000", "50000"))
        bm = [r for r in b if r["id"] == "102"][0]
        self.assertEqual((bm["grading-company"], bm["condition-string"], bm["grading-cert-id"], bm["notes"]), ("PSA", "9", "12345678", ""))
        self.assertEqual(sorted(c["sub"] for c in self.invoker.calls), ["sub-alice", "sub-bob"])   # both binders rebuild
        self.assertEqual(self.call("POST", f"/api/trades/{tid}/handed-over")[0], 409)   # done is done

    def test_a_missing_card_stops_the_move(self):
        tid = self.offer()[1]["id"]
        self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")
        self.call("POST", f"/api/trades/{tid}/handed-over")
        self.objects.put(keys.collection("sub-bob"), to_csv(BOB[1:]), "text/csv")   # Bob's Pikachu is gone
        before = self.objects.get(keys.collection("sub-alice")).data
        st, body = self.call("POST", f"/api/trades/{tid}/handed-over", sub="sub-bob")
        self.assertEqual(st, 409)
        self.assertIn("Pikachu ex", body["error"])
        self.assertEqual(self.objects.get(keys.collection("sub-alice")).data, before)
        t = self.call("GET", f"/api/trades/{tid}", sub="sub-bob")[1]
        self.assertEqual((t["status"], t["handed"]["you"], t["needsYou"]), ("accepted", None, True))
        self.assertIn("can't move", t["problem"])

    def test_a_re_upload_still_finds_the_card(self):
        tid = self.offer()[1]["id"]
        self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")
        self.call("POST", f"/api/trades/{tid}/handed-over")
        moved = [dict(BOB[0], **{"date-entered": "2026-12-01"}), BOB[1]]   # same card, new row key
        self.objects.put(keys.collection("sub-bob"), to_csv(moved), "text/csv")
        st, t = self.call("POST", f"/api/trades/{tid}/handed-over", sub="sub-bob")
        self.assertEqual((st, t["status"]), (200, "completed"))
        self.assertFalse([r for r in read_csv(self.objects, "sub-bob") if r["id"] == "200"])

    def test_a_half_that_lands_is_not_done_twice(self):
        tid = self.offer()[1]["id"]
        self.call("POST", f"/api/trades/{tid}/accept", sub="sub-bob")
        self.call("POST", f"/api/trades/{tid}/handed-over")
        real_put, fails = self.objects.put, {"n": 0}

        def flaky(key, data, ctype, if_match=None, if_absent=False):   # Bob's file keeps changing under the move
            if key == keys.collection("sub-bob"):
                fails["n"] += 1
                raise Conflict(key)
            return real_put(key, data, ctype, if_match=if_match, if_absent=if_absent)
        self.objects.put = flaky
        st, body = self.call("POST", f"/api/trades/{tid}/handed-over", sub="sub-bob")
        self.assertEqual(st, 409, body)
        self.assertEqual(self.call("GET", f"/api/trades/{tid}")[1]["status"], "completing")
        self.objects.put = real_put
        st, t = self.call("POST", f"/api/trades/{tid}/handed-over")   # either person can finish it
        self.assertEqual((st, t["status"]), (200, "completed"))
        a = read_csv(self.objects, "sub-alice")
        self.assertEqual(len([r for r in a if r["id"] == "200"]), 1)
        self.assertEqual([r["quantity"] for r in a if r["id"] == "100"], ["1"])

    def test_two_writers_at_once(self):
        tid = self.offer()[1]["id"]
        t, v = self.table.trade_get("sub-bob", tid)
        self.table.trade_save(("sub-alice", "sub-bob"), tid, dict(t, note="changed"), v + 1, v)
        with self.assertRaises(Conflict):
            self.table.trade_save(("sub-alice", "sub-bob"), tid, t, v + 1, v)
        with self.assertRaises(Conflict):
            self.table.trade_save(("sub-alice", "sub-bob"), tid, t, 1, None)


try:
    import botocore.exceptions
    from vb_hosted import aws
except ImportError:   # boto3 comes with the Lambda runtime; locally these tests need it installed
    aws = None


@unittest.skipIf(aws is None, "boto3 not installed")
class DynamoTrades(unittest.TestCase):
    def test_save_writes_both_copies_in_one_conditional_transaction(self):
        calls, answers = [], []

        class Client:
            def transact_write_items(self, **kw):
                calls.append(kw)
                if answers:
                    raise answers.pop(0)

        class Table:
            name = "app"
            meta = type("M", (), {"client": Client()})()

        def cancelled(*codes):
            return botocore.exceptions.ClientError({"Error": {"Code": "TransactionCanceledException", "Message": "x"},
                                                    "CancellationReasons": [{"Code": c} for c in codes]}, "TransactWriteItems")
        t = object.__new__(aws.DynamoTable)
        t.t = Table()
        t.trade_save(("a", "b"), "0123456789abcdef", {"status": "offered", "updatedAt": 5}, 1, None)
        items = calls[0]["TransactItems"]
        # Plain values: the Table resource's client types them itself (typed ones would be wrapped again).
        self.assertEqual([i["Put"]["Item"]["PK"] for i in items], ["USER#a", "USER#b"])
        self.assertEqual((items[0]["Put"]["Item"]["version"], items[0]["Put"]["Item"]["updatedAt"]), (1, 5))
        self.assertEqual({i["Put"]["ConditionExpression"] for i in items}, {"attribute_not_exists(PK)"})
        answers.append(cancelled("None", "ConditionalCheckFailed"))
        with self.assertRaises(Conflict):   # someone else saved first
            t.trade_save(("a", "b"), "0123456789abcdef", {"status": "accepted", "updatedAt": 6}, 2, 1)
        self.assertEqual(calls[1]["TransactItems"][0]["Put"]["ExpressionAttributeValues"], {":v": 1})
        answers.append(cancelled("ValidationError", "None"))
        with self.assertRaises(botocore.exceptions.ClientError):   # a bad request is an error, not "it just changed"
            t.trade_save(("a", "b"), "0123456789abcdef", {"status": "accepted", "updatedAt": 6}, 2, 1)

if __name__ == "__main__":
    unittest.main()
