"""Resume library: validation, safe file storage and library operations.

    add / set primary / rename / archive-or-delete / restore

Rules
- Every upload becomes its OWN resume record. Nothing is ever overwritten, so applications
  keep the exact resume they were created with.
- An identical PDF (same SHA-256) is never stored twice.
- A resume that applications use is archived, never deleted. Unused resumes are deleted
  for real (file, analysis and record).
- Every operation is scoped to the current user.
- Stored files get random names, live in one controlled folder, and every path is resolved and
  checked to be inside it before it is read or deleted (ensure_inside_storage).
Text extraction and parsing live in resume_extractor / resume_parser / resume_intelligence.
Resume contents are never logged. This module must not import Streamlit.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from core.identity import resolve_user
from core.config import RESUME_DIR
from core.errors import ResumeFileError, SmartApplyError, StorageError
from core.logging_setup import get_logger
from core.models import (
    PARSE_FAILED,
    PARSE_PARSED,
    ResumeRecord,
    new_id,
    utc_now_iso,
)
from db.repositories import parsed_resume_repository, resume_repository
from services.validation import collapse_ws

logger = get_logger("resume")

MAX_RESUME_MB = 5
MAX_RESUME_BYTES = MAX_RESUME_MB * 1024 * 1024
MAX_LABEL_LEN = 80
_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PDF_HEADER_RE = re.compile(rb"^%PDF-[12]\.\d")

FILTER_ALL = "All"
FILTER_PRIMARY = "Primary"
FILTER_PARSED = "Parsed"
FILTER_FAILED = "Parse failed"
RESUME_FILTERS = (FILTER_ALL, FILTER_PRIMARY, FILTER_PARSED, FILTER_FAILED)

DUPLICATE_MESSAGE = "This resume already exists in your library."
MISSING_MESSAGE = "That resume no longer exists."


@dataclass(frozen=True)
class AddResult:
    record: ResumeRecord
    status: str  # "added" | "duplicate" (already in the library) | "restored" (was archived)


@dataclass(frozen=True)
class RemoveOutcome:
    action: str  # "deleted" | "archived"
    usage: int  # applications that use the resume
    name: str


# ------------------------------------------------------------- validation


def clean_filename(name: str) -> str:
    """Display-safe filename (never used to build a path)."""
    base = os.path.basename((name or "").replace("\\", "/"))
    base = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = stem[: 120 - len(ext)] + ext
    return base or "resume.pdf"


def validate_resume_file(filename: str, data: bytes) -> str | None:
    """Return a user-friendly error, or None if the file is acceptable.

    The extension AND the file's own content are checked (a real PDF header); the name is
    never trusted on its own.
    """
    if not (filename or "").lower().endswith(".pdf"):
        return "Resume must be a PDF file."
    if len(data) == 0:
        return "The uploaded resume file is empty."
    if len(data) > MAX_RESUME_BYTES:
        return f"Resume is larger than {MAX_RESUME_MB} MB. Please upload a smaller PDF."
    if not _PDF_HEADER_RE.match(data[:16]):
        return "This file doesn't look like a valid PDF."
    return None


def validate_label(value: object) -> tuple[str, str | None]:
    """Returns (clean display name, error). An empty name is allowed here (the caller decides)."""
    label = collapse_ws(value)
    if len(label) > MAX_LABEL_LEN:
        return "", f"The display name must be {MAX_LABEL_LEN} characters or fewer."
    return label, None


def default_label(filename: str) -> str:
    stem = os.path.splitext(clean_filename(filename))[0]
    return collapse_ws(stem)[:MAX_LABEL_LEN] or "Resume"


# ------------------------------------------------------------------ paths


def _user_dir(user_id: str) -> Path:
    if not _USER_ID_RE.match(user_id):
        raise ResumeFileError("Invalid user.")
    return RESUME_DIR / user_id


def _resolve_stored_path(stored_path: str) -> Path:
    base = RESUME_DIR.resolve()
    full = (RESUME_DIR / stored_path).resolve()
    if base not in full.parents:
        raise ResumeFileError("The resume file location is invalid.")
    return full


def ensure_inside_storage(path: Path) -> Path:
    """Resolve a path and confirm it is an existing FILE inside the resume storage folder.

    Used right before a stored file is read (for example as an email attachment), so a path
    that came from anywhere else can never reach another file. Symlinks are resolved first.
    """
    try:
        full = Path(path).resolve()
    except (OSError, RuntimeError):
        raise ResumeFileError("The resume file location is invalid.") from None
    if RESUME_DIR.resolve() not in full.parents or not full.is_file():
        raise ResumeFileError("The resume file location is invalid.")
    return full


def get_resume_path(record: ResumeRecord) -> Path:
    """Absolute path of the stored file (used for parsing and attaching)."""
    return _resolve_stored_path(record.stored_path)


def resume_file_exists(record: ResumeRecord) -> bool:
    try:
        return _resolve_stored_path(record.stored_path).is_file()
    except (OSError, SmartApplyError):
        return False


def hash_file(path: Path) -> str:
    """SHA-256 of a file on disk (streamed, so large files don't spike memory)."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        raise ResumeFileError(
            "The stored resume file couldn't be read. Please upload your resume again."
        ) from None
    return digest.hexdigest()


