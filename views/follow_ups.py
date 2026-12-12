"""Follow-ups page: which sent applications may need a follow-up, and a workspace to write,
review, edit and (after confirmation) send it.

Opening this page never calls the LLM and never sends anything. The LLM runs only when you
click Generate / Regenerate; an email is sent only after you click Send and then Confirm.
"""

from __future__ import annotations

import streamlit as st

from core.errors import EmailSendError, SmartApplyError
from core.followup_models import (
    CATEGORY_ALREADY,
    CATEGORY_COMING_UP,
    CATEGORY_DUE,
    CATEGORY_LABELS,
    CATEGORY_NO_ACTION,
    CATEGORY_ORDER,
    DEFAULT_FOLLOW_UP_STYLE,
    FIRST_FOLLOW_UP_DAYS,
    MAX_FOLLOW_UPS,
    SECOND_FOLLOW_UP_DAYS,
    FollowUpRecord,
)
from core.models import EMAIL_STYLES
from services import email_draft_service as drafts
from services import email_generation_service as emailgen
from services import follow_up_service as fus
from ui import application_widgets as aw
from ui import email_editor as ee
from ui import email_widgets as ew
from ui import followup_widgets as fw
from ui import send_widgets as sw
from ui import state
from ui.components import (
    card,
    empty_state,
    empty_state_with_action,
    notice,
    page_header,
    processing,
    section_header,
)
from ui.navigation import go_to

_FILTERS = {
    "All": None,
    "Follow Up Now": CATEGORY_DUE,
    "Coming Up": CATEGORY_COMING_UP,
    "Already Followed Up": CATEGORY_ALREADY,
    "No Action Needed": CATEGORY_NO_ACTION,
}
_SECTION_TEXT = {
    CATEGORY_DUE: ("Follow up now", "These applications have reached their follow-up date."),
    CATEGORY_COMING_UP: ("Coming up", "Not due yet. Waiting a little usually works better."),
    CATEGORY_ALREADY: (
        "Already followed up",
        "You've followed up on these, or marked them Follow-up. A second follow-up appears here when it's due.",
    ),
    CATEGORY_NO_ACTION: ("No action needed", "Interview, Selected or Rejected: no follow-up is recommended."),
}

# ----------------------------------------------------------------- callbacks


def _open_workspace(app_id: str) -> None:
    fw.set_selected(app_id)


def _back() -> None:
    fw.set_selected(None)


def _clear_filters() -> None:
    st.session_state["fu-search"] = ""
    st.session_state["fu-filter"] = "All"


def _save_follow_up(follow_up_id: str) -> None:
    """Save the edited subject/body (explicit user action; no AI call, nothing is sent)."""
    key = fw.scope(follow_up_id)
    subject, body = ee.current_values(key)
    try:
        outcome = fus.save_follow_up_edits(follow_up_id, subject, body)
    except SmartApplyError as exc:
        ee.set_errors(key, [exc.user_message])
        return
    if not outcome.ok:
        ee.set_errors(key, outcome.errors)
        return
    ee.clear_errors(key)
    if outcome.changed:
        state.set_flash("success", "Changes saved. The follow-up is still a draft and has not been sent.")
    else:
        state.set_flash("info", "There are no changes to save.")


def _discard(follow_up_id: str, saved_subject: str, saved_body: str) -> None:
    ee.discard_to(fw.scope(follow_up_id), saved_subject, saved_body)
    state.set_flash("info", "Unsaved changes discarded. Showing your last saved follow-up.")


def _start_regenerate(key: str) -> None:
    ee.set_confirm(key, True)
    sw.set_confirm(key, False)


def _start_send(key: str) -> None:
    """Only opens the confirmation panel. Nothing is sent by this click."""
    sw.set_confirm(key, True)
    ee.set_confirm(key, False)


def _cancel_send(key: str) -> None:
    sw.set_confirm(key, False)


# ------------------------------------------------------------------- list


def _filter_choice() -> str:
    options = list(_FILTERS)
    if hasattr(st, "pills"):
        choice = st.pills(
            "Show", options, default="All", label_visibility="collapsed", key="fu-filter"
        )
        return choice or "All"
    return st.radio("Show", options, horizontal=True, label_visibility="collapsed", key="fu-filter")


