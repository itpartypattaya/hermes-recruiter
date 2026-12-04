"""hh.ru: the token file of the client, the access watch and signing in again.

Real story behind it: an agent did not touch hh for 3.5 months, hh burnt the refresh token, and the
loss surfaced only when a person asked about a vacancy. Hence the watch (`recruiter watch`): it checks
access, refreshes an expired access token itself and alerts when access is lost. MCP servers of several
harnesses, the watch and `auth exchange` are different processes sharing one token file, while hh burns
the refresh token at each rotation. So this checks that: the client takes tokens rotated by another
process from the file instead of refreshing with a burnt token from memory; the watch tells "access
lost", "wrong settings" and "could not check" apart, does not cry false ✅ after a network blip, does not
raise an alarm after losing a race, and never prints tokens or secrets even if hh put them in its answer.
No network: calls to hh are replaced.
"""

import asyncio
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from recruiter.boards.hh import auth as A
from recruiter.boards.hh import client as C
from recruiter.boards.hh import oauth as H
from recruiter.boards.hh import watch as W

EXPIRED = (403, {"description": "Unrecognized authorization", "oauth_error": "token-expired",
                 "errors": [{"value": "token_expired", "type": "oauth"}]})
BAD_AUTH = (403, {"description": "Forbidden", "errors": [{"value": "bad_authorization", "type": "oauth"}]})
DEACTIVATED = (400, {"error": "invalid_grant", "error_description": "token deactivated"})
ME_OK = (200, {"first_name": "Вера", "last_name": "Тестова", "employer": {"id": "900001", "name": "ООО Пример"}})
SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)",
            "HH_EMPLOYER_ID": "900001"}


_MTIME = [10**18]


def write_tokens(path: Path, access: str, refresh: str) -> None:
    path.write_text(json.dumps({"access_token": access, "refresh_token": refresh}), encoding="utf-8")
    _MTIME[0] += 10**9
    os.utime(path, ns=(1, _MTIME[0]))  # every write gets a new mtime, even on coarse file systems


class TmpTokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.settings = dict(SETTINGS)
        self.tokens = self.dir / "hh_tokens.json"

    def cfg(self) -> H.HHConfig:
        return H.HHConfig.from_settings(self.settings, self.dir)

    def patch(self, obj, name, val):
        p = mock.patch.object(obj, name, val)
        p.start()
        self.addCleanup(p.stop)

    def saved(self):
        return json.loads(self.tokens.read_text(encoding="utf-8"))

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())


class ClientRereadsTokenFile(TmpTokens):
    """A server keeps its client for months; meanwhile the watch and `auth exchange` rewrite the file."""

    def setUp(self):
        super().setUp()
        write_tokens(self.tokens, "A1", "R1")
        self.client = C.TokenFile(self.cfg())     # the auth of the MCP shell and the CLI
        self.client._load_tokens()

    def test_picks_up_tokens_rotated_by_another_process(self):
        write_tokens(self.tokens, "A2", "R2")
        self.client._load_tokens()
        self.assertEqual((self.client._token, self.client._refresh), ("A2", "R2"))

    def test_refresh_uses_fresh_file_instead_of_burnt_refresh_token(self):
        """The watch already rotated: the refresh token in memory is burnt, a second refresh is invalid_grant."""
        write_tokens(self.tokens, "A2", "R2")
        session = mock.MagicMock()
        session.post.side_effect = AssertionError("refresh with the burnt token R1")
        asyncio.run(self.client._refresh_access_token(session, "A1"))
        self.assertEqual((self.client._token, self.client._refresh), ("A2", "R2"))

    def test_lost_race_to_watch_is_not_an_error(self):
        """Both saw the expired A1 and went with R1; a writer without the lock won and wrote the file."""
        class Resp:
            status = 400

            async def read(self):
                write_tokens(test.tokens, "A9", "R9")   # the other writer saved its pair
                return json.dumps({"error": "invalid_grant", "error_description": "token deactivated"}).encode()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        test = self
        session = mock.MagicMock()
        session.post.return_value = Resp()
        asyncio.run(self.client._refresh_access_token(session, "A1"))
        self.assertEqual(self.client._token, "A9")

    def test_really_dead_refresh_still_raises(self):
        class Resp:
            status = 400

            async def read(self):
                return json.dumps({"error": "invalid_grant", "error_description": "token deactivated"}).encode()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        session = mock.MagicMock()
        session.post.return_value = Resp()
        with self.assertRaises(C.HHAuthError):
            asyncio.run(self.client._refresh_access_token(session, "A1"))

    def test_request_token_already_rotated_in_process_skips_refresh(self):
        """The request left with A0, a sibling coroutine already moved to A1: refreshing R1 with A1 alive is wrong."""
        session = mock.MagicMock()
        session.post.side_effect = AssertionError("needless refresh")
        asyncio.run(self.client._refresh_access_token(session, "A0"))
        self.assertEqual(self.client._token, "A1")

    def test_saved_file_is_private_and_leaves_no_tmp(self):
        self.client._token, self.client._refresh = "A5", "R5"
        self.client._save_tokens()
        self.assertEqual(self.saved(), {"access_token": "A5", "refresh_token": "R5"})
        self.assertEqual(self.files(), ["hh_tokens.json"])
        if os.name == "posix":
            self.assertEqual(self.tokens.stat().st_mode & 0o777, 0o600)


