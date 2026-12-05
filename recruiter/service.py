"""What the tools do, independent of the shell that exposes them (MCP now, Hermes in v0.1.1).

Reads return compact views of hh answers. Writes are pairs: `*_draft` checks the request against hh and
stores it under the employer signed in now (core.confirm.Gate); `*_confirm` must repeat the same values, is
refused when the draft is unknown, foreign (session, employer or manager), used, being confirmed, expired,
changed in the database or different, then claims it, asks the shell's `approve` (the human, through a channel
the model cannot answer), and marks the draft done only after hh accepted the action. What the human is shown and
what is sent are built from the one draft `Gate.check` returned; the values of the call are only compared with it.

A batch (`message_batch_*`) is one text to up to BATCH_MAX responses under one draft and one approval. Each pair
(batch, response) is kept in a journal (core.state, batch_items) whose id — the batch's `operation` — outlives the
draft: a batch stopped by hh (429, in_a_row_limit) goes on by confirming the same draft again while it is fresh, or
by a new draft of the same operation after it expired, and only the pairs still pending are sent. A pair is reserved
in the journal before its request; without a clear answer from hh it stays `unknown` and the batch never sends to it
again — a person checks that chat.
"""
from __future__ import annotations

import hashlib
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import _SAFE, HHConfig
from recruiter.core.confirm import OTHER_EMPLOYER, OTHER_MANAGER, TTL_SECONDS, ConfirmError, Draft, Gate
from recruiter.core.home import ensure_dir
from recruiter.core.state import State
from recruiter.vacancy import publish as vacancy

MESSAGE = "hh_message"
STAGE = "hh_stage"
BATCH = "hh_message_batch"
BATCH_MAX = 20
JOURNAL_DAYS = 180          # rows of the batch journal untouched this long go


class Refused(ValueError):
    """A request the tools refuse with a reason the model should read (empty text, hh does not allow writing)."""


RESUME_DROP = ("photo", "actions", "download", "paid_services", "owner", "negotiations_history")

# The shell's way to ask the human: gets the draft and the preview text, returns True only on approval.
Approve = Callable[[Draft, str], Awaitable[bool]]


def preview_text(draft: Draft) -> str:
    """What the human approves (Russian: the people who approve are recruiters on hh.ru). The same for every
    channel; how to answer is added by the channel (a box in the client's form, buttons in Telegram)."""
    if draft.kind in vacancy.KINDS:
        return vacancy.text(draft)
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


def batch_payload(negotiation_ids, text) -> dict:
    """What a batch draft holds and its confirmation repeats: the responses in order, each once, and the text."""
    ids = negotiation_ids if isinstance(negotiation_ids, (list, tuple)) else []
    return {"negotiation_ids": list(dict.fromkeys(str(i) for i in ids)), "text": normalize_text(text)}


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _candidates(n: int) -> str:
    return f"{n} кандидату" if n % 10 == 1 and n % 100 != 11 else f"{n} кандидатам"


def batch_preview_text(account: dict, items: list[dict], text: str, operation: str, digest: str, sent: int = 0,
                       unknown: int = 0) -> str:
    """What the human approves for a batch (Russian, like the single previews): the hh account, how many and who —
    by vacancy, with each name and response id —, the text once, and how far the batch got. Compact: Hermes in
    Telegram shows 500 characters. `items` come grouped by vacancy (the draft orders them so), numbered in the order
    they are sent. The responses waiting for a check are counted, not named: their ids are in the tool's result."""
    lines = [f"Отправить одно сообщение {_candidates(len(items))} — аккаунт hh: "
             f"{account.get('employer_name') or '?'}, менеджер {account.get('manager_name') or '?'}."]
    vacancy = None
    for n, item in enumerate(items, 1):
        if n == 1 or item.get("vacancy") != vacancy:
            vacancy = item.get("vacancy")
            lines.append(f"Вакансия «{vacancy or '?'}»:")
        lines.append(f"{n}. {item.get('candidate') or '?'} — отклик {item['negotiation_id']}")
    lines += ["Кандидаты получат это сообщение:", text]
    if sent or unknown:
        lines.append(f"Уже отправлено в этом пакете: {sent}."
                     + (f" Ждут ручной сверки в hh: {unknown}." if unknown else ""))
    lines.append(f"Пакет {operation[:8]}, черновик {digest[:8]}.")
    return "\n".join(lines)


