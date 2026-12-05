"""Criteria card and the score the code computes.

Requirements (the author's decisions and the Codex review, finding 5):
- the user sets the criteria; a card is checked as a whole and every problem is named at once;
- age (also "до 35 лет", "от 25 до 40"), gender, photo and appearance, marital status and children, citizenship,
  nationality, race and religion are not criteria: a card that mentions them is refused, while ordinary wording
  that only looks alike passes ("женская одежда", "наливной пол", "опыт от 10 лет", "разрешение на работу");
- edits keep criterion ids, so versions can be compared, and the edited card is checked again;
- the role templates in the package are valid cards;
- the score follows the status table: supported 100 % of the weight, partial 50 %, missing/conflicting 0 and
  counted in coverage; not_mentioned and insufficient outside coverage (Codex review 3, finding 11, the author's
  decision); a status that claims evidence counts only when every quote was found, else insufficient and a human
  looks; under half the weight covered there is no score and the candidate goes to a human; a knockout fires only
  with a professional basis on missing/conflicting whose quotes are all found, in one place and about the
  criterion (finding 4), anything else goes to a human; a red flag is shown only with its quotes found.
"""

import unittest

from recruiter.core import scorecard as S
from recruiter.core.scorecard import Card, CardError, Judgement


def card(*criteria, **extra):
    data = {"title": "Руководитель отдела продаж", "criteria": list(criteria)}
    data.update(extra)
    return Card.from_dict(data)


KO = {"id": "people_management", "label": "Есть опыт руководства людьми", "kind": "knockout", "basis": "experience"}
R1 = {"id": "sales_management", "label": "Руководство отделом продаж от 2 лет", "kind": "required", "weight": 40}
R2 = {"id": "b2b_sales", "label": "Продажи компаниям", "kind": "required", "weight": 30}
P1 = {"id": "crm", "label": "Работа с CRM", "kind": "preferred", "weight": 30}
RF = {"id": "short_tenure", "label": "Меньше года на нескольких местах подряд", "kind": "red_flag"}


