"""Accounts: sign up, sign in, password reset, and adopting data saved before accounts existed.

Security design (all standard library, no extra dependency):
  * Passwords are hashed with scrypt (random 16-byte salt per password) and compared in constant time. The
    plain password is never stored, logged or returned.
  * At signup a one-time RECOVERY CODE is generated and shown once. Only its scrypt hash is stored. Forgot password
    = e-mail + recovery code + new password. (SmartApply has no mail server of its own, so it can't e-mail a reset
    link; the recovery code is the offline equivalent. Whoever has the code can reset the password: keep it private.)
  * Sign-in failures never say whether the e-mail exists. After MAX_FAILURES wrong passwords (or wrong recovery
    codes) in a row the account is locked for LOCK_SECONDS. Unknown e-mails are throttled the same way (in memory).
  * One account per e-mail address (case-insensitive).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass

from core import config
from core.identity import resolve_user
from core.errors import SmartApplyError, StorageError
from core.logging_setup import get_logger
from core.models import LOCAL_USER_ID, new_id, utc_now_iso
from db.database import connection
from services.validation import is_valid_email

logger = get_logger("auth")

MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_NAME = 100
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1
_MAXMEM = 64 * 1024 * 1024

GENERIC_LOGIN_ERROR = "Incorrect email or password."
LOCKED_ERROR = "Too many failed attempts. Please wait 15 minutes and try again."
GENERIC_RESET_ERROR = "That email and recovery code don't match."

_unknown_failures: dict[str, list[float]] = {}  # throttling for e-mails without an account
_lock = threading.Lock()

# Used to spend the same time on unknown e-mails as on real ones.
_DUMMY_HASH: str | None = None


@dataclass(frozen=True)
class User:
    id: str
    email: str
    name: str


@dataclass(frozen=True)
class AuthResult:
    ok: bool
    user: User | None = None
    errors: tuple[str, ...] = ()
    recovery_code: str = ""  # only set by sign_up / reset_password
    adopted_legacy_data: bool = False


# ---------------------------------------------------------------- hashing


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_secret(secret: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        secret.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, maxmem=_MAXMEM, dklen=32
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_secret(secret: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            secret.encode("utf-8"), salt=salt, n=int(n), r=int(r), p=int(p), maxmem=_MAXMEM, dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_secret(secrets.token_hex(8))
    return _DUMMY_HASH


# ------------------------------------------------------------- validation


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def check_password(password: str, email: str = "") -> list[str]:
    errors: list[str] = []
    if len(password) < MIN_PASSWORD:
        errors.append(f"Password must be at least {MIN_PASSWORD} characters.")
    elif len(password) > MAX_PASSWORD:
        errors.append(f"Password must be {MAX_PASSWORD} characters or fewer.")
    elif len(set(password)) < 3:
        errors.append("Please choose a less repetitive password.")
    elif email and password.strip().lower() == email.strip().lower():
        errors.append("Password can't be the same as your email.")
    return errors


def new_recovery_code() -> str:
    raw = base64.b32encode(secrets.token_bytes(10)).decode("ascii")  # 16 chars
    return "-".join(raw[i : i + 4] for i in range(0, 16, 4))


def _normalize_code(code: str) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


# --------------------------------------------------------------- throttle


def _unknown_locked(email: str) -> bool:
    now = time.time()
    with _lock:
        recent = [t for t in _unknown_failures.get(email, []) if now - t < LOCK_SECONDS]
        _unknown_failures[email] = recent
        return len(recent) >= MAX_FAILURES


def _unknown_failed(email: str) -> None:
    with _lock:
        _unknown_failures.setdefault(email, []).append(time.time())
        if len(_unknown_failures) > 2000:  # keep memory bounded
            _unknown_failures.clear()


def _record_failure(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    attempts = row["failed_attempts"] + 1
    locked_until = time.time() + LOCK_SECONDS if attempts >= MAX_FAILURES else 0
    conn.execute(
        "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
        (0 if locked_until else attempts, locked_until, row["id"]),
    )


# ---------------------------------------------------------------- queries


def _row_by_email(conn: sqlite3.Connection, email: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()


def user_count() -> int:
    with connection() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def get_user(user_id: str) -> User | None:
    with connection() as conn:
        row = conn.execute("SELECT id, email, name FROM users WHERE id = ?", (user_id,)).fetchone()
    return User(row["id"], row["email"], row["name"]) if row else None


# ----------------------------------------------------------------- signup


def sign_up(name: str, email: str, password: str, confirm: str, adopt_legacy: bool | None = None) -> AuthResult:
    """Create an account. `adopt_legacy`: None = only the very first account takes over pre-accounts data."""
    name = " ".join((name or "").split())
    email = normalize_email(email)
    errors: list[str] = []
    if not name:
        errors.append("Name is required.")
    elif len(name) > MAX_NAME:
        errors.append(f"Name must be {MAX_NAME} characters or fewer.")
    if not email:
        errors.append("Email is required.")
    elif not is_valid_email(email):
        errors.append("Email doesn't look valid. Use the form name@example.com.")
    errors.extend(check_password(password or "", email))
    if password != confirm:
        errors.append("The two passwords don't match.")
    if errors:
        return AuthResult(False, errors=tuple(errors))

    recovery_code = new_recovery_code()
    user_id = new_id()
    password_hash = hash_secret(password)
    recovery_hash = hash_secret(_normalize_code(recovery_code))
    adopted = False
    try:
        with connection(immediate=True) as conn:
            if _row_by_email(conn, email) is not None:
                return AuthResult(False, errors=("An account with this email already exists. Try signing in.",))
            first_account = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
            conn.execute(
                "INSERT INTO users (id, email, name, password_hash, recovery_hash, created_at, last_login_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, email, name, password_hash, recovery_hash, utc_now_iso(), utc_now_iso()),
            )
            if first_account if adopt_legacy is None else adopt_legacy:
                adopted = _adopt_legacy_data(conn, user_id)
    except sqlite3.IntegrityError:
        return AuthResult(False, errors=("An account with this email already exists. Try signing in.",))
    logger.info("Account created")
    return AuthResult(True, User(user_id, email, name), recovery_code=recovery_code, adopted_legacy_data=adopted)


# ----------------------------------------------------------------- signin


def sign_in(email: str, password: str) -> AuthResult:
    email = normalize_email(email)
    if not email or not password:
        return AuthResult(False, errors=(GENERIC_LOGIN_ERROR,))
    with connection(immediate=True) as conn:
        row = _row_by_email(conn, email)
        if row is None:
            if _unknown_locked(email):
                return AuthResult(False, errors=(LOCKED_ERROR,))
            verify_secret(password, _dummy_hash())  # equalise timing
            _unknown_failed(email)
            return AuthResult(False, errors=(GENERIC_LOGIN_ERROR,))
        if row["locked_until"] and row["locked_until"] > time.time():
            return AuthResult(False, errors=(LOCKED_ERROR,))
        if not verify_secret(password, row["password_hash"]):
            _record_failure(conn, row)
            logger.info("Sign-in failed")
            return AuthResult(False, errors=(GENERIC_LOGIN_ERROR,))
        conn.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = 0, last_login_at = ? WHERE id = ?",
            (utc_now_iso(), row["id"]),
        )
    logger.info("Sign-in succeeded")
    return AuthResult(True, User(row["id"], row["email"], row["name"]))


# --------------------------------------------------------- password reset


def reset_password(email: str, recovery_code: str, new_password: str, confirm: str) -> AuthResult:
    email = normalize_email(email)
    code = _normalize_code(recovery_code)
    errors = check_password(new_password or "", email)
    if new_password != confirm:
        errors.append("The two passwords don't match.")
    if errors:
        return AuthResult(False, errors=tuple(errors))
    with connection(immediate=True) as conn:
        row = _row_by_email(conn, email)
        if row is None:
            if _unknown_locked(email):
                return AuthResult(False, errors=(LOCKED_ERROR,))
            verify_secret(code, _dummy_hash())
            _unknown_failed(email)
            return AuthResult(False, errors=(GENERIC_RESET_ERROR,))
        if row["locked_until"] and row["locked_until"] > time.time():
            return AuthResult(False, errors=(LOCKED_ERROR,))
        if not row["recovery_hash"] or not verify_secret(code, row["recovery_hash"]):
            _record_failure(conn, row)
            return AuthResult(False, errors=(GENERIC_RESET_ERROR,))
        new_code = new_recovery_code()  # a used code is replaced
        conn.execute(
            "UPDATE users SET password_hash = ?, recovery_hash = ?, failed_attempts = 0, locked_until = 0 WHERE id = ?",
            (hash_secret(new_password), hash_secret(_normalize_code(new_code)), row["id"]),
        )
    logger.info("Password reset")
    return AuthResult(True, User(row["id"], row["email"], row["name"]), recovery_code=new_code)


def change_password(user_id: str, current_password: str, new_password: str, confirm: str) -> AuthResult:
    """Change the password of a signed-in account. The current password must be right.

    Wrong current passwords count towards the same lockout as sign-in. A new recovery
    code is issued every time, because whoever held the old password may have seen the old code.
    """
    user_id = resolve_user(user_id)
    with connection(immediate=True) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            return AuthResult(False, errors=(GENERIC_LOGIN_ERROR,))
        if row["locked_until"] and row["locked_until"] > time.time():
            return AuthResult(False, errors=(LOCKED_ERROR,))
        if not verify_secret(current_password or "", row["password_hash"]):
            _record_failure(conn, row)
            logger.info("Password change refused: wrong current password")
            return AuthResult(False, errors=("Your current password isn't right.",))
        errors = check_password(new_password or "", row["email"])
        if new_password != confirm:
            errors.append("The two passwords don't match.")
        if current_password == new_password:
            errors.append("Choose a password that is different from your current one.")
        if errors:
            return AuthResult(False, errors=tuple(errors))
        new_code = new_recovery_code()
        conn.execute(
            "UPDATE users SET password_hash = ?, recovery_hash = ?, failed_attempts = 0, locked_until = 0 WHERE id = ?",
            (hash_secret(new_password), hash_secret(_normalize_code(new_code)), row["id"]),
        )
    logger.info("Password changed")
    return AuthResult(True, User(row["id"], row["email"], row["name"]), recovery_code=new_code)


# ------------------------------------------------------ legacy data adoption

_OWNED_TABLES = (
    "profiles", "resumes", "parsed_resumes", "applications", "jd_analyses", "generated_emails", "sent_emails", "follow_ups",
)


def legacy_data_exists(conn: sqlite3.Connection) -> bool:
    for table in ("profiles", "resumes", "applications"):
        if conn.execute(f"SELECT 1 FROM {table} WHERE user_id = ? LIMIT 1", (LOCAL_USER_ID,)).fetchone():
            return True
    return False


def _adopt_legacy_data(conn: sqlite3.Connection, user_id: str) -> bool:
    """The first account takes over everything saved before accounts existed (single-user mode).

    Rows move from the legacy local user to the new account; resume files move to the account's folder. The legacy
    Gmail connection is removed because it is sealed for the old user id: connect Gmail again in Settings.
    """
    if not legacy_data_exists(conn):
        return False
    old_dir = config.RESUME_DIR / LOCAL_USER_ID
    new_dir = config.RESUME_DIR / user_id
    moved_dir = False
    if old_dir.is_dir():
        try:
            if new_dir.exists():
                raise StorageError("Could not move your existing resumes.")
            old_dir.rename(new_dir)
            moved_dir = True
        except OSError:
            raise StorageError("Could not move your existing resumes to the new account.") from None
    try:
        for table in _OWNED_TABLES:
            conn.execute(f"UPDATE {table} SET user_id = ? WHERE user_id = ?", (user_id, LOCAL_USER_ID))
        conn.execute(
            "UPDATE resumes SET stored_path = ? || substr(stored_path, ?) WHERE user_id = ? AND stored_path LIKE ?",
            (f"{user_id}/", len(LOCAL_USER_ID) + 2, user_id, f"{LOCAL_USER_ID}/%"),
        )
        conn.execute("DELETE FROM oauth_tokens WHERE user_id = ?", (LOCAL_USER_ID,))
        conn.execute("DELETE FROM oauth_states WHERE user_id = ?", (LOCAL_USER_ID,))
    except Exception:
        if moved_dir:
            shutil.move(str(new_dir), str(old_dir))
        raise
    logger.info("Existing single-user data moved to the first account")
    return True


__all__ = [
    "AuthResult", "User", "sign_up", "sign_in", "reset_password", "get_user", "user_count",
    "check_password", "SmartApplyError",
]
