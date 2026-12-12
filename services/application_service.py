"""Application service: create, read, update, delete, search and track job applications.

UI -> application_service -> application_repository -> storage.
It also talks to profile_service and resume_service, so applications only
REFERENCE the profile and the resume (never copy them).

Phase 10 added history features: search / filter / sort / paging (done in SQL by the
repository), summary counts, and manual status tracking with validated rules.
Phase 13: an application stores the id of the exact resume chosen for it (or none). Changing
the primary resume never changes it, and a sent application's resume can't be changed.
Phase 14: one-query history summary, a "sent only" list for follow-ups, and resume file checks
only for the resumes the listed applications actually use.
Nothing here calls an LLM, sends an email, or parses a PDF.
This module must not import Streamlit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from core import perf
from core.identity import resolve_user
from core.errors import ApplicationNotFoundError, SmartApplyError
from core.logging_setup import get_logger
from core.models import (
    APPLICATION_STATUS_DRAFT,
    APPLICATION_STATUS_FOLLOW_UP,
    APPLICATION_STATUS_SENT,
    APPLICATION_STATUSES,
    DEFAULT_EMAIL_STYLE,
    EMAIL_STYLES,
    PARSE_PENDING,
    Application,
    CandidateProfile,
    new_id,
    parse_status,
    status_label,
    utc_now_iso,
)
from db.repositories import application_repository
from db.send_repository import send_repository
from services import profile_service, resume_service
from services.validation import clean_multiline, collapse_ws, is_valid_email, normalize_url

logger = get_logger("application")

# ------------------------------------------------------------------ limits

MAX_COMPANY_LEN = 120
MAX_JOB_ROLE_LEN = 120
MAX_JOB_URL_LEN = 500
MAX_JOB_DESCRIPTION_CHARS = 15_000
MAX_ADDITIONAL_MESSAGE_CHARS = 2_000

SORT_NEWEST = "Newest first"
SORT_OLDEST = "Oldest first"
SORT_UPDATED = "Recently updated"
SORT_COMPANY = "Company A–Z"
SORT_COMPANY_DESC = "Company Z–A"
SORT_SENT = "Recently sent"
SORT_OPTIONS = (SORT_NEWEST, SORT_OLDEST, SORT_UPDATED, SORT_COMPANY, SORT_COMPANY_DESC, SORT_SENT)
_SORT_KEYS = {
    SORT_NEWEST: "newest",
    SORT_OLDEST: "oldest",
    SORT_UPDATED: "updated",
    SORT_COMPANY: "company_az",
    SORT_COMPANY_DESC: "company_za",
    SORT_SENT: "sent",
}

PROFILE_REQUIRED_MESSAGE = "Please complete your Candidate Profile before creating an application."

SENT_LOCKED_FIELDS = {
    "company_name": "Company name",
    "recruiter_email": "Recruiter email",
    "job_role": "Job role",
    "email_style": "Email style",
}

_ID_RE = re.compile(r"^[A-Za-z0-9]{32}$")


# ------------------------------------------------------------------- types


@dataclass(frozen=True)
class ResumeOption:
    """An ACTIVE resume the user can choose for an application (lightweight library metadata)."""

    id: str
    filename: str
    size_bytes: int
    updated_at: str
    file_exists: bool
    parsed: bool
    page_count: int
    name: str = ""  # display name
    is_primary: bool = False
    parse_status: str = PARSE_PENDING


@dataclass(frozen=True)
class Prerequisites:
    profile: CandidateProfile | None
    resumes: list[ResumeOption]

    @property
    def has_profile(self) -> bool:
        return self.profile is not None

    @property
    def has_resume(self) -> bool:
        return bool(self.resumes)

    @property
    def has_usable_resume(self) -> bool:
        return any(option.file_exists for option in self.resumes)

    @property
    def ready(self) -> bool:
        """A profile is needed; a resume is optional."""
        return self.has_profile


@dataclass(frozen=True)
class ApplicationView:
    """An application plus display info resolved from the resume library."""

    application: Application
    resume_name: str
    resume_available: bool


@dataclass
class ApplicationOutcome:
    ok: bool
    application: Application | None = None
    changed: bool = True
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HistorySummary:
    """Lightweight counts, reusable by the dashboard (Phase 11) and follow-ups (Phase 12)."""

    total: int
    by_status: dict[str, int]  # every status code, zero included
    emails_sent: int  # applications whose email was sent, whatever their status is now
    sent_by_status: dict[str, int] = field(default_factory=dict)  # sent applications per CURRENT status


class _ResumeLabel(NamedTuple):
    filename: str
    file_exists: bool


# ------------------------------------------------------- resume integration


def list_resume_options(user_id: str | None = None) -> list[ResumeOption]:
    """Active resumes available for a new application, primary first.

    Library metadata only: no parsed data is loaded and the LLM is never called.
    """
    user_id = resolve_user(user_id)
    return [
        ResumeOption(
            id=record.id,
            filename=record.original_filename,
            size_bytes=record.size_bytes,
            updated_at=record.updated_at,
            file_exists=resume_service.resume_file_exists(record),
            parsed=record.parsed,
            page_count=record.page_count,
            name=record.display_name,
            is_primary=record.is_primary,
            parse_status=record.parse_status,
        )
        for record in resume_service.list_resumes(user_id, include_archived=False)
    ]


def _resume_lookup(user_id: str, needed_ids: set[str] | None = None) -> dict[str, _ResumeLabel]:
    """Cheap labels for resumes, archived ones included, so history keeps showing the resume an
    application was created with. With needed_ids, file existence is checked only for those.
    A resume problem must never break the list."""
    try:
        records = resume_service.list_resumes(user_id, include_archived=True)
    except SmartApplyError:
        return {}
    lookup: dict[str, _ResumeLabel] = {}
    for record in records:
        if needed_ids is not None and record.id not in needed_ids:
            continue
        lookup[record.id] = _ResumeLabel(
            record.original_filename + ("" if record.is_active else " (archived)"),
            resume_service.resume_file_exists(record),
        )
    return lookup


def get_prerequisites(user_id: str | None = None) -> Prerequisites:
    """Profile + resumes for the New Application page. May raise StorageError."""
    user_id = resolve_user(user_id)
    return Prerequisites(
        profile=profile_service.get_candidate_profile(user_id),
        resumes=list_resume_options(user_id),
    )


def _resolve_resume(
    raw_id: Any, options: list[ResumeOption], existing: Application | None
) -> tuple[dict[str, str] | None, str | None]:
    """Decide the resume fields to store. Returns (change, error).

    change is {"resume_id", "resume_filename"} to store, or None to leave an existing
    application's resume exactly as it is.
    - ""            -> no resume
    - the current   -> kept, even if it was archived or removed (never silently swapped)
    - another id    -> must be an active resume whose file exists
    """
    chosen_id = str(raw_id or "").strip()

    if not chosen_id:
        if existing is not None and not existing.resume_id:
            return None, None
        if existing is None and any(o.file_exists for o in options):
            return None, "Choose which resume to use for this application."
        return {"resume_id": "", "resume_filename": ""}, None

    option = next((o for o in options if o.id == chosen_id), None)

    if existing is not None and existing.resume_id == chosen_id:
        if option is None:  # archived or removed: keep the reference as it is
            return None, None
        return {"resume_id": option.id, "resume_filename": option.filename}, None

    if option is None:
        return None, "The selected resume is no longer available. Please choose another one."
    if not option.file_exists:
        return None, "The selected resume file is missing. Please upload it again on the Resumes page."
    return {"resume_id": option.id, "resume_filename": option.filename}, None


# --------------------------------------------------------------- validation


def build_application_fields(raw: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Validate and normalize form values. Returns (cleaned_fields, errors).

    Only call it with errors == [] when saving.
    """
    errors: list[str] = []

    company = collapse_ws(raw.get("company_name"))
    if not company:
        errors.append("Company name is required.")
    elif len(company) > MAX_COMPANY_LEN:
        errors.append(f"Company name must be {MAX_COMPANY_LEN} characters or fewer.")

    email = str(raw.get("recruiter_email") or "").strip()
    if not email:
        errors.append("Recruiter / company email is required.")
    elif not is_valid_email(email):
        errors.append(
            "Recruiter / company email doesn't look valid. Enter a single address, "
            "for example careers@company.com."
        )
    else:
        local, _, domain = email.rpartition("@")
        email = f"{local}@{domain.lower()}"

    role = collapse_ws(raw.get("job_role"))
    if not role:
        errors.append("Job role is required.")
    elif len(role) > MAX_JOB_ROLE_LEN:
        errors.append(f"Job role must be {MAX_JOB_ROLE_LEN} characters or fewer.")

    job_url, url_error = normalize_url(
        str(raw.get("job_url") or ""), "Job URL", max_len=MAX_JOB_URL_LEN
    )
    if url_error:
        errors.append(url_error)

    description = clean_multiline(raw.get("job_description"))
    if not description:
        errors.append("Job description is required. Paste the posting so the email can be tailored to it.")
    elif len(description) > MAX_JOB_DESCRIPTION_CHARS:
        errors.append(
            f"The job description is too long ({len(description):,} characters). "
            f"The limit is {MAX_JOB_DESCRIPTION_CHARS:,}. Please trim it to the key parts."
        )

    message = clean_multiline(raw.get("additional_message"))
    if len(message) > MAX_ADDITIONAL_MESSAGE_CHARS:
        errors.append(
            f"The additional message is too long ({len(message):,} characters). "
            f"The limit is {MAX_ADDITIONAL_MESSAGE_CHARS:,}."
        )

    style = collapse_ws(raw.get("email_style")) or DEFAULT_EMAIL_STYLE
    if style not in EMAIL_STYLES:
        errors.append("Please choose one of the available email styles.")

    fields = {
        "company_name": company,
        "recruiter_email": email,
        "job_role": role,
        "job_url": job_url,
        "job_description": description,
        "additional_message": message,
        "email_style": style,
    }
    return fields, errors


