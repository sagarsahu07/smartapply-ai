"""Domain models shared by services, storage, and AI chains.

Plain dataclasses, no extra dependencies. Everything serializes to a dict so
the storage format can change without touching the rest of the app.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from typing import Any

# Until authentication exists, every record belongs to this single local user.
LOCAL_USER_ID = "local"
PROFILE_SCHEMA_VERSION = 1
RESUME_DATA_SCHEMA_VERSION = 1

PROFILE_TEXT_FIELDS = ("full_name", "email", "phone", "linkedin", "github", "portfolio")
EDUCATION_FIELDS = ("degree", "institution", "field_of_study", "graduation", "score")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = _clean_str(item)
        if text and text not in result:
            result.append(text)
    return result


@dataclass
class EducationEntry:
    degree: str = ""
    institution: str = ""
    field_of_study: str = ""
    graduation: str = ""  # free text: "2026", "May 2026 (Expected)", ...
    score: str = ""  # optional: "8.5 CGPA", "82%", ...

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EducationEntry":
        data = data if isinstance(data, dict) else {}
        return cls(**{name: _clean_str(data.get(name)) for name in EDUCATION_FIELDS})

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    def is_blank(self) -> bool:
        return not any(self.to_dict().values())

    def summary(self) -> str:
        """One readable line, handy for UI and (later) prompts."""
        head = " in ".join(part for part in (self.degree, self.field_of_study) if part)
        text = ", ".join(part for part in (head, self.institution) if part)
        if self.graduation:
            text += f" ({self.graduation})"
        if self.score:
            text += f" - {self.score}"
        return text


@dataclass
class CandidateProfile:
    full_name: str = ""
    email: str = ""
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    education: list[EducationEntry] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    preferred_roles: list[str] = field(default_factory=list)
    # Forward-compatible bucket: unknown/future fields survive load -> save.
    extra: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Storage/comparison form. Timestamps live in DB columns, not here."""
        data: dict[str, Any] = {"schema_version": PROFILE_SCHEMA_VERSION}
        for name in PROFILE_TEXT_FIELDS:
            data[name] = getattr(self, name)
        data["education"] = [entry.to_dict() for entry in self.education]
        data["skills"] = list(self.skills)
        data["preferred_roles"] = list(self.preferred_roles)
        data["extra"] = dict(self.extra)
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "CandidateProfile":
        data = dict(data) if isinstance(data, dict) else {}
        data.pop("schema_version", None)

        raw_education = data.pop("education", None)
        education = [
            EducationEntry.from_dict(item)
            for item in (raw_education if isinstance(raw_education, list) else [])
            if isinstance(item, dict)
        ]
        skills = _str_list(data.pop("skills", None))
        roles = _str_list(data.pop("preferred_roles", None))

        raw_extra = data.pop("extra", None)
        extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}

        texts = {name: _clean_str(data.pop(name, "")) for name in PROFILE_TEXT_FIELDS}
        for key, value in data.items():  # anything unknown is kept, not lost
            extra.setdefault(key, value)

        return cls(**texts, education=education, skills=skills, preferred_roles=roles, extra=extra)


# ------------------------------------------------------------------------
# Resume library (Phase 3, extended in Phase 13)
#
# One ResumeRecord per uploaded PDF. Several can exist; at most one active resume
# is primary. A resume that applications use is never deleted: it is archived
# (is_active = False) so those applications keep their exact resume.
# ------------------------------------------------------------------------

PARSE_PENDING = "PENDING"
PARSE_PARSED = "PARSED"
PARSE_FAILED = "PARSE_FAILED"
PARSE_STATUS_LABELS = {
    PARSE_PENDING: "Not analyzed",
    PARSE_PARSED: "Parsed",
    PARSE_FAILED: "Parse failed",
}

LEGACY_RESUME_LABEL = "Primary resume"  # the label every pre-Phase-13 resume has


