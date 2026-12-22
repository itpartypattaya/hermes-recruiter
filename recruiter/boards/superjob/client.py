"""SuperJob API 2.0, read only, with the employer's own app (RECRUITER_SJ_CLIENT_ID / _SECRET / _REDIRECT_URI).

Every format below is from SuperJob's API documentation 2.20 — the job seeker's page `https://api.superjob.ru/` for
sign-in, tokens, errors, limits and lists, the employer's page `https://api.superjob.ru/client/` for vacancies,
responses and resumes (read from the Web Archive copies of 21.05.2026 and 07.08.2026); none is checked on a live
account yet. The code flow: `https://www.superjob.ru/authorize/`, the code swapped by POST `oauth2/access_token/`,
the refresh by GET `oauth2/refresh_token/`; `X-Api-App-Id` is the app's secret key. Reads: `user/current/`,
`hr/vacancies/?status=all_not_archive` (the signed-in user's own vacancies, all but archived, the rejected
included), `resumes/received/{id}/` and `resumes/{id}/`. Lists come as {objects, total, more}, at most 500 items
of a list in all; a list without `objects` is a format error, never «no responses».

Tokens live in RECRUITER_HOME/sj_tokens.json (0600) with their expiry; a refresh runs under an inter-process lock
and keeps the old pair when SuperJob refuses. The refresh URL carries the refresh token and the app secret, so no
URL is ever put into an error or a log.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from recruiter.core.home import load_settings, recruiter_home, write_private
from recruiter.core.locking import FileLock
from recruiter.cv import contacts as C

API = "https://api.superjob.ru/2.0"
AUTHORIZE = "https://www.superjob.ru/authorize/"
TIMEOUT_S = 30
REFRESH_MARGIN_S = 300
PER_PAGE = 50
DAY_S = 86_400
# «Максимальное количество сущностей, выдаваемых API равно 500»: with 50 a page, pages 0–9
MAX_ITEMS = 500
# over 120 requests a minute from one IP: «Ограничения API» names 503, the table of error codes 429 — both mean «wait»
LIMITED = (429, 503)
LIMIT_PAUSE_S = 10
LIMIT_HINT = (": too many requests — SuperJob allows 120 a minute from one IP address; wait a minute and try "
              "again")
# resumes/received: «type 10 — присланные соискателем»; in `events` the same 10 is «прислано Соискателем»
SENT_BY_CANDIDATE = 10
# resumes/received gives «the last 3 months» by default; the adapter asks for this window explicitly and names it
WINDOW_DAYS = 90
# a field whose name says it holds a contact or a photo, under any spelling: phone1, email, other_contacts,
# socialProfiles, photo_sizes, messengers…
CONTACT_FIELD = re.compile(r"(?i)phone|mail|contact|skype|icq|photo|address|messenger|social|telegram|whatsapp|viber")
# «contacts_bought» — «куплены ли (или доступны согласно тарифу) контакты резюме»: a yes/no, kept when it is one
KEPT_FLAGS = frozenset({"contacts_bought"})
# SuperJob's own string codes («invalid_token», «token_not_found», «client_blocked»): safe to show, unlike the texts
SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,40}")


class SJError(RuntimeError):
    """SuperJob refused or answered something unusable; the text is safe to show (no URL, no token)."""


class SJAuthError(SJError):
    """Not signed in, or the sign-in is lost: `recruiter auth superjob url`."""


class SJLimited(SJError):
    """Over SuperJob's limit of requests: wait a minute."""


class SJNotEmployer(SJAuthError):
    """The sign-in is a job seeker's: not saved. `me` — their user/current/."""

    def __init__(self, me: dict):
        super().__init__("signed in as a job seeker, not as an employer: nothing saved")
        self.me = me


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
    if not (isinstance(data, dict) and data.get("access_token")):
        return None
    exp = data.get("expires_at")
    if not (isinstance(exp, (int, float)) and not isinstance(exp, bool)):
        data = {**data, "expires_at": None}
    return data


