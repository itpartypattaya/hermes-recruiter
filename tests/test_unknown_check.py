"""«Checked by hand»: a person looked in the hh account and says what happened to a write hh gave no clear answer to.

Requirements (plan v0.3.1, design agreed with Codex on 06.12):
- A response of a batch waits for a check when hh gave no clear answer to its message. A person checks its chat
  in the hh account and marks it: «the message is there» — the batch counts it as sent and never sends to it again;
  «it is not there» — the batch may send it again, by a new draft of the batch and a new approval (in a batch with a
  stage change, only the message: the stage was changed already).
- A mark is a write of its own: draft → the person's approval → the journal. The preview names each response
  (candidate and id) and says what each mark means; without the approval nothing changes. The model alone cannot
  turn «waits for a check» into «send again».
- Only responses of this account's batch that wait for a check can be marked, and only once their request is over
  (answered without a clear yes, or older than any request can last): a request still running is not marked.
- The next draft of the batch shows a response marked «not there» as sent again after the check; the message goes
  with the same idempotency key as before, so if hh remembers it, a wrong mark gives no second message.
- The journal keeps the mark: which, when and by which approved draft.
- A publication of a vacancy with an unknown outcome can be marked «published» after the person's approval, with
  the vacancy ids they found or without: nothing is published from that hh draft again, and its draft says so.
  «Not published» is the existing retry (retry_unknown), approved with the evidence. Only an attempt that is over
  can be marked.
No network: the fake hh of tests/_fakehh.py.
"""
import json
import unittest

from recruiter.core.confirm import ConfirmError
from recruiter.service import Refused
from tests import test_vacancy_publish as V
from tests.test_batch import CHAT, NIDS, TEXT, Asked, recipients, run
from tests.test_stage_batch import SBase, StageHH

STALE = 600


class CheckHH(StageHH):
    """…and a hand for a message lost before hh saw it: no answer, nothing in the chat."""

    def __init__(self):
        super().__init__()
        self.drop_post: set[int] = set()

    def post_chat(self, chat_id, body):
        if chat_id in self.drop_post:
            self.drop_post.discard(chat_id)
            raise TimeoutError("no answer")
        return super().post_chat(chat_id, body)


class CBase(SBase):
    HH = CheckHH

    def unclear_batch(self, n=3, lost=1, dropped=True, stage=False) -> dict:
        """A batch of n where hh gave no clear answer to the message of response `lost`: dropped — it never reached
        hh; otherwise hh took it and the answer was lost."""
        d = self.sdraft(NIDS[:n]) if stage else run(self.svc.message_batch_draft(NIDS[:n], TEXT))
        (self.hh.drop_post if dropped else self.hh.lose_answer).add(CHAT[NIDS[lost]])
        out = self.sconfirm(d) if stage else run(self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"],
                                                                                 d["text"], self.human))
        self.hh.lose_answer.clear()
        self.assertEqual(out["needs_check"], [NIDS[lost]])
        return d

    def check(self, operation, delivered=(), not_delivered=(), human=None) -> dict:
        d = run(self.svc.batch_check_draft(operation, list(delivered), list(not_delivered)))
        out = run(self.svc.batch_check_confirm(d["draft_id"], d["operation"], d["delivered"], d["not_delivered"],
                                               human or self.human))
        return d | {"out": out}

    def go_on(self, d: dict) -> dict:
        again = run(self.svc.message_batch_draft(d["negotiation_ids"], d["text"], operation=d["operation"]))
        out = run(self.svc.message_batch_confirm(again["draft_id"], again["negotiation_ids"], again["text"],
                                                 self.human))
        return again | {"out": out}


