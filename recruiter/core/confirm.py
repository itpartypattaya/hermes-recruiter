"""Draft → confirm: nothing visible to a candidate or an employer happens without a human in between.

A tool that would write to a job board is split in two. The draft tool checks the request and stores it:
kind, payload, the preview the human is shown (candidate, vacancy, stages), the session that asked, the hh
employer and manager accounts it was made under, the time, and a sha256 digest that seals all of them. The
confirm tool must repeat the same payload (so the approval dialog of the AI harness shows the human the real
text and target, not just an opaque id) and is refused when the draft is unknown, belongs to another session,
employer or manager, has been used, is being confirmed right now, is older than TTL_SECONDS, does not match its
own digest any more (changed in the database), or differs from what the confirmation repeats.

`Gate.check` returns the one checked draft: the stored payload, sealed by the digest and equal to the caller's.
The preview the human sees and the action sent to the board are both built from that object, so the human
approves exactly what goes out. The digest is not a secret: whoever can write the database can also reseal a
row (and call the board with the token directly) — it keeps the pieces of a draft together, it does not stand
in for a trust anchor outside the agent's reach.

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
# Drafts hold the approved text and the names in the preview; one whose outcome is known is kept as long as the
# downloaded resumes it was written about (30 days), then goes when a new draft is made. Far longer than any
# confirmation can last (TTL_SECONDS and a request), so a draft that may still be retried is never deleted.
KEEP_SECONDS = 30 * 86400
STALE_S = 600               # a request to hh ends well within this (60 s timeout, a token refresh, Hermes's own wait)
UNCLEAR = ("The draft is older than {minutes} minutes and its outcome is unknown: hh gave no clear answer, so it may have "
           "gone through. Ask the human to look in hh first, and make a new draft only if it is not there.")
OTHER_EMPLOYER = "This draft was made under another hh employer account than the one signed in now. Create a new draft."
OTHER_MANAGER = ("This draft was made by another hh manager of this employer than the one signed in now. Create a new "
                 "draft under the account that will send it.")


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def seal(kind: str, payload: dict, preview: dict, session: str, employer: str, manager: str,
         created_at: float) -> str:
    """The digest of everything a draft is: what is sent, what the human is shown, whose it is and when."""
    fields = {"kind": kind, "payload": payload, "preview": preview, "session": session, "employer": employer,
              "manager": manager, "created_at": repr(float(created_at))}
    return hashlib.sha256(canonical(fields).encode("utf-8")).hexdigest()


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
    manager: str = ""

    @property
    def expires_at(self) -> float:
        return self.created_at + TTL_SECONDS


class ConfirmError(Exception):
    """reason: unknown | other_session | other_employer | other_manager | wrong_kind | used | in_progress | expired |
    corrupt | mismatch | no_channel | not_approved."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class Gate:
    def __init__(self, state: State, session: str, clock=time.time):
        self.state = state
        self.session = session
        self.clock = clock

    def draft(self, kind: str, payload: dict, preview: dict | None = None, employer: str = "",
              manager: str = "") -> Draft:
        """Store a draft. payload and preview are kept as they read back from JSON, so the sealed values are the
        stored ones. Old drafts with a known outcome go first (KEEP_SECONDS, State.delete_old_drafts)."""
        payload, preview = json.loads(canonical(payload)), json.loads(canonical(preview or {}))
        created_at = self.clock()
        self.state.delete_old_drafts(created_at - KEEP_SECONDS)
        d = Draft(str(uuid.uuid4()), kind, self.session, payload,
                  seal(kind, payload, preview, self.session, employer, manager, created_at), created_at, preview,
                  employer, manager=manager)
        self.state.insert_draft(d.id, d.kind, d.session, d.payload, d.digest, d.created_at, d.preview, d.employer,
                                d.manager)
        return d

    def check(self, draft_id: str, kind: str, payload: dict, employer: str | None = None,
              manager: str | None = None) -> Draft:
        """The live draft that this confirmation may execute, as stored, sealed and equal to `payload`; raises
        ConfirmError otherwise. Does not claim it. Show and send this object, never the caller's payload.
        employer, manager — the hh accounts signed in now; None: the caller compares them itself."""
        row = self.state.get_draft(str(draft_id))
        if row is None:
            raise ConfirmError("unknown", f"No such draft. It was never made here, or it was done and deleted after "
                                          f"{KEEP_SECONDS // 86400} days: check the response in hh before making a new "
                                          "draft, then show the new one to the human.")
        if row["session"] != self.session:
            raise ConfirmError("other_session", "This draft was created in another session and cannot be "
                                                "confirmed here. Create a new draft in this session.")
        if employer is not None and row["employer"] != employer:
            raise ConfirmError("other_employer", OTHER_EMPLOYER)
        if manager is not None and row["manager"] != manager:
            raise ConfirmError("other_manager", OTHER_MANAGER)
        if row["kind"] != kind:
            raise ConfirmError("wrong_kind", f"This draft is a {row['kind']} draft, not {kind}.")
        if row["status"] == "done":
            raise ConfirmError("used", "This draft was already confirmed and done; it cannot be used twice.")
        age = self.clock() - row["created_at"]
        if row["status"] == "unknown" and age > TTL_SECONDS or (
                row["status"] == "confirming" and age > TTL_SECONDS + STALE_S):
            raise ConfirmError("expired", UNCLEAR.format(minutes=TTL_SECONDS // 60))
        if row["status"] == "confirming":
            raise ConfirmError("in_progress", "This draft is being confirmed right now.")
        if age > TTL_SECONDS:
            raise ConfirmError("expired", f"The draft is older than {TTL_SECONDS // 60} minutes. Create a new "
                                          "draft and show it to the human again.")
        try:
            stored, preview = json.loads(row["payload"]), json.loads(row["preview"] or "{}")
            readable = True
        except ValueError:                           # the row was written outside hermes-recruiter
            stored, preview, readable = {}, {}, False
        if not readable or row["digest"] != seal(row["kind"], stored, preview, row["session"], row["employer"],
                                                 row["manager"], row["created_at"]):
            raise ConfirmError("corrupt", "The stored draft does not match its own digest: it was changed outside "
                                          "hermes-recruiter or made by an older version. Nothing was sent. Create "
                                          "a new draft and show it to the human again.")
        if canonical(stored) != canonical(payload):
            raise ConfirmError("mismatch", "The confirmation does not match the draft: pass exactly the values "
                                           "the draft tool returned. Nothing was sent.")
        return Draft(row["id"], row["kind"], row["session"], stored, row["digest"], row["created_at"], preview,
                     row["employer"], row["status"], row["manager"])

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
