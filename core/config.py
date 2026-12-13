"""Central configuration.

All secrets come from environment variables (loaded from .env).
Nothing in this module should ever be displayed in the UI or logged.
Numeric settings are clamped to sensible ranges, so a typo in .env can't cause hangs.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env from the project root. Real environment variables take precedence.
load_dotenv(BASE_DIR / ".env", override=False)

DATA_DIR = BASE_DIR / "data"
RESUME_DIR = DATA_DIR / "resumes"
DB_PATH = DATA_DIR / "smartapply.db"
LOG_DIR = BASE_DIR / "logs"

APP_NAME = "SmartApply AI"
APP_TAGLINE = "Your AI-powered job application assistant."

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_REDIRECT_URI = "https://smartapply-ai.streamlit.app/generate-and-send"
EMAIL_PROVIDERS = ("auto", "gmail_oauth", "smtp")

STALE_TEMP_SECONDS = 3600  # temporary upload files older than this are removed at startup


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _first_env(*names: str) -> str:
    """First non-empty environment variable among `names` (lets old names keep working)."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


def _provider_choice(raw: str) -> str:
    value = raw.strip().lower().replace("-", "_")
    return value if value in EMAIL_PROVIDERS else "auto"


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


@dataclass(frozen=True)
class Settings:
    """Application settings. Secret fields are hidden from repr()."""

    groq_api_key: str = field(default="", repr=False)
    groq_model: str = DEFAULT_GROQ_MODEL
    llm_timeout_seconds: int = 30
    llm_max_retries: int = 2

    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = field(default="", repr=False)
    smtp_use_tls: bool = True
    smtp_timeout_seconds: int = 25
    email_from: str = ""

    # Gmail OAuth (Google "Web application" client). Secrets are hidden from repr().
    google_client_id: str = ""
    google_client_secret: str = field(default="", repr=False)
    google_redirect_uri: str = DEFAULT_REDIRECT_URI
    token_encryption_key: str = field(default="", repr=False)  # Fernet key(s), comma-separated for rotation
    email_provider: str = "auto"  # auto | gmail_oauth | smtp

    log_level: str = "INFO"

    @property
    def gmail_oauth_missing(self) -> tuple[str, ...]:
        """Names of required Gmail OAuth settings that are missing (never their values)."""
        missing: list[str] = []
        if not self.google_client_id:
            missing.append("GOOGLE_CLIENT_ID")
        if not self.google_client_secret:
            missing.append("GOOGLE_CLIENT_SECRET")
        if not self.token_encryption_key:
            missing.append("TOKEN_ENCRYPTION_KEY")
        return tuple(missing)

    @property
    def gmail_oauth_configured(self) -> bool:
        return not self.gmail_oauth_missing

    @property
    def groq_configured(self) -> bool:
        return bool(self.groq_api_key)

    @property
    def smtp_user(self) -> str:
        """Backward-compatible alias for smtp_username (Phase 1-8 code used this name)."""
        return self.smtp_username

    @property
    def sender_address(self) -> str:
        """The From address: EMAIL_FROM if set, otherwise SMTP_USERNAME."""
        return self.email_from or self.smtp_username

    @property
    def email_missing(self) -> tuple[str, ...]:
        """Names of required email settings that are missing or invalid (never their values)."""
        missing: list[str] = []
        if not self.smtp_host:
            missing.append("SMTP_HOST")
        if not 0 < self.smtp_port < 65536:
            missing.append("SMTP_PORT")
        if not self.smtp_username:
            missing.append("SMTP_USERNAME")
        if not self.smtp_password:
            missing.append("SMTP_PASSWORD")
        return tuple(missing)

    @property
    def email_configured(self) -> bool:
        return not self.email_missing


def get_settings() -> Settings:
    """Read settings from the environment (cheap; safe to call often)."""
    return Settings(
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "").strip() or DEFAULT_GROQ_MODEL,
        llm_timeout_seconds=_clamp(_get_int("LLM_TIMEOUT_SECONDS", 30), 5, 120),
        llm_max_retries=_clamp(_get_int("LLM_MAX_RETRIES", 2), 0, 5),
        smtp_host=os.getenv("SMTP_HOST", "").strip() or "smtp.gmail.com",
        smtp_port=_get_int("SMTP_PORT", 587),
        smtp_username=_first_env("SMTP_USERNAME", "SMTP_USER"),
        smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
        smtp_use_tls=_get_bool("SMTP_USE_TLS", True),
        smtp_timeout_seconds=_clamp(_get_int("SMTP_TIMEOUT_SECONDS", 25), 5, 120),
        email_from=os.getenv("EMAIL_FROM", "").strip(),
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        google_redirect_uri=os.getenv("GOOGLE_REDIRECT_URI", "").strip() or DEFAULT_REDIRECT_URI,
        token_encryption_key=os.getenv("TOKEN_ENCRYPTION_KEY", "").strip(),
        email_provider=_provider_choice(os.getenv("EMAIL_PROVIDER", "")),
        log_level=(os.getenv("LOG_LEVEL", "").strip() or "INFO").upper(),
    )


def restrict_permissions(path: Path) -> None:
    """Best effort: owner-only access (folders 700, files 600). A no-op where the OS ignores it."""
    try:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)
    except OSError:
        pass


def cleanup_temp_files(max_age_seconds: int = STALE_TEMP_SECONDS) -> None:
    """Remove leftover upload temp files (from an interrupted save). Never touches real resumes."""
    cutoff = time.time() - max_age_seconds
    try:
        for temp in RESUME_DIR.glob("*/*.tmp"):
            try:
                if temp.is_file() and temp.stat().st_mtime < cutoff:
                    temp.unlink()
            except OSError:
                continue
    except OSError:
        pass


def ensure_directories() -> None:
    """Create local data folders (owner-only where supported) and clear stale temp files."""
    for path in (DATA_DIR, RESUME_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
        restrict_permissions(path)
    cleanup_temp_files()