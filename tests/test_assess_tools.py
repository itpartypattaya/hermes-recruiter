"""Assessment reached from the shells: the MCP tools (the harness's model) and the Hermes tools (ctx.llm).

Requirements (plan v0.3, «generate-колбэк»; Codex review, finding 5; the scoring and the criteria cards removed by
the author's decision of 09.12.2026 — two resumes side by side and a candidate summary stay, neither with a score):
- A vacancy from hh, given to a client version as context, is plain lines without the contacts, the address and the
  age restriction of the vacancy; a resume goes to the model without the candidate's name, contacts, birth date and
  gender.
- MCP: `*_prepare` gives the harness's model a task; `recruiter_submit` takes the answer only for a task issued
  under the hh account signed in now and only while the resume on hh is the one the task was built from. A refusal
  tells the model what to fix and to submit again. The scoring tools are gone.
- Hermes: the model is the plugin's own auxiliary task `recruiter_assess` (timeout 240 s), asked through
  ctx.llm without choosing a provider or a model; an answer refused for its content goes back once with the
  reasons; a second refusal or a failed call is an error that names the task, without the provider's text.
  The access gate applies to these tools as to reads.
No network: fake hh (tests/_fakehh.py) and fake Hermes (tests/_fakehermes.py).
"""
import asyncio
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from recruiter.assess.source import from_hh_resume, from_hh_vacancy
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.mcp.server import build_server
from recruiter.service import RecruiterService
from tests._fakehermes import FakeHermes
from tests._fakehh import R1, R3, FakeHH, fixture, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
VACANCY = "900000101"
PERSONAL = ("Алексей", "Примеров", "+7 (000) 000-00-01", "candidate@example.com", "1992-03-14")
TASK_ID = re.compile(r'"task_id": "([0-9a-f]{24})"')


def task_of(prompt: str) -> str:
    return TASK_ID.search(prompt).group(1)


def evidence(source, quote):
    return {"role": source.role, "document_id": source.ref, "version_id": source.version, "quote": quote,
            "absence_reason": None, "start": None, "end": None}


def pair_answer(task_id):
    a = from_hh_resume(fixture("resume_full.json"), "resume_a")
    b = from_hh_resume(fixture("resume_hidden_names.json"), "resume_b")
    return {"schema_version": "1.0", "kind": "resume_resume", "task_id": task_id, "score": None,
            "score_is_advisory": True,
            "criteria": [{"criterion_id": "b2b", "label": "B2B-продажи", "weight": 100, "score": None,
                          "evidence_status": "supported",
                          "explanation": "Кандидат А и кандидат Б: B2B-продажи ПО для ресторанов."}],
            "sections": [{"section_id": "comparison", "label": "Сравнение", "value": None, "note": "Сопоставимы."}],
            "verdict": "Оба продают ПО ресторанам; у кандидата Б в резюме указана руководящая должность.",
            "findings": [{"finding_id": "finding_1", "fact_key": "management", "category": "clarification",
                          "severity": "low", "confidence": 0.7, "title": "Руководство",
                          "explanation": "Кандидат Б называет себя руководителем отдела продаж.",
                          "recommended_question": "Сколько человек было в подчинении?",
                          "evidence": [{**evidence(a, None), "absence_reason": "не упомянуто"},
                                       evidence(b, "Руководитель отдела продаж")]}],
            "insufficient_evidence": [], "warnings": []}


def summary_answer(task_id):
    return {"schema_version": "1.0", "kind": "summary", "task_id": task_id,
            "profile": [{"text": "Менеджер по продажам в ООО «Рестософт-Пример» с 2019 года", "element": "e2",
                         "organization": "ООО «Рестософт-Пример»", "period": "2019-02 — по настоящее время",
                         "position": "Менеджер по продажам",
                         "quotes": ["B2B-продажи ПО для ресторанов, план 4 млн ₽ в месяц."]}],
            "strengths": [], "risks": [], "questions": [], "insufficient_evidence": [], "warnings": []}


class VacancySource(unittest.TestCase):
    def test_the_description_reaches_the_model_as_lines_without_contacts_or_age(self):
        source = from_hh_vacancy(fixture(f"vacancy_{VACANCY}.json"))
        self.assertEqual((source.role, source.kind, source.ref), ("vacancy", "vacancy", f"hh-vacancy:{VACANCY}"))
        text = source.text
        for line in ("Должность: Менеджер по продажам ПО для ресторанов", "Опыт: От 1 года до 3 лет",
                     "- Опыт продаж B2B от 2 лет;", "Сервис «Пример Касса» — учёт и онлайн-касса для ресторанов и кафе.",
                     "- Оклад 80 000 ₽ + процент от продаж;", "Продажи B2B, Работа с CRM, Холодные звонки"):
            self.assertIn(line, text)
        for markup in ("<", ">", "&nbsp;", "&laquo;", "&mdash;"):
            self.assertNotIn(markup, text)
        for hidden in ("Вера Тестова", "000-00-01", "Тестовая улица", "14 лет", "TEST-101"):
            self.assertNotIn(hidden, text)


class McpBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.server = build_server(RecruiterService(HHConfig.from_settings(SETTINGS, home), state=self.state))

    def calls(self, *steps):
        """Run tool calls in one MCP session; a step is (name, args) or a callable(previous results) → (name, args).
        Returns the raw results."""
        from mcp.client import Client

        async def flow():
            out = []
            async with Client(self.server) as client:
                for step in steps:
                    name, args = step(out) if callable(step) else step
                    out.append(await client.call_tool(name, args))
            return out
        return asyncio.run(flow())

    @staticmethod
    def data(result) -> dict:
        assert not result.is_error, text(result)
        return json.loads(text(result))


def text(result) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content)


class McpSummaryTask(McpBase):
    """What binds an answer to its task, through the summary (it held for the fit too, which is gone)."""

    def prepare(self):
        out = self.data(self.calls(("recruiter_summary_prepare", {"resume_id": R1}))[0])
        return out["task_id"], out["prompt"]

    def submit(self, task_id, answer):
        return self.calls(("recruiter_submit", {"task_id": task_id, "answer": answer}))[0]

    def test_the_resume_goes_without_name_and_contacts_and_the_report_is_the_programs(self):
        task_id, prompt = self.prepare()
        for hidden in PERSONAL:
            self.assertNotIn(hidden, prompt)
        self.assertIn("B2B-продажи ПО для ресторанов", prompt)
        out = self.data(self.submit(task_id, summary_answer(task_id)))
        self.assertEqual(out["kind"], "summary")
        self.assertIn("Рестософт-Пример", out["report"])
        self.assertNotIn("score", out)

    def test_an_answer_as_json_text_is_taken_too(self):
        task_id, _ = self.prepare()
        out = self.data(self.submit(task_id, "```json\n" + json.dumps(summary_answer(task_id), ensure_ascii=False)
                                    + "\n```"))
        self.assertIn("Рестософт-Пример", out["report"])

    def test_a_broken_answer_is_refused_with_what_to_fix(self):
        task_id, _ = self.prepare()
        answer = summary_answer(task_id)
        answer["strengths"] = "сильный продавец"                          # a list is expected
        result = self.submit(task_id, answer)
        self.assertTrue(result.is_error)
        self.assertIn("invalid_output", text(result))
        self.assertIn("strengths must be a list", text(result))
        self.assertIn("submit the whole corrected answer again", text(result))

    def test_a_task_nobody_prepared_or_of_another_account_is_refused(self):
        task_id, _ = self.prepare()
        unknown = self.submit("0" * 24, summary_answer("0" * 24))
        self.assertTrue(unknown.is_error)
        self.assertIn("unknown_task", text(unknown))
        other = copy.deepcopy(self.hh.me)
        other["employer"]["id"] = "900002"
        self.hh.me = other                                                 # another employer signed in
        foreign = self.submit(task_id, summary_answer(task_id))
        self.assertTrue(foreign.is_error)
        self.assertIn("unknown_task", text(foreign))

    def test_a_resume_changed_on_hh_after_the_task_makes_it_stale(self):
        task_id, _ = self.prepare()
        self.hh.resumes[R1]["skills"] = "Продаю кассовое ПО и терминалы ресторанам."
        result = self.submit(task_id, summary_answer(task_id))
        self.assertTrue(result.is_error)
        self.assertIn("stale_task", text(result))

    def test_the_scoring_tools_are_gone(self):
        from mcp.client import Client

        async def names():
            async with Client(self.server) as client:
                return {t.name for t in (await client.list_tools()).tools}
        tools = asyncio.run(names())
        self.assertIn("recruiter_summary_prepare", tools)
        for gone in ("recruiter_card", "recruiter_card_save", "recruiter_card_prepare", "recruiter_fit_prepare",
                     "recruiter_score_queue", "recruiter_matrix", "recruiter_shortlist"):
            self.assertNotIn(gone, tools)


