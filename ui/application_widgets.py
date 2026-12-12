"""Application UI pieces: create/edit form, preview, history row and status summary.

Reuses the Phase 2/3 design tokens and classes. No business logic or storage
access here; the form only collects values and returns them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Sequence

import streamlit as st

from core.models import (
    APPLICATION_STATUS_LABELS,
    DEFAULT_EMAIL_STYLE,
    EMAIL_STYLE_HINTS,
    EMAIL_STYLES,
    Application,
    status_label,
)
from ui import profile_widgets as pw
from ui import resume_widgets as rw
from ui.components import card, esc, section_header, status_badge_html
from ui.resume_selector import resume_selector
from ui.theme import DEFAULT_STATUS_STYLE, STATUS_STYLES

if TYPE_CHECKING:
    from services.application_service import ApplicationView, ResumeOption

_CSS = """
.sa-app-head{display:flex;gap:.6rem;align-items:center;flex-wrap:wrap;margin-bottom:.15rem}
.sa-app-title{font-weight:650;font-size:1.02rem;word-break:break-word}
.sa-text-block{line-height:1.55;word-break:break-word}
.sa-scroll{max-height:22rem;overflow-y:auto;padding-right:.25rem}
.sa-resume-gone{color:var(--sa-warning);font-weight:600}
.sa-summary{display:flex;gap:.5rem;flex-wrap:wrap;margin:.25rem 0 1rem}
"""


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_application_css() -> None:
    """Call once at the top of any page that uses these widgets."""
    pw.inject_profile_css()
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


# ------------------------------------------------------------- small helpers


def multiline_html(text: str, empty: str = "Not added", scroll: bool = False) -> str:
    """Safe HTML for user text, keeping line breaks."""
    if not text:
        return f'<span class="sa-muted">{esc(empty)}</span>'
    css_class = "sa-text-block sa-scroll" if scroll else "sa-text-block"
    return f'<div class="{css_class}">{esc(text).replace(chr(10), "<br>")}</div>'


def _email_html(email: str) -> str:
    if not email:
        return '<span class="sa-muted">Not added</span>'
    return f'<a href="mailto:{esc(email)}">{esc(email)}</a>'


def _resume_html(name: str, available: bool) -> str:
    if available:
        return esc(name)
    return f'<span class="sa-resume-gone">{esc(name)}</span> <span class="sa-muted">· resume file unavailable</span>'


def _date_html(iso_value: str, empty: str = "Not available") -> str:
    text = rw.format_datetime(iso_value) if iso_value else ""
    return esc(text) if text else f'<span class="sa-muted">{esc(empty)}</span>'


def blank_initial(resume_id: str = "") -> dict[str, str]:
    return {
        "company_name": "",
        "recruiter_email": "",
        "job_role": "",
        "job_url": "",
        "job_description": "",
        "additional_message": "",
        "email_style": DEFAULT_EMAIL_STYLE,
        "resume_id": resume_id,
        "resume_filename": "",
    }


def initial_from_application(application: Application) -> dict[str, str]:
    return application.editable_dict()


# ---------------------------------------------------------------------- form


@dataclass(frozen=True)
class FormSubmission:
    action: str  # "submit" or "cancel"
    values: dict[str, Any]


def application_form(
    prefix: str,
    initial: dict[str, str],
    resume_options: Sequence["ResumeOption"],
    submit_label: str,
    cancel_label: str = "Cancel",
    locked: bool = False,
    secondary_label: str = "",
) -> FormSubmission | None:
    """The create/edit form. `prefix` must be unique per form instance.

    locked=True is used after an application was sent: company, role, recipient, email
    style and resume are shown but can't be changed (the job URL, job description and
    notes stay editable). Returns None until a button is pressed. Validation and saving
    belong to the caller.
    """
    style_value = initial.get("email_style") or DEFAULT_EMAIL_STYLE
    style_index = EMAIL_STYLES.index(style_value) if style_value in EMAIL_STYLES else 0
    style_help = "\n".join(f"- **{name}**: {EMAIL_STYLE_HINTS[name]}" for name in EMAIL_STYLES)
    saved_resume_id = initial.get("resume_id", "")
    resume_id = saved_resume_id

    with st.form(f"{prefix}_form"):
        with card(f"{prefix}-company"):
            section_header("Company information", "Who are you applying to?")
            col_company, col_role = st.columns(2)
            company = col_company.text_input(
                "Company name *",
                value=initial.get("company_name", ""),
                key=f"{prefix}_company",
                placeholder="e.g., Acme Technologies",
                disabled=locked,
            )
            role = col_role.text_input(
                "Job role *",
                value=initial.get("job_role", ""),
                key=f"{prefix}_role",
                placeholder="e.g., Machine Learning Intern",
                disabled=locked,
            )
            email = st.text_input(
                "Recruiter / company email *",
                value=initial.get("recruiter_email", ""),
                key=f"{prefix}_email",
                placeholder="careers@company.com",
                disabled=locked,
            )
            job_url = st.text_input(
                "Job URL (optional)",
                value=initial.get("job_url", ""),
                key=f"{prefix}_url",
                placeholder="https://company.com/careers/job-123",
            )

        with card(f"{prefix}-details"):
            section_header(
                "Job details",
                "The job description is what lets the AI tailor your email to this role.",
            )
            description = st.text_area(
                "Job description *",
                value=initial.get("job_description", ""),
                key=f"{prefix}_description",
                height=200,
                placeholder="Paste the job description here.",
            )
            message = st.text_area(
                "Additional notes (optional)",
                value=initial.get("additional_message", ""),
                key=f"{prefix}_message",
                height=100,
                placeholder="e.g., I found this opportunity through LinkedIn.",
            )

        with card(f"{prefix}-resume"):
            if locked:
                section_header("Resume", "The resume used for this application (locked after sending).")
                name = initial.get("resume_filename") or "No resume attached"
                _md(f'<div class="sa-text-block">{esc(name)}</div>')
            else:
                section_header(
                    "Resume",
                    "Choose which resume to attach, use for the job match and for writing the email.",
                )
                keep = (saved_resume_id, initial.get("resume_filename", "")) if saved_resume_id else None
                resume_id = resume_selector(
                    resume_options,
                    selected_id=saved_resume_id,
                    key=f"{prefix}_resume",
                    keep_current=keep,
                )

        with card(f"{prefix}-prefs"):
            section_header("Application preferences")
            style = st.selectbox(
                "Email style",
                EMAIL_STYLES,
                index=style_index,
                key=f"{prefix}_style",
                help=style_help,
                disabled=locked,
            )
            st.caption("The style is saved with the application and used when the email is generated.")

        action_cols = st.columns([1.5, 1.2, 1, 2])
        submitted = action_cols[0].form_submit_button(submit_label, type="primary", use_container_width=True)
        secondary = (
            action_cols[1].form_submit_button(secondary_label, use_container_width=True) if secondary_label else False
        )
        cancelled = (
            action_cols[2].form_submit_button(cancel_label, use_container_width=True) if cancel_label else False
        )

    if cancelled:
        return FormSubmission("cancel", {})
    if submitted or secondary:
        return FormSubmission(
            "submit" if submitted else "secondary",
            {
                "company_name": company,
                "recruiter_email": email,
                "job_role": role,
                "job_url": job_url,
                "job_description": description,
                "additional_message": message,
                "email_style": style,
                "resume_id": resume_id,
            },
        )
    return None


# ------------------------------------------------------- history: summary + rows


def status_summary(total: int, by_status: Mapping[str, int]) -> None:
    """A compact strip of counts: Total plus one badge per status."""
    parts = [f'<span class="sa-badge sa-badge-neutral">Total · {int(total)}</span>']
    for code, label in APPLICATION_STATUS_LABELS.items():
        background, color = STATUS_STYLES.get(label, DEFAULT_STATUS_STYLE)
        parts.append(
            f'<span class="sa-badge" style="background:{background};color:{color}">'
            f"{esc(label)} · {int(by_status.get(code, 0))}</span>"
        )
    _md(f'<div class="sa-summary">{"".join(parts)}</div>')


_EMAIL_STATE_BADGES = {
    "Sent": ("sa-badge-success", "Email sent"),
    "Failed": ("sa-badge-danger", "Email failed"),
    "Generated": ("sa-badge-info", "Email generated"),
    "Not generated": ("sa-badge-neutral", "No email yet"),
}


def email_state_badge_html(email_state: str) -> str:
    """A badge for what happened to the email: Email sent / Email failed / Email generated / No email yet."""
    css, label = _EMAIL_STATE_BADGES.get(email_state, ("", ""))
    return f'<span class="sa-badge {css}">{esc(label)}</span>' if label else ""


def application_row(view: "ApplicationView", email_state: str = "") -> None:
    """Compact summary used inside a history list card (no job description, no email text)."""
    app = view.application
    created = pw.format_date(app.created_at)
    sent = f" · Sent {esc(pw.format_date(app.sent_at))}" if app.sent_at else ""
    link = f" · {pw.link_html(app.job_url)}" if app.job_url else ""
    _md(
        f"""
        <div class="sa-app-head"><span class="sa-app-title">{esc(app.job_role)} · {esc(app.company_name)}</span>
        {status_badge_html(status_label(app.status))} {email_state_badge_html(email_state)}</div>
        <div class="sa-meta">{esc(app.recruiter_email)} · Created {esc(created)}{sent}</div>
        <div class="sa-meta">Resume: {_resume_html(view.resume_name, view.resume_available)}{link}</div>
        """
    )


def application_preview(view: "ApplicationView") -> None:
    """Read-only APPLICATION details (not an email preview): fields, dates, job description, notes."""
    app = view.application
    with card(f"preview-{app.id}"):
        _md(
            f"""
            <div class="sa-app-head"><span class="sa-app-title">{esc(app.job_role)} · {esc(app.company_name)}</span>
            {status_badge_html(status_label(app.status))}</div>
            """
        )
        pw.kv_grid(
            [
                ("Company", pw.text_html(app.company_name)),
                ("Role", pw.text_html(app.job_role)),
                ("Recruiter email", _email_html(app.recruiter_email)),
                ("Job URL", pw.link_html(app.job_url)),
                ("Email style", pw.text_html(app.email_style)),
                ("Resume", _resume_html(view.resume_name, view.resume_available)),
                ("Status", status_badge_html(status_label(app.status))),
                ("Created", _date_html(app.created_at)),
                ("Last updated", _date_html(app.updated_at)),
                ("Sent", _date_html(app.sent_at, "Not sent yet")),
            ]
        )
    with card(f"preview-details-{app.id}"):
        pw.subhead("Job description")
        _md(multiline_html(app.job_description, "No job description added.", scroll=True))
        pw.subhead("Additional message")
        _md(multiline_html(app.additional_message, "No additional message."))
