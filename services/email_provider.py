"""Email providers: build the MIME message and deliver it.

EmailProvider is the replaceable part. Today there is one implementation,
SMTPEmailProvider (works with Gmail: smtp.gmail.com, port 587, STARTTLS).
A Gmail API / Outlook provider could be added later without touching the
sending service or the UI.

Security
- Credentials come from Settings (.env) and are never logged or shown.
- TLS is on by default. Remote servers without TLS are refused; plain text is
  only allowed for a local test server (localhost).
- Server error text is never passed to the user: errors are mapped to safe messages.
- The email body and recipients are never logged.
- Every header value (subject, names, addresses, attachment name) is checked for control
  characters, and every address is re-validated, so a header can't be injected.

This module must not import Streamlit.
"""

from __future__ import annotations

import base64
import email.errors
import smtplib
import socket
import ssl
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Iterator, Protocol

from core.config import Settings
from core.errors import EmailSendError, GmailReconnectRequired
from core.logging_setup import get_logger
from services.validation import has_control_chars, is_valid_email

logger = get_logger("email-provider")

NOT_CONFIGURED_MESSAGE = "Email sending is not configured. Please configure SMTP settings."

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_IMPLICIT_SSL_PORT = 465


# ------------------------------------------------------------------- types


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    use_tls: bool = True
    timeout: int = 25


@dataclass(frozen=True)
class Attachment:
    filename: str
    data: bytes = field(repr=False)
    maintype: str = "application"
    subtype: str = "pdf"


@dataclass(frozen=True)
class OutgoingMessage:
    sender_address: str
    recipient: str
    subject: str
    body: str
    sender_name: str = ""
    reply_to: str = ""
    attachment: Attachment | None = None


class EmailProvider(Protocol):
    name: str

    def send(self, message: OutgoingMessage) -> None:
        """Deliver the message or raise EmailSendError."""
        ...

    def check_connection(self) -> None:
        """Connect and sign in (sends nothing) or raise EmailSendError."""
        ...


# ------------------------------------------------------------------ config


def smtp_config_from_settings(settings: Settings) -> SmtpConfig:
    """Validate the email settings and return the SMTP config. Raises EmailSendError(configuration)."""
    if settings.email_missing:
        raise EmailSendError(NOT_CONFIGURED_MESSAGE, "configuration")

    host = settings.smtp_host.strip()
    if (
        not settings.smtp_use_tls
        and settings.smtp_port != _IMPLICIT_SSL_PORT
        and host.lower() not in _LOCAL_HOSTS
    ):
        raise EmailSendError(
            "SMTP_USE_TLS must be true for remote mail servers, so your password is never sent "
            "unencrypted. Set SMTP_USE_TLS=true in your .env file.",
            "configuration",
        )
    return SmtpConfig(
        host=host,
        port=settings.smtp_port,
        username=settings.smtp_username,
        password=settings.smtp_password,
        use_tls=settings.smtp_use_tls,
        timeout=settings.smtp_timeout_seconds,
    )


# ------------------------------------------------------------------- MIME


def _header_safe(value: str, label: str) -> None:
    if has_control_chars(value):
        raise EmailSendError(
            f"The {label} contains characters that aren't allowed in an email header.", "validation"
        )


def _check_message(message: OutgoingMessage) -> None:
    """Reject anything that could inject a header or send to an unexpected address."""
    _header_safe(message.subject, "subject")
    _header_safe(message.sender_name, "sender name")
    for address, label in (
        (message.sender_address, "sender address"),
        (message.recipient, "recipient address"),
    ):
        if not is_valid_email(address) or address != address.strip():
            raise EmailSendError(f"The {label} isn't a valid email address.", "validation")
    if message.reply_to and (not is_valid_email(message.reply_to) or message.reply_to != message.reply_to.strip()):
        raise EmailSendError("The reply-to address isn't a valid email address.", "validation")
    if message.attachment is not None:
        _header_safe(message.attachment.filename, "attachment name")


