"""The Hermes plugin: tools, approval hooks and the Hermes-side doctor.

Every tool call first passes the access gate (access.py). Reads go to hh through Hermes's sign-in
(auth.py). A write is a pair, as in the MCP shell: `*_draft` stores the request (recruiter.core.confirm);
`*_confirm` is escalated by the `pre_tool_call` hook to Hermes's human-approval gate with a preview of the
stored draft, and the handler acts only on the approval evidence of that very call (approvals.py) — see
recruiter.service for what happens to the draft on each outcome. A confirmation goes to the person only when
the whole preview will be shown where they answer (display.py), and writing happens only in a direct chat or
locally (access.py).

Assessment tools (two resumes side by side, a candidate summary; no score) ask the model of the plugin's own
auxiliary task (`recruiter_assess`: the profile's main model until the person picks another one in Hermes) through
`ctx.llm`, and the program checks its answer (recruiter.assess.service). They read hh and write only the plugin's own database, so they pass the gate as reads.

Hermes runs tool handlers on worker threads and their own event loops, so each call opens its own SQLite
handle and closes it before returning; only the approval evidence is shared, under a lock.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.assess.service import Assessments
from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import HHConfig, code
from recruiter.core.confirm import TTL_SECONDS, ConfirmError, Draft, Gate
from recruiter.core.home import ensure_dir
from recruiter.core.locking import LockTimeout
from recruiter.core.state import NewerSchema, State
from recruiter.cv.brand import BrandError
from recruiter.doctor import FULL_RESUME, VIEW_LIMIT
from recruiter.market.apify import ApifyError, Where
from recruiter.market.apify import from_settings as apify_from_settings
from recruiter.market.snapshot import MarketError, snapshot
from recruiter.verify.companies import VerifyError, verify
from recruiter.verify.references import ReferenceError_, References
from recruiter.cv.service import ClientVersions, CvError, ReleaseBlocked, resume_dirs
from recruiter.hermes import access, display, schemas
from recruiter.hermes.approvals import Approvals, Busy, hermes_tool_call_id
from recruiter.hermes.auth import SIGN_IN, HermesAuth, NotRouted, Request, SignInUnavailable
from recruiter.service import (BATCH, BATCH_CHECK, BATCHES, MESSAGE, STAGE, STAGE_BATCH, RecruiterService, Refused,
                               _candidates, _responses, batch_payload, batch_preview, batch_text, batch_view,
                               check_payload, normalize_text, preview_text, stage_batch_payload, told)
from recruiter.vacancy.service import check_payload as publication_check_payload
from recruiter.vacancy import publish as vacancy

PLUGIN = "hermes-recruiter"
SETTINGS = ("HH_CLIENT_ID", "HH_CLIENT_SECRET", "HH_USER_AGENT")
STATE_FILE = "state.sqlite"
AUX_TASK = "recruiter_assess"
AUX_TIMEOUT = 240           # seconds: a comparison or a client version is a long JSON; Hermes's default is 60



class ModelError(RuntimeError):
    """The model of the assessment task did not answer, or answered twice with nothing the program could use."""


# Refusals the model must read to act on; their text is safe by construction (no tokens, only hh codes).
EXPLAINED = (ConfirmError, Refused, hh.HHError, hh.HHAuthError, hh.NoChatError, hh.StageActionError, hh.UnsafeId,
             hh.UnsafeURL, hh.VacancyWritesDisabled, LockTimeout, NewerSchema, SignInUnavailable, NotRouted,
             ModelError, CvError, ReleaseBlocked, BrandError, MarketError, ApifyError,
             VerifyError, ReferenceError_)
ASSESS = {s["name"] for s in schemas.ASSESS}
MODEL_HINT = (f"pick another model for the auxiliary task {AUX_TASK} (`hermes model` → auxiliary models, or "
              f"auxiliary.{AUX_TASK} in config.yaml) or try again")

LOCAL_BATCH = (
    "Batches are not confirmed in Hermes on this computer: the whole list is longer than Hermes's approval panel, so "
    "the plugin posts it to the chat as its own message, and that needs a chat of the messaging gateway. Nothing "
    "was drafted. Confirm a batch in a direct chat with the bot, through the MCP server, or do it one by one with "
    "hh_message_draft and hh_stage_draft.")

NOT_POSTED = (
    "Not drafted for saving here: the whole preview (with the description) is longer than Hermes's approval card, so "
    "the plugin posts it to the chat as its own message, and this Hermes could not post it ({why}). That works only "
    "in a chat of the messaging gateway (Telegram, Discord, Slack) of a Hermes whose plugins can post messages "
    "(ctx.post_message). Nothing was saved. Save the draft in the hh account or through the MCP server.")

NOT_SHOWN = (
    "Blocked: the preview of this draft was not posted in this chat, its check code served a card already (one code, "
    "one card: after an answer or a timeout the preview is posted anew), or it is not what would go out now (for a "
    "batch: some of it was done or is waiting for a check since). {again}: the plugin posts the preview with a new "
    "code and the person approves it. Nothing was sent.")
AGAIN = {vacancy.SAVE: "Call hh_vacancy_save_draft again",
         BATCH: "Call hh_message_batch_draft again with the same operation",
         STAGE_BATCH: "Call hh_stage_batch_draft again with the same operation"}
# The check code a posted preview ends with and its card names: random, new for every post, kept only in memory, so
# the model (which writes to the chat through the same bot) cannot end a «preview» of its own with it.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 6

NO_EVIDENCE = (
    "Not done: Hermes did not get a person's approval for this call — approvals are off or in YOLO mode, nobody "
    "could answer (a scheduled or unattended run), or the call did not go through Hermes's approval. Nothing was "
    "sent to hh. The draft stays for 10 minutes: ask the person to approve the confirmation in Hermes, or to do "
    "it in the hh account.")


def message_payload(args: dict) -> dict:
    return {"negotiation_id": str(args.get("negotiation_id", "")), "text": normalize_text(args.get("text", ""))}


def stage_payload(args: dict) -> dict:
    return {"negotiation_id": str(args.get("negotiation_id", "")), "action": str(args.get("action", ""))}


def batch_args(args: dict) -> dict:
    return batch_payload(args.get("negotiation_ids"), args.get("text", ""))


def stage_batch_args(args: dict) -> dict:
    return stage_batch_payload(args.get("negotiation_ids"), args.get("action", ""), args.get("text", ""))


def check_args(args: dict) -> dict:
    return check_payload(args.get("operation"), args.get("delivered"), args.get("not_delivered"))


def publication_check_args(args: dict) -> dict:
    return publication_check_payload(args.get("hh_draft_id"), args.get("vacancy_ids"))


def vacancy_publish_args(args: dict) -> dict:
    return {"hh_draft_id": str(args.get("hh_draft_id", ""))}


def vacancy_save_args(args: dict) -> dict:
    return vacancy.save_payload(args.get("fields"), args.get("hh_draft_id"), args.get("employer_service_id"))


def with_code(text: str, code: str) -> str:
    """The plugin's message of a preview: the preview and, last, its check code."""
    return f"{text}\nКод сверки: {code}"


