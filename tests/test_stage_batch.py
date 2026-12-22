"""Batch stage changes, with or without one message: «move these 20 to Отказ and send them a polite refusal».

Requirements (plan v0.3.1, design agreed with Codex on 06.12):
- One draft holds up to 20 responses, one stage action of hh and, optionally, one text; one approval of the human
  runs it. The preview shows the hh account, the exact number, each response (name, vacancy, id, its stage now),
  the stage they go to, the text once, and that the candidates will see the change (and get the message).
- The action must be one hh offers for each response now, without required arguments; with a text the chat must be
  open, as for a batch of messages. Otherwise the draft is refused and names the response.
- For each response the stage goes first and the message after it, and only once hh changed the stage (204) or the
  response is on the stage the action leads to: a candidate never gets the refusal while left on «Отклик».
- A response already on that stage is not changed again ("already", apart from "changed"); a response that moved to
  another stage since the preview is not touched and stops the batch.
- No clear answer to the stage change: the response is read again — on the target stage, the batch goes on to the
  message; otherwise it stops there and does not send a second request now; going on later reads the stage first.
- hh refusing the stage change (429, wrong_state) stops the batch; that response gets no message.
- A message refused after the stage changed (429, in_a_row_limit) stops the batch and keeps the stage: going on
  sends only the message, without a second stage change, and the preview says so. A message without a clear answer
  waits for a check and is never sent again by the batch, as in a batch of messages.
- Acceptance: stage + message to 20, hh refuses the 8th message (429) → going on sends the other 13; every response
  has one stage change and one message.
- A batch goes on only with its own action and text, under the account that started it; a stage batch and a batch
  of messages do not continue each other. A response that got the same text from another batch is left out before
  its stage is changed.
No network: the fake hh of tests/_fakehh.py with 20 synthetic responses.
"""
import asyncio
import json
import sqlite3
import unittest
import uuid

from mcp.client import Client
from mcp.types import ElicitResult, Implementation

from recruiter.core.confirm import TTL_SECONDS
from recruiter.core.state import MIGRATIONS, State
from recruiter.mcp import server as S
from recruiter.service import RecruiterService, Refused, text_digest
from tests.test_batch import CHAT, NIDS, TEXT, TOO_MANY, Asked, Base, FakeHH20, recipients, run, text_of

DISCARD = "discard_by_employer"
IN_A_ROW = (403, {"request_id": "req-403", "errors": [{"type": "negotiations", "value": "in_a_row_limit"}]})
WRONG_STATE = (403, {"request_id": "req-403", "errors": [{"type": "negotiations", "value": "wrong_state"}]})


class StageHH(FakeHH20):
    """The fake hh with hands for a stage change whose answer is lost after hh did it, or before hh saw it."""

    def __init__(self):
        super().__init__()
        self.lose_put: set[str] = set()      # hh changes the stage, the answer never arrives
        self.drop_put: set[str] = set()      # the request never reaches hh: no answer, nothing changed
        self.beaten: set[str] = set()        # another recruiter moved it there just before: hh answers 409

    def run_action(self, action_id, nid):
        if nid in self.drop_put:
            self.drop_put.discard(nid)
            raise TimeoutError("no answer")
        if nid in self.beaten:
            self.beaten.discard(nid)
            super().run_action(action_id, nid)
            return 409, {"request_id": "req-409", "errors": [{"type": "negotiations", "value": "wrong_state"}]}
        status, body = super().run_action(action_id, nid)
        if nid in self.lose_put:
            self.lose_put.discard(nid)
            raise TimeoutError("the answer was lost")
        return status, body

    def stage_of(self, nid: str) -> str:
        return self.negotiations[nid]["employer_state"]["id"]

    def puts(self, nid: str) -> list:
        return [w for w in self.writes if w[0] == "PUT" and w[1].endswith(f"/{nid}")]


