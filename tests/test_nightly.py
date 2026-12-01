"""Tests for the nightly refresh (hosted/vb_hosted/nightly.py) and per-card price history (build.py). Fake data only."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "hosted"))

import build  # noqa: E402
from vb_hosted import keys, nightly  # noqa: E402
from vb_hosted.builds import Builds  # noqa: E402
from vb_hosted.storage import MemoryObjects, MemoryTable, RecordingInvoker  # noqa: E402


class Nightly(unittest.TestCase):
    def setUp(self):
        self.objects, self.table, self.inv = MemoryObjects(), MemoryTable(), RecordingInvoker()
        self.builds = Builds(self.table, self.inv, lambda: 1_000_000)
        for sub in ("u1", "u2", "u3"):
            self.objects.put(keys.collection(sub), b"id\n", "text/csv")
        self.objects.put(keys.history("u1") + "2026-11-30.json", b"{}", "application/json")
        self.objects.put(keys.view("u4"), b"", "text/javascript")   # a page but no collection: skipped

    def run_once(self):
        return nightly.run(self.objects, self.table, self.builds, log=lambda s: None)

    def test_full_build_for_each_account_with_a_collection(self):
        out = self.run_once()
        self.assertEqual(out, {"users": 3, "started": 3, "queued": 0, "disabled": 0, "failed": 0})
        self.assertEqual(sorted(c["sub"] for c in self.inv.calls), ["u1", "u2", "u3"])
        self.assertTrue(all(c["mode"] == "full" for c in self.inv.calls))

    def test_overlap_with_a_running_build_queues_one_more(self):
        self.builds.request("u1", "full")   # a manual refresh still running
        out = self.run_once()
        self.assertEqual((out["started"], out["queued"]), (2, 1))
        self.assertEqual([c["sub"] for c in self.inv.calls].count("u1"), 1)
        self.assertTrue(self.table.build_status("u1").get("again"))
        self.run_once()   # a second run the same night adds nothing new for u1
        self.assertEqual([c["sub"] for c in self.inv.calls].count("u1"), 1)

    def test_disabled_accounts_and_failures_are_skipped(self):
        self.table.set_disabled("u2", True, 0)
        with mock.patch.object(self.builds, "request", side_effect=lambda sub, mode: (_ for _ in ()).throw(RuntimeError()) if sub == "u3"
                               else Builds.request(self.builds, sub, mode)):
            out = self.run_once()
        self.assertEqual((out["started"], out["disabled"], out["failed"]), (1, 1, 1))

    def test_user_limits_are_not_used(self):
        self.run_once()
        self.assertEqual(self.table.counters, {})


def entry(pc, unit, cond="NM", grade="Raw", unverified=None, qty=1, key=None):
    price = {"cond": cond, "pid": "t" + pc, "printing": "Holofoil", "state": "priced"}
    if unverified:
        price.update(state="fallback", unverified=unverified)
    return {"key": key or f"{pc}|{grade}|{cond}|{qty}", "pcId": pc, "grade": grade, "qty": qty, "unitCents": unit, "valueCents": unit * qty,
            "product": "Testmon #1", "console": "Pokemon Test Set", "price": price}


class PriceHistory(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = mock.patch.object(build, "HISTORY", d.name)
        p.start()
        self.addCleanup(p.stop)
        self.dir = d.name

    def snap(self, date, entries):
        with mock.patch("sys.stderr"):
            return build.save_snapshot("collection.csv", entries, date, date)

    def test_one_point_per_card_per_day_and_reruns_overwrite(self):
        self.snap("2026-12-01", [entry("1", 100), entry("2", 500)])
        self.snap("2026-12-02", [entry("1", 120), entry("2", 500)])
        h = self.snap("2026-12-02", [entry("1", 130), entry("2", 450, qty=2, key="moved row")])   # same day again
        pc = h["perCard"]
        self.assertEqual(pc["dates"], ["2026-12-01", "2026-12-02"])
        self.assertEqual(pc["cards"]["1|Raw|NM"], [100, 130])
        self.assertEqual(pc["cards"]["2|Raw|NM"], [500, 450])   # card key survives a row-key change
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "collection"))), ["2026-12-01.json", "2026-12-02.json"])

    def test_snapshot_item_keeps_source_and_verified_flag(self):
        e = entry("3", 1015, unverified=["price $56.91 vs $10.15 on the export"])
        self.snap("2026-12-01", [e, entry("4", 50, cond="LP")])
        with open(os.path.join(self.dir, "collection", "2026-12-01.json")) as f:
            items = json.load(f)["items"]
        it = items[e["key"]]
        self.assertEqual((it["ck"], it["t"], it["src"], it["ok"], it["pr"]), ("3|Raw|NM", "t3", "fallback", False, "Holofoil"))
        self.assertTrue(next(v for v in items.values() if v["pc"] == "4")["ok"])
        self.assertEqual(e["ck"], "3|Raw|NM")

    def test_cards_missing_on_a_day_are_none_and_old_snapshots_are_ignored(self):
        os.makedirs(os.path.join(self.dir, "collection"))
        with open(os.path.join(self.dir, "collection", "2026-11-30.json"), "w") as f:
            json.dump({"date": "2026-11-30", "items": {"x": {"u": 9, "pc": "1", "g": "Raw"}}}, f)   # before card keys
        self.snap("2026-12-01", [entry("1", 100)])
        h = self.snap("2026-12-02", [entry("1", 110), entry("5", 70)])
        self.assertEqual(h["perCard"]["cards"], {"1|Raw|NM": [None, 100, 110], "5|Raw|NM": [None, None, 70]})

    def test_series_is_capped(self):
        snaps = [{"date": f"2026-01-{d:02d}", "items": {"k": {"ck": "a", "u": d}}} for d in range(1, 31)]
        s = build.card_series(snaps, days=7)
        self.assertEqual((len(s["dates"]), s["cards"]["a"]), (7, list(range(24, 31))))


if __name__ == "__main__":
    unittest.main()