def batch_view(draft: Draft, state: State) -> dict:
    """A batch draft as the journal stands now. todo: its items to send now, in its order — pending in its batch, and
    not sent (or being sent, or maybe sent) by another batch with the same text; taken: its pending responses that
    another batch holds, with that batch's status; sent: how many pairs of its batch were sent; unknown: the
    responses of its batch that wait for a check."""
    op = draft.preview["operation"]
    rows = {r["negotiation"]: r["status"] for r in state.batch_items(op)}
    pending = [i for i in draft.preview["items"] if rows.get(i["negotiation_id"]) == "pending"]
    taken = state.batch_elsewhere(draft.employer, text_digest(draft.payload["text"]),
                                  [i["negotiation_id"] for i in pending], op) if pending else {}
    return {"todo": [i for i in pending if i["negotiation_id"] not in taken], "taken": taken,
            "sent": sum(1 for s in rows.values() if s == "sent"), "unknown": [n for n, s in rows.items() if s == "unknown"]}


def batch_text(draft: Draft, view: dict) -> str:
    """The preview of a batch draft for this view; ConfirmError when nothing is left to send."""
    if not view["todo"]:
        raise ConfirmError("used", nothing_left(view))
    return batch_preview_text(draft.preview.get("account") or {}, view["todo"], draft.payload["text"],
                              draft.preview["operation"], draft.digest, view["sent"], len(view["unknown"]))


def batch_preview(draft: Draft, state: State) -> str:
    """The preview of a batch draft as the journal stands now; ConfirmError when nothing is left to send."""
    return batch_text(draft, batch_view(draft, state))


def nothing_left(view: dict) -> str:
    out = ("Nothing left to send in this draft: each of its responses was sent, waits for a check in hh or got this "
           "text from another batch. Nothing was sent now.")
    if view["unknown"]:
        out += f" Waiting for a check in hh (the message may be there): {', '.join(view['unknown'])}."
    return out


