"""Client versions of a resume (plan v0.2): the model words them, the program checks them and releases the file.

Requirements:
- From an hh resume the header (the name or «Кандидат A», the role, the city, the age at L1), every position,
  period and company come from hh, not from the model; the model writes the profile, the competencies and the
  bullet points of each place of work. The model never sees the name, the age, the contacts or the salary.
- Every number of a bullet point, with the word after it, is in the text of that same place of work: a number of
  another job, or the same number with another unit («12 %» for «12 человек»), is refused with the reason.
  A number of the profile or the competencies is somewhere in the resume. Every hh job is named exactly once.
- L1: no contacts, no salary. L2: «Кандидат A», no name in any form («Алексея» too), no age. L3: also no
  employer name; each employer is described by words of that job's own text — «федеральный» needs a basis.
- From a file: L1 works on the file alone (no job board); the company of each job must be in the file and its
  years and numbers in the part of the file about that company. L2/L3 need what to hide from the human, and
  only words that are in the file; the result holds none of them.
- L0 needs no model: an hh resume without contacts and photo, a file without contacts; no brand.
- A file is released only after the text a reader sees in it (pages, footer, properties) passed the level
  checks; the brand's own contacts pass, anything else is deleted, not released. Files have neutral names and
  live 30 days. A refused answer goes back to the model once; a task for another resume or a changed file is
  refused.
- Both shells: MCP recruiter_cv_prepare / recruiter_cv_submit / recruiter_cv_clean; Hermes recruiter_client_cv
  (one retry) and recruiter_cv_clean, also without hh settings for a file.
No network: fake hh (tests/_fakehh.py).
"""
import asyncio
import copy
import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.state import State
from recruiter.cv import brand as B
from recruiter.cv import contract
from recruiter.cv.extract import everything
from recruiter.cv.service import ClientVersions, CvError, ReleaseBlocked
from recruiter.service import RecruiterService
from tests._fakehh import FakeHH, fixture, install
from tests.test_assess_tools import SETTINGS, HermesBase, McpBase, text

RID = "c0c0c0c0c0c0c0c0c0c0c0c0c0c0a777"


def resume() -> dict:
    """Two places of work, each with its own numbers; a contact hidden in a description; a salary."""
    r = copy.deepcopy(fixture("resume_full.json"))
    r["id"] = RID
    first = r["experience"][0]
    first["description"] = ("Входящие заявки, B2B-продажи ПО для ресторанов, план 4 млн ₽ в месяц. "
                            "Команда 12 человек. Для связи: +7 (000) 000-00-55.")
    second = copy.deepcopy(first)
    second.update(id="2", company="АО «Кухня-Пример»", position="Специалист по продажам", start="2015-03-01",
                  end="2019-01-01", description="Розничная сеть кухонного оборудования, рост продаж на 30%.",
                  industries=[{"id": "1", "name": "Розничная торговля"}])
    r["experience"] = [first, second]
    return r


def hh_answer(task_id, **over):
    answer = {"task_id": task_id,
              "profile": "Менеджер по продажам ПО для ресторанов: входящие заявки и B2B, план 4 млн ₽ в месяц.",
              "competencies": ["B2B-продажи", "1С", "Холодные звонки"],
              "jobs": [{"job": "j1", "duties": ["Обработка входящих заявок от ресторанов."],
                        "results": ["Выполнение плана 4 млн ₽ в месяц, команда 12 человек."]},
                       {"job": "j2", "duties": ["Продажи кухонного оборудования в рознице."],
                        "results": ["Рост продаж на 30%."]}]}
    answer.update(over)
    return json.dumps(answer, ensure_ascii=False)


FILE_TEXT = """Ирина Образцова
Руководитель отдела продаж
Москва · полная занятость
Телефон: +7 (000) 000-00-66, irina@example.org

Опыт работы
ООО «Северный Пример», 2018 — 2024
Руководитель отдела продаж. Команда 15 человек, выручка 80 млн ₽ в год.

ООО «Южный Пример», 2014 — 2018
Менеджер по продажам. Рост клиентской базы на 40%.

Образование
Пример-университет, экономика, 2013
"""


def file_answer(task_id, name="Ирина Образцова", **over):
    answer = {"task_id": task_id, "name": name, "role": "Руководитель отдела продаж", "meta": "Москва · полная занятость",
              "profile": "Руководитель продаж: команда 15 человек, выручка 80 млн ₽ в год.",
              "competencies": ["Управление продажами", "Найм", "Планирование"],
              "jobs": [{"title": "Руководитель отдела продаж", "company": "ООО «Северный Пример»", "period": "2018 — 2024",
                        "duties": ["Руководство командой 15 человек."], "results": ["Выручка 80 млн ₽ в год."]},
                       {"title": "Менеджер по продажам", "company": "ООО «Южный Пример»", "period": "2014 — 2018",
                        "duties": ["Работа с клиентами."], "results": ["Рост клиентской базы на 40%."]}],
              "education": ["Пример-университет, экономика, 2013"]}
    answer.update(over)
    return json.dumps(answer, ensure_ascii=False)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        self.hh.resumes[RID] = resume()
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = 1_800_000_000.0
        self.service = RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state)
        self.v = ClientVersions(self.service.client, self.state, self.home, clock=lambda: self.now,
                                dirs=(self.home,))
        self.file = self.home / "cv.txt"
        self.file.write_text(FILE_TEXT, encoding="utf-8")

    @staticmethod
    def wait(coro):
        return asyncio.run(coro)

    def prepare(self, **kw):
        kw.setdefault("resume_id", None if "path" in kw else RID)
        return self.wait(self.v.prepare(**kw))

    def submit(self, task, answer, fmt="pdf"):
        return self.wait(self.v.submit(task["task_id"], answer, fmt))

    def refused(self, task, answer) -> list[str]:
        with self.assertRaises(Rejected) as ctx:
            self.submit(task, answer)
        return ctx.exception.reasons

    def seen(self, out) -> str:
        return everything(out["file"])


