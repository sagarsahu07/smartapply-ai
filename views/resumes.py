"""Step 2, Upload Resume: your current resume (preview, download, replace) and the full resume library.

The top card shows the resume attached to your emails. "Replace" uploads a new PDF, makes it primary and retires the
old one (deleted if no application uses it, archived otherwise, so existing applications keep their resume).
Below it, the library lets you keep several resumes, set one as primary, open a resume to see its analysis, retry
parsing, and delete (or archive, if applications use it) a resume.

Opening this page never calls the LLM. Parsing runs only on upload and when you click
Retry Parsing / Reprocess.
"""

from __future__ import annotations

import streamlit as st

from core.errors import SmartApplyError
from core.models import PARSE_FAILED, PARSE_PARSED, ResumeRecord
from services import resume_intelligence, resume_service
from ui import profile_widgets as pw
from ui import resume_library as lib
from ui import resume_widgets as rw
from ui import state
from ui.components import card, empty_state, notice, page_header, processing, section_header
from ui import workflow
from ui.navigation import go_to

# ----------------------------------------------------------------- callbacks


def _open(resume_id: str) -> None:
    lib.set_selected(resume_id)


def _back() -> None:
    lib.set_selected(None)


def _set_primary(resume_id: str) -> None:
    try:
        record = resume_service.set_primary(resume_id)
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't change the primary resume")
        return
    state.set_flash(
        "success",
        f"“{record.display_name}” is now your primary resume. Existing applications keep the resume "
        "they were created with.",
    )


def _ask_delete(resume_id: str) -> None:
    """Only opens the confirmation. Nothing is deleted by this click."""
    lib.set_delete_pending(resume_id)


def _cancel_delete() -> None:
    lib.set_delete_pending(None)


def _delete(resume_id: str) -> None:
    """Runs only from the confirmation's button."""
    try:
        outcome = resume_intelligence.remove_resume(resume_id)
    except SmartApplyError as exc:
        lib.set_delete_pending(None)
        state.set_flash("error", exc.user_message, title="Couldn't remove the resume")
        return
    if lib.get_selected() == resume_id:
        lib.set_selected(None)
    lib.set_delete_pending(None)
    if outcome.action == "archived":
        state.set_flash(
            "info",
            f"“{outcome.name}” is used by {outcome.usage} application(s), so it was archived instead of "
            "deleted. Those applications keep it, and it won't be offered for new ones.",
            title="Resume archived",
        )
    else:
        state.set_flash("success", f"“{outcome.name}” was deleted.")


def _restore(resume_id: str) -> None:
    try:
        record = resume_service.restore_resume(resume_id)
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't restore the resume")
        return
    state.set_flash("success", f"“{record.display_name}” was restored to your library.")


def _rename(resume_id: str, widget_key: str) -> None:
    try:
        record = resume_service.rename_resume(resume_id, st.session_state.get(widget_key, ""))
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't rename the resume")
        return
    state.set_flash("success", f"Renamed to “{record.display_name}”.")


def _clear_filters() -> None:
    st.session_state["rl-search"] = ""
    st.session_state["rl-filter"] = resume_service.FILTER_ALL


# ------------------------------------------------------------------ helpers


def _delete_panel(record: ResumeRecord, usage: int, prefix: str) -> None:
    """The confirmation for removing a resume. Used resumes are archived instead of deleted."""
    if record.is_active and usage:
        title = f"Archive this resume? {record.display_name}"
        message = (
            f"This resume is used by {usage} application(s), so it can't be deleted. It will be archived: "
            "it stays available to those applications and won't be offered for new ones."
        )
        go_label = "Archive"
    else:
        title = f"Delete this resume? {record.display_name}"
        message = (
            "This resume will no longer be available for new applications. Its file and its analysis "
            "are permanently removed. This can't be undone."
        )
        go_label = "Delete"
    notice("warning", message, title=title)
    go_col, cancel_col, _spacer = st.columns([1, 1, 3])
    go_col.button(
        go_label,
        type="primary",
        on_click=_delete,
        args=(record.id,),
        key=f"{prefix}-go-{record.id}",
        use_container_width=True,
    )
    cancel_col.button(
        "Cancel",
        on_click=_cancel_delete,
        key=f"{prefix}-cancel-{record.id}",
        use_container_width=True,
    )