class Watch(TmpTokens):
    def setUp(self):
        super().setUp()
        self.state = W.state_file(self.cfg())
        self.patch(W, "RETRY_S", 0)
        self.patch(W, "RACE_S", 0)
        write_tokens(self.tokens, "A1", "R1")

    def run_watch(self, me, token=None, argv=()):
        """me: access_token → (status, body); token: the POST /token answer or a function (cfg, refresh)."""
        calls = {"me": [], "token": []}

        def fake_me(cfg, t):
            calls["me"].append(t)
            return me(t)

        def fake_token(cfg, refresh):
            calls["token"].append(refresh)
            return token(cfg, refresh) if callable(token) else token

        with mock.patch.object(W, "get_me", side_effect=fake_me), \
                mock.patch.object(W, "refresh", side_effect=fake_token):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = W.main(list(argv), cfg=self.cfg())
        return rc, out.getvalue(), calls

    def test_live_token_is_silent_and_not_rotated(self):
        rc, out, calls = self.run_watch(lambda t: ME_OK)
        self.assertEqual((rc, out, calls["token"]), (0, "", []))
        self.assertEqual(calls["me"], ["A1"])
        self.assertEqual(self.saved(), {"access_token": "A1", "refresh_token": "R1"})

    def test_expired_access_is_refreshed_silently_and_saved(self):
        rc, out, calls = self.run_watch(
            lambda t: ME_OK if t == "A2" else EXPIRED,
            token=(200, {"access_token": "A2", "refresh_token": "R2", "expires_in": 1209600}))
        self.assertEqual(out, "")
        self.assertEqual(calls["token"], ["R1"])
        self.assertEqual(self.saved(), {"access_token": "A2", "refresh_token": "R2"})

    def test_deactivated_refresh_alerts_with_repair_steps(self):
        rc, out, _ = self.run_watch(lambda t: EXPIRED, token=DEACTIVATED)
        self.assertIn("🔴", out)
        self.assertIn("recruiter auth url", out)
        self.assertIn("recruiter auth exchange", out)
        self.assertIn("token deactivated", out)
        self.assertEqual(self.saved(), {"access_token": "A1", "refresh_token": "R1"})

    def test_repair_note_of_the_install_is_in_the_alert(self):
        """An install can say who signs in again and where (one employer account, several people)."""
        self.settings["RECRUITER_HH_REPAIR_NOTE"] = "Ссылку отправить владельцу кабинета в рабочий чат."
        _, out, _ = self.run_watch(lambda t: EXPIRED, token=DEACTIVATED)
        self.assertIn("Ссылку отправить владельцу кабинета в рабочий чат.", out)

    def test_secrets_in_hh_response_never_reach_chat(self):
        leaky = (400, {"error": "invalid_grant",
                       "error_description": "refresh_token R1 for client csecret is dead",
                       "refresh_token": "R1", "access_token": "A1"})
        _, out, _ = self.run_watch(lambda t: EXPIRED, token=leaky)
        self.assertIn("🔴", out)
        for secret in ("A1", "R1", "csecret"):
            self.assertNotIn(secret, out)

    def test_revoked_access_alerts_without_refresh(self):
        """A 403 that is not about expiry: refreshing is pointless (hh would answer "token not expired")."""
        _, out, calls = self.run_watch(lambda t: BAD_AUTH)
        self.assertIn("🔴", out)
        self.assertIn("bad_authorization", out)
        self.assertEqual(calls["token"], [])

    def test_broken_reminds_every_run_then_says_fixed_once(self):
        self.run_watch(lambda t: EXPIRED, token=DEACTIVATED)
        _, again, _ = self.run_watch(lambda t: EXPIRED, token=DEACTIVATED)
        self.assertIn("🔴", again)
        _, fixed, _ = self.run_watch(lambda t: ME_OK)
        self.assertIn("✅", fixed)
        _, quiet, _ = self.run_watch(lambda t: ME_OK)
        self.assertEqual(quiet, "")

    def test_network_blip_is_retried_and_never_yields_false_recovery(self):
        _, out, calls = self.run_watch(lambda t: (None, {"error": "URLError"}))
        self.assertIn("⚠️", out)
        self.assertIn("не удалось проверить", out)
        self.assertNotIn("recruiter auth", out)
        self.assertEqual(len(calls["me"]), 2)
        _, after, _ = self.run_watch(lambda t: ME_OK)
        self.assertEqual(after, "")            # we never said it broke, so we do not say it is fixed

    def test_unknown_does_not_clear_known_breakage(self):
        self.run_watch(lambda t: EXPIRED, token=DEACTIVATED)
        self.run_watch(lambda t: (503, {}))
        _, fixed, _ = self.run_watch(lambda t: ME_OK)
        self.assertIn("✅", fixed)

    def test_rate_limit_is_not_a_relogin(self):
        _, out, calls = self.run_watch(lambda t: (429, {"errors": [{"value": "limit_exceeded"}]}))
        self.assertIn("⚠️", out)
        self.assertNotIn("recruiter auth", out)
        self.assertEqual(len(calls["me"]), 2)

    def test_invalid_client_is_config_not_relogin(self):
        _, out, _ = self.run_watch(lambda t: EXPIRED, token=(400, {"error": "invalid_client"}))
        self.assertIn("🔴", out)
        self.assertIn("HH_CLIENT_ID", out)
        self.assertNotIn("recruiter auth", out)

    def test_other_process_rotated_meanwhile_is_not_a_false_alarm(self):
        def lost_race(cfg, refresh):
            write_tokens(self.tokens, "A9", "R9")
            return DEACTIVATED

        _, out, _ = self.run_watch(lambda t: ME_OK if t == "A9" else EXPIRED, token=lost_race)
        self.assertEqual(out, "")
        self.assertEqual(self.saved(), {"access_token": "A9", "refresh_token": "R9"})

    def test_rotation_seen_under_the_lock_is_used_without_a_refresh(self):
        """While the watch asked /me, another process rotated the pair: R1 is burnt, do not send it to hh."""
        def me(t):
            if t == "A1":
                write_tokens(self.tokens, "A9", "R9")
                return EXPIRED
            return ME_OK if t == "A9" else BAD_AUTH

        _, out, calls = self.run_watch(me, token=DEACTIVATED)
        self.assertEqual(out, "")
        self.assertEqual(calls["token"], [])

    def test_refresh_refused_as_not_expired_is_temporary(self):
        """hh refreshes only an expired token; "token not expired" means the pair on disk still works."""
        _, out, _ = self.run_watch(lambda t: EXPIRED,
                                   token=(400, {"error": "invalid_grant", "error_description": "token not expired"}))
        self.assertIn("⚠️", out)
        self.assertNotIn("🔴", out)
        self.assertNotIn("recruiter auth", out)

    def test_a_crash_of_the_watch_is_not_silence(self):
        """Empty stdout means "all is well"; a crash must say something instead."""
        def boom(t):
            raise RuntimeError("unexpected")
        rc, out, _ = self.run_watch(boom)
        self.assertEqual(rc, 0)
        self.assertIn("⚠️", out)

    def test_new_pair_that_cannot_be_saved_is_reported(self):
        with mock.patch.object(H, "save_tokens", side_effect=OSError(28, "No space left")):
            _, out, _ = self.run_watch(lambda t: EXPIRED,
                                       token=(200, {"access_token": "A2", "refresh_token": "R2"}))
        self.assertIn("🔴", out)
        self.assertIn("записать", out)
        self.assertNotIn("A2", out)

    def test_wrong_employer_is_an_alert(self):
        _, out, _ = self.run_watch(lambda t: (200, {"employer": {"id": "999", "name": "Чужая"}}))
        self.assertIn("🔴", out)
        self.assertIn("999", out)

    def test_applicant_account_is_an_alert_even_without_employer_id_configured(self):
        """HH_EMPLOYER_ID is optional, but an applicant account cannot read vacancies or responses."""
        del self.settings["HH_EMPLOYER_ID"]
        _, out, calls = self.run_watch(lambda t: (200, {"first_name": "Соискатель"}))
        self.assertIn("🔴", out)
        self.assertIn("не аккаунтом работодателя", out)
        self.assertEqual(calls["me"], ["A1"])

    def test_missing_settings_are_a_config_alert_without_calling_hh(self):
        del self.settings["HH_CLIENT_SECRET"]
        _, out, calls = self.run_watch(lambda t: ME_OK)
        self.assertIn("🔴", out)
        self.assertIn("HH_CLIENT_SECRET", out)
        self.assertEqual(calls["me"], [])

    def test_missing_or_corrupt_token_file_alerts(self):
        self.tokens.write_text('{"access_tok', encoding="utf-8")
        _, out, _ = self.run_watch(lambda t: ME_OK)
        self.assertIn("🔴", out)

    def test_corrupt_state_file_does_not_crash(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("not json", encoding="utf-8")
        rc, out, _ = self.run_watch(lambda t: ME_OK)
        self.assertEqual((rc, out), (0, ""))
        self.assertIs(json.loads(self.state.read_text(encoding="utf-8"))["broken"], False)   # repaired

    def test_report_changes_nothing(self):
        rc, out, calls = self.run_watch(lambda t: EXPIRED, token=DEACTIVATED, argv=["--report"])
        self.assertIn("token-expired", out)
        self.assertEqual(calls["token"], [])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.saved(), {"access_token": "A1", "refresh_token": "R1"})


