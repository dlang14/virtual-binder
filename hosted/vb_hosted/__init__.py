"""Hosted Virtual Binder: the API and page-build Lambdas behind the website (see docs/hosting.md).

The Lambdas reuse the local app's code as it is: scripts/manage (search, add, edit, remove), scripts/pricing and
scripts/build.py. SST copies scripts/ into each function package; this finds it there or in the repo.
"""
import os
import sys


def _scripts_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = (os.environ.get("VB_SCRIPTS_DIR"), os.path.join(os.environ.get("LAMBDA_TASK_ROOT", "/var/task"), "scripts"),
                  os.path.join(here, "..", "scripts"), os.path.join(here, "..", "..", "scripts"))
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "build.py")):
            return os.path.abspath(c)
    raise RuntimeError("scripts/ (build.py and its packages) is not in the function package")


SCRIPTS = _scripts_dir()
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
