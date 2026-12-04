"""Criteria cards in the local state: versions, edits, the employer account, a draft made by a model.

Requirements:
- a state file of schema 1 (drafts only) is upgraded in place, the drafts stay;
- every save of a changed card is the next version; saving the same content creates none; an old version stays
  readable, so a score can always name the card it was computed with;
- a card belongs to the employer account it was saved under: another account does not see it;
- an edit applies to the latest version and is saved as the next one;
- a model's draft from the vacancy text is checked: a criterion or instruction about a protected attribute is
  removed and listed (vacancies on hh often ask for "мужчина до 35 лет"); an answer to another task, a changed
  vacancy text or a draft that is not a valid card is refused with reasons.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from recruiter.assess import Rejected, cards
from recruiter.assess.source import from_text
from recruiter.core import scorecard as S
from recruiter.core.scorecard import CardError
from recruiter.core.state import MIGRATIONS, SCHEMA_VERSION, State

VACANCY = ("Менеджер по продажам кровельных материалов, Ростов-на-Дону.\n"
           "Требования: опыт B2B-продаж от 3 лет, знание 1С, мужчина до 35 лет.\n"
           "Будет плюсом: опыт в стройматериалах. Офис, без удалёнки.")


class StateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_1_file_is_upgraded_and_drafts_stay(self):
        con = sqlite3.connect(self.path)
        for statement in MIGRATIONS[1]:
            con.execute(statement)
        con.execute("PRAGMA user_version = 1")
        con.execute("INSERT INTO drafts (id, kind, session, employer, payload, digest, created_at) "
                    "VALUES ('d1', 'message', 's', '900001', '{}', 'x', 1.0)")
        con.commit()
        con.close()
        state = State(self.path)
        try:
            self.assertEqual(state.version, SCHEMA_VERSION)
            self.assertEqual(state.get_draft("d1")["employer"], "900001")
            self.assertEqual(cards.history(state, "900001", "900000101"), [])
        finally:
            state.close()


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "state.sqlite")
        self.card = S.template("sales_manager")

    def tearDown(self):
        self.state.close()
        self.tmp.cleanup()

    def test_versions(self):
        first, created = cards.save(self.state, "900001", "900000101", self.card, "из шаблона", now=10.0)
        self.assertEqual((first.version, created), (1, True))
        again, created = cards.save(self.state, "900001", "900000101", self.card, now=11.0)
        self.assertEqual((again.version, created), (1, False))
        changed = S.apply_edits(self.card, [{"op": "update", "id": "crm_tools", "set": {"weight": 20}}])
        second, created = cards.save(self.state, "900001", "900000101", changed, "CRM важнее", now=12.0)
        self.assertEqual((second.version, created), (2, True))
        self.assertEqual(cards.load(self.state, "900001", "900000101").card, changed)
        self.assertEqual(cards.load(self.state, "900001", "900000101", 1).card, self.card)
        self.assertIsNone(cards.load(self.state, "900001", "900000101", 3))
        history = cards.history(self.state, "900001", "900000101")
        self.assertEqual([(h["version"], h["note"]) for h in history], [(1, "из шаблона"), (2, "CRM важнее")])
        self.assertEqual(second.ref, {"vacancy": "900000101", "version": 2, "digest": changed.digest})
        # going back to the first content is a new version, not a rewrite of history
        third, created = cards.save(self.state, "900001", "900000101", self.card, now=13.0)
        self.assertEqual((third.version, created), (3, True))

    def test_another_employer_does_not_see_the_card(self):
        cards.save(self.state, "900001", "900000101", self.card)
        self.assertIsNone(cards.load(self.state, "900002", "900000101"))
        self.assertEqual(cards.history(self.state, "900002", "900000101"), [])
        other, _ = cards.save(self.state, "900002", "900000101", self.card)
        self.assertEqual(other.version, 1)

    def test_edit_saves_the_next_version(self):
        cards.save(self.state, "900001", "900000101", self.card)
        edited = cards.edit(self.state, "900001", "900000101",
                            [{"op": "remove", "id": "inbound_leads"}], "убрали входящие")
        self.assertEqual(edited.version, 2)
        self.assertNotIn("inbound_leads", edited.card.ids)
        with self.assertRaises(CardError):
            cards.edit(self.state, "900001", "900000199", [{"op": "remove", "id": "crm_tools"}])
        with self.assertRaises(CardError):
            cards.edit(self.state, "900001", "900000101", [{"op": "update", "id": "crm_tools",
                                                             "set": {"label": "Только мужчины"}}])
        self.assertEqual(cards.load(self.state, "900001", "900000101").version, 2)

    def test_vacancy_key_is_required(self):
        for key in ("", "  ", None):
            with self.subTest(key=key), self.assertRaises(CardError):
                cards.save(self.state, "900001", key, self.card)


def draft_answer(task, **changes):
    answer = {
        "schema_version": "1.0", "kind": "card", "task_id": task.id,
        "title": "Менеджер по продажам кровельных материалов",
        "instructions": "Смотри на опыт в стройматериалах.",
        "criteria": [
            {"id": "location", "label": "Работа в офисе в Ростове-на-Дону", "kind": "knockout", "weight": 10,
             "hint": ""},
            {"id": "b2b_sales", "label": "Опыт B2B-продаж от 3 лет", "kind": "required", "weight": 40, "hint": ""},
            {"id": "one_c", "label": "Знание 1С", "kind": "required", "weight": 20, "hint": ""},
            {"id": "age_gender", "label": "Мужчина до 35 лет", "kind": "knockout", "hint": ""},
            {"id": "building", "label": "Опыт в стройматериалах", "kind": "preferred", "weight": 15, "hint": ""},
        ],
        "skipped": [{"text": "мужчина до 35 лет", "reason": "пол и возраст не критерии"}],
    }
    answer.update(changes)
    return answer


class DraftTest(unittest.TestCase):
    def setUp(self):
        self.vacancy = from_text("vacancy", "hh-vacancy:900000101", VACANCY, "vacancy")

    def test_prompt(self):
        prepared = cards.prepare_card(self.vacancy)
        self.assertIn(VACANCY, prepared.prompt)
        self.assertIn(prepared.task.id, prepared.prompt)
        self.assertNotIn("{{", prepared.prompt)
        self.assertNotIn("Шаблон роли", prepared.prompt)
        based = cards.prepare_card(self.vacancy, S.template("sales_manager"))
        self.assertIn("Шаблон роли", based.prompt)
        self.assertIn("b2b_sales", based.prompt)
        self.assertNotEqual(based.task.id, prepared.task.id)
        self.assertEqual(cards.prepare_card(self.vacancy).task, prepared.task)     # same input, same task

    def test_protected_attributes_are_removed_and_listed(self):
        prepared = cards.prepare_card(self.vacancy)
        answer = draft_answer(prepared.task, instructions="Предпочтение мужчинам.")
        draft = cards.submit_card(prepared.task, [self.vacancy], json.dumps(answer, ensure_ascii=False))
        self.assertEqual(draft.card.ids, ["location", "b2b_sales", "one_c", "building"])
        self.assertEqual(draft.card.criterion("location").weight, 0)              # a gate has no weight
        self.assertEqual(draft.card.instructions, "")
        self.assertEqual(len(draft.dropped), 2)
        self.assertIn("Мужчина до 35 лет", draft.dropped[0])
        self.assertEqual(draft.skipped, answer["skipped"])

    def test_answer_to_another_task_or_vacancy_is_refused(self):
        prepared = cards.prepare_card(self.vacancy)
        with self.assertRaises(Rejected) as ctx:
            cards.submit_card(prepared.task, [self.vacancy], draft_answer(prepared.task, task_id="0" * 24))
        self.assertIn("task_id", " ".join(ctx.exception.reasons))
        changed = from_text("vacancy", "hh-vacancy:900000101", VACANCY + " Зарплата выше.", "vacancy")
        with self.assertRaises(Rejected) as ctx:
            cards.submit_card(prepared.task, [changed], draft_answer(prepared.task))
        self.assertEqual(ctx.exception.code, "stale_task")
        based = cards.prepare_card(self.vacancy, S.template("sales_manager"))
        with self.assertRaises(Rejected) as ctx:
            cards.submit_card(based.task, [self.vacancy], draft_answer(based.task))      # base not given back
        self.assertEqual(ctx.exception.code, "stale_task")
        draft = cards.submit_card(based.task, [self.vacancy], draft_answer(based.task), S.template("sales_manager"))
        self.assertEqual(draft.card.template, "sales_manager")

    def test_invalid_draft_is_refused_with_reasons(self):
        prepared = cards.prepare_card(self.vacancy)
        bad = draft_answer(prepared.task)
        bad["criteria"][1]["kind"] = "must_have"
        with self.assertRaises(Rejected) as ctx:
            cards.submit_card(prepared.task, [self.vacancy], bad)
        self.assertEqual(ctx.exception.code, "invalid_output")
        self.assertTrue(any("kind" in r for r in ctx.exception.reasons))
        only_forbidden = draft_answer(prepared.task, criteria=[draft_answer(prepared.task)["criteria"][3]])
        with self.assertRaises(Rejected):
            cards.submit_card(prepared.task, [self.vacancy], only_forbidden)
        with self.assertRaises(Rejected):
            cards.submit_card(prepared.task, [self.vacancy], "не JSON")


if __name__ == "__main__":
    unittest.main()