class FromHh(Base):
    def test_the_model_never_sees_the_name_age_contacts_or_salary(self):
        prompt = self.prepare()["prompt"]
        for secret in ("Алексей", "Примеров", "34", "90000", "000-00-55", "000-00-01", "candidate@example.com"):
            self.assertNotIn(secret, prompt)
        self.assertIn("[j1]", prompt)
        self.assertIn("[j2]", prompt)

    def test_contacts_in_hh_title_skills_and_courses_are_redacted_before_model_and_in_l0(self):
        r = self.hh.resumes[RID]
        r["title"] = "Менеджер по продажам @title_handle"
        r["skill_set"] = ["B2B", "Связь: +7 (000) 000-77-88"]
        r["education"]["additional"] = [{"name": "Курс продаж", "organization": "Школа leak@example.com", "year": 2023}]
        prompt = self.prepare()["prompt"]
        for secret in ("@title_handle", "000-77-88", "leak@example.com"):
            self.assertNotIn(secret, prompt)
        out = self.wait(self.v.clean(resume_id=RID, format="docx"))
        seen = everything(out["file"])
        for secret in ("@title_handle", "000-77-88", "leak@example.com"):
            self.assertNotIn(secret, seen)

    def test_employer_named_as_company_website_is_preserved(self):
        r = self.hh.resumes[RID]
        r["experience"][0]["company"] = "www.example.com"
        prompt = self.prepare()["prompt"]
        self.assertIn("Компания: www.example.com", prompt)
        out = self.wait(self.v.clean(resume_id=RID, format="docx"))
        self.assertIn("www.example.com", everything(out["file"]))

    def test_short_name_matches_inflections_not_unrelated_words(self):
        from recruiter.cv.contract import names_in
        self.assertFalse(names_in("Лизинг B2B", "Лиза"))
        self.assertTrue(names_in("Резюме Лизы", "Лиза"))
        self.assertTrue(names_in("Ольге и Анны", "Анна"))

    def test_a_docx_zip_bomb_is_refused(self):
        import zipfile
        from recruiter.cv.extract import ExtractError, read as read_cv
        bomb = self.home / "bomb.docx"
        # Highly compressible XML > 30 MB uncompressed, tiny compressed (< 100 KB)
        payload = ("<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main'>"
                   "<w:body><w:p><w:r><w:t>" + ("A" * 35_000_000) + "</w:t></w:r></w:p></w:body></w:document>")
        with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", payload.encode("utf-8"))
        self.assertLess(bomb.stat().st_size, 500_000)
        with self.assertRaises(ExtractError):
            read_cv(bomb)

    def test_l0_pdf_from_multipage_local_resume_without_markdown_headings_renders(self):
        long_cv = self.home / "long_plain.txt"
        lines = ["Ирина Образцова", "Менеджер по продажам", "Телефон: +7 (000) 000-00-66", ""]
        for i in range(1, 110):
            lines.append(f"Проект {i}: развитие корпоративных клиентов в регионе, выполнение плана на 110%.")
        long_cv.write_text("\n".join(lines), encoding="utf-8")
        out = self.wait(self.v.clean(path=str(long_cv), format="pdf"))
        seen = everything(out["file"])
        self.assertIn("Проект 1:", seen)
        self.assertIn("Проект 109:", seen)
        self.assertNotIn("000-00-66", seen)

    def test_l1_takes_the_header_and_the_jobs_from_hh_and_the_wording_from_the_model(self):
        task = self.prepare()
        out = self.submit(task, hh_answer(task["task_id"]))
        text = self.seen(out)
        for fact in ("Алексей Примеров", "Менеджер по продажам", "Новосибирск", "34 года", "ООО «Рестософт-Пример»",
                     "Февраль 2019 — по настоящее время", "АО «Кухня-Пример»", "Март 2015 — Январь 2019",
                     "Рост продаж на 30%."):
            self.assertIn(fact, text)
        for secret in ("000-00-55", "000-00-01", "candidate@example.com", "90000", "90 000"):
            self.assertNotIn(secret, text)
        self.assertEqual(Path(out["file"]).parent, self.home / "files")
        self.assertNotIn("Примеров", Path(out["file"]).name)          # a neutral file name

    def test_docx_too(self):
        task = self.prepare()
        out = self.submit(task, hh_answer(task["task_id"]), "docx")
        self.assertTrue(out["file"].endswith(".docx"))
        self.assertIn("АО «Кухня-Пример»", self.seen(out))

    def test_a_number_of_another_job_or_with_another_unit_is_refused(self):
        task = self.prepare()
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[1]["results"] = ["Команда 12 человек."]                     # a fact of j1 put under j2
        reasons = self.refused(task, hh_answer(task["task_id"], jobs=jobs))
        self.assertTrue(any(r.startswith("j2:") and "12" in r for r in reasons), reasons)
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["results"] = ["Рост на 12 %."]                          # j1 has 12 people, not 12 %
        self.assertTrue(any("12 %" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))

    def test_a_number_of_the_profile_must_be_in_the_resume(self):
        task = self.prepare()
        reasons = self.refused(task, hh_answer(task["task_id"], profile="Продажи: план 9 млн ₽ в месяц."))
        self.assertTrue(any(r.startswith("profile") for r in reasons), reasons)

    def test_every_job_exactly_once_and_the_right_task(self):
        task = self.prepare()
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"][:1]
        self.assertTrue(any("exactly once" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))
        self.assertTrue(any("task_id" in r for r in self.refused(task, hh_answer("0" * 24))))
        with self.assertRaises(Rejected):
            self.wait(self.v.submit("f" * 24, hh_answer("f" * 24)))

    def test_a_resume_changed_after_the_task_is_refused(self):
        task = self.prepare()
        self.hh.resumes[RID]["experience"][1]["description"] += " Новое."
        with self.assertRaises(Rejected) as ctx:
            self.submit(task, hh_answer(task["task_id"]))
        self.assertEqual(ctx.exception.code, "stale_task")

    def test_l2_is_blind(self):
        task = self.prepare(level="L2")
        out = self.submit(task, hh_answer(task["task_id"]))
        text = self.seen(out)
        self.assertIn("Кандидат A", text)
        for hidden in ("Алексей", "Примеров", "34 года"):
            self.assertNotIn(hidden, text)
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["duties"] = ["Обязанности Алексея: входящие заявки."]   # the name in another case
        reasons = self.refused(task, hh_answer(task["task_id"], jobs=jobs))
        # refused for the name, and the model is not told the name (it never sees it: test_model_sees.py)
        self.assertIn("the candidate's name must be hidden at L2", reasons)
        self.assertNotIn("Алексей", " ".join(reasons))
        reasons = self.refused(task, hh_answer(task["task_id"], profile="Менеджер 34 лет, план 4 млн ₽ в месяц."))
        self.assertIn("the age", reasons)

    def test_l3_generalises_the_employers_by_facts_of_the_job(self):
        task = self.prepare(level="L3")
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["generalized"] = "Продавец ПО для ресторанов"
        jobs[1]["generalized"] = "Розничная сеть кухонного оборудования"
        out = self.submit(task, hh_answer(task["task_id"], jobs=jobs))
        text = self.seen(out)
        self.assertIn("Розничная сеть кухонного оборудования", text)
        for hidden in ("Рестософт-Пример", "Кухня-Пример"):
            self.assertNotIn(hidden, text)
        jobs[1]["generalized"] = "Федеральная розничная сеть"           # «федеральная» is not in the job's text
        self.assertTrue(any("федер" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))
        jobs[1]["generalized"] = "Кухня-Пример, розница"
        self.assertTrue(any("names the employer" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))
        jobs[1]["generalized"] = "Розничная сеть кухонного оборудования"
        jobs[0]["duties"] = ["Заявки клиентов Рестософт-Пример."]      # the name of an employer in a bullet
        self.assertTrue(any("Рестософт-Пример" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))
        jobs[0]["duties"] = ["Обработка входящих заявок."]
        del jobs[1]["generalized"]
        self.assertTrue(any("generalized" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))

    def test_a_salary_next_to_an_amount_is_refused_a_payroll_duty_is_not(self):
        source = self.wait(self.v._source(RID, None))
        for line in ("Ожидания по зарплате: 120 000 ₽", "Желаемая зарплата 120 000", "Зарплата: 90 000"):
            self.assertIn("the salary", contract.level_problems(line, source, "L1", []), line)
        for line in ("Расчёт заработной платы 300 сотрудникам.", "Расчёт оклада 120 000 ₽ по штатному расписанию."):
            self.assertNotIn("the salary", contract.level_problems(line, source, "L1", []), line)

    def test_numbers_are_read_with_their_units(self):
        claims = contract.claims("рост 1 500 000 ₽ за 2019 2020 годы, 12 человек, 30%")
        self.assertEqual([(c.number, c.unit) for c in claims],
                         [("1500000", "₽"), ("2019", ""), ("2020", "годы"), ("12", "чело"), ("30", "%")])
        C4 = contract.Claim
        self.assertTrue(contract.supported(C4("4", "млн"), "план 4 миллиона рублей"))
        self.assertFalse(contract.supported(C4("4", "млрд"), "план 4 миллиона рублей"))

    def test_a_number_keeps_its_currency_and_its_direction(self):
        base = "Падение продаж на 30% за год. План 4 млн ₽ в месяц."
        self.assertFalse(contract.supported(contract.claims("Объём 4 млн $")[0], base))
        self.assertTrue(contract.supported(contract.claims("План 4 млн ₽")[0], base))
        self.assertFalse(contract.supported(contract.claims("Рост продаж на 30%")[0], base))
        self.assertTrue(contract.supported(contract.claims("Продажи изменились на 30%")[0], base))
        self.assertTrue(contract.supported(contract.claims("Снижение продаж на 30%")[0], base))
        task = self.prepare()
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["results"] = ["Объём продаж 4 млн $ в месяц."]
        self.assertTrue(any("4 млн $" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))

    def test_l1_holds_no_link(self):
        task = self.prepare()
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["duties"] = ["Портфолио: https://portfolio.example.com/anna"]
        self.assertIn("a link (a client version holds none)", self.refused(task, hh_answer(task["task_id"], jobs=jobs)))

    def test_l2_hides_the_age_and_birth_date_in_any_wording(self):
        source = self.wait(self.v._source(RID, None))
        for line in ("34-летняя кандидатка", "Возраст: 34", "Дата рождения: 14 марта 1992", "1992 г.р."):
            self.assertIn("the age", contract.level_problems(line, source, "L2", []), line)
        self.assertNotIn("the age", contract.level_problems("12 лет в продажах", source, "L2", []))

    def test_l3_drops_a_course_named_after_an_employer_from_hh(self):
        self.hh.resumes[RID]["education"]["additional"] = [
            {"name": "Курсы Рестософт-Примера", "organization": "", "result": "", "year": 2020},
            {"name": "Курсы продаж", "organization": "Пример-школа", "result": "", "year": 2021}]
        task = self.prepare(level="L3")
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["generalized"] = "Продавец ПО для ресторанов"
        jobs[1]["generalized"] = "Розничная сеть кухонного оборудования"
        out = self.submit(task, hh_answer(task["task_id"], jobs=jobs))
        text = self.seen(out)
        self.assertNotIn("Рестософт", text)
        self.assertIn("Курсы продаж", text)
        self.assertTrue(any("course" in w for w in out["warnings"]), out["warnings"])

    def test_l3_generalisation_must_not_contradict_the_job(self):
        self.hh.resumes[RID]["experience"][1]["description"] += " Компания не федеральная."
        task = self.prepare(level="L3")
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["generalized"] = "Продавец ПО для ресторанов"
        jobs[1]["generalized"] = "Федеральная компания"
        self.assertTrue(any("denies" in r for r in self.refused(task, hh_answer(task["task_id"], jobs=jobs))))

    def test_a_resume_without_work_takes_an_empty_list(self):
        self.hh.resumes[RID]["experience"] = []
        task = self.prepare()
        out = self.submit(task, hh_answer(task["task_id"], jobs=[], profile="Менеджер по продажам."))
        self.assertTrue(Path(out["file"]).is_file())

    def test_a_vacancy_changed_under_the_same_id_is_another_task(self):
        first = self.prepare(vacancy_id="900000101")
        self.hh.vacancies["900000101"]["description"] = "<p>Новое описание вакансии</p>"
        second = self.prepare(vacancy_id="900000101")
        self.assertNotEqual(first["task_id"], second["task_id"])