class BatchCheck(CBase):
    def test_the_message_is_there_counts_as_sent_after_the_persons_approval_and_is_never_sent_again(self):
        d = self.unclear_batch(lost=2, dropped=False)
        c = self.check(d["operation"], delivered=[NIDS[2]])
        self.assertIn(f"отклик {NIDS[2]}", c["preview"])
        self.assertIn("больше не отправлять", c["preview"])
        self.assertEqual(self.status(d["operation"])[NIDS[2]], "sent")
        with self.assertRaises(Refused) as cm:                       # nothing left to send in the batch
            run(self.svc.message_batch_draft(d["negotiation_ids"], d["text"], operation=d["operation"]))
        self.assertIn("3 sent", str(cm.exception))

    def test_nothing_changes_without_the_persons_approval(self):
        d = self.unclear_batch()
        with self.assertRaises(ConfirmError) as cm:
            self.check(d["operation"], not_delivered=[NIDS[1]], human=Asked(answer=False))
        self.assertEqual(cm.exception.reason, "not_approved")
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "unknown")

    def test_not_there_lets_a_new_approval_send_it_again_with_the_same_key(self):
        d = self.unclear_batch(dropped=True)
        self.assertEqual(self.hh.messages_of(NIDS[1]), [])
        first_key = [b for p, b in self.hh.chat_writes() if p == f"/common/chats/{CHAT[NIDS[1]]}/messages"][0]
        c = self.check(d["operation"], not_delivered=[NIDS[1]])
        self.assertIn("можно отправить снова", c["preview"])
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "pending")
        again = self.go_on(d)
        self.assertEqual(recipients(again["preview"]), NIDS[1:3])
        self.assertIn(f"отклик {NIDS[1]}, повторно после сверки", again["preview"])
        self.assertEqual(again["out"]["sent"], NIDS[1:3])
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[1])], [TEXT])
        self.assertEqual(self.hh.messages_of(NIDS[1])[0]["idempotency_key"], first_key["idempotency_key"])

    def test_a_wrong_not_there_gives_no_second_message_when_hh_remembers_the_key(self):
        d = self.unclear_batch(dropped=False)                     # the message is in the chat
        self.check(d["operation"], not_delivered=[NIDS[1]])
        out = self.go_on(d)["out"]
        self.assertEqual(out["needs_check"], NIDS[1:2])            # 409: unknown again, not sent
        self.assertEqual(len(self.hh.messages_of(NIDS[1])), 1)

    def test_only_responses_of_the_batch_waiting_for_a_check_can_be_marked(self):
        d = self.unclear_batch()
        for delivered, not_delivered in (([NIDS[0]], []), ([], [NIDS[2]]), ([NIDS[5]], [])):
            with self.assertRaises(Refused) as cm:
                run(self.svc.batch_check_draft(d["operation"], delivered, not_delivered))
            self.assertIn("Not waiting for a check", str(cm.exception))
        for delivered, not_delivered in (([NIDS[1]], [NIDS[1]]), ([], [])):
            with self.assertRaises(Refused):
                run(self.svc.batch_check_draft(d["operation"], delivered, not_delivered))
        with self.assertRaises(Refused):
            run(self.svc.batch_check_draft("no-such-operation", [NIDS[1]], []))
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "unknown")

    def test_a_response_whose_request_may_still_be_running_is_not_marked(self):
        d = run(self.svc.message_batch_draft(NIDS[:2], TEXT))
        self.assertTrue(self.state.batch_reserve(d["operation"], NIDS[0], self.clock.now))   # a request goes now
        with self.assertRaises(Refused) as cm:
            run(self.svc.batch_check_draft(d["operation"], [NIDS[0]], []))
        self.assertIn("still being sent", str(cm.exception).lower())
        now = self.clock.now                                        # the journal itself does not take it either
        self.assertFalse(self.state.batch_check(d["operation"], NIDS[0], False, now, now - STALE, "x", 1))
        self.clock.now += STALE + 1                                 # no request lasts that long: it was cut off
        c = self.check(d["operation"], delivered=[NIDS[0]])
        self.assertEqual(c["out"]["checked"]["delivered"], NIDS[:1])

    def test_a_mark_drafted_before_a_new_attempt_does_not_close_that_attempt(self):
        """Codex, review 06.12 (1): a mark is about the attempt the person checked, not a later one."""
        d = self.unclear_batch()
        stale = run(self.svc.batch_check_draft(d["operation"], [NIDS[1]], []))      # drafted, not confirmed yet
        self.check(d["operation"], not_delivered=[NIDS[1]])
        self.hh.drop_post.add(CHAT[NIDS[1]])
        self.assertEqual(self.go_on(d)["out"]["needs_check"], NIDS[1:2])          # the new attempt is unclear too
        out = run(self.svc.batch_check_confirm(stale["draft_id"], d["operation"], stale["delivered"], [], self.human))
        self.assertEqual(out.get("not_marked"), NIDS[1:2])
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "unknown")

    def test_a_run_approved_before_a_check_does_not_send_again_after_it(self):
        """Codex, review 06.12 (2): two drafts of one batch; while the person answers the second, the first gets no
        clear answer for a response and a check reopens it. The second run's approval was for a first send, not for
        a repeat after a check: it leaves the response for a new draft that says so."""
        first = run(self.svc.message_batch_draft(NIDS[:2], TEXT))
        second = run(self.svc.message_batch_draft(NIDS[:2], TEXT, operation=first["operation"]))

        async def meanwhile(draft, preview):
            self.hh.drop_post.add(CHAT[NIDS[0]])
            await self.svc.message_batch_confirm(first["draft_id"], first["negotiation_ids"], TEXT, Asked())
            c = await self.svc.batch_check_draft(first["operation"], [], [NIDS[0]])
            await self.svc.batch_check_confirm(c["draft_id"], c["operation"], [], c["not_delivered"], Asked())
            return True
        run(self.svc.message_batch_confirm(second["draft_id"], second["negotiation_ids"], TEXT, meanwhile))
        attempts = [p for p, _ in self.hh.chat_writes() if p == f"/common/chats/{CHAT[NIDS[0]]}/messages"]
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.hh.messages_of(NIDS[0]), [])
        self.assertEqual(self.status(first["operation"])[NIDS[0]], "pending")
        again = run(self.svc.message_batch_draft(NIDS[:2], TEXT, operation=first["operation"]))
        self.assertIn(f"отклик {NIDS[0]}, повторно после сверки", again["preview"])

    def test_an_approval_shown_before_another_attempt_and_check_does_not_hold_after_them(self):
        """Codex, recheck 06.12: a yes given to a preview of a repeat after a check must not cover the repeat after a
        later attempt and check — the preview names the attempt, so the two are not the same text."""
        from recruiter.mcp.server import decided
        d = self.unclear_batch(n=2)
        self.check(d["operation"], not_delivered=[NIDS[1]])
        again = run(self.svc.message_batch_draft(NIDS[:2], TEXT, operation=d["operation"]))
        payload = {"negotiation_ids": again["negotiation_ids"], "text": again["text"]}
        old = run(self.svc.preview(again["draft_id"], "hh_message_batch", payload))
        self.hh.drop_post.add(CHAT[NIDS[1]])
        run(self.svc.message_batch_confirm(again["draft_id"], again["negotiation_ids"], TEXT, self.human))
        self.check(d["operation"], not_delivered=[NIDS[1]])
        with self.assertRaises(ConfirmError) as cm:
            run(self.svc.message_batch_confirm(again["draft_id"], again["negotiation_ids"], TEXT,
                                               decided(True, {again["draft_id"]: [old]}, again["draft_id"])))
        self.assertEqual(cm.exception.reason, "not_approved")
        self.assertEqual(self.hh.messages_of(NIDS[1]), [])

    def test_two_marks_of_one_response_count_once_the_first_approved(self):
        d = self.unclear_batch()
        yes = run(self.svc.batch_check_draft(d["operation"], [NIDS[1]], []))
        no = run(self.svc.batch_check_draft(d["operation"], [], [NIDS[1]]))
        run(self.svc.batch_check_confirm(yes["draft_id"], d["operation"], yes["delivered"], [], self.human))
        out = run(self.svc.batch_check_confirm(no["draft_id"], d["operation"], [], no["not_delivered"], self.human))
        self.assertEqual(out["not_marked"], NIDS[1:2])
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "sent")

    def test_another_manager_cannot_mark_the_batch(self):
        d = self.unclear_batch()
        self.hh.me = json.loads(json.dumps(self.hh.me))
        self.hh.me["employer"]["manager_id"] = "800002"
        with self.assertRaises(Refused):
            run(self.svc.batch_check_draft(d["operation"], [NIDS[1]], []))

    def test_the_journal_keeps_the_mark_when_and_the_approved_draft(self):
        d = self.unclear_batch()
        c = self.check(d["operation"], delivered=[NIDS[1]])
        row = next(r for r in self.state.batch_items(d["operation"]) if r["negotiation"] == NIDS[1])
        self.assertEqual((row["checked"], row["checked_at"], row["check_draft"]),
                         ("delivered", self.clock.now, c["draft_id"]))

    def test_in_a_stage_batch_not_there_sends_only_the_message_again(self):
        d = self.unclear_batch(stage=True)
        self.check(d["operation"], not_delivered=[NIDS[1]])
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "staged")
        again = self.sdraft(NIDS[:3], operation=d["operation"])
        self.assertIn(f"отклик {NIDS[1]}, стадия уже сменена, повторно после сверки", again["preview"])
        self.assertEqual(self.sconfirm(again)["sent"], NIDS[1:3])
        self.assertEqual(len(self.hh.puts(NIDS[1])), 1)
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[1])], [TEXT])


