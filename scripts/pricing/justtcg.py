"""JustTCG client: per-condition TCGplayer prices by TCGplayer product id.

POST https://api.justtcg.com/v1/cards with a JSON list of {"tcgplayerId", "condition"}; up to 20 per request on the
free tier (100 requests/day, 1,000/month). Each answer lists the card's variants (one per printing) at the asked
condition, each with a price and a priceStatus.

GET https://api.justtcg.com/v1/cards?game=pokemon&q=<name>&number=<number> finds a card's TCGplayer product id (and which
printings each product has) when TCGdex has none. It shares the key, rate limiter, retries and quota with the batch call.
"""
from __future__ import annotations

import time
import urllib.parse
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .domain import Condition, alnum
from .net import HttpResult, RateLimiter, auth_warning, request_json, warn_stderr

URL = "https://api.justtcg.com/v1/cards"
BATCH = 20
SEARCH_LIMIT = 20          # cards asked for in one search
MAX_SEARCHES = 10          # searches a build may spend out of its request budget (batch prices need the rest)
FREE_PER_MINUTE = 9        # the free plan allows 10 a minute; one spare, until the plan's own limit is known from _metadata
RATE_TRIES = 3             # attempts at one request while the per-minute limit says 429
WINDOW = 60.0
PRIMARY_ENV, BACKUP_ENV = "JUSTTCG_API_KEY", "JUSTTCG_BACKUP_API_KEY"
SLOTS = {PRIMARY_ENV: "primary", BACKUP_ENV: "backup"}   # key slot names in usage files and the admin page
DAILY, MONTHLY = "DAILY_LIMIT_EXCEEDED", "REQUEST_LIMIT_EXCEEDED"   # 429 codes that won't clear within a minute
SOURCE = "JustTCG (TCGplayer market)"

_COND_KEYS = {"nm": Condition.NM, "nearmint": Condition.NM, "lp": Condition.LP, "lightlyplayed": Condition.LP,
              "mp": Condition.MP, "moderatelyplayed": Condition.MP, "hp": Condition.HP, "heavilyplayed": Condition.HP,
              "dmg": Condition.DMG, "damaged": Condition.DMG}


@dataclass(frozen=True)
class Listing:
    """One printing of a product at one condition."""
    printing: str                    # the provider's label, e.g. "Reverse Holofoil"
    price: Optional[float]           # USD, None when the provider has no price
    status: str                      # "current", "expired", "unpriced", ...
    updated: Optional[int] = None    # epoch seconds

    def to_json(self) -> dict:
        return {"printing": self.printing, "price": self.price, "status": self.status, "updated": self.updated}

    @staticmethod
    def from_json(d: dict) -> "Listing":
        return Listing(d.get("printing", ""), d.get("price"), d.get("status", ""), d.get("updated"))


@dataclass(frozen=True)
class ProductPrices:
    """What the provider says about one (product, condition). found=False: the provider doesn't know the product."""
    found: bool
    listings: Tuple[Listing, ...] = ()
    name: Optional[str] = None       # the provider's product name, e.g. "Testmon - 12 (Pokemon Center Exclusive)"
    set_name: Optional[str] = None
    number: Optional[str] = None

    def to_json(self) -> dict:
        return {"found": self.found, "listings": [l.to_json() for l in self.listings], "name": self.name,
                "set": self.set_name, "number": self.number}

    @staticmethod
    def from_json(d: dict) -> "ProductPrices":
        return ProductPrices(bool(d.get("found")), tuple(Listing.from_json(x) for x in d.get("listings", [])),
                             d.get("name"), d.get("set"), d.get("number"))


@dataclass(frozen=True)
class SearchHit:
    """One card from a JustTCG search: its product id and the printings its variants carry (any condition)."""
    tcgplayer_id: str
    name: str
    set_name: str
    number: str
    printings: Tuple[str, ...] = ()  # the provider's labels, e.g. "Holofoil", "1st Edition Holofoil"
    details: str = ""                # e.g. "Pokemon Center Exclusive"

    def to_json(self) -> dict:
        return {"id": self.tcgplayer_id, "name": self.name, "set": self.set_name, "number": self.number,
                "printings": list(self.printings), "details": self.details}

    @staticmethod
    def from_json(d: dict) -> "SearchHit":
        return SearchHit(str(d.get("id") or ""), d.get("name") or "", d.get("set") or "", str(d.get("number") or ""),
                         tuple(d.get("printings") or ()), d.get("details") or "")