def build_mime_message(message: OutgoingMessage) -> EmailMessage:
    """Build the email with the standard MIME API. The body is used exactly as given."""
    _check_message(message)
    try:
        msg = EmailMessage()
        msg["From"] = Address(display_name=message.sender_name, addr_spec=message.sender_address)
        msg["To"] = Address(addr_spec=message.recipient)
        if message.reply_to:
            msg["Reply-To"] = Address(addr_spec=message.reply_to)
        msg["Subject"] = message.subject
        msg["Date"] = formatdate(usegmt=True)
        msg["Message-ID"] = make_msgid(domain=message.sender_address.rpartition("@")[2] or None)
        msg.set_content(message.body)
        attachment = message.attachment
        if attachment is not None:
            msg.add_attachment(
                attachment.data,
                maintype=attachment.maintype,
                subtype=attachment.subtype,
                filename=attachment.filename,
            )
    except (ValueError, TypeError, email.errors.MessageError):
        logger.error("Could not build the email message")
        raise EmailSendError(
            "The email could not be prepared. Check the subject, recipient and sender address.",
            "validation",
        ) from None
    return msg


# -------------------------------------------------------------------- SMTP


def _translate(exc: BaseException) -> EmailSendError:
    """Map any SMTP/network exception to a safe, friendly error. Server text is never exposed."""
    code = getattr(exc, "smtp_code", None)
    logger.error("SMTP operation failed: %s%s", type(exc).__name__, f" ({code})" if code else "")

    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return EmailSendError(
            "The mail server didn't accept your username or password. For Gmail, turn on 2-Step "
            "Verification and use an App Password as SMTP_PASSWORD.",
            "authentication",
        )
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return EmailSendError(
            "The mail server rejected the recipient address. Check the recruiter's email address.",
            "rejected",
        )
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return EmailSendError(
            "The mail server rejected the sender address. Check SMTP_USERNAME / EMAIL_FROM "
            "(many providers only allow your own address).",
            "rejected",
        )
    if isinstance(exc, smtplib.SMTPNotSupportedError):
        return EmailSendError(
            "The mail server doesn't support the required security or sign-in method. "
            "Check SMTP_PORT and SMTP_USE_TLS.",
            "tls",
        )
    if isinstance(exc, ssl.SSLError):
        return EmailSendError(
            "A secure (TLS) connection to the mail server couldn't be established. Check SMTP_PORT "
            "(587 for STARTTLS, 465 for SSL) and your network or antivirus settings.",
            "tls",
        )
    if isinstance(exc, (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected)):
        return EmailSendError(
            "Could not connect to the mail server. Check SMTP_HOST, SMTP_PORT and your internet connection.",
            "connection",
        )
    if isinstance(exc, smtplib.SMTPResponseException):
        return EmailSendError("The mail server rejected the message. Please try again later.", "rejected")
    if isinstance(exc, smtplib.SMTPException):
        return EmailSendError(category="provider")
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return EmailSendError(
            "The mail server took too long to respond. Check your connection and try again.",
            "connection",
        )
    if isinstance(exc, socket.gaierror):
        return EmailSendError(
            "Could not find the mail server. Check SMTP_HOST and your internet connection.",
            "connection",
        )
    if isinstance(exc, OSError):
        return EmailSendError(
            "Could not reach the mail server. Check SMTP_HOST, SMTP_PORT and your internet connection.",
            "connection",
        )
    return EmailSendError(category="provider")


class SMTPEmailProvider:
    """Sends through any SMTP server (Gmail included) with STARTTLS or implicit SSL."""

    name = "SMTP"

    def __init__(self, config: SmtpConfig) -> None:
        self._config = config

    def _connect(self) -> smtplib.SMTP:
        cfg = self._config
        context = ssl.create_default_context()
        if cfg.port == _IMPLICIT_SSL_PORT:
            return smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=cfg.timeout, context=context)

        server = smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout)
        try:
            server.ehlo()
            if cfg.use_tls:
                server.starttls(context=context)
                server.ehlo()
        except BaseException:
            server.close()
            raise
        return server

    @contextmanager
    def _session(self) -> Iterator[smtplib.SMTP]:
        """A signed-in connection that is always closed, with errors mapped to EmailSendError."""
        try:
            with self._connect() as server:  # QUIT + close on exit, even after an error
                server.login(self._config.username, self._config.password)
                yield server
        except EmailSendError:
            raise
        except Exception as exc:  # noqa: BLE001 - everything is translated to a safe message
            raise _translate(exc) from None

    def send(self, message: OutgoingMessage) -> None:
        msg = build_mime_message(message)
        with self._session() as server:
            refused = server.send_message(
                msg, from_addr=message.sender_address, to_addrs=[message.recipient]
            )
        if refused:  # the only recipient was refused
            logger.error("SMTP server refused the recipient")
            raise EmailSendError(
                "The mail server rejected the recipient address. Check the recruiter's email address.",
                "rejected",
            )

    def check_connection(self) -> None:
        with self._session():
            pass


