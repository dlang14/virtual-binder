"""Tests for how long cached TCGdex answers are trusted (scripts/freshness.py) and the local server's catalog cache
(scripts/serve.py cached_fetcher). Fake payloads only; temp files only; no network.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import serve  # noqa: E402
from freshness import REFRESH, SEARCH_TTL, SETS_TTL, catalog_max_age, may_change, server_max_age  # noqa: E402
from pricing.net import HttpResult  # noqa: E402

TODAY = date(2026, 12, 10)
PICTURED = {"id": "x-1", "image": "https://img.test/x-1"}


class MayChange(unittest.TestCase):
    def test_a_set_with_a_card_that_has_no_image_yet(self):
        self.assertTrue(may_change({"releaseDate": "2016-01-01", "cards": [PICTURED, {"id": "x-2"}]}, TODAY))

    def test_a_recent_set_can_still_gain_cards_and_an_old_complete_one_cannot(self):
        self.assertTrue(may_change({"releaseDate": "2026-09-16", "cards": [PICTURED]}, TODAY))
        self.assertFalse(may_change({"releaseDate": "2016-01-01", "cards": [PICTURED]}, TODAY))
        self.assertFalse(may_change({"cards": [PICTURED]}, TODAY))   # no release date and nothing missing

    def test_a_card_without_an_image_or_a_tcgplayer_id(self):
        pid = {"pricing": {"tcgplayer": {"normal": {"productId": 7}}}}
        self.assertTrue(may_change({"id": "x-1", **pid}))
        self.assertTrue(may_change(dict(PICTURED)))
        self.assertFalse(may_change({**PICTURED, **pid}))
        self.assertFalse(may_change({**PICTURED, "variants_detailed": [{"type": "holo", "thirdParty": {"tcgplayer": 7}}]}))

    def test_max_age_by_cache_name(self):
        self.assertEqual(catalog_max_age("dexsearch_testmon__.json", []), SEARCH_TTL)
        self.assertEqual(catalog_max_age("tcgdex_sets_en.json", []), SETS_TTL)   # Add cards sorts by it
        self.assertEqual(catalog_max_age("tcgdex_serie_en_tcgp.json", {}), SETS_TTL)

    def test_the_server_asks_for_a_complete_card_again_for_its_price(self):
        complete = {**PICTURED, "variants_detailed": [{"type": "holo", "thirdParty": {"tcgplayer": 7}}]}
        self.assertIsNone(catalog_max_age("dexcard_en_x-1.json", complete))     # the build keeps it: ids don't change
        self.assertEqual(server_max_age("dexcard_en_x-1.json", complete), REFRESH)   # search shows and sorts by its price
        self.assertEqual(server_max_age("dexsearch_testmon__.json", []), SEARCH_TTL)
        self.assertEqual(catalog_max_age("dex_en_mep.json", {"cards": [{"id": "mep-1"}]}), REFRESH)
        self.assertEqual(catalog_max_age("dexcard_en_mep-1.json", {"id": "mep-1"}), REFRESH)
        self.assertIsNone(catalog_max_age("dex_en_base1.json", {"releaseDate": "1999-01-09", "cards": [PICTURED]}))
        self.assertIsNone(catalog_max_age("ptcg_me55c_1.json", {"data": []}))


class ServerCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.addCleanup(setattr, serve, "request_json", serve.request_json)
        self.answer, self.asked = HttpResult(0, None, {}), []
        serve.request_json = lambda url, **kw: self.asked.append(url) or self.answer
        self.fetch = serve.cached_fetcher(self.dir)

    def cache(self, name, data, age):
        path = os.path.join(self.dir, name)
        with open(path, "w") as fh:
            json.dump(data, fh)
        t = time.time() - age
        os.utime(path, (t, t))

    def test_a_set_that_may_change_is_asked_again_after_a_few_days(self):
        self.cache("dex_en_mep.json", {"cards": [{"id": "mep-1"}]}, REFRESH + 60)
        self.answer = HttpResult(200, {"cards": [{"id": "mep-1"}, {"id": "mep-2"}]}, {})
        self.assertEqual(len(self.fetch("https://tcgdex.test/sets/mep", "dex_en_mep.json")["cards"]), 2)
        with open(os.path.join(self.dir, "dex_en_mep.json")) as fh:
            self.assertEqual(len(json.load(fh)["cards"]), 2)
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".tmp")], [])

    def test_when_tcgdex_does_not_answer_the_cached_copy_is_used(self):
        self.cache("dex_en_mep.json", {"cards": [{"id": "mep-1"}]}, REFRESH + 60)
        self.assertEqual(self.fetch("https://tcgdex.test/sets/mep", "dex_en_mep.json"), {"cards": [{"id": "mep-1"}]})
        self.assertEqual(len(self.asked), 1)

    def test_a_complete_old_set_and_a_fresh_one_are_not_asked_again(self):
        self.cache("dex_en_base1.json", {"releaseDate": "1999-01-09", "cards": [PICTURED]}, 400 * 86400)
        self.cache("dex_en_mep.json", {"cards": [{"id": "mep-1"}]}, 60)
        self.fetch("https://tcgdex.test/sets/base1", "dex_en_base1.json")
        self.fetch("https://tcgdex.test/sets/mep", "dex_en_mep.json")
        self.assertEqual(self.asked, [])

    def test_a_damaged_file_is_fetched_again(self):
        with open(os.path.join(self.dir, "dexcard_en_x-1.json"), "w") as fh:
            fh.write("{not json")
        self.answer = HttpResult(200, PICTURED, {})
        self.assertEqual(self.fetch("https://tcgdex.test/cards/x-1", "dexcard_en_x-1.json"), PICTURED)


if __name__ == "__main__":
    unittest.main()
