"""Candidate against candidate: no score and no winner (the author's decision).

Requirements:
- the comparison returns null in every number; an answer with any number (total, criterion, section) is refused;
- the answer does not name a winner: neither a field outside the schema ("winner", "recommendation") nor wording
  ("лучший кандидат", "кандидат Б предпочтительнее", "рекомендую нанять кандидата А") passes, while a neutral
  side-by-side wording does ("Кандидат А: …; Кандидат Б: …", "лучше уточнить у кандидата Б");
- only neutral findings (clarification, omission; low or medium);
- the answer is bound to the task: the same two resumes, the task id repeated; quotes are grounded by the code.
"""

import dataclasses
import json
import unittest
from pathlib import Path

from recruiter.assess import Rejected
from recruiter.assess.pair import prepare_pair, ranking_wording, submit_pair
from recruiter.assess.source import from_hh_resume

FIXTURES = Path(__file__).parent / "fixtures"


def resume(name, role):
    return from_hh_resume(json.loads((FIXTURES / name).read_text(encoding="utf-8")), role)


def evidence(source, quote):
    return {"role": source.role, "document_id": source.ref, "version_id": source.version, "quote": quote,
            "absence_reason": None, "start": None, "end": None}


class PairTest(unittest.TestCase):
    def setUp(self):
        self.a = resume("hh/resume_full.json", "resume_a")
        self.b = resume("assess/resume_messy.json", "resume_b")
        self.prepared = prepare_pair(self.a, self.b)

    def answer(self, **changes):
        out = {
            "schema_version": "1.0", "kind": "resume_resume", "task_id": self.prepared.task.id,
            "score": None, "score_is_advisory": True,
            "criteria": [{"criterion_id": "b2b", "label": "B2B-продажи", "weight": 60, "score": None,
                          "evidence_status": "supported",
                          "explanation": "Кандидат А: ПО для ресторанов; Кандидат Б: кассы для сетей кафе."},
                         {"criterion_id": "management", "label": "Руководство", "weight": 40, "score": None,
                          "evidence_status": "partial",
                          "explanation": "Кандидат А: сведений нет; Кандидат Б: отдел из 7 менеджеров."}],
            "sections": [{"section_id": "comparison", "label": "Сравнение", "value": None, "note": "Сопоставимы."}],
            "verdict": "Оба продают компаниям; у кандидата Б есть опыт руководства. Лучше уточнить у кандидата А, "
                       "были ли подчинённые.",
            "findings": [{
                "finding_id": "finding_1", "fact_key": "management", "category": "clarification", "severity": "medium",
                "confidence": 0.8, "title": "Опыт руководства", "explanation": "У кандидата А сведений нет.",
                "recommended_question": "Были ли у вас подчинённые?",
                "evidence": [{**evidence(self.a, None), "absence_reason": "не упомянуто"},
                             evidence(self.b, "Отдел из 7 менеджеров.")],
            }],
            "insufficient_evidence": [], "warnings": [],
        }
        out.update(changes)
        return out

    def refused(self, answer, sources=None):
        with self.assertRaises(Rejected) as ctx:
            submit_pair(self.prepared.task, sources or [self.a, self.b], answer)
        return ctx.exception

    def test_prompt(self):
        prompt = self.prepared.prompt
        for text in (self.prepared.task.id, self.a.text, self.b.text, "<<<ИСТОЧНИК resume_a", "type=resume"):
            self.assertIn(text, prompt)
        self.assertNotIn("{{", prompt)
        with self.assertRaises(Rejected):
            prepare_pair(self.a, resume("hh/resume_full.json", "resume_b"))            # the same resume twice
        with self.assertRaises(Rejected):
            prepare_pair(self.b, self.a)                                               # roles swapped

    def test_neutral_answer_passes(self):
        result = submit_pair(self.prepared.task, [self.a, self.b], json.dumps(self.answer(), ensure_ascii=False))
        self.assertIsNone(result.summary["score"])
        ev = result.summary["findings"][0]["evidence"][1]
        self.assertEqual(self.b.text[ev["start"]:ev["end"]], "Отдел из 7 менеджеров.")
        report = result.report()
        self.assertIn("не является рейтингом", report)
        self.assertNotIn("БАЛЛ", report)

    def test_any_number_is_refused(self):
        criteria = self.answer()["criteria"]
        for changes in ({"score": 70},
                        {"criteria": [dict(criteria[0], score=80), criteria[1]]},
                        {"sections": [{"section_id": "c", "label": "С", "value": 55, "note": "Кратко."}]}):
            with self.subTest(changes=list(changes)):
                reasons = " ".join(self.refused(self.answer(**changes)).reasons)
                self.assertIn("must be null for resume_resume", reasons)

    def test_winner_field_is_refused(self):
        for field in ({"winner": "resume_b"}, {"recommendation": "кандидат Б"}):
            with self.subTest(field=field):
                answer = self.answer()
                answer.update(field)
                self.assertIn("fields outside the schema", " ".join(self.refused(answer).reasons))

    def test_winner_wording_is_refused(self):
        for verdict in ("Кандидат Б предпочтительнее для этой роли.", "Лучший кандидат — А.",
                        "Рекомендую нанять кандидата А.", "Стоит выбрать кандидата Б.",
                        "Кандидат А в целом лучше.", "Candidate B is better.", "The better candidate is A."):
            with self.subTest(verdict=verdict):
                self.assertIn("ranks the candidates", " ".join(self.refused(self.answer(verdict=verdict)).reasons))
        answer = self.answer()
        answer["findings"][0]["recommended_question"] = "Почему кандидат Б лучше подходит?"
        self.assertIn("findings[0].recommended_question", " ".join(self.refused(answer).reasons))

    def test_neutral_wording_is_not_mistaken_for_ranking(self):
        for text in ("Лучше уточнить у кандидата Б масштаб сделок.", "Стоит уточнить у кандидата А состав отдела.",
                     "Кандидат А: шесть лет; Кандидат Б: четыре года.",
                     "Победитель конкурса «Лучший менеджер года» в резюме Б.", "Б сильнее в ресторанном ПО, А — в 1С."):
            with self.subTest(text=text):
                self.assertEqual(ranking_wording({"verdict": text}), [])

    def test_inviting_a_candidate_to_a_call_ranks_only_when_it_names_one(self):
        for text in ("Стоит пригласить кандидата на звонок и уточнить стаж.",
                     "Стоит пригласить кандидата на 2 этап, а затем сверить цифры.",
                     "Рекомендуется пригласить кандидатов на интервью и сверить цифры."):
            self.assertEqual(ranking_wording({"verdict": text}), [], text)
        for text in ("Стоит пригласить кандидата Б.", "Рекомендую пригласить кандидата А на интервью.",
                     "Рекомендую нанять кандидата с опытом в 1С.", "Стоит пригласить кандидата «А» на звонок.",
                     "Лучше пригласить кандидата из резюме A.", "Советую пригласить кандидата под буквой Б.",
                     "Следует пригласить кандидата номер 1."):
            self.assertTrue(ranking_wording({"verdict": text}), text)

    def test_ranking_findings_are_refused(self):
        answer = self.answer()
        answer["findings"][0].update(category="requirement_gap", severity="high")
        reasons = " ".join(self.refused(answer).reasons)
        self.assertIn("clarification and omission", reasons)
        self.assertIn("low or medium", reasons)

    def test_duplicate_theme_is_refused_before_clipping(self):
        """Codex review 3, finding 12: the whole list of criterion ids is checked before anything is clipped."""
        answer = self.answer()
        themes = [dict(answer["criteria"][0], criterion_id=f"t{i:02d}", weight=5) for i in range(20)]
        answer["criteria"] = themes + [dict(themes[3])]                    # the 21st repeats the 4th
        self.assertIn("listed twice", " ".join(self.refused(answer).reasons))

    def test_more_themes_than_the_schema_allows_are_refused_not_clipped(self):
        """Codex review 4: 21 distinct themes weighing 100 in all came back clipped to 20 themes weighing 80 —
        a result the check itself would refuse. Too many themes is a wrong answer, not a long one."""
        answer = self.answer()
        themes = [dict(answer["criteria"][0], criterion_id=f"t{i:02d}", weight=4) for i in range(20)]
        answer["criteria"] = themes + [dict(themes[0], criterion_id="t20", weight=20)]
        self.assertIn("at most 20", " ".join(self.refused(answer).reasons))

    def test_bound_to_the_task(self):
        self.assertIn("task_id", " ".join(self.refused(self.answer(task_id="0" * 24)).reasons))
        # another document is the wrong task (Codex review 3, finding 9: the id is checked, not only the text)
        other_b = resume("hh/resume_full.json", "resume_b")
        self.assertEqual(self.refused(self.answer(), [self.a, other_b]).code, "wrong_task")
        changed_b = dataclasses.replace(self.b, text=self.b.text + "\nЕщё строка.")
        self.assertEqual(self.refused(self.answer(), [self.a, changed_b]).code, "stale_task")

    def test_ungrounded_quote_is_flagged(self):
        answer = self.answer()
        answer["findings"][0]["evidence"][1]["quote"] = "Отдел из 17 менеджеров."
        result = submit_pair(self.prepared.task, [self.a, self.b], answer)
        self.assertIn("ungrounded_quote:finding_1", result.warnings)
        self.assertIn("⚠ Цитата не найдена", result.report())


if __name__ == "__main__":
    unittest.main()
