"""Profile-specific UI pieces: edit-form widgets and read-only renderers.

The profile CSS reuses the Phase 2 design tokens (--sa-*). No business logic
and no storage access here.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Sequence

import streamlit as st

from core.models import EDUCATION_FIELDS, CandidateProfile, EducationEntry
from services.validation import MAX_EDUCATION
from ui import state
from ui.components import esc

P = state.DRAFT_PREFIX
_TEXT_FIELDS = ("full_name", "email", "phone", "linkedin", "github", "portfolio")

_CSS = """
.sa-kv-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(15rem,1fr));gap:1rem 1.5rem}
.sa-kv-label{font-size:.75rem;font-weight:600;text-transform:uppercase;letter-spacing:.04em;color:var(--sa-text-muted)}
.sa-kv-value{margin-top:.15rem;word-break:break-word}
.sa-kv-value a{color:var(--sa-primary);text-decoration:none;font-weight:500}
.sa-kv-value a:hover{text-decoration:underline}
.sa-muted{color:var(--sa-text-muted)}
.sa-chip{display:inline-block;padding:.25rem .7rem;border-radius:999px;background:var(--sa-primary-soft);color:var(--sa-primary);font-size:.85rem;font-weight:600;margin:0 .4rem .4rem 0}
.sa-edu-item{padding:.7rem 0;border-bottom:1px solid var(--sa-border)}
.sa-edu-item:first-child{padding-top:0}
.sa-edu-item:last-child{border-bottom:0;padding-bottom:0}
.sa-edu-title{font-weight:650}
.sa-subhead{font-weight:650;font-size:.95rem;margin:.25rem 0 .5rem}
"""


def _md(markup: str) -> None:
    st.markdown("".join(line.strip() for line in markup.strip().splitlines()), unsafe_allow_html=True)


def inject_profile_css() -> None:
    st.markdown(f"<style>{''.join(line.strip() for line in _CSS.splitlines())}</style>", unsafe_allow_html=True)


# ---------------------------------------------------------------- formatting


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024 * 1024:
        return f"{max(1, round(num_bytes / 1024))} KB"
    return f"{num_bytes / 1024 / 1024:.1f} MB"


def format_date(iso_value: str) -> str:
    try:
        return datetime.fromisoformat(iso_value).strftime("%b %d, %Y")
    except (ValueError, TypeError):
        return ""


# ---------------------------------------------------------- draft (edit form)


def _edu_key(entry_id: int, name: str) -> str:
    return f"{P}edu_{entry_id}_{name}"


def init_draft(profile: CandidateProfile | None) -> None:
    """Load a profile (or a blank one) into the edit-form widget keys."""
    state.clear_profile_draft()
    current = profile or CandidateProfile()

    for name in _TEXT_FIELDS:
        st.session_state[f"{P}{name}"] = getattr(current, name)

    for key, values in (("skills", current.skills), ("roles", current.preferred_roles)):
        st.session_state[f"{P}{key}_opts"] = list(values)
        st.session_state[f"{P}{key}"] = list(values)
        st.session_state[f"{P}{key}_input"] = ""

    entries = current.education or [EducationEntry()]
    ids: list[int] = []
    for index, entry in enumerate(entries):
        ids.append(index)
        for name in EDUCATION_FIELDS:
            st.session_state[_edu_key(index, name)] = getattr(entry, name)
    st.session_state[f"{P}edu_ids"] = ids
    st.session_state[f"{P}edu_next"] = len(entries)


def draft_exists() -> bool:
    """False if Streamlit dropped the widget state (e.g. user left the page)."""
    return f"{P}full_name" in st.session_state and f"{P}edu_ids" in st.session_state


def collect_form() -> dict:
    """Read the current edit-form values into a plain dict for the service layer."""
    data: dict = {name: st.session_state.get(f"{P}{name}", "") for name in _TEXT_FIELDS}
    data["education"] = [
        {name: st.session_state.get(_edu_key(entry_id, name), "") for name in EDUCATION_FIELDS}
        for entry_id in st.session_state.get(f"{P}edu_ids", [])
    ]
    data["skills"] = list(st.session_state.get(f"{P}skills", []))
    data["preferred_roles"] = list(st.session_state.get(f"{P}roles", []))
    return data


# -------------------------------------------------------------- tag editor


def _split_tags(raw: str) -> list[str]:
    return [" ".join(part.split()) for part in re.split(r"[,\n]+", raw or "") if part.strip()]


def _add_tags(name: str, max_items: int, max_len: int) -> None:
    sel_key = f"{P}{name}"
    opts_key = f"{sel_key}_opts"
    input_key = f"{sel_key}_input"

    options = list(st.session_state.get(opts_key, []))
    selected = list(st.session_state.get(sel_key, []))
    known = {option.lower(): option for option in options}
    limit_hit = False

    for item in _split_tags(st.session_state.get(input_key, "")):
        item = item[:max_len]
        canonical = known.get(item.lower(), item)
        if canonical in selected:
            continue
        if len(selected) >= max_items:
            limit_hit = True
            continue
        if canonical.lower() not in known:
            options.append(canonical)
            known[canonical.lower()] = canonical
        selected.append(canonical)

    st.session_state[opts_key] = options
    st.session_state[sel_key] = selected
    st.session_state[input_key] = ""
    if limit_hit:
        st.toast(f"You can add up to {max_items} items.", icon=":material/warning:")


def tag_editor(
    name: str,
    singular_label: str,
    list_label: str,
    placeholder: str,
    max_items: int,
    max_len: int,
) -> None:
    """Add many values (comma-separated or one at a time); remove with the chip's ×."""
    sel_key = f"{P}{name}"
    input_col, button_col = st.columns([4, 1], vertical_alignment="bottom")
    input_col.text_input(
        f"Add {singular_label}",
        key=f"{sel_key}_input",
        placeholder=placeholder,
        on_change=_add_tags,
        args=(name, max_items, max_len),
    )
    button_col.button(
        "Add",
        key=f"{sel_key}_add",
        on_click=_add_tags,
        args=(name, max_items, max_len),
        use_container_width=True,
    )
    st.multiselect(
        list_label,
        options=st.session_state.get(f"{sel_key}_opts", []),
        key=sel_key,
        placeholder="Nothing added yet",
    )


