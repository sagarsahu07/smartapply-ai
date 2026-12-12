"""Resume Intelligence service: the single entry point for parsed resume data.

UI and later phases call these functions and never touch PDFs, hashing, JSON storage,
or the LLM directly. Phase 13: everything is per resume id, and an application's resume
is resolved from application.resume_id (never from the current primary):

    status = resume_intelligence.get_status_for_application(application)   # ResumeStatus
    resume_data = status.data                                              # ResumeData | None

Rules
- Reading status never parses and never calls the LLM.
- Parsing happens only on upload and on an explicit Retry / Reprocess, and reuses the
  SHA-256 cache, so an unchanged file is never parsed twice.
- Phase 14: a repeat Reprocess within a few seconds of a fresh analysis returns that result
  (an accidental double click doesn't parse, or call the LLM, twice). Parsing is timed in the log.
- A failed parse never deletes the upload: the resume is marked PARSE_FAILED so it can be retried.
"""

from __future__ import annotations

from dataclasses import dataclass

from core import perf
from core.identity import resolve_user
from core.errors import ResumeFileError, SmartApplyError
from core.logging_setup import get_logger
from core.models import (
    PARSE_FAILED,
    PARSE_PARSED,
    Application,
    ResumeData,
    ResumeMetadata,
    ResumeRecord,
    utc_now_iso,
)
from db.repositories import parsed_resume_repository, resume_repository
from services import resume_service
from services.resume_extractor import MAX_PAGES, extract_resume_text
from services.resume_parser import PARSER_VERSION, parse_resume_text
from services.resume_service import AddResult, RemoveOutcome

logger = get_logger("intelligence")

REPROCESS_COOLDOWN_SECONDS = 8  # a repeat Reprocess right after a fresh analysis is ignored (double click)

_NO_TEXT_MARKER = "readable text"
NO_TEXT_MESSAGE = (
    "This PDF appears to be scanned or contains no extractable text. "
    "Please upload a text-based PDF (for example, exported from Word or Google Docs)."
)


@dataclass
class ProcessResult:
    data: ResumeData
    from_cache: bool


@dataclass
class UploadResult:
    save: AddResult
    parsed: ResumeData | None
    from_cache: bool = False
    error: str = ""  # user-friendly reason if the analysis step failed


@dataclass
class ResumeStatus:
    resume: ResumeRecord | None
    file_exists: bool = False
    data: ResumeData | None = None

    @property
    def parsed(self) -> bool:
        return self.data is not None


# ------------------------------------------------------------------ reading


def get_resume(resume_id: str, user_id: str | None = None) -> ResumeRecord | None:
    user_id = resolve_user(user_id)
    return resume_service.get_resume(resume_id, user_id)


def get_current_resume(user_id: str | None = None) -> ResumeRecord | None:
    """The current PRIMARY resume (only for 'default' decisions; applications use their own resume)."""
    user_id = resolve_user(user_id)
    return resume_service.get_primary_resume(user_id)


def get_resume_hash(resume_id: str, user_id: str | None = None) -> str | None:
    user_id = resolve_user(user_id)
    record = get_resume(resume_id, user_id)
    return record.file_hash if record else None


def _load_cached(record: ResumeRecord) -> ResumeData | None:
    """Cached analysis, only if it was made from this exact file."""
    row = parsed_resume_repository.get(record.id)
    if row is None or row.file_hash != record.file_hash:
        return None
    return ResumeData.from_dict(row.data)


def is_resume_parsed(resume_id: str, user_id: str | None = None) -> bool:
    user_id = resolve_user(user_id)
    record = get_resume(resume_id, user_id)
    return record is not None and _load_cached(record) is not None


def get_status_for_resume(resume_id: str, user_id: str | None = None) -> ResumeStatus:
    """Read-only snapshot of one resume (never parses or calls the LLM)."""
    user_id = resolve_user(user_id)
    record = get_resume(resume_id, user_id)
    if record is None:
        return ResumeStatus(resume=None)
    return ResumeStatus(
        resume=record,
        file_exists=resume_service.resume_file_exists(record),
        data=_load_cached(record),
    )


def get_status_for_application(application: Application, user_id: str | None = None) -> ResumeStatus:
    """The resume chosen for THIS application. No resume chosen, or one that's gone, gives
    an empty status. It never falls back to the primary resume."""
    user_id = resolve_user(user_id)
    if not application.resume_id:
        return ResumeStatus(resume=None)
    return get_status_for_resume(application.resume_id, user_id)


def get_resume_status(user_id: str | None = None) -> ResumeStatus:
    """Status of the current primary resume."""
    user_id = resolve_user(user_id)
    record = get_current_resume(user_id)
    if record is None:
        return ResumeStatus(resume=None)
    return get_status_for_resume(record.id, user_id)


def get_parsed_resume(
    resume_id: str, process_if_missing: bool = True, user_id: str | None = None
) -> ResumeData | None:
    """Structured data for a resume, or None if it doesn't exist.

    Uses the cache. Processes the PDF only if the cache is missing/corrupt
    (and process_if_missing is True). May raise SmartApplyError in that case.
    """
    user_id = resolve_user(user_id)
    record = get_resume(resume_id, user_id)
    if record is None:
        return None
    cached = _load_cached(record)
    if cached is not None or not process_if_missing:
        return cached
    return parse_resume(resume_id, user_id=user_id).data


