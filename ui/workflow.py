"""The four-step workflow: which steps are complete, which application is in progress, and what to do next.

    1 My Profile  ->  2 Upload Resume  ->  3 Gmail & Job Details  ->  4 Generate & Send

Completion is always read from stored data (profile, resumes, Gmail connection, applications), never guessed, so it
is right after logging out and in again. Only "which application am I working on" lives in the browser session; if
that is lost, step 4 offers the user's saved drafts and Application History still has everything.
"""

from __future__ import annotations

from dataclasses import dataclass

import streamlit as st

from core.config import get_settings
from core.errors import SmartApplyError
from services import app_service, application_service, profile_service, resume_service

CURRENT_APP_KEY = "sa_current_application"
_FORM_NONCE_KEY = "sa_job_form_nonce"

STEP_TITLES = {1: "My Profile", 2: "Upload Resume", 3: "Gmail & Job Details", 4: "Generate & Send"}
STEP_HINTS = {
    1: "Your details, saved once",
    2: "A PDF resume to attach",
    3: "Connect Gmail and describe the job",
    4: "Write, review and send",
}
STEP_ROUTES = {1: "profile", 2: "resumes", 3: "connect", 4: "send"}


# ----------------------------------------------------- the application in progress


def get_current_application_id() -> str | None:
    value = st.session_state.get(CURRENT_APP_KEY)
    return value if isinstance(value, str) and value else None


def set_current_application(application_id: str) -> None:
    st.session_state[CURRENT_APP_KEY] = application_id


def clear_current_application() -> None:
    st.session_state.pop(CURRENT_APP_KEY, None)


def form_nonce() -> int:
    """Changing it gives the job-details form fresh (empty) widgets."""
    return int(st.session_state.get(_FORM_NONCE_KEY, 0))


def start_new_application() -> None:
    """Forget the application in progress and show an empty job-details form."""
    clear_current_application()
    st.session_state[_FORM_NONCE_KEY] = form_nonce() + 1


# ---------------------------------------------------------------------- progress


@dataclass(frozen=True)
class Progress:
    has_profile: bool
    profile_percent: int
    has_resume: bool
    resume_name: str
    gmail_connected: bool
    gmail_email: str
    can_send: bool  # Gmail connected, or SMTP configured in .env
    job_saved: bool  # an application is in progress
    email_generated: bool
    sent: bool
    application_id: str | None

    def done(self, step: int) -> bool:
        if step == 1:
            return self.has_profile
        if step == 2:
            return self.has_resume
        if step == 3:
            return self.job_saved and self.can_send
        if step == 4:
            return self.sent
        return False

    @property
    def next_step(self) -> int:
        """The first step that is not complete (4 when everything up to step 3 is done)."""
        for step in (1, 2, 3):
            if not self.done(step):
                return step
        return 4

    @property
    def completed_steps(self) -> int:
        return sum(1 for step in (1, 2, 3, 4) if self.done(step))


def get_progress() -> Progress:
    """Read the state of every step. Storage problems count as "not done" instead of breaking the page."""
    profile = profile_service.try_get_candidate_profile()
    try:
        percent = profile_service.get_completion(profile) if profile is not None else 0
    except SmartApplyError:
        percent = 0
    try:
        resumes = resume_service.list_resumes(include_archived=False)
    except SmartApplyError:
        resumes = []
    primary = next((r for r in resumes if r.is_primary), resumes[0] if resumes else None)
    try:
        gmail = app_service.get_gmail_status()
        gmail_connected, gmail_email = gmail.connected, gmail.email
    except SmartApplyError:
        gmail_connected, gmail_email = False, ""

    application = None
    app_id = get_current_application_id()
    if app_id:
        try:
            application = application_service.get_application(app_id)
        except SmartApplyError:
            application = None
        if application is None:
            clear_current_application()  # deleted elsewhere

    email_generated = False
    if application is not None:
        try:
            from services import email_generation_service as emailgen

            email_generated = emailgen.get_saved_email(application.id) is not None
        except SmartApplyError:
            email_generated = False

    return Progress(
        has_profile=profile is not None,
        profile_percent=percent,
        has_resume=bool(resumes),
        resume_name=(primary.display_name if primary else ""),
        gmail_connected=gmail_connected,
        gmail_email=gmail_email,
        can_send=gmail_connected or get_settings().email_configured,
        job_saved=application is not None,
        email_generated=email_generated,
        sent=bool(application is not None and application.was_sent),
        application_id=application.id if application is not None else None,
    )


# ------------------------------------------------------------------ step header


def step_header(step: int, progress: Progress | None = None) -> None:
    """The "Step n of 4" strip at the top of each workflow page, showing every step's state."""
    from ui.components import esc

    progress = progress or get_progress()
    cells = []
    for number in (1, 2, 3, 4):
        if progress.done(number):
            state, mark = "done", "&#10003;"
        elif number == step:
            state, mark = "current", str(number)
        else:
            state, mark = "todo", str(number)
        cells.append(
            f'<li class="sa-wf-step sa-wf-{state}"><span class="sa-wf-dot">{mark}</span>'
            f'<span class="sa-wf-label">{esc(STEP_TITLES[number])}</span></li>'
        )
    st.markdown(
        f'<ol class="sa-wf" aria-label="Progress: step {step} of 4">{"".join(cells)}</ol>',
        unsafe_allow_html=True,
    )
