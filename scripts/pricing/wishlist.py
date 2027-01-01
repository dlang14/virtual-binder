"""Wishlist prices for the page build: each wished-for card at Near Mint, priced like the collection.

A Wishlist card (a TCGdex card id, its name, set and number, and the printing you chose or none) goes through the same
pricing service as the collection's rows, in the same build and under the same JustTCG request cap: the TCGplayer price
of its printing at NM (the base printing when the Wishlist says any). Where JustTCG has no price (no key, the cap is
spent, no listing), TCGdex's market price stands in, labelled as such. The build writes the result into the page data
as wishlistPrices, keyed like the Wishlist's own items (card id, plus "|printing" when one was chosen). Builds other than a
refresh keep what the page already shows, unless JustTCG has been asked since: an old cached quote never replaces it.
"""
from __future__ import annotations

import time
from typing import Callable, Dict, List, Optional

from .domain import CardRef, Condition, parse_variant_tag
from .service import PRICE_TTL, PriceItem, PricingService

MAX_ITEMS = 1000   # the Wishlist's own limit (hosted/vb_hosted/friends.py MAX_WISHLIST_ITEMS)


def item_key(item: dict) -> str:
    printing = str(item.get("printing") or "").strip()
    return str(item.get("id") or "") + ("|" + printing if printing else "")


def price_wishlist(items: List[dict], service: PricingService, tcgdex_price: Callable[[str], Optional[dict]], today: str,
                   shown: Optional[Dict[str, dict]] = None) -> Dict[str, dict]:
    """{item key: {c, cur, src, var, cond, upd, at, pid?}} for the cards either source prices; others are left out.
    tcgdex_price(card id) -> TCGdex's market price ({c, cur, src, var?, pid?, upd}) or None.
    shown: the page's current wishlistPrices, for a build that isn't a refresh; "at" (epoch) says when each was asked for."""
    todo = []
    for it in items[:MAX_ITEMS]:
        cid, name = str(it.get("id") or "").strip(), str(it.get("name") or "").strip()
        if not cid or not name:
            continue
        set_name = str(it.get("setName") or "").strip()
        printing = str(it.get("printing") or "").strip() or None
        ref = CardRef(name, str(it.get("number") or ""), f"Pokemon {set_name}" if set_name else "", printing, cid)
        todo.append((it, PriceItem(ref, Condition.NM, parse_variant_tag(printing),
                                   PRICE_TTL if shown is not None and item_key(it) not in shown else None)))
    results = service.price_many([p for _, p in todo]) if todo else []
    out: Dict[str, dict] = {}
    for (it, _), r in zip(todo, results):
        now = (shown or {}).get(item_key(it))
        if now and (not r.priced or (now.get("at") or 0) > int(r.at or 0)):
            out[item_key(it)] = now
            continue
        if r.priced:
            out[item_key(it)] = {"c": r.cents, "cur": "USD", "src": "TCGplayer", "var": r.printing.value if r.printing else "",
                                 "cond": "NM", "upd": r.as_of or today, "pid": r.tcgplayer_id or ""}
            if r.at:
                out[item_key(it)]["at"] = int(r.at)
            continue
        fallback = tcgdex_price(str(it["id"]))
        if fallback:
            out[item_key(it)] = {**fallback, "cond": "NM", "upd": fallback.get("upd") or today, "why": r.reason, "at": int(time.time())}
    return out
