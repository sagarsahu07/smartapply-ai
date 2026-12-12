"""Encryption of OAuth secrets at rest (Fernet, from the `cryptography` package).

TOKEN_ENCRYPTION_KEY holds one Fernet key, or several separated by commas for key rotation:
the FIRST key encrypts new data, every listed key can decrypt. Generate a key with
`python -m scripts.generate_key`. The key lives only in the environment, never in the database.

Each sealed blob also contains the user id it belongs to and is checked on unseal, so a blob
copied into another user's row can't be used by that user.

The package is imported lazily, so SMTP-only installs keep working without it.
This module never logs and never includes key or token text in error messages.
"""

from __future__ import annotations

import json
from typing import Any

from core.config import get_settings
from core.errors import SmartApplyError


class TokenCryptoError(SmartApplyError):
    default_message = "Saved Gmail credentials can't be read. Reconnect Gmail in Settings."


NOT_CONFIGURED = "TOKEN_ENCRYPTION_KEY is missing. Generate one with: python -m scripts.generate_key, add it to .env and restart."
INVALID_KEY = (
    "TOKEN_ENCRYPTION_KEY isn't a valid Fernet key. Generate a new one with: python -m scripts.generate_key"
)
NO_LIBRARY = "The 'cryptography' package isn't installed. Run: pip install -r requirements.txt"


def _fernet():
    try:
        from cryptography.fernet import Fernet, MultiFernet
    except ImportError:
        raise TokenCryptoError(NO_LIBRARY) from None

    keys = [part.strip() for part in get_settings().token_encryption_key.split(",") if part.strip()]
    if not keys:
        raise TokenCryptoError(NOT_CONFIGURED)
    try:
        return MultiFernet([Fernet(key.encode("ascii")) for key in keys])
    except (ValueError, TypeError, UnicodeEncodeError):
        raise TokenCryptoError(INVALID_KEY) from None


def key_problem() -> str:
    """'' if encryption is ready to use, otherwise a safe message saying what to fix."""
    try:
        _fernet()
    except TokenCryptoError as exc:
        return exc.user_message
    return ""


def generate_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("ascii")


def encrypt_text(text: str) -> str:
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def decrypt_text(blob: str) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(blob.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        raise TokenCryptoError() from None


def seal(user_id: str, payload: dict[str, Any]) -> str:
    """Encrypt a JSON payload together with the owning user id."""
    return encrypt_text(json.dumps({"u": user_id, "d": payload}, separators=(",", ":")))


def unseal(user_id: str, blob: str) -> dict[str, Any]:
    """Decrypt a sealed payload. Fails if it was sealed for a different user."""
    try:
        data = json.loads(decrypt_text(blob))
    except (ValueError, TypeError):
        raise TokenCryptoError() from None
    if not isinstance(data, dict) or data.get("u") != user_id or not isinstance(data.get("d"), dict):
        raise TokenCryptoError()
    return data["d"]
