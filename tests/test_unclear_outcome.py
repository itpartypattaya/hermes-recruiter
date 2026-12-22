"""hh took a single message but its answer was lost: the candidate does not get it twice without the human knowing.

Requirements (audit of 23.12.2026):
- the model is told at once that the message may have gone out and that the human looks into the chat first — not a
  bare «hh 504» or «try again»;
- after the draft expired the refusal says the same, and does not simply send the model to a new draft;
- a new message to the same response warns the human in the very text they approve, with the time of the lost attempt,
  in both shells and from any session of the employer; another response is not warned about;
- the same text goes out with the key of the lost attempt, so a hh that has the message does not take it again;
- the warning is one short line, so the text that fitted Hermes's card before still fits; when it does not, the model
  is not told to shorten the message: another text would lose the key and reach the candidate a second time;
- nothing is called unclear when the message itself was never sent (hh did not answer about the chat before it);
- a batch and a single message see each other's lost attempts; a draft made before the answer was lost is refused;
- the key is reused for a day: later the same words are a new message the human wants sent;
- once a message was sent after the warning, the old attempt is settled: the next message is not warned about;
- a confirmation whose process died counts as a lost answer once no request can be running any more;
- a new vacancy draft saved in the hh account with a lost answer warns the human the same way.
No network: the fake hh; every person is made up.
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import recruiter.hermes.plugin as P  # noqa: F401 - imported before the fakes, so they do not drop it
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError
from recruiter.core.state import State
from recruiter.mcp.server import build_server
from recruiter.service import RecruiterService
from tests._fakehermes import FakeHermes
from tests._fakehh import FakeHH, install
from tests.test_vacancy_publish import FIELDS

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)",
            "RECRUITER_HH_VACANCY_WRITES": "1"}
NID, OTHER, TEXT = "4000000001", "4000000002", "Добрый день! Приглашаем на звонок."
WARNED = "могло дойти"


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
        self.hh.negotiations[OTHER].update(chat_id=7003, messaging_status="ok")
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = 1_800_000_000.0
        self.asked: list[str] = []
        self.svc = self.service()

    def service(self, session="session-A"):
        return RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state, session=session,
                                clock=lambda: self.now)

    async def yes(self, draft, preview):
        self.asked.append(preview)
        return True

    def lose(self, how):
        """The next message reaches the chat and its answer does not come back: a status or an exception."""
        real = self.hh.post_chat

        def post(chat_id, body):
            self.hh.post_chat = real
            real(chat_id, body)
            if isinstance(how, BaseException):
                raise how
            return how, {"errors": [{"type": "bad_gateway"}]}
        self.hh.post_chat = post

    def send(self, text=TEXT, nid=NID, svc=None):
        svc = svc or self.svc
        d = run(svc.message_draft(nid, text))
        return d, run(svc.message_confirm(d["draft_id"], nid, text, self.yes))

    def lost(self, text=TEXT):
        self.lose(504)
        with self.assertRaises(Exception):
            self.send(text)
        self.assertEqual(len(self.hh.chats[7001]), 1)


class ASingleMessage(Base):
    def test_the_same_text_after_the_draft_expired_is_warned_about_and_not_doubled(self):
        self.lost()
        self.assertNotIn(WARNED, self.asked[-1])
        self.now += 601
        d, out = self.send()
        self.assertIn(WARNED, self.asked[-1])
        self.assertIn(WARNED, d["warning"])
        self.assertEqual(len(self.hh.chats[7001]), 1)               # the key of the lost attempt: hh has it already
        self.assertTrue(out["already_there"])

    def test_the_lost_message_never_arrived_and_the_repeat_does(self):
        self.lost()
        self.hh.chats[7001].clear()                                  # hh answered 504 and kept nothing
        self.now += 601
        _, out = self.send()
        self.assertIn(WARNED, self.asked[-1])
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        self.assertNotIn("already_there", out)

    def test_another_text_and_another_session_are_warned_too_another_person_is_not(self):
        self.lost()
        self.send(nid=OTHER)
        self.assertNotIn(WARNED, self.asked[-1])
        self.send("Напишите, пожалуйста, когда удобно.", svc=self.service("session-B"))
        self.assertIn(WARNED, self.asked[-1])
        self.assertEqual(len(self.hh.chats[7001]), 2)

    def test_after_a_warned_message_the_matter_is_settled(self):
        self.lost()
        self.send("Напишите, пожалуйста, когда удобно.")
        d, _ = self.send("Ждём вас завтра.")
        self.assertNotIn(WARNED, self.asked[-1])
        self.assertNotIn("warning", d)

    def test_the_refusal_of_an_expired_draft_names_the_unclear_outcome(self):
        self.lose(504)
        d = run(self.svc.message_draft(NID, TEXT))
        with self.assertRaises(Exception):
            run(self.svc.message_confirm(d["draft_id"], NID, TEXT, self.yes))
        self.now += 601
        with self.assertRaises(ConfirmError) as cm:
            run(self.svc.message_confirm(d["draft_id"], NID, TEXT, self.yes))
        self.assertEqual(cm.exception.reason, "expired")
        self.assertIn("may have gone through", str(cm.exception))

    def test_a_process_that_died_while_sending_counts_as_a_lost_answer(self):
        d = run(self.svc.message_draft(NID, TEXT))
        self.assertTrue(self.state.move(d["draft_id"], "pending", "confirming"))       # and nothing after it
        self.now += 60
        self.assertNotIn("warning", run(self.svc.message_draft(NID, TEXT)))           # may still be running
        self.now += 1200
        self.assertIn(WARNED, run(self.svc.message_draft(NID, TEXT))["warning"])
        with self.assertRaises(ConfirmError) as cm:
            run(self.svc.message_confirm(d["draft_id"], NID, TEXT, self.yes))
        self.assertIn("may have gone through", str(cm.exception))


    def test_two_lost_attempts_in_a_row_still_leave_one_message(self):
        self.lost()
        self.now += 601
        self.lose(504)
        with self.assertRaises(Exception):
            self.send()
        self.now += 601
        self.send()
        self.assertEqual(len(self.hh.chats[7001]), 1)

    def test_the_time_shown_is_of_the_attempt_with_the_same_text(self):
        self.lost()
        first = P.vacancy.when(self.now)
        self.now += 7200
        self.lose(504)
        with self.assertRaises(Exception):
            self.send("Другой текст")
        self.now += 7200
        self.assertIn(first[:5] + first[10:16], run(self.svc.message_draft(NID, TEXT))["warning"])

    def test_days_later_the_same_words_are_a_new_message(self):
        self.lost()
        self.now += 3 * 86400
        self.send()
        self.assertIn(WARNED, self.asked[-1])
        self.assertEqual(len(self.hh.chats[7001]), 2)

    def test_nothing_is_unclear_when_the_message_was_never_sent(self):
        d = run(self.svc.message_draft(NID, TEXT))
        for answer in ((504, {}), (200, b'{"chat_id": 70')):
            self.hh.fail_next[("GET", rf"/negotiations/{NID}")] = answer
            with self.assertRaises(Exception) as cm:
                run(self.svc.message_confirm(d["draft_id"], NID, TEXT, self.yes))
            self.assertIn("Nothing was sent", str(cm.exception))
            self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")
        self.assertNotIn("warning", run(self.svc.message_draft(NID, TEXT)))

    def test_a_draft_made_before_the_answer_was_lost_is_not_sent_unwarned(self):
        early = run(self.svc.message_draft(NID, TEXT))
        self.lost()
        with self.assertRaises(Exception) as cm:
            run(self.svc.message_confirm(early["draft_id"], NID, TEXT, self.yes))
        self.assertIn("new draft", str(cm.exception))
        self.assertEqual(len(self.hh.chats[7001]), 1)

    def test_an_attempt_that_is_running_now_is_not_settled(self):
        self.lose(504)
        d1 = run(self.svc.message_draft(NID, TEXT))
        with self.assertRaises(Exception):
            run(self.svc.message_confirm(d1["draft_id"], NID, TEXT, self.yes))
        d2 = run(self.svc.message_draft(NID, TEXT))
        self.assertTrue(self.state.move(d1["draft_id"], "unknown", "confirming"))      # confirmed again, still running
        run(self.svc.message_confirm(d2["draft_id"], NID, TEXT, self.yes))
        self.assertEqual(self.state.get_draft(d1["draft_id"])["status"], "confirming")

    def test_a_batch_does_not_repeat_a_lost_single_message(self):
        self.lost()
        out = run(self.svc.message_batch_draft([NID, OTHER], TEXT))
        self.assertEqual(out["negotiation_ids"], [OTHER])
        self.assertEqual([x["negotiation_id"] for x in out["left_out"]], [NID])
        with self.assertRaisesRegex(Exception, "check"):
            run(self.svc.message_batch_draft([NID], TEXT))

    def test_a_single_message_is_warned_about_one_a_batch_lost(self):
        b = run(self.svc.message_batch_draft([NID], TEXT))
        self.lose(504)
        run(self.svc.message_batch_confirm(b["draft_id"], b["negotiation_ids"], TEXT, self.yes))
        self.assertEqual(len(self.hh.chats[7001]), 1)
        d, _ = self.send()
        self.assertIn(WARNED, d["warning"])
        self.assertIn(WARNED, self.asked[-1])
        self.assertEqual(len(self.hh.chats[7001]), 1)
        self.assertNotIn("warning", run(self.svc.message_draft(NID, "Ждём вас завтра.")))     # its key went through

    def test_a_draft_made_before_a_batch_lost_the_answer_is_not_sent_unwarned(self):
        early = run(self.svc.message_draft(NID, TEXT))
        b = run(self.svc.message_batch_draft([NID], TEXT))
        self.lose(504)
        run(self.svc.message_batch_confirm(b["draft_id"], b["negotiation_ids"], TEXT, self.yes))
        with self.assertRaisesRegex(Exception, "new draft"):
            run(self.svc.message_confirm(early["draft_id"], NID, TEXT, self.yes))
        self.assertEqual(len(self.hh.chats[7001]), 1)
        d = run(self.svc.message_draft(NID, "Другой текст"))
        self.assertIn(b["operation"], d["next"])                     # how to record the check and stop the warning

    def test_a_stage_batch_skips_one_whose_message_was_lost_after_its_draft(self):
        same = json.dumps({k: self.hh.negotiations[NID][k] for k in ("actions", "employer_state")})
        self.hh.negotiations[OTHER].update(json.loads(same.replace(NID, OTHER)))
        b = run(self.svc.stage_batch_draft([NID, OTHER], "discard_by_employer", TEXT))
        before = self.hh.negotiations[NID]["employer_state"]["id"]
        self.lost()
        out = run(self.svc.stage_batch_confirm(b["draft_id"], b["negotiation_ids"], "discard_by_employer", TEXT, self.yes))
        self.assertEqual(self.hh.negotiations[NID]["employer_state"]["id"], before)     # the candidate sees no change
        self.assertEqual(out["sent"], [OTHER])
        self.assertEqual(len(self.hh.chats[7001]), 1)

    def test_a_failure_to_name_the_account_says_that_nothing_was_sent(self):
        d = run(self.svc.message_draft(NID, TEXT))

        async def yes_then_hh_is_down(draft, preview):
            self.hh.fail_next[("GET", "/me")] = (504, {})
            return True
        with self.assertRaisesRegex(Exception, "Nothing was"):
            run(self.svc.message_confirm(d["draft_id"], NID, TEXT, yes_then_hh_is_down))
        self.assertEqual(self.hh.chats[7001], [])


class InHermes(Base):
    """The warning reaches the person on Hermes's own card, and does not push the text off it."""

    def setUp(self):
        super().setUp()
        self.hermes = FakeHermes(self.hh, self.home)
        self.hermes.secrets["RECRUITER_HH_VACANCY_WRITES"] = "1"
        self.hermes.install(self)
        self.hermes.load()

    def send_here(self, text):
        d = self.hermes.call("hh_message_draft", {"negotiation_id": NID, "text": text})
        return d, self.hermes.call("hh_message_confirm", {"draft_id": d["draft_id"], "negotiation_id": NID, "text": text})

    def test_the_repeat_is_approved_on_the_card_with_the_warning(self):
        text = "Добрый день! Приглашаем вас на звонок завтра в 11:00. Подойдёт ли вам это время? Если нет, напишите, когда удобно."
        self.lose(504)
        self.send_here(text)
        d, out = self.send_here(text)
        self.assertNotIn("Do not confirm", d["next"])
        self.assertIn(WARNED, self.hermes.asked[-1])
        self.assertTrue(out["sent"], out)
        self.assertEqual(len(self.hh.chats[7001]), 1)

    def test_a_card_the_warning_overflows_does_not_ask_for_a_shorter_text(self):
        text = "Добрый день!"
        while "warning" not in self.hermes.call("hh_message_draft", {"negotiation_id": NID, "text": text + "\nещё"}):
            text += "\nещё"                                         # the longest one that fits without the warning
        self.lose(504)
        _, out = self.send_here(text)
        self.assertIn("may have been sent", json.dumps(out))
        d = self.hermes.call("hh_message_draft", {"negotiation_id": NID, "text": text})
        self.assertIn("Do not confirm", d["next"])
        self.assertIn("same text", d["next"])
        self.assertNotIn("horten", d["next"] + d["warning"])

    def test_a_dropped_connection_that_is_no_oserror_is_told_too(self):
        class Dropped(Exception):
            pass
        self.lose(Dropped("server disconnected"))
        _, out = self.send_here(TEXT)
        self.assertIn("may have been sent", json.dumps(out))

    def test_a_vacancy_draft_that_may_be_saved_already_is_told_to_the_model_and_shown(self):
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "1"}
        self.hermes.settings = {"allowed_user_ids": ["telegram:1"]}
        real = self.hh.vacancy_draft_route

        def route(method, path, body):
            self.hh.vacancy_draft_route = real
            real(method, path, body)
            return 504, {}

        def save():
            d = self.hermes.call("hh_vacancy_save_draft", {"fields": FIELDS})
            return d, self.hermes.call("hh_vacancy_save_confirm", {"draft_id": d["draft_id"], "fields": d["fields"]})
        self.hh.vacancy_draft_route = route
        _, out = save()
        self.assertIn("may have been saved", json.dumps(out))
        d, _ = save()
        self.assertIn("мог сохраниться", d["warning"])
        self.assertIn("мог сохраниться", self.hermes.asked[-1])
        self.assertLessEqual(P.display.units(self.hermes.asked[-1]), 300)            # Discord's card too


