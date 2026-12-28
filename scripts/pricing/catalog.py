"""Card catalog: find cards by name / set / number and resolve each to a TCGplayer product id.

Independent of the CSV and the build script. A search UI can call `search()` for candidates and `find_tcgplayer_id()`
for a card it already has; `pricing.service.PricingService` then turns (id, condition, printing) into a price.

Sources: TCGdex (free, no key) lists cards and carries TCGplayer product ids; a JustTCG search (the same key as pricing)
is the rescue for cards TCGdex has no id for, such as some promos, and finds a product with the right printing. PkmnPrices
(key, 1 credit per search) is only a deprecated second try.
"""
from __future__ import annotations

import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Callable, List, Optional, Sequence, Tuple

from .domain import CardRef, PrintingWant, alnum, parse_printing, parse_variant_tag, printing_fits
from .justtcg import ProviderError, SearchHit
from .net import RateLimiter, auth_warning, request_json, warn_stderr
from .store import TtlCache

TCGDEX = "https://api.tcgdex.net/v2/en"
_KINDS = {"normal": ("Normal", None), "holo": ("Holo", "Holo"), "reverse": ("Reverse Holo", "Reverse Holo")}  # TCGdex type -> label, tag
_EDITIONS = {"": ("", "", None), "shadowless": ("shadowless-", "Shadowless ", "Shadowless"),
             "1st": ("1st-", "1st Edition ", "1st Edition")}   # edition -> option key prefix, label prefix, tag
_OLD_PRINT_TAGS = {"shadowless", "1stedition"}
PKMNPRICES = "https://api.pkmnprices.com/v1"
PKMN_PER_MINUTE = 55

_MARKED = re.compile(r"exclusive|stamp|pre-?release|staff|league|jumbo|cosmos|cracked|ball|pattern|promo|winner|champion|error|cheek", re.I)
NO_PKMN_KEY = "no PkmnPrices key"

# fetch_json(url, cache_name) -> parsed JSON or None. The build passes its own cached fetcher.
FetchJson = Callable[[str, str], object]


@dataclass(frozen=True)
class PrintingOption:
    """One printing of a card that the price sources can tell apart."""
    key: str                         # what a client sends back: "holo", "reverse", "1st-normal"
    label: str                       # "Reverse Holo"
    tag: Optional[str]               # the [bracket] tag in the collection row's product name that the pricing step reads
    tcgplayer_id: Optional[str]      # TCGplayer product of this printing (1st Edition can be a different product)


@dataclass(frozen=True)
class CatalogCard:
    source: str                      # "tcgdex" or "pkmnprices"
    card_id: str                     # that source's id for the card
    name: str
    set_name: str
    number: str
    image: Optional[str] = None
    tcgplayer_id: Optional[str] = None
    marks: Tuple[str, ...] = ()      # stamp / pattern / distribution that make this a special product ("Pokemon Center Exclusive")
    rarity: Optional[str] = None
    printings: Tuple[PrintingOption, ...] = ()
    price: Optional[Tuple[int, str, str]] = None   # TCGdex market price: (cents, "USD" | "EUR", source), see market_price()


TCGP_VARIANTS = ["normal", "holofoil", "reverse-holofoil", "1st-edition-holofoil", "1st-edition-normal", "unlimited-holofoil", "unlimited"]


def market_price(pricing) -> Optional[dict]:
    """Market price from a TCGdex card's 'pricing': the TCGplayer market price in USD (normal print first), else the
    Cardmarket trend in EUR. None when TCGdex has no price. Never estimated. (build.py's Set Completion uses it too.)"""
    tp = (pricing or {}).get("tcgplayer") or {}
    variants = [v for v in TCGP_VARIANTS if v in tp] + [v for v in tp if v not in TCGP_VARIANTS and isinstance(tp[v], dict)]
    for v in variants:
        mp = (tp.get(v) or {}).get("marketPrice")
        if isinstance(mp, (int, float)) and mp > 0:
            return {"c": round(mp * 100), "cur": "USD", "src": "TCGplayer market", "var": v,
                    "pid": tp[v].get("productId"), "upd": (tp.get("updated") or "")[:10]}
    cm = (pricing or {}).get("cardmarket") or {}
    for k in ("trend", "avg"):
        if isinstance(cm.get(k), (int, float)) and cm[k] > 0:
            return {"c": round(cm[k] * 100), "cur": "EUR", "src": "Cardmarket " + k, "upd": (cm.get("updated") or "")[:10]}
    return None


