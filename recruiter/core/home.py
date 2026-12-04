"""Where hermes-recruiter keeps its data: one folder, RECRUITER_HOME (default ~/.recruiter).

    .env                  settings and app secrets as KEY=VALUE lines (HH_CLIENT_ID, HH_CLIENT_SECRET, ...)
    hh_tokens.json        the hh.ru access/refresh pair, mode 0600, replaced atomically
    hh_tokens.json.lock   inter-process lock for token rotation (core/locking.py); never deleted
    state.sqlite          drafts and what was sent (core/state.py)
    cache/                downloaded resumes (deleted after a TTL) and the token watch state

A key set in the process environment wins over the same key in .env: MCP clients usually pass settings
in the "env" block of their server config.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

SETTING_PREFIXES = ("HH_", "RECRUITER_")
REPLACE_TRIES = 10
REPLACE_PAUSE_S = 0.2


def recruiter_home() -> Path:
    raw = os.environ.get("RECRUITER_HOME", "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".recruiter"


def ensure_dir(path: Path) -> Path:
    """Create a private folder (0700 on POSIX; on Windows the profile ACL already keeps it to the user)."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines with an optional `export ` and quotes; only keys of this package are kept."""
    env: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith(SETTING_PREFIXES):
            env[key] = value.strip().strip("\"'")
    return env


def load_settings(home: Path | None = None) -> dict[str, str]:
    home = home or recruiter_home()
    settings = read_env_file(home / ".env")
    for key, value in os.environ.items():
        if key.startswith(SETTING_PREFIXES) and value.strip():
            settings[key] = value.strip()
    return settings


def write_private(path: Path, text: str) -> None:
    """Write atomically with mode 0600 from the moment the file exists, synced to disk before the rename.

    Each process writes its own temporary file, so a parallel writer never renames a half-written one.
    On Windows the rename fails while another process has the target or the new file open (a reader, an
    antivirus scan of the fresh file): it is retried for ~2 s. If it still fails, the temporary file is
    kept — for the token file it is the only copy of a pair hh has already issued.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_PAUSE_S)
