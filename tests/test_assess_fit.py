"""Fit of a candidate to the criteria card (Codex review, finding 5).

Requirements:
- the task is bound to the card version and to the resume snapshot: an answer is taken only for a task issued
  under the same employer account, with the same task id, the same card version and the same resume text;
- the criteria of the answer are exactly the card's: none missing, none added, none twice;
- the score, the coverage and the knock-outs are the code's; a score the model sends is ignored;
- a criterion claimed as met without a quote found in the resume is insufficient and goes to a human;
- a knock-out fires only on a contradiction or an absence shown by a quote; under half the weight covered there
  is no score;
- garbage of any shape is refused with reasons, never crashes;
- a finding needs evidence for every source role, as the prompt asks: a fit has one role (the resume), so one quote
  (or one absence) is enough, and a finding with no evidence is refused.
The resume is the synthetic fixture tests/fixtures/assess/resume_messy.json.
"""

import copy
import dataclasses
import json
import tempfile
import unittest
from pathlib import Path

from recruiter.assess import Rejected, cards, task
from recruiter.assess.fit import prepare_fit, submit_fit
from recruiter.assess.pair import prepare_pair
from recruiter.assess.source import from_hh_resume, from_text
from recruiter.assess.summary import prepare_summary
from recruiter.core.scorecard import Card
from recruiter.core.state import State

FIXTURES = Path(__file__).parent / "fixtures"
EMPLOYER = "900001"
VACANCY_ID = "900000101"

CARD = {
    "title": "Руководитель отдела продаж (ПО для ресторанов)",
    "instructions": "Смотри на результаты отдела.",
    "criteria": [
        {"id": "people_management", "label": "Есть опыт руководства людьми", "kind": "knockout",
         "basis": "experience", "hint": "Руководил отделом, группой или направлением с подчинёнными."},
        {"id": "sales_management", "label": "Руководство отделом продаж", "kind": "required", "weight": 40},
        {"id": "b2b_sales", "label": "Продажи компаниям (B2B)", "kind": "required", "weight": 30},
        {"id": "crm", "label": "Внедрение CRM", "kind": "preferred", "weight": 20},
        {"id": "english", "label": "Английский для переписки", "kind": "preferred", "weight": 10},
        {"id": "short_tenure", "label": "Меньше года на нескольких местах подряд", "kind": "red_flag"},
    ],
}


def resume_source(raw=None):
    return from_hh_resume(raw or json.loads((FIXTURES / "assess/resume_messy.json").read_text(encoding="utf-8")))


def answer_for(prepared, **criteria):
    """A sound answer; keyword arguments replace the (status, quotes) of a criterion."""
    judged = {
        "people_management": ("supported", ["Отдел из 7 менеджеров."]),
        "sales_management": ("supported", ["Должность: Руководитель отдела продаж"]),
        "b2b_sales": ("supported", ["Продажи кассового ПО сетям ресторанов."]),
        "crm": ("supported", ["Внедрила CRM и регламент обработки заявок."]),
        "english": ("partial", ["Английский — B1 — Средний"]),
        "short_tenure": ("missing", []),
    }
    judged.update(criteria)
    return {
        "schema_version": "1.0", "kind": "fit", "task_id": prepared.task.id, "score": None, "score_is_advisory": True,
        "criteria": [{"criterion_id": cid, "evidence_status": status, "explanation": "Кратко.", "quotes": quotes}
                     for cid, (status, quotes) in judged.items()],
        "verdict": "Профиль близок к карточке; уточнить масштаб отдела.",
        "findings": [{
            "finding_id": "finding_1", "fact_key": "team_size", "category": "clarification", "severity": "low",
            "confidence": 0.6, "title": "Размер отдела", "explanation": "Отдел небольшой.",
            "recommended_question": "Как менялся состав отдела?",
            "evidence": [{"role": "resume", "document_id": "x", "version_id": "y", "quote": "Отдел из 7 менеджеров.",
                          "absence_reason": None, "start": None, "end": None},
                         {"role": "resume", "document_id": "x", "version_id": "y",
                          "quote": "Рост выручки на 30 % за 2023 год.", "absence_reason": None, "start": None,
                          "end": None}],
        }],
        "insufficient_evidence": [],
        "warnings": [],
    }


class FitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "state.sqlite")
        self.stored, _ = cards.save(self.state, EMPLOYER, VACANCY_ID, Card.from_dict(CARD))
        self.resume = resume_source()
        self.prepared = prepare_fit(self.stored, self.resume)

    def tearDown(self):
        self.state.close()
        self.tmp.cleanup()

    def submit(self, answer, stored=None, sources=None):
        return submit_fit(self.prepared.task, stored or self.stored, [self.resume] if sources is None else sources,
                          answer)

    def reasons(self, answer, **kwargs):
        with self.assertRaises(Rejected) as ctx:
            self.submit(answer, **kwargs)
        return ctx.exception

    def test_prompt(self):
        prompt = self.prepared.prompt
        self.assertIn(self.prepared.task.id, prompt)
        self.assertIn(self.resume.text, prompt)
        for c in CARD["criteria"]:
            self.assertIn(c["id"], prompt)
        self.assertIn("Смотри на результаты отдела.", prompt)
        self.assertNotIn("{{", prompt)
        self.assertNotIn("<<<ИСТОЧНИК vacancy", prompt)
        self.assertNotIn('"weight"', prompt)                        # the model judges, the code weighs
        vacancy = from_text("vacancy", f"hh-vacancy:{VACANCY_ID}", "Ищем РОП в Новосибирске.", "vacancy")
        with_vacancy = prepare_fit(self.stored, self.resume, vacancy)
        self.assertIn("<<<ИСТОЧНИК vacancy", with_vacancy.prompt)
        self.assertIn("(resume, vacancy)", with_vacancy.prompt)
        self.assertNotEqual(with_vacancy.task.id, self.prepared.task.id)
        self.assertEqual(prepare_fit(self.stored, self.resume).task, self.prepared.task)

    def test_score_is_computed_by_the_code(self):
        answer = answer_for(self.prepared)
        answer["score"] = 10                                          # the model's number is not used
        result = self.submit(json.dumps(answer, ensure_ascii=False))
        sc = result.scorecard
        self.assertEqual((sc.score, sc.coverage, sc.outcome), (95, 1.0, "scored"))   # 40+30+20+10*0.5
        self.assertIn("model_score_ignored", result.warnings)
        self.assertEqual(result.card, self.stored.ref)
        self.assertEqual(result.resume["digest"], self.resume.digest)
        quote = result.details["crm"]["quotes"][0]
        self.assertEqual(self.resume.text[quote["start"]:quote["end"]], "Внедрила CRM и регламент обработки заявок.")
        ev = result.findings[0]["evidence"][0]
        self.assertEqual((ev["document_id"], ev["start"] is not None), (self.resume.ref, True))
        report = result.report()
        self.assertIn("БАЛЛ: 95/100", report)
        self.assertIn("Решение всегда за рекрутером", report)
        self.assertIn("версия 1", report)
        json.dumps(result.to_dict(), ensure_ascii=False)              # storable as it is

    def test_claim_without_a_quote_found_goes_to_a_human(self):
        answer = answer_for(self.prepared,
                            sales_management=("supported", ["Руководила отделом из 25 человек с 2015 года"]))
        result = self.submit(answer)
        sc = result.scorecard
        self.assertEqual(sc.review, ["sales_management"])
        self.assertEqual(sc.criteria[1].status, "insufficient")
        self.assertEqual(sc.coverage, 0.6)
        self.assertEqual(sc.score, 92)                                # (30 + 20 + 5) / 60
        self.assertIn("ungrounded_criterion_quote:sales_management", result.warnings)
        self.assertIn("НА РУЧНУЮ ПРОВЕРКУ", result.report())
        self.assertIn("⚠ не найдена в резюме", result.report())

    def test_no_score_under_half_the_weight(self):
        answer = answer_for(self.prepared, sales_management=("insufficient", []), b2b_sales=("supported", []))
        sc = self.submit(answer).scorecard
        self.assertEqual((sc.score, sc.coverage), (None, 0.3))
        self.assertIn("Балл не выставлен", self.submit(answer).report())

    def test_knockout_needs_explicit_evidence(self):
        # Requirement changed by Codex review 3, finding 4: a real line about something else ("Должность: Менеджер
        # по продажам" for "experience of managing people") no longer knocks out; it goes to a human.
        unrelated = self.submit(answer_for(self.prepared,
                                           people_management=("missing", ["Должность: Менеджер по продажам"])))
        self.assertEqual((unrelated.scorecard.knocked_out, unrelated.scorecard.review), ([], ["people_management"]))
        self.assertIn("цитаты не говорят о самом критерии", unrelated.report())
        answer = answer_for(self.prepared, people_management=("conflicting", ["Отдел из 7 менеджеров."]))
        result = self.submit(answer)
        self.assertEqual((result.scorecard.knocked_out, result.scorecard.outcome), (["people_management"], "knockout"))
        self.assertIn("KNOCK-OUT", result.report())
        unclear = self.submit(answer_for(self.prepared, people_management=("missing", [])))
        self.assertEqual((unclear.scorecard.knocked_out, unclear.scorecard.review), ([], ["people_management"]))

    def test_red_flag_with_a_quote(self):
        result = self.submit(answer_for(self.prepared, short_tenure=("supported", ["Период: 2018-09 — 2019-05"])))
        self.assertEqual(result.scorecard.flags, ["short_tenure"])
        self.assertIn("КРАСНЫЕ ФЛАГИ", result.report())

    def test_criteria_must_be_exactly_the_cards(self):
        missing = answer_for(self.prepared)
        missing["criteria"] = missing["criteria"][:-1]
        self.assertIn("criteria missing from the answer: ['short_tenure']", " ".join(self.reasons(missing).reasons))
        extra = answer_for(self.prepared)
        extra["criteria"].append({"criterion_id": "age", "evidence_status": "supported", "explanation": "x",
                                  "quotes": []})
        self.assertIn("'age' is not in the card", " ".join(self.reasons(extra).reasons))
        twice = answer_for(self.prepared)
        twice["criteria"][-1] = dict(twice["criteria"][0])
        self.assertIn("people_management is listed twice", " ".join(self.reasons(twice).reasons))

    def test_answer_must_name_this_task(self):
        other = answer_for(self.prepared)
        other["task_id"] = "f" * 24
        self.assertIn("task_id", " ".join(self.reasons(other).reasons))
        wrong_kind = answer_for(self.prepared)
        wrong_kind["kind"] = "resume_vacancy"
        self.assertIn("kind must be fit", " ".join(self.reasons(wrong_kind).reasons))

    def test_changed_resume_or_card_version_is_stale(self):
        raw = json.loads((FIXTURES / "assess/resume_messy.json").read_text(encoding="utf-8"))
        raw["experience"][0]["description"] = "Отдел из 12 менеджеров."
        self.assertEqual(self.reasons(answer_for(self.prepared), sources=[resume_source(raw)]).code, "stale_task")
        v2 = cards.edit(self.state, EMPLOYER, VACANCY_ID, [{"op": "update", "id": "crm", "set": {"weight": 25}}])
        self.assertEqual(self.reasons(answer_for(self.prepared), stored=v2).code, "stale_task")
        v1 = cards.load(self.state, EMPLOYER, VACANCY_ID, 1)
        self.assertEqual(self.submit(answer_for(self.prepared), stored=v1).card["version"], 1)
        self.assertEqual(self.reasons(answer_for(self.prepared), sources=[]).code, "wrong_task")

    def test_only_an_issued_task_is_answered(self):
        with self.assertRaises(Rejected) as ctx:
            task.load(self.state, EMPLOYER, self.prepared.task.id, "fit")
        self.assertEqual(ctx.exception.code, "unknown_task")
        task.issue(self.state, EMPLOYER, self.prepared.task, now=1.0)
        task.issue(self.state, EMPLOYER, self.prepared.task, now=2.0)            # issuing again changes nothing
        loaded = task.load(self.state, EMPLOYER, self.prepared.task.id, "fit")
        self.assertEqual(loaded, self.prepared.task)
        self.assertEqual(submit_fit(loaded, self.stored, [self.resume], answer_for(self.prepared)).scorecard.score, 95)
        for employer, kind, task_id in (("900002", "fit", self.prepared.task.id),
                                        (EMPLOYER, "pair", self.prepared.task.id),
                                        (EMPLOYER, "fit", None)):
            with self.subTest(employer=employer, kind=kind), self.assertRaises(Rejected) as ctx:
                task.load(self.state, employer, task_id, kind)
            self.assertEqual(ctx.exception.code, "unknown_task")
        other = from_hh_resume(json.loads((FIXTURES / "hh/resume_full.json").read_text(encoding="utf-8")), "resume_a")
        pair = prepare_pair(other, from_hh_resume(
            json.loads((FIXTURES / "assess/resume_messy.json").read_text(encoding="utf-8")), "resume_b"))
        with self.assertRaises(Rejected) as ctx:
            submit_fit(pair.task, self.stored, [self.resume], answer_for(self.prepared))
        self.assertEqual(ctx.exception.code, "wrong_task")
        # a summary task for the same resume and card is not a fit task either
        summary = prepare_summary(self.resume, self.stored)
        answer = dict(answer_for(self.prepared), task_id=summary.task.id)
        with self.assertRaises(Rejected) as ctx:
            submit_fit(summary.task, self.stored, [self.resume], answer)
        self.assertEqual(ctx.exception.code, "wrong_task")

    def test_garbage_is_refused_not_crashed_on(self):
        shapes = [
            "не JSON", "[]", {"kind": "fit"},
            dict(answer_for(self.prepared), criteria=5),
            dict(answer_for(self.prepared), criteria=["x"]),
            dict(answer_for(self.prepared), findings="нет"),
            dict(answer_for(self.prepared), verdict=""),
        ]
        bad_quotes = answer_for(self.prepared)
        bad_quotes["criteria"][0]["quotes"] = "Отдел из 7 менеджеров."
        too_many_quotes = answer_for(self.prepared)
        too_many_quotes["criteria"][0]["quotes"] = ["Отдел из 7 менеджеров."] * 9
        bad_status = answer_for(self.prepared)
        bad_status["criteria"][0]["evidence_status"] = "insufficient_evidence"
        bad_finding = answer_for(self.prepared)
        bad_finding["findings"][0]["evidence"] = []
        for shape in shapes + [bad_quotes, too_many_quotes, bad_status, bad_finding]:
            with self.subTest(shape=str(shape)[:60]):
                self.assertEqual(self.reasons(copy.deepcopy(shape)).code, "invalid_output")

    def test_a_finding_with_one_quote_from_the_resume_is_what_the_prompt_asks_and_is_taken(self):
        self.assertIn("каждой роли источника (resume)", self.prepared.prompt)
        answer = answer_for(self.prepared)
        answer["findings"][0]["evidence"] = answer["findings"][0]["evidence"][:1]
        result = self.submit(answer)
        self.assertEqual([e["quote"] for e in result.findings[0]["evidence"]], ["Отдел из 7 менеджеров."])
        absent = answer_for(self.prepared)
        absent["findings"][0]["evidence"] = [{"role": "resume", "document_id": "x", "version_id": "y", "quote": None,
                                              "absence_reason": "Размер отдела в резюме не назван.", "start": None,
                                              "end": None}]
        self.assertEqual(len(self.submit(absent).findings), 1)

    def test_ungrounded_finding_quote_is_flagged(self):
        answer = answer_for(self.prepared)
        answer["findings"][0]["evidence"][1]["quote"] = "Рост выручки на 300 % за 2023 год."
        result = self.submit(answer)
        self.assertIn("ungrounded_quote:finding_1", result.warnings)
        self.assertIn("⚠ Цитата не найдена", result.report())


