"""What happens to a draft between "draft" and "done", and whose it is.

Requirements:
- a draft belongs to the hh employer account it was made under: after a sign-in to another employer it is not
  confirmed (nothing is written) — also when the account is switched while the human is deciding — and a
  token of another employer than HH_EMPLOYER_ID gets no draft at all;
- two confirmations of one draft never both reach hh, even from two connections to the database (two
  processes): the claim is a compare-and-set in SQLite, not a flag in memory;
- if the human declines, or the call is cancelled while asking, the draft goes back and can be confirmed later;
- if hh refused, the draft goes back too; if hh gave no clear answer (5xx, a timeout), the draft is marked
  `unknown` — the action may have gone through — and a retry is still allowed and does not duplicate the
  message; once unknown, a later refusal does not hide that;
- if the database fails while the draft is put back, the caller still learns why the confirmation stopped
  (not a bare database error), and the draft stays unusable rather than free for a second send.
No network: a fake hh that follows the specification.
"""

import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError, Gate
from recruiter.core.state import State
from recruiter.service import RecruiterService
from tests._fakehh import EMPLOYER_ID, FakeHH, error, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день, Алексей! Удобно созвониться завтра в 11:00?"
NID = "4000000001"


async def YES(draft, preview):
    return True


async def NO(draft, preview):
    return False


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = [1_800_000_000.0]
        self.svc = self.service()

    def service(self, **settings):
        cfg = HHConfig.from_settings({**SETTINGS, **settings}, self.home)
        return RecruiterService(cfg, state=self.state, session="S", clock=lambda: self.now[0])

    def draft(self):
        return run(self.svc.message_draft(NID, TEXT))["draft_id"]

    def status(self, draft_id):
        return self.state.get_draft(draft_id)["status"]

    def refused(self, reason, coro):
        with self.assertRaises(ConfirmError) as cm:
            run(coro)
        self.assertEqual(cm.exception.reason, reason)

    def sign_in_as_other_employer(self):
        other = copy.deepcopy(self.hh.me)
        other["employer"]["id"] = "900002"
        other["employer"]["name"] = "ООО «Другая Компания»"
        self.hh.me = other


class WhoseDraft(Base):
    def test_draft_remembers_the_employer_it_was_made_under(self):
        self.assertEqual(self.state.get_draft(self.draft())["employer"], EMPLOYER_ID)

    def test_after_signing_in_to_another_employer_the_old_draft_is_not_confirmed(self):
        d = self.draft()
        self.sign_in_as_other_employer()
        self.refused("other_employer", self.svc.message_confirm(d, NID, TEXT, YES))
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.status(d), "pending")

    def test_account_switched_while_the_human_decides_is_not_written(self):
        d = self.draft()

        async def switch_then_yes(draft, preview):
            self.sign_in_as_other_employer()       # `auth exchange` ran while the dialog was open
            return True

        self.refused("other_employer", self.svc.message_confirm(d, NID, TEXT, switch_then_yes))
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.status(d), "pending")

    def test_a_token_of_another_employer_than_configured_gets_no_draft(self):
        svc = self.service(HH_EMPLOYER_ID="900002")
        with self.assertRaisesRegex(C.HHAuthError, "HH_EMPLOYER_ID"):
            run(svc.message_draft(NID, TEXT))
        self.assertIsNone(self.state._db.execute("SELECT id FROM drafts").fetchone())


