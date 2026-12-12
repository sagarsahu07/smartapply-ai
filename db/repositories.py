"""Repositories: the only code that knows about SQL.

Services depend on the Protocols below. To move to PostgreSQL later, write
new classes with the same methods and swap the instances at the bottom.

Every query uses bound parameters. The only SQL built from Python strings is made of constants
(column lists, ORDER BY fragments chosen from a fixed dictionary, placeholder lists).

Phase 14: the instances at the bottom are wrapped so the common read methods are memoized
for the duration of ONE page run (core.perf.ScopedReads) and cleared by any write.
Phase 15: read-then-write operations on the resume library run in write-locked transactions.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import Any, Protocol

from core import perf
from core.errors import ApplicationNotFoundError, StorageError
from core.logging_setup import get_logger
from core.models import (
    APPLICATION_STATUS_SENT,
    APPLICATION_STATUSES,
    PROFILE_SCHEMA_VERSION,
    Application,
    CandidateProfile,
    ParsedResumeRecord,
    ResumeRecord,
    utc_now_iso,
)
from db.database import connection

logger = get_logger("repo")


class ProfileRepository(Protocol):
    def get(self, user_id: str) -> CandidateProfile | None: ...
    def save(self, user_id: str, profile: CandidateProfile) -> CandidateProfile: ...
    def delete(self, user_id: str) -> None: ...


class ResumeRepository(Protocol):
    def get(self, user_id: str, resume_id: str) -> ResumeRecord | None: ...
    def get_primary(self, user_id: str) -> ResumeRecord | None: ...
    def list_for_user(self, user_id: str, include_archived: bool = True) -> list[ResumeRecord]: ...
    def find_by_hash(self, user_id: str, file_hash: str) -> ResumeRecord | None: ...
    def add(self, record: ResumeRecord) -> ResumeRecord: ...
    def set_primary(self, user_id: str, resume_id: str) -> bool: ...
    def set_label(self, user_id: str, resume_id: str, label: str) -> bool: ...
    def set_parse_result(
        self, user_id: str, resume_id: str, status: str, error: str, page_count: int
    ) -> bool: ...
    def archive(self, user_id: str, resume_id: str, archived_at: str) -> bool: ...
    def restore(self, user_id: str, resume_id: str) -> bool: ...
    def delete_if_unused(self, user_id: str, resume_id: str) -> str: ...
    def usage_counts(self, user_id: str) -> dict[str, int]: ...
    def delete_all(self, user_id: str) -> list[ResumeRecord]: ...


class ParsedResumeRepository(Protocol):
    def get(self, resume_id: str) -> ParsedResumeRecord | None: ...
    def save(
        self, resume_id: str, user_id: str, file_hash: str, parser_version: str, data: dict[str, Any]
    ) -> ParsedResumeRecord: ...
    def delete(self, resume_id: str) -> None: ...
    def delete_all(self, user_id: str) -> None: ...


class ApplicationRepository(Protocol):
    def get(self, user_id: str, application_id: str) -> Application | None: ...
    def list_for_user(self, user_id: str) -> list[Application]: ...
    def search(
        self,
        user_id: str,
        query: str = "",
        status: str = "",
        sort: str = "newest",
        limit: int | None = None,
        offset: int = 0,
        full: bool = False,
        sent_only: bool = False,
    ) -> list[Application]: ...
    def follow_up_candidates(self, user_id: str, statuses: tuple[str, ...]) -> list[Application]: ...
    def count(self, user_id: str, query: str = "", status: str = "") -> int: ...
    def count_by_status(self, user_id: str) -> dict[str, int]: ...
    def status_overview(self, user_id: str) -> tuple[dict[str, int], dict[str, int]]: ...
    def count_sent(self, user_id: str) -> int: ...
    def add(self, application: Application) -> Application: ...
    def update(self, application: Application) -> Application: ...
    def set_status(
        self, user_id: str, application_id: str, status: str, updated_at: str, sent: bool | None = None
    ) -> bool: ...
    def delete(self, user_id: str, application_id: str) -> bool: ...
    def delete_all(self, user_id: str) -> int: ...


# ------------------------------------------------------------------ SQLite


class SqliteProfileRepository:
    def get(self, user_id: str) -> CandidateProfile | None:
        with connection() as conn:
            row = conn.execute(
                "SELECT data, created_at, updated_at FROM profiles WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["data"])
        except json.JSONDecodeError:
            logger.error("Stored profile data is unreadable")
            raise StorageError(
                "Your saved profile data couldn't be read. "
                "Reset it from Settings → Danger zone and create it again."
            ) from None
        profile = CandidateProfile.from_dict(data)
        profile.created_at = row["created_at"]
        profile.updated_at = row["updated_at"]
        return profile

    def save(self, user_id: str, profile: CandidateProfile) -> CandidateProfile:
        now = utc_now_iso()
        payload = json.dumps(profile.to_dict(), ensure_ascii=False)
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO profiles (user_id, data, schema_version, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    data = excluded.data,
                    schema_version = excluded.schema_version,
                    updated_at = excluded.updated_at
                """,
                (user_id, payload, PROFILE_SCHEMA_VERSION, now, now),
            )
            row = conn.execute(
                "SELECT created_at, updated_at FROM profiles WHERE user_id = ?", (user_id,)
            ).fetchone()
        profile.created_at = row["created_at"]
        profile.updated_at = row["updated_at"]
        return profile

    def delete(self, user_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM profiles WHERE user_id = ?", (user_id,))


# ---------------------------------------------------------- resume library

_RESUME_COLUMNS = (
    "id, user_id, label, original_filename, stored_path, file_hash, size_bytes, is_primary, "
    "created_at, updated_at, is_active, parse_status, parse_error, page_count, archived_at"
)
_RESUME_PLACEHOLDERS = ", ".join("?" * 15)


def _to_resume(row) -> ResumeRecord:
    return ResumeRecord(
        id=row["id"],
        user_id=row["user_id"],
        label=row["label"],
        original_filename=row["original_filename"],
        stored_path=row["stored_path"],
        file_hash=row["file_hash"],
        size_bytes=int(row["size_bytes"]),
        is_primary=bool(row["is_primary"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        is_active=bool(row["is_active"]),
        parse_status=row["parse_status"],
        parse_error=row["parse_error"],
        page_count=int(row["page_count"]),
        archived_at=row["archived_at"],
    )


def _promote_newest(conn: sqlite3.Connection, user_id: str) -> None:
    """Make the newest active resume primary (call only when the user has no primary)."""
    row = conn.execute(
        "SELECT id FROM resumes WHERE user_id = ? AND is_active = 1 "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    if row is not None:
        conn.execute("UPDATE resumes SET is_primary = 1 WHERE id = ?", (row["id"],))


class SqliteResumeRepository:
    """Every method is scoped by user_id, so one user can never touch another user's resumes.

    Methods that read and then write run with the write lock held from the start
    (connection(immediate=True)), so the data can't change between the check and the change.
    """

    def get(self, user_id: str, resume_id: str) -> ResumeRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_RESUME_COLUMNS} FROM resumes WHERE id = ? AND user_id = ?",
                (resume_id, user_id),
            ).fetchone()
        return _to_resume(row) if row else None

    def get_primary(self, user_id: str) -> ResumeRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_RESUME_COLUMNS} FROM resumes "
                "WHERE user_id = ? AND is_primary = 1 AND is_active = 1 LIMIT 1",
                (user_id,),
            ).fetchone()
        return _to_resume(row) if row else None

    def list_for_user(self, user_id: str, include_archived: bool = True) -> list[ResumeRecord]:
        """Active first, then primary, then newest. Metadata only (no PDF bytes, no parsed JSON)."""
        sql = f"SELECT {_RESUME_COLUMNS} FROM resumes WHERE user_id = ?"
        if not include_archived:
            sql += " AND is_active = 1"
        sql += " ORDER BY is_active DESC, is_primary DESC, created_at DESC, rowid DESC"
        with connection() as conn:
            rows = conn.execute(sql, (user_id,)).fetchall()
        return [_to_resume(row) for row in rows]

    def find_by_hash(self, user_id: str, file_hash: str) -> ResumeRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_RESUME_COLUMNS} FROM resumes WHERE user_id = ? AND file_hash = ? "
                "ORDER BY is_active DESC, created_at ASC LIMIT 1",
                (user_id, file_hash),
            ).fetchone()
        return _to_resume(row) if row else None

    def add(self, record: ResumeRecord) -> ResumeRecord:
        """Insert a resume. It becomes primary if requested, or if the user has no primary yet."""
        with connection(immediate=True) as conn:
            has_primary = (
                conn.execute(
                    "SELECT 1 FROM resumes WHERE user_id = ? AND is_primary = 1 LIMIT 1",
                    (record.user_id,),
                ).fetchone()
                is not None
            )
            make_primary = record.is_active and (record.is_primary or not has_primary)
            if make_primary and has_primary:
                conn.execute("UPDATE resumes SET is_primary = 0 WHERE user_id = ?", (record.user_id,))
            conn.execute(
                f"INSERT INTO resumes ({_RESUME_COLUMNS}) VALUES ({_RESUME_PLACEHOLDERS})",
                (
                    record.id,
                    record.user_id,
                    record.label,
                    record.original_filename,
                    record.stored_path,
                    record.file_hash,
                    record.size_bytes,
                    1 if make_primary else 0,
                    record.created_at,
                    record.updated_at,
                    1 if record.is_active else 0,
                    record.parse_status,
                    record.parse_error,
                    record.page_count,
                    record.archived_at,
                ),
            )
        return replace(record, is_primary=make_primary)

    def set_primary(self, user_id: str, resume_id: str) -> bool:
        """Make this active resume the only primary one (one transaction)."""
        with connection(immediate=True) as conn:
            row = conn.execute(
                "SELECT 1 FROM resumes WHERE id = ? AND user_id = ? AND is_active = 1",
                (resume_id, user_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("UPDATE resumes SET is_primary = 0 WHERE user_id = ? AND is_primary = 1", (user_id,))
            conn.execute(
                "UPDATE resumes SET is_primary = 1 WHERE id = ? AND user_id = ?", (resume_id, user_id)
            )
        return True

    def set_label(self, user_id: str, resume_id: str, label: str) -> bool:
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE resumes SET label = ? WHERE id = ? AND user_id = ?", (label, resume_id, user_id)
            )
            changed = cursor.rowcount
        return changed > 0

    def set_parse_result(
        self, user_id: str, resume_id: str, status: str, error: str, page_count: int
    ) -> bool:
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE resumes SET parse_status = ?, parse_error = ?, page_count = ? "
                "WHERE id = ? AND user_id = ?",
                (status, str(error or "")[:300], max(0, int(page_count or 0)), resume_id, user_id),
            )
            changed = cursor.rowcount
        return changed > 0

    def archive(self, user_id: str, resume_id: str, archived_at: str) -> bool:
        """Hide an active resume from new applications. If it was primary, the newest active one takes over."""
        with connection(immediate=True) as conn:
            row = conn.execute(
                "SELECT is_primary, is_active FROM resumes WHERE id = ? AND user_id = ?",
                (resume_id, user_id),
            ).fetchone()
            if row is None or not row["is_active"]:
                return False
            conn.execute(
                "UPDATE resumes SET is_active = 0, is_primary = 0, archived_at = ? WHERE id = ? AND user_id = ?",
                (archived_at, resume_id, user_id),
            )
            if row["is_primary"]:
                _promote_newest(conn, user_id)
        return True

    def restore(self, user_id: str, resume_id: str) -> bool:
        """Bring an archived resume back. It becomes primary only if the user has no primary."""
        with connection(immediate=True) as conn:
            cursor = conn.execute(
                "UPDATE resumes SET is_active = 1, archived_at = '' WHERE id = ? AND user_id = ? AND is_active = 0",
                (resume_id, user_id),
            )
            if cursor.rowcount == 0:
                return False
            has_primary = conn.execute(
                "SELECT 1 FROM resumes WHERE user_id = ? AND is_primary = 1 LIMIT 1", (user_id,)
            ).fetchone()
            if has_primary is None:
                conn.execute("UPDATE resumes SET is_primary = 1 WHERE id = ?", (resume_id,))
        return True

    def delete_if_unused(self, user_id: str, resume_id: str) -> str:
        """Delete the row only if NO application uses it (check and delete in one write-locked transaction).

        Returns "deleted", "in_use" or "missing". If the deleted resume was primary,
        the newest active resume is promoted.
        """
        with connection(immediate=True) as conn:
            row = conn.execute(
                "SELECT is_primary FROM resumes WHERE id = ? AND user_id = ?", (resume_id, user_id)
            ).fetchone()
            if row is None:
                return "missing"
            used = conn.execute(
                "SELECT COUNT(*) AS n FROM applications WHERE user_id = ? AND resume_id = ?",
                (user_id, resume_id),
            ).fetchone()["n"]
            if used:
                return "in_use"
            conn.execute("DELETE FROM resumes WHERE id = ? AND user_id = ?", (resume_id, user_id))
            if row["is_primary"]:
                _promote_newest(conn, user_id)
        return "deleted"

    def usage_counts(self, user_id: str) -> dict[str, int]:
        """{resume_id: number of applications that use it}, in one query."""
        with connection() as conn:
            rows = conn.execute(
                "SELECT resume_id, COUNT(*) AS n FROM applications "
                "WHERE user_id = ? AND resume_id != '' GROUP BY resume_id",
                (user_id,),
            ).fetchall()
        return {row["resume_id"]: int(row["n"]) for row in rows}

    def delete_all(self, user_id: str) -> list[ResumeRecord]:
        with connection(immediate=True) as conn:
            rows = conn.execute(
                f"SELECT {_RESUME_COLUMNS} FROM resumes WHERE user_id = ?", (user_id,)
            ).fetchall()
            conn.execute("DELETE FROM resumes WHERE user_id = ?", (user_id,))
        return [_to_resume(row) for row in rows]