@dataclass(frozen=True)
class ResumeRecord:
    id: str
    user_id: str
    label: str  # the user-friendly display name
    original_filename: str  # display only; never used as a path
    stored_path: str  # relative to RESUME_DIR
    file_hash: str  # sha256 hex; detects duplicates and lets Phase 4 skip re-parsing
    size_bytes: int
    is_primary: bool
    created_at: str
    updated_at: str
    is_active: bool = True  # False = archived (kept for applications that use it)
    parse_status: str = PARSE_PENDING
    parse_error: str = ""  # short, user-friendly reason when parsing failed
    page_count: int = 0
    archived_at: str = ""

    @property
    def display_name(self) -> str:
        """The name shown in the UI: the user's label, or the file name without .pdf."""
        label = (self.label or "").strip()
        if label and label != LEGACY_RESUME_LABEL:
            return label
        return os.path.splitext(self.original_filename)[0].strip() or "Resume"

    @property
    def parsed(self) -> bool:
        return self.parse_status == PARSE_PARSED


# ------------------------------------------------------------------------
# Resume Intelligence (Phase 4)
#
# ResumeData describes what is written IN the resume PDF. It is separate from
# CandidateProfile (what the user typed). Missing information stays empty.
# ------------------------------------------------------------------------


def _to_list(value: Any) -> list[str]:
    """Lenient list-of-strings conversion (AI output is not always well-formed)."""
    if isinstance(value, str):
        value = [value]
    return _str_list(value)


def _to_dict_list(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


class _ResumeItem:
    """Shared helpers for small resume record types whose fields are str or list[str]."""

    @classmethod
    def from_dict(cls, data: Any):
        data = data if isinstance(data, dict) else {}
        values: dict[str, Any] = {}
        for item in fields(cls):
            raw = data.get(item.name)
            values[item.name] = _to_list(raw) if item.default_factory is list else _clean_str(raw)
        return cls(**values)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_blank(self) -> bool:
        return not any(asdict(self).values())


@dataclass
class ResumePersonalInfo(_ResumeItem):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    location: str = ""


@dataclass
class ResumeExperience(_ResumeItem):
    """Used for both work experience and internships."""

    title: str = ""
    organization: str = ""
    location: str = ""
    duration: str = ""  # as written, e.g. "Jun 2024 - Aug 2024"
    highlights: list[str] = field(default_factory=list)


@dataclass
class ResumeProject(_ResumeItem):
    name: str = ""
    description: str = ""
    technologies: list[str] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)
    link: str = ""


@dataclass
class ResumeCertification(_ResumeItem):
    name: str = ""
    issuer: str = ""
    date: str = ""


@dataclass
class ResumeMetadata:
    source_filename: str = ""
    file_hash: str = ""
    parsed_at: str = ""
    parser_version: str = ""
    method: str = ""  # "ai" or "rule-based"
    page_count: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "ResumeMetadata":
        data = data if isinstance(data, dict) else {}
        try:
            pages = max(0, int(data.get("page_count") or 0))
        except (TypeError, ValueError):
            pages = 0
        return cls(
            source_filename=_clean_str(data.get("source_filename")),
            file_hash=_clean_str(data.get("file_hash")),
            parsed_at=_clean_str(data.get("parsed_at")),
            parser_version=_clean_str(data.get("parser_version")),
            method=_clean_str(data.get("method")),
            page_count=pages,
            warnings=_to_list(data.get("warnings")),
        )


