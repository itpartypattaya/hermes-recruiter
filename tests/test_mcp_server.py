"""The MCP shell: which tools exist, how they are annotated, and that the stdio server really runs.

Requirements: every tool that changes anything on hh is a `*_confirm` tool marked `destructiveHint` and has a
read-only `*_draft` pair; there is no other way to write to hh. The resume PDF download says it writes locally
(not read-only, not destructive). The tools are wired to the same draft → confirm logic (a confirm with a
changed text is refused through MCP too). `hermes-recruiter mcp` speaks MCP over stdio from a clean data folder.
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.mcp.server import build_server
from recruiter.service import RecruiterService
from tests._fakehh import FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
READS = {"hh_vacancies", "hh_response_collections", "hh_responses", "hh_response", "hh_resume",
         "hh_dictionaries", "hh_message_draft", "hh_stage_draft", "hh_message_batch_draft", "recruiter_doctor",
         "recruiter_setup_guide",
         "recruiter_card", "recruiter_card_prepare", "recruiter_fit_prepare", "recruiter_pair_prepare",
         "recruiter_summary_prepare", "recruiter_score_queue", "recruiter_matrix", "recruiter_shortlist",
         "recruiter_cv_prepare", "recruiter_verify_companies", "recruiter_reference_request",
         "recruiter_references", "sj_vacancies", "sj_responses", "sj_resume", "hh_vacancy_check",
         "hh_vacancy_publications", "hh_vacancy_save_draft", "hh_vacancy_publish_draft", "hh_stage_batch_draft",
         "hh_batch_check_draft", "hh_vacancy_publish_check_draft"}
# write nothing a candidate sees: a PDF, a criteria card, the kept score of a response, a client version file
LOCAL_WRITES = {"hh_resume_pdf", "recruiter_card_save", "recruiter_submit", "recruiter_cv_submit", "recruiter_cv_clean",
                "recruiter_reference_consent", "recruiter_reference_note", "recruiter_reference_delete",
                # marks after a check by hand: local, each approved by the human
                "hh_batch_check_confirm", "hh_vacancy_publish_check_confirm"}
WRITES = {"hh_message_confirm", "hh_stage_confirm", "hh_message_batch_confirm", "hh_vacancy_save_confirm",
          "hh_vacancy_publish_confirm", "hh_stage_batch_confirm"}
# reads, but may start a paid run on the user's Apify account (Codex 06.12, finding 2): not read-only, not destructive
PAID = {"recruiter_market"}


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class ServerTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        state = State(home / "state.sqlite")
        self.addCleanup(state.close)
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, home), state=state)
        self.server = build_server(self.service)

    def test_a_page_of_responses_larger_than_hh_lists_gets_hhs_largest_page(self):
        base = self.hh.response_list["items"][0]
        self.hh.response_list["items"] = [{**base, "id": str(4000000001 + n)} for n in range(60)]
        out = asyncio.run(self.service.responses("900000101", per_page=100))   # hh refuses 100: 400 per_page
        self.assertEqual((len(out["items"]), out["pages"]), (50, 2))

    def test_only_confirm_tools_write_and_they_are_destructive(self):
        tools = {t.name: t for t in asyncio.run(self.server.list_tools())}
        self.assertEqual(set(tools), READS | WRITES | LOCAL_WRITES | PAID)
        for name, tool in tools.items():
            ann = tool.annotations.model_dump(by_alias=True)       # what the client receives
            if name in WRITES:
                self.assertIs(ann["readOnlyHint"], False, name)
                self.assertIs(ann["destructiveHint"], True, name)
            elif name in LOCAL_WRITES or name in PAID:
                self.assertIs(ann["readOnlyHint"], False, name)
                self.assertIs(ann["destructiveHint"], False, name)
            else:
                self.assertIs(ann["readOnlyHint"], True, name)
        for name in WRITES:
            self.assertIn(name.replace("_confirm", "_draft"), tools)

    def test_confirm_through_mcp_sends_the_approved_text_and_refuses_a_changed_one(self):
        from mcp.client import Client
        from mcp.types import ElicitResult, Implementation

        async def approve(context, params):
            return ElicitResult(action="accept", content={"send": True})

        server = build_server(self.service, confirm_clients=frozenset({"test-client"}))

        async def flow():
            async with Client(server, elicitation_callback=approve,
                              client_info=Implementation(name="test-client", version="1")) as client:
                draft = await client.call_tool("hh_message_draft", {"negotiation_id": "4000000001", "text": "Добрый день!"})
                d = json.loads(text_of(draft))
                bad = await client.call_tool("hh_message_confirm", {"draft_id": d["draft_id"],
                                                                     "negotiation_id": "4000000001", "text": "Другой"})
                good = await client.call_tool("hh_message_confirm", {"draft_id": d["draft_id"],
                                                                      "negotiation_id": "4000000001",
                                                                      "text": "Добрый день!"})
                return bad, good
        bad, good = asyncio.run(flow())
        self.assertTrue(bad.is_error)
        self.assertIn("does not match", text_of(bad))
        self.assertFalse(good.is_error, text_of(good))
        self.assertEqual([m["text"] for m in self.hh.chats[7001]], ["Добрый день!"])

    def test_a_vacancy_is_saved_and_published_through_mcp_only_on_the_humans_yes(self):
        """The resolvers of the vacancy confirmations get the optional arguments too; a no publishes nothing."""
        from mcp.client import Client
        from mcp.types import ElicitResult, Implementation
        self.service.cfg = HHConfig.from_settings({**SETTINGS, "RECRUITER_HH_VACANCY_WRITES": "1"},
                                                  self.service.cfg.home)
        self.service.client.cfg = self.service.cfg
        answers = [False, True, True]
        asked: list[str] = []

        async def human(context, params):
            asked.append(params.message)
            return ElicitResult(action="accept", content={"send": answers.pop(0)})

        server = build_server(self.service, confirm_clients=frozenset({"test-client"}))
        fields = {"name": "Кладовщик на склад", "description": "Приём и выдача товара на складе, учёт в 1С. " * 6,
                  "area_id": "76", "professional_role_id": "70",
                  "salary": {"from": 60000, "to": 80000, "currency": "RUR", "gross": False}}

        async def flow():
            async with Client(server, elicitation_callback=human,
                              client_info=Implementation(name="test-client", version="1")) as client:
                saved = json.loads(text_of(await client.call_tool("hh_vacancy_save_draft", {
                    "fields": fields, "employer_service_id": "6000001"})))
                no = await client.call_tool("hh_vacancy_save_confirm", {
                    "draft_id": saved["draft_id"], "fields": saved["fields"],
                    "employer_service_id": saved["employer_service_id"]})
                yes = await client.call_tool("hh_vacancy_save_confirm", {
                    "draft_id": saved["draft_id"], "fields": saved["fields"],
                    "employer_service_id": saved["employer_service_id"]})
                hid = json.loads(text_of(yes))["hh_draft_id"]
                pub = json.loads(text_of(await client.call_tool("hh_vacancy_publish_draft", {"hh_draft_id": hid})))
                done = await client.call_tool("hh_vacancy_publish_confirm", {"draft_id": pub["draft_id"],
                                                                             "hh_draft_id": hid})
                return no, yes, done, hid
        no, yes, done, hid = asyncio.run(flow())
        self.assertTrue(no.is_error)
        self.assertFalse(yes.is_error, text_of(yes))
        self.assertFalse(done.is_error, text_of(done))
        self.assertEqual(json.loads(text_of(done))["vacancy_ids"], ["9000301"])
        self.assertEqual([(m, p) for m, p, _ in self.hh.writes],
                         [("POST", "/vacancies/drafts"), ("POST", f"/vacancies/drafts/{hid}/publish")])
        self.assertIn("Кладовщик на склад", asked[0])
        self.assertIn("«Стандарт» (доступно: 9); спишется 1 из пакета 6000001", asked[-1])


class StdioServer(unittest.TestCase):
    def test_server_starts_over_stdio_and_answers(self):
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "RECRUITER_HOME": home, "PYTHONIOENCODING": "utf-8"}
            for key in [k for k in env if k.startswith("HH_")]:
                del env[key]
            params = StdioServerParameters(command=sys.executable, args=["-m", "recruiter", "mcp"], env=env)

            async def talk():
                async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    doc = await session.call_tool("recruiter_doctor", {})
                    vac = await session.call_tool("hh_vacancies", {})
                    return {t.name: t for t in tools.tools}, text_of(doc), vac
            tools, doctor_text, vac = asyncio.run(asyncio.wait_for(talk(), 60))
            self.assertTrue(tools["hh_message_confirm"].annotations.model_dump(by_alias=True)["destructiveHint"])
            self.assertTrue(vac.is_error)
            self.assertIn("recruiter auth url", text_of(vac))     # the model learns how to fix it
            self.assertIn("doctor: FAIL", doctor_text)
            self.assertIn("HH_CLIENT_ID", doctor_text)
            self.assertTrue((Path(home) / "state.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