def _flash_upload(result: resume_intelligence.UploadResult) -> None:
    record = result.save.record
    if result.save.status == "duplicate":
        state.set_flash("info", resume_service.DUPLICATE_MESSAGE, title=f"“{record.display_name}”")
        return
    if result.save.status == "restored":
        state.set_flash("success", f"That resume was in your archive, so “{record.display_name}” was restored.")
        return

    suffix = " It is your primary resume." if record.is_primary else ""
    if result.error:
        state.set_flash(
            "warning",
            f"Resume uploaded, but text could not be extracted. {result.error} "
            f"Open the resume and use “Retry Parsing” to try again.{suffix}",
            title="Resume uploaded",
        )
    elif result.parsed is not None and result.parsed.metadata.method == "ai":
        state.set_flash("success", f"“{record.display_name}” was uploaded and analyzed.{suffix}")
    else:
        state.set_flash(
            "success",
            f"“{record.display_name}” was uploaded and its text was extracted with the built-in reader (AI analysis isn't available). It will still be used to write your emails.{suffix}",
        )


# ------------------------------------------------------------------- upload


def render_upload(expanded: bool) -> None:
    with st.expander("+ Upload Resume", expanded=expanded):
        nonce = lib.upload_nonce()  # changing the keys resets the uploader
        uploaded = st.file_uploader(
            "Resume (PDF)",
            type=["pdf"],
            accept_multiple_files=False,
            key=f"rl-upload-{nonce}",
            label_visibility="collapsed",
        )
        display_name = st.text_input(
            "Display name (optional)",
            key=f"rl-name-{nonce}",
            placeholder="e.g., AI/ML Resume",
            max_chars=resume_service.MAX_LABEL_LEN,
        )
        st.caption(
            f"PDF only, up to {resume_service.MAX_RESUME_MB} MB. Each upload is added as a new resume. "
            "Nothing is replaced, and the same file can't be added twice."
        )
        if uploaded is None:
            return

        data = uploaded.getvalue()
        error = resume_service.validate_resume_file(uploaded.name, data)
        if error:
            notice("error", error, title="Can't use this file")
            return

        if st.button("Upload resume", type="primary", key=f"rl-upload-btn-{nonce}"):
            try:
                with processing(
                    "Saving and analyzing your resume...",
                    "Reading your PDF. This can take a few seconds.",
                ):
                    result = resume_intelligence.save_resume(uploaded.name, data, display_name)
            except SmartApplyError as exc:
                notice("error", exc.user_message, title="Couldn't save resume")
                return
            _flash_upload(result)
            lib.bump_upload_nonce()
            st.rerun()


# --------------------------------------------------------------------- list


def _filter_choice() -> str:
    options = list(resume_service.RESUME_FILTERS)
    if hasattr(st, "pills"):
        choice = st.pills("Show", options, default="All", label_visibility="collapsed", key="rl-filter")
        return choice or "All"
    return st.radio("Show", options, horizontal=True, label_visibility="collapsed", key="rl-filter")


def _render_pending_delete(records: list[ResumeRecord], usage: dict[str, int]) -> None:
    pending = lib.get_delete_pending()
    if not pending:
        return
    record = next((r for r in records if r.id == pending), None)
    if record is None:
        lib.set_delete_pending(None)
        return
    _delete_panel(record, usage.get(record.id, 0), "list")


def _active_card(record: ResumeRecord, usage: int) -> None:
    with card(f"res-{record.id}"):
        info_col, action_col = st.columns([3, 2], vertical_alignment="center")
        with info_col:
            lib.card_header(record, usage, resume_service.resume_file_exists(record))
            if record.parse_status == PARSE_FAILED:
                st.caption(f"Resume uploaded, but text could not be extracted. {record.parse_error}")
        with action_col:
            view_col, primary_col, delete_col = st.columns(3)
            view_col.button(
                "View",
                key=f"res-view-{record.id}",
                on_click=_open,
                args=(record.id,),
                use_container_width=True,
            )
            primary_col.button(
                "Primary" if record.is_primary else "Set Primary",
                key=f"res-primary-{record.id}",
                disabled=record.is_primary,
                on_click=_set_primary,
                args=(record.id,),
                use_container_width=True,
            )
            delete_col.button(
                "Delete",
                icon=":material/delete:",
                key=f"res-delete-{record.id}",
                on_click=_ask_delete,
                args=(record.id,),
                use_container_width=True,
            )


