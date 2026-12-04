"""Local state in SQLite: drafts waiting for a human and what was done with them; criteria cards, the
assessment tasks given to a model and the scores of responses.

No candidate database (hh.ru terms, 4.3): rows hold ids, statuses, the text the human approved, criteria
cards, digests of sources and scores of responses to the employer's own vacancies (kept 180 days), not resumes. Every row carries the hh employer it was made under: after a sign-in to another employer
account the old rows are not used. The schema version lives in `PRAGMA user_version`; each migration runs in its own
write transaction and re-reads the version inside it, so two processes opening a new file at once
do not both run the same migration.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 4

MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        """CREATE TABLE drafts (
            id          TEXT PRIMARY KEY,
            kind        TEXT NOT NULL,
            session     TEXT NOT NULL,
            employer    TEXT NOT NULL,
            payload     TEXT NOT NULL,
            digest      TEXT NOT NULL,
            preview     TEXT,
            created_at  REAL NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'confirming', 'done', 'unknown')),
            result      TEXT,
            error       TEXT,
            done_at     REAL
        )""",
        "CREATE INDEX drafts_by_session ON drafts (session, status)",
    ),
    2: (
        # Criteria cards: every save is a new version and a version is never changed, so a score always names
        # the card it was computed with. `vacancy` is the hh vacancy id or the user's own key.
        """CREATE TABLE cards (
            employer    TEXT NOT NULL,
            vacancy     TEXT NOT NULL,
            version     INTEGER NOT NULL,
            body        TEXT NOT NULL,
            digest      TEXT NOT NULL,
            note        TEXT,
            created_at  REAL NOT NULL,
            PRIMARY KEY (employer, vacancy, version)
        )""",
        # Assessment tasks given to a model: the card version and the digests of the sources, never their text.
        # An answer is accepted only for a task issued here, under the same employer.
        """CREATE TABLE assess_tasks (
            employer    TEXT NOT NULL,
            id          TEXT NOT NULL,
            kind        TEXT NOT NULL,
            payload     TEXT NOT NULL,
            created_at  REAL NOT NULL,
            PRIMARY KEY (employer, id)
        )""",
    ),
    3: (
        # The hh manager a draft was made by: two managers of one employer share `employer`, and a draft must be
        # sent by the one who made it. Drafts of schema 2 get '' and no longer match their digest (which now
        # seals the manager too), so they are refused; they live 10 minutes anyway.
        "ALTER TABLE drafts ADD COLUMN manager TEXT NOT NULL DEFAULT ''",
    ),
    4: (
        # The score of a response under one version of the vacancy's criteria card (recruiter.assess.scoring): the
        # numbers and statuses the program computed, the model's explanations without quotes from the resume, and
        # what the matrix sorts by. 'failed': the response could not be scored (its resume is gone, the model gave
        # no usable answer); the matrix lists it apart and a pass skips it unless asked to retry.
        """CREATE TABLE scores (
            employer          TEXT NOT NULL,
            vacancy           TEXT NOT NULL,
            negotiation       TEXT NOT NULL,
            card_version      INTEGER NOT NULL,
            status            TEXT NOT NULL CHECK (status IN ('scored', 'failed')),
            score             INTEGER,
            coverage          REAL,
            outcome           TEXT,
            resume            TEXT,
            candidate         TEXT,
            resume_title      TEXT,
            responded_at      TEXT,
            experience_months INTEGER,
            age               INTEGER,
            body              TEXT NOT NULL,
            created_at        REAL NOT NULL,
            PRIMARY KEY (employer, vacancy, negotiation, card_version)
        )""",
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
    # pending ──claim──▶ confirming ──hh accepted──▶ done
    #                        │──declined / hh refused──▶ pending (or unknown, if it was unknown)
    #                        └──no clear answer from hh──▶ unknown (may have gone through; a retry is safe)

    def insert_draft(self, draft_id: str, kind: str, session: str, payload: dict, digest: str,
                     created_at: float, preview: dict | None = None, employer: str = "", manager: str = "") -> None:
        """preview: what the human is shown (names, stages); sealed by the digest with the rest
        (core.confirm.seal), not repeated by confirm."""
        self._db.execute(
            "INSERT INTO drafts (id, kind, session, employer, manager, payload, digest, created_at, preview) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (draft_id, kind, session, employer, manager, json.dumps(payload, ensure_ascii=False, sort_keys=True),
             digest, created_at, json.dumps(preview or {}, ensure_ascii=False, sort_keys=True)))

    def get_draft(self, draft_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()

    def move(self, draft_id: str, from_status: str, to_status: str, error: str | None = None) -> bool:
        """Atomic compare-and-set of the status. False when the draft is not in from_status any more
        (another confirmation took it first)."""
        cur = self._db.execute("UPDATE drafts SET status = ?, error = ? WHERE id = ? AND status = ?",
                               (to_status, error, draft_id, from_status))
        return cur.rowcount == 1

    def mark_done(self, draft_id: str, result: dict, done_at: float) -> bool:
        """Confirming → done. False when the draft was not being confirmed."""
        cur = self._db.execute(
            "UPDATE drafts SET status = 'done', result = ?, error = NULL, done_at = ? "
            "WHERE id = ? AND status = 'confirming'",
            (json.dumps(result, ensure_ascii=False, sort_keys=True), done_at, draft_id))
        return cur.rowcount == 1

    # ── criteria cards ────────────────────────────────────────────────────────

    def save_card(self, employer: str, vacancy: str, body: dict, digest: str, created_at: float,
                  note: str | None = None) -> tuple[int, bool]:
        """(version, created). A new version is the latest + 1, numbered inside one write transaction, so two
        processes saving at once get two versions; saving what the latest version already holds creates nothing."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT version, digest FROM cards WHERE employer = ? AND vacancy = ? ORDER BY version DESC LIMIT 1",
                (employer, vacancy)).fetchone()
            if row and row["digest"] == digest:
                self._db.execute("COMMIT")
                return row["version"], False
            version = (row["version"] if row else 0) + 1
            self._db.execute(
                "INSERT INTO cards (employer, vacancy, version, body, digest, note, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (employer, vacancy, version, json.dumps(body, ensure_ascii=False, sort_keys=True), digest, note,
                 created_at))
            self._db.execute("COMMIT")
            return version, True
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def get_card(self, employer: str, vacancy: str, version: int | None = None) -> sqlite3.Row | None:
        """One version of the card, the latest when version is None."""
        if version is None:
            return self._db.execute(
                "SELECT * FROM cards WHERE employer = ? AND vacancy = ? ORDER BY version DESC LIMIT 1",
                (employer, vacancy)).fetchone()
        return self._db.execute("SELECT * FROM cards WHERE employer = ? AND vacancy = ? AND version = ?",
                                (employer, vacancy, version)).fetchone()

    def card_versions(self, employer: str, vacancy: str) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT version, digest, note, created_at FROM cards WHERE employer = ? AND vacancy = ? ORDER BY version",
            (employer, vacancy)).fetchall()

    # ── assessment tasks ──────────────────────────────────────────────────────

    def insert_task(self, employer: str, task_id: str, kind: str, payload: dict, created_at: float) -> None:
        """The id is derived from the content, so issuing the same task again changes nothing."""
        self._db.execute(
            "INSERT OR IGNORE INTO assess_tasks (employer, id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (employer, task_id, kind, json.dumps(payload, ensure_ascii=False, sort_keys=True), created_at))

    def get_task(self, employer: str, task_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM assess_tasks WHERE employer = ? AND id = ?",
                                (employer, task_id)).fetchone()

    # ── scores of responses ───────────────────────────────────────────────────

    SCORE_COLUMNS = ("employer", "vacancy", "negotiation", "card_version", "status", "score", "coverage", "outcome",
                     "resume", "candidate", "resume_title", "responded_at", "experience_months", "age", "body",
                     "created_at")

    def save_score(self, row: dict) -> None:
        """One response under one card version: a new score replaces the old one (a retry, a re-assessment)."""
        values = [json.dumps(row["body"], ensure_ascii=False, sort_keys=True) if c == "body" else row.get(c)
                  for c in self.SCORE_COLUMNS]
        self._db.execute(f"INSERT OR REPLACE INTO scores ({', '.join(self.SCORE_COLUMNS)}) "
                         f"VALUES ({', '.join('?' * len(self.SCORE_COLUMNS))})", values)

    def scores(self, employer: str, vacancy: str, keep_after: float, card_version: int | None = None) -> list[dict]:
        """The scores of a vacancy's responses under this employer, of one card version or of all. Rows older than
        keep_after — of every vacancy and account — are deleted first: every use of the scores goes through here."""
        self._db.execute("DELETE FROM scores WHERE created_at < ?", (keep_after,))
        query, args = "SELECT * FROM scores WHERE employer = ? AND vacancy = ?", [employer, vacancy]
        if card_version is not None:
            query, args = query + " AND card_version = ?", args + [card_version]
        rows = []
        for row in self._db.execute(query + " ORDER BY negotiation, card_version", args).fetchall():
            item = dict(row)
            item["body"] = json.loads(item["body"])
            rows.append(item)
        return rows
