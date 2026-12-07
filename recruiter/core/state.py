"""Local state in SQLite: drafts waiting for a human and what was done with them; criteria cards, the
assessment tasks given to a model and the scores of responses.

No candidate database (hh.ru terms, 4.3): rows hold ids, statuses, the text the human approved (a draft with a
known outcome is kept 30 days, core.confirm.KEEP_SECONDS; one whose outcome is unknown stays), criteria
cards, digests of sources and scores of responses to the employer's own vacancies (kept 180 days), not resumes. Every row carries the hh employer it was made under: after a sign-in to another employer
account the old rows are not used. The schema version lives in `PRAGMA user_version`; each migration runs in its own
write transaction and re-reads the version inside it, so two processes opening a new file at once
do not both run the same migration.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 8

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
    5: (
        # A reference about a candidate (recruiter.verify.references): the recruiter's record that the candidate
        # agreed to ask this referee (how and when), and the referee's answer as the recruiter noted it. Rows older
        # than 180 days are deleted on every read; the recruiter deletes them earlier when hiring ends or the
        # candidate withdraws.
        """CREATE TABLE references_ (
            employer      TEXT NOT NULL,
            candidate     TEXT NOT NULL,
            referee       TEXT NOT NULL,
            organization  TEXT,
            purpose       TEXT NOT NULL,
            evidence      TEXT NOT NULL,
            consent_at    REAL NOT NULL,
            note          TEXT,
            note_at       REAL,
            created_at    REAL NOT NULL,
            PRIMARY KEY (employer, candidate, referee)
        )""",
    ),
    6: (
        # The journal of batch messages (recruiter.service, message_batch_*): one row per response of a batch.
        # `operation` is the batch's UUID: it outlives the drafts made for its rest, and the idempotency key of each
        # message is derived from it. `text_digest` (sha256 of the text) finds the same text sent to the same
        # response by another batch. A pair is reserved before the request to hh by moving it to 'unknown' and
        # leaves that state only on a clear answer: a crash in between keeps it out of every later send.
        """CREATE TABLE batch_items (
            operation    TEXT NOT NULL,
            negotiation  TEXT NOT NULL,
            employer     TEXT NOT NULL,
            manager      TEXT NOT NULL,
            text_digest  TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'unknown')),
            message_id   TEXT,
            error        TEXT,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL,
            PRIMARY KEY (operation, negotiation)
        )""",
        "CREATE INDEX batch_items_by_pair ON batch_items (employer, negotiation, text_digest)",
    ),
    7: (
        # Publications of vacancy drafts (recruiter.vacancy.service): one row per hh draft of an employer, the last
        # attempt to publish it. Reserved as 'sending' before the POST; without a clear answer from hh it becomes
        # 'unknown', and a 'sending' row older than a request can last (a crash) counts as unknown: the draft is not
        # published again until a person decides. `attempt` is the id of the confirmed draft; a retry must name the
        # attempt it was shown. `assignee`: the manager hh will give the vacancy to, for the evidence.
        """CREATE TABLE vacancy_publications (
            employer     TEXT NOT NULL,
            hh_draft     TEXT NOT NULL,
            manager      TEXT NOT NULL,
            assignee     TEXT NOT NULL DEFAULT '',
            attempt      TEXT NOT NULL,
            name         TEXT NOT NULL DEFAULT '',
            status       TEXT NOT NULL CHECK (status IN ('sending', 'unknown', 'published', 'refused')),
            vacancy_ids  TEXT,
            error        TEXT,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL,
            PRIMARY KEY (employer, hh_draft)
        )""",
    ),
    8: (
        # Batches of stage changes (recruiter.service, stage_batch_*) and marks after a check by hand. batch_items is
        # made again with: the hh action of a stage batch ('' in a batch of messages) and the stages a response was
        # drafted from and goes to; 'staged' — its stage was changed, its message not sent yet; how its stage got
        # there ('changed' by the batch, or 'already' on it); how many times its message was reserved (`attempt`: a
        # run approved before a later attempt, and a mark made for an earlier one, no longer match it); the mark a
        # person approved after checking the chat in hh, when, and the draft of that approval. text_digest is '' in
        # a batch without a text.
        """CREATE TABLE batch_items_8 (
            operation    TEXT NOT NULL,
            negotiation  TEXT NOT NULL,
            employer     TEXT NOT NULL,
            manager      TEXT NOT NULL,
            text_digest  TEXT NOT NULL,
            action       TEXT NOT NULL DEFAULT '',
            from_state   TEXT NOT NULL DEFAULT '',
            to_state     TEXT NOT NULL DEFAULT '',
            status       TEXT NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending', 'staged', 'sent', 'unknown')),
            stage        TEXT NOT NULL DEFAULT '' CHECK (stage IN ('', 'changed', 'already')),
            attempt      INTEGER NOT NULL DEFAULT 0,
            message_id   TEXT,
            error        TEXT,
            checked      TEXT CHECK (checked IN ('delivered', 'not_delivered')),
            checked_at   REAL,
            check_draft  TEXT,
            created_at   REAL NOT NULL,
            updated_at   REAL NOT NULL,
            PRIMARY KEY (operation, negotiation)
        )""",
        "INSERT INTO batch_items_8 (operation, negotiation, employer, manager, text_digest, status, message_id, error, "
        "created_at, updated_at) SELECT operation, negotiation, employer, manager, text_digest, status, message_id, "
        "error, created_at, updated_at FROM batch_items ORDER BY rowid",
        "DROP TABLE batch_items",
        "ALTER TABLE batch_items_8 RENAME TO batch_items",
        "CREATE INDEX batch_items_by_pair ON batch_items (employer, negotiation, text_digest)",
        # A publication a person marked as published after checking the hh account: when, and the approved draft.
        "ALTER TABLE vacancy_publications ADD COLUMN checked_at REAL",
        "ALTER TABLE vacancy_publications ADD COLUMN check_draft TEXT",
    ),
}


BUSY_TIMEOUT_MS = 15000


class NewerSchema(RuntimeError):
    pass


class State:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA secure_delete = ON")
            self._db.execute("PRAGMA journal_mode=WAL")
            self._migrate()
            self.wipe_journal(wait=False)       # what a deletion could not wipe while another process was reading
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

    def delete_old_drafts(self, keep_after: float) -> int:
        """Delete the drafts made before keep_after whose outcome is known: pending (never sent, declined or refused
        by hh) and done. An unknown draft — its action may have gone through — is kept whatever its age, and so is
        a confirming one: a confirmation that died mid-request left its outcome as unknown. One statement, so an
        interrupted cleanup deletes nothing and the next one does it all. Returns how many went."""
        return self._db.execute("DELETE FROM drafts WHERE created_at < ? AND status IN ('pending', 'done')",
                                (keep_after,)).rowcount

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

    # ── batches ───────────────────────────────────────────────────────────────
    # messages:  pending ──reserve──▶ unknown ──hh accepted──▶ sent
    #                                    ├──hh refused (429, a limit, no chat)──▶ pending
    #                                    └──no clear answer, 409, a crash──▶ stays unknown: a person checks the chat
    # a stage batch: pending ──the stage changed (or already there)──▶ staged ──the message, as above──▶ sent
    #                (no text: the stage done ──▶ sent); a refused message goes back to staged
    # a person's check of an unknown pair: the message is there ──▶ sent; it is not ──▶ pending (staged)

    def insert_batch_items(self, operation: str, employer: str, manager: str, text_digest: str,
                           negotiations: list[str], now: float, keep_after: float, action: str = "",
                           stages: dict[str, tuple[str, str]] | None = None) -> None:
        """The pairs of a batch, pending; a pair the batch already has is left as it is. Rows of any batch not
        touched since keep_after go first. A stage batch gives its action and, by response, the stages (from, to)."""
        stages = stages or {}
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute("DELETE FROM batch_items WHERE updated_at < ?", (keep_after,))
            self._db.executemany(
                "INSERT OR IGNORE INTO batch_items (operation, negotiation, employer, manager, text_digest, action, "
                "from_state, to_state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(operation, n, employer, manager, text_digest, action, *(stages.get(n) or ("", "")), now, now)
                 for n in negotiations])
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    def batch_items(self, operation: str) -> list[sqlite3.Row]:
        """The pairs of a batch in the order they were added."""
        return self._db.execute("SELECT * FROM batch_items WHERE operation = ? ORDER BY rowid", (operation,)).fetchall()

    def batch_elsewhere(self, employer: str, text_digest: str, negotiations: list[str],
                        operation: str) -> dict[str, str]:
        """The responses among `negotiations` that got this text ('sent') or may have got it ('unknown') in
        another batch of this employer."""
        found: dict[str, str] = {}
        marks = ", ".join("?" * len(negotiations))
        for row in self._db.execute(
                f"SELECT negotiation, status FROM batch_items WHERE employer = ? AND text_digest = ? AND operation <> ? "
                f"AND status IN ('sent', 'unknown') AND negotiation IN ({marks})",
                (employer, text_digest, operation, *negotiations)):
            if found.get(row["negotiation"]) != "sent":
                found[row["negotiation"]] = row["status"]
        return found

    def batch_item(self, operation: str, negotiation: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM batch_items WHERE operation = ? AND negotiation = ?",
                                (operation, negotiation)).fetchone()

    def batch_reserve(self, operation: str, negotiation: str, now: float, from_status: str = "pending",
                      attempt: int | None = None) -> bool:
        """pending (staged in a stage batch) → unknown, before the message to hh, counting the attempt: one atomic
        statement, so of two confirmations (of this batch or of another one with the same text for the same response)
        only one gets the pair. `attempt`: the count the approved preview saw — a pair sent (or tried) since is not
        taken by a run approved before that. False when the pair is not in from_status (or at that attempt) any
        more, or another batch sent, or is sending, this text to this response."""
        cur = self._db.execute(
            "UPDATE batch_items SET status = 'unknown', attempt = attempt + 1, error = NULL, updated_at = ? "
            "WHERE operation = ? AND negotiation = ? AND status = ? AND (? IS NULL OR attempt = ?) AND NOT EXISTS ("
            "SELECT 1 FROM batch_items o WHERE o.employer = batch_items.employer "
            "AND o.negotiation = batch_items.negotiation AND o.text_digest = batch_items.text_digest "
            "AND o.operation <> batch_items.operation AND o.status IN ('sent', 'unknown'))",
            (now, operation, negotiation, from_status, attempt, attempt))
        return cur.rowcount == 1

    def batch_staged(self, operation: str, negotiation: str, stage: str, done: bool, now: float) -> bool:
        """pending → staged once the response is on its new stage (`stage`: 'changed' by the batch or 'already' on
        it), or → sent when the batch has no text. False when the pair was not pending (another run got there)."""
        cur = self._db.execute(
            "UPDATE batch_items SET status = ?, stage = ?, updated_at = ? "
            "WHERE operation = ? AND negotiation = ? AND status = 'pending'",
            ("sent" if done else "staged", stage, now, operation, negotiation))
        return cur.rowcount == 1

    def batch_check(self, operation: str, negotiation: str, delivered: bool, now: float, stale_before: float,
                    check_draft: str, attempt: int) -> bool:
        """A person's mark of an unknown pair after checking its chat in hh: delivered → sent; not delivered → back
        to what it was before the message (pending, or staged in a stage batch). Only for the attempt the person
        checked, and only once its request is over: answered without a clear yes (an error is kept), or reserved
        before stale_before (a crash). False otherwise."""
        cur = self._db.execute(
            "UPDATE batch_items SET status = CASE WHEN ? THEN 'sent' WHEN action <> '' THEN 'staged' ELSE 'pending' "
            "END, checked = ?, checked_at = ?, check_draft = ?, updated_at = ? "
            "WHERE operation = ? AND negotiation = ? AND attempt = ? AND status = 'unknown' "
            "AND (error IS NOT NULL OR updated_at < ?)",
            (int(delivered), "delivered" if delivered else "not_delivered", now, check_draft, now, operation,
             negotiation, attempt, stale_before))
        return cur.rowcount == 1

    def batch_mark(self, operation: str, negotiation: str, status: str, now: float, message_id: str | None = None,
                   error: str | None = None) -> None:
        """A reserved pair after hh answered: 'sent', back to 'pending' (hh surely did not take it), or 'unknown'
        with the reason kept."""
        self._db.execute(
            "UPDATE batch_items SET status = ?, message_id = ?, error = ?, updated_at = ? "
            "WHERE operation = ? AND negotiation = ? AND status = 'unknown'",
            (status, message_id, error, now, operation, negotiation))

    # ── publications of vacancy drafts ─────────────────────────────────────────
    # none / refused ──reserve──▶ sending ──201 with vacancy ids──▶ published
    #                                ├──hh refused──▶ refused
    #                                ├──no clear answer──▶ unknown ──a person decides, retry──▶ sending
    #                                └──a crash: stays sending; older than a request can last, it counts as unknown
    # unknown ──a person checked the hh account and approved «published»──▶ published

    def publication(self, employer: str, hh_draft: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM vacancy_publications WHERE employer = ? AND hh_draft = ?",
                                (employer, hh_draft)).fetchone()

    def publication_reserve(self, employer: str, hh_draft: str, manager: str, assignee: str, attempt: str, name: str,
                            now: float, after: str | None = None, stale_before: float | None = None,
                            keep_after: float | None = None) -> bool:
        """→ sending, before the POST, in one statement: of two confirmations only one gets the draft. Without
        `after`: only a draft never tried or refused by hh; with it: only while attempt `after` is still the last one
        and is unknown, or sending since before `stale_before` (its request cannot be running any more). Refused
        attempts untouched since keep_after go first; a published or unknown one is kept: it blocks the draft.
        created_at: when the first attempt with no clear outcome since the last clear refusal was sent — a retry
        after unknown keeps it, so the evidence covers every attempt that may have published."""
        if keep_after is not None:
            self._db.execute("DELETE FROM vacancy_publications WHERE status = 'refused' AND updated_at < ?",
                             (keep_after,))
        if after is None:
            cur = self._db.execute(
                "INSERT INTO vacancy_publications (employer, hh_draft, manager, assignee, attempt, name, status, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'sending', ?, ?) ON CONFLICT (employer, hh_draft) "
                "DO UPDATE SET manager = excluded.manager, assignee = excluded.assignee, attempt = excluded.attempt, "
                "name = excluded.name, status = 'sending', vacancy_ids = NULL, error = NULL, "
                "created_at = excluded.created_at, updated_at = excluded.updated_at "
                "WHERE vacancy_publications.status = 'refused'",
                (employer, hh_draft, manager, assignee, attempt, name, now, now))
        else:
            cur = self._db.execute(
                "UPDATE vacancy_publications SET manager = ?, assignee = ?, attempt = ?, name = ?, status = 'sending', "
                "error = NULL, updated_at = ? WHERE employer = ? AND hh_draft = ? AND attempt = ? "
                "AND (status = 'unknown' OR (status = 'sending' AND updated_at < ?))",
                (manager, assignee, attempt, name, now, employer, hh_draft, after,
                 stale_before if stale_before is not None else float("-inf")))
        return cur.rowcount == 1

    def publication_mark(self, employer: str, hh_draft: str, attempt: str, status: str, now: float,
                         vacancy_ids: list[str] | None = None, error: str | None = None) -> None:
        """The attempt after hh answered: 'published' with the vacancy ids, 'refused', or 'unknown' with the reason
        kept. Only the attempt that reserved the draft, while it is sending, can mark it."""
        stored_ids: str | None
        if status == "unknown":
            prev = self._db.execute(
                "SELECT vacancy_ids FROM vacancy_publications WHERE employer = ? AND hh_draft = ? AND attempt = ? "
                "AND status = 'sending'", (employer, hh_draft, attempt)).fetchone()
            existing = json.loads(prev["vacancy_ids"]) if prev and prev["vacancy_ids"] else []
            merged = list(dict.fromkeys([*existing, *(vacancy_ids or [])]))
            stored_ids = json.dumps(merged) if merged else None
        else:
            stored_ids = json.dumps(vacancy_ids) if vacancy_ids is not None else None
        self._db.execute(
            "UPDATE vacancy_publications SET status = ?, vacancy_ids = ?, error = ?, updated_at = ? "
            "WHERE employer = ? AND hh_draft = ? AND attempt = ? AND status = 'sending'",
            (status, stored_ids, error, now, employer, hh_draft, attempt))

    def publication_check(self, employer: str, hh_draft: str, attempt: str, vacancy_ids: list[str], now: float,
                          stale_before: float, check_draft: str) -> bool:
        """A person checked the hh account and says attempt `attempt` published the vacancy: → published, with the
        vacancy ids they found — none given keeps the ids hh named, if it did. Only while that attempt is the last
        one and is over: unknown, or sending since before stale_before. False otherwise."""
        ids = json.dumps(vacancy_ids)
        cur = self._db.execute(
            "UPDATE vacancy_publications SET status = 'published', "
            "vacancy_ids = CASE WHEN ? = '[]' THEN COALESCE(vacancy_ids, '[]') ELSE ? END, checked_at = ?, "
            "check_draft = ?, updated_at = ? WHERE employer = ? AND hh_draft = ? AND attempt = ? "
            "AND (status = 'unknown' OR (status = 'sending' AND updated_at < ?))",
            (ids, ids, now, check_draft, now, employer, hh_draft, attempt, stale_before))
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

    # ── references ────────────────────────────────────────────────────────────

    def save_consent(self, employer: str, candidate: str, referee: str, organization: str, purpose: str,
                     evidence: str, now: float) -> None:
        """A new consent replaces the old one for the same referee. A consent for another purpose or another
        organisation is another reference: the answer noted under the old one goes."""
        self._db.execute(
            "INSERT INTO references_ (employer, candidate, referee, organization, purpose, evidence, consent_at, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (employer, candidate, referee) DO UPDATE SET "
            "note = CASE WHEN references_.organization IS excluded.organization AND references_.purpose = "
            "excluded.purpose THEN references_.note END, "
            "note_at = CASE WHEN references_.organization IS excluded.organization AND references_.purpose = "
            "excluded.purpose THEN references_.note_at END, "
            "organization = excluded.organization, purpose = excluded.purpose, evidence = excluded.evidence, "
            "consent_at = excluded.consent_at, created_at = excluded.created_at",
            (employer, candidate, referee, organization, purpose, evidence, now, now))

    def save_reference_note(self, employer: str, candidate: str, referee: str, note: str, now: float) -> bool:
        """False when there is no consent for this referee."""
        cur = self._db.execute("UPDATE references_ SET note = ?, note_at = ? WHERE employer = ? AND candidate = ? "
                               "AND referee = ?", (note, now, employer, candidate, referee))
        return cur.rowcount == 1

    def references(self, employer: str, candidate: str, keep_after: float) -> list[dict]:
        """The references of a candidate under this employer; rows older than keep_after go first, of every account."""
        self._db.execute("DELETE FROM references_ WHERE created_at < ?", (keep_after,))
        return [dict(r) for r in self._db.execute(
            "SELECT * FROM references_ WHERE employer = ? AND candidate = ? ORDER BY referee", (employer, candidate))]

    def delete_references(self, employer: str, candidate: str, referee: str | None = None) -> tuple[int, bool]:
        """The references deleted, and whether no copy of them is left in the database files."""
        query, args = "DELETE FROM references_ WHERE employer = ? AND candidate = ?", [employer, candidate]
        if referee is not None:
            query, args = query + " AND referee = ?", args + [referee]
        deleted = self._db.execute(query, args).rowcount
        return deleted, self.wipe_journal()       # also when nothing matched: a repeat finishes an earlier wipe

    def wipe_journal(self, wait: bool = True) -> bool:
        """Move the WAL into the database and empty it, so a deleted row (zeroed there by secure_delete) leaves no
        copy in the -wal file. False while another process is reading: SQLite then answers «busy», not an error, and
        the copy stays until a later wipe — every State that opens tries one, without waiting."""
        if not wait:
            self._db.execute("PRAGMA busy_timeout = 0")
        try:
            busy = self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            if not wait:
                self._db.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return not busy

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
