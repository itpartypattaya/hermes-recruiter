"""The Hermes plugin: tools, approval hooks and the Hermes-side doctor.

Every tool call first passes the access gate (access.py). Reads go to hh through Hermes's sign-in
(auth.py). A write is a pair, as in the MCP shell: `*_draft` stores the request (recruiter.core.confirm);
`*_confirm` is escalated by the `pre_tool_call` hook to Hermes's human-approval gate with a preview of the
stored draft, and the handler acts only on the approval evidence of that very call (approvals.py) — see
recruiter.service for what happens to the draft on each outcome.

Hermes runs tool handlers on worker threads and their own event loops, so each call opens its own SQLite
handle and closes it before returning; only the approval evidence is shared, under a lock.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS, ConfirmError, Draft, Gate
from recruiter.core.home import ensure_dir
from recruiter.core.locking import LockTimeout
from recruiter.core.state import NewerSchema, State
from recruiter.hermes import access, schemas
from recruiter.hermes.approvals import Approvals
from recruiter.hermes.auth import SIGN_IN, HermesAuth, NotRouted, Request, SignInUnavailable
from recruiter.service import MESSAGE, STAGE, RecruiterService, Refused, normalize_text

PLUGIN = "hermes-recruiter"
SETTINGS = ("HH_CLIENT_ID", "HH_CLIENT_SECRET", "HH_USER_AGENT")
STATE_FILE = "state.sqlite"

# Refusals the model must read to act on; their text is safe by construction (no tokens, only hh codes).
EXPLAINED = (ConfirmError, Refused, hh.HHError, hh.HHAuthError, hh.NoChatError, hh.StageActionError, hh.UnsafeId,
             hh.UnsafeURL, hh.VacancyWritesDisabled, LockTimeout, NewerSchema, SignInUnavailable, NotRouted)

NO_EVIDENCE = (
    "Not done: Hermes did not get a person's approval for this call — approvals are off or in YOLO mode, nobody "
    "could answer (a scheduled or unattended run), or the call did not go through Hermes's approval. Nothing was "
    "sent to hh. The draft stays for 10 minutes: ask the person to approve the confirmation in Hermes, or to do "
    "it in the hh account.")


def message_payload(args: dict) -> dict:
    return {"negotiation_id": str(args.get("negotiation_id", "")), "text": normalize_text(args.get("text", ""))}


def stage_payload(args: dict) -> dict:
    return {"negotiation_id": str(args.get("negotiation_id", "")), "action": str(args.get("action", ""))}


CONFIRMS: dict[str, tuple[str, Callable[[dict], dict]]] = {
    "hh_message_confirm": (MESSAGE, message_payload),
    "hh_stage_confirm": (STAGE, stage_payload),
}


def preview(draft: Draft) -> str:
    """What the person approves in Hermes (Russian: the people who approve are recruiters on hh.ru)."""
    p, v = draft.payload, draft.preview
    who = f"{v.get('candidate', '?')}, вакансия «{v.get('vacancy') or '?'}», отклик {p['negotiation_id']}"
    tail = f"\n\nЧерновик {draft.digest[:8]}. Одобрите, чтобы выполнить; при отказе ничего не произойдёт."
    if draft.kind == MESSAGE:
        return f"Отправить сообщение кандидату — {who}:\n\n{p['text']}{tail}"
    return (f"Сменить стадию отклика — {who}: «{v.get('from_state') or '?'}» → «{v.get('to_state') or p['action']}» "
            f"(действие {p['action']}). Кандидат это увидит.{tail}")


def hermes_secret(name: str) -> str:
    from agent.secret_scope import get_secret
    return str(get_secret(name) or "").strip()


def hermes_data_dir() -> Path:
    # Resolved on every call: it follows the active profile.
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir(PLUGIN)


class Shell:
    def __init__(self, get_config: Callable, request: Request, *, approvals: Approvals | None = None,
                 facts: Callable[[], dict | None] = access.session_facts,
                 secret: Callable[[str], str] = hermes_secret, data_dir: Callable[[], Path] = hermes_data_dir,
                 clock=time.time):
        self.get_config = get_config
        self.request = request
        self.approvals = approvals or Approvals()
        self.facts = facts
        self.secret = secret
        self.data_dir = data_dir
        self.clock = clock

    # ── setup ────────────────────────────────────────────────────────────────

    def config(self) -> HHConfig:
        """hh settings for the client. The client id and secret stay with Hermes: only its sign-in uses them."""
        return HHConfig(home=Path(self.data_dir()), user_agent=self.secret("HH_USER_AGENT"),
                        employer_id=self.secret("HH_EMPLOYER_ID"))

    def service(self, session: str, state: State | None = None) -> RecruiterService:
        cfg = self.config()
        if not cfg.user_agent:
            raise Refused("HH_USER_AGENT is not set in this Hermes profile (hh requires it on every request): "
                          "add it to the profile's .env — see recruiter_setup_guide.")
        return RecruiterService(cfg, state=state, session=session,
                                client=hh.HHClient(cfg, auth=HermesAuth(self.request)), clock=self.clock)

    def open_state(self) -> State:
        return State(ensure_dir(Path(self.data_dir())) / STATE_FILE)

    def refused_here(self) -> str | None:
        reason = access.refusal(self.facts(), self.get_config)
        return access.explain(reason) if reason else None

    # ── tools ────────────────────────────────────────────────────────────────

    def handler(self, name: str):
        async def handle(args: dict, **kwargs) -> str:
            args = args if isinstance(args, dict) else {}
            if name == "recruiter_setup_guide":
                return setup_guide_text()
            refusal = self.refused_here()
            if refusal:
                return _error(refusal)
            try:
                result = await self.run(name, args, str(kwargs.get("session_id") or ""))
            except EXPLAINED as exc:
                return _error(str(exc))
            except OSError as exc:          # network failures (httpx errors arrive as ConnectionError) and files
                return _error(f"Network or file error ({type(exc).__name__}); try again.")
            return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        handle.__name__ = name
        return handle

    async def run(self, name: str, args: dict, session: str):
        if name == "recruiter_doctor":
            return "\n".join(await self.doctor())
        if name in ("hh_message_draft", "hh_stage_draft", *CONFIRMS) and not session:
            raise Refused(access.explain("no_session"))
        if name not in ("hh_message_draft", "hh_stage_draft", *CONFIRMS):
            return await READS[name](self.service(session or "-"), args)
        state = self.open_state()
        try:
            service = self.service(session, state)
            if name == "hh_message_draft":
                return await service.message_draft(str(args.get("negotiation_id", "")), args.get("text", ""))
            if name == "hh_stage_draft":
                return await service.stage_draft(str(args.get("negotiation_id", "")), str(args.get("action", "")))
            approve = self.evidence(session)
            try:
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

    def evidence(self, session: str):
        """The service's `approve`: true only when the person approved this very draft in this session."""
        async def approve(draft: Draft, _preview: str) -> bool:
            return self.approvals.consume(draft.id, session, draft.digest)
        return approve

    # ── hooks ────────────────────────────────────────────────────────────────

    def pre_tool_call(self, tool_name: str = "", args=None, session_id: str = "", **kwargs):
        """A confirmation → Hermes's human-approval gate with the preview of the stored draft; anything else → None.
        Never raises: a failure blocks the call (a raising hook would let it through to the handler, which then
        refuses for lack of evidence, but with a less useful message)."""
        if tool_name not in CONFIRMS:
            return None
        try:
            return self._ask(tool_name, args if isinstance(args, dict) else {}, str(session_id or ""))
        except Exception as exc:  # noqa: BLE001 - see the docstring: any failure blocks the call
            return {"action": "block", "message": f"{PLUGIN}: the confirmation could not be prepared "
                                                  f"({type(exc).__name__}). Nothing was sent."}

    def _ask(self, tool_name: str, args: dict, session: str) -> dict:
        refusal = self.refused_here()
        if refusal:
            return {"action": "block", "message": refusal}
        if not session:
            return {"action": "block", "message": access.explain("no_session")}
        kind, payload_of = CONFIRMS[tool_name]
        state = self.open_state()
        try:
            draft = Gate(state, session, clock=self.clock).check(str(args.get("draft_id", "")), kind, payload_of(args))
        except ConfirmError as exc:
            return {"action": "block", "message": str(exc)}
        finally:
            state.close()
        key = self.approvals.ask(draft.id, session, draft.digest)
        return {"action": "approve", "message": preview(draft), "rule_key": key}

    def post_approval_response(self, pattern_key: str = "", choice: str = "", **kwargs):
        self.approvals.record(pattern_key, choice)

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

        add(ok, "эта сессия может пользоваться тулами рекрутера")   # the gate let this doctor run
        add(ok, f"запись в hh — только после одобрения человеком в Hermes (черновик живёт {TTL_SECONDS // 60} мин); "
                "в режиме YOLO, с выключенными одобрениями и в фоновых запусках запись не выполняется")
        lines.append("doctor: FAIL" if failed else "doctor: OK")
        return lines


READS = {
    "hh_vacancies": lambda s, a: s.vacancies(int(a.get("page") or 0)),
    "hh_response_collections": lambda s, a: s.collections(str(a.get("vacancy_id", ""))),
    "hh_responses": lambda s, a: s.responses(str(a.get("vacancy_id", "")), str(a.get("collection") or "response"),
                                             int(a.get("page") or 0), int(a.get("per_page") or 20)),
    "hh_response": lambda s, a: s.response(str(a.get("negotiation_id", ""))),
    "hh_resume": lambda s, a: s.resume(str(a.get("resume_id", ""))),
    "hh_resume_pdf": lambda s, a: s.resume_pdf(str(a.get("resume_id", ""))),
    "hh_dictionaries": lambda s, a: s.dictionaries(a.get("names") or None),
}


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
    shell = Shell(ctx.get_config, request)
    for schema in schemas.ALL:
        ctx.register_tool(name=schema["name"], toolset=PLUGIN, schema=schema, handler=shell.handler(schema["name"]),
                          is_async=True)
    ctx.register_hook("pre_tool_call", shell.pre_tool_call)
    ctx.register_hook("post_approval_response", shell.post_approval_response)
    return shell
