"""Resume text -> ResumeData.

1. A rule-based parser always runs (no API key, no network, deterministic).
2. If Groq is configured, one AI call refines the result.
3. Every AI value is checked against the original text and removed if it
   can't be found there ("grounding"), so nothing can be invented.
4. If the AI is unavailable or malformed, the rule-based result is used.

No Streamlit, no storage. Resume text is never logged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.config import get_settings
from core.errors import SmartApplyError
from core.logging_setup import get_logger
from core.models import (
    EducationEntry,
    ResumeCertification,
    ResumeData,
    ResumeExperience,
    ResumePersonalInfo,
    ResumeProject,
)

logger = get_logger("parser")

PARSER_VERSION = "1.0"


@dataclass
class ParseOutcome:
    data: ResumeData
    method: str  # "ai" or "rule-based"
    warnings: list[str] = field(default_factory=list)


# =========================================================================
# Shared regexes and small helpers
# =========================================================================

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_LINKEDIN_RE = re.compile(
    r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/(?:in|pub)/[A-Za-z0-9\-_%]+/?", re.IGNORECASE
)
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9\-]+", re.IGNORECASE)
_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?[A-Za-z0-9][A-Za-z0-9\-]*(?:\.[A-Za-z0-9\-]+)*"
    r"\.(?:com|dev|io|me|in|net|org|app|tech|ai|co|xyz|site|online|page|codes)\b(?:/[^\s,;|]*)?",
    re.IGNORECASE,
)
_ANY_URL_RE = re.compile(r"https?://[^\s,;|)]+", re.IGNORECASE)
_NON_PORTFOLIO = (
    "linkedin", "github", "gitlab", "gmail", "yahoo", "outlook", "hotmail", "leetcode",
    "kaggle", "hackerrank", "codeforces", "medium.com", "twitter", "x.com", "instagram", "facebook",
)
_PHONE_CAND_RE = re.compile(r"\+?\(?\d[\d ().\-]{8,16}\d")

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = rf"(?:{_MONTH}\s*'?\d{{2,4}}|\d{{1,2}}/\d{{2,4}}|(?:19|20)\d{{2}})"
_DATE_RANGE_RE = re.compile(
    rf"{_DATE}\s*(?:-|–|—|to)\s*(?:{_DATE}|present|current|ongoing|now)", re.IGNORECASE
)
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_PRESENT_RE = re.compile(r"present|current|ongoing|now", re.IGNORECASE)

_BULLET_RE = re.compile(r"^\s*(?:[•●▪■◦○‣∙·➢➤►]\s*|[*\-–—>]\s+|\d{1,2}[.)]\s+)")
_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 &/+\-]{1,38}):\s*(.*)$")
_TECH_LABEL_RE = re.compile(
    r"^(?:tech(?:nologies|nology)?(?:\s*stack)?|tools(?:\s*(?:and|&)\s*technologies)?|stack|"
    r"built\s+with|libraries|frameworks)\s*[:\-]\s*(.+)$",
    re.IGNORECASE,
)

_SCORE_RE = re.compile(
    r"(?:CGPA|GPA|SGPA|CPI)\s*[:\-]?\s*\d{1,2}(?:\.\d{1,2})?(?:\s*/\s*\d{1,2})?"
    r"|\d{1,2}(?:\.\d{1,2})?\s*/\s*(?:10|4)(?:\.0)?\s*(?:CGPA|GPA)?"
    r"|\b\d{2,3}(?:\.\d{1,2})?\s*%",
    re.IGNORECASE,
)
_DEGREE_ABBR_RE = re.compile(
    r"\b(?:B\.?\s?Tech|M\.?\s?Tech|B\.E\.?|M\.E\.?|BE|B\.A\.?|M\.A\.?|B\.S\.?|M\.S\.?|B\.?\s?Sc|M\.?\s?Sc|"
    r"B\.?\s?Com|M\.?\s?Com|BCA|MCA|BBA|MBA|Ph\.?\s?D)(?![A-Za-z])"
)
_DEGREE_WORDS_RE = re.compile(
    r"\b(?:bachelor|master|doctorate|diploma|associate degree|higher secondary|senior secondary|"
    r"secondary school|intermediate|hsc|ssc|cbse|icse|class\s*(?:x|xii|10|12)|12th|10th|"
    r"high school|undergraduate|postgraduate)\b",
    re.IGNORECASE,
)
_INSTITUTION_RE = re.compile(
    r"\b(?:university|institute|college|school|academy|polytechnic|vidyalaya|vidyapeeth|"
    r"iit|nit|iiit|bits)\b",
    re.IGNORECASE,
)


def _is_bullet(line: str) -> bool:
    return bool(_BULLET_RE.match(line))


def _strip_bullet(line: str) -> str:
    return _BULLET_RE.sub("", line, count=1).strip()


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip())
    return result


def _split_items(text: str) -> list[str]:
    """Split on , ; | • · but not inside brackets, e.g. 'Python (Pandas, NumPy), SQL'."""
    items: list[str] = []
    buffer: list[str] = []
    depth = 0
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        if depth == 0 and char in ",;|•·":
            items.append("".join(buffer))
            buffer = []
        else:
            buffer.append(char)
    items.append("".join(buffer))
    cleaned = [item.strip(" \t-–—•*").rstrip(".").strip() for item in items]
    return [item for item in cleaned if item]


# =========================================================================
# Rule-based parsing
# =========================================================================

_HEADINGS: dict[str, tuple[str, ...]] = {
    "summary": (
        "summary", "professional summary", "career summary", "executive summary", "objective",
        "career objective", "professional objective", "profile", "professional profile",
        "about me", "about",
    ),
    "education": (
        "education", "educational qualifications", "education qualification", "academic background",
        "academic qualifications", "academics", "educational background",
    ),
    "technical_skills": (
        "technical skills", "technical skill", "technical proficiency", "technical expertise",
        "technologies", "tech stack", "tools and technologies", "technical competencies",
    ),
    "soft_skills": ("soft skills", "interpersonal skills"),
    "skills": (
        "skills", "key skills", "core skills", "core competencies", "skills and tools",
        "skills summary", "skills and abilities", "areas of expertise",
    ),
    "experience": (
        "experience", "work experience", "professional experience", "employment history",
        "employment", "work history", "relevant experience", "industry experience",
    ),
    "internships": ("internships", "internship", "internship experience", "internship experiences"),
    "projects": (
        "projects", "academic projects", "personal projects", "key projects", "selected projects",
        "project work", "technical projects", "major projects",
    ),
    "certifications": (
        "certifications", "certification", "certificates", "licenses and certifications",
        "certifications and courses", "courses", "courses and certifications",
        "training and certifications", "training",
    ),
    "achievements": (
        "achievements", "awards", "honors", "honours", "awards and achievements",
        "accomplishments", "awards and honors", "achievements and awards",
    ),
    "publications": ("publications", "research publications", "research papers", "papers"),
    "languages": ("languages", "language proficiency", "languages known"),
}
_OTHER_HEADINGS = (
    "extracurricular activities", "extracurriculars", "co curricular activities", "interests",
    "hobbies", "hobbies and interests", "volunteering", "volunteer experience", "volunteer work",
    "leadership", "positions of responsibility", "activities", "references", "declaration",
    "additional information", "coursework", "relevant coursework",
)


def _normalize_heading(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9 ]", " ", text.lower().replace("&", " and "))
    parts = cleaned.split()
    if len(parts) >= 4 and all(len(part) == 1 for part in parts):  # "E D U C A T I O N"
        return "".join(parts)
    return " ".join(parts)


_HEADING_LOOKUP = {_normalize_heading(h): key for key, names in _HEADINGS.items() for h in names}
_OTHER_LOOKUP = {_normalize_heading(h) for h in _OTHER_HEADINGS}


def _detect_heading(line: str) -> tuple[str, str] | None:
    stripped = line.strip().rstrip(":").strip()
    if not stripped or len(stripped) > 45 or len(stripped.split()) > 5 or _is_bullet(stripped):
        return None
    norm = _normalize_heading(stripped)
    key = _HEADING_LOOKUP.get(norm)
    if key:
        return key, stripped
    if norm in _OTHER_LOOKUP:
        return "other", (stripped.title() if stripped.isupper() else stripped)
    return None


def _split_sections(
    lines: list[str],
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
    header: list[str] = []
    sections: dict[str, list[str]] = {}
    others: dict[str, list[str]] = {}
    current_key: str | None = None
    current_title = ""

    for raw in lines:
        line = raw.strip()
        hit = _detect_heading(line) if line else None
        if hit:
            current_key, current_title = hit
            if current_key == "other":
                others.setdefault(current_title, [])
            else:
                sections.setdefault(current_key, [])
            continue
        if current_key is None:
            header.append(line)
        elif current_key == "other":
            others[current_title].append(line)
        else:
            sections[current_key].append(line)
    return header, sections, others


# ----------------------------------------------------------------- contacts


def _normalize_link(url: str) -> str:
    url = url.strip().rstrip(".,;)]/")
    if url and "://" not in url:
        url = f"https://{url}"
    return url


def _find_phone(head: str) -> str:
    for match in _PHONE_CAND_RE.finditer(head):
        candidate = match.group(0).strip()
        digits = re.sub(r"\D", "", candidate)
        if 10 <= len(digits) <= 13 and not _DATE_RANGE_RE.search(candidate):
            return candidate
    return ""


def _find_portfolio(head: str) -> str:
    cleaned = _EMAIL_RE.sub(" ", head)
    for match in _URL_RE.finditer(cleaned):
        url = match.group(0).rstrip(".,;)")
        host = re.sub(r"^https?://(www\.)?", "", url, flags=re.IGNORECASE).split("/")[0].lower()
        if any(bad in host for bad in _NON_PORTFOLIO):
            continue
        return _normalize_link(url)
    return ""


def _guess_name(nonblank: list[str]) -> str:
    for line in nonblank[:6]:
        if _EMAIL_RE.search(line) or re.search(r"\d", line) or "http" in line.lower():
            continue
        if _detect_heading(line):
            continue
        words = line.replace(",", " ").split()
        if 2 <= len(words) <= 4 and all(re.fullmatch(r"[A-Za-z][A-Za-z.'\-]*", w) for w in words):
            name = " ".join(words)
            return name.title() if name.isupper() else name
    return ""


def _extract_contacts(text: str, nonblank: list[str]) -> ResumePersonalInfo:
    head = "\n".join(nonblank[:15])
    info = ResumePersonalInfo()
    email = _EMAIL_RE.search(head) or _EMAIL_RE.search(text)
    info.email = email.group(0) if email else ""
    info.phone = _find_phone(head)
    linkedin = _LINKEDIN_RE.search(text)
    info.linkedin = _normalize_link(linkedin.group(0)) if linkedin else ""
    github = _GITHUB_RE.search(text)
    info.github = _normalize_link(github.group(0)) if github else ""
    info.portfolio = _find_portfolio(head)
    info.full_name = _guess_name(nonblank)
    return info


# ------------------------------------------------------------------- skills


def _parse_skill_lines(lines: list[str], default: str) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {"skills": [], "technical_skills": [], "soft_skills": []}
    bucket = default
    for raw in lines:
        line = _strip_bullet(raw.strip())
        if not line:
            continue
        text = line
        match = _LABEL_RE.match(line)
        if match:
            label, text = match.group(1), match.group(2)
            bucket = "soft_skills" if "soft" in label.lower() else default
        for item in _split_items(text):
            if len(item) <= 50 and len(item.split()) <= 6:
                buckets[bucket].append(item)
    return buckets


# ---------------------------------------------------------------- education


def _is_degree(text: str) -> bool:
    return bool(_DEGREE_ABBR_RE.search(text) or _DEGREE_WORDS_RE.search(text))


def _split_degree(part: str) -> tuple[str, str]:
    """'B.Tech in Computer Science' -> ('B.Tech', 'Computer Science')."""
    match = re.match(r"^(.*?)\s+(?:in|specializing in|majoring in)\s+(.+)$", part, re.IGNORECASE)
    if match:
        field_name = re.split(r"\s+(?:from|at)\s+", match.group(2), maxsplit=1, flags=re.IGNORECASE)[0]
        return match.group(1).strip(), field_name.strip(" ()")
    match = re.match(r"^(.*?)\s*\(([A-Za-z &,\-]{3,50})\)\s*$", part)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return part.strip(), ""


def _graduation_from_range(rng: str, whole_line: str) -> str:
    if _PRESENT_RE.search(rng):
        return "Ongoing"
    years = _YEAR_RE.findall(rng)
    if not years:
        return ""
    return f"{years[-1]} (Expected)" if "expected" in whole_line.lower() else years[-1]


def _fill_education(entry: EducationEntry, line: str) -> None:
    text = line
    score = _SCORE_RE.search(text)
    if score and not entry.score:
        entry.score = score.group(0).strip()
        text = f"{text[: score.start()]} {text[score.end():]}"

    if not entry.graduation:
        date_range = _DATE_RANGE_RE.search(text)
        if date_range:
            entry.graduation = _graduation_from_range(date_range.group(0), line)
            text = f"{text[: date_range.start()]} {text[date_range.end():]}"
        else:
            years = list(_YEAR_RE.finditer(text))
            if years:
                last = years[-1]
                entry.graduation = last.group(0) + (" (Expected)" if "expected" in line.lower() else "")
                text = f"{text[: last.start()]} {text[last.end():]}"

    text = re.sub(r"\(\s*\)|\bexpected\b", "", text, flags=re.IGNORECASE).strip(" |,-–—•:()")
    if not text:
        return

    parts = [p.strip() for p in re.split(r"\s*\|\s*|\s+[–—\-]\s+", text) if p.strip()]
    if len(parts) == 1 and _is_degree(text) and _INSTITUTION_RE.search(text):
        parts = [p.strip() for p in text.split(",") if p.strip()] or parts
    for part in parts:
        if _is_degree(part) and not entry.degree:
            entry.degree, field_name = _split_degree(part)
            entry.field_of_study = entry.field_of_study or field_name
        elif _INSTITUTION_RE.search(part) and not entry.institution:
            entry.institution = part


def _parse_education(lines: list[str]) -> list[EducationEntry]:
    entries: list[EducationEntry] = []
    current = EducationEntry()

    for raw in lines:
        line = _strip_bullet(raw.strip())
        if not line:
            continue
        has_degree = _is_degree(line)
        has_institution = bool(_INSTITUTION_RE.search(line))
        if (has_degree and current.degree) or (has_institution and current.institution):
            if not current.is_blank():
                entries.append(current)
            current = EducationEntry()
        _fill_education(current, line)

    if not current.is_blank():
        entries.append(current)
    return entries


# ------------------------------------------------- experience / projects


def _looks_like_header(line: str) -> bool:
    if line[0].islower() or line.endswith((".", ",", ";")):
        return False
    words = len(line.split())
    has_separator = any(sep in line for sep in ("|", " – ", " — ", " - ", " at "))
    return words <= 10 and (has_separator or words <= 6)


def _split_entries(lines: list[str]) -> list[tuple[list[str], list[str]]]:
    """Group lines into entries of (header_lines, bullet_lines)."""
    entries: list[tuple[list[str], list[str]]] = []
    header: list[str] = []
    bullets: list[str] = []
    after_blank = False

    def flush() -> None:
        nonlocal header, bullets
        if header or bullets:
            entries.append((header, bullets))
        header, bullets = [], []

    for raw in lines:
        line = raw.strip()
        if not line:
            after_blank = True
            continue
        if _is_bullet(line):
            bullets.append(_strip_bullet(line))
            after_blank = False
            continue
        if bullets:
            if after_blank or _DATE_RANGE_RE.search(line) or _looks_like_header(line):
                flush()
                header.append(line)
            else:
                bullets[-1] += f" {line}"  # wrapped bullet text
        elif header and after_blank:
            flush()
            header.append(line)
        else:
            header.append(line)
        after_blank = False
    flush()
    return entries


def _build_experience(header: list[str], bullets: list[str]) -> ResumeExperience:
    duration = ""
    cleaned: list[str] = []
    for line in header:
        match = _DATE_RANGE_RE.search(line)
        if match and not duration:
            duration = match.group(0).strip()
            line = f"{line[: match.start()]} {line[match.end():]}".strip(" |,-–—•")
        if line:
            cleaned.append(line)

    title = cleaned[0] if cleaned else ""
    organization = cleaned[1] if len(cleaned) > 1 else ""
    if title and not organization:
        parts = re.split(r"\s*\|\s*|\s+[–—]\s+|\s+at\s+", title, maxsplit=1)
        if len(parts) == 2:
            title, organization = parts[0].strip(), parts[1].strip()
    extra = cleaned[2:]
    return ResumeExperience(
        title=title,
        organization=organization,
        duration=duration,
        highlights=extra + bullets,
    )


def _build_project(header: list[str], bullets: list[str]) -> ResumeProject:
    project = ResumeProject()
    everything = " ".join(header + bullets)
    link = _ANY_URL_RE.search(everything)
    project.link = link.group(0).rstrip(".,;)") if link else ""

    first = _DATE_RANGE_RE.sub("", header[0]).strip() if header else ""
    name = first
    split = re.match(r"^(.*?)\s*[|–—]\s*(.+)$", first)
    if split:
        name = split.group(1)
        project.technologies = _split_items(split.group(2))
    project.name = name.strip(" |-–—•")

    description: list[str] = []
    for line in header[1:]:
        label = _TECH_LABEL_RE.match(line)
        if label:
            project.technologies += _split_items(label.group(1))
        else:
            description.append(line)
    project.description = " ".join(description).strip()

    for bullet in bullets:
        label = _TECH_LABEL_RE.match(bullet)
        if label:
            project.technologies += _split_items(label.group(1))
        else:
            project.highlights.append(bullet)
    project.technologies = _dedupe(project.technologies)
    return project


def _parse_certifications(lines: list[str]) -> list[ResumeCertification]:
    items: list[ResumeCertification] = []
    for raw in lines:
        line = _strip_bullet(raw.strip())
        if len(line) < 3:
            continue
        cert = ResumeCertification()
        year = _YEAR_RE.search(line)
        if year:
            cert.date = year.group(0)
            line = re.sub(r"\(\s*\)", "", f"{line[: year.start()]} {line[year.end():]}")
        line = line.strip(" |,-–—•:()")
        parts = re.split(r"\s*\|\s*|\s+[–—\-]\s+|\s+by\s+|\s+from\s+", line, maxsplit=1, flags=re.IGNORECASE)
        cert.name = parts[0].strip()
        cert.issuer = parts[1].strip() if len(parts) > 1 else ""
        if cert.name:
            items.append(cert)
    return items


def _bullet_items(lines: list[str]) -> list[str]:
    content = [line.strip() for line in lines if line.strip()]
    any_bullet = any(_is_bullet(line) for line in content)
    items: list[str] = []
    for line in content:
        if _is_bullet(line) or not any_bullet or not items:
            items.append(_strip_bullet(line))
        else:
            items[-1] += f" {line}"
    return [item for item in items if item]


# ----------------------------------------------------------------- assemble


def _keep_unparsed(data: ResumeData, title: str, lines: list[str], parsed_count: int) -> None:
    """If a section had text but nothing could be structured, keep the lines instead of losing them."""
    content = [_strip_bullet(line.strip()) for line in lines if line.strip()]
    if content and not parsed_count:
        data.other_sections[title] = content


def parse_rule_based(text: str) -> ResumeData:
    """Deterministic parsing. Everything returned comes straight from the text."""
    lines = text.split("\n")
    nonblank = [line.strip() for line in lines if line.strip()]
    _, sections, others = _split_sections(lines)

    data = ResumeData(personal_info=_extract_contacts(text, nonblank), raw_text=text)
    data.summary = " ".join(
        _strip_bullet(line.strip()) for line in sections.get("summary", []) if line.strip()
    )

    for key in ("skills", "technical_skills", "soft_skills"):
        for bucket, items in _parse_skill_lines(sections.get(key, []), default=key).items():
            getattr(data, bucket).extend(items)
    data.skills = _dedupe(data.skills)
    data.technical_skills = _dedupe(data.technical_skills)
    data.soft_skills = _dedupe(data.soft_skills)

    education_lines = sections.get("education", [])
    data.education = _parse_education(education_lines)
    _keep_unparsed(data, "Education", education_lines, len(data.education))

    for key, attr, title in (
        ("experience", "experience", "Experience"),
        ("internships", "internships", "Internships"),
    ):
        entry_lines = sections.get(key, [])
        built = [_build_experience(h, b) for h, b in _split_entries(entry_lines)]
        built = [item for item in built if not item.is_blank()]
        setattr(data, attr, built)
        _keep_unparsed(data, title, entry_lines, len(built))

    project_lines = sections.get("projects", [])
    data.projects = [p for p in (_build_project(h, b) for h, b in _split_entries(project_lines)) if p.name]
    _keep_unparsed(data, "Projects", project_lines, len(data.projects))

    cert_lines = sections.get("certifications", [])
    data.certifications = _parse_certifications(cert_lines)

    data.achievements = _bullet_items(sections.get("achievements", []))
    data.publications = _bullet_items(sections.get("publications", []))
    languages: list[str] = []
    for line in sections.get("languages", []):
        languages += _split_items(_strip_bullet(line.strip()))
    data.languages = _dedupe(languages)

    for title, other_lines in others.items():
        content = _bullet_items(other_lines)
        if content:
            data.other_sections[title] = content
    return data


# =========================================================================
# Grounding: remove anything the AI returned that is not in the resume text
# =========================================================================


def _squash(value: str) -> str:
    return re.sub(r"[\W_]+", "", value.lower())


class _Grounder:
    def __init__(self, text: str) -> None:
        self.lower = text.lower()
        self.squashed = _squash(text)
        self.digits = re.sub(r"\D", "", text)
        self.words = set(re.findall(r"[a-z0-9+#]+", self.lower))
        self.dropped = 0

    def exact(self, value: str) -> bool:
        """The value (ignoring punctuation/spacing/case) appears in the text."""
        value = re.sub(r"^https?://(www\.)?", "", value.strip(), flags=re.IGNORECASE)
        squashed = _squash(value)
        if not squashed:
            return False
        if len(squashed) <= 2:  # short items like "R" or "C" need word boundaries
            pattern = rf"(?<![a-z0-9]){re.escape(value.lower())}(?![a-z0-9])"
            return re.search(pattern, self.lower) is not None
        return squashed in self.squashed

    def phone(self, value: str) -> bool:
        digits = re.sub(r"\D", "", value)
        return bool(digits) and digits in self.digits

    def numbers_ok(self, value: str) -> bool:
        return all(number in self.lower for number in re.findall(r"\d+(?:\.\d+)?", value))

    def mostly(self, value: str) -> bool:
        """For sentences: verbatim, or nearly all words (and every number) come from the text."""
        if not self.numbers_ok(value):
            return False
        words = re.findall(r"[a-z0-9+#]+", value.lower())
        if not words:
            return False
        if _squash(value) in self.squashed:
            return True
        return sum(word in self.words for word in words) / len(words) >= 0.85

    def field(self, value: str, check) -> str:
        if value and not check(value):
            self.dropped += 1
            return ""
        return value

    def keep(self, ok: bool) -> bool:
        if not ok:
            self.dropped += 1
        return ok


def _ground(data: ResumeData, text: str) -> tuple[ResumeData, int]:
    g = _Grounder(text)

    info = data.personal_info
    info.full_name = g.field(info.full_name, g.exact)
    info.email = g.field(info.email, g.exact)
    info.phone = g.field(info.phone, g.phone)
    info.linkedin = g.field(info.linkedin, g.exact)
    info.github = g.field(info.github, g.exact)
    info.portfolio = g.field(info.portfolio, g.exact)
    info.location = g.field(info.location, g.exact)

    data.summary = g.field(data.summary, g.mostly)
    data.skills = [s for s in data.skills if g.keep(g.exact(s))]
    data.technical_skills = [s for s in data.technical_skills if g.keep(g.exact(s))]
    data.soft_skills = [s for s in data.soft_skills if g.keep(g.exact(s))]

    education: list[EducationEntry] = []
    for entry in data.education:
        entry.degree = g.field(entry.degree, g.exact)
        entry.institution = g.field(entry.institution, g.exact)
        entry.field_of_study = g.field(entry.field_of_study, g.exact)
        entry.graduation = g.field(entry.graduation, g.numbers_ok)
        entry.score = g.field(entry.score, g.numbers_ok)
        if entry.degree or entry.institution:
            education.append(entry)
        else:
            g.dropped += 1
    data.education = education

    def ground_experience(items: list[ResumeExperience]) -> list[ResumeExperience]:
        kept: list[ResumeExperience] = []
        for item in items:
            item.title = g.field(item.title, g.exact)
            item.organization = g.field(item.organization, g.exact)
            item.location = g.field(item.location, g.exact)
            item.duration = g.field(item.duration, g.numbers_ok)
            item.highlights = [h for h in item.highlights if g.keep(g.mostly(h))]
            if item.title or item.organization:
                kept.append(item)
            else:
                g.dropped += 1
        return kept

    data.experience = ground_experience(data.experience)
    data.internships = ground_experience(data.internships)

    projects: list[ResumeProject] = []
    for project in data.projects:
        if not g.keep(g.exact(project.name)):
            continue
        project.technologies = [t for t in project.technologies if g.keep(g.exact(t))]
        project.description = g.field(project.description, g.mostly)
        project.highlights = [h for h in project.highlights if g.keep(g.mostly(h))]
        project.link = g.field(project.link, g.exact)
        projects.append(project)
    data.projects = projects

    certifications: list[ResumeCertification] = []
    for cert in data.certifications:
        if not g.keep(g.exact(cert.name)):
            continue
        cert.issuer = g.field(cert.issuer, g.exact)
        cert.date = g.field(cert.date, g.numbers_ok)
        certifications.append(cert)
    data.certifications = certifications

    data.achievements = [a for a in data.achievements if g.keep(g.mostly(a))]
    data.publications = [p for p in data.publications if g.keep(g.mostly(p))]
    data.languages = [lang for lang in data.languages if g.keep(g.exact(lang))]

    other: dict[str, list[str]] = {}
    for title, lines in data.other_sections.items():
        kept_lines = [line for line in lines if g.keep(g.mostly(line))]
        if kept_lines:
            other[title] = kept_lines
    data.other_sections = other
    return data, g.dropped


# =========================================================================
# Merge + public entry point
# =========================================================================


def _merge(ai: ResumeData, rule: ResumeData) -> ResumeData:
    a, r = ai.personal_info, rule.personal_info
    info = ResumePersonalInfo(
        full_name=a.full_name or r.full_name,
        email=r.email or a.email,  # regex results are the most reliable for contact details
        phone=r.phone or a.phone,
        linkedin=r.linkedin or a.linkedin,
        github=r.github or a.github,
        portfolio=a.portfolio or r.portfolio,
        location=a.location or r.location,
    )
    return ResumeData(
        personal_info=info,
        summary=ai.summary or rule.summary,
        education=ai.education or rule.education,
        skills=ai.skills or rule.skills,
        technical_skills=ai.technical_skills or rule.technical_skills,
        soft_skills=ai.soft_skills or rule.soft_skills,
        experience=ai.experience or rule.experience,
        internships=ai.internships or rule.internships,
        projects=ai.projects or rule.projects,
        certifications=ai.certifications or rule.certifications,
        achievements=ai.achievements or rule.achievements,
        publications=ai.publications or rule.publications,
        languages=ai.languages or rule.languages,
        other_sections=ai.other_sections or rule.other_sections,
        raw_text=rule.raw_text,
    )


def parse_resume_text(text: str, use_ai: bool = True) -> ParseOutcome:
    """Parse resume text. Never raises for AI problems; falls back to rules."""
    rule_data = parse_rule_based(text)
    warnings: list[str] = []

    if use_ai and get_settings().groq_configured:
        try:
            from core.chains.resume import MAX_LLM_CHARS, extract_resume_json  # lazy: keeps UI fast

            raw = extract_resume_json(text)
            ai_data, dropped = _ground(ResumeData.from_dict(raw), text)
            if dropped:
                warnings.append(
                    f"{dropped} item(s) suggested by the AI were not found in your resume "
                    "and were removed."
                )
            if len(text) > MAX_LLM_CHARS:
                warnings.append("The resume is long, so the AI analyzed only the first part of it.")
            return ParseOutcome(_merge(ai_data, rule_data), "ai", warnings)
        except SmartApplyError as exc:
            logger.warning("AI resume parsing unavailable; using rule-based parser")
            warnings.append(f"AI analysis wasn't available ({exc.user_message.rstrip('.')}).")
    elif use_ai:
        warnings.append(
            "AI analysis isn't set up on this installation (no Groq API key), so your resume was read with the built-in "
            "text reader. Its text is extracted and will still be used to write your emails."
        )

    warnings.append(
        "Titles, dates and project details may be less precise than with AI analysis. "
        "Use “Reprocess resume” once AI analysis is available."
    )
    return ParseOutcome(rule_data, "rule-based", warnings)