def _grouped(items: list[dict]) -> list[dict]:
    """The items with each vacancy's responses together, vacancies in the order they first appear."""
    order = list(dict.fromkeys(i.get("vacancy_id") for i in items))
    return sorted(items, key=lambda i: order.index(i.get("vacancy_id")))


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
        self._vacancy = None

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

    @property
    def vacancy(self):
        """The vacancy tools (recruiter.vacancy.service): drafts in the hh account and their publication."""
        if self._vacancy is None:
            from recruiter.vacancy.service import VacancyService    # it builds on this module
            self._vacancy = VacancyService(self)
        return self._vacancy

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
            raise Refused(f"hh does not let you write in this response now (messaging_status: {code(status)}).")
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

    # ── one message to many candidates ───────────────────────────────────────

    async def message_batch_draft(self, negotiation_ids, text: str, operation: str | None = None,
                                  unfit: Callable[[str], str | None] | None = None) -> dict:
        """A draft of one text to up to BATCH_MAX responses. operation: go on with that batch — its pairs already
        sent or waiting for a check are left out before the rest is checked. unfit(preview): why the shell would not
        show this preview whole where the human approves (None: it would); then the draft is refused with how many
        of the responses fit."""
        payload = batch_payload(negotiation_ids, text)
        ids, text = payload["negotiation_ids"], payload["text"]
        if not text:
            raise Refused("The message is empty.")
        if not ids:
            raise Refused("No responses given: pass negotiation_ids, a list of hh response ids.")
        if len(ids) > BATCH_MAX:
            raise Refused(f"A batch holds at most {BATCH_MAX} responses ({len(ids)} given); split the list.")
        account = await self.client.account()
        digest = text_digest(text)
        own: dict[str, str] = {}
        if operation:
            own = self._batch_of(str(operation), account, digest, ids)
        operation = str(operation) if operation else str(uuid.uuid4())
        elsewhere = self.state.batch_elsewhere(account["employer"], digest, ids, operation)
        left_out = [{"negotiation_id": n, "why": "got this text in another batch" if elsewhere[n] == "sent" else
                     "may have got this text in another batch (no clear answer from hh): check its chat in hh"}
                    for n in ids if n in elsewhere]
        todo = [n for n in ids if own.get(n, "pending") == "pending" and n not in elsewhere]
        sent_before = sum(1 for s in own.values() if s == "sent")
        unknown = [n for n, s in own.items() if s == "unknown"]
        if not todo:
            raise Refused(f"Nothing left to send in this list: {sent_before} sent in this batch, "
                          f"{len(unknown)} wait for a check in hh{': ' + ', '.join(unknown) if unknown else ''}, "
                          f"{len(left_out)} got this text in another batch.")
        items, problems = [], []
        for nid in todo:                     # sent and unknown pairs are out already: a closed chat there is no bar
            try:
                item = await self.client.negotiation(nid)
            except hh.HHError as exc:
                if exc.status not in (403, 404):
                    raise
                problems.append(f"{nid}: hh does not show this response ({exc.status})")
                continue
            status = item.get("messaging_status")
            if item.get("chat_id") is None:
                problems.append(f"{nid}: no chat on hh")
            elif status not in (None, "ok"):
                problems.append(f"{nid}: hh does not let you write there now (messaging_status: {code(status)})")
            else:
                items.append({"negotiation_id": nid, "candidate": person(item.get("resume")),
                              "vacancy": (item.get("vacancy") or {}).get("name"),
                              "vacancy_id": (item.get("vacancy") or {}).get("id"),
                              "from_state_id": (item.get("employer_state") or {}).get("id"),
                              "from_state": (item.get("employer_state") or {}).get("name"),
                              "to_state_id": None})        # a stage change with the message: not in this version
        if problems:
            raise Refused("These responses cannot get a message now; leave them out and draft again: "
                          + "; ".join(problems) + ". Nothing was drafted.")
        items = _grouped(items)
        names = {"employer_name": account["employer_name"], "manager_name": account["manager_name"]}
        if unfit:
            # Confirmed again after a stop, the preview drops the lines of the responses done and adds one that counts
            # the sent and those waiting for a check, which can be longer than one line it replaces. Its room is kept
            # here: a draft cut to fit must also fit when it goes on.
            self._fits(items, unfit, lambda chosen: batch_preview_text(names, chosen, text, operation, "0" * 64,
                                                                      BATCH_MAX, BATCH_MAX))
        now = self._clock()
        self.state.insert_batch_items(operation, account["employer"], account["manager"], digest,
                                      [i["negotiation_id"] for i in items], now, now - JOURNAL_DAYS * 86400)
        ordered = [i["negotiation_id"] for i in items]
        draft = self.gate.draft(BATCH, {"negotiation_ids": ordered, "text": text},
                                {"operation": operation, "account": names, "items": items},
                                account["employer"], account["manager"])
        return {"draft_id": draft.id, "operation": operation, "negotiation_ids": ordered, "text": text,
                "count": len(items),
                "recipients": [{k: i[k] for k in ("negotiation_id", "candidate", "vacancy")} for i in items],
                "already_sent": sent_before, "needs_check": unknown, "left_out": left_out,
                "preview": batch_preview_text(names, items, text, operation, draft.digest, sent_before, len(unknown)),
                "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the preview as it is: the account, every recipient and the text. When the "
                        "human wants it sent, call hh_message_batch_confirm with the same draft_id, negotiation_ids "
                        "and text; the server then asks the human to approve the whole batch once."}

    def _batch_of(self, operation: str, account: dict, digest: str, ids: list[str]) -> dict[str, str]:
        """The pairs of the batch being gone on with, by response; Refused when it is not this account's, has
        another text or lacks some of `ids`."""
        rows = self.state.batch_items(operation)
        if not rows:
            raise Refused("No batch with this operation here. Leave operation out to start a new batch.")
        if rows[0]["employer"] != account["employer"]:
            raise Refused("This batch was made under another hh employer account than the one signed in now.")
        if rows[0]["manager"] != account["manager"]:
            raise Refused("This batch was started by another hh manager than the one signed in now; only that "
                          "manager can go on with it.")
        if rows[0]["text_digest"] != digest:
            raise Refused("The text differs from the batch's text. Pass the batch's text exactly, or leave operation "
                          "out to start a new batch with the new text.")
        own = {r["negotiation"]: r["status"] for r in rows}
        outside = [n for n in ids if n not in own]
        if outside:
            raise Refused(f"Not in this batch: {', '.join(outside)}. A batch keeps its list; start a new batch for "
                          "other responses.")
        return own

    @staticmethod
    def _fits(items: list[dict], unfit: Callable[[str], str | None], show: Callable[[list[dict]], str]) -> None:
        """Refused when the preview of all items would not be shown whole: with how many of them fit."""
        if unfit(show(items)) is None:
            return
        fit = 0
        while fit < len(items) and unfit(show(items[:fit + 1])) is None:
            fit += 1
        if fit == 0:
            raise Refused("Even one recipient does not fit with this text where the human approves: "
                          + str(unfit(show(items[:1]))))
        first = ", ".join(i["negotiation_id"] for i in items[:fit])
        raise Refused(f"The confirmation would not be shown whole where the human approves: at most {fit} of these "
                      f"{len(items)} responses fit with this text. Draft a batch of the first {fit} ({first}) and "
                      "the rest as another batch, or shorten the text. Nothing was drafted.")

    async def message_batch_confirm(self, draft_id: str, negotiation_ids, text: str, approve: Approve) -> dict:
        """Send a batch draft to its responses still to send, in its order, after one approval of the human: only to
        those the approved preview listed. Stops at the first pair hh does not take; what is left goes by confirming
        again (a new approval)."""
        payload = batch_payload(negotiation_ids, text)
        draft = self.gate.check(draft_id, BATCH, payload, *await self.client.current_account())
        view = batch_view(draft, self.state)
        shown = batch_text(draft, view)
        self.gate.claim(draft)
        try:              # the account is compared again before each pair: it may be switched while the human answers
            await self._approved(draft, approve, shown)
        except BaseException as exc:
            self._release(draft, exc, unclear=False)
            raise
        report: dict = {"operation": draft.preview["operation"], "sent": [], "stopped": None}
        try:
            for item in view["todo"]:
                if await self._send_pair(draft, item, report):
                    break
        finally:
            self._finish_batch(draft, report)
        return report

    async def _send_pair(self, draft: Draft, item: dict, report: dict) -> bool:
        """One pair: the account and the chat, the reservation, the POST, the journal. True when the batch stops here.
        Only the POST can leave the pair unclear: everything before it fails with the pair still pending."""
        op, nid = draft.preview["operation"], item["negotiation_id"]
        try:
            if await self.client.current_account() != (draft.employer, draft.manager):
                return _stop(report, item, "Another hh account is signed in now than the one that drafted the "
                                           "batch, so nothing more was sent.")
            chat = await self.client.chat_of(nid)
        except Exception as exc:  # noqa: BLE001 - nothing was reserved or sent: stop and say why
            return _stop(report, item, reason(exc))
        try:
            if not self.state.batch_reserve(op, nid, self._clock()):
                return False          # another confirmation took it, or another batch sent this text to it
        except sqlite3.Error as exc:
            return _stop(report, item, f"The local journal could not be written ({type(exc).__name__}); nothing was "
                                       "sent to this response.")
        try:
            status, answer = await self.client.post_chat_message(chat, draft.payload["text"], hh.message_key(op, nid))
        except Exception as exc:  # noqa: BLE001 - the pair's outcome is recorded and the batch stops
            surely_not = refused_by_hh(exc) and not (isinstance(exc, hh.HHError) and (exc.status == 409
                                                                                      or exc.status < 400))
            self._mark(op, nid, "pending" if surely_not else "unknown", report, error=type(exc).__name__)
            if surely_not:
                return _stop(report, item, reason(exc))
            return _stop(report, item, f"hh gave no clear answer ({reason(exc)}): the message may have been "
                                       "delivered. Check this chat in hh; the batch does not send to it again.")
        if status != 201:             # hh documents 201; anything else is not a clear yes
            self._mark(op, nid, "unknown", report, error=f"status {status}")
            return _stop(report, item, f"hh answered {status}, not 201: the message may have been delivered. Check "
                                       "this chat in hh; the batch does not send to it again.")
        report["sent"].append(nid)
        self._mark(op, nid, "sent", report, message_id=str(answer.get("id") or ""))
        return False

    def _mark(self, op: str, nid: str, status: str, report: dict, **fields) -> None:
        """The pair after hh answered. If the journal fails here, the pair stays 'unknown': never sent again."""
        try:
            self.state.batch_mark(op, nid, status, self._clock(), **fields)
        except sqlite3.Error as exc:
            report["warning"] = (f"The local journal could not record response {nid} ({type(exc).__name__}); it "
                                 "is kept as waiting for a check, so the batch does not send to it again.")

    def _finish_batch(self, draft: Draft, report: dict) -> None:
        """After the run: where the batch stands and what to do next. The draft is done when all it held went out;
        otherwise it goes back: confirmed again (a new approval) while it is fresh, it sends the rest, or says which
        of its responses wait for a check."""
        op = draft.preview["operation"]
        try:
            view = batch_view(draft, self.state)
            report["remaining"] = [i["negotiation_id"] for i in view["todo"]]
            report["needs_check"] = view["unknown"]
            report["left_out"] = [{"negotiation_id": n, "why": "another batch sent this text to it" if s == "sent" else
                                   "another batch is sending this text to it, or may have sent it"}
                                  for n, s in view["taken"].items()]
            report["sent_total"] = view["sent"]
            open_ = (report["remaining"] or set(view["unknown"]) & set(draft.payload["negotiation_ids"])
                     or "unknown" in view["taken"].values())
            if open_:     # confirmed again, it sends what came free, or names what waits for a check
                self.gate.release(draft, unclear=False)
            else:
                self.gate.done(draft, {"operation": op, "sent": report["sent"]})
        except (sqlite3.Error, ConfirmError) as exc:
            report.setdefault("remaining", [])
            report.setdefault("needs_check", [])
            report["warning"] = (f"The local journal could not be read or the draft closed ({type(exc).__name__}); "
                                 f"make a new draft with operation={op} to see what is left.")
        report["next"] = _batch_next(report, op)

    async def preview(self, draft_id: str, kind: str, payload: dict) -> str:
        """What the human is asked to approve, for a draft that this confirmation may execute (ConfirmError otherwise)."""
        if str(draft_id) in self._done_unlogged:
            raise ConfirmError("used", "This draft was already confirmed and done.")
        employer, manager = await self.client.current_account()
        draft = self.gate.check(draft_id, kind, payload, employer, manager)
        return batch_preview(draft, self.state) if kind == BATCH else preview_text(draft)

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
            await self._approved(draft, approve, preview_text(draft))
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
    async def _approved(draft: Draft, approve: Approve, preview: str) -> None:
        if not await approve(draft, preview):
            raise ConfirmError("not_approved", "Not sent: the human did not approve it (declined, cancelled or no "
                                               "answer), or what the question showed changed before it went out. The "
                                               "draft stays; it can be confirmed again while it is fresh.")