class EnvFile(TmpTokens):
    def test_reads_export_and_quotes_and_environment_wins(self):
        from recruiter.core.home import load_settings
        (self.dir / ".env").write_text('export HH_CLIENT_ID="cid"\nHH_EMPLOYER_ID=\'42\'\nOTHER=x\n# HH_X=1\n',
                                       encoding="utf-8")
        with mock.patch.dict(os.environ, {"HH_CLIENT_SECRET": "from-env", "HH_EMPLOYER_ID": "43"}, clear=False):
            settings = load_settings(self.dir)
        self.assertEqual(settings["HH_CLIENT_ID"], "cid")
        self.assertEqual(settings["HH_EMPLOYER_ID"], "43")
        self.assertEqual(settings["HH_CLIENT_SECRET"], "from-env")
        self.assertNotIn("OTHER", settings)
        cfg = H.HHConfig.from_settings({"HH_CLIENT_ID": "cid"}, self.dir)
        self.assertEqual(cfg.missing(), ["HH_CLIENT_SECRET", "HH_USER_AGENT"])


class AuthExchange(TmpTokens):
    def setUp(self):
        super().setUp()
        write_tokens(self.tokens, "OLD", "OLDR")
        self.pair = (200, {"access_token": "NEW", "refresh_token": "NEWR", "expires_in": 1209600})

    def exchange(self, me):
        with mock.patch.object(H, "post_token", return_value=self.pair), \
                mock.patch.object(H, "get_me", return_value=me), redirect_stdout(io.StringIO()) as out:
            try:
                A.cmd_exchange(self.cfg(), "CODE", None)
                return 0, out.getvalue()
            except SystemExit as e:
                return 1, str(e.code)

    def test_right_employer_is_saved(self):
        rc, out = self.exchange(ME_OK)
        self.assertEqual(rc, 0)
        self.assertEqual(self.saved(), {"access_token": "NEW", "refresh_token": "NEWR"})
        self.assertNotIn("NEW", out)   # neither access nor refresh is printed

    def test_wrong_account_leaves_file_untouched(self):
        rc, msg = self.exchange((200, {"first_name": "Соискатель"}))
        self.assertEqual(rc, 1)
        self.assertEqual(self.saved(), {"access_token": "OLD", "refresh_token": "OLDR"})

    def test_applicant_account_is_refused_without_employer_id_configured(self):
        del self.settings["HH_EMPLOYER_ID"]
        rc, msg = self.exchange((200, {"first_name": "Соискатель"}))
        self.assertEqual(rc, 1)
        self.assertIn("не аккаунтом работодателя", msg)
        self.assertEqual(self.saved(), {"access_token": "OLD", "refresh_token": "OLDR"})

    def test_busy_token_file_keeps_the_verified_pair_aside(self):
        """The code is spent once exchanged: a held lock must not cost the new pair."""
        from recruiter.core import locking
        holder = locking.FileLock(self.cfg().lock_file)
        holder.acquire()
        self.addCleanup(holder.release)
        with mock.patch.object(A, "LOCK_TIMEOUT_S", 0.2):
            rc, msg = self.exchange(ME_OK)
        self.assertEqual(rc, 1)
        self.assertEqual(self.saved(), {"access_token": "OLD", "refresh_token": "OLDR"})
        side = self.tokens.with_name(self.tokens.name + ".unverified")
        self.assertEqual(json.loads(side.read_text(encoding="utf-8"))["access_token"], "NEW")
        self.assertNotIn("NEWR", msg)

    def test_unconfirmed_pair_goes_aside_not_over_working_file(self):
        rc, msg = self.exchange((None, {"error": "URLError"}))
        self.assertEqual(rc, 1)
        self.assertEqual(self.saved(), {"access_token": "OLD", "refresh_token": "OLDR"})
        side = self.tokens.with_name(self.tokens.name + ".unverified")
        self.assertEqual(json.loads(side.read_text(encoding="utf-8"))["access_token"], "NEW")
        self.assertNotIn("NEWR", msg)


if __name__ == "__main__":
    unittest.main()
