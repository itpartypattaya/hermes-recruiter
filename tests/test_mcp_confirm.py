"""MCP: a confirmation is a question the server itself asks the human, not a tool call the model makes.

`destructiveHint` is only a hint, and in YOLO / Full Access modes a client runs `*_confirm` without asking.
Requirement (v0.1): `*_confirm` executes the action only after the human accepted an elicitation the server
sent through the client (`elicitation/create`, form mode) with the preview of the action, and only for clients
the owner enabled explicitly (`RECRUITER_MCP_CONFIRM_CLIENTS`, optionally pinned to a version). Decline, cancel,
an unticked box, an answer that comes after the draft expired — nothing is sent. A client that cannot elicit or is not enabled gets
a refusal that names it, so the owner knows what to check. The answer of the model never counts: only the
answer of the client's interface to the server's own request.
Also: two simultaneous confirmations of one draft send one message; hh answering 409 to a repeated idempotency
key counts as sent. Fake MCP clients check the server's reactions; a real click in each client is a manual check.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from mcp.client import Client
from mcp.types import ElicitResult, Implementation

from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS
from recruiter.core.state import State
from recruiter.mcp import server as S
from recruiter.service import RecruiterService
from tests._fakehh import FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день! Приглашаем на звонок завтра в 11:00."


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class Base(unittest.TestCase):
    trusted = frozenset({"test-client"})

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = [1_800_000_000.0]
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, home), state=self.state,
                                        clock=lambda: self.now[0])
        self.asked: list[str] = []

    def server(self, trusted=None):
        return S.build_server(self.service, confirm_clients=self.trusted if trusted is None else trusted)

    def answer(self, action, content=None, late_by=0.0):
        async def callback(context, params):
            self.asked.append(params.message)
            self.now[0] += late_by            # the human answers this much later
            return ElicitResult(action=action, content=content)
        return callback

    def flow(self, callback, *, trusted=None, name="test-client", version="1.0", stage=False, mode="auto"):
        async def go():
            kwargs = {"client_info": Implementation(name=name, version=version), "mode": mode}
            if callback is not None:
                kwargs["elicitation_callback"] = callback
            async with Client(self.server(trusted), **kwargs) as client:
                if stage:
                    d = json.loads(text_of(await client.call_tool(
                        "hh_stage_draft", {"negotiation_id": "4000000001", "action": "discard_by_employer"})))
                    return await client.call_tool("hh_stage_confirm", {
                        "draft_id": d["draft_id"], "negotiation_id": "4000000001", "action": "discard_by_employer"})
                d = json.loads(text_of(await client.call_tool(
                    "hh_message_draft", {"negotiation_id": "4000000001", "text": TEXT})))
                return await client.call_tool("hh_message_confirm", {
                    "draft_id": d["draft_id"], "negotiation_id": "4000000001", "text": TEXT})
        return asyncio.run(go())

    def assert_nothing_sent(self):
        self.assertEqual(self.hh.writes, [])


class HumanAnswers(Base):
    def test_accepted_with_the_box_ticked_is_sent_and_the_human_saw_what(self):
        result = self.flow(self.answer("accept", {"send": True}))
        self.assertFalse(result.is_error, text_of(result))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        self.assertEqual(len(self.asked), 1)
        for part in (TEXT, "Примеров Алексей", "Менеджер по продажам ПО для ресторанов"):
            self.assertIn(part, self.asked[0])

    def test_accepted_without_the_box_is_not_sent(self):
        """A client that auto-accepts with default values must not send anything."""
        result = self.flow(self.answer("accept", {"send": False}))
        self.assertTrue(result.is_error)
        self.assert_nothing_sent()

    def test_declined_is_not_sent(self):
        result = self.flow(self.answer("decline"))
        self.assertTrue(result.is_error)
        self.assertIn("not sent", text_of(result).lower())
        self.assert_nothing_sent()

    def test_cancelled_is_not_sent(self):
        self.assertTrue(self.flow(self.answer("cancel")).is_error)
        self.assert_nothing_sent()

    def test_an_answer_after_the_draft_expired_is_not_sent(self):
        result = self.flow(self.answer("accept", {"send": True}, late_by=TTL_SECONDS + 1))
        self.assertTrue(result.is_error)
        self.assertIn("older than", text_of(result))
        self.assert_nothing_sent()

    def test_stage_change_waits_for_the_human_too(self):
        no = self.flow(self.answer("decline"), stage=True)
        self.assertTrue(no.is_error)
        self.assert_nothing_sent()
        yes = self.flow(self.answer("accept", {"send": True}), stage=True)
        self.assertFalse(yes.is_error, text_of(yes))
        self.assertEqual([(m, p) for m, p, _ in self.hh.writes], [("PUT", "/negotiations/discard_by_employer/4000000001")])
        self.assertIn("Отказ", self.asked[-1])


class OlderProtocol(Base):
    """Clients on protocol <= 2025-11-25 get a standalone elicitation/create in the middle of the call."""

    def test_accept_and_decline_over_the_older_protocol(self):
        no = self.flow(self.answer("decline"), mode="legacy")
        self.assertTrue(no.is_error)
        self.assert_nothing_sent()
        yes = self.flow(self.answer("accept", {"send": True}), mode="legacy")
        self.assertFalse(yes.is_error, text_of(yes))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], [TEXT])
        self.assertEqual(len(self.asked), 2)

    def test_the_model_cannot_pass_the_answer_as_an_argument(self):
        async def schema():
            async with Client(self.server(), client_info=Implementation(name="test-client", version="1")) as c:
                tools = {t.name: t for t in (await c.list_tools()).tools}
                return {n: set(tools[n].input_schema["properties"]) for n in ("hh_message_confirm", "hh_stage_confirm")}
        props = asyncio.run(schema())
        self.assertEqual(props["hh_message_confirm"], {"draft_id", "negotiation_id", "text"})
        self.assertEqual(props["hh_stage_confirm"], {"draft_id", "negotiation_id", "action"})


class WhoMayConfirm(Base):
    def test_client_without_elicitation_cannot_write(self):
        result = self.flow(None)
        self.assertTrue(result.is_error)
        self.assertIn("cannot ask", text_of(result))
        self.assert_nothing_sent()

    def test_client_the_owner_did_not_enable_cannot_write_and_is_named(self):
        result = self.flow(self.answer("accept", {"send": True}), name="other-client", version="3.2")
        self.assertTrue(result.is_error)
        self.assertIn("other-client 3.2", text_of(result))
        self.assertIn("RECRUITER_MCP_CONFIRM_CLIENTS", text_of(result))
        self.assertEqual(self.asked, [])
        self.assert_nothing_sent()

    def test_nothing_enabled_means_read_only(self):
        result = self.flow(self.answer("accept", {"send": True}), trusted=frozenset())
        self.assertTrue(result.is_error)
        self.assert_nothing_sent()

    def test_version_pin_is_respected(self):
        pinned = frozenset({"test-client@2."})
        self.assertTrue(self.flow(self.answer("accept", {"send": True}), trusted=pinned, version="1.9").is_error)
        self.assert_nothing_sent()
        ok = self.flow(self.answer("accept", {"send": True}), trusted=pinned, version="2.4.1")
        self.assertFalse(ok.is_error, text_of(ok))


class DoubleConfirm(Base):
    def test_two_simultaneous_confirms_send_one_message(self):
        gate_open = asyncio.Event()

        async def approve(draft, preview):
            await gate_open.wait()
            return True

        async def go():
            d = await self.service.message_draft("4000000001", TEXT)
            first = asyncio.create_task(self.service.message_confirm(d["draft_id"], "4000000001", TEXT, approve))
            await asyncio.sleep(0)
            second = asyncio.create_task(self.service.message_confirm(d["draft_id"], "4000000001", TEXT, approve))
            await asyncio.sleep(0.05)
            gate_open.set()
            return await asyncio.gather(first, second, return_exceptions=True)

        results = asyncio.run(go())
        self.assertEqual(sum(1 for r in results if isinstance(r, dict) and r.get("sent")), 1, results)
        self.assertEqual(len(self.hh.chat_writes()), 1)

    def test_hh_409_on_a_repeated_key_counts_as_sent(self):
        async def yes(draft, preview):
            return True

        async def go():
            d = await self.service.message_draft("4000000001", TEXT)
            self.hh.fail_next[("POST", r"/common/chats/\d+/messages")] = (409, {"errors": [{"type": "conflict"}]})
            return await self.service.message_confirm(d["draft_id"], "4000000001", TEXT, yes), d

        out, d = asyncio.run(go())
        self.assertTrue(out["sent"])
        self.assertEqual(self.state.get_draft(d["draft_id"])["status"], "done")



class AccountSwitch(Base):
    def test_draft_of_another_employer_is_not_put_to_the_human(self):
        """The owner signed in to another employer between draft and confirm: nobody is asked, nothing is sent."""
        async def go():
            d = await self.service.message_draft("4000000001", TEXT)
            self.hh.me = {**self.hh.me, "employer": {**self.hh.me["employer"], "id": "900002"}}
            async with Client(self.server(), client_info=Implementation(name="test-client", version="1.0"),
                              elicitation_callback=self.answer("accept", {"send": True})) as client:
                return await client.call_tool("hh_message_confirm", {
                    "draft_id": d["draft_id"], "negotiation_id": "4000000001", "text": TEXT})

        result = asyncio.run(go())
        self.assertTrue(result.is_error)
        self.assertIn("another hh employer", text_of(result))
        self.assertEqual(self.asked, [])
        self.assert_nothing_sent()

    def test_draft_being_confirmed_is_not_put_to_the_human_a_second_time(self):
        """A second confirm of a draft whose first confirmation is still asking the human gets no second dialog."""
        async def go():
            d = await self.service.message_draft("4000000001", TEXT)
            self.assertTrue(self.state.move(d["draft_id"], "pending", "confirming"))   # the first one holds it
            async with Client(self.server(), client_info=Implementation(name="test-client", version="1.0"),
                              elicitation_callback=self.answer("accept", {"send": True})) as client:
                return await client.call_tool("hh_message_confirm", {
                    "draft_id": d["draft_id"], "negotiation_id": "4000000001", "text": TEXT})

        result = asyncio.run(go())
        self.assertTrue(result.is_error)
        self.assertIn("being confirmed", text_of(result))
        self.assertEqual(self.asked, [])
        self.assert_nothing_sent()

if __name__ == "__main__":
    unittest.main()
