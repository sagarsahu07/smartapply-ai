"""Settings page. Layout only, except the AI/email connection tests, profile reset and history delete.

Shows configuration status without ever showing a secret value, plus a plain-language
description of what is stored and what leaves this device.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from core import identity
from services import app_service as svc
from services import auth_service
from services import application_service, profile_service
from services import email_sending_service as sender
from ui import state
from ui.gmail_panel import gmail_panel
from ui.components import (
    badge,
    card,
    disabled_hint,
    notice,
    page_header,
    processing,
    section_header,
    text_block,
    toast,
)


def _local_only() -> bool | None:
    """True if the app only accepts connections from this computer, False if not, None if unknown."""
    try:
        address = st.get_option("server.address")
    except Exception:  # noqa: BLE001 - never break the page for a diagnostic
        return None
    return str(address or "").strip().lower() in ("localhost", "127.0.0.1", "::1")


def _errors_hidden() -> bool | None:
    try:
        value = st.get_option("client.showErrorDetails")
    except Exception:  # noqa: BLE001
        return None
    return str(value).strip().lower() in ("none", "false")


def _status_row(label: str, ok: bool | None, ok_text: str, bad_text: str, unknown_text: str = "Unknown") -> None:
    text_col, badge_col = st.columns([3, 2], vertical_alignment="center")
    text_col.write(label)
    with badge_col:
        if ok is None:
            badge(unknown_text, "neutral")
        elif ok:
            badge(ok_text, "success")
        else:
            badge(bad_text, "warning")


page_header("Settings", "Check your email and AI connections, see what data is stored, and manage your data.")

flash = st.session_state.pop("gmail_flash", None)  # result of the Google redirect (set in app.py)
if flash:
    notice("success" if flash[0] else "error", flash[1], title="Gmail connected" if flash[0] else "Gmail not connected")
    if flash[0]:
        st.session_state.pop("gmail_auth_url", None)

email_settings = svc.get_email_settings()
gmail = svc.get_gmail_status()
ai = svc.get_ai_settings()

# --- Account
if identity.login_required():
    with card("settings-account"):
        section_header("Account", "Change your password. You will get a new recovery code afterwards.")
        with st.form("change-password-form", clear_on_submit=True):
            current_pw = st.text_input("Current password", type="password", key="cp-current")
            new_pw = st.text_input("New password", type="password", key="cp-new")
            confirm_pw = st.text_input("Confirm new password", type="password", key="cp-confirm")
            changed = st.form_submit_button("Change password", type="primary")
        if changed:
            outcome = auth_service.change_password(identity.current_user_id(), current_pw, new_pw, confirm_pw)
            if outcome.ok:
                st.success("Password changed.")
                st.markdown("Your **new recovery code** is below. It is shown once. The old code no longer works.")
                st.code(outcome.recovery_code, language=None)
            else:
                for message in outcome.errors:
                    st.error(message)

# --- Gmail
with card("settings-gmail"):
    section_header("Gmail connection", "Send your application emails from your own Gmail account.")
    gmail_panel("settings")

# --- Email sending (SMTP)
with card("settings-email"):
    section_header(
        "SMTP (optional fallback)",
        "Only needed if you don't use Gmail sign-in above. Settings and credentials are read from your "
        ".env file and are never shown here.",
    )
    st.text_input("Provider", value=email_settings.provider, disabled=True, key="settings-email-provider")
    host_col, port_col = st.columns(2)
    host_col.text_input("SMTP host", value=email_settings.host, disabled=True, key="settings-smtp-host")
    port_col.text_input(
        "SMTP port · security",
        value=f"{email_settings.port} · {email_settings.security}",
        disabled=True,
        key="settings-smtp-port",
    )
    st.text_input(
        "Sender address",
        value=email_settings.sender,
        placeholder="Set SMTP_USERNAME (or EMAIL_FROM) in your .env file",
        disabled=True,
        key="settings-sender-email",
    )
    st.caption("Connection status")
    if email_settings.configured:
        badge("SMTP configured", "success")
    else:
        badge("SMTP configuration required", "warning")
        disabled_hint(
            "Missing in .env: " + ", ".join(email_settings.missing) + ". Add them and restart the app."
            if email_settings.missing
            else "Check your SMTP settings in the .env file."
        )

    if st.button(
        "Test email connection",
        key="settings-test-email",
        disabled=not email_settings.configured,
    ):
        with processing("Contacting your mail server...", "Signing in only. No email will be sent."):
            email_result = sender.check_email_connection(force="smtp")
        if email_result.ok:
            notice("success", email_result.message, title="Connected")
        else:
            notice("error", email_result.message, title="Connection failed")

# --- AI settings
with card("settings-ai"):
    section_header("AI settings", "The model is controlled by GROQ_MODEL in your .env file.")
    st.text_input("AI model", value=ai.model, disabled=True, key="settings-ai-model")
    st.selectbox("Default email style", svc.EMAIL_TONES, key="settings-default-tone")
    st.caption("API key status")
    if ai.api_key_configured:
        badge("Configured", "success")
    else:
        badge("Missing", "danger")
        disabled_hint("Add GROQ_API_KEY to your .env file to enable the connection test.")

    if st.button("Test AI connection", key="settings-test-ai", disabled=not ai.api_key_configured):
        with processing("Contacting Groq...", "This usually takes a second."):
            result = svc.check_ai_connection()
        if result.ok:
            notice("success", f"{result.message} ({result.latency_ms} ms)", title="Connected")
        else:
            notice("error", result.message, title="Connection failed")

# --- Security & privacy
with card("settings-security"):
    section_header(
        "Security & privacy",
        "A quick check of how this installation is set up. Secret values are never displayed.",
    )
    _status_row(
        "Only this computer can open the app",
        _local_only(),
        "Yes (localhost only)",
        "No: other devices may connect",
    )
    _status_row(
        "Technical error details hidden in the browser",
        _errors_hidden(),
        "Yes",
        "No: tracebacks may be shown",
    )
    _status_row("Groq API key", ai.api_key_configured, "Configured", "Missing")
    _status_row("Gmail connection", gmail.connected, "Connected", "Not connected")
    _status_row("SMTP settings (optional)", email_settings.configured, "Configured", "Not configured")

    if _local_only() is False:
        notice(
            "warning",
            "SmartApply has no login. Anyone who can reach this app could view your data and send "
            "email from your account. Set address = \"localhost\" under [server] in "
            ".streamlit/config.toml and restart.",
            title="App is reachable from other devices",
        )

    with st.expander("What is stored, and what leaves this device"):
        st.markdown(
            "**Stored on this computer only** (in the `data/` folder, not uploaded anywhere by the app): "
            "your profile, your resume PDFs and their extracted text, job applications, email drafts, "
            "sent-email copies and follow-ups. Data is **not encrypted**; protect the computer itself.\n\n"
            "**Sent to Groq (the AI service)** only when you click an AI action: for resume analysis, the "
            "resume text; for job analysis, the job description; for emails and follow-ups, a short summary "
            "of the facts needed (your name, relevant skills, projects, the role and company). Raw PDFs "
            "are never sent. Nothing is sent to Groq when you simply browse.\n\n"
            "**Sent to Google (Gmail)** only when you confirm Send: the email text and, if attached, the "
            "resume PDF go to the Gmail API as your own account. Connecting Gmail exchanges a one-time code with "
            "Google; the resulting tokens are stored **encrypted** (Fernet) in the local database and are removed "
            "when you disconnect or reset your profile.\n\n"
            "**Sent to your SMTP server** (only if you use SMTP) when you confirm Send: the same email.\n\n"
            "**Secrets:** your API key and mail password live only in your `.env` file. They are not "
            "stored in the database, not shown here and not written to logs.\n\n"
            "**Deleting data:** *Delete application history* removes every application with its job "
            "analysis, email draft, sent copy and follow-ups. *Reset profile* removes your profile and all "
            "resumes (files and analysis); applications are kept. Logs hold no email or resume text."
        )

# --- Danger zone
with card("danger-zone"):
    section_header("Danger zone", "These actions can't be undone.")

    reset_text, reset_action = st.columns([3, 1], vertical_alignment="center")
    with reset_text:
        text_block(
            "Reset profile",
            "Deletes your saved profile, ALL uploaded resumes (files and analysis) and your Gmail connection "
            "from this device (access is also revoked at Google). Your applications are kept, but their "
            "resume files will no longer be available.",
        )
    with reset_action:
        with st.popover("Reset profile", icon=":material/restart_alt:"):
            confirm_reset = st.checkbox("I understand this can't be undone", key="confirm-reset-profile")
            if st.button("Reset now", type="primary", disabled=not confirm_reset, key="btn-reset-profile"):
                try:
                    profile_service.reset_profile()
                except SmartApplyError as exc:
                    toast(exc.user_message, "error")
                else:
                    state.clear_profile_draft()
                    state.set_mode("view")
                    toast("Profile and resumes deleted.", "success")

    delete_text, delete_action = st.columns([3, 1], vertical_alignment="center")
    with delete_text:
        text_block(
            "Delete application history",
            "Removes all saved applications, including their email drafts and sent records. "
            "Your profile and resume are not affected.",
        )
    with delete_action:
        with st.popover("Delete history", icon=":material/delete:"):
            confirm_delete = st.checkbox("I understand this can't be undone", key="confirm-delete-history")
            if st.button("Delete now", type="primary", disabled=not confirm_delete, key="btn-delete-history"):
                try:
                    removed = application_service.delete_all_applications()
                except SmartApplyError as exc:
                    toast(exc.user_message, "error")
                else:
                    state.set_app_selection(None, "list")
                    state.clear_created_application()
                    if removed:
                        toast(f"Deleted {removed} application(s).", "success")
                    else:
                        toast("There is no application history to delete.", "info")
