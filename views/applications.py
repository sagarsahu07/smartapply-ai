"""Applications page: application history (search, filter, sort, details, edit, status, delete),
job description analysis, AI email generation, the email preview / edit workflow, and sending.

Opening or browsing history never calls the LLM and never sends anything.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from core.models import Application, status_label
from services import app_service as svc
from services import application_service, jd_analysis_service
from ui import analysis_widgets as xw
from ui import application_widgets as aw
from ui import email_editor as ee
from ui import email_section as es
from ui import email_widgets as ew
from ui import state
from ui.components import (
    card,
    empty_state,
    empty_state_with_action,
    notice,
    page_header,
    processing,
    section_header,
    status_badge_html,
)
from ui.navigation import go_to

PAGE_SIZE = 20

# ----------------------------------------------------------------- callbacks


def _open(app_id: str) -> None:
    state.set_app_selection(app_id, "view")


def _edit(app_id: str) -> None:
    state.set_app_selection(app_id, "edit")


def _back() -> None:
    state.set_app_selection(None, "list")


def _ask_delete(app_id: str) -> None:
    """Only opens the "Delete this application?" confirmation. Nothing is deleted by this click."""
    state.set_delete_pending(app_id)


def _cancel_delete() -> None:
    state.set_delete_pending(None)


def _delete(app_id: str) -> None:
    """Runs only from the confirmation's Delete button."""
    try:
        deleted = application_service.delete_application(app_id)
    except SmartApplyError as exc:
        state.set_delete_pending(None)
        state.set_flash("error", exc.user_message, title="Couldn't delete application")
        return
    state.set_app_selection(None, "list")  # also clears the pending delete and the selected id
    if deleted:
        state.set_flash("success", "Application deleted. Your profile and resume were not affected.")
    else:
        state.set_flash("info", "That application was already deleted.")


def _clear_filters() -> None:
    st.session_state["apps-search"] = ""
    st.session_state["apps-sort"] = svc.SORT_OPTIONS[0]
    st.session_state["apps-status-filter"] = "All"


def _show_more() -> None:
    state.show_more_history()


def _update_status(app_id: str, widget_key: str) -> None:
    """Save the chosen tracking status. Never sends, generates or analyzes anything."""
    chosen = st.session_state.get(widget_key)
    try:
        outcome = application_service.update_status(app_id, chosen)
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't update the status")
        return
    if not outcome.ok:
        state.set_flash("error", " ".join(outcome.errors), title="Status not changed")
    elif outcome.changed:
        state.set_flash("success", f"Status updated to {status_label(outcome.application.status)}.")
    else:
        state.set_flash("info", "The status is already set to that.")


# ------------------------------------------------------------------- helpers


def _delete_confirm_panel(app: Application, key_prefix: str) -> None:
    """"Delete this application?" with explicit Delete / Cancel buttons."""
    notice(
        "warning",
        "Deleting the application will permanently remove its stored application data: its job "
        "analysis, email draft and sent record. Your profile and resume are not affected.",
        title=f"Delete this application? {app.job_role} · {app.company_name}",
    )
    delete_col, cancel_col, _spacer = st.columns([1, 1, 3])
    delete_col.button(
        "Delete",
        type="primary",
        on_click=_delete,
        args=(app.id,),
        key=f"{key_prefix}-del-go-{app.id}",
        use_container_width=True,
    )
    cancel_col.button(
        "Cancel",
        on_click=_cancel_delete,
        key=f"{key_prefix}-del-cancel-{app.id}",
        use_container_width=True,
    )


def _render_pending_delete() -> None:
    """On the list: show the confirmation for whichever application is waiting for it."""
    pending = state.get_delete_pending()
    if not pending:
        return
    try:
        app = application_service.get_application(pending)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load application")
        return
    if app is None:
        state.set_delete_pending(None)
        return
    _delete_confirm_panel(app, "list")


