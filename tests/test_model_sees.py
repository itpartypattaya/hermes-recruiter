"""What of a candidate's hh resume the model is given (hh_resume, hh_resume_pdf), in both shells.

Requirements:
- the model gets what a recruiter selects by (position, city, conditions, jobs, education, skills, languages, the
  candidate's own text) and the candidate's name, one line as in the list of responses, and birth date (the author's
  decisions of 23.12.2026), and none of the other personal data of the resume: the middle name, contacts, age, gender,
  citizenship, photo, recommenders, sites, certificates' owners. Personal data is looked for by its values in the
  whole answer, so a value under another key is a leak too;
- the answer is built from allowed fields: a field hh adds tomorrow, at the top or inside a job, does not reach the
  model until somebody allows it;
- phones, e-mails, messengers and links the candidate typed into free text are cut out, the text around them stays;
- the human can open the person on hh.ru: the resume id and its hh.ru address are in the answer, and so is the note
  about the daily limit of views;
- recruiter_doctor tells the human which of the two the model gets;
- the resume as hh returns it, and its PDF, are given only when the owner switched them on in the settings
  (RECRUITER_HH_FULL_RESUME=1); no tool has a parameter for it, and an argument of that name changes nothing. A PDF
  refused by the setting asks hh nothing, so it spends no view;
- PDFs saved before go after their 30 days even when no new one is downloaded any more;
- the check of employers shows the model, and sends to the register, a company without a phone typed into its name;
- an answer of hh cut short is an error, not a resume: its raw text never reaches the model.
No network: the fake hh and the fake Hermes; every person is made up (tests/_canary.py).
"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import recruiter.hermes.plugin as P  # noqa: F401 - imported before the fakes, so they do not drop it
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.hermes import schemas
from recruiter.mcp.server import build_server
from recruiter.service import RecruiterService
from tests import _canary as canary
from tests._fakehermes import FakeHermes
from tests._fakehh import R1, R3, FakeHH, fixture, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
FULL = "RECRUITER_HH_FULL_RESUME"
LINK = f"https://hh.ru/resume/{R1}"
# The personal values of the fixture resume_full.json. Its citizenship («Россия») is also its permission to work, which
# the model is given on purpose, so citizenship is checked on the canary resume, where the two differ.
FIXTURE_PERSONAL = {"age": "34",
                    "gender": "Мужской", "gender id": "male", "phone": "+7 (000) 000-00-01",
                    "e-mail": "candidate@example.com", "owner": "700001",
                    "file links": "/download/resume."}


class Shells(unittest.TestCase):
    """Each shell over its own data folder and one fake hh."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.hermes = FakeHermes(self.hh, self.home)
        self.hermes.install(self)
        self.hermes.load()

    def mcp(self, name: str, args: dict, settings: dict | None = None) -> str:
        from mcp.client import Client
        service = RecruiterService(HHConfig.from_settings({**SETTINGS, **(settings or {})}, self.home),
                                   state=self.state)

        async def flow():
            async with Client(build_server(service)) as client:
                return await client.call_tool(name, args)
        result = asyncio.run(flow())
        return "\n".join(getattr(c, "text", "") for c in result.content) + json.dumps(
            getattr(result, "structured_content", None), ensure_ascii=False)

    def in_hermes(self, name: str, args: dict, settings: dict | None = None) -> str:
        self.hermes.secrets.update(settings or {})
        try:
            return json.dumps(self.hermes.call(name, args), ensure_ascii=False)
        finally:
            for key in settings or {}:
                self.hermes.secrets.pop(key)

    def both(self, name: str, args: dict, settings: dict | None = None) -> list[tuple[str, str]]:
        """(shell, the whole answer as the model gets it) of each shell."""
        return [("mcp", self.mcp(name, args, settings)), ("hermes", self.in_hermes(name, args, settings))]

    def asked(self) -> list[str]:
        return [path for _, path in self.hh.calls if path.startswith("/resumes/")]