# -------------------------------------------------------------------- reads


def _valid_id(application_id: str) -> bool:
    return bool(application_id) and bool(_ID_RE.match(application_id))


def get_application(application_id: str, user_id: str | None = None) -> Application | None:
    """The full saved application, or None if it doesn't exist."""
    user_id = resolve_user(user_id)
    if not _valid_id(application_id):
        return None
    return application_repository.get(user_id, application_id)


def _get_or_raise(application_id: str, user_id: str) -> Application:
    application = get_application(application_id, user_id)
    if application is None:
        raise ApplicationNotFoundError()
    return application


def _status_code(value: str) -> str | None:
    """Map a filter label/code to an internal status code. None means 'all' (or unknown)."""
    if (value or "").strip().lower() in ("", "all"):
        return None
    return parse_status(value)


def count_applications(query: str = "", status: str = "All", user_id: str | None = None) -> int:
    """How many applications match the search / status filter (no filter = all of them)."""
    user_id = resolve_user(user_id)
    return application_repository.count(user_id, collapse_ws(query), _status_code(status) or "")


def get_history_summary(user_id: str | None = None) -> HistorySummary:
    """Counts per status, emails sent and sent-per-status from ONE query.

    Used by the history page and the dashboard, so their numbers always agree.
    """
    user_id = resolve_user(user_id)
    by_status, sent_by_status = application_repository.status_overview(user_id)
    return HistorySummary(
        total=sum(by_status.values()),
        by_status=by_status,
        emails_sent=sum(sent_by_status.values()),
        sent_by_status=sent_by_status,
    )


