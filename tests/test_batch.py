"""Batch messages: one text to up to 20 responses, one approval, and a journal that never sends a pair twice.

Requirements (plan v0.3.1, design agreed with Codex on 05.12):
- One draft holds one text and a list of up to 20 responses; one confirmation, approved by the human once, sends
  the text to each of them in order. The preview the human approves shows the hh account, the exact number of
  recipients, the name, vacancy and response id of each, the whole text once and that the candidates will get it.
- Every pair (batch, response) is kept in a journal in SQLite: pending → sent | unknown. The pair is reserved in the
  journal before the request to hh. No clear answer after the request (a timeout, 5xx, a lost connection, a
  cancelled call) or a 409 → unknown: the message may be there, a person checks the chat, and the batch never sends
  to that response again. 429 and other clear refusals leave the pair pending.
- The batch stops at 429 and at in_a_row_limit and names the response and the reason.
- The rest goes out by a new confirmation of the same draft while it is fresh, or after the draft expired by a new
  draft of the same batch (its operation id); sent and unknown pairs are left out before the rest is checked.
  Acceptance: 429 on the 8th of 20 (7 sent) → going on sends only the other 13, nobody gets the text twice.
- A batch belongs to the employer and manager that drafted it: another account signed in mid-batch stops it, and
  another manager cannot go on with it. A new batch does not send the same text to a response that already got it
  (or may have got it) from another batch.
- A preview that would not be shown whole where the human approves makes the draft refuse and say how many of the
  responses fit.
No network: the fake hh of tests/_fakehh.py with 20 synthetic responses.
"""
import asyncio
import copy
import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mcp.client import Client
from mcp.types import ElicitResult, Implementation

import recruiter.hermes.plugin  # noqa: F401 - imported before the fakes, so they do not drop it
from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS, ConfirmError
from recruiter.core.state import State
from recruiter.hermes import display
from recruiter.mcp import server as S
from recruiter.mcp import telegram as tg
from recruiter.service import BATCH_MAX, RecruiterService, Refused
from tests._fakebot import BOT_ID, OWNER, FakeBot
from tests._fakehermes import FakeHermes
from tests._fakehh import FakeHH, FakeSession, error, fixture, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день! Спасибо за отклик. К сожалению, сейчас мы выбрали другого кандидата. Удачи в поиске!"
NIDS = [str(5000 + i) for i in range(1, 21)]          # short synthetic response ids: 5001 … 5020
CHAT = {nid: 8000 + i for i, nid in enumerate(NIDS, 1)}
VACANCY = "Менеджер по продажам ПО для ресторанов"
TOO_MANY = (429, {"request_id": "req-429", "errors": [{"type": "too_many_requests"}]})


def name(i: int) -> str:
    return f"Пробный-{i} Иван"


class FakeHH20(FakeHH):
    """The fake hh with 20 more responses that can be messaged, and hands for what a test needs to break."""

    def __init__(self):
        super().__init__()
        base = fixture("negotiation_4000000001.json")
        for i, nid in enumerate(NIDS, 1):
            neg = copy.deepcopy(base)
            neg.update(id=nid, chat_id=CHAT[nid], messaging_status="ok")
            neg["resume"].update(last_name=f"Пробный-{i}", first_name="Иван")
            for action in neg["actions"]:
                action["url"] = action["url"].replace("4000000001", nid)
            self.negotiations[nid] = neg
            self.chats[CHAT[nid]] = []
        self.lose_answer: set[int] = set()     # chats where hh takes the message, but the answer never arrives
        self.cancel_on: set[int] = set()       # chats where the tool call is cancelled while hh takes the message
        self.switch_after: int | None = None   # after this many messages another manager signs in
        self.busy_after: int | None = None     # after this many messages hh answers /me with 429 once
        self.keys_ignored = False              # hh takes a repeated idempotency key as a new message

    def post_chat(self, chat_id, body):
        if self.keys_ignored and chat_id in self.chats and isinstance(body, dict):
            self.chats[chat_id].append(dict(body))     # what hh does with a repeated key is not documented
            status, answer = 201, {"id": str(len(self.chats[chat_id]))}
        else:
            status, answer = super().post_chat(chat_id, body)
        if status == 201 and self.switch_after is not None and self.delivered() >= self.switch_after:
            self.me = copy.deepcopy(self.me)
            self.me["employer"]["manager_id"] = "800002"
        if status == 201 and self.busy_after is not None and self.delivered() >= self.busy_after:
            self.busy_after = None
            self.fail_next[("GET", "/me")] = TOO_MANY
        if chat_id in self.lose_answer:
            raise TimeoutError("the answer was lost")
        if chat_id in self.cancel_on:
            raise asyncio.CancelledError()
        return status, answer

    def delivered(self) -> int:
        return sum(len(self.chats[c]) for c in CHAT.values())

    def messages_of(self, nid: str) -> list[dict]:
        return self.chats[CHAT[nid]]


class Asked:
    """The human: records every preview and answers yes (or what `answer` says)."""

    def __init__(self, answer: bool = True):
        self.answer = answer
        self.previews: list[str] = []

    async def __call__(self, draft, preview: str) -> bool:
        self.previews.append(preview)
        await asyncio.sleep(0)            # a human takes a while: another confirmation runs meanwhile
        return self.answer


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


def run(coro):
    return asyncio.run(coro)


def recipients(preview: str) -> list[str]:
    """The response ids a preview lists, in order."""
    return re.findall(r"отклик (\d+)", preview)


class Base(unittest.TestCase):
    HH = FakeHH20

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = self.HH()
        install(self, self.hh)
        self.cfg = HHConfig.from_settings(SETTINGS, self.home)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.clock = Clock()
        self.svc = RecruiterService(self.cfg, state=self.state, session="session-A", clock=self.clock)
        self.human = Asked()

    def draft(self, ids=None, text=TEXT, **kwargs) -> dict:
        return run(self.svc.message_batch_draft(NIDS if ids is None else ids, text, **kwargs))

    def confirm(self, d: dict, human=None) -> dict:
        return run(self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], d["text"],
                                                  human or self.human))

    def refused(self, reason: str, coro) -> ConfirmError:
        with self.assertRaises(ConfirmError) as cm:
            run(coro)
        self.assertEqual(cm.exception.reason, reason)
        return cm.exception

    def journal(self, operation: str) -> dict[str, str]:
        return {r["negotiation"]: r["status"] for r in self.state.batch_items(operation)}

    def assert_each_got_one(self, ids):
        for nid in ids:
            self.assertEqual([m["text"] for m in self.hh.messages_of(nid)], [TEXT], nid)


