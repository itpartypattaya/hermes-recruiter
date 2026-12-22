"""Grounded candidate summary (Codex review, finding 6: facts stay inside one place of the resume).

Requirements:
- a fact names one element of the resume (one job, one education); its organization, period and quotes are
  looked up inside that element only: a company of one job with the figures or the period of another is removed,
  even though each part exists somewhere in the resume;
- every number of the fact's text must stand in the same element (not in another job, not in the "[eN]" label
  the code added); a name in quotes too;
- a fact with nothing to check it against is removed; a reworded position stays with a warning;
- interview questions do not bring numbers or names the resume does not have; a bad question of a risk is removed,
  the risk stays;
- removed facts are listed for the model, not shown as facts; the report holds no score;
- the answer is bound to the task: the same document, the same text.
"""

import dataclasses
import json
import unittest
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.assess.source import from_hh_resume, from_text
from recruiter.assess.summary import numbers, prepare_summary, submit_summary

FIXTURES = Path(__file__).parent / "fixtures"


def resume(name="assess/resume_messy.json"):
    return from_hh_resume(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fact(text, element, organization=None, period=None, position=None, quotes=(), **extra):
    return {"text": text, "element": element, "organization": organization, "period": period,
            "position": position, "quotes": list(quotes), **extra}


GOOD = fact("Руководитель отдела продаж в ООО «Меню-Демо» с 2022 года, отдел из 7 менеджеров", "e2",
            organization='ООО "Меню-Демо"', period="2022-03 — по настоящее время",
            position="Руководитель отдела продаж", quotes=["Отдел из 7 менеджеров."])


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.resume = resume()
        self.prepared = prepare_summary(self.resume)

    def answer(self, profile=None, strengths=(), risks=(), questions=(), **changes):
        out = {"schema_version": "1.0", "kind": "summary", "task_id": self.prepared.task.id,
               "profile": [GOOD] if profile is None else list(profile), "strengths": list(strengths),
               "risks": list(risks), "questions": list(questions), "insufficient_evidence": [], "warnings": []}
        out.update(changes)
        return out

    def submit(self, answer, sources=None):
        return submit_summary(self.prepared.task, sources or [self.resume], answer)

    def test_prompt(self):
        prompt = self.prepared.prompt
        for text in (self.prepared.task.id, self.resume.text, "[e2] Опыт работы"):
            self.assertIn(text, prompt)
        self.assertNotIn("{{", prompt)

    def test_grounded_fact_is_kept_with_offsets(self):
        result = self.submit(json.dumps(self.answer(), ensure_ascii=False))
        self.assertEqual(len(result.profile), 1)
        kept = result.profile[0]
        q = kept.quotes[0]
        self.assertEqual(self.resume.text[q["start"]:q["end"]], "Отдел из 7 менеджеров.")
        e2 = self.resume.element("e2")
        self.assertTrue(e2.start <= q["start"] < q["end"] <= e2.end)
        self.assertEqual(result.dropped, [])

    def test_facts_glued_from_two_jobs_are_removed(self):
        glued = [
            # the company of e2 with the plan figure of e3, quoted from e3
            fact("В ООО «Меню-Демо» выполнение плана 112 %", "e2", organization='ООО "Меню-Демо"',
                 quotes=["Выполнение плана 112 %"]),
            # the same, attached to e3 instead: now the company is foreign
            fact("В ООО «Меню-Демо» выполнение плана 112 %", "e3", organization='ООО "Меню-Демо"',
                 quotes=["Выполнение плана 112 %"]),
            # the revenue growth of e2 told about the company of e3, quote of e3 is honest
            fact("Рост выручки на 30 % в ООО «Альфа-Рестотех»", "e3", organization="ООО «Альфа-Рестотех»",
                 quotes=["Продажи кассового ПО сетям ресторанов."]),
            # the period of e2 given to the job of e3
            fact("Ведущий менеджер в ООО «Альфа-Рестотех»", "e3", organization="ООО «Альфа-Рестотех»",
                 period="2022-03 — по настоящее время"),
        ]
        for item in glued:
            with self.subTest(text=item["text"], element=item["element"]):
                result = self.submit(self.answer(profile=[GOOD, item]))
                self.assertEqual(len(result.profile), 1)
                self.assertEqual(result.dropped[0]["text"], item["text"])

    def test_numbers_and_names_must_stand_in_the_element(self):
        bad = [
            fact("Университет примеров, выпуск 2011 года", "e6", organization="Университет примеров"),
            fact("Ведущий менеджер в ООО «Альфа-Рестотех» 3 года", "e3", organization="ООО «Альфа-Рестотех»"),
            fact("Работал с сетью «Гамма-Кафе»", "e3", organization="ООО «Альфа-Рестотех»"),
            fact("План 4 млн в ИП Примерный", "e4", organization="ИП Примерный"),
        ]
        for item in bad:
            with self.subTest(text=item["text"]):
                result = self.submit(self.answer(profile=[GOOD, item]))
                self.assertEqual([d["text"] for d in result.dropped], [item["text"]])
        ok = fact("Высшее образование: Университет примеров, 2009", "e6", organization="Университет примеров",
                  quotes=["Маркетинг, 2009"])
        self.assertEqual(len(self.submit(self.answer(profile=[ok])).profile), 1)

    def test_unknown_element_or_no_anchor_is_removed(self):
        for item in (fact("Опыт в «Меню-Демо»", "e42", organization='ООО "Меню-Демо"'),
                     fact("Коммуникабельна и целеустремлённа", "e10")):
            with self.subTest(text=item["text"]):
                result = self.submit(self.answer(profile=[GOOD], strengths=[item]))
                self.assertEqual((result.strengths, len(result.dropped)), ([], 1))

    def test_fact_without_anything_found_is_removed(self):
        """Codex review 3, finding 10: an anchor counts only when it is found; a position that is not in the
        resume alone confirms nothing."""
        item = fact("Руководит продажами", "e2", position="Директор по продажам")
        result = self.submit(self.answer(profile=[GOOD, item]))
        self.assertEqual(([f.text for f in result.profile], [d["text"] for d in result.dropped]),
                         ([GOOD["text"]], [item["text"]]))

    def test_reworded_position_is_kept_with_a_warning(self):
        item = fact("Руководит продажами в ООО «Меню-Демо»", "e2", organization='ООО "Меню-Демо"',
                    position="Директор по продажам")
        result = self.submit(self.answer(profile=[GOOD, item]))
        self.assertEqual(len(result.profile), 2)
        self.assertIn("position_not_found", result.profile[1].notes)
        self.assertIn("должность «Директор по продажам» не найдена дословно", result.report())

    def test_questions_do_not_bring_new_numbers_or_names(self):
        # a risk now needs a quote found in the resume (Codex review 3, finding 10)
        risk = fact("Короткий срок в ИП Примерный", "e4", organization="ИП Примерный", period="2018-09 — 2019-05",
                    quotes=["Период: 2018-09 — 2019-05"], question="Почему ушли из ИП Примерный через 3 месяца?")
        questions = ["Как вы строили отдел в «Меню-Демо»?", "Почему ушли из «Гамма-Кафе»?",
                     "Какой был план в 2020 году?", "Как устроена работа с сетями ресторанов?"]
        result = self.submit(self.answer(risks=[risk], questions=questions))
        self.assertEqual(len(result.risks), 1)
        self.assertIsNone(result.risks[0].question)
        self.assertEqual(result.questions, [questions[0], questions[3]])
        self.assertEqual(sorted(d["section"] for d in result.dropped), ["questions", "questions", "risks.question"])

    def test_structure_errors_are_refused(self):
        risk_without_question = fact("Короткий срок", "e4", organization="ИП Примерный")
        too_many_quotes = dict(GOOD, quotes=["a", "b", "c", "d"])
        for answer in (self.answer(risks=[risk_without_question]), self.answer(profile=[too_many_quotes]),
                       self.answer(profile=[dict(GOOD, element=2)]), dict(self.answer(), questions="вопрос"),
                       self.answer(task_id="0" * 24), self.answer(kind="fit"), "не JSON"):
            with self.subTest(answer=str(answer)[:50]), self.assertRaises(Rejected) as ctx:
                self.submit(answer)
            self.assertEqual(ctx.exception.code, "invalid_output")

    def test_removed_facts_are_listed_not_shown_and_there_is_no_score(self):
        bad = fact("План 4 млн в ИП Примерный", "e4", organization="ИП Примерный")
        report = self.submit(self.answer(profile=[GOOD, bad])).report()
        self.assertIn("УБРАНО ПРОГРАММОЙ: 1", report)
        self.assertNotIn("План 4 млн", report)                     # a removed fact is not shown as a fact
        self.assertIn("«Отдел из 7 менеджеров.» (e2)", report)
        self.assertNotIn("балл", report.lower())

    def test_bound_to_the_task(self):
        with self.assertRaises(Rejected) as ctx:            # another document (Codex review 3, finding 9)
            self.submit(self.answer(), sources=[resume("hh/resume_full.json")])
        self.assertEqual(ctx.exception.code, "wrong_task")
        with self.assertRaises(Rejected) as ctx:            # the same document, its text changed
            self.submit(self.answer(), sources=[dataclasses.replace(self.resume, text=self.resume.text + " ")])
        self.assertEqual(ctx.exception.code, "stale_task")


class ReviewThreeTest(unittest.TestCase):
    """Codex review 3 of the merged code: findings 9 and 10 reproduced on the summary."""

    def setUp(self):
        self.resume = resume()

    @staticmethod
    def answer(prepared, profile=(), risks=(), questions=()):
        return {"schema_version": "1.0", "kind": "summary", "task_id": prepared.task.id, "profile": list(profile),
                "strengths": [], "risks": list(risks), "questions": list(questions), "insufficient_evidence": [],
                "warnings": []}

    def test_risk_without_a_found_quote_is_not_confirmed(self):
        prepared = prepare_summary(self.resume)
        invented = fact("Получала дисциплинарные взыскания", "e3", position="Старший менеджер", question=None)
        org_only = fact("Конфликты с руководством", "e3", organization="ООО «Альфа-Рестотех»", question=None)
        quoted = fact("Короткий срок в ИП Примерный", "e4", organization="ИП Примерный",
                      quotes=["Период: 2018-09 — 2019-05"], question="Почему ушли из ИП Примерный?")
        result = submit_summary(prepared.task, [self.resume], self.answer(prepared, risks=[invented, org_only, quoted]))
        self.assertEqual([f.text for f in result.risks], [quoted["text"]])
        self.assertEqual(sorted(d["text"] for d in result.dropped), sorted([invented["text"], org_only["text"]]))

    def test_plain_text_bundle_needs_one_continuous_quote(self):
        text = ("ООО «Альфа-Плюс», менеджер по продажам, 2015 — 2017. Выполнение плана 90 %.\n"
                "ООО «Бета-Трейд», руководитель группы, 2018 — 2023. Рост выручки на 40 %.")
        source = from_text("resume", "file:resume-1", text)
        prepared = prepare_summary(source)
        glued = fact("Руководитель группы в ООО «Альфа-Плюс» в 2018 — 2023, рост выручки на 40 %", "e1",
                     organization="ООО «Альфа-Плюс»", period="2018 — 2023", quotes=["Рост выручки на 40 %."])
        honest = fact("Руководитель группы в ООО «Бета-Трейд», 2018 — 2023", "e1", organization="ООО «Бета-Трейд»",
                      period="2018 — 2023", quotes=["ООО «Бета-Трейд», руководитель группы, 2018 — 2023."])
        figure_glued = fact("В ООО «Бета-Трейд» план выполнен на 90 %", "e1", organization="ООО «Бета-Трейд»",
                            quotes=["ООО «Бета-Трейд», руководитель группы, 2018 — 2023."])
        result = submit_summary(prepared.task, [source], self.answer(prepared, profile=[glued, honest, figure_glued]))
        self.assertEqual([f.text for f in result.profile], [honest["text"]])
        self.assertEqual([f.text for f in result.to_check], [glued["text"], figure_glued["text"]])
        self.assertIn("ТРЕБУЕТ ПРОВЕРКИ", result.report())

    def test_a_number_is_checked_with_what_it_counts(self):
        text = ("ООО «Альфа-Плюс», руководитель группы. Рост продаж на 30%, команда 5 человек. Штат: 12. За 2022 150 "
                "сделок. Вёл 3 крупных проекта, за 6 мес. вывел 15 розничных магазинов. Стажировка до 18 мая.")
        source = from_text("resume", "file:resume-2", text)
        prepared = prepare_summary(source)

        def told(line):
            item = fact(line, "e1", organization="ООО «Альфа-Плюс»", quotes=[text])
            result = submit_summary(prepared.task, [source], self.answer(prepared, profile=[item]))
            return len(result.profile), [r for d in result.dropped for r in d["reasons"]]
        kept, reasons = told("Руководил командой из 30 человек")
        self.assertEqual(kept, 0)
        self.assertIn("30", reasons[0])
        for invented in ("Падение продаж на 30%", "30 в подчинении", "Команда из 30 и более человек", "Закрыл 18 сделок",
                         "Нанял 15 человек"):
            self.assertEqual(told(invented)[0], 0, invented)
        for honest in ("Руководил командой из 5 человек", "Рост продаж на 30%", "В штате 12 сотрудников",
                       "150 сделок за 2022 год", "Вёл 3 проекта", "Открыл 15 магазинов", "Вывел магазины за 6 месяцев",
                       "5 в подчинении"):
            self.assertEqual(told(honest), (1, []), honest)

    def test_a_strength_needs_a_quote_as_a_risk_does(self):
        prepared = prepare_summary(self.resume)
        claimed = fact("Свободно владеет английским и немецким", "e3", organization="ООО «Альфа-Рестотех»")
        shown = fact("Перевыполняет план", "e3", organization="ООО «Альфа-Рестотех»", quotes=["Выполнение плана 112 %"])
        answer = {**self.answer(prepared), "strengths": [claimed, shown]}
        result = submit_summary(prepared.task, [self.resume], answer)
        self.assertEqual([f.text for f in result.strengths], [shown["text"]])
        self.assertIn("a strength needs a quote", result.dropped[0]["reasons"][0])
        self.assertIn("Сильная сторона или риск без цитаты", prepared.prompt)

    def test_numbers_keep_decimals_and_groups(self):
        """Codex review 3, finding 4: "30" must not match inside "0,30"."""
        self.assertEqual(numbers("Рост 0,30 % и 1.5 млн, оклад 120 000 руб., 2019-02"),
                         {"0.30", "1.5", "120000", "2019", "02"})


if __name__ == "__main__":
    unittest.main()
