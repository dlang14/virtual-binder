"""Trades between friends: an offer of cards for cards, accepted, declined or sent back changed (a counter), then handed
over in person. When both people say they've handed over their side, the cards move between the two collection CSVs
and both binders rebuild.

How a trade moves:
    offered    -> accepted | declined | cancelled | countered (a new offer replaces it)
    accepted   -> cancelled | (both handed over) completing -> completed
Either person can cancel until the cards start moving. Offers don't expire.

Storage: one copy of the trade under each person (PK USER#<sub>, SK TRADE#<id>), the two always written together in one
conditional transaction on the trade's version, so a person's trades are one Query and two taps at once can't both win.

Cards are CSV rows. A side lists {key, count}: the row's key (manage.row_keys, the page data's entry key) and how many of
its copies. Each line keeps a snapshot of the card (name, set, condition, image) and its price on the day of the offer;
prices show even for friends who hide them in shared binders, because the price is how people judge a trade.

Moving the cards: both CSVs are read and every line is found first (by key, else by the same card, grade and wear, in case
the file was re-uploaded); nothing moves unless all are there. The rows to add are saved on the trade, then each
person's file is rewritten on its own (conditional on its ETag), and the trade records each half as it lands, so a
retry finishes what's left without doing a half twice. A moved card keeps its card, condition, grade and cert; its
notes are dropped (except the wear the pricing step reads from them) and its cost basis is its price in the trade.
"""
from __future__ import annotations

import csv
import io
import re
import secrets
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import auth, friends, keys
from .rest import HttpError
from .storage import Conflict

from manage import COLUMNS, row_keys   # noqa: E402  (scripts/ is on the path: see __init__.py)
from pricing import parse_condition   # noqa: E402

TRADE_ID = re.compile(r"^[a-f0-9]{16}$")
MAX_CARDS = 40        # lines per side
MAX_COUNT = 999       # copies in one line
MAX_NOTE = 300
MAX_EVENTS = 40
OPEN = ("offered", "accepted", "completing")
FINAL = ("declined", "cancelled", "countered", "completed")
LINE_FIELDS = ("key", "count", "name", "product", "setName", "console", "number", "variant", "rarity", "grade", "graded",
               "wear", "cardId", "setId", "images", "unitCents")


def _now(clock: Callable[[], float]) -> int:
    return int(clock())


def _day(clock: Callable[[], float]) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(clock()))


# ---------------------------------------------------------------- the owner's page data (entries with prices)
class _Book:
    """One person's cards as their page data has them: entries by key, plus which ones their shared binders show."""

    def __init__(self, table, objects, sub: str):
        view = friends._parse_view(objects.get(keys.view(sub)))
        entries, self.by_key, self.by_pc, self.sets_by_key, _, _ = friends._index_view(view)
        self.store = friends._store_of(table, sub)

    def shared_keys(self) -> Set[str]:
        """Keys a friend may ask for: every card when "All cards" is shared, else the cards in shared binders."""
        if friends._shared_all_cards(self.store):
            return set(self.by_key)
        out: Set[str] = set()
        for b in friends._shared_binders_of(self.store):
            _, pages = friends._normalize_pages(b)
            for pg in pages:
                for slot in pg:
                    if slot and "k" in slot:
                        e = friends._resolve_entry(slot["k"], self.by_key, self.by_pc)
                        if e is not None and e.get("key"):
                            out.add(str(e["key"]))
        return out

    def line(self, key: str, count: int) -> dict:
        e = self.by_key.get(key)
        if e is None:
            raise HttpError(409, "a card in this trade is no longer in the collection; reload and try again")
        qty = int(e.get("qty") or 1)
        if count > qty:
            raise HttpError(400, f"only {qty} of {e.get('name') or 'that card'} to trade")
        c = friends._public_card(e, self.sets_by_key, True)
        price = e.get("price") if isinstance(e.get("price"), dict) else {}
        return {"key": key, "count": count, "name": c["name"], "product": c["product"], "setName": c["setName"], "console": c["console"],
                "number": c["number"], "variant": c["variant"], "rarity": c["rarity"], "grade": c["grade"], "graded": c["graded"],
                "wear": "" if c["graded"] else str(price.get("cond") or ""), "cardId": c["cardId"], "setId": c["setId"],
                "images": c["images"][:2], "unitCents": int(e.get("unitCents") or 0)}


