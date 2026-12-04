"""Human approval of a write in MCP: the server itself asks the human through the client.

`destructiveHint` is a hint; in auto-approve modes (YOLO, Full Access) a client runs `*_confirm` without asking,
and the model could confirm by itself. So `*_confirm` does not act on the model's call alone: before the tool
body runs, a resolver (MCP SDK `Resolve` / `Elicit`) asks the human through the client's interface with the
preview of the stored draft, and the body acts only on "accept" with the box ticked. The SDK picks the transport:
a standalone `elicitation/create` mid-call (protocol <= 2025-11-25) or an `InputRequiredResult` the client
answers by retrying the call (>= 2026-07-28). Either way the answer comes from the client, not from the model.

Clients differ in what they do with an elicitation in auto-approve modes, so the owner enables the channel per
client after checking it (`RECRUITER_MCP_CONFIRM_CLIENTS=name` or `name@version-prefix`, comma-separated, names
as the client reports them at connection). A client that is not enabled or cannot show a form gets read-only
access. The draft is checked again after the answer: an answer that comes after the draft expired sends nothing.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from mcp.server.mcpserver import Context, Elicit
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

SETTING = "RECRUITER_MCP_CONFIRM_CLIENTS"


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


def require_channel(ctx: Context, enabled: frozenset[str]) -> None:
    """ToolError unless this client is enabled by the owner and can show a form to the human."""
    name, version = client_identity(ctx)
    if not client_enabled(enabled, name, version):
        raise ToolError(
            f"Writes are off for this client ({name} {version}): its owner has not enabled confirmation in it. "
            f"After checking that the client shows the confirmation question even in auto-approve modes, add "
            f"'{name}' to {SETTING}. Until then do it in the hh account; the draft has the text.")
    caps = ctx.client_capabilities
    elicitation = getattr(caps, "elicitation", None)
    # an empty `elicitation: {}` means form mode (spec 2025-11-25); a client that declares only url mode cannot show a form
    if elicitation is None or (elicitation.form is None and elicitation.url is not None):
        raise ToolError(
            f"This client ({name} {version}) cannot ask you to confirm (no form elicitation), so writes are off here. "
            "Do it in the hh account; the draft has the text.")


async def ask(ctx: Context, enabled: frozenset[str], preview: Callable[[], Awaitable[str]]) -> Elicit[Approval]:
    """The question for the human: the text `preview()` returns for the stored draft. preview() raises ToolError
    when the draft cannot be confirmed (unknown, used, expired…), and then nobody is asked."""
    require_channel(ctx, enabled)
    return Elicit(await preview(), Approval)


def accepted(outcome) -> bool:
    """Only an "accept" with the box ticked counts; decline, cancel and an unticked box do not."""
    return getattr(outcome, "action", None) == "accept" and bool(getattr(getattr(outcome, "data", None), "send", False))
