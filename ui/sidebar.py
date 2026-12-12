"""The sidebar: the four workflow steps with their completion state, Application History and Sign out.

Streamlit's own page list is switched off (st.navigation(position="hidden")), so this is the only navigation.
Every item is a real link to a registered page, and the page being viewed is highlighted by Streamlit itself.
"""

from __future__ import annotations

from typing import Sequence

import streamlit as st

from core import identity
from ui import workflow
from ui.components import user_chip
from ui.navigation import route_for

_DONE_ICON = ":material/check_circle:"
_TODO_ICON = ":material/radio_button_unchecked:"


def _page_for(pages: Sequence, route_key: str):
    title = route_for(route_key).title
    return next((page for page in pages if getattr(page, "title", "") == title), None)


def _link(pages: Sequence, route_key: str, label: str, icon: str, active_title: str = "") -> None:
    """One sidebar link. The page being viewed gets a container key starting "navact-", which the theme highlights."""
    page = _page_for(pages, route_key)
    if page is None:
        return
    active = bool(active_title) and getattr(page, "title", "") == active_title
    with st.container(key=f"{'navact' if active else 'nav'}-{route_key}"):
        st.page_link(page, label=label, icon=icon)


def render(pages: Sequence, active_title: str = "", progress: workflow.Progress | None = None) -> None:
    """Draw the sidebar (the logo sits above it, set by app.py with st.logo). `pages` are what st.navigation() was given."""
    signed_in = identity.current_user()
    progress = progress or workflow.get_progress()

    with st.sidebar:
        _link(pages, "dashboard", "Dashboard", ":material/home:", active_title)

        st.markdown(
            f'<div class="sa-side-title">Your workflow<span>{progress.completed_steps} of 4 done</span></div>',
            unsafe_allow_html=True,
        )
        for step in (1, 2, 3, 4):
            route = route_for(workflow.STEP_ROUTES[step])
            done = progress.done(step)
            _link(pages, route.key, f"{step}. {workflow.STEP_TITLES[step]}", _DONE_ICON if done else _TODO_ICON, active_title)

        st.markdown('<div class="sa-side-title">History</div>', unsafe_allow_html=True)
        _link(pages, "history", "Application History", ":material/history:", active_title)

        st.markdown('<div class="sa-side-spacer"></div>', unsafe_allow_html=True)
        if signed_in is not None:
            user_chip(signed_in.name or "Your account", signed_in.email)
        _link(pages, "settings", "Account & Settings", ":material/settings:", active_title)
        if st.button("Log out", key="sidebar-sign-out", icon=":material/logout:", use_container_width=True):
            identity.sign_out()
            workflow.clear_current_application()
            st.rerun()
        st.caption("Your data stays on this device")
