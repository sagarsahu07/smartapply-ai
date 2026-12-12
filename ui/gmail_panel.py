"""The Gmail connection panel, shared by Settings and step 3 (Gmail & Job Details).

Shows one of: Connected (with the address, a test button and Disconnect), Not connected (with Connect Gmail),
Connection failed / reconnect needed, or "not available" when the person who installed SmartApply has not set up
Google sign-in. Technical details (missing settings, callback address) are tucked into an expander.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from services import app_service as svc
from services import email_sending_service as sender
from ui.components import badge, disabled_hint, notice, processing, toast

WHY = (
    "Connecting Gmail lets SmartApply send your application emails from your own address. You sign in on Google's "
    "own page: SmartApply never sees your password, asks only for permission to send email, and can't read your "
    "mailbox. Nothing is ever sent until you press Send."
)


def gmail_panel(prefix: str = "settings") -> None:
    def key(name: str) -> str:
        return name if prefix == "settings" else f"{name}-{prefix}"

    gmail = svc.get_gmail_status()
    st.caption(WHY)

    if gmail.state in ("not_configured", "blocked"):
        badge("Not available", "warning")
        notice(
            "info",
            "Gmail sign-in hasn't been set up for this installation, so emails can't be sent from here yet. "
            "You can still generate, edit and copy emails.",
            title="Gmail isn't available",
        )
    elif gmail.connected:
        badge("Connected", "success")
        st.text_input("Connected Gmail account", value=gmail.email, disabled=True, key=f"{prefix}-gmail-address")
        test_col, disconnect_col = st.columns(2)
        with test_col:
            if st.button("Test Gmail connection", key=f"{prefix}-test-gmail"):
                with processing("Checking your Gmail connection...", "Nothing will be sent."):
                    result = sender.check_email_connection(force="gmail_oauth")
                if result.ok:
                    notice("success", result.message, title="Connected")
                else:
                    notice("error", result.message, title="Connection problem")
        with disconnect_col:
            with st.popover("Disconnect Gmail", icon=":material/link_off:"):
                st.caption("SmartApply will stop sending from this account and ask Google to revoke its access.")
                confirmed = st.checkbox("Yes, disconnect Gmail", key=key("confirm-disconnect-gmail"))
                if st.button("Disconnect now", type="primary", disabled=not confirmed, key=key("btn-disconnect-gmail")):
                    try:
                        result = svc.disconnect_gmail()
                    except SmartApplyError as exc:
                        toast(exc.user_message, "error")
                    else:
                        st.session_state.pop("gmail_auth_url", None)
                        toast(result.message, "success" if result.revoked is not False else "info")
                        st.rerun()
    else:
        if gmail.state == "needs_reconnect":
            badge("Connection failed", "error")
            notice(
                "warning",
                f"Google no longer accepts the saved connection{' for ' + gmail.email if gmail.email else ''}. This "
                "happens when access was revoked, the Google password changed, or (while the Google app is in Testing "
                "mode) after 7 days. Connect again to keep sending.",
                title="Gmail needs to be reconnected",
            )
        else:
            badge("Not connected", "neutral")
        if gmail.connect_problem:
            notice("warning", gmail.connect_problem, title="Connecting is blocked right now")
        else:
            label = "Connect Gmail" if gmail.state == "not_connected" else "Reconnect Gmail"
            if st.button(label, type="primary", key=f"{prefix}-connect-gmail"):
                try:
                    st.session_state["gmail_auth_url"] = svc.begin_gmail_connect()
                except SmartApplyError as exc:
                    st.session_state.pop("gmail_auth_url", None)
                    notice("error", exc.user_message, title="Couldn't start the connection")
            auth_url = st.session_state.get("gmail_auth_url")
            if auth_url:
                st.link_button("Continue to Google", auth_url)
                st.caption(
                    "Google opens in a new tab. After you approve, you are brought back to SmartApply and signed in "
                    "again automatically. The link works once and expires in 10 minutes."
                )

    with st.expander("Technical details"):
        if gmail.problem:
            disabled_hint(f"{gmail.problem}. See docs/GMAIL_OAUTH_SETUP.md, then restart the app.")
        st.caption(f"Sending mode: {gmail.provider_mode} (EMAIL_PROVIDER). Callback address: {gmail.redirect_uri}")
