"""Images for cards TCGdex has no image for.

- Classic Collection reprints: the reprint's own picture from the Pokemon TCG API set that lists them (CLASSIC_PTCG), by
  the number it was first printed with (printed_numbers.json) and its name; else the original print's, searched by that
  name and number.
- Any card of a set the Pokemon TCG API also lists (Galarian Gallery, Trainer Galleries, Shiny Vault, most promos): its picture on
  images.pokemontcg.io, a static CDN, found by set id and number (PtcgCdn). One HEAD request per picture, no API call.
- Any card with a TCGplayer product id: TCGplayer's product image (tcgplayer_image). New promos often get an id first.

Answers are cached under the names the build uses (data/cache/ptcg_*.json), so both share them.
"""
from __future__ import annotations

import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from pricing.net import UA

PTCG = "https://api.pokemontcg.io/v2/cards"
# TCGdex classic reprint set -> the Pokemon TCG API set with pictures of the reprints themselves (their own stamp and
# frame). Both number the cards differently, so a card is found by its original printed number and its name.
CLASSIC_PTCG = {"30th-c": "me55c"}
TCGPLAYER_IMG = "https://tcgplayer-cdn.tcgplayer.com/product/{}_{}.jpg"
PTCG_CDN = "https://images.pokemontcg.io/{}/{}{}.png"


def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", "and").replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def ptcg_spellings(name: str) -> list:
    """The name as given, then the Pokemon TCG API's spelling of EX and GX cards ("Genesect-EX"), which its phrase search needs."""
    return list(dict.fromkeys([name, re.sub(r" (EX|GX)$", r"-\1", name)]))


def ptcg_set_query(set_id: str, page: int = 1) -> Tuple[str, str]:
    """(url, cache name) for one page of a Pokemon TCG API set, as the build fetches it."""
    q = urllib.parse.urlencode({"q": f"set.id:{set_id}", "pageSize": 250, "page": page, "select": "id,name,number,images,rarity,set"})
    return f"{PTCG}?{q}", f"ptcg_{set_id}_{page}.json"


def tcgplayer_image(product_id) -> Dict[str, str]:
    """TCGplayer's product image of a card: 1000 px, and 400 px wide for thumbnails. Its CDN answers 403 for an unknown id."""
    return {"img": TCGPLAYER_IMG.format(product_id, "in_1000x1000"), "thumb": TCGPLAYER_IMG.format(product_id, "400w")}


def url_exists(url: str, timeout: int = 8) -> Optional[bool]:
    """True or False when the server says the file is there or not (403, 404); None when it did not answer."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA}), timeout=timeout):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (403, 404) else None
    except OSError:
        return None


def ptcg_set_ids(tcgdex_id: str) -> List[str]:
    """Pokemon TCG API ids a TCGdex set may have: no zero padding, and a "." is "pt" (swsh12.5gg -> swsh12pt5gg) or dropped (sm3.5 -> sm35)."""
    s = re.sub(r"(?<=[a-z])0+(?=\d)", "", tcgdex_id.lower())
    return list(dict.fromkeys([s.replace(".", "pt"), s.replace(".", "")]))


class PtcgCdn:
    """Pictures from images.pokemontcg.io for TCGdex cards that have none. The CDN lists nothing, so a set's id is found by
    asking for a card under each candidate id; every picture is confirmed before it is returned. A set that is not there is
    not remembered (one missing card must not hide the rest), so callers probe a few cards, then ask for the others."""

    sets: Dict[str, str] = {}   # TCGdex set id -> its Pokemon TCG API id; shared, so a warm server asks once

    def __init__(self, exists: Optional[Callable[[str], Optional[bool]]] = None):
        self.exists = exists or (lambda u: url_exists(u))   # looked up per call, so tests can swap url_exists

    @staticmethod
    def urls(ptcg_set: str, number: str) -> Dict[str, str]:
        return {"img": PTCG_CDN.format(ptcg_set, number, "_hires"), "thumb": PTCG_CDN.format(ptcg_set, number, "")}

    def find(self, set_id: str, number: str) -> Optional[Dict[str, str]]:
        """{'img', 'thumb'} for the card, or None when the CDN has no such set or card, or did not answer."""
        if not number:
            return None
        known = self.sets.get(set_id)
        for ptcg_set in [known] if known else ptcg_set_ids(set_id):
            for n in dict.fromkeys([number.lstrip("0") or number, number]):   # TCGdex pads ("085"), the CDN mostly does not
                found = self.urls(ptcg_set, n)
                if self.exists(found["thumb"]):
                    self.sets[set_id] = ptcg_set
                    return found
        return None


def pick_print(cards: Optional[Iterable[dict]], name: str, number: Optional[str] = None) -> Optional[dict]:
    """The Pokemon TCG API card with an image that is `name` (and `number`, when given): the exact name first, else a longer
    one, because TCGdex names the Classic card "Palkia" and it was printed as "Palkia LV.X"."""
    want = norm_name(name)
    num = lambda n: str(n or "").lstrip("0")
    have = [c for c in cards or [] if (c.get("images") or {}).get("small") and (number is None or num(c.get("number")) == num(number))]
    for fits in (lambda n: n == want, lambda n: n.startswith(want + " ")):
        for c in have:
            if fits(norm_name(c.get("name") or "")):
                return c
    return None


def print_images(card: dict) -> Dict[str, str]:
    imgs = card["images"]
    return {"img": imgs.get("large") or imgs["small"], "thumb": imgs["small"]}


class OriginalImages:
    def __init__(self, fetch_json: Callable[[str, str], Optional[object]], printed_numbers: Dict[str, str], attempts: int = 3,
                 pause: float = 0.4):
        # The Pokemon TCG API often answers a request with a 5xx, so an unanswered query is asked again (answers are cached).
        self.fetch, self.printed, self.attempts, self.pause = fetch_json, printed_numbers, attempts, pause
        self._sets: Dict[str, list] = {}

    def _ask(self, url: str, name: str):
        for i in range(self.attempts):
            if i:
                time.sleep(self.pause)
            d = self.fetch(url, name)
            if d is not None:
                return d
        return None

    def classic_cards(self, set_id: str) -> list:
        """The cards of a Pokemon TCG API classic set (one page holds them all), asked once per instance once it answers."""
        if set_id not in self._sets:
            d = self._ask(*ptcg_set_query(set_id))
            if d is None:
                return []
            self._sets[set_id] = (d or {}).get("data") or []   # type: ignore[union-attr]
        return self._sets[set_id]

    def find(self, card_id: str, name: str) -> Optional[Dict[str, str]]:
        """{'img', 'thumb'} of a classic reprint (its own picture, else its first print's), or None when it has no printed
        number or no source has an image."""
        number = self.printed.get(card_id)
        if not number:
            return None
        sid = CLASSIC_PTCG.get(card_id.rsplit("-", 1)[0])
        hit = pick_print(self.classic_cards(sid), name, number) if sid else None
        if hit:
            return print_images(hit)
        for i, spelled in enumerate(ptcg_spellings(name)):
            q = urllib.parse.urlencode({"q": f'name:"{spelled}" number:{number}', "pageSize": 10,
                                        "select": "id,name,number,images,set", "orderBy": "set.releaseDate"})
            d = self._ask(f"{PTCG}?{q}", f"ptcg_search_{norm_name(name).replace(' ', '_')}_{number}{'_h' * i}.json")
            hit = pick_print((d or {}).get("data"), name)   # type: ignore[union-attr]
            if hit:
                return print_images(hit)
        return None
