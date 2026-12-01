"""API Gateway (HTTP API, payload v2) events in, responses out."""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, Dict


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, str] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    raw_body: bytes = b""

    @classmethod
    def from_event(cls, event: Dict[str, Any]) -> "Request":
        http = (event.get("requestContext") or {}).get("http") or {}
        body = event.get("body") or ""
        raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode("utf-8")
        headers = {str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()}
        return cls(method=str(http.get("method") or "GET").upper(), path=event.get("rawPath") or http.get("path") or "/",
                   query={str(k): str(v) for k, v in (event.get("queryStringParameters") or {}).items()}, headers=headers, raw_body=raw)

    def json(self, limit: int) -> Dict[str, Any]:
        if len(self.raw_body) > limit:
            raise HttpError(413, "request too large")
        if self.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise HttpError(415, "send JSON")
        try:
            body = json.loads(self.raw_body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "invalid JSON") from None
        if not isinstance(body, dict):
            raise HttpError(400, "expected a JSON object")
        return body


def respond(status: int, body: Any) -> Dict[str, Any]:
    return {"statusCode": status, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(body)}


def error(status: int, message: str) -> Dict[str, Any]:
    return respond(status, {"error": message})