class WhatTheProgramWrites(Base):
    """A version must not be refused for lines the model cannot change, nor for a true number written another way."""

    def l3_jobs(self, task):
        jobs = json.loads(hh_answer(task["task_id"]))["jobs"]
        jobs[0]["generalized"], jobs[1]["generalized"] = "Продавец ПО для ресторанов", "Розничная сеть кухонного оборудования"
        return hh_answer(task["task_id"], jobs=jobs)

    def test_l3_takes_the_employers_name_out_of_a_position_of_hh(self):
        r = self.hh.resumes[RID]
        r["experience"][0].update(company="Тестоград", position="Директор магазина Тестоград")
        r["experience"][1].update(company="ООО «Новый Вектор»", position="Менеджер ООО «Новый Вектор» по продажам")
        r["title"] = "Директор магазина (Тестоград)"
        task = self.prepare(level="L3")
        text = " ".join(self.seen(self.submit(task, self.l3_jobs(task))).split())
        self.assertIn("Директор магазина", text)
        self.assertIn("Менеджер по продажам", text)
        for hidden in ("Тестоград", "Вектор", "«»", "()"):
            self.assertNotIn(hidden, text)
        r["experience"][0]["position"] = "Тестоград"                    # nothing but the name
        task = self.prepare(level="L3")
        text = self.seen(self.submit(task, self.l3_jobs(task)))
        self.assertIn("Должность не указана", text)
        self.assertIn("Тестоград", self.seen(self.submit(t := self.prepare(level="L2"), hh_answer(t["task_id"]))))

    def test_l2_a_city_that_is_also_the_candidates_name_does_not_block_the_version(self):
        r = self.hh.resumes[RID]
        r["first_name"], r["area"] = "Владимир", {"id": "23", "name": "Владимир"}
        task = self.prepare(level="L2")
        for fmt in ("pdf", "docx"):
            self.assertIn("Владимир", self.seen(self.submit(task, hh_answer(task["task_id"]), fmt)))
        reasons = self.refused(task, hh_answer(task["task_id"], profile="Владимир продаёт ПО для ресторанов."))
        self.assertTrue(any("name must be hidden" in x for x in reasons))

    def test_a_short_name_is_found_in_its_case_forms_only(self):
        for name, forms, others in (
                ("Ли", ("Ли", "ЛИ"), ("Лидер", "Линия", "Лиды", "Лист")),
                ("Тен", ("Тен", "Тена", "Теном"), ("Тендер", "Тендеры", "Тент")),
                ("Пак", ("Пак", "Пака", "ПАКУ"), ("Пакет", "Пакеты")),
                ("Цой", ("Цой", "Цоя", "Цоем"), ("Цоколь",)),
                ("Яна", ("Яна", "Яны", "Яной"), ("Январь", "Янтарь")),
                ("Марк", ("Марк", "Марка", "Марком"), ("Маркет", "Маркетолог")),
                ("Клим", ("Клим", "Климу"), ("Климат",)),
                ("Котов", ("Котов", "Котова", "Котовым", "Котовой"), ("Котовск",)),
                ("Роман", ("Роман", "Романом"), ("Романтик",)), ("Павел", ("Павел", "Павла", "ПАВЛОМ"), ("Павлин",)),
                ("Лев", ("Лев", "Льву"), ("Левый", "Львов"))):
            for word in forms:
                self.assertTrue(contract.names_in(f"Опыт: {word} и продажи", name), (name, word))
            for word in others:
                self.assertFalse(contract.names_in(f"Опыт: {word} и продажи", name), (name, word))

    def test_a_double_name_and_a_capital_inside_a_name(self):
        """Review of 01.01.2027: a surname was sought as «Примеров-образцов», so a blind version went out with it."""
        for name, forms, others in (
                ("Примеров-Образцов", ("Примеров-Образцов", "Примерова-Образцова", "Примеровым-Образцовым", "ПРИМЕРОВ-ОБРАЗЦОВ",
                                       "Примеров-образцов", "Примеров\u2011Образцов", "Примеров–Образцов", "Примеров - Образцов",
                                       "Примеров-\nОбразцов", "Примерову Образцову"),
                 ("примеров-образцов", "примеров образцов", "Примерный-Образцовый")),
                ("Примеров Образцов", ("Примерова-Образцова", "Примерову Образцову"), ("примеров и образцов",)),
                ("МакПример", ("МакПример", "МакПримера", "МАКПРИМЕР", "Макпример"), ("макпример", "МакПримерная")),
                ("McPrimer", ("McPrimer", "MCPRIMER", "McPrimer's"), ("mcprimer", "McPrimerLand")),
                ("О'Пример", ("О'Пример", "О’Примера"), ("о примере", "О примере")),
                ("Анна-Мария", ("Анна-Мария", "Анны-Марии", "Анна-мария"), ("Анна и Мария",)),
                ("ван дер Пример", ("ван дер Примера", "Ван дер Пример"), ("дер",)),
                ("Анна Мария", ("анна мария", "Анны Марии"), ("Анна и Мария",)), ("А. И. Ли", ("А. И. Ли",), ("А также Ли",)),
                ("Ли-На", ("Ли-На", "Ли На"), ("есть ли на складе", "Ли на складе"))):
            for form in forms:
                self.assertTrue(contract.names_in(f"Отмечает: {form} и коллеги", name), (name, form))
            for other in others:
                self.assertFalse(contract.names_in(f"Отмечает: {other} и коллеги", name), (name, other))
        for name, forms, others in (
                ("Вымышленский", ("Вымышленского", "Вымышленскому", "Вымышленским", "Вымышленском"), ("Вымышленная",)),
                ("Вымышленская", ("Вымышленской", "Вымышленскую", "ВЫМЫШЛЕНСКУЮ"), ("Вымышленный",)),
                ("Примерная", ("Примерной", "Примерную"), ("Примерный", "примерной")),
                ("Дмитрий", ("Дмитрия", "Дмитрием"), ("Дмитровка",)), ("Ю", ("Ю",), ("Юг", "ю"))):
            for form in forms:
                self.assertTrue(contract.names_in(f"Отзыв: {form} и коллеги", name), (name, form))
            for other in others:
                self.assertFalse(contract.names_in(f"Отзыв: {other} и коллеги", name), (name, other))
        self.assertFalse(contract.names_in("А также И в Я", "А."))       # an initial names nobody by itself

    def test_a_blind_version_with_a_double_surname_or_a_half_of_it_is_refused(self):
        r = self.hh.resumes[RID]
        for surname, said in (("Примеров-Образцов", "Примерова-Образцова"), ("Примеров-Образцов", "Образцова"),
                              ("Примерова (Образцова)", "Образцовой"), ("МакПример", "МакПримера")):
            r["last_name"] = surname
            task = self.prepare(level="L2")
            with self.subTest(surname=surname, said=said):
                reasons = self.refused(task, hh_answer(task["task_id"], profile=f"Клиенты ценят {said} за честность."))
                self.assertTrue(any("name must be hidden" in x for x in reasons), reasons)
                self.assertNotIn(said, " ".join(reasons))
                # the same letters as an ordinary word are not the surname
                self.submit(task, hh_answer(task["task_id"], profile="Клиенты ценят университет примеров и образцов."))

    def test_a_small_word_inside_a_name_is_not_a_half_of_it(self):
        self.assertEqual(contract.name_parts("Примерова (ранее Образцова)"), ["Примерова", "Образцова"])
        self.assertEqual(contract.name_parts("фон Примерберг"), ["Примерберг"])
        self.assertEqual(contract.name_parts("примеров-образцов"), ["примеров", "образцов"])        # typed without capitals

    def test_what_the_human_hides_a_double_surname_and_a_company_with_a_hyphen(self):
        hidden = contract._hidden
        for said in ("Отзыв Примеровой-Образцовой", "Отзыв Образцовой", "Отзыв Анны"):
            self.assertTrue(hidden(said, "Анна Примерова-Образцова"), said)
        self.assertTrue(hidden("Работа с Примеровым-Образцовым", "Примеров-Образцов"))
        self.assertTrue(hidden("Менеджер Фикто-Банка", "Фикто-Банк"))
        self.assertFalse(hidden("Банк как клиент", "Фикто-Банк"))        # «Банк» alone is not that company

    def test_a_name_on_a_soft_sign_and_a_name_of_two_letters(self):
        self.assertTrue(contract.names_in("Награждён Осью", "Ось"))
        self.assertTrue(contract.names_in("Письмо Ие, резюме Ии", "Ия"))
        self.assertTrue(contract.names_in("ИЯ ПРИМЕРОВА", "Ия"))
        self.assertFalse(contract.names_in("Внедрял ИИ в продажи", "Ия"))

    def test_l3_an_employer_with_the_legal_form_at_the_end(self):
        for company in ("Фиктоград, ООО", "«Фиктоград» ООО", "ООО «Фиктоград»"):
            self.assertTrue(contract.employer_in("Директор Фиктограда", company), company)
            self.assertEqual(contract.without_employers("Директор Фиктограда", [company]), "Директор")
        self.assertEqual(contract.without_employers("Руководитель Фиктоград-Юг", ["Фиктоград"]), "Руководитель Юг")
        self.assertEqual(contract.without_employers("Системный администратор", ["Система"]), "Системный администратор")
        self.assertEqual(contract.without_employers("Аналитик Системы", ["Система"]), "Аналитик")

    def test_a_true_number_written_another_way_is_in_the_resume(self):
        for line, base in (("Запустил филиал в 2020 году", "2020 — запуск филиала"),
                           ("В 2020 запустил филиал", "2020 — запуск филиала"),
                           ("С 2019 г. руководил отделом", "2019: руководство отделом"),
                           ("150 сделок", "За 2022 150 сделок"), ("за 2022 год", "За 2022 150 сделок"),
                           ("Внедрил 1C", "Внедрение 1С"), ("Внедрил 1С", "Внедрение 1C"),
                           ("Конверсия от 20 до 30%", "Конверсия 20-30%"),
                           ("С 2018 по 2020 вёл отдел", "2018 — 2020"), ("С 2019 руководил отделом", "2019 — руководство"), ("30%", "от 30 до 40%"),
                           ("Вёл 3 проекта", "Вёл 3 крупных проекта"), ("За 6 месяцев", "за 6 мес. вывел"),
                           ("Выручка 120000 ₽", "Выручка 120\u202f000 ₽"), ("в 2020 году", "Март 2020 запуск"),
                           ("Опыт 1 год", "Опыт: 1 года хватило"), ("120 000 ₽", "120000 руб."),
                           ("Команда 12 сотрудников", "Команда 12 человек")):
            for claim in contract.claims(line):
                self.assertTrue(contract.supported(claim, base), (line, str(claim), base))

    def test_an_invented_number_is_still_refused(self):
        for line, base in (("30 человек", "рост на 30%"), ("в 2021 году", "2020 — запуск филиала"),
                           ("2020 ₽", "2020 — запуск филиала"), ("в 2020 году", "оклад 2020 ₽"),
                           ("2022150 сделок", "За 2022 150 сделок"), ("1С", "1 проект"),
                           ("за 2020 сделок", "2020 — запуск филиала"), ("в 2020 году", "2020 сделок"),
                           ("В 2020 открыл филиал", "2020%"), ("до 2000 клиентов", "Работал с 2000 по 2005"),
                           ("до 2015 заказов в месяц", "2015 — 2020"), ("От 20 до 30%", "20 клиентов, 30%"),
                           ("30 на проекте", "30 сотрудников"), ("закрыл 15 в срок", "экономия 15%"),
                           ("команда из 40 и более человек", "рост на 40%"), ("12 магазинов", "12 человек"), ("30 млн", "от 20 до 30%")):
            self.assertFalse(all(contract.supported(c, base) for c in contract.claims(line)), (line, base))


