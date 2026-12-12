"""Session-backed UI state.

Holds only UI concerns (view/edit mode, flash messages, form errors, which
application is open, a pending delete, history paging). Real data lives in
storage and is read via services.
"""

from __future__ import annotations

import streamlit as st

DRAFT_PREFIX = "pfd_"  # every profile edit-form widget/key starts with this

_MODE_KEY = "sa_profile_mode"
_FLASH_KEY = "sa_flash"
_ERRORS_KEY = "sa_profile_form_errors"

_APP_MODE_KEY = "sa_app_mode"  # "list" | "view" | "edit"  (Applications page)
_APP_SELECTED_KEY = "sa_app_selected"  # application id being viewed/edited
_NEW_APP_CREATED_KEY = "sa_new_app_created"  # id just created on the New Application page
_NEW_APP_NONCE_KEY = "sa_new_app_nonce"  # changing it gives the create form fresh widgets
_DELETE_PENDING_KEY = "sa_app_delete_pending"  # application waiting for a delete confirmation
_HISTORY_PAGES_KEY = "sa_history_pages"  # how many pages of the history list are shown
_HISTORY_SIGNATURE_KEY = "sa_history_signature"  # search/filter/sort the page count belongs to


# ------------------------------------------------------------------ profile


def get_mode() -> str:
    return st.session_state.get(_MODE_KEY, "view")


def set_mode(mode: str) -> None:
    st.session_state[_MODE_KEY] = mode


def set_flash(kind: str, message: str, title: str | None = None) -> None:
    """Queue a banner to show once on the next render (survives st.rerun())."""
    st.session_state[_FLASH_KEY] = (kind, message, title)


def pop_flash() -> tuple[str, str, str | None] | None:
    return st.session_state.pop(_FLASH_KEY, None)


def set_form_errors(errors: list[str]) -> None:
    st.session_state[_ERRORS_KEY] = list(errors)


def get_form_errors() -> list[str]:
    return list(st.session_state.get(_ERRORS_KEY, []))


def clear_form_errors() -> None:
    st.session_state.pop(_ERRORS_KEY, None)


def clear_profile_draft() -> None:
    """Remove all profile edit-form keys."""
    for key in [k for k in st.session_state.keys() if str(k).startswith(DRAFT_PREFIX)]:
        del st.session_state[key]


# ------------------------------------------------------------- applications


def get_app_mode() -> str:
    return st.session_state.get(_APP_MODE_KEY, "list")


def get_app_selected() -> str | None:
    return st.session_state.get(_APP_SELECTED_KEY)


def set_app_selection(application_id: str | None, mode: str) -> None:
    """Choose what the Applications page shows. mode: "list", "view" or "edit".

    Also drops any pending delete confirmation, so it never follows you to another screen.
    """
    st.session_state[_APP_SELECTED_KEY] = application_id
    st.session_state[_APP_MODE_KEY] = mode if application_id else "list"
    st.session_state.pop(_DELETE_PENDING_KEY, None)


def get_created_application() -> str | None:
    return st.session_state.get(_NEW_APP_CREATED_KEY)


def set_created_application(application_id: str) -> None:
    st.session_state[_NEW_APP_CREATED_KEY] = application_id


def clear_created_application() -> None:
    st.session_state.pop(_NEW_APP_CREATED_KEY, None)


def get_new_app_nonce() -> int:
    return int(st.session_state.get(_NEW_APP_NONCE_KEY, 0))


def bump_new_app_nonce() -> None:
    st.session_state[_NEW_APP_NONCE_KEY] = get_new_app_nonce() + 1


# ----------------------------------------------------- history: delete + paging


def get_delete_pending() -> str | None:
    return st.session_state.get(_DELETE_PENDING_KEY)


def set_delete_pending(application_id: str | None) -> None:
    """Ask for (or cancel) the "Delete this application?" confirmation. Deletes nothing itself."""
    if application_id:
        st.session_state[_DELETE_PENDING_KEY] = application_id
    else:
        st.session_state.pop(_DELETE_PENDING_KEY, None)


def history_pages(signature: tuple) -> int:
    """Pages of the history list to show. Starts again at 1 whenever search/filter/sort changes."""
    if st.session_state.get(_HISTORY_SIGNATURE_KEY) != signature:
        st.session_state[_HISTORY_SIGNATURE_KEY] = signature
        st.session_state[_HISTORY_PAGES_KEY] = 1
    return int(st.session_state.get(_HISTORY_PAGES_KEY, 1))


def show_more_history() -> None:
    st.session_state[_HISTORY_PAGES_KEY] = int(st.session_state.get(_HISTORY_PAGES_KEY, 1)) + 1
