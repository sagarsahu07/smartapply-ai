"""Single place that defines the app's pages and routes.

The sidebar is drawn by ui/sidebar.py (st.navigation runs with position="hidden"), so this module only says which
pages exist and how to reach them. The four workflow steps are numbered here:

    1 My Profile  ->  2 Upload Resume  ->  3 Gmail & Job Details  ->  4 Generate & Send
"""

from __future__ import annotations

from dataclasses import dataclass

import streamlit as st


@dataclass(frozen=True)
class Route:
    key: str
    title: str
    icon: str
    path: str
    url_path: str
    default: bool = False
    in_sidebar: bool = True  # registered with st.navigation(). False: a workspace shown inside the Dashboard
    step: int = 0  # 1-4 for the workflow steps, 0 otherwise


ROUTES: tuple[Route, ...] = (
    Route("dashboard", "Dashboard", ":material/home:", "views/dashboard.py", "dashboard", default=True),
    Route("profile", "My Profile", ":material/person:", "views/profile.py", "profile", step=1),
    Route("resumes", "Upload Resume", ":material/description:", "views/resumes.py", "resumes", step=2),
    Route("connect", "Gmail & Job Details", ":material/mail:", "views/connect_details.py", "gmail-and-job", step=3),
    Route("send", "Generate & Send", ":material/send:", "views/generate_send.py", "generate-and-send", step=4),
    Route("history", "Application History", ":material/history:", "views/history.py", "history"),
    Route("settings", "Account & Settings", ":material/settings:", "views/settings.py", "settings"),
    # Not registered pages: the follow-ups assistant and the raw application workspace open inside the Dashboard.
    Route("applications", "Applications", ":material/list_alt:", "views/applications.py", "applications", in_sidebar=False),
    Route("follow_ups", "Follow-ups", ":material/notifications:", "views/follow_ups.py", "follow-ups", in_sidebar=False),
)

WORKSPACE_KEY = "sa_workspace"
WORKFLOW_KEYS = tuple(route.key for route in sorted(ROUTES, key=lambda r: r.step) if route.step)
_ROUTE_BY_KEY = {route.key: route for route in ROUTES}

# Older route names still used by buttons across the app, mapped to where they now lead.
_ALIASES = {"new_application": "connect"}


def build_pages() -> list[st.Page]:
    """Create the st.Page objects for st.navigation()."""
    return [
        st.Page(
            route.path,
            title=route.title,
            icon=route.icon,
            url_path=None if route.default else route.url_path,
            default=route.default,
        )
        for route in ROUTES
        if route.in_sidebar
    ]


def route_for(key: str) -> Route:
    return _ROUTE_BY_KEY[_ALIASES.get(key, key)]


def go_to(route_key: str) -> None:
    """Navigate to another page by route key (e.g. go_to("connect")).

    "applications" opens the Application History page; "new_application" starts a fresh application at step 3.
    Workspace routes (follow-ups) open inside the Dashboard.
    """
    if route_key == "applications":
        route_key = "history"
    elif route_key == "new_application":
        from ui import workflow

        workflow.start_new_application()

    route = route_for(route_key)
    if not route.in_sidebar:
        st.session_state[WORKSPACE_KEY] = route.key
        st.switch_page(_ROUTE_BY_KEY["dashboard"].path)
    else:
        st.session_state.pop(WORKSPACE_KEY, None)
        st.switch_page(route.path)
