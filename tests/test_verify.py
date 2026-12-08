"""Tests for scripts/pricing/verify.py and its use in price_entries. Fake cards only."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from pricing import CardCatalog, IdRegistry, JustTcgClient, PricingService, ProductPrices, TtlCache  # noqa: E402
from pricing.collection import per_card_cents, price_entries  # noqa: E402
from pricing.justtcg import parse_product  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from pricing.verify import problems  # noqa: E402


def row(name="Testmon", product=None, console="Pokemon Promo", number="173", total=1015, qty=1, variant=None):
    return {"pcId": "8000001", "product": product or f"{name} #{number}", "console": console, "name": name, "variant": variant,
            "number": number, "notes": "", "qty": qty, "valueCents": total, "unitCents": per_card_cents(total, qty),
            "pcUnitCents": per_card_cents(total, qty)}


PROMO_SET = "SV: Scarlet & Violet Promo Cards"


class Problems(unittest.TestCase):
    def test_stamped_product_for_a_plain_row(self):
        # The Eevee #173 case: the id led to the Pokemon Center Exclusive product, priced 5x the export.
        got = problems(row(), "Testmon - 173 (Pokemon Center Exclusive)", PROMO_SET, "173", "Holofoil", 5691)
        self.assertEqual(len(got), 2)
        self.assertIn("Pokemon Center", got[0])
        self.assertIn("$56.91 vs $10.15", got[1])

    def test_a_classic_collection_reprint_agrees_under_the_main_set_and_printed_number(self):
        classic = "ME: 30th Celebration Classic Collection"
        r = row("Genesect EX", console="Pokemon 30th Celebration", number="11", total=542)
        self.assertEqual(problems(r, "Genesect EX (Team Plasma)", classic, "11/101", "Holofoil", 542), [])
        self.assertTrue(problems({**r, "number": "4", "console": "Pokemon 30th Classic Collection"}, "Genesect EX (Team Plasma)", classic, "11/101", "Holofoil", 542))

    def test_plain_product_agrees(self):
        self.assertEqual(problems(row(), "Testmon - 173", PROMO_SET, "173", "Holofoil", 852), [])

    def test_stamp_listed_on_the_export_is_fine(self):
        r = row(product="Testmon [Pokemon Center Stamp] #173", variant="Pokemon Center Stamp", total=5000)
        self.assertEqual(problems(r, "Testmon - 173 (Pokemon Center Exclusive Stamp)", PROMO_SET, "173", "Holofoil", 5200), [])

    def test_export_variant_missing_from_the_product(self):
        r = row(product="Testmon [1st Edition] #4", number="4", console="Pokemon Test Set", total=2000)
        got = problems(r, "Testmon", "Test Set", "4", "Holofoil", 2100)
        self.assertEqual(len(got), 1)
        self.assertIn("1st edition", got[0])

    def test_reverse_holo_comes_from_the_printing(self):
        r = row(product="Testmon [Reverse Holo] #4", number="4", console="Pokemon Test Set", total=300)
        self.assertEqual(problems(r, "Testmon", "Test Set", "004/102", "Reverse Holofoil", 250), [])

    def test_other_card_with_the_same_number(self):
        r = row(name="Testmon & Testchu GX", number="33", console="Pokemon Test Set", total=2096)
        got = problems(r, "Testmon - 033/128", "Test Set", "033/128", "Holofoil", 39)
        self.assertTrue(any("name 'Testmon'" in g for g in got))
        self.assertTrue(any("$0.39 vs $20.96" in g for g in got))

    def test_number_and_set(self):
        got = problems(row(console="Pokemon Test Set"), "Testmon", "Other Thing", "174", "Holofoil", 1000)
        self.assertEqual(len(got), 2)

    def test_letter_prefixed_numbers_match(self):
        self.assertEqual(problems(row(number="SVP173"), "Testmon", PROMO_SET, "173", "Holofoil", 1000), [])

    def test_price_only_when_the_name_is_unknown(self):
        self.assertEqual(len(problems(row(), None, None, None, "Holofoil", 5691)), 1)
        self.assertEqual(problems(row(), None, None, None, "Holofoil", 1400), [])

    def test_small_cards_need_a_real_difference(self):
        self.assertEqual(problems(row(total=10), None, None, None, None, 150), [])


class StampedFake:
    """JustTCG stand-in: every product is the Pokemon Center version at $56.91."""

    def __init__(self):
        self.calls = []

    def __call__(self, url, headers=None, body=None, **kw):
        self.calls.append(body)
        data = [{"tcgplayerId": i["tcgplayerId"], "name": "Testmon - 173 (Pokemon Center Exclusive)", "set_name": PROMO_SET,
                 "number": "173", "variants": [{"condition": "Near Mint", "printing": "Holofoil", "price": 56.91,
                                                 "priceStatus": "current", "language": "English"}]} for i in body]
        return HttpResult(200, {"data": data, "_metadata": {}}, {})


class Catalog:
    pkmn_requests = 0

    def find_tcgplayer_id(self, ref):
        from pricing.catalog import IdLookup
        return IdLookup("610001", "tcgdex")

    def save(self):
        pass


class PriceEntries(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.service = PricingService(Catalog(), IdRegistry(os.path.join(d.name, "i.json")), TtlCache(os.path.join(d.name, "p.json"), 3600),
                                      JustTcgClient("k", request=StampedFake(), pace=0, sleep=lambda s: None))

    def test_mismatch_keeps_the_export_price_and_is_reported(self):
        e = row()
        del e["pcUnitCents"]
        cov = price_entries([e], self.service, lambda _: None)
        p = e["price"]
        self.assertEqual((p["state"], p["src"], e["unitCents"], p["tcgCents"], p["pid"]), ("fallback", "PriceCharting", 1015, 5691, "610001"))
        self.assertTrue(p["unverified"])
        self.assertEqual((cov.priced, cov.fallback, len(cov.unverified), len(cov.missing)), (0, 1, 1, 0))
        self.assertEqual(cov.to_json()["unverified"], 1)
        self.assertIn("Unverified (1)", cov.format())
        self.assertIn("Pokemon Center", cov.format())

    def test_mismatch_keeps_the_last_listed_justtcg_price_when_one_exists(self):
        e = row()
        del e["pcUnitCents"]
        e["key"] = "row-stamp"
        cov = price_entries([e], self.service, lambda _: None, previous={"row-stamp": {"u": 1800, "src": "priced", "pr": "Holofoil"}})
        p = e["price"]
        self.assertEqual((p["state"], p["src"], e["unitCents"]), ("kept", "last listed JustTCG (TCGplayer market)", 1800))
        self.assertTrue(p["unverified"])
        self.assertEqual((cov.kept, cov.fallback, cov.priced), (1, 0, 0))


class ProductIdentity(unittest.TestCase):
    def test_parser_keeps_name_set_and_number_through_the_cache(self):
        p = parse_product({"name": "Testmon", "details": "Pokemon Center Exclusive", "set_name": "Test Set", "number": "12",
                           "variants": []}, __import__("pricing").Condition.NM)
        back = ProductPrices.from_json(p.to_json())
        self.assertEqual((back.name, back.set_name, back.number), ("Testmon Pokemon Center Exclusive", "Test Set", "12"))
        self.assertIsNone(ProductPrices.from_json({"found": True, "listings": []}).name)   # older cache entries

    def test_tcgdex_id_is_the_unstamped_variant(self):
        d = {"pricing": {"tcgplayer": {"holofoil": {"productId": 2}}},
             "variants_detailed": [{"type": "holo", "size": "standard", "stamp": ["pokemon-center"], "thirdParty": {"tcgplayer": 2}},
                                   {"type": "holo", "size": "standard", "thirdParty": {"tcgplayer": 1}}]}
        self.assertEqual(CardCatalog.tcgplayer_id_in(d), "1")
        self.assertEqual(CardCatalog.tcgplayer_id_in({"pricing": {"tcgplayer": {"normal": {"productId": 3}}}}), "3")


if __name__ == "__main__":
    unittest.main()
