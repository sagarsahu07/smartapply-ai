"""Gmail OAuth: connect a user's own Gmail account, keep its tokens safe, send through the Gmail API.

    Settings page -> app_service -> gmail_oauth_service -> oauth_repository (encrypted tokens)
    app.py (callback) ----------->                      -> Google (token / revoke / send endpoints)

Flow (Google "Web application" client, authorization code + PKCE)
1. start_authorization(user_id) creates a random `state` and PKCE `code_verifier`, stores the state
   as a HASH and the verifier ENCRYPTED in the database (the Streamlit session is lost when Google
   redirects back, so nothing can live in session state), and returns the Google URL.
2. Google redirects the browser to GOOGLE_REDIRECT_URI (the app's own address) with ?code&state.
   handle_callback() consumes the state (single use, 10 minutes), checks it belongs to the same user,
   exchanges the code (sending the PKCE verifier and the client secret from the server), checks that the
   send permission was really granted, reads the verified Google address from the ID token, and stores
   the tokens encrypted with Fernet (core/token_crypto.py).
3. get_access_token() refreshes the short-lived access token when needed. If Google says the refresh
   token is invalid (revoked, expired, Testing-mode 7-day limit ...) the secrets are discarded, the
   connection is marked NEEDS_RECONNECT and GmailReconnectRequired is raised.
4. disconnect() asks Google to revoke the token (best effort) and deletes it locally.

Rules
- Scopes: gmail.send (send only; no mailbox read access) plus openid + email so the connected address
  can be shown and checked. No password is ever requested.
- Tokens, codes, states, verifiers, secrets and response bodies are never logged or put in messages.
- Every function takes a user_id; a user can only ever reach their own row (the sealed blob also
  carries the user id). BUT the app has no login yet: see core/identity.py. A non-loopback redirect
  address is therefore refused until real multi-user authentication exists.
- This module sends no email by itself; sending happens only through GmailAPIEmailProvider after the
  user's explicit confirmation. It must not import Streamlit.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Protocol

from core import identity, token_crypto
from core.identity import resolve_user
from core.config import get_settings
from core.errors import EmailSendError, GmailReconnectRequired, OAuthError, SmartApplyError
from core.logging_setup import get_logger
from db.oauth_repository import STATUS_ACTIVE, STATUS_NEEDS_RECONNECT, oauth_repository

logger = get_logger("gmail-oauth")

PROVIDER = "google"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

SCOPE_SEND = "https://www.googleapis.com/auth/gmail.send"
SCOPES = ("openid", "email", SCOPE_SEND)

STATE_TTL_SECONDS = 600
ACCESS_SKEW_SECONDS = 60  # refresh a little before the access token really expires
REQUEST_TIMEOUT_SECONDS = 20
_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
_ERROR_CODE_RE = re.compile(r"^[a-z_]{3,40}$")

NOT_CONNECTED_MESSAGE = "Gmail isn't connected. Open Settings and click Connect Gmail."
UNREADABLE_MESSAGE = (
    "The saved Gmail credentials can't be read (the encryption key may have changed). "
    "Open Settings and reconnect Gmail."
)
PUBLIC_BLOCK_MESSAGE = (
    "Connecting Gmail is blocked for this web address. Use a localhost address, or, if this is a public "
    "https deployment you control, set ALLOW_PUBLIC_GMAIL=true (see docs/GMAIL_OAUTH_SETUP.md)."
)
_NETWORK_MESSAGES = {
    "timeout": "Google took too long to respond. Check your connection and try again.",
    "connection": "Could not reach Google. Check your internet connection and try again.",
}


# ------------------------------------------------------------------ transport


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: dict[str, Any]


class TransportError(Exception):
    """The request failed before a response arrived. kind is 'timeout' or 'connection'."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class Transport(Protocol):
    def post_form(self, url: str, data: Mapping[str, str]) -> HttpResponse: ...
    def post_json(self, url: str, headers: Mapping[str, str], payload: Mapping[str, Any]) -> HttpResponse: ...


