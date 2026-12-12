"""Simple logging with secret redaction.

Rules:
- Never log API keys, passwords, or resume / email contents.
- Log exception class names rather than full provider responses.
- As a safety net, every formatted log line (tracebacks included) has configured secret
  values and key-shaped text replaced before it is written anywhere.
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from core.config import LOG_DIR, get_settings, restrict_permissions
from core.prompt_safety import redact

_ROOT_LOGGER_NAME = "smartapply"


class RedactingFormatter(logging.Formatter):
    """Formats a record, then scrubs anything that looks like (or is) a secret."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging() -> logging.Logger:
    """Configure logging once per process (safe to call on every Streamlit rerun)."""
    logger = logging.getLogger(_ROOT_LOGGER_NAME)
    if logger.handlers:
        return logger

    level = getattr(logging, get_settings().log_level, logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    formatter = RedactingFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    logger.addHandler(console)

    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / "smartapply.log"
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        restrict_permissions(log_path)
    except OSError:
        logger.warning("File logging unavailable; using console only.")

    return logger


def get_logger(name: str) -> logging.Logger:
    """Get a child logger, e.g. get_logger("llm")."""
    return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")
