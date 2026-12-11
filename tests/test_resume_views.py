"""hh's daily resume-view limit is not spent silently.

On hh, opening the full resume of a response the manager has not opened yet spends a view of the employer
manager's daily resume-view limit; the list of responses already carries a preview of each resume.

Requirements:
- a page of responses gives the model what hh's list carries about each resume, so it can sort the candidates
  without opening them: the desired position, age if given, city, salary, total experience, the jobs the list
  carries (position, company, city, period, industries), education, key skills, employment form and work format,
  hh's own estimate of the experience relevant to the vacancy, the vacancy test result, when the resume was updated,
  and whether the manager has opened it already (resume_viewed) — and listing them opens no full resume;
- the preview leaves out what the program never passes on from a resume: the photo, links (download links among
  them), the owner's comments, gender and citizenship;
- the cost is said where the model decides: hh_resume (and hh_resume_pdf, which opens the resume first) say in
  their descriptions — in both shells — that a resume the manager has not opened yet spends a view of the daily
  limit, and hh_resume says it in its result too; the MCP instructions no longer call reading resumes free and send
  the model to the list first; the comparison and summary tools say they open full resumes;
- recruiter_doctor says it to the human, in Russian, in both shells.
No network: the fake hh of tests/_fakehh.py with the synthetic fixtures.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import recruiter.hermes.plugin as P  # noqa: F401 - imported before the fakes, so they do not drop it
from recruiter import doctor
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.hermes import schemas
from recruiter.mcp.server import INSTRUCTIONS, build_server
from recruiter.service import RecruiterService
from tests._fakehermes import FakeHermes
from tests._fakehh import R1, FakeHH, fixture, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
LIMIT = "daily resume-view limit"          # how the English texts name it
LIMIT_RU = "дневной лимит просмотров резюме"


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
        state = State(self.home / "state.sqlite")
        self.addCleanup(state.close)
        self.svc = RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=state)


class PreviewFirst(Base):
    def items(self) -> dict:
        out = run(self.svc.responses("900000101"))
        return {i["negotiation_id"]: i for i in out["items"]}

    def test_a_page_of_responses_carries_the_resume_preview_hh_lists(self):
        one, two = self.items()["4000000001"], self.items()["4000000002"]
        self.assertEqual(one["title"], "Менеджер по продажам")
        self.assertEqual(one["age"], 34)
        self.assertEqual(one["area"], "Новосибирск")
        self.assertEqual(one["salary"], {"amount": 90000, "currency": "RUR"})
        self.assertIsNone(two["salary"])                       # hh gives {"amount": null}: no salary named
        self.assertEqual(one["experience_months"], 96)
        self.assertEqual(one["jobs"], [
            {"position": "Менеджер по продажам", "company": "ООО «Рестософт-Пример»", "area": "Новосибирск",
             "start": "2019-02-01", "end": None, "industries": ["Разработка программного обеспечения"]},
            {"position": "Продавец-консультант", "company": "АО «Пример-Ритейл»", "area": "Новосибирск",
             "start": "2015-06-01", "end": "2019-01-31", "industries": []}])
        self.assertEqual(one["education"], {"level": "Высшее", "places": [
            {"name": "Южный университет примеров", "faculty": "Экономический факультет", "speciality": "Менеджмент",
             "year": 2014}]})
        self.assertEqual(one["skills"], ["B2B-продажи", "CRM", "Холодные звонки"])
        self.assertEqual(one["employment_form"], ["Полная"])
        self.assertEqual(one["work_format"], ["На месте работодателя", "Гибрид"])
        self.assertEqual(one["relevant_experience"], {
            "total_months": 70, "matches_vacancy_requirements": True, "outdated": False,
            "jobs": [{"position": "Менеджер по продажам", "company": "ООО «Рестософт-Пример»", "months": 70}]})
        self.assertIsNone(two["relevant_experience"])
        self.assertEqual(two["test_result"], {"score": 62, "mark": "GOOD"})
        self.assertIsNone(one["test_result"])
        self.assertEqual(one["resume_updated_at"], "2022-05-20T10:49:47+0300")
        self.assertIs(one["resume_viewed"], False)
        self.assertIs(two["resume_viewed"], True)

    def test_a_job_named_only_by_its_hh_employer_keeps_the_name(self):
        job = self.hh.response_list["items"][0]["resume"]["experience"][1]
        job["company"] = None                                   # the spec allows it; the employer object names it
        self.assertEqual(self.items()["4000000001"]["jobs"][1]["company"], "АО «Пример-Ритейл»")

    def test_listing_responses_opens_no_full_resume(self):
        self.items()
        self.assertEqual([path for _, path in self.hh.calls if path.startswith("/resumes/")], [])

    def test_the_preview_leaves_out_photo_links_comments_gender_and_citizenship(self):
        listed = self.hh.response_list["items"][0]["resume"]
        self.assertTrue(listed["photo"] and listed["gender"] and listed["citizenship"])   # the fixture has them
        text = json.dumps(self.items(), ensure_ascii=False)
        self.assertNotIn("http", text)                          # photo, download, logo, area and employer links
        for leaked in ("Мужской", "male", "Россия", "comments", "img.example.com"):
            self.assertNotIn(leaked, text)
        self.assertEqual(self.items()["4000000003"]["candidate"], "(name hidden by hh)")


class TheCostIsSaid(Base):
    def test_the_resume_result_says_a_first_opening_spends_a_view(self):
        out = run(self.svc.resume(R1))
        self.assertEqual(out["id"], R1)
        self.assertIn(LIMIT, out["view_limit_note"])
        self.assertIn("resume_viewed", out["view_limit_note"])

    def test_mcp_descriptions_and_instructions_name_the_cost(self):
        tools = {t.name: t.description for t in run(build_server(self.svc).list_tools())}
        for name in ("hh_resume", "hh_resume_pdf"):
            self.assertIn(LIMIT, tools[name], name)
        self.assertIn("resume_viewed", tools["hh_responses"])
        self.assertIn("opens no full resume", tools["hh_responses"])
        for name in ("recruiter_pair_prepare", "recruiter_summary_prepare"):
            self.assertIn("opens the full resume", tools[name], name)
        self.assertNotIn("resumes is free", INSTRUCTIONS)
        about_limit = [p for p in INSTRUCTIONS.split("\n\n") if LIMIT in p.replace("\n", " ")]
        self.assertEqual(len(about_limit), 1, "one paragraph of the instructions is about the limit")
        self.assertIn("hh_responses", about_limit[0])

    def test_hermes_descriptions_name_the_cost(self):
        self.assertIn(LIMIT, schemas.HH_RESUME["description"])
        self.assertIn(LIMIT, schemas.HH_RESUME_PDF["description"])
        self.assertIn("resume_viewed", schemas.HH_RESPONSES["description"])
        self.assertIn("opens no full resume", schemas.HH_RESPONSES["description"])
        for tool in (schemas.RECRUITER_COMPARE, schemas.RECRUITER_SUMMARY):
            self.assertIn("opens the full resume", tool["description"], tool["name"])

    def test_every_tool_that_opens_a_full_resume_names_the_cost(self):
        """A tool given an hh resume_id that fetches the full resume (service.resume, the assessment source, the client
        CV source, the employer check) must say what it costs in both shells: a Hermes agent has no instructions
        paragraph and may not have the skill loaded. The reference tools take a resume_id only as a key."""
        def costs(text):
            return LIMIT in text.replace("\n", " ") or "opens the full" in text

        hermes = {s["name"]: s["description"] for s in schemas.ALL}
        for name in ("hh_resume", "hh_resume_pdf", "recruiter_compare", "recruiter_summary", "recruiter_client_cv",
                     "recruiter_cv_clean", "recruiter_verify_companies"):
            self.assertTrue(costs(hermes[name]), name)
        self.assertFalse(costs(hermes["recruiter_reference_note"]))
        mcp = {t.name: t.description for t in run(build_server(self.svc).list_tools())}
        for name in ("hh_resume", "hh_resume_pdf", "recruiter_pair_prepare", "recruiter_summary_prepare",
                     "recruiter_cv_prepare", "recruiter_cv_clean", "recruiter_verify_companies"):
            self.assertTrue(costs(mcp[name]), name)

    def test_the_doctor_tells_the_human(self):
        ok, lines = doctor.run(HHConfig.from_settings(SETTINGS, self.home),
                               get_me=lambda cfg, access: (200, fixture("me_employer.json")))
        self.assertTrue(ok, lines)
        self.assertEqual(len([line for line in lines if LIMIT_RU in line]), 1, lines)

    def test_the_hermes_doctor_tells_the_human(self):
        hermes = FakeHermes(self.hh, self.home)
        hermes.install(self)
        hermes.load()
        out = hermes.call("recruiter_doctor", {})
        self.assertTrue(out.endswith("doctor: OK"), out)
        self.assertEqual(len([line for line in out.splitlines() if LIMIT_RU in line]), 1, out)


if __name__ == "__main__":
    unittest.main()