def _delete_stored_file(stored_path: str) -> None:
    try:
        _resolve_stored_path(stored_path).unlink(missing_ok=True)
    except (OSError, SmartApplyError):
        logger.warning("Could not delete a resume file")


def _drop_parsed(resume_id: str) -> None:
    """Remove the cached analysis (it contains the extracted resume text)."""
    try:
        parsed_resume_repository.delete(resume_id)
    except SmartApplyError:
        logger.warning("Could not delete cached resume analysis")


# ------------------------------------------------------------------- reads


def list_resumes(user_id: str | None = None, include_archived: bool = True) -> list[ResumeRecord]:
    """Library metadata (no PDF bytes, no parsed data). Active first, primary first, newest first."""
    user_id = resolve_user(user_id)
    return resume_repository.list_for_user(user_id, include_archived)


def get_resume(resume_id: str, user_id: str | None = None) -> ResumeRecord | None:
    """One resume of this user (active or archived), or None."""
    user_id = resolve_user(user_id)
    if not resume_id:
        return None
    return resume_repository.get(user_id, resume_id)


def get_primary_resume(user_id: str | None = None) -> ResumeRecord | None:
    user_id = resolve_user(user_id)
    return resume_repository.get_primary(user_id)


def usage_counts(user_id: str | None = None) -> dict[str, int]:
    """{resume_id: applications using it}."""
    user_id = resolve_user(user_id)
    return resume_repository.usage_counts(user_id)


def filter_resumes(
    records: Sequence[ResumeRecord], query: str = "", status: str = FILTER_ALL
) -> list[ResumeRecord]:
    """Lightweight in-memory search (display name / file name) and filter."""
    needle = collapse_ws(query).lower()
    result: list[ResumeRecord] = []
    for record in records:
        if needle and needle not in record.display_name.lower() and needle not in record.original_filename.lower():
            continue
        if status == FILTER_PRIMARY and not record.is_primary:
            continue
        if status == FILTER_PARSED and record.parse_status != PARSE_PARSED:
            continue
        if status == FILTER_FAILED and record.parse_status != PARSE_FAILED:
            continue
        result.append(record)
    return result


def _require(resume_id: str, user_id: str) -> ResumeRecord:
    record = get_resume(resume_id, user_id)
    if record is None:
        raise ResumeFileError(MISSING_MESSAGE)
    return record


# ----------------------------------------------------------------- add


