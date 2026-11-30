"""The page-build Lambda: runs scripts/build.py for one user, exactly as the local app does, and stores the result.

Event: {"sub": "<cognito sub>", "mode": "full" | "change"}. The build runs in a scratch copy of the repo layout under
/tmp. Before every build the user's files there are wiped (a warm container may have built someone else's page), then
the user's collection, value history and found images are fetched from S3, plus the shared card / price cache and TCGplayer id
registry, which hold no user data. API keys come from Secrets Manager and only ever go into the build's environment.
"""
from __future__ import annotations

import io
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
from .settings import Settings

PENDING = re.compile(r"(\d+) row\(s\) wait on a price")
SNAPSHOT = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
# Per-user or PriceCharting-derived cache files that must not be shared between users.
PRIVATE_CACHE = re.compile(r"^(pc_.*|completion_sets|images)\.json$")
IMAGE_SUMMARY = re.compile(r"^image fill: .*$", re.M)
# Change builds reuse images found earlier; full builds (upload, refresh) look for missing ones within a time budget.
CHANGE_FLAGS = ["--price-new-only", "--max-justtcg-requests", "3", "--max-pkmnprices-requests", "3",
                "--no-pc-photos", "--fill-images", "0"]
FULL_IMAGE_FLAGS = ["--fill-images", "60", "--max-pc-photos", "40", "--fill-seconds", "150"]
HEADER = ("id,product-name,console-name,price-in-pennies,include-string,condition-string,condition-id,sku,notes,"
          "cost-basis-in-pennies,quantity,date-entered,date-purchased,grading-company,grading-cert-id,folder\n")


class Builder:
    def __init__(self, settings: Settings, table, objects, secrets, root: str = "/tmp/vb",
                 run: Callable = subprocess.run, clock: Callable[[], float] = time.time):
        self.s, self.table, self.objects, self.secrets = settings, table, objects, secrets
        self.root, self.run, self.clock = root, run, clock
        self.data, self.cache = os.path.join(root, "data"), os.path.join(root, "data", "cache")
        self._cache_etag: Optional[str] = None
        self._keys: Optional[Dict[str, str]] = None

    def handle(self, sub: str, mode: str) -> List[dict]:
        """Build until no change is queued for this user; returns each build's result."""
        keys.collection(sub)   # validates the id
        results = []
        while mode:
            r = self.build_once(sub, mode)
            results.append(r)
            mode = self.table.build_finish(sub, r, int(self.clock()))
        return results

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
        flags += CHANGE_FLAGS if mode == "change" else ["--max-justtcg-requests", str(self.s.full_max_justtcg), *FULL_IMAGE_FLAGS]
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
        p = self.run([sys.executable, os.path.join(self.root, "scripts", "build.py"), csv_path, *flags], cwd=self.root,
                     env=self._env(), capture_output=True, text=True, timeout=840)
        out = (p.stdout or "") + (p.stderr or "")
        summary = IMAGE_SUMMARY.search(out)
        if summary:
            print(summary.group(0), flush=True)   # counts only; no card names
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
        found = PENDING.search(out)
        return {"ok": True, "message": "", "pending": int(found.group(1)) if found else 0, "mode": mode}

    def _prepare(self) -> None:
        """The repo layout build.py expects, with no user's files left from an earlier build in this container."""
        if not os.path.isfile(os.path.join(self.root, "scripts", "build.py")):
            shutil.copytree(SCRIPTS, os.path.join(self.root, "scripts"), ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        os.makedirs(self.cache, exist_ok=True)
        for name in ("binder-data.js", "data/collection.csv", "data/cards.json", "data/picks.json", "data/binders.json",
                     "data/tcgplayer_ids.json"):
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
                        src = tar.extractfile(m)
                        with open(os.path.join(self.cache, m.name), "wb") as f:
                            shutil.copyfileobj(src, f)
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

    def _env(self) -> Dict[str, str]:
        if self._keys is None:
            self._keys = {}
            for name, arn in (("JUSTTCG_API_KEY", self.s.justtcg_secret_arn), ("PKMNPRICES_API_KEY", self.s.pkmnprices_secret_arn)):
                value = self.secrets.get(arn)
                if value:
                    self._keys[name] = value
        env = {k: v for k, v in os.environ.items() if k not in ("JUSTTCG_API_KEY", "PKMNPRICES_API_KEY")}
        env.update(self._keys)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env


_builder: Optional[Builder] = None


def handler(event, context):
    global _builder
    if _builder is None:
        from .aws import DynamoTable, S3Objects, SecretsManager
        s = Settings.from_env()
        _builder = Builder(s, DynamoTable(s.table_name), S3Objects(s.bucket_name), SecretsManager())
    results = _builder.handle(str(event.get("sub", "")), str(event.get("mode", "change")))
    print({"builds": len(results), "ok": [r["ok"] for r in results]})
    return {"builds": len(results)}
