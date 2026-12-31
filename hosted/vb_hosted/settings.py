"""Configuration from the Lambda environment (set in sst.config.ts)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Optional


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    table_name: str = ""
    bucket_name: str = ""
    user_pool_id: str = ""
    client_id: Optional[str] = None
    builder_function: str = ""
    justtcg_secret_arn: str = ""
    justtcg_backup_secret_arn: str = ""   # optional: no secret, no failover
    pkmnprices_secret_arn: str = ""
    refresh_daily_limit: int = 3      # USER: uploads + "refresh prices" per UTC day
    request_daily_limit: int = 65     # USER: JustTCG requests their own builds may spend per UTC day (not the nightly refresh)
    trade_daily_limit: int = 100      # USER: trade offers per UTC day
    upload_max_bytes: int = 4_000_000  # under Lambda's 6 MB request limit once JSON-encoded
    upload_max_rows: int = 5000
    full_max_justtcg: int = 30        # JustTCG requests one full refresh may spend (free tier: 100 a day for everyone)
    view_url_seconds: int = 300

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        return cls(table_name=env.get("TABLE_NAME", ""), bucket_name=env.get("BUCKET_NAME", ""),
                   user_pool_id=env.get("USER_POOL_ID", ""), client_id=env.get("USER_POOL_CLIENT_ID") or None,
                   builder_function=env.get("BUILDER_FUNCTION", ""), justtcg_secret_arn=env.get("JUSTTCG_SECRET_ARN", ""),
                   justtcg_backup_secret_arn=env.get("JUSTTCG_BACKUP_SECRET_ARN", ""),
                   pkmnprices_secret_arn=env.get("PKMNPRICES_SECRET_ARN", ""),
                   refresh_daily_limit=_int(env, "REFRESH_DAILY_LIMIT", 3), request_daily_limit=_int(env, "REQUEST_DAILY_LIMIT", 65),
                   upload_max_bytes=_int(env, "UPLOAD_MAX_BYTES", 4_000_000), upload_max_rows=_int(env, "UPLOAD_MAX_ROWS", 5000),
                   full_max_justtcg=_int(env, "FULL_MAX_JUSTTCG_REQUESTS", 30))