def posted_unfit(platform: str) -> Callable[[str], str | None]:
    """`unfit` for a preview posted as the plugin's message: the whole message, its check code too, must arrive."""
    return lambda text: display.post_unfit(with_code(text, "X" * CODE_LEN), platform)


def _ends(code: str, what: str) -> str:
    return f"{what} — в сообщении плагина выше, оно кончается строкой «Код сверки: {code}» — сверьте код."


def batch_card(draft: Draft, view: dict, code: str) -> str:
    """The approval card of a batch: short, because the whole list and the text are the plugin's message above."""
    employer = (draft.preview.get("account") or {}).get("employer_name") or "?"
    items, text = view["todo"], draft.payload["text"]
    if draft.kind == BATCH:
        return f"Отправить одно сообщение {_candidates(len(items))} (аккаунт hh: {employer}).\n" + \
            _ends(code, "Список и текст")
    targets = {i.get("to_state") or "?" for i in items}
    return (f"Сменить стадию {_responses(len(items))}" + (f" на «{next(iter(targets))}»" if len(targets) == 1 else "")
            + (" и отправить одно сообщение" if text else "") + f" (аккаунт hh: {employer}).\n"
            + _ends(code, "Список и текст" if text else "Список"))


def save_card(draft: Draft, code: str) -> str:
    """The approval card of a save: short, because the whole preview is the plugin's message just above it."""
    what = (f"изменить черновик hh {draft.payload['hh_draft_id']}" if draft.payload["hh_draft_id"]
            else "новый черновик")
    warning = f"{draft.preview['warning']}\n" if draft.preview.get("warning") else ""
    return (f"{warning}Сохранить вакансию в кабинете hh ({what}; кандидаты его не видят): «{draft.payload['fields']['name']}».\n"
            + _ends(code, "Весь текст"))


CONFIRMS: dict[str, tuple[str, Callable[[dict], dict]]] = {
    "hh_message_confirm": (MESSAGE, message_payload),
    "hh_stage_confirm": (STAGE, stage_payload),
    "hh_message_batch_confirm": (BATCH, batch_args),
    "hh_stage_batch_confirm": (STAGE_BATCH, stage_batch_args),
    "hh_batch_check_confirm": (BATCH_CHECK, check_args),
    "hh_vacancy_save_confirm": (vacancy.SAVE, vacancy_save_args),
    "hh_vacancy_publish_confirm": (vacancy.PUBLISH, vacancy_publish_args),
    "hh_vacancy_publish_check_confirm": (vacancy.CHECK, publication_check_args),
}
DRAFTS: dict[str, tuple[str, Callable[[dict], dict]]] = {
    "hh_message_draft": (MESSAGE, message_payload),
    "hh_stage_draft": (STAGE, stage_payload),
    "hh_message_batch_draft": (BATCH, batch_args),
    "hh_stage_batch_draft": (STAGE_BATCH, stage_batch_args),
    "hh_batch_check_draft": (BATCH_CHECK, check_args),
    "hh_vacancy_save_draft": (vacancy.SAVE, vacancy_save_args),
    "hh_vacancy_publish_draft": (vacancy.PUBLISH, vacancy_publish_args),
    "hh_vacancy_publish_check_draft": (vacancy.CHECK, publication_check_args),
}
WRITES = (*DRAFTS, *CONFIRMS)
MARGIN_PR = "https://github.com/NousResearch/hermes-agent/pull/164074"


def seen(draft: Draft, text: str) -> str:
    """What an approval is tied to: the draft and the very preview the person was shown. The handler builds its own
    preview from the journal when it runs; if that is not what was shown (a batch's list changed meanwhile), there
    is no evidence for it and nothing is sent."""
    return hashlib.sha256(f"{draft.digest}\n{text}".encode("utf-8")).hexdigest()