class UrllibTransport:
    """The real HTTPS transport (standard library only). Tests replace `transport` with a fake."""

    def post_form(self, url: str, data: Mapping[str, str]) -> HttpResponse:
        return self._post(
            url,
            urllib.parse.urlencode(dict(data)).encode("ascii"),
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        )

    def post_json(self, url: str, headers: Mapping[str, str], payload: Mapping[str, Any]) -> HttpResponse:
        return self._post(
            url,
            json.dumps(dict(payload)).encode("utf-8"),
            {**headers, "Content-Type": "application/json", "Accept": "application/json"},
        )

    @staticmethod
    def _post(url: str, data: bytes, headers: Mapping[str, str]) -> HttpResponse:
        if not url.startswith("https://"):
            raise TransportError("connection")
        request = urllib.request.Request(url, data=data, headers=dict(headers), method="POST")
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
                status, raw = response.status, response.read(2_000_000)
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                raw = exc.read(2_000_000)
            except OSError:
                raw = b""
        except (socket.timeout, TimeoutError):
            raise TransportError("timeout") from None
        except urllib.error.URLError as exc:
            kind = "timeout" if isinstance(exc.reason, (socket.timeout, TimeoutError)) else "connection"
            raise TransportError(kind) from None
        except OSError:
            raise TransportError("connection") from None
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            body = {}
        return HttpResponse(status, body if isinstance(body, dict) else {})


transport: Transport = UrllibTransport()  # tests assign a fake


# ----------------------------------------------------------------------- types


@dataclass(frozen=True)
class GmailStatus:
    configured: bool
    missing: tuple[str, ...]
    state: str  # not_configured | blocked | not_connected | connected | needs_reconnect
    email: str = ""
    problem: str = ""  # safe text to show next to the status
    connect_problem: str = ""  # why "Connect Gmail" can't start right now ("" = it can)
    redirect_uri: str = ""

    @property
    def connected(self) -> bool:
        return self.state == "connected"


@dataclass(frozen=True)
class CallbackResult:
    ok: bool
    message: str
    email: str = ""
    user_id: str = ""  # the account that started this sign-in (set whenever the one-time state was valid)


@dataclass(frozen=True)
class DisconnectResult:
    was_connected: bool
    revoked: bool | None  # True / False, or None when there was nothing to revoke
    message: str


# --------------------------------------------------------------------- helpers


def _now() -> float:
    return time.time()


def _expiry_iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _error_code(body: Mapping[str, Any]) -> str:
    """The OAuth error code from a token-endpoint reply (a short fixed vocabulary, never free text)."""
    value = body.get("error")
    return value if isinstance(value, str) and _ERROR_CODE_RE.match(value) else ""


def connect_problem(redirect_uri: str | None = None) -> str:
    """'' if a Gmail connection may start from this redirect address, otherwise a safe explanation."""
    uri = redirect_uri if redirect_uri is not None else get_settings().google_redirect_uri
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "GOOGLE_REDIRECT_URI isn't a valid web address."
    if identity.is_loopback_url(uri):
        return ""
    if parsed.scheme != "https":
        return "GOOGLE_REDIRECT_URI must use https unless it points to localhost."
    # Public https address: the owner must opt in explicitly. Every account has its own encrypted token and is
    # signed in per browser session, but the host must provide HTTPS and Google's Testing-mode limits still apply.
    if identity.multi_user_ready() or os.getenv("ALLOW_PUBLIC_GMAIL", "").strip().lower() in ("1", "true", "yes"):
        return ""
    return PUBLIC_BLOCK_MESSAGE


def _decode_id_token_email(id_token: str, client_id: str) -> str:
    """The verified email in the ID token. The token comes straight from Google's token endpoint over
    TLS, so (per OpenID Connect Core 3.1.3.7) the signature check may be skipped; the claims are checked."""
    try:
        parts = id_token.split(".")
        if len(parts) != 3:
            raise ValueError
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        email = claims.get("email")
        verified = claims.get("email_verified") in (True, "true")
        if (
            claims.get("iss") not in _ISSUERS
            or client_id not in audiences
            or float(claims.get("exp", 0)) < _now() - 60
            or not verified
            or not isinstance(email, str)
            or "@" not in email
            or len(email) > 254
        ):
            raise ValueError
        return email.strip()
    except (ValueError, TypeError, UnicodeError, AttributeError):
        raise OAuthError("Google's response couldn't be verified. Please try connecting again.") from None


