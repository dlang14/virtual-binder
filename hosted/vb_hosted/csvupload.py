"""Check an uploaded PriceCharting collection export before it replaces the user's collection.

The file is stored as uploaded (same columns, grades, wear notes and folders) because build.py parses it exactly as it
parses data/collection.csv locally; this only refuses what the build would choke on, with the row number.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import List

from .rest import HttpError

# Columns build.py reads with r["..."] (a missing one would stop the build).
REQUIRED = ("id", "product-name", "console-name", "price-in-pennies", "quantity", "cost-basis-in-pennies")
WHOLE = ("price-in-pennies", "quantity", "cost-basis-in-pennies")


@dataclass(frozen=True)
class Upload:
    text: str
    rows: int
    cards: int
    sets: int


def _whole(value: str) -> bool:
    v = (value or "").strip()
    return v == "" or (v.lstrip("-").isdigit() and len(v) <= 12)


def parse(text: str, max_bytes: int, max_rows: int) -> Upload:
    if not isinstance(text, str) or not text.strip():
        raise HttpError(400, "the file is empty")
    if len(text.encode("utf-8")) > max_bytes:
        raise HttpError(413, f"the file is larger than {max_bytes // 1_000_000} MB")
    text = text.lstrip("\ufeff")
    if "\x00" in text:
        raise HttpError(400, "that doesn't look like a CSV file")
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        fields = [f.strip() for f in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED if c not in fields]
        if missing:
            raise HttpError(400, "this isn't a PriceCharting collection export (missing column" +
                            ("s " if len(missing) > 1 else " ") + ", ".join(missing) + ")")
        rows: List[dict] = []
        for n, r in enumerate(reader, start=2):
            if len(rows) >= max_rows:
                raise HttpError(413, f"the file has more than {max_rows} rows")
            if None in r:
                raise HttpError(400, f"row {n} has more cells than the header")
            if not any((v or "").strip() for v in r.values()):
                continue
            for c in WHOLE:
                if not _whole(r.get(c, "")):
                    raise HttpError(400, f"row {n}: {c} must be a whole number, not {r.get(c)!r:.40}")
            if not (r.get("id") or "").strip() or not (r.get("product-name") or "").strip():
                raise HttpError(400, f"row {n} has no id or product-name")
            rows.append(r)
    except csv.Error as e:
        raise HttpError(400, f"the CSV couldn't be read: {e}") from None
    cards = sum(int((r.get("quantity") or "1").strip() or 1) for r in rows)
    return Upload(text=text, rows=len(rows), cards=cards, sets=len({r["console-name"] for r in rows}))
