"""Repository for Gmail OAuth data (the only code that knows these tables' SQL).

Every method is scoped by user_id. Token blobs arrive here already encrypted; this module never
sees a plain token. Nothing here is cached (no ScopedReads wrapper) and nothing is logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from core.logging_setup import get_logger
from core.models import utc_now_iso
from db.database import connection

logger = get_logger("oauth-repo")

STATUS_ACTIVE = "ACTIVE"
STATUS_NEEDS_RECONNECT = "NEEDS_RECONNECT"


@dataclass(frozen=True)
class OAuthTokenRow:
    user_id: str
    provider: str
    email: str
    scopes: str
    status: str
    token_blob: str  # encrypted; '' when the credentials were revoked
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class PendingState:
    user_id: str
    provider: str
    verifier_blob: str  # encrypted PKCE code_verifier
    redirect_uri: str


class OAuthRepository(Protocol):
    def get_token(self, user_id: str, provider: str) -> OAuthTokenRow | None: ...
    def save_token(self, user_id: str, provider: str, email: str, scopes: str, token_blob: str) -> None: ...
    def update_blob(self, user_id: str, provider: str, token_blob: str) -> bool: ...
    def mark_needs_reconnect(self, user_id: str, provider: str) -> bool: ...
    def delete_token(self, user_id: str, provider: str) -> bool: ...
    def delete_all(self, user_id: str) -> None: ...
    def create_state(self, state_hash: str, user_id: str, provider: str, verifier_blob: str,
                     redirect_uri: str, expires_at: str) -> None: ...
    def consume_state(self, state_hash: str) -> PendingState | None: ...
    def purge_expired_states(self) -> int: ...


def _to_row(row) -> OAuthTokenRow:
    return OAuthTokenRow(
        user_id=row["user_id"], provider=row["provider"], email=row["email"], scopes=row["scopes"],
        status=row["status"], token_blob=row["token_blob"], created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class SqliteOAuthRepository:
    def get_token(self, user_id: str, provider: str) -> OAuthTokenRow | None:
        with connection() as conn:
            row = conn.execute(
                "SELECT user_id, provider, email, scopes, status, token_blob, created_at, updated_at "
                "FROM oauth_tokens WHERE user_id = ? AND provider = ?",
                (user_id, provider),
            ).fetchone()
        return _to_row(row) if row else None

    def save_token(self, user_id: str, provider: str, email: str, scopes: str, token_blob: str) -> None:
        """Create or replace this user's connection (status becomes ACTIVE)."""
        now = utc_now_iso()
        with connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_tokens
                    (user_id, provider, email, scopes, status, token_blob, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, provider) DO UPDATE SET
                    email = excluded.email, scopes = excluded.scopes, status = excluded.status,
                    token_blob = excluded.token_blob, updated_at = excluded.updated_at
                """,
                (user_id, provider, email, scopes, STATUS_ACTIVE, token_blob, now, now),
            )

    def update_blob(self, user_id: str, provider: str, token_blob: str) -> bool:
        """Replace the encrypted tokens of an ACTIVE connection (after a refresh)."""
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE oauth_tokens SET token_blob = ?, updated_at = ? "
                "WHERE user_id = ? AND provider = ? AND status = ?",
                (token_blob, utc_now_iso(), user_id, provider, STATUS_ACTIVE),
            )
            changed = cursor.rowcount
        return changed > 0

    def mark_needs_reconnect(self, user_id: str, provider: str) -> bool:
        """Discard the secrets but keep the connected address so the UI can say what to reconnect."""
        with connection() as conn:
            cursor = conn.execute(
                "UPDATE oauth_tokens SET status = ?, token_blob = '', updated_at = ? "
                "WHERE user_id = ? AND provider = ?",
                (STATUS_NEEDS_RECONNECT, utc_now_iso(), user_id, provider),
            )
            changed = cursor.rowcount
        return changed > 0

    def delete_token(self, user_id: str, provider: str) -> bool:
        with connection() as conn:
            cursor = conn.execute(
                "DELETE FROM oauth_tokens WHERE user_id = ? AND provider = ?", (user_id, provider)
            )
            removed = cursor.rowcount
        return removed > 0

    def delete_all(self, user_id: str) -> None:
        """Remove every token and pending authorization of this user."""
        with connection() as conn:
            conn.execute("DELETE FROM oauth_tokens WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM oauth_states WHERE user_id = ?", (user_id,))

    def create_state(
        self, state_hash: str, user_id: str, provider: str, verifier_blob: str, redirect_uri: str, expires_at: str
    ) -> None:
        with connection() as conn:
            conn.execute(
                "INSERT INTO oauth_states (state_hash, user_id, provider, verifier_blob, redirect_uri, "
                "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (state_hash, user_id, provider, verifier_blob, redirect_uri, utc_now_iso(), expires_at),
            )

    def consume_state(self, state_hash: str) -> PendingState | None:
        """Single use: the row is deleted whether or not it is still valid. None if unknown or expired."""
        with connection(immediate=True) as conn:
            row = conn.execute(
                "SELECT user_id, provider, verifier_blob, redirect_uri, expires_at FROM oauth_states "
                "WHERE state_hash = ?",
                (state_hash,),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM oauth_states WHERE state_hash = ?", (state_hash,))
        if row["expires_at"] < utc_now_iso():
            return None
        return PendingState(row["user_id"], row["provider"], row["verifier_blob"], row["redirect_uri"])

    def purge_expired_states(self) -> int:
        with connection() as conn:
            cursor = conn.execute("DELETE FROM oauth_states WHERE expires_at < ?", (utc_now_iso(),))
            removed = cursor.rowcount
        return max(0, removed)


# Swap this line to change storage backends. Not cached: tokens are never kept in a per-run cache.
oauth_repository: OAuthRepository = SqliteOAuthRepository()