def _parse_lines(raw: Any, side: str) -> List[Tuple[str, int]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HttpError(400, f"{side} must be a list of {{key, count}}")
    if len(raw) > MAX_CARDS:
        raise HttpError(400, f"a trade can have at most {MAX_CARDS} different cards on each side")
    out: Dict[str, int] = {}
    for it in raw:
        if not isinstance(it, dict) or not isinstance(it.get("key"), str) or not 0 < len(it["key"]) <= 400:
            raise HttpError(400, f"{side} must be a list of {{key, count}}")
        n = it.get("count", 1)
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_COUNT:
            raise HttpError(400, f"count must be a whole number from 1 to {MAX_COUNT}")
        out[it["key"]] = out.get(it["key"], 0) + n
    return list(out.items())


def _cents(lines: List[dict]) -> int:
    return sum(int(x.get("unitCents") or 0) * int(x.get("count") or 1) for x in lines)


# ---------------------------------------------------------------- the CSV side of moving cards
def _read_csv(blob) -> Tuple[List[str], List[dict], str]:
    if blob is None:
        return list(COLUMNS), [], "\n"
    text = blob.data.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text, newline=""))
    return list(reader.fieldnames or COLUMNS), list(reader), "\r\n" if "\r\n" in text else "\n"


def _write_csv(fields: List[str], rows: List[dict], newline: str) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, lineterminator=newline, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _qty(row: dict) -> int:
    try:
        return max(int(row.get("quantity") or 1), 1)
    except ValueError:
        return 1


def _wear(row: dict) -> str:
    if (row.get("grading-company") or "").strip():
        return ""
    c = parse_condition(row.get("notes")).condition
    return c.value if c else ""


def _find(rows: List[dict], line: dict) -> Optional[int]:
    """The row for a line: by key while it has enough copies, else the same card, grade and wear (a re-upload changes dates)."""
    rk = row_keys(rows)
    key, count = line["key"], int(line["count"])
    if key in rk and _qty(rows[rk.index(key)]) >= count:
        return rk.index(key)
    parts = key.split("|")
    if len(parts) < 3:
        return None
    for i, k in enumerate(rk):
        p = k.split("|")
        if p[:3] == parts[:3] and _qty(rows[i]) >= count and (not line.get("wear") or _wear(rows[i]) == line["wear"]):
            return i
    return None


def _moved_row(row: dict, line: dict, day: str) -> dict:
    """The receiver's new row: the same card, condition, grade and cert; no notes but the wear; cost basis = trade price."""
    count = int(line["count"])
    out = {c: "" for c in COLUMNS}
    for c in ("id", "product-name", "console-name", "include-string", "condition-string", "condition-id", "grading-company", "grading-cert-id"):
        out[c] = row.get(c, "") or ""
    out["price-in-pennies"] = str(round(int(row.get("price-in-pennies") or 0) / _qty(row) * count))
    out["notes"] = _wear(row) if _wear(row) not in ("", "NM") else ""
    out["cost-basis-in-pennies"] = str(int(line.get("unitCents") or 0) * count)
    out["quantity"] = str(count)
    out["date-entered"] = out["date-purchased"] = day
    return out


def _take(rows: List[dict], line: dict) -> bool:
    """Remove a line's copies from rows (the whole row, or fewer copies in it). False when it isn't there any more."""
    i = _find(rows, line)
    if i is None:
        return False
    row, count, old = rows[i], int(line["count"]), _qty(rows[i])
    if count >= old:
        del rows[i]
    else:
        for col in ("price-in-pennies", "cost-basis-in-pennies"):   # row totals: keep the per-card amounts
            row[col] = str(round(int(row.get(col) or 0) / old * (old - count)))
        row["quantity"] = str(old - count)
    return True


