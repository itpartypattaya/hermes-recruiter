"""Evidence that a person approved one confirmation call, in the memory of this Hermes process only.

How a confirmation reaches hh in Hermes:
1. the model calls `hh_message_confirm` / `hh_stage_confirm`;
2. the `pre_tool_call` hook checks the stored draft and opens an ask: a rule key unique to this one call
   (draft id + a fresh nonce), bound to the call's `tool_call_id`, and returns
   `{"action": "approve", "message": <preview>, "rule_key": <key>}`, which sends the call to Hermes's
   human-approval gate;
3. the person answers; Hermes fires `post_approval_response` with `pattern_key = "plugin_rule:<key>"`, the
   choice and the `tool_call_id` of the call being approved; an approving choice for the same call marks the
   ask approved, any other answer closes it;
4. the tool handler runs and consumes the approved ask of its draft (same session, same digest of the draft
   and of the preview it would show now — `plugin.seen` —, and the
   `tool_call_id` Hermes bound for this very call), once. With no call id, nothing is consumed.

The handler never acts without step 3. Hermes skips the person and the hook when YOLO is on, approvals are
off or nobody can answer (cron, unattended platforms) — and then the handler finds no evidence and refuses:
the plugin never turns those modes into a write on hh. A nonce per ask means a "session" or "always" answer
saved by Hermes never covers the next confirmation, so every write is approved by a person; the call id means
an approval left over from a call that broke off cannot be taken by another call.

One open question per session: while an ask waits for its answer, a second confirmation in the same session
is refused. Otherwise both could wait in Hermes's queue at once and one `/approve all` would send both.

Nothing is written to disk: a restart drops pending asks, and the model cannot forge an approval by
writing a file.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass

from recruiter.core.confirm import TTL_SECONDS

KEY_PREFIX = "hermes-recruiter:"
RULE_PREFIX = "plugin_rule:"          # Hermes namespaces a plugin's rule key with this (approval.gate)
APPROVED = frozenset({"once", "session", "always"})
# Hermes normalizes an adapter's answer before its own allow-list; the hook gets the raw answer, so the same
# normalization applies here (approval.gate.canonical_approval_choice in Hermes 0.23.6).
ALIASES = {"approve": "once", "approved": "once", "allow": "once"}
ASK_TTL_SECONDS = TTL_SECONDS


def approving(choice) -> bool:
    if not isinstance(choice, str):
        return False
    normalized = choice.strip().lower()
    return ALIASES.get(normalized, normalized) in APPROVED


def hermes_tool_call_id() -> str:
    """The id of the tool call Hermes is running now, "" when unknown. Hermes 0.23.6 binds it for the approval
    gate and the handler (tools/calls.py `_approval_observability`) and hands the same one to the approval hooks;
    there is no public getter, so it is read where Hermes keeps it."""
    try:
        from approval.context import _approval_tool_call_id
    except ImportError:
        return ""
    return str(_approval_tool_call_id.get() or "")


class Busy(Exception):
    """Another confirmation of this session is waiting for the person's answer."""


@dataclass
class Ask:
    key: str
    draft_id: str
    session: str
    digest: str
    call: str
    created: float
    answered: bool = False
    approved: bool = False


class Approvals:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._asks: dict[str, Ask] = {}

    def ask(self, draft_id: str, session: str, digest: str, call: str) -> str:
        """A new ask for this call; returns the rule key for Hermes. Raises Busy while another ask of the session
        waits for an answer. An answered ask of the same draft that was never used is dropped."""
        with self._lock:
            self._expire()
            if any(a.session == session and not a.answered for a in self._asks.values()):
                raise Busy("Another recruiter confirmation in this chat is waiting for the person's answer. Nothing "
                           "was sent. Let them answer it first, then confirm this one.")
            for old in [a for a in self._asks.values() if a.draft_id == draft_id and a.session == session]:
                del self._asks[old.key]
            key = f"{KEY_PREFIX}{draft_id}:{uuid.uuid4().hex[:12]}"
            self._asks[key] = Ask(key, draft_id, session, digest, call, self._clock())
            return key

    def record(self, pattern_key, choice, call) -> bool:
        """The person's answer to an ask (post_approval_response). True when it approved a live ask of the same
        call; any other answer to the ask closes it."""
        if not isinstance(pattern_key, str) or not pattern_key.startswith(RULE_PREFIX + KEY_PREFIX):
            return False
        with self._lock:
            self._expire()
            ask = self._asks.get(pattern_key[len(RULE_PREFIX):])
            if ask is None:
                return False
            if approving(choice) and isinstance(call, str) and call and call == ask.call:
                ask.answered = ask.approved = True
                return True
            del self._asks[ask.key]
            return False

    def consume(self, draft_id: str, session: str, digest: str, call: str) -> bool:
        """Take the approved ask of this draft for this call (one use). False when there is no evidence for it.
        Either way the call is over: whatever it asked is closed."""
        with self._lock:
            self._expire()
            mine = [a for a in self._asks.values() if call and a.call == call]
            for ask in mine:
                del self._asks[ask.key]
            return any(a.approved and a.draft_id == draft_id and a.session == session and a.digest == digest
                       for a in mine)

    def close(self, call: str) -> None:
        """The call is over (the handler returned or failed): whatever it asked is closed, so an ask nobody
        answered (YOLO, approvals off) does not hold the session."""
        with self._lock:
            for ask in [a for a in self._asks.values() if call and a.call == call]:
                del self._asks[ask.key]

    def _expire(self) -> None:
        now = self._clock()
        for old in [a for a in self._asks.values() if now - a.created > ASK_TTL_SECONDS]:
            del self._asks[old.key]
