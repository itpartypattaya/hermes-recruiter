"""Criteria card and the score the code computes.

Requirements (the author's decisions and the Codex review, finding 5):
- the user sets the criteria; a card is checked as a whole and every problem is named at once;
- age, gender, photo and appearance, marital status and children, nationality, race and religion are not
  criteria: a card that mentions them is refused, while ordinary wording that only looks alike passes
  ("женская одежда", "наливной пол", "опыт от 10 лет");
- edits keep criterion ids, so versions can be compared, and the edited card is checked again;
- the role templates in the package are valid cards;
- the score follows the status table: supported 100 % of the weight, partial 50 %, missing/conflicting 0 and
  counted in coverage, insufficient outside coverage; supported/partial/conflicting without a quote found become
  insufficient and go to a human; under half the weight covered the score is null; a knockout fires only on
  missing/conflicting with a quote, anything unclear goes to a human; a red flag is shown only with a quote.
"""

import unittest

from recruiter.core import scorecard as S
from recruiter.core.scorecard import Card, CardError, Judgement


def card(*criteria, **extra):
    data = {"title": "Руководитель отдела продаж", "criteria": list(criteria)}
    data.update(extra)
    return Card.from_dict(data)


KO = {"id": "people_management", "label": "Есть опыт руководства людьми", "kind": "knockout"}
R1 = {"id": "sales_management", "label": "Руководство отделом продаж от 2 лет", "kind": "required", "weight": 40}
R2 = {"id": "b2b_sales", "label": "Продажи компаниям", "kind": "required", "weight": 30}
P1 = {"id": "crm", "label": "Работа с CRM", "kind": "preferred", "weight": 30}
RF = {"id": "short_tenure", "label": "Меньше года на нескольких местах подряд", "kind": "red_flag"}


def j(status, grounded=True):
    return Judgement(status, grounded)


class CardTest(unittest.TestCase):
    def test_valid_card_and_its_digest(self):
        c = card(KO, R1, R2, P1, RF, instructions="Смотри на длительность работы.")
        self.assertEqual(c.ids, ["people_management", "sales_management", "b2b_sales", "crm", "short_tenure"])
        self.assertEqual(c.criterion("people_management").weight, 0)
        self.assertEqual(Card.from_dict(c.to_dict()), c)
        self.assertEqual(Card.from_dict(c.to_dict()).digest, c.digest)
        changed = card(KO, dict(R1, weight=41), R2, P1, RF, instructions="Смотри на длительность работы.")
        self.assertNotEqual(changed.digest, c.digest)

    def test_every_problem_is_named(self):
        bad = {"title": " ", "criteria": [
            {"id": "Опыт", "label": "", "kind": "must", "weight": 5},
            dict(R1, weight=0),
            dict(R2, weight=True),
            R2,
        ]}
        with self.assertRaises(CardError) as ctx:
            Card.from_dict(bad)
        reasons = " | ".join(ctx.exception.reasons)
        for part in ("title", "criteria[0].id", "criteria[0].label", "criteria[0].kind", "criteria[1].weight",
                     "criteria[2].weight", "duplicate id 'b2b_sales'"):
            self.assertIn(part, reasons)

    def test_empty_or_oversized_card_is_refused(self):
        for data in ({"title": "X", "criteria": []}, {"title": "X"},
                     {"title": "X", "criteria": [dict(R1, id=f"c{i}") for i in range(S.MAX_CRITERIA + 1)]}):
            with self.subTest(n=len(data.get("criteria") or [])), self.assertRaises(CardError):
                Card.from_dict(data)

    def test_protected_attributes_are_not_criteria(self):
        cases = ["Возраст до 35 лет", "Не старше 45", "Молодой и амбициозный", "1990 г.р. и моложе",
                 "Мужчина", "Только девушки", "Пол кандидата — мужской",
                 "Фото в резюме обязательно", "Приятная внешность", "Опрятный внешний вид",
                 "Без детей", "Женат", "Семейное положение: замужем",
                 "Славянская внешность", "Национальность: русский", "Gender: male", "Age under 30"]
        for label in cases:
            with self.subTest(label=label):
                with self.assertRaises(CardError) as ctx:
                    card(dict(P1, label=label))
                self.assertIn("is not a selection criterion", ctx.exception.reasons[0])
        for where in ({"instructions": "Предпочтение — мужчинам"}, {"title": "Менеджер (девушка)"}):
            with self.subTest(where=where), self.assertRaises(CardError):
                card(P1, **where)
        with self.assertRaises(CardError):
            card(dict(P1, hint="лучше до 30 лет, возраст важен"))

    def test_lookalike_wording_passes(self):
        for label in ("Опыт продаж женской одежды", "Монтаж наливного пола", "Опыт продаж наливной пол",
                      "Товары для детей", "Опыт от 10 лет", "Работа в национальной сети магазинов",
                      "Фотограф: портфолио", "Работа с молодёжной аудиторией", "Опыт с пенсионными фондами",
                      "Готов работать в Ростове-на-Дону", "Manage a team of 5"):
            with self.subTest(label=label):
                self.assertEqual(card(dict(P1, label=label)).criteria[0].label, label)


