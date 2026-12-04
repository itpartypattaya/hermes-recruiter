"""What the tools do, independent of the shell that exposes them (MCP now, Hermes in v0.1.1).

Reads return compact views of hh answers. Writes are pairs: `*_draft` checks the request against hh and
stores it under the employer signed in now (core.confirm.Gate); `*_confirm` must repeat the same values, is
refused when the draft is unknown, foreign (session, employer or manager), used, being confirmed, expired,
changed in the database or different, then claims it, asks the shell's `approve` (the human, through a channel
the model cannot answer), and marks the draft done only after hh accepted the action. What the human is shown and
what is sent are built from the one draft `Gate.check` returned; the values of the call are only compared with it.
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import OTHER_EMPLOYER, OTHER_MANAGER, TTL_SECONDS, ConfirmError, Draft, Gate
from recruiter.core.home import ensure_dir
from recruiter.core.state import State

MESSAGE = "hh_message"
STAGE = "hh_stage"
class Refused(ValueError):
    """A request the tools refuse with a reason the model should read (empty text, hh does not allow writing)."""


RESUME_DROP = ("photo", "actions", "download", "paid_services", "owner", "negotiations_history")

# The shell's way to ask the human: gets the draft and the preview text, returns True only on approval.
Approve = Callable[[Draft, str], Awaitable[bool]]


def preview_text(draft: Draft) -> str:
    """What the human approves (Russian: the people who approve are recruiters on hh.ru). The same for every
    channel; how to answer is added by the channel (a box in the client's form, buttons in Telegram)."""
    p, v = draft.payload, draft.preview
    who = f"{v.get('candidate', '?')}, вакансия «{v.get('vacancy') or '?'}», отклик {p['negotiation_id']}"
    tail = f"\n\nЧерновик {draft.digest[:8]}."
    if draft.kind == MESSAGE:
        return f"Отправить сообщение кандидату — {who}:\n\n{p['text']}{tail}"
    return (f"Сменить стадию отклика — {who}: «{v.get('from_state') or '?'}» → «{v.get('to_state') or p['action']}» "
            f"(действие {p['action']}). Кандидат это увидит.{tail}")


def normalize_text(text: str) -> str:
    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def person(resume: dict | None) -> str:
    resume = resume or {}
    name = " ".join(x for x in (resume.get("last_name"), resume.get("first_name")) if x)
    return name or "(name hidden by hh)"


def response_view(item: dict) -> dict:
    resume = item.get("resume") or {}
    return {
        "negotiation_id": item.get("id"),
        "created_at": item.get("created_at"),
        "state": (item.get("employer_state") or item.get("state") or {}).get("id"),
        "has_updates": item.get("has_updates"),
        "chat": item.get("chat_id") is not None,
        "messaging_status": item.get("messaging_status"),
        "candidate": person(resume),
        "resume_id": resume.get("id"),
        "title": resume.get("title"),
        "age": resume.get("age"),
        "area": (resume.get("area") or {}).get("name"),
        "experience_months": (resume.get("total_experience") or {}).get("months"),
        "actions": [a.get("id") for a in item.get("actions") or [] if a.get("enabled") and not a.get("hidden")],
    }


class RecruiterService:
    def __init__(self, cfg: HHConfig, state: State | None = None, session: str | None = None,
                 client: hh.HHClient | None = None, clock=time.time):
        self.cfg = cfg
        self._state = state           # opened on first use: a broken database must not stop reads or doctor
        self._session = session or str(uuid.uuid4())
        self._clock = clock
        self._gate: Gate | None = None
        self.client = client or hh.HHClient(cfg)
        self._done_unlogged: set[str] = set()   # done on hh, but the local log could not be updated

    @property
    def state(self) -> State:
        if self._state is None:
            ensure_dir(self.cfg.home)
            self._state = State(self.cfg.home / "state.sqlite")
        return self._state

    @property
    def gate(self) -> Gate:
        if self._gate is None:
            self._gate = Gate(self.state, self._session, clock=self._clock)
        return self._gate

    # ── read ─────────────────────────────────────────────────────────────────

    async def vacancies(self, page: int = 0) -> dict:
        data = await self.client.active_vacancies(page=page)
        items = [{"vacancy_id": v.get("id"), "name": v.get("name"), "area": (v.get("area") or {}).get("name"),
                  "created_at": v.get("created_at"), "expires_at": v.get("expires_at"),
                  "responses": (v.get("counters") or {}).get("responses"),
                  "unread_responses": (v.get("counters") or {}).get("unread_responses")}
                 for v in data.get("items") or []]
        return {"found": data.get("found"), "page": data.get("page"), "pages": data.get("pages"), "items": items}

    async def collections(self, vacancy_id: str) -> dict:
        data = await self.client.negotiation_collections(vacancy_id)

        def view(c):
            return {"collection": c.get("id"), "name": c.get("name"), "total": (c.get("counters") or {}).get("total"),
                    "with_updates": (c.get("counters") or {}).get("with_updates"),
                    "sub_collections": [view(s) for s in c.get("sub_collections") or []]}
        return {"collections": [view(c) for c in data.get("collections") or []]}

    async def responses(self, vacancy_id: str, collection: str = "response", page: int = 0,
                        per_page: int = 20) -> dict:
        data = await self.client.negotiations(vacancy_id, collection=collection, page=page,
                                              per_page=max(1, min(int(per_page), 100)))
        return {"found": data.get("found"), "page": data.get("page"), "pages": data.get("pages"),
                "items": [response_view(i) for i in data.get("items") or []]}

    async def response(self, negotiation_id: str) -> dict:
        item = await self.client.negotiation(negotiation_id)
        view = response_view(item)
        view["vacancy"] = {"vacancy_id": (item.get("vacancy") or {}).get("id"),
                           "name": (item.get("vacancy") or {}).get("name")}
        view["actions"] = [{"action": a.get("id"), "name": a.get("name"),
                            "needs": [g.get("id") for g in a.get("arguments") or [] if g.get("required")]}
                           for a in item.get("actions") or [] if a.get("enabled") and not a.get("hidden")]
        return view

    async def resume(self, resume_id: str) -> dict:
        data = await self.client.resume(resume_id)
        return {k: v for k, v in data.items() if k not in RESUME_DROP}

    async def resume_pdf(self, resume_id: str) -> dict:
        path = await self.client.download_resume_pdf(resume_id, self.cfg.home / "cache" / "resumes")
        return {"path": str(path)}

    async def dictionaries(self, names: list[str] | None = None) -> dict:
        data = await self.client.dictionaries()
        if not names:
            return {"available": sorted(data)}
        return {n: data.get(n) for n in names}

    # ── message to a candidate ───────────────────────────────────────────────

    async def message_draft(self, negotiation_id: str, text: str) -> dict:
        text = normalize_text(text)
        if not text:
            raise Refused("The message is empty.")
        item = await self.client.negotiation(str(negotiation_id))
        if item.get("chat_id") is None:
            raise hh.NoChatError(f"Response {negotiation_id} has no chat on hh, so the candidate cannot be messaged.")
        status = item.get("messaging_status")
        if status not in (None, "ok"):
            raise Refused(f"hh does not let you write in this response now (messaging_status: {status}).")
        draft = self.gate.draft(MESSAGE, {"negotiation_id": str(negotiation_id), "text": text},
                                {"candidate": person(item.get("resume")),
                                 "vacancy": (item.get("vacancy") or {}).get("name")},
                                *await self.client.current_account())
        return {"draft_id": draft.id, "negotiation_id": str(negotiation_id), "text": text,
                "candidate": person(item.get("resume")), "vacancy": (item.get("vacancy") or {}).get("name"),
                "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the candidate, the vacancy and the text exactly as above. When the human "
                        "wants it sent, call hh_message_confirm with the same draft_id, negotiation_id and text; "
                        "the server then asks the human to approve it in the client."}

    async def message_confirm(self, draft_id: str, negotiation_id: str, text: str, approve: Approve) -> dict:
        payload = {"negotiation_id": str(negotiation_id), "text": normalize_text(text)}

        async def send(draft: Draft) -> tuple[dict, dict]:
            nid, text = draft.payload["negotiation_id"], draft.payload["text"]
            key = hh.message_key(draft.id, nid)
            answer = await self.client.send_chat_message(nid, text, key)
            return ({"message_id": answer.get("id"), "idempotency_key": key},
                    {"sent": True, "negotiation_id": nid, "message_id": answer.get("id")})
        return await self._confirm(draft_id, MESSAGE, payload, approve, send)

    # ── stage of a response ──────────────────────────────────────────────────

    async def stage_draft(self, negotiation_id: str, action: str) -> dict:
        item = await self.client.negotiation(str(negotiation_id))
        found = hh.find_action(item, action)
        draft = self.gate.draft(STAGE, {"negotiation_id": str(negotiation_id), "action": action},
                                {"candidate": person(item.get("resume")),
                                 "vacancy": (item.get("vacancy") or {}).get("name"),
                                 "from_state_id": (item.get("employer_state") or {}).get("id"),
                                 "from_state": (item.get("employer_state") or {}).get("name"),
                                 "to_state": (found.get("resulting_employer_state") or {}).get("name")},
                                *await self.client.current_account())
        return {"draft_id": draft.id, "negotiation_id": str(negotiation_id), "action": action,
                "action_name": found.get("name"), "candidate": person(item.get("resume")),
                "vacancy": (item.get("vacancy") or {}).get("name"),
                "from_state": (item.get("employer_state") or {}).get("name"),
                "to_state": (found.get("resulting_employer_state") or {}).get("name"),
                "visible_to_candidate": True, "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the candidate, the vacancy and the change of stage. When the human wants "
                        "it done, call hh_stage_confirm with the same draft_id, negotiation_id and action; the server "
                        "then asks the human to approve it in the client."}

    async def stage_confirm(self, draft_id: str, negotiation_id: str, action: str, approve: Approve) -> dict:
        payload = {"negotiation_id": str(negotiation_id), "action": action}

        async def run(draft: Draft) -> tuple[dict, dict]:
            nid, act = draft.payload["negotiation_id"], draft.payload["action"]
            result = await self.client.change_stage(nid, act, expected_state=draft.preview.get("from_state_id"))
            return ({"action": act, **result}, {"done": True, "negotiation_id": nid, "action": act})
        return await self._confirm(draft_id, STAGE, payload, approve, run)

    async def preview(self, draft_id: str, kind: str, payload: dict) -> str:
        """What the human is asked to approve, for a draft that this confirmation may execute (ConfirmError otherwise)."""
        if str(draft_id) in self._done_unlogged:
            raise ConfirmError("used", "This draft was already confirmed and done.")
        employer, manager = await self.client.current_account()
        return preview_text(self.gate.check(draft_id, kind, payload, employer, manager))

    async def _confirm(self, draft_id: str, kind: str, payload: dict, approve: Approve,
                       act: Callable[[Draft], Awaitable[tuple[dict, dict]]]) -> dict:
        """the account signed in now → check → claim → the human → the account again → hh → done; see core.confirm
        for what happens to the draft on each failure. The account (employer and manager) is asked before the human
        is, so nobody is asked about another account's draft, and again after the answer: the account may be
        switched while the dialog is open. `act` gets the checked draft and sends what it holds."""
        if str(draft_id) in self._done_unlogged:
            raise ConfirmError("used", "This draft was already confirmed and done.")
        draft = self.gate.check(draft_id, kind, payload, *await self.client.current_account())
        self.gate.claim(draft)
        try:
            await self._approved(draft, approve)
            employer, manager = await self.client.current_account()
            if employer != draft.employer:
                raise ConfirmError("other_employer", OTHER_EMPLOYER)
            if manager != draft.manager:
                raise ConfirmError("other_manager", OTHER_MANAGER)
        except BaseException as exc:
            self._release(draft, exc, unclear=False)
            raise
        try:
            result, out = await act(draft)
        except BaseException as exc:
            self._release(draft, exc, unclear=not refused_by_hh(exc))
            raise
        return self._log_done(draft, result, out)

    def _release(self, draft: Draft, exc: BaseException, unclear: bool) -> None:
        """Put the draft back. If the database fails here, the caller must still see why the confirmation stopped;
        the draft then stays `confirming` — nobody can confirm it again, and a new draft is needed."""
        try:
            self.gate.release(draft, unclear=unclear, error=type(exc).__name__)
        except sqlite3.Error as err:
            exc.add_note(f"The draft could not be put back ({type(err).__name__}); make a new draft.")

    def _log_done(self, draft: Draft, result: dict, out: dict) -> dict:
        """hh already accepted: a failure of the local log must not turn the answer into an error."""
        try:
            self.gate.done(draft, result)
        except sqlite3.Error:
            self._done_unlogged.add(draft.id)
            out["warning"] = "Done on hh, but the local log could not be updated; do not repeat it with a new draft."
        return out

    @staticmethod
    async def _approved(draft: Draft, approve: Approve) -> None:
        if not await approve(draft, preview_text(draft)):
            raise ConfirmError("not_approved", "Not sent: the human did not approve it (declined, cancelled or no "
                                               "answer). The draft stays; it can be confirmed again while it is fresh.")


def refused_by_hh(exc: BaseException) -> bool:
    """True when the write surely did not happen: hh answered with a refusal (4xx, 429 included), or the request
    never left (lost sign-in, no chat, the stage moved, an unsafe URL). Anything else — no answer, 5xx, a
    cancelled call — may have gone through."""
    if isinstance(exc, hh.HHError):
        return exc.status < 500
    return isinstance(exc, (hh.HHAuthError, hh.NoChatError, hh.StageActionError, hh.UnsafeURL, hh.UnsafeId))


def setup_guide_text() -> str:
    """docs/setup/hh.md: from the installed package, or from the source tree when run from a checkout."""
    packaged = Path(__file__).parent / "_data" / "setup" / "hh.md"
    source = Path(__file__).resolve().parents[1] / "docs" / "setup" / "hh.md"
    for path in (packaged, source):
        if path.exists():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError("docs/setup/hh.md is not in this installation")

