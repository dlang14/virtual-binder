"""Images for rows that had none after matching: a retry of the card databases, then PriceCharting's photo.

Results live in data/cache/images.json, keyed by PriceCharting id + matched card, so a row that has an image is never
looked up again. A source that answered "none" for a row is asked again after RETRY_MISS; a failed request is retried by the next build
(or, with skip_failed, after that many seconds). Lookups per build are capped by count and by time, and a source that
fails MAX_FAILS times is left alone for the rest of the build (the other sources in its group are still asked).
"""
import json
import os
import time

FOUND, MISS, FAILED = "found", "miss", "failed"
RETRY_MISS = 3 * 86400
MAX_FAILS = 3


def row_key(e):
    return f"{e['pcId']}|{(e.get('match') or {}).get('id', '')}"


class ImageFill:
    """db: lookups tried in order, each fn(e) -> (FOUND, {"img", "thumb", ...}) | (MISS, None) | (FAILED, None) | None
    (not applicable). pc: the PriceCharting photo lookup, or None to never use it. max_pc None means no cap."""

    def __init__(self, path, db, pc=None, max_lookups=40, max_pc=None, seconds=0, clock=time.time, retry_miss=RETRY_MISS,
                 skip_failed=0):
        self.path, self.db, self.pc, self.clock, self.retry_miss = path, list(db), pc, clock, retry_miss
        self.skip_failed, self.fails = skip_failed, {}   # (kind, index of the lookup) -> failed requests this build
        self.max_lookups, self.max_pc = max_lookups, max_pc
        self.deadline = clock() + seconds if seconds else None
        self.rows = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.rows = json.load(f).get("rows", {})
            except (ValueError, OSError):
                self.rows = {}
        self.used = self.pc_used = 0
        self.stats = {"cached": 0, "found": 0, "known_missing": 0, "missing": 0, "failed": 0, "deferred": 0}
        self.dirty = False

    def find(self, e):
        key = row_key(e)
        rec = self.rows.get(key)
        if rec and rec.get("img"):
            self.stats["cached"] += 1
            return self._image(rec)
        now = self.clock()
        kinds = [k for k, on in (("db", self.db), ("pc", self.pc)) if on]
        tried = {k: t for k, t in ((rec or {}).get("tried") or {}).items() if now - t < self.retry_miss}   # kind -> when it said "none"
        failed = {k: t for k, t in ((rec or {}).get("failed") or {}).items() if now - t < self.skip_failed}
        if kinds and all(k in tried for k in kinds):
            self.stats["known_missing"] += 1
            return None
        if kinds and all(k in tried or k in failed for k in kinds):
            self.stats["failed"] += 1
            return None
        fns = {"db": self.db, "pc": [self.pc]}
        open_kinds = [k for k in kinds if k not in tried and k not in failed and any(self._healthy(k, i) for i in range(len(fns[k]))) and
                      (self.used < self.max_lookups if k == "db" else self.max_pc is None or self.pc_used < self.max_pc)]
        if not open_kinds or (self.deadline and self.clock() >= self.deadline):
            self.stats["deferred"] += 1
            return None
        for kind in open_kinds:
            asked = kind_failed = False
            for i, fn in enumerate(fns[kind]):
                if not self._healthy(kind, i):   # left alone for this build: not asked, so a later build asks again
                    kind_failed = True
                    continue
                res = fn(e)
                if res is None:
                    continue
                if not asked:   # only lookups that apply to the row count against the budget
                    asked = True
                    if kind == "db":
                        self.used += 1
                    else:
                        self.pc_used += 1
                state, found = res
                if state == FOUND and found and found.get("img"):
                    rec = {**found, "source": kind, "t": int(now)}
                    self._store(key, rec)
                    self.stats["found"] += 1
                    return self._image(rec)
                if state == FAILED:
                    self.fails[(kind, i)] = self.fails.get((kind, i), 0) + 1
                    kind_failed = True
            if kind_failed:
                failed[kind] = int(now)
            else:
                tried[kind] = int(now)
                failed.pop(kind, None)
        if any(k in failed for k in open_kinds):
            self.stats["failed"] += 1
        else:
            self.stats["missing" if all(k in tried for k in kinds) else "deferred"] += 1
        new = {"img": None, "tried": tried}
        if self.skip_failed and failed:
            new["failed"] = failed
        if tried or new.get("failed"):   # a plain failure leaves nothing behind, so the next build retries it
            self._store(key, new)
        return None

    def _healthy(self, kind, i):
        return self.fails.get((kind, i), 0) < MAX_FAILS

    @staticmethod
    def _image(rec):
        out = {"img": rec["img"], "thumb": rec.get("thumb") or rec["img"], "source": rec.get("source", "db")}
        if rec.get("page"):
            out["page"] = rec["page"]
        return out

    def _store(self, key, rec):
        self.rows[key] = rec
        self.dirty = True

    def save(self):
        if not self.dirty:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "rows": self.rows}, f, separators=(",", ":"))
        os.replace(tmp, self.path)

    def summary(self):
        s = self.stats
        return (f"image fill: {s['found']} found, {s['cached']} from cache, {s['missing']} not in any source, "
                f"{s['known_missing']} skipped (checked recently), {s['failed']} failed, {s['deferred']} left for next time "
                f"({self.used} card-database and {self.pc_used} PriceCharting lookups)")