class Draft(Base):
    def test_draft_sends_nothing_and_shows_the_account_every_recipient_and_the_text_once(self):
        d = self.draft(NIDS[:3])
        self.assertEqual(self.hh.writes, [])
        self.assertEqual((d["count"], d["negotiation_ids"]), (3, NIDS[:3]))
        preview = d["preview"]
        for part in ("ООО «Пример Логистик»", "Тестова Вера", "3 кандидатам", f"«{VACANCY}»",
                     "Кандидаты получат это сообщение"):
            self.assertIn(part, preview)
        self.assertEqual(recipients(preview), NIDS[:3])
        for i in range(1, 4):
            self.assertIn(f"{name(i)} — отклик {NIDS[i - 1]}", preview)
        self.assertEqual(preview.count(TEXT), 1)
        self.assertEqual([r["candidate"] for r in d["recipients"]], [name(i) for i in range(1, 4)])

    def test_more_than_twenty_is_refused_before_hh_is_asked(self):
        with self.assertRaises(Refused) as cm:
            self.draft(NIDS + ["5021"])
        self.assertIn(str(BATCH_MAX), str(cm.exception))
        self.assertEqual(self.hh.calls, [])

    def test_an_empty_text_or_list_is_refused(self):
        with self.assertRaises(Refused):
            self.draft(NIDS[:2], text="  \n ")
        with self.assertRaises(Refused):
            self.draft([])

    def test_a_repeated_response_gets_the_text_once(self):
        d = self.draft([NIDS[0], NIDS[1], NIDS[0]])
        self.assertEqual(d["negotiation_ids"], NIDS[:2])
        self.confirm(d)
        self.assert_each_got_one(NIDS[:2])

    def test_responses_that_cannot_be_messaged_are_named_and_nothing_is_drafted(self):
        with self.assertRaises(Refused) as cm:
            self.draft([NIDS[0], "4000000002", "4000000003"])
        why = str(cm.exception)
        self.assertIn("4000000002", why)                 # no chat
        self.assertIn("4000000003", why)                 # in_a_row_limit
        self.assertIn("in_a_row_limit", why)
        self.assertNotIn(NIDS[0], why)
        self.assertEqual(self.state._db.execute("SELECT COUNT(*) FROM drafts").fetchone()[0], 0)
        self.assertEqual(self.state._db.execute("SELECT COUNT(*) FROM batch_items").fetchone()[0], 0)

    def test_responses_of_two_vacancies_are_shown_by_vacancy_and_sent_in_the_order_shown(self):
        for nid in (NIDS[1], NIDS[3]):
            self.hh.negotiations[nid]["vacancy"].update(id="900000102", name="Кладовщик")
        d = self.draft(NIDS[:4])
        self.assertEqual(d["negotiation_ids"], [NIDS[0], NIDS[2], NIDS[1], NIDS[3]])
        lines = d["preview"].splitlines()
        start = lines.index(f"Вакансия «{VACANCY}»:")
        self.assertEqual(lines[start:start + 6], [
            f"Вакансия «{VACANCY}»:", f"1. {name(1)} — отклик {NIDS[0]}", f"2. {name(3)} — отклик {NIDS[2]}",
            "Вакансия «Кладовщик»:", f"3. {name(2)} — отклик {NIDS[1]}", f"4. {name(4)} — отклик {NIDS[3]}"])
        self.confirm(d)
        self.assertEqual([p for p, _ in self.hh.chat_writes()],
                         [f"/common/chats/{CHAT[n]}/messages" for n in d["negotiation_ids"]])

    def test_a_status_hh_gives_in_an_unexpected_shape_is_not_repeated(self):
        self.hh.negotiations[NIDS[1]]["messaging_status"] = "Кандидат просил писать на +7 (000) 000-00-01"
        with self.assertRaises(Refused) as cm:
            self.draft(NIDS[:2])
        self.assertIn(NIDS[1], str(cm.exception))
        self.assertNotIn("Кандидат", str(cm.exception))

    def test_the_draft_keeps_each_responses_stage_for_a_later_stage_change(self):
        d = self.draft(NIDS[:2])
        items = json.loads(self.state.get_draft(d["draft_id"])["preview"])["items"]
        self.assertEqual([(i["from_state_id"], i["to_state_id"]) for i in items], [("response", None)] * 2)


