"""Read-only shared binders from other users (live from each owner's DynamoDB binders and S3 view)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from . import auth, keys
from .rest import HttpError

OWNER_ID = re.compile(r"^[a-f0-9]{16}$")
BINDER_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
PRICE_FIELDS = ("cond", "state", "printing", "unverified", "reason", "cents", "pcCents")


def owner_id(sub: str) -> str:
    """Opaque deterministic friend id so raw Cognito subs are never exposed in API responses or URLs."""
    return hashlib.sha256(f"vb-friend:{sub}".encode("utf-8")).hexdigest()[:16]


def _owner_info(user: dict) -> dict:
    email = str(user.get("email") or "").strip()
    name = str(user.get("name") or "").strip() or email or str(user.get("username") or "")
    return {"ownerId": owner_id(str(user["sub"])), "ownerName": name, "ownerEmail": email}


def _active_friends(viewer: auth.Principal, directory, table) -> List[dict]:
    out = []
    for u in directory.list_users():
        sub = str(u.get("sub") or "")
        if not sub or sub == viewer.sub:
            continue
        if not u.get("enabled", True):
            continue
        if not (set(u.get("groups") or ()) & {auth.ADMIN, auth.USER}):
            continue
        if table.profile_disabled(sub):
            continue
        out.append(u)
    return out


def _shared_binders_of(table, sub: str) -> List[dict]:
    raw = table.get_binders(sub)
    if not raw:
        return []
    try:
        store = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(store, dict) or not isinstance(store.get("binders"), list):
        return []
    return [b for b in store["binders"] if isinstance(b, dict) and b.get("shared") is True and b.get("id")]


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


def _index_view(view: Optional[dict]) -> Tuple[Dict[str, dict], Dict[str, List[dict]], Dict[str, dict], str]:
    by_key: Dict[str, dict] = {}
    by_pc: Dict[str, List[dict]] = {}
    sets_by_key: Dict[str, dict] = {}
    if not view:
        return by_key, by_pc, sets_by_key, ""
    for s in view.get("sets") or ():
        if isinstance(s, dict) and s.get("key"):
            sets_by_key[str(s["key"])] = s
    for e in view.get("entries") or ():
        if not isinstance(e, dict):
            continue
        k = e.get("key")
        if isinstance(k, str) and k:
            by_key[k] = e
        pc = e.get("pcId")
        if pc is not None:
            by_pc.setdefault(str(pc), []).append(e)
    return by_key, by_pc, sets_by_key, str(view.get("generated") or "")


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


def _public_card(entry: dict, sets_by_key: Dict[str, dict]) -> dict:
    console = str(entry.get("console") or "")
    s = sets_by_key.get(console) or {}
    match = entry.get("match") if isinstance(entry.get("match"), dict) else {}
    return {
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
        "unitCents": int(entry.get("unitCents") or 0),
        "valueCents": int(entry.get("valueCents") or 0),
        "images": list(entry.get("images") or ()),
        "species": list(entry.get("species") or ()),
        "price": _public_price(entry.get("price")),
        "rarity": str(match.get("rarity") or ""),
    }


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
            if imgs and cents > best_cents:
                best_cover, best_cents = imgs, cents
    return {
        "id": str(binder["id"]),
        "name": str(binder.get("name") or "Untitled binder")[:80],
        "layout": layout,
        "pageCount": len(pages),
        "cardCount": cards,
        "placeholderCount": placeholders,
        "valueCents": value_cents,
        "cover": best_cover,
    }


def _detail(binder: dict, by_key: Dict[str, dict], by_pc: Dict[str, List[dict]],
            sets_by_key: Dict[str, dict], generated: str) -> dict:
    layout, pages = _normalize_pages(binder)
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
            if imgs and cents > best_cents:
                best_cover, best_cents = imgs, cents
            out_pg.append({"k": slot["k"], "card": _public_card(entry, sets_by_key)})
        resolved_pages.append(out_pg)
    return {
        "id": str(binder["id"]),
        "name": str(binder.get("name") or "Untitled binder")[:80],
        "layout": layout,
        "pages": resolved_pages,
        "cardCount": cards,
        "placeholderCount": placeholders,
        "goneCount": gone,
        "valueCents": value_cents,
        "cover": best_cover,
        "generated": generated,
    }


def list_shared_binders(viewer: auth.Principal, table, objects, directory) -> dict:
    items = []
    for u in _active_friends(viewer, directory, table):
        sub = str(u["sub"])
        shared = _shared_binders_of(table, sub)
        if not shared:
            continue
        by_key, by_pc, _, _ = _index_view(_parse_view(objects.get(keys.view(sub))))
        owner = _owner_info(u)
        for b in shared:
            items.append({**owner, **_summarize(b, by_key, by_pc)})
    items.sort(key=lambda x: (x["ownerName"].lower(), x["ownerEmail"].lower(), x["name"].lower()))
    return {"binders": items}


def get_shared_binder(viewer: auth.Principal, oid: str, bid: str, table, objects, directory) -> dict:
    if not OWNER_ID.match(oid) or not BINDER_ID.match(bid):
        raise HttpError(404, "shared binder not found")
    friend = next((u for u in _active_friends(viewer, directory, table) if owner_id(str(u["sub"])) == oid), None)
    if friend is None:
        raise HttpError(404, "shared binder not found")
    sub = str(friend["sub"])
    binder = next((b for b in _shared_binders_of(table, sub) if str(b.get("id")) == bid), None)
    if binder is None:
        raise HttpError(404, "shared binder not found")
    by_key, by_pc, sets_by_key, generated = _index_view(_parse_view(objects.get(keys.view(sub))))
    return {**_owner_info(friend), "binder": _detail(binder, by_key, by_pc, sets_by_key, generated)}
