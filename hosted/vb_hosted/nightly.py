"""The nightly Lambda: "Refresh prices" for every account with a collection, through the same per-user build lock.

A user whose build is running gets a full build queued after it, so an overlap with a manual refresh costs one extra
build at most, and prices still in the 24 h cache cost no JustTCG request. Not counted against USER daily limits.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List

from .builds import Builds

COLLECTION = re.compile(r"^users/([A-Za-z0-9-]{1,64})/collection\.csv$")


def subs_with_collection(objects) -> List[str]:
    return sorted({m.group(1) for m in map(COLLECTION.match, objects.keys("users/")) if m})


def run(objects, table, builds: Builds, log: Callable[[str], None] = print) -> Dict[str, int]:
    out = {"users": 0, "started": 0, "queued": 0, "disabled": 0, "failed": 0}
    for sub in subs_with_collection(objects):
        out["users"] += 1
        if table.profile_disabled(sub):
            out["disabled"] += 1
            continue
        try:
            s = builds.request(sub, "full", "nightly")
        except Exception as e:   # one account's failure doesn't stop the others
            out["failed"] += 1
            log(f"nightly: build for one account could not start ({type(e).__name__})")
            continue
        out["queued" if s.get("queued") else "started"] += 1
    log(f"nightly: {out}")
    return out


def handler(event, context):
    from .aws import DynamoTable, LambdaInvoker, S3Objects
    from .settings import Settings
    s = Settings.from_env()
    table = DynamoTable(s.table_name)
    return run(S3Objects(s.bucket_name), table, Builds(table, LambdaInvoker(s.builder_function)))