def list_applications(
    query: str = "",
    status: str = "All",
    sort: str = SORT_NEWEST,
    limit: int | None = None,
    offset: int = 0,
    full: bool = False,
    sent_only: bool = False,
    user_id: str | None = None,
) -> list[Application]:
    """Saved applications. Searching, filtering, sorting and paging all happen in SQL.

    With full=False (the default) the job description and notes are NOT loaded: this is
    meant for lists. Use get_application() for the complete record. sent_only keeps only
    applications whose email was sent.
    """
    user_id = resolve_user(user_id)
    return application_repository.search(
        user_id,
        collapse_ws(query),
        _status_code(status) or "",
        _SORT_KEYS.get(sort, "newest"),
        limit,
        offset,
        full,
        sent_only,
    )


def list_follow_up_candidates(user_id: str | None = None) -> list[Application]:
    """Lightweight rows of sent applications currently in Sent or Follow-up (for follow-up counting)."""
    user_id = resolve_user(user_id)
    return application_repository.follow_up_candidates(
        user_id, (APPLICATION_STATUS_SENT, APPLICATION_STATUS_FOLLOW_UP)
    )


def _to_view(application: Application, lookup: dict[str, _ResumeLabel]) -> ApplicationView:
    label = lookup.get(application.resume_id)
    if label is not None:
        return ApplicationView(application, label.filename, label.file_exists)
    if not application.resume_id and not application.resume_filename:
        return ApplicationView(application, "No resume attached", True)
    return ApplicationView(application, application.resume_filename or "Unknown resume", False)