# --------------------------------------------------------- education editor


def _add_education() -> None:
    ids = list(st.session_state.get(f"{P}edu_ids", []))
    new_id = st.session_state.get(f"{P}edu_next", len(ids))
    st.session_state[f"{P}edu_next"] = new_id + 1
    for name in EDUCATION_FIELDS:
        st.session_state[_edu_key(new_id, name)] = ""
    ids.append(new_id)
    st.session_state[f"{P}edu_ids"] = ids


def _remove_education(entry_id: int) -> None:
    ids = [i for i in st.session_state.get(f"{P}edu_ids", []) if i != entry_id]
    for name in EDUCATION_FIELDS:
        key = _edu_key(entry_id, name)
        if key in st.session_state:
            del st.session_state[key]
    st.session_state[f"{P}edu_ids"] = ids


def education_editor() -> None:
    ids = st.session_state.get(f"{P}edu_ids", [])
    if not ids:
        st.caption("No education added. Add an entry if it's relevant to your applications.")

    for position, entry_id in enumerate(ids, start=1):
        head, remove = st.columns([4, 1], vertical_alignment="center")
        head.markdown(f"**Education {position}**")
        remove.button(
            "Remove",
            key=f"{P}edu_{entry_id}_remove",
            on_click=_remove_education,
            args=(entry_id,),
            use_container_width=True,
        )
        col_a, col_b = st.columns(2)
        col_a.text_input("Degree *", key=_edu_key(entry_id, "degree"), placeholder="e.g., B.Tech, BCA, MBA, Diploma")
        col_b.text_input(
            "Field / specialization",
            key=_edu_key(entry_id, "field_of_study"),
            placeholder="e.g., Computer Science",
        )
        st.text_input("Institution *", key=_edu_key(entry_id, "institution"), placeholder="e.g., XYZ University")
        col_c, col_d = st.columns(2)
        col_c.text_input(
            "Graduation / expected graduation",
            key=_edu_key(entry_id, "graduation"),
            placeholder="e.g., 2026 or May 2026 (Expected)",
        )
        col_d.text_input(
            "CGPA / percentage (optional)",
            key=_edu_key(entry_id, "score"),
            placeholder="e.g., 8.5 CGPA or 82%",
        )
        if position < len(ids):
            st.divider()

    st.button(
        "+ Add education" if ids else "+ Add an education entry",
        key=f"{P}edu_add",
        on_click=_add_education,
        disabled=len(ids) >= MAX_EDUCATION,
    )


# ------------------------------------------------------------ view renderers


def text_html(value: str) -> str:
    return esc(value) if value else '<span class="sa-muted">Not added</span>'


def link_html(url: str) -> str:
    if not url:
        return '<span class="sa-muted">Not added</span>'
    if not url.lower().startswith(("http://", "https://")):
        return esc(url)
    shown = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(shown)}</a>'


def kv_grid(items: Sequence[tuple[str, str]]) -> None:
    """items: (label, already-safe HTML value)."""
    cells = "".join(
        f'<div><div class="sa-kv-label">{esc(label)}</div><div class="sa-kv-value">{value}</div></div>'
        for label, value in items
    )
    _md(f'<div class="sa-kv-grid">{cells}</div>')


def chips(items: Sequence[str], empty_text: str) -> None:
    if not items:
        _md(f'<span class="sa-muted">{esc(empty_text)}</span>')
        return
    _md("".join(f'<span class="sa-chip">{esc(item)}</span>' for item in items))


def education_view(entries: Sequence[EducationEntry]) -> None:
    if not entries:
        _md('<span class="sa-muted">No education added yet.</span>')
        return
    rows = []
    for entry in entries:
        title = " in ".join(part for part in (entry.degree, entry.field_of_study) if part)
        details = " · ".join(part for part in (entry.institution, entry.graduation, entry.score) if part)
        rows.append(
            f'<div class="sa-edu-item"><div class="sa-edu-title">{esc(title)}</div>'
            f'<div class="sa-muted">{esc(details)}</div></div>'
        )
    _md("".join(rows))


def subhead(text: str) -> None:
    _md(f'<div class="sa-subhead">{esc(text)}</div>')
