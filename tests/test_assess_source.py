"""A resume as the model sees it.

Requirements:
- what is not a selection criterion does not reach the model: names, contacts, photo, age and birth date, gender,
  citizenship (the resume fixtures have them all);
- every job, education, the skills are separate elements; the code knows where each starts and ends, and every
  element begins with its "[eN]" header;
- dirty input does not break the rendering: a job without a description or a town, an odd date, spaces and quote
  marks around a company, an empty skill;
- the snapshot digest follows the text: another text, another digest.
"""

import json
import unittest
from pathlib import Path

from recruiter.assess.source import from_blocks, from_hh_resume, from_text

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class HHResumeTest(unittest.TestCase):
    def setUp(self):
        self.raw = load("assess/resume_messy.json")
        self.source = from_hh_resume(self.raw)

    def test_personal_data_is_left_out(self):
        text = self.source.text
        for value in ("Ирина", "Образцова", "+7 (000) 000-00-07", "candidate.b@example.com", "1987-11-02", "39",
                      "Женский", "female", "Гражданство"):
            with self.subTest(value=value):
                self.assertNotIn(value, text)
        full = from_hh_resume(load("hh/resume_full.json")).text
        for value in ("Алексей", "Примеров", "+7 (000) 000-00-01", "candidate@example.com", "1992-03-14",
                      "Мужской"):
            with self.subTest(value=value):
                self.assertNotIn(value, full)

    def test_elements(self):
        s = self.source
        labels = [e.label for e in s.elements]
        self.assertEqual(labels[0], "Желаемая должность и условия")
        jobs = [e for e in s.elements if e.label.startswith("Опыт работы")]
        self.assertEqual(len(jobs), 4)
        for e in s.elements:
            self.assertTrue(s.text[e.start:e.end].startswith(f"[{e.id}] {e.label}"))
        self.assertEqual(s.elements[-1].end, len(s.text))
        for a, b in zip(s.elements, s.elements[1:], strict=False):
            self.assertEqual(s.text[a.end:b.start], "\n\n")
        self.assertEqual(s.element("e3").label, "Опыт работы: ООО «Альфа-Рестотех», Новосибирск")
        self.assertIsNone(s.element("e99"))

    def test_dirty_input(self):
        s = self.source
        self.assertIn('[e2] Опыт работы: ООО "Меню-Демо", Новосибирск', s.text)   # spaces trimmed
        self.assertIn("[e4] Опыт работы: ИП Примерный\nПериод: 2018-09 — 2019-05", s.text)  # no town, no text
        self.assertIn("Период: 2016-9 — 2018-08", s.text)                                  # odd date kept
        self.assertIn("Период: 2022-03 — по настоящее время", s.text)
        self.assertIn("B2B-продажи, CRM, Управление командой, 1С\n", s.text)
        self.assertIn("Общий стаж: 12 лет 11 месяцев", s.text)
        self.assertNotIn("Водительские права", s.text)                                     # empty section

    def test_work_format_and_the_new_employment_reach_the_model(self):
        """hh fills `work_format` (on site, remote, hybrid…) and `employment_form` on today's resumes; a recruiter
        selects on them, so the model sees them. An older resume with only `employments` still shows its employment."""
        text = from_hh_resume(load("hh/resume_full.json")).text
        self.assertIn("Формат работы: Гибрид\n", text)
        self.assertIn("Занятость: Подработка\n", text)
        self.assertNotIn("Частичная занятость", text)          # the legacy list when the new one is there
        self.assertIn("Занятость: Частичная занятость\n", self.source.text)   # messy resume: no employment_form
        self.assertNotIn("Формат работы", self.source.text)

    def test_digest_follows_the_text(self):
        same = from_hh_resume(load("assess/resume_messy.json"))
        self.assertEqual(same.digest, self.source.digest)
        self.raw["experience"][1]["description"] += " Ещё строка."
        self.assertNotEqual(from_hh_resume(self.raw).digest, self.source.digest)
        self.assertEqual(self.source.ref, "hh-resume:d0d0d0d0d0d0d0d0d0d0d0d0d0d0a101")
        self.assertEqual(self.source.as_comparison()["version_id"], self.source.digest[:16])


class BlocksTest(unittest.TestCase):
    def test_empty_blocks_are_skipped(self):
        s = from_blocks("resume", "file:1", [("Опыт", "ООО «Ромашка»"), ("", "  "), ("Навыки", "")])
        self.assertEqual([e.id for e in s.elements], ["e1", "e2"])
        self.assertEqual(s.text, "[e1] Опыт\nООО «Ромашка»\n\n[e2] Навыки")

    def test_plain_text_is_one_element(self):
        s = from_text("vacancy", "v:1", "Ищем менеджера.\n\nОпыт от 3 лет.", "vacancy")
        self.assertEqual(len(s.elements), 1)
        self.assertEqual((s.elements[0].start, s.elements[0].end), (0, len(s.text)))


if __name__ == "__main__":
    unittest.main()
