"""Resume library UI helpers: page state, card header and badges.

Reuses the Phase 2/3 design tokens and classes. No business logic and no storage access here.
"""

from __future__ import annotations

import streamlit as st

from core.models import PARSE_FAILED, PARSE_PARSED, ResumeRecord
from ui import profile_widgets as pw
from ui.components import esc

_SELECTED_KEY = "sa_resume_selected"
_DELETE_KEY = "sa_resume_delete_pending"
_NONCE_KEY = "sa_resume_upload_nonce"


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_library_css() -> None:
    """Call once at the top of any page that uses these widgets."""
    pw.inject_profile_css()


# ------------------------------------------------------------------- state


def get_selected() -> str | None:
    return st.session_state.get(_SELECTED_KEY)


def set_selected(resume_id: str | None) -> None:
    """Open a resume's detail view (None = back to the library). Also drops a pending delete."""
    if resume_id:
        st.session_state[_SELECTED_KEY] = resume_id
    else:
        st.session_state.pop(_SELECTED_KEY, None)
    st.session_state.pop(_DELETE_KEY, None)


def get_delete_pending() -> str | None:
    return st.session_state.get(_DELETE_KEY)


def set_delete_pending(resume_id: str | None) -> None:
    """Ask for (or cancel) the delete confirmation. Deletes nothing itself."""
    if resume_id:
        st.session_state[_DELETE_KEY] = resume_id
    else:
        st.session_state.pop(_DELETE_KEY, None)


def upload_nonce() -> int:
    return int(st.session_state.get(_NONCE_KEY, 0))


def bump_upload_nonce() -> None:
    st.session_state[_NONCE_KEY] = upload_nonce() + 1


# ----------------------------------------------------------------- widgets


def parse_badge_html(record: ResumeRecord) -> str:
    if record.parse_status == PARSE_PARSED:
        return '<span class="sa-badge sa-badge-success">Text extracted</span>'
    if record.parse_status == PARSE_FAILED:
        return '<span class="sa-badge sa-badge-danger">Parse failed</span>'
    return '<span class="sa-badge sa-badge-neutral">Not analyzed</span>'


def card_header(record: ResumeRecord, usage: int | None = None, file_exists: bool = True) -> None:
    """Name, badges (Primary / Archived / parsing / file missing) and a metadata line."""
    badges: list[str] = []
    if record.is_primary:
        badges.append('<span class="sa-badge sa-badge-success">Primary</span>')
    if not record.is_active:
        badges.append('<span class="sa-badge sa-badge-neutral">Archived</span>')
    badges.append(parse_badge_html(record))
    if not file_exists:
        badges.append('<span class="sa-badge sa-badge-danger">Resume file unavailable</span>')

    meta = f"{record.original_filename} · {pw.format_size(record.size_bytes)} · Uploaded {pw.format_date(record.created_at)}"
    if record.page_count:
        meta += f" · {record.page_count} page{'s' if record.page_count != 1 else ''}"

    extra = ""
    if usage is not None:
        used = f"Used by {usage} application{'s' if usage != 1 else ''}" if usage else "Not used by any application yet"
        extra = f'<div class="sa-meta">{esc(used)}</div>'

    _md(
        '<div class="sa-file"><div class="sa-file-icon" aria-hidden="true">PDF</div><div>'
        f'<div class="sa-file-name"><span>{esc(record.display_name)}</span>{"".join(badges)}</div>'
        f'<div class="sa-meta">{esc(meta)}</div>{extra}</div></div>'
    )
