"""hh.ru settings, the token file and plain (synchronous) calls for `auth` and the token watch.

The token file is shared by several processes (MCP servers of different harnesses, the watch, `auth`),
so it is written through core.home.write_private (own temp file per process, mode 0600, atomic
replace) and rotated only under the inter-process lock (core.locking). Only error codes of a safe shape
from hh answers ever reach the output: free text of the server is never forwarded.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from recruiter.core.home import load_settings, recruiter_home, write_private

API = "https://api.hh.ru"
AUTHORIZE_URL = "https://hh.ru/oauth/authorize"
REQUIRED = ("HH_CLIENT_ID", "HH_CLIENT_SECRET", "HH_USER_AGENT")
# hh codes and short phrases ("token deactivated", "bad_authorization") and names of network exceptions;
# anything with digits or capitals (which is what hh tokens and secrets look like) is dropped whole
_SAFE = re.compile(r"^(?:[a-z][a-z _.-]{0,39}|[A-Za-z]+Error)$")


@dataclass(frozen=True)
class HHConfig:
    home: Path
    client_id: str = ""
    client_secret: str = ""
    user_agent: str = ""
    employer_id: str = ""          # optional: when set, the signed-in account must be this employer
    redirect_uri: str = ""         # optional: the redirect URI registered for the app on dev.hh.ru
    repair_note: str = ""          # optional: an extra line for the "access lost" alert (who to ask, where)
    vacancy_writes: bool = False   # vacancy drafts and publication on hh; off in v0.1
    full_resume: bool = False      # hh_resume gives personal data too, and hh_resume_pdf works; the owner's choice

    @classmethod
    def load(cls, home: Path | None = None) -> "HHConfig":
        home = home or recruiter_home()
        return cls.from_settings(load_settings(home), home)

    @classmethod
    def from_settings(cls, s: dict, home: Path) -> "HHConfig":
        return cls(home=Path(home), client_id=s.get("HH_CLIENT_ID", ""), client_secret=s.get("HH_CLIENT_SECRET", ""),
                   user_agent=s.get("HH_USER_AGENT", ""), employer_id=s.get("HH_EMPLOYER_ID", ""),
                   redirect_uri=s.get("HH_REDIRECT_URI", ""), repair_note=s.get("RECRUITER_HH_REPAIR_NOTE", ""),
                   vacancy_writes=s.get("RECRUITER_HH_VACANCY_WRITES", "") == "1",
                   full_resume=s.get("RECRUITER_HH_FULL_RESUME", "") == "1")

    @property
    def tokens_file(self) -> Path:
        return self.home / "hh_tokens.json"

    @property
    def lock_file(self) -> Path:
        return self.home / "hh_tokens.json.lock"

    def missing(self) -> list[str]:
        values = {"HH_CLIENT_ID": self.client_id, "HH_CLIENT_SECRET": self.client_secret,
                  "HH_USER_AGENT": self.user_agent}
        return [k for k in REQUIRED if not values[k]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would repeat the Authorization header to wherever a redirect points: hh answers directly or not at all."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def call(req: urllib.request.Request) -> tuple[int | None, dict]:
    """(HTTP status or None on a network failure, body). Never raises. Redirects come back as their 3xx status."""
    try:
        with _OPENER.open(req, timeout=20) as r:
            body = json.loads(r.read() or b"{}")
            return r.status, body if isinstance(body, dict) else {}
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        return e.code, body if isinstance(body, dict) else {}
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, {"error": type(getattr(e, "reason", e)).__name__}


def get_me(cfg: HHConfig, access: str) -> tuple[int | None, dict]:
    return call(urllib.request.Request(
        f"{API}/me", headers={"Authorization": f"Bearer {access}", "HH-User-Agent": cfg.user_agent}))


def post_token(cfg: HHConfig, form: dict) -> tuple[int | None, dict]:
    form = {**form, "client_id": cfg.client_id, "client_secret": cfg.client_secret}
    return call(urllib.request.Request(
        f"{API}/token", data=urllib.parse.urlencode(form).encode(),
        headers={"HH-User-Agent": cfg.user_agent}, method="POST"))


def why(body: dict) -> str:
    """A short reason from an hh answer: only code fields and only of a safe shape."""
    parts = [body.get("error"), body.get("error_description"), body.get("oauth_error")]
    parts += [e.get("value") for e in (body.get("errors") or []) if isinstance(e, dict)]
    safe = [str(p) for p in parts if p and _SAFE.match(str(p))]
    return ": ".join(dict.fromkeys(safe)) or "без описания"


def code(value) -> str:
    """A field name or reason from an hh answer if it has the shape of a code, else «?»: hh's free text stays out."""
    text = str(value if value is not None else "")
    return text if _SAFE.match(text) else "?"


def read_tokens(path: Path) -> tuple[str, str] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return (data["access_token"], data.get("refresh_token", "")) if data.get("access_token") else None
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return None


def save_tokens(path: Path, access: str, refresh: str) -> None:
    write_private(Path(path), json.dumps({"access_token": access, "refresh_token": refresh}))


def authorize_url(cfg: HHConfig, redirect_uri: str = "") -> str:
    query = {"response_type": "code", "client_id": cfg.client_id}
    if redirect_uri or cfg.redirect_uri:
        query["redirect_uri"] = redirect_uri or cfg.redirect_uri
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query)}"
