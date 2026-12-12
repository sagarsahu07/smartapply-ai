"""Job Description Analysis models (Phase 6).

JobDescriptionAnalysis describes what is written IN a job description.
CandidateJobMatch is the comparison between that analysis and the candidate's
profile + parsed resume. Missing information stays empty, never invented.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from core.models import _clean_str, _to_list  # shared lenient converters

JD_ANALYZER_VERSION = "1.0"
JD_SCHEMA_VERSION = 1

_TEXT_FIELDS = (
    "job_title",
    "company",
    "summary",
    "location",
    "employment_type",
    "raw_job_description",
    "analyzed_at",
    "analyzer_version",
    "jd_hash",
    "method",
)
_LIST_FIELDS = (
    "required_skills",
    "preferred_skills",
    "technical_skills",
    "tools_and_technologies",
    "responsibilities",
    "experience_requirements",
    "education_requirements",
    "certifications",
    "soft_skills",
    "keywords",
    "other_requirements",
    "warnings",
)


@dataclass
class JobDescriptionAnalysis:
    job_title: str = ""
    company: str = ""
    summary: str = ""

    required_skills: list[str] = field(default_factory=list)
    preferred_skills: list[str] = field(default_factory=list)

    technical_skills: list[str] = field(default_factory=list)
    tools_and_technologies: list[str] = field(default_factory=list)

    responsibilities: list[str] = field(default_factory=list)
    experience_requirements: list[str] = field(default_factory=list)
    education_requirements: list[str] = field(default_factory=list)
    certifications: list[str] = field(default_factory=list)
    soft_skills: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)

    location: str = ""
    employment_type: str = ""
    other_requirements: list[str] = field(default_factory=list)

    raw_job_description: str = ""
    analyzed_at: str = ""
    analyzer_version: str = ""
    jd_hash: str = ""
    method: str = ""  # "ai" or "rule-based"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = JD_SCHEMA_VERSION
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "JobDescriptionAnalysis":
        data = data if isinstance(data, dict) else {}
        values: dict[str, Any] = {name: _clean_str(data.get(name)) for name in _TEXT_FIELDS}
        values.update({name: _to_list(data.get(name)) for name in _LIST_FIELDS})
        return cls(**values)

    def has_requirements(self) -> bool:
        """True if anything useful was extracted (a summary alone doesn't count)."""
        return any(
            (
                self.required_skills,
                self.preferred_skills,
                self.technical_skills,
                self.tools_and_technologies,
                self.responsibilities,
                self.experience_requirements,
                self.education_requirements,
                self.certifications,
                self.soft_skills,
                self.other_requirements,
            )
        )

    def technologies(self) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in (*self.technical_skills, *self.tools_and_technologies):
            if item.lower() not in seen:
                seen.add(item.lower())
                result.append(item)
        return result


@dataclass(frozen=True)
class JDAnalysisRecord:
    """A cached analysis as stored in the database."""

    application_id: str
    user_id: str
    jd_hash: str
    analyzer_version: str
    data: dict[str, Any]
    updated_at: str


# ------------------------------------------------------------------ matching


@dataclass(frozen=True)
class ScoreComponent:
    label: str
    weight: int
    coverage: float | None  # None = not applicable (weight is redistributed)
    detail: str


@dataclass(frozen=True)
class RelevantEntry:
    title: str
    detail: str
    matched: list[str] = field(default_factory=list)


@dataclass
class CandidateJobMatch:
    available: bool = False  # False when there is no usable candidate data
    score: int | None = None  # 0-100, deterministic; None if it can't be estimated
    score_label: str = ""

    matching_skills: list[str] = field(default_factory=list)
    matching_required_skills: list[str] = field(default_factory=list)
    matching_preferred_skills: list[str] = field(default_factory=list)
    missing_required_skills: list[str] = field(default_factory=list)
    missing_preferred_skills: list[str] = field(default_factory=list)
    matching_technologies: list[str] = field(default_factory=list)
    missing_technologies: list[str] = field(default_factory=list)

    relevant_projects: list[RelevantEntry] = field(default_factory=list)
    relevant_experience: list[RelevantEntry] = field(default_factory=list)
    relevant_certifications: list[RelevantEntry] = field(default_factory=list)

    education_match: str = "not_specified"  # met | partial | not_found | unknown | not_specified
    education_detail: str = ""
    experience_match: str = "not_specified"
    experience_detail: str = ""

    components: list[ScoreComponent] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
