"""Job description analysis UI: analysis results and the candidate match.

Reuses the Phase 2/3 design tokens and helpers. No business logic or storage here.
"""

from __future__ import annotations

from typing import Sequence

import streamlit as st

from core.jd_models import CandidateJobMatch, JobDescriptionAnalysis, RelevantEntry
from ui import profile_widgets as pw
from ui import resume_widgets as rw
from ui.components import card, completion_bar, esc, notice, section_header

_CSS = """
.sa-chip-ok{background:var(--sa-success-soft);color:var(--sa-success)}
.sa-chip-warn{background:var(--sa-warning-soft);color:var(--sa-warning)}
.sa-chip-soft{background:#F1F5F9;color:#475569}
.sa-ul{margin:.2rem 0 .7rem;padding-left:1.1rem}
.sa-ul li{margin:.25rem 0;word-break:break-word}
.sa-score{display:flex;gap:1rem;align-items:center;margin-bottom:.25rem}
.sa-score-num{font-size:2.6rem;font-weight:700;line-height:1;color:var(--sa-primary)}
.sa-score-title{font-weight:650}
.sa-score-sub{color:var(--sa-text-muted);font-size:.9rem}
.sa-entry-chips{margin-top:.35rem}
"""

_STATUS_TEXT = {
    "met": "Appears to meet the requirement",
    "partial": "Partly matches",
    "not_found": "Not found in provided profile/resume",
    "unknown": "Couldn't be compared",
    "not_specified": "Not specified in the job description",
}


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_analysis_css() -> None:
    """Call once at the top of the page, after the other CSS injections."""
    pw.inject_profile_css()
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


# ------------------------------------------------------------------ helpers


def chips_html(items: Sequence[str], kind: str = "", empty: str = "None listed") -> str:
    if not items:
        return f'<span class="sa-muted">{esc(empty)}</span>'
    extra = f" sa-chip-{kind}" if kind else ""
    return "".join(f'<span class="sa-chip{extra}">{esc(item)}</span>' for item in items)


def _ul_html(items: Sequence[str]) -> str:
    return '<ul class="sa-ul">' + "".join(f"<li>{esc(item)}</li>" for item in items) + "</ul>"


def _block(title: str, items: Sequence[str], kind: str = "", empty: str = "None listed", as_list: bool = False) -> None:
    pw.subhead(title)
    if as_list and items:
        _md(_ul_html(items))
    else:
        _md(chips_html(items, kind, empty))


def _entries(title: str, entries: Sequence[RelevantEntry], empty: str) -> None:
    pw.subhead(title)
    if not entries:
        _md(f'<span class="sa-muted">{esc(empty)}</span>')
        return
    rows = []
    for entry in entries:
        detail = f'<div class="sa-muted">{esc(entry.detail)}</div>' if entry.detail else ""
        rows.append(
            f'<div class="sa-edu-item"><div class="sa-edu-title">{esc(entry.title)}</div>{detail}'
            f'<div class="sa-entry-chips">{chips_html(entry.matched, "ok")}</div></div>'
        )
    _md("".join(rows))


# ------------------------------------------------------------ JD analysis


def jd_analysis_view(analysis: JobDescriptionAnalysis, application_role: str, uid: str) -> None:
    """Structured results of the job description analysis."""
    with card(f"jd-overview-{uid}"):
        section_header("Role overview", "What the job description says about the role.")
        pw.kv_grid(
            [
                ("Detected role", pw.text_html(analysis.job_title)),
                ("Your application role", pw.text_html(application_role)),
                ("Company in description", pw.text_html(analysis.company)),
                ("Location", pw.text_html(analysis.location)),
                ("Employment type", pw.text_html(analysis.employment_type)),
            ]
        )
        if analysis.summary:
            pw.subhead("Summary")
            _md(f'<div class="sa-text-block">{esc(analysis.summary)}</div>')

    if not analysis.has_requirements():
        notice(
            "info",
            "No specific requirements could be extracted. Try pasting the full description, "
            "including its requirements section.",
        )

    with card(f"jd-skills-{uid}"):
        section_header("Skills & technologies")
        _block("Required skills", analysis.required_skills, empty="None clearly marked as required")
        _block("Preferred skills", analysis.preferred_skills, kind="soft", empty="None clearly marked as preferred")
        if analysis.technical_skills:
            _block("Technical skills", analysis.technical_skills)
        if analysis.tools_and_technologies:
            _block("Tools & technologies", analysis.tools_and_technologies)
        if analysis.soft_skills:
            _block("Soft skills", analysis.soft_skills, kind="soft")

    with card(f"jd-details-{uid}"):
        section_header("Responsibilities & requirements")
        _block("Responsibilities", analysis.responsibilities, empty="None found", as_list=True)
        _block("Experience requirements", analysis.experience_requirements, empty="Not specified", as_list=True)
        _block("Education requirements", analysis.education_requirements, empty="Not specified", as_list=True)
        if analysis.certifications:
            _block("Certifications", analysis.certifications, as_list=True)
        if analysis.other_requirements:
            _block("Other requirements", analysis.other_requirements, as_list=True)
        if analysis.keywords:
            _block("Keywords", analysis.keywords, kind="soft")

    if analysis.warnings:
        notice("warning", "About this analysis:", items=analysis.warnings)
    method = "AI-assisted" if analysis.method == "ai" else "Basic analyzer"
    when = rw.format_datetime(analysis.analyzed_at)
    st.caption(f"Analyzed {when} · {method}" if when else method)


