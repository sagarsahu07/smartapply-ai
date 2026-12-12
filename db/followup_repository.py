"""Repository for follow-up emails (the only code that knows this table's SQL).

mark_sent() is the single place a follow-up becomes SENT. It records the follow-up as sent
and touches the application's status / updated_at in ONE transaction, only if the
follow-up is still a DRAFT. The application's original sent_at is never changed.
"""

from __future__ import annotations

import json
from typing import Protocol

from core.followup_models import FOLLOW_UP_DRAFT, FOLLOW_UP_SENT, FollowUpRecord, FollowUpSummary
from core.logging_setup import get_logger
from core.models import APPLICATION_STATUS_FOLLOW_UP, APPLICATION_STATUS_SENT
from db.database import connection

logger = get_logger("followup-repo")


class FollowUpRepository(Protocol):
    def get(self, user_id: str, follow_up_id: str) -> FollowUpRecord | None: ...
    def get_draft(self, user_id: str, application_id: str) -> FollowUpRecord | None: ...
    def list_for_application(self, user_id: str, application_id: str) -> list[FollowUpRecord]: ...
    def summary(self, user_id: str) -> dict[str, FollowUpSummary]: ...
    def save_draft(self, record: FollowUpRecord) -> bool: ...
    def update_draft_text(
        self, user_id: str, follow_up_id: str, subject: str, body: str, updated_at: str
    ) -> bool: ...
    def mark_sent(
        self,
        user_id: str,
        follow_up_id: str,
        application_id: str,
        sent_at: str,
        sender: str,
        attachment_filename: str,
        recipient: str,
        subject: str,
        body: str,
    ) -> bool: ...


_COLUMNS = (
    "id, application_id, user_id, follow_up_number, status, recipient, subject, body, "
    "email_style, attach_resume, attachment_filename, sender, manually_edited, model, "
    "warnings, created_at, updated_at, sent_at"
)
_PLACEHOLDERS = ", ".join("?" * 18)


def _to_record(row) -> FollowUpRecord:
    try:
        warnings = json.loads(row["warnings"] or "[]")
    except (ValueError, TypeError):
        warnings = []
    if not isinstance(warnings, list):
        warnings = []
    return FollowUpRecord(
        id=row["id"],
        application_id=row["application_id"],
        user_id=row["user_id"],
        follow_up_number=int(row["follow_up_number"]),
        status=row["status"],
        recipient=row["recipient"],
        subject=row["subject"],
        body=row["body"],
        email_style=row["email_style"],
        attach_resume=bool(row["attach_resume"]),
        attachment_filename=row["attachment_filename"],
        sender=row["sender"],
        manually_edited=bool(row["manually_edited"]),
        model=row["model"],
        warnings=[str(item) for item in warnings],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        sent_at=row["sent_at"] or "",
    )