class SBase(Base):
    HH = StageHH

    def sdraft(self, ids=None, action=DISCARD, text=TEXT, **kwargs) -> dict:
        return run(self.svc.stage_batch_draft(NIDS if ids is None else ids, action, text, **kwargs))

    def sconfirm(self, d: dict, human=None) -> dict:
        return run(self.svc.stage_batch_confirm(d["draft_id"], d["negotiation_ids"], d["action"], d["text"],
                                                human or self.human))

    def status(self, operation: str) -> dict[str, str]:
        return {r["negotiation"]: r["status"] for r in self.state.batch_items(operation)}

    def assert_stage_then_message(self, nid: str, puts: int = 1):
        """`puts` stage requests (one, unless hh refused one), the stage changed, one message delivered, and no
        attempt at the message before the stage request. Refused requests are in the fake's writes too."""
        writes = [w[1] for w in self.hh.writes]
        put_at = [i for i, p in enumerate(writes) if p == f"/negotiations/{DISCARD}/{nid}"]
        post_at = [i for i, p in enumerate(writes) if p == f"/common/chats/{CHAT[nid]}/messages"]
        self.assertEqual(len(put_at), puts, nid)
        self.assertTrue(post_at and min(post_at) > min(put_at), nid)
        self.assertEqual(self.hh.stage_of(nid), DISCARD)
        self.assertEqual([m["text"] for m in self.hh.messages_of(nid)], [TEXT])


class StageDraft(SBase):
    def test_the_draft_changes_nothing_and_shows_each_response_its_stage_the_target_and_the_text(self):
        d = self.sdraft(NIDS[:3])
        self.assertEqual(self.hh.writes, [])
        p = d["preview"]
        self.assertEqual(recipients(p), NIDS[:3])
        self.assertIn("3 откликов", p)
        self.assertIn("«Отказано»", p)                       # where they go
        self.assertEqual(p.count("сейчас «Отклик»"), 3)        # where each is now
        self.assertEqual(p.count(TEXT), 1)
        self.assertIn("увидят смену стадии и получат это сообщение", p)
        self.assertIn("аккаунт hh: ООО «Пример Логистик», менеджер Тестова Вера", p)
        self.assertEqual(d["action"], DISCARD)
        self.assertEqual(d["count"], 3)

    def test_a_stage_change_without_a_text_promises_no_message(self):
        d = self.sdraft(NIDS[:2], text="")
        self.assertIn("увидят смену стадии", d["preview"])
        self.assertNotIn("сообщени", d["preview"])
        self.assertEqual(d["text"], "")

    def test_an_action_hh_does_not_offer_now_is_refused_and_named(self):
        for a in self.hh.negotiations[NIDS[1]]["actions"]:
            if a["id"] == DISCARD:
                a["enabled"] = False
        with self.assertRaises(Refused) as cm:
            self.sdraft(NIDS[:3])
        self.assertIn(NIDS[1], str(cm.exception))
        self.assertNotIn(NIDS[0], str(cm.exception))

    def test_an_action_that_needs_arguments_is_refused(self):
        with self.assertRaises(Refused) as cm:
            self.sdraft(NIDS[:1], action="offer")
        self.assertIn("message", str(cm.exception))

    def test_a_closed_chat_matters_only_when_a_text_goes_with_the_stage(self):
        self.hh.negotiations[NIDS[0]]["chat_id"] = None
        with self.assertRaises(Refused) as cm:
            self.sdraft(NIDS[:2])
        self.assertIn(NIDS[0], str(cm.exception))
        self.assertEqual(self.sdraft(NIDS[:2], text="")["count"], 2)

    def test_more_than_twenty_an_empty_list_or_no_action_is_refused(self):
        for args in ((NIDS + ["5099"], DISCARD), ([], DISCARD), (NIDS[:2], "")):
            with self.assertRaises(Refused):
                run(self.svc.stage_batch_draft(args[0], args[1], TEXT))
        self.assertEqual(self.hh.writes, [])

    def test_the_journal_keeps_the_action_and_the_stage_each_response_goes_to(self):
        d = self.sdraft(NIDS[:2])
        rows = self.state.batch_items(d["operation"])
        self.assertEqual([(r["action"], r["to_state"], r["status"]) for r in rows], [(DISCARD, DISCARD, "pending")] * 2)


