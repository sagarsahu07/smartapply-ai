"""Dashboard service: read-only numbers for the dashboard.

    Dashboard page -> dashboard_service -> application_service.get_history_summary / list_application_views
                                        -> dashboard_repository (SQL aggregation for trends)

Rules
- Totals, status counts and sent-per-status all come from application_service.get_history_summary()
  (ONE query), the same function the Applications page uses, so the numbers always agree.
- No LLM, no email, no PDF/resume work, no network, and nothing is ever modified.
- "Ever sent" = the application has a sent_at timestamp (it stays counted after the status
  moves on to Interview, Selected, ...). "Currently Sent" = status is SENT right now.
- Conversion rates are tracking metrics, not predictions. Their numerators only count
  applications that were really sent, so a rate can never exceed 100%.
This module must not import Streamlit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from core import perf
from core.identity import resolve_user
from core.models import (
    APPLICATION_STATUS_INTERVIEW,
    APPLICATION_STATUS_LABELS,
    APPLICATION_STATUS_SELECTED,
    APPLICATION_STATUS_SENT,
)
from db.dashboard_repository import dashboard_repository
from services import application_service
from services.application_service import ApplicationView, HistorySummary

RANGE_30_DAYS = "Last 30 days"
RANGE_12_WEEKS = "Last 12 weeks"
RANGE_6_MONTHS = "Last 6 months"
RANGE_OPTIONS = (RANGE_30_DAYS, RANGE_12_WEEKS, RANGE_6_MONTHS)
DEFAULT_RANGE = RANGE_12_WEEKS


# ------------------------------------------------------------------- types


@dataclass(frozen=True)
class PipelineStage:
    code: str
    label: str
    count: int


@dataclass(frozen=True)
class ConversionMetrics:
    total: int
    ever_sent: int
    sent_now_interview: int  # sent applications currently in Interview
    sent_now_selected: int  # sent applications currently Selected
    send_rate: float | None  # ever sent / total
    interview_rate: float | None  # currently Interview (and sent) / ever sent
    selection_rate: float | None  # currently Selected (and sent) / ever sent


@dataclass(frozen=True)
class ActivityPoint:
    label: str  # ISO day / ISO week-start date / YYYY-MM (sorts chronologically)
    created: int
    sent: int


@dataclass(frozen=True)
class ActivityData:
    range_key: str
    unit: str  # "day" | "week" | "month"
    points: list[ActivityPoint] = field(default_factory=list)

    @property
    def total_created(self) -> int:
        return sum(point.created for point in self.points)

    @property
    def total_sent(self) -> int:
        return sum(point.sent for point in self.points)

    @property
    def has_activity(self) -> bool:
        return self.total_created > 0 or self.total_sent > 0


@dataclass(frozen=True)
class DashboardData:
    summary: HistorySummary
    pipeline: list[PipelineStage]
    ever_sent: int
    current_sent: int
    metrics: ConversionMetrics
    recent: list[ApplicationView]

    @property
    def total(self) -> int:
        return self.summary.total

    def count(self, status_code: str) -> int:
        return self.summary.by_status.get(status_code, 0)


# ----------------------------------------------------------------- metrics


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


@perf.timed_call("dashboard.load", quiet=True)
def get_dashboard(recent_limit: int = 6, user_id: str | None = None) -> DashboardData:
    """Counts, pipeline, rates and the most recently updated applications.

    One aggregation query supplies every count. May raise StorageError. Never calls the LLM.
    """
    user_id = resolve_user(user_id)
    summary = application_service.get_history_summary(user_id)
    by_status = summary.by_status
    pipeline = [
        PipelineStage(code, label, by_status.get(code, 0)) for code, label in APPLICATION_STATUS_LABELS.items()
    ]

    # sent applications by their CURRENT status (already part of the summary query)
    sent_by_status = summary.sent_by_status
    interview = sent_by_status.get(APPLICATION_STATUS_INTERVIEW, 0)
    selected = sent_by_status.get(APPLICATION_STATUS_SELECTED, 0)
    metrics = ConversionMetrics(
        total=summary.total,
        ever_sent=summary.emails_sent,
        sent_now_interview=interview,
        sent_now_selected=selected,
        send_rate=_ratio(summary.emails_sent, summary.total),
        interview_rate=_ratio(interview, summary.emails_sent),
        selection_rate=_ratio(selected, summary.emails_sent),
    )

    recent = (
        application_service.list_application_views(
            sort=application_service.SORT_UPDATED, limit=recent_limit, user_id=user_id
        )
        if summary.total
        else []
    )
    return DashboardData(
        summary=summary,
        pipeline=pipeline,
        ever_sent=summary.emails_sent,
        current_sent=by_status.get(APPLICATION_STATUS_SENT, 0),
        metrics=metrics,
        recent=recent,
    )


# ---------------------------------------------------------------- activity


def _month_labels(today: date, count: int) -> list[str]:
    labels: list[str] = []
    year, month = today.year, today.month
    for _ in range(count):
        labels.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return labels[::-1]


def _plan(range_key: str, today: date) -> tuple[str, date, list[str], Callable[[date], str]]:
    """(unit, first day to query, bucket labels in order, day -> bucket label)."""
    if range_key == RANGE_30_DAYS:
        days = [today - timedelta(days=offset) for offset in range(29, -1, -1)]
        return "day", days[0], [d.isoformat() for d in days], lambda d: d.isoformat()

    if range_key == RANGE_6_MONTHS:
        labels = _month_labels(today, 6)
        return "month", date.fromisoformat(f"{labels[0]}-01"), labels, lambda d: f"{d.year:04d}-{d.month:02d}"

    # default: last 12 weeks, weeks start on Monday
    this_monday = today - timedelta(days=today.weekday())
    mondays = [this_monday - timedelta(weeks=offset) for offset in range(11, -1, -1)]
    return (
        "week",
        mondays[0],
        [m.isoformat() for m in mondays],
        lambda d: (d - timedelta(days=d.weekday())).isoformat(),
    )


def _fill(rows: dict[str, int], labels: list[str], bucket: Callable[[date], str]) -> dict[str, int]:
    counts = {label: 0 for label in labels}
    for day, number in rows.items():
        try:
            key = bucket(date.fromisoformat(day))
        except ValueError:  # an unreadable timestamp is skipped, never fatal
            continue
        if key in counts:
            counts[key] += number
    return counts


@perf.timed_call("dashboard.activity", quiet=True)
def get_activity(range_key: str = DEFAULT_RANGE, user_id: str | None = None) -> ActivityData:
    """Applications created (by created_at) and emails sent (by sent_at) per day / week / month.

    Every bucket in the range is present (zeros included), so the chart axis is continuous.
    Buckets are UTC days. May raise StorageError.
    """
    user_id = resolve_user(user_id)
    if range_key not in RANGE_OPTIONS:
        range_key = DEFAULT_RANGE
    today = datetime.now(timezone.utc).date()
    unit, since, labels, bucket = _plan(range_key, today)

    created = _fill(dashboard_repository.count_by_day(user_id, "created", since.isoformat()), labels, bucket)
    sent = _fill(dashboard_repository.count_by_day(user_id, "sent", since.isoformat()), labels, bucket)
    return ActivityData(
        range_key=range_key,
        unit=unit,
        points=[ActivityPoint(label, created[label], sent[label]) for label in labels],
    )
