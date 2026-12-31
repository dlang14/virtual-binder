"""Tests for the image fill (scripts/imagefill.py and its lookups in scripts/build.py). Fake cards and fake
lookups only; temp files only; no network.

Run:  python3 -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import build  # noqa: E402
from imagefill import FAILED, FOUND, MISS, RETRY_MISS, ImageFill  # noqa: E402

DAY = 86400


def row(pc="1", match_id="tst-1", **match):
    return {"pcId": pc, "name": "Testmon", "number": "1", "console": "Pokemon Test Set",
            "match": {"id": match_id, "set": "tst", "number": "1", "source": "TCGdex", **match} if match_id else None}


class Lookup:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, e):
        self.calls.append(e["pcId"])
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Clock:
    def __init__(self):
        self.now = 1_800_000_000

    def __call__(self):
        return self.now


class ImageFillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "images.json")
        self.clock = Clock()

    def fill(self, db, pc=None, **kw):
        return ImageFill(self.path, db, pc, clock=self.clock, **kw)

    def test_a_found_image_is_saved_and_never_looked_up_again(self):
        db = Lookup((FOUND, {"img": "big.png", "thumb": "small.png"}))
        f = self.fill([db])
        self.assertEqual(f.find(row()), {"img": "big.png", "thumb": "small.png", "source": "db"})
        f.save()
        self.clock.now += 365 * DAY
        again = self.fill([db])
        self.assertEqual(again.find(row())["img"], "big.png")
        self.assertEqual(db.calls, ["1"])
        self.assertEqual(again.stats["cached"], 1)

    def test_pricecharting_is_tried_after_the_card_databases(self):
        db, pc = Lookup((MISS, None)), Lookup((FOUND, {"img": "pc.jpg", "page": "https://example.test/p"}))
        hit = self.fill([db], pc).find(row())
        self.assertEqual((hit["source"], hit["thumb"], hit["page"]), ("pc", "pc.jpg", "https://example.test/p"))

    def test_none_anywhere_waits_before_asking_again(self):
        db, pc = Lookup((MISS, None)), Lookup((MISS, None))
        f = self.fill([db], pc)
        self.assertIsNone(f.find(row()))
        f.save()
        self.clock.now += RETRY_MISS - 60
        f = self.fill([db], pc)
        self.assertIsNone(f.find(row()))
        self.assertEqual((len(db.calls), f.stats["known_missing"]), (1, 1))
        self.clock.now += 120
        self.fill([db], pc).find(row())
        self.assertEqual(len(db.calls), 2)

    def test_a_failed_request_is_retried_on_the_next_build(self):
        db = Lookup((FAILED, None), (FOUND, {"img": "late.png"}))
        f = self.fill([db])
        self.assertIsNone(f.find(row()))
        f.save()
        self.assertFalse(os.path.exists(self.path))   # nothing worth remembering
        self.assertEqual(self.fill([db]).find(row())["img"], "late.png")

    def test_with_skip_failed_a_failure_is_not_retried_for_a_while(self):
        db = Lookup((FAILED, None), (FOUND, {"img": "late.png"}))
        f = self.fill([db], skip_failed=3600)
        f.find(row())
        f.save()
        self.assertIsNone(self.fill([db], skip_failed=3600).find(row()))
        self.assertEqual(len(db.calls), 1)
        self.clock.now += 3601
        self.assertEqual(self.fill([db], skip_failed=3600).find(row())["img"], "late.png")

    def test_a_source_that_keeps_failing_is_left_alone_for_the_rest_of_the_build(self):
        pc = Lookup((FAILED, None))
        f = self.fill([], pc)
        for n in "12345":
            f.find(row(n))
        self.assertEqual((pc.calls, f.stats["deferred"]), (["1", "2", "3"], 2))

    def test_a_failing_source_does_not_stop_the_others_in_its_group(self):
        flaky = Lookup((FAILED, None))      # e.g. the Pokemon TCG API on a bad day
        steady = Lookup((MISS, None), (MISS, None), (MISS, None), (FOUND, {"img": "tcgp.jpg"}))
        f = self.fill([flaky, steady])
        hits = [f.find(row(n)) for n in "12345"]
        self.assertEqual((flaky.calls, steady.calls), (["1", "2", "3"], ["1", "2", "3", "4", "5"]))
        self.assertEqual(hits[3]["img"], "tcgp.jpg")
        self.assertNotIn("1|tst-1", f.rows)   # a row the flaky source failed for is asked again by the next build

    def test_a_source_left_out_this_build_is_still_asked_later(self):
        db, pc = Lookup((MISS, None)), Lookup((FOUND, {"img": "pc.jpg"}))
        f = self.fill([db], None)          # e.g. a build run with --no-pc-photos
        f.find(row())
        f.save()
        hit = self.fill([db], pc).find(row())
        self.assertEqual(hit["img"], "pc.jpg")
        self.assertEqual(len(db.calls), 1)  # the database already said no recently

    def test_lookups_stop_at_the_budget_and_the_rest_wait(self):
        db = Lookup((MISS, None))
        f = self.fill([db], max_lookups=2)
        for pc in "123":
            f.find(row(pc))
        self.assertEqual((db.calls, f.stats["deferred"]), (["1", "2"], 1))

    def test_pricecharting_has_its_own_budget(self):
        pc = Lookup((MISS, None))
        f = self.fill([], pc, max_pc=1)
        f.find(row("1"))
        f.find(row("2"))
        self.assertEqual(pc.calls, ["1"])

    def test_lookups_stop_at_the_time_limit(self):
        def slow(e):
            self.clock.now += 100
            return MISS, None
        f = self.fill([slow], seconds=150)
        for pc in "123":
            f.find(row(pc))
        self.assertEqual((f.used, f.stats["deferred"]), (2, 1))

    def test_zero_budget_uses_only_earlier_finds(self):
        found = Lookup((FOUND, {"img": "x.png"}))
        f = self.fill([found])
        f.find(row("1"))
        f.save()
        f = self.fill([found], max_lookups=0)
        self.assertEqual(f.find(row("1"))["img"], "x.png")
        self.assertIsNone(f.find(row("2")))
        self.assertEqual(found.calls, ["1"])

    def test_lookups_that_do_not_apply_cost_nothing(self):
        db = Lookup(None)
        f = self.fill([db], max_lookups=1)
        f.find(row("1", match_id=None))
        f.find(row("2", match_id=None))
        self.assertEqual(f.used, 0)

    def test_a_different_match_is_a_different_card(self):
        db = Lookup((FOUND, {"img": "a.png"}), (FOUND, {"img": "b.png"}))
        f = self.fill([db])
        f.find(row("1", "tst-1"))
        self.assertEqual(f.find(row("1", "tst-2"))["img"], "b.png")

    def test_a_damaged_cache_file_is_ignored(self):
        with open(self.path, "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.fill([Lookup((FOUND, {"img": "x.png"}))]).find(row())["img"], "x.png")


class BuildLookups(unittest.TestCase):
    """The lookups in scripts/build.py, with the network replaced."""

    def setUp(self):
        self.answers, self.urls = {}, []
        real_get, real_pc = build.get_json, build.pc_photo
        self.addCleanup(setattr, build, "get_json", real_get)
        self.addCleanup(setattr, build, "pc_photo", real_pc)
        build.get_json = self.fake_get
        self.pools = {"Pokemon Test Set": {"cfg": {"ptcg": ["tst"], "dex": ["tst"]}},
                      "Pokemon Classic Test": {"cfg": {"ptcg": ["new"], "dex": ["new"], "classic_dex": ["new-c"]}},
                      "Pokemon Japanese Test": {"cfg": {"dex": ["JT"], "lang": "ja", "number_only": True}}}
        (self.dex, self.orig, self.tcgp, self.ptcg), self.pc = build.image_lookups(self.pools)

    def fake_get(self, url, cache_name, max_age=None, tries=5, timeout=60, stale_ok=False):
        self.urls.append(url)
        for part, answer in self.answers.items():
            if part in url:
                return answer
        return None

    def test_tcgdex_is_asked_for_the_card_itself(self):
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"image": "https://assets.example.test/tst/1"}
        self.assertEqual(self.dex(row()), (FOUND, {"img": "https://assets.example.test/tst/1/high.webp",
                                                   "thumb": "https://assets.example.test/tst/1/low.webp"}))
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"name": "Testmon"}
        self.assertEqual(self.dex(row()), (MISS, None))
        self.assertIsNone(self.dex(row(source="Pokemon TCG API")))

    def test_pokemon_tcg_api_only_in_the_rows_own_sets_and_only_the_same_card(self):
        self.answers["pokemontcg.io"] = {"data": [
            {"name": "Othermon", "number": "1", "images": {"small": "o.png", "large": "O.png"}},
            {"name": "Testmon", "number": "1", "images": {"small": "t.png", "large": "T.png"}}]}
        self.assertEqual(self.ptcg(row()), (FOUND, {"img": "T.png", "thumb": "t.png"}))
        self.assertIn("set.id%3Atst", self.urls[-1])
        self.answers["pokemontcg.io"] = {"data": [{"name": "Othermon", "number": "1", "images": {"small": "o.png"}}]}
        self.assertEqual(self.ptcg(row()), (MISS, None))
        self.assertIsNone(self.ptcg({**row(), "console": "Pokemon Japanese Test"}))
        self.assertIsNone(self.ptcg({**row(match_id=None), "console": "Pokemon Unmapped Promos"}))

    def test_a_failed_request_reads_as_failed_not_missing(self):
        self.assertEqual(self.dex(row()), (FAILED, None))
        self.assertEqual(self.ptcg(row()), (FAILED, None))

    def test_classic_reprints_borrow_the_original_print(self):
        e = {**row(), "console": "Pokemon Classic Test"}
        e["match"]["set"] = "new-c"
        self.answers["pokemontcg.io"] = {"data": [{"name": "Testmon", "number": "1", "images": {"small": "s.png", "large": "L.png"}}]}
        self.assertEqual(self.orig(e), (FOUND, {"img": "L.png", "thumb": "s.png"}))
        self.assertIsNone(self.orig(row()))

    def test_the_pokemon_tcg_api_is_also_asked_with_its_hyphenated_ex_and_gx_spelling(self):
        e = {**row(), "name": "Testmon GX", "console": "Pokemon Classic Test"}
        e["match"]["set"] = "new-c"
        self.answers["name%3A%22Testmon-GX%22"] = {"data": [{"id": "old-1", "name": "Testmon-GX", "number": "1", "images": {"small": "s.png", "large": "L.png"}}]}
        self.answers["name%3A%22Testmon+GX%22"] = {"data": []}
        self.assertEqual(self.orig(e), (FOUND, {"img": "L.png", "thumb": "s.png"}))
        self.assertEqual(build.ptcg_search("Testmon GX", "1"), {"id": "old-1", "img": "L.png", "thumb": "s.png"})

    def test_a_classic_reprint_beats_a_weak_name_match_and_uses_its_printed_number_between_namesakes(self):
        cards = [{"id": "new-c-001", "name": "Testmon", "number": "001", "set": "new-c", "img": None, "thumb": None},
                 {"id": "new-c-002", "name": "Testmon", "number": "002", "set": "new-c", "img": None, "thumb": None}]
        real_set, real_printed = build.dex_set, dict(build.PRINTED_NUMBERS)
        self.addCleanup(setattr, build, "dex_set", real_set)
        self.addCleanup(build.PRINTED_NUMBERS.update, real_printed)
        build.dex_set = lambda sid, lang="en": cards
        build.PRINTED_NUMBERS.update({"new-c-001": "5", "new-c-002": "9"})
        self.answers["pokemontcg.io"] = {"data": [{"id": "old-9", "name": "Testmon", "number": "9", "images": {"small": "s.png", "large": "L.png"}}]}
        card, conf, method = build.classic_reprint({"classic_dex": ["new-c"]}, "Testmon", "9")
        self.assertEqual((card["id"], card["img"], conf), ("new-c-002", "L.png", 0.75))
        self.assertIsNone(build.classic_reprint({"classic_dex": ["new-c"]}, "Othermon", "9"))

    def classic_set(self):
        """Map the test classic set to a Pokemon TCG API set of its own, as 30th-c maps to me55c, for one test."""
        build.CLASSIC_PTCG["new-c"] = "newc"
        self.addCleanup(build.CLASSIC_PTCG.pop, "new-c")
        real_printed = dict(build.PRINTED_NUMBERS)
        self.addCleanup(build.PRINTED_NUMBERS.update, real_printed)
        build.PRINTED_NUMBERS.update({"new-c-001": "5", "new-c-002": "9"})

    def test_classic_reprints_use_the_reprints_own_picture_before_the_original_print(self):
        self.classic_set()
        e = {**row(match_id="new-c-002", apiName="Testmon"), "console": "Pokemon Classic Test", "number": "9"}
        e["match"]["set"] = "new-c"
        self.answers["set.id%3Anewc"] = {"data": [
            {"id": "newc-9a", "name": "Othermon", "number": "9", "images": {"small": "o.png", "large": "O.png"}},
            {"id": "newc-9b", "name": "Testmon", "number": "9", "images": {"small": "own.png", "large": "OWN.png"}},
            {"id": "newc-5", "name": "Testmon", "number": "5", "images": {"small": "five.png", "large": "FIVE.png"}}]}
        self.answers["name%3A%22Testmon%22"] = {"data": [{"name": "Testmon", "number": "9", "images": {"small": "s.png", "large": "L.png"}}]}
        self.assertEqual(self.orig(e), (FOUND, {"img": "OWN.png", "thumb": "own.png"}))
        self.answers["set.id%3Anewc"] = {"data": [{"id": "newc-9a", "name": "Othermon", "number": "9", "images": {"small": "o.png"}}]}
        self.assertEqual(self.orig(e), (FOUND, {"img": "L.png", "thumb": "s.png"}))   # not in the set: the original print
        del self.answers["set.id%3Anewc"]
        self.assertEqual(self.orig(e), (FAILED, None))

    def test_classic_matching_shows_the_reprints_own_picture(self):
        self.classic_set()
        cards = [{"id": "new-c-001", "name": "Testmon", "number": "001", "set": "new-c", "img": None, "thumb": None},
                 {"id": "new-c-002", "name": "Testmon", "number": "002", "set": "new-c", "img": None, "thumb": None}]
        real_set = build.dex_set
        self.addCleanup(setattr, build, "dex_set", real_set)
        build.dex_set = lambda sid, lang="en": cards
        self.answers["set.id%3Anewc"] = {"data": [{"id": "newc-9", "name": "Testmon", "number": "9", "images": {"small": "own.png", "large": "OWN.png"}}]}
        card, conf, method = build.classic_reprint({"classic_dex": ["new-c"]}, "Testmon", "9")
        self.assertEqual((card["id"], card["img"], card["thumb"], conf), ("new-c-002", "OWN.png", "own.png", 0.75))
        self.assertIn("the reprint newc-9", method)

    def test_tcgplayer_product_image_for_a_card_tcgdex_has_an_id_but_no_image_for(self):
        real_state = build.image_state
        self.addCleanup(setattr, build, "image_state", real_state)
        checked = []
        build.image_state = lambda url: checked.append(url) or FOUND
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"name": "Testmon", "variants_detailed": [{"type": "holo", "thirdParty": {"tcgplayer": 713267}}]}
        self.assertEqual(self.tcgp(row()), (FOUND, {"img": "https://tcgplayer-cdn.tcgplayer.com/product/713267_in_1000x1000.jpg",
                                                    "thumb": "https://tcgplayer-cdn.tcgplayer.com/product/713267_400w.jpg"}))
        self.assertEqual(checked, ["https://tcgplayer-cdn.tcgplayer.com/product/713267_400w.jpg"])
        build.image_state = lambda url: MISS     # the CDN has no image for that id
        self.assertEqual(self.tcgp(row()), (MISS, None))
        build.image_state = lambda url: FAILED
        self.assertEqual(self.tcgp(row()), (FAILED, None))
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"name": "Testmon"}   # no TCGplayer id
        self.assertEqual(self.tcgp(row()), (MISS, None))
        del self.answers["tcgdex.net/v2/en/cards/tst-1"]
        self.assertEqual(self.tcgp(row()), (FAILED, None))
        self.assertIsNone(self.tcgp({**row(), "console": "Pokemon Japanese Test"}))
        self.assertIsNone(self.tcgp(row(match_id=None)))

    def test_tcgplayer_image_by_the_id_the_row_was_priced_by_when_tcgdex_has_none(self):
        real_state = build.image_state
        self.addCleanup(setattr, build, "image_state", real_state)
        build.image_state = lambda url: FOUND
        def priced(e, **price):
            return {**e, "price": {"state": "priced", "pid": "709969", **price}}
        def pid_of(res):
            return res and res[1] and res[1]["thumb"].split("/")[-1].split("_")[0]
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"name": "Testmon"}   # no image and no TCGplayer id
        self.assertEqual(pid_of(self.tcgp(priced(row()))), "709969")
        self.assertEqual(pid_of(self.tcgp(priced(row(), state="kept"))), "709969")
        self.assertEqual(pid_of(self.tcgp(priced(row(match_id=None)))), "709969")   # a card TCGdex's set list doesn't have yet
        for doubtful in ({"unverified": ["name"]}, {"state": "kept", "unverified": ["number"]}, {"state": "fallback"}, {"state": "none"}, {"pid": None}):
            self.assertEqual(self.tcgp(priced(row(), **doubtful)), (MISS, None), doubtful)   # never another card's picture
        self.assertIsNone(self.tcgp(priced(row(match_id=None), unverified=["name"])))
        self.assertIsNone(self.tcgp({**priced(row()), "console": "Pokemon Japanese Test"}))
        self.answers["tcgdex.net/v2/en/cards/tst-1"] = {"variants_detailed": [{"type": "holo", "thirdParty": {"tcgplayer": 713267}}]}
        self.assertEqual(pid_of(self.tcgp(priced(row()))), "713267")   # TCGdex's own id first
        del self.answers["tcgdex.net/v2/en/cards/tst-1"]   # TCGdex is down
        self.assertEqual(pid_of(self.tcgp(priced(row()))), "709969")
        self.assertEqual(self.tcgp(priced(row(), state="none")), (FAILED, None))

    def test_pricecharting_answers(self):
        for photo, want in (({"img": "1600.jpg", "thumb": "240.jpg", "page": "p", "status": 200}, FOUND),
                            ({"img": None, "status": 200}, MISS), ({"img": None, "status": 404}, MISS),
                            ({"img": None}, MISS), ({"img": None, "status": 0}, FAILED),
                            ({"img": None, "status": 429}, FAILED), ({"img": None, "status": 503}, FAILED)):
            build.pc_photo = lambda pc_id, photo=photo: photo
            self.assertEqual(self.pc(row())[0], want, photo)


class GetJsonCache(unittest.TestCase):
    """build.get_json's cache: an age limit that depends on what is cached, and the cached copy when a refetch fails."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("CACHE", tmp.name), ("_down", {})):
            self.addCleanup(setattr, build, name, getattr(build, name))
            setattr(build, name, value)
        self.addCleanup(setattr, build.urllib.request, "urlopen", build.urllib.request.urlopen)
        self.served, self.asked = None, 0
        build.urllib.request.urlopen = self.urlopen
        self.path = os.path.join(tmp.name, "dex_en_tst.json")
        self.write({"cards": [], "old": True}, age=10 * DAY)

    def urlopen(self, req, timeout=None):
        self.asked += 1
        if self.served is None:
            raise build.urllib.error.URLError("offline")
        return io.BytesIO(json.dumps(self.served).encode())

    def write(self, data, age):
        with open(self.path, "w") as fh:
            json.dump(data, fh)
        t = build.time.time() - age
        os.utime(self.path, (t, t))

    def get(self, **kw):
        with contextlib.redirect_stderr(io.StringIO()):
            return build.get_json("https://api.example.test/x", "dex_en_tst.json", tries=1, **kw)

    def test_an_age_limit_can_depend_on_the_cached_data(self):
        self.assertEqual(self.get(max_age=lambda d: None), {"cards": [], "old": True})   # kept for good
        self.assertEqual(self.asked, 0)
        self.served = {"cards": [], "new": True}
        self.assertEqual(self.get(max_age=lambda d: 3 * DAY), {"cards": [], "new": True})   # too old: asked again
        with open(self.path) as fh:
            self.assertEqual(json.load(fh), {"cards": [], "new": True})

    def test_a_failed_refetch_uses_the_cached_copy_only_when_asked_to(self):
        self.assertIsNone(self.get(max_age=DAY))
        self.assertEqual(self.get(max_age=DAY, stale_ok=True), {"cards": [], "old": True})
        build._down["api.example.test"] = 3   # a host given up on for this build still leaves the cached copy
        self.assertEqual(self.get(max_age=DAY, stale_ok=True), {"cards": [], "old": True})

    def test_a_damaged_cache_file_is_fetched_again(self):
        with open(self.path, "w") as fh:
            fh.write("{not json")
        self.served = {"cards": []}
        self.assertEqual(self.get(), {"cards": []})


if __name__ == "__main__":
    unittest.main()
