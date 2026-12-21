"""Tests for Base Set Shadowless: the printing options, how a [Shadowless] row is priced, and the checks around it. Fake cards only; no network.

The card data mirrors what TCGdex and JustTCG return for Base Set: JustTCG keeps Shadowless in its own set ("Base Set (Shadowless)")
with its own product ids, and that product carries both the 1st Edition and the Unlimited printing.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from pricing import CardCatalog, CardRef, Printing, parse_variant_tag  # noqa: E402
from pricing.collection import price_entries  # noqa: E402
from pricing.domain import printing_fits, select_printing  # noqa: E402
from pricing.verify import problems  # noqa: E402
from test_justtcg_rescue import FakeApi, Rig, jc  # noqa: E402
from test_manage import Base, ROW, PAGES, priced, tcg, variant  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from test_pricing import FakeJustTcg  # noqa: E402

CHARIZARD_DEX = tcg("base1-4", "Charizard", "4", "Base Set", 42382, variants=[
    variant("holo", 42382, subtype="unlimited"),
    variant("holo", 106999, subtype="shadowless", stamp=["1st-edition"]),
    variant("holo", 106999, subtype="shadowless"),
    variant("holo", subtype="1999-2000-copyright")])
PIKACHU_DEX = tcg("base1-58", "Pikachu", "58", "Base Set", 42402, variants=[
    variant("normal", 42402, subtype="unlimited"),
    variant("normal", 107055, subtype="shadowless", stamp=["1st-edition"]),
    variant("normal", 107055, subtype="shadowless"),
    variant("normal", 147229, subtype="shadowless-red-cheek"),
    variant("normal", 147229, subtype="shadowless-red-cheek", stamp=["1st-edition"]),
    variant("normal", subtype="1999-2000-copyright"),
    variant("normal", size="jumbo"),
    variant("normal", subtype="unlimited", stamp=["poketour-99"])])
MACHAMP_DEX = tcg("base1-8", "Machamp", "8", "Base Set", 42425, variants=[
    variant("holo", 42425, subtype="unlimited"),
    variant("holo", subtype="shadowless", stamp=["1st-edition"]),
    variant("holo", subtype="shadowless")])

UNLIMITED = jc(42382, "Charizard", "Base Set", "004/102", ["Holofoil"], 877.26)
SHADOWLESS = jc(106999, "Charizard", "Base Set (Shadowless)", "004/102", ["1st Edition Holofoil", "Unlimited Holofoil"], 480.0)
PIKA = jc(42402, "Pikachu", "Base Set", "058/102", ["Normal"], 4.55)
PIKA_SL = jc(107055, "Pikachu", "Base Set (Shadowless)", "058/102", ["1st Edition", "Unlimited"], 60.0)
PIKA_RED = jc(147229, "Pikachu (Red Cheeks)", "Base Set (Shadowless)", "058/102", ["1st Edition", "Unlimited"], 109.0)
SET = "Pokemon Base Set"


def opts(detail):
    return [(o.key, o.label, o.tag, o.tcgplayer_id) for o in CardCatalog.printings_in(detail)]


class Options(unittest.TestCase):
    def test_a_base_set_holo_offers_unlimited_shadowless_and_first_edition_on_their_own_products(self):
        self.assertEqual(opts(CHARIZARD_DEX), [("holo", "Holo", "Holo", "42382"),
                                               ("shadowless-holo", "Shadowless Holo", "Shadowless", "106999"),
                                               ("1st-holo", "1st Edition Holo", "1st Edition", "106999")])

    def test_a_non_holo_offers_shadowless_normal_and_leaves_out_red_cheeks_copyright_jumbo_and_stamps(self):
        self.assertEqual(opts(PIKACHU_DEX), [("normal", "Normal", None, "42402"),
                                             ("shadowless-normal", "Shadowless Normal", "Shadowless", "107055"),
                                             ("1st-normal", "1st Edition Normal", "1st Edition", "107055")])

    def test_a_shadowless_card_without_a_product_id_is_still_offered_and_found_by_search_later(self):
        self.assertEqual([(o[0], o[3]) for o in opts(MACHAMP_DEX)], [("holo", "42425"), ("shadowless-holo", None), ("1st-holo", None)])

    def test_a_card_with_no_shadowless_print_is_unchanged(self):
        d = tcg("t-1", "Testmon", "1", "Test Set", 9, variants=[variant("normal", 9), variant("reverse", 9)])
        self.assertEqual([o[0] for o in opts(d)], ["normal", "reverse"])


class Tags(unittest.TestCase):
    def test_shadowless_means_the_unlimited_printing_of_a_shadowless_product(self):
        want, P = parse_variant_tag("Shadowless"), Printing
        self.assertEqual(want.kind, "explicit")
        self.assertEqual(select_printing(want, [P.FIRST_EDITION_HOLOFOIL, P.UNLIMITED_HOLOFOIL])[0], P.UNLIMITED_HOLOFOIL)
        self.assertEqual(select_printing(want, [P.FIRST_EDITION, P.UNLIMITED])[0], P.UNLIMITED)
        self.assertEqual(select_printing(parse_variant_tag("1st Edition"), [P.FIRST_EDITION, P.UNLIMITED])[0], P.FIRST_EDITION)
        self.assertIsNone(select_printing(want, [P.FIRST_EDITION_HOLOFOIL])[0])    # no unlimited listing at this condition: no price, not the 1st Edition one

    def test_the_unlimited_product_does_not_fit_a_shadowless_row(self):
        want, P = parse_variant_tag("Shadowless"), Printing
        self.assertFalse(printing_fits(want, [P.HOLOFOIL]))
        self.assertFalse(printing_fits(want, [P.NORMAL]))
        self.assertTrue(printing_fits(want, [P.FIRST_EDITION_HOLOFOIL, P.UNLIMITED_HOLOFOIL]))


class Pricing(unittest.TestCase):
    def test_each_printing_of_charizard_is_priced_on_its_own_product_and_printing(self):
        api = FakeApi([UNLIMITED, SHADOWLESS])
        reg = {"pokemonbaseset|4|charizard|": ("42382", "tcgdex"), "pokemonbaseset|4|charizard|holo": ("42382", "tcgdex"),
               "pokemonbaseset|4|charizard|shadowless": ("106999", "tcgdex"), "pokemonbaseset|4|charizard|1stedition": ("106999", "tcgdex")}
        rig = Rig(self, api, registry=reg)
        got = {tag: rig.price("Charizard", "4", SET, tag) for tag in (None, "Holo", "Shadowless", "1st Edition")}
        self.assertEqual({t: (r.cents, r.printing) for t, r in got.items()},
                         {None: (87726, Printing.HOLOFOIL), "Holo": (87726, Printing.HOLOFOIL),
                          "Shadowless": (48100, Printing.UNLIMITED_HOLOFOIL), "1st Edition": (48000, Printing.FIRST_EDITION_HOLOFOIL)})
        self.assertEqual(len(api.searches), 0)

    def test_a_shadowless_row_on_the_unlimited_product_is_swapped_to_the_shadowless_product(self):
        api = FakeApi([UNLIMITED, SHADOWLESS])
        key = "pokemonbaseset|4|charizard|shadowless"
        rig = Rig(self, api, registry={key: ("42382", "tcgdex")})
        res = rig.price("Charizard", "4", SET, "Shadowless")
        self.assertEqual((res.cents, res.tcgplayer_id, res.printing), (48100, "106999", Printing.UNLIMITED_HOLOFOIL))
        self.assertEqual(rig.registry.cards[key]["id"], "106999")

    def test_a_shadowless_row_is_not_priced_as_the_unlimited_card_when_no_shadowless_product_exists(self):
        rig = Rig(self, FakeApi([UNLIMITED]), registry={"pokemonbaseset|4|charizard|shadowless": ("42382", "tcgdex")})
        res = rig.price("Charizard", "4", SET, "Shadowless")
        self.assertFalse(res.priced)
        self.assertIn("Shadowless", res.reason)

    def test_the_red_cheeks_product_is_not_mistaken_for_plain_shadowless_pikachu(self):
        api = FakeApi([PIKA, PIKA_SL, PIKA_RED])
        rig = Rig(self, api, registry={"pokemonbaseset|58|pikachu|shadowless": ("42402", "tcgdex")})
        res = rig.price("Pikachu", "58", SET, "Shadowless")
        self.assertEqual((res.cents, res.tcgplayer_id, res.printing), (6100, "107055", Printing.UNLIMITED))
        first = Rig(self, api, registry={"pokemonbaseset|58|pikachu|1stedition": ("42402", "tcgdex")}).price("Pikachu", "58", SET, "1st Edition")
        self.assertEqual((first.cents, first.tcgplayer_id), (6000, "107055"))

    def test_first_edition_with_no_registry_entry_is_found_in_the_shadowless_set(self):
        rig = Rig(self, FakeApi([UNLIMITED, SHADOWLESS]), registry={"pokemonbaseset|4|charizard|1stedition": ("42382", "tcgdex")})
        self.assertEqual(rig.price("Charizard", "4", SET, "1st Edition").tcgplayer_id, "106999")


class Lookup(unittest.TestCase):
    PAGES = {"dexcard_en_base1-4.json": CHARIZARD_DEX}

    def find(self, tag):
        api = FakeApi([UNLIMITED, SHADOWLESS])
        got = Rig(self, api, self.PAGES).catalog.find_tcgplayer_id(CardRef("Charizard", "4", SET, tag, "base1-4"))
        return got.tcgplayer_id, len(api.searches)

    def test_a_card_matched_in_tcgdex_gets_the_id_of_its_own_printing_without_a_search(self):
        self.assertEqual([self.find(t) for t in (None, "Holo", "Shadowless", "1st Edition")],
                         [("42382", 0), ("42382", 0), ("106999", 0), ("106999", 0)])


class Verification(unittest.TestCase):
    def row(self, **kw):
        return {"pcId": "1", "product": "Charizard [Shadowless] #4", "console": SET, "name": "Charizard", "variant": "Shadowless",
                "number": "4", "notes": "", "qty": 1, "valueCents": 50000, "unitCents": 50000, "pcUnitCents": 50000, **kw}

    def test_a_shadowless_row_agrees_with_the_shadowless_set_even_though_the_product_name_has_no_such_word(self):
        self.assertEqual(problems(self.row(), "Charizard", "Base Set (Shadowless)", "004/102", "Unlimited Holofoil", 48100), [])

    def test_a_shadowless_row_on_the_plain_product_is_still_flagged(self):
        self.assertTrue(problems(self.row(), "Charizard", "Base Set", "004/102", "Holofoil", 48100))

    def test_first_edition_rows_on_the_shadowless_set_are_unaffected(self):
        r = self.row(product="Charizard [1st Edition] #4", variant="1st Edition")
        self.assertEqual(problems(r, "Charizard", "Base Set (Shadowless)", "004/102", "1st Edition Holofoil", 48000), [])

    def test_a_priced_entry_end_to_end(self):
        rig = Rig(self, FakeApi([UNLIMITED, SHADOWLESS]), registry={"pokemonbaseset|4|charizard|shadowless": ("106999", "tcgdex")})
        e = self.row()
        price_entries([e], rig.service, lambda x: "base1-4")
        self.assertEqual((e["price"]["state"], e["unitCents"], e["price"]["printing"], e["price"]["pid"]),
                         ("priced", 48100, "Unlimited Holofoil", "106999"))


class AddCards(Base):
    def setUp(self):
        super().setUp()
        self.fetch.pages["dexcard_en_base1-4.json"] = CHARIZARD_DEX

    def test_search_offers_shadowless_and_adding_it_tags_the_row_and_pins_the_shadowless_product(self):
        out = self.svc._view(CardCatalog(self.fetch).card_from_detail(CHARIZARD_DEX))
        self.assertEqual([p["label"] for p in out["printings"]], ["Holo", "Shadowless Holo", "1st Edition Holo"])
        res = self.svc.add("base1-4", "NM", 1, "", "shadowless-holo")
        row, = self.rows()
        self.assertEqual((res["printing"], res["tcgplayerId"]), ("Shadowless Holo", "106999"))
        self.assertEqual((row["product-name"], row["id"]), ("Charizard [Shadowless] #4", "tcgdex:base1-4:shadowless-holo"))
        from pricing import IdRegistry
        self.assertEqual(IdRegistry(self.ids).get(CardRef("Charizard", "4", row["console-name"], "Shadowless").key)["id"], "106999")

    def test_shadowless_and_first_edition_are_separate_rows_with_separate_keys(self):
        for p in ("shadowless-holo", "1st-holo", "holo"):
            self.svc.add("base1-4", "NM", 1, "", p)
        self.assertEqual(sorted(r["product-name"] for r in self.rows()),
                         ["Charizard [1st Edition] #4", "Charizard [Holo] #4", "Charizard [Shadowless] #4"])

    def test_a_row_added_as_shadowless_is_priced_from_the_unlimited_printing_of_the_shadowless_product(self):
        class Fake(FakeJustTcg):
            def __call__(self, url, headers=None, body=None, **kw):
                self.calls.append(body)
                return HttpResult(200, {"data": [{"tcgplayerId": i["tcgplayerId"], "set_name": "Base Set (Shadowless)", "name": "Charizard",
                                                  "number": "004/102", "variants": [
                    {"condition": "Near Mint", "printing": pr, "price": c / 100, "priceStatus": "current", "lastUpdated": 1_700_000_000,
                     "language": "English"} for pr, c in (("1st Edition Holofoil", 48000), ("Unlimited Holofoil", 163293))]} for i in body],
                    "_metadata": {}}, {})
        self.svc.add("base1-4", "NM", 1, "", "shadowless-holo")
        e = priced(self.rows()[0], Fake(), self.dir.name, self.ids)[0]
        self.assertEqual((e["price"]["printing"], e["unitCents"], e["price"]["pid"]), ("Unlimited Holofoil", 163293, "106999"))


if __name__ == "__main__":
    unittest.main()

