"""Job Description Analysis service: the single entry point for the UI and later phases.

    UI -> jd_analysis_service -> jd_analyzer (rules + optional Groq) -> jd_repository
                              -> match_engine (profile + resume vs analysis)

Rules
- Loading status or a match never calls the LLM.
- The LLM runs only inside analyze_application() (user clicked Analyze / Re-analyze),
  and only if the job description's hash isn't already cached.
- The candidate match uses the resume chosen for THIS application (Phase 13), never the primary.
- Phase 14: the (CPU-heavy) match is cached by CONTENT: any change to the analysis, the profile
  or the application's resume changes the key, so a cached match can never be stale. A repeat
  Re-analyze within a few seconds returns the fresh result instead of calling the LLM again.
- The job description text is never logged. This module must not import Streamlit.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

from core import perf
from core.identity import resolve_user
from core.config import get_settings
from core.errors import SmartApplyError
from core.jd_models import JD_ANALYZER_VERSION, CandidateJobMatch, JobDescriptionAnalysis
from core.logging_setup import get_logger
from core.models import Application, CandidateProfile, utc_now_iso
from db.jd_repository import jd_analysis_repository
from services import profile_service, resume_intelligence
from services.jd_analyzer import analyze_text
from services.match_engine import compute_match
from services.validation import clean_multiline

logger = get_logger("jd-service")

MIN_JD_CHARS = 100
MAX_JD_CHARS = 15_000  # same limit as the application form
REANALYZE_COOLDOWN_SECONDS = 8  # a repeat "Re-analyze" right after a fresh result is ignored (double click)

STATE_NO_JD = "no_jd"
STATE_TOO_SHORT = "too_short"
STATE_READY = "ready"  # has a JD, never analyzed
STATE_STALE = "stale"  # analyzed before, but the JD changed (or the analyzer was upgraded)
STATE_ANALYZED = "analyzed"

_match_cache = perf.LRUCache(32)


@dataclass(frozen=True)
class JDStatus:
    state: str
    analysis: JobDescriptionAnalysis | None = None
    message: str = ""


@dataclass(frozen=True)
class AnalysisResult:
    analysis: JobDescriptionAnalysis
    from_cache: bool = False
    reused: bool = False  # copied from an identical job description in another application


# --------------------------------------------------------------------- hash


def jd_hash(text: str) -> str:
    """Stable SHA-256 of the job description (whitespace-normalized)."""
    normalized = " ".join(str(text or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _clean_jd(application: Application) -> str:
    return clean_multiline(application.job_description)


# ------------------------------------------------------------------- status


def _load_valid(application_id: str, current_hash: str) -> JobDescriptionAnalysis | None:
    """Cached analysis, only if it was made from this exact job description and analyzer version."""
    record = jd_analysis_repository.get(application_id)
    if record is None or record.jd_hash != current_hash or record.analyzer_version != JD_ANALYZER_VERSION:
        return None
    return JobDescriptionAnalysis.from_dict(record.data)


def get_status(application: Application) -> JDStatus:
    """Cheap, read-only snapshot for the UI. Never analyzes and never calls the LLM."""
    text = _clean_jd(application)
    if not text:
        return JDStatus(STATE_NO_JD, message="Add a job description to analyze this application.")

    current_hash = jd_hash(text)
    cached = _load_valid(application.id, current_hash)
    if cached is not None:
        return JDStatus(STATE_ANALYZED, analysis=cached)

    if len(text) < MIN_JD_CHARS:
        return JDStatus(
            STATE_TOO_SHORT,
            message=(
                f"The job description is very short ({len(text)} characters). Paste a fuller description "
                f"(at least {MIN_JD_CHARS} characters) to get a useful analysis."
            ),
        )

    record = jd_analysis_repository.get(application.id)
    return JDStatus(STATE_STALE if record else STATE_READY)


# ----------------------------------------------------------------- analysis


def _find_reusable(user_id: str, current_hash: str, exclude_application_id: str) -> JobDescriptionAnalysis | None:
    record = jd_analysis_repository.find_by_hash(user_id, current_hash, JD_ANALYZER_VERSION, exclude_application_id)
    if record is None:
        return None
    analysis = JobDescriptionAnalysis.from_dict(record.data)
    # Don't reuse a basic-parser result when AI is available now: the AI result is better.
    if analysis.method != "ai" and get_settings().groq_configured:
        return None
    return analysis


@perf.timed_call("jd.analyze")
def analyze_application(
    application: Application, force: bool = False, user_id: str | None = None
) -> AnalysisResult:
    """Analyze (or load from cache) the application's job description.

    force=True bypasses every cache and analyzes again, except that a result produced a few
    seconds ago is returned as-is (so an accidental double click doesn't call the LLM twice).
    Raises SmartApplyError with a friendly message.
    """
    user_id = resolve_user(user_id)
    text = _clean_jd(application)
    if not text:
        raise SmartApplyError("Add a job description to analyze this application.")
    if len(text) < MIN_JD_CHARS:
        raise SmartApplyError(
            f"The job description is very short ({len(text)} characters). "
            f"Paste at least {MIN_JD_CHARS} characters for a useful analysis."
        )
    if len(text) > MAX_JD_CHARS:
        raise SmartApplyError(
            f"The job description is too long ({len(text):,} characters). The limit is {MAX_JD_CHARS:,}."
        )

    current_hash = jd_hash(text)

    if force:
        fresh = _load_valid(application.id, current_hash)
        if fresh is not None:
            age = perf.seconds_since(fresh.analyzed_at)
            if age is not None and age < REANALYZE_COOLDOWN_SECONDS:
                logger.info("Repeat re-analyze ignored: the analysis is only %d s old", int(age))
                return AnalysisResult(fresh, from_cache=True)
    else:
        cached = _load_valid(application.id, current_hash)
        if cached is not None:
            return AnalysisResult(cached, from_cache=True)

        reusable = _find_reusable(user_id, current_hash, application.id)
        if reusable is not None:
            jd_analysis_repository.save(
                application.id, user_id, current_hash, JD_ANALYZER_VERSION, reusable.to_dict()
            )
            logger.info("Job analysis reused from an identical job description")
            return AnalysisResult(reusable, from_cache=True, reused=True)

    try:
        outcome = analyze_text(text)
    except SmartApplyError:
        raise
    except Exception as exc:  # noqa: BLE001 - never show a traceback to the user
        logger.error("Job analysis failed: %s", type(exc).__name__)
        raise SmartApplyError(
            "Something went wrong while analyzing the job description. Please try again."
        ) from None

    analysis = outcome.data
    analysis.raw_job_description = text
    analysis.analyzed_at = utc_now_iso()
    analysis.analyzer_version = JD_ANALYZER_VERSION
    analysis.jd_hash = current_hash
    analysis.method = outcome.method
    analysis.warnings = list(outcome.warnings)

    jd_analysis_repository.save(application.id, user_id, current_hash, JD_ANALYZER_VERSION, analysis.to_dict())
    logger.info("Job description analyzed (%s)", outcome.method)
    return AnalysisResult(analysis)


# ---------------------------------------------------------- candidate match


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _profile_fingerprint(profile: CandidateProfile | None) -> str:
    return _digest(profile.to_dict()) if profile is not None else ""


def _resume_fingerprint(status: "resume_intelligence.ResumeStatus | None") -> tuple:
    if status is None or status.resume is None:
        return ("none",)
    data = status.data
    if data is None:
        return (status.resume.id, status.resume.file_hash, "unparsed")
    meta = data.metadata
    return (
        status.resume.id,
        status.resume.file_hash,
        meta.parsed_at,
        meta.method,
        len(data.raw_text),
        tuple(sorted(data.section_counts().items())),
    )


def get_candidate_match(
    application: Application, analysis: JobDescriptionAnalysis, user_id: str | None = None
) -> CandidateJobMatch:
    """Compare the analysis with the current profile and the application's own resume
    (local, no LLM). The result is cached by the content of everything it depends on.

    Never raises for missing or unreadable candidate data; it reports it in the result instead.
    """
    user_id = resolve_user(user_id)
    notes: list[str] = []

    profile = profile_service.try_get_candidate_profile(user_id)
    if profile is None:
        notes.append("No candidate profile was found. Create one on My Profile for a better comparison.")

    resume = None
    try:
        status = resume_intelligence.get_status_for_application(application, user_id)
    except SmartApplyError:
        status = None
        notes.append("Your resume information couldn't be loaded.")

    if status is not None:
        if status.resume is None:
            if application.resume_id:
                notes.append(
                    "The resume selected for this application is no longer available. "
                    "Edit the application to choose another one for a better comparison."
                )
            else:
                notes.append(
                    "No resume is selected for this application. Edit the application to choose one "
                    "for a better comparison."
                )
        elif status.data is None:
            notes.append(
                "The resume selected for this application hasn't been analyzed yet. "
                "Analyze it on the Resumes page."
            )
        else:
            resume = status.data

    key = (
        user_id,
        _digest(analysis.to_dict()),
        _profile_fingerprint(profile),
        _resume_fingerprint(status),
        tuple(notes),
    )
    cached = _match_cache.get(key)
    if cached is not None:
        return copy.deepcopy(cached)

    match = compute_match(analysis, profile, resume, notes)
    _match_cache.put(key, match)
    return copy.deepcopy(match)
