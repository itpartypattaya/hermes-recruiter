"""hh.ru client: rotation edge cases, transport safety and what error text may carry.

Requirements:
- two requests of one process that both meet an expired token rotate it once and both succeed;
- a refresh hh could not answer (429, 5xx, a non-JSON gateway page, "token not expired") is a temporary
  error: the pair on disk stays and nobody is told to sign in again;
- on Windows a rename that loses to a reader or an antivirus is retried, not given up after one try
  (the refresh token is already burnt by then);
- requests carrying the token never follow a redirect: the bearer header must not reach another host;
- ids from the model cannot steer a request to another hh endpoint;
- error text shows hh's codes, never free text that might hold a token or a secret;
- the authorization is pluggable: with another auth (the Hermes shell has no token file) every request,
  the resume PDF included, goes through that auth, only to api.hh.ru, and hh's refusals stay HHError.
"""

import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from recruiter.boards.hh import client as C
from recruiter.boards.hh import oauth as H
from recruiter.core import home
from tests._fakehh import FakeHH, install

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.tokens = self.home / "hh_tokens.json"
        self.tokens.write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}), encoding="utf-8")
        self.hh = FakeHH()
        install(self, self.hh)
        self.client = C.HHClient(H.HHConfig.from_settings(SETTINGS, self.home))

    def saved(self):
        return json.loads(self.tokens.read_text(encoding="utf-8"))