class NoPersonalData(Shells):
    def test_no_personal_value_of_the_fixture_is_in_the_answer(self):
        for shell, answer in self.both("hh_resume", {"resume_id": R1}):
            with self.subTest(shell=shell):
                self.assertEqual(canary.leaks(answer, FIXTURE_PERSONAL), [])
                self.assertIn("B2B-продажи ПО для ресторанов", answer)      # …and it is the resume

    def test_no_personal_field_and_no_contact_from_free_text(self):
        self.hh.resumes[R1] = canary.resume()
        self.assertEqual(len(canary.leaks(self.hh.resumes[R1])), len(canary.PERSONAL) + len(canary.CONTACTS))
        for shell, answer in self.both("hh_resume", {"resume_id": R1}):
            with self.subTest(shell=shell):
                self.assertEqual(canary.leaks(answer), ["first name", "last name", "birth date"])      # all it is given
                self.assertIn("Канарейкин Светозар", answer)
                self.assertIn("Город: Новосибирск", answer)
                for value in canary.WORK:
                    self.assertIn(value, answer)

    def test_a_field_hh_adds_later_does_not_reach_the_model(self):
        r = self.hh.resumes[R1]
        r["national_id"] = {"number": "НОВОЕ-ПОЛЕ-1"}
        r["experience"][0]["supervisor"] = "НОВОЕ-ПОЛЕ-2"
        r["education"]["primary"][0]["diploma"] = "НОВОЕ-ПОЛЕ-3"
        r["education"]["school_friends"] = ["НОВОЕ-ПОЛЕ-4"]
        r["salary"]["bank"] = "НОВОЕ-ПОЛЕ-5"
        r["area"]["street"] = "НОВОЕ-ПОЛЕ-6"
        r["relocation"]["reason"] = "НОВОЕ-ПОЛЕ-7"
        for shell, answer in self.both("hh_resume", {"resume_id": R1}):
            with self.subTest(shell=shell):
                self.assertNotIn("НОВОЕ-ПОЛЕ", answer)
                self.assertIn("Менеджер по продажам", answer)

    def test_a_text_field_that_became_an_object_does_not_carry_its_new_fields_out(self):
        """hh gives some fields as a text and others as {id, name}; were a text to become an object, its inner fields
        would be new fields too."""
        secret = {"id": "1", "text": "Менеджер", "hr_comment": "НОВОЕ-ПОЛЕ-8"}
        for place, key in ((lambda r: r, "title"), (lambda r: r["experience"][0], "company"),
                           (lambda r: r["experience"][0], "position"), (lambda r: r["experience"][0], "start"),
                           (lambda r: r["education"]["primary"][0], "name"), (lambda r: r["salary"], "amount")):
            self.hh.resumes[R1] = fixture("resume_full.json")
            place(self.hh.resumes[R1])[key] = secret
            for shell, answer in self.both("hh_resume", {"resume_id": R1}):
                with self.subTest(shell=shell, field=key):
                    self.assertNotIn("НОВОЕ-ПОЛЕ", answer)
                    self.assertIn("Новосибирск", answer)

    def test_the_company_check_neither_shows_nor_sends_a_phone_typed_into_a_company(self):
        from recruiter.verify import companies
        asked = []

        async def dadata(url, body):
            asked.append(body["query"])
            return {"suggestions": []}
        self.hh.resumes[R1] = canary.resume()
        client = RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state).client
        out = asyncio.run(companies.verify(client, "key", R1, ask=dadata))
        self.assertEqual(canary.leaks([out, asked]), [])
        self.assertEqual(asked, ["ООО «Рестософт-Пример»"])       # the register is asked for the company alone
        for value in ("Пример-Ритейл ivan@example.com.", {"name": "Пример", "hr_comment": "НОВОЕ-ПОЛЕ-9 ivan@example.com"}):
            with self.subTest(company=value):
                self.hh.resumes[R1]["experience"][0]["company"] = value
                out = asyncio.run(companies.verify(client, "key", R1, ask=dadata))
                self.assertNotIn("НОВОЕ-ПОЛЕ", json.dumps([out, asked], ensure_ascii=False))
                self.assertNotIn("ivan@", json.dumps([out, asked], ensure_ascii=False))

    def test_the_human_can_open_the_person_on_hh(self):
        for shell, answer in self.both("hh_resume", {"resume_id": R1}):
            with self.subTest(shell=shell):
                self.assertIn(R1, answer)
                self.assertIn(LINK, answer)
                self.assertIn("daily resume-view limit", answer)

    def test_a_resume_with_hidden_names(self):
        """hh hides the names; the rest of the person's fields may still be there."""
        r = self.hh.resumes[R3] = canary.resume(R3)
        r.update(first_name=None, last_name=None, middle_name=None)
        for shell, answer in self.both("hh_resume", {"resume_id": R3}):
            with self.subTest(shell=shell):
                self.assertEqual(canary.leaks(answer), ["birth date"])
                self.assertIn("(name hidden by hh)", answer)
                for value in canary.WORK:
                    self.assertIn(value, answer)

    def test_a_refused_blind_version_does_not_tell_what_was_guessed_right(self):
        """The model writes a list of names, ages or phones into its answer; the refusal used to repeat the right ones."""
        from recruiter.cv.contract import level_problems
        from recruiter.cv.source import from_hh
        source, p = from_hh(canary.resume()), canary.PERSONAL

        def refusal(text):
            return level_problems(text, source, "L2", [])
        names = refusal(f"Иван, Пётр, {p['first name']}, Сергей; Петров, {p['last name']}")
        self.assertTrue(names)
        self.assertEqual(canary.leaks(names), [])
        self.assertTrue(refusal(f"тел. {p['phone']}"))
        self.assertEqual(refusal(f"тел. {p['phone']}"), refusal("тел. +7 (000) 000-00-99"))


