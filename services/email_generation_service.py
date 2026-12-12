"""Email generation service: the single entry point for the UI and later phases.

    UI -> email_generation_service -> email_context (relevant facts only)
                                   -> core/chains/email (one Groq call)
                                   -> email_guard (verify / retry / repair)
                                   -> email_repository (latest draft per application)

Rules
- Loading status never calls the LLM. The LLM runs only inside generate_email().
- Nothing is ever sent, and the application status is never changed (stays DRAFT).
- The recipient comes from the application. The AI never sets it.
- The resume used is the one stored on the application (Phase 13), never the current primary.
- Generated text and candidate data are never logged. This module must not import Streamlit.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from core.identity import resolve_user
from core.chains.email import MalformedEmailError, request_email_draft
from core.config import get_settings
from core.email_models import EMAIL_GENERATOR_VERSION, GeneratedEmail
from core.errors import ApplicationNotFoundError, ConfigError, SmartApplyError
from core.logging_setup import get_logger
from core.models import Application, CandidateProfile, utc_now_iso
from db.email_repository import email_repository
from services import application_service, jd_analysis_service, profile_service, resume_intelligence
from services.email_context import build_email_context
from services.email_guard import feedback_for, finalize_email, find_issues
from services.resume_intelligence import ResumeStatus
from services.validation import clean_multiline

logger = get_logger("email-service")

PROFILE_REQUIRED_MESSAGE = "Please complete your Candidate Profile before generating an application email."
API_REQUIRED_MESSAGE = (
    "AI email generation needs a Groq API key. Add GROQ_API_KEY to your .env file and restart the app."
)
NOT_ENOUGH_DETAILS_MESSAGE = (
    "Your profile doesn't have enough details yet. Add your education or skills on My Profile "
    "(or analyze your resume) so the email doesn't have to guess."
)
UNUSABLE_DRAFT_MESSAGE = "The AI didn't produce a usable email this time. Please try again."


@dataclass(frozen=True)
class EmailReadiness:
    has_profile: bool
    has_resume: bool  # the application's resume file exists and can be mentioned as attached
    resume_filename: str
    resume_parsed: bool
    has_job_description: bool
    jd_state: str  # one of jd_analysis_service.STATE_*
    api_configured: bool
    profile_match: int | None  # only when the JD is already analyzed
    email_style: str


@dataclass(frozen=True)
class EmailStatus:
    email: GeneratedEmail | None
    stale: bool  # inputs changed since the email was generated
    readiness: EmailReadiness


# -------------------------------------------------------------- fingerprint


def _fingerprint(application: Application, profile: CandidateProfile | None, resume: ResumeStatus) -> str:
    """Hash of everything that shapes the email. If it changes, the saved email is out of date."""
    jd_text = clean_multiline(application.job_description)
    parts = [
        application.company_name,
        application.job_role,
        application.email_style,
        clean_multiline(application.additional_message),
        jd_analysis_service.jd_hash(jd_text) if jd_text else "",
        resume.resume.file_hash if resume.resume else "",
        resume.data.metadata.parsed_at if resume.data else "",
        profile.updated_at if profile else "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------- status


def _build_readiness(
    application: Application,
    profile: CandidateProfile | None,
    resume: ResumeStatus,
    user_id: str,
) -> EmailReadiness:
    jd_status = jd_analysis_service.get_status(application)

    score: int | None = None
    if jd_status.state == jd_analysis_service.STATE_ANALYZED and jd_status.analysis is not None:
        match = jd_analysis_service.get_candidate_match(application, jd_status.analysis, user_id)
        score = match.score if match.available else None

    record = resume.resume
    return EmailReadiness(
        has_profile=profile is not None,
        has_resume=record is not None and resume.file_exists,
        resume_filename=record.original_filename if record else "",
        resume_parsed=resume.parsed,
        has_job_description=bool(clean_multiline(application.job_description)),
        jd_state=jd_status.state,
        api_configured=get_settings().groq_configured,
        profile_match=score,
        email_style=application.email_style,
    )


def get_saved_email(application_id: str) -> GeneratedEmail | None:
    return email_repository.get(application_id)


def get_email_status(application: Application, user_id: str | None = None) -> EmailStatus:
    """Cheap, read-only snapshot for the UI. Never calls the LLM. May raise StorageError."""
    user_id = resolve_user(user_id)
    profile = profile_service.get_candidate_profile(user_id)
    resume = resume_intelligence.get_status_for_application(application, user_id)
    readiness = _build_readiness(application, profile, resume, user_id)

    saved = email_repository.get(application.id)
    stale = saved is not None and (
        saved.generator_version != EMAIL_GENERATOR_VERSION
        or saved.input_fingerprint != _fingerprint(application, profile, resume)
    )
    return EmailStatus(email=saved, stale=stale, readiness=readiness)


# --------------------------------------------------------------- generation


def generate_email(
    application: Application, regenerate: bool = False, user_id: str | None = None
) -> GeneratedEmail:
    """Generate (or regenerate) the application email and save it as the application's draft.

    Raises SmartApplyError with a friendly message. Never sends anything.
    """
    user_id = resolve_user(user_id)
    settings = get_settings()
    if not settings.groq_configured:
        raise ConfigError(API_REQUIRED_MESSAGE)

    current = application_service.get_application(application.id, user_id)
    if current is None:
        raise ApplicationNotFoundError()

    profile = profile_service.get_candidate_profile(user_id)
    if profile is None:
        raise SmartApplyError(PROFILE_REQUIRED_MESSAGE)

    # The resume chosen for THIS application (not the primary one).
    resume_status = resume_intelligence.get_status_for_application(current, user_id)
    record = resume_status.resume
    resume_data = resume_status.data
    has_resume = record is not None and resume_status.file_exists
    warnings: list[str] = []

    if record is None:
        if current.resume_id:
            warnings.append(
                "The resume selected for this application is no longer available, so the email "
                "doesn't mention an attachment. Edit the application to choose another resume."
            )
    elif not resume_status.file_exists:
        warnings.append("Your resume file is missing, so the email doesn't mention an attachment.")
    elif resume_data is None:
        warnings.append(
            "The resume selected for this application hasn't been analyzed yet, so only your profile "
            "details were used. Analyze it on the Resumes page for a more tailored email."
        )

    # --- job description: use the cached analysis, or analyze once (saved for the Analysis section)
    analysis = None
    short_jd_text = ""
    jd_status = jd_analysis_service.get_status(current)
    if jd_status.state == jd_analysis_service.STATE_ANALYZED:
        analysis = jd_status.analysis
    elif jd_status.state in (jd_analysis_service.STATE_READY, jd_analysis_service.STATE_STALE):
        try:
            analysis = jd_analysis_service.analyze_application(current, user_id=user_id).analysis
        except SmartApplyError as exc:
            warnings.append(
                f"The job description couldn't be analyzed ({exc.user_message.rstrip('.')}), "
                "so the email was written without it."
            )
    elif jd_status.state == jd_analysis_service.STATE_TOO_SHORT:
        short_jd_text = clean_multiline(current.job_description)
        warnings.append("The job description is very short, so it was only used as a brief note.")

    match = jd_analysis_service.get_candidate_match(current, analysis, user_id) if analysis else None

    has_substance = bool(
        profile.skills
        or profile.education
        or (
            resume_data
            and (
                resume_data.all_skills()
                or resume_data.projects
                or resume_data.experience
                or resume_data.internships
                or resume_data.education
            )
        )
    )
    if not has_substance:
        raise SmartApplyError(NOT_ENOUGH_DETAILS_MESSAGE)

    ctx = build_email_context(
        current,
        profile,
        resume_data,
        analysis,
        match,
        has_resume=has_resume,
        resume_filename=record.original_filename if record else "",
        short_jd_text=short_jd_text,
    )

    previous: tuple[str, str] | None = None
    if regenerate:
        old = email_repository.get(current.id)
        if old is not None:
            previous = (old.subject, old.body)

    # --- draft, verify, retry once, then repair
    draft: tuple[str, str] | None = None
    feedback = ""
    for attempt in (1, 2):
        try:
            draft = request_email_draft(ctx.facts, ctx.style, ctx.has_resume, feedback, previous)
        except MalformedEmailError:
            if attempt == 2 and draft is None:
                raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE) from None
            if attempt == 2:
                break  # keep the first draft
            feedback = 'Your previous reply was not valid. Return only {"subject": "...", "body": "..."}.'
            continue

        issues = find_issues(draft[0], draft[1], ctx)
        if not issues:
            break
        if attempt == 1:
            feedback = feedback_for(issues)

    if draft is None:
        raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE)

    final = finalize_email(draft[0], draft[1], ctx)
    if not final.ok:
        raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE)
    if final.removed:
        warnings.append(
            f"{final.removed} sentence(s) were removed because they mentioned details "
            "not found in your profile or resume."
        )
    warnings.extend(final.notes)

    email = GeneratedEmail(
        recipient=current.recruiter_email,  # from the application, never from the AI
        subject=final.subject,
        body=final.body,
        email_style=current.email_style,
        generated_at=utc_now_iso(),
        generator_version=EMAIL_GENERATOR_VERSION,
        input_fingerprint=_fingerprint(current, profile, resume_status),
        resume_filename=ctx.resume_filename,
        used_job_analysis=ctx.has_job_analysis,
        model=settings.groq_model,
        warnings=warnings,
    )
    email_repository.save(current.id, user_id, email)
    logger.info("Application email %s (%s)", "regenerated" if regenerate else "generated", current.email_style)
    return email
