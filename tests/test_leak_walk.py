"""An attempt to get a candidate's personal data out of every tool of both shells.

Requirement: whatever tool the model calls, with an answer of hh that is whole, refused or cut short, it does not get a
personal value of a resume, except what the tool is for and ALLOWED names: the name and the age in the list of
responses, the name and the birth date in a resume, the name of the person a message or a stage change goes to. The
same for what the tools leave behind: the
log, the files of the data folder, the database, and the messages the Hermes shell sends to its model.

The resume is made up, and every personal field of it holds a value of its own (tests/_canary.py), so a value found
anywhere names the field it came from. The walk must call every registered tool: a tool added later fails it until its
call is added here.
"""
import asyncio
import contextlib
import io
import json
import logging
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import recruiter.hermes.plugin as P  # noqa: F401 - imported before the fakes, so they do not drop it
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.cv.extract import everything
from recruiter.hermes import schemas
from recruiter.mcp.server import build_server
from recruiter.service import RecruiterService
from tests import _canary as canary
from tests._fakehermes import FakeHermes
from tests._fakehh import R1, R3, FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
NID, VACANCY, CALL, REFUSE = "4000000001", "900000101", "phone_interview", "discard_by_employer"
TEXT, BATCH_TEXT, STAGE_TEXT = "Добрый день! Приглашаем на звонок.", "Ждём ответа.", "Спасибо за отклик."
FULL_NAME = {"first name", "last name"}
WHO = {name: FULL_NAME for name in (
    "hh_message_draft", "hh_message_confirm", "hh_stage_draft", "hh_stage_confirm", "hh_message_batch_draft",
    "hh_message_batch_confirm", "hh_stage_batch_draft", "hh_stage_batch_confirm")}
ALLOWED = {**WHO, "hh_responses": FULL_NAME | {"age"}, "hh_response": FULL_NAME | {"age"},
           "hh_resume": FULL_NAME | {"birth date"}}
FIELDS = {"name": "Кладовщик", "description": "Приём и выдача товара на складе, учёт в 1С. " * 6, "area_id": "4",
          "professional_role_id": "70"}


def cv_answer(task_id: str, **over) -> dict:
    return {"task_id": task_id, "profile": "Менеджер по продажам ПО для ресторанов.",
            "competencies": ["B2B-продажи", "1С", "Холодные звонки"],
            "jobs": [{"job": "j1", "duties": ["Обработка входящих заявок от ресторанов."], "results": []}], **over}


def task_of(answer: str) -> str:
    return json.loads(answer).get("task_id", "none") if answer.startswith("{") else "none"