class EditTest(unittest.TestCase):
    def setUp(self):
        self.card = card(KO, R1, R2, P1)

    def test_edits_in_order_keep_ids(self):
        new = S.apply_edits(self.card, [
            {"op": "update", "id": "crm", "set": {"weight": 10, "label": "Работа с amoCRM"}},
            {"op": "remove", "id": "b2b_sales"},
            {"op": "add", "criterion": {"id": "construction", "label": "Стройматериалы", "kind": "preferred",
                                        "weight": 20}},
            {"op": "update", "id": "people_management", "set": {"kind": "required", "weight": 15}},
            {"op": "instructions", "text": "Смотри на результаты отдела."},
            {"op": "title", "text": "РОП (кровля)"},
        ])
        self.assertEqual(new.ids, ["people_management", "sales_management", "crm", "construction"])
        self.assertEqual(new.criterion("crm").weight, 10)
        self.assertEqual(new.criterion("people_management").kind, "required")
        self.assertEqual((new.title, new.instructions), ("РОП (кровля)", "Смотри на результаты отдела."))
        self.assertEqual(self.card.ids, ["people_management", "sales_management", "b2b_sales", "crm"])  # unchanged

    def test_bad_edits_are_refused(self):
        bad = [
            [{"op": "update", "id": "nope", "set": {"weight": 3}}],
            [{"op": "remove", "id": "nope"}],
            [{"op": "add", "criterion": dict(R1)}],
            [{"op": "update", "id": "crm", "set": {"id": "other"}}],
            [{"op": "rename"}],
            [],
            [{"op": "update", "id": "crm", "set": {"weight": 500}}],                  # the result is checked
            [{"op": "update", "id": "crm", "set": {"label": "Только мужчины"}}],
            [{"op": "remove", "id": c} for c in ("people_management", "sales_management", "b2b_sales", "crm")],
        ]
        for ops in bad:
            with self.subTest(ops=ops), self.assertRaises(CardError):
                S.apply_edits(self.card, ops)