class ProviderError(Exception):
    """The provider couldn't answer (quota, outage, bad key). Never cached. pending: it may answer later (quota, outage),
    as opposed to a key or setup problem. auth: the key was rejected."""

    def __init__(self, message: str, pending: bool = False, auth: bool = False):
        super().__init__(message)
        self.pending = pending
        self.auth = auth


def condition_of(label: Optional[str]) -> Optional[Condition]:
    return _COND_KEYS.get(alnum(label))


def chunk_unique_ids(pairs: List[Tuple[str, Condition]], size: int = BATCH) -> List[List[Tuple[str, Condition]]]:
    """Split (product id, condition) pairs into requests of at most `size`, never putting the same product twice in
    one request (an answer is matched to its request by product id, so two conditions of one card can't share one)."""
    chunks: List[List[Tuple[str, Condition]]] = []
    for pair in pairs:
        for ch in chunks:
            if len(ch) < size and all(p != pair[0] for p, _ in ch):
                ch.append(pair)
                break
        else:
            chunks.append([pair])
    return chunks


def _headroom(per_minute: int) -> int:
    """How many requests a minute to use of a plan's limit: all but one on the small plans, 90% on the big ones."""
    return max(1, min(per_minute - 1, int(per_minute * 0.9)))


def _retry_after(res: HttpResult) -> Optional[float]:
    for k, v in (res.headers or {}).items():
        if k.lower() == "retry-after":
            try:
                return min(max(float(v), 1.0), WINDOW + 5)
            except ValueError:
                return None
    return None


def _code(res: HttpResult) -> Optional[str]:
    return res.data.get("code") if isinstance(res.data, dict) else None


