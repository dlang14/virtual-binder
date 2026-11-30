#!/usr/bin/env python3
"""Local preview of the hosted site, with no AWS: a fake Cognito, the real API and builder on in-memory storage.

    VB_USER_POOL_CLIENT_ID=dev VB_COGNITO_ENDPOINT=http://127.0.0.1:8140/cognito/ node web/build.mjs
    python3 hosted/devstack.py --port 8140

Sign in as admin@example.test / Admin-pass-123 (ADMIN) or friend@example.test with the temporary password
Temp-pass-123 (USER, asked to choose a new password). Builds run scripts/build.py for real (TCGdex needs the network;
no price API keys are used). Tokens are unsigned and everything is forgotten on exit, so this is for testing only.
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from vb_hosted.api import App  # noqa: E402
from vb_hosted import builder as builder_module  # noqa: E402
from vb_hosted.builder import Builder  # noqa: E402
from vb_hosted.settings import Settings  # noqa: E402
from vb_hosted.storage import MemoryDirectory, MemoryObjects, MemorySecrets, MemoryTable  # noqa: E402

DIST = os.path.join(os.path.dirname(HERE), "web", "dist")
CLIENT = "dev"
USERS = [("admin@example.test", "Admin-pass-123", "ADMIN", "CONFIRMED"), ("friend@example.test", "Temp-pass-123", "USER", "FORCE_CHANGE_PASSWORD")]


class DevObjects(MemoryObjects):
    def presign(self, key, seconds):
        return f"/dev-objects/{key}?expires={int(time.time()) + seconds}"


def b64(d):
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


class FakeCognito:
    def __init__(self, directory):
        self.dir, self.passwords, self.refresh, self.sessions = directory, {}, {}, {}
        for email, pw, group, status in USERS:
            sub = str(uuid.uuid5(uuid.NAMESPACE_DNS, email))
            directory.users[sub] = {"username": sub, "sub": sub, "email": email, "status": status, "enabled": True, "groups": [group]}
            self.passwords[sub] = pw

    def _user(self, email):
        return next((u for u in self.dir.users.values() if u["email"] == email), None)

    def _tokens(self, u, with_refresh=True):
        now = int(time.time())
        access = {"sub": u["sub"], "username": u["sub"], "token_use": "access", "client_id": CLIENT, "exp": now + 3600,
                  "cognito:groups": u["groups"]}
        out = {"AccessToken": f"x.{b64(access)}.x", "IdToken": f"x.{b64({'sub': u['sub'], 'email': u['email'], 'exp': now + 3600})}.x",
               "ExpiresIn": 3600, "TokenType": "Bearer"}
        if with_refresh:
            rt = uuid.uuid4().hex
            self.refresh[rt] = u["sub"]
            out["RefreshToken"] = rt
        return {"AuthenticationResult": out}

    def call(self, target, body):
        if body.get("ClientId") != CLIENT:
            return 400, {"__type": "ResourceNotFoundException", "message": "no such client"}
        if target == "InitiateAuth" and body.get("AuthFlow") == "USER_PASSWORD_AUTH":
            p = body.get("AuthParameters", {})
            u = self._user(p.get("USERNAME", ""))
            if not u or self.passwords.get(u["sub"]) != p.get("PASSWORD"):
                return 400, {"__type": "NotAuthorizedException", "message": "Incorrect username or password."}
            if not u["enabled"]:
                return 400, {"__type": "NotAuthorizedException", "message": "User is disabled."}
            if u["status"] == "FORCE_CHANGE_PASSWORD":
                s = uuid.uuid4().hex
                self.sessions[s] = u["sub"]
                return 200, {"ChallengeName": "NEW_PASSWORD_REQUIRED", "Session": s, "ChallengeParameters": {"USER_ID_FOR_SRP": u["sub"]}}
            return 200, self._tokens(u)
        if target == "InitiateAuth" and body.get("AuthFlow") == "REFRESH_TOKEN_AUTH":
            sub = self.refresh.get(body.get("AuthParameters", {}).get("REFRESH_TOKEN"))
            u = self.dir.users.get(sub)
            if not u or not u["enabled"]:
                return 400, {"__type": "NotAuthorizedException", "message": "Refresh Token has been revoked"}
            return 200, self._tokens(u, with_refresh=False)
        if target == "RespondToAuthChallenge":
            sub = self.sessions.pop(body.get("Session"), None)
            u = self.dir.users.get(sub)
            if not u:
                return 400, {"__type": "NotAuthorizedException", "message": "Invalid session for the user, session is expired."}
            pw = body.get("ChallengeResponses", {}).get("NEW_PASSWORD", "")
            if len(pw) < 12 or pw.lower() == pw or not any(c.isdigit() for c in pw):
                self.sessions[body["Session"]] = sub
                return 400, {"__type": "InvalidPasswordException", "message": "Password does not conform to policy: Password must have uppercase characters"}
            self.passwords[sub], u["status"] = pw, "CONFIRMED"
            return 200, self._tokens(u)
        if target == "RevokeToken":
            self.refresh.pop(body.get("Token"), None)
            return 200, {}
        return 400, {"__type": "InvalidParameterException", "message": "not supported by the dev stack"}


class DevDirectory(MemoryDirectory):
    def disable(self, username):
        super().disable(username)
        self.cognito.refresh = {k: v for k, v in self.cognito.refresh.items() if v != username}


def make(port):
    table, objects, directory = MemoryTable(), DevObjects(time.time), DevDirectory()
    cognito = FakeCognito(directory)
    directory.cognito = cognito
    settings = Settings(client_id=CLIENT, refresh_daily_limit=3)
    builder = Builder(settings, table, objects, MemorySecrets(), root=os.path.join(tempfile.mkdtemp(prefix="vb-devstack-"), "vb"))
    lock = threading.Lock()

    class Invoker:
        def invoke(self, payload, budget=900):   # seconds, like the builder Lambda's timeout
            def run():
                started = time.time()
                with lock:
                    builder.handle(payload["sub"], payload["mode"], lambda: budget - (time.time() - started))
            threading.Thread(target=run, daemon=True).start()

    builder.invoke_self = Invoker().invoke
    app = App(settings, table, objects, directory, Invoker())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.command, self.path.split("?")[0]))

        def send(self, status, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def handle_any(self):
            path, _, query = self.path.partition("?")
            if path == "/cognito/" and self.command == "POST":
                target = (self.headers.get("X-Amz-Target") or "").split(".")[-1]
                status, out = cognito.call(target, json.loads(self.body() or b"{}"))
                return self.send(status, out, "application/x-amz-json-1.1")
            if path.startswith("/api/"):
                claims = {}
                auth = self.headers.get("Authorization", "")
                if auth.startswith("Bearer "):   # what API Gateway's JWT authorizer would pass on (minus the signature check)
                    try:
                        part = auth[7:].split(".")[1]
                        c = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
                        if c.get("exp", 0) > time.time():
                            claims = dict(c, **{"cognito:groups": "[" + " ".join(c.get("cognito:groups", [])) + "]"})
                    except ValueError:
                        pass
                if not claims and path != "/api/health":
                    return self.send(401, {"message": "Unauthorized"})
                event = {"rawPath": path, "requestContext": {"http": {"method": self.command}, "authorizer": {"jwt": {"claims": claims}}},
                         "headers": {k.lower(): v for k, v in self.headers.items()}, "body": self.body().decode("utf-8"),
                         "queryStringParameters": dict(urllib.parse.parse_qsl(query))}
                r = app.handle(event)
                return self.send(r["statusCode"], r["body"].encode())
            if path.startswith("/dev-objects/") and self.command == "GET":
                blob = objects.get(path[len("/dev-objects/"):])
                return self.send(200, blob.data, "text/javascript; charset=utf-8") if blob else self.send(404, {"error": "not found"})
            if self.command == "GET":
                name = "index.html" if path == "/" else path.lstrip("/")
                file = os.path.join(DIST, name)
                if "/" not in name and os.path.isfile(file):
                    with open(file, "rb") as f:
                        return self.send(200, f.read(), (mimetypes.guess_type(name)[0] or "text/plain") + "; charset=utf-8")
            return self.send(404, {"error": "not found"})

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8140)
    ap.add_argument("--small-fill", action="store_true",
                    help="tiny image-fill steps (3 PriceCharting photos per refresh, 20 s image builds) to watch an upload's fill")
    args = ap.parse_args()
    if args.small_fill:
        builder_module.FULL_IMAGE_FLAGS = ["--fill-images", "3", "--max-pc-photos", "3", "--fill-seconds", "150"]
        builder_module.IMAGE_CHUNK, builder_module.MIN_PROGRESS = 20, 1
    if args.port in (8123, 8787):
        sys.exit("pick another port; 8123 is the local binder's")
    if not os.path.isfile(os.path.join(DIST, "index.html")):
        sys.exit("build the site first: VB_USER_POOL_CLIENT_ID=dev VB_COGNITO_ENDPOINT=http://127.0.0.1:%d/cognito/ node web/build.mjs" % args.port)
    server = make(args.port)
    print(f"Hosted preview: http://127.0.0.1:{args.port}  (fake sign-in; Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
