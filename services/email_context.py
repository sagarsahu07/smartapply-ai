"""Builds the facts passed to the email LLM, and the data used to verify its output.

Only RELEVANT, structured information is included (never raw PDF text):
- skills that match the job (or relate to the role when there is no job description)
- up to 2 relevant projects / experience entries, relevant certifications and achievements
- a handful of job requirements and responsibilities from the JD analysis

This module is pure: no storage, no LLM, no Streamlit. It reuses the Phase 6
normalization helpers so "ML" = "machine learning", "sklearn" = "scikit-learn", etc.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Sequence, TypeVar

from core.jd_models import CandidateJobMatch, JobDescriptionAnalysis
from core.models import Application, CandidateProfile, ResumeData
from services.match_engine import _canon, _canon_text, _declared_terms, _in_text, _resume_text

T = TypeVar("T")

MAX_SKILLS = 10
MAX_PROJECTS = 2
MAX_EXPERIENCE = 2
MAX_CERTIFICATIONS = 2
MAX_ACHIEVEMENTS = 2
MAX_NOT_FOUND = 10
MAX_MESSAGE_CHARS = 600

_ROLE_STOP = {
    "intern", "internship", "trainee", "junior", "fresher", "associate", "engineer", "developer",
    "analyst", "the", "and", "for", "with", "role", "position", "software", "entry", "level",
}


@dataclass
class EmailContext:
    facts: str  # text sent to the LLM
    candidate_name: str
    company: str
    role: str
    style: str
    has_resume: bool
    resume_filename: str
    has_job_analysis: bool
    signature: str  # closing block added by code, never by the AI
    has_experience: bool
    # --- data used to verify the draft (never sent to the LLM) ---
    declared: set[str]
    corpus: str  # normalized candidate text (resume + profile)
    candidate_lower: str
    numbers_text: str  # everything the model was allowed to see
    role_corpus: str  # role + company, normalized


# ------------------------------------------------------------------ helpers


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = " ".join(str(item).split())
        key = _canon(text)
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _role_terms(role: str) -> list[str]:
    terms: list[str] = []
    for token in re.findall(r"[A-Za-z0-9+#.]+", role):
        canon = _canon(token)
        if len(canon) >= 3 and canon not in _ROLE_STOP and canon not in terms:
            terms.append(canon)
    return terms


def _job_terms(analysis: JobDescriptionAnalysis | None, role: str) -> list[str]:
    if analysis is not None and analysis.has_requirements():
        raw = [
            *analysis.required_skills,
            *analysis.preferred_skills,
            *analysis.technologies(),
            *analysis.keywords,
        ]
        terms = [_canon(item) for item in raw]
    else:
        terms = _role_terms(role)
    seen: set[str] = set()
    return [t for t in terms if len(t) >= 3 and not (t in seen or seen.add(t))]


def _score(text: str, terms: Sequence[str]) -> int:
    corpus = _canon_text(text)
    return sum(1 for term in terms if _in_text(corpus, term))


def _select(
    items: Sequence[T],
    text_of: Callable[[T], str],
    terms: Sequence[str],
    limit: int,
    only_relevant: bool,
) -> list[T]:
    scored = [(_score(text_of(item), terms) if terms else 0, index, item) for index, item in enumerate(items)]
    if terms and only_relevant:
        scored = [entry for entry in scored if entry[0] > 0]
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return [entry[2] for entry in scored[:limit]]


# ------------------------------------------------------------- fact sections


def _pick_skills(
    profile: CandidateProfile,
    resume: ResumeData | None,
    match: CandidateJobMatch | None,
    terms: Sequence[str],
) -> list[str]:
    if match is not None and match.available:
        job_side = _dedupe(
            [*match.matching_required_skills, *match.matching_preferred_skills, *match.matching_technologies]
        )
        if job_side:
            return job_side[:MAX_SKILLS]

    project_tech = [tech for project in (resume.projects if resume else []) for tech in project.technologies]
    declared = _dedupe([*profile.skills, *(resume.all_skills() if resume else []), *project_tech])
    term_set = set(terms)
    ranked = sorted(enumerate(declared), key=lambda pair: (0 if _canon(pair[1]) in term_set else 1, pair[0]))
    return [skill for _, skill in ranked][:MAX_SKILLS]


def _project_line(project) -> str:
    parts = [project.name]
    if project.description:
        parts.append(_short(project.description, 200))
    if project.technologies:
        parts.append("Technologies: " + ", ".join(project.technologies[:6]))
    if project.highlights:
        parts.append("Details: " + "; ".join(_short(item, 150) for item in project.highlights[:2]))
    return "- " + " | ".join(part for part in parts if part)


def _experience_line(kind: str, entry) -> str:
    head = ", ".join(part for part in (entry.title, entry.organization) if part) or "Untitled"
    if entry.duration:
        head += f" ({entry.duration})"
    line = f"- [{kind}] {head}"
    if entry.highlights:
        line += ": " + "; ".join(_short(item, 150) for item in entry.highlights[:2])
    return line


def _candidate_facts(
    profile: CandidateProfile,
    resume: ResumeData | None,
    match: CandidateJobMatch | None,
    terms: Sequence[str],
    has_analysis: bool,
) -> tuple[list[str], bool]:
    """Returns (lines, has_experience)."""
    lines = ["CANDIDATE FACTS", f"Name: {profile.full_name}"]

    entries = list(profile.education[:2]) or list(resume.education[:2] if resume else [])
    education = [entry.summary() for entry in entries if entry.summary()]
    if education:
        lines.append("Education:")
        lines += [f"- {item}" for item in education]
    else:
        lines.append("Education: none supplied.")

    skills = _pick_skills(profile, resume, match, terms)
    if skills:
        lines.append("Skills the candidate has that are relevant to this role: " + ", ".join(skills))
    else:
        lines.append("Skills: none supplied. Do not list any skills.")

    projects = (
        _select(
            resume.projects,
            lambda p: " ".join([p.name, p.description, *p.technologies, *p.highlights]),
            terms,
            MAX_PROJECTS,
            only_relevant=has_analysis,
        )
        if resume
        else []
    )
    if projects:
        lines.append("Projects (mention only by these exact names):")
        lines += [_project_line(project) for project in projects]
    else:
        lines.append("Projects: none supplied. Do not mention any project.")

    experience = (
        _select(
            [("Work experience", item) for item in resume.experience]
            + [("Internship", item) for item in resume.internships],
            lambda pair: " ".join([pair[1].title, pair[1].organization, *pair[1].highlights]),
            terms,
            MAX_EXPERIENCE,
            only_relevant=has_analysis,
        )
        if resume
        else []
    )
    if experience:
        lines.append("Work / internship experience:")
        lines += [_experience_line(kind, entry) for kind, entry in experience]
    else:
        lines.append("Work / internship experience: none supplied. Do not claim any work or internship experience.")

    certifications = (
        _select(
            resume.certifications,
            lambda c: f"{c.name} {c.issuer}",
            terms,
            MAX_CERTIFICATIONS,
            only_relevant=has_analysis,
        )
        if resume
        else []
    )
    if certifications:
        lines.append("Certifications:")
        lines += [
            "- " + ", ".join(part for part in (c.name, c.issuer, c.date) if part) for c in certifications
        ]

    achievements = (
        _select(resume.achievements, lambda a: a, terms, MAX_ACHIEVEMENTS, only_relevant=True)
        if resume and terms
        else []
    )
    if achievements:
        lines.append("Achievements:")
        lines += [f"- {_short(item, 160)}" for item in achievements]

    has_experience = bool(resume and (resume.experience or resume.internships))
    return lines, has_experience


def _job_facts(
    application: Application,
    analysis: JobDescriptionAnalysis | None,
    match: CandidateJobMatch | None,
    short_jd_text: str,
) -> list[str]:
    lines = ["JOB FACTS", f"Company: {application.company_name}", f"Role applied for: {application.job_role}"]

    if analysis is None:
        lines.append(
            "No job description details are available. Do not claim to know the job's requirements, "
            "responsibilities or technologies."
        )
        if short_jd_text:
            lines.append(f"Short note about the posting (as provided): {_short(short_jd_text, 400)}")
        return lines

    if analysis.job_title and _canon(analysis.job_title) != _canon(application.job_role):
        lines.append(f"Title used in the posting: {analysis.job_title}")
    if analysis.employment_type:
        lines.append(f"Employment type: {analysis.employment_type}")
    if analysis.location:
        lines.append(f"Location: {analysis.location}")
    if analysis.summary:
        lines.append(f"Posting summary: {_short(analysis.summary, 250)}")
    if analysis.required_skills:
        lines.append("Required skills in the posting: " + ", ".join(analysis.required_skills[:10]))
    if analysis.preferred_skills:
        lines.append("Preferred skills in the posting: " + ", ".join(analysis.preferred_skills[:6]))
    if analysis.technologies():
        lines.append("Technologies in the posting: " + ", ".join(analysis.technologies()[:8]))
    if analysis.responsibilities:
        lines.append("Main responsibilities:")
        lines += [f"- {_short(item, 140)}" for item in analysis.responsibilities[:3]]
    if analysis.experience_requirements:
        lines.append("Experience requirement: " + _short("; ".join(analysis.experience_requirements[:2]), 200))
    if analysis.education_requirements:
        lines.append("Education requirement: " + _short(analysis.education_requirements[0], 160))

    if match is not None and match.available:
        not_found = _dedupe(
            [*match.missing_required_skills, *match.missing_preferred_skills, *match.missing_technologies]
        )[:MAX_NOT_FOUND]
        if not_found:
            lines.append(
                "NOT FOUND IN CANDIDATE DATA (never claim, imply or mention these as the candidate's skills): "
                + ", ".join(not_found)
            )
    return lines


def _signature(profile: CandidateProfile) -> str:
    lines = ["Regards,", profile.full_name]
    if profile.phone:
        lines.append(f"Phone: {profile.phone}")
    if profile.email:
        lines.append(f"Email: {profile.email}")
    if profile.linkedin:
        lines.append(f"LinkedIn: {profile.linkedin}")
    if profile.github:
        lines.append(f"GitHub: {profile.github}")
    if profile.portfolio:
        lines.append(f"Portfolio: {profile.portfolio}")
    return "\n".join(lines)


# -------------------------------------------------------------------- build


def build_email_context(
    application: Application,
    profile: CandidateProfile,
    resume: ResumeData | None,
    analysis: JobDescriptionAnalysis | None,
    match: CandidateJobMatch | None,
    has_resume: bool,
    resume_filename: str = "",
    short_jd_text: str = "",
) -> EmailContext:
    has_analysis = analysis is not None
    terms = _job_terms(analysis, application.job_role)

    candidate_lines, has_experience = _candidate_facts(profile, resume, match, terms, has_analysis)
    job_lines = _job_facts(application, analysis, match, short_jd_text)

    message = _short(application.additional_message, MAX_MESSAGE_CHARS)
    notes = ["APPLICATION NOTES"]
    if message:
        notes.append(
            f"Message from the candidate (use naturally as context, in your own words): {message}"
        )
    else:
        notes.append("No additional message.")

    facts = "\n".join([*candidate_lines, "", *job_lines, "", *notes])
    signature = _signature(profile)

    education_text = " ".join(
        entry.summary() for entry in [*profile.education, *(resume.education if resume else [])]
    )
    base_text = "\n".join(
        [
            _resume_text(resume),
            " ".join(profile.skills),
            education_text,
            profile.full_name,
            application.additional_message,
        ]
    )

    return EmailContext(
        facts=facts,
        candidate_name=profile.full_name,
        company=application.company_name,
        role=application.job_role,
        style=application.email_style,
        has_resume=has_resume,
        resume_filename=resume_filename if has_resume else "",
        has_job_analysis=has_analysis,
        signature=signature,
        has_experience=has_experience,
        declared=_declared_terms(profile, resume),
        corpus=_canon_text(base_text),
        candidate_lower=base_text.lower(),
        numbers_text=(
            "\n".join([facts, signature, application.company_name, application.job_role]).lower()
            + "\n"
            + base_text.lower()
        ),
        role_corpus=_canon_text(f"{application.job_role} {application.company_name}"),
    )
