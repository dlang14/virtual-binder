"""One page build per user at a time; changes during a build fold into one more (like scripts/manage/rebuild.py).

"change" builds price only never-priced cards (cheap, after an add / edit / remove); "full" re-prices the collection
(after an upload or "Refresh prices"). A queued full build wins over a queued change build. The builder also runs
"images" builds for an upload's image fill (see builder.py); their progress is reported here.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from .rest import HttpError

MODES = ("full", "change")
STALE_AFTER = 20 * 60   # a "running" build older than this crashed (the builder times out at 15 minutes)


class Builds:
    def __init__(self, table, invoker, clock: Callable[[], float] = time.time):
        self.table, self.invoker, self.clock = table, invoker, clock

    def request(self, sub: str, mode: str, trigger: str = "", unlimited: Optional[bool] = None) -> dict:
        """trigger (manual / nightly / upload) labels a full build's JustTCG requests in the usage log. unlimited: whether this user
        (an ADMIN) has no daily JustTCG limit; it's kept with the build, for the builder, which can't see groups. None: as last known."""
        if mode not in MODES:
            raise ValueError(mode)
        now = int(self.clock())
        if unlimited is not None:
            self.table.build_set_unlimited(sub, unlimited)
        if trigger and mode == "full":
            self.table.build_set_trigger(sub, trigger)
        if self.table.build_try_start(sub, mode, now, STALE_AFTER):
            try:
                self.invoker.invoke({"sub": sub, "mode": mode})
            except Exception:
                self.table.build_finish(sub, {"ok": False, "message": "the page build could not start", "pending": 0}, now)
                raise HttpError(503, "the page build could not start; try again in a minute") from None
        else:
            self.table.build_queue_again(sub, mode)
        return self.status(sub)

    def status(self, sub: str) -> dict:
        s = self.table.build_status(sub)
        return {"state": s.get("state", "idle"), "mode": s.get("mode"), "queued": bool(s.get("again")), "ok": s.get("ok"), "message": s.get("message", ""),
                "pending": int(s.get("pending", 0) or 0), "builds": int(s.get("builds", 0) or 0),
                "finishedAt": s.get("finishedAt"), "images": self.fill(sub)}

    def fill(self, sub: str):
        f = self.table.fill_get(sub)
        if not f:
            return None
        state = f.get("state", "done")
        if state == "running" and int(f.get("updatedAt", 0)) < self.clock() - STALE_AFTER:
            state = "paused"   # the builder stopped without finishing; the next build carries on
        return {"state": state, "need": f.get("need"), "checked": f.get("checked"), "found": f.get("found"),
                "reason": f.get("reason", ""), "updatedAt": f.get("updatedAt")}
