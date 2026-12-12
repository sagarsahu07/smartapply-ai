"""Application/service layer used by the UI (dashboard, settings, shared constants).

Profile, resume, application and email logic live in their own services. This module
adapts them for the dashboard and settings pages and keeps placeholder data for
features that arrive later (sample resumes).
It must not import Streamlit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

from core import identity
from core.config import get_settings
from core.errors import SmartApplyError
from core.models import (
    APPLICATION_STATUS_FOLLOW_UP,
    APPLICATION_STATUS_INTERVIEW,
    APPLICATION_STATUS_LABELS,
    EMAIL_STYLES,
    status_label,
)
from services import application_service, gmail_oauth_service
from services.application_service import SORT_OPTIONS  # re-exported for the UI

if TYPE_CHECKING:
    from core.llm import ConnectionResult
    from services.gmail_oauth_service import CallbackResult, DisconnectResult

__all__ = [
    "APPLICATION_STATUSES",
    "STATUS_FILTERS",
    "SORT_OPTIONS",
    "EMAIL_TONES",
    "EMAIL_PROVIDERS",
]

# ----------------------------------------------------------------- constants

APPLICATION_STATUSES = tuple(APPLICATION_STATUS_LABELS.values())
STATUS_FILTERS = ("All", *APPLICATION_STATUSES)
EMAIL_TONES = EMAIL_STYLES
EMAIL_PROVIDERS = ("Gmail (SMTP)", "Custom SMTP")


# ------------------------------------------------------------------- models


@dataclass(frozen=True)
class DashboardStats:
    total_applications: int = 0
    emails_sent: int = 0
    interviews: int = 0
    follow_ups: int = 0


@dataclass(frozen=True)
class ApplicationItem:
    id: str
    company: str
    role: str
    email: str
    status: str
    applied_on: date | None
    resume_name: str


@dataclass(frozen=True)
class ResumeItem:
    id: str
    name: str
    file_type: str
    updated_on: date
    is_default: bool


@dataclass(frozen=True)
class EmailSettingsView:
    """Non-secret email settings for display. The password is never included."""

    provider: str
    sender: str
    configured: bool
    host: str = ""
    port: int = 0
    security: str = ""  # "STARTTLS" | "SSL" | "None"
    missing: tuple[str, ...] = ()  # names of missing settings


@dataclass(frozen=True)
class AISettingsView:
    model: str
    api_key_configured: bool
    timeout_seconds: int


# ---------------------------------------------------------------- dashboard


def get_dashboard_stats() -> DashboardStats:
    """Real counts from application history (emails sent = applications that were really sent)."""
    try:
        summary = application_service.get_history_summary()
    except SmartApplyError:
        return DashboardStats()
    return DashboardStats(
        total_applications=summary.total,
        emails_sent=summary.emails_sent,
        interviews=summary.by_status.get(APPLICATION_STATUS_INTERVIEW, 0),
        follow_ups=summary.by_status.get(APPLICATION_STATUS_FOLLOW_UP, 0),
    )


def _sent_date(value: str) -> date | None:
    try:
        return datetime.fromisoformat(value).astimezone().date() if value else None
    except ValueError:
        return None


def get_recent_applications(limit: int = 5) -> list[ApplicationItem]:
    """Latest saved applications for the dashboard."""
    try:
        applications = application_service.list_applications(limit=limit)
    except SmartApplyError:
        return []
    return [
        ApplicationItem(
            id=a.id,
            company=a.company_name,
            role=a.job_role,
            email=a.recruiter_email,
            status=status_label(a.status),
            applied_on=_sent_date(a.sent_at),
            resume_name=a.resume_filename,
        )
        for a in applications
    ]


# --------------------------------------------------------------- resumes


def get_resumes() -> list[ResumeItem]:
    """The user's real, active (not archived) resumes, primary first. Empty when none were uploaded."""
    from services import resume_service  # lazy: keeps this module's import light

    records = resume_service.list_resumes(include_archived=False)
    items = [
        ResumeItem(
            id=record.id,
            name=record.display_name,
            file_type="PDF",
            updated_on=_sent_date(record.updated_at) or date.today(),
            is_default=record.is_primary,
        )
        for record in records
    ]
    return sorted(items, key=lambda item: not item.is_default)


def format_date(value: date) -> str:
    return value.strftime("%b %d, %Y")


# ----------------------------------------------------------------- settings


def get_email_settings() -> EmailSettingsView:
    """Reads non-secret email info. The password is never exposed."""
    settings = get_settings()
    provider = EMAIL_PROVIDERS[0] if "gmail" in settings.smtp_host.lower() else EMAIL_PROVIDERS[1]
    if settings.smtp_port == 465:
        security = "SSL"
    else:
        security = "STARTTLS" if settings.smtp_use_tls else "None"
    return EmailSettingsView(
        provider=provider,
        sender=settings.sender_address,
        configured=settings.email_configured,
        host=settings.smtp_host,
        port=settings.smtp_port,
        security=security,
        missing=settings.email_missing,
    )


def get_ai_settings() -> AISettingsView:
    settings = get_settings()
    return AISettingsView(
        model=settings.groq_model,
        api_key_configured=settings.groq_configured,
        timeout_seconds=settings.llm_timeout_seconds,
    )


def check_ai_connection() -> "ConnectionResult":
    """Run the Phase 1 Groq connection test (imported lazily to keep the UI fast)."""
    from core.llm import test_connection

    return test_connection()


# -------------------------------------------------------------------- Gmail


@dataclass(frozen=True)
class GmailStatusView:
    """Non-secret Gmail connection info for the Settings page. Tokens never leave the service layer."""

    configured: bool
    state: str  # not_configured | blocked | not_connected | connected | needs_reconnect
    email: str
    problem: str  # why it isn't usable (safe text)
    connect_problem: str  # why Connect Gmail can't start right now ("" = it can)
    redirect_uri: str
    provider_mode: str  # EMAIL_PROVIDER: auto | gmail_oauth | smtp

    @property
    def connected(self) -> bool:
        return self.state == "connected"


def get_gmail_status(user_id: str | None = None) -> GmailStatusView:
    status = gmail_oauth_service.get_status(user_id or identity.current_user_id())
    return GmailStatusView(
        configured=status.configured,
        state=status.state,
        email=status.email,
        problem=status.problem,
        connect_problem=status.connect_problem,
        redirect_uri=status.redirect_uri,
        provider_mode=get_settings().email_provider,
    )


def begin_gmail_connect(user_id: str | None = None) -> str:
    """The Google URL to open to connect Gmail. Raises OAuthError with a safe message."""
    return gmail_oauth_service.start_authorization(user_id or identity.current_user_id())


def complete_gmail_connect(params: dict[str, str]) -> "CallbackResult":
    """Finish the connection from Google's redirect parameters (called by app.py). Never raises."""
    session = identity.current_user()  # None right after Google's redirect: the one-time state identifies the account
    return gmail_oauth_service.handle_callback(params, session.user_id if session else None)


def disconnect_gmail(user_id: str | None = None) -> "DisconnectResult":
    return gmail_oauth_service.disconnect(user_id or identity.current_user_id())
