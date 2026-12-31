"""Collection operations behind a small, HTTP-free interface: search the catalog, add a card, edit it, remove it.

Each method takes plain values and returns plain dicts, and failures raise ServiceError(status, message), so a local
server today (scripts/serve.py) or an API route later is a thin wrapper. Nothing here calls a price API: after every change
the on_change callback runs (the server passes its rebuilder), and that build prices the new card, asking JustTCG only for
what its cache lacks.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from typing import Callable, Dict, List, Optional

from pricing import (CardCatalog, CardRef, CatalogCard, CatalogUnavailable, Condition, IdRegistry, PrintingOption, parse_condition,
                     strip_wear_words)
from pricing.domain import alnum
from pricing.catalog import RARITY_GROUPS, SORTS, CatalogTooBroad, set_score
from pricing.justtcg import BATCH

from .originals import CLASSIC_PTCG, OriginalImages, PtcgCdn, tcgplayer_image
from .store import CsvCollection, Row

MAX_QTY, MAX_NOTE = 999, 200
MAX_BULK = BATCH   # cards in one bulk add: as many as one JustTCG request prices (add.js sends its list in the same size)
CARD_ID = re.compile(r"^[A-Za-z0-9._+-]{1,40}$")
PAGE, MAX_PAGE = 24, 48   # search results per page: the default, and the most one request may ask for
SET_ID = re.compile(r"^[A-Za-z0-9._-]{1,32}$")   # a TCGdex set id: base1, sv03.5, 30th-c, P-A
STALE = "that row is no longer in the collection file; rebuild and reload the page"


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _condition(value) -> Condition:
    try:
        return Condition(str(value).upper())
    except ValueError:
        raise ServiceError(400, "condition must be one of " + ", ".join(c.value for c in Condition)) from None


def _qty(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_QTY:
        raise ServiceError(400, f"quantity must be a whole number from 1 to {MAX_QTY}")
    return value


def _note(cond: Condition, extra: str) -> str:
    """The notes cell: the wear first, the way the pricing step reads it ('LP - corner whitening'), then the user's own text.
    Text that names another wear level would make the condition ambiguous, so it is refused."""
    extra = " ".join((extra or "").split())
    if len(extra) > MAX_NOTE:
        raise ServiceError(400, f"notes can be at most {MAX_NOTE} characters")
    note = f"{cond.value} - {extra}" if extra else cond.value
    if parse_condition(note).condition is not cond:
        raise ServiceError(400, "the note mentions another wear level; use the condition menu for that")
    return note


@dataclass(frozen=True)
class NewCard:
    """A card that passed every check and is ready to be written."""
    card: CatalogCard
    option: PrintingOption
    condition: Condition
    qty: int
    note: str

    def view(self) -> dict:
        return {"name": self.card.name, "set": self.card.set_name, "number": self.card.number, "condition": self.condition.value,
                "qty": self.qty, "printing": self.option.label, "tcgplayerId": self.option.tcgplayer_id}


class SetAliases:
    """TCGdex set names <-> the names the collection (PriceCharting) uses, from scripts/manage/set_aliases.json.
    Names compare without case, accents or punctuation, and a typed collection name may keep its leading 'Pokemon '."""

    def __init__(self, table: Dict[str, str]):
        self.table = {k: v for k, v in table.items() if not k.startswith("_")}   # keys starting with _ are comments

    def collection_name(self, tcgdex_name: str) -> Optional[str]:
        return next((v for k, v in self.table.items() if alnum(k) == alnum(tcgdex_name)), None)

    def tcgdex_name(self, typed: str) -> str:
        """The TCGdex set a collection set name stands for, else `typed` unchanged (also when several TCGdex sets share the
        name, like the promo sets: TCGdex's own 'contains' match then finds them)."""
        key = alnum(typed)
        keys = {key, key[len("pokemon"):]} if key.startswith("pokemon") else {key}
        hits = [k for k, v in self.table.items() if alnum(v) in keys]
        return hits[0] if len(hits) == 1 else typed


def load_aliases(path: str) -> SetAliases:
    with open(path, encoding="utf-8") as f:
        return SetAliases(json.load(f))


def load_printed_numbers(path: str) -> Dict[str, str]:
    with open(path, encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


class CollectionService:
    def __init__(self, catalog: CardCatalog, open_registry: Callable[[], IdRegistry], store: CsvCollection,
                 today: Callable[[], date] = date.today, aliases: Optional[SetAliases] = None,
                 on_change: Callable[[], None] = lambda: None, printed_numbers: Optional[Dict[str, str]] = None):
        # open_registry is called per add, so ids a build saved in the meantime are never overwritten
        self.catalog, self.open_registry, self.store, self.today = catalog, open_registry, store, today
        self.aliases, self.on_change = aliases or SetAliases({}), on_change
        self.printed_numbers = printed_numbers or {}

    # ---------------------------------------------------------- search
    def search(self, name: str, set_name: str = "", number: str = "", limit: int = PAGE, offset: int = 0,
               set_id: str = "", order: str = "newest", rarity: str = "") -> dict:
        """A page of cards whose name contains `name`, or with no name every card of the set `set_id`, each with its TCGdex
        market price. Newest sets first; `order` "oldest", "price_desc" or "price_asc" turns that round or sorts by price.
        `set_name` is a typed set name; `set_id` an exact TCGdex set id from a set picker; `rarity` a RARITY_GROUPS key."""
        name, set_id, rarity = (name or "").strip(), (set_id or "").strip(), (rarity or "").strip()
        if set_id and not SET_ID.match(set_id):
            raise ServiceError(400, "not a set id")
        if len(name) < 2 and not set_id:
            raise ServiceError(400, "type at least two letters of a card name, or pick a set to see all its cards")
        if order not in SORTS:
            raise ServiceError(400, "sort is " + ", ".join(SORTS))
        limit = max(1, min(int(limit), MAX_PAGE))
        if rarity and rarity not in RARITY_GROUPS:
            raise ServiceError(400, "rarity is one of " + ", ".join(RARITY_GROUPS))
        try:
            cards, total = self.catalog.browse(name if len(name) >= 2 else "", self.aliases.tcgdex_name(set_name.strip()) or None,
                                               number.strip() or None, limit, offset, set_id=set_id or None, order=order,
                                               rarity=rarity or None)
        except CatalogUnavailable as e:
            raise ServiceError(502, f"{e}; try again in a moment") from None
        except CatalogTooBroad as e:
            raise ServiceError(400, f"{e}: pick a set or a rarity, or type more of the name") from None
        with ThreadPoolExecutor(max_workers=6) as pool:   # each card without a picture may ask the CDN
            return {"total": total, "results": list(pool.map(self._with_fallback_image, cards))}

    def card(self, card_id: str) -> dict:
        """One card in the shape search returns (printings included), for adding a card whose id is already known."""
        detail = self.catalog.tcgdex_card(card_id) if CARD_ID.match(str(card_id)) else None
        if not detail:
            raise ServiceError(404, "that card was not found on TCGdex")
        return self._with_fallback_image(self.catalog.card_from_detail(detail))

    def _with_fallback_image(self, c: CatalogCard) -> dict:
        """TCGdex has no picture for some cards: a Classic Collection reprint shows its own (or its original print's), a card
        the Pokemon TCG API also lists shows its picture there, and a card with a TCGplayer product id, such as a new promo,
        shows TCGplayer's product image."""
        view = self._view(c)
        if not view["image"]:
            found = self._originals().find(c.card_id, c.name) or PtcgCdn().find(c.card_id.rsplit("-", 1)[0], c.number)
            pid = c.tcgplayer_id or next((o.tcgplayer_id for o in c.printings if o.tcgplayer_id), None)
            view["image"] = found["thumb"] if found else tcgplayer_image(pid)["thumb"] if pid else None
        return view

    original_attempts = 3

    def _originals(self) -> OriginalImages:
        return OriginalImages(self.catalog.fetch_json, self.printed_numbers, self.original_attempts)

    def set_images(self, set_id: str) -> dict:
        """{card id: {img, thumb}} for the cards of a TCGdex set that TCGdex has no image for: a Classic Collection reprint's
        own or original print's, else the card's picture on the Pokemon TCG API's CDN."""
        if not CARD_ID.match(str(set_id)):
            raise ServiceError(400, "not a set id")
        detail = None
        for attempt in range(self.original_attempts):   # TCGdex answers a request with a 5xx now and then
            detail = detail or self.catalog.tcgdex_set(set_id)
            if not detail and attempt + 1 < self.original_attempts:
                time.sleep(0.4)
        if not detail:
            raise ServiceError(502, "TCGdex did not answer for that set; try again in a moment")
        missing = [c for c in detail.get("cards") or [] if not c.get("image")]
        todo = [c for c in missing if c["id"] in self.printed_numbers]
        originals, cdn = self._originals(), PtcgCdn()
        if todo and set_id in CLASSIC_PTCG:   # one request for the classic set's list, not one per worker
            originals.classic_cards(CLASSIC_PTCG[set_id])
        with ThreadPoolExecutor(max_workers=4) as pool:
            found = dict(zip((c["id"] for c in todo), pool.map(lambda c: originals.find(c["id"], c["name"]), todo)))
            rest = [c for c in missing if not found.get(c["id"])]
            for c in rest[:3]:   # the first card that answers tells the others which Pokemon TCG API set to ask
                if cdn.find(set_id, c["localId"]):
                    break
            else:
                rest = []
            found.update(zip((c["id"] for c in rest), pool.map(lambda c: cdn.find(set_id, c["localId"]), rest)))
        return {"images": {k: v for k, v in found.items() if v}}

    @staticmethod
    def _view(c: CatalogCard) -> dict:
        thumb = c.image.rsplit("/", 1)[0] + "/low.webp" if c.image else None
        return {"id": c.card_id, "name": c.name, "set": c.set_name, "number": c.number, "rarity": c.rarity,
                "image": thumb, "tcgplayerId": c.tcgplayer_id, "printings": [{"key": o.key, "label": o.label} for o in c.printings],
                "price": {"cents": c.price[0], "currency": c.price[1], "source": c.price[2]} if c.price else None}

    # ---------------------------------------------------------- add
    def add(self, card_id: str, condition, qty=1, notes: str = "", printing: Optional[str] = None) -> dict:
        new = self._check(card_id, condition, qty, notes, printing)
        self._save([new])
        return new.view()

    def add_many(self, cards) -> dict:
        """Add up to MAX_BULK cards, each {"cardId", "condition", "qty", "notes", "printing"}, with one write and one rebuild, so
        one JustTCG request can price them all. A card that can't be added doesn't stop the others: "results" answers each card
        in the order sent, with what was added or {"error"}, and "added" is how many were."""
        if not isinstance(cards, list) or not 1 <= len(cards) <= MAX_BULK:
            raise ServiceError(400, f"send a list of 1 to {MAX_BULK} cards")

        def check(c):
            try:
                if not isinstance(c, dict):
                    raise ServiceError(400, "each card is a JSON object")
                return self._check(c.get("cardId", ""), c.get("condition"), c.get("qty", 1), str(c.get("notes") or ""), c.get("printing") or None)
            except ServiceError as e:
                return e
        with ThreadPoolExecutor(max_workers=6) as pool:   # each card may be a TCGdex request
            checked = list(pool.map(check, cards))
        good = [c for c in checked if isinstance(c, NewCard)]
        if good:
            self._save(good)
        return {"added": len(good), "results": [c.view() if isinstance(c, NewCard) else {"error": str(c)} for c in checked]}

    def _check(self, card_id, condition, qty, notes: str, printing: Optional[str]) -> NewCard:
        """Look the card up and validate the rest. Writes nothing."""
        cond, card_id = _condition(condition), str(card_id)
        qty, note = _qty(qty), _note(cond, notes)
        detail = self.catalog.tcgdex_card(card_id) if CARD_ID.match(card_id) else None
        if not detail:
            raise ServiceError(404, "that card was not found on TCGdex")
        card = self.catalog.card_from_detail(detail)
        return NewCard(card, self._printing(card, printing), cond, qty, note)

    def _save(self, new: List[NewCard]) -> None:
        """Write the cards' rows and TCGplayer ids, then ask for one rebuild."""
        rows: List[Row] = []
        ids: List[tuple] = []
        consoles: Dict[str, str] = {}
        for n in new:
            card, option = n.card, n.option
            number = card.number.lstrip("0") or "0" if card.number.isdigit() else card.number   # PriceCharting writes #25, TCGdex 025
            number = self.printed_numbers.get(card.card_id, number)   # classic reprints keep their original set's number
            if card.set_name not in consoles:
                consoles[card.set_name] = self._console(card.set_name)
            console = consoles[card.set_name]
            if option.tcgplayer_id:
                ids.append((CardRef(card.name, number, console, option.tag).key, option.tcgplayer_id, "tcgdex", card.name))
            tag = f" [{option.tag}]" if option.tag else ""   # the printing, where the pricing step reads it
            rows.append({
                "id": f"tcgdex:{card.card_id}:{option.key}", "product-name": f"{card.name}{tag} #{number}", "console-name": console,
                "price-in-pennies": "0", "include-string": "Ungraded", "condition-string": "Normal wear", "condition-id": "1",
                "notes": n.note, "cost-basis-in-pennies": "0", "quantity": str(n.qty), "date-entered": self.today().isoformat()})
        if ids:   # the pricing step finds the ids here, so the build never searches for these cards again
            registry = self.open_registry()
            for i in ids:
                registry.put(*i)
            registry.save()
        self.store.extend(rows)
        self.on_change()

    @staticmethod
    def _printing(card: CatalogCard, key: Optional[str]) -> PrintingOption:
        if not key:
            return card.printings[0]
        for o in card.printings:
            if o.key == key:
                return o
        raise ServiceError(400, "this card comes as " + ", ".join(o.label for o in card.printings))

    def _console(self, set_name: str) -> str:
        """The set's name in the collection: the alias table's, else the spelling the collection already uses, else 'Pokemon <set>'."""
        alias = self.aliases.collection_name(set_name)
        if alias:
            return f"Pokemon {alias}"
        for c in sorted({r["console-name"] for r in self.store.rows()}):
            if set_score([set_name], c) == 2:
                return c
        return f"Pokemon {set_name}"

    # ---------------------------------------------------------- edit / remove
    def update(self, key: str, condition: Optional[str] = None, qty: Optional[int] = None) -> dict:
        cond = _condition(condition) if condition is not None else None
        new_qty = _qty(qty) if qty is not None else None

        def change(r: Row) -> None:
            if cond is not None:
                if (r.get("grading-company") or "").strip():
                    raise ServiceError(400, "graded cards have no wear condition")
                r["notes"] = _note(cond, strip_wear_words(r.get("notes")))
            if new_qty is not None:
                old = max(int(r.get("quantity") or 1), 1)
                for col in ("price-in-pennies", "cost-basis-in-pennies"):  # row totals: keep the per-card amounts
                    r[col] = str(round(int(r.get(col) or 0) / old * new_qty))
                r["quantity"] = str(new_qty)

        row = self._edit(key, change)
        self.on_change()
        now = parse_condition(row["notes"]).condition
        return {"key": key, "condition": now.value if now else None, "qty": int(row["quantity"])}

    def remove(self, key: str) -> None:
        try:
            self.store.delete(key)
        except KeyError:
            raise ServiceError(404, STALE) from None
        self.on_change()

    def _edit(self, key: str, change: Callable[[Row], None]) -> Row:
        try:
            return self.store.edit(key, change)
        except KeyError:
            raise ServiceError(404, STALE) from None
