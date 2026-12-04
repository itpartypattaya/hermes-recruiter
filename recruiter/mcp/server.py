"""MCP server over stdio: the recruiter tools for Claude, Codex, Kimi Code, Codewhale and other MCP clients.

Reads carry `readOnlyHint`. Every action a candidate sees is a pair: `*_draft` (read-only, stores the
request) and `*_confirm` (`destructiveHint`). The hint is not the safeguard: `*_confirm` acts only after the
human accepted the server's own question — in the client, if the owner enabled it, or else in the owner's
Telegram bot, if it is set up (recruiter.mcp.approval, recruiter.mcp.telegram); otherwise the server is read-only.
"""

import asyncio
from typing import Annotated

from mcp.server.elicitation import ElicitationResult
from mcp.server.mcpserver import Context, Elicit, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from recruiter import __version__, doctor
from recruiter.boards.hh import client as hh
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError
from recruiter.core.home import load_settings
from recruiter.core.locking import LockTimeout
from recruiter.core.state import NewerSchema
from recruiter.mcp import telegram as tg
from recruiter.mcp.approval import SETTING, Approval, accepted, ask, client_identity, parse_clients, telegram_of
from recruiter.service import MESSAGE, STAGE, RecruiterService, Refused, normalize_text, setup_guide_text

INSTRUCTIONS = """\
Recruiter tools for hh.ru (employer side). Reading vacancies, responses and resumes is free and safe.
Anything the candidate sees — a message, a change of stage of a response (a refusal included) — is a pair:
first the *_draft tool; show the human the candidate, the vacancy and the exact text or stage change; when the
human wants it done, call the *_confirm tool with the same values. The server then asks the human to approve
it — in this client, or with buttons in the human's own Telegram bot; nothing happens without that approval, and
a Telegram confirmation waits until the human presses a button. Where no confirmation channel is set up the
server is read-only: give the human the draft to act on in the hh account. Drafts live 10 minutes.
If hh tools fail with a sign-in or settings problem, call recruiter_doctor and follow recruiter_setup_guide."""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
DOWNLOAD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)

# Refusals the model must read to act on (wrong draft, hh limit, sign-in lost): their text is safe by
# construction (no tokens, only hh codes). Anything else stays a generic "Error executing tool".
EXPLAINED = (ConfirmError, Refused, hh.HHError, hh.HHAuthError, hh.NoChatError, hh.StageActionError,
             hh.UnsafeId, hh.UnsafeURL, hh.VacancyWritesDisabled, LockTimeout, NewerSchema)


async def explained(coro):
    try:
        return await coro
    except EXPLAINED as exc:
        raise ToolError(str(exc)) from exc
    except OSError as exc:                 # network failures of aiohttp and timeouts are OSError
        raise ToolError(f"Network or file error ({type(exc).__name__}); try again.") from exc


def decided(answer: bool):
    """The human's answer, already collected by the resolver, in the shape the service asks for."""
    async def approve(draft, preview: str) -> bool:
        return answer
    return approve


def approver(approval, ctx: Context):
    """The service's `approve`: the elicitation answer the resolver collected, or — when the resolver picked
    Telegram — a question to the owner's bot, asked after the service claimed the draft."""
    channel = telegram_of(approval)
    if channel is not None:
        name, version = client_identity(ctx)
        return channel.approver(f"{name} {version}".strip()[:60])
    return decided(accepted(approval))