def _archived_card(record: ResumeRecord, usage: int) -> None:
    with card(f"res-arch-{record.id}"):
        info_col, action_col = st.columns([3, 2], vertical_alignment="center")
        with info_col:
            lib.card_header(record, usage, resume_service.resume_file_exists(record))
        with action_col:
            view_col, restore_col, delete_col = st.columns(3)
            view_col.button(
                "View",
                key=f"res-aview-{record.id}",
                on_click=_open,
                args=(record.id,),
                use_container_width=True,
            )
            restore_col.button(
                "Restore",
                key=f"res-restore-{record.id}",
                on_click=_restore,
                args=(record.id,),
                use_container_width=True,
            )
            delete_col.button(
                "Delete",
                icon=":material/delete:",
                key=f"res-adelete-{record.id}",
                disabled=usage > 0,
                help="Still used by applications, so it can't be deleted." if usage else None,
                on_click=_ask_delete,
                args=(record.id,),
                use_container_width=True,
            )


def render_list() -> None:
    try:
        records = resume_service.list_resumes()
        usage = resume_service.usage_counts()
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load your resumes")
        return

    active = [r for r in records if r.is_active]
    archived = [r for r in records if not r.is_active]

    render_upload(expanded=not records)

    if not records:
        empty_state(
            "",
            "No resumes yet",
            "Upload a PDF resume to attach it to your applications. You can keep several, for example "
            "one per type of role.",
        )
        return

    st.caption(f"Total resumes: {len(records)} · Active: {len(active)} · Archived: {len(archived)}")
    _render_pending_delete(records, usage)

    if active:
        search_col, _spacer = st.columns([3, 2])
        query = search_col.text_input(
            "Search",
            placeholder="Search by name or file name",
            label_visibility="collapsed",
            key="rl-search",
        )
        choice = _filter_choice()
        shown = resume_service.filter_resumes(active, query, choice)
        if not shown:
            empty_state("", "No resumes match your search", "Try a different search or filter.")
            st.button("Clear Filters", on_click=_clear_filters, key="rl-clear-filters")
        for record in shown:
            _active_card(record, usage.get(record.id, 0))
    else:
        notice(
            "info",
            "All of your resumes are archived. Restore one below, or upload a new one.",
            title="No active resumes",
        )

    if archived:
        with st.expander(f"Archived resumes ({len(archived)})"):
            st.caption(
                "Archived resumes aren't offered for new applications, but applications that use them "
                "keep them."
            )
            for record in archived:
                _archived_card(record, usage.get(record.id, 0))


# ------------------------------------------------------------------ detail


def _reprocess(record: ResumeRecord) -> None:
    """The only place (besides upload) that parses a resume. Explicit user action."""
    try:
        with processing("Analyzing your resume...", "Reading your PDF and extracting your details."):
            result = resume_intelligence.reprocess_resume(record.id)
    except SmartApplyError as exc:
        state.set_flash("error", exc.user_message, title="Couldn't analyze the resume")
        st.rerun()
        return
    if result.data.metadata.method == "ai":
        state.set_flash("success", "Resume analyzed.")
    else:
        state.set_flash("warning", "Resume processed with the built-in text reader (AI analysis isn't available). Its text will still be used for your emails.")
    st.rerun()


