"""The demo (docs/demo) shows what the server does, and it still builds.

Requirements (plan, «Запуск и бренд»: a demo on synthetic fixtures; the author's rule that it rebuilds with one
command):
- The story is played by the real MCP server on the fake hh with invented candidates; only the model's answers
  are canned. What the captions claim must be what the server did: the quotes of the first candidate are found
  and the program scores 100; the quote the canned model invented is reported as not found, its criterion goes to
  a human and the score rests on the rest; the candidate from another city without relocation is a knock-out
  and is left out of the shortlist; the shortlist and its PDF in the demo brand hold no contact and no age.
- The draft writes nothing to hh, nothing is written while the human is asked, and after the human accepted the
  server's question — which shows the exact text — the candidate's chat holds exactly that one message. A client
  the owner did not enable gets the refusal and writes nothing.
- Every scene draws without running past the frame, without a glyph the shipped font lacks, and the whole demo
  stays within a minute. Encoding (ffmpeg) is not run here.
No network: fake hh (tests/_fakehh.py).
"""
import functools
import importlib
import logging
import sys
import unittest
from pathlib import Path

DEMO = Path(__file__).resolve().parents[1] / "docs" / "demo"


def load(name: str):
    if str(DEMO) not in sys.path:
        sys.path.insert(0, str(DEMO))
    return importlib.import_module(name)


@functools.cache
def played() -> dict:
    """One play of the story for all the tests here."""
    logging.disable(logging.ERROR)      # the SDK logs the refusal the story asks for on purpose
    try:
        return load("demo_story").run()
    finally:
        logging.disable(logging.NOTSET)


class Story(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = load("demo_story")
        cls.story = played()
        cls.fits = {f["negotiation_id"]: f for f in cls.story["fits"]}

    def test_quotes_found_in_the_resume_score_full_marks(self):
        fit = self.fits[self.demo.N1]
        self.assertEqual((fit["score"], fit["outcome"]), (100, "scored"))
        quotes = [q for c in fit["criteria"] for q in c["quotes"]]
        self.assertEqual(len(quotes), 3)
        self.assertTrue(all(q["found"] for q in quotes))

    def test_the_invented_quote_is_not_counted_and_goes_to_a_human(self):
        fit = self.fits[self.demo.N2]
        materials = next(c for c in fit["criteria"] if c["label"] == "Знание стройматериалов")
        self.assertEqual(materials["quotes"], [{"text": self.demo.INVENTED, "found": False}])
        self.assertTrue(materials["status"].startswith("мало данных"), materials["status"])
        self.assertEqual((fit["outcome"], fit["review"]), ("review", ["materials"]))
        self.assertEqual(fit["score"], 50)        # B2B partial is half of its weight; materials is not counted

    def test_another_city_without_relocation_is_a_knock_out_left_out_of_the_shortlist(self):
        fit = self.fits[self.demo.N3]
        self.assertEqual((fit["outcome"], fit["knocked_out"]), ("knockout", ["location"]))
        self.assertEqual([r["outcome"] for r in self.story["matrix"]["rows"]], ["scored", "review", "knockout"])
        self.assertEqual(self.story["shortlist"]["negotiation_ids"], [self.demo.N1, self.demo.N2])

    def test_the_shortlist_and_its_pdf_hold_no_contact_and_no_age(self):
        from tests._fakehh import fixture
        resume = fixture("resume_full.json")
        contacts = [c["contact_value"] for c in resume["contact"]]
        pdf = self.story["shortlist"]["pdf_text"]
        self.assertIn(self.story["brand"]["name"], pdf)
        self.assertIn("Примеров Алексей", pdf)
        for document in (self.story["shortlist"]["document"], pdf):
            for hidden in [*contacts, resume["birth_date"], "возраст", f"{resume['age']} "]:
                self.assertNotIn(hidden, document)

    def test_nothing_is_written_before_the_human_accepts_and_one_message_after(self):
        story = self.story
        self.assertEqual((story["writes_after_draft"], story["writes_while_asked"]), (0, 0))
        self.assertIn(story["text"], story["question"])
        self.assertIn("Примеров Алексей", story["question"])
        self.assertTrue(story["sent"]["sent"])
        self.assertEqual(story["chat"], [story["text"]])

    def test_a_client_nobody_enabled_is_refused_and_writes_nothing(self):
        self.assertIn("Writes are off for this client", self.story["read_only"])
        self.assertEqual(self.story["writes_read_only"], 0)


class Frames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = load("build_demo")
        cls.story = played()

    def test_every_scene_draws_inside_the_frame_and_the_demo_lasts_under_a_minute(self):
        total, count = 0.0, 0
        for image, seconds in self.build.frames(self.story, scale=0.5):
            self.assertEqual(image.size, (640, 360))
            total, count = total + seconds, count + 1
        self.assertGreater(count, 20)
        self.assertLessEqual(total, 60.0)
        self.assertGreater(total, 45.0)

    def test_text_that_would_not_fit_or_has_no_glyph_is_refused(self):
        frame = self.build.Frame(0.5)
        with self.assertRaises(self.build.Overflow):
            frame.wrap("а" * 400, 18, 300)
        with self.assertRaises(self.build.Overflow):
            self.build.Frame(0.5, step=0, caption="очень длинная подпись " * 20)
        with self.assertRaises(self.build.Overflow):
            frame.fits(self.build.BOTTOM + 1)
        with self.assertRaises(ValueError):
            frame.text(10, 10, "✅ готово", 16)


if __name__ == "__main__":
    unittest.main()
