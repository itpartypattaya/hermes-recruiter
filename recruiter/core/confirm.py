"""Draft → confirm: nothing visible to a candidate or an employer happens without a human in between.

A tool that would write to a job board is split in two. The draft tool checks the request and stores it:
kind, payload, a sha256 digest of both, the session that asked, the time. The confirm tool must repeat
the same payload (so the approval dialog of the AI harness shows the human the real text and target,
not just an opaque id) and is refused when the draft is unknown, belongs to another session, has been
used, is older than TTL_SECONDS or does not match the digest.

A draft is marked done only after the board accepted the action, not before: if the board call fails,
the same draft can be confirmed again within the TTL, and the board call carries an idempotency key
derived from the draft (see recruiter.boards.hh.client.message_key), so a retry cannot duplicate it.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass

from recruiter.core.state import State

TTL_SECONDS = 600


def digest(kind: str, payload: dict) -> str:
    canonical = json.dumps({"kind": kind, "payload": payload}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Draft:
    id: str
    kind: str
    session: str
    payload: dict
    digest: str
    created_at: float
    preview: dict

    @property
    def expires_at(self) -> float:
        return self.created_at + TTL_SECONDS


class ConfirmError(Exception):
    """reason: unknown | other_session | wrong_kind | used | expired | mismatch | in_progress | no_channel |
    not_approved."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class Gate:
    def __init__(self, state: State, session: str, clock=time.time):
        self.state = state
        self.session = session
        self.clock = clock

    def draft(self, kind: str, payload: dict, preview: dict | None = None) -> Draft:
        d = Draft(str(uuid.uuid4()), kind, self.session, payload, digest(kind, payload), self.clock(), preview or {})
        self.state.insert_draft(d.id, d.kind, d.session, d.payload, d.digest, d.created_at, d.preview)
        return d

    def check(self, draft_id: str, kind: str, payload: dict) -> Draft:
        """The live draft that this confirmation may execute; raises ConfirmError otherwise. Does not use it up."""
        row = self.state.get_draft(str(draft_id))
        if row is None:
            raise ConfirmError("unknown", "No such draft. Create a draft first and show it to the human.")
        if row["session"] != self.session:
            raise ConfirmError("other_session", "This draft was created in another session and cannot be "
                                                "confirmed here. Create a new draft in this session.")
        if row["kind"] != kind:
            raise ConfirmError("wrong_kind", f"This draft is a {row['kind']} draft, not {kind}.")
        if row["status"] == "done":
            raise ConfirmError("used", "This draft was already confirmed and done; it cannot be used twice.")
        if self.clock() - row["created_at"] > TTL_SECONDS:
            raise ConfirmError("expired", f"The draft is older than {TTL_SECONDS // 60} minutes. Create a new "
                                          "draft and show it to the human again.")
        if row["digest"] != digest(kind, payload):
            raise ConfirmError("mismatch", "The confirmation does not match the draft: pass exactly the values "
                                           "the draft tool returned. Nothing was sent.")
        return Draft(row["id"], row["kind"], row["session"], json.loads(row["payload"]), row["digest"],
                     row["created_at"], json.loads(row["preview"] or "{}"))

    def done(self, draft: Draft, result: dict) -> None:
        if not self.state.mark_done(draft.id, result, self.clock()):
            raise ConfirmError("used", "This draft was already confirmed and done.")
