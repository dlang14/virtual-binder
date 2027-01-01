"""Adapter between the build's collection rows and the pricing service, plus the coverage report.

Each row (a dict built by scripts/build.py) gets an entry["price"] block saying where its price came from:

    state "priced"    JustTCG / TCGplayer market price at the card's own condition and printing, from this build
    state "kept"      this build got no fresh JustTCG price (empty, error, or a failed match), or only one older than the
                      price a previous snapshot has; that last listed JustTCG / TCGplayer price is used and labelled as such
    state "fallback"  no TCGplayer price for that exact condition + printing, and no previous JustTCG price;
                      PriceCharting's price from the CSV is used and labelled as such (it is not condition-adjusted)
    state "skipped"   non-English card: TCGplayer is English-only; PriceCharting's price is shown, labelled
    state "none"      no price at all (and no previous JustTCG or PriceCharting price to fall back on)

Either of those two also carries pending=True when JustTCG couldn't answer right now (daily or monthly limit, outage), so
the page can say "price pending" instead of "no price"; a later build that gets an answer clears it.

unitCents / valueCents hold whichever value applies; pcUnitCents / pcValueCents always keep the CSV's PriceCharting
numbers (the row total divided by quantity) so before/after can be compared and a fallback is never mistaken for a
TCGplayer price.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .domain import CardRef, Condition, PriceResult, parse_condition, parse_variant_tag
from .service import PRICE_TTL, PriceItem, PricingService
from .verify import problems

NON_ENGLISH = re.compile(r"Japanese|Chinese|Korean|German|French|Italian|Spanish|Portuguese|Thai|Indonesian|Dutch|Russian", re.I)
FALLBACK_SOURCE = "PriceCharting"
KEPT_SOURCE = "last listed JustTCG (TCGplayer market)"
LISTED_STATES = frozenset({"priced", "kept"})


def card_label(e: dict) -> str:
    variant = f" [{e['variant']}]" if e.get("variant") else ""
    return f"{e['name']}{variant} #{e['number']} ({re.sub(r'^Pokemon ', '', e['console'])})"


def per_card_cents(row_total_cents: int, qty: int) -> int:
    """The CSV's price is the row total, so one card is total / quantity."""
    return round(row_total_cents / qty) if qty else row_total_cents


@dataclass
class Coverage:
    rows: int = 0
    priced: int = 0
    fallback: int = 0
    skipped: int = 0
    none: int = 0
    kept: int = 0                                          # English rows using the last listed JustTCG price
    pending: int = 0                                       # English rows with no fresh price only because JustTCG couldn't answer now
    english_rows: int = 0
    missing: List[dict] = field(default_factory=list)      # English rows without a TCGplayer price: {label, cond, reason, state}
    unverified: List[dict] = field(default_factory=list)   # TCGplayer price not used: product didn't match the row {label, pid, problems}
    skipped_rows: List[dict] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)         # notes that were assumed or stale
    pc_value_cents: int = 0                                # what the CSV said the whole collection was worth
    value_cents: int = 0                                   # value after pricing (all sources)
    priced_value_cents: int = 0
    fallback_value_cents: int = 0
    kept_value_cents: int = 0
    calls: Dict[str, object] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"rows": self.rows, "englishRows": self.english_rows, "priced": self.priced, "fallback": self.fallback,
                "kept": self.kept, "skipped": self.skipped, "none": self.none, "pcValueCents": self.pc_value_cents,
                "valueCents": self.value_cents, "pricedValueCents": self.priced_value_cents,
                "fallbackValueCents": self.fallback_value_cents, "keptValueCents": self.kept_value_cents,
                "pending": self.pending, "unverified": len(self.unverified), "source": "JustTCG (TCGplayer market), per condition"}

    def format(self) -> str:
        money = lambda c: f"${c / 100:,.2f}"
        lines = [f"Pricing coverage: {self.priced}/{self.english_rows} English rows priced at their own condition and printing "
                 f"(JustTCG / TCGplayer market)",
                 f"  priced {self.priced} · kept last listed {self.kept} · missing {len(self.missing)} · skipped non-English "
                 f"{self.skipped} · total rows {self.rows}",
                 f"  value: {money(self.value_cents)} now ({money(self.priced_value_cents)} TCGplayer + "
                 f"{money(self.kept_value_cents)} last listed + {money(self.fallback_value_cents)} "
                 f"PriceCharting fallback) vs {money(self.pc_value_cents)} all PriceCharting before"]
        if self.unverified:
            lines.append(f"  Unverified ({len(self.unverified)}): the TCGplayer product didn't match the export row, so the export's price is kept:")
            lines += [f"    - {u['label']} (TCGplayer {u['pid']}): {'; '.join(u['problems'])}" for u in self.unverified]
        if self.missing:
            lines.append("  Missing a TCGplayer price (shown with a labelled PriceCharting price where the CSV has one):")
            lines += [f"    - {m['label']} [{m['cond']}]: {m['reason']}" for m in self.missing]
        if self.pending:
            lines.append(f"  {self.pending} row(s) wait on a price (JustTCG limit or outage); the next build or add retries them")
        if self.skipped_rows:
            lines.append("  Skipped (non-English; TCGplayer prices English cards only):")
            lines += [f"    - {m['label']}" for m in self.skipped_rows]
        if self.flags:
            lines.append("  Heads up:")
            lines += [f"    - {f}" for f in self.flags]
        c = self.calls
        if c:
            lines.append("  API calls this build: " + ", ".join(f"{k} {v}" for k, v in c.items()))
        return "\n".join(lines)