class StageSending(SBase):
    def test_one_approval_changes_each_stage_and_then_sends_the_text_once(self):
        d = self.sdraft(NIDS[:3])
        out = self.sconfirm(d)
        self.assertEqual(out["stage_changed"], NIDS[:3])
        self.assertEqual(out["sent"], NIDS[:3])
        self.assertEqual(len(self.human.previews), 1)
        for nid in NIDS[:3]:
            self.assert_stage_then_message(nid)
        self.assertEqual(set(self.status(d["operation"]).values()), {"sent"})

    def test_a_stage_change_without_a_text_sends_no_message(self):
        d = self.sdraft(NIDS[:3], text="")
        out = self.sconfirm(d)
        self.assertEqual(out["stage_changed"], NIDS[:3])
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual([self.hh.stage_of(n) for n in NIDS[:3]], [DISCARD] * 3)
        self.assertIn("nothing of this draft is left", out["next"])

    def test_a_response_already_on_the_target_stage_is_not_changed_again_and_still_gets_the_text(self):
        d = self.sdraft(NIDS[:2])
        self.hh.negotiations[NIDS[0]]["employer_state"] = {"id": DISCARD, "name": "Отказано"}   # done by hand
        out = self.sconfirm(d)
        self.assertEqual(out["stage_already"], NIDS[:1])
        self.assertEqual(out["stage_changed"], NIDS[1:2])
        self.assertEqual(self.hh.puts(NIDS[0]), [])
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[0])], [TEXT])

    def test_a_response_moved_to_another_stage_since_the_preview_is_not_touched_and_stops_the_batch(self):
        d = self.sdraft(NIDS[:3])
        self.hh.negotiations[NIDS[1]]["employer_state"] = {"id": "consider", "name": "Подумать"}
        out = self.sconfirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[1])
        self.assertIn("consider", out["stopped"]["reason"])
        self.assertEqual(self.hh.puts(NIDS[1]), [])
        self.assertEqual(self.hh.messages_of(NIDS[1]), [])
        self.assertEqual(self.hh.puts(NIDS[2]), [])               # stopped: the rest waits
        self.assertEqual(out["remaining"], NIDS[1:3])

    def test_an_action_that_now_leads_to_another_stage_than_the_preview_showed_is_not_run(self):
        d = self.sdraft(NIDS[:2])
        for a in self.hh.negotiations[NIDS[0]]["actions"]:
            if a["id"] == DISCARD:
                a["resulting_employer_state"] = {"id": "consider", "name": "Подумать"}
        out = self.sconfirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[0])
        self.assertEqual(self.hh.writes, [])

    def test_a_stage_found_by_reading_back_is_not_reported_as_changed_by_the_batch(self):
        """Codex, review 06.12 (4): only hh's 204 says the batch changed it; a response found on the stage after an
        unclear answer (here another recruiter got there first, hh answered 409) is «already» on it."""
        d = self.sdraft(NIDS[:2])
        self.hh.beaten.add(NIDS[0])
        out = self.sconfirm(d)
        self.assertEqual(out["stage_already"], NIDS[:1])
        self.assertEqual(out["stage_changed"], NIDS[1:2])
        row = next(r for r in self.state.batch_items(d["operation"]) if r["negotiation"] == NIDS[0])
        self.assertEqual(row["stage"], "already")
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[0])], [TEXT])

    def test_a_run_approved_before_another_did_the_response_does_not_change_it_again(self):
        """Codex, review 06.12 (3): two drafts of one batch; while the person answers the second, the first changes
        the stage and the recruiter moves the response back by hand. The second run leaves it as the person put it."""
        first = self.sdraft(NIDS[:2], text="")
        second = self.sdraft(NIDS[:2], text="", operation=first["operation"])

        async def meanwhile(draft, preview):
            await self.svc.stage_batch_confirm(first["draft_id"], first["negotiation_ids"], DISCARD, "", Asked())
            self.hh.negotiations[NIDS[0]]["employer_state"] = {"id": "response", "name": "Отклик"}   # back, by hand
            return True
        run(self.svc.stage_batch_confirm(second["draft_id"], second["negotiation_ids"], DISCARD, "", meanwhile))
        self.assertEqual(len(self.hh.puts(NIDS[0])), 1)
        self.assertEqual(self.hh.stage_of(NIDS[0]), "response")

    def test_a_refused_stage_change_stops_the_batch_and_that_response_gets_no_message(self):
        d = self.sdraft(NIDS[:3])
        for answer in (TOO_MANY, WRONG_STATE):
            self.hh.fail_next[("PUT", rf"/negotiations/{DISCARD}/{NIDS[1]}")] = answer
            out = self.sconfirm(d)
            self.assertEqual(out["stopped"]["negotiation_id"], NIDS[1])
            self.assertEqual(self.hh.messages_of(NIDS[1]), [])
            self.assertEqual(self.status(d["operation"])[NIDS[1]], "pending")
        out = self.sconfirm(d)                                       # hh takes it now
        self.assertEqual(out["sent"], NIDS[1:3])
        self.assert_stage_then_message(NIDS[0])
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[1])], [TEXT])

    def test_a_lost_answer_to_a_stage_change_hh_made_is_read_back_and_the_message_follows(self):
        d = self.sdraft(NIDS[:3])
        self.hh.lose_put.add(NIDS[1])
        out = self.sconfirm(d)
        self.assertIsNone(out["stopped"])
        self.assertEqual(out["sent"], NIDS[:3])
        for nid in NIDS[:3]:
            self.assert_stage_then_message(nid)

    def test_a_lost_stage_change_stops_without_a_second_request_and_going_on_reads_the_stage_first(self):
        d = self.sdraft(NIDS[:3])
        self.hh.drop_put.add(NIDS[1])
        out = self.sconfirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[1])
        self.assertEqual(len(self.hh.puts(NIDS[1])), 1)            # no second request in the same run
        self.assertEqual(self.hh.messages_of(NIDS[1]), [])
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "pending")
        self.assertEqual(self.sconfirm(d)["sent"], NIDS[1:3])       # a new approval: the stage, then the message
        self.assertEqual(len(self.hh.puts(NIDS[1])), 2)
        self.assertEqual([m["text"] for m in self.hh.messages_of(NIDS[1])], [TEXT])

    def test_a_refused_message_keeps_the_stage_and_going_on_sends_only_the_message(self):
        d = self.sdraft(NIDS[:3])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[1]]}/messages")] = IN_A_ROW
        out = self.sconfirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[1])
        self.assertIn("in_a_row_limit", out["stopped"]["reason"])
        self.assertEqual(self.hh.stage_of(NIDS[1]), DISCARD)
        self.assertEqual(self.status(d["operation"])[NIDS[1]], "staged")
        out = self.sconfirm(d)
        self.assertIn(f"отклик {NIDS[1]}, стадия уже сменена", self.human.previews[-1])
        self.assertEqual(out["sent"], NIDS[1:3])
        self.assertEqual(out["stage_changed"], NIDS[2:3])
        for nid in NIDS[:3]:
            self.assert_stage_then_message(nid)

    def test_a_staged_response_moved_again_before_its_message_gets_none(self):
        d = self.sdraft(NIDS[:2])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[0]]}/messages")] = TOO_MANY
        self.sconfirm(d)
        self.hh.negotiations[NIDS[0]]["employer_state"] = {"id": "consider", "name": "Подумать"}   # moved by hand
        out = self.sconfirm(d)
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[0])
        self.assertEqual(self.hh.messages_of(NIDS[0]), [])
        with self.assertRaises(Refused) as cm:                     # a new draft of the batch names it too
            self.sdraft(NIDS[:2], operation=d["operation"])
        self.assertIn(NIDS[0], str(cm.exception))

    def test_a_response_another_batch_sends_the_text_to_while_the_human_answers_keeps_its_stage(self):
        d = self.sdraft(NIDS[:2])

        async def meanwhile(draft, preview):          # another batch sends the same text to the first one now
            other = await self.svc.message_batch_draft(NIDS[:1], TEXT)
            await self.svc.message_batch_confirm(other["draft_id"], other["negotiation_ids"], other["text"],
                                                 Asked())
            return True
        self.sconfirm(d, meanwhile)
        self.assertEqual(self.hh.puts(NIDS[0]), [])
        self.assertEqual(len(self.hh.messages_of(NIDS[0])), 1)
        self.assert_stage_then_message(NIDS[1])

    def test_a_message_without_a_clear_answer_waits_for_a_check_and_is_never_sent_again(self):
        d = self.sdraft(NIDS[:3])
        self.hh.lose_answer.add(CHAT[NIDS[1]])
        out = self.sconfirm(d)
        self.assertEqual(out["needs_check"], NIDS[1:2])
        self.hh.lose_answer.clear()
        again = self.sdraft(NIDS[:3], operation=d["operation"])
        self.assertEqual(recipients(again["preview"]), NIDS[2:3])
        self.sconfirm(again)
        self.assertEqual(len(self.hh.puts(NIDS[1])), 1)
        self.assertEqual(len(self.hh.messages_of(NIDS[1])), 1)
        for nid in (NIDS[0], NIDS[2]):
            self.assert_stage_then_message(nid)

    def test_a_response_that_got_the_text_singly_is_left_out_with_the_way_to_move_it(self):
        one = run(self.svc.message_draft(NIDS[0], TEXT))
        run(self.svc.message_confirm(one["draft_id"], NIDS[0], TEXT, self.human))
        d = run(self.svc.stage_batch_draft(NIDS[:2], DISCARD, TEXT))
        self.assertEqual((d["negotiation_ids"], [x["negotiation_id"] for x in d["left_out"]]), (NIDS[1:2], NIDS[:1]))
        self.assertIn("without a text", d["left_out"][0]["why"])
        alone = run(self.svc.stage_batch_draft(NIDS[:1], DISCARD, ""))       # what it was told to do works
        self.assertEqual(alone["negotiation_ids"], NIDS[:1])

    def test_acceptance_429_on_the_8th_message_of_20_then_going_on_sends_the_other_13_once(self):
        d = self.sdraft()
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[7]]}/messages")] = TOO_MANY
        out = self.sconfirm(d)
        self.assertEqual(out["sent"], NIDS[:7])
        self.assertEqual(out["stopped"]["negotiation_id"], NIDS[7])
        self.assertEqual(out["remaining"], NIDS[7:])
        out = self.sconfirm(d)
        self.assertEqual(out["sent"], NIDS[7:])
        self.assertEqual(out["stage_changed"], NIDS[8:])
        for nid in NIDS:
            self.assert_stage_then_message(nid)

    def test_after_the_draft_expired_a_new_draft_of_the_operation_holds_only_the_rest(self):
        d = self.sdraft(NIDS[:4])
        self.hh.fail_next[("POST", rf"/common/chats/{CHAT[NIDS[1]]}/messages")] = TOO_MANY
        self.sconfirm(d)
        self.clock.now += TTL_SECONDS + 1
        again = self.sdraft(NIDS[:4], operation=d["operation"])
        self.assertEqual(recipients(again["preview"]), NIDS[1:4])
        self.assertIn(f"отклик {NIDS[1]}, стадия уже сменена", again["preview"])
        self.assertIn("Уже сделано в этом пакете: 1.", again["preview"])
        self.assertEqual(self.sconfirm(again)["sent"], NIDS[1:4])
        for nid in NIDS[:4]:
            self.assert_stage_then_message(nid)

    def test_a_batch_goes_on_only_with_its_own_action_and_text_and_kind(self):
        """…and the refusal tells the model how to go on: the batch's action, or the tool of its kind."""
        stages = self.sdraft(NIDS[:2])
        messages = run(self.svc.message_batch_draft(NIDS[2:4], TEXT))
        for call, says in (
                (lambda: self.sdraft(NIDS[:2], action="consider", operation=stages["operation"]), DISCARD),
                (lambda: self.sdraft(NIDS[:2], text="Другой текст", operation=stages["operation"]), "text"),
                (lambda: self.sdraft(NIDS[2:4], operation=messages["operation"]), "hh_message_batch_draft"),
                (lambda: run(self.svc.message_batch_draft(NIDS[:2], TEXT, operation=stages["operation"])),
                 "hh_stage_batch_draft")):
            with self.assertRaises(Refused) as cm:
                call()
            self.assertIn(says, str(cm.exception))
        self.assertEqual(self.hh.writes, [])

    def test_a_response_that_got_the_text_from_another_batch_is_left_out_before_its_stage_changes(self):
        first = run(self.svc.message_batch_draft(NIDS[:1], TEXT))
        run(self.svc.message_batch_confirm(first["draft_id"], first["negotiation_ids"], first["text"], self.human))
        d = self.sdraft(NIDS[:2])
        self.assertEqual([x["negotiation_id"] for x in d["left_out"]], NIDS[:1])
        self.assertEqual(recipients(d["preview"]), NIDS[1:2])
        self.sconfirm(d)
        self.assertEqual(self.hh.puts(NIDS[0]), [])
        self.assertEqual(len(self.hh.messages_of(NIDS[0])), 1)

    def test_another_account_signed_in_while_the_human_answers_stops_before_any_change(self):
        d = self.sdraft(NIDS[:2])

        async def switch(draft, preview):
            self.hh.me = json.loads(json.dumps(self.hh.me))
            self.hh.me["employer"]["manager_id"] = "800002"
            return True
        out = self.sconfirm(d, switch)
        self.assertIsNotNone(out["stopped"])
        self.assertEqual(self.hh.writes, [])


