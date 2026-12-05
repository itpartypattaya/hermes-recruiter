"""Human approval of a write in MCP: the server itself asks the human, through a channel the model cannot answer.

`destructiveHint` is a hint; in auto-approve modes (YOLO, Full Access) a client runs `*_confirm` without asking,
and the model could confirm by itself. So `*_confirm` does not act on the model's call alone. Before the tool body
runs, a resolver (MCP SDK `Resolve`) checks the stored draft and picks the channel, in this order:

1. Elicitation, in a client the owner enabled after checking it (`RECRUITER_MCP_CONFIRM_CLIENTS=name` or
   `name@version-prefix`, comma-separated, names as the client reports them at connection) and that can show a
   form. The resolver returns `Elicit` with the preview, and the body acts only on "accept" with the box ticked.
   The SDK picks the transport: a standalone `elicitation/create` mid-call (protocol <= 2025-11-25) or an
   `InputRequiredResult` the client answers by retrying the call (>= 2026-07-28). Either way the answer comes
   from the client, not from the model.
2. The owner's Telegram bot (recruiter.mcp.telegram), when it is set up: the resolver returns the channel, and the
   body asks the owner there after checking and claiming the draft; only the owner's ✅ counts.
3. Neither: a refusal that names the client, so the owner knows what to check. The server stays read-only.

The choice depends only on the client and the settings, never on an answer: a decline, a cancel or a timeout of
the channel that was asked ends the attempt and does not fall through to the next channel. The draft is checked
again after the answer: an answer that comes after the draft expired sends nothing.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from mcp.server.elicitation import AcceptedElicitation
from mcp.server.mcpserver import Context, Elicit
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from recruiter.mcp.telegram import TelegramChannel

SETTING = "RECRUITER_MCP_CONFIRM_CLIENTS"
FORM_HINT = " Отметьте «Подтверждаю», чтобы выполнить; иначе ничего не произойдёт."
TELEGRAM_HINT = ("Or set up confirmation through your own Telegram bot (RECRUITER_TELEGRAM_BOT_TOKEN, "
                 "RECRUITER_TELEGRAM_CHAT_ID; see docs/setup/telegram-confirm.md, recruiter_doctor shows what is missing).")


class Approval(BaseModel):
    send: bool = Field(default=False, title="Подтверждаю", description="Отметьте, чтобы выполнить действие")


def parse_clients(raw: str) -> frozenset[str]:
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def client_enabled(enabled: frozenset[str], name: str, version: str) -> bool:
    for entry in enabled:
        entry_name, _, prefix = entry.partition("@")
        if entry_name == name and version.startswith(prefix):
            return True
    return False


def client_identity(ctx: Context) -> tuple[str, str]:
    params = ctx.request_context.session.client_params
    info = getattr(params, "client_info", None)
    return (getattr(info, "name", "") or "unknown", getattr(info, "version", "") or "")


def can_show_form(ctx: Context) -> bool:
    elicitation = getattr(ctx.client_capabilities, "elicitation", None)
    # an empty `elicitation: {}` means form mode (spec 2025-11-25); a client that declares only url mode cannot show a form
    return elicitation is not None and not (elicitation.form is None and elicitation.url is not None)


def pick_channel(ctx: Context, enabled: frozenset[str], telegram: TelegramChannel | None) -> str | TelegramChannel:
    """"elicitation", the Telegram channel, or ToolError: this client is read-only."""
    name, version = client_identity(ctx)
    if client_enabled(enabled, name, version):
        if can_show_form(ctx):
            return "elicitation"
        if telegram is not None:
            return telegram
        raise ToolError(
            f"This client ({name} {version}) cannot ask you to confirm (no form elicitation), so writes are off here. "
            f"Do it in the hh account; the draft has the text. {TELEGRAM_HINT}")
    if telegram is not None:
        return telegram
    raise ToolError(
        f"Writes are off for this client ({name} {version}): its owner has not enabled confirmation in it. "
        f"After checking that the client shows the confirmation question even in auto-approve modes, add "
        f"'{name}' to {SETTING}. {TELEGRAM_HINT} Until then do it in the hh account; the draft has the text.")


async def ask(ctx: Context, enabled: frozenset[str], preview: Callable[[], Awaitable[str]],
              telegram: TelegramChannel | None = None) -> Elicit[Approval] | TelegramChannel:
    """The question for the human: `Elicit` with the text `preview()` returns for the stored draft, or the Telegram
    channel the tool body asks through. preview() raises ToolError when the draft cannot be confirmed (unknown,
    used, expired, another account…), and then nobody is asked. The Telegram path needs no preview here: the
    service checks the draft and the account itself before it asks the human (RecruiterService._confirm)."""
    channel = pick_channel(ctx, enabled, telegram)
    if isinstance(channel, TelegramChannel):
        return channel
    return Elicit(await preview() + FORM_HINT, Approval)


def telegram_for(ctx: Context, enabled: frozenset[str], telegram: TelegramChannel | None) -> TelegramChannel | None:
    """The Telegram channel when a confirmation from this client would be asked there; None otherwise (a form, or
    no channel at all — then the confirmation itself explains)."""
    try:
        channel = pick_channel(ctx, enabled, telegram)
    except ToolError:
        return None
    return channel if isinstance(channel, TelegramChannel) else None


def telegram_of(outcome) -> TelegramChannel | None:
    """The Telegram channel the resolver picked, if it did (the SDK hands a plain resolver value over as accepted)."""
    if isinstance(outcome, AcceptedElicitation) and isinstance(outcome.data, TelegramChannel):
        return outcome.data
    return None


def accepted(outcome) -> bool:
    """Only an elicitation "accept" with the box ticked counts; decline, cancel, an unticked box and anything that is
    not the form's answer do not."""
    return (isinstance(outcome, AcceptedElicitation) and isinstance(outcome.data, Approval)
            and outcome.data.send is True)
