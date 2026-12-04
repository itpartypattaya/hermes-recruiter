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
- removed facts are listed for the model, not shown as facts; the match with the vacancy in the report comes from
  the code's fit result for the same resume;
- the answer is bound to the task (and to the card version when a card was given).
"""

import dataclasses
import json
import unittest
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.assess.cards import StoredCard
from recruiter.assess.fit import prepare_fit, submit_fit
from recruiter.assess.source import from_hh_resume, from_text
from recruiter.assess.summary import numbers, prepare_summary, submit_summary
from recruiter.core.scorecard import Card
from tests.test_assess_fit import CARD, answer_for

FIXTURES = Path(__file__).parent / "fixtures"


def resume(name="assess/resume_messy.json"):
    return from_hh_resume(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fact(text, element, organization=None, period=None, position=None, quotes=(), **extra):
    return {"text": text, "element": element, "organization": organization, "period": period,
            "position": position, "quotes": list(quotes), **extra}


GOOD = fact("Руководитель отдела продаж в ООО «Кровля-Демо» с 2022 года, отдел из 7 менеджеров", "e2",
            organization='ООО "Кровля-Демо"', period="2022-03 — по настоящее время",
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

    def submit(self, answer, sources=None, stored=None):
        return submit_summary(self.prepared.task, sources or [self.resume], answer, stored)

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
            fact("В ООО «Кровля-Демо» выполнение плана 112 %", "e2", organization='ООО "Кровля-Демо"',
                 quotes=["Выполнение плана 112 %"]),
            # the same, attached to e3 instead: now the company is foreign
            fact("В ООО «Кровля-Демо» выполнение плана 112 %", "e3", organization='ООО "Кровля-Демо"',
                 quotes=["Выполнение плана 112 %"]),
            # the revenue growth of e2 told about the company of e3, quote of e3 is honest
            fact("Рост выручки на 30 % в ООО «Альфа-Стройснаб»", "e3", organization="ООО «Альфа-Стройснаб»",
                 quotes=["Продажи кровли и фасадов застройщикам."]),
            # the period of e2 given to the job of e3
            fact("Ведущий менеджер в ООО «Альфа-Стройснаб»", "e3", organization="ООО «Альфа-Стройснаб»",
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
            fact("Ведущий менеджер в ООО «Альфа-Стройснаб» 3 года", "e3", organization="ООО «Альфа-Стройснаб»"),
            fact("Работал с сетью «Гамма-Строй»", "e3", organization="ООО «Альфа-Стройснаб»"),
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
        for item in (fact("Опыт в «Кровля-Демо»", "e42", organization='ООО "Кровля-Демо"'),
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
        item = fact("Руководит продажами в ООО «Кровля-Демо»", "e2", organization='ООО "Кровля-Демо"',
                    position="Директор по продажам")
        result = self.submit(self.answer(profile=[GOOD, item]))
        self.assertEqual(len(result.profile), 2)
        self.assertIn("position_not_found", result.profile[1].notes)
        self.assertIn("должность «Директор по продажам» не найдена дословно", result.report())

    def test_questions_do_not_bring_new_numbers_or_names(self):
        # a risk now needs a quote found in the resume (Codex review 3, finding 10)
        risk = fact("Короткий срок в ИП Примерный", "e4", organization="ИП Примерный", period="2018-09 — 2019-05",
                    quotes=["Период: 2018-09 — 2019-05"], question="Почему ушли из ИП Примерный через 3 месяца?")
        questions = ["Как вы строили отдел в «Кровля-Демо»?", "Почему ушли из «Гамма-Строй»?",
                     "Какой был план в 2020 году?", "Как устроена работа с застройщиками?"]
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

    def test_report_takes_the_match_from_the_fit_result(self):
        stored = StoredCard("900000101", 1, Card.from_dict(CARD))
        prepared_fit = prepare_fit(stored, self.resume)
        fit = submit_fit(prepared_fit.task, stored, [self.resume], answer_for(prepared_fit))
        bad = fact("План 4 млн в ИП Примерный", "e4", organization="ИП Примерный")
        result = self.submit(self.answer(profile=[GOOD, bad]))
        report = result.report(fit)
        self.assertIn("СООТВЕТСТВИЕ ВАКАНСИИ", report)
        self.assertIn("балл 95/100", report)
        self.assertIn("УБРАНО ПРОГРАММОЙ: 1", report)
        self.assertNotIn("План 4 млн", report)                     # a removed fact is not shown as a fact
        self.assertIn("«Отдел из 7 менеджеров.» (e2)", report)
        other = resume("hh/resume_full.json")
        prepared_other = prepare_fit(stored, other)
        other_answer = answer_for(prepared_other, people_management=("insufficient", []),
                                  sales_management=("insufficient", []), crm=("insufficient", []),
                                  english=("insufficient", []), b2b_sales=("supported", ["B2B-продажи стройматериалов"]))
        other_answer["findings"] = []
        other_fit = submit_fit(prepared_other.task, stored, [other], other_answer)
        with self.assertRaises(ValueError):
            result.report(other_fit)

    def test_bound_to_the_task_and_the_card(self):
        with self.assertRaises(Rejected) as ctx:            # another document (Codex review 3, finding 9)
            self.submit(self.answer(), sources=[resume("hh/resume_full.json")])
        self.assertEqual(ctx.exception.code, "wrong_task")
        with self.assertRaises(Rejected) as ctx:            # the same document, its text changed
            self.submit(self.answer(), sources=[dataclasses.replace(self.resume, text=self.resume.text + " ")])
        self.assertEqual(ctx.exception.code, "stale_task")
        stored = StoredCard("900000101", 1, Card.from_dict(CARD))
        with_card = prepare_summary(self.resume, stored)
        self.assertIn("Руководство отделом продаж", with_card.prompt)
        answer = dict(self.answer(), task_id=with_card.task.id)
        with self.assertRaises(Rejected) as ctx:
            submit_summary(with_card.task, [self.resume], answer)        # the card is not given back
        self.assertEqual(ctx.exception.code, "stale_task")
        self.assertEqual(len(submit_summary(with_card.task, [self.resume], answer, stored).profile), 1)


class ReviewThreeTest(unittest.TestCase):
    """Codex review 3 of the merged code: findings 5, 9 and 10 reproduced on the summary."""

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
        org_only = fact("Конфликты с руководством", "e3", organization="ООО «Альфа-Стройснаб»", question=None)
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

    def test_report_checks_the_resume_and_the_card_of_the_fit(self):
        stored = StoredCard("900000101", 1, Card.from_dict(CARD))
        prepared_fit = prepare_fit(stored, self.resume)
        fit = submit_fit(prepared_fit.task, stored, [self.resume], answer_for(prepared_fit))
        same_text = dataclasses.replace(self.resume, ref="hh-resume:d0d0d0d0d0d0d0d0d0d0d0d0d0d0a102")
        prepared = prepare_summary(same_text)
        summary = submit_summary(prepared.task, [same_text], self.answer(prepared, profile=[GOOD]))
        with self.assertRaises(ValueError):
            summary.report(fit)                                  # another resume with the same text
        other_card = StoredCard("900000101", 2, Card.from_dict(dict(CARD, title="Другая карточка")))
        prepared = prepare_summary(self.resume, other_card)
        summary = submit_summary(prepared.task, [self.resume], self.answer(prepared, profile=[GOOD]), other_card)
        with self.assertRaises(ValueError):
            summary.report(fit)                                  # the summary is for another card version
        prepared = prepare_summary(self.resume, stored)
        summary = submit_summary(prepared.task, [self.resume], self.answer(prepared, profile=[GOOD]), stored)
        self.assertIn("СООТВЕТСТВИЕ ВАКАНСИИ", summary.report(fit))

    def test_numbers_keep_decimals_and_groups(self):
        """Codex review 3, finding 4: "30" must not match inside "0,30"."""
        self.assertEqual(numbers("Рост 0,30 % и 1.5 млн, оклад 120 000 руб., 2019-02"),
                         {"0.30", "1.5", "120000", "2019", "02"})

    def test_protected_attribute_facts_are_removed(self):
        prepared = prepare_summary(self.resume)
        item = fact("Готова к командировкам, без детей", "e1", quotes=["Командировки: готов к редким командировкам"])
        question = "Как вы совмещаете работу и наличие детей?"
        result = submit_summary(prepared.task, [self.resume],
                                self.answer(prepared, profile=[GOOD, item], questions=[question]))
        self.assertEqual((len(result.profile), result.questions), (1, []))
        self.assertTrue(all("not a selection criterion" in " ".join(d["reasons"]) for d in result.dropped))


if __name__ == "__main__":
    unittest.main()
