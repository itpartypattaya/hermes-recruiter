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

A stage batch (`stage_batch_*`) moves up to BATCH_MAX responses to one stage by one hh action and, with a text, sends
them one message: for each response the stage first (hh documents that order), the message only once the response is
on the new stage. A stage change needs no reservation: it is a state, read before the request and read back when hh
gives no clear answer, so a repeat finds it done; the message is reserved as in a batch of messages. A pair whose
stage changed and whose message was refused waits as `staged`: going on sends only the message.

A pair waiting for a check is marked by a person who looked at its chat in hh (`batch_check_*`, a write of its own
with the person's approval): the message is there → sent; it is not → the batch may send it again, under a new
approval, with the same idempotency key.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

from recruiter.assess.source import _clean, _safe, _safe_company, from_hh_resume
from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import _SAFE, HHConfig
from recruiter.core.confirm import OTHER_EMPLOYER, OTHER_MANAGER, STALE_S, TTL_SECONDS, ConfirmError, Draft, Gate
from recruiter.core.home import ensure_dir
from recruiter.core.state import State
from recruiter.vacancy import publish as vacancy

MESSAGE = "hh_message"
STAGE = "hh_stage"
BATCH = "hh_message_batch"
STAGE_BATCH = "hh_stage_batch"
BATCHES = (BATCH, STAGE_BATCH)
BATCH_CHECK = "hh_batch_check"
BATCH_MAX = 20
JOURNAL_DAYS = 180          # rows of the batch journal untouched this long go


class Refused(ValueError):
    """A request the tools refuse with a reason the model should read (empty text, hh does not allow writing)."""


FULL_RESUME = "RECRUITER_HH_FULL_RESUME"
# Left out of the resume as hh returns it, which the model gets only with FULL_RESUME switched on by the owner. Without
# it the resume is the text of recruiter.assess.source.from_hh_resume: allowed fields only, and the name
# as the list of responses gives it with the birth date.
RESUME_DROP = ("photo", "actions", "download", "paid_services", "owner", "negotiations_history")
PERSONAL_NOTE = ("The fields with the candidate's contacts, gender, citizenship, recommenders and links are left out, "
                 "and contacts typed into the text are cut out. The human sees them at `url` on hh.ru.")
PDF_OFF = ("The resume PDF holds the candidate's name and contacts, so it is not downloaded here unless the owner of "
           "this installation sets " + FULL_RESUME + "=1. hh was not asked and no view was spent. Give the human the "
           "link to open and download it on hh.ru: {url}")
# What a full resume costs on hh, in every hh_resume result (the tool descriptions of both shells say it too).
VIEW_LIMIT_NOTE = ("Opening the full resume of a response the manager has not opened yet (resume_viewed: false in "
                   "hh_responses) spends one view of the employer's daily resume-view limit on hh. Sort candidates by "
                   "the hh_responses preview and open full resumes only for those it does not settle; before opening "
                   "several, tell the human how many.")

# What the model is told when hh gave no clear answer to a write that is not safe to repeat with a new draft.
MAY_HAVE = {
    MESSAGE: "hh gave no clear answer, so the message may have been sent. Ask the human to look into the chat in hh "
             "before anything else. Confirming this same draft again while it is fresh is safe: hh does not take one "
             "message twice. A new draft warns the human about this attempt.",
    vacancy.SAVE: "hh gave no clear answer, so the vacancy draft may have been saved. Ask the human to look at the "
                  "drafts in the hh account before saving it again.",
}

SAME_MESSAGE_S = 86400      # the same words within a day of a lost attempt are its repeat; later, a new message

# The shell's way to ask the human: gets the draft and the preview text, returns True only on approval.
Approve = Callable[[Draft, str], Awaitable[bool]]


def preview_text(draft: Draft) -> str:
    """What the human approves (Russian: the people who approve are recruiters on hh.ru). The same for every
    channel; how to answer is added by the channel (a box in the client's form, buttons in Telegram)."""
    if draft.kind in vacancy.KINDS:
        return vacancy.text(draft)
    if draft.kind == BATCH_CHECK:
        return check_preview_text(draft)
    p, v = draft.payload, draft.preview
    who = f"{v.get('candidate', '?')}, вакансия «{v.get('vacancy') or '?'}», отклик {p['negotiation_id']}"
    tail = f"\n\nЧерновик {draft.digest[:8]}."
    if draft.kind == MESSAGE:
        warning = f"{v['warning']}\n" if v.get("warning") else ""
        return f"{warning}Отправить сообщение кандидату — {who}:\n\n{p['text']}{tail}"
    return (f"Сменить стадию отклика — {who}: «{v.get('from_state') or '?'}» → «{v.get('to_state') or p['action']}» "
            f"(действие {p['action']}). Кандидат это увидит.{tail}")


def normalize_text(text: str) -> str:
    lines = str("" if text is None else text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def _ids(value) -> list[str]:
    """A list of ids as the model passed it: in order, each once; anything but a list is none."""
    return list(dict.fromkeys(str(i) for i in value)) if isinstance(value, (list, tuple)) else []


def batch_payload(negotiation_ids, text) -> dict:
    """What a batch draft holds and its confirmation repeats: the responses in order, each once, and the text."""
    return {"negotiation_ids": _ids(negotiation_ids), "text": normalize_text(text or "")}


def stage_batch_payload(negotiation_ids, action, text) -> dict:
    """…of a stage batch: also the hh action; the text may be empty (a stage change without a message)."""
    return {**batch_payload(negotiation_ids, text), "action": str(action or "").strip()}


def check_payload(operation, delivered, not_delivered) -> dict:
    """What a mark after a check by hand holds: the batch and the responses by what the person found."""
    return {"operation": str(operation or ""), "delivered": _ids(delivered), "not_delivered": _ids(not_delivered)}


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _candidates(n: int) -> str:
    return f"{n} кандидату" if n % 10 == 1 and n % 100 != 11 else f"{n} кандидатам"


def _responses(n: int) -> str:
    return f"{n} отклика" if n % 10 == 1 and n % 100 != 11 else f"{n} откликов"


def _again(item: dict) -> str:
    """The mark of a response sent again after a person's check: with the attempt it will be, so an approval of one
    repeat is not the same text as an approval of a later one."""
    return f", повторно после сверки (попытка {int(item.get('attempt') or 0) + 1})"


def _account_line(account: dict) -> str:
    return f"аккаунт hh: {account.get('employer_name') or '?'}, менеджер {account.get('manager_name') or '?'}"


def batch_preview_text(account: dict, items: list[dict], text: str, operation: str, digest: str, sent: int = 0,
                       unknown: int = 0) -> str:
    """What the human approves for a batch (Russian, like the single previews): the hh account, how many and who —
    by vacancy, with each name and response id —, the text once, and how far the batch got. Compact: Hermes in
    Telegram shows 500 characters. `items` come grouped by vacancy (the draft orders them so), numbered in the order
    they are sent. The responses waiting for a check are counted, not named: their ids are in the tool's result."""
    lines = [f"Отправить одно сообщение {_candidates(len(items))} — {_account_line(account)}."]
    vacancy = None
    for n, item in enumerate(items, 1):
        if n == 1 or item.get("vacancy") != vacancy:
            vacancy = item.get("vacancy")
            lines.append(f"Вакансия «{vacancy or '?'}»:")
        lines.append(f"{n}. {item.get('candidate') or '?'} — отклик {item['negotiation_id']}"
                     + (_again(item) if item.get("recheck") else ""))
    lines += ["Кандидаты получат это сообщение:", text]
    if sent or unknown:
        lines.append(f"Уже отправлено в этом пакете: {sent}."
                     + (f" Ждут ручной сверки в hh: {unknown}." if unknown else ""))
    lines.append(f"Пакет {operation[:8]}, черновик {digest[:8]}.")
    return "\n".join(lines)


def stage_batch_preview_text(account: dict, items: list[dict], text: str, action: str, operation: str, digest: str,
                             done: int = 0, unknown: int = 0) -> str:
    """What the human approves for a stage batch (Russian): the account, how many and who — by vacancy, with each
    name, response id and stage now —, the stage they go to, the text once if there is one, and how far the batch
    got. A response whose stage was changed already, or that is on the new stage, says so: only its message is left."""
    targets = {i.get("to_state") or "?" for i in items}
    one = len(targets) == 1
    lines = [f"Сменить стадию {_responses(len(items))}" + (f" на «{next(iter(targets))}»" if one else "")
             + f" (действие {action})" + (" и отправить одно сообщение" if text else "")
             + f" — {_account_line(account)}."]
    vacancy = None
    for n, item in enumerate(items, 1):
        if n == 1 or item.get("vacancy") != vacancy:
            vacancy = item.get("vacancy")
            lines.append(f"Вакансия «{vacancy or '?'}»:")
        if item.get("staged"):
            where = "стадия уже сменена"
        elif item.get("already"):
            where = f"уже «{item.get('to_state') or '?'}»"
        else:
            where = f"сейчас «{item.get('from_state') or '?'}»" + ("" if one else f" → «{item.get('to_state') or '?'}»")
        lines.append(f"{n}. {item.get('candidate') or '?'} — отклик {item['negotiation_id']}, {where}"
                     + (_again(item) if item.get("recheck") else ""))
    lines += ["Кандидаты увидят смену стадии и получат это сообщение:", text] if text else \
        ["Кандидаты увидят смену стадии."]
    if done or unknown:
        lines.append(f"Уже сделано в этом пакете: {done}." + (f" Ждут ручной сверки в hh: {unknown}." if unknown else ""))
    lines.append(f"Пакет {operation[:8]}, черновик {digest[:8]}.")
    return "\n".join(lines)


def check_preview_text(draft: Draft) -> str:
    """What the human approves to mark responses of a batch after checking their chats in the hh account."""
    p, v = draft.payload, draft.preview
    names = {i["negotiation_id"]: i.get("candidate") or "?" for i in v.get("items") or []}
    lines = [f"Отметить по вашей проверке в кабинете hh — пакет {p['operation'][:8]}, "
             f"{_account_line(v.get('account') or {})}."]
    n = 0
    for key, head in (("delivered", "Сообщение в чате есть — больше не отправлять:"),
                      ("not_delivered", "Сообщения в чате нет — можно отправить снова (новым черновиком пакета и "
                                        "новым одобрением):")):
        if p[key]:
            lines.append(head)
            for nid in p[key]:
                n += 1
                lines.append(f"{n}. {names.get(nid, '?')} — отклик {nid}")
    lines.append(f"Черновик {draft.digest[:8]}.")
    return "\n".join(lines)


def batch_view(draft: Draft, state: State) -> dict:
    """A batch draft as the journal stands now. todo: its items to do now, in its order — pending in its batch (in a
    stage batch also staged: the message is left), and not sent (or being sent, or maybe sent) this text by another
    batch; each flagged `staged` and `recheck` (marked «not there» after a check) as the journal says; taken: its open
    responses that another batch holds with the same text, with that batch's status; sent: how many pairs of its batch
    are done; unknown: the responses of its batch that wait for a check. Each todo item also carries the pair's
    attempt count: its message goes only at that count (see State.batch_reserve)."""
    op = draft.preview["operation"]
    rows = {r["negotiation"]: r for r in state.batch_items(op)}
    open_ = ("pending", "staged") if draft.kind == STAGE_BATCH else ("pending",)
    items = [dict(i, staged=rows[n]["status"] == "staged", recheck=rows[n]["checked"] == "not_delivered",
                  attempt=rows[n]["attempt"])
             for i in draft.preview["items"] if (n := i["negotiation_id"]) in rows and rows[n]["status"] in open_]
    text = draft.payload["text"]
    taken = state.batch_elsewhere(draft.employer, text_digest(text), [i["negotiation_id"] for i in items], op) \
        if items and text else {}
    return {"todo": [i for i in items if i["negotiation_id"] not in taken], "taken": taken,
            "sent": sum(1 for r in rows.values() if r["status"] == "sent"),
            "unknown": [n for n, r in rows.items() if r["status"] == "unknown"]}


def batch_text(draft: Draft, view: dict) -> str:
    """The preview of a batch draft for this view; ConfirmError when nothing is left to do."""
    if not view["todo"]:
        raise ConfirmError("used", nothing_left(view))
    account, op = draft.preview.get("account") or {}, draft.preview["operation"]
    if draft.kind == STAGE_BATCH:
        return stage_batch_preview_text(account, view["todo"], draft.payload["text"], draft.payload["action"], op,
                                        draft.digest, view["sent"], len(view["unknown"]))
    return batch_preview_text(account, view["todo"], draft.payload["text"], op, draft.digest, view["sent"],
                              len(view["unknown"]))


def batch_preview(draft: Draft, state: State) -> str:
    """The preview of a batch draft as the journal stands now; ConfirmError when nothing is left to do."""
    return batch_text(draft, batch_view(draft, state))


def nothing_left(view: dict) -> str:
    out = ("Nothing left to send in this draft: each of its responses was sent, waits for a check in hh or got this "
           "text from another batch. Nothing was sent now.")
    if view["unknown"]:
        out += f" Waiting for a check in hh (the message may be there): {', '.join(view['unknown'])}."
    return out


def _batch_size(ids: list[str]) -> None:
    if not ids:
        raise Refused("No responses given: pass negotiation_ids, a list of hh response ids.")
    if len(ids) > BATCH_MAX:
        raise Refused(f"A batch holds at most {BATCH_MAX} responses ({len(ids)} given); split the list.")


def _item(nid: str, item: dict) -> dict:
    """What a batch draft keeps of a response: who, which vacancy, its stage now."""
    state, vac = item.get("employer_state") or {}, item.get("vacancy") or {}
    return {"negotiation_id": nid, "candidate": person(item.get("resume")), "vacancy": vac.get("name"),
            "vacancy_id": vac.get("id"), "from_state_id": state.get("id"), "from_state": state.get("name")}


def _writable(item: dict, nid: str, problems: list[str]) -> bool:
    """Can the response get a message now? If not, the problem is noted."""
    status = item.get("messaging_status")
    if item.get("chat_id") is None:
        problems.append(f"{nid}: no chat on hh")
    elif status not in (None, "ok"):
        problems.append(f"{nid}: hh does not let you write there now (messaging_status: {code(status)})")
    else:
        return True
    return False


def _target(item: dict, action: str, row, problems: list[str], nid: str) -> tuple[str, str] | None:
    """The stage (id, name) a stage batch moves the response to, or None with the problem noted: the stage hh names
    for the action. A response of the batch already on the batch's stage needs the action no more; one whose stage
    the batch changed must still be on it."""
    now_at = item.get("employer_state") or {}
    if row is not None and row["to_state"]:
        if row["status"] == "staged" and now_at.get("id") != row["to_state"]:
            problems.append(f"{nid}: moved to another stage ({code(now_at.get('id'))}) after this batch changed it")
            return None
        if now_at.get("id") == row["to_state"]:
            return row["to_state"], now_at.get("name") or row["to_state"]
    try:
        found = hh.find_action(item, action)
    except hh.StageActionError as exc:
        problems.append(f"{nid}: {exc} Its stage now: {code(now_at.get('id'))}")
        return None
    target = found.get("resulting_employer_state") or {}
    if not target.get("id"):
        problems.append(f"{nid}: hh does not say which stage the action {action} leads to")
        return None
    if row is not None and row["to_state"] and target["id"] != row["to_state"]:
        problems.append(f"{nid}: the action {action} leads to another stage now than when this batch began")
        return None
    return str(target["id"]), str(target.get("name") or target["id"])


def _grouped(items: list[dict]) -> list[dict]:
    """The items with each vacancy's responses together, vacancies in the order they first appear."""
    order = list(dict.fromkeys(i.get("vacancy_id") for i in items))
    return sorted(items, key=lambda i: order.index(i.get("vacancy_id")))


def person(resume: dict | None) -> str:
    resume = resume or {}
    name = " ".join(x for x in (resume.get("last_name"), resume.get("first_name")) if x)
    return name or "(name hidden by hh)"


def resume_url(resume_id: str) -> str:
    """Where the human opens the resume: built from the id, so nothing else of hh's answer travels with it."""
    return f"https://hh.ru/resume/{hh.seg(resume_id)}"


def _names(items) -> list:
    return [i["name"] for i in items or [] if i.get("name")]


def _job(job: dict) -> dict:
    """One job of the resume preview in a list of responses (hh gives it there without the description)."""
    return {"position": _safe(job.get("position")) or None,
            "company": _safe_company(job.get("company") or (job.get("employer") or {}).get("name")) or None,
            "area": (job.get("area") or {}).get("name"),
            "start": job.get("start"), "end": job.get("end"),
            "industries": _names(job.get("industries"))}


def response_view(item: dict) -> dict:
    """A response with the resume preview hh carries in it, enough to sort candidates without opening their full
    resumes (opening one the manager has not opened yet spends a view of hh's daily limit). Names come as one line;
    the photo, links, the owner's comments, gender and citizenship are not passed on, and contacts the candidate typed
    into a position, a company, a skill or an education are cut out."""
    resume = item.get("resume") or {}
    salary = resume.get("salary") or {}
    education = resume.get("education") or {}
    relevant = item.get("relevant_experience") or {}
    test = item.get("test_result") or {}
    return {
        "negotiation_id": item.get("id"),
        "created_at": item.get("created_at"),
        "state": (item.get("employer_state") or item.get("state") or {}).get("id"),
        "has_updates": item.get("has_updates"),
        "chat": item.get("chat_id") is not None,
        "messaging_status": item.get("messaging_status"),
        "candidate": person(resume),
        "resume_id": resume.get("id"),
        "resume_viewed": resume.get("viewed"),
        "resume_updated_at": resume.get("updated_at"),
        "title": _safe(resume.get("title")) or None,
        "age": resume.get("age"),
        "area": (resume.get("area") or {}).get("name"),
        "salary": ({"amount": salary["amount"], "currency": salary.get("currency")}
                   if salary.get("amount") is not None else None),
        "experience_months": (resume.get("total_experience") or {}).get("months"),
        "jobs": [_job(j) for j in resume.get("experience") or []],
        "education": ({"level": (education.get("level") or {}).get("name"),
                       "places": [{"name": _safe(e.get("name")) or None,
                                   "faculty": _safe(e.get("organization")) or None,
                                   "speciality": _safe(e.get("result")) or None, "year": e.get("year")}
                                  for e in education.get("primary") or []]}
                      if education else None),
        "skills": [_safe(s) for s in resume.get("skill_set") or []],
        "employment_form": _names(resume.get("employment_form")),
        "work_format": _names(resume.get("work_format")),
        "relevant_experience": ({"total_months": relevant.get("total_months"),
                                 "matches_vacancy_requirements": relevant.get("vacancy_requirements_match"),
                                 "outdated": relevant.get("outdated"),
                                 "jobs": [{"position": _safe(e.get("position")) or None,
                                           "company": _safe_company((e.get("employer") or {}).get("company_name"))
                                           or None,
                                           "months": e.get("months")}
                                          for e in relevant.get("experiences") or []]}
                                if relevant else None),
        "test_result": {"score": test.get("score"), "mark": test.get("mark")} if test else None,
        "actions": [a.get("id") for a in item.get("actions") or [] if a.get("enabled") and not a.get("hidden")],
    }


class RecruiterService:
    def __init__(self, cfg: HHConfig, state: State | None = None, session: str | None = None,
                 client: hh.HHClient | None = None, clock=time.time, one_approval: bool = False):
        self.cfg = cfg
        self._one_approval = one_approval       # the shell takes one approval per batch draft: the rest is drafted anew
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
                                              per_page=max(1, min(int(per_page), hh.NEGOTIATIONS_PAGE)))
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
        self.client.drop_old_resume_pdfs(self.pdf_dir)
        data = await self.client.resume(resume_id)
        if self.cfg.full_resume:
            return {**{k: v for k, v in data.items() if k not in RESUME_DROP}, "view_limit_note": VIEW_LIMIT_NOTE}
        return {"id": str(resume_id), "candidate": person(data), "birth_date": _clean(data.get("birth_date")) or None,
                "url": resume_url(resume_id), "resume": from_hh_resume(data).text,
                "personal_data_note": PERSONAL_NOTE, "view_limit_note": VIEW_LIMIT_NOTE}

    async def resume_pdf(self, resume_id: str) -> dict:
        if not self.cfg.full_resume:
            self.client.drop_old_resume_pdfs(self.pdf_dir)     # those saved while it was allowed
            raise Refused(PDF_OFF.format(url=resume_url(resume_id)))
        return {"path": str(await self.client.download_resume_pdf(resume_id, self.pdf_dir))}

    @property
    def pdf_dir(self) -> Path:
        return self.cfg.home / "cache" / "resumes"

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
        employer, manager = await self.client.current_account()
        preview = {"candidate": person(item.get("resume")), "vacancy": (item.get("vacancy") or {}).get("name")}
        lost = self.lost_messages(employer, str(negotiation_id))
        if lost:
            same = next((x for x in lost if x["digest"] == text_digest(text)), None)
            shown = vacancy.when((same or lost[0])["at"])
            # one line of Hermes's card (56 characters): a longer one would push the message itself off it
            preview.update(unclear=[x["draft"] for x in lost if x["draft"]], warned_of=[x["id"] for x in lost],
                           warning=f"⚠ Сообщение от {shown[:5]}{shown[10:]} могло дойти, см. чат hh")
            if same and self._clock() - same["at"] < SAME_MESSAGE_S:
                preview["key_of"] = same["key_of"]       # hh that has the message does not take it again
        elif self.state.batch_elsewhere(employer, text_digest(text), [str(negotiation_id)], ""):
            preview["warning"] = "⚠ Этот текст кандидату уже отправлен, см. чат hh"
        draft = self.gate.draft(MESSAGE, {"negotiation_id": str(negotiation_id), "text": text}, preview, employer, manager)
        waiting = sorted({x["key_of"] for x in lost if not x["draft"]} - {preview.get("key_of")})
        return {**({"warning": preview["warning"]} if "warning" in preview else {}), "draft_id": draft.id,
                "negotiation_id": str(negotiation_id), "text": text,
                "candidate": person(item.get("resume")), "vacancy": (item.get("vacancy") or {}).get("name"),
                "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the candidate, the vacancy and the text exactly as above. When the human "
                        "wants it sent, call hh_message_confirm with the same draft_id, negotiation_id and text; "
                        "the server then asks the human to approve it in the client."
                        + (f" The lost message was of a batch (operation {', '.join(waiting)}): when the human has "
                           "looked into the chat, record it with hh_batch_check_draft, or every message to this "
                           "candidate is warned about." if waiting else "")}

    async def message_confirm(self, draft_id: str, negotiation_id: str, text: str, approve: Approve) -> dict:
        payload = {"negotiation_id": str(negotiation_id), "text": normalize_text(text)}

        async def send(draft: Draft) -> tuple[dict, dict]:
            nid, text = draft.payload["negotiation_id"], draft.payload["text"]
            newer = {x["id"] for x in self.lost_messages(draft.employer, nid)} - {draft.id}
            if newer - set(draft.preview.get("warned_of") or []):
                raise Refused("Nothing was sent: after this draft was made, another message to this response got no clear "
                              "answer from hh and may have been sent. Ask the human to look into the chat in hh; a new "
                              "draft shows them the warning.")
            if not draft.preview.get("warning") and self.state.batch_elsewhere(draft.employer, text_digest(text), [nid], ""):
                raise Refused("Nothing was sent: this candidate got this text after the draft was made. If the human "
                              "wants it sent once more, make a new draft: it warns them.")
            try:
                chat = await self.client.chat_of(nid)
            except Exception as exc:
                if refused_by_hh(exc):
                    raise
                raise Refused(f"Nothing was sent: hh did not answer about the chat ({reason(exc)}). Confirm this draft "
                              "again.") from exc         # only the message itself can leave the outcome unclear
            key = hh.message_key(draft.preview.get("key_of") or draft.id, nid)
            answer = await self.client.send_chat_message(nid, text, key, chat)
            out = {"sent": True, "negotiation_id": nid, "message_id": answer.get("id")}
            if draft.preview.get("key_of"):        # the same key: what a batch waits to hear about is there now
                self.state.batch_mark(draft.preview["key_of"], nid, "sent", self._clock())
            if answer.get("already_sent"):
                out["already_there"] = ("hh has this message from an earlier attempt, so the candidate has it once; "
                                        "nothing new was sent.")
            return {"message_id": answer.get("id"), "idempotency_key": key}, out
        return await self._confirm(draft_id, MESSAGE, payload, approve, send)

    # ── stage of a response ──────────────────────────────────────────────────

    async def stage_draft(self, negotiation_id: str, action: str) -> dict:
        item = await self.client.negotiation(str(negotiation_id))
        found = hh.find_action(item, action)
        to_state = found.get("resulting_employer_state") if isinstance(found.get("resulting_employer_state"), dict) else {}
        if not to_state.get("id"):
            raise hh.StageActionError(f"hh does not say which stage the action {action!r} leads to, so there is nothing "
                                      "true to show the person; no draft was made.")
        draft = self.gate.draft(STAGE, {"negotiation_id": str(negotiation_id), "action": action},
                                {"candidate": person(item.get("resume")),
                                 "vacancy": (item.get("vacancy") or {}).get("name"),
                                 "from_state_id": (item.get("employer_state") or {}).get("id"),
                                 "from_state": (item.get("employer_state") or {}).get("name"),
                                 "to_state": to_state.get("name"),
                                 # the stage the human approves moving to: checked against hh again at the confirmation
                                 "to_state_id": to_state["id"]},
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
            target = draft.preview.get("to_state_id")
            if not target:
                raise hh.StageActionError("This draft does not say which stage its action leads to (an older version "
                                          "made it); nothing was changed. Make a new draft.")
            result = await self.client.change_stage(nid, act, expected_state=draft.preview.get("from_state_id"),
                                                    expected_target=target)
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
        _batch_size(ids)
        account = await self.client.account()
        digest = text_digest(text)
        own = self._batch_of(str(operation), account, digest, "", ids) if operation else {}
        operation = str(operation) if operation else str(uuid.uuid4())
        elsewhere, left_out = self._elsewhere(account, digest, ids, operation)
        todo = [n for n in ids if (n not in own or own[n]["status"] == "pending") and n not in elsewhere]
        sent_before = sum(1 for r in own.values() if r["status"] == "sent")
        unknown = [n for n, r in own.items() if r["status"] == "unknown"]
        if not todo:
            raise Refused(f"Nothing left to send in this list: {sent_before} sent in this batch, "
                          f"{len(unknown)} wait for a check in hh{': ' + ', '.join(unknown) if unknown else ''}, "
                          f"{len(left_out)} got this text already.")
        items, problems = [], []
        for nid in todo:                     # sent and unknown pairs are out already: a closed chat there is no bar
            item = await self._response_or_problem(nid, problems)
            if item is None or not _writable(item, nid, problems):
                continue
            items.append({**_item(nid, item), "to_state_id": None,       # a batch of messages changes no stage
                          **({"recheck": True, "attempt": own[nid]["attempt"]} if nid in own and own[nid]["checked"] == "not_delivered"
                             else {})})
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

    async def stage_batch_draft(self, negotiation_ids, action: str, text: str = "", operation: str | None = None,
                                unfit: Callable[[str], str | None] | None = None) -> dict:
        """A draft of one stage change (hh action `action`) for up to BATCH_MAX responses, with one text to them or
        without. operation: go on with that batch — pairs done or waiting for a check are left out, and a pair whose
        stage was changed keeps only its message. unfit: as in message_batch_draft."""
        payload = stage_batch_payload(negotiation_ids, action, text)
        ids, text, action = payload["negotiation_ids"], payload["text"], payload["action"]
        if not action:
            raise Refused("No action given: pass the hh action of the stage change (from hh_response), e.g. "
                          "discard_by_employer.")
        hh.seg(action)
        _batch_size(ids)
        account = await self.client.account()
        digest = text_digest(text)
        own = self._batch_of(str(operation), account, digest, action, ids) if operation else {}
        operation = str(operation) if operation else str(uuid.uuid4())
        elsewhere, left_out = self._elsewhere(account, digest, ids, operation) if text else ({}, [])
        for x in left_out:
            x["why"] += "; its stage is not changed either: for the stage alone draft it without a text"
        todo = [n for n in ids if (n not in own or own[n]["status"] in ("pending", "staged")) and n not in elsewhere]
        done_before = sum(1 for r in own.values() if r["status"] == "sent")
        unknown = [n for n, r in own.items() if r["status"] == "unknown"]
        if not todo:
            raise Refused(f"Nothing left to do in this list: {done_before} done in this batch, {len(unknown)} wait "
                          f"for a check in hh{': ' + ', '.join(unknown) if unknown else ''}, {len(left_out)} got this "
                          "text already.")
        items, problems = [], []
        for nid in todo:
            item = await self._response_or_problem(nid, problems)
            if item is None:
                continue
            row = own.get(nid)
            now_at = (item.get("employer_state") or {})
            target = _target(item, action, row, problems, nid)
            if target is None or (text and not _writable(item, nid, problems)):
                continue
            items.append({**_item(nid, item), "to_state_id": target[0], "to_state": target[1],
                          **({"staged": True} if row is not None and row["status"] == "staged" else {}),
                          **({"already": True} if now_at.get("id") == target[0] else {}),
                          **({"recheck": True, "attempt": row["attempt"]}
                             if row is not None and row["checked"] == "not_delivered" else {})})
        if problems:
            raise Refused("These responses cannot be moved this way now; leave them out and draft again: "
                          + "; ".join(problems) + ". Nothing was drafted.")
        items = _grouped(items)
        names = {"employer_name": account["employer_name"], "manager_name": account["manager_name"]}
        if unfit:
            self._fits(items, unfit, lambda chosen: stage_batch_preview_text(names, chosen, text, action, operation,
                                                                            "0" * 64, BATCH_MAX, BATCH_MAX))
        now = self._clock()
        self.state.insert_batch_items(operation, account["employer"], account["manager"], digest,
                                      [i["negotiation_id"] for i in items], now, now - JOURNAL_DAYS * 86400, action,
                                      {i["negotiation_id"]: (i["from_state_id"] or "", i["to_state_id"]) for i in items})
        ordered = [i["negotiation_id"] for i in items]
        draft = self.gate.draft(STAGE_BATCH, {"negotiation_ids": ordered, "action": action, "text": text},
                                {"operation": operation, "account": names, "items": items},
                                account["employer"], account["manager"])
        return {"draft_id": draft.id, "operation": operation, "negotiation_ids": ordered, "action": action,
                "text": text, "count": len(items),
                "recipients": [{k: i.get(k) for k in ("negotiation_id", "candidate", "vacancy", "from_state",
                                                      "to_state", "staged", "already")} for i in items],
                "already_done": done_before, "needs_check": unknown, "left_out": left_out,
                "preview": stage_batch_preview_text(names, items, text, action, operation, draft.digest, done_before,
                                                    len(unknown)),
                "expires_in_seconds": TTL_SECONDS,
                "next": "Show the human the preview as it is: the account, every response with its stage, the new "
                        "stage and the text. When the human wants it done, call hh_stage_batch_confirm with the same "
                        "draft_id, negotiation_ids, action and text; the server then asks the human to approve the "
                        "whole batch once."}

    async def _response_or_problem(self, nid: str, problems: list[str]) -> dict | None:
        """The response from hh, or None with the problem noted when hh does not show it to this account."""
        try:
            return await self.client.negotiation(nid)
        except hh.HHError as exc:
            if exc.status not in (403, 404):
                raise
            problems.append(f"{nid}: hh does not show this response ({exc.status})")
            return None

    def _elsewhere(self, account: dict, digest: str, ids: list[str], operation: str) -> tuple[dict, list[dict]]:
        """The responses that got this text already, or may have, and why each is left out."""
        elsewhere = self.state.batch_elsewhere(account["employer"], digest, ids, operation)
        return elsewhere, [{"negotiation_id": n, "why": "got this text already" if elsewhere[n] == "sent" else
                            "may have got this text already (no clear answer from hh): check its chat in hh"}
                           for n in ids if n in elsewhere]

    def _lost_single(self, employer: str, digest: str, nid: str) -> bool:
        return any(x["draft"] and x["digest"] == digest for x in self.lost_messages(employer, nid))

    def _batch_rows(self, operation: str, account: dict) -> dict[str, sqlite3.Row]:
        """The pairs of a batch by response; Refused when there is none or it is not this account's."""
        rows = self.state.batch_items(operation)
        if not rows:
            raise Refused("No batch with this operation here. Leave operation out to start a new batch.")
        if rows[0]["employer"] != account["employer"]:
            raise Refused("This batch was made under another hh employer account than the one signed in now.")
        if rows[0]["manager"] != account["manager"]:
            raise Refused("This batch was started by another hh manager than the one signed in now; only that "
                          "manager can go on with it.")
        return {r["negotiation"]: r for r in rows}

    def _batch_of(self, operation: str, account: dict, digest: str, action: str, ids: list[str]) -> dict:
        """The pairs of the batch being gone on with, by response; Refused when it is not this account's, is of the
        other kind, has another action or text, or lacks some of `ids`."""
        own = self._batch_rows(operation, account)
        first = next(iter(own.values()))
        if bool(first["action"]) != bool(action):
            raise Refused("This operation is a batch of stage changes: go on with hh_stage_batch_draft." if first["action"]
                          else "This operation is a batch of messages: go on with hh_message_batch_draft.")
        if first["action"] != action:
            raise Refused(f"This batch moves responses by the action {first['action']}; pass that action, or leave "
                          "operation out to start a new batch.")
        if first["text_digest"] != digest:
            raise Refused("The text differs from the batch's text. Pass the batch's text exactly, or leave operation "
                          "out to start a new batch with the new text.")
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
        return await self._run_batch(draft_id, BATCH, batch_payload(negotiation_ids, text), approve, self._send_pair,
                                     {"sent": []})

    async def stage_batch_confirm(self, draft_id: str, negotiation_ids, action: str, text: str,
                                  approve: Approve) -> dict:
        """Run a stage batch draft after one approval of the human, in its order, only for the responses the approved
        preview listed: each one's stage, then its message. Stops at the first response hh does not take or that
        moved; what is left goes by confirming again (a new approval)."""
        return await self._run_batch(draft_id, STAGE_BATCH, stage_batch_payload(negotiation_ids, action, text),
                                     approve, self._stage_pair, {"stage_changed": [], "stage_already": [], "sent": []})

    async def _run_batch(self, draft_id: str, kind: str, payload: dict, approve: Approve,
                         pair: Callable[[Draft, dict, dict], Awaitable[bool]], lists: dict) -> dict:
        draft = self.gate.check(draft_id, kind, payload, *await self.client.current_account())
        view = batch_view(draft, self.state)
        shown = batch_text(draft, view)
        self.gate.claim(draft)
        try:              # the account is compared again before each pair: it may be switched while the human answers
            await self._approved(draft, approve, shown)
        except BaseException as exc:
            self._release(draft, exc, unclear=False)
            raise
        report: dict = {"operation": draft.preview["operation"], **lists, "stopped": None}
        try:
            for item in view["todo"]:
                if await pair(draft, item, report):
                    break
        finally:
            self._finish_batch(draft, report)
        return report

    async def _send_pair(self, draft: Draft, item: dict, report: dict) -> bool:
        """One pair of a batch of messages: the account and the chat, then the message. True when the batch stops
        here. Only the POST can leave the pair unclear: everything before it fails with the pair still pending."""
        try:
            if await self.client.current_account() != (draft.employer, draft.manager):
                return _stop(report, item, OTHER_ACCOUNT)
            chat = await self.client.chat_of(item["negotiation_id"])
        except Exception as exc:  # noqa: BLE001 - nothing was reserved or sent: stop and say why
            return _stop(report, item, reason(exc))
        return await self._post(draft, item, report, chat, "pending")

    async def _stage_pair(self, draft: Draft, item: dict, report: dict) -> bool:
        """One response of a stage batch: the account and the response, its stage (unless the batch changed it
        already), then its message if the batch has a text. True when the batch stops here. The stage needs no
        reservation: it is read before the request and read back without a clear answer, so a repeat finds it done."""
        op, nid, text = draft.preview["operation"], item["negotiation_id"], draft.payload["text"]
        try:
            if await self.client.current_account() != (draft.employer, draft.manager):
                return _stop(report, item, OTHER_ACCOUNT)
            response = await self.client.negotiation(nid)
        except Exception as exc:  # noqa: BLE001 - nothing was changed or sent: stop and say why
            return _stop(report, item, reason(exc))
        now_at = (response.get("employer_state") or {}).get("id")
        if item.get("staged"):
            if now_at != item["to_state_id"]:
                return _stop(report, item, f"The response moved to another stage ({code(now_at)}) after this batch "
                                           "changed it; its message was not sent.")
        else:
            row = self.state.batch_item(op, nid)
            if row is None or row["status"] != "pending":
                return False      # another run of this batch did it meanwhile: what the person did since stands
            if text and self.state.batch_elsewhere(draft.employer, text_digest(text), [nid], op):
                return False      # another batch sent this text to it (or is sending it) meanwhile: its stage stays
            if now_at == item["to_state_id"]:
                stage = "already"
            elif now_at != item["from_state_id"]:
                return _stop(report, item, f"The response moved to another stage ({code(now_at)}) since the preview; "
                                           "nothing was changed for it.")
            else:
                stage = await self._change_stage(draft, item, response, report)
                if stage is None:
                    return True
            try:
                self.state.batch_staged(op, nid, stage, not text, self._clock())
            except sqlite3.Error as exc:
                return _stop(report, item, f"The stage is changed, but the local journal could not record it "
                                           f"({type(exc).__name__}); its message was not sent.")
            report["stage_changed" if stage == "changed" else "stage_already"].append(nid)
            if not text:
                return False
        chat = response.get("chat_id")
        if chat in (None, ""):
            return _stop(report, item, f"Response {nid} has no chat on hh now; its stage is changed, its message was "
                                       "not sent.")
        return await self._post(draft, item, report, chat, "staged")

    async def _change_stage(self, draft: Draft, item: dict, response: dict, report: dict) -> str | None:
        """The stage change of one response, by the action hh lists for it now: 'changed' when hh answered 204;
        'already' when the answer was not clear but the response is on the new stage when read back (who moved it is
        not known); None when the batch stops here — hh refused, or the response is not on the new stage after an
        unclear answer: no second request is sent now."""
        try:
            action = hh.find_action(response, draft.payload["action"])
            if str((action.get("resulting_employer_state") or {}).get("id")) != item["to_state_id"]:
                _stop(report, item, "hh now leads this action to another stage than the preview showed; nothing was "
                                    "changed for it.")
                return None
        except hh.StageActionError as exc:
            _stop(report, item, str(exc))
            return None
        try:
            status = await self.client.run_action(action)
            why = f"hh answered {status}, not 204"
        except Exception as exc:  # noqa: BLE001 - a clear refusal stops here; anything else is read back
            clear = 400 <= exc.status < 500 and exc.status != 409 if isinstance(exc, hh.HHError) else refused_by_hh(exc)
            if clear:
                _stop(report, item, reason(exc))
                return None
            status, why = None, reason(exc)
        if status == 204:
            return "changed"
        try:
            back = await self.client.negotiation(item["negotiation_id"])
        except Exception:  # noqa: BLE001 - not read back: as unclear as before
            back = {}
        if (back.get("employer_state") or {}).get("id") == item["to_state_id"]:
            return "already"
        _stop(report, item, f"hh gave no clear answer to the stage change ({why}) and the response is not on the new "
                            "stage now; nothing more was done for it. Going on later reads its stage first.")
        return None

    async def _post(self, draft: Draft, item: dict, report: dict, chat, back: str) -> bool:
        """The message of one pair: the reservation (from `back`: pending, or staged in a stage batch), the POST, the
        journal. True when the batch stops here."""
        op, nid = draft.preview["operation"], item["negotiation_id"]
        try:
            if self._lost_single(draft.employer, text_digest(draft.payload["text"]), nid):
                return _stop(report, item, "a single message with this text may have reached it since the preview; the "
                                           "human checks its chat in hh")
            if self.state.message_confirming(draft.employer, nid, text_digest(draft.payload["text"])):
                return _stop(report, item, "a single message with this text to it is being confirmed right now")
            if self.state.batch_elsewhere(draft.employer, text_digest(draft.payload["text"]), [nid], op):
                return False          # it got the text, singly too, since the preview
            if not self.state.batch_reserve(op, nid, self._clock(), back, item.get("attempt")):
                return False          # another confirmation took it, it was tried since the preview, or another
                # batch sent this text to it
        except sqlite3.Error as exc:
            return _stop(report, item, f"The local journal could not be written ({type(exc).__name__}); nothing was "
                                       "sent to this response.")
        try:
            status, answer = await self.client.post_chat_message(chat, draft.payload["text"], hh.message_key(op, nid))
        except Exception as exc:  # noqa: BLE001 - the pair's outcome is recorded and the batch stops
            surely_not = refused_by_hh(exc) and not (isinstance(exc, hh.HHError) and (exc.status == 409
                                                                                      or exc.status < 400))
            self._mark(op, nid, back if surely_not else "unknown", report, error=type(exc).__name__)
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
        """After the run: where the batch stands and what to do next. The draft is done when all it held is done;
        otherwise it goes back: confirmed again (a new approval) while it is fresh, it does the rest, or says which
        of its responses wait for a check."""
        op = draft.preview["operation"]
        try:
            view = batch_view(draft, self.state)
            report["remaining"] = [i["negotiation_id"] for i in view["todo"]]
            report["needs_check"] = view["unknown"]
            report["left_out"] = [{"negotiation_id": n, "why": "got this text already" if s == "sent" else
                                   "another batch or a single message may have brought this text to it"}
                                  for n, s in view["taken"].items()]
            report["sent_total" if draft.kind == BATCH else "done_total"] = view["sent"]
            open_ = (report["remaining"] or set(view["unknown"]) & set(draft.payload["negotiation_ids"])
                     or "unknown" in view["taken"].values())
            if open_:     # confirmed again, it does what came free, or names what waits for a check
                self.gate.release(draft, unclear=False)
            else:
                self.gate.done(draft, {"operation": op, "sent": report["sent"],
                                       **({"staged": report["stage_changed"]} if draft.kind == STAGE_BATCH else {})})
        except (sqlite3.Error, ConfirmError) as exc:
            report.setdefault("remaining", [])
            report.setdefault("needs_check", [])
            report["warning"] = (f"The local journal could not be read or the draft closed ({type(exc).__name__}); "
                                 f"make a new draft with operation={op} to see what is left.")
        report["next"] = _batch_next(report, op, draft.kind, self._one_approval)

    # ── a check by hand of what hh gave no clear answer to ──────────────────────

    async def batch_check_draft(self, operation, delivered=None, not_delivered=None,
                                unfit: Callable[[str], str | None] | None = None) -> dict:
        """A draft of a person's marks on responses of a batch that wait for a check, after they looked at the chats
        in the hh account: delivered — the message is there; not_delivered — it is not."""
        payload = check_payload(operation, delivered, not_delivered)
        op, yes, no = payload["operation"], payload["delivered"], payload["not_delivered"]
        if not yes and not no:
            raise Refused("Name the responses the person checked: delivered (the message is in the chat) and/or "
                          "not_delivered (it is not).")
        if set(yes) & set(no):
            raise Refused(f"Both delivered and not: {', '.join(sorted(set(yes) & set(no)))}. Ask the person again.")
        _batch_size(yes + no)
        account = await self.client.account()
        rows = self._batch_rows(op, account)
        now = self._clock()
        other = [n for n in yes + no if n not in rows or rows[n]["status"] != "unknown"]
        if other:
            raise Refused(f"Not waiting for a check in this batch: {', '.join(other)}. Only a response whose message "
                          "got no clear answer from hh is marked.")
        running = [n for n in yes + no if rows[n]["error"] is None and rows[n]["updated_at"] >= now - STALE_S]
        if running:
            raise Refused(f"Still being sent (no answer from hh yet): {', '.join(running)}. Check again in a few "
                          "minutes.")
        items = []
        for nid in yes + no:
            try:
                name = person((await self.client.negotiation(nid)).get("resume"))
            except hh.HHError as exc:
                if exc.status not in (403, 404):
                    raise
                name = "(hh does not show this response)"
            items.append({"negotiation_id": nid, "candidate": name, "attempt": rows[nid]["attempt"]})
        preview = {"account": {"employer_name": account["employer_name"], "manager_name": account["manager_name"]},
                   "items": items}
        why = unfit(check_preview_text(Draft("", BATCH_CHECK, "", payload, "0" * 64, 0.0, preview))) if unfit else None
        if why:
            raise Refused("Too many marks to show where the person approves; mark fewer at once. " + why)
        draft = self.gate.draft(BATCH_CHECK, payload, preview, account["employer"], account["manager"])
        return {"draft_id": draft.id, **payload, "preview": preview_text(draft), "expires_in_seconds": TTL_SECONDS,
                "next": "Show the person the preview as it is. When they confirm what they found in hh, call "
                        "hh_batch_check_confirm with the same draft_id, operation, delivered and not_delivered; the "
                        "server asks them to approve it."}

    async def batch_check_confirm(self, draft_id: str, operation, delivered, not_delivered, approve: Approve) -> dict:
        """Record the marks of a check draft after the person approved them. A response that no longer waits for a
        check (marked meanwhile) is left as it is and named."""
        payload = check_payload(operation, delivered, not_delivered)

        async def mark(draft: Draft) -> tuple[dict, dict]:
            now, op = self._clock(), draft.payload["operation"]
            attempts = {i["negotiation_id"]: i["attempt"] for i in draft.preview["items"]}
            done: dict[str, list[str]] = {"delivered": [], "not_delivered": []}
            missed = []
            for key in done:
                for nid in draft.payload[key]:
                    if self.state.batch_check(op, nid, key == "delivered", now, now - STALE_S, draft.id,
                                              attempts[nid]):
                        done[key].append(nid)
                    else:
                        missed.append(nid)
            out: dict = {"checked": done}
            if missed:
                out["not_marked"] = missed
            parts = []
            if done["not_delivered"]:
                parts.append(f"To send to {', '.join(done['not_delivered'])} again, make a new draft of the batch with "
                             f"operation={op} and its text (hh_message_batch_draft, or hh_stage_batch_draft with its "
                             "action): the person approves it.")
            if missed:
                parts.append(f"Not marked, they no longer wait for the check that was approved (marked meanwhile, or "
                             f"tried again since): {', '.join(missed)}.")
            out["next"] = " ".join(parts) or "Marked; the batch does not send to them again."
            return {"checked": done}, out
        return await self._confirm(draft_id, BATCH_CHECK, payload, approve, mark)

    async def preview(self, draft_id: str, kind: str, payload: dict) -> str:
        """What the human is asked to approve, for a draft that this confirmation may execute (ConfirmError otherwise)."""
        if str(draft_id) in self._done_unlogged:
            raise ConfirmError("used", "This draft was already confirmed and done.")
        employer, manager = await self.client.current_account()
        draft = self.gate.check(draft_id, kind, payload, employer, manager)
        return batch_preview(draft, self.state) if kind in BATCHES else preview_text(draft)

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
            employer, manager = await self._account_again()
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
            unclear = not refused_by_hh(exc)
            self._release(draft, exc, unclear=unclear)
            if unclear and draft.kind in MAY_HAVE and not draft.payload.get("hh_draft_id"):
                exc.may_have = MAY_HAVE[draft.kind]           # the shells tell it to the model (`told`)
            raise
        return self._log_done(draft, result, out)

    def lost_before(self, kind: str, employer: str, same: Callable[[dict], bool]) -> list[tuple[sqlite3.Row, dict]]:
        """Earlier drafts of this employer, of any session, whose action hh may have taken without a clear answer and
        whose payload is about the same thing: (row, payload), the latest first."""
        rows = self.state.unclear_drafts(kind, employer, self._clock() - TTL_SECONDS - STALE_S)
        found = [(row, json.loads(row["payload"])) for row in rows]
        return [(row, payload) for row, payload in found if same(payload)]

    def lost_messages(self, employer: str, nid: str) -> list[dict]:
        """The messages to this response, single or of a batch, that hh may have taken without a clear answer, the
        latest first: an id of the attempt, when, the digest of the text, what its key was made of, and the draft of a
        single one."""
        out = [{"id": row["id"], "at": row["created_at"], "digest": text_digest(p["text"]), "draft": row["id"],
                "key_of": json.loads(row["preview"] or "{}").get("key_of") or row["id"]}
               for row, p in self.lost_before(MESSAGE, employer, lambda p: p["negotiation_id"] == nid)]
        out += [{"id": f"{row['operation']}:{row['attempt']}", "at": row["updated_at"], "digest": row["text_digest"], "draft": None, "key_of": row["operation"]}
                for row in self.state.batch_unclear(employer, nid)]
        return sorted(out, key=lambda x: -x["at"])

    async def _account_again(self) -> tuple[str, str]:
        """Who is signed in, right before the write: hh not answering here is no reason to think it was done."""
        try:
            return await self.client.current_account()
        except Exception as exc:
            if refused_by_hh(exc):
                raise
            raise Refused(f"Nothing was done: hh did not answer who is signed in ({reason(exc)}). Confirm this draft "
                          "again.") from exc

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
            for old in draft.preview.get("unclear") or []:     # the human was warned of them: settled
                self.state.settle_unclear(old, self._clock() - TTL_SECONDS - STALE_S)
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


def told(exc: BaseException) -> str:
    """The words for the model about a write that may have gone through; "" when that is not the case."""
    may_have = getattr(exc, "may_have", "")
    return f"{reason(exc).rstrip('. ')}. {may_have}" if may_have else ""


OTHER_ACCOUNT = "Another hh account is signed in now than the one that drafted the batch, so nothing more was done."


def _stop(report: dict, item: dict, why: str) -> bool:
    report["stopped"] = {"negotiation_id": item["negotiation_id"], "candidate": item.get("candidate"),
                         "vacancy": item.get("vacancy"), "reason": why}
    return True


def _batch_next(report: dict, operation: str, kind: str = BATCH, one_approval: bool = False) -> str:
    left, check, stopped = report.get("remaining") or [], report.get("needs_check") or [], report.get("stopped")
    parts = []
    if stopped:
        parts.append(f"Stopped at response {stopped['negotiation_id']} ({stopped['candidate']}): {stopped['reason']}")
    elif not left and kind == STAGE_BATCH:
        parts.append(f"Stage changed for {len(report['stage_changed'])}, already on it {len(report['stage_already'])}"
                     + (f", message sent to {len(report['sent'])}" if report["sent"] else "")
                     + " now; nothing of this draft is left.")
    elif not left:
        parts.append(f"Sent to {len(report['sent'])} now; nothing of this draft is left.")
    if check:
        parts.append(f"Waiting for a check in hh: {', '.join(check)} — hh may have their message; the batch does "
                     "not send to them again.")
    if report.get("left_out"):
        parts.append("Left out, they have this text from elsewhere or may have it: "
                     + ", ".join(x["negotiation_id"] for x in report["left_out"]) + ".")
    if left:
        same = "the same action and text" if kind == STAGE_BATCH else "the same text"
        go_on = "make a new draft with" if one_approval else (
            "confirm this draft again with the same values while it is fresh (a new approval of the human), or after it "
            "expired make a new draft with")
        parts.append(f"{len(left)} responses are left. To go on, {go_on} operation={operation} and {same}. Leave out a "
                     "response hh does not let you write to.")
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

