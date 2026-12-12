"""Dashboard: a welcome, the status of your setup and your recent applications. Nothing else.

Hero (saved name, headline, "Start New Application"), the four workflow steps, three status cards (profile, resume,
Gmail) and the latest applications. Everything shown comes from stored data and every button does something real;
nothing here calls the AI, sends an email or changes an application. The follow-up assistant opens inside this page
(it is not a sidebar page) and only when there is something to follow up.
"""

from __future__ import annotations

import runpy
from pathlib import Path

import streamlit as st

from core import identity
from core.errors import SmartApplyError
from services import application_service, follow_up_service, profile_service
from ui import dashboard_home as dh
from ui import state, workflow
from ui.components import card, notice
from ui.navigation import WORKSPACE_KEY, go_to
from ui.profile_widgets import format_date

RECENT_LIMIT = 5

# --- Workspace: the follow-up assistant, shown inside the Dashboard
if st.session_state.get(WORKSPACE_KEY) == "follow_ups":
    if st.button("Back to Dashboard", key="ws-back", icon=":material/arrow_back:"):
        st.session_state.pop(WORKSPACE_KEY, None)
        st.rerun()
    runpy.run_path(str(Path(__file__).resolve().parent / "follow_ups.py"), run_name="__main__")
    st.stop()

dh.inject_css()
user = identity.current_user()
progress = workflow.get_progress()
profile = profile_service.try_get_candidate_profile()
saved_name = (profile.full_name if profile is not None else "") or (user.name if user else "")
first_name = saved_name.split()[0] if saved_name.strip() else ""


def _start_new_application() -> None:
    """Straight to the first step that still needs doing; otherwise to a fresh job-details form."""
    target = progress.next_step
    if target in (1, 2):
        go_to(workflow.STEP_ROUTES[target])
    go_to("new_application")


# --- 1. Hero
with st.container(key="sa-hero"):
    st.markdown(dh.hero_html(first_name), unsafe_allow_html=True)
    cta, _spacer = st.columns([1.5, 3.5])
    if cta.button("Start New Application", type="primary", key="dash-new-application", icon=":material/add:", use_container_width=True):
        _start_new_application()

# --- 2. The four steps and their state
dh.section("Your workflow", "Four steps from profile to a sent application.")
workflow.step_header(0, progress)

# --- 3. Status of profile, resume and Gmail
profile_ok = progress.has_profile and progress.profile_percent >= 100
card_profile, card_resume, card_gmail = st.columns(3, gap="medium")
with card_profile:
    with st.container(key="sa-st-profile"):
        if not progress.has_profile:
            chip, kind, text = "Not started", "todo", "Add your details once. Every email is written from them."
        else:
            chip, kind = f"{progress.profile_percent}% complete", ("ok" if profile_ok else "info")
            text = saved_name or "Your profile is saved."
        st.markdown(dh.status_card_html("user", "Profile", text, chip, kind), unsafe_allow_html=True)
        if st.button("Edit profile" if progress.has_profile else "Create profile", key="st-profile", use_container_width=True):
            go_to("profile")
with card_resume:
    with st.container(key="sa-st-resume"):
        if progress.has_resume:
            chip, kind, text = "Uploaded", "ok", progress.resume_name or "Your resume is saved."
        else:
            chip, kind, text = "Needed", "todo", "Upload a PDF resume to attach to your emails."
        st.markdown(dh.status_card_html("doc", "Resume", text, chip, kind), unsafe_allow_html=True)
        if st.button("Manage resume" if progress.has_resume else "Upload resume", key="st-resume", use_container_width=True):
            go_to("resumes")
with card_gmail:
    with st.container(key="sa-st-gmail"):
        if progress.gmail_connected:
            chip, kind, text, label = "Connected", "ok", progress.gmail_email, "Manage Gmail"
        elif progress.can_send:
            chip, kind, text, label = "Not connected", "info", "Sending is set up another way (SMTP).", "Connect Gmail"
        else:
            chip, kind, text, label = "Not connected", "todo", "Connect Gmail to send emails from your own address.", "Connect Gmail"
        st.markdown(dh.status_card_html("mail", "Gmail", text, chip, kind), unsafe_allow_html=True)
        if st.button(label, key="st-gmail", use_container_width=True):
            go_to("connect")

# --- Follow-up reminder (only when something is due)
try:
    due_count = follow_up_service.count_due()
except SmartApplyError:
    due_count = 0
if due_count:
    with card("dash-followups"):
        text_col, button_col = st.columns([4, 1.3], vertical_alignment="center")
        text_col.markdown(f"**{due_count} application{'s' if due_count != 1 else ''} may need a follow-up.**")
        if button_col.button("Review follow-ups", key="dash-follow-ups", use_container_width=True):
            go_to("follow_ups")

# --- 4. Recent application history
try:
    summary = application_service.get_history_summary()
    views = application_service.list_application_views(sort=application_service.SORT_UPDATED, limit=RECENT_LIMIT)
    email_states = application_service.email_states([view.application for view in views])
except SmartApplyError:
    notice("error", "Unable to load your applications. Please try again.", title="Recent applications unavailable")
    st.stop()

if summary.total == 0:
    dh.section("Recent applications")
    with st.container(key="sa-empty"):
        st.markdown(
            dh.empty_art()
            + '<div class="sa-empty-h">No applications yet</div>'
            '<p class="sa-empty-p">Start with the four steps above. Your first application will appear here.</p>',
            unsafe_allow_html=True,
        )
        _l, middle, _r = st.columns([1, 1.2, 1])
        if middle.button("Start New Application", type="primary", key="dash-create-application", use_container_width=True):
            _start_new_application()
    st.stop()

title_col, link_col = st.columns([4, 1.2], vertical_alignment="bottom")
with title_col:
    dh.section("Recent applications", "Your latest applications and what happened to their emails.")
with link_col:
    if st.button("View all", key="dash-view-all", use_container_width=True):
        state.set_app_selection(None, "list")
        go_to("history")

for view in views:
    app = view.application
    with st.container(key=f"sa-act-{app.id}"):
        info_col, action_col = st.columns([5, 1], vertical_alignment="center")
        with info_col:
            st.markdown(
                dh.activity_html(app.job_role, app.company_name, app.recruiter_email, format_date(app.created_at), email_states.get(app.id, "")),
                unsafe_allow_html=True,
            )
        with action_col:
            if st.button("Open", key=f"dash-open-{app.id}", use_container_width=True):
                state.set_app_selection(app.id, "view")
                go_to("history")
