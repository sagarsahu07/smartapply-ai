"""Repository for cached job description analyses (the only code that knows this table's SQL).

Same pattern as db/repositories.py: services depend on the Protocol; swap the
instance at the bottom to change storage backends. get() is memoized for one page run only.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from core import perf
from core.jd_models import JDAnalysisRecord
from core.logging_setup import get_logger
from core.models import utc_now_iso
from db.database import connection

logger = get_logger("jd-repo")


class JDAnalysisRepository(Protocol):
    def get(self, application_id: str) -> JDAnalysisRecord | None: ...
    def find_by_hash(
        self, user_id: str, jd_hash: str, analyzer_version: str, exclude_application_id: str = ""
    ) -> JDAnalysisRecord | None: ...
    def save(
        self, application_id: str, user_id: str, jd_hash: str, analyzer_version: str, data: dict[str, Any]
    ) -> JDAnalysisRecord: ...
    def delete(self, application_id: str) -> None: ...
    def delete_all(self, user_id: str) -> None: ...


_COLUMNS = "application_id, user_id, jd_hash, analyzer_version, data, updated_at"


def _load_data(raw: str) -> dict[str, Any] | None:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


class SqliteJDAnalysisRepository:
    """Corrupt rows are discarded, never raised."""

    def get(self, application_id: str) -> JDAnalysisRecord | None:
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM jd_analyses WHERE application_id = ?", (application_id,)
            ).fetchone()
        if row is None:
            return None
        data = _load_data(row["data"])
        if data is None:
            logger.warning("Cached job analysis was unreadable and has been discarded")
            self.delete(application_id)
            return None
        return JDAnalysisRecord(
            application_id=row["application_id"],
            user_id=row["user_id"],
            jd_hash=row["jd_hash"],
            analyzer_version=row["analyzer_version"],
            data=data,
            updated_at=row["updated_at"],
        )

    def find_by_hash(
        self, user_id: str, jd_hash: str, analyzer_version: str, exclude_application_id: str = ""
    ) -> JDAnalysisRecord | None:
        """Most recent analysis of an identical job description (another application)."""
        with connection() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM jd_analyses "
                "WHERE user_id = ? AND jd_hash = ? AND analyzer_version = ? AND application_id != ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (user_id, jd_hash, analyzer_version, exclude_application_id),
            ).fetchone()
        if row is None:
            return None
        data = _load_data(row["data"])
        if data is None:
            return None
        return JDAnalysisRecord(
            application_id=row["application_id"],
            user_id=row["user_id"],
            jd_hash=row["jd_hash"],
            analyzer_version=row["analyzer_version"],
            data=data,
            updated_at=row["updated_at"],
        )

    def save(
        self, application_id: str, user_id: str, jd_hash: str, analyzer_version: str, data: dict[str, Any]
    ) -> JDAnalysisRecord:
        now = utc_now_iso()
        payload = json.dumps(data, ensure_ascii=False)
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO jd_analyses
                    (application_id, user_id, jd_hash, analyzer_version, data, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(application_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    jd_hash = excluded.jd_hash,
                    analyzer_version = excluded.analyzer_version,
                    data = excluded.data,
                    updated_at = excluded.updated_at
                """,
                (application_id, user_id, jd_hash, analyzer_version, payload, now, now),
            )
        return JDAnalysisRecord(application_id, user_id, jd_hash, analyzer_version, data, now)

    def delete(self, application_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM jd_analyses WHERE application_id = ?", (application_id,))

    def delete_all(self, user_id: str) -> None:
        with connection() as conn:
            conn.execute("DELETE FROM jd_analyses WHERE user_id = ?", (user_id,))


# Swap this line to change storage backends. get() is memoized for one page run only.
jd_analysis_repository: JDAnalysisRepository = perf.ScopedReads(  # type: ignore[assignment]
    SqliteJDAnalysisRepository(), reads=("get",)
)
