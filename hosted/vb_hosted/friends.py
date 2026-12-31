"""Read-only shared binders: the caller's own plus other users' (live from each owner's DynamoDB binders and S3 view)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from . import auth, keys
from .rest import HttpError

OWNER_ID = re.compile(r"^[a-f0-9]{16}$")
BINDER_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ALL_CARDS_ID = "__all__"
WISHLIST_ID = "__wishlist__"
RESERVED_IDS = (ALL_CARDS_ID, WISHLIST_ID)
MAX_WISHLIST_ITEMS = 1000
PRICE_FIELDS = ("cond", "state", "printing", "unverified", "reason", "cents", "pcCents")


def owner_id(sub: str) -> str:
    """Opaque deterministic friend id so raw Cognito subs are never exposed in API responses or URLs."""
    return hashlib.sha256(f"vb-friend:{sub}".encode("utf-8")).hexdigest()[:16]


def _owner_info(user: dict) -> dict:
    email = str(user.get("email") or "").strip()
    name = str(user.get("name") or "").strip() or email or str(user.get("username") or "")
    return {"ownerId": owner_id(str(user["sub"])), "ownerName": name, "ownerEmail": email}


def _active_friends(viewer: auth.Principal, directory, table, include_self: bool = False) -> List[dict]:
    out = []
    for u in directory.list_users():
        sub = str(u.get("sub") or "")
        if not sub or (sub == viewer.sub and not include_self):
            continue
        if not u.get("enabled", True):
            continue
        if not (set(u.get("groups") or ()) & {auth.ADMIN, auth.USER}):
            continue
        if table.profile_disabled(sub):
            continue
        out.append(u)
    return out


def _store_of(table, sub: str) -> Optional[dict]:
    raw = table.get_binders(sub)
    if not raw:
        return None
    try:
        store = json.loads(raw)
    except ValueError:
        return None
    return store if isinstance(store, dict) else None


def _shared_binders_of(store: Optional[dict]) -> List[dict]:
    if not store or not isinstance(store.get("binders"), list):
        return []
    return [b for b in store["binders"]
            if isinstance(b, dict) and b.get("shared") is True and b.get("id") and str(b["id"]) not in RESERVED_IDS]


def _shared_all_cards(store: Optional[dict]) -> Optional[dict]:
    if not store:
        return None
    ac = store.get("allCards")
    if isinstance(ac, dict) and ac.get("shared") is True:
        return {"shared": True, "sharePrices": ac.get("sharePrices") is True}
    return None


def clean_wishlist_items(raw: Any) -> List[dict]:
    if not isinstance(raw, list):
        return []
    out: List[dict] = []
    seen = set()
    for it in raw:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("id") or "").strip()[:128]
        name = str(it.get("name") or "").strip()[:200]
        if not cid or not name:
            continue
        printing = str(it.get("printing") or "").strip()[:80]
        dk = (cid, printing.lower())
        if dk in seen:
            continue
        seen.add(dk)
        img = str(it.get("image") or "").strip()[:500]
        if img and not img.startswith("https://"):
            img = ""
        out.append({
            "id": cid,
            "name": name,
            "setId": str(it.get("setId") or "").strip()[:80],
            "setName": str(it.get("setName") or "").strip()[:160],
            "number": str(it.get("number") or "").strip()[:40],
            "image": img,
            "printing": printing,
            "tcgplayerId": str(it.get("tcgplayerId") or "").strip()[:40],
            "addedAt": str(it.get("addedAt") or "").strip()[:40],
        })
        if len(out) >= MAX_WISHLIST_ITEMS:
            break
    return out


def _shared_wishlist(store: Optional[dict]) -> Optional[dict]:
    if not store:
        return None
    wl = store.get("wishlist")
    if isinstance(wl, dict) and wl.get("shared") is True:
        return {
            "shared": True,
            "sharePrices": wl.get("sharePrices") is True,
            "items": clean_wishlist_items(wl.get("items")),
        }
    return None


def _parse_view(blob) -> Optional[dict]:
    if blob is None:
        return None
    try:
        text = blob.data.decode("utf-8")
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        data = json.loads(text[start:end + 1])
        return data if isinstance(data, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


def _index_view(view: Optional[dict]) -> Tuple[List[dict], Dict[str, dict], Dict[str, List[dict]], Dict[str, dict], Dict[str, int], str]:
    entries: List[dict] = []
    by_key: Dict[str, dict] = {}
    by_pc: Dict[str, List[dict]] = {}
    sets_by_key: Dict[str, dict] = {}
    set_order: Dict[str, int] = {}
    if not view:
        return entries, by_key, by_pc, sets_by_key, set_order, ""
    for i, s in enumerate(view.get("sets") or ()):
        if isinstance(s, dict) and s.get("key"):
            sk = str(s["key"])
            sets_by_key[sk] = s
            set_order[sk] = i
    for e in view.get("entries") or ():
        if not isinstance(e, dict):
            continue
        entries.append(e)
        k = e.get("key")
        if isinstance(k, str) and k:
            by_key[k] = e
        pc = e.get("pcId")
        if pc is not None:
            by_pc.setdefault(str(pc), []).append(e)
    return entries, by_key, by_pc, sets_by_key, set_order, str(view.get("generated") or "")


def _resolve_entry(key: str, by_key: Dict[str, dict], by_pc: Dict[str, List[dict]]) -> Optional[dict]:
    hit = by_key.get(key)
    if hit is not None:
        return hit
    parts = str(key).split("|")
    alts = by_pc.get(parts[0], [])
    if len(parts) > 1:
        for e in alts:
            if e.get("grade") == parts[1]:
                return e
    return alts[0] if alts else None


def _public_price(price: Any) -> Optional[dict]:
    if not isinstance(price, dict):
        return None
    return {k: price[k] for k in PRICE_FIELDS if k in price}


def _public_card(entry: dict, sets_by_key: Dict[str, dict], include_prices: bool) -> dict:
    console = str(entry.get("console") or "")
    s = sets_by_key.get(console) or {}
    match = entry.get("match") if isinstance(entry.get("match"), dict) else {}
    card = {
        "key": str(entry.get("key") or ""),
        "product": str(entry.get("product") or ""),
        "console": console,
        "setName": str(s.get("name") or re.sub(r"^Pokemon ", "", console)),
        "name": str(entry.get("name") or ""),
        "variant": str(entry.get("variant") or ""),
        "number": str(entry.get("number") or ""),
        "grade": str(entry.get("grade") or "Raw"),
        "graded": bool(entry.get("graded")),
        "condition": str(entry.get("condition") or ""),
        "qty": int(entry.get("qty") or 1),
        "images": list(entry.get("images") or ()),
        "species": list(entry.get("species") or ()),
        "types": list(entry.get("types") or ()),
        "category": str(entry.get("category") or ""),
        "rarity": str(match.get("rarity") or ""),
        "cardId": str(match.get("id") or ""),
        "setId": str(match.get("set") or ""),
    }
    if include_prices:
        card["unitCents"] = int(entry.get("unitCents") or 0)
        card["valueCents"] = int(entry.get("valueCents") or 0)
        card["price"] = _public_price(entry.get("price"))
    return card


def _normalize_pages(binder: dict) -> Tuple[int, List[List[Optional[dict]]]]:
    layout = 4 if binder.get("layout") == 4 else 3
    size = layout * layout
    raw_pages = binder.get("pages") if isinstance(binder.get("pages"), list) else []
    pages: List[List[Optional[dict]]] = []
    for pg in raw_pages:
        row: List[Optional[dict]] = []
        for i in range(size):
            x = pg[i] if isinstance(pg, list) and i < len(pg) else None
            if isinstance(x, dict) and isinstance(x.get("k"), str) and x["k"]:
                row.append({"k": x["k"]})
            elif isinstance(x, dict) and isinstance(x.get("dex"), (int, float)) and 1 <= int(x["dex"]) <= 2000:
                row.append({"dex": int(x["dex"])})
            else:
                row.append(None)
        pages.append(row)
    if not pages:
        pages.append([None] * size)
    return layout, pages


def _summarize(binder: dict, by_key: Dict[str, dict], by_pc: Dict[str, List[dict]]) -> dict:
    layout, pages = _normalize_pages(binder)
    share_prices = binder.get("sharePrices") is True
    cards, placeholders, value_cents = 0, 0, 0
    best_cover, best_cents = None, -1
    for pg in pages:
        for slot in pg:
            if not slot:
                continue
            if "dex" in slot:
                placeholders += 1
                continue
            entry = _resolve_entry(slot["k"], by_key, by_pc)
            if entry is None:
                continue
            cards += 1
            cents = int(entry.get("unitCents") or 0)
            value_cents += cents
            imgs = entry.get("images") or []
            if imgs and (best_cover is None or (share_prices and cents > best_cents)):
                best_cover, best_cents = imgs, cents
    out = {
        "id": str(binder["id"]),
        "name": str(binder.get("name") or "Untitled binder")[:80],
        "layout": layout,
        "pageCount": len(pages),
        "cardCount": cards,
        "placeholderCount": placeholders,
        "sharePrices": share_prices,
        "cover": best_cover,
    }
    if share_prices:
        out["valueCents"] = value_cents
    return out


def _detail(binder: dict, by_key: Dict[str, dict], by_pc: Dict[str, List[dict]],
            sets_by_key: Dict[str, dict], generated: str) -> dict:
    layout, pages = _normalize_pages(binder)
    share_prices = binder.get("sharePrices") is True
    resolved_pages: List[List[Optional[dict]]] = []
    cards, placeholders, gone, value_cents = 0, 0, 0, 0
    best_cover, best_cents = None, -1
    for pg in pages:
        out_pg: List[Optional[dict]] = []
        for slot in pg:
            if not slot:
                out_pg.append(None)
                continue
            if "dex" in slot:
                placeholders += 1
                out_pg.append({"dex": slot["dex"]})
                continue
            entry = _resolve_entry(slot["k"], by_key, by_pc)
            if entry is None:
                gone += 1
                out_pg.append({"k": slot["k"], "gone": True})
                continue
            cards += 1
            cents = int(entry.get("unitCents") or 0)
            value_cents += cents
            imgs = entry.get("images") or []
            if imgs and (best_cover is None or (share_prices and cents > best_cents)):
                best_cover, best_cents = imgs, cents
            out_pg.append({"k": slot["k"], "card": _public_card(entry, sets_by_key, share_prices)})
        resolved_pages.append(out_pg)
    out = {
        "id": str(binder["id"]),
        "name": str(binder.get("name") or "Untitled binder")[:80],
        "layout": layout,
        "pages": resolved_pages,
        "cardCount": cards,
        "placeholderCount": placeholders,
        "goneCount": gone,
        "sharePrices": share_prices,
        "cover": best_cover,
        "generated": generated,
    }
    if share_prices:
        out["valueCents"] = value_cents
    return out


def _num_sort_key(num: Any) -> Tuple[int, str]:
    s = str(num or "")
    m = re.search(r"\d+", s)
    return (int(m.group(0)) if m else 999999, s.lower())


def _sorted_all_entries(entries: List[dict], set_order: Dict[str, int], share_prices: bool) -> List[dict]:
    if share_prices:
        return sorted(
            entries,
            key=lambda e: (-int(e.get("unitCents") or 0), set_order.get(str(e.get("console") or ""), 9999),
                           _num_sort_key(e.get("number")), str(e.get("name") or "").lower()),
        )
    return sorted(
        entries,
        key=lambda e: (set_order.get(str(e.get("console") or ""), 9999),
                       _num_sort_key(e.get("number")), str(e.get("name") or "").lower()),
    )


def _summarize_all_cards(entries: List[dict], set_order: Dict[str, int], share_prices: bool) -> dict:
    ordered = _sorted_all_entries(entries, set_order, share_prices)
    page_count = max(1, (len(ordered) + 15) // 16)
    cover = next((e["images"] for e in ordered if e.get("images")), None)
    out = {
        "id": ALL_CARDS_ID,
        "name": "All cards",
        "isAllCards": True,
        "layout": 4,
        "pageCount": page_count,
        "cardCount": len(ordered),
        "placeholderCount": 0,
        "sharePrices": share_prices,
        "cover": cover,
    }
    if share_prices:
        out["valueCents"] = sum(int(e.get("valueCents") or e.get("unitCents") or 0) for e in ordered)
    return out


def _detail_all_cards(entries: List[dict], sets_by_key: Dict[str, dict], set_order: Dict[str, int],
                      generated: str, share_prices: bool) -> dict:
    ordered = _sorted_all_entries(entries, set_order, share_prices)
    pages: List[List[Optional[dict]]] = []
    for i in range(0, max(len(ordered), 1), 16):
        chunk = ordered[i:i + 16]
        pg: List[Optional[dict]] = [{"k": str(e.get("key") or ""), "card": _public_card(e, sets_by_key, share_prices)} for e in chunk]
        while len(pg) < 16:
            pg.append(None)
        pages.append(pg)
    cover = next((e["images"] for e in ordered if e.get("images")), None)
    out = {
        "id": ALL_CARDS_ID,
        "name": "All cards",
        "isAllCards": True,
        "layout": 4,
        "pages": pages,
        "cardCount": len(ordered),
        "placeholderCount": 0,
        "goneCount": 0,
        "sharePrices": share_prices,
        "cover": cover,
        "generated": generated,
    }
    if share_prices:
        out["valueCents"] = sum(int(e.get("valueCents") or e.get("unitCents") or 0) for e in ordered)
    return out


def _wishlist_cover(items: List[dict]) -> Optional[List[dict]]:
    img = next((it["image"] for it in items if it.get("image")), "")
    return [{"img": img, "thumb": img, "source": "db"}] if img else None


def _summarize_wishlist(wl: dict) -> dict:
    items = wl["items"]
    return {
        "id": WISHLIST_ID,
        "name": "Wishlist",
        "isWishlist": True,
        "layout": 4,
        "pageCount": max(1, (len(items) + 15) // 16),
        "cardCount": len(items),
        "placeholderCount": 0,
        "sharePrices": wl["sharePrices"],
        "cover": _wishlist_cover(items),
    }


def _detail_wishlist(wl: dict, view: Optional[dict] = None) -> dict:
    """The shared Wishlist; with prices shared, the owner's nightly prices for its cards (from their page data)."""
    items = wl["items"]
    prices = (view or {}).get("wishlistPrices") if wl["sharePrices"] else None
    keep = {it["id"] + ("|" + it["printing"] if it.get("printing") else "") for it in items}
    out = {
        "id": WISHLIST_ID,
        "name": "Wishlist",
        "isWishlist": True,
        "layout": 4,
        "pages": [],
        "items": items,
        "cardCount": len(items),
        "placeholderCount": 0,
        "goneCount": 0,
        "sharePrices": wl["sharePrices"],
        "cover": _wishlist_cover(items),
        "generated": "",
    }
    if isinstance(prices, dict):
        out["prices"] = {k: v for k, v in prices.items() if k in keep and isinstance(v, dict)}
    return out


