"""Follow-up UI pieces: workspace selection, recommendation badges, summaries and history.

Reuses the Phase 2/3/8 design tokens and classes. No business logic and no storage access here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

import streamlit as st

from core.email_models import GeneratedEmail
from core.followup_models import (
    CATEGORY_ALREADY,
    CATEGORY_COMING_UP,
    CATEGORY_DUE,
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    MAX_FOLLOW_UPS,
    STAGE_COMPLETE,
    FollowUpRecord,
)
from core.models import status_label
from core.send_models import SentEmailRecord
from ui import email_editor as ee
from ui import profile_widgets as pw
from ui.components import esc, status_badge_html

if TYPE_CHECKING:
    from services.follow_up_service import FollowUpAssessment, FollowUpItem, FollowUpOverview

_SELECTED_KEY = "sa_fu_selected"

_CSS = """
.sa-fu-reco{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin-top:.35rem}
.sa-fu-hist{padding:.6rem 0;border-bottom:1px solid var(--sa-border)}
.sa-fu-hist:last-child{border-bottom:0}
.sa-fu-counts{display:flex;gap:.5rem;flex-wrap:wrap;margin:.25rem 0 1rem}
"""

_BADGE_KIND = {
    CATEGORY_DUE: "warning",
    CATEGORY_COMING_UP: "neutral",
    CATEGORY_ALREADY: "info",
}


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def _safe(text: str) -> str:
    return esc(text).replace("$", "&#36;")


def inject_followup_css() -> None:
    """Call once at the top of the page, after the other CSS injections."""
    pw.inject_profile_css()
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


# ------------------------------------------------------------------- state


def get_selected() -> str | None:
    return st.session_state.get(_SELECTED_KEY)


def set_selected(application_id: str | None) -> None:
    if application_id:
        st.session_state[_SELECTED_KEY] = application_id
    else:
        st.session_state.pop(_SELECTED_KEY, None)


def scope(follow_up_id: str) -> str:
    """Key scope for the shared Phase 8 editor widgets (never collides with application emails)."""
    return f"fu_{follow_up_id}"


def version(record: FollowUpRecord) -> str:
    """Changes whenever the saved draft changes (generation, regeneration or a save)."""
    return ee.draft_version(
        GeneratedEmail(
            subject=record.subject,
            body=record.body,
            generated_at=record.created_at,
            updated_at=record.updated_at,
        )
    )


# ---------------------------------------------------------------- formatting


def days_text(days: int | None) -> str:
    if days is None:
        return "date unavailable"
    if days == 0:
        return "today"
    return "1 day ago" if days == 1 else f"{days} days ago"


def reco_html(assessment: "FollowUpAssessment") -> str:
    kind = "success" if assessment.stage == STAGE_COMPLETE else _BADGE_KIND.get(assessment.category, "neutral")
    return f'<span class="sa-badge sa-badge-{kind}">{esc(assessment.recommendation)}</span>'


# -------------------------------------------------------------- list widgets


def summary_strip(overview: "FollowUpOverview") -> None:
    parts = []
    for category in CATEGORY_ORDER:
        kind = _BADGE_KIND.get(category, "neutral")
        parts.append(
            f'<span class="sa-badge sa-badge-{kind}">'
            f"{esc(CATEGORY_LABELS[category])} · {len(overview.items(category))}</span>"
        )
    _md(f'<div class="sa-fu-counts">{"".join(parts)}</div>')


def item_details(item: "FollowUpItem") -> None:
    """Follow-up facts shown under the application row on a list card."""
    app = item.view.application
    a = item.assessment
    sent = f"Sent {esc(pw.format_date(app.sent_at))} · {esc(days_text(a.days_since_sent))}"
    count = f"Follow-ups sent: {a.follow_ups_sent} of {MAX_FOLLOW_UPS}"
    draft = '<span class="sa-badge sa-badge-neutral">Draft ready</span>' if item.has_draft else ""
    _md(
        f'<div class="sa-meta">{sent} · {esc(count)}</div>'
        f'<div class="sa-fu-reco">{reco_html(a)}{draft}</div>'
    )


# ---------------------------------------------------------- workspace widgets


def assessment_grid(app, assessment: "FollowUpAssessment") -> None:
    last = pw.format_date(assessment.last_follow_up_at) if assessment.last_follow_up_at else ""
    due = assessment.due_date.strftime("%b %d, %Y") if assessment.due_date else ""
    none_yet = '<span class="sa-muted">None yet</span>'
    pw.kv_grid(
        [
            ("Application status", status_badge_html(status_label(app.status))),
            ("Original email sent", esc(f"{pw.format_date(app.sent_at)} · {days_text(assessment.days_since_sent)}")),
            ("Follow-ups sent", esc(f"{assessment.follow_ups_sent} of {MAX_FOLLOW_UPS}")),
            ("Last follow-up", esc(last) if last else none_yet),
            ("Next recommended", esc(due) if due else '<span class="sa-muted">—</span>'),
            ("Recommendation", reco_html(assessment)),
        ]
    )


def original_email(record: SentEmailRecord | None) -> None:
    with st.expander("Original application email (as sent)"):
        if record is None:
            st.caption("The original email isn't available.")
            return
        _md(
            f'<div class="sa-mail-row"><div class="sa-mail-label">Subject</div>'
            f'<div class="sa-mail-value sa-mail-subject">{_safe(record.subject)}</div></div>'
            f'<div class="sa-mail-body">{_safe(record.body).replace(chr(10), "<br>")}</div>'
        )


def history(records: Sequence[FollowUpRecord]) -> None:
    """Follow-ups that were actually sent."""
    if not records:
        st.caption("No follow-ups have been sent for this application yet.")
        return
    for record in records:
        attach = f" · Attachment: {esc(record.attachment_filename)}" if record.attachment_filename else ""
        _md(
            f'<div class="sa-fu-hist"><div><strong>Follow-up #{record.follow_up_number}</strong> '
            f'<span class="sa-badge sa-badge-success">Sent</span></div>'
            f'<div class="sa-meta">{esc(pw.format_date(record.sent_at))} · to {esc(record.recipient)}{attach}</div>'
            f'<div>{_safe(record.subject)}</div></div>'
        )
        with st.expander(f"Show follow-up #{record.follow_up_number} text"):
            _md(f'<div class="sa-mail-body">{_safe(record.body).replace(chr(10), "<br>")}</div>')