def j(status, grounded=True, quotes=None, one_place=True, related=True):
    """A judgement as the fit computes it: by default one quote given and found; quotes=0 means none given."""
    if quotes is None:
        quotes = 0 if status in ("not_mentioned", "insufficient") else 1
    return Judgement(status, quotes, quotes if grounded else 0, one_place, related)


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

    def test_knockout_basis(self):
        self.assertEqual(card(KO).criterion("people_management").basis, "experience")
        self.assertEqual(card(dict(P1, basis="location")).criteria[0].basis, "")       # only a gate has a basis
        with self.assertRaises(CardError) as ctx:
            card(dict(KO, basis="astrology"))
        self.assertIn("basis", ctx.exception.reasons[0])

    def test_age_ranges_and_citizenship_are_not_criteria(self):
        """Codex review 3, finding 5: a knock-out «До 35 лет» and «Гражданство РФ» were accepted."""
        for label in ("До 35 лет", "от 25 до 40", "От 25 до 40 лет", "Опыт работы от 3 лет, до 35 лет",
                      "Гражданство РФ", "Паспорт РФ", "Только граждане России",
                      # Codex review 4: a unit word anywhere in the clause let the age through
                      "До 35 лет и опыт продаж", "Менеджер от 25 до 40 лет", "Опыт продаж и до 35 лет"):
            with self.subTest(label=label), self.assertRaises(CardError):
                card(dict(KO, label=label))
        for label in ("Опыт продаж от 3 лет", "Стаж от 20 лет", "Команда от 25 до 40 человек",
                      "Зарплата от 25 до 40 тыс. руб.", "Разрешение на работу в РФ", "Опыт в молодой компании",
                      "Договор гражданско-правового характера", "Опыт работы от 20 лет", "До 20 лет опыта в продажах",
                      "От 20 до 30 менеджеров в подчинении", "Оклад от 30 до 50 тыс."):
            with self.subTest(label=label):
                self.assertEqual(card(dict(P1, label=label)).criteria[0].label, label)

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
            {"op": "add", "criterion": {"id": "horeca", "label": "Ресторанный бизнес", "kind": "preferred",
                                        "weight": 20}},
            {"op": "update", "id": "people_management", "set": {"kind": "required", "weight": 15}},
            {"op": "instructions", "text": "Смотри на результаты отдела."},
            {"op": "title", "text": "РОП (ПО для ресторанов)"},
        ])
        self.assertEqual(new.ids, ["people_management", "sales_management", "crm", "horeca"])
        self.assertEqual(new.criterion("crm").weight, 10)
        self.assertEqual(new.criterion("people_management").kind, "required")
        self.assertEqual((new.title, new.instructions), ("РОП (ПО для ресторанов)", "Смотри на результаты отдела."))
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
                self.assertTrue(all(x.basis in S.AUTO_BASES for x in c.criteria if x.kind == "knockout"))

    def test_unknown_template(self):
        with self.assertRaises(CardError):
            S.template("astronaut")


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.card = card(KO, R1, R2, P1, RF)

    def score(self, **judgements):
        base = {"people_management": j("supported"), "sales_management": j("supported"),
                "b2b_sales": j("supported"), "crm": j("supported"), "short_tenure": j("not_mentioned")}
        base.update(judgements)
        return S.score(self.card, base)

    def test_all_supported(self):
        sc = self.score()
        self.assertEqual((sc.score, sc.coverage, sc.knocked_out, sc.review, sc.flags), (100, 1.0, [], [], []))
        self.assertEqual(sc.outcome, "scored")
        self.assertEqual([c.share for c in sc.criteria], [None, 40.0, 30.0, 30.0, None])

    def test_status_credits(self):
        sc = self.score(sales_management=j("partial"), b2b_sales=j("missing"), crm=j("conflicting"))
        self.assertEqual((sc.score, sc.coverage), (20, 1.0))          # 40 * 0.5 of 100 covered

    def test_claim_without_all_quotes_found_is_insufficient_and_reviewed(self):
        sc = self.score(sales_management=j("supported", False))
        self.assertEqual(sc.coverage, 0.6)
        self.assertEqual(sc.score, 100)                                # the other 60 % are supported
        self.assertEqual(sc.review, ["sales_management"])
        row = sc.criteria[1]
        self.assertEqual((row.model_status, row.status, row.review), ("supported", "insufficient", S.NO_QUOTE))
        for judgement in (j("partial", False), j("conflicting", False), j("missing", False),
                          Judgement("supported", 2, 1)):                # one of two quotes is not in the resume
            with self.subTest(judgement=judgement):
                sc = self.score(b2b_sales=judgement)
                self.assertEqual((sc.criteria[2].status, sc.review), ("insufficient", ["b2b_sales"]))

    def test_silence_is_not_mentioned_and_outside_coverage(self):
        """Codex review 3, finding 11, and the author's decision on it: criteria the resume says nothing about gave
        0/100 at 100 % coverage. Requirement changed: an absence without a quote is "not mentioned", not "missing"
        (explicitly not met); it stays outside the coverage; under half the weight mentioned there is no score and
        the candidate goes to a human."""
        row = self.score(b2b_sales=j("missing", quotes=0)).criteria[2]
        self.assertEqual((row.status, row.review), ("not_mentioned", None))
        for silent in (j("missing", quotes=0), j("not_mentioned")):
            with self.subTest(judgement=silent):
                sc = self.score(sales_management=silent, b2b_sales=silent, crm=silent)
                self.assertEqual((sc.score, sc.coverage, sc.outcome), (None, 0.0, "review"))
        sc = self.score(sales_management=j("not_mentioned"), b2b_sales=j("missing"))
        self.assertEqual((sc.score, sc.coverage), (50, 0.6))           # 30 * 1 of the 60 % mentioned

    def test_null_score_under_half_of_the_weight(self):
        sc = self.score(sales_management=j("insufficient"), b2b_sales=j("not_mentioned"))
        self.assertEqual(sc.coverage, 0.3)
        self.assertIsNone(sc.score)
        self.assertTrue(sc.low_coverage)
        self.assertEqual(sc.outcome, "review")                         # was "insufficient"; the author's decision
        half = card(dict(R1, weight=50), dict(R2, weight=50))
        sc = S.score(half, {"sales_management": j("supported"), "b2b_sales": j("insufficient")})
        self.assertEqual((sc.score, sc.coverage), (100, 0.5))          # exactly half is enough

    def test_rounding_is_half_up(self):
        c = card(dict(R1, weight=2), dict(R2, weight=6))
        sc = S.score(c, {"sales_management": j("supported"), "b2b_sales": j("partial")})
        self.assertEqual(sc.score, 63)                                 # (2 + 3) / 8 = 62.5

    def test_knockout(self):
        """Codex review 3, finding 4: a knockout fires only on explicit negative evidence: every quote found, all in
        one place of the resume, speaking of the criterion; anything else goes to a human."""
        cases = [
            (j("missing"), ["people_management"], None),               # clearly not met: proposed refusal
            (j("conflicting"), ["people_management"], None),
            (j("missing", quotes=0), [], S.UNCLEAR),                   # not mentioned is not "has none"
            (j("not_mentioned"), [], S.UNCLEAR),
            (j("conflicting", False), [], S.NO_QUOTE),
            (Judgement("conflicting", 2, 1), [], S.NO_QUOTE),          # one quote real, one not in the resume
            (j("conflicting", one_place=False), [], S.SCATTERED),      # quotes from two jobs
            (j("missing", related=False), [], S.UNRELATED),            # a real line about something else
            (j("partial"), [], S.UNCLEAR),
            (j("insufficient"), [], S.UNCLEAR),
            (j("supported", False), [], S.NO_QUOTE),
            (j("supported"), [], None),
        ]
        for judgement, knocked, reason in cases:
            with self.subTest(judgement=judgement):
                sc = self.score(people_management=judgement)
                self.assertEqual(sc.knocked_out, knocked)
                self.assertEqual(sc.review, ["people_management"] if reason else [])
                self.assertEqual(sc.criteria[0].review, reason)
                self.assertEqual(sc.score, 100)                        # a gate never moves the score
        self.assertEqual(self.score(people_management=j("missing")).outcome, "knockout")
        self.assertEqual(self.score(people_management=j("partial")).outcome, "review")

    def test_free_knockout_never_fires_by_itself(self):
        """Codex review 3, finding 5: a free criterion is not an automatic refusal."""
        free = card(dict(KO, basis="other"), R1)
        no_basis = card({k: v for k, v in KO.items() if k != "basis"}, R1)
        self.assertEqual(no_basis.criterion("people_management").basis, "other")
        for c in (free, no_basis):
            sc = S.score(c, {"people_management": j("conflicting"), "sales_management": j("supported")})
            self.assertEqual((sc.knocked_out, sc.review, sc.criteria[0].review), ([], ["people_management"], S.FREE))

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
        self.assertEqual((sc.score, sc.coverage, sc.outcome), (None, None, "unscored"))

    def test_quotes_related_to_the_criterion(self):
        location = card({"id": "location", "label": "Готов работать в Москве", "kind": "knockout",
                         "basis": "location", "hint": "Город проживания или готовность к переезду."}).criteria[0]
        self.assertTrue(S.related(location, ["Город: Новосибирск", "Переезд: не готов к переезду"]))
        self.assertFalse(S.related(location, ["Должность: Руководитель отдела продаж"]))
        self.assertFalse(S.related(location, ["Опыт работы: ООО «Альфа»"]))       # words every resume carries


if __name__ == "__main__":
    unittest.main()
