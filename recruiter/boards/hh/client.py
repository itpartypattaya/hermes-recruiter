"""hh.ru employer API client (async, aiohttp).

How a request gets the employer's authorization is pluggable (`Auth`): the client builds the request,
checks that it goes to api.hh.ru and reads the answer; the auth sends it with the credentials and keeps
access alive. The MCP shell and the CLI use `TokenFile`; the Hermes shell (v0.1.1) plugs in an auth
backed by Hermes' own provider sign-in, with no token file of its own.

`TokenFile`: tokens come from the shared token file (oauth.HHConfig.tokens_file) and are re-read whenever the file
changes: other processes (the MCP server of another harness, the watch, `auth exchange`) rewrite it.
An expired access token is refreshed once, under an asyncio lock (coroutines of this process) and the
inter-process file lock (everyone else); after taking both, the file is read again, and if somebody
already rotated the pair, the new one is used instead of burning the refresh token a second time.

Only a 401/403 that says the token expired triggers a refresh. Business refusals (a chat limit, a
blocked chat, a captcha) are returned to the caller as HHError with hh's codes.

Docs: https://api.hh.ru/openapi/redoc
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Protocol

from recruiter.boards.hh import oauth
from recruiter.core.home import ensure_dir, write_private_bytes
from recruiter.core.locking import FileLock

HH_BASE = "https://api.hh.ru"
VACANCY_DRAFT_PATH = "/vacancies/drafts"
EXPIRED_CODES = {"token-expired", "token_expired"}
REQUEST_TIMEOUT_S = 60
TOKEN_TIMEOUT_S = 30      # the token POST runs under the inter-process lock: keep it short
NEGOTIATIONS_PAGE = 50    # hh lists responses at most 50 a page: per_page 51 is a 400 bad_argument (live, 06.12.2026)
_ID = re.compile(r"^[0-9A-Za-z_]{1,64}$")


def seg(value) -> str:
    """An id or collection name from the model, safe to put into a URL path of api.hh.ru."""
    text = str(value)
    if not _ID.match(text):
        raise UnsafeId(f"Not a valid hh id: {text[:40]!r}")
    return text


def message_key(draft_id: str, negotiation_id: str) -> str:
    """Idempotency key of a chat message: one per (draft, response), so a retry of the same draft is the
    same message for hh, and two drafts are two messages."""
    return str(uuid.uuid5(uuid.UUID(str(draft_id)), str(negotiation_id)))


def error_codes(body: dict) -> list[str]:
    """Safe codes from an hh error body: oauth_error, errors[].type/value/reason."""
    found = [body.get("oauth_error"), body.get("error")]
    for e in body.get("errors") or []:
        if isinstance(e, dict):
            found += [e.get("value"), e.get("reason"), e.get("type")]
    return list(dict.fromkeys(str(c) for c in found if c and oauth._SAFE.match(str(c))))


def parse_body(raw: bytes) -> dict:
    """An hh answer as a dict: a JSON object as is, a list under "items", anything else under "raw"/"value"."""
    text = (raw or b"").decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError:
        return {"raw": text}
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, list):
        return {"items": parsed}
    return {"value": parsed}


class HHError(RuntimeError):
    def __init__(self, status: int, body: dict):
        self.status = status
        self.codes = error_codes(body if isinstance(body, dict) else {})
        self.captcha_url = ""
        for e in (body or {}).get("errors") or []:
            url = e.get("captcha_url") if isinstance(e, dict) else None
            if isinstance(url, str) and url.startswith("https://hh.ru/"):
                self.captcha_url = url
        super().__init__(self._describe())

    def _describe(self) -> str:
        codes = ", ".join(self.codes) or "no code"
        if self.captcha_url:
            return f"hh {self.status}: {codes}. hh asks the user to pass a captcha in the browser: {self.captcha_url}"
        if self.status == 429:
            return f"hh {self.status}: {codes}. Too many requests; try again later."
        if "in_a_row_limit" in self.codes:
            return f"hh {self.status}: {codes}. Too many messages in a row; wait for the candidate's reply."
        return f"hh {self.status}: {codes}"


class BrokenAnswer(OSError):
    """hh said yes to a read, but its answer is empty or cut short (a connection dropped halfway): a network failure.
    The text that did arrive stays out of the message: it may be half of a resume."""


class HHAuthError(RuntimeError):
    """Access is lost: a new sign-in (`hermes-recruiter auth url` → `hermes-recruiter auth exchange <code>`) is needed."""


class SignInDown(RuntimeError):
    """The sign-in stays, but a token could not be had right now (a shell's refresh failed): a failure, not a refusal."""


class NotRouted(RuntimeError):
    """The shell would not send the request with the hh sign-in: a setup problem, not a refusal of hh."""


class VacancyWritesDisabled(RuntimeError):
    pass


class NoChatError(RuntimeError):
    pass


class UnsafeURL(ValueError):
    pass


class UnsafeId(ValueError):
    pass


class Auth(Protocol):
    async def send(self, method: str, url: str, headers: dict, **kwargs) -> tuple[int, bytes]:
        """Send one request to `url` (always on api.hh.ru) with the employer's authorization added to `headers`;
        return the status and the raw body. Keeping access alive is the auth's job: an expired token is refreshed
        and the request repeated once. Redirects are not followed. kwargs: params, json, data.
        Raises HHAuthError when access is lost and a new sign-in is needed."""


class TokenFile:
    """Auth from the shared token file, with the refresh rotation described in the module docstring."""

    def __init__(self, cfg: oauth.HHConfig):
        self.cfg = cfg
        self._token = ""
        self._refresh = ""
        self._tokens_mtime = None
        # one rotation at a time inside this process; FileLock orders the other processes
        self._refresh_lock = asyncio.Lock()

    def _load_tokens(self, force: bool = False) -> None:
        """Re-read the file if it changed (or always, with force: under the lock mtime may be too coarse)."""
        path = self.cfg.tokens_file
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            return
        if mtime == self._tokens_mtime and not force:
            return
        pair = oauth.read_tokens(path)
        if pair is None:
            return
        self._tokens_mtime = mtime
        self._token, refresh = pair
        if refresh:
            self._refresh = refresh

    def _save_tokens(self) -> None:
        oauth.save_tokens(self.cfg.tokens_file, self._token, self._refresh)
        self._tokens_mtime = os.stat(self.cfg.tokens_file).st_mtime_ns

    async def send(self, method: str, url: str, headers: dict, **kwargs) -> tuple[int, bytes]:
        try:
            import aiohttp
        except ModuleNotFoundError as exc:
            raise RuntimeError("The aiohttp package is not installed.") from exc
        self._load_tokens()
        if not self._token:
            raise HHAuthError("Not signed in to hh: run `hermes-recruiter auth url`, then "
                              "`hermes-recruiter auth exchange <code>`.")
        for attempt in (1, 2):
            used_token = self._token
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)) as session, \
                    session.request(method, url, headers={**headers, "Authorization": f"Bearer {used_token}"},
                                    allow_redirects=False, **kwargs) as resp:
                status, raw = resp.status, await resp.read()
            if attempt == 1 and status in (401, 403) and EXPIRED_CODES & set(error_codes(parse_body(raw))):
                await self._refresh_access_token(None, used_token)
                continue
            return status, raw
        raise AssertionError("unreachable")

    async def _refresh_access_token(self, session, token_before: str) -> None:
        """token_before — the token of the refused request (not the current one: a sibling coroutine or
        another process may have rotated it already, and then there is nothing to refresh).

        The rotation runs as its own task: hh burns the refresh token as soon as it gets the POST, so a cancelled
        tool call must not abandon the rotation between the POST and the save. session=None — own session."""
        await asyncio.shield(asyncio.ensure_future(self._rotate(session, token_before)))

    async def _rotate(self, session, token_before: str) -> None:
        async with self._refresh_lock, FileLock(self.cfg.lock_file):
            self._load_tokens(force=True)
            if self._token != token_before:
                return
            if not self._refresh:
                raise HHAuthError("No hh refresh token: sign in again (hermes-recruiter auth url).")
            body = {"grant_type": "refresh_token", "refresh_token": self._refresh}
            if self.cfg.client_id and self.cfg.client_secret:
                body["client_id"] = self.cfg.client_id
                body["client_secret"] = self.cfg.client_secret
            own = session is None
            if own:
                import aiohttp
                session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TOKEN_TIMEOUT_S))
            try:
                async with session.post(f"{HH_BASE}/token", data=body, headers={"HH-User-Agent": self.cfg.user_agent},
                                        allow_redirects=False) as resp:
                    status, data = resp.status, parse_body(await resp.read())
            finally:
                if own:
                    await session.close()
            if status != 200 or not data.get("access_token"):
                # a writer that does not take the lock (an older plugin) may have rotated it
                self._load_tokens(force=True)
                if self._token != token_before:
                    return
                if status == 429 or status >= 500 or status == 200 or "token not expired" in oauth.why(data):
                    raise HHError(status, data)          # temporary: the pair on disk is still the valid one
                raise HHAuthError(f"hh refused to refresh access ({status}: {oauth.why(data)}); "
                                  "sign in again (hermes-recruiter auth url).")
            self._token = data["access_token"]
            self._refresh = data.get("refresh_token", self._refresh)
            try:
                self._save_tokens()
            except OSError as exc:
                # the old refresh token is already burnt; write_private left the new pair in its temp file
                raise HHAuthError(f"hh issued a new token pair but it could not be saved ({type(exc).__name__}); "
                                  f"it is kept next to {self.cfg.tokens_file.name} as a .tmp file — rename it to "
                                  f"{self.cfg.tokens_file.name}, or sign in again.") from exc