def code(value) -> str:
    """A value hh answered with, shown only when it has the shape of one of hh's codes."""
    return str(value) if _SAFE.match(str(value)) else "an unexpected value"


def reason(exc: BaseException) -> str:
    """Why a pair was not sent, safe to show: hh's codes, a refusal written for the model, or the type."""
    if isinstance(exc, (hh.HHError, hh.HHAuthError, hh.NoChatError)):
        return str(exc)
    if isinstance(exc, (hh.UnsafeId, hh.UnsafeURL)):
        return "hh gave a chat id or link of an unexpected shape"
    return type(exc).__name__


def _stop(report: dict, item: dict, why: str) -> bool:
    report["stopped"] = {"negotiation_id": item["negotiation_id"], "candidate": item.get("candidate"),
                         "vacancy": item.get("vacancy"), "reason": why}
    return True


def _batch_next(report: dict, operation: str) -> str:
    left, check, stopped = report.get("remaining") or [], report.get("needs_check") or [], report.get("stopped")
    parts = []
    if stopped:
        parts.append(f"Stopped at response {stopped['negotiation_id']} ({stopped['candidate']}): {stopped['reason']}")
    elif not left:
        parts.append(f"Sent to {len(report['sent'])} now; nothing of this draft is left.")
    if check:
        parts.append(f"Waiting for a check in hh: {', '.join(check)} — hh may have their message; the batch does "
                     "not send to them again.")
    if report.get("left_out"):
        parts.append("Left out, another batch has them: "
                     + ", ".join(x["negotiation_id"] for x in report["left_out"]) + ".")
    if left:
        parts.append(f"{len(left)} responses are left. To go on, confirm this draft again with the same values "
                     f"while it is fresh (a new approval of the human), or after it expired make a new draft with "
                     f"operation={operation} and the same text. Leave out a response hh does not let you write to.")
    return " ".join(parts)


def refused_by_hh(exc: BaseException) -> bool:
    """True when the write surely did not happen: hh answered with a refusal (4xx, 429 included), or the request
    never left (lost sign-in, no chat, the stage moved, an unsafe URL, writes off, a refusal of ours made before the
    write). Anything else — no answer, 5xx, a cancelled call — may have gone through."""
    if isinstance(exc, hh.HHError):
        return exc.status < 500
    return isinstance(exc, (hh.HHAuthError, hh.NoChatError, hh.StageActionError, hh.UnsafeURL, hh.UnsafeId,
                            hh.VacancyWritesDisabled, Refused))


def setup_guide_text() -> str:
    """docs/setup/hh.md: from the installed package, or from the source tree when run from a checkout."""
    packaged = Path(__file__).parent / "_data" / "setup" / "hh.md"
    source = Path(__file__).resolve().parents[1] / "docs" / "setup" / "hh.md"
    for path in (packaged, source):
        if path.exists():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError("docs/setup/hh.md is not in this installation")

