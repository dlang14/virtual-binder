"""AWS versions of the storage interfaces in storage.py. boto3 comes with the Lambda Python runtime."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import List, Optional

import boto3
import botocore
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import ClientError

from .auth import ADMIN, USER
from .storage import Blob, Conflict


def _code(e: ClientError) -> str:
    return e.response.get("Error", {}).get("Code", "")


def _plain(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v


class DynamoTable:
    """Every attribute goes through ExpressionAttributeNames, so DynamoDB's reserved words never bite."""

    def __init__(self, name: str):
        self.t = boto3.resource("dynamodb").Table(name)

    @staticmethod
    def _key(sub: str, sk: str) -> dict:
        return {"PK": f"USER#{sub}", "SK": sk}

    def _get(self, sub: str, sk: str) -> dict:
        return self.t.get_item(Key=self._key(sub, sk), ConsistentRead=True).get("Item") or {}

    def _update(self, sub: str, sk: str, expr: str, values: dict, cond: Optional[str] = None, returns: str = "NONE") -> Optional[dict]:
        names = {f"#{w}": w for w in re.findall(r"#(\w+)", expr + " " + (cond or ""))}
        kw = {"Key": self._key(sub, sk), "UpdateExpression": expr, "ExpressionAttributeValues": values, "ReturnValues": returns}
        if names:
            kw["ExpressionAttributeNames"] = names
        if cond:
            kw["ConditionExpression"] = cond
        try:
            return self.t.update_item(**kw).get("Attributes")
        except ClientError as e:
            if _code(e) == "ConditionalCheckFailedException":
                raise Conflict(sk) from None
            raise

    def profile_disabled(self, sub: str) -> bool:
        return bool(self._get(sub, "PROFILE").get("disabled"))

    def set_disabled(self, sub: str, disabled: bool, now: int) -> None:
        self._update(sub, "PROFILE", "SET #disabled = :d, #changedAt = :n", {":d": disabled, ":n": now})

    def get_counter(self, sub: str, kind: str, day: str) -> int:
        return int(self._get(sub, f"LIMIT#{kind}#{day}").get("n", 0))

    def incr_counter(self, sub: str, kind: str, day: str, limit: Optional[int], expires_at: int) -> Optional[int]:
        values = {":one": 1, ":exp": expires_at}
        cond = None
        if limit is not None:
            cond, values[":lim"] = "attribute_not_exists(#n) OR #n < :lim", limit
        try:
            return int(self._update(sub, f"LIMIT#{kind}#{day}", "ADD #n :one SET #expiresAt = :exp", values, cond, "UPDATED_NEW")["n"])
        except Conflict:
            return None

    def build_status(self, sub: str) -> dict:
        return _plain(self._get(sub, "BUILD"))

    def build_try_start(self, sub: str, mode: str, now: int, stale_after: int) -> bool:
        try:
            self._update(sub, "BUILD", "SET #state = :run, #mode = :m, #startedAt = :now, #again = :f REMOVE #againMode",
                         {":run": "running", ":m": mode, ":now": now, ":f": False, ":stale": now - stale_after},
                         "attribute_not_exists(#state) OR #state <> :run OR #startedAt < :stale")
            return True
        except Conflict:
            return False

    def build_set_trigger(self, sub: str, trigger: str) -> None:
        self._update(sub, "BUILD", "SET #trigger = :t", {":t": trigger})

    def build_set_unlimited(self, sub: str, unlimited: bool) -> None:
        self._update(sub, "BUILD", "SET #unlimited = :u", {":u": unlimited})

    def build_queue_again(self, sub: str, mode: str) -> None:
        expr = "SET #again = :t, #againMode = :m" if mode == "full" else "SET #again = :t, #againMode = if_not_exists(#againMode, :m)"
        self._update(sub, "BUILD", expr, {":t": True, ":m": mode})

    def build_finish(self, sub: str, result: dict, now: int) -> Optional[str]:
        values = {":ok": bool(result.get("ok")), ":msg": str(result.get("message", ""))[:500], ":p": int(result.get("pending", 0)),
                  ":now": now, ":one": 1, ":f": False}
        done = "SET #ok = :ok, #message = :msg, #pending = :p, #finishedAt = :now"
        while True:
            try:
                self._update(sub, "BUILD", done + ", #state = :idle ADD #builds :one", {**values, ":idle": "idle"},
                             "attribute_not_exists(#again) OR #again = :f")
                return None
            except Conflict:
                pass
            nxt = str(self._get(sub, "BUILD").get("againMode") or "change")
            try:   # take the queued build, unless another request changed the queue in between (then look again)
                self._update(sub, "BUILD", done + ", #again = :f, #mode = :m, #startedAt = :now REMOVE #againMode ADD #builds :one",
                             {**values, ":m": nxt, ":t": True}, "#again = :t AND #againMode = :m")
                return nxt
            except Conflict:
                continue

    def fill_start(self, sub: str, job: str, now: int) -> None:
        self.t.put_item(Item={**self._key(sub, "FILL"), "job": job, "state": "running", "rounds": 1, "chunks": 0,
                              "startedAt": now, "updatedAt": now})

    def fill_get(self, sub: str) -> dict:
        item = _plain(self._get(sub, "FILL"))
        item.pop("PK", None)
        item.pop("SK", None)
        return item

    def fill_update(self, sub: str, job: str, fields: dict) -> bool:
        sets = ", ".join(f"#{k} = :v{i}" for i, k in enumerate(fields))
        values = {f":v{i}": v for i, v in enumerate(fields.values())}
        try:
            self._update(sub, "FILL", "SET " + sets, {**values, ":job": job}, "#job = :job")
            return True
        except Conflict:
            return False

    def get_binders(self, sub: str) -> Optional[str]:
        item = self._get(sub, "BINDERS")
        return str(item["data"]) if item else None

    def put_binders(self, sub: str, text: str, now: int) -> None:
        self.t.put_item(Item={**self._key(sub, "BINDERS"), "data": text, "updatedAt": now})

    def get_picks(self, sub: str) -> Optional[str]:
        item = self._get(sub, "PICKS")
        return str(item["data"]) if item else None

    def put_picks(self, sub: str, text: str, now: int) -> None:
        self.t.put_item(Item={**self._key(sub, "PICKS"), "data": text, "updatedAt": now})

    # ---- trades: one copy under each person, written together (trades.py) ----
    def trade_list(self, sub: str) -> List[tuple]:
        out, kw = [], {"KeyConditionExpression": Key("PK").eq(f"USER#{sub}") & Key("SK").begins_with("TRADE#"), "ConsistentRead": True}
        while True:
            page = self.t.query(**kw)
            out += [(json.loads(str(it["data"])), int(it["version"])) for it in page.get("Items", [])]
            if "LastEvaluatedKey" not in page:
                return out
            kw["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def trade_get(self, sub: str, trade_id: str) -> Optional[tuple]:
        it = self._get(sub, f"TRADE#{trade_id}")
        return (json.loads(str(it["data"])), int(it["version"])) if it else None

    def trade_save(self, subs: tuple, trade_id: str, data: dict, version: int, expect: Optional[int]) -> None:
        """Both copies in one transaction, each conditional on the version read (or on not existing yet).

        Plain Python values: this is the Table resource's client, which converts every request to DynamoDB's typed form
        itself (boto3 dynamodb/transform.py), transactions included. Already-typed values ({"S": ...}) would be wrapped
        again, the key would become a map, and DynamoDB would cancel the whole transaction."""
        text = json.dumps(data, separators=(",", ":"))
        items = []
        for sub in subs:
            put = {"TableName": self.t.name,
                   "Item": {"PK": f"USER#{sub}", "SK": f"TRADE#{trade_id}", "data": text, "version": version,
                            "status": str(data.get("status", "")), "updatedAt": int(data.get("updatedAt") or 0)}}
            if expect is None:
                put["ConditionExpression"] = "attribute_not_exists(PK)"
            else:
                put.update(ConditionExpression="#v = :v", ExpressionAttributeNames={"#v": "version"}, ExpressionAttributeValues={":v": expect})
            items.append({"Put": put})
        try:
            self.t.meta.client.transact_write_items(TransactItems=items)
        except ClientError as e:
            # Only a lost race is a Conflict; anything else (a bad request, throttling) is a real error, logged with its reasons.
            reasons = [str((r or {}).get("Code") or "None") for r in e.response.get("CancellationReasons") or ()]
            if _code(e) == "TransactionCanceledException" and reasons and all(r in ("None", "ConditionalCheckFailed", "TransactionConflict") for r in reasons):
                raise Conflict(trade_id) from None
            print(f"trade_save {trade_id}: {_code(e)} {reasons}")
            raise


MISSING = ("NoSuchKey", "404", "NotFound")
MIN_BOTOCORE = (1, 36)   # PutObject IfMatch / IfNoneMatch (conditional writes)


def _check_botocore(version: str = botocore.__version__) -> None:
    if tuple(int(x) for x in version.split(".")[:2]) < MIN_BOTOCORE:
        raise RuntimeError(f"botocore {version} is too old for conditional S3 writes; bundle boto3>=1.36 in hosted/pyproject.toml")


class S3Objects:
    def __init__(self, bucket: str):
        _check_botocore()
        self.bucket = bucket
        self.s3 = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))

    # A missing key is a 404 only with s3:ListBucket on the bucket; without it S3 answers 403, which is
    # raised like any other error (sst.config.ts grants ListBucket to both functions).
    def get(self, key: str) -> Optional[Blob]:
        try:
            r = self.s3.get_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if _code(e) in MISSING:
                return None
            raise
        return Blob(r["Body"].read(), r["ETag"], r["LastModified"].timestamp())

    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if _code(e) in MISSING:
                return False
            raise
        return True

    def put(self, key: str, data: bytes, content_type: str, if_match: Optional[str] = None, if_absent: bool = False) -> str:
        kw = {"Bucket": self.bucket, "Key": key, "Body": data, "ContentType": content_type, "CacheControl": "no-store"}
        if if_match:
            kw["IfMatch"] = if_match
        if if_absent:
            kw["IfNoneMatch"] = "*"
        try:
            return self.s3.put_object(**kw)["ETag"]
        except ClientError as e:
            if _code(e) in ("PreconditionFailed", "ConditionalRequestConflict"):
                raise Conflict(key) from None
            raise

    def keys(self, prefix: str) -> List[str]:
        out = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            out += [o["Key"] for o in page.get("Contents", [])]
        return out

    def presign(self, key: str, seconds: int) -> str:
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=seconds)


