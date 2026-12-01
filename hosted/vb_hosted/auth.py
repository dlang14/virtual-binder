"""Who is calling, from the claims API Gateway's JWT authorizer already verified (signature, issuer, expiry, client)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Optional

from .rest import HttpError

ADMIN, USER = "ADMIN", "USER"


@dataclass(frozen=True)
class Principal:
    sub: str
    username: str
    groups: FrozenSet[str]

    @property
    def is_admin(self) -> bool:
        return ADMIN in self.groups


def parse_groups(raw: Any) -> FrozenSet[str]:
    """cognito:groups as API Gateway passes it: a list, or a string like "[ADMIN USER]" or '["ADMIN","USER"]'."""
    if raw is None:
        return frozenset()
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = str(raw).strip()
        items = None
        if text.startswith("[") and '"' in text:
            try:
                items = json.loads(text)
            except ValueError:
                items = None
        if not isinstance(items, list):
            items = text.strip("[]").replace(",", " ").split()
    return frozenset(str(i).strip() for i in items if str(i).strip())


def claims_of(event: Dict[str, Any]) -> Dict[str, Any]:
    return ((((event.get("requestContext") or {}).get("authorizer") or {}).get("jwt") or {}).get("claims")) or {}


def principal(event: Dict[str, Any], client_id: Optional[str]) -> Principal:
    """The caller, or HttpError 401 / 403. Only access tokens for our app client, and only members of ADMIN or USER."""
    claims = claims_of(event)
    sub = claims.get("sub")
    if not sub:
        raise HttpError(401, "sign in first")
    if claims.get("token_use") != "access" or (client_id and claims.get("client_id") != client_id):
        raise HttpError(401, "sign in again")
    groups = parse_groups(claims.get("cognito:groups"))
    if not groups & {ADMIN, USER}:
        raise HttpError(403, "your account isn't set up yet; ask the admin to add you to a group")
    return Principal(sub=str(sub), username=str(claims.get("username") or sub), groups=groups)


def require_admin(p: Principal) -> None:
    if not p.is_admin:
        raise HttpError(403, "admins only")
