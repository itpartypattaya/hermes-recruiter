"""Evidence that a human approved one confirmation, in the memory of this Hermes process only.

How a confirmation reaches hh in Hermes:
1. the model calls `hh_message_confirm` / `hh_stage_confirm`;
2. the `pre_tool_call` hook checks the stored draft and opens an ask: a rule key unique to this one call
   (draft id + a fresh nonce), and returns `{"action": "approve", "message": <preview>, "rule_key": <key>}`,
   which sends the call to Hermes's human-approval gate;
3. the human answers; Hermes fires `post_approval_response` with `pattern_key = "plugin_rule:<key>"` and the
   choice, and an approving choice marks that ask approved;
4. the tool handler runs and consumes the approved ask of its draft (same session, same digest), once.

The handler never acts without step 3. Hermes skips the human and the hook when YOLO is on, approvals are
off or nobody can answer (cron, unattended platforms) — and then the handler finds no evidence and refuses:
the plugin never turns those modes into a write on hh. A nonce per ask means a "session" or "always" answer
saved by Hermes never covers the next confirmation, so every write is approved by a person.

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


@dataclass
class Ask:
    key: str
    draft_id: str
    session: str
    digest: str
    created: float
    approved: bool = False


class Approvals:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._asks: dict[str, Ask] = {}

    def ask(self, draft_id: str, session: str, digest: str) -> str:
        """A new ask for this draft; returns the rule key for Hermes. An older ask of the same draft in the same
        session is dropped: one approval answers one question."""
        with self._lock:
            self._expire()
            for old in [a for a in self._asks.values() if a.draft_id == draft_id and a.session == session]:
                del self._asks[old.key]
            key = f"{KEY_PREFIX}{draft_id}:{uuid.uuid4().hex[:12]}"
            self._asks[key] = Ask(key, draft_id, session, digest, self._clock())
            return key

    def record(self, pattern_key, choice) -> bool:
        """The human's answer to an ask (post_approval_response). True when it approved a live ask."""
        if not isinstance(pattern_key, str) or not pattern_key.startswith(RULE_PREFIX + KEY_PREFIX):
            return False
        if not approving(choice):
            return False
        with self._lock:
            self._expire()
            ask = self._asks.get(pattern_key[len(RULE_PREFIX):])
            if ask is None:
                return False
            ask.approved = True
            return True

    def consume(self, draft_id: str, session: str, digest: str) -> bool:
        """Take the approved ask of this draft (one use). False when there is no evidence for it."""
        with self._lock:
            self._expire()
            for ask in list(self._asks.values()):
                if ask.draft_id == draft_id and ask.session == session and ask.digest == digest and ask.approved:
                    del self._asks[ask.key]
                    return True
            return False

    def _expire(self) -> None:
        now = self._clock()
        for old in [a for a in self._asks.values() if now - a.created > ASK_TTL_SECONDS]:
            del self._asks[old.key]
