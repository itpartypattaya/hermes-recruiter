"""Draft → confirm: nothing the candidate sees happens without a human in between.

Requirements (v0.1 acceptance):
- a message or a stage change happens only through a confirmed draft; a confirmation that is unknown,
  expired, from another session, already used or different from the draft is refused and hh is not
  written to;
- the confirmation repeats the text/target, so what the human approves is what is sent;
- a retry of the same draft never duplicates the message (one idempotency key per draft and response),
  and a draft is used up only after hh accepted the action, so a failed send can be retried;
- business refusals of hh (chat limit, captcha) reach the user as hh's codes and do not burn the token.
No network: a fake hh that follows the specification.
"""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS, ConfirmError
from recruiter.core.state import State
from recruiter.service import Refused, RecruiterService
from tests._fakehh import R1, R3, FakeHH, error, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день, Алексей! Спасибо за отклик. Удобно созвониться завтра в 11:00?"


async def YES(draft, preview):
    return True


class Approved(RecruiterService):
    """Here the human always approves: the approval channel itself is tested in test_mcp_confirm."""

    async def message_confirm(self, draft_id, negotiation_id, text, approve=YES):
        return await super().message_confirm(draft_id, negotiation_id, text, approve)

    async def stage_confirm(self, draft_id, negotiation_id, action, approve=YES):
        return await super().stage_confirm(draft_id, negotiation_id, action, approve)


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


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
        self.cfg = HHConfig.from_settings(SETTINGS, self.home)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.clock = Clock()
        self.svc = self.service("session-A")

    def service(self, session):
        return Approved(self.cfg, state=self.state, session=session, clock=self.clock)

    def refused(self, reason, coro):
        with self.assertRaises(ConfirmError) as cm:
            run(coro)
        self.assertEqual(cm.exception.reason, reason)


