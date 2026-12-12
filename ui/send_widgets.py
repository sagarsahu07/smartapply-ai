"""Sending UI: the confirmation state and the read-only "Application Sent" view.

Reuses the Phase 2/3/7/8 design tokens and classes. No business logic, no storage
access and no sending here; the page runs the service calls.
"""

from __future__ import annotations

import streamlit as st

from core.models import Application, status_label
from core.send_models import SentEmailRecord
from ui import profile_widgets as pw
from ui import resume_widgets as rw
from ui.components import card, esc, status_badge_html


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def _safe(text: str) -> str:
    """Escape for HTML and stop Streamlit from treating $...$ as math."""
    return esc(text).replace("$", "&#36;")


# ------------------------------------------------------- confirmation state


def _key(app_id: str) -> str:
    return f"emsend_{app_id}_confirm"


def set_confirm(app_id: str, value: bool) -> None:
    """Open or close the "Are you sure?" panel for this application."""
    if value:
        st.session_state[_key(app_id)] = True
    else:
        st.session_state.pop(_key(app_id), None)


def is_confirming(app_id: str) -> bool:
    return bool(st.session_state.get(_key(app_id)))


# ---------------------------------------------------------------- sent view


def sent_view(app: Application, record: SentEmailRecord | None) -> None:
    """Read-only summary of a sent application and the email exactly as it was sent."""
    recipient = record.recipient if record else app.recruiter_email
    recipient_html = f'<a href="mailto:{esc(recipient)}">{esc(recipient)}</a>' if recipient else "—"
    if record and record.attachment_filename:
        attachment_html = f'<span class="sa-chip sa-chip-soft">Attachment: {esc(record.attachment_filename)}</span>'
    else:
        attachment_html = '<span class="sa-muted">No attachment</span>'
    sent_at = rw.format_datetime(record.sent_at if record else app.sent_at)

    with card(f"sent-{app.id}"):
        _md('<span class="sa-badge sa-badge-success">Application sent</span>')
        pw.kv_grid(
            [
                ("Sent to", recipient_html),
                ("Company", pw.text_html(app.company_name)),
                ("Role", pw.text_html(app.job_role)),
                ("Sent at", pw.text_html(sent_at)),
                ("Attachment", attachment_html),
                ("Sent from", pw.text_html(record.sender if record else "")),
                ("Current status", status_badge_html(status_label(app.status))),
            ]
        )
    st.caption(
        "“Sent” means your mail server accepted the message. It doesn't confirm that the recruiter "
        "received or read it."
    )

    if record is None:
        return
    with st.expander("Email as sent", expanded=True):
        subject_html = _safe(record.subject)
        body_html = _safe(record.body).replace("\n", "<br>")
        _md(
            f'<div class="sa-mail-row"><div class="sa-mail-label">Subject</div>'
            f'<div class="sa-mail-value sa-mail-subject">{subject_html}</div></div>'
            f'<div class="sa-mail-body">{body_html}</div>'
        )
