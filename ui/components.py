"""Reusable UI components.

Every page builds from these helpers so the look stays consistent.
No business logic or LLM calls live here.
"""

from __future__ import annotations

import html
from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator, NamedTuple, Sequence

import streamlit as st

from ui.navigation import go_to
from ui.theme import DEFAULT_STATUS_STYLE, STATUS_STYLES

if TYPE_CHECKING:
    from services.app_service import ApplicationItem


# ------------------------------------------------------------------ helpers


def _h(markup: str) -> str:
    """Collapse markup to one line (blank/indented lines break Markdown HTML blocks)."""
    return "".join(line.strip() for line in markup.strip().splitlines())


def _render(markup: str) -> None:
    st.markdown(_h(markup), unsafe_allow_html=True)


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


_NOTICE_MARKS = {"success": "&#10003;", "error": "&#215;", "warning": "!", "info": "i"}
_TOAST_ICONS = {"success": ":material/check_circle:", "error": ":material/error:", "warning": ":material/warning:", "info": ":material/info:"}


# ------------------------------------------------------------------- layout


@contextmanager
def card(key: str) -> Iterator[None]:
    """A white card container. `key` must be unique on the page.

    Keys starting with "danger" get a red border (e.g. card("danger-zone")).
    """
    with st.container(key=f"sa-card-{key}"):
        yield


def page_header(title: str, subtitle: str | None = None) -> None:
    sub = f'<div class="sa-page-subtitle">{esc(subtitle)}</div>' if subtitle else ""
    _render(f'<div class="sa-page-header"><div class="sa-page-title">{esc(title)}</div>{sub}</div>')


def section_header(title: str, description: str | None = None) -> None:
    desc = f'<div class="sa-section-desc">{esc(description)}</div>' if description else ""
    _render(f'<div class="sa-section-title">{esc(title)}</div>{desc}')


def text_block(title: str, description: str | None = None) -> None:
    desc = f'<div class="sa-meta">{esc(description)}</div>' if description else ""
    _render(f'<div class="sa-block-title">{esc(title)}</div>{desc}')


def brand_hero(title: str, tagline: str, description: str) -> None:
    _render(
        f"""
        <div class="sa-hero">
        <div class="sa-hero-brand"><span class="sa-hero-logo" aria-hidden="true">&#10003;</span><span>{esc(title)}</span></div>
        <div class="sa-hero-title">{esc(tagline)}</div>
        <div class="sa-hero-text">{esc(description)}</div>
        </div>
        """
    )


# ---------------------------------------------------------------- user area


def user_chip(name: str, subtitle: str = "") -> None:
    initials = "".join(part[0] for part in name.split()[:2]).upper() or "?"
    sub = f'<div class="sa-user-email">{esc(subtitle)}</div>' if subtitle else ""
    _render(
        f"""
        <div class="sa-user"><div class="sa-avatar">{esc(initials)}</div>
        <div><div class="sa-user-name">{esc(name)}</div>{sub}</div></div>
        """
    )


def completion_bar(percent: int, label: str = "Profile completion") -> None:
    pct = max(0, min(100, int(percent)))
    _render(
        f"""
        <div class="sa-progress-head"><span>{esc(label)}</span><strong>{pct}%</strong></div>
        <div class="sa-progress"><span style="width:{pct}%"></span></div>
        """
    )


# ------------------------------------------------------------------ stats


class Stat(NamedTuple):
    label: str
    value: str | int
    hint: str = ""
    icon: str = ""


def stat_card(stat: Stat) -> None:
    icon = ""  # decorative icons were removed for a cleaner look; the field stays for API compatibility
    hint = f'<div class="sa-stat-hint">{esc(stat.hint)}</div>' if stat.hint else ""
    _render(
        f"""
        <div class="sa-stat">
        <div class="sa-stat-top"><div class="sa-stat-label">{esc(stat.label)}</div>{icon}</div>
        <div class="sa-stat-value">{esc(stat.value)}</div>{hint}
        </div>
        """
    )


def stat_row(stats: Sequence[Stat]) -> None:
    columns = st.columns(len(stats), gap="medium")
    for column, stat in zip(columns, stats):
        with column:
            stat_card(stat)


# ----------------------------------------------------------------- badges


def status_badge_html(status: str) -> str:
    background, color = STATUS_STYLES.get(status, DEFAULT_STATUS_STYLE)
    return f'<span class="sa-badge" style="background:{background};color:{color}">{esc(status)}</span>'


