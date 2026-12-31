"""JustTCG usage under the app's keys (primary and optional backup): the latest quota JustTCG reported for each, and a log of every
request the app made.

shared/justtcg/quota.json         {"quota": <JustTCG _metadata>, "at": epoch, "backup": {"quota", "at"}}: the primary key's report at the
                                   top level (the shape from before the backup key, so older files read as the primary), the backup's
                                   under "backup"; newest report per key wins
shared/justtcg/runs/<YYYY-MM>.json {"runs": [{sub, trigger, requests, cards, at, daily, monthly, backup?}]}: one per build or check
                                   that sent requests (requests and cards cover both keys); daily / monthly are the primary key's used
                                   counters after it, and backup {requests, cards, daily, monthly} is the share the backup key sent
                                   (UTC month file)

Reading either costs no JustTCG request. A key is never stored or returned.
"""
from __future__ import annotations

import json
import time
from typing import Callable, Dict, Iterable, List, Optional

from .storage import Conflict

QUOTA = "shared/justtcg/quota.json"
SLOTS = ("primary", "backup")
TRIGGERS = ("manual", "nightly", "upload", "card-change", "image-fill", "check")
TRIES = 6


def runs_key(month: str) -> str:
    return f"shared/justtcg/runs/{month}.json"


def _month(t: float) -> str:
    return time.strftime("%Y-%m", time.gmtime(t))


def _day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def _prev_month(month: str) -> str:
    y, m = map(int, month.split("-"))
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


class Usage:
    def __init__(self, objects, clock: Callable[[], float] = time.time):
        self.objects, self.clock = objects, clock

    # ---- writes ----
    def record(self, sub: str, trigger: str, requests: int, cards: int, quota: Optional[dict], at: Optional[float] = None,
               backup: Optional[dict] = None) -> None:
        """requests / cards: everything the run sent, both keys. quota: the primary key's last report. backup: {requests?, cards?, quota?}
        for the share the backup key sent, when it did."""
        at = int(at or self.clock())
        quota, backup = _ints(quota), backup or {}
        bquota, brequests = _ints(backup.get("quota")), int(backup.get("requests") or 0)
        if quota:
            self._put_quota("primary", quota, at)
        if bquota:
            self._put_quota("backup", bquota, at)
        if requests:
            run = {"sub": sub, "trigger": trigger if trigger in TRIGGERS else "manual", "requests": int(requests),
                   "cards": int(cards), "at": at, "daily": quota.get("apiDailyRequestsUsed"), "monthly": quota.get("apiRequestsUsed")}
            if brequests:
                run["backup"] = {"requests": brequests, "cards": int(backup.get("cards") or 0),
                                 "daily": bquota.get("apiDailyRequestsUsed"), "monthly": bquota.get("apiRequestsUsed")}
            self._append(_month(at), run)

    def _put_quota(self, slot: str, quota: dict, at: int) -> None:
        for _ in range(TRIES):
            cur = self.objects.get(QUOTA)
            data = json.loads(cur.data) if cur else {}
            if ((_slots(data).get(slot) or {}).get("at") or 0) > at:
                return
            if slot == "primary":
                data.update(quota=quota, at=at)
            else:
                data["backup"] = {"quota": quota, "at": at}
            try:
                self.objects.put(QUOTA, json.dumps(data).encode(), "application/json",
                                 if_match=cur.etag if cur else None, if_absent=cur is None)
                return
            except Conflict:
                continue

    def _append(self, month: str, run: dict) -> None:
        key = runs_key(month)
        for _ in range(TRIES):   # builds for different users can finish together
            cur = self.objects.get(key)
            data = json.loads(cur.data) if cur else {"runs": []}
            data["runs"].append(run)
            try:
                self.objects.put(key, json.dumps(data, separators=(",", ":")).encode(), "application/json",
                                 if_match=cur.etag if cur else None, if_absent=cur is None)
                return
            except Conflict:
                continue
        raise Conflict(key)

    # ---- reads ----
    def quota(self, slot: str = "primary") -> Optional[dict]:
        """{"quota": <JustTCG _metadata>, "at": epoch} for one key, or None before it has reported."""
        return self.quotas()[slot]

    def quotas(self) -> Dict[str, Optional[dict]]:
        cur = self.objects.get(QUOTA)
        return _slots(json.loads(cur.data) if cur else {})

    def runs(self, month: str) -> List[dict]:
        cur = self.objects.get(runs_key(month))
        return json.loads(cur.data).get("runs", []) if cur else []

    def spent_today(self) -> Dict[str, int]:
        """{sub: JustTCG requests today (UTC) that count toward that user's daily limit}. The nightly refresh isn't the user's doing,
        so its requests don't count."""
        now, out = self.clock(), {}
        for r in self.runs(_month(now)):
            if r["trigger"] != "nightly" and _day(r["at"]) == _day(now):
                out[r["sub"]] = out.get(r["sub"], 0) + r["requests"]
        return out

    def report(self, users: Iterable[dict], backup_configured: Optional[bool] = None) -> dict:
        """Everything the admin panel shows. users: [{sub, email?, username?}] from the user pool. backup_configured: whether a backup
        key is set up (None: whether it has ever reported)."""
        now = self.clock()
        day, month = _day(now), _month(now)
        snaps = self.quotas()
        snap, bsnap = snaps["primary"], snaps["backup"]
        runs = sorted(self.runs(_prev_month(month)) + self.runs(month), key=lambda r: r["at"])
        names = {u["sub"]: u.get("email") or u.get("username") or u["sub"] for u in users}
        per: Dict[str, dict] = {}
        for sub in names:
            per[sub] = _blank(sub, names[sub])
        for r in runs:
            if _month(r["at"]) != month:
                continue
            u = per.setdefault(r["sub"], _blank(r["sub"], names.get(r["sub"], "(not in the user pool)")))
            u["month"] += r["requests"]
            u["cards"] += r["cards"]
            u["byTrigger"][r["trigger"]] = u["byTrigger"].get(r["trigger"], 0) + r["requests"]
            if _day(r["at"]) == day:
                u["today"] += r["requests"]
            u["last"] = {k: r[k] for k in ("at", "trigger", "requests", "cards")}
        nightly = [r for r in runs if r["trigger"] == "nightly" and _month(r["at"]) == month]
        app = {"today": sum(u["today"] for u in per.values()), "month": sum(u["month"] for u in per.values())}
        return {"quota": _quota_view(snap, day), "users": sorted(per.values(), key=lambda u: (-u["month"], u["name"].lower())),
                "nightly": {"today": sum(r["requests"] for r in nightly if _day(r["at"]) == day),
                            "month": sum(r["requests"] for r in nightly),
                            "last": {k: nightly[-1][k] for k in ("at", "requests", "cards")} if nightly else None},
                "app": app, "reconcile": reconcile(slot_runs(runs, "primary"), snap, day),
                "backup": {"configured": bsnap is not None if backup_configured is None else bool(backup_configured),
                           "quota": _quota_view(bsnap, day), "reconcile": reconcile(slot_runs(runs, "backup"), bsnap, day)}, "day": day, "month": month, "now": int(now)}