# ---------------------------------------------------------------- the service
class Trades:
    def __init__(self, table, objects, directory, builds, limits, clock: Callable[[], float] = time.time):
        self.table, self.objects, self.directory, self.builds, self.limits, self.clock = table, objects, directory, builds, limits, clock

    # ---- people ----
    def _friends(self, p: auth.Principal) -> List[dict]:
        return friends._active_friends(p, self.directory, self.table)

    def people(self, p: auth.Principal) -> dict:
        out = [friends._owner_info(u) for u in self._friends(p)]
        out.sort(key=lambda x: (x["ownerName"].lower(), x["ownerEmail"].lower()))
        return {"people": [{"ownerId": x["ownerId"], "name": x["ownerName"], "email": x["ownerEmail"]} for x in out]}

    def _friend(self, p: auth.Principal, oid: str) -> dict:
        u = next((u for u in self._friends(p) if friends.owner_id(str(u["sub"])) == oid), None) if friends.OWNER_ID.match(oid or "") else None
        if u is None:
            raise HttpError(404, "that person isn't on the site any more")
        return u

    def binder(self, p: auth.Principal, oid: str, bid: str) -> dict:
        """A friend's shared binder for the trade builder: like the Friends tab's, always with prices, never the wishlist."""
        if bid == friends.WISHLIST_ID:
            raise HttpError(404, "shared binder not found")
        return friends.get_shared_binder(p, oid, bid, self.table, self.objects, self.directory, force_prices=True)

    # ---- reading ----
    def _load(self, p: auth.Principal, tid: str) -> Tuple[dict, int]:
        got = self.table.trade_get(p.sub, tid) if TRADE_ID.match(tid or "") else None
        if not got:
            raise HttpError(404, "trade not found")
        return got

    def _save(self, t: dict, version: Optional[int]) -> int:
        t["updatedAt"] = _now(self.clock)
        new = 1 if version is None else version + 1
        try:
            self.table.trade_save((t["from"], t["to"]), t["id"], t, new, version)
        except Conflict:
            raise HttpError(409, "this trade just changed; reload it and try again") from None
        return new

    def _event(self, t: dict, sub: str, kind: str, **extra) -> None:
        t["events"] = (t.get("events") or [])[-(MAX_EVENTS - 1):] + [{"at": _now(self.clock), "by": sub, "kind": kind, **extra}]

    def view(self, t: dict, sub: str) -> dict:
        """The trade as one of its two people sees it: you / them, never a user id."""
        mine = t["from"] == sub
        other = t["to"] if mine else t["from"]
        give, get = (t["give"], t["get"]) if mine else (t["get"], t["give"])
        handed = t.get("handed") or {}
        st = t["status"]
        if st == "offered":
            section, needs = ("waiting", False) if mine else ("needs", True)
        elif st == "accepted":
            needs = bool(t.get("problem")) or (bool(handed.get(other)) and not handed.get(sub))
            section = "needs" if needs else "accepted"
        elif st == "completing":
            section, needs = "needs", True
        else:
            section, needs = "history", False
        pub = lambda lines: [{k: x.get(k) for k in LINE_FIELDS} for x in lines]   # noqa: E731
        names = t.get("names") or {}
        return {
            "id": t["id"], "status": st, "section": section, "needsYou": needs, "youSent": mine,
            "friend": {"ownerId": friends.owner_id(other), "name": names.get(other, "A friend")},
            "youGive": pub(give), "youGet": pub(get), "giveCents": _cents(give), "getCents": _cents(get),
            "note": t.get("note", ""), "noteByYou": mine, "counterOf": t.get("counterOf"), "replacedBy": t.get("replacedBy"),
            "handed": {"you": handed.get(sub), "them": handed.get(other)},
            "events": [{"at": e["at"], "kind": e["kind"], "by": "you" if e.get("by") == sub else "them",
                        **({"text": e["text"]} if e.get("text") else {})} for e in t.get("events") or ()],
            "problem": t.get("problem", ""), "createdAt": t["createdAt"], "updatedAt": t["updatedAt"], "completedAt": t.get("completedAt"),
        }

    def list(self, p: auth.Principal) -> dict:
        views = [self.view(t, p.sub) for t, _ in self.table.trade_list(p.sub)]
        views.sort(key=lambda v: -v["updatedAt"])
        hist = [v for v in views if v["section"] == "history"]
        keep = [v for v in views if v["section"] != "history"] + hist[:50]
        return {"trades": keep, "needsYou": sum(1 for v in views if v["needsYou"]), "historyCount": len(hist)}

    def count(self, p: auth.Principal) -> dict:
        """The red count, and when any of your trades last changed (the page fetches the list only when that moves)."""
        ts = [t for t, _ in self.table.trade_list(p.sub)]
        return {"needsYou": sum(1 for t in ts if self.view(t, p.sub)["needsYou"]), "updatedAt": max((t["updatedAt"] for t in ts), default=0)}

    def get(self, p: auth.Principal, tid: str) -> dict:
        return self.view(self._load(p, tid)[0], p.sub)

    # ---- offering and countering ----
    def offer(self, p: auth.Principal, body: dict) -> dict:
        self.limits.check(p, "change")
        friend = self._friend(p, str(body.get("to") or ""))
        fsub = str(friend["sub"])
        if fsub == p.sub:
            raise HttpError(400, "you can't trade with yourself")
        give, get = _parse_lines(body.get("give"), "give"), _parse_lines(body.get("get"), "get")
        if not give and not get:
            raise HttpError(400, "add at least one card to the trade")
        note = " ".join(str(body.get("note") or "").split())
        if len(note) > MAX_NOTE:
            raise HttpError(400, f"the note can be at most {MAX_NOTE} characters")
        prev, prev_v = None, None
        if body.get("counterOf"):
            prev, prev_v = self._load(p, str(body["counterOf"]))
            if prev["status"] != "offered" or {prev["from"], prev["to"]} != {p.sub, fsub}:
                raise HttpError(409, "that offer can't be changed any more")
        mine, theirs = _Book(self.table, self.objects, p.sub), _Book(self.table, self.objects, fsub)
        allowed = theirs.shared_keys()
        if prev:   # cards already in the offer stay allowed, shared or not
            allowed |= {x["key"] for x in (prev["give"] if prev["from"] == fsub else prev["get"])}
        give_lines = [mine.line(k, n) for k, n in give]
        for k, _ in get:
            if k not in allowed:
                raise HttpError(403, f"{friends._owner_info(friend)['ownerName']} hasn't shared that card")
        get_lines = [theirs.line(k, n) for k, n in get]
        now = _now(self.clock)
        me = next((u for u in friends._active_friends(p, self.directory, self.table, include_self=True) if u["sub"] == p.sub), None)
        t = {"id": secrets.token_hex(8), "from": p.sub, "to": fsub, "status": "offered", "give": give_lines, "get": get_lines,
             "note": note, "createdAt": now, "updatedAt": now, "handed": {}, "events": [],
             "names": {p.sub: friends._owner_info(me)["ownerName"] if me else p.username, fsub: friends._owner_info(friend)["ownerName"]}}
        if prev:
            t["counterOf"] = prev["id"]
            prev["status"], prev["replacedBy"] = "countered", t["id"]
            self._event(prev, p.sub, "countered")
            self._save(prev, prev_v)
        self._event(t, p.sub, "countered" if prev else "offered", **({"text": note} if note else {}))
        self._save(t, None)
        self.limits.consume(p, "change")
        return self.view(t, p.sub)

    # ---- answering ----
    def act(self, p: auth.Principal, tid: str, action: str) -> dict:
        t, v = self._load(p, tid)
        st, mine = t["status"], t["from"] == p.sub
        if action == "accept":
            if st != "offered" or mine:
                raise HttpError(409, "only the person an offer was sent to can accept it, while it's open")
            t["status"], t["acceptedAt"] = "accepted", _now(self.clock)
        elif action == "decline":
            if st != "offered" or mine:
                raise HttpError(409, "only the person an offer was sent to can decline it, while it's open")
            t["status"] = "declined"
        elif action == "cancel":
            if st not in ("offered", "accepted"):
                raise HttpError(409, "this trade can't be cancelled any more")
            t["status"] = "cancelled"
        elif action == "handed-over":
            return self.handed_over(p, t, v)
        else:
            raise HttpError(404, "no such route")
        self._event(t, p.sub, {"accept": "accepted", "decline": "declined", "cancel": "cancelled"}[action])
        self._save(t, v)
        return self.view(t, p.sub)

    # ---- handing over and moving the cards ----
    def handed_over(self, p: auth.Principal, t: dict, v: int) -> dict:
        if t["status"] == "completing":
            return self._finish(p, t, v)
        if t["status"] != "accepted":
            raise HttpError(409, "only an accepted trade can be handed over")
        handed = t.setdefault("handed", {})
        other = t["to"] if t["from"] == p.sub else t["from"]
        if handed.get(p.sub):
            return self.view(t, p.sub)
        if not handed.get(other):
            handed[p.sub] = _now(self.clock)
            t.pop("problem", None)
            self._event(t, p.sub, "handed")
            self._save(t, v)
            return self.view(t, p.sub)
        # The second person: find every card in both files before anything moves.
        files = {sub: _read_csv(self.objects.get(keys.collection(sub))) for sub in (t["from"], t["to"])}
        day = _day(self.clock)
        adds: Dict[str, List[dict]] = {t["from"]: [], t["to"]: []}
        missing = []
        for giver, lines in ((t["from"], t["give"]), (t["to"], t["get"])):
            receiver = t["to"] if giver == t["from"] else t["from"]
            rows = [dict(r) for r in files[giver][1]]
            for line in lines:
                i = _find(rows, line)
                if i is None:
                    missing.append((giver, line))
                    continue
                adds[receiver].append(_moved_row(rows[i], line, day))
                _take(rows, line)   # so two lines can't claim the same copy
        if missing:
            names = t.get("names") or {}
            what = "; ".join(f"{x['name']} ({x['setName']} #{x['number']}) isn't in {'your' if g == p.sub else names.get(g, 'their') + '’s'} collection"
                             for g, x in missing[:3])
            t["problem"] = f"The cards can't move yet: {what}. Cancel this trade and make a new one, or add the card back."
            self._save(t, v)
            raise HttpError(409, t["problem"])
        handed[p.sub] = _now(self.clock)
        t.pop("problem", None)
        t["status"], t["adds"], t["moved"] = "completing", adds, {}
        self._event(t, p.sub, "handed")
        v = self._save(t, v)
        return self._finish(p, t, v)

    def _finish(self, p: auth.Principal, t: dict, v: int) -> dict:
        lines_out = {t["from"]: t["give"], t["to"]: t["get"]}
        moved = t.setdefault("moved", {})
        for sub in (t["from"], t["to"]):
            if moved.get(sub):
                continue
            short = self._move_half(sub, lines_out[sub], (t.get("adds") or {}).get(sub) or [])
            moved[sub] = True
            if short:
                t.setdefault("notes", []).append(f"{len(short)} card(s) were already gone from one collection when the cards moved")
            v = self._save(t, v)
        t["status"], t["completedAt"] = "completed", _now(self.clock)
        t.pop("adds", None)
        self._event(t, p.sub, "completed")
        self._save(t, v)
        for sub in (t["from"], t["to"]):
            try:
                self.builds.request(sub, "change")
            except Exception:   # the cards moved; the next change or nightly refresh rebuilds the page
                traceback.print_exc()
        return self.view(t, p.sub)

    def _move_half(self, sub: str, out_lines: List[dict], add_rows: List[dict]) -> List[dict]:
        """Take out_lines out of sub's CSV and append add_rows, conditional on the file not changing meanwhile."""
        key = keys.collection(sub)
        for attempt in range(3):
            blob = self.objects.get(key)
            fields, rows, nl = _read_csv(blob)
            short = [line for line in out_lines if not _take(rows, line)]
            for r in add_rows:
                rows.append({c: r.get(c, "") for c in fields})
            try:
                self.objects.put(key, _write_csv(fields, rows, nl), "text/csv; charset=utf-8",
                                 if_match=blob.etag if blob else None, if_absent=blob is None)
                return short
            except Conflict:
                if attempt == 2:
                    raise HttpError(409, "a collection changed while the cards were moving; tap again to finish") from None
        return []
