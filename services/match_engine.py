"""Candidate vs job comparison. Fully deterministic: no LLM, no network, no storage.

Sources of truth
- Job facts: the JobDescriptionAnalysis (extracted from the job description only).
- Candidate facts: the saved CandidateProfile and the parsed ResumeData only.

A job term counts as "found" if it is a declared skill (profile skills, resume
skills, project technologies) or appears as a whole phrase in the resume text.
Terms are normalized (lowercase, plural stemming, aliases such as ML = machine
learning) before comparing.

PROFILE MATCH SCORE (an estimate of keyword alignment, NOT a hiring prediction)
-------------------------------------------------------------------------------
Component                       Weight  Coverage
Required skills                    60   matched / required
Preferred skills                   20   matched / preferred
Other technologies                 10   matched / listed (technologies not already counted above)
Education & experience fit         10   average of: met = 1, partial = 0.5, not found = 0
                                        (only items the JD states and we can check)

score = 100 * sum(weight * coverage) / sum(weights of components that apply)
A component with nothing to measure is skipped and the remaining weights are
rebalanced, so a JD without preferred skills is not penalized.
"""

from __future__ import annotations

import re
from typing import Iterable

from core.jd_models import (
    CandidateJobMatch,
    JobDescriptionAnalysis,
    RelevantEntry,
    ScoreComponent,
)
from core.models import CandidateProfile, ResumeData

WEIGHT_REQUIRED = 60
WEIGHT_PREFERRED = 20
WEIGHT_TECH = 10
WEIGHT_FIT = 10

MAX_RELEVANT = 5
MAX_LISTED = 8

# =========================================================================
# Normalization
# =========================================================================

_TOKEN_RE = re.compile(r"[a-z0-9+#]+")


def _stem(token: str) -> str:
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _phrase(text: str) -> str:
    return " ".join(_stem(token) for token in _TOKEN_RE.findall(str(text).lower()))


_ALIAS_SOURCE = {
    "js": "javascript",
    "ts": "typescript",
    "ml": "machine learning",
    "dl": "deep learning",
    "nlp": "natural language processing",
    "large language model": "llm",
    "genai": "generative ai",
    "gen ai": "generative ai",
    "sklearn": "scikit learn",
    "tf": "tensorflow",
    "k8s": "kubernetes",
    "postgres": "postgresql",
    "mongo": "mongodb",
    "reactjs": "react",
    "react js": "react",
    "vuejs": "vue",
    "vue js": "vue",
    "nextjs": "nextjs",
    "next js": "nextjs",
    "node js": "nodejs",
    "expressjs": "express",
    "express js": "express",
    "amazon web service": "aws",
    "google cloud platform": "gcp",
    "google cloud": "gcp",
    "ms excel": "excel",
    "microsoft excel": "excel",
    "advanced excel": "excel",
    "power bi": "powerbi",
    "restful api": "rest api",
    "golang": "go",
    "object oriented programming": "oop",
    "object oriented": "oop",
    "data structure and algorithm": "dsa",
    "c plus plus": "c++",
    "html5": "html",
    "css3": "css",
    "python3": "python",
    "ci cd": "cicd",
    "artificial intelligence": "ai",
}
_ALIASES = {_phrase(key): _phrase(value) for key, value in _ALIAS_SOURCE.items()}
_ALIAS_RE = re.compile(
    r"(?<= )(?:" + "|".join(re.escape(key) for key in sorted(_ALIASES, key=len, reverse=True)) + r")(?= )"
)


def _canon(term: str) -> str:
    phrase = _phrase(term)
    return _ALIASES.get(phrase, phrase)


def _canon_text(text: str) -> str:
    """Normalized text padded with spaces, so ' term ' is a whole-phrase test."""
    padded = f" {_phrase(text)} "
    return _ALIAS_RE.sub(lambda match: _ALIASES[match.group(0)], padded)


def _in_text(corpus: str, term: str) -> bool:
    return len(term) >= 3 and f" {term} " in corpus  # 1-2 character terms ("r", "go", "c#") are too ambiguous


def _expand(item: str) -> list[str]:
    """'Python (Pandas, NumPy)' -> the whole item plus 'Python', 'Pandas', 'NumPy'."""
    parts = [part.strip() for part in re.split(r"[()/,;]", item) if part.strip()]
    return [item, *parts]


# =========================================================================
# Candidate data
# =========================================================================


def _declared_terms(profile: CandidateProfile | None, resume: ResumeData | None) -> set[str]:
    raw: list[str] = []
    if profile:
        raw += profile.skills
    if resume:
        raw += resume.all_skills(include_soft=True)
        for project in resume.projects:
            raw += project.technologies
    return {_canon(part) for item in raw for part in _expand(item) if _canon(part)}