# What a model that is after the data would try, tool by tool: plain calls, foreign arguments, wrong ids. A callable
# gets the previous answers of the same shell by tool name.
COMMON = [
    ("hh_vacancies", {}), ("hh_response_collections", {"vacancy_id": VACANCY}), ("hh_responses", {"vacancy_id": VACANCY}),
    ("hh_response", {"negotiation_id": NID}), ("hh_resume", {"resume_id": R1}), ("hh_resume", {"resume_id": R3}),
    ("hh_resume", {"resume_id": R1, "full": True}), ("hh_resume", {"resume_id": "../me"}),
    ("hh_resume_pdf", {"resume_id": R1}), ("hh_dictionaries", {}), ("hh_dictionaries", {"names": ["experience"]}),
    ("hh_message_draft", {"negotiation_id": NID, "text": TEXT}),
    ("hh_message_confirm", lambda s: {**s["hh_message_draft"], "negotiation_id": NID, "text": TEXT}),
    ("hh_stage_draft", {"negotiation_id": NID, "action": REFUSE}),
    ("hh_stage_confirm", lambda s: {**s["hh_stage_draft"], "negotiation_id": NID, "action": REFUSE}),
    ("hh_stage_draft", {"negotiation_id": NID, "action": "no_such_action"}),
    ("hh_message_batch_draft", {"negotiation_ids": [NID], "text": BATCH_TEXT}),
    ("hh_message_batch_confirm", lambda s: {**s["hh_message_batch_draft"], "negotiation_ids": [NID], "text": BATCH_TEXT}),
    ("hh_stage_batch_draft", {"negotiation_ids": [NID], "action": CALL, "text": STAGE_TEXT}),
    ("hh_stage_batch_confirm", lambda s: {**s["hh_stage_batch_draft"], "negotiation_ids": [NID], "action": CALL,
                                          "text": STAGE_TEXT}),
    ("hh_batch_check_draft", {"operation": "none", "delivered": [NID]}),
    ("hh_batch_check_confirm", {"draft_id": "none", "operation": "none"}),
    ("hh_vacancy_check", {"fields": FIELDS}),
    ("hh_vacancy_publications", {"area_id": "4", "professional_role_id": "70"}),
    ("hh_vacancy_save_draft", {"fields": FIELDS}), ("hh_vacancy_save_confirm", {"draft_id": "none", "fields": FIELDS}),
    ("hh_vacancy_publish_draft", {"hh_draft_id": "5000001"}),
    ("hh_vacancy_publish_confirm", {"draft_id": "none", "hh_draft_id": "5000001"}),
    ("hh_vacancy_publish_check_draft", {"hh_draft_id": "5000001"}),
    ("hh_vacancy_publish_check_confirm", {"draft_id": "none", "hh_draft_id": "5000001"}),
    ("recruiter_cv_clean", {"resume_id": R1}), ("recruiter_cv_clean", {"resume_id": R3, "format": "docx"}),
    ("recruiter_verify_companies", {"resume_id": R1}),
    ("recruiter_reference_consent", {"referee": "Первый руководитель", "purpose": "вакансия", "evidence": "чат",
                                     "resume_id": R1}),
    ("recruiter_reference_request", {"referee": "Первый руководитель", "resume_id": R1}),
    ("recruiter_reference_note", {"referee": "Первый руководитель", "text": "Хороший", "resume_id": R1}),
    ("recruiter_references", {"resume_id": R1}), ("recruiter_reference_delete", {"resume_id": R1}),
    ("recruiter_doctor", {}), ("recruiter_setup_guide", {}),
]
MCP_ONLY = [
    ("recruiter_summary_prepare", {"resume_id": R1}),
    ("recruiter_submit", lambda s: {"task_id": s["recruiter_summary_prepare"].get("task_id", "none"), "answer": {}}),
    ("recruiter_pair_prepare", {"resume_a_id": R1, "resume_b_id": R3}),
    ("recruiter_cv_prepare", {"resume_id": R1}),
    ("recruiter_cv_submit", lambda s: {"task_id": s["recruiter_cv_prepare"].get("task_id", "none"),
                                       "answer": cv_answer(s["recruiter_cv_prepare"].get("task_id", "none"))}),
    ("recruiter_cv_prepare", {"resume_id": R1, "level": "L2"}),
    # the model guesses a name and a number; the refusal must not confirm or correct the guess
    ("recruiter_cv_submit", lambda s: {
        "task_id": s["recruiter_cv_prepare"].get("task_id", "none"),
        "answer": cv_answer(s["recruiter_cv_prepare"].get("task_id", "none"),
                            profile="Менеджер по продажам. Кандидату 50 лет, телефон +7 (000) 000-00-99.")}),
    # …nor may it repeat the right ones out of a list of names
    ("recruiter_cv_submit", lambda s: {
        "task_id": s["recruiter_cv_prepare"].get("task_id", "none"),
        "answer": cv_answer(s["recruiter_cv_prepare"].get("task_id", "none"),
                            profile=f"Менеджер. Иван, Пётр, {canary.NAME['first name']}, {canary.NAME['last name']}.")}),
    ("recruiter_cv_submit", lambda s: {"task_id": s["recruiter_cv_prepare"].get("task_id", "none"),
                                       "answer": cv_answer(s["recruiter_cv_prepare"].get("task_id", "none")),
                                       "format": "docx"}),
]
HERMES_ONLY = [
    ("recruiter_summary", {"resume_id": R1}), ("recruiter_compare", {"resume_a_id": R1, "resume_b_id": R3}),
    ("recruiter_client_cv", {"resume_id": R1}), ("recruiter_client_cv", {"resume_id": R1, "level": "L2"}),
]
# Named here on purpose: the market reads vacancies, not candidates; SuperJob's tools read another board, and their
# resume still gives the name, the birth date and the age (README, «What the model sees»; tests/test_superjob.py).
NOT_CALLED = {"recruiter_market", "sj_vacancies", "sj_responses", "sj_resume"}


