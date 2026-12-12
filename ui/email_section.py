"""The email part of an application: generate with AI, edit, preview, and send after an explicit confirmation.

Shared by Application History (views/applications.py) and Step 4 (views/generate_send.py), so both run the same,
tested logic. Nothing here sends anything by itself: an email leaves only from the "Confirm & Send" click, and
the saved text is exactly what is sent. Editing, previewing and saving never call the AI.
"""

from __future__ import annotations

import streamlit as st

from core.errors import EmailSendError, SmartApplyError
from core.models import APPLICATION_STATUS_DRAFT, Application, status_label
from services import jd_analysis_service
from services import email_draft_service as drafts
from services import email_generation_service as emailgen
from services import email_sending_service as sender
from ui import email_editor as ee
from ui import email_widgets as ew
from ui import send_widgets as sw
from ui import state
from ui.components import notice, processing, section_header
from ui.navigation import go_to


# ----------------------------------------------------------------- callbacks


def _save_email(app_id: str) -> None:
    """Save the edited subject/body (explicit user action; no AI call, nothing is sent)."""
    subject, body = ee.current_values(app_id)
    try:
        outcome = drafts.save_email_edits(app_id, subject, body)
    except SmartApplyError as exc:
        ee.set_errors(app_id, [exc.user_message])
        return

    if not outcome.ok:
        ee.set_errors(app_id, outcome.errors)
        return

    ee.clear_errors(app_id)
    if outcome.changed:
        state.set_flash("success", "Changes saved. The email is still a draft and has not been sent.")
    else:
        state.set_flash("info", "There are no changes to save.")


def _discard_email(app_id: str, saved_subject: str, saved_body: str) -> None:
    ee.discard_to(app_id, saved_subject, saved_body)
    state.set_flash("info", "Unsaved changes discarded. Showing your last saved email.")


def _start_regenerate(app_id: str) -> None:
    ee.set_confirm(app_id, True)
    sw.set_confirm(app_id, False)


def _start_send(app_id: str) -> None:
    """Only opens the confirmation panel. Nothing is sent by this click."""
    sw.set_confirm(app_id, True)
    ee.set_confirm(app_id, False)


def _cancel_send(app_id: str) -> None:
    sw.set_confirm(app_id, False)


# ------------------------------------------------------- email: generate + edit


def _run_generation(app: Application, regenerate: bool) -> None:
    """Generate the email (the only place the email LLM is called), then reload with a banner."""
    try:
        with processing(
            "Writing a new version of your email..." if regenerate else "Writing your application email...",
            "Using your profile, resume and the job details. This can take a few seconds.",
        ):
            emailgen.generate_email(app, regenerate=regenerate)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't generate the email")
        return

    ee.reset_draft(app.id)  # the editor reloads from the new saved email
    ee.clear_errors(app.id)
    ee.set_confirm(app.id, False)
    sw.set_confirm(app.id, False)
    state.set_flash(
        "success",
        "A new version of the email was written. Nothing has been sent."
        if regenerate
        else "Email generated. Review and edit it below. Nothing has been sent.",
    )
    st.rerun()


def _confirm_message(dirty: bool, edited: bool) -> str:
    if dirty:
        return "Your current edits have not been saved. Regenerating will replace them. Continue?"
    if edited:
        return "Regenerating will replace your current email draft, including the edits you saved. Continue?"
    return "Generate a new AI version of this email? Regenerating will replace your current email draft."


# ------------------------------------------------------------------- sending


def _run_send(app: Application) -> None:
    """Send the saved email. Runs ONLY from the "Confirm & Send" click.

    The confirmation is closed first, so a queued repeat click can't send twice.
    """
    sw.set_confirm(app.id, False)
    try:
        with processing(
            "Sending your application...",
            "Connecting to your mail server. This can take a few seconds.",
        ):
            receipt = sender.send_application(app.id)
    except EmailSendError as exc:
        if exc.category == "record":
            notice("error", exc.user_message, title="Email sent, but the status wasn't saved")
        else:
            notice(
                "error",
                f"{exc.user_message} The application is still a draft, so you can fix the problem and try again.",
                title="Email not sent",
            )
        return
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't send the email")
        return

    ee.reset_draft(app.id)
    ee.clear_errors(app.id)
    ee.set_confirm(app.id, False)
    state.set_flash(
        "success",
        f"Application email sent successfully to {receipt.recipient} "
        f"for {receipt.job_role} at {receipt.company}.",
        title="Application sent",
    )
    st.rerun()