LOCATION_CARD = {
    "title": "Менеджер по продажам (Москва)",
    "criteria": [
        {"id": "location", "label": "Готов работать в Москве", "kind": "knockout", "basis": "location",
         "hint": "Город проживания или готовность к переезду."},
        {"id": "b2b_sales", "label": "Продажи компаниям (B2B)", "kind": "required", "weight": 60},
        {"id": "crm", "label": "Внедрение CRM", "kind": "preferred", "weight": 40},
    ],
}


class ReviewThreeTest(unittest.TestCase):
    """Codex review 3 of the merged code: findings 4, 5, 9, 11 and 12 reproduced on the fit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "state.sqlite")
        self.resume = resume_source()

    def tearDown(self):
        self.state.close()
        self.tmp.cleanup()

    def prepare(self, card_data):
        stored, _ = cards.save(self.state, EMPLOYER, VACANCY_ID, Card.from_dict(card_data))
        return stored, prepare_fit(stored, self.resume)

    @staticmethod
    def answer(prepared, judged):
        return {"schema_version": "1.0", "kind": "fit", "task_id": prepared.task.id, "score": None,
                "score_is_advisory": True,
                "criteria": [{"criterion_id": cid, "evidence_status": status, "explanation": "Кратко.",
                              "quotes": quotes} for cid, status, quotes in judged],
                "verdict": "Нейтральный вывод.", "findings": [], "insufficient_evidence": [], "warnings": []}

    def location_answer(self, prepared, status, quotes):
        return self.answer(prepared, [("location", status, quotes),
                                      ("b2b_sales", "supported", ["Продажи кассового ПО сетям ресторанов."]),
                                      ("crm", "supported", ["Внедрила CRM и регламент обработки заявок."])])

    def test_knockout_needs_explicit_evidence_in_one_place(self):
        stored, prepared = self.prepare(LOCATION_CARD)
        cases = {
            "one real unrelated quote and one that is not there": [
                "Продажи кассового ПО сетям ресторанов.", "Отказалась от переезда в Москву."],
            "two real quotes from two different places": ["Переезд: не готов к переезду", "Период: 2019-06 — 2022-02"],
            "one real quote that says nothing about the reason": ["Продажи кассового ПО сетям ресторанов."],
        }
        for name, quotes in cases.items():
            for status in ("conflicting", "missing"):
                with self.subTest(case=name, status=status):
                    result = submit_fit(prepared.task, stored, [self.resume],
                                        self.location_answer(prepared, status, quotes))
                    self.assertEqual(result.scorecard.knocked_out, [])
                    self.assertIn("location", result.scorecard.review)
        proper = submit_fit(prepared.task, stored, [self.resume], self.location_answer(
            prepared, "conflicting", ["Город: Новосибирск", "Переезд: не готов к переезду"]))
        self.assertEqual(proper.scorecard.knocked_out, ["location"])

    def test_knockout_quote_spanning_two_elements_does_not_count_as_one_place(self):
        stored, prepared = self.prepare(LOCATION_CARD)
        e1, e2 = self.resume.elements[0], self.resume.elements[1]
        # A single quote starting in e1 (with location evidence) and crossing the \n\n boundary into e2
        loc_idx = self.resume.text.index("Город: Новосибирск")
        cross = self.resume.text[loc_idx:e2.start + 35]
        self.assertIn("\n\n", cross)
        result = submit_fit(prepared.task, stored, [self.resume],
                            self.location_answer(prepared, "conflicting", [cross]))
        self.assertEqual(result.scorecard.knocked_out, [])
        self.assertIn("location", result.scorecard.review)

    def test_silence_is_not_a_zero(self):
        stored, prepared = self.prepare(LOCATION_CARD)
        result = submit_fit(prepared.task, stored, [self.resume], self.answer(
            prepared, [("location", "insufficient", []), ("b2b_sales", "missing", []), ("crm", "missing", [])]))
        self.assertEqual((result.scorecard.score, result.scorecard.coverage), (None, 0.0))
        self.assertEqual(result.scorecard.outcome, "review")

    def test_answer_is_bound_to_the_resume_id(self):
        stored, prepared = self.prepare(LOCATION_CARD)
        same_text = dataclasses.replace(self.resume, ref="hh-resume:d0d0d0d0d0d0d0d0d0d0d0d0d0d0a102")
        answer = self.location_answer(prepared, "insufficient", [])
        with self.assertRaises(Rejected) as ctx:
            submit_fit(prepared.task, stored, [same_text], answer)
        self.assertEqual(ctx.exception.code, "wrong_task")

    def test_criteria_are_checked_before_any_clipping(self):
        many = {"title": "Двадцать критериев", "criteria": [
            {"id": f"c{i:02d}", "label": f"Навык номер {i}", "kind": "preferred", "weight": 5} for i in range(1, 21)]}
        stored, prepared = self.prepare(many)
        judged = [(f"c{i:02d}", "supported", ["Отдел из 7 менеджеров."]) for i in range(1, 21)]
        self.assertEqual(submit_fit(prepared.task, stored, [self.resume], self.answer(prepared, judged)).scorecard.score,
                         100)
        for extra in (("c21", "supported", []), ("c01", "partial", ["Отдел из 7 менеджеров."])):
            with self.subTest(extra=extra[0]), self.assertRaises(Rejected) as ctx:
                submit_fit(prepared.task, stored, [self.resume], self.answer(prepared, judged + [extra]))
            self.assertEqual(ctx.exception.code, "invalid_output")

    def test_protected_attribute_in_the_answer_is_refused(self):
        stored, prepared = self.prepare(LOCATION_CARD)
        answer = self.location_answer(prepared, "insufficient", [])
        answer["criteria"][1]["explanation"] = "Опыт есть, возраст кандидатки подходит."
        with self.assertRaises(Rejected) as ctx:
            submit_fit(prepared.task, stored, [self.resume], answer)
        self.assertIn("age", " ".join(ctx.exception.reasons))


if __name__ == "__main__":
    unittest.main()