def hermes_secret(name: str) -> str:
    from agent.secret_scope import get_secret
    return str(get_secret(name) or "").strip()


def oauth_field_supported(name: str) -> bool | None:
    """Does this Hermes know the `oauth:` entry field `name`? An older one ignores it. `refresh_margin_seconds`: hh
    refuses an early refresh with invalid_grant, and a Hermes without it drops the sign-in. None when it cannot be
    told."""
    try:
        from hermes_cli.plugin_oauth import OAuthClient
        return name in {f.name for f in dataclasses.fields(OAuthClient)}
    except (ImportError, TypeError):
        return None


def attachment_dirs() -> tuple[Path, ...]:
    """Where Hermes's gateway keeps the documents people send (gateway/platforms/base.py, DOCUMENT_CACHE_DIR):
    HERMES_HOME/cache/documents, or the legacy HERMES_HOME/document_cache."""
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except ImportError:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return home / "cache" / "documents", home / "document_cache"


def hermes_data_dir() -> Path:
    # Resolved on every call: it follows the active profile.
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir(PLUGIN)


class Shell:
    def __init__(self, get_config: Callable, request: Request, *, approvals: Approvals | None = None,
                 facts: Callable[[], dict | None] = access.session_facts,
                 secret: Callable[[str], str] = hermes_secret, data_dir: Callable[[], Path] = hermes_data_dir,
                 llm: Callable[[], object] | None = None, post: Callable[[str], object] | None = None,
                 clock=time.time):
        self.get_config = get_config
        self.request = request
        self.approvals = approvals or Approvals()
        self.facts = facts
        self.secret = secret
        self.data_dir = data_dir
        self.llm = llm              # → ctx.llm, read at call time
        self.post = post            # → ctx.post_message (Hermes 0.23.6+): one message in this conversation
        self.shown: dict[str, tuple[str, str, float]] = {}   # draft id → (seen() of the posted preview, code, when)
        self.clock = clock

    # ── setup ────────────────────────────────────────────────────────────────

    def config(self) -> HHConfig:
        """hh settings for the client. The client id and secret stay with Hermes: only its sign-in uses them."""
        return HHConfig(home=Path(self.data_dir()), user_agent=self.secret("HH_USER_AGENT"),
                        employer_id=self.secret("HH_EMPLOYER_ID"),
                        vacancy_writes=self.secret("RECRUITER_HH_VACANCY_WRITES") == "1",
                        full_resume=self.secret("RECRUITER_HH_FULL_RESUME") == "1")

    def service(self, session: str, state: State | None = None) -> RecruiterService:
        cfg = self.config()
        if not cfg.user_agent:
            raise Refused("HH_USER_AGENT is not set in this Hermes profile (hh requires it on every request): "
                          "add it to the profile's .env — see recruiter_setup_guide.")
        return RecruiterService(cfg, state=state, session=session,
                                client=hh.HHClient(cfg, auth=HermesAuth(self.request)), clock=self.clock,
                                one_approval=True)

    def open_state(self) -> State:
        return State(ensure_dir(Path(self.data_dir())) / STATE_FILE)

    def refused_here(self, writing: bool = False) -> str | None:
        facts = self.facts()
        reason = access.refusal(facts, self.get_config, writing=writing)
        if not reason:
            return None
        if reason == "not_dm":                          # the owner learns the entry for this place here
            return access.explain(reason) + f" This place is \"{access.place_of(facts)}\" in allowed_chats."
        return access.explain(reason)

    def platform(self) -> str:
        """The messaging platform of this session ("" locally): where Hermes will ask the person."""
        return str((self.facts() or {}).get("platform") or "")

    # ── tools ────────────────────────────────────────────────────────────────

    def handler(self, name: str):
        async def handle(args: dict, **kwargs) -> str:
            args = _given(args)
            if name == "recruiter_setup_guide":
                return setup_guide_text()
            call = hermes_tool_call_id() if name in CONFIRMS else ""
            try:
                refusal = self.refused_here(writing=name in WRITES)
                if refusal:
                    return _error(refusal)
                result = await self.run(name, args, str(kwargs.get("session_id") or ""), call)
            except EXPLAINED as exc:
                return _error(told(exc) or str(exc))
            except OSError as exc:          # network failures (httpx errors arrive as ConnectionError) and files
                return _error(told(exc) or f"Network or file error ({type(exc).__name__}); try again.")
            except Exception as exc:
                if told(exc):               # a dropped connection of another type: the message may still be there
                    return _error(told(exc))
                raise
            finally:
                self.approvals.close(call)  # the call is over, however it ended: what it asked no longer holds the session
            return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        handle.__name__ = name
        return handle

    async def run(self, name: str, args: dict, session: str, call: str = ""):
        """`call`: the tool call id Hermes bound for a confirmation ("" when unknown: then nothing is approved)."""
        if name == "recruiter_doctor":
            return "\n".join(await self.doctor())
        if name in ASSESS:
            return await self.assess(name, args)
        if name in WRITES and not session:
            raise Refused(access.explain("no_session"))
        if name not in WRITES:
            return await READS[name](self.service(session or "-"), args)
        state = self.open_state()
        try:
            service = self.service(session, state)
            if name in ("hh_message_batch_draft", "hh_stage_batch_draft"):   # the list goes as a message of its own
                platform = self.platform()
                if not platform:
                    raise Refused(LOCAL_BATCH)
                operation = str(args["operation"]) if args.get("operation") else None
                fits = posted_unfit(platform)
                return await self.post_preview(state, session, name, await (
                    service.message_batch_draft(args.get("negotiation_ids"), args.get("text", ""), operation, fits)
                    if name == "hh_message_batch_draft" else
                    service.stage_batch_draft(args.get("negotiation_ids"), str(args.get("action", "")),
                                              args.get("text", ""), operation, fits)))
            if name == "hh_vacancy_save_draft":
                platform = self.platform()
                return await self.post_preview(state, session, name, await service.vacancy.save_draft(
                    args.get("fields") or {}, args.get("hh_draft_id") or None, args.get("employer_service_id") or None,
                    unfit=posted_unfit(platform) if platform else None))
            if name == "hh_batch_check_draft":        # short: approved in the card itself
                return await service.batch_check_draft(args.get("operation"), args.get("delivered"),
                                                       args.get("not_delivered"),
                                                       unfit=lambda text: display.unfit(text, self.platform()))
            if name == "hh_vacancy_publish_check_draft":
                return await service.vacancy.publish_check_draft(str(args.get("hh_draft_id", "")),
                                                                 args.get("vacancy_ids"),
                                                                 unfit=lambda text: display.unfit(text, self.platform()))
            if name == "hh_vacancy_publish_draft":   # refused at once when the person would not see it whole
                return await service.vacancy.publish_draft(
                    str(args.get("hh_draft_id", "")), args.get("retry_unknown") is True,
                    unfit=lambda text: display.unfit(text, self.platform()))
            if name in DRAFTS:
                return self.fit_note(state, session, name, await (
                    service.message_draft(str(args.get("negotiation_id", "")), args.get("text", ""))
                    if name == "hh_message_draft" else
                    service.stage_draft(str(args.get("negotiation_id", "")), str(args.get("action", "")))))
            approve = self.evidence(session, call)
            try:
                if name == "hh_message_batch_confirm":
                    return await service.message_batch_confirm(str(args.get("draft_id", "")),
                                                               args.get("negotiation_ids"), args.get("text", ""),
                                                               approve)
                if name == "hh_stage_batch_confirm":
                    return await service.stage_batch_confirm(str(args.get("draft_id", "")),
                                                             args.get("negotiation_ids"), str(args.get("action", "")),
                                                             args.get("text", ""), approve)
                if name == "hh_batch_check_confirm":
                    return await service.batch_check_confirm(str(args.get("draft_id", "")), args.get("operation"),
                                                             args.get("delivered"), args.get("not_delivered"), approve)
                if name == "hh_vacancy_publish_check_confirm":
                    return await service.vacancy.publish_check_confirm(str(args.get("draft_id", "")),
                                                                       str(args.get("hh_draft_id", "")),
                                                                       args.get("vacancy_ids"), approve)
                if name == "hh_vacancy_save_confirm":
                    return await service.vacancy.save_confirm(str(args.get("draft_id", "")), args.get("fields") or {},
                                                              args.get("hh_draft_id") or None,
                                                              args.get("employer_service_id") or None, approve)
                if name == "hh_vacancy_publish_confirm":
                    return await service.vacancy.publish_confirm(str(args.get("draft_id", "")),
                                                                 str(args.get("hh_draft_id", "")), approve)
                if name == "hh_message_confirm":
                    return await service.message_confirm(str(args.get("draft_id", "")), args.get("negotiation_id", ""),
                                                         args.get("text", ""), approve)
                return await service.stage_confirm(str(args.get("draft_id", "")), args.get("negotiation_id", ""),
                                                   str(args.get("action", "")), approve)
            except ConfirmError as exc:
                if exc.reason == "not_approved":
                    raise ConfirmError("not_approved", NO_EVIDENCE) from None
                raise
        finally:
            state.close()

    def fit_note(self, state: State, session: str, name: str, out: dict) -> dict:
        """A draft whose preview will not be shown whole where the person answers cannot be confirmed here: say so
        now, so the model shortens it before asking."""
        kind, payload_of = DRAFTS[name]
        draft = Gate(state, session, clock=self.clock).check(out["draft_id"], kind, payload_of(out))
        why = display.unfit(preview_text(draft), self.platform())
        if why and "warned_of" in draft.preview:          # a repeat after a lost answer: other words would be a second message
            out["next"] = ("Do not confirm this draft here: with the warning it does not fit where the person approves. "
                           "Do not change the message either: only the same text keeps hh from taking it twice. Ask the "
                           "person to look into the chat in hh and, if the message is not there, to send it from the "
                           "hh account.")
        elif why:
            out["warning"] = why
            out["next"] = "Do not confirm this draft here: " + why + self.batch_of_one(draft)
        return out

    def batch_of_one(self, draft: Draft) -> str:
        """For a message too long for the approval card: the way that posts the whole text to the chat."""
        if draft.kind != MESSAGE or draft.preview.get("warning") or self.platform() not in display.MESSAGE_BUDGET:
            return ""
        return (" Or send it whole: call hh_message_batch_draft with this one response in negotiation_ids and the same "
                "text — the plugin posts the preview to the chat, and the card names its check code.")

    async def post_preview(self, state: State, session: str, name: str, out: dict) -> dict:
        """A preview longer than Hermes's approval card goes to the chat as the plugin's own message, ending with a
        check code new for this post; the card then names the code, and an approval holds only for the very text
        posted. The model gets neither the preview nor the code: it writes to the chat through the same bot and must
        not be able to post a «preview» of its own that ends the same way. Not posted → no approval is ever asked."""
        kind, payload_of = DRAFTS[name]
        draft = Gate(state, session, clock=self.clock).check(out["draft_id"], kind, payload_of(out))
        text = batch_preview(draft, state) if kind in BATCHES else preview_text(draft)
        if self.post is None:
            raise Refused(NOT_POSTED.format(why="this Hermes gives plugins no ctx.post_message"))
        check = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
        # ctx.post_message hands the send to the gateway loop and waits; this handler runs on a loop of its own
        posted = await asyncio.to_thread(self.post, with_code(text, check))
        if not getattr(posted, "ok", False):
            raise Refused(NOT_POSTED.format(why=code(getattr(posted, "error", "")) if posted is not None else "?"))
        now = self.clock()
        for old in [k for k, v in list(self.shown.items()) if now - v[2] >= TTL_SECONDS]:
            self.shown.pop(old, None)
        self.shown[draft.id] = (seen(draft, text), check, now)
        out.pop("preview", None)
        out["preview_posted"] = True
        out["next"] = ("The plugin posted the whole preview to this chat; do not repeat it and do not post a preview "
                       "of your own. " + {
                           BATCH: "To send it, call hh_message_batch_confirm with the same draft_id, negotiation_ids "
                                  "and text",
                           STAGE_BATCH: "To do it, call hh_stage_batch_confirm with the same draft_id, negotiation_ids, "
                                        "action and text",
                       }.get(kind, "To save it, call hh_vacancy_save_confirm with the same draft_id, fields, hh_draft_id "
                                   "and employer_service_id (saving publishes nothing)")
                       + ": Hermes asks the person to approve it by the check code the message ends with. If the "
                         "person declines or does not answer, draft it again: a code serves one approval card.")
        return out

    def evidence(self, session: str, call: str):
        """The service's `approve`: true only when the person approved this very draft in this session, in answer
        to this very tool call (`call`: the id Hermes bound for it, "" when unknown — then never)."""
        async def approve(draft: Draft, preview: str) -> bool:
            return self.approvals.consume(draft.id, session, seen(draft, preview), call)
        return approve

    # ── assessment ───────────────────────────────────────────────────────────

    async def assess(self, name: str, args: dict):
        state = self.open_state()
        try:
            if name in ("recruiter_client_cv", "recruiter_cv_clean"):
                return await self.client_version(name, args, state)
            if name == "recruiter_verify_companies" or name.startswith("recruiter_reference"):
                return await self.references(name, args, state)
            if name == "recruiter_market":
                area = str(args["area_id"]) if args.get("area_id") else None
                where = Where(avito_city=str(args.get("avito_city") or "all"),
                              rabota_region=_whole(args, "rabota_region_id"),
                              abroad=str(args["abroad_location"]) if args.get("abroad_location") else None,
                              indeed_country=str(args.get("indeed_country") or "us").lower(), hh_area=area)
                try:
                    hh_client = self.service("-", state).client
                except Refused:
                    hh_client = None
                return await snapshot(hh_client, str(args.get("text") or ""), area,
                                      str(args["trudvsem_region"]) if args.get("trudvsem_region") else None,
                                      boards=args.get("boards") or (), apify=apify_from_settings(self.secret),
                                      where=where, limit=_whole(args, "apify_limit"))
            a = Assessments(self.service("-", state).client, state, clock=self.clock)
            kind, required = {"recruiter_compare": ("pair", ("resume_a_id", "resume_b_id")),
                              "recruiter_summary": ("summary", ("resume_id",))}[name]
            missing = [f for f in required if args.get(f) in (None, "")]
            if missing:
                raise Refused(f"{name} needs {', '.join(missing)}.")
            try:
                return await a.run(kind, self.generate(kind), **{f: str(args[f]) for f in required})
            except Rejected as exc:
                if exc.code == "invalid_output":
                    raise ModelError("The model gave no answer the program could use, twice: " + "; ".join(exc.reasons)
                                     + f". Nothing was saved; {MODEL_HINT}.") from None
                raise Refused(f"{exc.code}: " + "; ".join(exc.reasons)) from None
        finally:
            state.close()

    async def references(self, name: str, args: dict, state: State):
        """Facts and references: a candidate from a file needs no hh, so the tools work without its settings."""
        try:
            client = self.service("-", state).client
        except Refused:
            client = None
        text = {k: str(v) for k, v in args.items() if isinstance(v, (str, int)) and str(v).strip()}
        who = {k: text.get(k) for k in ("resume_id", "label")}
        if name == "recruiter_verify_companies":
            jobs = args.get("jobs") if isinstance(args.get("jobs"), list) else None
            return await verify(client, self.secret("RECRUITER_DADATA_KEY") or "", text.get("resume_id"), jobs)
        r = References(client, state, clock=self.clock)
        if name == "recruiter_reference_consent":
            return await r.consent(text.get("referee", ""), text.get("purpose", ""), text.get("evidence", ""),
                                   organization=text.get("organization"), **who)
        if name == "recruiter_reference_request":
            return await r.request(text.get("referee", ""), **who)
        if name == "recruiter_reference_note":
            return await r.note(text.get("referee", ""), text.get("text", ""), **who)
        if name == "recruiter_references":
            return await r.show(**who)
        return await r.delete(referee=text.get("referee"), **who)

    async def client_version(self, name: str, args: dict, state: State):
        """A resume file needs no hh: without its settings the tools still work on a path."""
        try:
            client = self.service("-", state).client
        except Refused:
            if not args.get("path"):
                raise
            client = None
        home = Path(self.data_dir())
        sent = attachment_dirs()
        if not access.attachments_here(self.facts(), self.get_config):
            # Even when RECRUITER_CV_DIRS covers it. Same-file, not same-spelling: on a case-insensitive disk (macOS)
            # «Cache/Documents» is this folder too, and resolve() keeps the spelling it was given.
            real = Path(str(args.get("path") or "")).expanduser().resolve() if args.get("path") else None
            folders = [d for d in sent if d.exists()]
            if real and any(os.path.samefile(p, d) for p in (real, *real.parents) if p.exists() for d in folders):
                broken = access.attachments_chat(self.get_config) == access.NO_CHAT
                raise Refused("files people send through the bot are read only in the chat set in the plugin's "
                              "attachments_chat setting; "
                              + ("it is not of the right shape, so no chat reads them — run "
                                 "recruiter_doctor" if broken else "this is another chat. Ask for the file there")
                              + ", or put it in the plugin's inbox folder. Nothing was read")
            sent = ()
        dirs = resume_dirs(home, self.secret("RECRUITER_CV_DIRS") or "", sent)
        v = ClientVersions(client, state, home, clock=self.clock, dirs=dirs)
        source = {f: str(args[f]) for f in ("resume_id", "path") if args.get(f) not in (None, "")}
        fmt = str(args.get("format") or "pdf")
        if name == "recruiter_cv_clean":
            return await v.clean(format=fmt, **source)
        hide = args.get("hide")
        try:
            return await v.run(self.generate("cv"), format=fmt, level=str(args.get("level") or "L1"),
                               vacancy_id=str(args["vacancy_id"]) if args.get("vacancy_id") else None,
                               hide=[str(h) for h in hide] if isinstance(hide, list) else None,
                               alias=str(args.get("alias") or "A"), **source)
        except Rejected as exc:
            if exc.code == "invalid_output":
                raise ModelError("The model gave no client version the program could release, twice: "
                                 + "; ".join(exc.reasons) + f". No file was made; {MODEL_HINT}.") from None
            raise Refused(f"{exc.code}: " + "; ".join(exc.reasons)) from None

    def generate(self, kind: str):
        """recruiter.assess.service's `generate`: one answer of the model of the plugin's auxiliary task."""
        async def ask(messages: list[dict]) -> str:
            llm = self.llm() if self.llm else None
            if llm is None:
                raise ModelError("This Hermes gives plugins no model to call (ctx.llm): assessment needs Hermes "
                                 "0.23.6 or newer.")
            try:
                result = await llm.acomplete(messages=messages, task=AUX_TASK, purpose=f"{PLUGIN}.{kind}")
            except Exception as exc:  # noqa: BLE001 - whatever the provider raised, the person learns which model
                raise ModelError(f"The model of the auxiliary task {AUX_TASK} did not answer ({type(exc).__name__}); "
                                 f"{MODEL_HINT}.") from exc
            return str(getattr(result, "text", "") or "")
        return ask

    # ── hooks ────────────────────────────────────────────────────────────────

    def pre_tool_call(self, tool_name: str = "", args=None, session_id: str = "", tool_call_id: str = "", **kwargs):
        """A confirmation → Hermes's human-approval gate with the preview of the stored draft; anything else → None.
        Never raises: a failure blocks the call (a raising hook would let it through to the handler, which then
        refuses for lack of evidence, but with a less useful message)."""
        if tool_name not in CONFIRMS:
            return None
        try:
            return self._ask(tool_name, _given(args), str(session_id or ""),
                             str(tool_call_id or ""))
        except Exception as exc:  # noqa: BLE001 - see the docstring: any failure blocks the call
            return {"action": "block", "message": f"{PLUGIN}: the confirmation could not be prepared "
                                                  f"({type(exc).__name__}). Nothing was sent."}

    def _ask(self, tool_name: str, args: dict, session: str, call: str) -> dict:
        refusal = self.refused_here(writing=True)
        if refusal:
            return {"action": "block", "message": refusal}
        if not session:
            return {"action": "block", "message": access.explain("no_session")}
        if not call:
            return {"action": "block", "message": "Hermes gave this call no id, so an approval could not be tied to "
                                                  "it. Nothing was sent."}
        kind, payload_of = CONFIRMS[tool_name]
        state = self.open_state()
        try:
            draft = Gate(state, session, clock=self.clock).check(str(args.get("draft_id", "")), kind, payload_of(args))
            view = batch_view(draft, state) if kind in BATCHES else None
            text = batch_text(draft, view) if view is not None else preview_text(draft)
        except ConfirmError as exc:
            return {"action": "block", "message": str(exc)}
        finally:
            state.close()
        card = text
        if kind in AGAIN:   # the whole preview is the plugin's message; the card names its code, which serves one card
            posted = self.shown.get(draft.id)
            if posted is None or posted[0] != seen(draft, text):
                self.shown.pop(draft.id, None)
                return {"action": "block", "message": NOT_SHOWN.format(again=AGAIN[kind])}
            card = batch_card(draft, view, posted[1]) if view is not None else save_card(draft, posted[1])
        why = display.unfit(card, self.platform())
        if why:
            return {"action": "block", "message": why + self.batch_of_one(draft)}
        try:
            key = self.approvals.ask(draft.id, session, seen(draft, text), call)
        except Busy as exc:
            return {"action": "block", "message": str(exc)}      # no card was shown: the code still serves
        self.shown.pop(draft.id, None)
        return {"action": "approve", "message": card, "rule_key": key}

    def post_approval_response(self, pattern_key: str = "", choice: str = "", tool_call_id: str = "", **kwargs):
        self.approvals.record(pattern_key, choice, tool_call_id)

    # ── doctor ───────────────────────────────────────────────────────────────

    async def doctor(self) -> list[str]:
        """Russian lines for the person: like `hermes-recruiter doctor`, but for the Hermes setup. Read-only."""
        ok, warn, fail = "✅", "⚠️", "❌"
        lines: list[str] = []
        failed = False

        def add(mark: str, text: str) -> None:
            nonlocal failed
            failed = failed or mark == fail
            lines.append(f"{mark} {text}")

        try:
            state = self.open_state()
            add(ok, f"база состояния: схема {state.version}")
            state.close()
        except NewerSchema as exc:
            add(fail, str(exc))
        except Exception as exc:  # noqa: BLE001 - any failure to open the database is the finding itself
            add(fail, f"база состояния в папке данных плагина не открывается ({type(exc).__name__})")

        missing = [name for name in SETTINGS if not self.secret(name)]
        if missing:
            add(fail, f"в профиле Hermes нет {', '.join(missing)} — допишите в .env профиля "
                      "(инструкция: recruiter_setup_guide)")
        else:
            add(ok, "настройки hh в профиле Hermes: HH_CLIENT_ID, HH_CLIENT_SECRET, HH_USER_AGENT заданы")

        if self.secret("HH_USER_AGENT"):
            try:
                me = await self.service("-").client.me()
                emp = me.get("employer") or {}
                employer_id = self.secret("HH_EMPLOYER_ID")
                if not emp.get("id"):
                    add(fail, f"вход выполнен не аккаунтом работодателя — войдите заново: `{SIGN_IN}`")
                elif employer_id and str(emp.get("id")) != employer_id:
                    add(fail, f"вход другим работодателем (id {emp.get('id')}), в настройках HH_EMPLOYER_ID={employer_id}")
                else:
                    add(ok, f"hh: работодатель {emp.get('name', '?')} (id {emp.get('id')}), вход через Hermes")
            except hh.HHAuthError as exc:
                add(fail, f"вход в hh: {exc}")
            except SignInUnavailable:
                add(warn, "Hermes сейчас не смог продлить вход в hh — повторите через минуту")
            except hh.HHError as exc:
                add(fail, f"hh не принял запрос ({exc}); если это 401/403 — войдите заново: `{SIGN_IN}`")
            except NotRouted as exc:
                add(fail, str(exc))
            except OSError as exc:
                add(fail, f"hh не ответил ({type(exc).__name__}): проверьте сеть и повторите")
        add(ok, VIEW_LIMIT)
        full = self.config().full_resume
        add(warn if full else ok, FULL_RESUME[full])

        supported = oauth_field_supported("refresh_margin_seconds")
        if supported:
            add(ok, "Hermes продлевает вход в hh в момент истечения токена (refresh_margin_seconds)")
        else:
            known = "этот Hermes не знает" if supported is False else "не удалось проверить, знает ли этот Hermes"
            add(warn, f"{known} refresh_margin_seconds: он продлевает вход за две минуты до истечения токена, hh такое "
                      "продление отклоняет, и вход в hh может слетать примерно раз в 14 дней — тогда снова "
                      f"`{SIGN_IN}`. Исправление в Hermes: {MARGIN_PR}")
        add(ok, "вход в hh: в приложении hh должен быть записан ровно http://127.0.0.1:18765/callback")

        try:
            if apify_from_settings(self.secret) is not None:
                add(ok, "Apify: APIFY_TOKEN в профиле задан — рынок с Авито, rabota.ru, LinkedIn и Indeed по запросу, "
                        "с потолком $ на прогон; токен проверяется при первом прогоне")
        except ApifyError as exc:
            add(warn, f"Apify: {exc}")

        add(ok, "эта сессия может пользоваться тулами рекрутера")   # the gate let this doctor run
        shape = "\"<платформа>:<id чата>\" или \"<платформа>:<id чата>/<id ветки>\""
        facts = self.facts() or {}
        if facts.get("platform"):
            add(ok, f"этот чат: {access.place_of(facts)} — так его записывать в allowed_chats и attachments_chat")
        raw = self.get_config("allowed_chats", default=[])
        listed, broken = access.places(raw)
        if not access.switch(self.get_config, "dm_only", True):
            add(warn, "dm_only: false — тулы читают кандидатов в любой группе, где пишет человек из allowed_user_ids"
                      + ("; allowed_chats при этом ничего не ограничивает" if listed or broken else "")
                      + ". Оставить только рабочие группы и ветки — dm_only: true и список allowed_chats")
        elif listed:
            add(ok, "в группах тулы работают только в: " + ", ".join(f"{p[0]}:{p[1]}" + (f"/{p[2]}" if p[2] else "")
                                                                  for p in listed) + " (allowed_chats)")
        if raw not in (None, "", []) and not isinstance(raw, list):
            add(warn, f"allowed_chats должен быть списком, например [\"telegram:-1001234567890/42\"], а не "
                      f"{json.dumps(raw, ensure_ascii=False, default=str)} — сейчас он ничего не открывает")
        else:
            for item in broken:
                add(warn, f"allowed_chats: запись {json.dumps(item, ensure_ascii=False, default=str)} не в виде "
                          f"{shape} — она ничего не открывает")
        chat = access.attachments_chat(self.get_config)
        if chat is None:
            add(ok, "файлы резюме, присланные боту, тулы читают из любого чата профиля; оставить один чат или ветку — "
                    "настройка attachments_chat")
        elif chat == access.NO_CHAT:
            add(warn, f"attachments_chat не в виде {shape} — присланные боту файлы резюме не читаются ни в одном чате")
        else:
            add(ok, f"файлы резюме, присланные боту, читаются только в {chat[0]}:{chat[1]}"
                    + (f"/{chat[2]}" if chat[2] else " (все ветки)") + " (attachments_chat)")
        if self.refused_here(writing=True):
            add(warn, "в этом чате — только чтение: сообщения кандидатам и смены стадий готовятся и одобряются в "
                      "личном чате с ботом или в Hermes на компьютере")
        add(ok, f"запись в hh — только после одобрения человеком в Hermes (черновик живёт {TTL_SECONDS // 60} мин), "
                "каждое действие отдельно (пакет до 20 откликов — одно сообщение и/или смена стадии — одним одобрением "
                "на весь список) и "
                "только если текст виден в окне одобрения целиком; в режиме YOLO, с "
                "выключенными одобрениями и в фоновых запусках запись не выполняется")
        add(ok, f"сравнение двух кандидатов, саммари и клиентскую версию резюме пишет модель вспомогательной задачи "
                f"{AUX_TASK} (пока её не выбрали — основная модель профиля; сменить — `hermes model` → "
                "вспомогательные модели). Из резюме hh ей не уходят поля hh с именем, контактами и фото, а телефоны, "
                "почта и ссылки вырезаются и из того, что кандидат сам написал в опыте или «о себе»; имя, вписанное "
                "туда, остаётся. Из файла резюме вычищаются контакты, имя остаётся. Цитаты сравнения и саммари и цифры клиентской версии сверяет программа")
        lines.append("doctor: FAIL" if failed else "doctor: OK")
        return lines