class PublicationCheck(V.Base):
    def setUp(self):
        super().setUp()
        d = run(self.vac.publish_draft(V.DRAFT))
        self.hh.lose.add(("POST", f"/vacancies/drafts/{V.DRAFT}/publish"))
        with self.assertRaises(Refused):
            run(self.vac.publish_confirm(d["draft_id"], V.DRAFT, self.human))
        self.assertEqual(self.journal(), "unknown")

    def check(self, vacancy_ids=None, human=None) -> dict:
        d = run(self.vac.publish_check_draft(V.DRAFT, vacancy_ids))
        out = run(self.vac.publish_check_confirm(d["draft_id"], d["hh_draft_id"], d["vacancy_ids"],
                                                 human or self.human))
        return d | {"out": out}

    def test_published_after_the_persons_approval_blocks_any_further_publication(self):
        c = self.check(["9000301"])
        self.assertIn("опубликован", c["preview"])
        self.assertIn("9000301", c["preview"])
        self.assertEqual(self.journal(), "published")
        again = run(self.vac.publish_draft(V.DRAFT))
        self.assertTrue(again["already_published"])
        self.assertEqual(again["vacancy_ids"], ["9000301"])
        self.assertTrue(run(self.vac.publish_draft(V.DRAFT, retry_unknown=True))["already_published"])
        self.assertEqual(len(self.hh.publish_writes()), 1)

    def test_published_without_ids_is_kept_too(self):
        self.check()
        self.assertTrue(run(self.vac.publish_draft(V.DRAFT))["already_published"])

    def test_nothing_changes_without_the_persons_approval(self):
        with self.assertRaises(ConfirmError):
            self.check(human=V.Asked(answer=False))
        self.assertEqual(self.journal(), "unknown")

    def test_only_an_unknown_publication_that_is_over_can_be_marked(self):
        self.check(["9000301"])
        with self.assertRaises(Refused):                           # published already
            run(self.vac.publish_check_draft(V.DRAFT, None))
        with self.assertRaises(Refused):                           # never tried
            run(self.vac.publish_check_draft("5000077", None))

    def test_a_publication_still_being_sent_is_not_marked(self):
        row = self.state.publication("900001", V.DRAFT)
        self.state._db.execute("UPDATE vacancy_publications SET status = 'sending', updated_at = ? WHERE hh_draft = ?",
                               (self.clock.now, V.DRAFT))
        with self.assertRaises(Refused) as cm:
            run(self.vac.publish_check_draft(V.DRAFT, None))
        self.assertIn("answer has not come yet", str(cm.exception))
        self.clock.now += STALE + 1
        self.check()
        self.assertEqual(self.journal(), "published")
        self.assertIsNotNone(row)

    def test_a_mark_made_for_one_attempt_does_not_close_a_later_one(self):
        c = run(self.vac.publish_check_draft(V.DRAFT, ["9000301"]))
        self.clock.now += 121                                     # the person retries instead; its answer is lost too
        retry = run(self.vac.publish_draft(V.DRAFT, retry_unknown=True))
        self.hh.lose.add(("POST", f"/vacancies/drafts/{V.DRAFT}/publish"))
        with self.assertRaises(Refused):
            run(self.vac.publish_confirm(retry["draft_id"], V.DRAFT, self.human))
        self.assertEqual(self.journal(), "unknown")
        with self.assertRaises(Refused) as cm:
            run(self.vac.publish_check_confirm(c["draft_id"], V.DRAFT, c["vacancy_ids"], self.human))
        self.assertIn("no longer the one", str(cm.exception))
        self.assertEqual(self.journal(), "unknown")

    def test_vacancy_ids_must_be_hh_ids(self):
        with self.assertRaises(Refused):
            run(self.vac.publish_check_draft(V.DRAFT, ["../x"]))

    def test_the_journal_keeps_when_and_the_approved_draft(self):
        c = self.check(["9000301"])
        row = self.state.publication("900001", V.DRAFT)
        self.assertEqual((row["checked_at"], row["check_draft"]), (self.clock.now, c["draft_id"]))


class PublicationCheckKeepsIds(V.Base):
    """Codex, review 06.12 (5): hh answered not 201 but named the vacancies; a mark without numbers keeps them."""

    def test_a_mark_without_ids_keeps_the_ids_hh_named(self):
        d = run(self.vac.publish_draft(V.DRAFT))
        self.hh.fail_next[("POST", f"/vacancies/drafts/{V.DRAFT}/publish")] = (202, {"vacancy_ids": [9000301]})
        with self.assertRaises(Refused):
            run(self.vac.publish_confirm(d["draft_id"], V.DRAFT, self.human))
        c = run(self.vac.publish_check_draft(V.DRAFT, None))
        self.assertIn("9000301", c["preview"])
        run(self.vac.publish_check_confirm(c["draft_id"], V.DRAFT, c["vacancy_ids"], self.human))
        self.assertEqual(run(self.vac.publish_draft(V.DRAFT))["vacancy_ids"], ["9000301"])


if __name__ == "__main__":
    unittest.main()