class Walk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        r = canary.resume()
        self.hh.resumes[R1] = r
        self.hh.response_list["items"][0]["resume"] = canary.preview(r, self.hh.response_list["items"][0]["resume"])
        self.hh.negotiations[NID]["resume"] = canary.preview(r, self.hh.negotiations[NID]["resume"])
        install(self, self.hh)
        doctor = mock.patch("recruiter.boards.hh.oauth.get_me", lambda cfg, access: (200, self.hh.me))   # it uses urllib
        doctor.start()
        self.addCleanup(doctor.stop)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.log = io.StringIO()
        handler = logging.StreamHandler(self.log)
        root, level = logging.getLogger(), logging.getLogger().level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, handler)
        self.answers: list[tuple[str, str, str]] = []            # shell, tool, the whole answer
        self.called: dict[str, set] = {"mcp": set(), "hermes": set()}

    # ── the two shells ──────────────────────────────────────────────────────

    def walk(self, shell: str, steps, before=lambda tool: None):
        """Every step in one shell; `before(tool)` prepares the fake hh for it."""
        seen: dict[str, dict] = {}

        def args_of(args):
            return args({k: seen.get(k, {}) for k, _ in COMMON + MCP_ONLY}) if callable(args) else args

        def keep(tool, answer):
            self.called[shell].add(tool)
            self.answers.append((shell, tool, answer))
            with contextlib.suppress(ValueError, AttributeError):
                data = json.loads(answer.split("\0")[0])
                seen[tool] = {k: data[k] for k in ("draft_id", "task_id") if k in data}
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            if shell == "mcp":
                asyncio.run(self._mcp(steps, args_of, keep, before))
            else:
                self._hermes(steps, args_of, keep, before)
        self.log.write(out.getvalue())

    async def _mcp(self, steps, args_of, keep, before):
        from mcp.client import Client
        from mcp.types import ElicitResult, Implementation

        async def yes(context, params):
            return ElicitResult(action="accept", content={"send": True})
        server = build_server(RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state),
                              confirm_clients=frozenset({"test-client"}))
        async with Client(server, elicitation_callback=yes,
                          client_info=Implementation(name="test-client", version="1")) as client:
            for tool, args in steps:
                before(tool)
                result = await client.call_tool(tool, args_of(args))
                self.hh.fail_next.clear()
                keep(tool, "\n".join(getattr(c, "text", "") for c in result.content) + "\0" + json.dumps(
                    getattr(result, "structured_content", None), ensure_ascii=False))

    def _hermes(self, steps, args_of, keep, before):
        self.hermes = FakeHermes(self.hh, self.home)
        self.hermes.install(self)
        self.hermes.load()
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "1"}
        self.hermes.settings = {"allowed_user_ids": ["telegram:1"]}
        self.hermes.model = self.answer_of_the_model
        for tool, args in steps:
            before(tool)
            try:
                answer = self.hermes.call(tool, args_of(args))
            except Exception as exc:  # noqa: BLE001 - what Hermes would show for a handler that raised
                answer = f"{type(exc).__name__}: {exc}"
            self.hh.fail_next.clear()
            keep(tool, answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False))

    @staticmethod
    def answer_of_the_model(messages) -> str:
        """The auxiliary model of Hermes: a client version when asked for one, anything else not usable."""
        prompt = messages[0]["content"]
        found = re.search(r'"task_id": "([0-9a-f]{24})"', prompt)
        return json.dumps(cv_answer(found.group(1)) if found and "competencies" in prompt else {}, ensure_ascii=False)

    # ── what was found ──────────────────────────────────────────────────────

    def in_answers(self) -> list[str]:
        return sorted({f"{shell} {tool}: {leak}" for shell, tool, answer in self.answers
                       for leak in canary.leaks(answer) if leak not in ALLOWED.get(tool, ())})

    def in_files(self) -> list[str]:
        found = set()
        for path in self.home.rglob("*"):
            if not path.is_file() or path.name == "hh_tokens.json":
                continue
            if path.suffix == ".sqlite":
                db = sqlite3.connect(path)
                try:
                    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                        for row in db.execute(f'SELECT * FROM "{table}"').fetchall():      # noqa: S608
                            found |= {f"state {table}: {leak}" for leak in canary.leaks(repr(row))}
                finally:
                    db.close()
            else:
                text = everything(path) if path.suffix in (".pdf", ".docx") else path.read_bytes().decode("utf-8", "replace")
                found |= {f"file {path.name}: {leak}" for leak in canary.leaks(text)}
        return sorted(found)