class FromFile(Base):
    def test_l1_from_a_file_without_any_job_board(self):
        v = ClientVersions(None, self.state, self.home, clock=lambda: self.now, dirs=(self.home,))
        task = self.wait(v.prepare(path=str(self.file)))
        self.assertNotIn("000-00-66", task["prompt"])
        self.assertNotIn("irina@example.org", task["prompt"])
        out = self.wait(v.submit(task["task_id"], file_answer(task["task_id"])))
        text = self.seen(out)
        self.assertIn("Ирина Образцова", text)
        self.assertIn("ООО «Южный Пример»", text)
        self.assertNotIn("000-00-66", text)
        self.assertEqual(self.hh.calls, [])

    def test_a_company_or_period_not_in_the_file_and_a_number_of_another_part_are_refused(self):
        task = self.prepare(path=str(self.file))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[1]["company"] = "ООО «Западный Пример»"
        self.assertTrue(any("not in the file" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[1]["period"] = "2010 — 2012"
        self.assertTrue(any("period" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[1]["results"] = ["Команда 15 человек."]                    # a number of the other company
        self.assertTrue(any("Южный" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))

    def test_l2_from_a_file_needs_what_to_hide_from_the_human(self):
        with self.assertRaises(CvError):
            self.prepare(path=str(self.file), level="L2")
        with self.assertRaises(CvError) as ctx:
            self.prepare(path=str(self.file), level="L2", hide=["Ирина Образцова", "Пётр Иванов"])
        self.assertIn("Пётр Иванов", str(ctx.exception))
        task = self.prepare(path=str(self.file), level="L2", hide=["Ирина", "Образцова"])
        out = self.submit(task, file_answer(task["task_id"]))
        text = self.seen(out)
        self.assertIn("Кандидат A", text)
        self.assertNotIn("Образцова", text)
        reasons = self.refused(task, file_answer(task["task_id"], meta="Москва · Ирина"))
        self.assertTrue(any("Ирина" in r for r in reasons))

    def test_a_file_outside_the_allowed_folders_is_not_read(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        outside = Path(other.name) / "notes.txt"
        outside.write_text(FILE_TEXT, encoding="utf-8")
        with self.assertRaises(CvError) as ctx:
            self.prepare(path=str(outside))
        self.assertIn("RECRUITER_CV_DIRS", str(ctx.exception))

    def test_a_period_must_have_years_in_order_and_months_the_file_gives(self):
        task = self.prepare(path=str(self.file))
        for period, why in (("с прошлого месяца по настоящее время", "no year"), ("2024 — 2018", "backwards")):
            jobs = json.loads(file_answer(task["task_id"]))["jobs"]
            jobs[0]["period"] = period
            self.assertTrue(any(why in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))), why)
        dated = self.home / "dated.txt"
        dated.write_text(FILE_TEXT.replace("ООО «Северный Пример», 2018 — 2024",
                                           "ООО «Северный Пример», март 2018 — май 2024"), encoding="utf-8")
        task = self.prepare(path=str(dated))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[0]["period"] = "Январь 2018 — Май 2024"
        self.assertTrue(any("months" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))
        jobs[0]["period"] = "Март 2018 — Май 2024"
        self.assertTrue(Path(self.submit(task, file_answer(task["task_id"], jobs=jobs))["file"]).is_file())

    def test_a_skipped_job_does_not_lend_its_numbers_to_the_one_above(self):
        task = self.prepare(path=str(self.file))
        first = json.loads(file_answer(task["task_id"]))["jobs"][0]
        first["results"] = ["Рост клиентской базы на 40%."]              # the 40 % of the skipped Южный Пример
        self.assertTrue(any("40" in r for r in self.refused(task, file_answer(task["task_id"], jobs=[first]))))

    def test_a_position_must_be_written_as_the_file_does(self):
        task = self.prepare(path=str(self.file))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[0]["title"] = "Коммерческий директор"
        self.assertTrue(any("position" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))

    def test_a_word_broken_at_a_line_end_and_a_metric_on_the_last_line_are_found(self):
        broken = self.home / "broken.txt"
        broken.write_text("Анна Пример\nМенеджер\n\nОпыт работы\nООО «Тесто-\nград», 2015 — 2017\nМенеджер по продажам.\n"
                          "Выручка выросла на 25%.", encoding="utf-8")
        task = self.prepare(path=str(broken))
        answer = file_answer(task["task_id"], name="Анна Пример", role="Менеджер", meta="",
                             profile="Менеджер по продажам.",
                             jobs=[{"title": "Менеджер по продажам", "company": "ООО «Тестоград»",
                                    "period": "2015 — 2017", "duties": [], "results": ["Выручка выросла на 25%."]}],
                             education=[])
        self.assertTrue(Path(self.submit(task, answer)["file"]).is_file())

    def test_the_header_the_education_and_the_languages_come_from_the_file(self):
        """Audit of 23.12.2026: a version with another person's name, an invented post, university and languages went out."""
        text = FILE_TEXT + "\nЯзыки\nАнглийский — B1, немецкий — A2\n\nКурсы\nУправление продажами, Пример-школа, 2019\n"
        path = self.home / "full.txt"
        path.write_text(text, encoding="utf-8")
        task = self.prepare(path=str(path))
        good = {"languages": ["Английский — B1", "Немецкий (A2)"], "courses": ["Управление продажами, 2019"],
                "education": ["Пример-университет, экономика, 2013"], "name": "Образцова Ирина"}
        self.assertTrue(Path(self.submit(task, file_answer(task["task_id"], **good))["file"]).is_file())
        for key, value in (("name", "Пётр Другой"), ("role", "Финансовый директор"), ("meta", "Казань · полная занятость"),
                           ("education", ["Московский институт примеров, красный диплом, 2013"]),
                           ("education", ["Пример-университет, экономика, 2015"]), ("courses", ["MBA, 2019"]),
                           ("languages", ["Английский — C2"]), ("languages", ["Китайский"])):
            with self.subTest(key=key, value=value):
                reasons = self.refused(task, file_answer(task["task_id"], **{**good, key: value}))
                self.assertTrue(any(r.startswith(key) for r in reasons), reasons)

    def check(self, text, **over):
        """The reasons a version of this file is refused for ([]: accepted) and its warnings."""
        from recruiter.cv.extract import FileText
        from recruiter.cv.source import from_file
        source = from_file(FileText("cv.txt", "txt", text, "d" * 64))
        over = {"name": "Анна Пример", "role": "Менеджер", "meta": "", "education": [], "profile": "Менеджер.", **over}
        draft = contract.parse(json.dumps({**json.loads(file_answer("t")), **over}, ensure_ascii=False), "t", source, "L1")
        return contract.ground(draft, source, "L1"), draft.warnings

    FACTS = ("Анна Пример\nМенеджер по продажам\nПроживает в Перми, готова к работе в офисе\n\nОпыт работы\n"
             "ООО «Северный Пример», 2018 — 2024\nМенеджер по продажам. Продажи.\n\nОбразование\n"
             "Пермский универ-\nситет примеров, эконо-\nмика, 2013\nПУ, магистр, 2015\n\nЯзыки\n"
             "Русский — родной\nАнглийский (базовый), немецкий — C1\nB2 — испанский\nФранцузский\nА2\n"
             "Свободное владение ПК\nИтальянский (Fluent, C1)\n")
    ONE = [{"title": "Менеджер по продажам", "company": "ООО «Северный Пример»", "period": "2018 — 2024",
            "duties": ["Продажи."], "results": []}]

    def test_the_words_of_a_file_may_be_inflected_and_broken_at_a_line_end(self):
        for over in ({"meta": "Пермь · офис"}, {"education": ["Пермский университет примеров, экономика, 2013"]},
                     {"education": ["ПУ, магистр, 2015"]}, {"courses": ["Курс: продажи"]},
                     {"languages": ["Английский язык — базовый", "Немецкий: C1", "Испанский — B2", "Французский — A2"]},
                     {"languages": ["Русский — родной, английский — базовый"]}, {"name": "ПРИМЕР Анна"},
                     {"languages": ["Итальянский (Fluent, C1)"]}):
            with self.subTest(over=over):
                self.assertEqual(self.check(self.FACTS, jobs=self.ONE, **over)[0], [])

    def test_a_fact_of_another_line_or_none_is_refused(self):
        for over in ({"meta": "Пермь · 25 лет"}, {"languages": ["Английский — C1"]}, {"languages": ["Немецкий — родной"]},
                     {"languages": ["Немецкий — C1, испанский — C1"]}, {"languages": ["Немецкий — C1 / C2"]}, {"languages": ["Английский — свободное владение"]},
                     {"languages": ["Английский и немецкий — C1"]}, {"languages": ["Итальянский (Fluent, C2)"]},
                     {"courses": ["Английский C2"]}, {"education": ["МУ, магистр, 2015"]}, {"role": "HR"},
                     {"meta": "Омск"}):
            with self.subTest(over=over):
                self.assertTrue(self.check(self.FACTS, jobs=self.ONE, **over)[0])

    LAYOUT = ("Анна Пример\nМенеджер\n\nОпыт работы\n{p1}\nРуководитель отдела корпоративных продаж и развития ключевых "
              "клиентов региона\nООО «Северный Пример»\nВ 2019–2021 гг. внедрила учёт.\nКоманда 15 человек.\n"
              "{p2}\nМенеджер по продажам\nООО «Южный Пример»\nРост базы на 40%.\n\nОбразование\n2009 – 2013\n"
              "Пример-университет\n")

    def layout(self, p1, p2, first=True, second=True):
        jobs = [{"title": "Руководитель отдела корпоративных продаж и развития ключевых клиентов региона",
                 "company": "ООО «Северный Пример»", "period": p1, "duties": ["Команда 15 человек."], "results": []},
                {"title": "Менеджер по продажам", "company": "ООО «Южный Пример»", "period": p2, "duties": [],
                 "results": ["Рост базы на 40%."]}]
        return self.check(self.LAYOUT.format(p1=p1, p2=p2), jobs=[j for j, on in zip(jobs, (first, second), strict=True) if on])

    def test_periods_above_the_company_as_people_write_them(self):
        """With an education after the last job, a long post, years inside a description."""
        for p1, p2 in (("01.2018 – 05.2024", "03.2014 – 12.2017"), ("2018-01 — 2024-05", "2014-03 — 2017-12"),
                       ("15.01.2018 – 31.05.2024", "01.03.2014 – 31.12.2017"), ("Jan 2018 – Present", "Mar 2014 – Dec 2017"),
                       ("с 01.2018 по 05.2024", "с 03.2014 по 12.2017"), ("2018 г. — по н.в.", "2014 г. — 2017 г.")):
            with self.subTest(period=p1):
                self.assertEqual(self.layout(p1, p2), ([], []))
                self.assertTrue(self.layout(p1, p2, second=False)[1])      # the job left out is told to the human

    def test_an_empty_file_is_refused_not_a_crash(self):
        self.assertTrue(self.check("", jobs=[], languages=["Язык"], role="")[0])

    def test_the_post_above_the_period_above_the_company(self):
        text = ("Анна Пример\nМенеджер\n\nОпыт работы\nРуководитель отдела продаж\n01.2018 – 05.2024\nООО «Северный Пример»\n"
                "Команда 15 человек.\nРост на 12%.\nМенеджер по продажам\n03.2014 – 12.2017\nООО «Южный Пример»\nПродажи.\n")
        jobs = [{"title": "Руководитель отдела продаж", "company": "ООО «Северный Пример»", "period": "01.2018 – 05.2024",
                 "duties": ["Рост на 12%."], "results": []},
                {"title": "Менеджер по продажам", "company": "ООО «Южный Пример»", "period": "03.2014 – 12.2017",
                 "duties": ["Продажи."], "results": []}]
        self.assertEqual(self.check(text, jobs=jobs), ([], []))
        jobs[1]["title"] = "Руководитель отдела продаж"
        self.assertTrue(self.check(text, jobs=jobs)[0])

    def test_a_period_may_be_written_another_way_but_not_with_other_months(self):
        for given, said, wrong in (("2018-01 — 2024-05", "Январь 2018 — Май 2024", "Март 2018 — Май 2024"),
                                   ("Jan 2018 – May 2024", "01.2018 — 05.2024", "Jun 2018 – May 2024")):
            text = self.FACTS.replace("2018 — 2024", given)
            for period, ok in ((given, True), (said, True), (wrong, False)):
                with self.subTest(period=period):
                    self.assertEqual(not self.check(text, jobs=[{**self.ONE[0], "period": period}])[0], ok)

    def test_years_in_a_sentence_do_not_end_a_job(self):
        for said in ("In 2019–2021 led a team.", "В 01.2019–05.2021 вела проект.", "Обучение новых сотрудников"):
            text = self.FACTS.replace("Менеджер по продажам. Продажи.", f"Менеджер по продажам\n{said}\nПродажи 15 касс.")
            jobs = [{**self.ONE[0], "duties": ["Продажи 15 касс."]}]
            with self.subTest(said=said):
                self.assertEqual(self.check(text, jobs=jobs), ([], []))
                text = text.replace("\n\nОбразование", "\n\nИП Тестов, 2011 — 2013\n\nОбразование")
                self.assertTrue(self.check(text, jobs=jobs)[1])

    def test_a_company_above_its_period_with_a_study_before_the_work(self):
        text = ("Анна Пример\nМенеджер\n\nОбразование\n2009 — 2013\nПример-университет\n\nОпыт работы (2014 — н.в.)\n"
                "ООО «Северный Пример»\nПермь\nexample.com\nТорговля\nМенеджер по продажам\n2018 — 2024\nПродажи.\n"
                "ООО «Южный Пример»\nПермь\nexample.org\nТорговля\nМенеджер по продажам\n2014 — 2017\nПродажи.\n"
                "Рекомендации: директор ООО «Южный Пример»\n")
        jobs = [{**self.ONE[0]}, {**self.ONE[0], "company": "ООО «Южный Пример»", "period": "2014 — 2017"}]
        self.assertEqual(self.check(text, jobs=jobs), ([], []))
        jobs[0]["period"], jobs[1]["period"] = jobs[1]["period"], jobs[0]["period"]
        self.assertTrue(self.check(text, jobs=jobs)[0])

    def test_a_short_job_left_out_beside_a_long_one_is_told(self):
        text = self.FACTS.replace("\n\nОбразование", "\n\nИП Тестов, 2024 — н.в.\nМенеджер.\n\nОбразование")
        self.assertIn("2024 — н.в", " ".join(self.check(text, jobs=self.ONE)[1]))

    def test_a_place_of_work_left_out_is_told_to_the_human(self):
        task = self.prepare(path=str(self.file))
        whole = self.submit(task, file_answer(task["task_id"]))
        self.assertEqual(whole["warnings"], [])
        first = json.loads(file_answer(task["task_id"]))["jobs"][:1]
        out = self.submit(task, file_answer(task["task_id"], jobs=first))
        self.assertTrue(any("2014" in w and "2018" in w for w in out["warnings"]), out["warnings"])

    def test_a_file_that_gives_the_period_and_the_post_above_the_company(self):
        """The usual layout «period / post / company», and a PDF of hh.ru, where the length of the job stands between."""
        layouts = {
            "period first": ("Анна Пример\nМенеджер\n\nОпыт работы\n"
                             "01.2018 – 05.2024\nРуководитель отдела продаж\nООО «Северный Пример»\n"
                             "Команда 15 человек, выручка 80 млн ₽ в год.\nРост на 12%.\n"
                             "03.2014 – 12.2017\nМенеджер по продажам\nООО «Южный Пример»\n"
                             "Рост клиентской базы на 40%.\n", "01.2018 – 05.2024", "03.2014 – 12.2017"),
            "hh pdf": ("Анна Пример\nМенеджер\n\nОпыт работы — 10 лет\n"
                       "Январь 2018 —\nМай 2024\n6 лет 5 месяцев\nООО «Северный Пример»\nНовосибирск\n"
                       "Руководитель отдела продаж\nКоманда 15 человек, выручка 80 млн ₽ в год.\nРост на 12%.\n"
                       "Март 2014 —\nДекабрь 2017\n3 года 10 месяцев\nООО «Южный Пример»\nНовосибирск\n"
                       "Менеджер по продажам\nРост клиентской базы на 40%.\n",
                       "Январь 2018 — Май 2024", "Март 2014 — Декабрь 2017")}
        for name, (body, one, two) in layouts.items():
            with self.subTest(layout=name):
                path = self.home / f"{name}.txt"
                path.write_text(body, encoding="utf-8")
                task = self.prepare(path=str(path))
                jobs = json.loads(file_answer("x"))["jobs"]
                jobs[0].update(period=one, results=["Выручка 80 млн ₽ в год.", "Рост на 12%."])
                jobs[1].update(period=two)
                over = {"name": "Анна Пример", "role": "Менеджер", "meta": "", "education": []}
                out = self.submit(task, file_answer(task["task_id"], jobs=jobs, **over))
                self.assertEqual(out["warnings"], [])
                jobs[0]["period"], jobs[1]["period"] = two, one              # each other's period
                self.assertTrue(any("period" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs, **over))))
                jobs[0]["period"], jobs[1]["period"] = one, two
                jobs[1]["results"] = ["Рост на 12%."]                        # a number of the other company
                self.assertTrue(any("12" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs, **over))))

    def test_the_header_holds_no_pay_and_no_number_but_an_age_at_l1(self):
        task = self.prepare(path=str(self.file))
        reasons = self.refused(task, file_answer(task["task_id"], meta="Москва · ожидания по доходу 120 000"))
        self.assertTrue(any("salary" in r for r in reasons), reasons)
        self.assertTrue(any("numbers" in r for r in self.refused(task, file_answer(task["task_id"],
                                                                                   meta="Москва · 5 проектов"))))
        # an age of the file itself; one the file does not give is refused (test_a_fact_of_another_line_or_none_is_refused)
        aged = self.home / "aged.txt"
        aged.write_text(FILE_TEXT.replace("Москва · полная", "34 года · Москва · полная"), encoding="utf-8")
        task = self.prepare(path=str(aged))
        out = self.submit(task, file_answer(task["task_id"], meta="Москва · 34 года"))
        self.assertIn("34 года", self.seen(out))

    def test_l2_hides_each_word_of_a_name_the_human_gave(self):
        task = self.prepare(path=str(self.file), level="L2", hide=["Ирина Образцова"])
        reasons = self.refused(task, file_answer(task["task_id"], meta="Москва · Ирина"))
        self.assertTrue(any("Ирина Образцова" in r for r in reasons), reasons)
        reasons = self.refused(task, file_answer(task["task_id"], meta="Москва · 34 года"))
        self.assertTrue(any("age" in r for r in reasons), reasons)

    def test_a_changed_file_is_refused(self):
        task = self.prepare(path=str(self.file))
        self.file.write_text(FILE_TEXT + "\nНовая строка", encoding="utf-8")
        with self.assertRaises(Rejected) as ctx:
            self.submit(task, file_answer(task["task_id"]))
        self.assertEqual(ctx.exception.code, "stale_task")

    def test_a_scan_or_an_unknown_kind_is_explained(self):
        empty = self.home / "scan.txt"
        empty.write_text("   ", encoding="utf-8")
        with self.assertRaises(CvError):
            self.prepare(path=str(empty))
        with self.assertRaises(CvError):
            self.prepare(path=str(self.home / "photo.png"))


