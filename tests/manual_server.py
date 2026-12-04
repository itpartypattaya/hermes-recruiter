"""The real MCP server over stdio, with a fake hh inside: for clicking the confirmation by hand in a client.

No hh keys, no network. Register it in a client as a stdio server:
    <python with hermes-recruiter installed> <repo>/tests/manual_server.py
RECRUITER_HOME (default: <repo>/.manual) gets a fake token file; RECRUITER_MCP_CONFIRM_CLIENTS is read from
RECRUITER_HOME/.env like in the real server. Every write that reaches the fake hh is appended to
RECRUITER_HOME/sent.log, so the person checking sees whether a click sent anything.

Synthetic data only: response 4000000001 (chat, can be messaged), 4000000002 (no chat), 4000000003 (hh blocks it).
"""
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from recruiter.boards.hh.oauth import HHConfig  # noqa: E402
from recruiter.core.home import load_settings  # noqa: E402
from recruiter.mcp.approval import SETTING, parse_clients  # noqa: E402
from recruiter.mcp.server import build_server  # noqa: E402
from recruiter.service import RecruiterService  # noqa: E402
from tests._fakehh import FakeHH, fake_aiohttp  # noqa: E402

SETTINGS = {"HH_CLIENT_ID": "manual", "HH_CLIENT_SECRET": "manual", "HH_USER_AGENT": "hermes-recruiter-manual/0 (dev@example.com)"}


def main() -> None:
    home = Path(os.environ.get("RECRUITER_HOME") or REPO / ".manual")
    home.mkdir(parents=True, exist_ok=True)
    (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
    log = home / "sent.log"
    hh = FakeHH()
    real_handle = hh.handle

    def handle(method, url, headers, params=None, json_body=None, data=None):
        status, body = real_handle(method, url, headers, params, json_body, data)
        if method in ("POST", "PUT", "DELETE"):
            with log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%H:%M:%S"), "method": method, "url": url, "status": status,
                                    "body": json_body}, ensure_ascii=False) + "\n")
        return status, body

    hh.handle = handle
    sys.modules["aiohttp"] = fake_aiohttp(hh)
    cfg = HHConfig.from_settings(SETTINGS, home)
    clients = parse_clients(load_settings(home).get(SETTING, ""))
    print(f"manual server: home {home}, writes enabled for {sorted(clients) or 'nobody'}", file=sys.stderr)
    build_server(RecruiterService(cfg), clients).run("stdio")


if __name__ == "__main__":
    main()