def _load_view(app_id: str):
    """Load one application, or show a friendly message and return None."""
    try:
        view = application_service.get_application_view(app_id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load application")
        st.button("← Back to Applications", on_click=_back, key="app-back-error")
        return None
    if view is None:
        state.set_app_selection(None, "list")
        notice("warning", "Application not found. It may have been deleted.")
        st.button("← Back to Applications", on_click=_back, key="app-back-missing")
        return None
    return view


def status_filter() -> str:
    options = list(svc.STATUS_FILTERS)
    if hasattr(st, "pills"):
        choice = st.pills(
            "Status",
            options,
            default="All",
            label_visibility="collapsed",
            key="apps-status-filter",
        )
        return choice or "All"
    return st.radio(
        "Status",
        options,
        horizontal=True,
        label_visibility="collapsed",
        key="apps-status-filter",
    )


# ------------------------------------------------------- job description analysis


def _run_analysis(app: Application, force: bool) -> None:
    """Analyze (an LLM call), then reload the page with a result banner."""
    try:
        with processing(
            "Analyzing the job description...",
            "Extracting requirements and comparing them with your profile. This can take a few seconds.",
        ):
            result = jd_analysis_service.analyze_application(app, force=force)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't analyze the job description")
        return

    if result.reused:
        state.set_flash("info", "An identical job description was analyzed before, so that analysis was reused.")
    elif result.from_cache:
        state.set_flash("info", "Loaded your saved analysis.")
    elif result.analysis.method == "ai":
        state.set_flash("success", "Job description analyzed.")
    else:
        state.set_flash("warning", "Job description analyzed with the basic analyzer (AI wasn't available).")
    st.rerun()


def render_analysis(app: Application) -> None:
    section_header(
        "Job Description Analysis",
        "Extract the requirements and compare them with your profile and resume.",
    )

    try:
        status = jd_analysis_service.get_status(app)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load the analysis")
        return

    if status.state == jd_analysis_service.STATE_NO_JD:
        notice("info", "Add a Job Description to analyze this application.")
        st.button("Add a job description", on_click=_edit, args=(app.id,), key=f"jd-add-{app.id}")
        return

    if status.state == jd_analysis_service.STATE_TOO_SHORT:
        notice("warning", status.message, title="Job description too short")
        st.button("Edit job description", on_click=_edit, args=(app.id,), key=f"jd-short-edit-{app.id}")
        return

    if status.state in (jd_analysis_service.STATE_READY, jd_analysis_service.STATE_STALE):
        if status.state == jd_analysis_service.STATE_STALE:
            notice(
                "info",
                "The job description changed since the last analysis, so the earlier results are hidden.",
                title="Needs a fresh analysis",
            )
        else:
            st.caption("Not analyzed yet. This runs once and the result is saved for this job description.")
        if st.button("Analyze Job Description", type="primary", key=f"jd-analyze-{app.id}"):
            _run_analysis(app, force=False)
        return

    analysis = status.analysis
    if analysis is None:  # defensive: should not happen
        return

    if st.button("Re-analyze Job Description", key=f"jd-reanalyze-{app.id}"):
        _run_analysis(app, force=True)

    xw.jd_analysis_view(analysis, app.job_role, app.id)

    try:
        match = jd_analysis_service.get_candidate_match(app, analysis)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't compare with your profile")
        return
    xw.candidate_match_view(match, app.id)


# ----------------------------------------------------------------- status card


def render_status_update(app: Application) -> None:
    """Manual tracking status. Changing it never sends, generates or analyzes anything."""
    allowed = application_service.allowed_statuses(app)
    labels = [status_label(code) for code in allowed]
    current_label = status_label(app.status)
    widget_key = f"hist-status-{app.id}-{app.status}"  # includes the status, so it resets after a change

    with card(f"status-{app.id}"):
        section_header(
            "Application status",
            "Track where this application stands. Changing the status never sends or generates anything.",
        )
        current_col, select_col, button_col = st.columns([1.2, 2, 1.4], vertical_alignment="bottom")
        with current_col:
            st.caption("Current status")
            st.markdown(status_badge_html(current_label), unsafe_allow_html=True)
        select_col.selectbox(
            "Change status",
            labels,
            index=labels.index(current_label) if current_label in labels else 0,
            key=widget_key,
        )
        button_col.button(
            "Update status",
            type="primary",
            on_click=_update_status,
            args=(app.id, widget_key),
            key=f"hist-status-save-{app.id}",
            use_container_width=True,
        )
        if app.was_sent:
            st.caption("The email was sent, so this application can't go back to Draft. The sent date stays the same.")
        else:
            st.caption(
                "“Sent” is set automatically when you send the email from this page. "
                "Until then you can still mark it as Follow-up, Interview, Selected or Rejected."
            )


# ------------------------------------------------------------------- screens


def render_list() -> None:
    try:
        summary = application_service.get_history_summary()
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load applications")
        return

    if summary.total == 0:
        empty_state_with_action(
            "",
            "No applications yet",
            "Create your first job application and track it here.",
            "Create Application",
            "new_application",
            key="apps-create-application",
        )
        return

    aw.status_summary(summary.total, summary.by_status)
    _render_pending_delete()

    search_col, sort_col, new_col = st.columns([3, 1.2, 1.3], vertical_alignment="center")
    query = search_col.text_input(
        "Search",
        placeholder="Search by company, role or recruiter email",
        label_visibility="collapsed",
        key="apps-search",
    )
    sort = sort_col.selectbox("Sort", svc.SORT_OPTIONS, label_visibility="collapsed", key="apps-sort")
    if new_col.button("+ New Application", type="primary", key="apps-new", use_container_width=True):
        go_to("new_application")
    status = status_filter()

    pages = state.history_pages((query.strip().lower(), status, sort))
    try:
        matched = application_service.count_applications(query, status)
        views = application_service.list_application_views(query, status, sort, limit=pages * PAGE_SIZE)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load applications")
        return

    if matched == 0:
        empty_state(
            "",
            "No applications match your current filters.",
            "Try a different search or status, or clear the filters.",
        )
        st.button("Clear Filters", on_click=_clear_filters, key="apps-clear-filters")
        return

    st.caption(f"Showing {len(views)} of {matched} application(s)")
    try:
        email_states = application_service.email_states([view.application for view in views])
    except SmartApplyError:
        email_states = {}
    for view in views:
        app = view.application
        with card(f"app-{app.id}"):
            info_col, action_col = st.columns([3, 2], vertical_alignment="center")
            with info_col:
                aw.application_row(view, email_states.get(app.id, ""))
            with action_col:
                open_col, edit_col, delete_col = st.columns(3)
                open_col.button(
                    "Open",
                    key=f"app-open-{app.id}",
                    on_click=_open,
                    args=(app.id,),
                    use_container_width=True,
                )
                edit_col.button(
                    "Edit",
                    key=f"app-edit-{app.id}",
                    on_click=_edit,
                    args=(app.id,),
                    use_container_width=True,
                )
                delete_col.button(
                    "Delete",
                    icon=":material/delete:",
                    key=f"app-delete-{app.id}",
                    on_click=_ask_delete,
                    args=(app.id,),
                    use_container_width=True,
                )

    if len(views) < matched:
        st.button(f"Show more ({matched - len(views)} more)", on_click=_show_more, key="apps-show-more")


def render_detail(app_id: str) -> None:
    view = _load_view(app_id)
    if view is None:
        return
    app = view.application

    back_col, edit_col, delete_col, _spacer = st.columns([1.6, 1, 1, 2.4])
    back_col.button("← All applications", on_click=_back, key="app-back", use_container_width=True)
    edit_col.button(
        "Edit",
        type="primary",
        on_click=_edit,
        args=(app.id,),
        key="app-detail-edit",
        use_container_width=True,
    )
    delete_col.button(
        "Delete",
        icon=":material/delete:",
        on_click=_ask_delete,
        args=(app.id,),
        key="app-detail-delete",
        use_container_width=True,
    )

    if state.get_delete_pending() == app.id:
        _delete_confirm_panel(app, "detail")

    render_status_update(app)
    aw.application_preview(view)
    render_analysis(app)
    es.render_email(app)


def render_edit(app_id: str) -> None:
    view = _load_view(app_id)
    if view is None:
        return
    app = view.application

    try:
        options = application_service.list_resume_options()
    except SmartApplyError:
        options = []

    section_header("Edit application", f"{app.job_role} · {app.company_name}")
    if app.was_sent:
        notice(
            "info",
            "This application has been sent. Company, role, recipient, email style and resume are locked "
            "because they describe what was sent. You can still update the job URL, job description and notes.",
        )
    submission = aw.application_form(
        prefix=f"ea_{app.id}",
        initial=aw.initial_from_application(app),
        resume_options=options,
        submit_label="Save changes",
        cancel_label="Cancel",
        locked=app.was_sent,
    )
    if submission is None:
        return

    if submission.action == "cancel":
        state.set_app_selection(app.id, "view")
        st.rerun()

    try:
        outcome = application_service.update_application(app.id, submission.values)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't save changes")
        return

    if not outcome.ok:
        notice("error", "Please fix the following:", items=outcome.errors)
        return

    if outcome.changed:
        state.set_flash("success", "Application updated successfully.")
    else:
        state.set_flash("info", "You haven't changed anything, so nothing was saved.")
    state.set_app_selection(app.id, "view")
    st.rerun()


# ---------------------------------------------------------------------- page

aw.inject_application_css()
xw.inject_analysis_css()
ew.inject_email_css()
ee.inject_editor_css()
page_header("Application History", "Every application you created, with the status of its email. Open one to read its email.")

flash = state.pop_flash()
if flash:
    flash_kind, flash_message, flash_title = flash
    notice(flash_kind, flash_message, title=flash_title)

selected = state.get_app_selected()
mode = state.get_app_mode()

if selected and mode == "edit":
    render_edit(selected)
elif selected and mode == "view":
    render_detail(selected)
else:
    render_list()