@dataclass
class ResumeData:
    personal_info: ResumePersonalInfo = field(default_factory=ResumePersonalInfo)
    summary: str = ""
    education: list[EducationEntry] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    technical_skills: list[str] = field(default_factory=list)
    soft_skills: list[str] = field(default_factory=list)
    experience: list[ResumeExperience] = field(default_factory=list)
    internships: list[ResumeExperience] = field(default_factory=list)
    projects: list[ResumeProject] = field(default_factory=list)
    certifications: list[ResumeCertification] = field(default_factory=list)
    achievements: list[str] = field(default_factory=list)
    publications: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    other_sections: dict[str, list[str]] = field(default_factory=dict)
    raw_text: str = ""
    metadata: ResumeMetadata = field(default_factory=ResumeMetadata)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": RESUME_DATA_SCHEMA_VERSION,
            "personal_info": self.personal_info.to_dict(),
            "summary": self.summary,
            "education": [entry.to_dict() for entry in self.education],
            "skills": list(self.skills),
            "technical_skills": list(self.technical_skills),
            "soft_skills": list(self.soft_skills),
            "experience": [item.to_dict() for item in self.experience],
            "internships": [item.to_dict() for item in self.internships],
            "projects": [item.to_dict() for item in self.projects],
            "certifications": [item.to_dict() for item in self.certifications],
            "achievements": list(self.achievements),
            "publications": list(self.publications),
            "languages": list(self.languages),
            "other_sections": {key: list(value) for key, value in self.other_sections.items()},
            "raw_text": self.raw_text,
            "metadata": self.metadata.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "ResumeData":
        data = data if isinstance(data, dict) else {}

        education = [EducationEntry.from_dict(item) for item in _to_dict_list(data.get("education"))]

        def items(key: str, kind):
            parsed = [kind.from_dict(item) for item in _to_dict_list(data.get(key))]
            return [item for item in parsed if not item.is_blank()]

        other: dict[str, list[str]] = {}
        raw_other = data.get("other_sections")
        if isinstance(raw_other, dict):
            for key, value in raw_other.items():
                title, lines = _clean_str(key), _to_list(value)
                if title and lines:
                    other[title] = lines

        return cls(
            personal_info=ResumePersonalInfo.from_dict(data.get("personal_info")),
            summary=_clean_str(data.get("summary")),
            education=[entry for entry in education if not entry.is_blank()],
            skills=_to_list(data.get("skills")),
            technical_skills=_to_list(data.get("technical_skills")),
            soft_skills=_to_list(data.get("soft_skills")),
            experience=items("experience", ResumeExperience),
            internships=items("internships", ResumeExperience),
            projects=items("projects", ResumeProject),
            certifications=items("certifications", ResumeCertification),
            achievements=_to_list(data.get("achievements")),
            publications=_to_list(data.get("publications")),
            languages=_to_list(data.get("languages")),
            other_sections=other,
            raw_text=str(data.get("raw_text") or ""),
            metadata=ResumeMetadata.from_dict(data.get("metadata")),
        )

    def all_skills(self, include_soft: bool = False) -> list[str]:
        """Skills + technical skills (optionally soft skills), de-duplicated."""
        groups = [self.skills, self.technical_skills]
        if include_soft:
            groups.append(self.soft_skills)
        seen: set[str] = set()
        result: list[str] = []
        for group in groups:
            for item in group:
                key = item.lower()
                if key not in seen:
                    seen.add(key)
                    result.append(item)
        return result

    def without_raw_text(self) -> "ResumeData":
        """Lightweight copy for prompts (later phases): same data, no full text."""
        return replace(self, raw_text="")

    def section_counts(self) -> dict[str, int]:
        counts = {
            "skills": len(self.all_skills(include_soft=True)),
            "education": len(self.education),
            "experience": len(self.experience),
            "internships": len(self.internships),
            "projects": len(self.projects),
            "certifications": len(self.certifications),
            "achievements": len(self.achievements),
            "publications": len(self.publications),
            "languages": len(self.languages),
        }
        return {key: value for key, value in counts.items() if value}


@dataclass(frozen=True)
class ParsedResumeRecord:
    """A cached parse result as stored in the database."""

    resume_id: str
    user_id: str
    file_hash: str
    parser_version: str
    data: dict[str, Any]
    updated_at: str