class McpPairAndSummary(McpBase):
    def test_a_comparison_names_no_winner_and_a_summary_is_grounded(self):
        pair, summary = self.calls(("recruiter_pair_prepare", {"resume_a_id": R1, "resume_b_id": R3}),
                                   ("recruiter_summary_prepare", {"resume_id": R1}))
        pair_id, summary_id = self.data(pair)["task_id"], self.data(summary)["task_id"]
        for hidden in PERSONAL:
            self.assertNotIn(hidden, self.data(pair)["prompt"])
        done_pair, done_summary, wrong = self.calls(
            ("recruiter_submit", {"task_id": pair_id, "answer": pair_answer(pair_id)}),
            ("recruiter_submit", {"task_id": summary_id, "answer": summary_answer(summary_id)}),
            ("recruiter_submit", {"task_id": summary_id, "answer": pair_answer(summary_id)}))
        out = self.data(done_pair)
        self.assertEqual(out["kind"], "pair")
        self.assertIn("Руководство", out["report"])
        out = self.data(done_summary)
        self.assertEqual(out["kind"], "summary")
        self.assertIn("Рестософт-Пример", out["report"])
        self.assertTrue(wrong.is_error)                                   # a comparison is no answer to a summary
        self.assertIn("invalid_output", text(wrong))


class HermesBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hh = FakeHH()
        install(self, self.hh)
        self.hermes = FakeHermes(self.hh, Path(tmp.name))
        self.hermes.install(self)
        self.hermes.load()

    def answers(self, *makers):
        """The model answers in turn: each maker gets the task id of the prompt and returns the reply."""
        replies = list(makers)

        def model(messages):
            make = replies.pop(0)
            return make(task_of(messages[0]["content"])) if callable(make) else make
        self.hermes.model = model


def as_json(make):
    return lambda task_id: json.dumps(make(task_id), ensure_ascii=False)


class HermesAssessment(HermesBase):
    def test_the_plugins_own_model_slot_writes_and_the_program_checks(self):
        self.assertEqual(self.hermes.aux_tasks["recruiter_assess"]["defaults"]["timeout"], 240)
        self.answers(as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("Рестософт-Пример", out.get("report", ""), out)
        self.assertEqual(out["attempts"], 1)
        self.assertNotIn("score", out)
        [call] = self.hermes.llm_calls
        self.assertEqual((call["task"], call["purpose"], call["timeout"]),
                         ("recruiter_assess", "hermes-recruiter.summary", 240))
        for hidden in PERSONAL:
            self.assertNotIn(hidden, call["messages"][0]["content"])

    def test_a_refused_answer_goes_back_once_with_the_reasons(self):
        def broken(task_id):
            answer = summary_answer(task_id)
            answer["strengths"] = "сильный продавец"
            return json.dumps(answer, ensure_ascii=False)
        self.answers(broken, as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertEqual(out.get("attempts"), 2, out)
        retry = self.hermes.llm_calls[1]["messages"]
        self.assertEqual([m["role"] for m in retry], ["user", "assistant", "user"])
        self.assertIn("strengths must be a list", retry[2]["content"])

    def test_two_refused_answers_end_with_the_reasons_and_no_third_call(self):
        self.answers("Кандидат хороший, беру.", "{}")
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("error", out)
        self.assertIn("recruiter_assess", out["error"])
        self.assertIn("task_id", out["error"])                 # the reasons of the second refusal
        self.assertEqual(len(self.hermes.llm_calls), 2)

    def test_a_failed_model_call_names_the_slot_without_the_providers_text(self):
        self.hermes.model = RuntimeError("upstream said: key sk-SECRET-123 is over quota")
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("recruiter_assess", out["error"])
        self.assertIn("RuntimeError", out["error"])
        self.assertNotIn("sk-SECRET-123", out["error"])

    def test_compare_and_summary(self):
        self.answers(as_json(pair_answer), as_json(summary_answer))
        pair = self.hermes.call("recruiter_compare", {"resume_a_id": R1, "resume_b_id": R3})
        self.assertEqual(pair.get("kind"), "pair", pair)
        summary = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("Рестософт-Пример", summary.get("report", ""), summary)
        self.assertEqual([c["purpose"] for c in self.hermes.llm_calls],
                         ["hermes-recruiter.pair", "hermes-recruiter.summary"])

    def test_the_access_gate_applies_and_the_model_is_not_asked(self):
        self.hermes.policy_source = ""
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "999"}                       # not in allowed_user_ids
        self.answers(as_json(summary_answer))
        out = self.hermes.call("recruiter_summary", {"resume_id": R1})
        self.assertIn("error", out)
        self.assertEqual(self.hermes.llm_calls, [])

    def test_a_missing_id_is_named(self):
        out = self.hermes.call("recruiter_compare", {"resume_a_id": R1})
        self.assertIn("resume_b_id", out.get("error", ""), out)
        self.assertEqual(self.hermes.llm_calls, [])

    def test_the_scoring_tools_are_gone(self):
        self.assertIn("recruiter_summary", self.hermes.tools)
        for gone in ("recruiter_card", "recruiter_card_save", "recruiter_card_draft", "recruiter_fit",
                     "recruiter_score_responses", "recruiter_matrix", "recruiter_shortlist"):
            self.assertNotIn(gone, self.hermes.tools)


if __name__ == "__main__":
    unittest.main()
