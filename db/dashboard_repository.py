"""Read-only analytics queries for the dashboard (SQL aggregation, no rows loaded into Python).

Totals and per-status counts are NOT here: the dashboard reuses the application
repository's count_by_status / count_sent, so its numbers always match the
Applications page. This file only adds what history doesn't need: counts per day
and counts of sent applications by their current status.

Timestamps are stored in UTC, so day buckets are UTC days (consistent everywhere).
"""

from __future__ import annotations

from typing import Protocol

from core.models import APPLICATION_STATUSES
from db.database import connection

# Constant SQL fragments only (never built from user input).
_DAY_COLUMNS = {"created": "created_at", "sent": "sent_at"}


class DashboardRepository(Protocol):
    def count_by_day(self, user_id: str, kind: str, since_day: str) -> dict[str, int]: ...
    def count_sent_by_status(self, user_id: str) -> dict[str, int]: ...


class SqliteDashboardRepository:
    def count_by_day(self, user_id: str, kind: str, since_day: str) -> dict[str, int]:
        """{'YYYY-MM-DD': count} for applications created (or sent) on/after since_day.

        kind="created" groups by created_at; kind="sent" groups by sent_at and ignores
        applications that were never sent (empty sent_at).
        """
        column = _DAY_COLUMNS.get(kind)
        if column is None:
            raise ValueError("kind must be 'created' or 'sent'")
        extra = " AND sent_at != ''" if kind == "sent" else ""
        sql = (
            f"SELECT substr({column}, 1, 10) AS day, COUNT(*) AS n FROM applications "
            f"WHERE user_id = ? AND {column} >= ?{extra} GROUP BY day"
        )
        with connection() as conn:
            rows = conn.execute(sql, (user_id, since_day)).fetchall()
        return {row["day"]: int(row["n"]) for row in rows}

    def count_sent_by_status(self, user_id: str) -> dict[str, int]:
        """Among applications whose email was really sent (sent_at set): how many per current status."""
        counts = {code: 0 for code in APPLICATION_STATUSES}
        with connection() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM applications "
                "WHERE user_id = ? AND sent_at != '' GROUP BY status",
                (user_id,),
            ).fetchall()
        for row in rows:
            counts[row["status"]] = int(row["n"])
        return counts


# Swap this line to change storage backends.
dashboard_repository: DashboardRepository = SqliteDashboardRepository()