class JustTcgClient:
    """Uses the primary key and, once it is rejected (401/403) or its daily or monthly quota is spent, the backup key for the rest
    of the run. prefer_backup reverses that order (the nightly refresh), falling back to the primary. Sends at most `per_minute` requests a minute (the plan's own limit once the first answer reports it), waits out a
    per-minute 429 and tries again, and stops sending for good once the daily or monthly quota is spent."""

    def __init__(self, api_key: str, max_requests: int = 30, request: Callable[..., HttpResult] = request_json,
                 pace: float = 0.5, sleep: Callable[[float], None] = time.sleep, per_minute: int = FREE_PER_MINUTE,
                 clock: Callable[[], float] = time.monotonic, max_searches: int = MAX_SEARCHES,
                 warn: Callable[[str], None] = warn_stderr, backup_api_key: Optional[str] = None,
                 prefer_backup: bool = False):
        self._keys: List[Tuple[str, str]] = []   # (env name, key): the primary first (the backup first when prefer_backup), a repeat dropped
        order = [(PRIMARY_ENV, api_key), (BACKUP_ENV, backup_api_key)]
        for name, key in (reversed(order) if prefer_backup else order):
            key = (key or "").strip()
            if key and key not in [k for _, k in self._keys]:
                self._keys.append((name, key))
        self._keys = self._keys or [(PRIMARY_ENV, "")]
        self._at = 0                     # index of the key in use; only moves forward
        self.max_requests = max_requests
        self._request, self._pace, self._sleep = request, pace, sleep
        self._per_minute, self._clock = per_minute, clock
        self._limiter = RateLimiter(per_minute, WINDOW, clock, sleep)
        self.requests_made = 0           # every request sent, including ones answered 429
        self.cards_sent = 0              # (product, condition) pairs in those requests, once per batch
        self.max_searches, self.searches_made = max_searches, 0   # searches are requests too; this caps how many of them
        self._warn, self._rejected = warn, 0   # _rejected: the 401/403 the key got, once seen
        self.quotas: Dict[str, Dict[str, object]] = {}   # slot -> last _metadata that key's answers carried; a failover keeps the old key's
        self.slot_requests: Dict[str, int] = {}          # slot -> requests sent with that key (including ones answered 429)
        self.slot_cards: Dict[str, int] = {}             # slot -> cards in the batches that key answered
        self._spent: Optional[str] = None    # why nothing more is sent, once the daily or monthly quota is gone

    @property
    def slot(self) -> str:
        """The key in use: "primary" or "backup"."""
        return SLOTS[self._keys[self._at][0]]

    @property
    def quota(self) -> Dict[str, object]:
        """The key in use's last _metadata (plan, per-minute, daily and monthly counts); empty until it has answered."""
        return self.quotas.get(self.slot, {})

    def key_usage(self) -> Dict[str, dict]:
        """{slot: {"requests", "cards", "quota"}} for each key that sent a request or reported a quota. Never holds a key."""
        return {s: {"requests": self.slot_requests.get(s, 0), "cards": self.slot_cards.get(s, 0), "quota": dict(self.quotas.get(s, {}))}
                for s in SLOTS.values() if self.slot_requests.get(s) or self.quotas.get(s)}

    def fetch(self, pairs: Iterable[Tuple[str, Condition]]) -> Dict[Tuple[str, Condition], object]:
        """{(product id, condition): ProductPrices | ProviderError}. Spends one request per batch of up to 20."""
        out: Dict[Tuple[str, Condition], object] = {}
        for chunk in chunk_unique_ids(list(dict.fromkeys(pairs))):
            if self._spent or self.requests_made >= self.max_requests:
                for p in chunk:
                    out[p] = ProviderError(self._spent or f"request budget of {self.max_requests} reached for this build", pending=True)
                continue
            if self.requests_made:
                self._sleep(self._pace)
            res = self._send([{"tcgplayerId": str(p), "condition": c.value} for p, c in chunk])
            self.cards_sent += len(chunk)
            self.slot_cards[self.slot] = self.slot_cards.get(self.slot, 0) + len(chunk)
            if res.status != 200 or not isinstance(res.data, dict):
                err = self._error(res)
                for p in chunk:
                    out[p] = err
                continue
            self._note_quota(res.data)
            by_id = {str(c.get("tcgplayerId")): c for c in res.data.get("data") or [] if isinstance(c, dict)}
            for pid, cond in chunk:
                out[(pid, cond)] = parse_product(by_id.get(str(pid)), cond)
        return out

    def search_cards(self, name: str, number: Optional[str] = None) -> List[SearchHit]:
        """Cards whose name matches name (and number, when given; JustTCG reads '152' and '0152' alike). One request,
        counted against the build's request and search budgets. Raises ProviderError; picking the right hit is the caller's job."""
        if self._rejected:
            raise ProviderError(f"JustTCG: API key rejected (HTTP {self._rejected})", auth=True)
        if self._spent:
            raise ProviderError(self._spent, pending=True)
        if self.searches_made >= self.max_searches or self.requests_made >= self.max_requests:
            raise ProviderError("JustTCG search budget for this build reached", pending=True)
        if self.requests_made:
            self._sleep(self._pace)
        self.searches_made += 1
        q = {"game": "pokemon", "q": name, "limit": SEARCH_LIMIT}
        if number:
            q["number"] = number.split("/")[0].strip()
        res = self._send(None, f"{URL}?{urllib.parse.urlencode(q)}")
        if res.status == 404:
            return []
        if res.status != 200 or not isinstance(res.data, dict):
            raise self._error(res)
        self._note_quota(res.data)
        return [h for h in (parse_hit(c) for c in res.data.get("data") or [] if isinstance(c, dict)) if h]

    def _note_quota(self, data: dict) -> None:
        if data.get("_metadata"):
            self.quotas[self.slot] = dict(data["_metadata"])
        rate = self.quota.get("apiRateLimit")
        if isinstance(rate, int) and rate > 0:
            self._limiter.limit = _headroom(rate)

    def _send(self, body: Optional[list], url: str = URL) -> HttpResult:
        """POST body (or GET when it is None) with the key in use, retrying once per spare key when that key is out or rejected."""
        while True:
            res = self._send_once(body, url)
            if not self._can_fail_over(res):
                break
            self._fail_over(res)
        if res.status in (401, 403) and not self._rejected:
            self._rejected = res.status
            self._warn(auth_warning("JustTCG", res.status, self._keys[self._at][0]))
        return res

    def _send_once(self, body: Optional[list], url: str) -> HttpResult:
        """One request with the per-minute limiter and the 429 retry."""
        extra = {"body": body} if body is not None else {}
        for attempt in range(1, RATE_TRIES + 1):
            self._limiter.wait()
            self.requests_made += 1
            self.slot_requests[self.slot] = self.slot_requests.get(self.slot, 0) + 1
            res = self._request(url, headers={"x-api-key": self._keys[self._at][1]}, no_retry_429=(DAILY, MONTHLY, "RATE_LIMIT_EXCEEDED"), **extra)
            if res.status != 429 or _code(res) in (DAILY, MONTHLY) or attempt == RATE_TRIES:
                break
            self._sleep(_retry_after(res) or WINDOW)   # the minute window: Retry-After if sent, else a whole minute
        return res

    def _can_fail_over(self, res: HttpResult) -> bool:
        out_of_quota = res.status == 429 and _code(res) in (DAILY, MONTHLY)
        return (out_of_quota or res.status in (401, 403)) and self._at + 1 < len(self._keys)

    def _fail_over(self, res: HttpResult) -> None:
        why = {DAILY: "daily request limit reached", MONTHLY: "monthly request limit reached"}.get(_code(res), "") \
            if res.status == 429 else f"key rejected (HTTP {res.status})"
        old, new = self._keys[self._at][0], self._keys[self._at + 1][0]
        self._warn(f"pricing warning: JustTCG {why} on {old}; using {new} for the rest of this run.")
        self._mark_spent(_code(res) if res.status == 429 else None)
        self._at += 1
        self._limiter = RateLimiter(self._per_minute, WINDOW, self._clock, self._sleep)   # limits are per key
        self._spent, self._rejected = None, 0

    def _mark_spent(self, code: Optional[str]) -> None:
        """A 429 says the key is out but carries no counters: show the last ones it reported as used up."""
        q = self.quotas.get(self.slot)
        fields = {DAILY: ("apiDailyLimit", "apiDailyRequestsUsed", "apiDailyRequestsRemaining"),
                  MONTHLY: ("apiRequestLimit", "apiRequestsUsed", "apiRequestsRemaining")}.get(code)
        if q and fields and isinstance(q.get(fields[0]), int):
            q[fields[1]], q[fields[2]] = q[fields[0]], 0

    def _error(self, res: HttpResult) -> ProviderError:
        if res.status == 429:
            code = _code(res)
            if code == DAILY:
                self._spent = "JustTCG daily request limit reached (resets at 00:00 UTC)"
            elif code == MONTHLY:
                self._spent = "JustTCG monthly request limit reached (resets on your billing day)"
            self._mark_spent(code)
            return ProviderError(self._spent or f"JustTCG per-minute rate limit ({self._limiter.limit}/min used) still hit after "
                                 f"{RATE_TRIES} tries", pending=True)
        msg = {401: "API key rejected (HTTP 401)", 403: "API key rejected (HTTP 403)", 0: "network error"}.get(res.status, f"HTTP {res.status}")
        return ProviderError(f"JustTCG: {msg}", pending=res.status == 0 or res.status >= 500, auth=res.status in (401, 403))


