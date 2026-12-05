"""How long drafts (the texts a human approved) stay in state.sqlite.

Requirements:
- a draft whose outcome is known — never sent (not confirmed, declined, refused by hh) or done — is deleted once it
  is older than KEEP_SECONDS (30 days, as the downloaded resumes), when a new draft is made: the approved texts and
  the names in previews do not pile up forever;
- a draft whose outcome is unknown (the action may have gone through) is never deleted, whatever its age, and
  neither is one stuck in `confirming` (a confirmation that died mid-request: its outcome is unknown too);
- a draft that may still be confirmed or retried with the same idempotency key (inside its TTL) is never deleted:
  the keep window is far longer than a confirmation can last;
- running the cleanup again changes nothing; a cleanup interrupted halfway deletes nothing (not half of the old
  drafts) and the next one finishes it; a crash between the cleanup and the new draft leaves no half-written row.
"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from recruiter.core.confirm import KEEP_SECONDS, TTL_SECONDS, Gate
from recruiter.core.state import State
from recruiter.service import STALE_S

T0 = 1_800_000_000.0


class Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = State(Path(tmp.name) / "state.sqlite")
        self.addCleanup(self.state.close)
        self.clock = Clock(T0)
        self.gate = Gate(self.state, "session-1", clock=self.clock)

    def make(self, outcome: str) -> str:
        """A draft taken to `outcome` the way a confirmation takes it."""
        d = self.gate.draft("message", {"negotiation_id": "4000000001", "text": f"Текст {outcome}"},
                            {"candidate": "Алексей"})
        if outcome == "never_confirmed":
            return d.id
        self.gate.claim(d)
        if outcome == "declined":
            self.gate.release(d, unclear=False, error="hh refused: limit_exceeded")
        elif outcome == "done":
            self.gate.done(d, {"message_id": "7000000001"})
        elif outcome == "unknown":
            self.gate.release(d, unclear=True, error="timeout")
        elif outcome != "confirming":
            raise ValueError(outcome)
        return d.id

    def ids(self) -> set[str]:
        return {r["id"] for r in self.state._db.execute("SELECT id FROM drafts")}


class KeepWindow(Base):
    def setUp(self):
        super().setUp()
        self.old = {o: self.make(o) for o in ("never_confirmed", "declined", "done", "unknown", "confirming")}

    def test_old_drafts_with_a_known_outcome_go_when_a_new_draft_is_made(self):
        self.clock.now = T0 + KEEP_SECONDS + 1
        new = self.make("never_confirmed")
        self.assertEqual(self.ids(), {self.old["unknown"], self.old["confirming"], new})

    def test_an_unknown_or_stuck_draft_is_kept_whatever_its_age(self):
        self.clock.now = T0 + 10 * KEEP_SECONDS
        self.make("never_confirmed")
        self.assertEqual(self.state.get_draft(self.old["unknown"])["status"], "unknown")
        self.assertEqual(self.state.get_draft(self.old["confirming"])["status"], "confirming")

    def test_a_draft_younger_than_the_keep_window_stays(self):
        self.clock.now = T0 + KEEP_SECONDS - 1
        self.make("never_confirmed")
        self.assertTrue(set(self.old.values()) <= self.ids())

    def test_a_draft_that_can_still_be_confirmed_is_never_deleted(self):
        self.assertGreater(KEEP_SECONDS, 10 * (TTL_SECONDS + STALE_S))
        self.clock.now = T0 + TTL_SECONDS - 1
        self.make("never_confirmed")
        d = self.gate.check(self.old["never_confirmed"], "message",
                            {"negotiation_id": "4000000001", "text": "Текст never_confirmed"})
        self.gate.claim(d)                       # still there and still confirmable

    def test_running_the_cleanup_again_changes_nothing(self):
        self.clock.now = T0 + KEEP_SECONDS + 1
        self.assertEqual(self.state.delete_old_drafts(self.clock.now - KEEP_SECONDS), 3)
        after = self.ids()
        self.assertEqual(self.state.delete_old_drafts(self.clock.now - KEEP_SECONDS), 0)
        self.assertEqual(self.ids(), after)


class Interrupted(Base):
    def test_an_interrupted_cleanup_deletes_nothing_and_the_next_one_finishes(self):
        old = [self.make(o) for o in ("never_confirmed", "done", "declined") * 100]
        kept = [self.make("unknown"), self.make("confirming")]
        self.clock.now = T0 + KEEP_SECONDS + 1
        statement, steps = [""], []

        def stop_halfway():
            if statement[0].lstrip().upper().startswith("DELETE"):
                steps.append(1)
            return len(steps) > 30               # let the deleting run for a while (a few rows), then cut it

        db = self.state._db
        db.set_trace_callback(lambda sql: statement.__setitem__(0, sql))
        db.set_progress_handler(stop_halfway, 10)
        with self.assertRaises(sqlite3.OperationalError):
            self.make("never_confirmed")
        db.set_progress_handler(None, 0)
        db.set_trace_callback(None)
        self.assertGreater(len(steps), 30)
        self.assertEqual(self.ids(), set(old + kept))                 # all or nothing: nothing went

        new = self.make("never_confirmed")
        self.assertEqual(self.ids(), set(kept + [new]))

    def test_a_crash_between_the_cleanup_and_the_new_draft_leaves_a_clean_state(self):
        old, kept = self.make("done"), self.make("unknown")
        self.clock.now = T0 + KEEP_SECONDS + 1
        with mock.patch.object(self.state, "insert_draft", side_effect=OSError("the disk went away")):
            with self.assertRaises(OSError):
                self.make("never_confirmed")
        self.assertEqual(self.ids(), {kept})
        self.assertNotIn(old, self.ids())
        new = self.make("never_confirmed")                             # the next run just goes on
        self.assertEqual(self.ids(), {kept, new})
        self.assertEqual(self.state.get_draft(new)["status"], "pending")


if __name__ == "__main__":
    unittest.main()
