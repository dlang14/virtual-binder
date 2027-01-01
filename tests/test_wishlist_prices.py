"""Wishlist prices in the page build (scripts/pricing/wishlist.py), the hosted builder handing the Wishlist to the build,
and a friend's shared Wishlist carrying the owner's nightly prices. No network, made-up cards and users.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "hosted"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from pricing.domain import Condition, PriceResult, Printing, Status  # noqa: E402
from pricing.wishlist import item_key, price_wishlist  # noqa: E402


class FakeService:
    """Prices what it's told to, and remembers what it was asked."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def price_many(self, items):
        self.asked += items
        return [self.answers.get(i.card.tcgdex_id) or PriceResult.none("JustTCG has no listing", i.condition) for i in items]


WISHLIST = [
    {"id": "swsh12.5-GG41", "name": "Raikou V", "setId": "swsh12.5", "setName": "Crown Zenith Galarian Gallery", "number": "GG41"},
    {"id": "sv03.5-199", "name": "Charizard ex", "setId": "sv03.5", "setName": "151", "number": "199", "printing": "Holofoil"},
    {"id": "me55-1", "name": "Exeggcute", "setName": "30th Celebration", "number": "001"},
    {"id": "", "name": "No id"},
]


class PriceWishlist(unittest.TestCase):
    def setUp(self):
        self.svc = FakeService({"swsh12.5-GG41": PriceResult(Status.PRICED, cents=6123, source="JustTCG", condition=Condition.NM,
                                                             printing=Printing.HOLOFOIL, tcgplayer_id="283466", as_of="2026-12-28")})
        self.dex = {"sv03.5-199": {"c": 30531, "cur": "USD", "src": "TCGplayer market", "var": "holofoil", "pid": 502546, "upd": "2026-12-27"}}

    def run_it(self):
        return price_wishlist(WISHLIST, self.svc, lambda cid: self.dex.get(cid), "2026-12-29")

    def test_justtcg_first_then_tcgdex_then_nothing(self):
        out = self.run_it()
        self.assertEqual(out["swsh12.5-GG41"], {"c": 6123, "cur": "USD", "src": "TCGplayer", "var": "Holofoil", "cond": "NM", "upd": "2026-12-28", "pid": "283466"})
        fb = out["sv03.5-199|Holofoil"]   # keyed like the Wishlist item, printing and all
        self.assertEqual((fb["c"], fb["src"], fb["cond"], fb["upd"]), (30531, "TCGplayer market", "NM", "2026-12-27"))
        self.assertIn("no listing", fb["why"])
        self.assertNotIn("me55-1", out)   # neither source prices it: left out, the page looks it up live
        self.assertEqual(len(out), 2)

    def test_only_a_refresh_or_a_newer_quote_replaces_what_the_page_shows(self):
        quote = lambda at: PriceResult(Status.PRICED, cents=6123, condition=Condition.NM, printing=Printing.HOLOFOIL, tcgplayer_id="283466",
                                       as_of="2026-12-28", at=at)
        shown = {"swsh12.5-GG41": {"c": 7000, "src": "TCGplayer market", "at": 2000}, "sv03.5-199|Holofoil": {"c": 29900, "src": "TCGplayer", "at": 2000}}
        run = lambda at, was: (self.svc.answers.update({"swsh12.5-GG41": quote(at)}), price_wishlist(WISHLIST, self.svc, lambda cid: self.dex.get(cid), "2026-12-29", was))[1]
        old = run(1000.5, shown)   # JustTCG's quote is from before the refresh that showed TCGdex's price
        self.assertEqual(old, shown)
        new = run(3000.5, shown)
        self.assertEqual((new["swsh12.5-GG41"]["c"], new["swsh12.5-GG41"]["at"]), (6123, 3000))
        self.assertEqual(new["sv03.5-199|Holofoil"], shown["sv03.5-199|Holofoil"])   # no quote: it stays, rather than TCGdex's
        self.assertEqual([i.max_age is None for i in self.svc.asked[-3:]], [True, True, False])   # a card new to the page may ask again
        refresh = run(1000.5, None)
        self.assertEqual((refresh["swsh12.5-GG41"]["c"], refresh["sv03.5-199|Holofoil"]["c"]), (6123, 30531))

    def test_cards_go_through_the_pricing_service_at_near_mint(self):
        self.run_it()
        self.assertEqual(len(self.svc.asked), 3)   # the item with no id is skipped
        raikou, zard = self.svc.asked[0], self.svc.asked[1]
        self.assertEqual((raikou.card.tcgdex_id, raikou.card.number, raikou.card.set_name, raikou.condition), ("swsh12.5-GG41", "GG41", "Pokemon Crown Zenith Galarian Gallery", Condition.NM))
        self.assertEqual(raikou.want.kind, "default")   # any printing: the base one, as for an untagged collection row
        self.assertEqual((zard.want.kind, zard.card.variant), ("explicit", "Holofoil"))

    def test_item_key(self):
        self.assertEqual(item_key({"id": "a-1"}), "a-1")
        self.assertEqual(item_key({"id": "a-1", "printing": " Reverse Holofoil "}), "a-1|Reverse Holofoil")