def set_of(card_id: str) -> str:
    """The TCGdex set id in a card id: 'sv03.5-025' -> 'sv03.5', '30th-c-58' -> '30th-c', 'P-A-009' -> 'P-A'."""
    return card_id.rsplit("-", 1)[0] if "-" in card_id else ""


def _number_key(card_id: str) -> Tuple[str, int, str]:
    """Sorts a set's cards by printed number: 2 before 10, TG01 after the plain numbers."""
    local = card_id.rsplit("-", 1)[-1]
    m = re.match(r"^([A-Za-z]*)(\d+)", local)
    return (m.group(1).upper(), int(m.group(2)), local) if m else ("~", 0, local)


SORTS = ("newest", "oldest", "price_desc", "price_asc")
POCKET_SERIE = "tcgp"   # Pokemon TCG Pocket: digital-only cards, never in a collection, so search leaves them out
PRICE_SORT_MAX = 400    # sorting by price fetches every matching card; past this many, narrow the search first
EUR_TO_USD = 1.1        # only to put Cardmarket euro prices in order among dollar ones; never shown

# Rarity filters for Add cards: key -> TCGdex rarities (sent to TCGdex as one "eq:A|B" filter). add.js lists the same keys.
RARITY_GROUPS = {
    "base": ("Common", "Uncommon", "Rare"),
    "holo": ("Rare Holo", "Holo Rare", "Holo Rare V", "Holo Rare VMAX", "Holo Rare VSTAR", "Rare Holo LV.X", "Rare PRIME"),
    "double": ("Double rare",),
    "ir": ("Illustration rare",),
    "ultra": ("Ultra Rare", "Full Art Trainer"),
    "sir": ("Special illustration rare",),
    "hyper": ("Hyper rare", "Mega Hyper Rare", "Secret Rare"),
    "shiny": ("Shiny rare", "Shiny rare V", "Shiny rare VMAX", "Shiny Ultra Rare", "Amazing Rare", "Radiant Rare"),
    "ace": ("ACE SPEC Rare",),
    "promo": ("Promo",),
}


class CatalogTooBroad(Exception):
    """A price sort over more cards than PRICE_SORT_MAX: the caller should narrow it (a set, a rarity, a longer name)."""


def _price_key(card: Optional["CatalogCard"]) -> Optional[float]:
    if not card or not card.price:
        return None
    return card.price[0] * (EUR_TO_USD if card.price[1] == "EUR" else 1)


class CatalogUnavailable(Exception):
    """The card source could not be reached (as opposed to reached and found nothing)."""


@dataclass(frozen=True)
class IdLookup:
    tcgplayer_id: Optional[str]
    source: str = ""                 # "tcgdex" | "justtcg" | "pkmnprices" when found
    reason: str = ""                 # why not, when not found
    transient: bool = False          # the miss is down to a budget or outage, not the card, so don't remember it


def norm_number(n: Optional[str]) -> str:
    """'034/165' -> '34', 'SWSH286' -> 'swsh286'."""
    return re.sub(r"^0+(?=\d)", "", (n or "").strip().lower().split("/")[0])


def _set_key(name: str) -> str:
    """'ME: 30th Celebration' -> '30thcelebration' (drops a 'Pokemon ' prefix and a 'SV05:'-style era prefix)."""
    name = re.sub(r"^Pokemon\s+", "", name or "")
    return alnum(re.sub(r"^[A-Za-z]{1,5}\d{0,2}:\s*", "", name))