class SqliteFollowUpRepository:
    def get(self, user_id: str, follow_up_id: str) -> FollowUpRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM follow_ups WHERE id = ? AND user_id = ?",
                (follow_up_id, user_id),
            ).fetchone()
        return _to_record(row) if row else None

    def get_draft(self, user_id: str, application_id: str) -> FollowUpRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM follow_ups "
                "WHERE application_id = ? AND user_id = ? AND status = ? LIMIT 1",
                (application_id, user_id, FOLLOW_UP_DRAFT),
            ).fetchone()
        return _to_record(row) if row else None

    def list_for_application(self, user_id: str, application_id: str) -> list[FollowUpRecord]:
        """Oldest first (follow-up #1, then #2)."""
        with connection() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM follow_ups WHERE application_id = ? AND user_id = ? "
                "ORDER BY follow_up_number ASC",
                (application_id, user_id),
            ).fetchall()
        return [_to_record(row) for row in rows]

    def summary(self, user_id: str) -> dict[str, FollowUpSummary]:
        """{application_id: sent count, last sent time, draft count} in one query."""
        with connection() as conn:
            rows = conn.execute(
                """
                SELECT application_id,
                       SUM(CASE WHEN status = 'SENT' THEN 1 ELSE 0 END) AS sent_count,
                       MAX(CASE WHEN status = 'SENT' THEN sent_at ELSE '' END) AS last_sent,
                       SUM(CASE WHEN status = 'DRAFT' THEN 1 ELSE 0 END) AS draft_count
                  FROM follow_ups WHERE user_id = ? GROUP BY application_id
                """,
                (user_id,),
            ).fetchall()
        return {
            row["application_id"]: FollowUpSummary(
                sent_count=int(row["sent_count"] or 0),
                last_sent_at=row["last_sent"] or "",
                draft_count=int(row["draft_count"] or 0),
            )
            for row in rows
        }

    def save_draft(self, record: FollowUpRecord) -> bool:
        """Insert a draft, or replace the existing DRAFT with the same number (regeneration).

        Returns False (nothing written) if that follow-up number was already sent.
        """
        with connection() as conn:
            cursor = conn.execute(
                f"""
                INSERT INTO follow_ups ({_COLUMNS}) VALUES ({_PLACEHOLDERS})
                ON CONFLICT(application_id, follow_up_number) DO UPDATE SET
                    recipient = excluded.recipient,
                    subject = excluded.subject,
                    body = excluded.body,
                    email_style = excluded.email_style,
                    attach_resume = excluded.attach_resume,
                    manually_edited = 0,
                    model = excluded.model,
                    warnings = excluded.warnings,
                    updated_at = excluded.updated_at
                WHERE follow_ups.status = '{FOLLOW_UP_DRAFT}'
                """,
                (
                    record.id,
                    record.application_id,
                    record.user_id,
                    record.follow_up_number,
                    FOLLOW_UP_DRAFT,
                    record.recipient,
                    record.subject,
                    record.body,
                    record.email_style,
                    1 if record.attach_resume else 0,
                    "",
                    "",
                    0,
                    record.model,
                    json.dumps(record.warnings, ensure_ascii=False),
                    record.created_at,
                    record.updated_at,
                    "",
                ),
            )
            changed = cursor.rowcount
        return changed > 0

    def update_draft_text(
        self, user_id: str, follow_up_id: str, subject: str, body: str, updated_at: str
    ) -> bool:
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE follow_ups SET subject = ?, body = ?, manually_edited = 1, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = ?",
                (subject, body, updated_at, follow_up_id, user_id, FOLLOW_UP_DRAFT),
            )
            changed = cursor.rowcount
        return changed > 0

    def mark_sent(
        self,
        user_id: str,
        follow_up_id: str,
        application_id: str,
        sent_at: str,
        sender: str,
        attachment_filename: str,
        recipient: str,
        subject: str,
        body: str,
    ) -> bool:
        """DRAFT -> SENT for the follow-up, and the application moves Sent -> Follow-up.

        One transaction. Returns False (writing nothing) if the follow-up is no longer a DRAFT.
        The application's status only changes from SENT (or FOLLOW_UP); Interview / Selected /
        Rejected are left alone. applications.sent_at is never touched.
        """
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE follow_ups SET status = ?, sent_at = ?, sender = ?, attachment_filename = ?, "
                "recipient = ?, subject = ?, body = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = ?",
                (
                    FOLLOW_UP_SENT,
                    sent_at,
                    sender,
                    attachment_filename,
                    recipient,
                    subject,
                    body,
                    sent_at,
                    follow_up_id,
                    user_id,
                    FOLLOW_UP_DRAFT,
                ),
            )
            if cursor.rowcount == 0:
                return False
            conn.execute(
                "UPDATE applications SET "
                "status = CASE WHEN status IN (?, ?) THEN ? ELSE status END, updated_at = ? "
                "WHERE id = ? AND user_id = ?",
                (
                    APPLICATION_STATUS_SENT,
                    APPLICATION_STATUS_FOLLOW_UP,
                    APPLICATION_STATUS_FOLLOW_UP,
                    sent_at,
                    application_id,
                    user_id,
                ),
            )
        return True


# Swap this line to change storage backends.
follow_up_repository: FollowUpRepository = SqliteFollowUpRepository()
