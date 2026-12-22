"""Hermes: a preview posted by the plugin, a stage batch and a mark after a check by hand.

The plugin and the model write to the chat through one bot. A model misled by a text it read could post a «preview»
of its own just above the approval card; the card is Hermes's (its buttons cannot be forged), so it is the anchor.
Requirements (design agreed with Codex on 06.12):
- The model never learns what ties the card to the plugin's message: the tool's result holds no preview text, and
  the posted message ends with a check code that is random, new for every post and kept only in memory (not in the
  database, not derived from the draft). The card names that code.
- One post, one card: once a card was put to the person — approved, declined or timed out (Hermes then tells the
  model the card's text) — that code is spent; confirming the same draft again is blocked until the plugin posts
  the preview again with a new code.
- A stage batch goes the same way as a batch of messages: the whole list posted, a short card with the code, one
  approval, the stage and then the message; Hermes on the computer does not take it.
- A mark after a check by hand fits the approval card and is approved there directly.
No network: the fake hh and the fake Hermes of tests/.
"""
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from recruiter.hermes import display
from tests._fakehermes import FakeHermes
from tests._fakehh import install
from tests.test_batch import CHAT, NIDS, recipients
from tests.test_stage_batch import DISCARD, StageHH

TEXT = "Спасибо за отклик! Мы выбрали другого кандидата."
CODE = re.compile(r"Код сверки: ([A-Z0-9]{6})$")


def code_of(posted: str) -> str:
    return CODE.search(posted).group(1)


class HBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hh = StageHH()
        install(self, self.hh)
        self.hermes = FakeHermes(self.hh, Path(tmp.name))
        self.hermes.install(self)
        self.hermes.load()
        self.hermes.policy_source = ""
        self.hermes.session_env = {"HERMES_SESSION_PLATFORM": "telegram", "HERMES_SESSION_CHAT_TYPE": "dm",
                                   "HERMES_SESSION_ACTOR_ID": "111"}
        self.hermes.settings["allowed_user_ids"] = ["telegram:111"]

    def draft(self, ids, operation=None):
        return self.hermes.call("hh_message_batch_draft", {"negotiation_ids": ids, "text": TEXT,
                                                           **({"operation": operation} if operation else {})})

    def confirm(self, d):
        return self.hermes.call("hh_message_batch_confirm", {"draft_id": d.get("draft_id", ""), "text": d.get("text", ""),
                                                             "negotiation_ids": d.get("negotiation_ids", [])})

    def state_file(self) -> Path:
        return Path(self.hermes.plugin_data_dir("hermes-recruiter")) / "state.sqlite"


