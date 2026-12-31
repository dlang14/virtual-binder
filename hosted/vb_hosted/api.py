"""The website's API Lambda. Same routes as scripts/serve.py (so add.js works unchanged), plus account, upload and admin routes.

    GET    /api/health                               no sign-in
    GET    /api/me                                   groups, daily limits (uploads, JustTCG requests), build state
    GET    /api/build/status
    GET    /api/collection/view                      {"url"}: a short presigned link to this user's binder-data.js
    POST   /api/collection/upload  {"filename", "csv"}   replace the collection with a PriceCharting export (USER: counts as a refresh)
    POST   /api/refresh                              re-price the collection (ADMIN only; everyone gets the nightly refresh)
    GET    /api/catalog/search?q=&set=&setId=&number=&sort=newest|oldest|price_desc|price_asc&rarity=&offset=&limit=
    GET    /api/catalog/card?id=                     one card by TCGdex id, shaped like a search result
    GET    /api/catalog/set-images?set=              images for a set's cards that TCGdex has none for
    POST   /api/collection/entries {"cardId", "condition", "qty", "notes", "printing"}
    POST   /api/collection/entries/bulk {"cards": [up to 20 of those]}   one build prices them together, in one JustTCG request
    PATCH  /api/collection/entries/<row key>  {"condition"?, "qty"?}
    DELETE /api/collection/entries/<row key>
    GET    /api/binders  /  PUT /api/binders {"store"}   My Binders, saved per user
    GET    /api/friends/binders                      Read-only list of your own and other users' shared binders
    GET    /api/friends/binders/<owner>/<id>         Read-only live view of one shared binder (yours or another user's)
    GET    /api/picks    /  PUT /api/picks {"picks"}     Pokédex picks ({dex number: entry key}), saved per user
    GET    /api/trades                               your trades (open ones, then the last 50 finished), and how many need you
    GET    /api/trades/count                         {"needsYou", "updatedAt"}: the red count on the Trades tab
    GET    /api/trades/people                        everyone you can trade with
    GET    /api/trades/binders/<owner>/<id>          a friend's shared binder for the trade builder, always with prices
    POST   /api/trades {"to", "give": [{key, count}], "get": [...], "note"?, "counterOf"?}   offer a trade, or send one back changed
    GET    /api/trades/<id>
    POST   /api/trades/<id>/accept|decline|cancel|handed-over   (the second "handed-over" moves the cards; see trades.py)
    GET    /api/admin/users                          ADMIN only; each user's usage today vs. limits (UTC day)
    GET    /api/admin/justtcg                        ADMIN only; JustTCG quota (last reported) for the primary and backup keys, requests per user
    POST   /api/admin/justtcg/check                  ADMIN only; one light JustTCG call per key for a fresh quota (once a minute per key)
    POST   /api/admin/users/<username>/disable|enable  ADMIN only

API Gateway's JWT authorizer guards every route but /api/health; the handler still checks the token use, the client and
the group, and refuses users an admin turned off (their access token stays valid until it expires, so this check matters).
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import traceback
import urllib.parse
from types import SimpleNamespace
from typing import Any, Callable, Dict, Optional

from . import SCRIPTS, auth, csvupload, friends, keys, lookups
from .trades import Trades
from .builds import Builds
from .limits import DailyLimits, Usage as DayUsage
from .rest import HttpError, Request, error, respond
from .settings import Settings
from .storage import Conflict
from .usage import Usage

sys.path.insert(0, SCRIPTS)
from manage import ServiceError  # noqa: E402
import serve  # noqa: E402  (scripts/serve.py: make_service is the local server's own wiring)
from pricing.net import request_json  # noqa: E402

ENTRIES = "/api/collection/entries/"
ADMIN_USER = re.compile(r"^/api/admin/users/([A-Za-z0-9@._+-]{1,128})/(disable|enable)$")
FRIEND_BINDER = re.compile(r"^/api/friends/binders/([^/]+)/([^/]+)$")
TRADE = re.compile(r"^/api/trades/([a-f0-9]{16})(?:/(accept|decline|cancel|handed-over))?$")
TRADE_BINDER = re.compile(r"^/api/trades/binders/([^/]+)/([^/]+)$")
JSON_LIMIT = 64_000
BINDERS_LIMIT = 350_000
PICKS_LIMIT = 120_000
MAX_PICKS = 1100       # one per National Dex species
DEX_NUMBER = re.compile(r"^[1-9][0-9]{0,3}$")
JUSTTCG_GAMES = "https://api.justtcg.com/v1/games"
CHECK_EVERY = 60


class App:
    def __init__(self, settings: Settings, table, objects, directory, invoker, clock: Callable[[], float] = time.time,
                 catalog_cache: Optional[str] = None, secrets=None, request: Callable = request_json):
        self.s, self.table, self.objects, self.directory, self.clock = settings, table, objects, directory, clock
        self.secrets, self.request = secrets, request
        self.usage = Usage(objects, clock)
        self.builds = Builds(table, invoker, clock)
        self.limits = DailyLimits(table, {"refresh": settings.refresh_daily_limit, "trade": settings.trade_daily_limit}, clock)
        self.trades = Trades(table, objects, directory, self.builds, self.limits, clock)
        self.catalog_cache = catalog_cache or os.path.join(tempfile.gettempdir(), "vb-catalog")

    # ---- entry point ----
    def handle(self, event: Dict[str, Any]) -> Dict[str, Any]:
        try:
            req = Request.from_event(event)
            if (req.method, req.path) == ("GET", "/api/health"):
                return respond(200, {"ok": True})
            p = auth.principal(event, self.s.client_id)
            if self.table.profile_disabled(p.sub):
                raise HttpError(403, "your access has been turned off")
            return respond(200, self.route(p, req))
        except (HttpError, ServiceError) as e:
            return error(e.status, str(e))
        except Exception:
            traceback.print_exc()
            return error(500, "unexpected error")

    def route(self, p: auth.Principal, req: Request) -> Any:
        m, path = req.method, req.path
        if (m, path) == ("GET", "/api/me"):
            return self.me(p)
        if (m, path) == ("GET", "/api/build/status"):
            return self.builds.status(p.sub)
        if (m, path) == ("GET", "/api/collection/view"):
            return self.view(p)
        if (m, path) == ("POST", "/api/collection/upload"):
            return self.upload(p, req.json(self.s.upload_max_bytes * 2 + 10_000))
        if (m, path) == ("POST", "/api/refresh"):
            auth.require_admin(p)   # everyone else gets the nightly refresh
            req.json(JSON_LIMIT)
            self.limits.consume(p, "refresh")
            return {"build": self._build(p, "full", "manual"), "limits": self._limits(p)}
        if (m, path) == ("GET", "/api/catalog/search"):
            q = req.query
            try:
                offset = max(int(q.get("offset", 0) or 0), 0)
                limit = int(q.get("limit") or 24)
            except ValueError:
                raise HttpError(400, "offset and limit must be numbers") from None
            return self._service(os.path.join(tempfile.gettempdir(), "vb-none.csv"), os.devnull).search(
                q.get("q", ""), q.get("set", ""), q.get("number", ""), offset=offset, limit=limit,
                set_id=q.get("setId", ""), order=q.get("sort", "newest") or "newest", rarity=q.get("rarity", ""))
        if (m, path) == ("GET", "/api/catalog/card"):
            return self._service(os.path.join(tempfile.gettempdir(), "vb-none.csv"), os.devnull).card(req.query.get("id", ""))
        if (m, path) == ("GET", "/api/catalog/set-images"):
            return self._service(os.path.join(tempfile.gettempdir(), "vb-none.csv"), os.devnull).set_images(req.query.get("set", ""))
        if (m, path) == ("POST", ENTRIES.rstrip("/")):
            b = req.json(JSON_LIMIT)
            return self.change(p, lambda svc: svc.add(b.get("cardId", ""), b.get("condition"), b.get("qty", 1),
                                                      str(b.get("notes") or ""), b.get("printing") or None))
        if (m, path) == ("POST", ENTRIES + "bulk"):
            cards = req.json(JSON_LIMIT).get("cards")
            return self.change(p, lambda svc: svc.add_many(cards))
        if path.startswith(ENTRIES) and m in ("PATCH", "DELETE"):
            key = urllib.parse.unquote(path[len(ENTRIES):])
            if m == "PATCH":
                b = req.json(JSON_LIMIT)
                return self.change(p, lambda svc: svc.update(key, b.get("condition"), b.get("qty")))
            return self.change(p, lambda svc: (svc.remove(key), {"removed": key})[1])
        if (m, path) == ("GET", "/api/binders"):
            text = self.table.get_binders(p.sub)
            return {"store": json.loads(text) if text else None}
        if (m, path) == ("PUT", "/api/binders"):
            return self.save_binders(p, req.json(BINDERS_LIMIT))
        if path == "/api/friends/binders" or path.startswith("/api/friends/"):
            if m != "GET":
                raise HttpError(405, "friends' binders are read-only")
            if path == "/api/friends/binders":
                return friends.list_shared_binders(p, self.table, self.objects, self.directory)
            fhit = FRIEND_BINDER.match(path)
            if fhit:
                oid = urllib.parse.unquote(fhit.group(1))
                bid = urllib.parse.unquote(fhit.group(2))
                return friends.get_shared_binder(p, oid, bid, self.table, self.objects, self.directory)
            raise HttpError(404, "no such route")
        if path == "/api/trades" or path.startswith("/api/trades/"):
            return self.trade_route(p, req)
        if (m, path) == ("GET", "/api/picks"):
            text = self.table.get_picks(p.sub)
            return {"picks": json.loads(text) if text else None}
        if (m, path) == ("PUT", "/api/picks"):
            return self.save_picks(p, req.json(PICKS_LIMIT))
        if (m, path) == ("GET", "/api/admin/users"):
            auth.require_admin(p)
            return self.list_users(p)
        if (m, path) == ("GET", "/api/admin/justtcg"):
            auth.require_admin(p)
            return self._justtcg_report()
        if (m, path) == ("POST", "/api/admin/justtcg/check"):
            auth.require_admin(p)
            req.json(JSON_LIMIT)
            return self.check_justtcg(p)
        hit = ADMIN_USER.match(path)
        if hit and m == "POST":
            auth.require_admin(p)
            return self.set_access(p, hit.group(1), hit.group(2) == "enable")
        raise HttpError(404, "no such route")

    def trade_route(self, p: auth.Principal, req: Request) -> Any:
        m, path = req.method, req.path
        if (m, path) == ("GET", "/api/trades"):
            return self.trades.list(p)
        if (m, path) == ("GET", "/api/trades/count"):
            return self.trades.count(p)
        if (m, path) == ("GET", "/api/trades/people"):
            return self.trades.people(p)
        if (m, path) == ("POST", "/api/trades"):
            return self.trades.offer(p, req.json(JSON_LIMIT))
        hit = TRADE_BINDER.match(path)
        if hit and m == "GET":
            return self.trades.binder(p, urllib.parse.unquote(hit.group(1)), urllib.parse.unquote(hit.group(2)))
        hit = TRADE.match(path)
        if hit and m == "GET" and not hit.group(2):
            return self.trades.get(p, hit.group(1))
        if hit and m == "POST" and hit.group(2):
            req.json(JSON_LIMIT)   # JSON only, like every other write
            return self.trades.act(p, hit.group(1), hit.group(2))
        raise HttpError(404, "no such route")

    # ---- account ----
    def _limits(self, p: auth.Principal, spent: Optional[Dict[str, int]] = None) -> dict:
        """Today's counts against the limits. "requests" is JustTCG requests; it's left out when the log can't be read.
        spent: every user's requests today, when the caller has them already."""
        out = {k: u.to_json() for k, u in self.limits.usage(p).items()}
        spent = self._spent() if spent is None else spent
        if spent is not None:
            out["requests"] = DayUsage(spent.get(p.sub, 0), None if p.is_admin else self.s.request_daily_limit).to_json()
        return out

    def _spent(self) -> Optional[Dict[str, int]]:
        try:
            return self.usage.spent_today()
        except Exception:   # a count for display: never fails the request it comes with
            traceback.print_exc()
            return None

    def _build(self, p: auth.Principal, mode: str, trigger: str = "") -> dict:
        return self.builds.request(p.sub, mode, trigger, unlimited=p.is_admin)

    def me(self, p: auth.Principal) -> dict:
        try:
            has = self.objects.exists(keys.collection(p.sub))
        except Exception:   # still let them in (to upload or add cards); null means unknown
            traceback.print_exc()
            has = None
        return {"username": p.username, "groups": sorted(p.groups), "isAdmin": p.is_admin, "limits": self._limits(p),
                "hasCollection": has, "build": self.builds.status(p.sub)}

    def view(self, p: auth.Principal) -> dict:
        key = keys.view(p.sub)
        blob = self.objects.get(key)
        if blob is not None:
            return {"url": self.objects.presign(key, self.s.view_url_seconds), "builtAt": blob.modified}
        status = self.builds.status(p.sub)
        if status["state"] != "running":   # a new account: build the empty page (no price requests)
            status = self._build(p, "change")
        return {"url": None, "build": status}

    def upload(self, p: auth.Principal, body: dict) -> dict:
        up = csvupload.parse(body.get("csv"), self.s.upload_max_bytes, self.s.upload_max_rows)
        self.limits.consume(p, "refresh")
        data = up.text.encode("utf-8")
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(self.clock()))
        try:
            self.objects.put(keys.upload(p.sub, stamp), data, "text/csv; charset=utf-8", if_absent=True)
        except Conflict:
            raise HttpError(409, "an upload is already in progress; try again in a moment") from None
        self.objects.put(keys.collection(p.sub), data, "text/csv; charset=utf-8")
        self.table.fill_start(p.sub, stamp, int(self.clock()))   # look for every missing image after the build
        return {"rows": up.rows, "cards": up.cards, "sets": up.sets, "build": self._build(p, "full", "upload"),
                "limits": self._limits(p)}

    def save_binders(self, p: auth.Principal, body: dict) -> dict:
        store = body.get("store")
        if not isinstance(store, dict) or not isinstance(store.get("binders", []), list):
            raise HttpError(400, "expected {\"store\": {\"binders\": [...]}}")
        if "wishlist" in store and store["wishlist"] is not None:
            wl = store["wishlist"]
            if not isinstance(wl, dict) or (wl.get("items") is not None and not isinstance(wl.get("items"), list)):
                raise HttpError(400, "expected wishlist to be {shared, sharePrices, items: [...]}")
            if len(wl.get("items") or ()) > friends.MAX_WISHLIST_ITEMS:
                raise HttpError(400, f"wishlist is limited to {friends.MAX_WISHLIST_ITEMS} cards")
            shared = wl.get("shared") is True
            store = dict(store)
            store["wishlist"] = {
                "shared": shared,
                "sharePrices": bool(shared and wl.get("sharePrices") is True),
                "items": friends.clean_wishlist_items(wl.get("items") or []),
            }
        self.table.put_binders(p.sub, json.dumps(store, separators=(",", ":")), int(self.clock()))
        return {"saved": True}

    def save_picks(self, p: auth.Principal, body: dict) -> dict:
        picks = body.get("picks")   # "" means "no pick" (overrides a default from data/picks.json)
        if not isinstance(picks, dict) or len(picks) > MAX_PICKS or not all(
                DEX_NUMBER.match(str(k)) and isinstance(v, str) and len(v) <= 400 for k, v in picks.items()):
            raise HttpError(400, "expected {\"picks\": {\"<dex number>\": \"<entry key>\"}}")
        self.table.put_picks(p.sub, json.dumps(picks, separators=(",", ":")), int(self.clock()))
        return {"saved": True}

    # ---- collection changes: the local service on a temp copy of the user's CSV, saved back if nobody else wrote it ----
    def _service(self, csv_path: str, ids_path: str, on_change: Callable[[], None] = lambda: None):
        return serve.make_service(csv_path, ids_path, self.catalog_cache, SimpleNamespace(request=on_change))

    def change(self, p: auth.Principal, op: Callable[[Any], dict]) -> dict:
        with tempfile.TemporaryDirectory(prefix="vb-") as tmp:
            csv_path, ids_path = os.path.join(tmp, "collection.csv"), os.path.join(tmp, "tcgplayer_ids.json")
            cur, ids = self.objects.get(keys.collection(p.sub)), self.objects.get(keys.SHARED_IDS)
            for blob, path in ((cur, csv_path), (ids, ids_path)):
                if blob is not None:
                    with open(path, "wb") as f:
                        f.write(blob.data)
            ids_before = ids.data if ids else None
            changed = []
            result = op(self._service(csv_path, ids_path, lambda: changed.append(True)))
            if not changed:
                return result
            with open(csv_path, "rb") as f:
                data = f.read()
            try:
                self.objects.put(keys.collection(p.sub), data, "text/csv; charset=utf-8",
                                 if_match=cur.etag if cur else None, if_absent=cur is None)
            except Conflict:
                raise HttpError(409, "your collection changed somewhere else; reload the page and try again") from None
            if os.path.exists(ids_path):
                with open(ids_path, "rb") as f:
                    new_ids = f.read()
                if new_ids != ids_before:
                    lookups.save(self.objects, keys.SHARED_IDS, "application/json",   # a build may have saved ids meanwhile
                                 lambda cur: lookups.merge_ids(new_ids, cur.data if cur else b""))
            return {**result, "build": self._build(p, "change")}

    # ---- admin ----
    def list_users(self, p: auth.Principal) -> dict:
        users = sorted(self.directory.list_users(), key=lambda u: (u.get("email") or u["username"]).lower())
        spent = self._spent()   # one read of the log for everyone
        for u in users:   # today's counts vs. limits; ADMIN shows limit null (unlimited)
            who = auth.Principal(u["sub"], u["username"], frozenset(u.get("groups") or ()))
            u["usage"] = self._limits(who, spent)
        return {"users": users, "me": p.sub, "day": self.limits.day()}

    def _justtcg_keys(self, strict: bool = True) -> Dict[str, str]:
        """{slot: key} for the keys that have a value; the backup only when it differs from the primary. strict=False: a secret that
        can't be read counts as unset (viewing the page shouldn't fail on it)."""
        found: Dict[str, str] = {}
        for slot, arn in (("primary", self.s.justtcg_secret_arn), ("backup", self.s.justtcg_backup_secret_arn)):
            try:
                key = self.secrets.get(arn) if self.secrets and arn else None
            except Exception:
                if strict:
                    raise
                traceback.print_exc()
                key = None
            if key and key not in found.values():
                found[slot] = key
        return found

    def _justtcg_report(self, keys: Optional[Dict[str, str]] = None) -> dict:
        keys = self._justtcg_keys(strict=False) if keys is None else keys
        return self.usage.report(self.directory.list_users(), backup_configured="backup" in keys)

    def check_justtcg(self, p: auth.Principal) -> dict:
        """One light JustTCG call (GET /games) per key for a fresh quota; each key at most once a minute, logged as the admin's 'check'.
        One key failing doesn't stop the other's check; it comes back under "errors" (a 502 when no key could be checked)."""
        keys = self._justtcg_keys()
        if not keys:
            raise HttpError(503, "no JustTCG key is set up")
        snaps = self.usage.quotas()
        due = [s for s in keys if not (snaps[s] and self.clock() - snaps[s]["at"] < CHECK_EVERY)]
        checked, errors = [], {}
        for slot in due:
            try:
                res = self.request(JUSTTCG_GAMES, headers={"x-api-key": keys[slot]}, tries=1, timeout=10)
            except Exception:
                traceback.print_exc()
                errors[slot] = "couldn't reach JustTCG"
                continue
            meta = res.data.get("_metadata") if res.status == 200 and isinstance(res.data, dict) else None
            if not meta:
                errors[slot] = f"JustTCG didn't report usage (HTTP {res.status})"
                continue
            if slot == "primary":
                self.usage.record(p.sub, "check", 1, 0, meta)
            else:
                self.usage.record(p.sub, "check", 1, 0, None, backup={"requests": 1, "quota": meta})
            checked.append(slot)
        if errors and not checked:
            raise HttpError(502, "; ".join(f"{s} key: {e}" if len(keys) > 1 else e for s, e in errors.items()))
        return {"checked": bool(checked), "errors": errors, **self._justtcg_report(keys)}

    def set_access(self, p: auth.Principal, username: str, enabled: bool) -> dict:
        user = self.directory.get_user(username)
        if not user:
            raise HttpError(404, "no such user")
        if user["sub"] == p.sub:
            raise HttpError(400, "you can't turn off your own access")
        if enabled:
            self.directory.enable(username)
        else:
            self.directory.disable(username)
        self.table.set_disabled(user["sub"], not enabled, int(self.clock()))
        return {"username": username, "enabled": enabled}


_app: Optional[App] = None


def handler(event, context):
    global _app
    if _app is None:
        from .aws import CognitoDirectory, DynamoTable, LambdaInvoker, S3Objects, SecretsManager
        s = Settings.from_env()
        _app = App(s, DynamoTable(s.table_name), S3Objects(s.bucket_name), CognitoDirectory(s.user_pool_id), LambdaInvoker(s.builder_function),
                   secrets=SecretsManager())
    return _app.handle(event)
