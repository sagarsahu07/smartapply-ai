"""SmartApply AI - application entry point.

Handles page config, theme, branding, and navigation only.
Each page lives in views/ and calls the service layer.

Each page run is wrapped in a read scope (a per-run cache for repository reads that is
dropped when the run ends and cleared by any write) and a duration log line.
"""

from __future__ import annotations

import streamlit as st

from core import identity, perf
from core.config import APP_NAME, BASE_DIR, ensure_directories
from core.logging_setup import setup_logging
from db.database import warm_up
from ui.navigation import build_pages, route_for
from ui.theme import inject_theme

st.set_page_config(
    page_title=APP_NAME,
    page_icon=":material/mail:",
    layout="wide",
    initial_sidebar_state="auto",
)


@st.cache_resource(show_spinner=False)
def _bootstrap() -> bool:
    """One-time startup work (folders, logging, database schema), not repeated on every rerun."""
    ensure_directories()
    setup_logging()
    warm_up()
    return True


_bootstrap()
inject_theme()

LOGO_PATH = BASE_DIR / "ui" / "assets" / "logo.svg"
LOGO_ICON_PATH = BASE_DIR / "ui" / "assets" / "logo-icon.svg"


def render_brand() -> None:
    """Show the SmartApply AI logo above the sidebar (the small icon when the sidebar is collapsed)."""
    if not LOGO_PATH.exists():
        return
    try:
        st.logo(str(LOGO_PATH), size="large", icon_image=str(LOGO_ICON_PATH) if LOGO_ICON_PATH.exists() else None)
    except Exception:  # noqa: BLE001 - branding must never break the app
        pass


def consume_gmail_callback():
    """Google redirects the browser back to this app's own address with ?code&state (or ?error).

    The redirect starts a NEW Streamlit session, so nobody is signed in yet. The one-time `state` identifies the account
    that started the connection (see gmail_oauth_service.handle_callback); on a valid state that account is signed
    back in. The URL is cleared immediately so a refresh can't replay it. Returns the result, or None.
    """
    params = st.query_params
    if "state" not in params or ("code" not in params and "error" not in params):
        return None
    from services import app_service, auth_service  # lazy: only needed on the callback

    result = app_service.complete_gmail_connect({key: params.get(key, "") for key in ("code", "state", "error")})
    st.query_params.clear()
    if result.user_id and identity.current_user() is None:
        user = auth_service.get_user(result.user_id)
        if user is not None:
            identity.sign_in(user.id, user.name, user.email)
    return result


def show_gmail_result_in_connect_step(result, pages) -> None:
    """After the callback: remember the outcome for step 3 (Gmail & Job Details) and go there."""
    st.session_state["gmail_flash"] = (result.ok, result.message)
    connect_page = next((item for item in pages if getattr(item, "title", "") == route_for("connect").title), None)
    if connect_page is not None:
        try:
            st.switch_page(connect_page)
        except Exception:  # noqa: BLE001 - the result is also shown by whichever page loads next
            pass


identity.require_login()  # from here on a request without a signed-in session is refused, never "the local user"
render_brand()
callback_result = consume_gmail_callback()

if identity.current_user() is None:
    from ui import auth_pages

    if callback_result is not None and not callback_result.ok:
        auth_pages.notice_for_next_run("error", callback_result.message, "Gmail not connected")
    auth_pages.render()
    st.stop()

identity.touch()

pages = build_pages()
page = st.navigation(pages, position="hidden")  # the sidebar is drawn by ui/sidebar.py
if callback_result is not None:
    show_gmail_result_in_connect_step(callback_result, pages)

with perf.read_scope(), perf.timed(f"page.{page.title}", quiet=True):
    from ui import sidebar  # noqa: E402

    sidebar.render(pages, page.title)
    page.run()
