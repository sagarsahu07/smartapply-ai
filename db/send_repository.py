"""Repository for sent emails (the only code that knows this table's SQL).

mark_sent() is the single place an application becomes SENT. It changes the
status, records sent_at and stores the sent-email snapshot in ONE transaction,
and only if the application is still a DRAFT, so a repeated call can never
"send twice" on paper.
"""

from __future__ import annotations

from typing import Protocol

from core.logging_setup import get_logger
from core.models import APPLICATION_STATUS_DRAFT
from core.send_models import APPLICATION_STATUS_SENT, SentEmailRecord
from db.database import connection

logger = get_logger("send-repo")


class SentEmailRepository(Protocol):
    def get(self, application_id: str) -> SentEmailRecord | None: ...
    def mark_sent(self, record: SentEmailRecord) -> bool: ...
    def record_failure(self, application_id: str, user_id: str, category: str, failed_at: str) -> None: ...
    def failed_ids(self, user_id: str) -> set[str]: ...
    def generated_ids(self, user_id: str) -> set[str]: ...


class SqliteSentEmailRepository:
    def get(self, application_id: str) -> SentEmailRecord | None:
        with connection() as conn:
            row = conn.execute(
                "SELECT application_id, user_id, recipient, sender, subject, body, "
                "attachment_filename, sent_at FROM sent_emails WHERE application_id = ?",
                (application_id,),
            ).fetchone()
        if row is None:
            return None
        return SentEmailRecord(
            application_id=row["application_id"],
            user_id=row["user_id"],
            recipient=row["recipient"],
            sender=row["sender"],
            subject=row["subject"],
            body=row["body"],
            attachment_filename=row["attachment_filename"],
            sent_at=row["sent_at"],
        )

    def mark_sent(self, record: SentEmailRecord) -> bool:
        """DRAFT -> SENT, sent_at and the sent snapshot, atomically.

        Returns False (and writes nothing) if the application is no longer a DRAFT.
        Raises StorageError if the database fails.
        """
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE applications SET status = ?, sent_at = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND status = ?",
                (
                    APPLICATION_STATUS_SENT,
                    record.sent_at,
                    record.sent_at,
                    record.application_id,
                    record.user_id,
                    APPLICATION_STATUS_DRAFT,
                ),
            )
            if cursor.rowcount == 0:
                return False
            conn.execute("DELETE FROM send_failures WHERE application_id = ?", (record.application_id,))
            conn.execute(
                """
                INSERT INTO sent_emails
                    (application_id, user_id, recipient, sender, subject, body,
                     attachment_filename, sent_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(application_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    recipient = excluded.recipient,
                    sender = excluded.sender,
                    subject = excluded.subject,
                    body = excluded.body,
                    attachment_filename = excluded.attachment_filename,
                    sent_at = excluded.sent_at
                """,
                (
                    record.application_id,
                    record.user_id,
                    record.recipient,
                    record.sender,
                    record.subject,
                    record.body,
                    record.attachment_filename,
                    record.sent_at,
                ),
            )
        return True

    # ----------------------------------------------------- failed attempts + history flags

    def record_failure(self, application_id: str, user_id: str, category: str, failed_at: str) -> None:
        """Remember that the latest send attempt failed. Only a category and a time are stored."""
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO send_failures (application_id, user_id, category, failed_at)
                SELECT id, user_id, ?, ? FROM applications WHERE id = ? AND user_id = ?
                ON CONFLICT(application_id) DO UPDATE SET
                    category = excluded.category, failed_at = excluded.failed_at
                """,
                (category[:40], failed_at, application_id, user_id),
            )

    def failed_ids(self, user_id: str) -> set[str]:
        with connection() as conn:
            rows = conn.execute("SELECT application_id FROM send_failures WHERE user_id = ?", (user_id,)).fetchall()
        return {row["application_id"] for row in rows}

    def generated_ids(self, user_id: str) -> set[str]:
        """Applications that have a saved (generated) email draft."""
        with connection() as conn:
            rows = conn.execute("SELECT application_id FROM generated_emails WHERE user_id = ?", (user_id,)).fetchall()
        return {row["application_id"] for row in rows}


# Swap this line to change storage backends.
send_repository: SentEmailRepository = SqliteSentEmailRepository()