def save_tokens(path: Path, answer: dict, now: float, fallback_refresh: str = "") -> dict:
    """The expiry is `expires_in` seconds from now; without a usable one, `ttl` — «время, до которого действителен
    Access Token», a unixtime — when it lies ahead. `expires_in` goes first: it does not hang on this machine's clock
    agreeing with SuperJob's (the docs agree on what both fields are, not on the lifetime: 3600 s, 7 or 31 days).
    With neither, the pair has no expiry and is renewed when SuperJob says the token expired (410) or is invalid."""
    def number(value):
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    lifetime, until = number(answer.get("expires_in")), number(answer.get("ttl"))
    expires_at = now + lifetime if lifetime and lifetime > 0 else until if until and until > now else None
    pair = {"access_token": str(answer["access_token"]),
            "refresh_token": str(answer.get("refresh_token") or fallback_refresh or ""),
            "expires_at": expires_at}
    write_private(Path(path), json.dumps(pair))
    return pair


def _codes(body, oauth: str = "") -> list[str]:
    """SuperJob's string codes in an error: the `X-Oauth-Error` header and `error.error` of a sign-in error (the docs
    give both), `error.errors[].reason` of a block."""
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    more = err.get("errors") if isinstance(err.get("errors"), list) else []
    names = [oauth, err.get("error")] + [e.get("reason") for e in more if isinstance(e, dict)]
    return list(dict.fromkeys(n for n in names if isinstance(n, str) and SAFE_CODE.fullmatch(n)))


def _reason(status: int, body, oauth: str = "") -> str:
    """A short safe reason: the HTTP status, SuperJob's error code and string codes, never its message text."""
    err = body.get("error") if isinstance(body, dict) else None
    code = err.get("code") if isinstance(err, dict) else None
    parts = ([f"code {code}"] if isinstance(code, int) and not isinstance(code, bool) else []) + _codes(body, oauth)
    return f"SuperJob answered {status}" + (f" ({', '.join(parts)})" if parts else "")


def employer(me: dict) -> bool | None:
    """user/current/ says it in `hr` (bool) on both pages of the docs; 1C reads «is_hr», kept as a fallback.
    None — SuperJob did not say."""
    role = me.get("hr", me.get("is_hr"))
    return role if isinstance(role, bool) else None


def _day(text: str, name: str) -> int:
    """`2026-01-31` → the unixtime of that day's start, UTC."""
    try:
        return calendar.timegm(time.strptime(str(text).strip(), "%Y-%m-%d"))
    except ValueError:
        raise SJError(f"{name} must be a date like 2026-01-31") from None


def _date(moment: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(moment))


def _pos_int(value, name: str) -> int:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise SJError(f"{name} must be a positive whole number")       # int(12.7) would be another resume, 12
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise SJError(f"{name} must be a positive whole number") from None
    if num <= 0:
        raise SJError(f"{name} must be a positive whole number")
    return num


def _page(page: int, rest: str) -> int:
    page = int(page)
    if page < 0:
        raise SJError("page starts at 0")
    if page * PER_PAGE >= MAX_ITEMS:
        raise SJError(f"SuperJob gives no more than {MAX_ITEMS} items of a list ({MAX_ITEMS // PER_PAGE} pages of "
                      f"{PER_PAGE}): page {page} cannot be read{rest}")
    return page


