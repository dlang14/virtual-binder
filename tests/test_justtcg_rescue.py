"""Tests for the JustTCG search rescue, the printing-aware product swap and the provider key warnings. Fake cards only; no network.

Run:  python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from pricing import (CardCatalog, CardRef, Condition, IdRegistry, JustTcgClient, PriceItem, PricingService, Printing,  # noqa: E402
                     ProviderError, TtlCache, parse_variant_tag)
from pricing.domain import printing_fits  # noqa: E402
from pricing.justtcg import parse_hit  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from test_pricing import Clock, FakeFetch  # noqa: E402

NM = "Near Mint"
SECRET = "SECRET-KEY-123"


def hit(*cards):
    return [parse_hit(c) for c in cards]


def jc(pid, name, set_name, number, printings, price=1.0):
    """A JustTCG card object: one Near Mint variant per printing."""
    return {"tcgplayerId": str(pid), "name": name, "set_name": set_name, "number": number,
            "variants": [{"condition": NM, "printing": p, "price": price + i, "priceStatus": "current", "lastUpdated": 1_700_000_000,
                          "language": "English"} for i, p in enumerate(printings)]}


class FakeApi:
    """GET /v1/cards?q=&number= searches the cards; POST /v1/cards prices them by tcgplayerId. Records both."""

    def __init__(self, cards, status=200):
        self.cards, self.status, self.searches, self.batches, self.headers = cards, status, [], [], []

    def __call__(self, url, headers=None, body=None, **kw):
        self.headers.append(headers)
        if self.status != 200:
            return HttpResult(self.status, {"error": "x"}, {})
        if body is None:
            self.searches.append(url)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            name, number = q["q"][0].lower(), (q.get("number") or [""])[0].lstrip("0")
            hits = [c for c in self.cards if name in c["name"].lower() and (not number or c["number"].split("/")[0].lstrip("0") == number)]
            return HttpResult(200, {"data": hits, "_metadata": {"apiDailyRequestsRemaining": 90}}, {})
        self.batches.append(body)
        by_id = {c["tcgplayerId"]: c for c in self.cards}
        return HttpResult(200, {"data": [by_id[i["tcgplayerId"]] for i in body if i["tcgplayerId"] in by_id], "_metadata": {}}, {})


class Rig:
    """A catalog, registry, caches and pricing service over one temp dir; make() again for 'the next build'."""

    def __init__(self, test, api, tcgdex=None, registry=None, max_searches=10, key=SECRET):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.test, self.api, self.tcgdex, self.key, self.max_searches = test, api, tcgdex or {}, key, max_searches
        self.clock, self.warnings = Clock(), []
        if registry:
            reg = IdRegistry(self.path("ids.json"), clock=self.clock)
            for k, (pid, source) in registry.items():
                reg.put(k, pid, source)
            reg.save()
        self.make()

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def make(self, api=None):
        self.api = api or self.api
        self.client = JustTcgClient(self.key, request=self.api, pace=0, sleep=lambda s: None, max_searches=self.max_searches,
                                    warn=self.warnings.append)
        self.catalog = CardCatalog(FakeFetch(self.tcgdex), None, TtlCache(self.path("search.json"), 7 * 86400, self.clock),
                                   justtcg=self.client, warn=self.warnings.append)
        self.registry = IdRegistry(self.path("ids.json"), clock=self.clock)
        self.service = PricingService(self.catalog, self.registry, TtlCache(self.path("prices.json"), 24 * 3600, self.clock), self.client)
        return self

    def price(self, name, number, set_name, tag=None, tcgdex_id=None, ext_id=None):
        item = PriceItem(CardRef(name, number, set_name, tag, tcgdex_id, ext_id), Condition.NM, parse_variant_tag(tag))
        [res] = self.service.price_many([item])
        self.service.save()
        return res


MEW = jc(900152, "Mew ex", "ME: 30th Celebration", "152/0", ["Holofoil"], 12.5)
NO_ID = {"dexcard_en_me55-152.json": {"id": "me55-152", "set": {"name": "30th Celebration"}, "pricing": {}}}


class SearchRescue(unittest.TestCase):
    def test_search_is_a_get_with_the_key_in_a_header_and_counts_as_a_request(self):
        api = FakeApi([MEW])
        client = JustTcgClient(SECRET, request=api, pace=0, sleep=lambda s: None)
        [hit] = client.search_cards("Mew ex", "152/191")
        self.assertEqual((hit.tcgplayer_id, hit.set_name, hit.printings), ("900152", "ME: 30th Celebration", ("Holofoil",)))
        q = urllib.parse.parse_qs(urllib.parse.urlparse(api.searches[0]).query)
        self.assertEqual((q["game"], q["q"], q["number"]), (["pokemon"], ["Mew ex"], ["152"]))
        self.assertTrue(api.searches[0].startswith("https://api.justtcg.com/v1/cards?"))
        self.assertEqual(api.headers, [{"x-api-key": SECRET}])
        self.assertNotIn(SECRET, api.searches[0])
        self.assertEqual((client.requests_made, client.searches_made, client.quota["apiDailyRequestsRemaining"]), (1, 1, 90))

    def test_search_waits_out_a_per_minute_429_like_a_batch_does(self):
        answers = [HttpResult(429, {"code": "RATE_LIMIT_EXCEEDED"}, {"Retry-After": "7"}), HttpResult(200, {"data": [MEW]}, {})]
        slept = []
        client = JustTcgClient("k", request=lambda url, **kw: answers.pop(0), pace=0, sleep=slept.append)
        self.assertEqual(len(client.search_cards("Mew ex", "152")), 1)
        self.assertEqual((client.requests_made, slept), (2, [7.0]))

    def test_a_spent_daily_quota_or_search_budget_stops_searches_without_sending(self):
        calls = []
        spent = HttpResult(429, {"code": "DAILY_LIMIT_EXCEEDED"}, {})
        client = JustTcgClient("k", request=lambda url, **kw: calls.append(url) or spent, pace=0, sleep=lambda s: None)
        with self.assertRaises(ProviderError) as e:
            client.search_cards("Mew ex", "152")
        self.assertTrue(e.exception.pending)
        with self.assertRaises(ProviderError):
            client.search_cards("Mew ex", "152")
        self.assertEqual(len(calls), 1)
        capped = JustTcgClient("k", request=FakeApi([MEW]), pace=0, sleep=lambda s: None, max_searches=1)
        capped.search_cards("Mew ex", "152")
        with self.assertRaises(ProviderError) as e:
            capped.search_cards("Mew ex", "152")
        self.assertIn("search budget", str(e.exception))
        self.assertEqual(capped.requests_made, 1)

    def test_tcgdex_without_an_id_falls_back_to_a_justtcg_search_and_the_id_is_remembered(self):
        api = FakeApi([MEW, jc(1, "Mew ex", "Some Other Set", "152", ["Holofoil"])])
        rig = Rig(self, api, NO_ID)
        res = rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertEqual((res.priced, res.cents, res.tcgplayer_id), (True, 1250, "900152"))
        self.assertEqual((len(api.searches), len(api.batches)), (1, 1))
        self.assertEqual(rig.registry.cards[CardRef("Mew ex", "152", "Pokemon 30th Celebration").key]["source"], "justtcg")
        rig.make()   # next build: registry and price cache answer, nothing is sent
        again = rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertEqual((again.cents, len(api.searches), len(api.batches)), (1250, 1, 1))
        rig.service.ignore_cache = True   # a refresh uses the fast batch call on the saved id: still no search
        rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertEqual((len(api.searches), len(api.batches)), (1, 2))

    def test_justtcg_is_tried_before_pkmnprices_which_then_costs_nothing(self):
        pk = []
        cat = CardCatalog(FakeFetch(NO_ID), "pk-key", None, lambda *a, **k: pk.append(a) or HttpResult(200, {"data": []}, {}),
                          justtcg=JustTcgClient("k", request=FakeApi([MEW]), pace=0, sleep=lambda s: None))
        got = cat.find_tcgplayer_id(CardRef("Mew ex", "152", "Pokemon 30th Celebration", None, "me55-152"))
        self.assertEqual((got.tcgplayer_id, got.source, pk, cat.pkmn_requests), ("900152", "justtcg", [], 0))

    def test_a_card_justtcg_does_not_have_is_searched_once_then_remembered_for_the_week(self):
        api = FakeApi([])
        rig = Rig(self, api, NO_ID)
        res = rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertFalse(res.priced)
        self.assertIn("JustTCG", res.reason)
        self.assertEqual(len(api.searches), 1)
        rig.make()
        rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        rig.clock.t += 8 * 86400       # the miss and the search answer both expire: asked again
        rig.make()
        rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertEqual(len(api.searches), 2)

    def test_search_answers_are_cached_even_across_cards_in_one_run(self):
        api = FakeApi([MEW])
        rig = Rig(self, api, NO_ID)
        rig.catalog.find_tcgplayer_id(CardRef("Mew ex", "152", "Pokemon 30th Celebration", "Holo", "me55-152"))
        rig.catalog.find_tcgplayer_id(CardRef("Mew ex", "152", "Pokemon 30th Celebration", None, "me55-152"))
        self.assertEqual(len(api.searches), 1)

    def test_hits_must_match_name_number_and_set_and_never_guess(self):
        w = parse_variant_tag(None)
        pick = CardCatalog.pick_hit
        sets = ["Pokemon Test Set"]
        a = jc(1, "Testmon", "Test Set", "1/100", ["Holofoil"])
        self.assertEqual(pick(hit(a), "Testmon", "001", sets, w), ("1", ""))
        self.assertIsNone(pick(hit(jc(2, "Testmon", "Test Set", "2/100", ["Holofoil"])), "Testmon", "1", sets, w)[0])
        self.assertIsNone(pick(hit(jc(3, "Testmon", "Elsewhere", "1/100", ["Holofoil"])), "Testmon", "1", sets, w)[0])
        self.assertIsNone(pick(hit(jc(4, "Other", "Test Set", "1/100", ["Holofoil"])), "Testmon", "1", sets, w)[0])
        pid, why = pick(hit(a, jc(5, "Testmon", "Test Set", "1/100", ["Holofoil"])), "Testmon", "1", sets, w)
        self.assertIsNone(pid)
        self.assertIn("2 different products", why)

    def test_an_untagged_row_takes_the_plain_product_over_a_stamped_one(self):
        plain = jc(1, "Testmon", "Test Set", "9", ["Holofoil"])
        stamped = jc(2, "Testmon - 9 (Pokemon Center Exclusive)", "Test Set", "9", ["Holofoil"])
        self.assertEqual(CardCatalog.pick_hit(hit(stamped, plain), "Testmon", "9", ["Test Set"], parse_variant_tag(None))[0], "1")

    def test_the_closest_set_wins(self):
        a = jc(1, "Testmon", "Base Set", "8", ["Holofoil"])
        b = jc(2, "Testmon", "Base Set (Shadowless)", "8", ["Holofoil"])
        self.assertEqual(CardCatalog.pick_hit(hit(b, a), "Testmon", "8", ["Base Set"], parse_variant_tag(None))[0], "1")

    def test_no_justtcg_key_and_no_pkmnprices_key_is_a_clear_miss(self):
        got = CardCatalog(FakeFetch(NO_ID)).find_tcgplayer_id(CardRef("Mew ex", "152", "Pokemon 30th Celebration", None, "me55-152"))
        self.assertIsNone(got.tcgplayer_id)
        self.assertIn("no JustTCG key", got.reason)
        self.assertIn("no PkmnPrices key", got.reason)


class PrintingAwareSwap(unittest.TestCase):
    KEY = "pokemonbaseset|8|machamp|holo"
    FIRST = jc(42425, "Machamp", "Base Set (Shadowless)", "8/102", ["1st Edition Holofoil"], 300.0)
    UNLIMITED = jc(106999, "Machamp", "Base Set", "8/102", ["Holofoil"], 40.0)
    OTHER = jc(7, "Machamp", "Jungle", "8/64", ["Holofoil"], 5.0)

    def price(self, rig):
        return rig.price("Machamp", "8", "Pokemon Base Set", "Holo")

    def test_the_first_edition_only_id_is_swapped_for_the_product_with_the_wanted_printing(self):
        api = FakeApi([self.FIRST, self.UNLIMITED, self.OTHER])
        rig = Rig(self, api, registry={self.KEY: ("42425", "tcgdex")})
        res = self.price(rig)
        self.assertEqual((res.priced, res.cents, res.tcgplayer_id, res.printing), (True, 4000, "106999", Printing.HOLOFOIL))
        self.assertEqual(rig.registry.cards[self.KEY]["id"], "106999")
        self.assertEqual(rig.registry.cards[self.KEY]["source"], "justtcg")
        self.assertEqual([[i["tcgplayerId"] for i in b] for b in api.batches], [["42425"], ["106999"]])
        self.assertEqual(len(api.searches), 1)
        rig.make()   # next build starts from the better id: no search, no wasted batch
        self.assertEqual(self.price(rig).tcgplayer_id, "106999")
        self.assertEqual((len(api.searches), len(api.batches)), (1, 2))

    def test_without_a_better_product_the_card_stays_unpriced_and_is_not_searched_again(self):
        api = FakeApi([self.FIRST, self.OTHER])
        rig = Rig(self, api, registry={self.KEY: ("42425", "tcgdex")})
        res = self.price(rig)
        self.assertFalse(res.priced)
        self.assertIn("no printing matching 'Holo'", res.reason)
        self.assertEqual(rig.registry.cards[self.KEY]["id"], "42425")
        rig.make()
        self.price(rig)
        self.assertEqual(len(api.searches), 1)

    def test_a_hand_pinned_id_is_never_swapped_and_costs_no_search(self):
        api = FakeApi([self.FIRST, self.UNLIMITED])
        rig = Rig(self, api, registry={self.KEY: ("42425", "manual")})
        res = self.price(rig)
        self.assertFalse(res.priced)
        self.assertEqual((rig.registry.cards[self.KEY]["id"], len(api.searches)), ("42425", 0))

    def test_a_product_that_already_has_the_printing_is_left_alone(self):
        api = FakeApi([self.UNLIMITED])
        rig = Rig(self, api, registry={self.KEY: ("106999", "tcgdex")})
        self.assertEqual(self.price(rig).cents, 4000)
        self.assertEqual(len(api.searches), 0)

    def test_an_untagged_card_on_a_first_edition_only_product_is_swapped_too(self):
        api = FakeApi([self.FIRST, self.UNLIMITED])
        rig = Rig(self, api, registry={"pokemonbaseset|8|machamp|": ("42425", "tcgdex")})
        res = rig.price("Machamp", "8", "Pokemon Base Set")
        self.assertEqual((res.tcgplayer_id, res.cents), ("106999", 4000))

    def test_a_first_edition_row_is_not_moved_off_the_first_edition_product(self):
        api = FakeApi([self.FIRST, self.UNLIMITED])
        rig = Rig(self, api, registry={"pokemonbaseset|8|machamp|1stedition": ("42425", "tcgdex")})
        res = rig.price("Machamp", "8", "Pokemon Base Set", "1st Edition")
        self.assertEqual((res.tcgplayer_id, res.cents, len(api.searches)), ("42425", 30000, 0))

    def test_a_first_run_lookup_prefers_a_product_with_the_printing(self):
        api = FakeApi([self.FIRST, self.UNLIMITED])
        cat = Rig(self, api, {"dexcard_en_base1-8.json": {"id": "base1-8", "set": {"name": "Base Set"}, "pricing": {}}}).catalog
        got = cat.find_tcgplayer_id(CardRef("Machamp", "8", "Pokemon Base Set (Shadowless)", "Holo", "base1-8"))
        self.assertEqual((got.tcgplayer_id, got.source), ("106999", "justtcg"))

    def test_printing_fits(self):
        holo, first = parse_variant_tag("Holo"), parse_variant_tag("1st Edition")
        P = Printing
        self.assertFalse(printing_fits(holo, [P.FIRST_EDITION_HOLOFOIL]))
        self.assertTrue(printing_fits(holo, [P.FIRST_EDITION_HOLOFOIL, P.HOLOFOIL]))
        self.assertTrue(printing_fits(first, [P.FIRST_EDITION_HOLOFOIL]))
        self.assertFalse(printing_fits(parse_variant_tag(None), [P.FIRST_EDITION_HOLOFOIL]))
        self.assertTrue(printing_fits(parse_variant_tag(None), [P.REVERSE_HOLOFOIL]))
        self.assertTrue(printing_fits(holo, []))
        self.assertTrue(printing_fits(parse_variant_tag("Jumbo"), [P.FIRST_EDITION_HOLOFOIL]))


class AuthWarnings(unittest.TestCase):
    def test_a_rejected_justtcg_key_is_warned_about_once_without_the_key(self):
        for status in (401, 403):
            warnings = []
            client = JustTcgClient(SECRET, request=FakeApi([], status), pace=0, sleep=lambda s: None, warn=warnings.append)
            out = client.fetch([(str(i), Condition.NM) for i in range(45)])   # three requests
            with self.assertRaises(ProviderError) as e:
                client.search_cards("Mew ex", "152")
            self.assertEqual(len(warnings), 1)
            self.assertIn(f"HTTP {status}", warnings[0])
            self.assertIn("JUSTTCG_API_KEY", warnings[0])
            self.assertNotIn(SECRET, warnings[0] + str(e.exception) + repr(out))
            self.assertTrue(e.exception.auth)

    def test_a_search_after_a_rejected_key_sends_nothing_and_the_miss_is_not_remembered(self):
        api = FakeApi([], 401)
        rig = Rig(self, api, NO_ID)
        res = rig.price("Mew ex", "152", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        rig.price("Mew ex", "153", "Pokemon 30th Celebration", tcgdex_id="me55-152")
        self.assertFalse(res.priced)
        self.assertEqual((len(api.headers), len(rig.warnings)), (1, 1))
        self.assertEqual(rig.registry.misses, {})
        self.assertNotIn(SECRET, " ".join(rig.warnings))

    def test_a_rejected_pkmnprices_key_is_warned_about_once_and_not_asked_again(self):
        calls, warnings = [], []
        cat = CardCatalog(FakeFetch(NO_ID), "pk-secret", None, lambda url, **kw: calls.append(url) or HttpResult(401, {"error": "x"}, {}),
                          warn=warnings.append)
        for n in ("152", "153"):
            got = cat.find_tcgplayer_id(CardRef("Mew ex", n, "Pokemon 30th Celebration", None, "me55-152"))
        self.assertEqual((len(calls), len(warnings)), (1, 1))
        self.assertIn("PKMNPRICES_API_KEY", warnings[0])
        self.assertNotIn("pk-secret", warnings[0])
        self.assertFalse(got.transient)

    def test_batch_prices_and_quota_tracking_are_unchanged_by_searching(self):
        api = FakeApi([jc(1, "A", "S", "1", ["Holofoil"]), jc(2, "B", "S", "2", ["Holofoil"])])
        client = JustTcgClient("k", request=api, pace=0, sleep=lambda s: None)
        client.search_cards("A", "1")
        out = client.fetch([("1", Condition.NM), ("2", Condition.NM)])
        self.assertEqual((client.requests_made, client.searches_made, client.cards_sent, len(api.batches)), (2, 1, 2, 1))
        self.assertEqual([out[(p, Condition.NM)].found for p in ("1", "2")], [True, True])


if __name__ == "__main__":
    unittest.main()
