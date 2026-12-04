"""Will the person see the whole preview where Hermes asks them? A write is approved only if they will.

The plugin hands its preview to Hermes as the `description` of a plugin approval; Hermes 0.23.6 shows it but
cuts a long one, and its own "the card shows the whole action" guard looks at the `command` field (here the
tool name), so the Approve button stays live under a cut text while the whole text goes to hh. What each
surface keeps of the description (Hermes 0.23.6):
- Telegram: 500 UTF-16 units after HTML escaping (`plugins/platforms/telegram/adapter.py`, `_EA_REASON_BUDGET`);
- Discord: 300 characters; Slack: 500 characters (their `_EA_REASON_BUDGET`, no escaping);
- local CLI and TUI: the approval panel wraps the description at ~64 columns and shows at most 10 rows, fewer
  in a short terminal (`hermes_cli/cli_tui_mixin.py`); Desktop and editors over ACP get the same limit, their
  rendering was not checked;
- any other platform: unknown, so no write is approved there.
Every limit is measured the strict way (HTML escaping and UTF-16 units everywhere, wrapping at 56 columns),
so a preview that passes here fits there.
"""
from __future__ import annotations

import html
import textwrap

# messaging platform → what Hermes keeps of the description, in units of `units()`
PLATFORM_BUDGET = {"telegram": 500, "discord": 300, "slack": 500}
LOCAL_COLUMNS = 56
LOCAL_ROWS = 10
NAMES = {"telegram": "Telegram", "discord": "Discord", "slack": "Slack"}


def units(text: str) -> int:
    """Length after HTML escaping, in UTF-16 code units (what Telegram counts)."""
    return len(html.escape(text).encode("utf-16-le")) // 2


def rows(text: str, columns: int = LOCAL_COLUMNS) -> int:
    return sum(max(1, len(textwrap.wrap(line, columns, break_on_hyphens=False))) for line in text.split("\n"))


def unfit(preview: str, platform: str) -> str | None:
    """None when the whole preview is shown on this surface (`platform` "" = a local session); otherwise why not,
    for the model to act on."""
    platform = (platform or "").strip().lower()
    if not platform:
        if rows(preview) <= LOCAL_ROWS:
            return None
        return (f"Too long to approve here: Hermes's approval panel shows about {LOCAL_ROWS} lines of "
                f"{LOCAL_COLUMNS} characters and would hide the end. Nothing was sent. Shorten the message, or send "
                "it from the hh account.")
    budget = PLATFORM_BUDGET.get(platform)
    if budget is None:
        return (f"Hermes on {platform} may show the approval text cut, so messages and stage changes are not "
                "approved from here. Nothing was sent. Confirm it from a direct chat with the bot in Telegram or in "
                "Hermes on the computer, or do it in the hh account.")
    if units(preview) <= budget:
        return None
    over = units(preview) - budget
    return (f"Too long to approve in {NAMES.get(platform, platform)}: Hermes shows {budget} characters of the approval "
            f"text there (quotes and & count extra) and would hide the end. Nothing was sent. Shorten the message by "
            f"at least {over} characters, or confirm it in Hermes on the computer, or send it from the hh account.")