class SJClient:
    """`async with SJClient(cfg) as sj: await sj.vacancies()` — read only."""

    def __init__(self, cfg: SJConfig, session_factory=None, clock=time.time, sleep=asyncio.sleep):
        self.cfg, self.clock, self.sleep = cfg, clock, sleep
        self._factory = session_factory
        self._session = None

    def _new_session(self):
        if self._factory is None:
            import aiohttp
            return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S))
        return self._factory()

    async def __aenter__(self):
        self._session = self._new_session()
        return self

    async def __aexit__(self, *exc):
        await self._session.close()

    async def _send(self, method: str, url: str, headers: dict, params=None, data=None,
                    session=None) -> tuple[int, object, str]:
        """→ the status, the JSON body (None when it is not JSON) and the `X-Oauth-Error` header ("" without one)."""
        sess = self._session if session is None else session
        try:
            async with sess.request(method, url, headers=headers, params=params, data=data,
                                    allow_redirects=False) as resp:
                raw = await resp.read()
                status = resp.status
                oauth = str((resp.headers or {}).get("X-Oauth-Error") or "")
        except Exception as exc:
            if isinstance(exc, (OSError, TimeoutError)) or type(exc).__module__.startswith("aiohttp"):
                raise SJError(f"SuperJob could not be reached ({type(exc).__name__})") from None
            raise
        try:
            return status, json.loads(raw.decode("utf-8")) if raw else {}, oauth
        except ValueError:
            return status, None, oauth

    def _app(self) -> dict:
        return {"X-Api-App-Id": self.cfg.client_secret}

    async def exchange(self, code: str) -> dict:
        """The code from the browser → tokens (POST, so nothing secret sits in a URL) → user/current/ as the new
        token sees it, returned. The tokens are saved only after that, and not for a job seeker (SJNotEmployer): an
        earlier sign-in stays as it was when the new one is refused or cannot be checked."""
        status, body, oauth = await self._send("POST", f"{API}/oauth2/access_token/", self._app(), data={
            "code": code, "redirect_uri": self.cfg.redirect_uri, "client_id": self.cfg.client_id,
            "client_secret": self.cfg.client_secret})
        if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
            raise SJAuthError(_reason(status, body, oauth) + ": the code was not accepted — sign in again")
        status, me, oauth = await self._send("GET", f"{API}/user/current/", {
            **self._app(), "Authorization": f"Bearer {body['access_token']}"})
        if status != 200 or not isinstance(me, dict):
            raise SJAuthError(_reason(status, me, oauth) + ": the new sign-in could not be checked, nothing saved "
                              "— sign in again")
        if employer(me) is False:
            raise SJNotEmployer(me)
        async with FileLock(self.cfg.lock_file, timeout=60):
            save_tokens(self.cfg.tokens_file, body, self.clock())
        return me

    async def _rotate(self, stale: dict) -> dict:
        async with FileLock(self.cfg.lock_file, timeout=60):
            current = read_tokens(self.cfg.tokens_file)
            if current and current["access_token"] != stale["access_token"]:
                return current                           # another process refreshed meanwhile
            if not stale.get("refresh_token"):
                raise SJAuthError("SuperJob sign-in expired: `recruiter auth superjob url`")
            sess = self._new_session()
            try:
                status, body, oauth = await self._send("GET", f"{API}/oauth2/refresh_token/", self._app(), params={
                    "refresh_token": stale["refresh_token"], "client_id": self.cfg.client_id,
                    "client_secret": self.cfg.client_secret}, session=sess)
            finally:
                await sess.close()
            if status in LIMITED:                        # not a refusal of the sign-in: the old pair stays good
                raise SJLimited(_reason(status, body, oauth) + LIMIT_HINT)
            if status >= 500:
                raise SJError(_reason(status, body, oauth) + ": temporary SuperJob error while renewing sign-in; "
                              "the old tokens are kept")
            if status != 200 or not isinstance(body, dict) or not body.get("access_token"):
                raise SJAuthError(_reason(status, body, oauth) + ": the sign-in could not be renewed — sign in again "
                                  "(`recruiter auth superjob url`); the old tokens are kept")
            return save_tokens(self.cfg.tokens_file, body, self.clock(), fallback_refresh=stale["refresh_token"])

    async def _refresh(self, stale: dict) -> dict:
        task = asyncio.ensure_future(self._rotate(stale))
        task.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        return await asyncio.shield(task)

    async def get(self, path: str, params: dict | None = None) -> dict:
        """One read. The docs' sign-in errors: 410 `invalid_token` — the token expired, renewed once by the refresh
        token as the docs say (a 410 without that code is some other thing gone, not the sign-in); 401 — invalid,
        renewed once too; 404 `token_not_found` — SuperJob does not know the token (revoked): no renewal, sign in
        again. Over the limit (429 or 503) the read waits once and is repeated. So at most three requests: one
        renewal, one pause. A renewal ahead of time that meets the limit is put off: the token is still good."""
        if not self.cfg.configured:
            raise SJAuthError("SuperJob is not set up: RECRUITER_SJ_CLIENT_ID, RECRUITER_SJ_CLIENT_SECRET, "
                              "RECRUITER_SJ_REDIRECT_URI — see docs/setup/superjob.md")
        tokens = read_tokens(self.cfg.tokens_file)
        if tokens is None:
            raise SJAuthError("not signed in to SuperJob: `recruiter auth superjob url`")
        if tokens.get("expires_at") and tokens["expires_at"] - self.clock() < REFRESH_MARGIN_S:
            try:
                tokens = await self._refresh(tokens)
            except SJLimited:
                if tokens["expires_at"] <= self.clock():
                    raise
        renewed = waited = False
        while True:
            headers = {**self._app(), "Authorization": f"Bearer {tokens['access_token']}"}
            status, body, oauth = await self._send("GET", f"{API}/{path}", headers, params=params)
            codes = _codes(body, oauth)
            refused = status == 401 or (status == 410 and "invalid_token" in codes)
            if refused and not renewed:
                tokens, renewed = await self._refresh(tokens), True
                continue
            if status in LIMITED and not waited:
                await self.sleep(LIMIT_PAUSE_S)
                waited = True
                continue
            if refused or (status == 404 and "token_not_found" in codes):
                raise SJAuthError(_reason(status, body, oauth) + ": the SuperJob sign-in is lost — sign in again "
                                  "(`recruiter auth superjob url`)")
            if status in LIMITED:
                raise SJLimited(_reason(status, body, oauth) + LIMIT_HINT)
            if status != 200:
                raise SJError(_reason(status, body, oauth))
            if not isinstance(body, dict):
                raise SJError("SuperJob's answer is not an object: the format is not the one this adapter knows")
            return body

    async def me(self) -> dict:
        return await self.get("user/current/")

    async def vacancies(self, page: int = 0) -> dict:
        """The user's own vacancies: without `id_user` — «для просмотра списка своих вакансий передача этого
        параметра не требуется», and passing it needs the right to see other users' vacancies."""
        page = _page(page, "")
        return listing(await self.get("hr/vacancies/", {"status": "all_not_archive", "page": page,
                                                        "count": PER_PAGE}), vacancy)

    async def responses(self, vacancy_id: str, page: int = 0, since: str | None = None,
                        until: str | None = None) -> dict:
        """Responses the candidates sent (type 10, not resumes found or passed on by colleagues) in a window of whole
        days, UTC, both included: by default from the day WINDOW_DAYS ago till now — SuperJob's own default is «the
        last 3 months», now asked for explicitly and named in the answer, so older responses are not lost without a
        word."""
        rest = ": a narrower window (since / until) splits the list"
        page = _page(page, rest)
        end = _day(until, "until") + DAY_S - 1 if until else int(self.clock())
        start = _day(since, "since") if since else end // DAY_S * DAY_S - WINDOW_DAYS * DAY_S
        if start > end:
            raise SJError("since must not come after until")
        vac = _pos_int(vacancy_id, "vacancy_id")
        out = listing(await self.get(f"resumes/received/{vac}/", {
            "type": SENT_BY_CANDIDATE, "date_event_from": start, "date_event_to": end, "page": page,
            "count": PER_PAGE}), lambda o: response(o, vac), rest)
        out["window"] = {"from": _date(start), "to": _date(end)}
        return out

    async def resume(self, resume_id: str) -> dict:
        return resume(await self.get(f"resumes/{_pos_int(resume_id, 'resume_id')}/"))