# ------------------------------------------------------------- Gmail API (OAuth)

_GMAIL_LIMIT_REASONS = {
    "rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "quotaExceeded", "RESOURCE_EXHAUSTED",
}
_GMAIL_DISABLED_REASONS = {"accessNotConfigured", "SERVICE_DISABLED"}
GMAIL_LIMIT_MESSAGE = "Gmail's sending limit was reached. Please try again later."


def _gmail_reasons(body: dict) -> set[str]:
    """Machine-readable reason codes from a Gmail error reply (never its free-text message)."""
    error = body.get("error")
    reasons: set[str] = set()
    if isinstance(error, dict):
        for item in error.get("errors") or []:
            if isinstance(item, dict) and isinstance(item.get("reason"), str):
                reasons.add(item["reason"])
        if isinstance(error.get("status"), str):
            reasons.add(error["status"])
    return reasons


class GmailAPIEmailProvider:
    """Sends through the Gmail API as the user's OWN connected Gmail account (OAuth, scope gmail.send).

    The message is built by the same build_mime_message() as SMTP, so recipient, header and attachment
    checks are identical. Success means Gmail answered 200 with a message id. No password is involved and
    nothing here logs tokens, bodies or Google's replies.
    """

    name = "Gmail API"

    def __init__(self, user_id: str) -> None:
        self._user_id = user_id

    @staticmethod
    def _gmail():
        from services import gmail_oauth_service  # lazy: SMTP-only installs never need it

        return gmail_oauth_service

    def send(self, message: OutgoingMessage) -> None:
        g = self._gmail()
        msg = build_mime_message(message)  # validates addresses and header values

        connected = g.connected_email(self._user_id)
        if not connected:
            raise EmailSendError(g.NOT_CONNECTED_MESSAGE, "configuration")
        if message.sender_address.strip().lower() != connected.lower():
            raise EmailSendError("The email can only be sent from your connected Gmail account.", "validation")

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        for attempt in (1, 2):
            token = g.get_access_token(self._user_id, force=attempt == 2)  # attempt 2: after a 401, refresh first
            try:
                response = g.transport.post_json(g.SEND_URL, {"Authorization": f"Bearer {token}"}, {"raw": raw})
            except g.TransportError as exc:
                raise self._network_error(exc.kind) from None
            message_id = response.body.get("id")
            if response.status == 200 and isinstance(message_id, str) and message_id:
                return  # Gmail accepted the message
            if response.status == 401 and attempt == 1:
                continue
            raise self._translate(response.status, response.body)

    def check_connection(self) -> None:
        """Refresh the access token (sends nothing). Raises if Google no longer accepts the connection."""
        self._gmail().get_access_token(self._user_id, force=True)

    @staticmethod
    def _network_error(kind: str) -> EmailSendError:
        if kind == "timeout":
            return EmailSendError(
                "The request to Gmail timed out, so the email may or may not have been sent. "
                "Check your Gmail Sent folder before trying again.",
                "connection",
            )
        return EmailSendError("Could not reach Gmail. Check your internet connection.", "connection")

    def _translate(self, status: int, body: dict) -> EmailSendError:
        reasons = _gmail_reasons(body)
        logger.error("Gmail API send failed (http %s)", status)
        if status == 401:
            return self._gmail().reconnect_required(self._user_id)
        if status == 403:
            if reasons & _GMAIL_DISABLED_REASONS:
                return EmailSendError(
                    "The Gmail API isn't enabled for your Google Cloud project. Enable it in the Google Cloud Console.",
                    "configuration",
                )
            if reasons & _GMAIL_LIMIT_REASONS:
                return EmailSendError(GMAIL_LIMIT_MESSAGE, "rejected")
            return self._gmail().reconnect_required(self._user_id)  # permission missing or withdrawn
        if status == 429:
            return EmailSendError(GMAIL_LIMIT_MESSAGE, "rejected")
        if status == 400:
            return EmailSendError(
                "Gmail rejected the message. Check the recipient address and the email content.", "rejected"
            )
        if status >= 500:
            return EmailSendError("Gmail is having problems right now. Please try again later.", "provider")
        return EmailSendError(category="provider")
