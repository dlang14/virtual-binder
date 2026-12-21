"""Wishlist TCGplayer search links (wishlist.js): numbers get the set total (GG38/GG70) when there's no product id.

Runs wishlist.js in node with a fake localStorage and TCGdex. Skipped when node isn't installed.
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JS = r'''
import fs from "node:fs"; import vm from "node:vm";
const store = {};
const ls = { getItem: k => k in store ? store[k] : null, setItem: (k, v) => { store[k] = String(v); } };
const cards = { "swsh12.5gg-GG38": { set: { cardCount: { official: 70 } } }, "swsh9tg-TG01": { set: { cardCount: { official: 30 } } } };
let calls = 0, fail = false;
const fetch = async (u) => { calls++; if (fail) throw new Error("net"); const j = cards[decodeURIComponent(u.split("/cards/")[1] || "")]; return { ok: !!j, status: 200, json: async () => j }; };
const VB = { $: () => ({ addEventListener() {}, hidden: true }), esc: s => String(s), money: c => "$" + c, registerTab() {} };
const ctx = { window: { VB }, VB, localStorage: ls, fetch, Promise, Date, JSON, console, encodeURIComponent };
vm.createContext(ctx);
const load = () => vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
load();
const W = VB.wishlist, q = u => decodeURIComponent(u.split("q=")[1] || u), out = {};
store["virtualBinder.wishlistPrices.v1"] = JSON.stringify({ "swsh12.5gg-GG38": { price: null, pid: "", image: "", t: Date.now() } });
const sui = { id: "swsh12.5gg-GG38", name: "Suicune V", number: "GG38" };
out.oldBefore = q(W.tcgplayerUrl(sui));
out.oldNeeds = W.needsFetch(sui.id);
await W.fetchCardPrice(sui.id);
out.suicune = q(W.tcgplayerUrl(sui));
out.newNeeds = W.needsFetch(sui.id);
const c1 = calls; await W.fetchCardPrice(sui.id); out.extraCalls = calls - c1;
await W.fetchCardPrice("swsh9tg-TG01");
out.tg = q(W.tcgplayerUrl({ id: "swsh9tg-TG01", name: "Pikachu", number: "TG01" }));
const f = (number, off, name = "X") => q(W.tcgplayerUrl({ name, number }, "", off));
Object.assign(out, {
  sv001: f("SV001", 122), sv1: f("SV1", 94), rc: f("RC5", 32), pad: f("025", 198), padTotal: f("001", 94),
  plain: f("4", 102), promo: f("SWSH001", 307, "Pikachu"), svp: f("SVP001", 225), slash: f("GG38/GG70", 70),
  setTotal: q(W.tcgplayerUrl({ name: "X", number: "GG38", setTotal: 70 })), noOfficial: f("GG38"),
  pid: W.tcgplayerUrl({ name: "X", number: "GG38" }, "12345", 70),
});
store["virtualBinder.wishlistPrices.v1"] = JSON.stringify({ old: { price: null, pid: "7", image: "", t: Date.now() } });
load(); fail = true;
out.keptOnFail = (await VB.wishlist.fetchCardPrice("old")).pid;
console.log(JSON.stringify(out));
'''


@unittest.skipUnless(shutil.which("node"), "node not installed")
class WishlistLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.mjs")
            with open(p, "w") as fh:
                fh.write(JS)
            r = subprocess.run(["node", p, os.path.join(ROOT, "wishlist.js")], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        cls.o = json.loads(r.stdout)

    def test_old_cache_refetches_once(self):
        self.assertEqual(self.o["oldBefore"], "Suicune V GG38")
        self.assertTrue(self.o["oldNeeds"])
        self.assertEqual(self.o["suicune"], "Suicune V GG38/GG70")
        self.assertFalse(self.o["newNeeds"])
        self.assertEqual(self.o["extraCalls"], 0)

    def test_formatting(self):
        o = self.o
        self.assertEqual(o["tg"], "Pikachu TG01/TG30")
        self.assertEqual(o["sv001"], "X SV001/SV122")
        self.assertEqual(o["sv1"], "X SV1/SV94")
        self.assertEqual(o["rc"], "X RC5/RC32")
        self.assertEqual(o["pad"], "X 025/198")
        self.assertEqual(o["padTotal"], "X 001/094")
        self.assertEqual(o["plain"], "X 4/102")
        self.assertEqual(o["promo"], "Pikachu SWSH001")
        self.assertEqual(o["svp"], "X SVP001")
        self.assertEqual(o["slash"], "X GG38/GG70")
        self.assertEqual(o["setTotal"], "X GG38/GG70")
        self.assertEqual(o["noOfficial"], "X GG38")
        self.assertEqual(o["pid"], "https://www.tcgplayer.com/product/12345")

    def test_failed_refresh_keeps_cached_record(self):
        self.assertEqual(self.o["keptOnFail"], "7")


if __name__ == "__main__":
    unittest.main()
