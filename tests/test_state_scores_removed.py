"""The scoring against criteria cards is gone, and so is what it kept.

Requirement: a state file made by an earlier version, with criteria cards and scores of responses (the scores hold
the candidates' names and ages), opens without them — the tables are dropped, not left behind, because the
180-day cleanup of the scores lived in the removed code and the rows would otherwise stay for good. Tasks of the
removed kinds go too; everything else (drafts, the tasks of the kinds that stay) is kept as it was.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from recruiter.core.state import MIGRATIONS, State

EMPLOYER = "900001"


CARD = {"vacancy": "900000101", "version": 1, "digest": "d1"}


def payload(kind: str, card: dict | None) -> str:
    """A task as 0.1.2 stored it (recruiter.assess.task.Task.to_dict of that version)."""
    import json
    return json.dumps({"id": f"t-{kind}", "kind": kind, "prompt_version": "1",
                       "sources": [{"name": "resume", "id": "r1", "digest": "x"}], "card": card, "negotiation": None})


def old_file(path: Path) -> None:
    """A state file of schema 8 with a card, a score, tasks of every kind and a draft."""
    con = sqlite3.connect(path)
    for version in range(1, 9):
        for statement in MIGRATIONS[version]:
            con.execute(statement)
    con.execute("PRAGMA user_version = 8")
    con.execute("INSERT INTO cards (employer, vacancy, version, body, digest, note, created_at) "
                "VALUES (?, '900000101', 1, '{}', 'd1', NULL, 1.0)", (EMPLOYER,))
    con.execute("INSERT INTO scores (employer, vacancy, negotiation, card_version, status, score, coverage, outcome, "
                "resume, candidate, resume_title, responded_at, experience_months, age, body, created_at) "
                "VALUES (?, '900000101', '4000000001', 1, 'scored', 80, 1.0, 'scored', 'r1', 'Пример Кандидатов', "
                "'Менеджер', '2026-11-01', 60, 33, '{}', 1.0)", (EMPLOYER,))
    con.executemany("INSERT INTO assess_tasks (employer, id, kind, payload, created_at) VALUES (?, ?, ?, ?, 1.0)",
                    [(EMPLOYER, "t-card", "card", payload("card", CARD)), (EMPLOYER, "t-fit", "fit", payload("fit", CARD)),
                     (EMPLOYER, "t-pair", "pair", payload("pair", None)),
                     (EMPLOYER, "t-summary", "summary", payload("summary", None)),
                     (EMPLOYER, "t-summary-card", "summary", payload("summary", CARD))])
    con.execute("INSERT INTO drafts (id, kind, session, employer, payload, digest, created_at) "
                "VALUES ('d-1', 'message', 's-1', ?, '{}', 'x', 1.0)", (EMPLOYER,))
    con.commit()
    con.close()


class ScoresRemovedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.sqlite"
        old_file(self.path)

    def tables(self) -> set[str]:
        con = sqlite3.connect(self.path)
        try:
            return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            con.close()

    def test_cards_and_scores_are_dropped_and_the_rest_stays(self):
        self.assertTrue({"cards", "scores"} <= self.tables())
        state = State(self.path)
        state.close()
        self.assertNotIn("cards", self.tables())
        self.assertNotIn("scores", self.tables())
        con = sqlite3.connect(self.path)
        try:
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 9)
            ids = sorted(r[0] for r in con.execute("SELECT id FROM assess_tasks"))
            # a summary prepared against a criteria card would come back as a general one without it: it goes too
            self.assertEqual(ids, ["t-pair", "t-summary"])
            self.assertEqual(con.execute("SELECT id FROM drafts").fetchall(), [("d-1",)])
        finally:
            con.close()

    def test_a_candidate_name_of_a_score_is_not_left_in_the_file(self):
        """secure_delete zeroes the freed pages and the journal is wiped when the state opens."""
        State(self.path).close()
        for suffix in ("", "-wal"):
            part = Path(str(self.path) + suffix)
            if part.exists():
                self.assertFalse("Пример Кандидатов".encode("utf-8") in part.read_bytes(), part.name)

    def test_a_fresh_file_has_neither_table(self):
        fresh = self.path.with_name("fresh.sqlite")
        State(fresh).close()
        con = sqlite3.connect(fresh)
        try:
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        finally:
            con.close()
        self.assertFalse({"cards", "scores"} & names)


if __name__ == "__main__":
    unittest.main()