def _item_card(item: fus.FollowUpItem) -> None:
    app = item.view.application
    a = item.assessment
    with card(f"fu-item-{app.id}"):
        info_col, action_col = st.columns([3, 2], vertical_alignment="center")
        with info_col:
            aw.application_row(item.view)
            fw.item_details(item)
        with action_col:
            view_col, act_col = st.columns(2)
            if view_col.button("View Application", key=f"fu-view-{app.id}", use_container_width=True):
                state.set_app_selection(app.id, "view")
                go_to("applications")
            if item.has_draft:
                act_col.button(
                    "Open draft",
                    type="primary",
                    key=f"fu-open-{app.id}",
                    on_click=_open_workspace,
                    args=(app.id,),
                    use_container_width=True,
                )
            elif a.can_generate:
                act_col.button(
                    "Generate Follow-up",
                    type="primary" if a.is_due else "secondary",
                    key=f"fu-gen-{app.id}",
                    on_click=_open_workspace,
                    args=(app.id,),
                    use_container_width=True,
                )
            else:
                act_col.button(
                    "Details",
                    key=f"fu-details-{app.id}",
                    on_click=_open_workspace,
                    args=(app.id,),
                    use_container_width=True,
                )


def render_list() -> None:
    notice(
        "info",
        f"SmartApply never sends follow-ups on its own. The first is suggested {FIRST_FOLLOW_UP_DAYS} days "
        f"after you send an application and the second at {SECOND_FOLLOW_UP_DAYS} days, up to "
        f"{MAX_FOLLOW_UPS} in total. You review, edit and confirm every message.",
    )
    query = st.text_input(
        "Search",
        placeholder="Search by company, role or recruiter email",
        label_visibility="collapsed",
        key="fu-search",
    )
    choice = _filter_choice()
    wanted = _FILTERS.get(choice)

    try:
        overview = fus.get_overview(query)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load follow-ups")
        return

    if overview.total == 0:
        if query.strip():
            empty_state("", "No applications match your search.", "Try a different search.")
            st.button("Clear Filters", on_click=_clear_filters, key="fu-clear-filters")
        else:
            empty_state_with_action(
                "",
                "No sent applications yet",
                "Follow-ups appear here once you've sent an application.",
                "View Applications",
                "applications",
                key="fu-empty-applications",
            )
        return

    fw.summary_strip(overview)

    for category in CATEGORY_ORDER:
        if wanted and category != wanted:
            continue
        items = overview.items(category)
        title, description = _SECTION_TEXT[category]

        if not items:
            if category == CATEGORY_DUE:
                empty_state("", "You're all caught up.", "No applications currently need a follow-up.")
                if st.button("View Applications", key="fu-caught-up-view"):
                    state.set_app_selection(None, "list")
                    go_to("applications")
            elif wanted == category:
                empty_state("", "Nothing here right now", "No applications are in this group.")
            continue

        if category == CATEGORY_NO_ACTION and wanted is None:
            with st.expander(f"{CATEGORY_LABELS[category]} ({len(items)})"):
                st.caption(description)
                for item in items:
                    _item_card(item)
        else:
            section_header(f"{title} ({len(items)})", description)
            for item in items:
                _item_card(item)


# -------------------------------------------------------------- workspace


def _run_generation(
    application_id: str, style: str, attach: bool, regenerate: bool, old_key: str | None = None
) -> None:
    """Generate the follow-up (the only place the LLM is called), then reload with a banner."""
    try:
        with processing(
            "Writing a new version of your follow-up..." if regenerate else "Writing your follow-up...",
            "Using your application details. This can take a few seconds.",
        ):
            record = fus.generate_follow_up(application_id, style, attach, regenerate=regenerate)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't generate the follow-up")
        return

    key = fw.scope(record.id)
    ee.reset_draft(key)  # the editor reloads from the new saved draft
    ee.clear_errors(key)
    ee.set_confirm(key, False)
    sw.set_confirm(key, False)
    state.set_flash(
        "success",
        "A new version of the follow-up was written. Nothing has been sent."
        if regenerate
        else "Follow-up generated. Review and edit it below. Nothing has been sent.",
    )
    st.rerun()


def _run_send(draft: FollowUpRecord) -> None:
    """Send the saved follow-up. Runs ONLY from the "Confirm & Send" click.

    The confirmation is closed first, so a queued repeat click can't send twice.
    """
    key = fw.scope(draft.id)
    sw.set_confirm(key, False)
    try:
        with processing(
            "Sending your follow-up...",
            "Connecting to your mail server. This can take a few seconds.",
        ):
            receipt = fus.send_follow_up(draft.id)
    except EmailSendError as exc:
        if exc.category == "record":
            notice("error", exc.user_message, title="Follow-up sent, but it wasn't recorded")
        else:
            notice(
                "error",
                f"{exc.user_message} Your follow-up was not sent and is still a draft, so you can fix "
                "the problem and try again.",
                title="Follow-up not sent",
            )
        return
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't send the follow-up")
        return

    ee.reset_draft(key)
    ee.clear_errors(key)
    state.set_flash(
        "success",
        f"Follow-up #{receipt.follow_up_number} sent to {receipt.recipient} "
        f"for {receipt.job_role} at {receipt.company}.",
        title="Follow-up sent",
    )
    st.rerun()