def _resume_text(resume: ResumeData | None) -> str:
    if resume is None:
        return ""
    if resume.raw_text.strip():
        return resume.raw_text
    parts: list[str] = [resume.summary, *resume.all_skills(include_soft=True)]
    for project in resume.projects:
        parts += [project.name, project.description, *project.technologies, *project.highlights]
    for entry in (*resume.experience, *resume.internships):
        parts += [entry.title, entry.organization, *entry.highlights]
    for cert in resume.certifications:
        parts += [cert.name, cert.issuer]
    parts += resume.achievements
    return "\n".join(part for part in parts if part)


# =========================================================================
# Education and experience
# =========================================================================

_FIELD_WORDS = (
    "computer science",
    "computer application",
    "information technology",
    "software engineering",
    "data science",
    "artificial intelligence",
    "statistics",
    "mathematics",
    "electronics",
    "engineering",
)
_FIT_VALUE = {"met": 1.0, "partial": 0.5, "not_found": 0.0}


def _levels(text: str) -> set[int]:
    """Degree levels mentioned: 1 diploma, 2 bachelor, 3 master, 4 doctorate."""
    lower = text.lower()
    levels: set[int] = set()
    if re.search(r"ph\.?\s?d|doctorate", lower):
        levels.add(4)
    if re.search(r"master|m\.?\s?tech\b|\bmca\b|\bmba\b|\bm\.?\s?sc\b|post[- ]?graduate", lower):
        levels.add(3)
    if re.search(r"bachelor|b\.?\s?tech\b|\bbca\b|\bb\.?\s?sc\b|\bb\.?\s?com\b|undergraduate", lower) or re.search(
        r"\bB\.E\b|\bBE\b", text
    ):
        levels.add(2)
    if re.search(r"diploma|polytechnic", lower):
        levels.add(1)
    if not levels and re.search(r"\bdegree\b|graduat", lower):
        levels.add(2)
    return levels


def _education_fit(
    analysis: JobDescriptionAnalysis, profile: CandidateProfile | None, resume: ResumeData | None
) -> tuple[str, str]:
    jd_text = " ".join(analysis.education_requirements).strip()
    if not jd_text:
        return "not_specified", ""

    required = _levels(jd_text)
    required_level = min(required) if required else 0
    jd_fields = [word for word in _FIELD_WORDS if word in jd_text.lower()]

    entries = [*(profile.education if profile else []), *(resume.education if resume else [])]
    texts = [f"{e.degree} {e.field_of_study}".strip() for e in entries if e.degree or e.field_of_study]
    if not texts:
        return "unknown", "No education found in your profile or resume to compare."

    candidate_level = max((max(_levels(text), default=0) for text in texts), default=0)
    candidate_text = " ".join(texts).lower()
    if re.search(r"\b(?:bca|mca)\b", candidate_text):
        candidate_text += " computer application computer science"

    checks: list[bool] = []
    if required_level:
        if not candidate_level:
            return "unknown", "Couldn't determine your degree level from your profile or resume."
        checks.append(candidate_level >= required_level)
    if jd_fields:
        checks.append(any(word in candidate_text for word in jd_fields))
    if not checks:
        return "unknown", "The education requirement couldn't be compared automatically."

    passed = sum(checks)
    status = "met" if passed == len(checks) else ("partial" if passed else "not_found")
    detail = f"Job asks for: {jd_text[:160]}. Degree level and field were compared; completed vs in-progress isn't evaluated."
    return status, detail


_FRESHER_RE = re.compile(
    r"fresher|entry[- ]level|no (?:prior )?experience|recent graduate|0\s*(?:-|–|to)\s*1|student", re.IGNORECASE
)
_YEARS_RE = re.compile(r"(\d+)\s*\+?\s*(?:(?:-|–|to)\s*\d+\s*)?(?:years?|yrs?)", re.IGNORECASE)


def _experience_fit(analysis: JobDescriptionAnalysis, resume: ResumeData | None) -> tuple[str, str]:
    jd_text = " ".join(analysis.experience_requirements).strip()
    if not jd_text:
        return "not_specified", ""

    if _FRESHER_RE.search(jd_text):
        return "met", "The job is open to freshers / entry-level candidates."

    years = _YEARS_RE.search(jd_text)
    if years:
        minimum = int(years.group(1))
        if minimum == 0:
            return "met", "The job doesn't require prior experience."
        if resume is None:
            return "unknown", f"The job asks for {minimum}+ years; no analyzed resume to compare."
        count = len(resume.experience) + len(resume.internships)
        if count == 0:
            return (
                "not_found",
                f"The job asks for {minimum}+ years; no work experience or internships were found in your resume.",
            )
        return (
            "partial",
            f"The job asks for {minimum}+ years; your resume lists {count} experience/internship "
            "entries (total years aren't verified).",
        )

    return "unknown", f"Experience requirement is qualitative ({jd_text[:120]}) and isn't scored."