class Rotation(Base):
    def test_two_requests_meeting_an_expired_token_rotate_once(self):
        self.hh.valid_token = "A2"                    # A1 on disk has expired

        async def both():
            return await asyncio.gather(self.client.me(), self.client.me())

        results = asyncio.run(both())
        self.assertEqual([r["employer"]["id"] for r in results], ["900001", "900001"])
        self.assertEqual(len(self.hh.token_calls), 1)
        self.assertEqual(self.saved(), {"access_token": "A2", "refresh_token": "R2"})

    def test_cancelled_call_does_not_abandon_a_rotation_half_way(self):
        """hh burns the refresh token when it gets the POST: the new pair must reach the disk even if the tool
        call that triggered the rotation is cancelled while waiting for the answer."""
        self.hh.valid_token = "A2"
        self.hh.token_delay = 0.3

        async def cancel_mid_rotation():
            task = asyncio.ensure_future(self.client.me())
            while not self.hh.token_calls:
                await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.6)                  # the shielded rotation finishes on its own

        asyncio.run(cancel_mid_rotation())
        self.assertEqual(self.saved(), {"access_token": "A2", "refresh_token": "R2"})

    def test_unavailable_token_endpoint_is_temporary_and_keeps_the_pair(self):
        self.hh.valid_token = "A2"
        for answer in ((503, {"errors": [{"type": "service_unavailable"}]}), (429, {}),
                       (502, b"<html>Bad gateway</html>"),
                       (400, {"error": "invalid_grant", "error_description": "token not expired"})):
            with self.subTest(answer=answer[0]):
                with mock.patch.object(self.hh, "token", return_value=answer):
                    with self.assertRaises(C.HHError) as cm:
                        asyncio.run(self.client.me())
                self.assertNotIsInstance(cm.exception, C.HHAuthError)
                self.assertNotIn("sign in", str(cm.exception))
                self.assertEqual(self.saved(), {"access_token": "A1", "refresh_token": "R1"})

    def test_rename_that_loses_to_a_reader_is_retried(self):
        self.hh.valid_token = "A2"
        real_replace = home.os.replace
        failures = [PermissionError(13, "in use"), PermissionError(13, "in use")]

        def flaky(src, dst):
            if failures:
                raise failures.pop()
            return real_replace(src, dst)

        with mock.patch.object(home.os, "replace", side_effect=flaky), mock.patch.object(home, "REPLACE_PAUSE_S", 0):
            asyncio.run(self.client.me())
        self.assertEqual(self.saved(), {"access_token": "A2", "refresh_token": "R2"})
        self.assertEqual(sorted(p.name for p in self.home.glob("hh_tokens.json*")), ["hh_tokens.json",
                                                                                     "hh_tokens.json.lock"])

    def test_rename_that_never_succeeds_keeps_the_new_pair_on_disk(self):
        self.hh.valid_token = "A2"
        with mock.patch.object(home.os, "replace", side_effect=PermissionError(13, "in use")), \
                mock.patch.object(home, "REPLACE_PAUSE_S", 0):
            with self.assertRaises(C.HHAuthError) as cm:
                asyncio.run(self.client.me())
        kept = list(self.home.glob("hh_tokens.json.*.tmp"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(json.loads(kept[0].read_text(encoding="utf-8")), {"access_token": "A2", "refresh_token": "R2"})
        self.assertNotIn("A2", str(cm.exception))


class SwitchedAccount(Base):
    def test_vacancies_are_read_of_the_account_signed_in_now(self):
        """`auth exchange` with another account while the MCP server runs."""
        asked, send = [], self.client.auth.send

        async def recording(method, url, headers, **kwargs):
            asked.append(url)
            return await send(method, url, headers, **kwargs)
        self.client.auth.send = recording
        asyncio.run(self.client.active_vacancies())
        self.hh.me = json.loads(json.dumps(self.hh.me))
        self.hh.me["employer"]["id"] = "900009"
        with self.assertRaises(C.HHError):                 # the fake knows the vacancies of the first employer only
            asyncio.run(self.client.active_vacancies())
        self.assertEqual([u.split("/employers/")[1].split("/")[0] for u in asked if "/employers/" in u],
                         ["900001", "900009"])


class Transport(Base):
    def test_ids_from_the_model_cannot_reach_another_endpoint(self):
        for call in (lambda: self.client.resume("../me"), lambda: self.client.negotiation("1/../../me"),
                     lambda: self.client.negotiations("900000101", collection="response?x=1")):
            with self.assertRaises(C.UnsafeId):
                asyncio.run(call())
        self.assertEqual(self.hh.calls, [])

    def test_error_text_has_codes_not_free_text(self):
        leaky = {"description": "token A1secret for csecret is broken",
                 "errors": [{"type": "bad_argument", "value": "Abc123Secret"}, {"type": "x", "value": "ok_code"}]}
        text = str(C.HHError(400, leaky))
        for secret in ("A1secret", "csecret", "Abc123Secret"):
            self.assertNotIn(secret, text)
        self.assertIn("ok_code", text)


class NoRedirects(unittest.TestCase):
    """urllib repeats the Authorization header on a redirect to another host; the sync calls must not follow."""

    def test_me_does_not_follow_a_redirect(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/me":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{server.server_address[1]}/elsewhere")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        cfg = H.HHConfig.from_settings(SETTINGS, Path(tempfile.gettempdir()))
        with mock.patch.object(H, "API", f"http://127.0.0.1:{server.server_address[1]}"):
            status, _ = H.get_me(cfg, "A1")
        self.assertEqual(status, 302)
        self.assertEqual([p for p, _ in seen], ["/me"])



class RecordingAuth:
    """Another auth, as the Hermes shell will plug in: no token file, the shell adds the credentials."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.sent = []

    async def send(self, method, url, headers, **kwargs):
        self.sent.append((method, url, dict(headers)))
        status, body = self.answers.pop(0)
        return status, body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")


class PluggableAuth(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)                  # no hh_tokens.json here at all
        self.cfg = H.HHConfig.from_settings(SETTINGS, self.home)
        install(self, FakeHH())                     # a request that bypassed the auth would reach the fake and fail

    def test_requests_go_through_the_plugged_auth(self):
        me = {"id": "1", "employer": {"id": "900001", "name": "ООО «Пример»"}}
        auth = RecordingAuth([(200, me)])
        client = C.HHClient(self.cfg, auth=auth)
        self.assertEqual(asyncio.run(client.current_employer()), "900001")
        method, url, headers = auth.sent[0]
        self.assertEqual((method, url), ("GET", "https://api.hh.ru/me"))
        self.assertEqual(headers.get("HH-User-Agent"), SETTINGS["HH_USER_AGENT"])
        self.assertNotIn("Authorization", headers)  # credentials are the auth's business

    def test_refusal_from_hh_through_another_auth_is_an_hh_error(self):
        auth = RecordingAuth([(403, {"errors": [{"type": "forbidden"}]})])
        with self.assertRaises(C.HHError) as cm:
            asyncio.run(C.HHClient(self.cfg, auth=auth).negotiation("4000000001"))
        self.assertEqual((cm.exception.status, cm.exception.codes), (403, ["forbidden"]))

    def test_resume_pdf_goes_through_the_auth_and_never_leaves_hh(self):
        resume = {"id": "abc", "download": {"pdf": {"url": "https://api.hh.ru/resumes/abc/download/x.pdf"}}}
        auth = RecordingAuth([(200, resume), (200, b"%PDF-1.4 x")])
        path = asyncio.run(C.HHClient(self.cfg, auth=auth).download_resume_pdf("abc", self.home / "pdf"))
        self.assertEqual(path.read_bytes(), b"%PDF-1.4 x")
        self.assertEqual([u for _, u, _ in auth.sent], ["https://api.hh.ru/resumes/abc",
                                                         "https://api.hh.ru/resumes/abc/download/x.pdf"])
        resume["download"]["pdf"]["url"] = "https://files.example.com/x.pdf"
        auth = RecordingAuth([(200, resume)])
        with self.assertRaises(C.UnsafeURL):
            asyncio.run(C.HHClient(self.cfg, auth=auth).download_resume_pdf("abc", self.home / "pdf"))
        self.assertEqual(len(auth.sent), 1)

if __name__ == "__main__":
    unittest.main()