class Sending(Base):
    def test_one_approval_sends_the_text_to_each_once_with_a_key_of_the_batch(self):
        d = self.draft(NIDS[:3])
        out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:3])
        self.assertIsNone(out["stopped"])
        self.assertEqual(len(self.human.previews), 1)
        self.assertEqual(self.human.previews[0], d["preview"])
        self.assert_each_got_one(NIDS[:3])
        for nid in NIDS[:3]:
            self.assertEqual(self.hh.messages_of(nid)[0]["idempotency_key"], C.message_key(d["operation"], nid))
        self.assertEqual(self.journal(d["operation"]), dict.fromkeys(NIDS[:3], "sent"))
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "done")
        self.refused("used", self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT, self.human))
        self.assertEqual(self.hh.delivered(), 3)

    def test_only_the_responses_the_human_was_shown_go_out(self):
        d = self.draft(NIDS[:2])

        def flip(status):
            self.state._db.execute("UPDATE batch_items SET status = ? WHERE negotiation = ?", (status, NIDS[0]))
        flip("unknown")                         # another confirmation is sending to the first one now…

        class Answers(Asked):
            async def __call__(self, draft, preview):
                flip("pending")                 # …and hh refused it (429) while the human reads the question
                return await super().__call__(draft, preview)
        human = Answers()
        out = self.confirm(d, human)
        self.assertEqual(recipients(human.previews[0]), NIDS[1:2])
        self.assertEqual((out["sent"], out["remaining"]), (NIDS[1:2], NIDS[:1]))
        self.assertEqual(self.hh.messages_of(NIDS[0]), [])

    def test_a_human_who_declines_sends_nothing_and_the_draft_stays(self):
        d = self.draft(NIDS[:3])
        self.refused("not_approved", self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT,
                                                                    Asked(False)))
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.journal(d["operation"]), dict.fromkeys(NIDS[:3], "pending"))
        self.assertEqual(self.confirm(d)["sent"], NIDS[:3])

    def test_a_changed_list_or_text_is_refused(self):
        d = self.draft(NIDS[:3])
        for ids, text in ((NIDS[:2], TEXT), (NIDS[:3], TEXT + " Ещё."), (list(reversed(NIDS[:3])), TEXT)):
            self.refused("mismatch", self.svc.message_batch_confirm(d["draft_id"], ids, text, self.human))
        self.assertEqual(self.hh.writes, [])

    def test_acceptance_429_on_the_8th_of_20_then_the_retry_sends_only_the_other_13(self):
        d = self.draft()
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[7]]}/messages")] = TOO_MANY
        first = self.confirm(d)
        self.assertEqual(first["sent"], NIDS[:7])
        self.assertEqual(first["stopped"]["negotiation_id"], NIDS[7])
        self.assertEqual(first["stopped"]["candidate"], name(8))
        self.assertIn("429", first["stopped"]["reason"])
        self.assertEqual(first["remaining"], NIDS[7:])
        self.assertEqual(self.hh.delivered(), 7)
        self.assertEqual(self.journal(d["operation"])[NIDS[7]], "pending")

        second = self.confirm(d)                         # the same draft, still fresh: a new approval
        self.assertEqual(second["sent"], NIDS[7:])
        self.assertEqual(len(second["sent"]), 13)
        self.assertEqual(len(self.human.previews), 2)
        self.assertEqual(recipients(self.human.previews[1]), NIDS[7:])
        self.assertIn("13 кандидатам", self.human.previews[1])
        self.assertIn("Уже отправлено в этом пакете: 7", self.human.previews[1])
        self.assert_each_got_one(NIDS)
        self.assertEqual(self.hh.delivered(), 20)
        posts = [body["idempotency_key"] for path, body in self.hh.chat_writes()
                 if path == f"/common/chats/{CHAT[NIDS[7]]}/messages"]
        self.assertEqual(posts, [C.message_key(d["operation"], NIDS[7])] * 2)    # refused by 429, then taken

    def test_after_the_draft_expired_a_new_draft_of_the_batch_holds_only_the_rest(self):
        d = self.draft()
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[7]]}/messages")] = TOO_MANY
        self.confirm(d)
        self.clock.now += TTL_SECONDS + 1
        self.refused("expired", self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT,
                                                               self.human))
        rest = self.draft(NIDS, operation=d["operation"])
        self.assertEqual(rest["operation"], d["operation"])
        self.assertEqual(rest["negotiation_ids"], NIDS[7:])
        self.assertEqual(rest["already_sent"], 7)
        self.assertEqual(recipients(rest["preview"]), NIDS[7:])
        self.assertEqual(self.confirm(rest)["sent"], NIDS[7:])
        self.assert_each_got_one(NIDS)
        self.assertEqual(self.journal(d["operation"]), dict.fromkeys(NIDS, "sent"))
        for nid in NIDS[7:]:              # the same key as the first attempt had: one message for hh
            self.assertEqual(self.hh.messages_of(nid)[0]["idempotency_key"], C.message_key(d["operation"], nid))
        posts = [body["idempotency_key"] for path, body in self.hh.chat_writes()
                 if path == f"/common/chats/{CHAT[NIDS[7]]}/messages"]
        self.assertEqual(posts, [C.message_key(d["operation"], NIDS[7])] * 2)    # refused by 429, then taken

    def test_in_a_row_limit_stops_at_that_response_and_names_it(self):
        d = self.draft(NIDS[:4])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[1]]}/messages")] = error("in_a_row_limit")
        out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:1])
        self.assertEqual((out["stopped"]["negotiation_id"], out["stopped"]["candidate"]), (NIDS[1], name(2)))
        self.assertIn("in_a_row_limit", out["stopped"]["reason"])
        self.assertEqual(out["remaining"], NIDS[1:4])
        self.assertEqual(self.journal(d["operation"])[NIDS[1]], "pending")
        self.assertEqual(self.hh.delivered(), 1)

    def test_no_clear_answer_after_the_request_is_unknown_and_never_sent_again(self):
        self.hh.lose_answer.add(CHAT[NIDS[2]])           # hh took it, the answer was lost
        d = self.draft(NIDS[:5])
        out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:2])
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[2])
        self.assertEqual(out["needs_check"], [NIDS[2]])
        self.assertEqual(out["remaining"], NIDS[3:5])
        self.hh.lose_answer.clear()
        again = self.confirm(d)
        self.assertEqual(again["sent"], NIDS[3:5])
        self.assertNotIn(NIDS[2], recipients(self.human.previews[1]))
        self.assertIn("Ждут ручной сверки в hh: 1.", self.human.previews[1])     # the ids are in the result
        self.assert_each_got_one(NIDS[:5])               # the lost answer's message is there once
        self.assertEqual(self.journal(d["operation"])[NIDS[2]], "unknown")

    def test_a_failure_before_the_message_leaves_the_response_pending(self):
        d = self.draft(NIDS[:3])
        self.hh.fail_next[("GET", rf"/negotiations/{NIDS[1]}")] = (502, {"errors": [{"type": "bad_gateway"}]})
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["stopped"]["negotiation_id"]), (NIDS[:1], NIDS[1]))
        self.assertEqual(out["needs_check"], [])
        self.assertEqual(self.journal(d["operation"])[NIDS[1]], "pending")
        self.assertEqual(self.confirm(d)["sent"], NIDS[1:3])
        self.assert_each_got_one(NIDS[:3])

    def test_an_answer_other_than_201_is_not_taken_for_a_delivery(self):
        d = self.draft(NIDS[:2])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[0]]}/messages")] = (202, {"id": "1"})
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["needs_check"]), ([], [NIDS[0]]))
        self.assertIn("202", out["stopped"]["reason"])

    def test_a_redirect_after_the_message_is_not_taken_for_a_refusal(self):
        d = self.draft(NIDS[:2])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[0]]}/messages")] = (303, {})
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["needs_check"]), ([], [NIDS[0]]))

    def test_a_chat_id_of_an_unexpected_shape_stops_without_repeating_it(self):
        d = self.draft(NIDS[:2])
        self.hh.negotiations[NIDS[0]]["chat_id"] = "8001/../9999"
        out = self.confirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[0])
        self.assertNotIn("9999", json.dumps(out))
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.journal(d["operation"])[NIDS[0]], "pending")

    def test_a_journal_that_cannot_reserve_stops_the_batch_and_keeps_what_was_sent(self):
        d = self.draft(NIDS[:4])
        real, calls = self.state.batch_reserve, []

        def reserve(*args):
            calls.append(args)
            if len(calls) == 3:
                raise sqlite3.OperationalError("database is locked")
            return real(*args)
        with mock.patch.object(self.state, "batch_reserve", reserve):
            out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:2])
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[2])
        self.assertIn("journal", out["stopped"]["reason"])
        self.assertEqual(out["remaining"], NIDS[2:4])
        self.assertIn(d["operation"], out["next"])

    def test_a_retry_after_the_last_message_was_cut_off_names_the_response_to_check(self):
        self.hh.cancel_on.add(CHAT[NIDS[1]])
        d = self.draft(NIDS[:2])
        with self.assertRaises(asyncio.CancelledError):
            self.confirm(d)
        why = self.refused("used", self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT,
                                                                  self.human))
        self.assertIn(NIDS[1], str(why))

    def test_a_5xx_is_unknown_too(self):
        d = self.draft(NIDS[:3])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[1]]}/messages")] = (
            502, {"request_id": "req-502", "errors": [{"type": "bad_gateway"}]})
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["needs_check"]), (NIDS[:1], [NIDS[1]]))
        self.confirm(d)
        self.assertEqual(self.hh.messages_of(NIDS[1]), [])       # not sent again: a person checks it
        self.assert_each_got_one([NIDS[0], NIDS[2]])

    def test_a_409_is_not_taken_for_a_delivery(self):
        d = self.draft(NIDS[:2])
        self.hh.messages_of(NIDS[0]).append({"text": "?", "idempotency_key": C.message_key(d["operation"], NIDS[0])})
        out = self.confirm(d)
        self.assertNotIn(NIDS[0], out["sent"])
        self.assertEqual(out["needs_check"], [NIDS[0]])
        self.assertEqual(self.journal(d["operation"])[NIDS[0]], "unknown")

    def test_a_call_cancelled_during_the_request_leaves_the_pair_unknown(self):
        self.hh.cancel_on.add(CHAT[NIDS[1]])
        d = self.draft(NIDS[:4])
        with self.assertRaises(asyncio.CancelledError):
            self.confirm(d)
        self.assertEqual(self.journal(d["operation"]),
                         {NIDS[0]: "sent", NIDS[1]: "unknown", NIDS[2]: "pending", NIDS[3]: "pending"})
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "pending")
        self.hh.cancel_on.clear()
        self.assertEqual(self.confirm(d)["sent"], NIDS[2:4])
        self.assert_each_got_one(NIDS[:4])

    def test_a_draft_that_cannot_be_closed_after_sending_still_says_what_was_sent(self):
        d = self.draft(NIDS[:2])
        with mock.patch.object(self.svc.gate, "done", side_effect=sqlite3.OperationalError("database is locked")):
            out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:2])
        self.assertIn("warning", out)
        self.assertEqual(self.journal(d["operation"]), dict.fromkeys(NIDS[:2], "sent"))

    def test_a_journal_that_fails_after_hh_took_the_message_keeps_it_from_going_twice(self):
        d = self.draft(NIDS[:3])
        real = self.state.batch_mark

        def broken(operation, nid, status, *args, **kwargs):
            if nid == NIDS[0] and status == "sent":
                raise sqlite3.OperationalError("disk I/O error")
            return real(operation, nid, status, *args, **kwargs)
        with mock.patch.object(self.state, "batch_mark", broken):
            out = self.confirm(d)
        self.assertIn(NIDS[0], out["sent"])
        self.assertIn("warning", out)
        self.assertEqual(self.journal(d["operation"])[NIDS[0]], "unknown")
        self.clock.now += TTL_SECONDS + 1
        with self.assertRaises(Refused) as cm:           # nothing left: the first is unknown, the others sent
            self.draft(NIDS[:3], operation=d["operation"])
        self.assertIn(NIDS[0], str(cm.exception))
        self.assert_each_got_one(NIDS[:3])