class WhatTheModelIsTold(Base):
    def test_both_shells_say_that_it_may_have_gone_out(self):
        for how in (504, TimeoutError("lost")):
            for shell in ("mcp", "hermes"):
                with self.subTest(shell=shell, how=how):
                    self.setUp()
                    self.lose(how)
                    said = getattr(self, shell)()
                    self.assertIn("may have", said)
                    self.assertIn("chat in hh", said)
                    self.assertNotIn("try again", said)

    def mcp(self):
        from mcp.client import Client
        from mcp.types import ElicitResult, Implementation

        async def yes(context, params):
            return ElicitResult(action="accept", content={"send": True})

        async def flow():
            server = build_server(self.svc, confirm_clients=frozenset({"test-client"}))
            async with Client(server, elicitation_callback=yes,
                              client_info=Implementation(name="test-client", version="1")) as client:
                d = json.loads((await client.call_tool("hh_message_draft", {"negotiation_id": NID, "text": TEXT}))
                               .content[0].text)
                return (await client.call_tool("hh_message_confirm", {"draft_id": d["draft_id"], "negotiation_id": NID,
                                                                       "text": TEXT})).content[0].text
        return run(flow())

    def hermes(self):
        hermes = FakeHermes(self.hh, self.home)
        hermes.install(self)
        hermes.load()
        d = hermes.call("hh_message_draft", {"negotiation_id": NID, "text": TEXT})
        return json.dumps(hermes.call("hh_message_confirm", {"draft_id": d["draft_id"], "negotiation_id": NID,
                                                             "text": TEXT}), ensure_ascii=False)


