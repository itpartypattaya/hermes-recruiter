"""Child process of test_two_processes: one client of the shared token file asks hh /me.

argv: RECRUITER_HOME, base URL of the fake hh. Prints the employer id; exit 1 with the error otherwise.
"""
import asyncio
import sys

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig

home, base = sys.argv[1], sys.argv[2]
C.HH_BASE = base       # the fake hh of the test instead of api.hh.ru
cfg = HHConfig.from_settings({"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret",
                              "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}, home)
try:
    me = asyncio.run(C.HHClient(cfg).me())
except Exception as exc:  # noqa: BLE001 — the test prints whatever went wrong in the child
    print(f"{type(exc).__name__}: {exc}")
    sys.exit(1)
print(me["employer"]["id"])
