"""Local state in SQLite: drafts waiting for a human and what was done with them.

No candidate database (hh.ru terms, 4.3): rows hold ids, statuses and the text the human approved,
not resumes. The schema version lives in `PRAGMA user_version`; each migration runs in its own
write transaction and re-reads the version inside it, so two processes opening a new file at once
do not both run the same migration.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """CREATE TABLE drafts (
            id          TEXT PRIMARY KEY,
            kind        TEXT NOT NULL,
            session     TEXT NOT NULL,
            payload     TEXT NOT NULL,
            digest      TEXT NOT NULL,
            preview     TEXT,
            created_at  REAL NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done')),
            result      TEXT,
            done_at     REAL
        )""",
        "CREATE INDEX drafts_by_session ON drafts (session, status)",
    ),
}


class NewerSchema(RuntimeError):
    pass


class State:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._migrate()
        except BaseException:
            self._db.close()        # an open handle keeps the file locked on Windows
            raise

    def close(self) -> None:
        self._db.close()

    @property
    def version(self) -> int:
        return self._db.execute("PRAGMA user_version").fetchone()[0]

    def _migrate(self) -> None:
        if self.version > SCHEMA_VERSION:
            raise NewerSchema(
                f"{self.path.name} has schema {self.version}, this hermes-recruiter knows up to {SCHEMA_VERSION}: "
                "update the package")
        for target in range(1, SCHEMA_VERSION + 1):
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if self.version >= target:       # another process got here first
                    self._db.execute("COMMIT")
                    continue
                for statement in MIGRATIONS[target]:
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {int(target)}")
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    # ── drafts ────────────────────────────────────────────────────────────────

    def insert_draft(self, draft_id: str, kind: str, session: str, payload: dict, digest: str,
                     created_at: float, preview: dict | None = None) -> None:
        """preview: what the human is shown (names, stages); not part of the digest, not repeated by confirm."""
        self._db.execute(
            "INSERT INTO drafts (id, kind, session, payload, digest, created_at, preview) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (draft_id, kind, session, json.dumps(payload, ensure_ascii=False, sort_keys=True), digest, created_at,
             json.dumps(preview or {}, ensure_ascii=False, sort_keys=True)))

    def get_draft(self, draft_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()

    def mark_done(self, draft_id: str, result: dict, done_at: float) -> bool:
        """Pending → done. False when the draft was not pending (already done or unknown)."""
        cur = self._db.execute(
            "UPDATE drafts SET status = 'done', result = ?, done_at = ? WHERE id = ? AND status = 'pending'",
            (json.dumps(result, ensure_ascii=False, sort_keys=True), done_at, draft_id))
        return cur.rowcount == 1