def _call(fn, *args) -> HttpResponse:
    try:
        return fn(*args)
    except TransportError as exc:
        raise EmailSendError(_NETWORK_MESSAGES.get(exc.kind, _NETWORK_MESSAGES["connection"]), "connection") from None


# ------------------------------------------------------------------- status


def get_status(user_id: str | None = None) -> GmailStatus:
    """What the UI shows. Read-only: no network, no token is decrypted."""
    user_id = resolve_user(user_id)
    settings = get_settings()
    redirect = settings.google_redirect_uri
    missing = settings.gmail_oauth_missing
    if missing:
        return GmailStatus(
            False, missing, "not_configured", problem="Missing in .env: " + ", ".join(missing), redirect_uri=redirect
        )
    key_issue = token_crypto.key_problem()
    if key_issue:
        return GmailStatus(False, (), "blocked", problem=key_issue, redirect_uri=redirect)

    blocked = connect_problem(redirect)
    row = oauth_repository.get_token(user_id, PROVIDER)
    if row is None:
        return GmailStatus(True, (), "not_connected", connect_problem=blocked, redirect_uri=redirect)
    if row.status == STATUS_ACTIVE and row.token_blob:
        return GmailStatus(True, (), "connected", email=row.email, connect_problem=blocked, redirect_uri=redirect)
    return GmailStatus(
        True, (), "needs_reconnect", email=row.email,
        problem="Google no longer accepts the saved connection. Reconnect Gmail.",
        connect_problem=blocked, redirect_uri=redirect,
    )


def connected_email(user_id: str | None = None) -> str:
    """The connected Gmail address of this user ('' if not connected). Never returns another user's."""
    user_id = resolve_user(user_id)
    row = oauth_repository.get_token(user_id, PROVIDER)
    return row.email if row and row.status == STATUS_ACTIVE and row.token_blob else ""


# --------------------------------------------------------------- connect flow


def start_authorization(user_id: str | None = None) -> str:
    """Create a pending authorization and return the Google URL to open. Raises OAuthError."""
    user_id = resolve_user(user_id)
    settings = get_settings()
    if settings.gmail_oauth_missing:
        raise OAuthError("Gmail sign-in isn't configured. Missing in .env: " + ", ".join(settings.gmail_oauth_missing))
    key_issue = token_crypto.key_problem()
    if key_issue:
        raise OAuthError(key_issue)
    blocked = connect_problem(settings.google_redirect_uri)
    if blocked:
        raise OAuthError(blocked)

    oauth_repository.purge_expired_states()
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 characters (PKCE allows 43-128)
    oauth_repository.create_state(
        _state_hash(state),
        user_id,
        PROVIDER,
        token_crypto.encrypt_text(verifier),
        settings.google_redirect_uri,
        _expiry_iso(STATE_TTL_SECONDS),
    )
    query = urllib.parse.urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": settings.google_redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
            "access_type": "offline",  # ask for a refresh token
            "prompt": "consent",  # make Google return the refresh token even on a repeat connect
        }
    )
    logger.info("Gmail authorization started")
    return f"{AUTH_URL}?{query}"


def _fail(message: str, reason: str) -> CallbackResult:
    logger.warning("Gmail connection failed (%s)", reason)
    return CallbackResult(False, message)


def handle_callback(params: Mapping[str, str], user_id: str | None = None) -> CallbackResult:
    """Finish the connection after Google redirected back. Never raises; returns a safe message.

    The browser returns from Google with a NEW Streamlit session, so there may be no signed-in user yet. The
    one-time `state` (256 random bits, stored hashed, single use, bound to the account that started the flow)
    is what proves who started it; `result.user_id` tells the caller which account to sign back in. If a
    signed-in session exists it must be the same account.
    """
    owner: list[str] = []
    result = _handle_callback(params, user_id, owner)
    return replace(result, user_id=owner[0]) if owner else result