def _regen_message(dirty: bool, edited: bool) -> str:
    if dirty:
        return "Your current edits have not been saved. Regenerating will replace them. Continue?"
    if edited:
        return "Regenerating will replace your current draft, including the edits you saved. Continue?"
    return "Generate a new AI version of this follow-up? Regenerating will replace your current draft."


def _render_generate(ws: fus.FollowUpWorkspace) -> None:
    app = ws.view.application
    a = ws.assessment

    if a.follow_ups_sent >= MAX_FOLLOW_UPS:
        notice("info", "Maximum recommended follow-ups reached.", title="No more follow-ups")
        return
    if not a.can_generate:
        notice("info", fus._why_not(app, a), title="No follow-up needed")
        return

    notice("info", "No follow-up draft has been written yet.")
    if a.category == CATEGORY_COMING_UP:
        notice(
            "warning",
            f"It's a little early ({a.recommendation.lower()}). Waiting usually works better, "
            "but the choice is yours.",
        )
    if not ws.has_profile:
        notice("warning", "Please complete your Candidate Profile before generating a follow-up.", title="Profile needed")
        if st.button("Go to My Profile", key="fu-go-profile"):
            go_to("profile")
        return
    if not ws.api_configured:
        notice("warning", emailgen.API_REQUIRED_MESSAGE, title="AI not configured")
        return

    style_col, attach_col = st.columns(2)
    style = style_col.selectbox(
        "Email style",
        EMAIL_STYLES,
        index=EMAIL_STYLES.index(DEFAULT_FOLLOW_UP_STYLE),
        key=f"fu-style-{app.id}",
    )
    attach = attach_col.checkbox(
        "Attach my resume again",
        value=False,
        disabled=not ws.attachment.exists,
        help="Follow-ups don't normally need the resume. Off by default.",
        key=f"fu-attach-{app.id}",
    )
    if st.button("Generate Follow-up", type="primary", key=f"fu-generate-{app.id}"):
        _run_generation(app.id, style, bool(attach), regenerate=False)


