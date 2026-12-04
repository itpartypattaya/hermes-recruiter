"""Two processes, one token file: neither burns the other's refresh token.

Real setup: every AI harness starts its own MCP server, so two or three processes share the hh token file,
and hh's refresh token is one-time. When the access token expires, all of them get 403 token-expired at
about the same time. Requirement: exactly one of them rotates the pair, the others pick the new pair up
from the file, and every request succeeds — nobody gets `invalid_grant` and nobody has to sign in again.

The fake hh here is a real HTTP server: GET /me holds both requests until both arrived (so they really
overlap), POST /token burns the refresh token at once and answers a second later, like a slow network.
The two clients are real child processes.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from recruiter.core.locking import FileLock, LockTimeout

CHILD = Path(__file__).with_name("_child_client.py")
ME = json.loads((Path(__file__).parent / "fixtures" / "hh" / "me_employer.json").read_text(encoding="utf-8"))
EXPIRED = json.loads((Path(__file__).parent / "fixtures" / "hh" / "errors" / "token_expired.json")
                     .read_text(encoding="utf-8"))["body"]


class SlowHH(BaseHTTPRequestHandler):
    hh = None  # set per test

    def log_message(self, *a):
        pass

    def reply(self, status, body):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        state = self.hh
        token = self.headers.get("Authorization", "")
        if self.path != "/me":
            return self.reply(404, {"errors": [{"type": "not_found"}]})
        if token == f"Bearer {state['access']}" and state["access"] != "A1":
            return self.reply(200, ME)
        try:
            state["barrier"].wait(timeout=10)       # both processes are in flight with the expired token
        except threading.BrokenBarrierError:
            pass
        return self.reply(403, EXPIRED)

    def do_POST(self):
        state = self.hh
        length = int(self.headers.get("Content-Length", 0))
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if self.path != "/token":
            return self.reply(404, {"errors": [{"type": "not_found"}]})
        with state["lock"]:
            state["token_calls"].append(form.get("refresh_token"))
            fresh = form.get("refresh_token") == state["refresh"]
            if fresh:
                state["refresh"], state["access"] = "R2", "A2"     # R1 is burnt from this moment
        if not fresh:
            return self.reply(400, {"error": "invalid_grant", "error_description": "token deactivated"})
        threading.Event().wait(1.0)                                  # a slow answer
        return self.reply(200, {"access_token": "A2", "token_type": "bearer", "expires_in": 1209600,
                                "refresh_token": "R2"})


class TwoProcessesShareTheTokenFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "hh_tokens.json").write_text(json.dumps({"access_token": "A1", "refresh_token": "R1"}),
                                                  encoding="utf-8")
        self.state = {"access": "A1", "refresh": "R1", "token_calls": [], "lock": threading.Lock(),
                      "barrier": threading.Barrier(2)}
        handler = type("Handler", (SlowHH,), {"hh": self.state})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def test_one_rotation_and_both_requests_succeed(self):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        procs = [subprocess.Popen([sys.executable, str(CHILD), str(self.home), self.base], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env) for _ in range(2)]
        results = [p.communicate(timeout=60) for p in procs]
        outputs = [out.decode("utf-8", "replace").strip() + err.decode("utf-8", "replace")[-500:]
                   for out, err in results]
        self.assertEqual([p.returncode for p in procs], [0, 0], outputs)
        self.assertEqual(self.state["token_calls"], ["R1"], outputs)
        saved = json.loads((self.home / "hh_tokens.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"access_token": "A2", "refresh_token": "R2"})


class FileLockBasics(unittest.TestCase):
    def test_second_holder_waits_until_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.lock"
            first = FileLock(path)
            first.acquire()
            with self.assertRaises(LockTimeout):
                FileLock(path, timeout=0.2).acquire()
            first.release()
            second = FileLock(path, timeout=0.2)
            second.acquire()
            second.release()


if __name__ == "__main__":
    unittest.main()