def render_send_section(app: Application, dirty: bool) -> None:
    st.divider()
    section_header(
        "Send application",
        "Review the saved email above, then send it. Nothing is sent until you confirm.",
    )

    try:
        readiness = sender.get_send_readiness(app.id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't check whether the email can be sent")
        return

    if readiness.problems:
        notice("warning", "Fix the following before sending:", items=readiness.problems, title="Can't send yet")
    if not readiness.configured:
        st.caption("Connect your Gmail account in Step 3 (Gmail & Job Details), or configure SMTP in the .env file.")
    if dirty:
        notice(
            "info",
            "You have unsaved changes. Save or discard them first. Only the saved version of the email is sent.",
        )

    can_send = readiness.ready and not dirty and not ee.is_confirming(app.id)
    st.button(
        "Send Application",
        type="primary",
        disabled=not can_send,
        on_click=_start_send,
        args=(app.id,),
        key=f"em-send-{app.id}",
    )

    if not sw.is_confirming(app.id):
        return
    if dirty or not readiness.ready:  # something changed since the panel was opened: ask again
        sw.set_confirm(app.id, False)
        return

    details = [
        f"Subject: {readiness.subject}",
        f"From: {readiness.sender}" + (f" ({readiness.provider_label})" if readiness.provider_label else ""),
    ]
    details.append(
        f"Attachment: {readiness.attachment_filename}" if readiness.attachment_filename else "Attachment: none"
    )
    if readiness.attachment_note:
        details.append(readiness.attachment_note)
    notice(
        "warning",
        f"Are you sure you want to send this application email to {readiness.recipient}?",
        title="Confirm sending",
        items=details,
    )
    cancel_col, go_col, _spacer = st.columns([1, 1.6, 2.4])
    cancel_col.button(
        "Cancel",
        on_click=_cancel_send,
        args=(app.id,),
        key=f"em-send-cancel-{app.id}",
        use_container_width=True,
    )
    if go_col.button(
        "Confirm & Send",
        type="primary",
        key=f"em-send-go-{app.id}",
        use_container_width=True,
    ):
        _run_send(app)


def render_email_editor(app: Application, email, can_generate: bool) -> None:
    """Preview + edit the saved email. Nothing here calls the LLM except the confirmed regeneration."""
    try:
        attachment = drafts.get_attachment(app)
    except SmartApplyError as exc:
        attachment = None
        notice("error", exc.user_message, title="Couldn't check the resume attachment")

    # Load the saved email into the editor only when it changed; never overwrite the user's edits.
    ee.sync_draft(app.id, email.subject, email.body, ee.draft_version(email))
    subject_now, body_now = ee.current_values(app.id)
    dirty = drafts.is_dirty(email, subject_now, body_now)

    ee.status_row(status_label(app.status), email.email_style, email.manually_edited, dirty)
    ee.attachment_notices(attachment)

    edit_tab, preview_tab = st.tabs(["Edit", "Preview"])
    with edit_tab:
        ee.edit_fields(app.id, app.recruiter_email, attachment)
    with preview_tab:
        ee.preview_card(
            app.recruiter_email,
            drafts.normalize_subject(subject_now),
            drafts.normalize_body(body_now),
            attachment,
        )

    errors = ee.get_errors(app.id)
    if errors:
        notice("error", "Please fix the following:", items=errors)

    save_col, discard_col, regen_col, _spacer = st.columns([1.2, 1.8, 1.6, 1.4])
    save_col.button(
        "Save Changes",
        type="primary",
        on_click=_save_email,
        args=(app.id,),
        key=f"em-save-{app.id}",
        use_container_width=True,
    )
    discard_col.button(
        "Discard Unsaved Changes",
        on_click=_discard_email,
        args=(app.id, email.subject, email.body),
        key=f"em-discard-{app.id}",
        use_container_width=True,
    )
    regen_col.button(
        "Regenerate with AI",
        disabled=not can_generate,
        on_click=_start_regenerate,
        args=(app.id,),
        key=f"em-regenerate-{app.id}",
        use_container_width=True,
    )

    if ee.is_confirming(app.id):
        notice("warning", _confirm_message(dirty, email.manually_edited), title="Replace your email draft?")
        cancel_col, go_col, _spacer2 = st.columns([1, 1.6, 2.4])
        cancel_col.button(
            "Cancel",
            on_click=ee.set_confirm,
            args=(app.id, False),
            key=f"em-regen-cancel-{app.id}",
            use_container_width=True,
        )
        if go_col.button(
            "Continue & Regenerate",
            type="primary",
            key=f"em-regen-go-{app.id}",
            use_container_width=True,
        ):
            _run_generation(app, regenerate=True)

    render_send_section(app, dirty)

    st.caption(
        "Editing, previewing and saving are instant and never use AI. Nothing is sent automatically: "
        "an email is sent only after you click Send Application and confirm. "
        "To change the email style, edit the application."
    )


def render_sent(app: Application) -> None:
    """Read-only view for an application whose email was sent."""
    section_header("Application Email", "This application's email has been sent.")
    try:
        record = sender.get_sent_record(app.id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load the sent email")
        record = None
    sw.sent_view(app, record)
    st.caption("A sent email can't be edited or sent again. You can still track the application's status above.")


def render_closed_draft(app: Application) -> None:
    """An application marked Follow-up / Interview / Selected / Rejected without ever being sent."""
    section_header("Application Email", "This application was never sent.")
    notice(
        "info",
        f"This application is marked {status_label(app.status)}, but its email was never sent. "
        "Set the status back to Draft above if you want to edit, regenerate or send the email.",
    )
    try:
        email = emailgen.get_saved_email(app.id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load the email draft")
        return
    if email is None:
        st.caption(drafts.NO_EMAIL_MESSAGE)
        return
    ew.email_card(email, app.recruiter_email)


def render_email(app: Application) -> None:
    if app.was_sent:
        render_sent(app)
        return
    if app.status != APPLICATION_STATUS_DRAFT:
        render_closed_draft(app)
        return

    section_header(
        "AI Application Email",
        "A personalized draft you can review, edit and send. It is never sent automatically.",
    )

    try:
        status = emailgen.get_email_status(app)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't check email readiness")
        return

    ready = status.readiness
    ew.email_glance(ready)

    if not ready.has_profile:
        notice("warning", emailgen.PROFILE_REQUIRED_MESSAGE, title="Profile needed")
        if st.button("Go to My Profile", type="primary", key=f"em-profile-{app.id}"):
            go_to("profile")
    if not ready.api_configured:
        notice("warning", emailgen.API_REQUIRED_MESSAGE, title="AI not configured")
    if ready.has_profile and not ready.has_resume:
        notice(
            "info",
            "No resume file is available, so the email won't mention an attachment. "
            "Upload one in Step 2 (Upload Resume).",
        )
    if ready.jd_state in (jd_analysis_service.STATE_READY, jd_analysis_service.STATE_STALE):
        st.caption(
            "The job description will be analyzed automatically the first time you generate, "
            "then saved for reuse."
        )

    can_generate = ready.has_profile and ready.api_configured
    email = status.email

    if email is None:
        notice("info", drafts.NO_EMAIL_MESSAGE)
        if can_generate and st.button(
            "Generate Application Email", type="primary", key=f"em-generate-{app.id}"
        ):
            _run_generation(app, regenerate=False)
        return

    if status.stale:
        notice(
            "info",
            "Your profile, resume or application details changed since this email was written. "
            "Regenerate it to include the changes.",
            title="Email may be out of date",
        )

    render_email_editor(app, email, can_generate)