def _render_draft(ws: fus.FollowUpWorkspace) -> None:
    app = ws.view.application
    draft = ws.draft
    if draft is None:
        return
    key = fw.scope(draft.id)
    attachment = ws.attachment if draft.attach_resume else None

    ee.sync_draft(key, draft.subject, draft.body, fw.version(draft))
    subject_now, body_now = ee.current_values(key)
    dirty = drafts.is_dirty(draft, subject_now, body_now)

    ee.status_row(f"Follow-up #{draft.follow_up_number} draft", draft.email_style, draft.manually_edited, dirty)
    if attachment is not None:
        ee.attachment_notices(attachment)

    edit_tab, preview_tab = st.tabs(["Edit", "Preview"])
    with edit_tab:
        ee.edit_fields(key, app.recruiter_email, attachment)
    with preview_tab:
        ee.preview_card(
            app.recruiter_email,
            drafts.normalize_subject(subject_now),
            drafts.normalize_body(body_now),
            attachment,
        )

    errors = ee.get_errors(key)
    if errors:
        notice("error", "Please fix the following:", items=errors)
    if draft.warnings:
        notice("warning", "About this follow-up:", items=draft.warnings)

    save_col, discard_col, regen_col, _spacer = st.columns([1.2, 1.8, 1.6, 1.4])
    save_col.button(
        "Save Changes",
        type="primary",
        on_click=_save_follow_up,
        args=(draft.id,),
        key=f"fu-save-{draft.id}",
        use_container_width=True,
    )
    discard_col.button(
        "Discard Unsaved Changes",
        on_click=_discard,
        args=(draft.id, draft.subject, draft.body),
        key=f"fu-discard-{draft.id}",
        use_container_width=True,
    )
    regen_col.button(
        "Regenerate with AI",
        disabled=not (ws.api_configured and ws.has_profile),
        on_click=_start_regenerate,
        args=(key,),
        key=f"fu-regenerate-{draft.id}",
        use_container_width=True,
    )

    if ee.is_confirming(key):
        notice("warning", _regen_message(dirty, draft.manually_edited), title="Replace your follow-up draft?")
        style_col, attach_col = st.columns(2)
        new_style = style_col.selectbox(
            "Email style",
            EMAIL_STYLES,
            index=EMAIL_STYLES.index(draft.email_style) if draft.email_style in EMAIL_STYLES else 0,
            key=f"fu-regen-style-{draft.id}",
        )
        new_attach = attach_col.checkbox(
            "Attach my resume again",
            value=draft.attach_resume and ws.attachment.exists,
            disabled=not ws.attachment.exists,
            key=f"fu-regen-attach-{draft.id}",
        )
        cancel_col, go_col, _spacer2 = st.columns([1, 1.6, 2.4])
        cancel_col.button(
            "Cancel",
            on_click=ee.set_confirm,
            args=(key, False),
            key=f"fu-regen-cancel-{draft.id}",
            use_container_width=True,
        )
        if go_col.button(
            "Continue & Regenerate",
            type="primary",
            key=f"fu-regen-go-{draft.id}",
            use_container_width=True,
        ):
            _run_generation(app.id, new_style, bool(new_attach), regenerate=True)

    # ---- send (explicit, with confirmation)
    st.divider()
    section_header("Send follow-up", "Review the saved follow-up above, then send it. Nothing is sent until you confirm.")
    if ws.send_problems:
        notice("warning", "Fix the following before sending:", items=ws.send_problems, title="Can't send yet")
    if dirty:
        notice(
            "info",
            "You have unsaved changes. Save or discard them first. Only the saved version is sent.",
        )

    can_send = not ws.send_problems and not dirty and not ee.is_confirming(key)
    st.button(
        "Send Follow-up",
        type="primary",
        disabled=not can_send,
        on_click=_start_send,
        args=(key,),
        key=f"fu-send-{draft.id}",
    )

    if not sw.is_confirming(key):
        return
    if dirty or ws.send_problems:  # something changed since the panel was opened: ask again
        sw.set_confirm(key, False)
        return

    details = [
        f"Subject: {drafts.normalize_subject(draft.subject)}",
        f"Attachment: {ws.attachment.filename}" if draft.attach_resume else "Attachment: none",
    ]
    notice(
        "warning",
        f"Send this follow-up email to {app.recruiter_email}?",
        title="Confirm sending",
        items=details,
    )
    cancel_col, go_col, _spacer3 = st.columns([1, 1.6, 2.4])
    cancel_col.button(
        "Cancel",
        on_click=_cancel_send,
        args=(key,),
        key=f"fu-send-cancel-{draft.id}",
        use_container_width=True,
    )
    if go_col.button(
        "Confirm & Send",
        type="primary",
        key=f"fu-send-go-{draft.id}",
        use_container_width=True,
    ):
        _run_send(draft)


def render_workspace(application_id: str) -> None:
    try:
        ws = fus.get_workspace(application_id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load this application")
        st.button("← All follow-ups", on_click=_back, key="fu-back-error")
        return
    if ws is None:
        fw.set_selected(None)
        notice("warning", "Application not found. It may have been deleted.")
        st.button("← All follow-ups", on_click=_back, key="fu-back-missing")
        return

    app = ws.view.application
    back_col, view_col, _spacer = st.columns([1.5, 1.6, 3])
    back_col.button("← All follow-ups", on_click=_back, key="fu-back", use_container_width=True)
    if view_col.button("View Application", key="fu-ws-view", use_container_width=True):
        state.set_app_selection(app.id, "view")
        go_to("applications")

    with card(f"fu-ws-{app.id}"):
        aw.application_row(ws.view)
        fw.assessment_grid(app, ws.assessment)

    fw.original_email(ws.original)

    section_header("Sent follow-ups", "Follow-ups you've sent for this application.")
    fw.history(ws.sent)

    section_header(
        "Follow-up email",
        "A short, polite message based on your application. It is never sent automatically.",
    )
    if ws.draft is not None:
        _render_draft(ws)
    else:
        _render_generate(ws)


# ---------------------------------------------------------------------- page

aw.inject_application_css()
ew.inject_email_css()
ee.inject_editor_css()
fw.inject_followup_css()
page_header(
    "Follow-ups",
    "Stay on top of sent applications with polite, well-timed follow-ups. You review and send every message yourself.",
)

flash = state.pop_flash()
if flash:
    flash_kind, flash_message, flash_title = flash
    notice(flash_kind, flash_message, title=flash_title)

selected = fw.get_selected()
if selected:
    render_workspace(selected)
else:
    render_list()