def render_detail(resume_id: str) -> None:
    try:
        status = resume_intelligence.get_status_for_resume(resume_id)
        usage = resume_service.usage_counts().get(resume_id, 0)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load the resume")
        st.button("← Resume Library", on_click=_back, key="rd-back-error")
        return

    record = status.resume
    if record is None:
        lib.set_selected(None)
        notice("warning", "Resume not found. It may have been deleted.")
        st.button("← Resume Library", on_click=_back, key="rd-back-missing")
        return

    back_col, primary_col, parse_col, delete_col, _spacer = st.columns([1.4, 1.3, 1.5, 1.1, 1.2])
    back_col.button("← Resume Library", on_click=_back, key="rd-back", use_container_width=True)
    if record.is_active:
        primary_col.button(
            "Primary" if record.is_primary else "Set as Primary",
            type="primary",
            disabled=record.is_primary,
            on_click=_set_primary,
            args=(record.id,),
            key="rd-primary",
            use_container_width=True,
        )
    else:
        primary_col.button(
            "Restore",
            type="primary",
            on_click=_restore,
            args=(record.id,),
            key="rd-restore",
            use_container_width=True,
        )
    parse_label = "Reprocess" if record.parse_status == PARSE_PARSED else "Retry Parsing"
    if parse_col.button(parse_label, key="rd-parse", disabled=not status.file_exists, use_container_width=True):
        _reprocess(record)
    delete_col.button(
        "Delete",
        icon=":material/delete:",
        on_click=_ask_delete,
        args=(record.id,),
        key="rd-delete",
        disabled=(not record.is_active and usage > 0),
        use_container_width=True,
    )

    if lib.get_delete_pending() == record.id:
        _delete_panel(record, usage, "detail")

    with card(f"rd-{record.id}"):
        lib.card_header(record, usage, status.file_exists)
        pw.kv_grid(
            [
                ("Display name", pw.text_html(record.display_name)),
                ("File", pw.text_html(record.original_filename)),
                ("Uploaded", pw.text_html(rw.format_datetime(record.created_at))),
                ("Size", pw.text_html(pw.format_size(record.size_bytes))),
                ("Used by", pw.text_html(f"{usage} application(s)")),
            ]
        )
        rename_key = f"rd-rename-{record.id}"
        name_col, save_col = st.columns([3, 1], vertical_alignment="bottom")
        name_col.text_input(
            "Rename",
            value=record.display_name,
            key=rename_key,
            max_chars=resume_service.MAX_LABEL_LEN,
            help="Only the display name changes. The file is untouched.",
        )
        save_col.button(
            "Save name",
            on_click=_rename,
            args=(record.id, rename_key),
            key=f"rd-rename-btn-{record.id}",
            use_container_width=True,
        )

    if not status.file_exists:
        notice(
            "error",
            "The stored file for this resume could not be found. Applications keep their records, but "
            "this resume can't be attached or re-analyzed. Upload the PDF again as a new resume.",
            title="Resume file unavailable",
        )
    if record.parse_status == PARSE_FAILED:
        notice(
            "warning",
            record.parse_error or "The resume couldn't be analyzed.",
            title="Resume uploaded, but text could not be extracted",
        )
        st.caption("Use “Retry Parsing” above to try again.")

    rw.status_summary(status)
    if status.data and status.data.metadata.warnings:
        notice("warning", "About this analysis:", items=status.data.metadata.warnings)

    if status.data:
        with st.expander("Resume overview", expanded=True):
            rw.resume_overview(status.data)
    elif status.file_exists and record.parse_status != PARSE_FAILED:
        st.caption("This resume hasn't been analyzed yet. Click “Retry Parsing” to extract its details.")

    st.caption(
        "Viewing a resume is instant and never uses AI. Analysis runs only when you upload a resume or "
        "click Retry Parsing / Reprocess."
    )


# ------------------------------------------------------------ step 2: current resume


def _pdf_bytes(record: ResumeRecord) -> bytes | None:
    try:
        return resume_service.get_resume_path(record).read_bytes()
    except (OSError, SmartApplyError):
        return None


def _toggle_preview() -> None:
    st.session_state["res-preview-open"] = not st.session_state.get("res-preview-open", False)


