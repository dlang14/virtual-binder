"""The lookup files every user's builds share: the card / price cache and the TCGplayer id registry. They hold no user data.

Builds for different users overlap (the nightly refresh starts everyone's at once), so each one saves on top of whatever the
others saved since it started: the newest record of every card wins, and the newest copy of every other file. Overwriting
would put another user's older prices back, and they'd show on that user's next build.
"""
from __future__ import annotations

import io
import json
import os
import random
import re
import tarfile
import time
from typing import Callable, Optional

from .storage import Blob, Conflict

# Per-user or PriceCharting-derived cache files that must not be shared between users.
PRIVATE_CACHE = re.compile(r"^(pc_.*|completion_sets|images)\.json$")
PER_CARD = ("justtcg_prices.json", "pricing_search.json")   # {"items": {key: {"at": epoch, "v": ...}}} (TtlCache in scripts/pricing/store.py)
TRIES = 8


def names(cache: str) -> list:
    return sorted(n for n in os.listdir(cache) if not PRIVATE_CACHE.match(n) and os.path.isfile(os.path.join(cache, n)))


def pack(cache: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for n in names(cache):
            tar.add(os.path.join(cache, n), arcname=n)
    return buf.getvalue()


def unpack(data: bytes, cache: str, merge: bool = False) -> None:
    """Write the packed files into the cache folder. merge: keep what's newer there, file by file, and card by card in PER_CARD."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or "/" in m.name or m.name.startswith(".") or PRIVATE_CACHE.match(m.name):
                continue
            path, body, mtime = os.path.join(cache, m.name), tar.extractfile(m).read(), m.mtime
            if merge and os.path.exists(path):
                here = os.path.getmtime(path)
                if m.name in PER_CARD:
                    with open(path, "rb") as f:
                        mine = _load(f.read())
                    body = json.dumps({**mine, "items": _newest(mine.get("items"), _load(body).get("items"))}).encode()
                    mtime = max(mtime, here)
                elif here >= mtime:
                    continue
            with open(path, "wb") as f:
                f.write(body)
            os.utime(path, (mtime, mtime))   # its age says when to ask again (scripts/freshness.py)


def merge_ids(mine: bytes, theirs: bytes) -> bytes:
    """Two copies of the id registry (IdRegistry in scripts/pricing/store.py) as one; ids pinned by hand always win."""
    a, b = _load(mine), _load(theirs)
    cards = _newest(a.get("cards"), b.get("cards"))
    for side in (a, b):
        cards.update({k: v for k, v in (side.get("cards") or {}).items() if v.get("source") == "manual"})
    misses = {k: v for k, v in _newest(a.get("misses"), b.get("misses")).items() if k not in cards}
    return json.dumps({"version": 1, "cards": cards, "misses": misses}, indent=1, sort_keys=True).encode()


def save(objects, key: str, content_type: str, merged: Callable[[Optional[Blob]], bytes],
         pause: Callable[[float], None] = time.sleep) -> Optional[str]:
    """Store merged(what's there now), merging again when someone else saved in between. Returns the new etag, or None when every
    try lost: these are only lookups, so that never fails the build or the change that made them."""
    for n in range(TRIES):
        cur = objects.get(key)
        try:
            return objects.put(key, merged(cur), content_type, if_match=cur.etag if cur else None, if_absent=cur is None)
        except Conflict:
            pause(random.uniform(0, 0.2 * (n + 1)))
    print(f"shared lookups not saved: {key} kept changing", flush=True)
    return None


def _load(data: bytes) -> dict:
    try:
        d = json.loads(data or b"{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _newest(a: Optional[dict], b: Optional[dict]) -> dict:
    out = dict(a or {})
    for k, v in (b or {}).items():
        if k not in out or (v.get("at") or 0) > (out[k].get("at") or 0):
            out[k] = v
    return out