class PostedPreview(HBase):
    def test_the_model_gets_neither_the_preview_nor_its_code(self):
        d = self.draft(NIDS[:2])
        self.assertTrue(d.get("preview_posted"), d)
        self.assertNotIn("preview", d)
        code = code_of(self.hermes.posted[-1])
        self.assertNotIn(code, str(d))
        self.assertNotIn(self.hermes.posted[-1].split("\n")[-2], str(d))     # «Пакет …, черновик …» neither

    def test_the_card_names_the_code_its_message_ends_with_and_every_post_has_a_new_one(self):
        first = self.draft(NIDS[:2])
        second = self.draft(NIDS[2:4])
        codes = [code_of(p) for p in self.hermes.posted]
        self.assertNotEqual(codes[0], codes[1])
        self.assertEqual(self.confirm(second).get("sent"), NIDS[2:4])
        card = self.hermes.asked[-1]
        self.assertIn(codes[1], card)
        self.assertNotIn(codes[0], card)
        self.assertIsNone(display.unfit(card, "telegram"))
        self.assertEqual(self.confirm(first).get("sent"), NIDS[:2])

    def test_the_code_is_not_kept_in_the_database(self):
        self.draft(NIDS[:2])
        code = code_of(self.hermes.posted[-1])
        db = sqlite3.connect(self.state_file())
        self.addCleanup(db.close)
        dump = "\n".join(db.iterdump())
        self.assertNotIn(code, dump)

    def test_after_a_declined_card_the_same_draft_is_not_asked_again_until_it_is_posted_anew(self):
        d = self.draft(NIDS[:2])
        spent = code_of(self.hermes.posted[-1])
        self.hermes.human = "deny"
        out = self.confirm(d)
        self.assertIn(spent, out.get("blocked", ""))            # Hermes tells the model the card: the code is out
        self.hermes.human = "once"
        asked = len(self.hermes.asked)
        out = self.confirm(d)
        self.assertIn("was not posted", out.get("blocked", ""))
        self.assertEqual(len(self.hermes.asked), asked)          # nobody was asked with the spent code
        again = self.draft(NIDS[:2], operation=d["operation"])
        self.assertNotEqual(code_of(self.hermes.posted[-1]), spent)
        self.assertEqual(self.confirm(again).get("sent"), NIDS[:2])
        self.assertEqual(self.hh.delivered(), 2)

    def test_a_code_no_card_was_shown_with_is_not_spent(self):
        """A confirmation blocked by another open question showed the person nothing: the code still serves."""
        first, second = self.draft(NIDS[:1]), self.draft(NIDS[1:2])
        during = []

        def person(message):
            if not during:
                during.append(self.confirm(second))
            return "once"
        self.hermes.human = person
        self.assertEqual(self.confirm(first).get("sent"), NIDS[:1])
        self.assertIn("waiting for the person's answer", during[0].get("blocked", ""))
        posted = len(self.hermes.posted)
        self.assertEqual(self.confirm(second).get("sent"), NIDS[1:2])
        self.assertEqual(len(self.hermes.posted), posted)

    def test_after_a_stop_the_model_is_told_to_draft_the_rest_anew(self):
        d = self.draft(NIDS[:3])
        self.hh.fail_next[("POST", f"/common/chats/{CHAT[NIDS[1]]}/messages")] = (429, {"errors": [{"type": "limit"}]})
        out = self.confirm(d)
        self.assertEqual((out["sent"], out["remaining"]), (NIDS[:1], NIDS[1:3]), out)
        self.assertNotIn("confirm this draft again", out["next"])
        self.assertIn(f"operation={d['operation']}", out["next"])
        rest = self.draft(NIDS[:3], operation=d["operation"])           # what it was told to do works
        self.assertEqual(self.confirm(rest).get("sent"), NIDS[1:3])

    def test_a_message_too_long_for_the_card_is_pointed_to_a_batch_of_one(self):
        text = "Добрый день! " + "Расскажу подробнее о вакансии и команде. " * 14
        d = self.hermes.call("hh_message_draft", {"negotiation_id": NIDS[0], "text": text})
        self.assertIn("hh_message_batch_draft", d["next"])
        blocked = self.hermes.call("hh_message_confirm", {"draft_id": d["draft_id"], "negotiation_id": NIDS[0], "text": d["text"]})
        self.assertIn("hh_message_batch_draft", blocked["blocked"])
        batch = self.hermes.call("hh_message_batch_draft", {"negotiation_ids": NIDS[:1], "text": text})
        self.assertEqual(self.confirm(batch).get("sent"), NIDS[:1])
        self.assertEqual(self.hh.delivered(), 1)

    def test_a_save_of_a_vacancy_follows_the_same_rule(self):
        self.hermes.secrets["RECRUITER_HH_VACANCY_WRITES"] = "1"
        fields = {"name": "Кладовщик на склад", "area_id": "4", "professional_role_id": "70",
                  "description": "Приём и выдача товара на складе, учёт остатков в 1С, сборка заказов. " * 4,
                  "salary": {"from": 60000, "to": 80000, "currency": "RUR", "gross": False}}
        d = self.hermes.call("hh_vacancy_save_draft", {"fields": fields})
        self.assertNotIn("preview", d)
        code = code_of(self.hermes.posted[-1])
        self.hermes.human = "deny"
        save = {"draft_id": d["draft_id"], "fields": d["fields"]}
        self.assertIn(code, self.hermes.call("hh_vacancy_save_confirm", save).get("blocked", ""))
        self.hermes.human = "once"
        self.assertIn("was not posted", self.hermes.call("hh_vacancy_save_confirm", save).get("blocked", ""))
        d = self.hermes.call("hh_vacancy_save_draft", {"fields": fields})
        out = self.hermes.call("hh_vacancy_save_confirm", {"draft_id": d["draft_id"], "fields": d["fields"]})
        self.assertTrue(out.get("saved"), out)
        self.assertIn(code_of(self.hermes.posted[-1]), self.hermes.asked[-1])