def list_application_views(
    query: str = "",
    status: str = "All",
    sort: str = SORT_NEWEST,
    limit: int | None = None,
    offset: int = 0,
    sent_only: bool = False,
    user_id: str | None = None,
) -> list[ApplicationView]:
    user_id = resolve_user(user_id)
    with perf.timed("applications.list", quiet=True):
        applications = list_applications(
            query, status, sort, limit, offset, full=False, sent_only=sent_only, user_id=user_id
        )
        needed = {application.resume_id for application in applications if application.resume_id}
        lookup = _resume_lookup(user_id, needed)
        return [_to_view(application, lookup) for application in applications]


def get_application_view(application_id: str, user_id: str | None = None) -> ApplicationView | None:
    user_id = resolve_user(user_id)
    application = get_application(application_id, user_id)
    if application is None:
        return None
    needed = {application.resume_id} if application.resume_id else set()
    return _to_view(application, _resume_lookup(user_id, needed))


# ------------------------------------------------------------- email state (history)

EMAIL_STATE_SENT = "Sent"
EMAIL_STATE_FAILED = "Failed"
EMAIL_STATE_GENERATED = "Generated"
EMAIL_STATE_NONE = "Not generated"


def email_states(applications: "list[Application]", user_id: str | None = None) -> dict[str, str]:
    """What happened to each application's email: Sent, Failed (the last send attempt was rejected), Generated
    (a draft exists, not sent) or Not generated. Read-only; never calls the AI or the mail server."""
    user_id = resolve_user(user_id)
    failed = send_repository.failed_ids(user_id)
    generated = send_repository.generated_ids(user_id)
    states: dict[str, str] = {}
    for application in applications:
        if application.was_sent:
            states[application.id] = EMAIL_STATE_SENT
        elif application.id in failed:
            states[application.id] = EMAIL_STATE_FAILED
        elif application.id in generated:
            states[application.id] = EMAIL_STATE_GENERATED
        else:
            states[application.id] = EMAIL_STATE_NONE
    return states


# ------------------------------------------------------------------- writes


def create_application(raw: dict[str, Any], user_id: str | None = None) -> ApplicationOutcome:
    """Validate and save a new DRAFT application. A resume and a profile are optional at this point.

    The chosen resume's id is stored (not just its file name). Raises StorageError if storage fails.
    """
    user_id = resolve_user(user_id)
    fields, errors = build_application_fields(raw)

    # A profile is NOT required to save a draft (only to generate the email), so the form can always be filled in.
    change, resume_error = _resolve_resume(raw.get("resume_id"), list_resume_options(user_id), None)
    if resume_error:
        errors.append(resume_error)

    if errors:
        return ApplicationOutcome(ok=False, errors=errors)

    chosen = change or {}
    now = utc_now_iso()
    application = Application(
        id=new_id(),
        user_id=user_id,
        resume_id=chosen.get("resume_id", ""),
        resume_filename=chosen.get("resume_filename", ""),
        status=APPLICATION_STATUS_DRAFT,
        created_at=now,
        updated_at=now,
        **fields,
    )
    saved = application_repository.add(application)
    logger.info("Application created")
    return ApplicationOutcome(ok=True, application=saved)


