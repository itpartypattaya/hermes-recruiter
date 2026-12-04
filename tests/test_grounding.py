"""Quote grounding: a quote the model tidied up is still found, an invented one is not.

Requirements:
- line breaks of a PDF, double spaces, other dashes, ё/е and other quote marks do not hide a real quote, and the
  offsets point into the original text, not into a normalized copy;
- invented words, a changed number or other letter case are not found;
- a quote that would cut a number in two ("30" inside "300") is not a match;
- inside one span (one job of a resume) a quote from another span is not found.
"""

import unittest

from recruiter.core.grounding import locate, locate_within, normalize

RESUME = ("ООО «Стройторг-Пример», Ростов-на-Дону\n"
          "Менеджер  по продажам,  2019 — 2022\n"
          "План 4 млн ₽ в месяц, выполнение 112 %.\n"
          "\n"
          "АО «Кровля-Демо»\n"
          "Ведущий менеджер, 2022 — по наст. время\n"
          "Рост выручки на 30 %, 15 новых клиентов.")


class LocateTest(unittest.TestCase):
    def test_exact_quote_gives_exact_offsets(self):
        quote = "План 4 млн ₽ в месяц"
        start, end = locate(RESUME, quote)
        self.assertEqual(RESUME[start:end], quote)

    def test_formatting_differences_are_tolerated_and_offsets_are_original(self):
        cases = [
            ("Менеджер по продажам, 2019 - 2022", "Менеджер  по продажам,  2019 — 2022"),  # spaces and dash
            ('ООО "Стройторг-Пример"', "ООО «Стройторг-Пример»"),                       # quote marks
            ("2022 — 2022", None),                                                        # not in the text
        ]
        for quote, original in cases:
            with self.subTest(quote=quote):
                found = locate(RESUME, quote)
                if original is None:
                    self.assertIsNone(found)
                else:
                    self.assertIsNotNone(found)
                    self.assertEqual(RESUME[found[0]:found[1]], original)

    def test_quote_across_a_paragraph_break(self):
        text = "Опыт 5 лет.\n\nРаботал в компании X."
        self.assertEqual(locate(text, "Опыт 5 лет. Работал в компании X."), (0, len(text)))
        self.assertEqual(locate("Ёлки и ёжики", "Елки и ежики"), (0, 12))

    def test_invented_or_changed_quote_is_not_found(self):
        for quote in ("Рост выручки на 45 %", "Опыт Python 10 лет", "рост выручки на 30 %", "   ", ""):
            with self.subTest(quote=quote):
                self.assertIsNone(locate(RESUME, quote))

    def test_quote_does_not_cut_a_number(self):
        text = "Оборот отдела 300 млн, рост 12 %."
        self.assertIsNone(locate(text, "30"))
        self.assertIsNone(locate(text, "00 млн"))
        self.assertIsNone(locate(text, "2 %"))
        self.assertEqual(locate(text, "300 млн"), (14, 21))
        # a later occurrence that is a whole number is still found
        self.assertEqual(locate("было 300, стало 30", "30"), (16, 18))

    def test_quote_does_not_cut_a_decimal_or_grouped_number(self):
        """Codex review 3, finding 4: "30 %" was found inside "0,30 %"."""
        self.assertIsNone(locate("Рост выручки 0,30 % за год.", "30 %"))
        self.assertIsNone(locate("Бюджет 1,5 млн рублей.", "5 млн"))
        self.assertIsNone(locate("План 30,5 млн в месяц.", "План 30"))
        self.assertIsNone(locate("Оклад 120 000 руб.", "000 руб"))
        self.assertIsNone(locate("Оклад 120 000 руб.", "Оклад 120"))
        self.assertEqual(locate("Рост 0,30 %, потом 30 %.", "30 %"), (19, 23))     # the whole number later on
        self.assertEqual(locate("Итог 2019. 30 человек в отделе.", "30 человек"), (11, 21))
        self.assertEqual(locate("В 2019 30 менеджеров.", "30 менеджеров"), (7, 20))  # two numbers, not one
        self.assertEqual(locate("Работает с 01 09 2019 года.", "2019 года"), (17, 26))   # a date with spaces
        self.assertEqual(locate("Оклад 120 000 руб.", "120 000 руб"), (6, 17))

    def test_normalize_keeps_a_map_to_the_original(self):
        norm, origin = normalize("а  —\nб")
        self.assertEqual(norm, "а - б")
        self.assertEqual([origin[i] for i in range(len(norm))], [0, 1, 3, 4, 5])


class LocateWithinTest(unittest.TestCase):
    def setUp(self):
        self.first = (0, RESUME.index("АО «Кровля-Демо»"))
        self.second = (self.first[1], len(RESUME))

    def test_quote_in_its_own_span_is_found_with_whole_text_offsets(self):
        start, end = locate_within(RESUME, "Рост выручки на 30 %", *self.second)
        self.assertEqual(RESUME[start:end], "Рост выручки на 30 %")

    def test_quote_from_another_span_is_not_found(self):
        self.assertIsNotNone(locate(RESUME, "Рост выручки на 30 %"))
        self.assertIsNone(locate_within(RESUME, "Рост выручки на 30 %", *self.first))
        self.assertIsNone(locate_within(RESUME, "2019 — 2022", *self.second))


if __name__ == "__main__":
    unittest.main()