def price_entries(entries: List[dict], service: PricingService, tcgdex_id_for: Callable[[dict], Optional[str]],
                  previous: Optional[dict] = None, known: Optional[set] = None) -> Coverage:
    """previous: optional map of collection row key or card key -> {u, pr?, t?, src, ck?, at?} of a last listed JustTCG price.
    known: the card keys of the last build. A card that isn't one (just added, or its condition changed) may have a cached price
    nobody has refreshed for days, so one older than PRICE_TTL is asked for again. None: take cached prices as they are."""
    cov = Coverage(rows=len(entries))
    todo: List[tuple] = []   # (entry, PriceItem)
    for e in entries:
        e["pcValueCents"] = e["valueCents"]
        e["pcUnitCents"] = per_card_cents(e["valueCents"], e["qty"])
        cov.pc_value_cents += e["valueCents"]
        if NON_ENGLISH.search(e["console"]):
            e["price"] = {"state": "skipped", "reason": "non-English card (TCGplayer prices English cards only)"}
            continue
        cov.english_rows += 1
        cp = parse_condition(e.get("notes"))
        e["price"] = {"cond": cp.condition.value if cp.condition else None}
        if cp.how == "unrecognized":
            cov.flags.append(f"{card_label(e)}: {cp.detail}")
        if cp.condition is None:
            e["price"]["reason"] = cp.detail
            continue
        ref = CardRef(e["name"], e["number"] or "", e["console"], e.get("variant"), tcgdex_id_for(e), str(e["pcId"]))
        todo.append((e, PriceItem(ref, cp.condition, parse_variant_tag(e.get("variant")),
                                  PRICE_TTL if known is not None and _card_key(e) not in known else None)))
    results = service.price_many([i for _, i in todo])
    for (e, _), r in zip(todo, results):
        _apply(e, r, cov)
    for e in entries:
        _finish(e, cov, previous)
    cov.value_cents = sum(e["valueCents"] for e in entries)
    cov.calls = _calls(service)
    return cov


def _apply(e: dict, r: PriceResult, cov: Coverage) -> None:
    p = e["price"]
    p["pid"] = r.tcgplayer_id
    p["printing"] = r.printing.value if r.printing else None
    bad = problems(e, r.product, r.product_set, r.product_number, p["printing"], r.cents) if r.priced else []
    if bad:
        p.update(unverified=bad, tcgCents=r.cents, product=r.product,
                 reason=f"TCGplayer product {r.tcgplayer_id} doesn't match this card ({'; '.join(bad)})")
        cov.unverified.append({"label": card_label(e), "pid": r.tcgplayer_id, "problems": bad})
    elif r.priced:
        p.update(state="priced", src=r.source, asOf=r.as_of, stale=r.stale, reason=r.reason, at=int(r.at) if r.at else None)
        e["unitCents"] = r.cents
        e["valueCents"] = r.cents * e["qty"]
    else:
        p["reason"] = r.reason
        p["pending"] = r.pending