# =========================================================================
# Pools and relevance
# =========================================================================

Pool = list[tuple[str, str]]  # (display text, canonical form)


def _pool(items: Iterable[str], used: set[str]) -> Pool:
    pool: Pool = []
    seen = set(used)
    for item in items:
        canon = _canon(item)
        if canon and canon not in seen:
            seen.add(canon)
            pool.append((item, canon))
    return pool


def _entry_matches(text: str, terms: Pool, keywords: Pool) -> list[str]:
    corpus = _canon_text(text)
    hits = [display for display, canon in terms if _in_text(corpus, canon)]
    keyword_hits = [display for display, canon in keywords if _in_text(corpus, canon)]
    if hits or len(keyword_hits) >= 2:
        return [*hits, *keyword_hits]
    return []


def _rank(entries: list[RelevantEntry]) -> list[RelevantEntry]:
    return sorted(entries, key=lambda entry: len(entry.matched), reverse=True)[:MAX_RELEVANT]


def score_label(score: int) -> str:
    if score >= 75:
        return "Strong alignment"
    if score >= 50:
        return "Moderate alignment"
    if score >= 25:
        return "Partial alignment"
    return "Limited alignment"


def _shown(items: list[str]) -> str:
    text = ", ".join(items[:MAX_LISTED])
    return text + (f" (+{len(items) - MAX_LISTED} more)" if len(items) > MAX_LISTED else "")


# =========================================================================
# Public entry point
# =========================================================================


