"""Local state (SQLite with a schema version) and `recruiter doctor`.

State: a new file gets the current schema; reopening keeps the data and does not migrate again; a file
written by a newer version is refused instead of being damaged; a draft outlives a restart of the process
but not its TTL.
Doctor: on a clean machine it says what is missing and fails; with settings and a live employer token it
says `doctor: OK`; it never refreshes or rewrites tokens (it is read-only), and it tells an expired access
token (fine, refreshed on first use) from a lost one and from an applicant account.
"""

import json
import os
import sqlite3
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from recruiter import doctor
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.confirm import TTL_SECONDS, ConfirmError, Gate
from recruiter.core.state import SCHEMA_VERSION, NewerSchema, State

FIX = Path(__file__).parent / "fixtures" / "hh"
SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class StateFile(Tmp):
    def test_new_file_gets_current_schema_and_reopen_keeps_data(self):
        db = self.dir / "state.sqlite"
        s = State(db)
        self.assertEqual(s.version, SCHEMA_VERSION)
        s.insert_draft("d1", "hh_message", "S", {"text": "x"}, "dig", 1.0)
        s.close()
        s2 = State(db)
        self.assertEqual(s2.get_draft("d1")["digest"], "dig")
        s2.close()

    def test_file_of_a_newer_version_is_refused_untouched(self):
        db = self.dir / "state.sqlite"
        con = sqlite3.connect(db)
        con.execute("PRAGMA user_version = 99")
        con.close()
        with self.assertRaises(NewerSchema):
            State(db)
        con = sqlite3.connect(db)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 99)
        self.assertEqual(con.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
        con.close()

    def test_draft_survives_restart_but_not_its_ttl(self):
        db = self.dir / "state.sqlite"
        now = [1000.0]
        s = State(db)
        draft = Gate(s, "S", clock=lambda: now[0]).draft("hh_message", {"negotiation_id": "1", "text": "x"})
        s.close()
        s2 = State(db)
        self.addCleanup(s2.close)
        gate = Gate(s2, "S", clock=lambda: now[0])
        self.assertEqual(gate.check(draft.id, "hh_message", {"negotiation_id": "1", "text": "x"}).id, draft.id)
        now[0] += TTL_SECONDS + 1
        with self.assertRaises(ConfirmError):
            gate.check(draft.id, "hh_message", {"negotiation_id": "1", "text": "x"})


class BrokenDatabase(Tmp):
    def test_service_starts_without_its_database_and_says_why_on_use(self):
        """A database of a newer version must not stop the MCP server from starting (doctor must stay reachable)."""
        from recruiter.service import RecruiterService
        con = sqlite3.connect(self.dir / "state.sqlite")
        con.execute("PRAGMA user_version = 99")
        con.close()
        service = RecruiterService(HHConfig.from_settings(SETTINGS, self.dir))     # does not raise
        with self.assertRaises(NewerSchema):
            service.gate.check("00000000-0000-4000-8000-000000000001", "hh_message", {})


class Doctor(Tmp):
    def cfg(self, **extra):
        return HHConfig.from_settings({**SETTINGS, **extra}, self.dir)

    def tokens(self):
        (self.dir / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                 encoding="utf-8")

    def run_doctor(self, cfg, me):
        calls = []

        def fake_me(c, access):
            calls.append(access)
            return me

        ok, lines = doctor.run(cfg, get_me=fake_me)
        return ok, "\n".join(lines), calls

    def test_clean_machine_says_what_is_missing(self):
        ok, out, calls = self.run_doctor(HHConfig.from_settings({}, self.dir), (200, fixture("me_employer.json")))
        self.assertFalse(ok)
        self.assertIn("HH_CLIENT_ID", out)
        self.assertIn("recruiter auth url", out)
        self.assertTrue(out.endswith("doctor: FAIL"))
        self.assertEqual(calls, [])

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX")
    def test_the_journal_files_of_the_database_are_checked_like_the_database(self):
        # -wal and -shm hold recent rows of state.sqlite — references, scores — until they are moved into it; they
        # exist while a process has the database open: here an MCP server of another harness
        self.tokens()
        (self.dir / "hh_tokens.json").chmod(0o600)
        server = State(self.dir / "state.sqlite")
        self.addCleanup(server.close)
        server.save_consent("900001", "label:Пример", "Мария Пример", "", "РОП", "в чате", 1_800_000_000.0)
        for name, mode in (("state.sqlite", 0o600), ("state.sqlite-wal", 0o644), ("state.sqlite-shm", 0o640)):
            (self.dir / name).chmod(mode)
        _, out, _ = self.run_doctor(self.cfg(), (200, fixture("me_employer.json")))
        self.assertIn("state.sqlite-wal доступен не только вам (права 644)", out)
        self.assertIn("state.sqlite-shm доступен не только вам (права 640)", out)
        self.assertNotIn("файл state.sqlite доступен", out)

    @unittest.skipUnless(os.name == "posix", "file modes are POSIX")
    def test_a_journal_file_gone_between_two_looks_is_skipped_not_a_crash(self):
        # the last connection of another process closes: SQLite removes -wal right after doctor saw it
        self.tokens()
        (self.dir / "hh_tokens.json").chmod(0o600)
        real_exists = Path.exists
        with unittest.mock.patch.object(Path, "exists", lambda path: path.name == "state.sqlite-wal"
                                        or real_exists(path)):
            ok, out, _ = self.run_doctor(self.cfg(), (200, fixture("me_employer.json")))
        self.assertTrue(ok, out)
        self.assertNotIn("state.sqlite-wal", out)

    def test_ready_machine_is_ok_and_names_the_employer(self):
        self.tokens()
        ok, out, _ = self.run_doctor(self.cfg(), (200, fixture("me_employer.json")))
        self.assertTrue(ok, out)
        self.assertIn("900001", out)
        self.assertTrue(out.endswith("doctor: OK"))

    def test_expired_access_is_fine_and_doctor_does_not_rotate(self):
        self.tokens()
        before = (self.dir / "hh_tokens.json").read_bytes()
        body = fixture("errors/token_expired.json")["body"]
        ok, out, _ = self.run_doctor(self.cfg(), (403, body))
        self.assertTrue(ok, out)
        self.assertEqual((self.dir / "hh_tokens.json").read_bytes(), before)

    def test_revoked_token_fails_with_relogin_steps(self):
        self.tokens()
        ok, out, _ = self.run_doctor(self.cfg(), (403, fixture("errors/bad_authorization.json")["body"]))
        self.assertFalse(ok)
        self.assertIn("recruiter auth url", out)

    def test_applicant_account_fails(self):
        self.tokens()
        ok, out, _ = self.run_doctor(self.cfg(), (200, fixture("me_applicant.json")))
        self.assertFalse(ok)
        self.assertIn("не аккаунтом работодателя", out)

    def test_other_employer_than_configured_fails(self):
        self.tokens()
        ok, out, _ = self.run_doctor(self.cfg(HH_EMPLOYER_ID="123"), (200, fixture("me_employer.json")))
        self.assertFalse(ok)

    def test_mcp_writes_line_says_which_clients_may_write(self):
        self.tokens()
        ok, out = self.run_doctor_with_clients(frozenset())
        self.assertTrue(ok, out)                        # read-only is a valid setup
        self.assertIn("запись через MCP выключена", out)
        ok, out = self.run_doctor_with_clients(frozenset({"claude-code"}))
        self.assertIn("claude-code", out)

    def run_doctor_with_clients(self, clients):
        ok, lines = doctor.run(self.cfg(), get_me=lambda c, a: (200, fixture("me_employer.json")),
                               confirm_clients=clients)
        return ok, "\n".join(lines)

    def test_network_failure_is_not_ok(self):
        self.tokens()
        ok, out, _ = self.run_doctor(self.cfg(), (None, {"error": "URLError"}))
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