class StageMcp(SBase):
    """The MCP server: the human approves the whole stage batch once in the client's form."""

    def session(self, steps, callback):
        async def go():
            async with Client(S.build_server(self.svc, confirm_clients=frozenset({"test-client"})),
                              client_info=Implementation(name="test-client", version="1.0"), mode="auto",
                              elicitation_callback=callback) as c:
                return await steps(c)
        return run(go())

    def test_the_human_approves_the_stage_batch_in_the_client_and_saw_every_response_and_the_target(self):
        asked = []

        async def accept(context, params):
            asked.append(params.message)
            await asyncio.sleep(0)
            return ElicitResult(action="accept", content={"send": True})

        async def steps(c):
            d = json.loads(text_of(await c.call_tool("hh_stage_batch_draft", {
                "negotiation_ids": NIDS[:3], "action": DISCARD, "text": TEXT})))
            out = await c.call_tool("hh_stage_batch_confirm", {"draft_id": d["draft_id"], "action": d["action"],
                                                               "negotiation_ids": d["negotiation_ids"], "text": d["text"]})
            return d, json.loads(text_of(out))
        d, out = self.session(steps, accept)
        self.assertEqual(len(asked), 1)
        self.assertEqual(recipients(asked[0]), NIDS[:3])
        self.assertIn("«Отказано»", asked[0])
        self.assertEqual(out["sent"], NIDS[:3])
        for nid in NIDS[:3]:
            self.assert_stage_then_message(nid)

    def test_a_declined_stage_batch_changes_nothing(self):
        async def decline(context, params):
            return ElicitResult(action="decline")

        async def steps(c):
            d = json.loads(text_of(await c.call_tool("hh_stage_batch_draft", {
                "negotiation_ids": NIDS[:2], "action": DISCARD})))
            return await c.call_tool("hh_stage_batch_confirm", {"draft_id": d["draft_id"], "action": d["action"],
                                                                "negotiation_ids": d["negotiation_ids"], "text": ""})
        out = self.session(steps, decline)
        self.assertTrue(out.is_error)
        self.assertEqual(self.hh.writes, [])


