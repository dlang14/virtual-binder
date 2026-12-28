"""How long a cached TCGdex answer is trusted (data/cache/dex_*.json set lists and dexcard_*.json cards).

TCGdex adds cards to promo sets, and images and TCGplayer ids to new cards, weeks after a set first appears. A set list or
card that may still change is asked again after REFRESH; one that won't (an older set whose cards all have images, a card
with an image and a TCGplayer id) is kept for good. The fetchers that use this fall back to the cached copy when TCGdex
can't be reached, so a refresh never loses what was there.
"""
from datetime import date, timedelta
from typing import Optional

from pricing.catalog import CardCatalog

REFRESH = 3 * 86400            # seconds before a set list or card that may still change is asked again
SEARCH_TTL = 7 * 86400         # TCGdex name searches (dexsearch_*.json)
SETS_TTL = 7 * 86400           # TCGdex's set list and series (tcgdex_sets_en.json, tcgdex_serie_en_*.json), as in build.py
NEW_SET = timedelta(days=365)  # a set released this recently can still gain cards


def may_change(data, today: Optional[date] = None) -> bool:
    """Whether a cached TCGdex set list or card can still gain cards, images or a TCGplayer id."""
    if not isinstance(data, dict):
        return False
    cards = data.get("cards")
    if isinstance(cards, list):   # a set list
        if any(not c.get("image") for c in cards):
            return True
        try:
            released = date.fromisoformat(str(data.get("releaseDate") or "")[:10])
        except ValueError:
            return False
        return (today or date.today()) - released < NEW_SET
    return not data.get("image") or not CardCatalog.tcgplayer_id_in(data)   # a card


def tcgdex_ttl(data) -> Optional[int]:
    """max_age for a cached TCGdex set list or card: REFRESH while it may change, else None (kept for good)."""
    return REFRESH if may_change(data) else None


def catalog_max_age(name: str, data) -> Optional[int]:
    """max_age for a cache file the card catalog reads, from its name and cached content (None: kept for good)."""
    if name.startswith("dexsearch_"):
        return SEARCH_TTL
    if name.startswith(("tcgdex_sets_", "tcgdex_serie")):
        return SETS_TTL
    if name.startswith(("dex_", "dexcard_")):
        return tcgdex_ttl(data)
    return None


def server_max_age(name: str, data) -> Optional[int]:
    """max_age for the Add cards server's cache (scripts/serve.py, the hosted API): as catalog_max_age, except that a TCGdex
    card is asked again after REFRESH even when it is complete, since search shows (and sorts by) its market price."""
    if name.startswith("dexcard_"):
        return REFRESH
    return catalog_max_age(name, data)