class GoingOn(Base):
    def stopped_at(self, n: int, ids=None) -> dict:
        d = self.draft(ids or NIDS)
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[n]]}/messages")] = TOO_MANY
        self.confirm(d)
        return d

    def test_sent_and_unknown_are_left_out_before_the_rest_is_checked(self):
        self.hh.lose_answer.add(CHAT[NIDS[1]])
        d = self.draft(NIDS[:3])
        self.confirm(d)                                  # 1st sent, 2nd unknown, stopped
        self.hh.negotiations[NIDS[0]]["chat_id"] = None              # its chat is gone since
        self.hh.negotiations[NIDS[1]]["messaging_status"] = "in_a_row_limit"
        self.clock.now += TTL_SECONDS + 1
        rest = self.draft(NIDS[:3], operation=d["operation"])
        self.assertEqual(rest["negotiation_ids"], [NIDS[2]])
        self.assertEqual(rest["needs_check"], [NIDS[1]])
        self.assertEqual(self.confirm(rest)["sent"], [NIDS[2]])

    def test_the_text_of_another_batch_or_a_response_outside_it_is_refused(self):
        d = self.stopped_at(2, NIDS[:5])
        with self.assertRaises(Refused):
            self.draft(NIDS[:5], text=TEXT + " P.S.", operation=d["operation"])
        with self.assertRaises(Refused):
            self.draft(NIDS[:6], operation=d["operation"])
        with self.assertRaises(Refused):
            self.draft(NIDS[:5], operation="00000000-0000-4000-8000-000000000000")

    def test_another_manager_or_employer_cannot_go_on_with_the_batch(self):
        d = self.stopped_at(2, NIDS[:5])
        mine = copy.deepcopy(self.hh.me)
        for field, value, words, why in (("manager_id", "800002", "manager", "other_manager"),
                                         ("id", "900002", "employer", "other_employer")):
            with self.subTest(field=field):
                self.hh.me = copy.deepcopy(mine)
                self.hh.me["employer"][field] = value
                with self.assertRaises(Refused) as cm:
                    self.draft(NIDS[:5], operation=d["operation"])
                self.assertIn(words, str(cm.exception))
                self.refused(why, self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT,
                                                                 self.human))
        self.assertEqual(self.hh.delivered(), 2)

    def test_another_account_signed_in_mid_batch_stops_it(self):
        self.hh.switch_after = 2
        d = self.draft(NIDS[:5])
        out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:2])
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[2])
        self.assertIn("account", out["stopped"]["reason"])
        self.assertEqual(self.hh.delivered(), 2)
        self.assertEqual(self.journal(d["operation"])[NIDS[2]], "pending")

    def test_hh_refusing_to_say_who_is_signed_in_stops_the_batch_before_the_next_pair(self):
        self.hh.busy_after = 2
        d = self.draft(NIDS[:4])
        out = self.confirm(d)
        self.assertEqual(out["sent"], NIDS[:2])
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[2])
        self.assertIn("429", out["stopped"]["reason"])
        self.assertEqual(out["remaining"], NIDS[2:4])
        self.assertEqual(self.confirm(d)["sent"], NIDS[2:4])

    def test_a_new_batch_does_not_send_the_same_text_again(self):
        first = self.draft(NIDS[:2])
        self.confirm(first)
        again = self.draft(NIDS[:3])
        self.assertNotEqual(again["operation"], first["operation"])
        self.assertEqual(again["negotiation_ids"], [NIDS[2]])
        self.assertEqual({x["negotiation_id"] for x in again["left_out"]}, set(NIDS[:2]))
        self.confirm(again)
        self.assert_each_got_one(NIDS[:3])
        other = self.draft(NIDS[:2], text="Другое сообщение: приглашаем на встречу.")
        self.assertEqual(other["negotiation_ids"], NIDS[:2])     # another text is another message

    def test_a_text_sent_as_a_single_message_does_not_go_again_in_a_batch_and_back(self):
        one = run(self.svc.message_draft(NIDS[0], TEXT))
        self.assertNotIn("warning", one)
        run(self.svc.message_confirm(one["draft_id"], NIDS[0], TEXT, self.human))
        d = self.draft(NIDS[:2])
        self.assertEqual((d["negotiation_ids"], [x["negotiation_id"] for x in d["left_out"]]), (NIDS[1:2], NIDS[:1]))
        self.assertIn("got this text already", d["left_out"][0]["why"])
        self.confirm(d)
        self.assert_each_got_one(NIDS[:2])
        again = run(self.svc.message_draft(NIDS[1], TEXT))             # the person may still want it: told, not refused
        self.assertIn("уже отправлен", again["warning"])
        run(self.svc.message_confirm(again["draft_id"], NIDS[1], TEXT, self.human))
        self.assertIn(again["warning"], self.human.previews[-1])
        self.assertNotIn("warning", run(self.svc.message_draft(NIDS[1], "Другое сообщение.")))

    def test_a_single_message_sent_while_the_batch_waits_for_the_human_is_not_repeated(self):
        one = run(self.svc.message_draft(NIDS[0], TEXT))
        d = self.draft(NIDS[:2])

        async def human(draft, preview):                            # the single one goes out while the batch is asked
            await self.svc.message_confirm(one["draft_id"], NIDS[0], TEXT, self.human)
            return True
        out = run(self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], d["text"], human))
        self.assertEqual((out["sent"], [x["negotiation_id"] for x in out["left_out"]]), (NIDS[1:2], NIDS[:1]))
        self.assert_each_got_one(NIDS[:2])

    def test_a_single_message_being_confirmed_right_now_stops_the_batch_at_that_response(self):
        one = run(self.svc.message_draft(NIDS[0], TEXT))
        d = self.draft(NIDS[:2])
        self.assertTrue(self.svc.state.move(one["draft_id"], "pending", "confirming"))
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["stopped"]["negotiation_id"]), ([], NIDS[0]))
        self.assertIn("being confirmed", out["stopped"]["reason"])
        self.assertEqual(self.hh.delivered(), 0)

    def test_a_single_draft_older_than_the_batch_that_sent_its_text_is_refused_until_drafted_anew(self):
        one = run(self.svc.message_draft(NIDS[0], TEXT))
        self.confirm(self.draft(NIDS[:2]))
        with self.assertRaises(Refused) as ctx:
            run(self.svc.message_confirm(one["draft_id"], NIDS[0], TEXT, self.human))
        self.assertIn("got this text", str(ctx.exception))
        self.assert_each_got_one(NIDS[:2])
        self.assertIn("уже отправлен", run(self.svc.message_draft(NIDS[0], TEXT))["warning"])

    def test_a_batch_drafted_before_another_sent_the_text_leaves_that_response_out_and_ends(self):
        a = self.draft(NIDS[:1])
        b = self.draft(NIDS[:2])                         # both hold the first: nothing was sent yet
        self.confirm(a)
        out = self.confirm(b)
        self.assertEqual(recipients(self.human.previews[-1]), NIDS[1:2])
        self.assertEqual((out["sent"], out["remaining"]), (NIDS[1:2], []))
        self.assertEqual([x["negotiation_id"] for x in out["left_out"]], NIDS[:1])
        self.refused("used", self.svc.message_batch_confirm(b["draft_id"], b["negotiation_ids"], TEXT, self.human))
        self.assert_each_got_one(NIDS[:2])

    def test_a_response_another_batch_is_sending_keeps_the_draft_open_until_it_comes_free(self):
        a = self.draft(NIDS[:1])
        b = self.draft(NIDS[:2])

        def other(status):
            self.state._db.execute("UPDATE batch_items SET status = ? WHERE operation = ?", (status, a["operation"]))
        other("unknown")                                 # batch a is sending to the first right now
        out = self.confirm(b)
        self.assertEqual(out["sent"], NIDS[1:2])
        self.assertEqual([x["negotiation_id"] for x in out["left_out"]], NIDS[:1])
        self.assertEqual(self.state.get_draft(b["draft_id"])["status"], "pending")
        other("pending")                                 # hh refused it there (429)
        self.assertEqual(self.confirm(b)["sent"], NIDS[:1])
        self.assert_each_got_one(NIDS[:2])

    def test_a_new_batch_leaves_out_a_response_that_may_have_got_the_text_from_another(self):
        self.hh.lose_answer.add(CHAT[NIDS[0]])
        self.confirm(self.draft(NIDS[:1]))                       # no clear answer: unknown
        again = self.draft(NIDS[:2])
        self.assertEqual(again["negotiation_ids"], [NIDS[1]])
        self.assertIn("check its chat", again["left_out"][0]["why"])
        self.confirm(again)
        self.assert_each_got_one(NIDS[:2])

    def test_the_journal_forgets_a_batch_untouched_for_half_a_year(self):
        old = self.draft(NIDS[:2])
        self.confirm(old)
        self.clock.now += 179 * 86400
        self.draft(NIDS[2:3])
        self.assertEqual(self.journal(old["operation"]), dict.fromkeys(NIDS[:2], "sent"))
        self.clock.now += 2 * 86400
        self.draft(NIDS[2:3])
        self.assertEqual(self.journal(old["operation"]), {})

    def another_process(self) -> RecruiterService:
        """A second server on the same data folder (another client), with its own database connection; and hh
        that answers a message a moment later, so the other confirmation runs while one is in flight."""
        state = State(self.home / "state.sqlite")
        self.addCleanup(state.close)
        real = FakeSession.request

        def slow(session, method, url, **kwargs):
            answer = real(session, method, url, **kwargs)
            answer._delay = 0.002 if method == "POST" else 0.0
            return answer
        patcher = mock.patch.object(FakeSession, "request", slow)
        patcher.start()
        self.addCleanup(patcher.stop)
        return RecruiterService(self.cfg, state=state, session="session-A", clock=self.clock)

    def test_two_drafts_of_one_batch_confirmed_at_once_send_each_pair_once(self):
        d = self.stopped_at(7)
        twin = self.draft(NIDS, operation=d["operation"])
        self.hh.keys_ignored = True                     # the journal alone must keep them apart
        other = self.another_process()

        async def both():
            return await asyncio.gather(
                self.svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], TEXT, self.human),
                other.message_batch_confirm(twin["draft_id"], twin["negotiation_ids"], TEXT, self.human),
                return_exceptions=True)
        outs = run(both())
        sent = [nid for out in outs if isinstance(out, dict) for nid in out["sent"]]
        self.assertEqual(sorted(sent), sorted(NIDS[7:]))
        self.assert_each_got_one(NIDS)
        self.assertEqual(self.journal(d["operation"]), dict.fromkeys(NIDS, "sent"))
        self.assertEqual([out["stopped"] for out in outs], [None, None])     # each skipped what the other took

    def test_a_batch_and_another_batch_with_the_same_text_at_once_send_each_pair_once(self):
        a = self.draft(NIDS[:6])
        b = self.draft(NIDS[3:9])                        # overlaps 3 responses; nothing sent yet, so both hold them
        self.hh.keys_ignored = True                      # two batches have two keys anyway
        other = self.another_process()

        async def both():
            return await asyncio.gather(
                self.svc.message_batch_confirm(a["draft_id"], a["negotiation_ids"], TEXT, self.human),
                other.message_batch_confirm(b["draft_id"], b["negotiation_ids"], TEXT, self.human))
        run(both())
        self.assert_each_got_one(NIDS[:9])