# ── what is shown: no contacts ───────────────────────────────────────────────

def listing(body: dict, shape, rest: str = "") -> dict:
    objects = body.get("objects")
    if not isinstance(objects, list) or not all(isinstance(o, dict) for o in objects):
        raise SJError("SuperJob's list has no «objects» or something else in it: the format is not the one this "
                      "adapter knows")
    more, total = body.get("more"), body.get("total")
    out = {"items": [shape(o) for o in objects], "total": total, "more": more if isinstance(more, bool) else None,
           "complete": None if not isinstance(more, bool) else not more}
    if isinstance(total, int) and not isinstance(total, bool) and total > MAX_ITEMS:
        out["complete"] = False
        out["warning"] = (f"SuperJob gives no more than {MAX_ITEMS} items of a list: {total - MAX_ITEMS} of {total} "
                          f"cannot be read{rest}")
    return out


def _without_contacts(value):
    """Fields named for a contact or a photo dropped at any depth, but for a yes/no flag such as «contacts_bought»;
    a contact inside a text cut out."""
    if isinstance(value, str):
        return C.redact(value)[0]
    if isinstance(value, list):
        return [_without_contacts(v) for v in value]
    if isinstance(value, dict):
        return {k: _without_contacts(v) for k, v in value.items()
                if not CONTACT_FIELD.search(str(k)) or (k in KEPT_FLAGS and isinstance(v, bool))}
    return value