def badge(text: str, kind: str = "neutral") -> None:
    """Small colored pill. kind: neutral | success | warning | danger | info."""
    if kind not in {"neutral", "success", "warning", "danger", "info"}:
        kind = "neutral"
    _render(f'<span class="sa-badge sa-badge-{kind}">{esc(text)}</span>')


# ---------------------------------------------------------- lists and files


def application_list(items: Sequence["ApplicationItem"]) -> None:
    rows = []
    for item in items:
        when = item.applied_on.strftime("%b %d, %Y") if item.applied_on else "Not sent yet"
        rows.append(
            f'<div class="sa-row"><div>'
            f'<div class="sa-row-title">{esc(item.role)} · {esc(item.company)}</div>'
            f'<div class="sa-meta">{esc(item.email)} · {esc(when)}</div></div>'
            f"{status_badge_html(item.status)}</div>"
        )
    _render("".join(rows))


def resume_card_header(name: str, meta: str, is_default: bool) -> None:
    default = '<span class="sa-badge sa-badge-success">Default</span>' if is_default else ""
    _render(
        f"""
        <div class="sa-file"><div class="sa-file-icon" aria-hidden="true">PDF</div>
        <div><div class="sa-file-name"><span>{esc(name)}</span>{default}</div>
        <div class="sa-meta">{esc(meta)}</div></div></div>
        """
    )


def steps(items: Sequence[tuple[str, str]]) -> None:
    parts = []
    for index, (title, description) in enumerate(items, start=1):
        parts.append(
            f'<div class="sa-step"><div class="sa-step-num">{index}</div>'
            f'<div><div class="sa-step-title">{esc(title)}</div>'
            f'<div class="sa-meta">{esc(description)}</div></div></div>'
        )
    _render("".join(parts))


# ---------------------------------------------------------- states & feedback


def empty_state(icon: str, title: str, description: str) -> None:
    _render(
        f"""
        <div class="sa-empty">
        <div class="sa-empty-title">{esc(title)}</div>
        <div class="sa-empty-desc">{esc(description)}</div></div>
        """
    )


def empty_state_with_action(
    icon: str,
    title: str,
    description: str,
    action_label: str,
    route_key: str,
    key: str,
) -> None:
    """Empty state followed by a centered primary button that navigates to a page."""
    empty_state(icon, title, description)
    with st.container(key=f"sa-center-{key}"):
        if st.button(action_label, type="primary", key=key):
            go_to(route_key)


def notice(kind: str, message: str, title: str | None = None, items: Sequence[str] | None = None) -> None:
    """Inline banner. kind: success | error | warning | info."""
    if kind not in _NOTICE_MARKS:
        kind = "info"
    title_html = f'<div class="sa-notice-title">{esc(title)}</div>' if title else ""
    items_html = ""
    if items:
        items_html = "<ul>" + "".join(f"<li>{esc(item)}</li>" for item in items) + "</ul>"
    _render(
        f"""
        <div class="sa-notice sa-notice-{kind}" role="{"alert" if kind == "error" else "status"}"><div class="sa-notice-mark" aria-hidden="true">{_NOTICE_MARKS[kind]}</div>
        <div>{title_html}<div>{esc(message)}</div>{items_html}</div></div>
        """
    )


def toast(message: str, kind: str = "info") -> None:
    st.toast(message, icon=_TOAST_ICONS.get(kind, ":material/info:"))


def loading_state(title: str = "Working on it...", detail: str = "Please wait."):
    """Show a loading block. Returns the placeholder; call .empty() to remove it."""
    placeholder = st.empty()
    placeholder.markdown(
        _h(
            f"""
            <div class="sa-loading"><div class="sa-spinner"></div>
            <div><div class="sa-block-title">{esc(title)}</div>
            <div class="sa-meta">{esc(detail)}</div></div></div>
            """
        ),
        unsafe_allow_html=True,
    )
    return placeholder


@contextmanager
def processing(title: str, detail: str = "Please wait.") -> Iterator[None]:
    """Show a loading block while the wrapped code runs.

    with processing("Generating your application email..."):
        result = service_call()
    """
    placeholder = loading_state(title, detail)
    try:
        yield
    finally:
        placeholder.empty()


def disabled_hint(message: str) -> None:
    """Explain why an action is unavailable."""
    _render(f'<div class="sa-disabled-hint">{esc(message)}</div>')