def list_shared_binders(viewer: auth.Principal, table, objects, directory) -> dict:
    items: List[dict] = []
    for u in _active_friends(viewer, directory, table, include_self=True):
        sub = str(u["sub"])
        store = _store_of(table, sub)
        shared = _shared_binders_of(store)
        all_cards = _shared_all_cards(store)
        wishlist = _shared_wishlist(store)
        if not shared and not all_cards and not wishlist:
            continue
        owner = {**_owner_info(u), "mine": sub == viewer.sub}
        if shared or all_cards:
            entries, by_key, by_pc, _, set_order, _ = _index_view(_parse_view(objects.get(keys.view(sub))))
            if all_cards:
                items.append({**owner, **_summarize_all_cards(entries, set_order, all_cards["sharePrices"])})
            for b in shared:
                items.append({**owner, **_summarize(b, by_key, by_pc)})
        if wishlist:
            items.append({**owner, **_summarize_wishlist(wishlist)})
    items.sort(key=lambda x: (
        x["ownerName"].lower(),
        x["ownerEmail"].lower(),
        0 if x.get("isAllCards") else 1 if x.get("isWishlist") else 2,
        x["name"].lower(),
    ))
    return {"binders": items}


def get_shared_binder(viewer: auth.Principal, oid: str, bid: str, table, objects, directory, force_prices: bool = False) -> dict:
    """One shared binder. force_prices (the trade builder) includes prices even when the owner doesn't share them."""
    if not OWNER_ID.match(oid) or not BINDER_ID.match(bid):
        raise HttpError(404, "shared binder not found")
    friend = next((u for u in _active_friends(viewer, directory, table, include_self=True) if owner_id(str(u["sub"])) == oid), None)
    if friend is None:
        raise HttpError(404, "shared binder not found")
    sub = str(friend["sub"])
    owner = {**_owner_info(friend), "mine": sub == viewer.sub}
    store = _store_of(table, sub)
    if bid == WISHLIST_ID:
        wishlist = _shared_wishlist(store)
        if wishlist is None:
            raise HttpError(404, "shared binder not found")
        view = _parse_view(objects.get(keys.view(sub))) if wishlist["sharePrices"] else None
        return {**owner, "binder": _detail_wishlist(wishlist, view)}
    if bid == ALL_CARDS_ID:
        all_cards = _shared_all_cards(store)
        if all_cards is None:
            raise HttpError(404, "shared binder not found")
        entries, _, _, sets_by_key, set_order, generated = _index_view(_parse_view(objects.get(keys.view(sub))))
        return {**owner, "binder": _detail_all_cards(entries, sets_by_key, set_order, generated, all_cards["sharePrices"] or force_prices)}
    binder = next((b for b in _shared_binders_of(store) if str(b.get("id")) == bid), None)
    if binder is None:
        raise HttpError(404, "shared binder not found")
    _, by_key, by_pc, sets_by_key, _, generated = _index_view(_parse_view(objects.get(keys.view(sub))))
    return {**owner, "binder": _detail(dict(binder, sharePrices=True) if force_prices else binder, by_key, by_pc, sets_by_key, generated)}
