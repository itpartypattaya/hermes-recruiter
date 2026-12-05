"""SuperJob API 2.0, read only, with the employer's own app (RECRUITER_SJ_CLIENT_ID / _SECRET / _REDIRECT_URI).

Sources of each format (none checked on a live account): the code flow — `https://www.superjob.ru/authorize/`,
the code swapped by POST `/2.0/oauth2/access_token/`, the refresh by GET `/2.0/oauth2/refresh_token/` (API docs 2.20;
the refresh also in the 1C integration); `X-Api-App-Id` is the app's secret key (1C); `user/current/`,
`hr/vacancies/?status=all_not_archive&id_user=` (all but archived, the rejected included — the vacancies of this
user, not of the whole company), `resumes/received/{id}/` and `resumes/{id}/` (1C, docs); lists come as
{objects, total, more} (docs). A list without `objects` is a format error, never «no responses».

Tokens live in RECRUITER_HOME/sj_tokens.json (0600) with their expiry; a refresh runs under an inter-process lock
and keeps the old pair when SuperJob refuses. The refresh URL carries the refresh token and the app secret, so no
URL is ever put into an error or a log.
"""
from __future__ import annotations

import json
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from recruiter.core.home import load_settings, recruiter_home, write_private
from recruiter.core.locking import FileLock

API = "https://api.superjob.ru/2.0"
AUTHORIZE = "https://www.superjob.ru/authorize/"
TIMEOUT_S = 30
REFRESH_MARGIN_S = 300
PER_PAGE = 50
CONTACT_FIELDS = ("phone1", "phone2", "phone", "phones", "email", "contacts", "contact", "skype", "icq", "photo",
                  "photo_sizes", "address", "messengers", "social_links")
NAME_FIELDS = ("firstname", "lastname", "middlename")


class SJError(RuntimeError):
    """SuperJob refused or answered something unusable; the text is safe to show (no URL, no token)."""


class SJAuthError(SJError):
    """Not signed in, or the sign-in is lost: `recruiter auth superjob url`."""


@dataclass(frozen=True)
class SJConfig:
    home: Path
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""

    @classmethod
    def load(cls, home: Path | None = None) -> "SJConfig":
        home = home or recruiter_home()
        s = load_settings(home)
        return cls(Path(home), s.get("RECRUITER_SJ_CLIENT_ID", ""), s.get("RECRUITER_SJ_CLIENT_SECRET", ""),
                   s.get("RECRUITER_SJ_REDIRECT_URI", ""))

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.redirect_uri)

    @property
    def tokens_file(self) -> Path:
        return self.home / "sj_tokens.json"

    @property
    def lock_file(self) -> Path:
        return self.home / "sj_tokens.json.lock"


def authorize_url(cfg: SJConfig) -> str:
    return AUTHORIZE + "?" + urllib.parse.urlencode({"client_id": cfg.client_id, "redirect_uri": cfg.redirect_uri})


