"""The small storage interfaces the handlers use, with in-memory versions for tests and the local dev stack.

The AWS versions (DynamoDB, S3, Cognito, Lambda, Secrets Manager) are in aws.py and keep exactly these signatures.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional


class Conflict(Exception):
    """A conditional write lost to another writer."""


@dataclass(frozen=True)
class Blob:
    data: bytes
    etag: str
    modified: float = 0.0


class MemoryObjects:
    def __init__(self, clock: Callable[[], float] = lambda: 0.0):
        self.items: Dict[str, Blob] = {}
        self.clock = clock
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[Blob]:
        return self.items.get(key)

    def exists(self, key: str) -> bool:
        return key in self.items

    def put(self, key: str, data: bytes, content_type: str, if_match: Optional[str] = None, if_absent: bool = False) -> str:
        with self._lock:
            cur = self.items.get(key)
            if (if_absent and cur) or (if_match and (not cur or cur.etag != if_match)):
                raise Conflict(key)
            etag = hashlib.md5(data).hexdigest()
            self.items[key] = Blob(data, etag, self.clock())
            return etag

    def keys(self, prefix: str) -> List[str]:
        return sorted(k for k in self.items if k.startswith(prefix))

    def presign(self, key: str, seconds: int) -> str:
        return f"memory://{key}?expires={seconds}"


class MemoryTable:
    """The app table's operations, with the same conditions the DynamoDB version expresses."""

    def __init__(self):
        self.profiles: Dict[str, dict] = {}
        self.counters: Dict[tuple, int] = {}
        self.builds: Dict[str, dict] = {}
        self.binders: Dict[str, str] = {}
        self.picks: Dict[str, str] = {}
        self.fills: Dict[str, dict] = {}
        self.trades: Dict[tuple, tuple] = {}   # (sub, trade id) -> (JSON text, version): one copy per person
        self._lock = threading.Lock()

    def profile_disabled(self, sub: str) -> bool:
        return bool(self.profiles.get(sub, {}).get("disabled"))

    def set_disabled(self, sub: str, disabled: bool, now: int) -> None:
        self.profiles.setdefault(sub, {}).update(disabled=disabled, changedAt=now)

    def get_counter(self, sub: str, kind: str, day: str) -> int:
        return self.counters.get((sub, kind, day), 0)

    def incr_counter(self, sub: str, kind: str, day: str, limit: Optional[int], expires_at: int) -> Optional[int]:
        with self._lock:
            n = self.counters.get((sub, kind, day), 0)
            if limit is not None and n >= limit:
                return None
            self.counters[(sub, kind, day)] = n + 1
            return n + 1

    def build_status(self, sub: str) -> dict:
        return dict(self.builds.get(sub, {}))

    def build_try_start(self, sub: str, mode: str, now: int, stale_after: int) -> bool:
        with self._lock:
            b = self.builds.setdefault(sub, {})
            if b.get("state") == "running" and b.get("startedAt", 0) >= now - stale_after:
                return False
            b.update(state="running", mode=mode, startedAt=now, again=False)
            b.pop("againMode", None)
            return True

    def build_set_trigger(self, sub: str, trigger: str) -> None:
        with self._lock:
            self.builds.setdefault(sub, {})["trigger"] = trigger

    def build_set_unlimited(self, sub: str, unlimited: bool) -> None:
        with self._lock:
            self.builds.setdefault(sub, {})["unlimited"] = unlimited

    def build_queue_again(self, sub: str, mode: str) -> None:
        with self._lock:
            b = self.builds.setdefault(sub, {})
            b["again"] = True
            b["againMode"] = "full" if mode == "full" else b.get("againMode", "change")

    def build_finish(self, sub: str, result: dict, now: int) -> Optional[str]:
        with self._lock:
            b = self.builds.setdefault(sub, {})
            b.update(ok=result.get("ok"), message=result.get("message", ""), pending=result.get("pending", 0),
                     finishedAt=now, builds=b.get("builds", 0) + 1)
            if not b.get("again"):
                b["state"] = "idle"
                return None
            b.update(again=False, mode=b.pop("againMode", "change"), startedAt=now)
            return b["mode"]

    def fill_start(self, sub: str, job: str, now: int) -> None:
        self.fills[sub] = {"job": job, "state": "running", "rounds": 1, "chunks": 0, "startedAt": now, "updatedAt": now}

    def fill_get(self, sub: str) -> dict:
        return dict(self.fills.get(sub, {}))

    def fill_update(self, sub: str, job: str, fields: dict) -> bool:
        """Only while `job` is still the user's fill job (a newer upload replaces it)."""
        with self._lock:
            f = self.fills.get(sub)
            if not f or f.get("job") != job:
                return False
            f.update(fields)
            return True

    def get_binders(self, sub: str) -> Optional[str]:
        return self.binders.get(sub)

    def put_binders(self, sub: str, text: str, now: int) -> None:
        self.binders[sub] = text

    def get_picks(self, sub: str) -> Optional[str]:
        return self.picks.get(sub)

    def put_picks(self, sub: str, text: str, now: int) -> None:
        self.picks[sub] = text

    def trade_list(self, sub: str) -> List[tuple]:
        return [(json.loads(text), v) for (s, _), (text, v) in sorted(self.trades.items()) if s == sub]

    def trade_get(self, sub: str, trade_id: str) -> Optional[tuple]:
        got = self.trades.get((sub, trade_id))
        return (json.loads(got[0]), got[1]) if got else None

    def trade_save(self, subs: tuple, trade_id: str, data: dict, version: int, expect: Optional[int]) -> None:
        """Both people's copies at once, only if each is still at `expect` (None: neither exists yet)."""
        with self._lock:
            for sub in subs:
                cur = self.trades.get((sub, trade_id))
                if (expect is None and cur) or (expect is not None and (not cur or cur[1] != expect)):
                    raise Conflict(trade_id)
            text = json.dumps(data, separators=(",", ":"))
            for sub in subs:
                self.trades[(sub, trade_id)] = (text, version)


class MemoryDirectory:
    """Cognito's admin operations over a dict of users."""

    def __init__(self, users: Optional[List[dict]] = None):
        self.users = {u["username"]: dict(u) for u in (users or [])}
        self.signed_out: List[str] = []

    def list_users(self) -> List[dict]:
        return [dict(u) for u in self.users.values()]

    def get_user(self, username: str) -> Optional[dict]:
        u = self.users.get(username)
        return dict(u) if u else None

    def disable(self, username: str) -> None:
        self.users[username]["enabled"] = False
        self.signed_out.append(username)

    def enable(self, username: str) -> None:
        self.users[username]["enabled"] = True


class MemorySecrets:
    def __init__(self, values: Optional[Dict[str, str]] = None):
        self.values = dict(values or {})

    def get(self, arn: str) -> Optional[str]:
        return self.values.get(arn)


class RecordingInvoker:
    def __init__(self, run: Optional[Callable[[dict], None]] = None):
        self.calls: List[dict] = []
        self.run = run

    def invoke(self, payload: dict) -> None:
        self.calls.append(payload)
        if self.run:
            self.run(payload)