def _ints(quota: Optional[dict]) -> dict:
    return {k: v for k, v in (quota or {}).items() if isinstance(v, (int, str))}


def _slots(data: dict) -> Dict[str, Optional[dict]]:
    """quota.json -> {slot: {"quota", "at"} | None}. A file from before the backup key has only the top-level report: the primary's."""
    primary = {"quota": data["quota"], "at": data.get("at") or 0} if isinstance(data.get("quota"), dict) else None
    backup = data.get("backup")
    return {"primary": primary, "backup": backup if isinstance(backup, dict) and isinstance(backup.get("quota"), dict) else None}


def slot_runs(runs: List[dict], slot: str) -> List[dict]:
    """The runs as one key saw them: its own requests and used counters (a run's top level is the primary's, minus what the backup sent)."""
    out = []
    for r in runs:
        b = r.get("backup") or {}
        if slot == "backup":
            if b:
                out.append({"at": r["at"], "requests": b.get("requests") or 0, "daily": b.get("daily"), "monthly": b.get("monthly")})
        elif b:
            out.append({**r, "requests": max(0, r["requests"] - (b.get("requests") or 0))})
        else:
            out.append(r)
    return out


def _blank(sub: str, name: str) -> dict:
    return {"sub": sub, "name": name, "today": 0, "month": 0, "cards": 0, "byTrigger": {}, "last": None}


def _quota_view(snap: Optional[dict], day: str) -> Optional[dict]:
    if not snap:
        return None
    q, fresh = snap["quota"], _day(snap["at"]) == day
    return {"plan": q.get("apiPlan"), "at": snap["at"], "perMinute": q.get("apiRateLimit"),
            "daily": {"limit": q.get("apiDailyLimit"), "used": q.get("apiDailyRequestsUsed") if fresh else 0,
                      "remaining": q.get("apiDailyRequestsRemaining") if fresh else q.get("apiDailyLimit"), "resetSince": not fresh},
            "monthly": {"limit": q.get("apiRequestLimit"), "used": q.get("apiRequestsUsed"), "remaining": q.get("apiRequestsRemaining")}}


def reconcile(runs: List[dict], snap: Optional[dict], day: str) -> dict:
    """Requests JustTCG counted that the app didn't log, this billing period and today (usage outside the app).
    From JustTCG's monthly counter after each logged run: growth beyond that run's own requests is from elsewhere."""
    obs = [(r["at"], r.get("monthly"), r["requests"]) for r in runs if isinstance(r.get("monthly"), int)]
    if snap and isinstance(snap["quota"].get("apiRequestsUsed"), int) and (not obs or snap["at"] > obs[-1][0]):
        obs.append((snap["at"], snap["quota"]["apiRequestsUsed"], 0))
    start = 0
    for i in range(1, len(obs)):
        if obs[i][1] < obs[i - 1][1]:   # JustTCG's monthly counter reset: a new billing period
            start = i
    period = obs[start:]
    outside = sum(max(0, b[1] - a[1] - b[2]) for a, b in zip(period, period[1:]))
    out = {"outsideMonth": outside, "since": period[0][0] if period else None, "jtMonth": period[-1][1] if period else None,
           "appMonth": sum(o[2] for o in period[1:]) + (period[0][2] if period else 0)}
    if snap and _day(snap["at"]) == day and isinstance(snap["quota"].get("apiDailyRequestsUsed"), int):
        app_today = sum(r["requests"] for r in runs if _day(r["at"]) == day and r["at"] <= snap["at"])
        out.update(jtToday=snap["quota"]["apiDailyRequestsUsed"], appToday=app_today,
                   outsideToday=snap["quota"]["apiDailyRequestsUsed"] - app_today)
    return out
