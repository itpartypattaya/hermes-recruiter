"""A vacancy checked before it goes to hh (plan v0.4: «бриф → текст → проверка»).

Requirements:
- hh's own requirements are checked before any request: a name up to 100 characters, a description of at least
  200 characters of text, an area and a professional role; a salary range is a range of positive numbers in a
  known currency, before or after tax (hh requires the mark); HTML hh does not show is a warning, as is a missing
  salary.
"""
import unittest

from recruiter.vacancy.check import check

TEXT = ("Ищем менеджера по продажам ПО для ресторанов в Новосибирске. Обязанности: входящие заявки, B2B-продажи, "
        "работа с ресторанами и сетями кафе, ведение сделок в CRM. Требования: опыт продаж от 2 лет, знание "
        "ресторанного бизнеса. Условия: оклад плюс процент, гибридный график, молодая компания с товарами для детей.")


def vacancy(**over):
    v = {"name": "Менеджер по продажам", "description": TEXT, "area_id": "4", "professional_role_id": "70",
         "salary": {"from": 80000, "to": 150000, "currency": "RUR", "gross": False}}
    v.update(over)
    return v


class Check(unittest.TestCase):
    def test_a_clean_vacancy_passes(self):
        self.assertEqual(check(vacancy()), {"ok": True, "problems": [], "warnings": []})

    def test_hhs_own_requirements(self):
        out = check({"name": "x" * 101, "description": "<p>Коротко.</p>"})
        self.assertEqual(len(out["problems"]), 4)          # name, description, area, role
        self.assertTrue(any("200" in p for p in out["problems"]))

    def test_a_salary_must_be_a_range(self):
        self.assertFalse(check(vacancy(salary={"from": 150000, "to": 80000, "currency": "RUR", "gross": True}))["ok"])
        self.assertFalse(check(vacancy(salary={"from": -1, "currency": "RUR", "gross": True}))["ok"])
        self.assertFalse(check(vacancy(salary={"from": 1000, "currency": "XYZ", "gross": True}))["ok"])
        self.assertFalse(check(vacancy(salary={"currency": "RUR"}))["ok"])
        # hh requires `gross` in salary_range (schema VacancySalaryRangeSalaryRange): not knowing it is a problem
        self.assertIn("gross", " ".join(check(vacancy(salary={"from": 90000, "currency": "RUR"}))["problems"]))
        self.assertIn("gross", " ".join(check(vacancy(salary={"from": 90000, "currency": "RUR", "gross": None}))["problems"]))
        self.assertTrue(check(vacancy(salary=None))["ok"])
        self.assertFalse(check(vacancy(salary={"from": 90000.5, "currency": "RUR", "gross": True}))["ok"])  # hh: integer
        self.assertFalse(check(vacancy(salary={"from": 90000, "currency": "RUR", "gross": "да"}))["ok"])
        self.assertTrue(check(vacancy(salary=None))["warnings"])

    def test_html_hh_does_not_show_is_a_warning(self):
        out = check(vacancy(description="<div><p>" + TEXT + "</p><table></table></div>"))
        self.assertTrue(out["ok"])
        self.assertIn("div, table", out["warnings"][0])

    def test_plain_less_than_is_not_a_tag(self):
        out = check(vacancy(description=TEXT + " Время ответа < T секунд, бюджет < N тыс."))
        self.assertEqual(out, {"ok": True, "problems": [], "warnings": []})


if __name__ == "__main__":
    unittest.main()
