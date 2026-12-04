"""The human approves exactly what goes out, and it goes out under the hh account that drafted it.

Requirements (Codex review of the merged code, findings 3 and 8):
- what the human is shown and what is sent come from one checked draft: the stored payload, sealed by the stored
  digest and equal to what the confirmation repeats. A stored row whose text, candidate or vacancy, account or
  time no longer matches its digest (changed in the database) is refused before anyone is asked: nothing is sent;
- a draft remembers the hh manager it was made by, not only the employer: another manager of the same employer
  signed in before the confirmation — or while the human decides — gets a refusal, and nothing is written;
- a database of the previous schema is upgraded; its drafts (no manager recorded) are refused, not sent.
The digest is not a trust anchor against a writer who reseals the row: the plan accepts that an agent with a
terminal in a no-questions mode can call hh directly anyway. No network: a fake hh that follows the specification.
"""

import asyncio
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from recruiter.boards.hh import client as C
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import ConfirmError
from recruiter.core.state import MIGRATIONS, SCHEMA_VERSION, State
from recruiter.service import RecruiterService
from tests._fakehh import FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
TEXT = "Добрый день, Алексей! Удобно созвониться завтра в 11:00?"
OTHER_TEXT = "Добрый день! К сожалению, мы выбрали другого кандидата."
NID = "4000000001"


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.state = State(self.home / "state.sqlite")
        self.addCleanup(self.state.close)
        self.now = [1_800_000_000.0]
        self.svc = RecruiterService(HHConfig.from_settings(SETTINGS, self.home), state=self.state, session="S",
                                    clock=lambda: self.now[0])
        self.asked: list[str] = []

    async def yes(self, draft, preview):
        self.asked.append(preview)
        return True

    def draft(self, text=TEXT) -> str:
        return run(self.svc.message_draft(NID, text))["draft_id"]

    def edit_row(self, draft_id, **columns):
        """What an agent with write access to the local database could do."""
        for column, value in columns.items():
            self.state._db.execute(f"UPDATE drafts SET {column} = ? WHERE id = ?", (value, draft_id))

    def refused(self, reason, coro):
        with self.assertRaises(ConfirmError) as cm:
            run(coro)
        self.assertEqual(cm.exception.reason, reason, str(cm.exception))
        return cm.exception

    def sign_in_as_another_manager(self):
        """Another manager of the same employer signs in (`auth exchange`): /me keeps the employer id."""
        other = copy.deepcopy(self.hh.me)
        other["id"] = "800002"
        other["employer"]["manager_id"] = "800002"
        other["manager"]["id"] = "800002"
        self.hh.me = other


class WhatTheHumanApprovesIsWhatGoesOut(Base):
    def test_stored_text_changed_behind_the_digest_is_refused_before_anyone_is_asked(self):
        """The row now holds another text, its digest still the old one, the call repeats the old text: before the
        fix the human was shown the stored text and the call's text was sent."""
        d = self.draft()
        self.edit_row(d, payload=json.dumps({"negotiation_id": NID, "text": OTHER_TEXT}, ensure_ascii=False))
        self.refused("corrupt", self.svc.message_confirm(d, NID, TEXT, self.yes))
        self.refused("corrupt", self.svc.preview(d, "hh_message", {"negotiation_id": NID, "text": TEXT}))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.hh.chat_writes(), [])

    def test_stored_text_changed_and_repeated_by_the_call_is_refused_too(self):
        d = self.draft()
        self.edit_row(d, payload=json.dumps({"negotiation_id": NID, "text": OTHER_TEXT}, ensure_ascii=False))
        self.refused("corrupt", self.svc.message_confirm(d, NID, OTHER_TEXT, self.yes))
        self.assertEqual(self.hh.chat_writes(), [])

    def test_candidate_or_vacancy_shown_to_the_human_cannot_be_swapped(self):
        d = self.draft()
        preview = json.loads(self.state.get_draft(d)["preview"])
        self.edit_row(d, preview=json.dumps({**preview, "candidate": "Другой Кандидат"}, ensure_ascii=False))
        self.refused("corrupt", self.svc.message_confirm(d, NID, TEXT, self.yes))
        d2 = self.draft()
        preview = json.loads(self.state.get_draft(d2)["preview"])
        self.edit_row(d2, preview=json.dumps({**preview, "vacancy": "Другая вакансия"}, ensure_ascii=False))
        self.refused("corrupt", self.svc.message_confirm(d2, NID, TEXT, self.yes))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.hh.chat_writes(), [])

    def test_a_stored_row_that_is_not_json_is_corrupt_too(self):
        """Codex review 4: broken JSON in the stored payload or preview raised JSONDecodeError before the digest
        check, so the human lost the «create a new draft» hint. Nothing is sent either way."""
        for column in ("payload", "preview"):
            with self.subTest(column=column):
                d = self.draft()
                self.edit_row(d, **{column: '{"negotiation_id": "' + NID})
                self.refused("corrupt", self.svc.message_confirm(d, NID, TEXT, self.yes))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.hh.chat_writes(), [])

    def test_a_draft_cannot_be_made_younger_or_moved_to_another_account(self):
        for column, value in (("created_at", 1_800_000_000.0 + 3600), ("session", "S2"), ("employer", "900002"),
                              ("manager", "800002")):
            d = self.draft()
            self.edit_row(d, **{column: value})
            with self.assertRaises(ConfirmError, msg=column):
                run(self.svc.message_confirm(d, NID, TEXT, self.yes))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.hh.chat_writes(), [])

    def test_the_human_is_shown_the_checked_draft_and_that_draft_is_sent(self):
        d = self.draft()
        out = run(self.svc.message_confirm(d, NID, TEXT, self.yes))
        self.assertTrue(out["sent"])
        self.assertEqual(len(self.asked), 1)
        self.assertIn(TEXT, self.asked[0])
        self.assertIn("Примеров Алексей", self.asked[0])
        self.assertEqual([b["text"] for _, b in self.hh.chat_writes()], [TEXT])

    def test_stage_change_is_sealed_too(self):
        d = run(self.svc.stage_draft(NID, "discard_by_employer"))["draft_id"]
        preview = json.loads(self.state.get_draft(d)["preview"])
        self.edit_row(d, preview=json.dumps({**preview, "to_state": "Приглашение"}, ensure_ascii=False))
        self.refused("corrupt", self.svc.stage_confirm(d, NID, "discard_by_employer", self.yes))
        self.assertEqual(self.hh.writes, [])


