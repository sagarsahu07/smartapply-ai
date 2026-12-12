"""Application-specific errors.

Each error carries a `user_message` that is safe to show in the UI:
it never contains API keys, passwords, or raw provider responses.
"""

from __future__ import annotations


class SmartApplyError(Exception):
    """Base class for errors with a user-friendly message."""

    default_message = "Something went wrong. Please try again."

    def __init__(self, user_message: str | None = None) -> None:
        self.user_message = user_message or self.default_message
        super().__init__(self.user_message)


class ConfigError(SmartApplyError):
    """Missing or invalid configuration (e.g. missing environment variable)."""

    default_message = "The application is not configured correctly. Check your .env file."


class LLMInitError(SmartApplyError):
    """The LLM client could not be created."""

    default_message = "Could not initialize the AI model. Check your Groq settings."


class LLMRequestError(SmartApplyError):
    """A request to the LLM failed (network, auth, rate limit, timeout...)."""

    default_message = "The AI service did not respond. Please try again."


class StorageError(SmartApplyError):
    """Local database or file storage failed."""

    default_message = (
        "Could not save or read your data on this device. "
        "Check disk space and folder permissions, then try again."
    )


class ResumeFileError(SmartApplyError):
    """The resume file is invalid or unusable."""

    default_message = "That resume file can't be used."


class ApplicationNotFoundError(SmartApplyError):
    """The requested application does not exist (e.g. it was deleted)."""

    default_message = "This application no longer exists. It may have been deleted."


class EmailSendError(SmartApplyError):
    """An email could not be sent (or its result could not be recorded).

    `category` says what kind of problem it was, for logging and the UI:
    configuration | validation | attachment | connection | authentication |
    tls | rejected | duplicate | record | provider
    The user message never contains credentials or raw server responses.
    """

    default_message = "Email could not be sent. Please check your email configuration and try again."

    def __init__(self, user_message: str | None = None, category: str = "provider") -> None:
        super().__init__(user_message)
        self.category = category


class OAuthError(SmartApplyError):
    """Connecting a Google account failed (bad state, denied consent, token exchange ...).

    Messages are fixed, safe texts. They never contain tokens, codes or provider responses.
    """

    default_message = "Connecting your Google account failed. Please try again."


class GmailReconnectRequired(EmailSendError):
    """Gmail can't be used until the user connects it again (revoked, expired or unreadable credentials)."""

    default_message = "Your Gmail connection expired or was revoked. Open Settings and reconnect Gmail."

    def __init__(self, user_message: str | None = None) -> None:
        super().__init__(user_message, "reauth")


def to_user_message(exc: BaseException) -> str:
    """Return a message that is safe to display for any exception."""
    if isinstance(exc, SmartApplyError):
        return exc.user_message
    return SmartApplyError.default_message
