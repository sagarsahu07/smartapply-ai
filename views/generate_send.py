"""Step 4: generate the email with AI, review and edit it, preview it, and send it after a final confirmation.

This page only chooses WHICH application to work on (the one saved in Step 3, or any saved draft) and then hands over
to ui/email_section.py, the same tested code Application History uses:
  - the AI writes the email only when "Generate Application Email" is pressed;
  - editing, previewing and saving never call the AI;
  - an email is sent only after "Send Application" and then "Confirm & Send"; the saved text is sent exactly;
  - an application that was sent can't be sent again.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from services import application_service
from ui import application_widgets as aw
from ui import email_editor as ee
from ui import email_section as es
from ui import email_widgets as ew
from ui import state, workflow
from ui.components import card, notice, page_header, section_header
from ui.navigation import go_to
from ui.profile_widgets import format_date

aw.inject_application_css()
ew.inject_email_css()
ee.inject_editor_css()

page_header("Step 4: Generate & Send", "Let the AI write your email, review it, and send it when you are happy with it.")
progress = workflow.get_progress()
workflow.step_header(4, progress)

flash = state.pop_flash()
if flash:
    notice(flash[0], flash[1], title=flash[2])


def _pick_application() -> None:
    """No application in progress: offer the saved drafts, or send the user to Step 3."""
    try:
        drafts = application_service.list_application_views(
            "", "Draft", application_service.SORT_UPDATED, limit=25
        )
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load your drafts")
        return

    with card("gs-pick"):
        section_header("Choose an application", "Pick the job you want to write an email for.")
        if not drafts:
            notice("info", "You have no saved job details yet. Add the company and job in Step 3 first.", title="Nothing to send yet")
            if st.button("Go to Step 3: Gmail & Job Details", type="primary", key="gs-go-connect"):
                go_to("connect")
            return
        labels = {view.application.id: f"{view.application.job_role} · {view.application.company_name}" for view in drafts}
        chosen = st.selectbox("Saved drafts", list(labels), format_func=lambda key: labels[key], key="gs-draft-choice")
        left, right, _spacer = st.columns([1.4, 1.8, 2])
        if left.button("Use this application", type="primary", key="gs-use-draft"):
            workflow.set_current_application(chosen)
            st.rerun()
        if right.button("Add a new job instead", key="gs-new-job"):
            go_to("new_application")


app = None
if progress.application_id:
    try:
        app = application_service.get_application(progress.application_id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load the application")

if app is None:
    _pick_application()
    st.stop()

# ---------------------------------------------------------------- the job

with card("gs-job"):
    head, change = st.columns([4, 1.4], vertical_alignment="center")
    with head:
        section_header(f"{app.job_role} · {app.company_name}", f"To: {app.recruiter_email} · Saved {format_date(app.created_at)}")
    with change:
        if not app.was_sent and st.button("Edit job details", key="gs-edit-job", use_container_width=True):
            go_to("connect")

# ------------------------------------------------------- the email, or what happened to it

es.render_email(app)

if app.was_sent:
    left, right, _spacer = st.columns([1.6, 1.8, 2])
    if left.button("Start another application", type="primary", key="gs-another"):
        go_to("new_application")
    if right.button("View Application History", key="gs-history"):
        state.set_app_selection(app.id, "view")
        go_to("history")
else:
    st.caption("Want to apply somewhere else? Your saved job stays in Application History.")