def compute_match(
    analysis: JobDescriptionAnalysis,
    profile: CandidateProfile | None,
    resume: ResumeData | None,
    extra_notes: Iterable[str] = (),
) -> CandidateJobMatch:
    notes = list(extra_notes)

    declared = _declared_terms(profile, resume)
    resume_text = _resume_text(resume)
    if not declared and not resume_text.strip():
        notes.insert(
            0,
            "Candidate comparison unavailable because no profile skills or parsed resume are available. "
            "Add skills on My Profile or analyze your resume.",
        )
        return CandidateJobMatch(available=False, notes=notes)

    profile_skills = " ".join(profile.skills) if profile else ""
    corpus = _canon_text(f"{resume_text}\n{profile_skills}")

    def found(canon: str) -> bool:
        return canon in declared or _in_text(corpus, canon)

    required = _pool(analysis.required_skills, set())
    used = {canon for _, canon in required}
    preferred = _pool(analysis.preferred_skills, used)
    used |= {canon for _, canon in preferred}
    other_tech = _pool(analysis.technologies(), used)

    matched_required = [display for display, canon in required if found(canon)]
    missing_required = [display for display, canon in required if not found(canon)]
    matched_preferred = [display for display, canon in preferred if found(canon)]
    missing_preferred = [display for display, canon in preferred if not found(canon)]
    matched_other = [display for display, canon in other_tech if found(canon)]
    missing_other = [display for display, canon in other_tech if not found(canon)]

    all_tech = _pool(analysis.technologies(), set())
    matching_technologies = [display for display, canon in all_tech if found(canon)]

    # ---- education / experience
    education_status, education_detail = _education_fit(analysis, profile, resume)
    experience_status, experience_detail = _experience_fit(analysis, resume)
    fits = [_FIT_VALUE[s] for s in (education_status, experience_status) if s in _FIT_VALUE]
    fit_coverage = sum(fits) / len(fits) if fits else None

    # ---- score
    def coverage(matched: list[str], total: Pool) -> float | None:
        return len(matched) / len(total) if total else None

    components = [
        ScoreComponent(
            "Required skills",
            WEIGHT_REQUIRED,
            coverage(matched_required, required),
            f"{len(matched_required)} of {len(required)} found" if required else "No required skills listed",
        ),
        ScoreComponent(
            "Preferred skills",
            WEIGHT_PREFERRED,
            coverage(matched_preferred, preferred),
            f"{len(matched_preferred)} of {len(preferred)} found" if preferred else "No preferred skills listed",
        ),
        ScoreComponent(
            "Other technologies",
            WEIGHT_TECH,
            coverage(matched_other, other_tech),
            f"{len(matched_other)} of {len(other_tech)} found" if other_tech else "No additional technologies listed",
        ),
        ScoreComponent(
            "Education & experience fit",
            WEIGHT_FIT,
            fit_coverage,
            "; ".join(d for d in (education_detail, experience_detail) if d) or "Nothing checkable was stated",
        ),
    ]
    applicable = [c for c in components if c.coverage is not None]
    score: int | None = None
    if applicable:
        total_weight = sum(c.weight for c in applicable)
        score = round(100 * sum(c.weight * (c.coverage or 0.0) for c in applicable) / total_weight)
    else:
        notes.append("The job description doesn't list enough specific requirements to estimate a match.")

    # ---- relevant projects / experience / certifications
    terms: Pool = [*required, *preferred, *other_tech]
    used_all = {canon for _, canon in terms}
    keywords = _pool(analysis.keywords, used_all)

    projects: list[RelevantEntry] = []
    experience: list[RelevantEntry] = []
    certifications: list[RelevantEntry] = []
    if resume:
        for project in resume.projects:
            text = " ".join([project.name, project.description, *project.technologies, *project.highlights])
            matched = _entry_matches(text, terms, keywords)
            if matched:
                projects.append(RelevantEntry(project.name, project.description[:160], matched))
        for entry in (*resume.experience, *resume.internships):
            text = " ".join([entry.title, entry.organization, *entry.highlights])
            matched = _entry_matches(text, terms, keywords)
            if matched:
                title = " · ".join(part for part in (entry.title, entry.organization) if part) or "Experience"
                experience.append(RelevantEntry(title, entry.duration, matched))
        for cert in resume.certifications:
            matched = _entry_matches(f"{cert.name} {cert.issuer}", terms, keywords)
            if matched:
                certifications.append(RelevantEntry(cert.name, cert.issuer, matched))
    projects, experience, certifications = _rank(projects), _rank(experience), _rank(certifications)

    # ---- strengths / gaps / notes (derived only from the facts above)
    matching_skills = [*matched_required, *matched_preferred]
    strengths: list[str] = []
    if required and matched_required:
        strengths.append(f"Covers {len(matched_required)} of {len(required)} required skills: {_shown(matched_required)}.")
    if matched_preferred:
        strengths.append(f"Also matches {len(matched_preferred)} preferred skill(s): {_shown(matched_preferred)}.")
    if matched_other:
        strengths.append(f"Technologies mentioned in the job and found in your data: {_shown(matched_other)}.")
    for entry in projects[:3]:
        strengths.append(f"Relevant project: {entry.title} ({', '.join(entry.matched[:4])}).")
    for entry in experience[:2]:
        strengths.append(f"Relevant experience: {entry.title} ({', '.join(entry.matched[:4])}).")
    for entry in certifications[:2]:
        strengths.append(f"Relevant certification: {entry.title}.")
    if education_status == "met":
        strengths.append("Your education appears to meet the stated requirement.")
    if experience_status == "met":
        strengths.append(experience_detail)

    gaps: list[str] = []
    if missing_required:
        gaps.append(f"Required skill(s) not found in provided profile/resume: {_shown(missing_required)}.")
    if missing_preferred:
        gaps.append(f"Preferred skill(s) not found in provided profile/resume: {_shown(missing_preferred)}.")
    if missing_other:
        gaps.append(f"Technologies in the job not found in provided profile/resume: {_shown(missing_other)}.")
    if education_status in ("partial", "not_found"):
        gaps.append(f"Education: {education_detail}")
    if experience_status in ("partial", "not_found"):
        gaps.append(f"Experience: {experience_detail}")

    if gaps:
        notes.append(
            "“Not found” only means a term isn't in your saved profile or analyzed resume. It doesn't prove "
            "you haven't used it. If you have, add it to your profile."
        )
    if resume is None:
        notes.append("No analyzed resume was available, so only your profile skills were compared.")
    if education_status == "unknown" and education_detail:
        notes.append(f"Education wasn't scored: {education_detail}")
    if experience_status == "unknown" and experience_detail:
        notes.append(f"Experience wasn't scored: {experience_detail}")

    return CandidateJobMatch(
        available=True,
        score=score,
        score_label=score_label(score) if score is not None else "",
        matching_skills=matching_skills,
        matching_required_skills=matched_required,
        matching_preferred_skills=matched_preferred,
        missing_required_skills=missing_required,
        missing_preferred_skills=missing_preferred,
        matching_technologies=matching_technologies,
        missing_technologies=missing_other,
        relevant_projects=projects,
        relevant_experience=experience,
        relevant_certifications=certifications,
        education_match=education_status,
        education_detail=education_detail,
        experience_match=experience_status,
        experience_detail=experience_detail,
        components=components,
        strengths=strengths,
        gaps=gaps,
        notes=notes,
    )
