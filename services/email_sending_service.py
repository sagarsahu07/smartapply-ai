"""Email sending service: the single entry point for sending approved emails.

    UI -> email_sending_service -> email_draft_service.get_outgoing_email (saved email, from storage)
                                -> email_provider (SMTP)
                                -> send_repository.mark_sent (DRAFT -> SENT + snapshot, one transaction)

deliver_email() is the same attachment loading, sender details and SMTP provider for a message
that is already approved (a follow-up). It records nothing; the caller does.

Rules
- Sending happens only inside send_application() / deliver_email(), which the UI reaches only
  after an explicit "Confirm & Send" click. Loading, generating, editing and saving never send.
- The exact SAVED subject/body are sent. There is no AI call, no PDF parsing, no regeneration.
- The application becomes SENT only AFTER the mail server accepted the message.
- Attachments are re-validated to be real files inside the resume storage folder right before
  they are read (Phase 15).
- Credentials, email text and resume contents are never logged. This module must not import Streamlit.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from core.identity import resolve_user
from core.config import get_settings
from core.errors import ApplicationNotFoundError, EmailSendError, GmailReconnectRequired, SmartApplyError, StorageError
from core.logging_setup import get_logger
from core.models import APPLICATION_STATUS_DRAFT, Application, utc_now_iso
from core.send_models import SentEmailRecord
from db.send_repository import send_repository
from services import application_service, gmail_oauth_service, profile_service, resume_service
from services import email_draft_service as drafts
from services.email_provider import (
    NOT_CONFIGURED_MESSAGE,
    Attachment,
    GmailAPIEmailProvider,
    OutgoingMessage,
    SMTPEmailProvider,
    SmtpConfig,
    smtp_config_from_settings,
)
from services.validation import is_valid_email

logger = get_logger("email-send")

ALREADY_SENT_MESSAGE = "This application has already been sent."
IN_PROGRESS_MESSAGE = "This application is already being sent. Please wait a moment."
ATTACHMENT_MISSING_MESSAGE = (
    "Selected resume file could not be found. Please reselect the resume before sending."
)
UNRECORDED_MESSAGE = (
    "This email was already sent, but SmartApply couldn't save the Sent status. "
    "Do not send it again. Restart the app and check your mail account's Sent folder."
)
RECORD_FAILED_MESSAGE = (
    "Your email WAS sent, but SmartApply couldn't save the Sent status on this device. "
    "Do not send it again. Check your mail account's Sent folder."
)
SENDER_INVALID_MESSAGE = (
    "The sender address isn't a valid email address. Check SMTP_USERNAME or EMAIL_FROM in your .env file."
)
NOTHING_CONFIGURED_MESSAGE = (
    "Email sending isn't set up. Connect your Gmail account in Settings (recommended), "
    "or configure SMTP in your .env file."
)

# In-process guards (this is a local, single-process app).
_lock = threading.Lock()
_in_flight: set[str] = set()  # applications being sent right now
_unrecorded: set[str] = set()  # sent, but the SENT status could not be saved


# ------------------------------------------------------------------- types


@dataclass(frozen=True)
class SendReceipt:
    application_id: str
    recipient: str
    company: str
    job_role: str
    subject: str
    sent_at: str  # UTC ISO
    attachment_filename: str  # "" = no attachment


@dataclass(frozen=True)
class DeliveryReceipt:
    """Result of deliver_email(): the mail server accepted the message."""

    sender: str
    attachment_filename: str  # "" = no attachment
    sent_at: str  # UTC ISO


@dataclass(frozen=True)
class SendReadiness:
    """What the UI needs to decide whether sending is possible (read-only, no side effects)."""

    problems: list[str] = field(default_factory=list)
    configured: bool = False
    recipient: str = ""
    subject: str = ""
    sender: str = ""
    attachment_filename: str = ""  # "" = no attachment will be sent
    attachment_note: str = ""
    provider_label: str = ""  # "Gmail" or "SMTP": how the email will be sent

    @property
    def ready(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class EmailConnectionResult:
    ok: bool
    message: str


@dataclass
class _Check:
    application: Application
    problems: list[tuple[str, str]] = field(default_factory=list)  # (category, message)
    outgoing: drafts.OutgoingEmail | None = None
    backend: "Backend | None" = None
    sender_address: str = ""
    sender_name: str = ""
    reply_to: str = ""
    attachment_path: Path | None = None
    attachment_filename: str = ""
    attachment_note: str = ""

    def add(self, category: str, message: str) -> None:
        self.problems.append((category, message))

    @property
    def configured(self) -> bool:
        return not any(category in ("configuration", "reauth") for category, _ in self.problems)


# --------------------------------------------------------- sender backend


@dataclass(frozen=True)
class Backend:
    """How (and as whom) an email will be sent right now."""

    kind: str  # "gmail" | "smtp"
    label: str
    user_id: str
    sender_address: str = ""
    smtp: SmtpConfig | None = None
    problem: tuple[str, str] | None = None  # (category, message) when it can't be used


def _smtp_backend(user_id: str) -> Backend:
    settings = get_settings()
    try:
        config = smtp_config_from_settings(settings)
    except EmailSendError as exc:
        return Backend("smtp", "SMTP", user_id, problem=(exc.category, exc.user_message))
    if not is_valid_email(settings.sender_address):
        return Backend("smtp", "SMTP", user_id, smtp=config, problem=("configuration", SENDER_INVALID_MESSAGE))
    return Backend("smtp", "SMTP", user_id, sender_address=settings.sender_address, smtp=config)


def _gmail_backend(user_id: str, status: "gmail_oauth_service.GmailStatus") -> Backend:
    if status.connected:
        return Backend("gmail", "Gmail", user_id, sender_address=status.email)
    if status.state == "needs_reconnect":
        problem = ("reauth", GmailReconnectRequired.default_message)
    elif status.state == "not_connected":
        problem = ("configuration", gmail_oauth_service.NOT_CONNECTED_MESSAGE)
    else:
        problem = ("configuration", f"Gmail sign-in isn't set up. {status.problem}".strip())
    return Backend("gmail", "Gmail", user_id, problem=problem)


def resolve_backend(user_id: str | None = None, force: str | None = None) -> Backend:
    """Pick the sender for this user from EMAIL_PROVIDER (auto | gmail_oauth | smtp).

    auto (default): the user's connected Gmail account if there is one, otherwise SMTP if it is configured.
    `force` ("smtp" or "gmail_oauth") overrides the setting (used by the Settings test buttons).
    """
    user_id = resolve_user(user_id)
    mode = force or get_settings().email_provider
    if mode == "smtp":
        return _smtp_backend(user_id)
    status = gmail_oauth_service.get_status(user_id)
    if mode == "gmail_oauth" or status.connected:
        return _gmail_backend(user_id, status)

    smtp = _smtp_backend(user_id)
    if smtp.problem is None:
        return smtp
    if status.state in ("needs_reconnect", "not_connected"):
        return _gmail_backend(user_id, status)
    return Backend("gmail", "Gmail", user_id, problem=("configuration", NOTHING_CONFIGURED_MESSAGE))


def _make_provider(backend: Backend):
    if backend.kind == "gmail":
        return GmailAPIEmailProvider(backend.user_id)
    if backend.smtp is None:  # defensive: a usable SMTP backend always has a config
        raise EmailSendError(category="configuration")
    return SMTPEmailProvider(backend.smtp)


# ------------------------------------------------------------ shared helpers


def _sender_details(sender_address: str, user_id: str) -> tuple[str, str]:
    """(display name, Reply-To) from the candidate profile. Reply-To only if it differs from From."""
    profile = profile_service.try_get_candidate_profile(user_id)
    if profile is None:
        return "", ""
    reply_to = ""
    if (
        sender_address
        and is_valid_email(profile.email)
        and profile.email.lower() != sender_address.lower()
    ):
        reply_to = profile.email
    return profile.full_name, reply_to


def _attachment_name(name: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f\x7f"\\/<>:|?*]', "_", resume_service.clean_filename(name)).strip(" .")
    cleaned = cleaned or "resume"
    return cleaned if cleaned.lower().endswith(".pdf") else f"{cleaned}.pdf"


def _read_attachment(path: Path | None, filename: str) -> Attachment | None:
    """Read the stored resume PDF as-is (no parsing, no modification). None if no path.

    The path is re-validated here: it must resolve to a real file inside the resume storage
    folder, whoever the caller is.
    """
    if path is None:
        return None
    try:
        safe_path = resume_service.ensure_inside_storage(path)
    except SmartApplyError:
        logger.warning("An attachment path was rejected (outside the resume storage folder)")
        raise EmailSendError(ATTACHMENT_MISSING_MESSAGE, "attachment") from None
    try:
        if safe_path.stat().st_size > resume_service.MAX_RESUME_BYTES:
            raise EmailSendError(
                f"The resume is larger than {resume_service.MAX_RESUME_MB} MB. Please upload a smaller PDF.",
                "attachment",
            )
        data = safe_path.read_bytes()
    except OSError:
        raise EmailSendError(ATTACHMENT_MISSING_MESSAGE, "attachment") from None
    if not data.startswith(b"%PDF-"):
        raise EmailSendError(
            "The stored resume doesn't look like a valid PDF. Please upload your resume again.",
            "attachment",
        )
    return Attachment(filename=_attachment_name(filename), data=data)


def _load_attachment(check: _Check) -> Attachment | None:
    return _read_attachment(check.attachment_path, check.attachment_filename)


# ------------------------------------------------------------------- checks


def _check(application_id: str, user_id: str) -> _Check:
    """Collect everything that would block sending. Read-only: no email, no AI, no writes.

    Raises ApplicationNotFoundError / StorageError.
    """
    application = application_service.get_application(application_id, user_id)
    if application is None:
        raise ApplicationNotFoundError()
    check = _Check(application=application)

    if application.status != APPLICATION_STATUS_DRAFT:
        check.add("duplicate", ALREADY_SENT_MESSAGE)
        return check
    if application_id in _unrecorded:
        check.add("duplicate", UNRECORDED_MESSAGE)
        return check

    # --- sender: the user's connected Gmail account, or SMTP (see resolve_backend)
    check.backend = resolve_backend(user_id)
    if check.backend.problem is not None:
        check.add(*check.backend.problem)
    else:
        check.sender_address = check.backend.sender_address

    # --- the saved email (read from storage, never from session state)
    try:
        outgoing = drafts.get_outgoing_email(application_id, user_id)
    except ApplicationNotFoundError:
        raise
    except SmartApplyError as exc:
        check.add("validation", exc.user_message)
        return check
    check.outgoing = outgoing

    if not is_valid_email(outgoing.recipient):
        check.add(
            "validation",
            "The recipient email address is missing or invalid. Edit the application to fix it.",
        )
    _, _, text_errors = drafts.validate_email_text(outgoing.subject, outgoing.body)
    for error in text_errors:
        check.add("validation", error)

    # --- attachment: required if the application has a resume reference
    attachment = outgoing.attachment
    if attachment.exists and attachment.path is not None:
        check.attachment_path = attachment.path
        check.attachment_filename = attachment.filename
        check.attachment_note = attachment.note
    elif application.resume_id:
        check.add("attachment", ATTACHMENT_MISSING_MESSAGE)

    # --- sender details from the candidate profile (display name and Reply-To)
    check.sender_name, check.reply_to = _sender_details(check.sender_address, user_id)
    return check


def get_send_readiness(application_id: str, user_id: str | None = None) -> SendReadiness:
    """Can this application be sent right now, and why not? Never sends and never calls the LLM.

    Raises ApplicationNotFoundError / StorageError.
    """
    user_id = resolve_user(user_id)
    check = _check(application_id, user_id)
    outgoing = check.outgoing
    return SendReadiness(
        problems=[message for _, message in check.problems],
        configured=check.configured,
        recipient=outgoing.recipient if outgoing else "",
        subject=outgoing.subject if outgoing else "",
        sender=check.sender_address,
        attachment_filename=check.attachment_filename if check.attachment_path else "",
        attachment_note=check.attachment_note,
        provider_label=check.backend.label if check.backend else "",
    )


# ------------------------------------------------------------------ sending


def _record_sent(record: SentEmailRecord) -> None:
    """Save SENT + snapshot after a successful send (one retry). Never lets a recording failure
    look like a send failure."""
    for attempt in (1, 2):
        try:
            recorded = send_repository.mark_sent(record)
        except StorageError:
            if attempt == 1:
                time.sleep(0.3)
            continue
        if recorded:
            logger.info("Application status updated to SENT")
        else:
            logger.warning("Application was no longer a draft when the send was recorded")
        return

    with _lock:
        _unrecorded.add(record.application_id)
    logger.error("Email was sent but the SENT status could not be saved")
    raise EmailSendError(RECORD_FAILED_MESSAGE, "record")


def _note_failure(application_id: str, user_id: str, category: str) -> None:
    """Remember that a real send attempt failed, so Application History can say "Failed".

    Best effort: if storing it fails, the user still gets the send error itself.
    """
    try:
        send_repository.record_failure(application_id, user_id, category or "unknown", utc_now_iso())
    except StorageError:
        logger.warning("Could not record the failed send attempt")


def _send(application_id: str, user_id: str) -> SendReceipt:
    check = _check(application_id, user_id)
    if check.problems:
        category, message = check.problems[0]
        logger.warning("Email send blocked (%s)", category)
        raise EmailSendError(message, category)

    outgoing, backend = check.outgoing, check.backend
    if outgoing is None or backend is None or backend.problem is not None:  # defensive: can't happen without a problem being recorded
        raise EmailSendError(category="provider")

    attachment = _load_attachment(check)
    message = OutgoingMessage(
        sender_address=check.sender_address,
        recipient=outgoing.recipient,
        subject=outgoing.subject,  # exactly the saved subject
        body=outgoing.body,  # exactly the saved body
        sender_name=check.sender_name,
        reply_to=check.reply_to,
        attachment=attachment,
    )

    logger.info("Email send started (%s)", backend.kind)
    try:
        _make_provider(backend).send(message)
    except EmailSendError as exc:
        logger.error("Email send failed (%s)", exc.category)
        _note_failure(application_id, user_id, exc.category)
        raise
    except Exception as exc:  # noqa: BLE001 - never show a traceback to the user
        logger.error("Email send failed: %s", type(exc).__name__)
        _note_failure(application_id, user_id, "unknown")
        raise EmailSendError() from None
    logger.info("Email send succeeded")

    sent_at = utc_now_iso()
    attachment_name = attachment.filename if attachment else ""
    _record_sent(
        SentEmailRecord(
            application_id=application_id,
            user_id=user_id,
            recipient=outgoing.recipient,
            sender=check.sender_address,
            subject=outgoing.subject,
            body=outgoing.body,
            attachment_filename=attachment_name,
            sent_at=sent_at,
        )
    )
    return SendReceipt(
        application_id=application_id,
        recipient=outgoing.recipient,
        company=check.application.company_name,
        job_role=check.application.job_role,
        subject=outgoing.subject,
        sent_at=sent_at,
        attachment_filename=attachment_name,
    )


def send_application(application_id: str, user_id: str | None = None) -> SendReceipt:
    """Send the saved, approved email for this application.

    Call ONLY from an explicit user action (the "Confirm & Send" button).
    On success the application becomes SENT with a sent timestamp. On any failure it stays
    DRAFT and an EmailSendError with a friendly message is raised.
    """
    user_id = resolve_user(user_id)
    with _lock:
        if application_id in _in_flight:
            raise EmailSendError(IN_PROGRESS_MESSAGE, "duplicate")
        _in_flight.add(application_id)
    try:
        return _send(application_id, user_id)
    finally:
        with _lock:
            _in_flight.discard(application_id)


def deliver_email(
    *,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: Path | None = None,
    attachment_filename: str = "",
    user_id: str | None = None,
) -> DeliveryReceipt:
    """Send an already-approved message through the same SMTP provider (used by follow-ups).

    Call ONLY from an explicit "Confirm & Send" click. This function records nothing and has no
    duplicate guard: the caller must hold its own in-flight guard and record the result.
    An attachment must be a real file inside the resume storage folder.
    Raises EmailSendError with a friendly message on any failure.
    """
    user_id = resolve_user(user_id)
    recipient = (recipient or "").strip()
    if not is_valid_email(recipient):
        raise EmailSendError(
            "The recipient email address is missing or invalid. Edit the application to fix it.",
            "validation",
        )
    clean_subject, clean_body, errors = drafts.validate_email_text(subject, body)
    if errors:
        raise EmailSendError(errors[0], "validation")

    backend = resolve_backend(user_id)
    if backend.problem is not None:
        raise EmailSendError(backend.problem[1], backend.problem[0])
    sender_address = backend.sender_address

    attachment = _read_attachment(attachment_path, attachment_filename)
    sender_name, reply_to = _sender_details(sender_address, user_id)
    message = OutgoingMessage(
        sender_address=sender_address,
        recipient=recipient,
        subject=clean_subject,
        body=clean_body,
        sender_name=sender_name,
        reply_to=reply_to,
        attachment=attachment,
    )

    logger.info("Email send started (%s)", backend.kind)
    try:
        _make_provider(backend).send(message)
    except EmailSendError as exc:
        logger.error("Email send failed (%s)", exc.category)
        raise
    except Exception as exc:  # noqa: BLE001 - never show a traceback to the user
        logger.error("Email send failed: %s", type(exc).__name__)
        raise EmailSendError() from None
    logger.info("Email send succeeded")
    return DeliveryReceipt(
        sender=sender_address,
        attachment_filename=attachment.filename if attachment else "",
        sent_at=utc_now_iso(),
    )


# --------------------------------------------------------------- read helpers


def get_sent_record(application_id: str) -> SentEmailRecord | None:
    """The snapshot of what was sent (None if this application was never sent)."""
    return send_repository.get(application_id)


def check_email_connection(user_id: str | None = None, force: str | None = None) -> EmailConnectionResult:
    """Connect and sign in to the chosen sender WITHOUT sending anything. Never raises.

    `force` ("smtp" or "gmail_oauth") tests that sender specifically; otherwise the one that would be used.
    """
    user_id = resolve_user(user_id)
    try:
        backend = resolve_backend(user_id, force)
        if backend.problem is not None:
            return EmailConnectionResult(False, backend.problem[1])
        _make_provider(backend).check_connection()
    except SmartApplyError as exc:
        return EmailConnectionResult(False, exc.user_message)
    except Exception as exc:  # noqa: BLE001
        logger.error("Email connection test failed: %s", type(exc).__name__)
        return EmailConnectionResult(False, EmailSendError.default_message)
    if backend.kind == "gmail":
        return EmailConnectionResult(True, f"Gmail works for {backend.sender_address}. No email was sent.")
    return EmailConnectionResult(True, "Connected and signed in to the mail server. No email was sent.")


__all__ = [
    "ATTACHMENT_MISSING_MESSAGE",
    "NOT_CONFIGURED_MESSAGE",
    "SENDER_INVALID_MESSAGE",
    "DeliveryReceipt",
    "EmailConnectionResult",
    "SendReadiness",
    "SendReceipt",
    "Backend",
    "check_email_connection",
    "deliver_email",
    "get_send_readiness",
    "get_sent_record",
    "resolve_backend",
    "send_application",
]