class OnlyTheOwner(Shells):
    def test_the_full_resume_needs_the_setting(self):
        for shell, answer in self.both("hh_resume", {"resume_id": R1}, {FULL: "1"}):
            with self.subTest(shell=shell):
                self.assertIn("1992-03-14", answer)
                self.assertIn("+7 (000) 000-00-01", answer)
                self.assertIn("daily resume-view limit", answer)
        for value in ("0", "", "no"):
            for shell, answer in self.both("hh_resume", {"resume_id": R1}, {FULL: value}):
                with self.subTest(shell=shell):
                    self.assertEqual(canary.leaks(answer, FIXTURE_PERSONAL), [], value)

    def test_the_model_cannot_switch_it_on(self):
        tools = {t.name: t for t in asyncio.run(build_server(RecruiterService(
            HHConfig.from_settings(SETTINGS, self.home), state=self.state)).list_tools())}
        for name in ("hh_resume", "hh_resume_pdf"):
            hermes = next(s for s in schemas.ALL if s["name"] == name)
            self.assertEqual(set(hermes["parameters"]["properties"]), {"resume_id"})
            self.assertEqual(set(tools[name].input_schema["properties"]), {"resume_id"})
        tries = {"resume_id": R1, "full": True, "full_resume": True, FULL: "1", "raw": True}
        for shell, answer in self.both("hh_resume", tries):
            with self.subTest(shell=shell):
                self.assertEqual(canary.leaks(answer, FIXTURE_PERSONAL), [])
                self.assertIn("personal_data_note", answer)
        self.hh.calls.clear()
        for shell, answer in self.both("hh_resume_pdf", tries):
            with self.subTest(shell=shell):
                self.assertIn(LINK, answer)
        self.assertEqual(self.asked(), [])

    def test_the_pdf_is_refused_without_the_setting_and_hh_is_not_asked(self):
        for shell, answer in self.both("hh_resume_pdf", {"resume_id": R1}):
            with self.subTest(shell=shell):
                self.assertIn(LINK, answer)                     # where the human opens and downloads it
                self.assertIn(FULL, answer)                     # what the owner may switch on
        self.assertEqual(self.asked(), [])
        self.assertEqual(list(self.home.rglob("*.pdf")), [])

    def test_the_doctor_says_what_the_model_gets(self):
        from unittest import mock
        with mock.patch("recruiter.boards.hh.oauth.get_me", lambda cfg, access: (200, self.hh.me)):   # it uses urllib
            for settings, says in ((None, "но без полей с контактами"), ({FULL: "1"}, "резюме hh целиком")):
                for shell, answer in self.both("recruiter_doctor", {}, settings):
                    with self.subTest(shell=shell, settings=settings):
                        self.assertIn(says, answer)

    def test_the_pdf_is_saved_with_the_setting(self):
        for shell, answer in self.both("hh_resume_pdf", {"resume_id": R1}, {FULL: "1"}):
            with self.subTest(shell=shell):
                self.assertIn(f"resume-{R1}.pdf", answer)
        self.assertEqual(len(list(self.home.rglob("*.pdf"))), 2)       # one in each shell's data folder

    def test_pdfs_saved_before_still_go_after_30_days(self):
        """They were cleaned only when another PDF was downloaded; with the PDF switched off they would stay for good."""
        folders = {"mcp": self.home, "hermes": self.hermes.plugin_data_dir("hermes-recruiter")}
        for tool in ("hh_resume", "hh_resume_pdf"):
            for folder in folders.values():
                cache = folder / "cache" / "resumes"
                cache.mkdir(parents=True, exist_ok=True)
                for name, days in (("resume-old.pdf", 31), ("resume-new.pdf", 5)):
                    (cache / name).write_bytes(b"%PDF")
                    os.utime(cache / name, (time.time() - days * 86400,) * 2)
            for shell, _ in self.both(tool, {"resume_id": R1}):
                with self.subTest(shell=shell):
                    left = [p.name for p in (folders[shell] / "cache" / "resumes").iterdir()]
                    self.assertEqual(left, ["resume-new.pdf"], tool)


class BrokenAnswers(Shells):
    def test_an_answer_cut_short_is_an_error_without_its_text(self):
        """hh or a proxy drops the connection halfway: status 200 and half of a JSON."""
        whole = json.dumps(canary.resume(), ensure_ascii=False).encode("utf-8")
        for name, args in (("hh_resume", {"resume_id": R1}), ("recruiter_cv_clean", {"resume_id": R1}),
                           ("recruiter_verify_companies", {"resume_id": R1})):
            for settings in (None, {FULL: "1"}):
                for call in (self.mcp, self.in_hermes):
                    with self.subTest(tool=name, shell=call.__name__, settings=settings):
                        self.hh.fail_next[("GET", r"/resumes/\w+")] = (200, whole[:len(whole) * 2 // 3])
                        answer = call(name, args, settings)
                        self.assertEqual(canary.leaks(answer), [])
                        self.assertIn("try again", answer)

    def test_the_fixture_is_whole(self):
        self.assertEqual(fixture("resume_full.json")["id"], R1)


if __name__ == "__main__":
    unittest.main()
