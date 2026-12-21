"""Check that a fetched TCGplayer price is for the collection row's own card before it replaces the export's price.

A product id can come from a card database that maps it to the wrong product (a stamped or exclusive version of the
same card number), so the product's name, number, set and variant words are compared with the export row, and the
price with the export's own PriceCharting price. Any disagreement keeps the export's price and says why.
"""
from __future__ import annotations

import re
from typing import List, Optional

from .catalog import norm_number, set_score
from .domain import alnum

PRICE_RATIO = 3.0        # fetched vs export price, either way
PRICE_MIN_DIFF = 500     # cents; small cards can triple without meaning anything

MARKS = {
    "stamp": r"stamp(?:ed)?",
    "Pokemon Center": r"pok[eé]mon\s*center",
    "exclusive": r"exclusive",
    "prerelease": r"pre-?release",
    "staff": r"staff",
    "promo": r"promo",
    "reverse holo": r"reverse",
    "1st edition": r"1st\s*edition|first\s*edition",
    "shadowless": r"shadowless",
    "jumbo": r"jumbo|oversized?",
    "league": r"league",
    "cosmos holo": r"cosmos",
    "cracked ice": r"cracked\s*ice",
    "Master Ball": r"master\s*ball",
    "Poke Ball": r"pok[eé]\s*ball",
    "error": r"error|misprint",
    "championship": r"championships?|worlds?|winner",
    "Trick or Trade": r"trick\s*or\s*trade",
}
_MARK_RES = {k: re.compile(r"(?<![a-z0-9])(?:" + v + r")(?![a-z0-9])", re.I) for k, v in MARKS.items()}


def marks_in(text: Optional[str]) -> set:
    return {k for k, rx in _MARK_RES.items() if rx.search(text or "")}


def _base_name(product: str) -> str:
    """'Testmon - 173 (Pokemon Center Exclusive)' -> 'Testmon'."""
    return re.split(r"\s+-\s+|\s*\(|\s+#", product, maxsplit=1)[0]


def _number_ok(want: str, have: str) -> bool:
    a, b = norm_number(want), norm_number(have)
    if not a or not b or a == b:
        return True
    strip = lambda n: re.sub(r"^[a-z]+0*(?=\d)", "", n)   # 'SVP173' vs '173'
    return strip(a) == strip(b) and (a.isdigit() or b.isdigit())


def problems(row: dict, product: Optional[str], product_set: Optional[str], product_number: Optional[str],
             printing: Optional[str], cents: Optional[int]) -> List[str]:
    """Why the fetched price may not be this row's card; empty when everything agrees. `row` is a build entry
    (product, name, number, console, pcUnitCents)."""
    out = []
    if product:
        base = alnum(_base_name(product))
        name = alnum(row.get("name"))
        if base and name and name not in base:
            out.append(f"name '{_base_name(product)}' is not '{row.get('name')}'")
        listed = marks_in(row.get("product"))
        extra = marks_in(product) - listed - marks_in(printing)
        if extra and not (extra == {"exclusive"} and listed):   # 'Exclusive' often rides along with a stamp the export names
            out.append(f"'{product}' is a {', '.join(sorted(extra))} version the export doesn't list")
    if product_number and not _number_ok(row.get("number") or "", product_number):
        out.append(f"number {product_number} is not #{row.get('number')}")
    if product_set and row.get("console") and set_score([row["console"]], product_set) == 0:
        out.append(f"set '{product_set}' is not '{row['console']}'")
    missing = marks_in(row.get("product")) - marks_in(product) - marks_in(printing) - marks_in(product_set) - {"promo"}
    if product and missing:
        out.append(f"the export says {', '.join(sorted(missing))}; '{product}' doesn't")
    pc = row.get("pcUnitCents") or 0
    if cents and pc > 0:
        hi, lo = max(cents, pc), min(cents, pc)
        if hi >= PRICE_RATIO * lo and hi - lo >= PRICE_MIN_DIFF:
            out.append(f"price ${cents / 100:,.2f} vs ${pc / 100:,.2f} on the export")
    return out