def parse_hit(card: dict) -> Optional[SearchHit]:
    """A JustTCG card object from a search -> SearchHit (None without a product id)."""
    pid = card.get("tcgplayerId")
    if not pid:
        return None
    printings = tuple(dict.fromkeys(str(v["printing"]) for v in card.get("variants") or []
                                    if v.get("printing") and v.get("language") in (None, "English")))
    return SearchHit(str(pid), str(card.get("name") or ""), str(card.get("set_name") or ""), str(card.get("number") or ""),
                     printings, str(card.get("details") or ""))


def parse_product(card: Optional[dict], cond: Condition) -> ProductPrices:
    """A JustTCG card object -> its listings at `cond` (variants at any other condition are ignored, never used)."""
    if not card:
        return ProductPrices(False)
    listings = []
    for v in card.get("variants") or []:
        if condition_of(v.get("condition")) is not cond:
            continue
        if v.get("language") not in (None, "English"):
            continue
        price = v.get("price")
        listings.append(Listing(str(v.get("printing") or ""), float(price) if isinstance(price, (int, float)) else None,
                                str(v.get("priceStatus") or ""), v.get("lastUpdated")))
    name = " ".join(x for x in (card.get("name"), card.get("details")) if isinstance(x, str) and x.strip()) or None
    return ProductPrices(True, tuple(listings), name, card.get("set_name"), card.get("number"))