READS = {
    "hh_vacancies": lambda s, a: s.vacancies(_whole(a, "page") or 0),
    "hh_response_collections": lambda s, a: s.collections(str(a.get("vacancy_id", ""))),
    "hh_responses": lambda s, a: s.responses(str(a.get("vacancy_id", "")), str(a.get("collection") or "response"),
                                             _whole(a, "page") or 0, _whole(a, "per_page") or 20),
    "hh_response": lambda s, a: s.response(str(a.get("negotiation_id", ""))),
    "hh_resume": lambda s, a: s.resume(str(a.get("resume_id", ""))),
    "hh_resume_pdf": lambda s, a: s.resume_pdf(str(a.get("resume_id", ""))),
    "hh_dictionaries": lambda s, a: s.dictionaries(_names_of(a.get("names"))),
    "hh_vacancy_check": lambda s, a: _now(s.vacancy.check(a.get("fields") or {})),
    "hh_vacancy_publications": lambda s, a: s.vacancy.publications(str(a.get("area_id", "")),
                                                                   str(a.get("professional_role_id", ""))),
}


def _given(args) -> dict:
    """The arguments a call really gives: a null is the same as nothing."""
    return {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else {}


def _whole(args: dict, name: str) -> int | None:
    """A whole number of the call; None when it is not given."""
    value = args.get(name)
    if value in (None, ""):
        return None
    try:
        if isinstance(value, bool) or int(value) != (value if isinstance(value, float) else int(value)):
            raise ValueError
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise Refused(f"{name} must be a whole number.") from None


def _names_of(value) -> list[str] | None:
    return [value] if isinstance(value, str) and value else value or None


async def _now(value):
    """A result computed already, in the awaitable shape of READS."""
    return value


def _error(message: str) -> str:
    return json.dumps({"error": message}, ensure_ascii=False)


def setup_guide_text() -> str:
    """docs/setup/hermes.md: from the installed package, or from the source tree (the plugin's own checkout)."""
    packaged = Path(__file__).resolve().parents[1] / "_data" / "setup" / "hermes.md"
    source = Path(__file__).resolve().parents[2] / "docs" / "setup" / "hermes.md"
    for path in (packaged, source):
        if path.exists():
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError("docs/setup/hermes.md is not in this installation")


def register(ctx, request: Request) -> Shell:
    shell = Shell(ctx.get_config, request, llm=lambda: ctx.llm, post=getattr(ctx, "post_message", None))
    # The assessment model is a slot of its own, so the person can give it another model than the chat's.
    ctx.register_auxiliary_task(AUX_TASK, display_name="Recruiter: assessing candidates",
                                description="Compares and summarises candidates and writes client versions of "
                                            "resumes for hermes-recruiter; the plugin checks every answer.",
                                defaults={"timeout": AUX_TIMEOUT})
    for schema in schemas.ALL:
        ctx.register_tool(name=schema["name"], toolset=PLUGIN, schema=schema, handler=shell.handler(schema["name"]),
                          is_async=True)
    ctx.register_hook("pre_tool_call", shell.pre_tool_call)
    ctx.register_hook("post_approval_response", shell.post_approval_response)
    return shell