class CognitoDirectory:
    def __init__(self, pool_id: str):
        self.pool, self.c = pool_id, boto3.client("cognito-idp")

    @staticmethod
    def _user(u: dict, groups: List[str]) -> dict:
        attrs = {a["Name"]: a["Value"] for a in u.get("Attributes", u.get("UserAttributes", []))}
        created = u.get("UserCreateDate")
        return {"username": u["Username"], "sub": attrs.get("sub", u["Username"]), "email": attrs.get("email", ""),
                "name": attrs.get("name") or attrs.get("preferred_username") or "",
                "status": u.get("UserStatus", ""), "enabled": bool(u.get("Enabled", True)), "groups": sorted(groups),
                "created": created.isoformat() if created else None}

    def list_users(self) -> List[dict]:
        members = {}
        for g in (ADMIN, USER):
            for page in self.c.get_paginator("list_users_in_group").paginate(UserPoolId=self.pool, GroupName=g):
                for u in page.get("Users", []):
                    members.setdefault(u["Username"], []).append(g)
        users = []
        for page in self.c.get_paginator("list_users").paginate(UserPoolId=self.pool):
            users += [self._user(u, members.get(u["Username"], [])) for u in page.get("Users", [])]
        return users

    def get_user(self, username: str) -> Optional[dict]:
        try:
            u = self.c.admin_get_user(UserPoolId=self.pool, Username=username)
        except ClientError as e:
            if _code(e) == "UserNotFoundException":
                return None
            raise
        groups = [g["GroupName"] for g in self.c.admin_list_groups_for_user(UserPoolId=self.pool, Username=username).get("Groups", [])]
        return self._user(u, groups)

    def disable(self, username: str) -> None:
        self.c.admin_disable_user(UserPoolId=self.pool, Username=username)
        self.c.admin_user_global_sign_out(UserPoolId=self.pool, Username=username)   # revokes refresh tokens

    def enable(self, username: str) -> None:
        self.c.admin_enable_user(UserPoolId=self.pool, Username=username)


class LambdaInvoker:
    def __init__(self, function_name: str):
        self.name, self.c = function_name, boto3.client("lambda")

    def invoke(self, payload: dict) -> None:
        self.c.invoke(FunctionName=self.name, InvocationType="Event", Payload=json.dumps(payload).encode())


class SecretsManager:
    def __init__(self):
        self.c = boto3.client("secretsmanager")

    def get(self, arn: str) -> Optional[str]:
        if not arn:
            return None
        try:
            return (self.c.get_secret_value(SecretId=arn).get("SecretString") or "").strip() or None
        except ClientError as e:
            if _code(e) == "ResourceNotFoundException":   # no value set yet
                return None
            raise