def _show_preview(record: ResumeRecord, data: bytes) -> None:
    """The PDF itself when the viewer is available, otherwise what the app read from it."""
    try:
        st.pdf(data, height=560)
        return
    except Exception:  # noqa: BLE001 - the PDF viewer is an optional extra; fall back instead of breaking the page
        pass
    notice("info", "The built-in PDF viewer isn't available here. Download the file to read it, or see what SmartApply read from it below.")
    try:
        status = resume_intelligence.get_status_for_resume(record.id)
    except SmartApplyError:
        status = None
    if status is not None and status.data is not None:
        rw.resume_overview(status.data)


def _replace_resume(old: ResumeRecord, filename: str, data: bytes) -> None:
    """Upload the new PDF, make it primary and retire the old one. Runs only from the Replace button."""
    try:
        with processing("Replacing your resume...", "Saving and analyzing the new PDF."):
            result = resume_intelligence.save_resume(filename, data, "")
            new = result.save.record
            if new.id != old.id:
                resume_service.set_primary(new.id)
                resume_intelligence.remove_resume(old.id)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't replace the resume")
        return
    if new.id == old.id:
        state.set_flash("info", "That is the file you already have, so nothing changed.")
    else:
        state.set_flash(
            "success",
            f"“{new.display_name}” is now your resume. Applications you already created keep the resume they were made with.",
            title="Resume replaced",
        )
    lib.bump_upload_nonce()
    st.rerun()


def render_current_resume() -> bool:
    """The "Your resume" card. Returns False when there is no active resume yet."""
    try:
        resumes = resume_service.list_resumes(include_archived=False)
    except SmartApplyError as exc:
        notice("error", exc.user_message, title="Couldn't load your resume")
        return False
    if not resumes:
        return False
    current = next((r for r in resumes if r.is_primary), resumes[0])
    exists = resume_service.resume_file_exists(current)
    data = _pdf_bytes(current) if exists else None

    with card("res-current"):
        section_header("Your resume", "This PDF is attached to your application emails.")
        lib.card_header(current, None, exists)
        if not exists:
            notice("error", "The stored file couldn't be found. Replace it by uploading the PDF again.", title="Resume file unavailable")

        preview_col, download_col, next_col = st.columns([1.2, 1.2, 2], vertical_alignment="center")
        opened = bool(st.session_state.get("res-preview-open"))
        preview_col.button(
            "Hide preview" if opened else "Preview",
            icon=":material/visibility:",
            key="res-preview-btn",
            on_click=_toggle_preview,
            disabled=data is None,
            use_container_width=True,
        )
        if data is not None:
            download_col.download_button(
                "Download",
                data,
                file_name=current.original_filename,
                mime="application/pdf",
                icon=":material/download:",
                key="res-download",
                use_container_width=True,
            )
        if next_col.button("Continue to Step 3: Gmail & Job Details", type="primary", key="res-next", use_container_width=True):
            go_to("connect")
        if opened and data is not None:
            _show_preview(current, data)

        with st.expander("Replace resume"):
            nonce = lib.upload_nonce()
            uploaded = st.file_uploader("New resume (PDF)", type=["pdf"], key=f"rp-upload-{nonce}", label_visibility="collapsed")
            st.caption(
                f"PDF only, up to {resume_service.MAX_RESUME_MB} MB. The new file becomes your resume; applications you "
                "already created keep the resume they were made with."
            )
            if uploaded is not None:
                new_data = uploaded.getvalue()
                error = resume_service.validate_resume_file(uploaded.name, new_data)
                if error:
                    notice("error", error, title="Can't use this file")
                elif st.button("Replace with this file", type="primary", key=f"rp-go-{nonce}"):
                    _replace_resume(current, uploaded.name, new_data)
    return True


# ---------------------------------------------------------------------- page

lib.inject_library_css()
page_header(
    "Step 2: Upload Resume",
    "Add your resume as a PDF. SmartApply reads it, attaches it to your emails and uses it to write about you accurately.",
)
workflow.step_header(2)

flash = state.pop_flash()
if flash:
    flash_kind, flash_message, flash_title = flash
    notice(flash_kind, flash_message, title=flash_title)

selected_resume = lib.get_selected()
if selected_resume:
    render_detail(selected_resume)
else:
    has_current = render_current_resume()
    if has_current:
        with st.expander("All resumes (library)"):
            render_list()
    else:
        render_list()