def add_resume(filename: str, data: bytes, label: str = "", user_id: str | None = None) -> AddResult:
    """Add an uploaded PDF to the library as its own resume record.

    - identical file already in the library -> status "duplicate", nothing is stored
    - identical file in the archive -> restored (status "restored")
    - otherwise a new record; it becomes primary only if the user has no primary yet
    The file is written first and removed again if the database insert fails.
    """
    user_id = resolve_user(user_id)
    error = validate_resume_file(filename, data)
    if error:
        raise ResumeFileError(error)
    name, label_error = validate_label(label)
    if label_error:
        raise ResumeFileError(label_error)

    file_hash = hashlib.sha256(data).hexdigest()
    existing = resume_repository.find_by_hash(user_id, file_hash)
    if existing is not None:
        if existing.is_active:
            return AddResult(existing, "duplicate")
        resume_repository.restore(user_id, existing.id)
        logger.info("Resume restored from the archive")
        return AddResult(resume_repository.get(user_id, existing.id) or existing, "restored")

    user_dir = _user_dir(user_id)
    stored_name = f"{uuid.uuid4().hex}.pdf"
    relative_path = f"{user_id}/{stored_name}"
    final_path = user_dir / stored_name
    temp_path = user_dir / f"{stored_name}.tmp"

    try:
        user_dir.mkdir(parents=True, exist_ok=True)
        temp_path.write_bytes(data)
        os.replace(temp_path, final_path)
    except OSError as exc:
        logger.error("Resume file write failed: %s", type(exc).__name__)
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise StorageError(
            "Could not save the resume file. Check disk space and folder permissions."
        ) from None

    now = utc_now_iso()
    record = ResumeRecord(
        id=new_id(),
        user_id=user_id,
        label=name or default_label(filename),
        original_filename=clean_filename(filename),
        stored_path=relative_path,
        file_hash=file_hash,
        size_bytes=len(data),
        is_primary=False,
        created_at=now,
        updated_at=now,
    )
    try:
        saved = resume_repository.add(record)
    except Exception:
        _delete_stored_file(relative_path)  # roll back the new file
        raise
    logger.info("Resume added (%d bytes)", len(data))
    return AddResult(saved, "added")


# --------------------------------------------------------- library actions


def set_primary(resume_id: str, user_id: str | None = None) -> ResumeRecord:
    """Make this resume the user's only primary resume. Existing applications are not touched."""
    user_id = resolve_user(user_id)
    record = _require(resume_id, user_id)
    if not record.is_active:
        raise ResumeFileError("An archived resume can't be primary. Restore it first.")
    if record.is_primary:
        return record
    if not resume_repository.set_primary(user_id, resume_id):
        raise ResumeFileError(MISSING_MESSAGE)
    logger.info("Primary resume changed")
    return get_resume(resume_id, user_id) or record


def rename_resume(resume_id: str, label: str, user_id: str | None = None) -> ResumeRecord:
    """Change the display name only. The file and its stored path never change."""
    user_id = resolve_user(user_id)
    record = _require(resume_id, user_id)
    name, error = validate_label(label)
    if error:
        raise ResumeFileError(error)
    if not name:
        raise ResumeFileError("Please enter a display name.")
    if name != record.display_name:
        resume_repository.set_label(user_id, resume_id, name)
    return get_resume(resume_id, user_id) or record


def remove_resume(resume_id: str, user_id: str | None = None) -> RemoveOutcome:
    """Delete a resume nobody uses; archive one that applications still use.

    The database row is removed first and the file only afterwards, so a failure can never
    leave a record pointing at a deleted file. Archiving keeps the file, the analysis and the
    record, so those applications still point at the exact resume they were created with.
    """
    user_id = resolve_user(user_id)
    record = _require(resume_id, user_id)
    result = resume_repository.delete_if_unused(user_id, resume_id)

    if result == "deleted":
        _drop_parsed(resume_id)
        _delete_stored_file(record.stored_path)
        logger.info("Resume deleted")
        return RemoveOutcome("deleted", 0, record.display_name)
    if result == "missing":
        raise ResumeFileError(MISSING_MESSAGE)

    usage = resume_repository.usage_counts(user_id).get(resume_id, 0)
    if not record.is_active:
        raise ResumeFileError(
            f"This resume is archived and still used by {usage} application(s), so it can't be deleted."
        )
    resume_repository.archive(user_id, resume_id, utc_now_iso())
    logger.info("Resume archived (used by applications)")
    return RemoveOutcome("archived", usage, record.display_name)


def restore_resume(resume_id: str, user_id: str | None = None) -> ResumeRecord:
    user_id = resolve_user(user_id)
    record = _require(resume_id, user_id)
    if record.is_active:
        return record
    resume_repository.restore(user_id, resume_id)
    logger.info("Resume restored")
    return get_resume(resume_id, user_id) or record


def delete_all_resumes(user_id: str | None = None) -> None:
    """Remove every resume of the user (profile reset). Applications keep their records."""
    user_id = resolve_user(user_id)
    for record in resume_repository.delete_all(user_id):
        _delete_stored_file(record.stored_path)
    try:
        parsed_resume_repository.delete_all(user_id)
    except SmartApplyError:
        logger.warning("Could not delete cached resume analysis")
    try:
        _user_dir(user_id).rmdir()  # only succeeds if empty
    except (OSError, SmartApplyError):
        pass
