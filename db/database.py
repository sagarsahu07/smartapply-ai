"""SQLite connection and schema.

A short-lived connection per operation keeps this safe with Streamlit's threads.
The database file lives in data/ (gitignored).

New tables use CREATE TABLE IF NOT EXISTS. New columns and the indexes that depend on them are
added by _migrate(), so existing data is always kept (Phase 10 adds applications.sent_at;
Phase 12 adds the follow_ups table; Phase 13 adds the resume library columns; Phase 14 adds
two applications indexes and switches the database to WAL; Phase 15 adds a unique resume-hash
index, a startup integrity check and write-locked transactions).

Notes
- journal_mode=WAL (persistent) and synchronous=NORMAL (per connection).
- Any write clears the current run's read cache (core.perf), so cached reads can never be stale.
- connection(immediate=True) takes the write lock up front. Operations that read and then write
  (set primary, archive, delete-if-unused ...) use it so nothing can change in between.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterator

from core.config import DATA_DIR, DB_PATH, RESUME_DIR, restrict_permissions
from core.errors import StorageError
from core.logging_setup import get_logger
from core.perf import invalidate_scope

logger = get_logger("db")

_SCHEMA = """
-- Accounts. The password is stored only as a salted scrypt hash; the recovery code (shown once at signup)
-- is stored the same way. failed_attempts/locked_until throttle password guessing.
CREATE TABLE IF NOT EXISTS users (
    id              TEXT PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name            TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    recovery_hash   TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    last_login_at   TEXT NOT NULL DEFAULT '',
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS profiles (
    user_id        TEXT PRIMARY KEY,
    data           TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

-- Phase 3 / 13: the resume library. Several rows per user, at most ONE active primary.
-- is_active = 0 means archived: hidden from new applications but kept, with its file, for
-- the applications that already use it. Databases created before Phase 13 get the last five
-- columns from _migrate(). The (user_id, file_hash) index (duplicate detection) is created in
-- _migrate() as UNIQUE when the data allows it.
CREATE TABLE IF NOT EXISTS resumes (
    id                TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL,
    label             TEXT NOT NULL DEFAULT 'Primary resume',
    original_filename TEXT NOT NULL,
    stored_path       TEXT NOT NULL,
    file_hash         TEXT NOT NULL,
    size_bytes        INTEGER NOT NULL,
    is_primary        INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    is_active         INTEGER NOT NULL DEFAULT 1,
    parse_status      TEXT NOT NULL DEFAULT 'PENDING',
    parse_error       TEXT NOT NULL DEFAULT '',
    page_count        INTEGER NOT NULL DEFAULT 0,
    archived_at       TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_resumes_user ON resumes(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_resumes_one_primary
    ON resumes(user_id) WHERE is_primary = 1;

-- Phase 4: cached structured resume data (JSON), valid only while file_hash matches.
CREATE TABLE IF NOT EXISTS parsed_resumes (
    resume_id      TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    file_hash      TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    data           TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_parsed_resumes_user ON parsed_resumes(user_id);

-- Phase 5: job applications. resume_id is a reference (no foreign key on purpose:
-- it is '' when no resume was chosen, and removing a resume must never delete applications;
-- the resume service archives a resume that applications still use instead of deleting it).
-- Phase 10: sent_at (UTC) is set once, when the email is really sent. Databases created
-- before Phase 10 get the column from _migrate(). The (user_id, status, sent_at) and
-- (user_id, sent_at) indexes are created in _migrate() because they need sent_at to exist.
CREATE TABLE IF NOT EXISTS applications (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL,
    company_name       TEXT NOT NULL,
    recruiter_email    TEXT NOT NULL,
    job_role           TEXT NOT NULL,
    job_url            TEXT NOT NULL DEFAULT '',
    job_description    TEXT NOT NULL DEFAULT '',
    additional_message TEXT NOT NULL DEFAULT '',
    resume_id          TEXT NOT NULL DEFAULT '',
    resume_filename    TEXT NOT NULL DEFAULT '',
    email_style        TEXT NOT NULL DEFAULT 'Professional',
    status             TEXT NOT NULL DEFAULT 'DRAFT',
    extra              TEXT NOT NULL DEFAULT '{}',
    sent_at            TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_applications_user_created ON applications(user_id, created_at);
-- Phase 10: history sorting ("recently updated", "company A-Z").
CREATE INDEX IF NOT EXISTS idx_applications_user_updated ON applications(user_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_applications_user_company
    ON applications(user_id, company_name COLLATE NOCASE);
-- Phase 13: "how many applications use this resume?"
CREATE INDEX IF NOT EXISTS idx_applications_user_resume ON applications(user_id, resume_id);

-- Phase 6: cached job description analysis, one per application. It is only
-- valid while jd_hash matches the application's current job description.
-- Deleting an application deletes its analysis (cascade; needs PRAGMA foreign_keys).
CREATE TABLE IF NOT EXISTS jd_analyses (
    application_id   TEXT PRIMARY KEY REFERENCES applications(id) ON DELETE CASCADE,
    user_id          TEXT NOT NULL,
    jd_hash          TEXT NOT NULL,
    analyzer_version TEXT NOT NULL,
    data             TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jd_analyses_hash ON jd_analyses(user_id, jd_hash);

-- Phase 7: the latest AI-generated email draft, one per application (regenerating
-- replaces it). Deleting an application deletes its draft (cascade).
CREATE TABLE IF NOT EXISTS generated_emails (
    application_id TEXT PRIMARY KEY REFERENCES applications(id) ON DELETE CASCADE,
    user_id        TEXT NOT NULL,
    data           TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_generated_emails_user ON generated_emails(user_id);

-- Phase 9: a snapshot of the email that was actually sent (one per application).
-- Written in the same transaction that sets the application's status to SENT.
-- Deleting an application deletes its record (cascade). sent_at is UTC.
CREATE TABLE IF NOT EXISTS sent_emails (
    application_id      TEXT PRIMARY KEY REFERENCES applications(id) ON DELETE CASCADE,
    user_id             TEXT NOT NULL,
    recipient           TEXT NOT NULL,
    sender              TEXT NOT NULL,
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    attachment_filename TEXT NOT NULL DEFAULT '',
    sent_at             TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sent_emails_user_sent ON sent_emails(user_id, sent_at);

-- A send attempt that the mail provider rejected or that timed out (so Application History can show "Failed").
-- One row per application (the latest failure); it stores only a short category and the time, never the
-- email text or any provider message. It is removed when the email is finally sent and when the application
-- is deleted (cascade). The application itself stays a DRAFT, so it can be sent again.
CREATE TABLE IF NOT EXISTS send_failures (
    application_id TEXT PRIMARY KEY REFERENCES applications(id) ON DELETE CASCADE,
    user_id        TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT '',
    failed_at      TEXT NOT NULL
);

-- Phase 12: follow-up emails. One row per follow-up: a DRAFT until it is really sent,
-- then SENT (only SENT rows count as follow-ups made). follow_up_number is 1 or 2.
-- Deleting an application deletes its follow-ups (cascade). sent_at is UTC and is
-- completely separate from applications.sent_at (the original send).
CREATE TABLE IF NOT EXISTS follow_ups (
    id                  TEXT PRIMARY KEY,
    application_id      TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    user_id             TEXT NOT NULL,
    follow_up_number    INTEGER NOT NULL,
    status              TEXT NOT NULL DEFAULT 'DRAFT',
    recipient           TEXT NOT NULL DEFAULT '',
    subject             TEXT NOT NULL,
    body                TEXT NOT NULL,
    email_style         TEXT NOT NULL DEFAULT 'Professional',
    attach_resume       INTEGER NOT NULL DEFAULT 0,
    attachment_filename TEXT NOT NULL DEFAULT '',
    sender              TEXT NOT NULL DEFAULT '',
    manually_edited     INTEGER NOT NULL DEFAULT 0,
    model               TEXT NOT NULL DEFAULT '',
    warnings            TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    sent_at             TEXT NOT NULL DEFAULT ''
);

-- Phase 18: Gmail OAuth. One row per user and provider. token_blob is Fernet-encrypted JSON
-- (refresh/access token); it is '' once the credentials were revoked (status NEEDS_RECONNECT).
-- Nothing here is ever logged or shown. Rows are removed on disconnect and on profile reset.
CREATE TABLE IF NOT EXISTS oauth_tokens (
    user_id    TEXT NOT NULL,
    provider   TEXT NOT NULL,
    email      TEXT NOT NULL DEFAULT '',
    scopes     TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'ACTIVE',
    token_blob TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, provider)
);

-- Pending authorization requests. The state is stored only as a SHA-256 hash and the PKCE
-- code_verifier is stored encrypted; a row is single-use and expires quickly.
CREATE TABLE IF NOT EXISTS oauth_states (
    state_hash    TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    provider      TEXT NOT NULL,
    verifier_blob TEXT NOT NULL,
    redirect_uri  TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oauth_states_expires ON oauth_states(expires_at);

CREATE UNIQUE INDEX IF NOT EXISTS idx_follow_ups_app_number
    ON follow_ups(application_id, follow_up_number);
CREATE INDEX IF NOT EXISTS idx_follow_ups_user_status ON follow_ups(user_id, status);
"""

_init_lock = threading.Lock()
_initialized = False


def _add_column(conn: sqlite3.Connection, table: str, existing: set[str], name: str, ddl: str) -> bool:
    """ALTER TABLE ... ADD COLUMN if missing. Names are constants, never user input."""
    if name in existing:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    logger.info("Database updated: added %s.%s", table, name)
    return True


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring a database created by an earlier phase up to date. Safe to run every start."""
    # --- Phase 10: applications.sent_at
    app_columns = {row[1] for row in conn.execute("PRAGMA table_info(applications)")}
    _add_column(conn, "applications", app_columns, "sent_at", "TEXT NOT NULL DEFAULT ''")

    # Applications sent in Phase 9 have their time in sent_emails; copy it over once.
    conn.execute(
        """
        UPDATE applications
           SET sent_at = (SELECT s.sent_at FROM sent_emails s WHERE s.application_id = applications.id)
         WHERE sent_at = ''
           AND EXISTS (SELECT 1 FROM sent_emails s WHERE s.application_id = applications.id)
        """
    )

    # --- Phase 13: resume library columns. Existing resumes stay active, keep their ids and
    # their primary flag, so every application's resume_id still points at the same resume.
    resume_columns = {row[1] for row in conn.execute("PRAGMA table_info(resumes)")}
    added_parse_status = _add_column(conn, "resumes", resume_columns, "parse_status", "TEXT NOT NULL DEFAULT 'PENDING'")
    _add_column(conn, "resumes", resume_columns, "is_active", "INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "resumes", resume_columns, "parse_error", "TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "resumes", resume_columns, "page_count", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "resumes", resume_columns, "archived_at", "TEXT NOT NULL DEFAULT ''")

    if added_parse_status:
        # Resumes that were already analyzed in Phase 4+ are PARSED (with their page count).
        rows = conn.execute(
            "SELECT r.id, p.data FROM resumes r "
            "JOIN parsed_resumes p ON p.resume_id = r.id AND p.file_hash = r.file_hash"
        ).fetchall()
        for resume_id, payload in rows:
            pages = 0
            try:
                pages = int((json.loads(payload).get("metadata") or {}).get("page_count") or 0)
            except (ValueError, TypeError, AttributeError):
                pages = 0
            conn.execute(
                "UPDATE resumes SET parse_status = 'PARSED', page_count = ? WHERE id = ?",
                (max(0, pages), resume_id),
            )

    # --- Phase 14: indexes that need applications.sent_at (so they live here, after it exists).
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_applications_user_status_sent "
        "ON applications(user_id, status, sent_at)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_applications_user_sent ON applications(user_id, sent_at)")
    conn.execute("DROP INDEX IF EXISTS idx_applications_user_status")

    # --- Phase 15: the same PDF can't be stored twice for one user (duplicate detection by file
    # hash, now also enforced by the database). If duplicates somehow already exist, keep the old
    # plain index instead of failing to start, and say so in the log.
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_resumes_user_hash_unique ON resumes(user_id, file_hash)"
        )
        conn.execute("DROP INDEX IF EXISTS idx_resumes_user_hash")
    except sqlite3.IntegrityError:
        logger.warning("Duplicate resume files already exist; the uniqueness index was not created")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_resumes_user_hash ON resumes(user_id, file_hash)")


def _initialize() -> None:
    global _initialized
    if _initialized:  # fast path: no lock once the database is ready
        return
    with _init_lock:
        if _initialized:
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        RESUME_DIR.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10)
        try:
            try:
                conn.execute("PRAGMA journal_mode = WAL")  # persistent; fewer syncs, readers don't block writes
            except sqlite3.Error:
                logger.warning("WAL mode isn't available here; using the default journal")
            conn.executescript(_SCHEMA)
            _migrate(conn)
            conn.commit()
            try:
                check = conn.execute("PRAGMA quick_check").fetchone()
                if check and check[0] != "ok":
                    logger.error("Database integrity check reported a problem. Back up the data folder.")
            except sqlite3.Error:
                logger.warning("Database integrity check could not run")
            conn.execute("PRAGMA optimize")  # refresh the query planner's statistics (cheap)
        finally:
            conn.close()
        restrict_permissions(DB_PATH)
        _initialized = True
        logger.info("Local database ready")


def warm_up() -> None:
    """Create/upgrade the database once at startup so the first page doesn't pay for it."""
    try:
        _initialize()
    except (sqlite3.Error, OSError) as exc:
        logger.error("Database start-up failed: %s", type(exc).__name__)


@contextmanager
def connection(immediate: bool = False) -> Iterator[sqlite3.Connection]:
    """Yield a connection; commit on success, roll back on failure.

    immediate=True starts the transaction with the write lock (BEGIN IMMEDIATE), for operations
    that read and then write. If the operation changed any rows, the current run's read cache is
    cleared so no reader can ever see data from before the write.
    """
    try:
        _initialize()
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")  # needed for ON DELETE CASCADE
        conn.execute("PRAGMA synchronous = NORMAL")  # safe with WAL; avoids a sync on every commit
    except (sqlite3.Error, OSError) as exc:
        logger.error("Could not open database: %s", type(exc).__name__)
        raise StorageError() from None

    started_changes = conn.total_changes
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        logger.error("Database operation failed: %s", type(exc).__name__)
        raise StorageError() from None
    except Exception:
        conn.rollback()
        raise
    finally:
        changed = conn.total_changes != started_changes
        conn.close()
        if changed:
            invalidate_scope()