class OldJournal(SBase):
    """A journal of schema 7 — a batch of messages under way — opens under the current schema with every pair as it
    was, in the same order: what was sent or waits for a check is still never sent again, and the batch goes on."""

    def test_a_batch_of_schema_7_keeps_its_pairs_and_goes_on(self):
        path, op = self.home / "old.sqlite", str(uuid.uuid4())
        con = sqlite3.connect(path)
        for version in range(1, 8):
            for statement in MIGRATIONS[version]:
                con.execute(statement)
        con.execute("PRAGMA user_version = 7")
        con.executemany(
            "INSERT INTO batch_items (operation, negotiation, employer, manager, text_digest, status, error, created_at, "
            "updated_at) VALUES (?, ?, '900001', '800001', ?, ?, ?, ?, ?)",
            [(op, NIDS[2], text_digest(TEXT), "sent", None, self.clock.now, self.clock.now),
             (op, NIDS[0], text_digest(TEXT), "unknown", "TimeoutError", self.clock.now, self.clock.now),
             (op, NIDS[1], text_digest(TEXT), "pending", None, self.clock.now, self.clock.now)])
        con.commit()
        con.close()
        state = State(path)
        self.addCleanup(state.close)
        self.assertEqual(state.version, 9)
        rows = state.batch_items(op)
        self.assertEqual([(r["negotiation"], r["status"], r["action"], r["checked"]) for r in rows],
                         [(NIDS[2], "sent", "", None), (NIDS[0], "unknown", "", None), (NIDS[1], "pending", "", None)])
        svc = RecruiterService(self.cfg, state=state, session="session-A", clock=self.clock)
        d = run(svc.message_batch_draft(NIDS[:3], TEXT, operation=op))
        self.assertEqual(d["negotiation_ids"], NIDS[1:2])
        self.assertEqual(d["needs_check"], NIDS[:1])
        out = run(svc.message_batch_confirm(d["draft_id"], d["negotiation_ids"], d["text"], self.human))
        self.assertEqual(out["sent"], NIDS[1:2])
        self.assertEqual(self.hh.messages_of(NIDS[0]) + self.hh.messages_of(NIDS[2]), [])


if __name__ == "__main__":
    unittest.main()