def build_server(service: RecruiterService, confirm_clients: frozenset[str] = frozenset(),
                 telegram: tg.TelegramChannel | None = None) -> MCPServer:
    server = MCPServer(name="hermes-recruiter", version=__version__, instructions=INSTRUCTIONS)

    # Resolvers run before the confirm tools' bodies: they check the draft and ask the human in the client, or
    # pick the Telegram channel; async, so the SQLite handle stays on the event-loop thread.
    async def ask_message(draft_id: str, negotiation_id: str, text: str, ctx: Context) -> Elicit[Approval]:
        payload = {"negotiation_id": str(negotiation_id), "text": normalize_text(text)}
        return await ask(ctx, confirm_clients, lambda: explained(service.preview(draft_id, MESSAGE, payload)),
                         telegram)

    async def ask_stage(draft_id: str, negotiation_id: str, action: str, ctx: Context) -> Elicit[Approval]:
        payload = {"negotiation_id": str(negotiation_id), "action": action}
        return await ask(ctx, confirm_clients, lambda: explained(service.preview(draft_id, STAGE, payload)),
                         telegram)

    @server.tool(annotations=READ)
    async def hh_vacancies(page: int = 0) -> dict:
        """Active vacancies of the employer on hh.ru with response counters."""
        return await explained(service.vacancies(page))

    @server.tool(annotations=READ)
    async def hh_response_collections(vacancy_id: str) -> dict:
        """Collections (stages) of responses of a vacancy with counters: response, consider, phone_interview…"""
        return await explained(service.collections(vacancy_id))

    @server.tool(annotations=READ)
    async def hh_responses(vacancy_id: str, collection: str = "response", page: int = 0, per_page: int = 20) -> dict:
        """Responses of a vacancy in one collection: candidate, resume id, age if given, experience, chat, actions."""
        return await explained(service.responses(vacancy_id, collection, page, per_page))

    @server.tool(annotations=READ)
    async def hh_response(negotiation_id: str) -> dict:
        """One response: candidate, vacancy, current stage and the stage actions hh allows for it now."""
        return await explained(service.response(negotiation_id))

    @server.tool(annotations=READ)
    async def hh_resume(resume_id: str) -> dict:
        """Full resume as hh returns it to the employer (photo and download links left out)."""
        return await explained(service.resume(resume_id))

    @server.tool(annotations=DOWNLOAD)
    async def hh_resume_pdf(resume_id: str) -> dict:
        """Download the resume PDF into RECRUITER_HOME/cache/resumes (kept 30 days); returns the local path."""
        return await explained(service.resume_pdf(resume_id))

    @server.tool(annotations=READ)
    async def hh_dictionaries(names: list[str] | None = None) -> dict:
        """hh dictionaries (employment, schedule, experience…). Without names — the list of available ones."""
        return await explained(service.dictionaries(names))

    @server.tool(annotations=READ)
    async def hh_message_draft(negotiation_id: str, text: str) -> dict:
        """Prepare a message to the candidate in the chat of their response. Sends nothing.
        Show the result to the human; to send it, call hh_message_confirm."""
        return await explained(service.message_draft(negotiation_id, text))

    @server.tool(annotations=WRITE)
    async def hh_message_confirm(draft_id: str, negotiation_id: str, text: str,
                                 approval: Annotated[ElicitationResult[Approval], Resolve(ask_message)],
                                 ctx: Context) -> dict:
        """Send a drafted message. Pass exactly the draft_id, negotiation_id and text that hh_message_draft
        returned. The server asks the human to approve it (in this client or in their Telegram bot) and sends
        only on approval."""
        return await explained(service.message_confirm(draft_id, negotiation_id, text, approver(approval, ctx)))

    @server.tool(annotations=READ)
    async def hh_stage_draft(negotiation_id: str, action: str) -> dict:
        """Prepare a change of stage of a response (e.g. consider, phone_interview, discard_by_employer).
        The candidate sees it. Changes nothing; show it to the human first."""
        return await explained(service.stage_draft(negotiation_id, action))

    @server.tool(annotations=WRITE)
    async def hh_stage_confirm(draft_id: str, negotiation_id: str, action: str,
                               approval: Annotated[ElicitationResult[Approval], Resolve(ask_stage)],
                               ctx: Context) -> dict:
        """Apply a drafted stage change. Pass exactly the draft_id, negotiation_id and action that
        hh_stage_draft returned. The server asks the human to approve it (in this client or in their Telegram
        bot) first."""
        return await explained(service.stage_confirm(draft_id, negotiation_id, action, approver(approval, ctx)))

    @server.tool(annotations=LOCAL)
    async def recruiter_doctor() -> str:
        """Check the setup: data folder, hh settings, sign-in, access to hh, how writes are confirmed. Read-only."""
        ok, lines = await asyncio.to_thread(doctor.run, service.cfg, None, confirm_clients)
        return "\n".join(lines)

    @server.tool(annotations=LOCAL)
    def recruiter_setup_guide() -> str:
        """Step-by-step guide (Russian) to register an hh.ru app and sign in; walk the user through it."""
        return setup_guide_text()

    return server


def main() -> int:
    cfg = HHConfig.load()
    settings = load_settings(cfg.home)
    try:
        telegram = tg.from_settings(settings, cfg.home)
    except tg.SettingsError:
        telegram = None            # recruiter_doctor names the setting to fix; writes stay off meanwhile
    build_server(RecruiterService(cfg), parse_clients(settings.get(SETTING, "")), telegram).run("stdio")
    return 0
