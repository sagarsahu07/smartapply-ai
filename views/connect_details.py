"""Step 3: Gmail connection and the company / job details, together on one page.

The Gmail card reuses the existing Google sign-in panel (connect, test, disconnect; tokens stay encrypted in the
service layer). The job card saves the application as a DRAFT: company, recruiter email, job title and job
description are required and validated, and everything else (job URL, notes, email style, resume) is optional and
tucked away. Nothing is generated or sent from this page.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from core.models import DEFAULT_EMAIL_STYLE, EMAIL_STYLE_HINTS, EMAIL_STYLES
from services import application_service
from ui import application_widgets as aw
from ui import state, workflow
from ui.components import card, notice, page_header, processing, section_header
from ui.gmail_panel import gmail_panel
from ui.navigation import go_to
from ui.resume_selector import default_resume_id, resume_selector

aw.inject_application_css()
page_header("Step 3: Gmail & Job Details", "Connect your Gmail account, then tell us about the job you are applying for.")
progress = workflow.get_progress()
workflow.step_header(3, progress)

gmail_flash = st.session_state.pop("gmail_flash", None)  # the result of the Google redirect (set in app.py)
if gmail_flash:
    ok, message = gmail_flash
    notice("success" if ok else "error", message, title="Gmail connected" if ok else "Gmail not connected")
flash = state.pop_flash()
if flash:
    notice(flash[0], flash[1], title=flash[2])

if not progress.has_profile:
    notice(
        "warning",
        "The email is written from your profile, so complete Step 1 before generating it. You can still save the job now.",
        title="Profile not completed yet",
    )
    if st.button("Go to Step 1: My Profile", key="cd-go-profile"):
        go_to("profile")
elif not progress.has_resume:
    notice(
        "info",
        "No resume uploaded yet. The email will still be written from your profile; upload a PDF in Step 2 to attach it.",
        title="No resume yet",
    )
    if st.button("Go to Step 2: Upload Resume", key="cd-go-resume"):
        go_to("resumes")

# ------------------------------------------------------------- Gmail connection

with card("cd-gmail"):
    section_header("Gmail connection", "Send your application emails from your own Gmail account.")
    gmail_panel("connect")
    if progress.gmail_connected:
        st.caption(f"Applications will be sent from {progress.gmail_email}.")
    elif progress.can_send:
        st.caption("Gmail is not connected, but sending is set up another way (SMTP in the .env file).")

# --------------------------------------------------------------- job details


def _current_application():
    app_id = progress.application_id
    if not app_id:
        return None
    try:
        return application_service.get_application(app_id)
    except SmartApplyError:
        return None


current = _current_application()

if current is not None and current.was_sent:
    with card("cd-sent"):
        section_header("Job details", f"{current.job_role} · {current.company_name}")
        notice("success", "This application has already been sent, so it can't be changed.", title="Application sent")
        left, right, _spacer = st.columns([1.6, 1.6, 2])
        if left.button("Start a new application", type="primary", key="cd-new-after-sent"):
            workflow.start_new_application()
            st.rerun()
        if right.button("View in Application History", key="cd-history-after-sent"):
            state.set_app_selection(current.id, "view")
            go_to("history")
    st.stop()

editing = current is not None
try:
    options = application_service.list_resume_options()
except SmartApplyError:
    options = []

initial = aw.initial_from_application(current) if editing else aw.blank_initial(default_resume_id(options))
nonce = workflow.form_nonce()
prefix = f"jd{nonce}-{current.id if editing else 'new'}"

with card("cd-job"):
    section_header(
        "Company & job details",
        "Update the details below, then continue." if editing else "Everything with * is required.",
    )
    if editing:
        notice("info", f"You are editing the saved draft for {current.job_role} at {current.company_name}.")
        if st.button("Start a new application instead", key="cd-start-new"):
            workflow.start_new_application()
            st.rerun()

    with st.form(f"{prefix}_form"):
        col_company, col_role = st.columns(2)
        company = col_company.text_input(
            "Company name *", value=initial.get("company_name", ""), key=f"{prefix}_company", placeholder="e.g., Acme Technologies"
        )
        role = col_role.text_input(
            "Job title / position *", value=initial.get("job_role", ""), key=f"{prefix}_role", placeholder="e.g., GenAI Engineer Intern"
        )
        recruiter = st.text_input(
            "Recruiter email *", value=initial.get("recruiter_email", ""), key=f"{prefix}_email", placeholder="careers@company.com"
        )
        description = st.text_area(
            "Job description *",
            value=initial.get("job_description", ""),
            key=f"{prefix}_description",
            height=220,
            placeholder="Paste the job description here. The AI uses it to tailor your email.",
        )
        with st.expander("More options (optional)"):
            job_url = st.text_input("Job URL", value=initial.get("job_url", ""), key=f"{prefix}_url", placeholder="https://company.com/careers/123")
            message = st.text_area(
                "Additional notes",
                value=initial.get("additional_message", ""),
                key=f"{prefix}_message",
                height=90,
                placeholder="e.g., I found this opportunity through LinkedIn.",
            )
            style_value = initial.get("email_style") or DEFAULT_EMAIL_STYLE
            style = st.selectbox(
                "Email style",
                EMAIL_STYLES,
                index=EMAIL_STYLES.index(style_value) if style_value in EMAIL_STYLES else 0,
                key=f"{prefix}_style",
                help="\n".join(f"- **{name}**: {EMAIL_STYLE_HINTS[name]}" for name in EMAIL_STYLES),
            )
            saved_resume_id = initial.get("resume_id", "")
            keep = (saved_resume_id, initial.get("resume_filename", "")) if saved_resume_id else None
            resume_id = resume_selector(options, selected_id=saved_resume_id, key=f"{prefix}_resume", keep_current=keep)
        submitted = st.form_submit_button(
            "Save changes & continue" if editing else "Save & continue to Step 4", type="primary", use_container_width=True
        )

    if submitted:
        values = {
            "company_name": company,
            "recruiter_email": recruiter,
            "job_role": role,
            "job_url": job_url,
            "job_description": description,
            "additional_message": message,
            "email_style": style,
            "resume_id": resume_id,
        }
        try:
            with processing("Saving your job details...", "This only takes a moment."):
                outcome = (
                    application_service.update_application(current.id, values)
                    if editing
                    else application_service.create_application(values)
                )
        except SmartApplyError as exc:
            notice("error", exc.user_message, title="Couldn't save the job details")
        else:
            if not outcome.ok or outcome.application is None:
                notice("error", "Please fix the following (your entries are kept):", items=outcome.errors)
            else:
                workflow.set_current_application(outcome.application.id)
                state.set_flash(
                    "success",
                    "Job details saved. Generate your email below. Nothing has been sent."
                    if not (editing and not outcome.changed)
                    else "Your job details are unchanged. Continue below.",
                    title="Step 3 complete",
                )
                go_to("send")