class MessageConfirmation(Base):
    def draft(self, text=TEXT, nid="4000000001"):
        return run(self.svc.message_draft(nid, text))

    def test_draft_sends_nothing_and_shows_who_and_what(self):
        d = self.draft()
        self.assertEqual(self.hh.writes, [])
        self.assertEqual((d["negotiation_id"], d["text"], d["candidate"]), ("4000000001", TEXT, "Примеров Алексей"))
        self.assertEqual(d["vacancy"], "Менеджер по продажам ПО для ресторанов")

    def test_confirmed_draft_reaches_the_candidate_once(self):
        d = self.draft()
        out = run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertTrue(out["sent"])
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        self.assertEqual(self.hh.chats[7001][0]["idempotency_key"], C.message_key(d["draft_id"], "4000000001"))

    def test_unknown_draft_is_refused_and_nothing_is_sent(self):
        self.refused("unknown", self.svc.message_confirm("00000000-0000-4000-8000-000000000000", "4000000001", TEXT))
        self.assertEqual(self.hh.writes, [])

    def test_changed_text_is_refused(self):
        d = self.draft()
        self.refused("mismatch", self.svc.message_confirm(d["draft_id"], "4000000001", TEXT + " Ещё вопрос."))
        self.assertEqual(self.hh.writes, [])

    def test_other_candidate_is_refused(self):
        d = self.draft()
        self.refused("mismatch", self.svc.message_confirm(d["draft_id"], "4000000003", TEXT))
        self.assertEqual(self.hh.writes, [])

    def test_whitespace_and_line_endings_do_not_count_as_a_change(self):
        d = self.draft("Строка один\nСтрока два")
        run(self.svc.message_confirm(d["draft_id"], "4000000001", "Строка один  \r\nСтрока два\n"))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], ["Строка один\nСтрока два"])

    def test_expired_draft_is_refused(self):
        d = self.draft()
        self.clock.now += TTL_SECONDS + 1
        self.refused("expired", self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual(self.hh.writes, [])

    def test_draft_of_another_session_is_refused(self):
        d = self.draft()
        other = self.service("session-B")
        self.refused("other_session", other.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual(self.hh.writes, [])

    def test_a_draft_is_used_once(self):
        d = self.draft()
        run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.refused("used", self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual(len(self.hh.chats[7001]), 1)
        self.assertEqual(len(self.hh.chat_writes()), 1)     # hh was not asked a second time

    def test_failed_send_keeps_the_draft_and_the_retry_is_not_a_duplicate(self):
        """hh took the message but the answer was lost (502): the retry carries the same key."""
        d = self.draft()
        real_post = self.hh.post_chat

        def accept_then_fail(chat_id, body):
            real_post(chat_id, body)
            return 502, {"request_id": "req-502", "errors": [{"type": "bad_gateway"}]}

        self.hh.post_chat = accept_then_fail
        with self.assertRaises(C.HHError):
            run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.hh.post_chat = real_post
        run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        keys = {b["idempotency_key"] for _, b in self.hh.chat_writes()}
        self.assertEqual(len(keys), 1)

    def test_two_drafts_are_two_messages(self):
        d1 = self.draft("Первое")
        d2 = self.draft("Второе")
        run(self.svc.message_confirm(d1["draft_id"], "4000000001", "Первое"))
        run(self.svc.message_confirm(d2["draft_id"], "4000000001", "Второе"))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], ["Первое", "Второе"])

    def test_response_without_chat_cannot_be_drafted(self):
        with self.assertRaises(C.NoChatError):
            self.draft(nid="4000000002")

    def test_response_where_hh_blocks_writing_cannot_be_drafted(self):
        with self.assertRaisesRegex(Refused, "in_a_row_limit"):
            self.draft(nid="4000000003")

    def test_empty_message_cannot_be_drafted(self):
        with self.assertRaises(Refused):
            self.draft(text="  \r\n \t")

    def test_sent_but_not_logged_is_still_sent_and_not_repeatable(self):
        d = self.draft()
        with mock.patch.object(self.state, "mark_done", side_effect=sqlite3.OperationalError("disk I/O error")):
            out = run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertTrue(out["sent"])
        self.assertIn("warning", out)
        self.refused("used", self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_chat_refusal_of_hh_keeps_the_draft_and_does_not_refresh(self):
        d = self.draft()
        self.hh.fail_next[("POST", r"/common/chats/\d+/messages")] = error("chat_send_not_allowed")
        with self.assertRaisesRegex(C.HHError, "message_send_not_allowed"):
            run(self.svc.message_confirm(d["draft_id"], "4000000001", TEXT))
        self.assertEqual(self.hh.token_calls, [])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")


class StageConfirmation(Base):
    def test_stage_change_happens_only_after_confirm(self):
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])
        self.assertTrue(d["visible_to_candidate"])
        run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual([(m, p) for m, p, _ in self.hh.writes], [("PUT", "/negotiations/discard_by_employer/4000000001")])
        self.assertEqual(self.hh.negotiations["4000000001"]["employer_state"]["id"], "discard_by_employer")

    def test_other_action_than_drafted_is_refused(self):
        d = run(self.svc.stage_draft("4000000001", "consider"))
        self.refused("mismatch", self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])

    def test_expired_and_foreign_stage_drafts_are_refused(self):
        d = run(self.svc.stage_draft("4000000001", "consider"))
        self.refused("other_session", self.service("session-B").stage_confirm(d["draft_id"], "4000000001", "consider"))
        self.clock.now += TTL_SECONDS + 1
        self.refused("expired", self.svc.stage_confirm(d["draft_id"], "4000000001", "consider"))
        self.assertEqual(self.hh.writes, [])

    def test_message_draft_cannot_confirm_a_stage_change(self):
        m = run(self.svc.message_draft("4000000001", TEXT))
        self.refused("wrong_kind", self.svc.stage_confirm(m["draft_id"], "4000000001", "consider"))
        self.assertEqual(self.hh.writes, [])

    def test_unavailable_or_argument_needing_action_cannot_be_drafted(self):
        with self.assertRaisesRegex(C.StageActionError, "not available"):
            run(self.svc.stage_draft("4000000001", "hired"))           # disabled in the fixture
        with self.assertRaisesRegex(C.StageActionError, "needs message"):
            run(self.svc.stage_draft("4000000001", "offer"))           # message is required in the fixture

    def test_response_moved_since_the_draft_is_not_changed(self):
        """Another recruiter moved the candidate while the approval was pending: the human approved another picture."""
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.hh.negotiations["4000000001"]["employer_state"] = {"id": "phone_interview", "name": "Телефонное интервью"}
        with self.assertRaisesRegex(C.StageActionError, "moved"):
            run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])

    def test_stage_already_applied_by_a_lost_attempt_is_done_without_a_second_put(self):
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.hh.negotiations["4000000001"]["employer_state"] = {"id": "discard_by_employer", "name": "Отказ"}
        out = run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertTrue(out["done"])
        self.assertEqual(self.hh.writes, [])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "done")

    def lead(self, action: str, to: dict):
        """hh now leads the action `action` of the response to another stage than when the draft was made."""
        for a in self.hh.negotiations["4000000001"]["actions"]:
            if a["id"] == action:
                a["resulting_employer_state"] = dict(to)

    def test_hh_leading_the_action_to_another_stage_than_the_preview_changes_nothing(self):
        """Codex, README review 06.12 (blocker 3): the human approved «→ Отказ»; by the confirmation hh lists the same
        action id leading elsewhere. The batch checks this; one stage change must too: zero PUT, a new draft."""
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.lead("discard_by_employer", {"id": "phone_interview", "name": "Телефонное интервью"})
        with self.assertRaisesRegex(C.StageActionError, "another stage than the draft"):
            run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")

    def test_a_substituted_target_the_response_is_on_is_not_taken_for_done(self):
        """hh leads the action elsewhere and the response already stands there: that is not the stage the human
        approved, so it is no «already done» either — the response moved, nothing is changed and the draft stays."""
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.lead("discard_by_employer", {"id": "phone_interview", "name": "Телефонное интервью"})
        self.hh.negotiations["4000000001"]["employer_state"] = {"id": "phone_interview", "name": "Телефонное интервью"}
        with self.assertRaises(C.StageActionError):
            run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])
        self.assertNotEqual(self.state.get_draft(d["draft_id"])["status"], "done")

    def test_a_stage_draft_without_its_target_is_refused_not_run_unchecked(self):
        """A draft made before the target was recorded (an upgrade within its 10 minutes) is not run blind."""
        from recruiter.service import STAGE
        employer, manager = run(self.svc.client.current_account())
        d = self.svc.gate.draft(STAGE, {"negotiation_id": "4000000001", "action": "discard_by_employer"},
                                {"candidate": "Алексей", "from_state_id": "response", "from_state": "Отклик",
                                 "to_state": "Отказ"}, employer, manager)
        with self.assertRaisesRegex(C.StageActionError, "new draft"):
            run(self.svc.stage_confirm(d.id, "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])

    def test_an_action_hh_names_no_stage_for_cannot_be_drafted(self):
        """Codex 06.12, finding 5: without hh's resulting stage there is nothing true to show the person — the id of
        the action is no stage."""
        self.lead("discard_by_employer", {})
        with self.assertRaisesRegex(C.StageActionError, "does not say which stage"):
            run(self.svc.stage_draft("4000000001", "discard_by_employer"))

    def test_an_action_that_lost_its_stage_by_the_confirmation_changes_nothing(self):
        d = run(self.svc.stage_draft("4000000001", "discard_by_employer"))
        self.lead("discard_by_employer", {})
        with self.assertRaises(C.StageActionError):
            run(self.svc.stage_confirm(d["draft_id"], "4000000001", "discard_by_employer"))
        self.assertEqual(self.hh.writes, [])

    def test_a_draft_that_is_not_found_may_have_been_done_and_deleted(self):
        """Codex 06.12, finding 6: a draft done and deleted after 30 days answers like one never made — the refusal
        must not send the person straight to a new draft (a new key, a second message)."""
        with self.assertRaises(ConfirmError) as cm:
            run(self.svc.stage_confirm("00000000-0000-4000-8000-000000000001", "4000000001", "consider"))
        self.assertEqual(cm.exception.reason, "unknown")
        self.assertIn("deleted after 30 days", str(cm.exception))
        self.assertIn("check", str(cm.exception))

    def test_hh_limit_on_stage_change_is_reported_and_draft_kept(self):
        d = run(self.svc.stage_draft("4000000001", "consider"))
        self.hh.fail_next[("PUT", r"/negotiations/consider/\d+")] = error("in_a_row_limit")
        with self.assertRaisesRegex(C.HHError, "in_a_row_limit"):
            run(self.svc.stage_confirm(d["draft_id"], "4000000001", "consider"))
        self.assertEqual(self.hh.token_calls, [])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")

    def test_action_url_outside_hh_is_never_called_with_the_token(self):
        self.hh.negotiations["4000000001"]["actions"][0]["url"] = "https://evil.example.com/negotiations/consider/1"
        with self.assertRaises(C.StageActionError):
            run(self.svc.stage_draft("4000000001", self.hh.negotiations["4000000001"]["actions"][0]["id"]))


class ReadsAndHHErrors(Base):
    def test_responses_view_has_age_only_when_given_and_hides_nothing_else(self):
        out = run(self.svc.responses("900000101"))
        by_id = {i["negotiation_id"]: i for i in out["items"]}
        self.assertEqual(by_id["4000000001"]["age"], 34)
        self.assertIsNone(by_id["4000000002"]["age"])
        self.assertFalse(by_id["4000000002"]["chat"])
        self.assertEqual(by_id["4000000003"]["candidate"], "(name hidden by hh)")

    def test_vacancies_use_employer_from_me_when_not_configured(self):
        out = run(self.svc.vacancies())
        self.assertEqual([v["vacancy_id"] for v in out["items"]], ["900000101", "900000102"])
        self.assertIn(("GET", "/me"), self.hh.calls)

    def test_the_full_resume_still_drops_photo_and_links(self):
        self.allow_pdf()
        out = run(self.svc.resume(R1))
        self.assertEqual(out["last_name"], "Примеров")          # it is the full one
        self.assertEqual(out["id"], R1)
        for key in ("photo", "download", "actions"):
            self.assertNotIn(key, out)

    def test_captcha_is_explained_with_hh_link_and_no_refresh(self):
        self.hh.fail_next[("GET", r"/resumes/\w+")] = error("captcha_required")
        with self.assertRaisesRegex(C.HHError, r"captcha.*https://hh\.ru/account/captcha"):
            run(self.svc.resume(R1))
        self.assertEqual(self.hh.token_calls, [])

    def test_resume_view_limit_is_explained(self):
        self.hh.fail_next[("GET", r"/resumes/\w+")] = error("view_limit_exceeded")
        with self.assertRaisesRegex(C.HHError, "view_limit_exceeded"):
            run(self.svc.resume(R1))

    def test_deleted_resume_is_a_404_not_a_crash(self):
        with self.assertRaisesRegex(C.HHError, "404"):
            run(self.svc.resume("ffffffffffffffffffffffffffffffff"))

    def allow_pdf(self):
        """The owner's setting (without it: tests/test_model_sees.py)."""
        self.svc.cfg = HHConfig.from_settings({**SETTINGS, "RECRUITER_HH_FULL_RESUME": "1"}, self.home)

    def test_resume_pdf_is_named_by_id_and_old_files_go(self):
        self.allow_pdf()
        out_dir = self.home / "cache" / "resumes"
        out_dir.mkdir(parents=True)
        old = out_dir / "resume-old.pdf"
        old.write_bytes(b"old")
        import os
        os.utime(old, (1, 1))
        path = Path(run(self.svc.resume_pdf(R3))["path"])
        self.assertEqual(path.name, f"resume-{R3}.pdf")
        self.assertTrue(path.read_bytes().startswith(b"%PDF"))
        self.assertFalse(old.exists())

    def test_resume_pdf_link_outside_hh_gets_no_token(self):
        """The download link comes from hh's answer; the bearer token must never go to another host."""
        self.allow_pdf()
        self.hh.resumes[R3]["download"]["pdf"]["url"] = "https://files.example.com/resume.pdf"
        with self.assertRaisesRegex(C.UnsafeURL, "outside api.hh.ru"):
            run(self.svc.resume_pdf(R3))

    def test_vacancy_writes_are_off(self):
        with self.assertRaises(C.VacancyWritesDisabled):
            run(self.svc.client.publish_vacancy_draft("5000001"))
        with self.assertRaises(C.VacancyWritesDisabled):
            run(self.svc.client.save_vacancy_draft({"name": "Тест"}))
        self.assertFalse(hasattr(self.svc.client, "publish_vacancy"))    # never straight to /vacancies
        self.assertEqual(self.hh.writes, [])


if __name__ == "__main__":
    unittest.main()
