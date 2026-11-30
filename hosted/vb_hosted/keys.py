"""Object keys in the data bucket. The sub comes from the verified token only, never from a request."""
import re

SUB = re.compile(r"^[A-Za-z0-9-]{1,64}$")
SHARED_CACHE = "shared/build-cache.tar.gz"
SHARED_IDS = "shared/tcgplayer_ids.json"


def _check(sub: str) -> str:
    if not SUB.match(sub):
        raise ValueError("bad user id")
    return sub


def collection(sub: str) -> str:
    return f"users/{_check(sub)}/collection.csv"


def view(sub: str) -> str:
    return f"users/{_check(sub)}/binder-data.js"


def history(sub: str) -> str:
    return f"users/{_check(sub)}/history/"


def images(sub: str) -> str:
    return f"users/{_check(sub)}/images.json"


def upload(sub: str, stamp: str) -> str:
    return f"uploads/{_check(sub)}/{stamp}.csv"
