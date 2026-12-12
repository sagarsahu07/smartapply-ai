"""Email generation UI: readiness summary and the generated email card.

Reuses the Phase 2/3 design tokens and helpers. No business logic or storage here.
The email is shown as a read-only draft (editing and sending are handled in the email editor).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import streamlit as st

from core.email_models import GeneratedEmail
from services import jd_analysis_service as jd
from ui import profile_widgets as pw
from ui import resume_widgets as rw
from ui.components import card, esc, notice

if TYPE_CHECKING:
    from services.email_generation_service import EmailReadiness

_CSS = """
.sa-mail-row{display:flex;gap:.75rem;padding:.4rem 0;border-bottom:1px solid var(--sa-border);flex-wrap:wrap}
.sa-mail-label{width:4.5rem;color:var(--sa-text-muted);font-size:.85rem;font-weight:600}
.sa-mail-value{flex:1;min-width:0;word-break:break-word}
.sa-mail-subject{font-weight:650}
.sa-mail-body{line-height:1.65;padding-top:.85rem;word-break:break-word}
.sa-mail-attach{margin-top:.9rem}
"""

_JD_LABELS = {
    jd.STATE_NO_JD: "Not added",
    jd.STATE_TOO_SHORT: "Too short to analyze",
    jd.STATE_READY: "Added (not analyzed yet)",
    jd.STATE_STALE: "Added (analysis out of date)",
    jd.STATE_ANALYZED: "Analyzed",
}


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_email_css() -> None:
    """Call once at the top of the page, after the other CSS injections."""
    pw.inject_profile_css()
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


def _text(value: str) -> str:
    return esc(value) if value else '<span class="sa-muted">Not available</span>'


def email_glance(ready: "EmailReadiness") -> None:
    """Key facts the email will be based on."""
    if ready.has_resume:
        resume_html = esc(ready.resume_filename)
    else:
        resume_html = '<span class="sa-muted">None available</span>'
    match_html = f"{ready.profile_match}%" if ready.profile_match is not None else '<span class="sa-muted">Not available</span>'
    pw.kv_grid(
        [
            ("Job description", esc(_JD_LABELS.get(ready.jd_state, "Not added"))),
            ("Profile match", match_html),
            ("Resume", resume_html),
            ("Email style", _text(ready.email_style)),
        ]
    )


def email_card(email: GeneratedEmail, recipient: str) -> None:
    """Read-only draft: To / Subject / Body, plus warnings and generation info."""
    to_html = f'<a href="mailto:{esc(recipient)}">{esc(recipient)}</a>' if recipient else esc("—")
    body_html = esc(email.body).replace("\n", "<br>")
    attachment = (
        f'<div class="sa-mail-attach"><span class="sa-chip sa-chip-soft">Attachment: {esc(email.resume_filename)}</span>'
        '<span class="sa-muted"> attached when you send</span></div>'
        if email.resume_filename
        else ""
    )

    with card("email-draft"):
        _md(
            '<span class="sa-badge sa-badge-warning">Draft · not sent</span>'
            f'<div class="sa-mail-row"><div class="sa-mail-label">To</div><div class="sa-mail-value">{to_html}</div></div>'
            f'<div class="sa-mail-row"><div class="sa-mail-label">Subject</div>'
            f'<div class="sa-mail-value sa-mail-subject">{esc(email.subject)}</div></div>'
            f'<div class="sa-mail-body">{body_html}</div>{attachment}'
        )

    if email.warnings:
        notice("warning", "About this email:", items=email.warnings)

    when = rw.format_datetime(email.generated_at)
    details = [f"{email.word_count()} words", email.email_style]
    if email.used_job_analysis:
        details.append("personalized with the job analysis")
    st.caption(f"Generated {when} · " + " · ".join(details) if when else " · ".join(details))