def _card_key(e: dict) -> str:
    """As card_key in scripts/build.py, which the snapshots use."""
    return f"{e.get('pcId')}|{e.get('grade') or 'Raw'}|{(e.get('price') or {}).get('cond') or ''}"


def _previous_listed(e: dict, previous: Optional[dict]) -> Optional[dict]:
    """The last listed JustTCG unit price for this row, if we have one (collection key or card key). A row keeps its key when its
    condition is changed, so a price listed for another condition is never taken."""
    if not previous:
        return None
    ck = _card_key(e)
    for k in (e.get("key"), ck):
        it = previous.get(k) if k else None
        if it and it.get("ck") in (None, ck) and it.get("src") in LISTED_STATES and isinstance(it.get("u"), int):
            return it
    return None


def _is_newer(prev: dict, p: dict) -> bool:
    """Whether the last listed price is for the same product and was asked for after this one: the price cache has lost the
    newer one (its save failed, or another build overwrote it), and an edit must not bring the older one back."""
    return (prev.get("at") or 0) > (p.get("at") or 0) > 0 and prev.get("t") == p.get("pid") and prev.get("pr") == p.get("printing")


def _keep_listed(e: dict, prev: dict, cov: Coverage) -> None:
    p = e["price"]
    p["state"] = "kept"
    p["src"] = KEPT_SOURCE
    if prev.get("pr") and not p.get("printing"):
        p["printing"] = prev["pr"]
    if prev.get("t") and not p.get("pid"):
        p["pid"] = prev["t"]
    p["at"] = prev.get("at")
    e["unitCents"] = prev["u"]
    e["valueCents"] = prev["u"] * e["qty"]
    cov.kept += 1
    cov.kept_value_cents += e["valueCents"]


def _finish(e: dict, cov: Coverage, previous: Optional[dict] = None) -> None:
    p = e["price"]
    if p.get("state") == "priced" and _is_newer(_previous_listed(e, previous) or {}, p):
        p.update(state=None, asOf=None, stale=False, reason="")   # kept, below
    if p.get("state") == "priced":
        cov.priced += 1
        cov.priced_value_cents += e["valueCents"]
        if p.get("stale"):
            cov.flags.append(f"{card_label(e)}: price is not current ({p['reason']})")
        return
    non_english = p.get("state") == "skipped"
    if not non_english:
        prev = _previous_listed(e, previous)
        if prev is not None:
            _keep_listed(e, prev, cov)
            cov.pending += bool(p.get("pending"))
            return
    if e["pcUnitCents"] > 0:   # labelled last-resort fallback; the value is PriceCharting's and is never relabelled as TCGplayer
        p["state"] = "skipped" if non_english else "fallback"
        p["src"] = FALLBACK_SOURCE
        e["unitCents"], e["valueCents"] = e["pcUnitCents"], e["pcValueCents"]
        cov.fallback_value_cents += e["valueCents"]
    else:
        p["state"] = "skipped" if non_english else "none"
        e["unitCents"] = e["valueCents"] = 0
    if non_english:
        cov.skipped += 1
        cov.skipped_rows.append({"label": card_label(e)})
        return
    cov.pending += bool(p.get("pending"))
    cov.fallback += p["state"] == "fallback"
    cov.none += p["state"] == "none"
    if not p.get("unverified"):
        cov.missing.append({"label": card_label(e), "cond": p.get("cond") or "?", "reason": p.get("reason", ""), "state": p["state"]})


def _calls(service: PricingService) -> Dict[str, object]:
    out: Dict[str, object] = {}
    if service.provider is not None:
        out["JustTCG requests"] = service.provider.requests_made
        if service.provider.searches_made:
            out["JustTCG searches (included above)"] = service.provider.searches_made
        q = service.provider.quota
        if q.get("apiDailyRequestsRemaining") is not None:
            out["JustTCG remaining today/month"] = f"{q.get('apiDailyRequestsRemaining')}/{q.get('apiRequestsRemaining')}"
    out["price cache hits"] = service.cache_hits
    out["TCGplayer id lookups"] = service.id_lookups
    if service.catalog.pkmn_requests:
        out["PkmnPrices searches"] = service.catalog.pkmn_requests
    return out