class Cleanup(Base):
    def test_l0_from_hh_needs_no_model_and_keeps_the_rest(self):
        out = self.wait(self.v.clean(resume_id=RID))
        text = self.seen(out)
        self.assertIn("Алексей Примеров", text)
        self.assertIn("4 млн ₽", text)
        self.assertIn("Гибрид", text)                     # hh's work format goes to the client too
        self.assertIn("Подработка", text)                 # and the new employment form, not the legacy one
        self.assertNotIn("Частичная занятость", text)
        for secret in ("000-00-55", "000-00-01", "candidate@example.com"):
            self.assertNotIn(secret, text)
        self.assertEqual(out["level"], "L0")

    def test_l0_keeps_the_currency_the_exams_and_the_licence(self):
        r = self.hh.resumes[RID]
        r["salary"] = {"amount": 3000, "currency": "USD"}
        r["education"]["attestation"] = [{"name": "IELTS", "organization": "Центр примеров", "result": "7.5", "year": 2021}]
        r["certificate"] = [{"title": "Сертификат «Пример-продажи»", "achieved_at": "2020-05-01",
                             "url": "https://example.com/c/1", "type": "custom", "owner": None}]
        r["driver_license_types"] = [{"id": "B"}, {"id": "C"}]
        text = " ".join(self.seen(self.wait(self.v.clean(resume_id=RID))).split())
        for kept in ("3000 $", "IELTS, Центр примеров, 7.5, 2021", "Сертификат «Пример-продажи», 2020", "B, C",
                     "Есть личный автомобиль"):
            self.assertIn(kept, text)
        self.assertNotIn("example.com", text)
        r["salary"] = {"amount": 90000, "currency": "RUR"}
        self.assertIn("90000 ₽", self.seen(self.wait(self.v.clean(resume_id=RID))))

    def test_a_text_box_of_a_docx_is_read_once(self):
        """Word writes a text box twice (for new and for old versions), inside a paragraph of the page."""
        import zipfile
        from recruiter.cv.extract import read as read_cv
        box = "<w:txbxContent><w:p><w:r><w:t>Навыки в рамке</w:t></w:r></w:p><w:p><w:r><w:t>Вторая строка</w:t></w:r></w:p></w:txbxContent>"
        xml = ("<w:document xmlns:w='http://schemas.openxmlformats.org/wordprocessingml/2006/main' "
               "xmlns:mc='http://schemas.openxmlformats.org/markup-compatibility/2006'><w:body>"
               "<w:p><w:r><w:t>Пробный кандидат, менеджер по продажам</w:t></w:r><w:r><mc:AlternateContent>"
               f"<mc:Choice Requires='wps'>{box}</mc:Choice><mc:Fallback><w:pict>{box}</w:pict></mc:Fallback>"
               "</mc:AlternateContent></w:r><w:r><w:t> оборудования</w:t></w:r></w:p>"
               "<w:p><w:r><mc:AlternateContent><mc:Fallback><w:pict><w:txbxContent><w:p><w:r><w:t>Старая рамка</w:t></w:r></w:p>"
               "</w:txbxContent></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p></w:body></w:document>")
        path = self.home / "box.docx"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("word/document.xml", xml.encode("utf-8"))
        text = read_cv(path).text
        self.assertEqual([x for x in text.split("\n") if x],
                         ["Пробный кандидат, менеджер по продажам оборудования", "Навыки в рамке", "Вторая строка",
                          "Старая рамка"])

    def test_l0_from_a_file_is_not_branded(self):
        (self.home / "brand").mkdir()
        (self.home / "brand" / "brand.json").write_text(json.dumps({"name": "Demo Recruiting", "footer": "Demo"}),
                                                        encoding="utf-8")
        out = self.wait(self.v.clean(path=str(self.file), format="docx"))
        text = self.seen(out)
        self.assertIn("Ирина Образцова", text)
        self.assertNotIn("000-00-66", text)
        self.assertNotIn("irina@example.org", text)
        self.assertNotIn("Demo Recruiting", text)