# ---- the hosted builder hands the Wishlist to the build ----
from test_hosted import ROW, FakeBuild, export_csv  # noqa: E402
from vb_hosted import friends, keys  # noqa: E402
from vb_hosted.builder import Builder  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import MemoryDirectory, MemoryObjects, MemorySecrets, MemoryTable  # noqa: E402


class BuilderWishlist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "vb")
        self.table, self.objects = MemoryTable(), MemoryObjects()
        self.seen = []
        fake = FakeBuild(self.root)

        def run(args, **kw):   # also read the Wishlist file while it exists
            if "--wishlist" in args:
                with open(args[args.index("--wishlist") + 1], encoding="utf-8") as f:
                    self.seen.append(json.load(f))
            return fake(args, **kw)
        self.run = fake
        self.builder = Builder(Settings(full_max_justtcg=30), self.table, self.objects, MemorySecrets(), root=self.root, run=run)
        self.objects.put(keys.collection("u1"), export_csv([ROW]).encode(), "text/csv")

    def build(self, mode="full"):
        self.table.build_try_start("u1", mode, 0, 1200)
        return self.builder.handle("u1", mode)

    def test_every_build_prices_the_saved_wishlist(self):
        self.table.put_binders("u1", json.dumps({"binders": [], "wishlist": {"shared": False, "items": WISHLIST}}), 0)
        self.table.build_set_trigger("u1", "nightly")
        self.build("full")
        self.build("change")
        self.assertEqual(len(self.seen), 2)
        self.assertEqual([it["id"] for it in self.seen[0]["items"]], ["swsh12.5-GG41", "sv03.5-199", "me55-1"])   # cleaned: no id, no entry
        self.assertIn("--refresh-prices", self.run.calls[0].args)   # the nightly refresh refetches them with the collection

    def test_the_build_gets_the_prices_on_the_current_page(self):
        self.table.put_binders("u1", json.dumps({"binders": [], "wishlist": {"items": WISHLIST}}), 0)
        self.build("change")
        prices = {"swsh12.5-GG41": {"c": 6123, "src": "TCGplayer", "at": 5}}
        for page in (b"window.BINDER_DATA = " + json.dumps({"wishlistPrices": prices}).encode() + b";", b"not a page"):
            self.objects.put(keys.view("u1"), page, "text/javascript")
            self.assertTrue(self.build("change")[0]["ok"])
        self.assertEqual([s["prices"] for s in self.seen], [None, prices, None])

    def test_no_wishlist_no_flag(self):
        self.table.put_binders("u1", json.dumps({"binders": []}), 0)
        self.build("full")
        self.assertNotIn("--wishlist", self.run.calls[0].args)
        self.table.put_binders("u1", "not json", 0)   # a broken store never fails the build
        [r] = self.build("full")
        self.assertTrue(r["ok"])


# ---- a friend's shared Wishlist with the owner's nightly prices ----
class SharedWishlistPrices(unittest.TestCase):
    def setUp(self):
        from test_hosted import CLIENT, Clock, event   # noqa: F401
        from vb_hosted.api import App
        self.event, self.table, self.objects = event, MemoryTable(), MemoryObjects()
        self.app = App(Settings("t", "b", "p", CLIENT, "fn"), self.table, self.objects, MemoryDirectory([
            {"username": "u-a", "sub": "sub-a", "email": "a@example.test", "name": "Ann", "status": "CONFIRMED", "enabled": True, "groups": ["USER"]},
            {"username": "u-b", "sub": "sub-b", "email": "b@example.test", "name": "Ben", "status": "CONFIRMED", "enabled": True, "groups": ["USER"]},
        ]), None, Clock())
        prices = {"swsh12.5-GG41": {"c": 6123, "cur": "USD", "src": "TCGplayer"}, "sv03.5-199|Holofoil": {"c": 30531, "cur": "USD", "src": "TCGplayer market"},
                  "gone-1": {"c": 1, "cur": "USD", "src": "TCGplayer"}}
        self.objects.put(keys.view("sub-a"), ("window.BINDER_DATA = " + json.dumps({"entries": [], "wishlistPrices": prices}) + ";").encode(), "text/javascript")

    def view_as_ben(self, share_prices):
        self.table.put_binders("sub-a", json.dumps({"binders": [], "wishlist": {"shared": True, "sharePrices": share_prices, "items": WISHLIST}}), 0)
        r = self.app.handle(self.event("GET", f"/api/friends/binders/{friends.owner_id('sub-a')}/{friends.WISHLIST_ID}", sub="sub-b", groups="[USER]"))
        return json.loads(r["body"])["binder"]

    def test_prices_come_along_only_when_shared(self):
        b = self.view_as_ben(True)
        self.assertEqual(set(b["prices"]), {"swsh12.5-GG41", "sv03.5-199|Holofoil"})   # only the cards on the Wishlist
        self.assertNotIn("prices", self.view_as_ben(False))


if __name__ == "__main__":
    unittest.main()
