"""The page-build Lambda: runs scripts/build.py for one user, exactly as the local app does, and stores the result.

Event: {"sub": "<cognito sub>", "mode": "full" | "change" | ""}. After the queued builds, an upload's image fill (the
FILL item in the table) runs in "images" builds of IMAGE_CHUNK seconds each, under the same per-user build lock, until
every image-less card has been checked. Near the Lambda timeout the builder invokes itself (mode "") to carry on, at
most FILL_ROUNDS invocations per upload. The build runs in a scratch copy of the repo layout under
/tmp. Before every build the user's files there are wiped (a warm container may have built someone else's page), then
the user's collection, value history and found images are fetched from S3, plus the shared card / price cache and TCGplayer id
registry, which hold no user data. API keys come from Secrets Manager and only ever go into the build's environment.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from typing import Callable, Dict, List, Optional

from . import SCRIPTS, keys
from .friends import clean_wishlist_items
from .builds import STALE_AFTER
from .settings import Settings
from .usage import Usage

PENDING = re.compile(r"(\d+) row\(s\) wait on a price")
SNAPSHOT = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
# Per-user or PriceCharting-derived cache files that must not be shared between users.
PRIVATE_CACHE = re.compile(r"^(pc_.*|completion_sets|images)\.json$")
IMAGE_SUMMARY = re.compile(r"^image fill: .*$", re.M)
PRICING_WARNING = re.compile(r"^pricing warning: .*$", re.M)   # a rejected price API key; never holds the key or card names
# Change builds reuse images found earlier; full builds (upload, refresh) look for missing ones within a time budget.
CHANGE_FLAGS = ["--price-new-only", "--max-pkmnprices-requests", "3", "--no-pc-photos", "--fill-images", "0"]
CHANGE_REQUESTS = 3        # JustTCG requests one change build may spend (as AFTER_CHANGE in scripts/serve.py)
MAX_SEARCHES = 10          # of a build's requests, how many may go to card searches (build.py's own default)
FULL_IMAGE_FLAGS = ["--fill-images", "60", "--max-pc-photos", "40", "--fill-seconds", "150"]
# Image-fill builds: no price requests (cards keep the prices they had), no lookup caps, failures skipped for the job.
IMAGE_CHUNK = 120          # seconds of lookups per build, so tiles update every few minutes
IMAGE_MARGIN = 300         # Lambda seconds a build needs beyond its lookups (matching, pricing from cache, uploads)
FILL_ROUNDS = 4            # invocations per upload: at most ~1 hour of builder time
IMAGE_FLAGS = ["--price-new-only", "--max-justtcg-requests", "0", "--max-pkmnprices-requests", "0",
               "--fill-images", "100000", "--skip-failed-for", "86400"]
COUNTS = re.compile(r"image fill: (?P<found>\d+) found, (?P<cached>\d+) from cache, (?P<missing>\d+) not in any source, "
                    r"(?P<known>\d+) skipped \(checked recently\), (?P<failed>\d+) failed, (?P<left>\d+) left")
MIN_PROGRESS = 5          # an image build that checks fewer new cards than this ends the fill (sources keep failing)
HEADER = ("id,product-name,console-name,price-in-pennies,include-string,condition-string,condition-id,sku,notes,"
          "cost-basis-in-pennies,quantity,date-entered,date-purchased,grading-company,grading-cert-id,folder\n")


class Builder:
    def __init__(self, settings: Settings, table, objects, secrets, root: str = "/tmp/vb",
                 run: Callable = subprocess.run, clock: Callable[[], float] = time.time,
                 invoke_self: Optional[Callable[[dict], None]] = None):
        self.s, self.table, self.objects, self.secrets = settings, table, objects, secrets
        self.root, self.run, self.clock, self.invoke_self = root, run, clock, invoke_self
        self.data, self.cache = os.path.join(root, "data"), os.path.join(root, "data", "cache")
        self._cache_etag: Optional[str] = None
        self._keys: Optional[Dict[str, str]] = None

    def handle(self, sub: str, mode: str, seconds_left: Callable[[], float] = lambda: 1e9) -> List[dict]:
        """Build until no change is queued for this user, then continue an upload's image fill; returns each build's result.
        An empty mode means "no build was requested": only the image fill, if there is one and the lock is free."""
        keys.collection(sub)   # validates the id
        results = []
        while True:
            while mode:
                r = self.build_once(sub, mode)
                results.append(r)
                self._fill_progress(sub, r)
                mode = self.table.build_finish(sub, r, int(self.clock()))
            fill = self.table.fill_get(sub)
            if fill.get("state") != "running":
                return results
            if seconds_left() < IMAGE_CHUNK + IMAGE_MARGIN:
                self._fill_continue(sub, fill)
                return results
            if not self.table.build_try_start(sub, "images", int(self.clock()), STALE_AFTER):
                return results   # another invocation holds the lock; it continues the fill when it's done
            mode = "images"

    def _fill_progress(self, sub: str, r: dict) -> None:
        fill = self.table.fill_get(sub)
        if fill.get("state") != "running" or r["mode"] == "change":
            return
        now = int(self.clock())
        c = r.get("images")
        if not r["ok"] or not c:
            self.table.fill_update(sub, fill["job"], {"state": "stopped", "reason": "build failed", "updatedAt": now})
            return
        need = sum(c.values())
        fields = {"need": need, "checked": need - c["left"], "found": c["found"] + c["cached"], "updatedAt": now}
        if r["mode"] == "images":
            fields["chunks"] = int(fill.get("chunks", 0)) + 1
            if c["left"] and need - c["left"] - int(fill.get("checked") or 0) < MIN_PROGRESS:
                fields.update(state="stopped", reason="no progress")
        if not c["left"]:
            fields["state"] = "done"
        self.table.fill_update(sub, fill["job"], fields)

    def _fill_continue(self, sub: str, fill: dict) -> None:
        now = int(self.clock())
        rounds = int(fill.get("rounds", 1))
        if rounds >= FILL_ROUNDS:
            self.table.fill_update(sub, fill["job"], {"state": "stopped", "reason": "limit", "updatedAt": now})
            return
        if self.invoke_self and self.table.fill_update(sub, fill["job"], {"rounds": rounds + 1, "updatedAt": now}):
            try:
                self.invoke_self({"sub": sub, "mode": ""})
            except Exception:
                traceback.print_exc()   # the fill stays "running"; the user's next build picks it up

    def build_once(self, sub: str, mode: str) -> dict:
        try:
            return self._build(sub, mode)
        except Exception as e:
            traceback.print_exc()
            return {"ok": False, "message": f"build failed: {type(e).__name__}", "pending": 0, "mode": mode}

    # ---- one build ----
    def _build(self, sub: str, mode: str) -> dict:
        self._prepare()
        started = time.time()
        csv_path = os.path.join(self.data, "collection.csv")
        flags = ["--sets", "none"]
        trigger = {"change": "card-change", "images": "image-fill"}.get(mode) or self.table.build_status(sub).get("trigger") or "manual"
        if mode == "images":
            flags += [*IMAGE_FLAGS, "--fill-seconds", str(IMAGE_CHUNK)]
        elif mode == "change":
            flags += [*self._request_flags(sub, trigger, CHANGE_REQUESTS), *CHANGE_FLAGS]
        else:
            flags += [*self._request_flags(sub, trigger, self.s.full_max_justtcg), *FULL_IMAGE_FLAGS]
            if trigger in ("nightly", "manual"):
                flags.append("--refresh-prices")
        blob = self.objects.get(keys.collection(sub))
        with open(csv_path, "wb") as f:
            f.write(blob.data if blob else HEADER.encode())
        if not blob:
            flags.append("--no-history")
        hist = os.path.join(self.data, "history", "collection")
        os.makedirs(hist, exist_ok=True)
        for key in self.objects.keys(keys.history(sub)):
            name = key.rsplit("/", 1)[-1]
            h = self.objects.get(key) if SNAPSHOT.match(name) else None
            if h:
                with open(os.path.join(hist, name), "wb") as f:
                    f.write(h.data)
        images = os.path.join(self.cache, "images.json")
        found_before = self.objects.get(keys.images(sub))
        if found_before:
            with open(images, "wb") as f:
                f.write(found_before.data)
        usage_file = os.path.join(self.root, "justtcg-usage.json")
        if os.path.exists(usage_file):
            os.remove(usage_file)
        flags += ["--usage-file", usage_file]
        wishlist = self._wishlist(sub)
        if wishlist is not None:   # priced at NM after the collection, same JustTCG cap (scripts/pricing/wishlist.py)
            path = os.path.join(self.data, "wishlist.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"items": wishlist}, f)
            flags += ["--wishlist", path]
        p = self.run([sys.executable, os.path.join(self.root, "scripts", "build.py"), csv_path, *flags], cwd=self.root,
                     env=self._env(trigger), capture_output=True, text=True, timeout=840 if mode != "images" else IMAGE_CHUNK + IMAGE_MARGIN - 30)
        out = (p.stdout or "") + (p.stderr or "")
        self._log_usage(sub, trigger, usage_file)
        summary = IMAGE_SUMMARY.search(out)
        if summary:
            print(summary.group(0), flush=True)   # counts only; no card names
        for warning in dict.fromkeys(PRICING_WARNING.findall(out)):
            print(warning, flush=True)   # the build's own output isn't logged, so a bad key would otherwise be silent
        if p.returncode != 0:
            lines = [ln for ln in out.splitlines() if ln.strip()]
            return {"ok": False, "message": (lines[-1] if lines else "build failed")[:300], "pending": 0, "mode": mode}
        with open(os.path.join(self.root, "binder-data.js"), "rb") as f:
            self.objects.put(keys.view(sub), f.read(), "text/javascript; charset=utf-8")
        for name in os.listdir(hist):
            path = os.path.join(hist, name)
            if SNAPSHOT.match(name) and os.path.getmtime(path) >= started - 1:
                with open(path, "rb") as f:
                    self.objects.put(keys.history(sub) + name, f.read(), "application/json")
        if os.path.exists(images) and os.path.getmtime(images) >= started - 1:
            with open(images, "rb") as f:
                self.objects.put(keys.images(sub), f.read(), "application/json")
        self._push_shared(started)
        found, counts = PENDING.search(out), COUNTS.search(out)
        return {"ok": True, "message": "", "pending": int(found.group(1)) if found else 0, "mode": mode,
                "images": {k: int(v) for k, v in counts.groupdict().items()} if counts else None}

    def _request_flags(self, sub: str, trigger: str, most: int) -> List[str]:
        """The build's JustTCG cap: `most`, or what's left of the user's daily requests when that's less (cards it doesn't reach are
        "price pending" until the nightly refresh). Searches run first, so they always leave a request for the batch of prices."""
        left = self._requests_left(sub, trigger)
        n = most if left is None else min(most, left)
        return ["--max-justtcg-requests", str(n), "--max-justtcg-searches", str(min(MAX_SEARCHES, max(n - 1, 0)))]

    def _requests_left(self, sub: str, trigger: str) -> Optional[int]:
        """What's left today of the user's JustTCG requests; None when there's no limit: the nightly refresh, and admins."""
        if trigger == "nightly" or self.table.build_status(sub).get("unlimited"):
            return None
        try:
            return max(self.s.request_daily_limit - Usage(self.objects, self.clock).spent_today().get(sub, 0), 0)
        except Exception:   # the log can't be read: the per-build caps still hold
            traceback.print_exc()
            return None

    def _wishlist(self, sub: str):
        """The user's Wishlist items as My Binders saves them (None when there's no Wishlist to price). Never fails a build."""
        try:
            raw = self.table.get_binders(sub)
            store = json.loads(raw) if raw else None
            wl = store.get("wishlist") if isinstance(store, dict) else None
            items = clean_wishlist_items(wl.get("items")) if isinstance(wl, dict) else []
            return items or None
        except ValueError:   # saved binders that aren't JSON: nothing to price
            return None
        except Exception:
            traceback.print_exc()
            return None

    def _log_usage(self, sub: str, trigger: str, path: str) -> None:
        """Attribute this build's JustTCG requests to the user; a logging failure never fails the build."""
        try:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    u = json.load(f)
                Usage(self.objects, self.clock).record(sub, trigger, int(u.get("requests") or 0), int(u.get("cards") or 0),
                                                       u.get("quota") or {}, u.get("at"), u.get("backup"))
        except Exception:
            traceback.print_exc()

    def _prepare(self) -> None:
        """The repo layout build.py expects, with no user's files left from an earlier build in this container."""
        if not os.path.isfile(os.path.join(self.root, "scripts", "build.py")):
            shutil.copytree(SCRIPTS, os.path.join(self.root, "scripts"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        os.makedirs(self.cache, exist_ok=True)
        for name in ("binder-data.js", "data/collection.csv", "data/cards.json", "data/picks.json", "data/binders.json",
                     "data/tcgplayer_ids.json", "data/wishlist.json"):
            path = os.path.join(self.root, name)
            if os.path.exists(path):
                os.remove(path)
        shutil.rmtree(os.path.join(self.data, "history"), ignore_errors=True)
        for name in os.listdir(self.cache):
            if PRIVATE_CACHE.match(name):
                os.remove(os.path.join(self.cache, name))
        shared = self.objects.get(keys.SHARED_CACHE)
        if shared and shared.etag != self._cache_etag:
            with tarfile.open(fileobj=io.BytesIO(shared.data), mode="r:gz") as tar:
                for m in tar.getmembers():
                    if m.isfile() and "/" not in m.name and not m.name.startswith(".") and not PRIVATE_CACHE.match(m.name):
                        src, path = tar.extractfile(m), os.path.join(self.cache, m.name)
                        with open(path, "wb") as f:
                            shutil.copyfileobj(src, f)
                        os.utime(path, (m.mtime, m.mtime))   # its age says when to ask again (scripts/freshness.py)
            self._cache_etag = shared.etag
        ids = self.objects.get(keys.SHARED_IDS)
        if ids:
            with open(os.path.join(self.data, "tcgplayer_ids.json"), "wb") as f:
                f.write(ids.data)

    def _push_shared(self, started: float) -> None:
        ids = os.path.join(self.data, "tcgplayer_ids.json")
        if os.path.exists(ids) and os.path.getmtime(ids) >= started - 1:
            with open(ids, "rb") as f:
                self.objects.put(keys.SHARED_IDS, f.read(), "application/json")
        names = sorted(n for n in os.listdir(self.cache) if not PRIVATE_CACHE.match(n) and os.path.isfile(os.path.join(self.cache, n)))
        if any(os.path.getmtime(os.path.join(self.cache, n)) >= started - 1 for n in names):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for n in names:
                    tar.add(os.path.join(self.cache, n), arcname=n)
            self._cache_etag = self.objects.put(keys.SHARED_CACHE, buf.getvalue(), "application/gzip")

    def _env(self, trigger: str = "") -> Dict[str, str]:
        if self._keys is None:
            self._keys = {}
            for name, arn in (("JUSTTCG_API_KEY", self.s.justtcg_secret_arn), ("JUSTTCG_BACKUP_API_KEY", self.s.justtcg_backup_secret_arn),
                              ("PKMNPRICES_API_KEY", self.s.pkmnprices_secret_arn)):
                value = self.secrets.get(arn)
                if value:
                    self._keys[name] = value
        env = {k: v for k, v in os.environ.items() if k not in ("JUSTTCG_API_KEY", "JUSTTCG_BACKUP_API_KEY", "PKMNPRICES_API_KEY")}
        env.update(self._keys)
        env.pop("JUSTTCG_PREFER_BACKUP", None)
        if trigger == "nightly" and "JUSTTCG_BACKUP_API_KEY" in self._keys:
            env["JUSTTCG_PREFER_BACKUP"] = "1"   # nightly spends the backup key first, falling back to the primary
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env


_builder: Optional[Builder] = None


def handler(event, context):
    global _builder
    if _builder is None:
        from .aws import DynamoTable, S3Objects, SecretsManager
        s = Settings.from_env()
        from .aws import LambdaInvoker
        _builder = Builder(s, DynamoTable(s.table_name), S3Objects(s.bucket_name), SecretsManager(),
                           invoke_self=LambdaInvoker(os.environ["AWS_LAMBDA_FUNCTION_NAME"]).invoke)
    results = _builder.handle(str(event.get("sub", "")), str(event.get("mode", "change")),
                              lambda: context.get_remaining_time_in_millis() / 1000)
    print({"builds": len(results), "ok": [r["ok"] for r in results]})
    return {"builds": len(results)}