class HHClient:
    def __init__(self, cfg: oauth.HHConfig, auth: Auth | None = None):
        self.cfg = cfg
        self.auth = auth or TokenFile(cfg)
        self._employer_id = cfg.employer_id

    @property
    def _headers(self) -> dict:
        return {"HH-User-Agent": self.cfg.user_agent}

    # ── requests ─────────────────────────────────────────────────────────────

    def _url(self, path_or_url: str) -> str:
        if path_or_url.startswith("/"):
            return f"{HH_BASE}{path_or_url}"
        if path_or_url.startswith(f"{HH_BASE}/"):
            return path_or_url
        raise UnsafeURL("refusing to send the hh token outside api.hh.ru")

    async def _request(self, method: str, path_or_url: str, **kwargs) -> tuple[int, dict]:
        status, raw = await self.auth.send(method, self._url(path_or_url), self._headers, **kwargs)
        if status >= 300:                   # redirects are not followed: the token stays on api.hh.ru
            raise HHError(status, parse_body(raw))
        if method == "GET":                 # a write may answer with nothing; a read may not
            try:
                json.loads(raw)
            except ValueError:
                raise BrokenAnswer("hh's answer is not whole") from None
        return status, parse_body(raw)

    async def _request_json(self, method: str, path_or_url: str, **kwargs) -> dict:
        return (await self._request(method, path_or_url, **kwargs))[1]

    # ── read ─────────────────────────────────────────────────────────────────

    async def me(self) -> dict:
        return await self._request_json("GET", "/me")

    async def employer_id(self) -> str:
        """The employer to read vacancies of: HH_EMPLOYER_ID, or the one of the signed-in account."""
        return self._employer_id or await self.current_employer()

    async def current_employer(self) -> str:
        """The employer of the account signed in right now. Asks /me every time: the account may have been
        switched (`auth exchange`) while the server runs."""
        return self._employer_of(await self.me())

    async def current_account(self) -> tuple[str, str]:
        """(employer id, manager id) of the account signed in right now, from /me every time. Two managers of one
        employer share the employer id, and hh shows the candidate who wrote, so writes compare both."""
        account = await self.account()
        return account["employer"], account["manager"]

    async def account(self) -> dict:
        """The account signed in right now, from /me: employer and manager ids, and their names for a preview."""
        me = await self.me()
        emp = self._employer_of(me)
        manager = str((me.get("employer") or {}).get("manager_id") or (me.get("manager") or {}).get("id") or "")
        if not manager:
            raise HHAuthError("hh did not say which manager of the employer is signed in; sign in again.")
        person = " ".join(str(x) for x in (me.get("last_name"), me.get("first_name")) if x)
        return {"employer": emp, "manager": manager, "employer_name": str((me.get("employer") or {}).get("name") or ""),
                "manager_name": person}

    def _employer_of(self, me: dict) -> str:
        emp = str((me.get("employer") or {}).get("id") or "")
        if not emp:
            raise HHAuthError("The signed-in hh account is not an employer account.")
        if self.cfg.employer_id and emp != self.cfg.employer_id:
            raise HHAuthError(f"The signed-in hh account belongs to employer {emp}, not to HH_EMPLOYER_ID="
                              f"{self.cfg.employer_id}: sign in again with the right account.")
        self._employer_id = emp
        return emp

    async def active_vacancies(self, page: int = 0, per_page: int = 50) -> dict:
        emp = await self.employer_id()
        return await self._request_json("GET", f"/employers/{seg(emp)}/vacancies/active",
                                        params={"page": page, "per_page": per_page})

    async def negotiation_collections(self, vacancy_id: str) -> dict:
        return await self._request_json("GET", "/negotiations", params={"vacancy_id": seg(vacancy_id)})

    async def negotiations(self, vacancy_id: str, collection: str = "response", page: int = 0,
                           per_page: int = 50) -> dict:
        return await self._request_json("GET", f"/negotiations/{seg(collection)}",
                                        params={"vacancy_id": seg(vacancy_id), "page": int(page),
                                                "per_page": int(per_page)})

    async def negotiation(self, negotiation_id: str) -> dict:
        return await self._request_json("GET", f"/negotiations/{seg(negotiation_id)}")

    async def resume(self, resume_id: str) -> dict:
        return await self._request_json("GET", f"/resumes/{seg(resume_id)}")

    async def resume_negotiations_history(self, resume_id: str) -> dict:
        """The resume's recent responses and invitations with this employer: up to 30 vacancies, 10 state changes
        each. hh gives it only with paid API access (403 otherwise)."""
        return await self._request_json("GET", f"/resumes/{seg(resume_id)}/negotiations_history")

    async def vacancy(self, vacancy_id: str) -> dict:
        """GET /vacancies/{id}: the full vacancy, with its description as HTML."""
        return await self._request_json("GET", f"/vacancies/{seg(vacancy_id)}")

    async def search_vacancies(self, params: dict) -> dict:
        """GET /vacancies: the public search of hh (text, area, page, per_page ≤ 100)."""
        allowed = {"text": str, "area": seg, "page": int, "per_page": int}
        clean = {k: allowed[k](v) for k, v in params.items() if k in allowed and v not in (None, "")}
        clean["per_page"] = min(int(clean.get("per_page", 20)), 100)
        return await self._request_json("GET", "/vacancies", params=clean)

    async def vacancy_draft(self, draft_id: str) -> dict:
        """GET /vacancies/drafts/{id}: the draft with `meta_info` (readiness, schedule, publications it needs)."""
        return await self._request_json("GET", f"{VACANCY_DRAFT_PATH}/{seg(draft_id)}")

    async def vacancy_draft_duplicates(self, draft_id: str) -> dict:
        return await self._request_json("GET", f"{VACANCY_DRAFT_PATH}/{seg(draft_id)}/duplicates")

    async def available_publications(self, area_id: str, professional_role_id: str) -> dict:
        """The publication variants and packages of the employer, with `invalid` for this region and role."""
        emp = await self.employer_id()
        return await self._request_json("GET", f"/employers/{seg(emp)}/services/available_publications",
                                        params={"area_id": seg(area_id), "professional_role_id": seg(professional_role_id)})

    async def manager_vacancies(self, manager_ids: list[str], text: str, page: int = 0) -> dict:
        """One page (50, hh's most) of the active vacancies of these managers found by `text` in the name."""
        emp = await self.employer_id()
        return await self._request_json("GET", f"/employers/{seg(emp)}/vacancies/active",
                                        params={"manager_ids": ",".join(seg(m) for m in manager_ids), "text": str(text),
                                                "page": int(page), "per_page": 50})

    async def dictionaries(self) -> dict:
        return await self._request_json("GET", "/dictionaries")

    async def area(self, area_id: str) -> dict:
        """A region of hh with its name; an id hh does not know is a 400 bad_argument."""
        return await self._request_json("GET", f"/areas/{seg(area_id)}")

    async def professional_roles(self) -> dict:
        return await self._request_json("GET", "/professional_roles")

    @staticmethod
    def drop_old_resume_pdfs(out_dir: Path, keep_days: int = 30) -> None:
        """Resume PDFs older than keep_days go, and what a killed download left half-made goes after an hour."""
        now = time.time()
        for pattern, age in (("resume-*.pdf", keep_days * 86400), ("resume-*.pdf.*.tmp", 3600)):
            for old in Path(out_dir).glob(pattern):
                try:
                    if old.stat().st_mtime < now - age:
                        old.unlink(missing_ok=True)
                except FileNotFoundError:
                    continue

    async def download_resume_pdf(self, resume_id: str, out_dir: Path, keep_days: int = 30) -> Path:
        """Save the resume PDF as resume-<id>.pdf (no names in file names); files older than keep_days go."""
        resume = await self.resume(resume_id)
        pdf_url = ((resume.get("download") or {}).get("pdf") or {}).get("url") \
            or f"{HH_BASE}/resumes/{resume_id}/download?type=pdf"
        url = self._url(pdf_url)
        out_dir = ensure_dir(Path(out_dir))
        self.drop_old_resume_pdfs(out_dir, keep_days)
        status, content = await self.auth.send("GET", url, self._headers)
        if status >= 300:
            raise HHError(status, parse_body(content))
        path = out_dir / f"resume-{seg(resume_id)}.pdf"
        write_private_bytes(path, content)
        return path

    # ── write: only through a confirmed draft (recruiter.core.confirm) ────────

    async def send_chat_message(self, negotiation_id: str, text: str, idempotency_key: str, chat_id=None) -> dict:
        """A message to the candidate in the chat of their response (chat_id: when it is known already). The old
        negotiation messages (`/negotiations/{nid}/messages`) are deprecated by hh; chats are the supported way."""
        chat_id = chat_id or await self.chat_of(negotiation_id)
        try:
            return (await self.post_chat_message(chat_id, text, idempotency_key))[1]
        except HHError as exc:
            if exc.status == 409:       # this key was already used: the message is there from an earlier attempt
                return {"id": None, "already_sent": True}
            raise

    async def chat_of(self, negotiation_id: str):
        """The chat of a response; NoChatError when it has none."""
        chat_id = (await self.negotiation(negotiation_id)).get("chat_id")
        if chat_id in (None, ""):
            raise NoChatError(f"Response {negotiation_id} has no chat on hh, so the candidate cannot be messaged.")
        return chat_id

    async def post_chat_message(self, chat_id, text: str, idempotency_key: str) -> tuple[int, dict]:
        """One POST of a message to a chat: (status, body), HHError for 3xx and above (409 included: hh has seen the
        key). hh documents 201 for a message it took."""
        body = {"text": text, "idempotency_key": idempotency_key}
        return await self._request("POST", f"/common/chats/{seg(chat_id)}/messages", json=body)

    async def change_stage(self, negotiation_id: str, action_id: str, expected_state: str | None = None,
                           expected_target: str | None = None) -> dict:
        """Run one of the actions hh lists for this response (`actions[].url`), without arguments.

        expected_state, expected_target — the stage the human saw and the one they approved moving to. If the
        response has moved since, or hh now leads the action to another stage than the approved one, nothing runs.
        If the response is already on the approved stage (an earlier attempt went through and its answer was lost),
        nothing runs either and the result says so; only the approved stage counts for that, never the one hh names
        now."""
        negotiation = await self.negotiation(negotiation_id)
        current = (negotiation.get("employer_state") or {}).get("id")
        target = next((((a.get("resulting_employer_state") or {}).get("id")) for a in negotiation.get("actions") or []
                       if isinstance(a, dict) and a.get("id") == action_id), None)
        goal = expected_target or target         # never the action's own id: an action id is no stage
        if not goal:
            raise StageActionError("hh does not say which stage this action leads to; nothing was changed.")
        if current == goal:
            return {"already": True}
        if expected_state and current != expected_state:
            raise StageActionError(f"The response moved to another stage ({current}) since the draft; nothing was "
                                   "changed. Make a new draft.")
        if target != goal:
            raise StageActionError(f"hh now leads this action to another stage than the draft showed "
                                   f"({target or 'none named'}); nothing was changed. Make a new draft.")
        await self.run_action(find_action(negotiation, action_id))
        return {"already": False}

    async def run_action(self, action: dict) -> int:
        """One action of a response (`find_action`), without arguments, by the method and URL hh gave: the status of
        a 2xx answer (hh documents 204); HHError for 3xx and above."""
        return (await self._request(action.get("method") or "PUT", action["url"]))[0]

    async def save_vacancy_draft(self, body: dict, draft_id: str | None = None) -> dict:
        """POST a new draft of a vacancy (201) or PUT the fields of draft `draft_id` (200); hh answers with the id,
        what it ignored and what it found wrong. Publishes nothing."""
        self.require_vacancy_writes()
        if draft_id:
            return await self._request_json("PUT", f"{VACANCY_DRAFT_PATH}/{seg(draft_id)}", json=body)
        return await self._request_json("POST", VACANCY_DRAFT_PATH, json=body)

    async def publish_vacancy_draft(self, draft_id: str) -> tuple[int, dict]:
        """The paid publication of a draft: (status, body), hh documents 201 with `vacancy_ids`. HHError for 3xx and
        above. Only from a draft: a vacancy is never posted to /vacancies directly."""
        self.require_vacancy_writes()
        return await self._request("POST", f"{VACANCY_DRAFT_PATH}/{seg(draft_id)}/publish")

    def require_vacancy_writes(self) -> None:
        if not self.cfg.vacancy_writes:
            raise VacancyWritesDisabled("Vacancy drafts and publication on hh are off: set RECRUITER_HH_VACANCY_WRITES=1 "
                                        "in the settings to turn them on (each still needs the human's approval).")


class StageActionError(ValueError):
    pass


def find_action(negotiation: dict, action_id: str) -> dict:
    """The enabled action `action_id` of a response, usable without extra arguments, or StageActionError."""
    actions = [a for a in negotiation.get("actions") or [] if isinstance(a, dict)]
    action = next((a for a in actions if a.get("id") == action_id), None)
    available = [a.get("id") for a in actions if a.get("enabled") and not a.get("hidden")]
    if action is None or not action.get("enabled") or action.get("hidden"):
        raise StageActionError(f"Action {action_id!r} is not available for this response; "
                               f"available: {', '.join(map(str, available)) or 'none'}.")
    required = [arg.get("id") for arg in action.get("arguments") or [] if isinstance(arg, dict) and arg.get("required")]
    if required:
        raise StageActionError(f"Action {action_id!r} needs {', '.join(map(str, required))}; "
                               "not supported in this version.")
    if not str(action.get("url", "")).startswith(f"{HH_BASE}/"):
        raise StageActionError(f"Action {action_id!r} has no usable hh URL.")
    return action
