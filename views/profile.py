"""My Profile page: empty state, saved-profile view, edit form, and a summary of your resumes.

The full resume library (several resumes, primary, analysis) lives on the Resumes page.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from core.models import CandidateProfile
from services import profile_service, resume_service
from services.validation import MAX_ROLE_LEN, MAX_ROLES, MAX_SKILL_LEN, MAX_SKILLS
from ui import profile_widgets as pw
from ui import state, workflow
from ui.components import (
    card,
    completion_bar,
    empty_state,
    notice,
    page_header,
    section_header,
    user_chip,
)
from ui.navigation import go_to

# ----------------------------------------------------------------- callbacks
# Callbacks run before the page re-renders, so widget state can be changed safely.


def _start_create() -> None:
    pw.init_draft(None)
    state.clear_form_errors()
    state.set_mode("edit")


def _start_edit() -> None:
    try:
        profile = profile_service.get_candidate_profile()
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message)
        return
    pw.init_draft(profile)
    state.clear_form_errors()
    state.set_mode("edit")


def _cancel_edit() -> None:
    state.clear_profile_draft()
    state.clear_form_errors()
    state.set_mode("view")


def _save_profile() -> None:
    raw = pw.collect_form()
    try:
        outcome = profile_service.save_profile_form(raw)
    except SmartApplyError as exc:
        state.set_form_errors([exc.user_message])
        return

    if not outcome.ok:
        state.set_form_errors(outcome.errors)
        return

    state.clear_profile_draft()
    state.clear_form_errors()
    state.set_mode("view")
    if not outcome.changed:
        state.set_flash("info", "You haven't changed anything, so nothing was saved.")
    elif outcome.created:
        state.set_flash("success", "Profile created successfully.", title="Welcome aboard")
    else:
        state.set_flash("success", "Profile updated successfully.")


def _delete_profile() -> None:
    try:
        profile_service.reset_profile()
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't delete profile")
        return
    state.clear_profile_draft()
    state.clear_form_errors()
    state.set_mode("view")
    state.set_flash("success", "Your profile and resumes were deleted from this device.")


# ------------------------------------------------------------------- screens


def render_empty_state() -> None:
    empty_state(
        "",
        "Welcome to SmartApply AI",
        "Create your candidate profile once and reuse it for all future applications.",
    )
    with st.container(key="sa-center-profile-create"):
        st.button("Create My Profile", type="primary", on_click=_start_create, key="pf_create")


def render_view(profile: CandidateProfile) -> None:
    try:
        has_resume = resume_service.get_primary_resume() is not None
    except SmartApplyError:
        has_resume = False
    completion = profile_service.calculate_completion(profile, has_resume)

    with card("profile-summary"):
        who_col, progress_col, edit_col = st.columns([3, 3, 1], vertical_alignment="center")
        with who_col:
            user_chip(profile.full_name, profile.email)
        with progress_col:
            completion_bar(completion)
        with edit_col:
            st.button("Edit profile", type="primary", on_click=_start_edit, key="pf_edit")

    with card("profile-contact"):
        section_header("Contact & links")
        pw.kv_grid(
            [
                ("Email", pw.text_html(profile.email)),
                ("Phone", pw.text_html(profile.phone)),
                ("LinkedIn", pw.link_html(profile.linkedin)),
                ("GitHub", pw.link_html(profile.github)),
                ("Portfolio", pw.link_html(profile.portfolio)),
            ]
        )

    with card("profile-education"):
        section_header("Education")
        pw.education_view(profile.education)

    with card("profile-skills"):
        section_header("Skills & preferred roles")
        pw.subhead("Skills")
        pw.chips(profile.skills, "No skills added yet.")
        pw.subhead("Preferred roles")
        pw.chips(profile.preferred_roles, "No preferred roles added yet.")

    next_col, _spacer = st.columns([2, 3])
    if next_col.button("Continue to Step 2: Upload Resume", type="primary", key="pf_next", use_container_width=True):
        go_to("resumes")

    with card("danger-profile"):
        section_header("Danger zone", "Permanently remove your profile and resumes from this device.")
        with st.popover("Delete profile", icon=":material/delete:"):
            st.write(
                "This deletes your saved profile, ALL of your resumes and their analysis. Your applications "
                "are kept, but their resume files will no longer be available. This can't be undone."
            )
            confirm = st.checkbox("I understand this can't be undone", key="pf_confirm_delete")
            st.button(
                "Delete everything",
                type="primary",
                disabled=not confirm,
                on_click=_delete_profile,
                key="pf_delete",
            )


def render_edit(profile: CandidateProfile | None) -> None:
    # Streamlit drops widget state when you leave a page; reload from the saved profile.
    if not pw.draft_exists():
        pw.init_draft(profile)

    section_header(
        "Create your profile" if profile is None else "Edit your profile",
        "Fields marked * are required.",
    )

    with card("profile-personal"):
        section_header("Personal information", "How recruiters will contact you.")
        st.text_input("Full name *", key=f"{pw.P}full_name", placeholder="e.g., Priya Sharma", max_chars=100)
        col_email, col_phone = st.columns(2)
        col_email.text_input(
            "Email *",
            key=f"{pw.P}email",
            placeholder="you@example.com",
            help="Your own contact email. It goes in your email signature and is used as Reply-To. "
            "It can be your Gmail address. Press Enter after typing. This is not the Gmail connection (that is in Settings).",
        )
        col_phone.text_input("Phone", key=f"{pw.P}phone", placeholder="+91 98765 43210")

    with card("profile-links"):
        section_header("Professional links", "Optional. You can paste links with or without https://.")
        st.text_input("LinkedIn", key=f"{pw.P}linkedin", placeholder="linkedin.com/in/your-name")
        col_github, col_portfolio = st.columns(2)
        col_github.text_input("GitHub", key=f"{pw.P}github", placeholder="github.com/username (or just username)")
        col_portfolio.text_input("Portfolio", key=f"{pw.P}portfolio", placeholder="yourname.dev")

    with card("profile-education-edit"):
        section_header("Education", "Add one or more. Fields marked * are required for each entry.")
        pw.education_editor()

    with card("profile-skills-edit"):
        section_header(
            "Skills & preferred roles",
            "Type one or several separated by commas, then press Enter or Add. "
            "Remove an item with the × on its chip.",
        )
        pw.tag_editor("skills", "skills", "Your skills", "e.g., Python, SQL, Machine Learning", MAX_SKILLS, MAX_SKILL_LEN)
        st.write("")
        pw.tag_editor(
            "roles",
            "preferred roles",
            "Your preferred roles",
            "e.g., AI/ML Intern, Data Analyst",
            MAX_ROLES,
            MAX_ROLE_LEN,
        )

    errors = state.get_form_errors()
    if errors:
        notice("error", "Please fix the following:", items=errors)

    save_col, cancel_col, _spacer = st.columns([1, 1, 3])
    save_col.button("Save profile", type="primary", on_click=_save_profile, key="pf_save", use_container_width=True)
    cancel_col.button("Cancel", on_click=_cancel_edit, key="pf_cancel", use_container_width=True)


# ---------------------------------------------------------------------- page

pw.inject_profile_css()
page_header("Step 1: My Profile", "Save your details once. They are reused in every application, so you never type them again.")
workflow.step_header(1)

flash = state.pop_flash()
if flash:
    flash_kind, flash_message, flash_title = flash
    notice(flash_kind, flash_message, title=flash_title)

try:
    saved_profile = profile_service.get_candidate_profile()
except SmartApplyError as exc:
    notice("error", exc.user_message, title="Couldn't load your profile")
    st.stop()

if state.get_mode() == "edit":
    render_edit(saved_profile)
elif saved_profile is None:
    render_empty_state()
else:
    render_view(saved_profile)