class Release(Base):
    def brand(self, **data):
        (self.home / "brand").mkdir(exist_ok=True)
        (self.home / "brand" / "brand.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_the_brands_contacts_pass_and_a_contact_it_did_not_list_blocks_the_file(self):
        self.brand(name="Demo Recruiting", footer="Подготовлено Demo Recruiting", contacts=["hello@example.com"])
        task = self.prepare()
        out = self.submit(task, hh_answer(task["task_id"]))
        self.assertIn("hello@example.com", self.seen(out))
        self.brand(name="Demo Recruiting", footer="Звоните +7 (000) 000-00-77", contacts=["hello@example.com"])
        task = self.prepare(level="L2")
        for fmt in ("pdf", "docx"):                                     # the DOCX footer is read too
            with self.assertRaises(ReleaseBlocked):
                self.submit(task, hh_answer(task["task_id"]), fmt)
        self.assertEqual([p.name for p in (self.home / "files").iterdir() if "l2" in p.name], [])

    def test_files_older_than_30_days_are_deleted(self):
        folder = self.home / "files"
        folder.mkdir()
        old, young = folder / "client-cv-old-l1.pdf", folder / "client-cv-young-l1.pdf"
        for path, age in ((old, 31), (young, 29)):
            path.write_bytes(b"%PDF")
            os.utime(path, (self.now - age * 86400, self.now - age * 86400))
        task = self.prepare()
        self.submit(task, hh_answer(task["task_id"]))
        self.assertFalse(old.exists())
        self.assertTrue(young.exists())

    def test_the_demo_brand_of_the_docs_loads(self):
        (self.home / "brand").mkdir()
        demo = Path(__file__).parent.parent / "docs" / "brand-demo" / "brand.json"
        (self.home / "brand" / "brand.json").write_bytes(demo.read_bytes())
        brand = B.load(self.home)
        self.assertEqual((brand.name, brand.contacts), ("Demo Recruiting", ("hello@example.com",)))

    def test_an_underscore_in_a_brand_contact_stays_in_the_docx(self):
        self.brand(name="Demo Recruiting", contacts=["talent_team@example.org"])
        task = self.prepare()
        out = self.submit(task, hh_answer(task["task_id"]), "docx")
        self.assertIn("talent_team@example.org", self.seen(out))

    def test_a_half_made_file_of_a_stopped_process_is_deleted_after_an_hour(self):
        folder = self.home / "files"
        folder.mkdir()
        stale, fresh = folder / ".client-cv-x.123.tmp.pdf", folder / ".client-cv-y.456.tmp.pdf"
        for path, age in ((stale, 2 * 3600), (fresh, 60)):
            path.write_bytes(b"%PDF")
            os.utime(path, (self.now - age, self.now - age))
        task = self.prepare()
        self.submit(task, hh_answer(task["task_id"]))
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_a_utf16_text_file_and_control_characters(self):
        utf16 = self.home / "utf16.txt"
        utf16.write_bytes(FILE_TEXT.replace("Москва", "Моск\x07ва").encode("utf-16"))
        out = self.wait(self.v.clean(path=str(utf16), format="docx"))
        self.assertIn("Ирина Образцова", self.seen(out))

    def test_a_bad_brand_file_is_explained(self):
        self.brand(name="x", color="blue")
        with self.assertRaises(B.BrandError):
            B.load(self.home)


class Run(Base):
    def test_a_refused_answer_goes_back_once_with_the_reasons(self):
        calls = []

        async def generate(messages):
            calls.append(messages)
            task_id = __import__("re").search(r"Задача ([0-9a-f]{24})", messages[0]["content"]).group(1)
            if len(calls) == 1:
                return hh_answer(task_id, profile="План 9 млн ₽.")
            return hh_answer(task_id)
        out = self.wait(self.v.run(generate, resume_id=RID))
        self.assertEqual(out["attempts"], 2)
        self.assertIn("9", calls[1][-1]["content"])

        async def never(messages):
            return "not json"
        with self.assertRaises(Rejected):
            self.wait(self.v.run(never, resume_id=RID))


class Recheck(Base):
    """Findings of Codex's recheck: leaks and false refusals."""

    def source(self):
        return self.wait(self.v._source(RID, None))

    def test_contacts_in_other_forms(self):
        from recruiter.cv import contacts as Cn
        self.assertEqual([c.kind for c in Cn.find("Telegram test_user")], ["messenger"])
        self.assertEqual(Cn.find("Запускал Telegram Ads"), ())
        self.assertEqual([c.kind for c in Cn.find("Тел. +7 (000) 000-00-09")], ["phone"])
        self.assertIn("a link (a client version holds none)",
                      contract.level_problems("Портфолио: portfolio.example/anna", self.source(), "L1", []))

    def test_a_birth_date_in_short_and_experience_in_years(self):
        source = self.source()
        self.assertIn("the age", contract.level_problems("род. 20 февраля 1992", source, "L2", []))
        self.assertNotIn("the age", contract.level_problems("10-летний опыт продаж", source, "L2", []))
        self.assertNotIn("the age", contract.level_problems("20-летний опыт продаж", source, "L2", []))
        self.assertIn("the age", contract.level_problems("34-летняя кандидатка", source, "L2", []))
        for line in ("1985 г.р.", "1985 г. р.", "1992 г. р", "Москва, 1978г.р.", "г.р. 1985", "1985 года рождения"):
            self.assertIn("the age", contract.level_problems(line, source, "L2", []), line)
        # a year, «г.» and a word on «р», or a number and a word on «гр», is work, not a birth
        for line in ("В 2019 г. реализовал проект", "Запуск в 2021 г. розничной сети", "Перевёз 1500 грузов",
                     "Обучил 1200 граждан", "2018 группа компаний",
                     "Фасовка 2000 гр."):
            self.assertNotIn("the age", contract.level_problems(line, source, "L2", []), line)

    def test_an_employer_in_a_case_form_but_not_another_word(self):
        self.assertTrue(contract.employer_in("Курсы Нового Вектора", "ООО «Новый Вектор»"))
        self.assertTrue(contract.employer_in("Обучение в Векторе", "ООО «Вектор»"))
        self.assertFalse(contract.employer_in("Векторизация процессов", "ООО «Вектор»"))
        self.assertFalse(contract.employer_in("вектор развития", "ООО «Вектор»"))

    def test_pay_with_an_amount_is_refused_a_payroll_duty_is_not(self):
        task = self.prepare()
        reasons = self.refused(task, hh_answer(task["task_id"], competencies=["B2B-продажи", "1С", "Оклад 120 000 ₽"]))
        self.assertTrue(any("salary" in r for r in reasons), reasons)
        self.assertIsNone(contract.PAY_AMOUNT.search("Рассчитал оклад для 120 сотрудников"))

    def test_the_same_currency_in_another_spelling(self):
        self.assertTrue(contract.supported(contract.claims("Бюджет 4 млн рублей")[0], "Бюджет 4 млн RUB"))
        self.assertTrue(contract.supported(contract.claims("Бюджет 2 млн долларов")[0], "Бюджет 2 млн USD"))

    def test_a_period_with_months_running_backwards(self):
        dated = self.home / "dated2.txt"
        dated.write_text(FILE_TEXT.replace("ООО «Северный Пример», 2018 — 2024",
                                           "ООО «Северный Пример», январь 2022 — декабрь 2022"), encoding="utf-8")
        task = self.prepare(path=str(dated))
        jobs = json.loads(file_answer(task["task_id"]))["jobs"]
        jobs[0]["period"] = "Декабрь 2022 — Январь 2022"
        self.assertTrue(any("backwards" in r for r in self.refused(task, file_answer(task["task_id"], jobs=jobs))))

    def test_a_job_written_company_then_title_then_period(self):
        cv = self.home / "stacked.txt"
        cv.write_text("Анна Пример\nМенеджер\n\nОпыт работы\nООО «Северный Пример»\nМенеджер по продажам\n"
                      "2019 — 2022\nКоманда 15 человек.\n\nООО «Южный Пример»\nСтажёр\n2017 — 2019\nРост на 40%.\n",
                      encoding="utf-8")
        task = self.prepare(path=str(cv))
        answer = file_answer(task["task_id"], name="Анна Пример", role="Менеджер", meta="", profile="Продажи.",
                             jobs=[{"title": "Менеджер по продажам", "company": "ООО «Северный Пример»",
                                    "period": "2019 — 2022", "duties": [], "results": ["Команда 15 человек."]},
                                   {"title": "Стажёр", "company": "ООО «Южный Пример»", "period": "2017 — 2019",
                                    "duties": [], "results": ["Рост на 40%."]}], education=[])
        self.assertTrue(Path(self.submit(task, answer)["file"]).is_file())

class McpTools(McpBase):
    def setUp(self):
        super().setUp()
        self.hh.resumes[RID] = resume()

    def test_prepare_submit_and_clean_through_the_server(self):
        [prepared] = self.calls(("recruiter_cv_prepare", {"resume_id": RID, "level": "L2"}))
        task_id = self.data(prepared)["task_id"]
        submitted, cleaned = self.calls(("recruiter_cv_submit", {"task_id": task_id, "answer": hh_answer(task_id)}),
                                        ("recruiter_cv_clean", {"resume_id": RID, "format": "docx"}))
        out = self.data(submitted)
        self.assertEqual(out["level"], "L2")
        self.assertIn("Кандидат A", everything(out["file"]))
        self.assertTrue(self.data(cleaned)["file"].endswith(".docx"))

    def test_a_refusal_lists_what_to_fix(self):
        [prepared] = self.calls(("recruiter_cv_prepare", {"resume_id": RID}))
        task_id = self.data(prepared)["task_id"]
        [refused] = self.calls(("recruiter_cv_submit", {"task_id": task_id,
                                                        "answer": hh_answer(task_id, profile="План 9 млн ₽.")}))
        self.assertTrue(refused.is_error)
        self.assertIn("9 млн", text(refused))


class HermesTools(HermesBase):
    def setUp(self):
        super().setUp()
        self.hh.resumes[RID] = resume()

    def test_the_plugins_model_writes_and_the_program_releases(self):
        self.answers(lambda task_id: hh_answer(task_id, profile="План 9 млн ₽."), hh_answer)
        out = self.hermes.call("recruiter_client_cv", {"resume_id": RID})
        self.assertEqual(out.get("attempts"), 2, out)
        self.assertIn("MEDIA:", out["next"])
        self.assertTrue(Path(out["file"]).is_file())

    def test_a_file_works_without_hh_settings(self):
        self.hermes.secrets.pop("HH_USER_AGENT")
        cv = Path(self.hermes.plugin_data_dir("hermes-recruiter")) / "inbox" / "cv.txt"   # the plugin's own inbox
        cv.parent.mkdir(parents=True, exist_ok=True)
        cv.write_text(FILE_TEXT, encoding="utf-8")
        out = self.hermes.call("recruiter_cv_clean", {"path": str(cv)})
        self.assertNotIn("000-00-66", everything(out["file"]))
        self.answers(file_answer)
        out = self.hermes.call("recruiter_client_cv", {"path": str(cv)})
        self.assertIn("Ирина Образцова", everything(out["file"]))

    def test_twice_unusable_answers_say_no_file_was_made(self):
        self.answers("нет", "нет")
        out = self.hermes.call("recruiter_client_cv", {"resume_id": RID})
        self.assertIn("No file was made", out["error"])


class Manifest(unittest.TestCase):
    def test_plugin_yaml_and_dependencies(self):
        root = Path(__file__).parent.parent
        manifest = (root / "plugin.yaml").read_text(encoding="utf-8")
        for name in ("recruiter_client_cv", "recruiter_cv_clean"):
            self.assertIn(f"- {name}", manifest)
        project = (root / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"pypdf', project)
        self.assertIn('"reportlab', project)
        self.assertTrue((root / "recruiter" / "cv" / "fonts" / "LICENSE").is_file())

    def test_the_plugin_installs_beside_the_pypdf_hermes_pins(self):
        """Hermes resolves a plugin's dependencies together with its own exact pins: 6.21.4 in 1.1.2, 7.2.0 on main since
        28.12.2026. A range without one of them makes the whole environment unsolvable, and the plugin does not load."""
        project = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        low, high = re.search(r'"pypdf>=(\d+),<(\d+)"', project).groups()
        for pinned in ("6.21.4", "7.2.0"):
            self.assertTrue(int(low) <= int(pinned.split(".")[0]) < int(high), pinned)


if __name__ == "__main__":
    unittest.main()