RESUME_LINK = re.compile(r"https://(?:www\.)?superjob\.ru/resume/((?:[a-z-]|\d{1,2}(?!\d|-\d))*?)(\d+)\.html")   # no phone in it


def resume(r: dict) -> dict:
    """A resume without its contacts and photo; the name stays (the recruiter sees it on SuperJob too), and so does
    SuperJob's own link to the resume, for the person to open."""
    out = _without_contacts(r)
    link = RESUME_LINK.fullmatch(r["link"]) if isinstance(r.get("link"), str) else None
    if link and link.group(2) == str(r.get("id")):
        out["link"] = r["link"]
    return out


def response(o: dict, vacancy_id: int | None = None) -> dict:
    """responded_at — the candidate's latest sending to this vacancy: an event of type 10 whose `id_vac` is this
    vacancy; only when there is none, one whose `id_vac` is 0 or missing («may be zero»). `events` holds every event of
    the resume — sent, invited, rejected, a letter, moved — in no order the docs name, so neither the first nor the
    last event is the response; of two sendings the later is the one that put the resume in the inbox again. With no
    sending event the date is unknown (None), not guessed."""
    events = o.get("events") if isinstance(o.get("events"), list) else []
    sent = [e for e in events if isinstance(e, dict) and e.get("type") == SENT_BY_CANDIDATE
            and isinstance(e.get("date_event"), int) and not isinstance(e.get("date_event"), bool)]
    sendings = ([e["date_event"] for e in sent if e.get("id_vac") == vacancy_id]
                or [e["date_event"] for e in sent if e.get("id_vac") in (None, 0)])
    letter = o.get("cover_letter")
    if isinstance(letter, list):
        letter = "\n".join(str(x) for x in letter if x)
    letter = C.redact(letter)[0] if isinstance(letter, str) else None
    nested = o.get("resume") if isinstance(o.get("resume"), dict) else {}
    return {"resume_id": nested.get("id"), "candidate": " ".join(str(nested.get(k)) for k in ("lastname", "firstname")
                                                                 if nested.get(k)) or None,
            "title": nested.get("profession"), "town": (nested.get("town") or {}).get("title")
            if isinstance(nested.get("town"), dict) else None,
            "responded_at": _date(max(sendings)) if sendings else None,
            "is_new": o.get("is_new") if isinstance(o.get("is_new"), bool) else None,
            "cover_letter": letter if isinstance(letter, str) else None}


def vacancy(v: dict) -> dict:
    """With SuperJob's counters: `resumes_all` — all responses, `resumes_new` — the new ones."""
    return {"id": v.get("id"), "profession": v.get("profession"), "payment_from": v.get("payment_from"),
            "payment_to": v.get("payment_to"), "currency": v.get("currency"),
            "town": (v.get("town") or {}).get("title") if isinstance(v.get("town"), dict) else None,
            "published": v.get("date_published"), "is_archive": v.get("is_archive"), "link": v.get("link"),
            **{k: v[k] if isinstance(v.get(k), int) and not isinstance(v[k], bool) else None
               for k in ("resumes_all", "resumes_new")}}
