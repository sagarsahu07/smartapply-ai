"""Input validation and normalization. No Streamlit, no storage.

These checks are also enforced by the services, so they hold even if a service is called
without the UI.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

MAX_NAME_LEN = 100
MAX_URL_LEN = 300
MAX_PHONE_LEN = 30
MAX_EDU_TEXT = 120
MAX_EDUCATION = 5
MAX_SKILLS = 50
MAX_SKILL_LEN = 50
MAX_ROLES = 20
MAX_ROLE_LEN = 60

# Domain labels: 1-63 characters, letters/digits/hyphens, never starting or ending with a hyphen (RFC 1035).
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'\-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"^[+(]?[0-9][0-9\s().\-]*$")
_GITHUB_USER_RE = re.compile(r"^@?[A-Za-z0-9](?:[A-Za-z0-9\-]{0,38})$")
_CONTROL_NO_NEWLINE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def collapse_ws(value: object) -> str:
    """Trim and collapse internal whitespace."""
    return " ".join(str(value or "").split())


def clean_multiline(value: object) -> str:
    """Normalize pasted multi-line text: unify newlines, drop control characters,
    trim line ends, and collapse runs of blank lines. Keeps paragraphs intact."""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = _CONTROL_NO_NEWLINE_RE.sub("", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def is_valid_email(value: str) -> bool:
    """A single, plain address. Whitespace around it is ignored; anything inside it is rejected."""
    email = (value or "").strip()
    if not email or len(email) > 254 or ".." in email or has_control_chars(email):
        return False
    if not _EMAIL_RE.fullmatch(email):
        return False
    local = email.rpartition("@")[0]
    return len(local) <= 64 and not local.startswith(".") and not local.endswith(".")


def validate_phone(value: str) -> str | None:
    """Return an error message, or None if OK. Empty is allowed."""
    phone = (value or "").strip()
    if not phone:
        return None
    digits = sum(ch.isdigit() for ch in phone)
    if len(phone) > MAX_PHONE_LEN or not _PHONE_RE.match(phone) or not 7 <= digits <= 15:
        return "Phone number doesn't look valid. Example: +91 98765 43210."
    return None


def normalize_url(
    value: str,
    label: str,
    allow_github_username: bool = False,
    max_len: int = MAX_URL_LEN,
) -> tuple[str, str | None]:
    """Return (normalized_url, error). Accepts links without https://. Only http/https allowed."""
    raw = (value or "").strip()
    if not raw:
        return "", None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return "", f"{label} link can't contain spaces or control characters."
    if allow_github_username and _GITHUB_USER_RE.match(raw):
        return f"https://github.com/{raw.lstrip('@')}", None

    candidate = raw if "://" in raw else f"https://{raw}"
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname
        _ = parsed.port  # raises ValueError for an invalid port
    except ValueError:
        return "", f"{label} link doesn't look valid."

    if parsed.scheme not in ("http", "https") or not host or "." not in host:
        return "", f"{label} link doesn't look valid. Example: https://example.com"
    if parsed.username or parsed.password:
        return "", f"{label} link can't contain a username or password."
    if len(candidate) > max_len:
        return "", f"{label} link is too long (max {max_len} characters)."
    return candidate, None


def clean_tags(items: list[str] | None, label: str, max_items: int, max_len: int) -> tuple[list[str], list[str]]:
    """Trim, de-duplicate (case-insensitive), and limit a list of tags."""
    cleaned: list[str] = []
    seen: set[str] = set()
    errors: list[str] = []
    for item in items or []:
        value = collapse_ws(item)
        if not value:
            continue
        if len(value) > max_len:
            errors.append(f"A {label.lower()} entry is too long (max {max_len} characters).")
            continue
        key = value.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(value)
    if len(cleaned) > max_items:
        errors.append(f"Please keep {label.lower()} to {max_items} items or fewer.")
    return cleaned, errors