class ANewVacancyDraft(Base):
    def save(self):
        d = run(self.svc.vacancy.save_draft(FIELDS))
        return run(self.svc.vacancy.save_confirm(d["draft_id"], FIELDS, None, None, self.yes))

    def test_a_second_draft_of_the_same_vacancy_is_warned_about(self):
        real = self.hh.vacancy_draft_route

        def route(method, path, body):
            self.hh.vacancy_draft_route = real
            real(method, path, body)
            return 504, {}
        self.hh.vacancy_draft_route = route
        with self.assertRaises(Exception):
            self.save()
        self.assertNotIn("мог сохраниться", self.asked[-1])
        self.now += 601
        self.save()
        self.assertIn("мог сохраниться", self.asked[-1])
        self.save()
        self.assertNotIn("мог сохраниться", self.asked[-1])      # settled

    def test_another_vacancy_is_not_warned_about(self):
        d = run(self.svc.vacancy.save_draft(FIELDS))
        self.assertTrue(self.state.move(d["draft_id"], "pending", "unknown"))
        self.assertNotIn("warning", run(self.svc.vacancy.save_draft({**FIELDS, "name": "Кладовщик"})))
        self.assertIn("warning", run(self.svc.vacancy.save_draft(FIELDS)))


if __name__ == "__main__":
    unittest.main()
