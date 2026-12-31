"""Daily per-user limits on uploads and trade offers. ADMIN has none; usage is still counted. The JustTCG requests a user may
spend are capped by the builder instead, from the request log (usage.py): a build that would go over leaves prices pending."""
from __future__ import annotations

import calendar
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from .auth import Principal
from .rest import HttpError

LABELS = {"refresh": ("price refresh", "price refreshes"), "trade": ("trade offer", "trade offers")}


@dataclass(frozen=True)
class Usage:
    used: int
    limit: Optional[int]   # None: unlimited

    def to_json(self) -> dict:
        return {"used": self.used, "limit": self.limit,
                "remaining": None if self.limit is None else max(self.limit - self.used, 0)}


class DailyLimits:
    """Counters live in the app table, one item per user, kind and UTC day; the increment is conditional, so two
    requests at once can't both take the last one."""

    def __init__(self, table, limits: Dict[str, int], clock: Callable[[], float] = time.time):
        self.table, self.limits, self.clock = table, dict(limits), clock

    def day(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self.clock()))

    def limit_for(self, p: Principal, kind: str) -> Optional[int]:
        return None if p.is_admin else self.limits[kind]

    def usage(self, p: Principal) -> Dict[str, Usage]:
        day = self.day()
        return {k: Usage(self.table.get_counter(p.sub, k, day), self.limit_for(p, k)) for k in self.limits}

    def check(self, p: Principal, kind: str) -> None:
        u = self.usage(p)[kind]
        if u.limit is not None and u.used >= u.limit:
            raise HttpError(429, self._message(kind, u.limit))

    def consume(self, p: Principal, kind: str) -> Usage:
        limit = self.limit_for(p, kind)
        expires = calendar.timegm(time.strptime(self.day(), "%Y-%m-%d")) + 3 * 86400
        used = self.table.incr_counter(p.sub, kind, self.day(), limit, expires)
        if used is None:
            raise HttpError(429, self._message(kind, limit))
        return Usage(used, limit)

    @staticmethod
    def _message(kind: str, limit: Optional[int]) -> str:
        one, many = LABELS[kind]
        return f"You've used your {limit} {one if limit == 1 else many} for today. They reset at midnight UTC."