def _handle_callback(params: Mapping[str, str], user_id: str | None, owner: list[str]) -> CallbackResult:
    session = identity.current_user()
    if user_id:
        user: str | None = user_id
    elif session is not None:
        user = session.user_id
    elif identity.login_required():
        user = None  # fresh session after the redirect: the state decides
    else:
        user = identity.current_user_id()
    state = str(params.get("state") or "")
    code = str(params.get("code") or "")
    error = str(params.get("error") or "")

    pending = oauth_repository.consume_state(_state_hash(state)) if state else None  # single use
    if pending is None:
        return _fail("This sign-in link is invalid, expired or was already used. Click Connect Gmail again.", "state")
    if pending.provider != PROVIDER or (user is not None and pending.user_id != user):
        return _fail("This sign-in was started from a different session. Click Connect Gmail again.", "user mismatch")
    user = pending.user_id
    owner.append(user)
    if error:
        if error == "access_denied":
            return _fail("You didn't allow SmartApply to send email, so Gmail was not connected.", "denied")
        return _fail("Google reported a problem while connecting. Please try again.", "provider error")
    if not code:
        return _fail("Google didn't return an authorization code. Please try again.", "no code")

    settings = get_settings()
    if settings.gmail_oauth_missing:
        return _fail("Gmail sign-in isn't configured (check GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY).", "config")

    try:
        verifier = token_crypto.decrypt_text(pending.verifier_blob)
        response = _call(
            transport.post_form,
            TOKEN_URL,
            {
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": pending.redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
    except (EmailSendError, SmartApplyError) as exc:
        return _fail(exc.user_message, "exchange transport")

    body = response.body
    if response.status != 200 or not body.get("access_token"):
        code_name = _error_code(body)
        if code_name == "invalid_grant":
            return _fail("That sign-in link was already used or has expired. Click Connect Gmail again.", "invalid_grant")
        if code_name in ("invalid_client", "unauthorized_client"):
            return _fail("Google rejected this app's client credentials. Check GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.", "invalid_client")
        return _fail("Google couldn't complete the connection. Please try again.", f"http {response.status}")

    granted = str(body.get("scope") or "").split()
    if SCOPE_SEND not in granted:
        return _fail(
            "Gmail was not connected because the permission to send email wasn't granted. "
            "Connect again and keep the send-email permission ticked.",
            "scope missing",
        )
    try:
        email = _decode_id_token_email(str(body.get("id_token") or ""), settings.google_client_id)
    except OAuthError as exc:
        return _fail(exc.user_message, "id token")

    refresh_token = str(body.get("refresh_token") or "")
    if not refresh_token:  # Google only sends it on first consent: reuse a still-valid saved one
        refresh_token = _saved_refresh_token(user)
    if not refresh_token:
        return _fail(
            "Google didn't return a refresh token. Remove SmartApply at myaccount.google.com/permissions "
            "and connect again.",
            "no refresh token",
        )

    try:
        blob = token_crypto.seal(
            user,
            {
                "refresh_token": refresh_token,
                "access_token": str(body["access_token"]),
                "expires_at": _now() + _int(body.get("expires_in"), 3600),
            },
        )
    except SmartApplyError as exc:
        return _fail(exc.user_message, "encrypt")
    oauth_repository.save_token(user, PROVIDER, email, " ".join(sorted(granted)), blob)
    logger.info("Gmail connected")
    return CallbackResult(True, f"Gmail connected as {email}.", email)


def _int(value: Any, default: int) -> int:
    try:
        return max(60, int(value))
    except (TypeError, ValueError):
        return default


def _saved_refresh_token(user_id: str) -> str:
    row = oauth_repository.get_token(user_id, PROVIDER)
    if row is None or row.status != STATUS_ACTIVE or not row.token_blob:
        return ""
    try:
        return str(token_crypto.unseal(user_id, row.token_blob).get("refresh_token") or "")
    except SmartApplyError:
        return ""


# ------------------------------------------------------------- using the token


def _needs_reconnect(user_id: str, message: str | None = None) -> GmailReconnectRequired:
    oauth_repository.mark_needs_reconnect(user_id, PROVIDER)  # discard the secrets, keep the address
    logger.warning("Gmail connection marked as needing reconnect")
    return GmailReconnectRequired(message)


def get_access_token(user_id: str | None = None, force: bool = False) -> str:
    """A valid access token for this user, refreshing it when needed (or when force=True).

    Raises EmailSendError (not connected / configuration / network) or GmailReconnectRequired.
    """
    user_id = resolve_user(user_id)
    row = oauth_repository.get_token(user_id, PROVIDER)
    if row is None:
        raise EmailSendError(NOT_CONNECTED_MESSAGE, "configuration")
    if row.status != STATUS_ACTIVE or not row.token_blob:
        raise GmailReconnectRequired()

    key_issue = token_crypto.key_problem()
    if key_issue:  # a configuration problem: the saved secrets are fine, don't throw them away
        raise EmailSendError(key_issue, "configuration")
    try:
        data = token_crypto.unseal(user_id, row.token_blob)
    except SmartApplyError:
        raise _needs_reconnect(user_id, UNREADABLE_MESSAGE) from None

    access = str(data.get("access_token") or "")
    try:
        expires_at = float(data.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    if not force and access and expires_at - ACCESS_SKEW_SECONDS > _now():
        return access
    return _refresh(user_id, data)


def _refresh(user_id: str, data: dict[str, Any]) -> str:
    refresh_token = str(data.get("refresh_token") or "")
    if not refresh_token:
        raise _needs_reconnect(user_id)
    settings = get_settings()
    if settings.gmail_oauth_missing:
        raise EmailSendError(
            "Gmail sign-in isn't configured (check GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, TOKEN_ENCRYPTION_KEY).",
            "configuration",
        )
    response = _call(
        transport.post_form,
        TOKEN_URL,
        {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    body = response.body
    if response.status == 200 and body.get("access_token"):
        data = {
            **data,
            "access_token": str(body["access_token"]),
            "expires_at": _now() + _int(body.get("expires_in"), 3600),
        }
        if body.get("refresh_token"):  # Google may rotate it
            data["refresh_token"] = str(body["refresh_token"])
        oauth_repository.update_blob(user_id, PROVIDER, token_crypto.seal(user_id, data))
        return data["access_token"]

    name = _error_code(body)
    if name == "invalid_grant":  # revoked, expired (Testing mode: 7 days), password changed, ...
        raise _needs_reconnect(user_id)
    if name in ("invalid_client", "unauthorized_client"):
        raise EmailSendError(
            "Google rejected this app's client credentials. Check GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET.",
            "configuration",
        )
    logger.error("Gmail token refresh failed (http %s)", response.status)
    raise EmailSendError("Couldn't refresh Gmail access right now. Please try again later.", "provider")


# ------------------------------------------------------------------ disconnect


def disconnect(user_id: str | None = None) -> DisconnectResult:
    """Revoke the token at Google (best effort) and delete it here. Local deletion always happens."""
    user_id = resolve_user(user_id)
    row = oauth_repository.get_token(user_id, PROVIDER)
    if row is None:
        return DisconnectResult(False, None, "Gmail wasn't connected.")

    token = ""
    if row.status == STATUS_ACTIVE and row.token_blob:
        try:
            data = token_crypto.unseal(user_id, row.token_blob)
            token = str(data.get("refresh_token") or data.get("access_token") or "")
        except SmartApplyError:
            token = ""

    revoked: bool | None = None
    if token:
        try:
            revoked = transport.post_form(REVOKE_URL, {"token": token}).status == 200
        except TransportError:
            revoked = False
    oauth_repository.delete_token(user_id, PROVIDER)
    logger.info("Gmail disconnected (revoked=%s)", revoked)

    if revoked is True:
        message = "Gmail disconnected and SmartApply's access was revoked at Google."
    elif revoked is False:
        message = (
            "Gmail disconnected here, but Google couldn't confirm the revoke. To be sure, remove SmartApply at "
            "https://myaccount.google.com/permissions"
        )
    else:
        message = "Gmail disconnected. Saved credentials were removed."
    return DisconnectResult(True, revoked, message)


def delete_for_reset(user_id: str | None = None) -> None:
    """Profile reset: revoke and remove this user's Gmail connection and pending sign-ins. Never raises."""
    user_id = resolve_user(user_id)
    try:
        disconnect(user_id)
    except Exception as exc:  # noqa: BLE001 - a reset must still finish
        logger.warning("Gmail disconnect during reset failed: %s", type(exc).__name__)
    try:
        oauth_repository.delete_all(user_id)
    except SmartApplyError:
        logger.warning("Could not delete Gmail data during reset")


def reconnect_required(user_id: str | None = None) -> GmailReconnectRequired:
    """Mark this user's connection as needing a reconnect (secrets discarded) and return the error to raise."""
    user_id = resolve_user(user_id)
    return _needs_reconnect(user_id)