class TheManagerWhoDraftedIt(Base):
    def test_draft_remembers_the_manager(self):
        self.assertEqual(self.state.get_draft(self.draft())["manager"], "800001")

    def test_another_manager_of_the_same_employer_gets_no_confirmation(self):
        d = self.draft()
        self.sign_in_as_another_manager()
        self.refused("other_manager", self.svc.message_confirm(d, NID, TEXT, self.yes))
        self.refused("other_manager", self.svc.preview(d, "hh_message", {"negotiation_id": NID, "text": TEXT}))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.state.get_draft(d)["status"], "pending")

    def test_manager_switched_while_the_human_decides_is_not_written(self):
        d = self.draft()

        async def switch_then_yes(draft, preview):
            self.sign_in_as_another_manager()
            return True
        self.refused("other_manager", self.svc.message_confirm(d, NID, TEXT, switch_then_yes))
        self.assertEqual(self.hh.chat_writes(), [])
        self.assertEqual(self.state.get_draft(d)["status"], "pending")

    def test_me_without_a_manager_gets_no_draft(self):
        me = copy.deepcopy(self.hh.me)
        me["employer"].pop("manager_id")
        me.pop("manager")
        self.hh.me = me
        with self.assertRaisesRegex(C.HHAuthError, "manager"):
            run(self.svc.message_draft(NID, TEXT))
        self.assertIsNone(self.state._db.execute("SELECT id FROM drafts").fetchone())


class Upgrade(unittest.TestCase):
    def test_schema_2_file_is_upgraded_and_its_drafts_are_refused_not_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.sqlite"
            con = sqlite3.connect(path)
            for version in (1, 2):
                for statement in MIGRATIONS[version]:
                    con.execute(statement)
            con.execute("PRAGMA user_version = 2")
            con.execute("INSERT INTO drafts (id, kind, session, employer, payload, digest, created_at) VALUES "
                        "('d1', 'hh_message', 'S', '900001', ?, 'old-digest', 1800000000.0)",
                        (json.dumps({"negotiation_id": NID, "text": TEXT}, ensure_ascii=False),))
            con.commit()
            con.close()
            hh = FakeHH()
            install(self, hh)
            state = State(path)
            try:
                self.assertEqual(state.version, SCHEMA_VERSION)
                self.assertEqual(state.get_draft("d1")["manager"], "")
                svc = RecruiterService(HHConfig.from_settings(SETTINGS, Path(tmp)), state=state, session="S",
                                       clock=lambda: 1_800_000_000.0)
                (Path(tmp) / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                          encoding="utf-8")

                async def yes(draft, preview):
                    return True
                with self.assertRaises(ConfirmError) as cm:
                    run(svc.message_confirm("d1", NID, TEXT, yes))
                self.assertIn(cm.exception.reason, ("corrupt", "other_manager"))
                self.assertEqual(hh.chat_writes(), [])
            finally:
                state.close()


if __name__ == "__main__":
    unittest.main()
