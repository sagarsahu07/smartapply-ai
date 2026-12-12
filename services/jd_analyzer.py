"""Job description text -> JobDescriptionAnalysis.

1. A rule-based analyzer always runs (no API key, no network, deterministic).
2. If Groq is configured, one AI call extracts structured data.
3. Every AI value is checked against the original text and removed if it can't
   be found there ("grounding"), so nothing can be invented.
4. If the AI is unavailable or returns nothing usable, the rule-based result is used.

No Streamlit, no storage. The job description is never logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.config import get_settings
from core.errors import SmartApplyError
from core.jd_models import JobDescriptionAnalysis
from core.logging_setup import get_logger
from services.resume_parser import _Grounder as Grounder  # reuse the Phase 4 grounding checks

logger = get_logger("jd-analyzer")

_LIMITS = {
    "required_skills": 30,
    "preferred_skills": 30,
    "technical_skills": 30,
    "tools_and_technologies": 30,
    "responsibilities": 12,
    "experience_requirements": 6,
    "education_requirements": 6,
    "certifications": 8,
    "soft_skills": 10,
    "keywords": 20,
    "other_requirements": 8,
}
_TERM_LISTS = (
    "required_skills",
    "preferred_skills",
    "technical_skills",
    "tools_and_technologies",
    "certifications",
    "soft_skills",
    "keywords",
)
_SENTENCE_LISTS = (
    "responsibilities",
    "experience_requirements",
    "education_requirements",
    "other_requirements",
)


@dataclass
class AnalyzeOutcome:
    data: JobDescriptionAnalysis
    method: str  # "ai" or "rule-based"
    warnings: list[str] = field(default_factory=list)


# =========================================================================
# Helpers
# =========================================================================


def _dedupe_limit(items: list[str], limit: int, max_len: int = 220) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = " ".join(str(item).split())
        key = text.lower()
        if not text or len(text) > max_len or key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _tidy(data: JobDescriptionAnalysis) -> JobDescriptionAnalysis:
    for name, limit in _LIMITS.items():
        max_len = 80 if name in _TERM_LISTS else 220
        setattr(data, name, _dedupe_limit(getattr(data, name), limit, max_len))
    for name in ("job_title", "company", "location", "employment_type"):
        setattr(data, name, " ".join(getattr(data, name).split())[:120])
    data.summary = " ".join(data.summary.split())[:500]
    return data


# =========================================================================
# Grounding: remove anything the AI returned that is not in the job description
# =========================================================================


def _summary_ok(g: Grounder, value: str) -> bool:
    words = re.findall(r"[a-z0-9+#]+", value.lower())
    if not words or not g.numbers_ok(value):
        return False
    return sum(word in g.words for word in words) / len(words) >= 0.65


def _ground(data: JobDescriptionAnalysis, text: str) -> tuple[JobDescriptionAnalysis, int]:
    g = Grounder(text)

    data.job_title = g.field(data.job_title, g.exact)
    data.company = g.field(data.company, g.exact)
    data.location = g.field(data.location, g.exact)
    data.employment_type = g.field(data.employment_type, g.exact)
    data.summary = g.field(data.summary, lambda value: _summary_ok(g, value))

    for name in _TERM_LISTS:
        setattr(data, name, [item for item in getattr(data, name) if g.keep(g.exact(item))])
    for name in _SENTENCE_LISTS:
        setattr(data, name, [item for item in getattr(data, name) if g.keep(g.mostly(item))])
    return data, g.dropped


# =========================================================================
# Rule-based analyzer
# =========================================================================

_TECH_TERMS = (
    "machine learning", "deep learning", "natural language processing", "nlp", "computer vision",
    "data analysis", "data analytics", "data science", "data structures", "algorithms", "statistics",
    "generative ai", "llm", "llms", "large language models", "prompt engineering", "rag",
    "reinforcement learning", "neural networks", "feature engineering", "time series",
    "object-oriented programming", "oop", "rest api", "rest apis", "restful api", "microservices",
    "web development", "data visualization", "etl", "ci/cd", "mlops", "devops",
    "python", "java", "javascript", "typescript", "c++", "c#", "golang", "rust", "kotlin", "swift",
    "php", "ruby", "scala", "sql", "html", "css", "react", "angular", "vue", "next.js", "node.js",
    "django", "flask", "fastapi", "spring boot", ".net", "laravel", "tensorflow", "pytorch", "keras",
    "scikit-learn", "sklearn", "pandas", "numpy", "scipy", "matplotlib", "seaborn", "opencv",
    "hugging face", "transformers", "langchain", "langgraph", "openai", "streamlit", "pyspark",
    "matlab", "graphql", "tailwind", "bootstrap",
)
_TOOL_TERMS = (
    "aws", "azure", "gcp", "google cloud", "docker", "kubernetes", "terraform", "jenkins", "git",
    "github", "gitlab", "linux", "bash", "jira", "postman", "figma", "selenium", "pytest",
    "mysql", "postgresql", "mongodb", "sqlite", "redis", "oracle", "nosql", "firebase", "supabase",
    "apache spark", "hadoop", "kafka", "airflow", "dbt", "snowflake", "bigquery", "tableau",
    "power bi", "advanced excel", "ms excel", "microsoft excel", "looker",
)
_SOFT_TERMS = (
    "communication", "teamwork", "team player", "collaboration", "problem solving", "problem-solving",
    "leadership", "adaptability", "time management", "critical thinking", "analytical",
    "creativity", "attention to detail", "self-motivated", "ownership", "willingness to learn",
    "quick learner", "interpersonal",
)


def _term_regex(terms: tuple[str, ...]) -> re.Pattern[str]:
    ordered = sorted(set(terms), key=len, reverse=True)
    body = "|".join(re.escape(term) for term in ordered)
    return re.compile(rf"(?<![A-Za-z0-9+#])(?:{body})(?![A-Za-z0-9+#])", re.IGNORECASE)


_TECH_RE = _term_regex(_TECH_TERMS)
_TOOL_RE = _term_regex(_TOOL_TERMS)
_HARD_RE = _term_regex(_TECH_TERMS + _TOOL_TERMS)
_SOFT_RE = _term_regex(_SOFT_TERMS)

_BULLET_RE = re.compile(r"^\s*(?:[•●▪■◦○‣∙·➢➤►*\-–—>]+|\d{1,2}[.)])\s+")

_HEADING_PATTERNS = (
    (
        "preferred",
        r"preferred(?: qualifications| skills| requirements)?|nice[- ]to[- ]haves?|good to haves?|"
        r"bonus(?: points)?|desired(?: skills| qualifications)?|added advantage|plus points?|"
        r"what(?:'s| is) a plus",
    ),
    (
        "responsibilities",
        r"(?:key |main |core |job )?responsibilities|what you(?:'ll| will) (?:do|be doing)|your role|"
        r"role (?:and|&) responsibilities|duties|day[- ]to[- ]day|the role",
    ),
    (
        "required",
        r"(?:minimum |basic |required |key |mandatory )?(?:requirements?|qualifications?)|required|"
        r"required skills|skills required|skills needed|must[- ]haves?|what you(?:'ll| will) need|"
        r"what we(?:'re| are) looking for|who you are|eligibility(?: criteria)?|mandatory skills",
    ),
)
_HEADING_RES = [(name, re.compile(rf"(?:{pattern})", re.IGNORECASE)) for name, pattern in _HEADING_PATTERNS]

_EXP_RE = re.compile(
    r"\b\d+\s*\+?\s*(?:(?:-|–|to)\s*\d+\s*)?(?:years?|yrs?)\b|\bfreshers?\b|\bentry[- ]level\b|"
    r"\bno (?:prior )?experience\b|\binternship experience\b|\brecent graduates?\b",
    re.IGNORECASE,
)
_EDU_RE = re.compile(
    r"\b(?:bachelor'?s?|master'?s?|b\.?\s?tech|m\.?\s?tech|bca|mca|b\.?\s?sc|m\.?\s?sc|mba|ph\.?d|"
    r"diploma|degree|graduate|graduation)\b",
    re.IGNORECASE,
)
_EMPLOYMENT_RE = re.compile(
    r"\b(full[- ]time|part[- ]time|internship|contract|freelance|temporary|remote|hybrid|on-?site)\b",
    re.IGNORECASE,
)


def _heading(line: str) -> tuple[str, str] | None:
    stripped = _BULLET_RE.sub("", line).strip().replace("’", "'")
    head, separator, rest = stripped.partition(":")
    head = head.strip(" *#_-–—\t")
    if not head or len(head) > 50 or (not separator and len(stripped) > 50):
        return None
    for name, pattern in _HEADING_RES:
        if pattern.fullmatch(head):
            return name, rest.strip()
    return None


def _is_other_heading(line: str) -> bool:
    text = line.strip()
    if _BULLET_RE.match(text):
        return False
    words = text.rstrip(":").split()
    return (text.endswith(":") and len(text) <= 50 and len(words) <= 6) or (
        text.isupper() and len(text) <= 40 and 1 <= len(words) <= 5
    )


def _find_terms(pattern: re.Pattern[str], text: str) -> list[str]:
    """Matched terms in their original casing, de-duplicated, in order."""
    seen: set[str] = set()
    found: list[str] = []
    for match in pattern.finditer(text):
        term = match.group(0)
        if term.lower() not in seen:
            seen.add(term.lower())
            found.append(term)
    return found


def _label_value(text: str, labels: str) -> str:
    match = re.search(rf"^\s*(?:{labels})\s*[:\-–]\s*(.+?)\s*$", text, re.IGNORECASE | re.MULTILINE)
    return match.group(1).strip() if match else ""


def _guess_title(text: str, nonblank: list[str]) -> str:
    labelled = _label_value(text, r"job\s+title|position|role")
    if labelled:
        return labelled
    first = nonblank[0] if nonblank else ""
    words = first.split()
    if (
        first
        and len(first) <= 80
        and len(words) <= 10
        and not first.endswith((".", ":"))
        and "@" not in first
        and "http" not in first.lower()
        and not _heading(first)
        and first.lower() not in {"about us", "job description", "about the role", "overview"}
    ):
        return first
    return ""


def analyze_rule_based(text: str) -> JobDescriptionAnalysis:
    """Deterministic analysis. Everything returned comes straight from the text."""
    nonblank = [line.strip() for line in text.split("\n") if line.strip()]

    sections: dict[str, list[str]] = {"required": [], "preferred": [], "responsibilities": []}
    current: str | None = None
    for line in nonblank:
        hit = _heading(line)
        if hit:
            current, rest = hit
            if rest:
                sections[current].append(rest)
            continue
        if _is_other_heading(line):
            current = None
            continue
        if current:
            sections[current].append(_BULLET_RE.sub("", line).strip())

    required = _find_terms(_HARD_RE, "\n".join(sections["required"]))
    required_keys = {item.lower() for item in required}
    preferred = [
        item
        for item in _find_terms(_HARD_RE, "\n".join(sections["preferred"]))
        if item.lower() not in required_keys
    ]
    technical = _find_terms(_TECH_RE, text)
    tools = _find_terms(_TOOL_RE, text)

    responsibilities = [
        line for line in sections["responsibilities"] if 8 <= len(line) <= 220
    ]
    experience = [_BULLET_RE.sub("", line).strip() for line in nonblank if _EXP_RE.search(line)]
    education = [_BULLET_RE.sub("", line).strip() for line in nonblank if _EDU_RE.search(line) and len(line) <= 220]
    certifications = [
        _BULLET_RE.sub("", line).strip() for line in nonblank if "certif" in line.lower() and len(line) <= 160
    ]

    employment: list[str] = []
    for match in _EMPLOYMENT_RE.finditer(text):
        label = match.group(1).capitalize()
        if label not in employment:
            employment.append(label)

    analysis = JobDescriptionAnalysis(
        job_title=_guess_title(text, nonblank),
        company=_label_value(text, r"company|organi[sz]ation"),
        required_skills=required,
        preferred_skills=preferred,
        technical_skills=technical,
        tools_and_technologies=tools,
        responsibilities=responsibilities,
        experience_requirements=experience,
        education_requirements=education,
        certifications=certifications,
        soft_skills=_find_terms(_SOFT_RE, text),
        keywords=technical + tools,
        location=_label_value(text, r"location|work location|job location"),
        employment_type=", ".join(employment[:3]),
    )
    return _tidy(analysis)


# =========================================================================
# Public entry point
# =========================================================================


def analyze_text(text: str, use_ai: bool = True) -> AnalyzeOutcome:
    """Analyze a job description. Never raises for AI problems; falls back to rules."""
    warnings: list[str] = []

    if use_ai and get_settings().groq_configured:
        try:
            from core.chains.job import MAX_JD_LLM_CHARS, extract_job_json  # lazy: keeps UI fast

            raw = extract_job_json(text)
            ai_data, dropped = _ground(JobDescriptionAnalysis.from_dict(raw), text)
            ai_data = _tidy(ai_data)
            if dropped:
                warnings.append(
                    f"{dropped} item(s) suggested by the AI were not found in the job description "
                    "and were removed."
                )
            if len(text) > MAX_JD_LLM_CHARS:
                warnings.append("The job description is long, so the AI analyzed only the first part of it.")
            if ai_data.has_requirements():
                return AnalyzeOutcome(ai_data, "ai", warnings)
            warnings.append("The AI didn't return usable requirements, so the basic analyzer was used.")
        except SmartApplyError as exc:
            logger.warning("AI job analysis unavailable; using rule-based analyzer")
            warnings.append(f"AI analysis wasn't available ({exc.user_message.rstrip('.')}).")
    elif use_ai:
        warnings.append("No Groq API key is configured, so the basic analyzer was used.")

    warnings.append(
        "Analyzed with the basic analyzer. It finds known technologies and clearly labelled sections, "
        "so results may be less complete. Use “Re-analyze” once AI is available."
    )
    return AnalyzeOutcome(analyze_rule_based(text), "rule-based", warnings)