# ----------------------------------------------------------- candidate match


def candidate_match_view(match: CandidateJobMatch, uid: str) -> None:
    """Comparison between the job and the candidate's profile + resume."""
    section_header("Candidate match", "How your saved profile and resume line up with this job.")

    if not match.available:
        notice("info", match.notes[0] if match.notes else "Candidate comparison is unavailable.")
        for extra in match.notes[1:]:
            st.caption(extra)
        return

    with card(f"jd-score-{uid}"):
        if match.score is not None:
            _md(
                f'<div class="sa-score"><div class="sa-score-num">{match.score}%</div>'
                f'<div><div class="sa-score-title">Estimated profile match</div>'
                f'<div class="sa-score-sub">{esc(match.score_label)}</div></div></div>'
            )
            completion_bar(match.score, "Estimated profile match")
        else:
            notice("info", "A match score can't be estimated for this job description.")
        st.caption(
            "This estimate compares keywords in the job description with your saved profile and resume. "
            "It is not a prediction of hiring decisions."
        )
        with st.expander("How this score is calculated"):
            lines = []
            for component in match.components:
                if component.coverage is None:
                    summary = "not applicable (weight rebalanced)"
                else:
                    summary = f"{round(component.coverage * 100)}% covered"
                lines.append(
                    f"<li><strong>{esc(component.label)}</strong> (weight {component.weight}): "
                    f"{esc(summary)}. {esc(component.detail)}</li>"
                )
            _md(f'<ul class="sa-ul">{"".join(lines)}</ul>')
            st.caption(
                "Score = 100 × Σ(weight × coverage) ÷ Σ(weights that apply). Required skills count the most; "
                "components with nothing to measure are skipped."
            )

    with card(f"jd-skillmatch-{uid}"):
        section_header("Skills comparison")
        _block("Matching skills", match.matching_skills, kind="ok", empty="No listed skills were found in your data")
        missing = [*match.missing_required_skills]
        _block("Required skills not found in provided profile/resume", missing, kind="warn", empty="None. All required skills were found")
        if match.missing_preferred_skills:
            _block("Preferred skills not found", match.missing_preferred_skills, kind="soft")
        if match.matching_technologies:
            _block("Matching technologies", match.matching_technologies, kind="ok")
        if match.missing_technologies:
            _block("Other technologies not found", match.missing_technologies, kind="soft")

    with card(f"jd-relevant-{uid}"):
        section_header("Relevant experience from your resume")
        _entries("Relevant projects", match.relevant_projects, "No clearly relevant projects were found.")
        _entries("Relevant experience", match.relevant_experience, "No relevant work experience or internships were found.")
        if match.relevant_certifications:
            _entries("Relevant certifications", match.relevant_certifications, "")
        pw.subhead("Education & experience requirements")
        _md(
            "<ul class='sa-ul'>"
            f"<li><strong>Education:</strong> {esc(_STATUS_TEXT.get(match.education_match, ''))}</li>"
            f"<li><strong>Experience:</strong> {esc(_STATUS_TEXT.get(match.experience_match, ''))}</li>"
            "</ul>"
        )

    with card(f"jd-insights-{uid}"):
        section_header("Strengths & gaps")
        _block("Strengths", match.strengths, empty="No clear strengths were identified", as_list=True)
        _block("Gaps", match.gaps, empty="No gaps were identified", as_list=True)

    for note in match.notes:
        st.caption(note)