def update_application(
    application_id: str, raw: dict[str, Any], user_id: str | None = None
) -> ApplicationOutcome:
    """Validate and save edits. Keeps id, created_at, status and sent_at.

    Skips the write if nothing changed. Never touches the saved email draft and never
    regenerates anything. After an application was sent, company, role, recipient, email
    style and resume are locked (they describe what was sent); the job URL, job
    description and notes stay editable. Before that, the resume can be changed to any
    active resume (or removed).

    Raises ApplicationNotFoundError / StorageError.
    """
    user_id = resolve_user(user_id)
    existing = _get_or_raise(application_id, user_id)

    fields, errors = build_application_fields(raw)

    change: dict[str, str] | None = None
    if existing.was_sent:
        for name, label in SENT_LOCKED_FIELDS.items():
            if fields[name] != getattr(existing, name):
                errors.append(f"{label} can't be changed after the application was sent.")
        if "resume_id" in raw and str(raw.get("resume_id") or "").strip() != existing.resume_id:
            errors.append("The resume can't be changed after the application was sent.")
    else:
        change, resume_error = _resolve_resume(raw.get("resume_id"), list_resume_options(user_id), existing)
        if resume_error:
            errors.append(resume_error)

    if errors:
        return ApplicationOutcome(ok=False, errors=errors)

    changes: dict[str, Any] = dict(fields)
    if change is not None:
        changes.update(change)

    updated = replace(existing, **changes)
    if updated.editable_dict() == existing.editable_dict():
        return ApplicationOutcome(ok=True, changed=False, application=existing)

    saved = application_repository.update(updated)
    logger.info("Application updated")
    return ApplicationOutcome(ok=True, changed=True, application=saved)


# ------------------------------------------------------------------- status


def allowed_statuses(application: Application) -> list[str]:
    """Status codes the user may choose manually for this application.

    - never sent: everything except SENT (SENT is set only by actually sending)
    - already sent: everything except DRAFT (a sent application can't become a draft again,
      which also keeps the "already sent" protection intact)
    The current status is always included.
    """
    codes = [
        code
        for code in APPLICATION_STATUSES
        if (code != APPLICATION_STATUS_SENT or application.was_sent)
        and (code != APPLICATION_STATUS_DRAFT or not application.was_sent)
    ]
    if application.status not in codes:
        codes.insert(0, application.status)
    return codes


def update_status(application_id: str, new_status: str, user_id: str | None = None) -> ApplicationOutcome:
    """Manually change the tracking status. Never sends, generates or analyzes anything.

    Updates updated_at only; created_at and sent_at are untouched.
    Raises ApplicationNotFoundError / StorageError.
    """
    user_id = resolve_user(user_id)
    code = parse_status(new_status)
    if code is None:
        logger.warning("Rejected an invalid application status")
        return ApplicationOutcome(ok=False, errors=["Please choose a valid status."])

    existing = _get_or_raise(application_id, user_id)
    if code == existing.status:
        return ApplicationOutcome(ok=True, changed=False, application=existing)

    if code == APPLICATION_STATUS_DRAFT and existing.was_sent:
        return ApplicationOutcome(
            ok=False, errors=["A sent application can't be moved back to Draft."]
        )
    if code == APPLICATION_STATUS_SENT and not existing.was_sent:
        return ApplicationOutcome(
            ok=False,
            errors=[
                "An application becomes Sent only when its email is sent from SmartApply. "
                "Use Send Application, or choose Follow-up, Interview, Selected or Rejected to track it."
            ],
        )

    sent_rule: bool | None = False if code == APPLICATION_STATUS_DRAFT else (
        True if code == APPLICATION_STATUS_SENT else None
    )
    changed = application_repository.set_status(user_id, application_id, code, utc_now_iso(), sent_rule)
    if not changed:
        _get_or_raise(application_id, user_id)  # raises if it was deleted in the meantime
        return ApplicationOutcome(
            ok=False,
            errors=["The status couldn't be changed because the application changed. Please reload and try again."],
        )

    logger.info("Application status changed to %s", code)
    return ApplicationOutcome(ok=True, changed=True, application=get_application(application_id, user_id))


# ------------------------------------------------------------------- delete


def delete_application(application_id: str, user_id: str | None = None) -> bool:
    """Delete one application and its saved analysis, email draft and sent record.

    Never deletes the profile or the resume. False if it didn't exist.
    """
    user_id = resolve_user(user_id)
    if not _valid_id(application_id):
        return False
    removed = application_repository.delete(user_id, application_id)
    if removed:
        logger.info("Application deleted")
    return removed


def delete_all_applications(user_id: str | None = None) -> int:
    """Delete every application (not the profile or resume). Returns how many were removed."""
    user_id = resolve_user(user_id)
    removed = application_repository.delete_all(user_id)
    logger.info("All applications deleted (%d)", removed)
    return removed


__all__ = [
    "status_label",  # re-exported for convenience
]
