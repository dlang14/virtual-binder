"""Original-print images for cards TCGdex has no image for (Classic Collection reprints), from the Pokemon TCG API.

A reprint is found by name and the number it was first printed with (printed_numbers.json). Answers are cached under the
names the build uses (data/cache/ptcg_search_*.json), so both share them.
"""
from __future__ import annotations

import re
import time
import unicodedata
import urllib.parse
from typing import Callable, Dict, Optional

PTCG = "https://api.pokemontcg.io/v2/cards"


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", "and").replace("'", "").replace("\u2019", "")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def ptcg_spellings(name: str) -> list:
    """The name as given, then the Pokemon TCG API's spelling of EX and GX cards ("Genesect-EX"), which its phrase search needs."""
    return list(dict.fromkeys([name, re.sub(r" (EX|GX)$", r"-\1", name)]))


class OriginalImages:
    def __init__(self, fetch_json: Callable[[str, str], Optional[object]], printed_numbers: Dict[str, str], attempts: int = 3,
                 pause: float = 0.4):
        # The Pokemon TCG API often answers a request with a 5xx, so an unanswered query is asked again (answers are cached).
        self.fetch, self.printed, self.attempts, self.pause = fetch_json, printed_numbers, attempts, pause

    def _ask(self, url: str, name: str):
        for i in range(self.attempts):
            if i:
                time.sleep(self.pause)
            d = self.fetch(url, name)
            if d is not None:
                return d
        return None

    def find(self, card_id: str, name: str) -> Optional[Dict[str, str]]:
        """{'img', 'thumb'} of the card's first print, or None when it has no printed number or the API has no image."""
        number = self.printed.get(card_id)
        if not number:
            return None
        for i, spelled in enumerate(ptcg_spellings(name)):
            q = urllib.parse.urlencode({"q": f'name:"{spelled}" number:{number}', "pageSize": 10,
                                        "select": "id,name,number,images,set", "orderBy": "set.releaseDate"})
            d = self._ask(f"{PTCG}?{q}", f"ptcg_search_{norm_name(name).replace(' ', '_')}_{number}{'_h' * i}.json")
            have = [c for c in (d or {}).get("data", []) if (c.get("images") or {}).get("small")]   # type: ignore[union-attr]
            want = norm_name(name)
            # TCGdex names the Classic card "Palkia"; its first print is "Palkia LV.X", so a longer name is the fallback.
            for fits in (lambda n: n == want, lambda n: n.startswith(want + " ")):
                for c in have:
                    if fits(norm_name(c["name"])):
                        imgs = c["images"]
                        return {"img": imgs.get("large") or imgs["small"], "thumb": imgs["small"]}
        return None
