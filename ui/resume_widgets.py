"""Resume Intelligence UI: status summary and the readable resume overview.

Reuses the Phase 2/3 design tokens and classes. No business logic here.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Sequence

import streamlit as st

from core.models import ResumeData
from ui import profile_widgets as pw
from ui.components import esc

if TYPE_CHECKING:
    from services.resume_intelligence import ResumeStatus

_NOT_FOUND = '<span class="sa-muted">Not found</span>'


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def format_datetime(iso_value: str) -> str:
    try:
        return datetime.fromisoformat(iso_value).astimezone().strftime("%b %d, %Y, %I:%M %p")
    except (ValueError, TypeError):
        return ""


def _text(value: str) -> str:
    return esc(value) if value else _NOT_FOUND


def _link(value: str) -> str:
    return pw.link_html(value) if value else _NOT_FOUND


def _bullets(items: Sequence[str]) -> str:
    inner = "".join(f"<li>{esc(item)}</li>" for item in items)
    return f'<ul style="margin:.3rem 0 0;padding-left:1.1rem">{inner}</ul>'


def _entry(title: str, details: Sequence[str] = (), bullets: Sequence[str] = ()) -> str:
    parts = [f'<div class="sa-edu-title">{esc(title)}</div>']
    for detail in details:
        if detail:
            parts.append(f'<div class="sa-muted">{esc(detail)}</div>')
    if bullets:
        parts.append(_bullets(bullets))
    return f'<div class="sa-edu-item">{"".join(parts)}</div>'


# ------------------------------------------------------------------- status


def status_summary(status: "ResumeStatus") -> None:
    """Status / Parsed / Pages / Last processed / Method."""
    data = status.data
    file_badge = (
        '<span class="sa-badge sa-badge-info">Uploaded</span>'
        if status.file_exists
        else '<span class="sa-badge sa-badge-danger">File missing</span>'
    )
    parsed_badge = (
        '<span class="sa-badge sa-badge-success">Yes</span>'
        if data
        else '<span class="sa-badge sa-badge-neutral">No</span>'
    )
    items: list[tuple[str, str]] = [("Status", file_badge), ("Parsed", parsed_badge)]
    if data:
        meta = data.metadata
        items += [
            ("Pages", esc(meta.page_count) if meta.page_count else "—"),
            ("Last processed", esc(format_datetime(meta.parsed_at)) or "—"),
            ("Analysis", "AI-assisted" if meta.method == "ai" else "Basic parser"),
        ]
    pw.kv_grid(items)


# ----------------------------------------------------------------- overview


def resume_overview(data: ResumeData) -> None:
    """Readable summary of everything extracted from the resume."""
    counts = data.section_counts()
    if counts:
        summary = " · ".join(f"{label}: {number}" for label, number in counts.items())
        _md(f'<div class="sa-muted">Found: {esc(summary)}</div>')
    else:
        _md('<div class="sa-muted">No structured details could be found in this resume.</div>')

    info = data.personal_info
    pw.subhead("Contact details found in the resume")
    pw.kv_grid(
        [
            ("Name", _text(info.full_name)),
            ("Email", _text(info.email)),
            ("Phone", _text(info.phone)),
            ("Location", _text(info.location)),
            ("LinkedIn", _link(info.linkedin)),
            ("GitHub", _link(info.github)),
            ("Portfolio", _link(info.portfolio)),
        ]
    )

    if data.summary:
        pw.subhead("Summary")
        _md(f"<div>{esc(data.summary)}</div>")

    if data.skills or data.technical_skills:
        pw.subhead("Skills")
        pw.chips(data.all_skills(), "")
    if data.soft_skills:
        pw.subhead("Soft skills")
        pw.chips(data.soft_skills, "")

    if data.education:
        pw.subhead("Education")
        pw.education_view(data.education)

    for title, items in (("Experience", data.experience), ("Internships", data.internships)):
        if items:
            pw.subhead(title)
            _md(
                "".join(
                    _entry(
                        " · ".join(part for part in (item.title, item.organization) if part) or "Untitled",
                        [" · ".join(part for part in (item.duration, item.location) if part)],
                        item.highlights,
                    )
                    for item in items
                )
            )

    if data.projects:
        pw.subhead("Projects")
        _md(
            "".join(
                _entry(
                    project.name,
                    [
                        project.description,
                        f"Technologies: {', '.join(project.technologies)}" if project.technologies else "",
                        project.link,
                    ],
                    project.highlights,
                )
                for project in data.projects
            )
        )

    if data.certifications:
        pw.subhead("Certifications")
        _md(
            "".join(
                _entry(cert.name, [" · ".join(part for part in (cert.issuer, cert.date) if part)])
                for cert in data.certifications
            )
        )

    for title, items in (
        ("Achievements", data.achievements),
        ("Publications", data.publications),
    ):
        if items:
            pw.subhead(title)
            _md(_bullets(items))

    if data.languages:
        pw.subhead("Languages")
        pw.chips(data.languages, "")

    for title, lines in data.other_sections.items():
        pw.subhead(title)
        _md(_bullets(lines))
