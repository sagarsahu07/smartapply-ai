"""Email generation models (Phase 7, extended in Phase 8).

GeneratedEmail is the saved draft for one application. It is only a draft:
nothing here sends an email, and the application status is never changed.

Phase 8 adds updated_at and manually_edited. Older saved drafts without them
load fine (empty / False).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from core.models import _clean_str, _to_list  # shared lenient converters

EMAIL_GENERATOR_VERSION = "1.0"

# style -> (writing guide for the model, (min words, max words) of the body)
EMAIL_STYLE_SPECS: dict[str, tuple[str, tuple[int, int]]] = {
    "Professional": (
        "Formal, polished and balanced. Short, clear paragraphs. Moderate length.",
        (150, 220),
    ),
    "Short & Direct": (
        "Very concise and to the point: one or two short paragraphs. Mention only the single most "
        "relevant skill set or project. No long introduction.",
        (80, 150),
    ),
    "Cold Outreach": (
        "Writing to a recruiter or company that may not have advertised this role. Briefly say who "
        "you are, your relevant background and your interest in opportunities as the given role. "
        "Do not claim that a vacancy exists or refer to a job posting unless JOB FACTS include "
        "posting details. Must work well without a job description.",
        (100, 180),
    ),
    "Enthusiastic": (
        "Warm and professional with genuine interest in the role and the kind of work. Show interest "
        "through specifics from JOB FACTS and the candidate's real projects, not through exaggerated "
        "words or exclamation marks. No superlatives and no extra claims.",
        (130, 220),
    ),
}

_TEXT_FIELDS = (
    "recipient",
    "subject",
    "body",
    "email_style",
    "generated_at",
    "updated_at",
    "generator_version",
    "input_fingerprint",
    "resume_filename",
    "model",
)


def style_spec(style: str) -> tuple[str, tuple[int, int]]:
    return EMAIL_STYLE_SPECS.get(style) or EMAIL_STYLE_SPECS["Professional"]


@dataclass
class GeneratedEmail:
    recipient: str = ""  # always copied from Application.recruiter_email, never from the AI
    subject: str = ""
    body: str = ""
    email_style: str = ""
    generated_at: str = ""
    updated_at: str = ""  # Phase 8: last time the user saved edits ("" = never edited)
    generator_version: str = ""
    input_fingerprint: str = ""  # detects when the inputs changed after generation
    resume_filename: str = ""  # the resume the email mentions as attached ("" = none mentioned)
    used_job_analysis: bool = False
    manually_edited: bool = False  # Phase 8: the user saved changes to the AI draft
    model: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "GeneratedEmail":
        data = data if isinstance(data, dict) else {}
        values: dict[str, Any] = {name: _clean_str(data.get(name)) for name in _TEXT_FIELDS}
        return cls(
            **values,
            used_job_analysis=bool(data.get("used_job_analysis")),
            manually_edited=bool(data.get("manually_edited")),
            warnings=_to_list(data.get("warnings")),
        )

    def word_count(self) -> int:
        return len(self.body.split())

    @property
    def last_changed_at(self) -> str:
        return self.updated_at or self.generated_at