class TemplateTest(unittest.TestCase):
    def test_templates_are_valid_cards(self):
        names = S.templates()
        self.assertGreaterEqual(set(names), {"sales_manager", "head_of_sales", "logistics_manager"})
        for template_id in names:
            with self.subTest(template=template_id):
                c = S.template(template_id)
                self.assertEqual(c.template, template_id)
                self.assertTrue(any(x.kind in S.SCORED for x in c.criteria))

    def test_unknown_template(self):
        with self.assertRaises(CardError):
            S.template("astronaut")


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.card = card(KO, R1, R2, P1, RF)

    def score(self, **judgements):
        base = {"people_management": j("supported"), "sales_management": j("supported"),
                "b2b_sales": j("supported"), "crm": j("supported"), "short_tenure": j("missing", False)}
        base.update(judgements)
        return S.score(self.card, base)

    def test_all_supported(self):
        sc = self.score()
        self.assertEqual((sc.score, sc.coverage, sc.knocked_out, sc.review, sc.flags), (100, 1.0, [], [], []))
        self.assertEqual(sc.outcome, "scored")
        self.assertEqual([c.share for c in sc.criteria], [None, 40.0, 30.0, 30.0, None])

    def test_status_credits(self):
        sc = self.score(sales_management=j("partial"), b2b_sales=j("missing", False), crm=j("conflicting"))
        self.assertEqual((sc.score, sc.coverage), (20, 1.0))          # 40 * 0.5 of 100 covered

    def test_claim_without_quote_found_is_insufficient_and_reviewed(self):
        sc = self.score(sales_management=j("supported", False))
        self.assertEqual(sc.coverage, 0.6)
        self.assertEqual(sc.score, 100)                                # the other 60 % are supported
        self.assertEqual(sc.review, ["sales_management"])
        row = sc.criteria[1]
        self.assertEqual((row.model_status, row.status, row.review), ("supported", "insufficient", S.NO_QUOTE))
        for status in ("partial", "conflicting"):
            with self.subTest(status=status):
                self.assertEqual(self.score(b2b_sales=j(status, False)).criteria[2].status, "insufficient")
        # absence needs no quote
        self.assertEqual(self.score(b2b_sales=j("missing", False)).criteria[2].status, "missing")

    def test_null_score_under_half_of_the_weight(self):
        sc = self.score(sales_management=j("insufficient"), b2b_sales=j("insufficient", False))
        self.assertEqual(sc.coverage, 0.3)
        self.assertIsNone(sc.score)
        self.assertEqual(sc.outcome, "insufficient")
        half = card(dict(R1, weight=50), dict(R2, weight=50))
        sc = S.score(half, {"sales_management": j("supported"), "b2b_sales": j("insufficient")})
        self.assertEqual((sc.score, sc.coverage), (100, 0.5))          # exactly half is enough

    def test_rounding_is_half_up(self):
        c = card(dict(R1, weight=2), dict(R2, weight=6))
        sc = S.score(c, {"sales_management": j("supported"), "b2b_sales": j("partial")})
        self.assertEqual(sc.score, 63)                                 # (2 + 3) / 8 = 62.5

    def test_knockout(self):
        cases = [
            (j("missing"), ["people_management"], []),                 # clearly not met: proposed refusal
            (j("conflicting"), ["people_management"], []),
            (j("missing", False), [], ["people_management"]),          # not mentioned is not "has none"
            (j("conflicting", False), [], ["people_management"]),
            (j("partial"), [], ["people_management"]),
            (j("insufficient", False), [], ["people_management"]),
            (j("supported", False), [], ["people_management"]),
            (j("supported"), [], []),
        ]
        for judgement, knocked, review in cases:
            with self.subTest(judgement=judgement):
                sc = self.score(people_management=judgement)
                self.assertEqual((sc.knocked_out, sc.review), (knocked, review))
                self.assertEqual(sc.score, 100)                        # a gate never moves the score
        self.assertEqual(self.score(people_management=j("missing")).outcome, "knockout")
        self.assertEqual(self.score(people_management=j("partial")).outcome, "review")

    def test_red_flag(self):
        self.assertEqual(self.score(short_tenure=j("supported")).flags, ["short_tenure"])
        self.assertEqual(self.score(short_tenure=j("partial")).flags, ["short_tenure"])
        sc = self.score(short_tenure=j("supported", False))
        self.assertEqual((sc.flags, sc.review), ([], ["short_tenure"]))
        self.assertEqual(self.score(short_tenure=j("missing")).flags, [])
        self.assertEqual(self.score(short_tenure=j("supported")).score, 100)

    def test_judgements_must_match_the_card(self):
        with self.assertRaises(ValueError):
            S.score(self.card, {"crm": j("supported")})
        judgements = {cid: j("supported") for cid in self.card.ids}
        judgements["extra"] = j("supported")
        with self.assertRaises(ValueError):
            S.score(self.card, judgements)

    def test_card_without_scored_criteria(self):
        sc = S.score(card(KO, RF), {"people_management": j("supported"), "short_tenure": j("missing")})
        self.assertEqual((sc.score, sc.coverage, sc.outcome), (None, None, "insufficient"))


if __name__ == "__main__":
    unittest.main()
