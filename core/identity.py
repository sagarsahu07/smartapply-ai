"""Who is using the app?

Every service function takes an optional `user_id`. When it is omitted, `resolve_user()` fills it in from the
signed-in session, so one user can never read or change another user's data by accident.

  * In the real app (`require_login()` is called by app.py) a request WITHOUT a signed-in session raises
    `NotAuthenticated` instead of falling back to any user: pages are protected twice (the login gate in app.py
    and this check).
  * Outside the app (tests, scripts) nothing has called `require_login()`, so the single legacy user
    LOCAL_USER_ID is used, exactly as before accounts existed.

The session is kept in Streamlit's per-browser-tab `session_state`: it ends on logout, when the tab is closed, after
IDLE_TIMEOUT of inactivity, and after MAX_SESSION_AGE. Reloading the browser page starts a new session (you sign in
again): no login cookie or token is placed in the browser or the URL.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlparse

from core.errors import SmartApplyError
from core.models import LOCAL_USER_ID

AUTH_MODE = "accounts"
SESSION_KEY = "sa_auth"
IDLE_TIMEOUT = 8 * 3600  # seconds of inactivity before the session ends
MAX_SESSION_AGE = 24 * 3600  # absolute limit

_login_required = False


class NotAuthenticated(SmartApplyError):
    """Raised when a request needs a signed-in user and there is none."""

    default_message = "Please sign in to continue."


@dataclass(frozen=True)
class SessionUser:
    user_id: str
    name: str
    email: str


def require_login() -> None:
    """Called once by app.py: from now on a missing session is an error, never the legacy local user."""
    global _login_required
    _login_required = True


def login_required() -> bool:
    return _login_required


def _state():
    import streamlit as st  # lazy: this module is also used by non-UI code

    return st.session_state


def _session() -> dict | None:
    try:
        state = _state()
        data = state.get(SESSION_KEY)
    except Exception:  # noqa: BLE001 - no Streamlit session (tests, scripts)
        return None
    if not isinstance(data, dict):
        return None
    now = time.time()
    if now - data.get("last", 0) > IDLE_TIMEOUT or now - data.get("at", 0) > MAX_SESSION_AGE:
        sign_out()
        return None
    return data


def _clear(state) -> None:
    """Remove every key; a key Streamlit refuses to delete is skipped (it is overwritten/ignored on the next run)."""
    for key in list(state.keys()):
        try:
            del state[key]
        except Exception:  # noqa: BLE001
            continue


def sign_in(user_id: str, name: str, email: str) -> None:
    """Start a session for this user (replaces any previous one, so another user's UI state is dropped)."""
    state = _state()
    _clear(state)
    now = time.time()
    state[SESSION_KEY] = {"user_id": user_id, "name": name, "email": email, "at": now, "last": now}


def sign_out() -> None:
    """End the session and forget every per-user UI value (drafts, flashes, selections)."""
    try:
        _clear(_state())
    except Exception:  # noqa: BLE001
        pass


def touch() -> None:
    data = _session()
    if data is not None:
        data["last"] = time.time()


def current_user() -> SessionUser | None:
    data = _session()
    if data is None:
        return None
    return SessionUser(data["user_id"], data.get("name", ""), data.get("email", ""))


def current_user_id() -> str:
    """The signed-in user's id. Raises NotAuthenticated in the real app when nobody is signed in."""
    user = current_user()
    if user is not None:
        return user.user_id
    if _login_required:
        raise NotAuthenticated()
    return LOCAL_USER_ID


def resolve_user(user_id: str | None) -> str:
    """An explicit id wins (services pass it along); otherwise the signed-in user."""
    return user_id if user_id else current_user_id()


def multi_user_ready() -> bool:
    """True when every request is authenticated and every service call is scoped to that user.

    Accounts, per-user data and the login gate exist. The remaining reason to keep it False is that a public
    deployment also needs HTTPS and a persistent login (see docs/DEPLOYMENT.md): the Gmail connection therefore
    still refuses non-local redirect addresses.
    """
    return False


def is_loopback_url(url: str) -> bool:
    """True for http(s)://localhost, 127.0.0.0/8 and ::1 (this computer only)."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False