def set_score(wanted: Sequence[str], actual: str) -> int:
    """How well a set name fits any of the wanted names: 2 same name, 1 one contains the other, 0 no."""
    a, best = _set_key(actual), 0
    for w in (_set_key(x) for x in wanted if x):
        if w and a and w == a:
            return 2
        if w and a and (w in a or a in w):
            best = 1
    return best


def set_matches(wanted: str, actual: str) -> bool:
    """Loose set-name match: 'Pokemon Promo' vs 'ME: Mega Evolution Promo', 'Jungle' vs 'Jungle'."""
    return set_score([wanted], actual) > 0


def _strip_parens(name: str) -> str:
    """'Gengar (Prime)' -> 'Gengar'."""
    return re.sub(r"\s*\([^)]*\)\s*", " ", name or "").strip()


def _hit_marked(h: SearchHit) -> bool:
    """A stamped / patterned / exclusive product: its details or a bracket in its name say so."""
    inner = " ".join(re.findall(r"[(\[]([^)\]]*)[)\]]", h.name))
    return bool(_MARKED.search(f"{h.details} {inner}"))


def _name_close(a: str, b: str) -> bool:
    a, b = alnum(a), alnum(b)
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.85


class CardCatalog:
    def __init__(self, fetch_json: FetchJson, pkmnprices_key: Optional[str] = None, search_cache: Optional[TtlCache] = None,
                 request: Callable = request_json, max_pkmn_requests: int = 60, limiter: Optional[RateLimiter] = None,
                 justtcg=None, warn: Callable[[str], None] = warn_stderr):
        self._fetch, self._pk_key, self._cache, self._request = fetch_json, pkmnprices_key, search_cache, request
        self._justtcg, self._warn, self._pk_rejected = justtcg, warn, False   # justtcg: a JustTcgClient (anything with search_cards)
        self._searched: dict = {}
        self._limiter = limiter or RateLimiter(PKMN_PER_MINUTE)   # PkmnPrices allows 60 a minute on every plan below Scale
        self.max_pkmn_requests = max_pkmn_requests
        self.pkmn_requests = 0

    def save(self) -> None:
        if self._cache:
            self._cache.save()

    def fetch_json(self, url: str, name: str):
        return self._fetch(url, name)

    # -------------------------------------------------------------- TCGdex
    def tcgdex_set(self, set_id: str) -> Optional[dict]:
        return self._fetch(f"{TCGDEX}/sets/{urllib.parse.quote(set_id)}", f"dex_en_{set_id}.json")  # type: ignore[return-value]

    def tcgdex_card(self, card_id: str) -> Optional[dict]:
        return self._fetch(f"{TCGDEX}/cards/{urllib.parse.quote(card_id)}", f"dexcard_en_{card_id.replace('/', '_')}.json")  # type: ignore[return-value]

    @staticmethod
    def tcgplayer_id_in(detail: Optional[dict]) -> Optional[str]:
        """TCGplayer product id of a TCGdex card's plain printing: its unstamped, standard-size variant when TCGdex lists
        variants (stamped ones are other products), else the pricing block."""
        for v in (detail or {}).get("variants_detailed") or []:
            pid = (v.get("thirdParty") or {}).get("tcgplayer")
            if pid and not v.get("stamp") and v.get("size") in (None, "standard"):
                return str(pid)
        tp = ((detail or {}).get("pricing") or {}).get("tcgplayer") or {}
        for v in tp.values():
            if isinstance(v, dict) and v.get("productId"):
                return str(v["productId"])
        return None

    def search(self, name: str, set_name: Optional[str] = None, number: Optional[str] = None, limit: int = 10) -> List[CatalogCard]:
        """Candidate cards from TCGdex whose name contains `name`, optionally narrowed by set and printed number.
        Each carries its TCGplayer id when TCGdex has one."""
        q = {"name": name}
        if number:
            q["localId"] = norm_number(number)
        listing = self._fetch(f"{TCGDEX}/cards?{urllib.parse.urlencode(q)}", f"dexsearch_{alnum(name)}_{alnum(number)}.json")
        out: List[CatalogCard] = []
        for brief in (listing or [])[:60]:  # type: ignore[union-attr]
            if len(out) >= limit:
                break
            d = self.tcgdex_card(brief["id"])
            if not d:
                continue
            sname = (d.get("set") or {}).get("name", "")
            if set_name and not set_matches(set_name, sname):
                continue
            out.append(self.card_from_detail(d))
        return out

    def card_from_detail(self, d: dict) -> CatalogCard:
        mp = market_price(d.get("pricing"))
        return CatalogCard("tcgdex", d["id"], d.get("name", ""), (d.get("set") or {}).get("name", ""), str(d.get("localId", "")),
                           (d.get("image") + "/high.webp") if d.get("image") else None, self.tcgplayer_id_in(d),
                           rarity=d.get("rarity"), printings=self.printings_in(d),
                           price=(mp["c"], mp["cur"], mp["src"]) if mp else None)

    def set_ranks(self) -> dict:
        """{TCGdex set id: its place in release order (0 = oldest)}; empty when TCGdex's set list isn't available.
        The same cached file as build.py's set catalog."""
        sets = self._fetch(f"{TCGDEX}/sets", "tcgdex_sets_en.json")
        return {s["id"]: i for i, s in enumerate(sets)} if isinstance(sets, list) else {}

    def pocket_sets(self) -> frozenset:
        """Set ids of Pokemon TCG Pocket (digital only); empty when TCGdex doesn't answer."""
        serie = self._fetch(f"{TCGDEX}/series/{POCKET_SERIE}", f"tcgdex_serie_en_{POCKET_SERIE}.json")
        return frozenset(s["id"] for s in (serie or {}).get("sets") or []) if isinstance(serie, dict) else frozenset()

    @classmethod
    def printings_in(cls, d: dict) -> Tuple[PrintingOption, ...]:
        """The printings TCGdex lists for a card that pricing can price faithfully: Normal, Holo, Reverse Holo, their
        Shadowless versions (Base Set) and their 1st Edition versions, one each. Stamped promos, jumbo cards, red-cheek
        Pikachu and other special products are left out (they are separate TCGplayer products the price sources can't
        identify); when TCGdex lists several 1st Edition products the first is used."""
        found: dict = {}
        for v in d.get("variants_detailed") or []:
            stamp = v.get("stamp") or []
            if v.get("type") not in _KINDS or v.get("size") not in (None, "standard") or (stamp and stamp != ["1st-edition"]):
                continue
            edition = "1st" if stamp else {None: "", "unlimited": "", "shadowless": "shadowless"}.get(v.get("subtype"))
            if edition is None:
                continue
            pid = (v.get("thirdParty") or {}).get("tcgplayer")
            if (v["type"], edition) not in found or (pid and not found[(v["type"], edition)]):
                found[(v["type"], edition)] = str(pid) if pid else None
        extra_normal_tag = any(kind == "holo" and not edition for kind, edition in found)  # normal and holo both exist: say which
        out = [PrintingOption((_EDITIONS[edition][0] + kind), _EDITIONS[edition][1] + _KINDS[kind][0],
                              _EDITIONS[edition][2] or ("Normal" if kind == "normal" and extra_normal_tag else _KINDS[kind][1]),
                              found[(kind, edition)])
               for edition in _EDITIONS for kind in _KINDS if (kind, edition) in found]
        if not out:
            return (PrintingOption("default", "Standard", None, cls.tcgplayer_id_in(d)),)
        if len(out) == 1 and not out[0].tcgplayer_id:
            out[0] = PrintingOption(out[0].key, out[0].label, out[0].tag, cls.tcgplayer_id_in(d))
        return tuple(out)

    @classmethod
    def _printing_id(cls, detail: Optional[dict], tag: Optional[str]) -> Optional[str]:
        """The product TCGdex lists for a Shadowless or 1st Edition printing (not the Unlimited one), when it has one."""
        if alnum(tag) not in _OLD_PRINT_TAGS or not detail:
            return None
        return next((o.tcgplayer_id for o in cls.printings_in(detail) if alnum(o.tag) == alnum(tag) and o.tcgplayer_id), None)

    def browse(self, name: str, set_name: Optional[str] = None, number: Optional[str] = None,
               limit: int = 24, offset: int = 0, set_id: Optional[str] = None, order: str = "newest",
               rarity: Optional[str] = None) -> Tuple[List[CatalogCard], int]:
        """One page of TCGdex cards, and how many match in all: cards whose name contains `name`, or with no name every card
        of the set `set_id` (an exact TCGdex set id, from a set picker). `set_name` (typed) and `rarity` (a RARITY_GROUPS
        key) are filtered by TCGdex itself; a name search's `set_id` here, from the name's cached list. Pokemon TCG Pocket
        cards are left out. The list is in release order of the cards' sets, newest first (or oldest), then by number (in
        TCGdex's own order when its set list isn't available), or by market price ("price_desc" / "price_asc", cards with
        no price last). Only the cards on the page are fetched in full, a few at once, except for a price sort, which needs
        every card's price (at most PRICE_SORT_MAX, else CatalogTooBroad). Raises CatalogUnavailable."""
        q, by_set = {}, bool(set_id and not name)
        if name:
            q["name"] = name
        if by_set:
            q["set.id"] = "eq:" + set_id
        if number:
            q["localId"] = norm_number(number)
        if set_name:
            q["set.name"] = set_name
        if rarity:
            q["rarity"] = "eq:" + "|".join(RARITY_GROUPS[rarity])
        cache = f"dexsearch_{alnum(name)}_{alnum(number)}_{alnum(set_name)}" + (f"_set{alnum(set_id)}" if by_set else "") + \
            (f"_{rarity}" if rarity else "") + ".json"
        listing = self._fetch(f"{TCGDEX}/cards?{urllib.parse.urlencode(q)}", cache)
        if not isinstance(listing, list):
            raise CatalogUnavailable("TCGdex did not answer")
        pocket = self.pocket_sets()
        rows = [b for b in listing if isinstance(b, dict) and b.get("id") and set_of(b["id"]) not in pocket
                and (not set_id or set_of(b["id"]) == set_id)]
        ranks = self.set_ranks()
        if ranks:   # sets TCGdex doesn't list go last either way
            newest = order != "oldest"
            rows.sort(key=lambda b: ((-1 if newest else 1) * ranks[set_of(b["id"])] if set_of(b["id"]) in ranks else float("inf"),
                                     _number_key(b["id"])))
        if order in ("price_desc", "price_asc"):
            if len(rows) > PRICE_SORT_MAX:
                raise CatalogTooBroad(f"sorting by price works on up to {PRICE_SORT_MAX} cards, and this search finds {len(rows)}")
            with ThreadPoolExecutor(max_workers=16) as pool:
                details = list(pool.map(lambda b: self.tcgdex_card(b["id"]), rows))
            cards = [self.card_from_detail(d) for d in details if d]
            priced = [c for c in cards if _price_key(c) is not None]
            priced.sort(key=_price_key, reverse=order == "price_desc")   # stable: equal prices keep the set order
            ordered = priced + [c for c in cards if _price_key(c) is None]
            return ordered[offset:offset + limit], len(rows)
        page = rows[offset:offset + limit]
        with ThreadPoolExecutor(max_workers=12) as pool:
            details = list(pool.map(lambda b: self.tcgdex_card(b["id"]), page))
        return [self.card_from_detail(d) for d in details if d], len(rows)

    # -------------------------------------------------------------- PkmnPrices
    def pkmn_search(self, name: str, number: Optional[str], set_names: Sequence[str]) -> Tuple[List[CatalogCard], str, bool]:
        """Search PkmnPrices by name + number; keep results whose name, number and set fit.
        Returns (cards best-matching the set, reason if none, whether a failure was transient)."""
        if not self._pk_key:
            return [], NO_PKMN_KEY, False
        if self._pk_rejected:
            return [], "PkmnPrices API key rejected", False
        q = {"name": name, "per_page": 10}
        if number:
            q["number"] = number.split("/")[0].strip()   # as printed ('TG01'): the API is case-sensitive about letters
        qs = urllib.parse.urlencode(q)
        cached = self._cache.get(f"pkmn|{qs}") if self._cache else None
        if cached is None:
            if self.pkmn_requests >= self.max_pkmn_requests:
                return [], "PkmnPrices request budget for this build reached", True
            self.pkmn_requests += 1
            self._limiter.wait()
            res = self._request(f"{PKMNPRICES}/cards?{qs}", headers={"x-api-key": self._pk_key}, no_retry_429=("credit_limit_exceeded",))
            if res.status in (401, 403):
                self._pk_rejected = True
                self._warn(auth_warning("PkmnPrices (deprecated)", res.status, "PKMNPRICES_API_KEY"))
                return [], f"PkmnPrices HTTP {res.status}", False   # a setup problem, not this card's fault
            if res.status != 200 or not isinstance(res.data, dict):
                err = res.data.get("error") if isinstance(res.data, dict) else None
                kind = err.get("limit_type") if res.status == 429 and isinstance(err, dict) else None   # "daily" or "per_minute"
                return [], f"PkmnPrices HTTP {res.status}" + (f" ({kind.replace('_', '-')} limit)" if kind else ""), True
            cached = res.data.get("data") or []
            if self._cache:
                self._cache.put(f"pkmn|{qs}", cached)
        scored = []
        for r in cached:
            sname = (r.get("set") or {}).get("name", "")
            if not r.get("tcg_player_id") or (number and norm_number(r.get("number")) != norm_number(number)):
                continue
            sc = set_score(set_names, sname)
            # A tail like "(Prime)" is only forgiven when the set matches exactly; in a loose set it marks a different card.
            if sc and (_name_close(name, r.get("name", "")) or (sc == 2 and _name_close(name, _strip_parens(r.get("name", ""))))):
                marks = tuple(str(r[k]) for k in ("stamp", "pattern", "distribution", "placement") if r.get(k))
                scored.append((sc, CatalogCard("pkmnprices", str(r.get("id")), r.get("name", ""), sname, str(r.get("number", "")),
                                               r.get("image_url"), str(r["tcg_player_id"]), marks)))
        if not scored:
            return [], "no PkmnPrices result matches name, number and set", False
        top = max(sc for sc, _ in scored)
        return [c for sc, c in scored if sc == top], "", False

    # -------------------------------------------------------------- JustTCG
    def justtcg_search(self, name: str, number: Optional[str]) -> Tuple[List[SearchHit], str, bool]:
        """JustTCG search hits for a name and number: (hits, reason if the search failed, whether that is transient).
        Answers, empty ones too, are kept in the search cache, so a card that isn't there is not searched for on every build."""
        key = f"jt|{alnum(name)}|{norm_number(number)}"
        raw = self._searched.get(key)
        if raw is None and self._cache:
            raw = self._cache.get(key)
        if raw is None:
            if self._justtcg is None:
                return [], "no JustTCG key", False
            try:
                raw = [h.to_json() for h in self._justtcg.search_cards(name, number)]
            except ProviderError as e:
                return [], str(e), e.pending or e.auth
            if self._cache:
                self._cache.put(key, raw)
        self._searched[key] = raw
        return [SearchHit.from_json(r) for r in raw], "", False

    @staticmethod
    def pick_hit(hits: Sequence[SearchHit], name: str, number: Optional[str], set_names: Sequence[str],
                 want: PrintingWant) -> Tuple[Optional[str], str]:
        """The one JustTCG product that is this card, or (None, why). Name, number and set must fit; of the sets that fit the
        closest wins; its products must carry a printing the card can be; an untagged row takes the plain product over a
        stamped one. Several products left is a miss, never a guess."""
        scored = []
        for h in hits:
            if not h.tcgplayer_id or norm_number(h.number) != norm_number(number):
                continue
            sc = set_score(set_names, h.set_name)
            core = re.split(r"\s+-\s+|\s+#", h.name, maxsplit=1)[0]
            if sc and (_name_close(name, core) or (sc == 2 and _name_close(name, _strip_parens(core)))):
                scored.append((sc, h))
        if not scored:
            return None, "no JustTCG result matches name, number and set"
        top = max(sc for sc, _ in scored)
        tier = [h for sc, h in scored if sc == top]
        fitting = [h for h in tier if printing_fits(want, (parse_printing(p) for p in h.printings))]
        if not fitting:
            return None, f"no JustTCG product has a printing matching '{want.tag or 'the base card'}'"
        ids = {h.tcgplayer_id for h in fitting}
        if len(ids) > 1:
            plain = {h.tcgplayer_id for h in fitting if not _hit_marked(h)}
            if len(plain) == 1:
                ids = plain
        if len(ids) == 1:
            return ids.pop(), ""
        return None, f"JustTCG has {len(ids)} different products for this name and number"

    def _set_names(self, ref: CardRef) -> List[str]:
        names = [ref.set_name]
        if ref.tcgdex_id:
            tset = ((self.tcgdex_card(ref.tcgdex_id) or {}).get("set") or {}).get("name")
            if tset:
                names.append(tset)
        if alnum(ref.variant) in _OLD_PRINT_TAGS:   # JustTCG keeps Base Set's shadowless and 1st Edition printings in "Base Set (Shadowless)"
            names += [f"{n} (Shadowless)" for n in names]
        return names

    def find_better_product(self, ref: CardRef, want: PrintingWant, current_id: str) -> Optional[str]:
        """A product other than current_id that carries the printing the card wants (the Unlimited product of a card whose
        id points at the 1st Edition one), by JustTCG search; None when there is no single such product."""
        hits, _, _ = self.justtcg_search(ref.name, ref.number)
        pid, _ = self.pick_hit(hits, ref.name, ref.number, self._set_names(ref), want)
        return pid if pid and pid != current_id else None

    # -------------------------------------------------------------- resolve
    def find_tcgplayer_id(self, ref: CardRef) -> IdLookup:
        """TCGplayer product id for a card: TCGdex first (by its id if the caller has one, else by search), then a JustTCG
        search, then (deprecated) PkmnPrices. Ambiguity is a miss, never a guess."""
        why = []
        if ref.tcgdex_id:
            detail = self.tcgdex_card(ref.tcgdex_id)
            pid = self._printing_id(detail, ref.variant) or self.tcgplayer_id_in(detail)
            if pid:
                return IdLookup(pid, "tcgdex")
            why.append("TCGdex has no TCGplayer id for this card")
        else:
            hits = [c for c in self.search(ref.name, ref.set_name, ref.number) if alnum(c.name) == alnum(ref.name)
                    and norm_number(c.number) == norm_number(ref.number)]
            ids = {c.tcgplayer_id for c in hits if c.tcgplayer_id}
            if len(ids) == 1:
                return IdLookup(ids.pop(), "tcgdex")
            why.append("TCGdex search found no single card with a TCGplayer id" if not ids else "TCGdex search is ambiguous")
        set_names = self._set_names(ref)
        jhits, reason, transient = self.justtcg_search(ref.name, ref.number)
        if jhits:
            pid, reason = self.pick_hit(jhits, ref.name, ref.number, set_names, parse_variant_tag(ref.variant))
            if pid:
                return IdLookup(pid, "justtcg")
        elif not reason:
            reason = "no JustTCG result for this name and number"
        why.append(f"JustTCG: {reason}")
        cards, reason, pk_transient = self.pkmn_search(ref.name, ref.number, set_names)
        ids = {c.tcgplayer_id for c in cards}
        if len(ids) > 1:
            # An untagged collection row is the plain product, not the stamped / patterned / exclusive one.
            plain = {c.tcgplayer_id for c in cards if not c.marks}
            if len(plain) == 1:
                ids = plain
        if len(ids) == 1:
            return IdLookup(ids.pop(), "pkmnprices")
        if ids:
            why.append(f"PkmnPrices has {len(ids)} different products for this name and number")
        elif reason != NO_PKMN_KEY or self._justtcg is None:
            why.append(reason)
        return IdLookup(None, "", "; ".join(why), transient or pk_transient)