class StageBatch(HBase):
    def sdraft(self, ids, text=TEXT):
        return self.hermes.call("hh_stage_batch_draft", {"negotiation_ids": ids, "action": DISCARD, "text": text})

    def sconfirm(self, d):
        return self.hermes.call("hh_stage_batch_confirm", {"draft_id": d.get("draft_id", ""), "action": DISCARD,
                                                           "negotiation_ids": d.get("negotiation_ids", []),
                                                           "text": d.get("text", "")})

    def test_the_person_approves_the_stage_batch_once_and_saw_every_response(self):
        d = self.sdraft(NIDS[:3])
        self.assertTrue(d.get("preview_posted"), d)
        shown = self.hermes.posted[-1]
        self.assertEqual(recipients(shown), NIDS[:3])
        self.assertIn("«Отказано»", shown)
        self.assertIn(TEXT, shown)
        out = self.sconfirm(d)
        self.assertEqual(out.get("sent"), NIDS[:3], out)
        card = self.hermes.asked[-1]
        self.assertEqual(len(self.hermes.asked), 1)
        self.assertIn(code_of(shown), card)
        self.assertIn("3 откликов", card)
        self.assertIsNone(display.unfit(card, "telegram"))
        for nid in NIDS[:3]:
            self.assertEqual(self.hh.stage_of(nid), DISCARD)
            self.assertEqual([m["text"] for m in self.hh.messages_of(nid)], [TEXT])

    def test_twenty_with_a_usual_refusal_fit_one_message_in_telegram(self):
        d = self.sdraft(NIDS)
        self.assertTrue(d.get("preview_posted"), d)
        self.assertLessEqual(display.units(self.hermes.posted[-1]), display.MESSAGE_BUDGET["telegram"])

    def test_hermes_on_this_computer_does_not_take_stage_batches(self):
        self.hermes.policy_source, self.hermes.session_env = "cli", {}
        out = self.sdraft(NIDS[:1])
        self.assertIn("not confirmed in Hermes on this computer", out.get("error", ""))
        self.assertEqual(self.hh.writes, [])

    def test_yolo_changes_nothing(self):
        d = self.sdraft(NIDS[:2], text="")
        self.hermes.yolo = True
        self.assertIn("did not get a person's approval", self.sconfirm(d).get("error", ""))
        self.assertEqual(self.hh.writes, [])


class CheckByHand(HBase):
    def test_the_mark_is_approved_in_the_card_itself_and_then_the_message_can_go_again(self):
        d = self.draft(NIDS[:2])
        self.hh.lose_answer.add(CHAT[NIDS[1]])
        self.assertEqual(self.confirm(d).get("needs_check"), NIDS[1:2])
        self.hh.lose_answer.clear()
        posted = len(self.hermes.posted)
        c = self.hermes.call("hh_batch_check_draft", {"operation": d["operation"], "delivered": [NIDS[1]]})
        self.assertIn("draft_id", c, c)
        self.assertEqual(len(self.hermes.posted), posted)        # short: no message of its own
        out = self.hermes.call("hh_batch_check_confirm", {"draft_id": c["draft_id"], "operation": d["operation"],
                                                          "delivered": [NIDS[1]], "not_delivered": []})
        self.assertEqual(out.get("checked", {}).get("delivered"), NIDS[1:2], out)
        card = self.hermes.asked[-1]
        self.assertIn(f"отклик {NIDS[1]}", card)
        self.assertIn("больше не отправлять", card)
        self.assertIsNone(display.unfit(card, "telegram"))

    def test_a_mark_without_the_persons_approval_changes_nothing(self):
        d = self.draft(NIDS[:2])
        self.hh.lose_answer.add(CHAT[NIDS[1]])
        self.confirm(d)
        c = self.hermes.call("hh_batch_check_draft", {"operation": d["operation"], "not_delivered": [NIDS[1]]})
        self.hermes.yolo = True
        out = self.hermes.call("hh_batch_check_confirm", {"draft_id": c["draft_id"], "operation": d["operation"],
                                                          "delivered": [], "not_delivered": [NIDS[1]]})
        self.assertIn("did not get a person's approval", out.get("error", ""))
        db = sqlite3.connect(self.state_file())
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT status FROM batch_items WHERE negotiation = ?", (NIDS[1],)).fetchone()[0],
                         "unknown")


if __name__ == "__main__":
    unittest.main()
