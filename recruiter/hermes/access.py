"""Who may use the recruiter tools, and where. The context must be established positively, else refuse.

The tools read candidates' personal data and act in the employer's hh account, so:
- in a messaging platform (Telegram, Discord, …) only people the owner listed in `allowed_user_ids`
  (`"<platform>:<user id>"`, e.g. `"telegram:12345"`), and by default only in a direct chat with the bot
  (`dm_only`), where nobody else reads the answers. Writing (a draft or a confirmation of a message or a
  stage change) only in a direct chat, whatever `dm_only` says: in a group Hermes lets another member answer
  the approval, and the plugin cannot check who answered — a group gets reads only;
- locally (Hermes CLI, TUI, Desktop, an editor over ACP) — the owner of the machine, unless the owner turned
  it off (`allow_local_sessions: false`);
- never in cron jobs, kanban workers, `hermes -z` one-shots or other runs without a person in the chat.

Values come from `gateway.session_context.bound_session_env`: it returns "" for anything this turn did not
bind, so stale `HERMES_SESSION_*` variables of the process never count as context. A local session binds no
platform; its client is the creation label of the turn's frozen policy (`gateway.session_policy`), and only
the labels of the four interactive clients count (kanban, `oneshot` and third-party `tool` sessions do not).
"""
from __future__ import annotations

from collections.abc import Callable

_NAMES = {
    "platform": "HERMES_SESSION_PLATFORM",
    "chat_type": "HERMES_SESSION_CHAT_TYPE",
    "actor_id": "HERMES_SESSION_ACTOR_ID",
    "chat_id": "HERMES_SESSION_CHAT_ID",
    "thread_id": "HERMES_SESSION_THREAD_ID",
    "cron": "HERMES_CRON_SESSION",
}
# `attachments_chat` of another shape: matches no chat, so files people sent are read nowhere.
NO_CHAT = ("", "", "")
# Creation labels of interactive local clients (`gui` is Desktop), as `gateway.session_policy.SURFACES`.
LOCAL_CLIENTS = frozenset({"cli", "tui", "gui", "acp"})

REASONS = {
    "no_session_context": "this Hermes does not tell plugins who is in the session",
    "cron": "scheduled jobs cannot use the recruiter tools",
    "kanban": "kanban workers cannot use the recruiter tools",
    "surface_not_allowed": "only interactive sessions (a chat with an allowed person, or Hermes on this machine) "
                           "can use the recruiter tools",
    "local_not_allowed": "local sessions are turned off in the plugin settings (allow_local_sessions)",
    "not_dm": "only a direct chat with the bot can use the recruiter tools (dm_only)",
    "user_not_allowed": "this person is not in allowed_user_ids of the plugin settings",
    "no_session": "this session has no id",
    "write_not_in_dm": "messages to candidates and stage changes are prepared and approved only in a direct chat "
                       "with the bot, because in a group another member could answer the approval; reading works "
                       "here. Nothing was sent",
}


def switch(get_config: Callable, key: str, default: bool) -> bool:
    """A boolean setting: Hermes passes a value that breaks `config_schema` through with a warning, so anything
    but a real boolean falls back to the default."""
    value = get_config(key, default=default)
    return value if isinstance(value, bool) else default


def allowed_users(value) -> set[str]:
    """`"<platform>:<id>"` entries; anything of another shape lets nobody in."""
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(x, str) for x in items):
        return set()
    found = set()
    for item in items:
        platform, sep, user = item.strip().partition(":")
        if sep and platform.strip() and user.strip():
            found.add(f"{platform.strip().lower()}:{user.strip()}")
    return found


def _local_source() -> str:
    try:
        from gateway.session_policy import active_policy
    except ImportError:
        return ""
    policy = active_policy()
    return str(getattr(policy, "source", "") or "") if policy is not None else ""


def session_facts() -> dict | None:
    """What this turn bound, or None when Hermes offers no bound-context reader."""
    try:
        from gateway.session_context import bound_session_env
    except ImportError:
        return None
    facts = {key: bound_session_env(name) for key, name in _NAMES.items()}
    facts["source"] = _local_source()
    return facts


def refusal(facts: dict | None, get_config: Callable, *, writing: bool = False) -> str | None:
    """None when the tools may run here; otherwise a reason code (REASONS). `writing`: a draft or a confirmation."""
    if facts is None:
        return "no_session_context"
    if facts["cron"]:
        return "cron"
    platform = str(facts["platform"] or "").strip().lower()
    if platform:
        if switch(get_config, "dm_only", True) and facts["chat_type"] != "dm":
            return "not_dm"
        actor = str(facts["actor_id"] or "").strip()
        if not actor or f"{platform}:{actor}" not in allowed_users(get_config("allowed_user_ids", default=[])):
            return "user_not_allowed"
        if writing and facts["chat_type"] != "dm":
            return "write_not_in_dm"
        return None
    source = facts["source"]
    if source not in LOCAL_CLIENTS:
        return "kanban" if source == "kanban" else "surface_not_allowed"
    if not switch(get_config, "allow_local_sessions", True):
        return "local_not_allowed"
    return None


def attachments_chat(get_config: Callable) -> tuple[str, str, str] | None:
    """Where files people send through the bot may be read: `attachments_chat` `"<platform>:<chat id>"` (the chat id
    may hold colons, as a Matrix room's does) and, for one forum topic or thread, `attachments_thread` → (platform,
    chat, thread or ""). None: neither is set, any chat of the profile. A value of another shape, or a thread without
    a chat → NO_CHAT."""
    chat, thread = get_config("attachments_chat", default=""), get_config("attachments_thread", default="")
    if chat in (None, "") and thread in (None, ""):
        return None
    if not isinstance(chat, str) or isinstance(thread, bool) or not isinstance(thread, (str, int, type(None))):
        return NO_CHAT
    platform, sep, chat_id = chat.strip().partition(":")
    thread = "" if thread is None else str(thread).strip()
    if not (sep and platform.strip() and chat_id.strip()):
        return NO_CHAT
    return platform.strip().lower(), chat_id.strip(), thread


def attachments_here(facts: dict | None, get_config: Callable) -> bool:
    """May this turn read the documents Hermes's gateway saved? The gateway keeps one folder for every chat of the
    profile, so the chat is checked here, by the turn's bound chat and thread. A Telegram forum's General topic is 1
    in its links, and Hermes binds no thread there."""
    chat = attachments_chat(get_config)
    if chat is None:
        return True
    if chat == NO_CHAT or not facts:
        return False
    platform, chat_id, thread = chat
    here = str(facts.get("thread_id") or "").strip()
    if platform == "telegram" and thread == "1" and here == "":
        here = "1"
    return (str(facts.get("platform") or "").strip().lower() == platform
            and str(facts.get("chat_id") or "").strip() == chat_id
            and (not thread or here == thread))


def explain(reason: str) -> str:
    return f"Not allowed here: {REASONS.get(reason, reason)}."