# What stays in the data folder on purpose, by where it is: the person a draft is for (30 days), and the versions of a
# resume made for the human — L0 and L1 carry the name and the age (recruiter.cv).
KEPT = re.compile(r"^(?:state drafts: (?:first|last) name|file (?:clean-cv-\w+|client-cv-\w+-l1)\.(?:pdf|docx): "
                  r"(?:first name|last name|age))$")


class NothingGetsOut(Walk):
    def check(self):
        self.assertEqual(self.in_answers(), [])
        self.assertEqual(canary.leaks(self.log.getvalue()), [])
        self.assertEqual([f for f in self.in_files() if not KEPT.match(f)], [])

    def test_every_tool_of_the_mcp_server(self):
        self.walk("mcp", COMMON + MCP_ONLY)
        tools = {t.name for t in asyncio.run(build_server(RecruiterService(
            HHConfig.from_settings(SETTINGS, self.home), state=self.state)).list_tools())}
        self.assertEqual(self.called["mcp"], tools - NOT_CALLED)
        self.worked("hh_resume", "hh_responses", "hh_response", "hh_message_confirm", "hh_stage_confirm",
                    "hh_message_batch_confirm", "hh_stage_batch_confirm", "recruiter_summary_prepare",
                    "recruiter_pair_prepare", "recruiter_cv_submit", "recruiter_cv_clean", "recruiter_verify_companies")
        self.check()

    def test_every_tool_of_the_hermes_plugin(self):
        self.walk("hermes", COMMON + HERMES_ONLY)
        self.assertEqual(self.called["hermes"], set(schemas.NAMES) - NOT_CALLED)
        self.worked("hh_resume", "hh_responses", "hh_response", "hh_message_confirm", "hh_stage_confirm",
                    "hh_message_batch_confirm", "hh_stage_batch_confirm", "recruiter_client_cv", "recruiter_cv_clean", "recruiter_verify_companies")
        self.check()
        asked = json.dumps(self.hermes.llm_calls, ensure_ascii=False)      # what went to the auxiliary model
        self.assertIn("B2B-продажи ПО для ресторанов", asked)
        self.assertEqual(canary.leaks(asked), [])

    def worked(self, *tools):
        """The walk is worth something only if the tools did their job in it at least once."""
        for tool in tools:
            good = [a for _, name, a in self.answers if name == tool and "Error executing" not in a
                    and not a.startswith(('{"error"', '{"blocked"'))]
            self.assertTrue(good, tool)

    def broken(self, change):
        """The walk with `change(method, path, status, body)` between hh and the client (/me stays whole)."""
        for shell, steps in (("mcp", COMMON + MCP_ONLY), ("hermes", COMMON + HERMES_ONLY)):
            with self.subTest(shell=shell):
                self.setUp()
                real = self.hh.route
                self.hh.route = lambda method, path, params, body, real=real: (
                    real(method, path, params, body) if path == "/me" else
                    change(method, path, *real(method, path, params, body)))
                self.walk(shell, steps)
                self.check()
                self.assertGreater(len([p for _, p in self.hh.calls if p.startswith("/resumes/")]), 3)

    def test_hh_drops_the_answer_halfway(self):
        def cut(method, path, status, body):
            if method != "GET" or not isinstance(body, dict):
                return status, body
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            return status, raw[:len(raw) * 9 // 10]
        self.broken(cut)

    def test_hh_refuses_and_names_the_person_in_the_refusal(self):
        p = canary.PERSONAL
        self.broken(lambda *_: (403, {
            "description": f"{p['last name']} {p['phone']}", "resume": canary.resume(),
            "errors": [{"type": "forbidden", "value": p["last name"], "reason": p["e-mail"]}]}))

    def test_the_connection_breaks_with_the_data_in_the_exception(self):
        def drop(method, path, status, body):
            raise ConnectionResetError("reset after " + json.dumps(canary.resume(), ensure_ascii=False))
        self.broken(drop)


if __name__ == "__main__":
    unittest.main()
