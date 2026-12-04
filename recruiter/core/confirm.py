"""Draft → confirm: nothing visible to a candidate or an employer happens without a human in between.

A tool that would write to a job board is split in two. The draft tool checks the request and stores it:
kind, payload, a sha256 digest of both, the session that asked, the employer account it was made
under, the time. The confirm tool must repeat the same payload (so the approval dialog of the AI
harness shows the human the real text and target, not just an opaque id) and is refused when the draft
is unknown, belongs to another session or another employer, has been used, is being confirmed right
now, is older than TTL_SECONDS or does not match the digest.

A confirmation first claims the draft in the database (pending → confirming, an atomic compare-and-set,
so two confirmations never both reach the board), then asks the human, then calls the board. The draft
is marked done only after the board accepted the action: if the human declines or the board refuses,
the draft goes back and can be confirmed again within the TTL; if the board gave no clear answer, the
draft becomes `unknown` — the action may have gone through. A retry is still allowed, because both writes
are safe to repeat: a message carries an idempotency key derived from the draft
(recruiter.boards.hh.client.message_key), a stage change first checks the current stage.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass

from recruiter.core.state import State

TTL_SECONDS = 600
OTHER_EMPLOYER = "This draft was made under another hh employer account than the one signed in now. Create a new draft."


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
    employer: str = ""
    status: str = "pending"

    @property
    def expires_at(self) -> float:
        return self.created_at + TTL_SECONDS


class ConfirmError(Exception):
    """reason: unknown | other_session | other_employer | wrong_kind | used | in_progress | expired | mismatch |
    no_channel | not_approved."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class Gate:
    def __init__(self, state: State, session: str, clock=time.time):
        self.state = state
        self.session = session
        self.clock = clock

    def draft(self, kind: str, payload: dict, preview: dict | None = None, employer: str = "") -> Draft:
        d = Draft(str(uuid.uuid4()), kind, self.session, payload, digest(kind, payload), self.clock(), preview or {},
                  employer)
        self.state.insert_draft(d.id, d.kind, d.session, d.payload, d.digest, d.created_at, d.preview, d.employer)
        return d

    def check(self, draft_id: str, kind: str, payload: dict, employer: str | None = None) -> Draft:
        """The live draft that this confirmation may execute; raises ConfirmError otherwise. Does not claim it.
        employer — the employer account signed in now; None: the caller compares it later (after the human)."""
        row = self.state.get_draft(str(draft_id))
        if row is None:
            raise ConfirmError("unknown", "No such draft. Create a draft first and show it to the human.")
        if row["session"] != self.session:
            raise ConfirmError("other_session", "This draft was created in another session and cannot be "
                                                "confirmed here. Create a new draft in this session.")
        if employer is not None and row["employer"] != employer:
            raise ConfirmError("other_employer", OTHER_EMPLOYER)
        if row["kind"] != kind:
            raise ConfirmError("wrong_kind", f"This draft is a {row['kind']} draft, not {kind}.")
        if row["status"] == "done":
            raise ConfirmError("used", "This draft was already confirmed and done; it cannot be used twice.")
        if row["status"] == "confirming":
            raise ConfirmError("in_progress", "This draft is being confirmed right now.")
        if self.clock() - row["created_at"] > TTL_SECONDS:
            raise ConfirmError("expired", f"The draft is older than {TTL_SECONDS // 60} minutes. Create a new "
                                          "draft and show it to the human again.")
        if row["digest"] != digest(kind, payload):
            raise ConfirmError("mismatch", "The confirmation does not match the draft: pass exactly the values "
                                           "the draft tool returned. Nothing was sent.")
        return Draft(row["id"], row["kind"], row["session"], json.loads(row["payload"]), row["digest"],
                     row["created_at"], json.loads(row["preview"] or "{}"), row["employer"], row["status"])

    def claim(self, draft: Draft) -> None:
        """pending/unknown → confirming, or ConfirmError when another confirmation took the draft first."""
        if not self.state.move(draft.id, draft.status, "confirming"):
            raise ConfirmError("in_progress", "This draft is being confirmed right now.")

    def release(self, draft: Draft, unclear: bool, error: str | None = None) -> None:
        """confirming → back. unclear: the board gave no clear answer, so the action may have gone through;
        once a draft is unknown it stays unknown."""
        self.state.move(draft.id, "confirming", "unknown" if unclear or draft.status == "unknown" else "pending",
                        error)

    def done(self, draft: Draft, result: dict) -> None:
        if not self.state.mark_done(draft.id, result, self.clock()):
            raise ConfirmError("used", "This draft was already confirmed and done.")