class SqliteParsedResumeRepository:
    """Stores the structured resume JSON. Corrupt rows are discarded, never raised."""

    def get(self, resume_id: str) -> ParsedResumeRecord | None:
        with connection() as conn:
            row = conn.execute(
                "SELECT resume_id, user_id, file_hash, parser_version, data, updated_at "
                "FROM parsed_resumes WHERE resume_id = ?",
                (resume_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["data"])
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (ValueError, TypeError):
            logger.warning("Cached resume analysis was unreadable and has been discarded")
            self.delete(resume_id)
            return None
        return ParsedResumeRecord(
            resume_id=row["resume_id"],
            user_id=row["user_id"],
            file_hash=row["file_hash"],
            parser_version=row["parser_version"],
            data=data,
            updated_at=row["updated_at"],
        )

    def save(
        self, resume_id: str, user_id: str, file_hash: str, parser_version: str, data: dict[str, Any]
    ) -> ParsedResumeRecord:
        now = utc_now_iso()
        payload = json.dumps(data, ensure_ascii=False)
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO parsed_resumes
                    (resume_id, user_id, file_hash, parser_version, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(resume_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    file_hash = excluded.file_hash,
                    parser_version = excluded.parser_version,
                    data = excluded.data,
                    updated_at = excluded.updated_at
                """,
                (resume_id, user_id, file_hash, parser_version, payload, now, now),
            )
        return ParsedResumeRecord(resume_id, user_id, file_hash, parser_version, data, now)

    def delete(self, resume_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM parsed_resumes WHERE resume_id = ?", (resume_id,))

    def delete_all(self, user_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM parsed_resumes WHERE user_id = ?", (user_id,))


# ------------------------------------------------------------- applications

_APPLICATION_COLUMNS = (
    "id, user_id, company_name, recruiter_email, job_role, job_url, job_description, "
    "additional_message, resume_id, resume_filename, email_style, status, extra, "
    "sent_at, created_at, updated_at"
)
_APPLICATION_PLACEHOLDERS = ", ".join("?" * 16)

# Lightweight projection for lists: the large text columns are not read from disk.
# (Applications loaded this way have an empty job_description / additional_message.)
_APPLICATION_LIST_COLUMNS = (
    "id, user_id, company_name, recruiter_email, job_role, job_url, "
    "'' AS job_description, '' AS additional_message, resume_id, resume_filename, "
    "email_style, status, '{}' AS extra, sent_at, created_at, updated_at"
)

# Constant SQL fragments only (never built from user input). Unknown sort keys use the default.
_APPLICATION_ORDER = {
    "newest": "created_at DESC, rowid DESC",
    "oldest": "created_at ASC, rowid ASC",
    "updated": "updated_at DESC, rowid DESC",
    "company_az": "company_name COLLATE NOCASE ASC, created_at DESC",
    "company_za": "company_name COLLATE NOCASE DESC, created_at DESC",
    "sent": "(sent_at = '') ASC, sent_at DESC, created_at DESC",
}
_MAX_SEARCH_WORDS = 6
_MAX_SEARCH_WORD_LEN = 100
_SEARCH_COLUMNS = ("company_name", "job_role", "recruiter_email", "job_url")


def _like_pattern(word: str) -> str:
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _application_filter(
    user_id: str, query: str, status: str, sent_only: bool = False
) -> tuple[str, list[Any]]:
    """WHERE clause for the history queries. Every value is a bound parameter."""
    clauses = ["user_id = ?"]
    params: list[Any] = [user_id]
    if status:
        clauses.append("status = ?")
        params.append(status)
    if sent_only:  # the same meaning as Application.was_sent
        clauses.append("(sent_at != '' OR status = ?)")
        params.append(APPLICATION_STATUS_SENT)
    for word in " ".join(str(query or "").split()).split(" ")[:_MAX_SEARCH_WORDS]:
        word = word[:_MAX_SEARCH_WORD_LEN]
        if not word:
            continue
        # every word must match at least one of the searchable columns (case-insensitive for ASCII)
        clauses.append("(" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in _SEARCH_COLUMNS) + ")")
        params.extend([_like_pattern(word)] * len(_SEARCH_COLUMNS))
    return " AND ".join(clauses), params


def _to_application(row) -> Application:
    try:
        extra = json.loads(row["extra"] or "{}")
    except (ValueError, TypeError):
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    return Application(
        id=row["id"],
        user_id=row["user_id"],
        company_name=row["company_name"],
        recruiter_email=row["recruiter_email"],
        job_role=row["job_role"],
        job_url=row["job_url"],
        job_description=row["job_description"],
        additional_message=row["additional_message"],
        resume_id=row["resume_id"],
        resume_filename=row["resume_filename"],
        email_style=row["email_style"],
        status=row["status"],
        extra=extra,
        sent_at=row["sent_at"] or "",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class SqliteApplicationRepository:
    def get(self, user_id: str, application_id: str) -> Application | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_APPLICATION_COLUMNS} FROM applications WHERE id = ? AND user_id = ?",
                (application_id, user_id),
            ).fetchone()
        return _to_application(row) if row else None

    def list_for_user(self, user_id: str) -> list[Application]:
        """Newest first, full records."""
        return self.search(user_id, full=True)

    def search(
        self,
        user_id: str,
        query: str = "",
        status: str = "",
        sort: str = "newest",
        limit: int | None = None,
        offset: int = 0,
        full: bool = False,
        sent_only: bool = False,
    ) -> list[Application]:
        """Search / filter / sort / page in SQL.

        query:     every word must appear in the company, role, recruiter email or job URL
        status:    an internal status code, or "" for all
        sort:      newest | oldest | updated | company_az | company_za | sent
        full:      False reads only the columns a list needs (no job description / notes)
        sent_only: only applications whose email was sent (Application.was_sent)
        """
        where, params = _application_filter(user_id, query, status, sent_only)
        order = _APPLICATION_ORDER.get(sort, _APPLICATION_ORDER["newest"])
        columns = _APPLICATION_COLUMNS if full else _APPLICATION_LIST_COLUMNS
        sql = f"SELECT {columns} FROM applications WHERE {where} ORDER BY {order}"
        if limit:
            sql += " LIMIT ? OFFSET ?"
            params += [max(1, int(limit)), max(0, int(offset))]
        with connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_to_application(row) for row in rows]

    def follow_up_candidates(self, user_id: str, statuses: tuple[str, ...]) -> list[Application]:
        """Lightweight rows of sent applications currently in one of `statuses` (follow-up counting)."""
        marks = ", ".join("?" * len(statuses))
        sql = (
            f"SELECT {_APPLICATION_LIST_COLUMNS} FROM applications "
            f"WHERE user_id = ? AND status IN ({marks}) AND sent_at != ''"
        )
        with connection() as conn:
            rows = conn.execute(sql, (user_id, *statuses)).fetchall()
        return [_to_application(row) for row in rows]

    def count(self, user_id: str, query: str = "", status: str = "") -> int:
        where, params = _application_filter(user_id, query, status)
        with connection() as conn:
            row = conn.execute(f"SELECT COUNT(*) AS total FROM applications WHERE {where}", params).fetchone()
        return int(row["total"])

    def count_by_status(self, user_id: str) -> dict[str, int]:
        """Counts for every known status (zero included)."""
        return self.status_overview(user_id)[0]

    def status_overview(self, user_id: str) -> tuple[dict[str, int], dict[str, int]]:
        """(applications per status, applications per status whose email was sent), in ONE query.

        Every known status is present (zero included). "Sent" means sent_at is set, so an
        application that moved on to Interview, Selected, ... still counts as sent.
        """
        by_status = {code: 0 for code in APPLICATION_STATUSES}
        sent_by_status = {code: 0 for code in APPLICATION_STATUSES}
        with connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n, "
                "SUM(CASE WHEN sent_at != '' THEN 1 ELSE 0 END) AS sent "
                "FROM applications WHERE user_id = ? GROUP BY status",
                (user_id,),
            ).fetchall()
        for row in rows:
            by_status[row["status"]] = int(row["n"])
            sent_by_status[row["status"]] = int(row["sent"] or 0)
        return by_status, sent_by_status

    def count_sent(self, user_id: str) -> int:
        """Applications whose email was sent (whatever their tracking status is now)."""
        return sum(self.status_overview(user_id)[1].values())

    def add(self, application: Application) -> Application:
        with connection() as conn:
            conn.execute(
                f"INSERT INTO applications ({_APPLICATION_COLUMNS}) VALUES ({_APPLICATION_PLACEHOLDERS})",
                (
                    application.id,
                    application.user_id,
                    application.company_name,
                    application.recruiter_email,
                    application.job_role,
                    application.job_url,
                    application.job_description,
                    application.additional_message,
                    application.resume_id,
                    application.resume_filename,
                    application.email_style,
                    application.status,
                    json.dumps(application.extra, ensure_ascii=False),
                    application.sent_at,
                    application.created_at,
                    application.updated_at,
                ),
            )
        return application

    def update(self, application: Application) -> Application:
        """Update editable fields only. id, created_at, status and sent_at are never changed here."""
        now = utc_now_iso()
        with connection() as conn:
            cursor = conn.execute(
                """
                UPDATE applications SET
                    company_name = ?, recruiter_email = ?, job_role = ?, job_url = ?,
                    job_description = ?, additional_message = ?, resume_id = ?,
                    resume_filename = ?, email_style = ?, extra = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    application.company_name,
                    application.recruiter_email,
                    application.job_role,
                    application.job_url,
                    application.job_description,
                    application.additional_message,
                    application.resume_id,
                    application.resume_filename,
                    application.email_style,
                    json.dumps(application.extra, ensure_ascii=False),
                    now,
                    application.id,
                    application.user_id,
                ),
            )
            changed = cursor.rowcount
        if changed == 0:
            raise ApplicationNotFoundError()
        return replace(application, updated_at=now)

    def set_status(
        self, user_id: str, application_id: str, status: str, updated_at: str, sent: bool | None = None
    ) -> bool:
        """Change only the status (and updated_at). sent_at is never touched.

        sent=True  -> only if the application has been sent (sent_at set)
        sent=False -> only if it has never been sent
        Returns False if no row matched. An unknown status code is refused here as well.
        """
        if status not in APPLICATION_STATUSES:
            return False
        sql = "UPDATE applications SET status = ?, updated_at = ? WHERE id = ? AND user_id = ?"
        params: list[Any] = [status, updated_at, application_id, user_id]
        if sent is True:
            sql += " AND sent_at != ''"
        elif sent is False:
            sql += " AND sent_at = ''"
        with connection() as conn:
            cursor = conn.execute(sql, params)
            changed = cursor.rowcount
        return changed > 0

    def delete(self, user_id: str, application_id: str) -> bool:
        with connection() as conn:
            cursor = conn.execute(
                "DELETE FROM applications WHERE id = ? AND user_id = ?", (application_id, user_id)
            )
            removed = cursor.rowcount
        return removed > 0

    def delete_all(self, user_id: str) -> int:
        with connection() as conn:
            cursor = conn.execute("DELETE FROM applications WHERE user_id = ?", (user_id,))
            removed = cursor.rowcount
        return max(0, removed)


# Swap these lines to change storage backends. The wrapper memoizes the listed READ methods for
# one page run only (and any write clears it); writes pass straight through to the repository.
profile_repository: ProfileRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteProfileRepository(), reads=("get",)
)
resume_repository: ResumeRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteResumeRepository(),
    reads=("get", "get_primary", "list_for_user", "find_by_hash", "usage_counts"),
)
# Parsed resume records are large and treated as read-only by every caller, so they are shared
# instead of copied.
parsed_resume_repository: ParsedResumeRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteParsedResumeRepository(), reads=("get",), shared=("get",)
)
application_repository: ApplicationRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteApplicationRepository(),
    reads=(
        "get",
        "list_for_user",
        "search",
        "follow_up_candidates",
        "count",
        "count_by_status",
        "status_overview",
        "count_sent",
    ),
)