class Fit(Base):
    def test_a_preview_that_would_not_be_shown_whole_is_refused_with_how_many_fit(self):
        def telegram(preview):
            return display.unfit(preview, "telegram")
        with self.assertRaises(Refused) as cm:
            self.draft(NIDS, unfit=telegram)
        found = re.search(r"at most (\d+)", str(cm.exception))
        self.assertIsNotNone(found, str(cm.exception))
        fit = int(found.group(1))
        self.assertGreater(fit, 0)
        self.assertLess(fit, 20)
        d = self.draft(NIDS[:fit], unfit=telegram)
        self.assertIsNone(telegram(d["preview"]))
        with self.assertRaises(Refused):
            self.draft(NIDS[:fit + 1], unfit=telegram)
        self.assertEqual(self.hh.writes, [])

    def test_a_text_too_long_for_even_one_recipient_is_refused(self):
        with self.assertRaises(Refused) as cm:
            self.draft(NIDS[:2], text="Очень длинный текст. " * 40, unfit=lambda p: display.unfit(p, "telegram"))
        self.assertIn("even one", str(cm.exception).lower())


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class McpShell(Base):
    """The MCP server: the batch is confirmed by the human in the client's form or in the owner's Telegram bot."""

    def session(self, steps, callback=None, trusted=frozenset({"test-client"}), telegram=None, mode="auto"):
        async def go():
            kwargs = {"client_info": Implementation(name="test-client", version="1.0"), "mode": mode}
            if callback is not None:
                kwargs["elicitation_callback"] = callback
            async with Client(S.build_server(self.svc, confirm_clients=trusted, telegram=telegram), **kwargs) as c:
                return await steps(c)
        return run(go())

    def test_the_human_accepts_the_batch_in_the_client_and_saw_every_recipient(self):
        asked = []

        async def accept(context, params):
            asked.append(params.message)
            return ElicitResult(action="accept", content={"send": True})

        async def steps(c):
            d = json.loads(text_of(await c.call_tool("hh_message_batch_draft",
                                                     {"negotiation_ids": NIDS[:3], "text": TEXT})))
            out = await c.call_tool("hh_message_batch_confirm", {"draft_id": d["draft_id"],
                                                                 "negotiation_ids": d["negotiation_ids"],
                                                                 "text": d["text"]})
            return d, out
        d, out = self.session(steps, accept)
        self.assertFalse(out.is_error, text_of(out))
        self.assertEqual(json.loads(text_of(out))["sent"], NIDS[:3])
        self.assertEqual(len(asked), 1)
        self.assertIn(d["preview"], asked[0])
        self.assert_each_got_one(NIDS[:3])

    def test_the_answer_in_the_form_holds_only_for_the_list_it_showed(self):
        d = self.draft(NIDS[:2])

        def flip(status):
            self.state._db.execute("UPDATE batch_items SET status = ? WHERE negotiation = ?", (status, NIDS[0]))
        flip("unknown")                       # another confirmation is sending to the first one now…
        asked = []

        async def accept(context, params):
            asked.append(params.message)
            flip("pending")                   # …and hh refused it (429) while the human reads the form
            return ElicitResult(action="accept", content={"send": True})

        async def steps(c):
            return await c.call_tool("hh_message_batch_confirm", {"draft_id": d["draft_id"],
                                                                  "negotiation_ids": d["negotiation_ids"],
                                                                  "text": d["text"]})
        out = self.session(steps, accept)
        self.assertEqual(recipients(asked[0]), NIDS[1:2])
        self.assertTrue(out.is_error)
        self.assertEqual(self.hh.chat_writes(), [])
        again = self.session(steps, accept)
        self.assertEqual(recipients(asked[1]), NIDS[:2])
        self.assertEqual(json.loads(text_of(again))["sent"], NIDS[:2])

    def test_a_yes_in_one_of_several_forms_holds_only_when_they_all_showed_the_same_list(self):
        d = self.draft(NIDS[:2])

        def flip(status):
            self.state._db.execute("UPDATE batch_items SET status = ? WHERE negotiation = ?", (status, NIDS[0]))
        flip("unknown")                                  # another confirmation is sending to the first one now
        asked, release = [], [asyncio.Event(), asyncio.Event()]

        async def human(context, params):
            n = len(asked)
            asked.append(params.message)
            if n == 1:
                return ElicitResult(action="decline")    # the second form: no
            await release[0 if n == 0 else 1].wait()
            return ElicitResult(action="accept", content={"send": True})

        async def forms(n):
            for _ in range(500):
                if len(asked) >= n:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError(f"form {n} never came")

        async def steps(c):
            args = {"draft_id": d["draft_id"], "negotiation_ids": d["negotiation_ids"], "text": d["text"]}
            first = asyncio.create_task(c.call_tool("hh_message_batch_confirm", args))
            await forms(1)
            await c.call_tool("hh_message_batch_confirm", args)
            flip("pending")                              # hh refused the other one (429): the list grows
            third = asyncio.create_task(c.call_tool("hh_message_batch_confirm", args))
            await forms(3)
            release[0].set()                             # yes in the first form, which showed only the second
            out = await first
            release[1].set()
            await third
            return out
        out = self.session(steps, human, mode="legacy")
        self.assertEqual([recipients(a) for a in asked], [NIDS[1:2], NIDS[1:2], NIDS[:2]])
        self.assertTrue(out.is_error)
        self.assertEqual(self.hh.messages_of(NIDS[0]), [])

    def test_a_declined_batch_sends_nothing(self):
        async def decline(context, params):
            return ElicitResult(action="decline")

        async def steps(c):
            d = json.loads(text_of(await c.call_tool("hh_message_batch_draft",
                                                     {"negotiation_ids": NIDS[:3], "text": TEXT})))
            return await c.call_tool("hh_message_batch_confirm", {"draft_id": d["draft_id"],
                                                                  "negotiation_ids": d["negotiation_ids"],
                                                                  "text": d["text"]})
        out = self.session(steps, decline)
        self.assertTrue(out.is_error)
        self.assertEqual(self.hh.chat_writes(), [])

    def test_a_batch_confirmed_in_telegram_is_cut_to_what_one_message_shows(self):
        channel = tg.TelegramChannel(FakeBot([self.clock.now]), OWNER, BOT_ID, self.home / "bot.lock",
                                     clock=self.clock)
        long_text = "Добрый день! " + "Спасибо, что откликнулись на нашу вакансию. " * 75

        async def steps(c):
            return [await c.call_tool("hh_message_batch_draft", {"negotiation_ids": ids, "text": long_text})
                    for ids in (NIDS, NIDS[:1])]
        too_many, one = self.session(steps, trusted=frozenset(), telegram=channel)
        self.assertTrue(too_many.is_error)
        self.assertIn("at most", text_of(too_many))
        self.assertFalse(one.is_error, text_of(one))
        self.assertEqual(self.hh.writes, [])

    def test_the_owner_confirms_a_batch_cut_to_fit_in_telegram_and_saw_every_recipient(self):
        bot = FakeBot([self.clock.now])
        channel = tg.TelegramChannel(bot, OWNER, BOT_ID, self.home / "bot.lock", clock=self.clock)
        bot.on_send = lambda message: bot.press(message["message_id"], "y")
        long_text = "Добрый день! " + "Спасибо, что откликнулись на нашу вакансию. " * 75

        async def steps(c):
            refused = await c.call_tool("hh_message_batch_draft", {"negotiation_ids": NIDS, "text": long_text})
            fit = int(re.search(r"at most (\d+)", text_of(refused)).group(1))
            d = json.loads(text_of(await c.call_tool("hh_message_batch_draft",
                                                     {"negotiation_ids": NIDS[:fit], "text": long_text})))
            out = await c.call_tool("hh_message_batch_confirm", {"draft_id": d["draft_id"],
                                                                 "negotiation_ids": d["negotiation_ids"],
                                                                 "text": d["text"]})
            await asyncio.sleep(0)
            return fit, d, out
        fit, d, out = self.session(steps, trusted=frozenset(), telegram=channel)
        self.assertFalse(out.is_error, text_of(out))
        [shown] = [m["text"] for m in bot.method_calls("sendMessage")]
        self.assertEqual(recipients(shown), NIDS[:fit])
        self.assertIn(d["text"], shown)
        self.assertLessEqual(tg.utf16_len(shown), tg.TEXT_LIMIT - tg.STATUS_ROOM)
        self.assertEqual(json.loads(text_of(out))["sent"], NIDS[:fit])