# --------------------------------------------------------------- processing


def _friendly_error(exc: SmartApplyError) -> str:
    text = exc.user_message
    return NO_TEXT_MESSAGE if _NO_TEXT_MARKER in text else text


def _mark(record: ResumeRecord, status: str, error: str = "", pages: int = 0) -> None:
    """Remember the parse result on the resume (best effort; never breaks the caller)."""
    try:
        resume_repository.set_parse_result(record.user_id, record.id, status, error, pages)
    except SmartApplyError:
        logger.warning("Could not save the resume parse status")


def _process(record: ResumeRecord, user_id: str) -> ProcessResult:
    if not resume_service.resume_file_exists(record):
        raise ResumeFileError("The stored resume file is missing. Please upload your resume again.")
    path = resume_service.get_resume_path(record)
    if resume_service.hash_file(path) != record.file_hash:
        raise ResumeFileError("The stored resume file has changed or is damaged. Please upload it again.")

    try:
        extraction = extract_resume_text(path)
        outcome = parse_resume_text(extraction.text)
    except SmartApplyError:
        raise
    except Exception as exc:  # noqa: BLE001 - never show a traceback to the user
        logger.error("Resume analysis failed: %s", type(exc).__name__)
        raise ResumeFileError(
            "Something went wrong while analyzing your resume. Please try again."
        ) from None

    warnings = list(outcome.warnings)
    if extraction.truncated:
        warnings.append("The resume text was very long and was shortened before analysis.")
    if extraction.page_count > MAX_PAGES:
        warnings.append(f"Only the first {MAX_PAGES} pages were read.")
    if extraction.pages_with_text < min(extraction.page_count, MAX_PAGES):
        warnings.append("Some pages had no readable text (they may be images).")

    data = outcome.data
    data.raw_text = extraction.text
    data.metadata = ResumeMetadata(
        source_filename=record.original_filename,
        file_hash=record.file_hash,
        parsed_at=utc_now_iso(),
        parser_version=PARSER_VERSION,
        method=outcome.method,
        page_count=extraction.page_count,
        warnings=warnings,
    )
    parsed_resume_repository.save(record.id, user_id, record.file_hash, PARSER_VERSION, data.to_dict())
    _mark(record, PARSE_PARSED, "", extraction.page_count)
    logger.info("Resume analyzed (%s)", outcome.method)
    return ProcessResult(data, from_cache=False)


@perf.timed_call("resume.parse")
def parse_resume(resume_id: str, force: bool = False, user_id: str | None = None) -> ProcessResult:
    """Extract + parse + cache one resume.

    With force=False a valid cached result is returned immediately (no PDF reading, no LLM call).
    With force=True the PDF is analyzed again, unless it was analyzed only a few seconds ago.
    A failure marks the resume PARSE_FAILED (the upload is kept) and raises ResumeFileError with a
    friendly message.
    """
    user_id = resolve_user(user_id)
    record = get_resume(resume_id, user_id)
    if record is None:
        raise ResumeFileError(resume_service.MISSING_MESSAGE)

    cached = _load_cached(record)
    if cached is not None:
        if not force:
            if record.parse_status != PARSE_PARSED:
                _mark(record, PARSE_PARSED, "", cached.metadata.page_count)
            return ProcessResult(cached, from_cache=True)
        age = perf.seconds_since(cached.metadata.parsed_at)
        if age is not None and age < REPROCESS_COOLDOWN_SECONDS:
            logger.info("Repeat reprocess ignored: the analysis is only %d s old", int(age))
            return ProcessResult(cached, from_cache=True)

    try:
        return _process(record, user_id)
    except ResumeFileError as exc:
        message = _friendly_error(exc)
        _mark(record, PARSE_FAILED, message, 0)
        raise ResumeFileError(message) from None


def reprocess_resume(resume_id: str, user_id: str | None = None) -> ProcessResult:
    """Re-read the stored PDF and refresh the cached analysis (an explicit user action)."""
    user_id = resolve_user(user_id)
    return parse_resume(resume_id, force=True, user_id=user_id)


# ------------------------------------------------------ upload / remove


def save_resume(filename: str, data: bytes, label: str = "", user_id: str | None = None) -> UploadResult:
    """Add the PDF to the library, then analyze it.

    A failed analysis never undoes the upload: the file stays saved (PARSE_FAILED) and the
    error is returned so the UI can offer "Retry Parsing". A duplicate is not stored or parsed.
    Raises SmartApplyError only if the file itself is invalid or can't be stored.
    """
    user_id = resolve_user(user_id)
    added = resume_service.add_resume(filename, data, label, user_id)
    if added.status == "duplicate":
        return UploadResult(save=added, parsed=None)
    try:
        result = parse_resume(added.record.id, user_id=user_id)
    except SmartApplyError as exc:
        return UploadResult(save=added, parsed=None, error=exc.user_message)
    return UploadResult(save=added, parsed=result.data, from_cache=result.from_cache)


def remove_resume(resume_id: str, user_id: str | None = None) -> RemoveOutcome:
    """Delete the resume if no application uses it, otherwise archive it."""
    user_id = resolve_user(user_id)
    return resume_service.remove_resume(resume_id, user_id)
