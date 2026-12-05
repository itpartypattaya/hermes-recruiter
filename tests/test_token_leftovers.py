"""Temporary token files left by a process killed while saving a pair, and `doctor`.

Requirements:
- `doctor` removes `hh_tokens.json.<pid>.tmp` of a process that no longer runs when it holds nothing new: written
  only in part (killed mid-write: an empty file, cut JSON), or older than the token file (replaced since);
- it never touches the temporary file of a process that runs (another server saving its pair right now);
- a leftover of a dead process holding a whole pair newer than the token file is kept and named: a save that failed
  after hh had burnt the old refresh token leaves the only valid pair there, and removing it would force a new
  sign-in (the error of that save tells the person to rename the file);
- the same for SuperJob's token file; other files next to them stay; running doctor again changes nothing.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from recruiter import doctor
from recruiter.boards.hh.oauth import HHConfig
from recruiter.core.home import pid_alive

SETTINGS = {"HH_CLIENT_ID": "cid", "HH_CLIENT_SECRET": "csecret", "HH_USER_AGENT": "test-agent/1.0 (dev@example.com)"}
PAIR = json.dumps({"access_token": "A1", "refresh_token": "R1"})
NEWER = json.dumps({"access_token": "A2", "refresh_token": "R2"})
OLDER = json.dumps({"access_token": "A0", "refresh_token": "R0"})
NOW = time.time()


def finished_pid() -> int:
    """The id of a process that has run and exited."""
    p = subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL)
    p.wait()
    return p.pid


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.tokens = self.dir / "hh_tokens.json"
        self.dead = finished_pid()

    def put(self, path: Path, text: str, age: float) -> Path:
        path.write_text(text, encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
        return path

    def leftover(self, text: str, age: float, pid: int | None = None, name: str = "hh_tokens.json") -> Path:
        return self.put(self.dir / f"{name}.{pid or self.dead}.tmp", text, age)

    def doctor(self) -> tuple[bool, str]:
        ok, lines = doctor.run(HHConfig.from_settings(SETTINGS, self.dir),
                               get_me=lambda cfg, access: (200, {"employer": {"id": "900001", "name": "ООО Ромашка"}}))
        return ok, "\n".join(lines)


class Leftovers(Base):
    def test_a_half_written_leftover_of_a_dead_process_is_removed(self):
        self.put(self.tokens, PAIR, 60)
        empty = self.leftover("", 10)
        cut = self.leftover(NEWER[:25], 10, pid=finished_pid())
        ok, out = self.doctor()
        self.assertTrue(ok, out)
        self.assertFalse(empty.exists())
        self.assertFalse(cut.exists())
        self.assertIn("убраны временные файлы токенов", out)
        self.assertEqual(self.tokens.read_text(encoding="utf-8"), PAIR)

    def test_a_leftover_the_token_file_replaced_since_is_removed(self):
        self.put(self.tokens, PAIR, 60)
        old = self.leftover(OLDER, 600)
        self.doctor()
        self.assertFalse(old.exists())

    def test_a_newer_whole_pair_is_kept_and_named(self):
        self.put(self.tokens, OLDER, 600)
        only = self.leftover(NEWER, 60)
        ok, out = self.doctor()
        self.assertTrue(ok, out)
        self.assertEqual(only.read_text(encoding="utf-8"), NEWER)
        self.assertIn(f"⚠️ {only.name}", out)
        self.assertIn("переименуйте", out)

    def test_a_whole_pair_stays_while_the_token_file_holds_no_whole_pair(self):
        """Codex 06.12, finding 7: the token file was written after the leftover but is broken (or holds no refresh
        token): the leftover may be the only working pair — kept and named, whatever the times say."""
        only = self.leftover(NEWER, 600)
        for broken in ('{"access_token": "A3", "refr', '{"access_token": "A3"}', ""):
            self.put(self.tokens, broken, 60)
            ok, out = self.doctor()
            self.assertTrue(only.exists(), broken)
            self.assertIn(f"⚠️ {only.name}", out)

    def test_without_a_token_file_a_whole_pair_is_kept(self):
        only = self.leftover(NEWER, 60)
        self.doctor()
        self.assertTrue(only.exists())

    def test_the_file_of_a_running_process_is_not_touched(self):
        self.put(self.tokens, PAIR, 60)
        self.put(self.dir / "sj_tokens.json", json.dumps({"access_token": "S1", "refresh_token": "SR1"}), 60)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        mine = self.leftover("", 10, pid=os.getpid())
        theirs = self.leftover(NEWER[:25], 10, pid=child.pid)
        stale = self.leftover(OLDER, 6000, pid=child.pid, name="sj_tokens.json")  # older, but its writer still runs
        self.doctor()
        self.assertTrue(mine.exists())
        self.assertTrue(theirs.exists())
        self.assertTrue(stale.exists())

    def test_other_files_next_to_the_token_file_stay(self):
        self.put(self.tokens, PAIR, 60)
        others = [self.put(self.dir / name, "", 10) for name in
                  ("hh_tokens.json.lock", "hh_tokens.json.abc.tmp", "hh_tokens.json.bak", "hh_tokens.json.tmp",
                   f"state.sqlite.{self.dead}.tmp")]
        self.doctor()
        self.assertTrue(all(p.exists() for p in others), [p.name for p in others if not p.exists()])

    def test_superjob_leftovers_too(self):
        self.put(self.dir / "sj_tokens.json", json.dumps({"access_token": "S1", "refresh_token": "SR1"}), 60)
        cut = self.leftover('{"access_tok', 10, name="sj_tokens.json")
        only = self.leftover(json.dumps({"access_token": "S2", "refresh_token": "SR2"}), 5, pid=finished_pid(),
                             name="sj_tokens.json")
        self.doctor()
        self.assertFalse(cut.exists())
        self.assertTrue(only.exists())

    def test_running_doctor_again_changes_nothing(self):
        self.put(self.tokens, OLDER, 600)
        self.leftover("", 10)
        only = self.leftover(NEWER, 60, pid=finished_pid())
        self.doctor()
        before = sorted(p.name for p in self.dir.iterdir())
        ok, out = self.doctor()
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), before)
        self.assertNotIn("убраны", out)
        self.assertTrue(only.exists())


class PidAlive(unittest.TestCase):
    def test_this_process_a_running_one_and_a_finished_one(self):
        self.assertTrue(pid_alive(os.getpid()))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
        try:
            self.assertTrue(pid_alive(child.pid))
        finally:
            child.kill()
            child.wait()
        self.assertFalse(pid_alive(child.pid))
        self.assertFalse(pid_alive(finished_pid()))


if __name__ == "__main__":
    unittest.main()