def read_tokens(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("access_token") else None


def save_tokens(path: Path, answer: dict, now: float) -> dict:
    pair = {"access_token": str(answer["access_token"]), "refresh_token": str(answer.get("refresh_token") or ""),
            "expires_at": now + float(answer.get("expires_in") or 0)}
    write_private(Path(path), json.dumps(pair))
    return pair


def _reason(status: int, body) -> str:
    """A short safe reason: the HTTP status and SuperJob's error code, never its message text."""
    err = body.get("error") if isinstance(body, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    return f"SuperJob answered {status}" + (f" (code {code})" if isinstance(code, int) else "")


class SJClient:
    """`async with SJClient(cfg) as sj: await sj.vacancies()` — read only."""

    def __init__(self, cfg: SJConfig, session_factory=None, clock=time.time):
        self.cfg, self.clock = cfg, clock
        self._factory = session_factory
        self._session = None

    async def __aenter__(self):
        if self._factory is None:
            import aiohttp
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S))
        else:
            self._session = self._factory()
        return self

    async def __aexit__(self, *exc):
        await self._session.close()

    async def _send(self, method: str, url: str, headers: dict, params=None, data=None) -> tuple[int, object]:
        try:
            async with self._session.request(method, url, headers=headers, params=params, data=data,
                                             allow_redirects=False) as resp:
                raw = await resp.read()
                status = resp.status
        except Exception as exc:
            if isinstance(exc, (OSError, TimeoutError)) or type(exc).__module__.startswith("aiohttp"):
                raise SJError(f"SuperJob could not be reached ({type(exc).__name__})") from None
            raise
        try:
            return status, json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return status, None

    def _app(self) -> dict:
        return {"X-Api-App-Id": self.cfg.client_secret}

    async def exchange(self, code: str) -> dict:
        """The code from the browser → tokens, saved (POST, so nothing secret sits in a URL)."""
        status, body = await self._send("POST", f"{API}/oauth2/access_token/", self._app(), data={
            "code": code, "redirect_uri": self.cfg.redirect_uri, "client_id": self.cfg.client_id,
            "client_secret": self.cfg.client_secret})
        if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
            raise SJAuthError(_reason(status, body) + ": the code was not accepted — sign in again")
        async with FileLock(self.cfg.lock_file, timeout=60):
            return save_tokens(self.cfg.tokens_file, body, self.clock())

    async def _refresh(self, stale: dict) -> dict:
        async with FileLock(self.cfg.lock_file, timeout=60):
            current = read_tokens(self.cfg.tokens_file)
            if current and current["access_token"] != stale["access_token"]:
                return current                           # another process refreshed meanwhile
            if not stale.get("refresh_token"):
                raise SJAuthError("SuperJob sign-in expired: `recruiter auth superjob url`")
            status, body = await self._send("GET", f"{API}/oauth2/refresh_token/", self._app(), params={
                "refresh_token": stale["refresh_token"], "client_id": self.cfg.client_id,
                "client_secret": self.cfg.client_secret})
            if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
                raise SJAuthError(_reason(status, body) + ": the sign-in could not be renewed — sign in again "
                                  "(`recruiter auth superjob url`); the old tokens are kept")
            return save_tokens(self.cfg.tokens_file, body, self.clock())

    async def get(self, path: str, params: dict | None = None) -> dict:
        if not self.cfg.configured:
            raise SJAuthError("SuperJob is not set up: RECRUITER_SJ_CLIENT_ID, RECRUITER_SJ_CLIENT_SECRET, "
                              "RECRUITER_SJ_REDIRECT_URI — see docs/setup/superjob.md")
        tokens = read_tokens(self.cfg.tokens_file)
        if tokens is None:
            raise SJAuthError("not signed in to SuperJob: `recruiter auth superjob url`")
        if tokens.get("expires_at") and tokens["expires_at"] - self.clock() < REFRESH_MARGIN_S:
            tokens = await self._refresh(tokens)
        for attempt in (0, 1):
            headers = {**self._app(), "Authorization": f"Bearer {tokens['access_token']}"}
            status, body = await self._send("GET", f"{API}/{path}", headers, params=params)
            if status == 401 and attempt == 0:
                tokens = await self._refresh(tokens)
                continue
            if status != 200:
                raise SJError(_reason(status, body))
            if not isinstance(body, dict):
                raise SJError("SuperJob's answer is not an object: the format is not the one this adapter knows")
            return body
        raise AssertionError("unreachable")

    async def me(self) -> dict:
        return await self.get("user/current/")

    async def vacancies(self, page: int = 0) -> dict:
        me = await self.me()
        if not me.get("id"):
            raise SJError("user/current/ gave no id: the format is not the one this adapter knows")
        return listing(await self.get("hr/vacancies/", {"status": "all_not_archive", "id_user": me["id"],
                                                        "page": int(page), "count": PER_PAGE}), vacancy)

    async def responses(self, vacancy_id: str, page: int = 0) -> dict:
        return listing(await self.get(f"resumes/received/{int(vacancy_id)}/", {"page": int(page), "count": PER_PAGE}),
                       response)

    async def resume(self, resume_id: str) -> dict:
        return resume(await self.get(f"resumes/{int(resume_id)}/"))


# ── what is shown: no contacts ───────────────────────────────────────────────

def listing(body: dict, shape) -> dict:
    objects = body.get("objects")
    if not isinstance(objects, list):
        raise SJError("SuperJob's list has no «objects»: the format is not the one this adapter knows")
    more = body.get("more")
    return {"items": [shape(o) for o in objects if isinstance(o, dict)], "total": body.get("total"),
            "more": more if isinstance(more, bool) else None,
            "complete": None if not isinstance(more, bool) else not more}


def resume(r: dict) -> dict:
    """A resume without its contacts and photo; the name stays (the recruiter sees it on SuperJob too)."""
    return {k: v for k, v in r.items() if k not in CONTACT_FIELDS}


def response(o: dict) -> dict:
    events = o.get("events") if isinstance(o.get("events"), list) else []
    first = events[0] if events and isinstance(events[0], dict) else {}
    letter = o.get("cover_letter")
    if isinstance(letter, list):
        letter = "\n".join(str(x) for x in letter if x)
    nested = o.get("resume") if isinstance(o.get("resume"), dict) else {}
    when = first.get("date_event")
    return {"resume_id": nested.get("id"), "candidate": " ".join(str(nested.get(k)) for k in ("lastname", "firstname")
                                                                 if nested.get(k)) or None,
            "title": nested.get("profession"), "town": (nested.get("town") or {}).get("title")
            if isinstance(nested.get("town"), dict) else None,
            "responded_at": time.strftime("%Y-%m-%d", time.gmtime(when)) if isinstance(when, int) else None,
            "cover_letter": letter if isinstance(letter, str) else None}


def vacancy(v: dict) -> dict:
    return {"id": v.get("id"), "profession": v.get("profession"), "payment_from": v.get("payment_from"),
            "payment_to": v.get("payment_to"), "currency": v.get("currency"),
            "town": (v.get("town") or {}).get("title") if isinstance(v.get("town"), dict) else None,
            "published": v.get("date_published"), "is_archive": v.get("is_archive"), "link": v.get("link")}
