"""Repository for generated email drafts (the only code that knows this table's SQL).

Same pattern as the other repositories: services depend on the Protocol; swap the
instance at the bottom to change storage backends. get() is memoized for one page run only.
"""

from __future__ import annotations

import json
from typing import Protocol

from core import perf
from core.email_models import GeneratedEmail
from core.logging_setup import get_logger
from core.models import utc_now_iso
from db.database import connection

logger = get_logger("email-repo")


class EmailRepository(Protocol):
    def get(self, application_id: str) -> GeneratedEmail | None: ...
    def save(self, application_id: str, user_id: str, email: GeneratedEmail) -> GeneratedEmail: ...
    def delete(self, application_id: str) -> None: ...
    def delete_all(self, user_id: str) -> None: ...


class SqliteEmailRepository:
    """One row per application. Corrupt rows are discarded, never raised."""

    def get(self, application_id: str) -> GeneratedEmail | None:
        with connection() as conn:
            row = conn.execute(
                "SELECT data FROM generated_emails WHERE application_id = ?", (application_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["data"])
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except (ValueError, TypeError):
            logger.warning("A saved email draft was unreadable and has been discarded")
            self.delete(application_id)
            return None
        email = GeneratedEmail.from_dict(data)
        if not email.subject or not email.body:
            self.delete(application_id)
            return None
        return email

    def save(self, application_id: str, user_id: str, email: GeneratedEmail) -> GeneratedEmail:
        now = utc_now_iso()
        payload = json.dumps(email.to_dict(), ensure_ascii=False)
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO generated_emails (application_id, user_id, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(application_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    data = excluded.data,
                    updated_at = excluded.updated_at
                """,
                (application_id, user_id, payload, now, now),
            )
        return email

    def delete(self, application_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM generated_emails WHERE application_id = ?", (application_id,))

    def delete_all(self, user_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM generated_emails WHERE user_id = ?", (user_id,))


# Swap this line to change storage backends. get() is memoized for one page run only.
email_repository: EmailRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteEmailRepository(), reads=("get",)
)
