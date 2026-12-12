"""Profile service: the single entry point for candidate profile data.

Later phases should only ever call get_candidate_profile(); they never need to
know how or where the profile is stored. No Streamlit imports here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.identity import resolve_user
from core.errors import SmartApplyError
from core.logging_setup import get_logger
from core.models import EDUCATION_FIELDS, CandidateProfile, EducationEntry
from db.repositories import profile_repository
from services import gmail_oauth_service, resume_service
from services.validation import (
    MAX_EDU_TEXT,
    MAX_EDUCATION,
    MAX_NAME_LEN,
    MAX_ROLE_LEN,
    MAX_ROLES,
    MAX_SKILL_LEN,
    MAX_SKILLS,
    clean_tags,
    collapse_ws,
    is_valid_email,
    normalize_url,
    validate_phone,
)

logger = get_logger("profile")


@dataclass
class SaveOutcome:
    ok: bool
    changed: bool = False
    created: bool = False
    profile: CandidateProfile | None = None
    errors: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ reading


def get_candidate_profile(user_id: str | None = None) -> CandidateProfile | None:
    """The function future phases call. Returns None if no profile exists."""
    user_id = resolve_user(user_id)
    return profile_repository.get(user_id)


def try_get_candidate_profile(user_id: str | None = None) -> CandidateProfile | None:
    """Like get_candidate_profile, but returns None instead of raising (for read-only widgets)."""
    user_id = resolve_user(user_id)
    try:
        return profile_repository.get(user_id)
    except SmartApplyError:
        return None


def has_profile(user_id: str | None = None) -> bool:
    user_id = resolve_user(user_id)
    return try_get_candidate_profile(user_id) is not None


# ----------------------------------------------------------------- building


def build_profile(
    raw: dict[str, Any], existing: CandidateProfile | None = None
) -> tuple[CandidateProfile | None, list[str]]:
    """Validate and normalize form data. Returns (profile, errors)."""
    errors: list[str] = []

    full_name = collapse_ws(raw.get("full_name"))
    if not full_name:
        errors.append("Full name is required.")
    elif len(full_name) > MAX_NAME_LEN:
        errors.append(f"Full name must be {MAX_NAME_LEN} characters or fewer.")

    email = str(raw.get("email") or "").strip()
    if not email:
        errors.append(
            "Email is required. Type your own contact email in the Email field above "
            "(for example your Gmail address). It is separate from connecting Gmail in Settings."
        )
    elif not is_valid_email(email):
        errors.append("Email address doesn't look valid. Example: name@example.com")

    phone = collapse_ws(raw.get("phone"))
    phone_error = validate_phone(phone)
    if phone_error:
        errors.append(phone_error)

    urls: dict[str, str] = {}
    for key, label in (("linkedin", "LinkedIn"), ("github", "GitHub"), ("portfolio", "Portfolio")):
        value, error = normalize_url(
            str(raw.get(key) or ""), label, allow_github_username=(key == "github")
        )
        urls[key] = value
        if error:
            errors.append(error)

    education: list[EducationEntry] = []
    for index, item in enumerate(raw.get("education") or [], start=1):
        entry = EducationEntry(**{name: collapse_ws((item or {}).get(name)) for name in EDUCATION_FIELDS})
        if entry.is_blank():
            continue
        if len(education) >= MAX_EDUCATION:
            errors.append(f"You can add up to {MAX_EDUCATION} education entries.")
            break
        missing = [
            label
            for label, value in (("degree", entry.degree), ("institution", entry.institution))
            if not value
        ]
        if missing:
            errors.append(f"Education {index}: please add the {' and '.join(missing)}.")
        if any(len(value) > MAX_EDU_TEXT for value in entry.to_dict().values()):
            errors.append(f"Education {index}: each field must be {MAX_EDU_TEXT} characters or fewer.")
        education.append(entry)

    skills, skill_errors = clean_tags(raw.get("skills"), "Skills", MAX_SKILLS, MAX_SKILL_LEN)
    roles, role_errors = clean_tags(raw.get("preferred_roles"), "Preferred roles", MAX_ROLES, MAX_ROLE_LEN)
    errors += skill_errors + role_errors

    if errors:
        return None, errors

    profile = CandidateProfile(
        full_name=full_name,
        email=email,
        phone=phone,
        linkedin=urls["linkedin"],
        github=urls["github"],
        portfolio=urls["portfolio"],
        education=education,
        skills=skills,
        preferred_roles=roles,
        extra=dict(existing.extra) if existing else {},  # keep future/unknown fields
    )
    return profile, []


# ------------------------------------------------------------------ writing


def save_profile_form(raw: dict[str, Any], user_id: str | None = None) -> SaveOutcome:
    """Validate and save. Skips the write entirely when nothing changed.

    Raises StorageError if the database fails.
    """
    user_id = resolve_user(user_id)
    existing = profile_repository.get(user_id)
    profile, errors = build_profile(raw, existing)
    if errors or profile is None:
        return SaveOutcome(ok=False, errors=errors)

    if existing is not None and existing.to_dict() == profile.to_dict():
        return SaveOutcome(ok=True, changed=False, profile=existing)

    saved = profile_repository.save(user_id, profile)
    logger.info("Profile %s", "created" if existing is None else "updated")
    return SaveOutcome(ok=True, changed=True, created=existing is None, profile=saved)


def reset_profile(user_id: str | None = None) -> None:
    """Delete the profile, its resume file(s) and the saved Gmail connection. Raises StorageError on failure."""
    user_id = resolve_user(user_id)
    resume_service.delete_all_resumes(user_id)
    gmail_oauth_service.delete_for_reset(user_id)  # revoke at Google (best effort) and delete saved tokens
    profile_repository.delete(user_id)
    logger.info("Profile, resume and Gmail connection data deleted")


# --------------------------------------------------------------- completion


def calculate_completion(profile: CandidateProfile | None, has_resume: bool) -> int:
    """Percent complete across 8 equally weighted checks."""
    if profile is None:
        return 0
    checks = (
        bool(profile.full_name),
        bool(profile.email),
        bool(profile.phone),
        bool(profile.education),
        bool(profile.skills),
        bool(profile.preferred_roles),
        bool(profile.linkedin or profile.github or profile.portfolio),
        has_resume,
    )
    return round(sum(checks) / len(checks) * 100)


def get_completion(profile: CandidateProfile | None) -> int:
    try:
        has_resume = resume_service.get_primary_resume() is not None
    except SmartApplyError:
        has_resume = False
    return calculate_completion(profile, has_resume)