class ClaimAndRelease(Base):
    def test_declined_draft_goes_back_and_can_be_confirmed_later(self):
        d = self.draft()
        self.refused("not_approved", self.svc.message_confirm(d, NID, TEXT, NO))
        self.assertEqual(self.status(d), "pending")
        self.assertTrue(run(self.svc.message_confirm(d, NID, TEXT, YES))["sent"])
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])

    def test_cancelled_while_asking_the_human_frees_the_draft(self):
        d = self.draft()

        async def never(draft, preview):
            await asyncio.Event().wait()

        async def go():
            task = asyncio.create_task(self.svc.message_confirm(d, NID, TEXT, never))
            await asyncio.sleep(0.01)
            self.assertEqual(self.status(d), "confirming")
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        run(go())
        self.assertEqual(self.status(d), "pending")
        self.assertTrue(run(self.svc.message_confirm(d, NID, TEXT, YES))["sent"])

    def test_two_database_connections_cannot_both_claim_a_draft(self):
        """Two processes (here: two SQLite connections) both see the draft pending; only one may take it."""
        d = self.draft()
        other_state = State(self.home / "state.sqlite")
        self.addCleanup(other_state.close)
        mine = Gate(self.state, "S", clock=lambda: self.now[0])
        theirs = Gate(other_state, "S", clock=lambda: self.now[0])
        payload = {"negotiation_id": NID, "text": TEXT}
        a = mine.check(d, "hh_message", payload, employer=EMPLOYER_ID)
        b = theirs.check(d, "hh_message", payload, employer=EMPLOYER_ID)
        mine.claim(a)
        with self.assertRaises(ConfirmError) as cm:
            theirs.claim(b)
        self.assertEqual(cm.exception.reason, "in_progress")
        self.assertEqual(self.status(d), "confirming")


class UnclearAnswers(Base):
    def accept_then(self, status, body):
        real_post = self.hh.post_chat

        def post(chat_id, payload):
            real_post(chat_id, payload)           # hh stored the message, but its answer is an error
            return status, body
        self.hh.post_chat = post
        return real_post

    def test_no_clear_answer_marks_the_draft_unknown_and_the_retry_is_not_a_duplicate(self):
        d = self.draft()
        real_post = self.accept_then(502, {"errors": [{"type": "bad_gateway"}]})
        with self.assertRaises(C.HHError):
            run(self.svc.message_confirm(d, NID, TEXT, YES))
        row = self.state.get_draft(d)
        self.assertEqual((row["status"], row["error"]), ("unknown", "HHError"))
        self.hh.post_chat = real_post
        self.assertTrue(run(self.svc.message_confirm(d, NID, TEXT, YES))["sent"])
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        self.assertEqual(self.status(d), "done")

    def test_a_timeout_marks_the_draft_unknown(self):
        d = self.draft()
        with mock.patch.object(self.svc.client, "send_chat_message", side_effect=TimeoutError()),                 self.assertRaises(TimeoutError):
            run(self.svc.message_confirm(d, NID, TEXT, YES))
        self.assertEqual(self.status(d), "unknown")

    def test_a_refusal_after_an_unclear_attempt_keeps_it_unknown(self):
        d = self.draft()
        real_post = self.accept_then(502, {"errors": [{"type": "bad_gateway"}]})
        with self.assertRaises(C.HHError):
            run(self.svc.message_confirm(d, NID, TEXT, YES))
        self.hh.post_chat = real_post
        self.hh.fail_next[("POST", r"/common/chats/\d+/messages")] = error("in_a_row_limit")
        with self.assertRaisesRegex(C.HHError, "in_a_row_limit"):
            run(self.svc.message_confirm(d, NID, TEXT, YES))
        self.assertEqual(self.status(d), "unknown")

    def test_a_clear_refusal_of_hh_puts_the_draft_back_to_pending(self):
        d = self.draft()
        self.hh.fail_next[("POST", r"/common/chats/\d+/messages")] = error("in_a_row_limit")
        with self.assertRaises(C.HHError):
            run(self.svc.message_confirm(d, NID, TEXT, YES))
        self.assertEqual(self.status(d), "pending")



class DatabaseFailsOnRelease(Base):
    def test_the_reason_survives_a_failed_release_and_the_draft_stays_held(self):
        d = self.draft()
        self.state._db.execute("CREATE TRIGGER no_release BEFORE UPDATE ON drafts WHEN NEW.status = 'pending' "
                               "BEGIN SELECT RAISE(ABORT, 'disk I/O error'); END")
        self.refused("not_approved", self.svc.message_confirm(d, NID, TEXT, NO))
        self.assertEqual(self.status(d), "confirming")
        self.refused("in_progress", self.svc.message_confirm(d, NID, TEXT, YES))
        self.assertEqual(self.hh.chat_writes(), [])

if __name__ == "__main__":
    unittest.main()