class HermesShell(unittest.TestCase):
    """The Hermes plugin: the whole list and the text are longer than Hermes's approval card, so the plugin posts them
    to the chat as its own message and the card names the number that message ends with (the owner's decision of
    05.12, (г) of the plan). The person approves once; the approval holds only for the very list posted; a list too
    long for one message is cut to what it holds; a batch going on after a stop is drafted and posted again."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hh = FakeHH20()
        install(self, self.hh)
        self.hermes = FakeHermes(self.hh, Path(tmp.name))
        self.hermes.install(self)
        self.hermes.load()
        self.telegram()

    def state_file(self) -> Path:
        return Path(self.hermes.plugin_data_dir("hermes-recruiter")) / "state.sqlite"

    def draft(self, ids, text="Спасибо за отклик! Мы выбрали другого кандидата."):
        return self.hermes.call("hh_message_batch_draft", {"negotiation_ids": ids, "text": text})

    def confirm(self, d):
        return self.hermes.call("hh_message_batch_confirm", {"draft_id": d.get("draft_id", ""),
                                                             "negotiation_ids": d.get("negotiation_ids", []),
                                                             "text": d.get("text", "")})

    def test_the_person_approves_the_batch_once_and_saw_every_recipient(self):
        d = self.draft(NIDS[:2])
        self.assertTrue(d.get("preview_posted"), d)
        self.assertEqual(len(self.hermes.posted), 1)
        shown = self.hermes.posted[0]
        self.assertEqual(recipients(shown), NIDS[:2])
        self.assertIn(d["text"], shown)
        out = self.confirm(d)
        self.assertEqual(out.get("sent"), NIDS[:2], out)
        self.assertEqual(len(self.hermes.asked), 1)
        self.assertIn(shown.rsplit("\n", 1)[-1], self.hermes.asked[0])          # «Пакет …, черновик …»
        self.assertIn("2 кандидатам", self.hermes.asked[0])
        self.assertEqual(self.hh.delivered(), 2)

    def test_a_batch_with_nothing_left_is_refused_before_anyone_is_asked(self):
        first = self.draft(NIDS[:2])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[1]]}/messages")] = TOO_MANY
        self.assertEqual(self.confirm(first).get("sent"), NIDS[:1])
        twin = self.hermes.call("hh_message_batch_draft", {"negotiation_ids": NIDS[:2], "text": first["text"],
                                                           "operation": first["operation"]})
        self.assertEqual(self.confirm(twin).get("sent"), NIDS[1:2])
        for d in (first, twin):                         # the first is still fresh, but its batch is all sent
            self.assertIn("blocked", self.confirm(d))
        self.assertEqual(len(self.hermes.asked), 2)
        self.assertEqual(self.hh.delivered(), 2)

    def test_a_batch_that_goes_on_after_a_stop_is_posted_and_approved_again(self):
        """Confirming the same draft after a stop would send to another list than the one posted: blocked before
        anyone is asked; a new draft of the same operation posts the list as it stands."""
        d = self.draft(NIDS[:3])
        self.hh.lose_answer.add(CHAT[NIDS[0]])           # the first may be delivered: it waits for a check
        self.assertEqual(self.confirm(d).get("needs_check"), NIDS[:1])
        self.hh.lose_answer.clear()
        asked = len(self.hermes.asked)
        self.assertIn("same operation", self.confirm(d).get("blocked", ""))
        self.assertEqual(len(self.hermes.asked), asked)
        again = self.hermes.call("hh_message_batch_draft", {"negotiation_ids": NIDS[:3], "text": d["text"],
                                                            "operation": d["operation"]})
        self.assertIn("Ждут ручной сверки в hh: 1", self.hermes.posted[-1])
        self.assertEqual(recipients(self.hermes.posted[-1]), NIDS[1:3])
        self.assertEqual(self.confirm(again).get("sent"), NIDS[1:3])

    def test_hermes_on_this_computer_does_not_take_batches(self):
        self.hermes.policy_source, self.hermes.session_env = "cli", {}
        out = self.draft(NIDS[:1])
        self.assertIn("not confirmed in Hermes on this computer", out.get("error", ""))
        self.assertIn("hh_message_draft", out["error"])
        self.assertEqual(self.hh.writes, [])

    def test_the_approval_holds_only_for_the_list_the_person_saw(self):
        """A confirmation spends the check code of the post (06.12: one post, one card), so after each blocked or
        unanswered try the list is posted again by a new draft of the same operation."""
        d = self.draft(NIDS[:2])
        db = sqlite3.connect(self.state_file())
        self.addCleanup(db.close)

        def flip(status):
            with db:
                db.execute("UPDATE batch_items SET status = ? WHERE negotiation = ?", (status, NIDS[0]))

        def again():
            return self.hermes.call("hh_message_batch_draft", {"negotiation_ids": NIDS[:2], "text": d["text"],
                                                               "operation": d["operation"]})
        flip("unknown")                       # another confirmation is sending to the first one now
        self.assertIn("same operation", self.confirm(d).get("blocked", ""))     # not the list posted: nobody asked
        self.assertEqual(self.hermes.asked, [])
        flip("pending")                       # hh refused it (429): the list is the one posted again
        d = again()

        def person(message):
            flip("unknown")                   # …and it changes while the person reads the question
            return "once"
        self.hermes.human = person
        out = self.confirm(d)
        self.assertIn("did not get a person's approval", out.get("error", ""))
        self.assertEqual(self.hh.chat_writes(), [])
        flip("pending")
        self.hermes.human = "once"
        d = again()
        self.assertEqual(self.confirm(d).get("sent"), NIDS[:2])          # the list posted, approved and sent

    def test_yolo_sends_nothing(self):
        d = self.draft(NIDS[:2])
        self.hermes.yolo = True
        out = self.confirm(d)
        self.assertIn("did not get a person's approval", out.get("error", ""))
        self.assertEqual(self.hh.chat_writes(), [])

    def test_a_refusal_sends_nothing(self):
        d = self.draft(NIDS[:2])
        self.hermes.human = "deny"
        self.assertIn("blocked", self.confirm(d))
        self.assertEqual(self.hh.chat_writes(), [])

    def telegram(self):
        self.hermes.policy_source = ""
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "111"}
        self.hermes.settings["allowed_user_ids"] = ["telegram:111"]

    def test_in_telegram_twenty_go_in_one_message_and_a_longer_list_is_cut_to_what_it_holds(self):
        d = self.draft(NIDS)
        self.assertEqual(recipients(self.hermes.posted[-1]), NIDS)
        self.assertLessEqual(display.units(self.hermes.posted[-1]), display.MESSAGE_BUDGET["telegram"])
        self.assertEqual(self.confirm(d).get("sent"), NIDS)
        self.assertLessEqual(display.units(self.hermes.asked[-1]), display.PLATFORM_BUDGET["telegram"])
        posted = len(self.hermes.posted)
        out = self.draft(NIDS, text="Спасибо за отклик! " * 195)        # a long text leaves room for a few
        fit = int(re.search(r"at most (\d+)", out.get("error", "")).group(1))
        self.assertLess(fit, 20)
        self.assertEqual(len(self.hermes.posted), posted)               # nothing posted, nothing drafted
        d = self.draft(NIDS[:fit], text="Спасибо за отклик! " * 195)
        self.assertLessEqual(display.units(self.hermes.posted[-1]), display.MESSAGE_BUDGET["telegram"])


if __name__ == "__main__":
    unittest.main()
