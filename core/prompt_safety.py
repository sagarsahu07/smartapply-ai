"""Helpers for handling untrusted text safely.

1. sanitize_untrusted / fence: resumes, job descriptions and user notes are DATA. They are cleaned
   (control and invisible characters removed, look-alike prompt tags neutralized) and placed inside
   a named fence so they can't close the fence and start giving instructions.
2. redact: removes configured secrets (and key-shaped text) from any string, used by logging.
3. contains_secret / leaks_internal_text: checks applied to AI output.

This reduces prompt-injection risk. It cannot eliminate it, so AI output is also verified
against the candidate's own data (see services/email_guard.py and the resume/job grounding).
No Streamlit and no storage here.
"""

from __future__ import annotations

import re

from core.config import get_settings

MIN_SECRET_LEN = 6

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INVISIBLE_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_FENCE_TAG_RE = re.compile(
    r"<\s*/?\s*(?:resume|job_description|facts|previous_draft|system|assistant|human|user|instructions?)\b[^>]{0,80}>",
    re.IGNORECASE,
)
_KEY_RE = re.compile(r"gsk_[A-Za-z0-9]{10,}")
# Google credentials: access tokens (ya29.), refresh tokens (1//), client secrets (GOCSPX-), JWT ID tokens.
_GOOGLE_RE = re.compile(
    r"ya29\.[A-Za-z0-9_\-]{10,}|1//[A-Za-z0-9_\-]{10,}|GOCSPX-[A-Za-z0-9_\-]{8,}"
    r"|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/\-]{8,}=*")
_URLPARAM_RE = re.compile(
    r"(?i)([?&](?:code|state|access_token|refresh_token|id_token|code_verifier|client_secret)=)[^&\s]+"
)
_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_-]?key|password|passwd|authorization|token|secret|access_token|refresh_token|id_token"
    r"|client_secret|code_verifier|token_encryption_key)[\"']?\s*[=:]\s*[\"']?[^\s\"',}]+"
)
_CONFIG_NAME_RE = re.compile(
    r"\b(?:GROQ_API_KEY|SMTP_PASSWORD|SMTP_USERNAME|GOOGLE_CLIENT_SECRET|TOKEN_ENCRYPTION_KEY)\b"
)

# Wording that only appears in this app's own prompts. A real email never contains it.
_INTERNAL_MARKERS = (
    "candidate facts",
    "job facts",
    "follow-up facts",
    "fact rules",
    "writing rules",
    "resume_attached",
    "not found in candidate data",
    "style guide",
)


def configured_secrets() -> list[str]:
    """The secret values currently configured (never returned to the UI, only used for matching)."""
    settings = get_settings()
    encryption_keys = [part.strip() for part in settings.token_encryption_key.split(",")]
    return [
        value
        for value in (settings.groq_api_key, settings.smtp_password, settings.google_client_secret, *encryption_keys)
        if value and len(value) >= MIN_SECRET_LEN
    ]


def redact(text: object) -> str:
    """Replace configured secrets and key-shaped text with placeholders."""
    result = str(text)
    for secret in configured_secrets():
        result = result.replace(secret, "[REDACTED]")
    result = _KEY_RE.sub("[REDACTED_KEY]", result)
    result = _GOOGLE_RE.sub("[REDACTED_TOKEN]", result)
    result = _BEARER_RE.sub(r"\1 [REDACTED]", result)
    result = _URLPARAM_RE.sub(r"\1[REDACTED]", result)
    return _ASSIGN_RE.sub(r"\1=[REDACTED]", result)


def sanitize_untrusted(text: object, max_chars: int | None = None) -> str:
    """Remove control / invisible characters and neutralize look-alike prompt tags."""
    cleaned = _CONTROL_RE.sub("", str(text or ""))
    cleaned = _INVISIBLE_RE.sub("", cleaned)
    cleaned = _FENCE_TAG_RE.sub("[removed]", cleaned)
    if max_chars is not None:
        cleaned = cleaned[:max_chars]
    return cleaned


def fence(text: object, tag: str, max_chars: int | None = None) -> str:
    """Wrap untrusted text in <tag> ... </tag> after sanitizing it."""
    return f"<{tag}>\n{sanitize_untrusted(text, max_chars)}\n</{tag}>"


def contains_secret(text: str) -> bool:
    """True if AI output contains a secret, a key-shaped string, or a configuration variable name."""
    if _KEY_RE.search(text) or _GOOGLE_RE.search(text) or _CONFIG_NAME_RE.search(text):
        return True
    return any(secret in text for secret in configured_secrets())


def leaks_internal_text(text: str) -> bool:
    """True if AI output repeats wording from this app's own prompts."""
    lowered = text.lower()
    return any(marker in lowered for marker in _INTERNAL_MARKERS)