# ------------------------------------------------------------------------
# Applications (Phase 5, extended in Phase 10)
#
# An Application stores only what changes per job. The candidate profile and
# resume are REFERENCED (resume_id), never copied.
#
# Status lifecycle (defined ONCE, here):
#   DRAFT      created, email not successfully sent
#   SENT       the email was sent from SmartApply (set only by the sending service)
#   FOLLOW_UP / INTERVIEW / SELECTED / REJECTED   tracked manually by the user
# sent_at is set only when an email is really sent and never changes afterwards.
# ------------------------------------------------------------------------

APPLICATION_STATUS_DRAFT = "DRAFT"
APPLICATION_STATUS_SENT = "SENT"
APPLICATION_STATUS_FOLLOW_UP = "FOLLOW_UP"
APPLICATION_STATUS_INTERVIEW = "INTERVIEW"
APPLICATION_STATUS_SELECTED = "SELECTED"
APPLICATION_STATUS_REJECTED = "REJECTED"

# internal code -> label shown in the UI (order = lifecycle order)
APPLICATION_STATUS_LABELS = {
    APPLICATION_STATUS_DRAFT: "Draft",
    APPLICATION_STATUS_SENT: "Sent",
    APPLICATION_STATUS_FOLLOW_UP: "Follow-up",
    APPLICATION_STATUS_INTERVIEW: "Interview",
    APPLICATION_STATUS_SELECTED: "Selected",
    APPLICATION_STATUS_REJECTED: "Rejected",
}
APPLICATION_STATUSES = tuple(APPLICATION_STATUS_LABELS)

EMAIL_STYLES = ("Professional", "Short & Direct", "Cold Outreach", "Enthusiastic")
DEFAULT_EMAIL_STYLE = "Professional"
EMAIL_STYLE_HINTS = {
    "Professional": "Polished and formal. A safe default for most companies.",
    "Short & Direct": "A few sentences, straight to the point.",
    "Cold Outreach": "For companies that haven't posted an opening.",
    "Enthusiastic": "Warm and energetic. Shows genuine excitement.",
}

# Fields a user can edit (also used to detect "nothing changed").
APPLICATION_EDITABLE_FIELDS = (
    "company_name",
    "recruiter_email",
    "job_role",
    "job_url",
    "job_description",
    "additional_message",
    "resume_id",
    "resume_filename",
    "email_style",
)


def status_label(status: str) -> str:
    """Human-readable status, e.g. 'FOLLOW_UP' -> 'Follow-up'."""
    return APPLICATION_STATUS_LABELS.get(status, str(status).replace("_", " ").title())


def parse_status(value: object) -> str | None:
    """Accepts a code ('FOLLOW_UP'), a label ('Follow-up') or 'follow up'. None if invalid."""
    key = str(value or "").strip().lower()
    if not key:
        return None
    for code, label in APPLICATION_STATUS_LABELS.items():
        if key in (code.lower(), label.lower()):
            return code
    normalized = key.upper().replace("-", "_").replace(" ", "_")
    return normalized if normalized in APPLICATION_STATUS_LABELS else None


@dataclass
class Application:
    id: str = ""
    user_id: str = LOCAL_USER_ID
    company_name: str = ""
    recruiter_email: str = ""
    job_role: str = ""
    job_url: str = ""
    job_description: str = ""
    additional_message: str = ""
    resume_id: str = ""  # the exact resume chosen for this application ("" = none); never follows the primary
    resume_filename: str = ""  # display fallback if the resume is later removed
    email_style: str = DEFAULT_EMAIL_STYLE
    status: str = APPLICATION_STATUS_DRAFT
    # Forward-compatible bucket for later phases.
    extra: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    sent_at: str = ""  # UTC ISO; set once, only after the email was really sent ("" = never sent)

    def editable_dict(self) -> dict[str, str]:
        return {name: getattr(self, name) for name in APPLICATION_EDITABLE_FIELDS}

    @property
    def was_sent(self) -> bool:
        """True once the email has been sent, whatever tracking status it has now."""
        return bool(self.sent_at) or self.status == APPLICATION_STATUS_SENT
