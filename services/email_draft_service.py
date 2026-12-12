"""Email draft service: validate, save edits, and expose the final email for sending.

    UI -> email_draft_service -> email_repository (the same row Phase 7 writes)
                              -> application_service / resume_service (recipient, attachment)

Rules
- Editing and saving never call the LLM and never send anything.
- Only DRAFT applications can be edited. A sent application keeps its email as it was sent.
- The recipient always comes from Application.recruiter_email, never from edited text.
- The attachment is the resume stored on the application (application.resume_id), never the
  current primary resume (Phase 13).
- Email text is never logged. This module must not import Streamlit.

get_outgoing_email(application_id) is used by email_sending_service (Phase 9): it reads only
persistent data (no Streamlit session state) and reports anything that blocks sending.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from core.identity import resolve_user
from core.email_models import GeneratedEmail
from core.errors import ApplicationNotFoundError, SmartApplyError
from core.logging_setup import get_logger
from core.models import APPLICATION_STATUS_DRAFT, Application, status_label, utc_now_iso
from db.email_repository import email_repository
from services import application_service, resume_service
from services.validation import clean_multiline, collapse_ws, is_valid_email

logger = get_logger("email-draft")

MAX_SUBJECT_LEN = 150
MAX_BODY_CHARS = 8_000

NO_EMAIL_MESSAGE = "No application email has been generated yet."
ATTACHMENT_UNAVAILABLE_MESSAGE = (
    "Resume attachment is unavailable. Please upload/select a resume before sending."
)
NO_RESUME_NOTE = (
    "No resume is attached to this application, so it will be sent without an attachment. "
    "Edit the application to choose a resume."
)
ARCHIVED_NOTE = "This resume is archived. It is still attached because this application uses it."
ALREADY_SENT_EDIT_MESSAGE = "This application has already been sent, so its email can no longer be edited."


@dataclass(frozen=True)
class AttachmentInfo:
    filename: str
    exists: bool
    size_bytes: int = 0
    path: Path | None = None  # absolute path of the stored file; None if unavailable
    note: str = ""  # user-facing explanation when something is off


@dataclass(frozen=True)
class EmailEditOutcome:
    ok: bool
    changed: bool = False
    email: GeneratedEmail | None = None
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OutgoingEmail:
    """Everything needed to send the approved email."""

    application_id: str
    recipient: str
    subject: str
    body: str
    attachment: AttachmentInfo
    email_style: str
    status: str  # application status code, e.g. "DRAFT"
    status_label: str
    manually_edited: bool
    generated_at: str
    updated_at: str
    problems: list[str] = field(default_factory=list)  # anything that blocks sending

    @property
    def ready(self) -> bool:
        return not self.problems


# ------------------------------------------------------------ normalization


def normalize_subject(value: object) -> str:
    """Single line, trimmed, inner whitespace collapsed (also prevents header injection)."""
    return collapse_ws(value)


def normalize_body(value: object) -> str:
    """Keeps paragraphs and line breaks; removes control characters and trailing spaces."""
    return clean_multiline(value)


def validate_email_text(subject: object, body: object) -> tuple[str, str, list[str]]:
    """Returns (clean_subject, clean_body, errors)."""
    errors: list[str] = []
    clean_subject = normalize_subject(subject)
    clean_body = normalize_body(body)

    if not clean_subject:
        errors.append("Subject is required.")
    elif len(clean_subject) > MAX_SUBJECT_LEN:
        errors.append(
            f"Subject must be {MAX_SUBJECT_LEN} characters or fewer (it is {len(clean_subject)})."
        )

    if not clean_body:
        errors.append("Email body is required.")
    elif len(clean_body) > MAX_BODY_CHARS:
        errors.append(
            f"The email body is too long ({len(clean_body):,} characters). "
            f"The limit is {MAX_BODY_CHARS:,}. Please shorten it."
        )
    return clean_subject, clean_body, errors


def is_dirty(saved: GeneratedEmail, subject: object, body: object) -> bool:
    """True if the editor text differs (after normalization) from the saved email."""
    return normalize_subject(subject) != normalize_subject(saved.subject) or normalize_body(
        body
    ) != normalize_body(saved.body)


# --------------------------------------------------------------- attachment


def get_attachment(application: Application, user_id: str | None = None) -> AttachmentInfo:
    """The resume stored on THIS application (archived ones included). Never the current primary.

    No resume chosen -> exists=False with an explanatory note (nothing will be attached).
    Never raises for a missing file; may raise StorageError.
    """
    user_id = resolve_user(user_id)
    if not application.resume_id:
        return AttachmentInfo(filename="", exists=False, note=NO_RESUME_NOTE)

    record = resume_service.get_resume(application.resume_id, user_id)
    if record is None:
        return AttachmentInfo(
            filename=application.resume_filename,
            exists=False,
            note=ATTACHMENT_UNAVAILABLE_MESSAGE,
        )

    exists = resume_service.resume_file_exists(record)
    path: Path | None = None
    if exists:
        try:
            path = resume_service.get_resume_path(record)
        except SmartApplyError:
            exists = False

    if not exists:
        note = ATTACHMENT_UNAVAILABLE_MESSAGE
    elif not record.is_active:
        note = ARCHIVED_NOTE
    else:
        note = ""
    return AttachmentInfo(
        filename=record.original_filename,
        exists=exists,
        size_bytes=record.size_bytes,
        path=path,
        note=note,
    )


# ------------------------------------------------------------------- saving


def save_email_edits(
    application_id: str, subject: str, body: str, user_id: str | None = None
) -> EmailEditOutcome:
    """Validate and save the user's edits to the existing draft (same row, no duplicates).

    Raises ApplicationNotFoundError / SmartApplyError / StorageError. Never calls the LLM.
    """
    user_id = resolve_user(user_id)
    application = application_service.get_application(application_id, user_id)
    if application is None:
        raise ApplicationNotFoundError()
    if application.status != APPLICATION_STATUS_DRAFT:
        raise SmartApplyError(ALREADY_SENT_EDIT_MESSAGE)

    saved = email_repository.get(application_id)
    if saved is None:
        raise SmartApplyError(f"{NO_EMAIL_MESSAGE} Generate one first.")

    clean_subject, clean_body, errors = validate_email_text(subject, body)
    if errors:
        return EmailEditOutcome(ok=False, errors=errors)

    if clean_subject == normalize_subject(saved.subject) and clean_body == normalize_body(saved.body):
        return EmailEditOutcome(ok=True, changed=False, email=saved)

    updated = replace(
        saved,
        subject=clean_subject,
        body=clean_body,
        recipient=application.recruiter_email,  # the application is the authority
        updated_at=utc_now_iso(),
        manually_edited=True,
    )
    email_repository.save(application_id, user_id, updated)
    logger.info("Email draft edited")
    return EmailEditOutcome(ok=True, changed=True, email=updated)


# --------------------------------------------------------- final email (sending)


def get_outgoing_email(application_id: str, user_id: str | None = None) -> OutgoingEmail:
    """The saved, final email plus the application's resume attachment, read from storage only.

    Raises ApplicationNotFoundError if the application is gone and SmartApplyError if no
    email exists. Anything that would block sending is listed in `problems`.
    """
    user_id = resolve_user(user_id)
    application = application_service.get_application(application_id, user_id)
    if application is None:
        raise ApplicationNotFoundError()

    saved = email_repository.get(application_id)
    if saved is None:
        raise SmartApplyError(f"{NO_EMAIL_MESSAGE} Generate one first.")

    problems: list[str] = []

    recipient = application.recruiter_email.strip()
    if not is_valid_email(recipient):
        problems.append("The recipient email address is missing or invalid.")

    subject, body, errors = validate_email_text(saved.subject, saved.body)
    problems.extend(errors)

    try:
        attachment = get_attachment(application, user_id)
    except SmartApplyError as exc:
        attachment = AttachmentInfo(filename="", exists=False, note=exc.user_message)
    if application.resume_id and not attachment.exists:  # a resume was chosen, so it must be available
        problems.append(attachment.note or ATTACHMENT_UNAVAILABLE_MESSAGE)

    return OutgoingEmail(
        application_id=application.id,
        recipient=recipient,
        subject=subject,
        body=body,
        attachment=attachment,
        email_style=saved.email_style,
        status=application.status,
        status_label=status_label(application.status),
        manually_edited=saved.manually_edited,
        generated_at=saved.generated_at,
        updated_at=saved.updated_at,
        problems=problems,
    )
