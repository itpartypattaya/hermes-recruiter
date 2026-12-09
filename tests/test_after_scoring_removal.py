"""What the removal of scoring (01c4d07) left to say and to handle, from its review before 0.1.3.

Requirements:
- a state file of schema 8 whose cards or scores table is already gone (dropped by hand, say) still opens: the
  migration does not fail on a table it is told to remove;
- the task of a client CV passed to recruiter_submit gets an explained refusal that names the right tool, not a
  crash;
- no text the recruiter or the model reads promises what the program no longer does: the comparison report does
  not speak of a score and a verdict as the model's assessment, the summary report does not say it removed facts
  about protected topics, and the prompts do not say the program removes or refuses such an answer (they still
  ask the model to leave these topics out).
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from recruiter.assess import Rejected, comparison, summary, task
from recruiter.core.state import MIGRATIONS, State

EMPLOYER = "900001"
PROMPTS = Path(__file__).resolve().parents[1] / "recruiter" / "assess" / "prompts"


class Migration(unittest.TestCase):
    def test_a_schema_8_file_without_the_scores_or_cards_table_opens(self):
        for missing in ("scores", "cards"):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "state.sqlite"
                con = sqlite3.connect(path)
                for version in range(1, 9):
                    for statement in MIGRATIONS[version]:
                        con.execute(statement)
                con.execute(f"DROP TABLE {missing}")
                con.execute("PRAGMA user_version = 8")
                con.commit()
                con.close()
                state = State(path)
                self.assertEqual(state.version, 9)
                state.close()


class SubmitOfAClientCvTask(unittest.TestCase):
    def test_it_is_refused_with_the_right_tool_named(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = State(Path(tmp.name) / "state.sqlite")
        self.addCleanup(state.close)
        state.insert_task(EMPLOYER, "cv-1", "cv", {"kind": "cv", "level": "L1", "prompt": "x", "source": {}}, 1.0)
        with self.assertRaises(Rejected) as ctx:
            task.load(state, EMPLOYER, "cv-1")
        self.assertIn("recruiter_cv_submit", " ".join(ctx.exception.reasons))


class NoPromiseOfWhatIsGone(unittest.TestCase):
    def test_the_comparison_report_speaks_of_no_score(self):
        self.assertNotIn("балл", comparison.REPORT_CLAIM.lower())

    def test_the_summary_report_does_not_claim_protected_topics_were_removed(self):
        source = Path(summary.__file__).read_text(encoding="utf-8")
        self.assertNotIn("касались защищённых признаков", source)

    def test_the_prompts_ask_but_do_not_promise_a_filter(self):
        for name, promise in (("summary.txt", "факт или вопрос о них программа удаляет"),
                              ("resume_resume.txt", "темами сравнения: такой ответ не принимается")):
            with self.subTest(prompt=name):
                text = (PROMPTS / name).read_text(encoding="utf-8")
                self.assertNotIn(promise, text)
                self.assertIn("возраст", text)          # the request to leave the topics out stays


if __name__ == "__main__":
    unittest.main()
