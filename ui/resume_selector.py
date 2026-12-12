"""Reusable resume selector (New Application and Edit Application).

Shows the active resumes (primary preselected for new applications), an explicit
"no resume" choice, and, when editing an application whose current resume is no longer
in the active library, an option to KEEP it, so saving never silently swaps the resume.
Returns the chosen resume id ("" = no resume). No storage access here.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Sequence

import streamlit as st

from core.models import PARSE_FAILED, PARSE_PARSED
from ui.components import notice

if TYPE_CHECKING:
    from services.application_service import ResumeOption

NO_RESUME_ID = ""
NO_RESUME_LABEL = "No resume (send without an attachment)"


def default_resume_id(options: Sequence["ResumeOption"]) -> str:
    """Primary resume if it can be used, else the first usable one, else none."""
    for option in options:
        if option.is_primary and option.file_exists:
            return option.id
    for option in options:
        if option.file_exists:
            return option.id
    return NO_RESUME_ID


def _option_label(option: "ResumeOption") -> str:
    stem = os.path.splitext(option.filename)[0]
    base = option.filename if (not option.name or option.name == stem) else f"{option.name} — {option.filename}"
    tags: list[str] = []
    if option.is_primary:
        tags.append("Primary")
    if option.parse_status == PARSE_PARSED:
        tags.append("Parsed")
    elif option.parse_status == PARSE_FAILED:
        tags.append("Parse failed")
    else:
        tags.append("Not analyzed")
    if not option.file_exists:
        tags.append("file missing")
    return f"{base} · {' · '.join(tags)}"


def resume_selector(
    options: Sequence["ResumeOption"],
    selected_id: str,
    key: str,
    label: str = "Resume",
    keep_current: tuple[str, str] | None = None,
) -> str:
    """Render the selector and return the chosen resume id.

    keep_current: (resume_id, filename) of the application's current resume, used only when it
    is not among `options` (archived or removed).
    """
    ids: list[str] = [option.id for option in options]
    names: dict[str, str] = {option.id: _option_label(option) for option in options}

    if keep_current and keep_current[0] and keep_current[0] not in names:
        keep_id, keep_name = keep_current
        ids.append(keep_id)
        names[keep_id] = f"{keep_name or 'Current resume'} (current — not in your active library)"

    if not ids:
        notice(
            "info",
            "No resume uploaded yet. You can still create the application and add a resume later "
            "from the Resumes page.",
            title="No resume yet",
        )
        return NO_RESUME_ID

    if selected_id not in ids:  # only an application that currently has no resume may keep "no resume"
        ids.append(NO_RESUME_ID)
        names[NO_RESUME_ID] = NO_RESUME_LABEL
    index = ids.index(selected_id) if selected_id in ids else 0

    value = st.selectbox(
        label,
        ids,
        index=index,
        format_func=lambda resume_id: names.get(resume_id, resume_id),
        key=key,
    )
    st.caption(
        "This resume is used for the job match, the AI email and the attachment. "
        "Your primary resume is preselected for new applications. Manage resumes on the Resumes page."
    )
    return value
