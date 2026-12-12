"""Email editor UI: edit fields, mail-style preview, attachment display and editor state.

Reuses the Phase 2/3/7 design tokens and classes. No storage access and no LLM
calls here; the page passes data in and runs the service calls.

Session state (per application id) is temporary UI state only:
  emed_<id>_subject / _body   the edit widgets
  emed_<id>_base              version of the saved email the widgets were loaded from
  emed_<id>_keep_*            shadow copy, so unsaved edits survive switching pages
  emed_<id>_errors / _confirm validation messages / regeneration confirmation
The saved email in the database is always the source of truth.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import streamlit as st

from core.email_models import GeneratedEmail
from services.email_draft_service import (
    MAX_BODY_CHARS,
    MAX_SUBJECT_LEN,
    normalize_body,
    normalize_subject,
)
from ui import profile_widgets as pw
from ui.components import esc, notice

if TYPE_CHECKING:
    from services.email_draft_service import AttachmentInfo

_CSS = """
.sa-edit-status{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin:.25rem 0 .75rem}
.sa-attach-line{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap}
"""


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_editor_css() -> None:
    """Call once at the top of the page, after the other CSS injections."""
    pw.inject_profile_css()
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


def _safe(text: str) -> str:
    """Escape for HTML and stop Streamlit from treating $...$ as math."""
    return esc(text).replace("$", "&#36;")


# ------------------------------------------------------------------- state


def _k(app_id: str, name: str) -> str:
    return f"emed_{app_id}_{name}"


def draft_version(email: GeneratedEmail) -> str:
    """Changes whenever the saved email changes (save or regeneration)."""
    raw = "\x1f".join([email.subject, email.body, email.generated_at, email.updated_at])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sync_draft(app_id: str, saved_subject: str, saved_body: str, version: str) -> None:
    """Load the saved email into the edit widgets only when needed.

    - The saved email changed (first view, save, regeneration): reload from storage.
    - The widgets were dropped (user left the page and came back): restore unsaved edits.
    - Otherwise: leave the user's edits untouched.
    Must run BEFORE the widgets are created in the current run.
    """
    ss = st.session_state
    subject_key, body_key = _k(app_id, "subject"), _k(app_id, "body")
    keep_subject, keep_body = _k(app_id, "keep_subject"), _k(app_id, "keep_body")

    if ss.get(_k(app_id, "base")) != version:
        ss[subject_key] = saved_subject
        ss[body_key] = saved_body
        ss[_k(app_id, "base")] = version
        ss.pop(keep_subject, None)
        ss.pop(keep_body, None)
        return

    if subject_key not in ss or body_key not in ss:
        ss[subject_key] = ss.get(keep_subject, saved_subject)
        ss[body_key] = ss.get(keep_body, saved_body)


def current_values(app_id: str) -> tuple[str, str]:
    ss = st.session_state
    return str(ss.get(_k(app_id, "subject"), "")), str(ss.get(_k(app_id, "body"), ""))


def remember_values(app_id: str) -> None:
    """Keep a shadow copy of the current edits (called after the widgets are rendered)."""
    ss = st.session_state
    subject_key, body_key = _k(app_id, "subject"), _k(app_id, "body")
    if subject_key in ss and body_key in ss:
        ss[_k(app_id, "keep_subject")] = ss[subject_key]
        ss[_k(app_id, "keep_body")] = ss[body_key]


def reset_draft(app_id: str) -> None:
    """Forget the loaded version, so the next render reloads from the saved email."""
    for name in ("base", "keep_subject", "keep_body"):
        st.session_state.pop(_k(app_id, name), None)


def discard_to(app_id: str, subject: str, body: str) -> None:
    """Callback helper: put the last saved text back into the edit widgets."""
    ss = st.session_state
    ss[_k(app_id, "subject")] = subject
    ss[_k(app_id, "body")] = body
    ss[_k(app_id, "keep_subject")] = subject
    ss[_k(app_id, "keep_body")] = body
    clear_errors(app_id)


def set_errors(app_id: str, errors: list[str]) -> None:
    st.session_state[_k(app_id, "errors")] = list(errors)


def get_errors(app_id: str) -> list[str]:
    return list(st.session_state.get(_k(app_id, "errors"), []))


def clear_errors(app_id: str) -> None:
    st.session_state.pop(_k(app_id, "errors"), None)


def set_confirm(app_id: str, value: bool) -> None:
    if value:
        st.session_state[_k(app_id, "confirm")] = True
    else:
        st.session_state.pop(_k(app_id, "confirm"), None)


def is_confirming(app_id: str) -> bool:
    return bool(st.session_state.get(_k(app_id, "confirm")))


# --------------------------------------------------------------- components


def status_row(status_text: str, style: str, edited: bool, dirty: bool) -> None:
    parts = [f'<span class="sa-badge sa-badge-warning">{esc(status_text)} · not sent</span>']
    if style:
        parts.append(f'<span class="sa-chip sa-chip-soft">{esc(style)}</span>')
    if edited:
        parts.append('<span class="sa-badge sa-badge-info">Edited by you</span>')
    if dirty:
        parts.append('<span class="sa-badge sa-badge-warning">Unsaved changes</span>')
    _md(f'<div class="sa-edit-status">{"".join(parts)}</div>')


def attachment_html(attachment: "AttachmentInfo | None") -> str:
    if attachment is None or not attachment.filename:
        return '<span class="sa-muted">No attachment</span>'
    size = f' <span class="sa-muted">· {esc(pw.format_size(attachment.size_bytes))}</span>' if attachment.size_bytes else ""
    if attachment.exists:
        return (
            '<div class="sa-attach-line">'
            f'<span class="sa-chip sa-chip-soft">Attachment: {esc(attachment.filename)}</span>{size}'
            '<span class="sa-badge sa-badge-success">File found</span></div>'
        )
    return (
        '<div class="sa-attach-line">'
        f'<span class="sa-chip sa-chip-warn">Attachment: {esc(attachment.filename)}</span>'
        '<span class="sa-badge sa-badge-danger">File missing</span></div>'
    )


def attachment_notices(attachment: "AttachmentInfo | None") -> None:
    if attachment is None:
        return
    if not attachment.exists:
        notice("warning", attachment.note or "Resume attachment is unavailable.", title="No resume to attach")
    elif attachment.note:
        notice("info", attachment.note)


def _to_row(recipient: str) -> str:
    to_html = f'<a href="mailto:{esc(recipient)}">{esc(recipient)}</a>' if recipient else '<span class="sa-muted">Not set</span>'
    return f'<div class="sa-mail-row"><div class="sa-mail-label">To</div><div class="sa-mail-value">{to_html}</div></div>'


def edit_fields(app_id: str, recipient: str, attachment: "AttachmentInfo | None") -> None:
    """The Edit tab: read-only recipient, subject input, body editor, attachment."""
    _md(_to_row(recipient))
    st.caption("The recipient comes from the application's recruiter email. Edit the application to change it.")

    st.text_input("Subject", key=_k(app_id, "subject"), placeholder="Email subject")
    st.text_area("Body", key=_k(app_id, "body"), height=380)

    subject, body = current_values(app_id)
    clean_subject, clean_body = normalize_subject(subject), normalize_body(body)
    st.caption(
        f"Subject: {len(clean_subject)}/{MAX_SUBJECT_LEN} characters · "
        f"Body: {len(clean_body.split())} words, {len(clean_body):,}/{MAX_BODY_CHARS:,} characters"
    )
    if len(clean_subject) > MAX_SUBJECT_LEN or len(clean_body) > MAX_BODY_CHARS:
        notice("warning", "The subject or body is over the length limit. Shorten it before saving.")

    pw.subhead("Attachment")
    _md(attachment_html(attachment))
    remember_values(app_id)


def preview_card(recipient: str, subject: str, body: str, attachment: "AttachmentInfo | None") -> None:
    """The Preview tab: how the email will look. Text is escaped; nothing is executed."""
    from ui.components import card  # local import keeps the module header light

    subject_html = _safe(subject) if subject else '<span class="sa-muted">(no subject)</span>'
    body_html = _safe(body).replace("\n", "<br>") if body else '<span class="sa-muted">(empty email)</span>'
    with card("email-preview"):
        _md(
            '<div class="sa-mail-wrap">'
            '<span class="sa-badge sa-badge-warning">Draft · not sent</span>'
            f"{_to_row(recipient)}"
            f'<div class="sa-mail-row"><div class="sa-mail-label">Subject</div>'
            f'<div class="sa-mail-value sa-mail-subject">{subject_html}</div></div>'
            f'<div class="sa-mail-body">{body_html}</div>'
            f'<div class="sa-mail-attach">{attachment_html(attachment)}</div>'
            "</div>"
        )
    st.caption("Preview only. Nothing has been sent. The attached resume (if any) is sent together with the email when you confirm.")
    with st.expander("Copy email text"):
        st.caption("Use the copy icon at the top right of each box.")
        st.code(subject or "", language=None)
        st.code(body or "", language=None)
