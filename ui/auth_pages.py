"""Sign in, create account and forgot password, shown by app.py while nobody is signed in.

Nothing here touches user data: it only calls services.auth_service and, on success, starts the session with
core.identity.sign_in(). Every form keeps what was typed when something is wrong (except passwords, by design).
"""

from __future__ import annotations

import streamlit as st

from core import identity
from services import auth_service
from ui import brand
from ui.components import card, esc, notice

_PENDING = "sa_pending_signup"  # after signup: the recovery code is shown once before the session starts
_RESET_DONE = "sa_reset_done"
_NOTICE = "sa_auth_notice"

_CSS = """
<style>
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], [data-testid="collapsedControl"]{display:none!important}
.sa-auth-hero{background:linear-gradient(135deg,#312E81 0%,#4F46E5 55%,#7C3AED 100%);color:#fff;border-radius:1.25rem;padding:2rem 2rem 1.75rem;margin-bottom:1rem}
.sa-auth-hero h1{color:#fff;font-size:1.9rem;line-height:1.2;margin:.25rem 0 .5rem;padding:0}
.sa-auth-hero p{color:#E0E7FF;margin:0;font-size:1rem}
.sa-auth-brand{margin-bottom:1rem}
.sa-auth-points{margin:1rem 0 0;padding-left:1.1rem;color:#E0E7FF;font-size:.95rem}
.sa-recovery{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:1.5rem;letter-spacing:.08em;font-weight:700;text-align:center;padding:1rem;border:2px dashed #4F46E5;border-radius:.75rem;margin:.75rem 0;user-select:all}
</style>
"""


def _hero() -> None:
    st.markdown(
        f"""
        <div class="sa-auth-hero">
        <div class="sa-auth-brand">{brand.logo_html("white", 40)}</div>
        <h1>Your Next Career Opportunity Starts Here.</h1>
        <p>Create personalized job application emails in seconds with AI. You review and edit every email before it is sent.</p>
        <ul class="sa-auth-points"><li>Your own private account, profile and resumes</li>
        <li>Emails written only from your real skills and experience</li>
        <li>Nothing is ever sent without your confirmation</li></ul>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _errors(result: auth_service.AuthResult, title: str) -> None:
    notice("error", "Please fix the following:", title=title, items=list(result.errors))


def _start_session(user: auth_service.User) -> None:
    identity.sign_in(user.id, user.name, user.email)
    st.rerun()


def _recovery_screen(pending: dict) -> None:
    _hero()
    with card("auth-recovery"):
        st.subheader("Save your recovery code")
        st.write(
            "This code is the only way to reset your password if you forget it (SmartApply can't send emails on its own "
            "to do it). It is shown **once**. Store it in a password manager or write it down."
        )
        st.markdown(f'<div class="sa-recovery">{esc(pending["code"])}</div>', unsafe_allow_html=True)
        if pending.get("adopted"):
            notice(
                "info",
                "Your existing profile, resumes and applications were moved into this account. If you had connected "
                "Gmail before, connect it again in Settings.",
                title="Your earlier data is here",
            )
        saved = st.checkbox("I have saved my recovery code", key="auth-code-saved")
        label = "Continue" if pending.get("mode") == "signup" else "Back to sign in"
        if st.button(label, type="primary", disabled=not saved, key="auth-code-continue"):
            st.session_state.pop(_PENDING, None)
            if pending.get("mode") == "signup":
                _start_session(pending["user"])
            st.rerun()


def render() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)
    pending = st.session_state.get(_PENDING)
    if pending:
        _recovery_screen(pending)
        return

    _, centre, _ = st.columns([1, 3, 1])
    with centre:
        _hero()
        flash = st.session_state.pop(_NOTICE, None)
        if flash:
            notice(flash[0], flash[1], title=flash[2] if len(flash) > 2 else None)
        tab_in, tab_up, tab_forgot = st.tabs(["Sign in", "Create account", "Forgot password"])

        with tab_in:
            with st.form("auth-signin", clear_on_submit=False):
                email = st.text_input("Email", key="auth-in-email", autocomplete="email")
                password = st.text_input("Password", type="password", key="auth-in-password", autocomplete="current-password")
                go = st.form_submit_button("Sign in", type="primary", use_container_width=True)
            if go:
                result = auth_service.sign_in(email, password)
                if result.ok and result.user:
                    _start_session(result.user)
                _errors(result, "Couldn't sign in")

        with tab_up:
            with st.form("auth-signup", clear_on_submit=False):
                name = st.text_input("Full name", key="auth-up-name", autocomplete="name")
                email = st.text_input("Email", key="auth-up-email", autocomplete="email")
                password = st.text_input(
                    "Password", type="password", key="auth-up-password", help="At least 8 characters.", autocomplete="new-password"
                )
                confirm = st.text_input("Confirm password", type="password", key="auth-up-confirm", autocomplete="new-password")
                go = st.form_submit_button("Create account", type="primary", use_container_width=True)
            if go:
                result = auth_service.sign_up(name, email, password, confirm)
                if result.ok and result.user:
                    st.session_state[_PENDING] = {
                        "mode": "signup", "user": result.user, "code": result.recovery_code, "adopted": result.adopted_legacy_data,
                    }
                    st.rerun()
                _errors(result, "Couldn't create your account")

        with tab_forgot:
            st.caption(
                "Enter your email, the recovery code you saved when you signed up, and a new password. "
                "If you lost the code, the password can't be reset from here."
            )
            with st.form("auth-reset", clear_on_submit=False):
                email = st.text_input("Email", key="auth-rs-email", autocomplete="email")
                code = st.text_input("Recovery code", key="auth-rs-code", placeholder="XXXX-XXXX-XXXX-XXXX")
                password = st.text_input("New password", type="password", key="auth-rs-password", autocomplete="new-password")
                confirm = st.text_input("Confirm new password", type="password", key="auth-rs-confirm", autocomplete="new-password")
                go = st.form_submit_button("Reset password", type="primary", use_container_width=True)
            if go:
                result = auth_service.reset_password(email, code, password, confirm)
                if result.ok and result.user:
                    st.session_state[_PENDING] = {
                        "mode": "reset", "user": result.user, "code": result.recovery_code, "adopted": False,
                    }
                    st.session_state[_NOTICE] = ("success", "Your password was changed. Sign in with the new password.", "Password updated")
                    st.rerun()
                _errors(result, "Couldn't reset your password")


def notice_for_next_run(kind: str, message: str, title: str | None = None) -> None:
    st.session_state[_NOTICE] = (kind, message, title)
