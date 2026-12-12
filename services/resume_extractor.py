"""PDF -> clean text. No parsing or AI here.

Handles multi-page, encrypted, corrupted and scanned (image-only) PDFs with
friendly errors. Extracted text is never logged.

Phase 15 limits: a PDF with more than MAX_ACCEPTED_PAGES pages is rejected before any page
content is read, and text collection stops as soon as enough text has been gathered, so an
unusually large file can't use unbounded time or memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from core.errors import ResumeFileError
from core.logging_setup import get_logger

logger = get_logger("extract")

MAX_PAGES = 15  # pages whose text is read
MAX_ACCEPTED_PAGES = 60  # a "resume" with more pages than this is rejected
MIN_TEXT_CHARS = 50
MAX_TEXT_CHARS = 60_000

_BULLET_GLYPHS = "●▪■◦○‣∙➢➤►✓✔▶\uf0b7\uf0a7\uf076\uf0d8"
_INVISIBLE = ("\u200b", "\u200c", "\u200d", "\ufeff", "\u00ad")
_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class ExtractionResult:
    text: str
    page_count: int
    pages_with_text: int
    truncated: bool


def _clean_text(raw: str) -> str:
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    for old, new in _LIGATURES.items():
        text = text.replace(old, new)
    for char in _INVISIBLE:
        text = text.replace(char, "")
    for glyph in _BULLET_GLYPHS:
        text = text.replace(glyph, "•")
    text = _CONTROL_RE.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def extract_resume_text(path: Path) -> ExtractionResult:
    """Read every page (up to MAX_PAGES) and return cleaned text.

    Raises ResumeFileError with a user-friendly message on any problem.
    """
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ResumeFileError(
            "PDF support isn't installed. Run: pip install -r requirements.txt"
        ) from None

    if not path.is_file():
        raise ResumeFileError("The stored resume file is missing. Please upload your resume again.")

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:  # noqa: BLE001 - treat any failure as "can't unlock"
                unlocked = 0
            if not unlocked:
                raise ResumeFileError(
                    "This PDF is password-protected or encrypted. "
                    "Please upload an unprotected copy of your resume."
                )
        page_count = len(reader.pages)
        if page_count > MAX_ACCEPTED_PAGES:
            raise ResumeFileError(
                f"This PDF has {page_count} pages, which is too many for a resume. "
                "Please upload your resume only (usually 1-3 pages)."
            )
        pages: list[str] = []
        collected = 0
        for index in range(min(page_count, MAX_PAGES)):
            try:
                page_text = reader.pages[index].extract_text() or ""
            except Exception:  # noqa: BLE001 - one bad page shouldn't fail the whole file
                page_text = ""
            pages.append(page_text)
            collected += len(page_text)
            if collected > MAX_TEXT_CHARS * 2:  # plenty; stop reading more pages
                break
    except ResumeFileError:
        raise
    except Exception as exc:  # noqa: BLE001 - corrupted/unsupported PDF
        logger.error("PDF read failed: %s", type(exc).__name__)
        raise ResumeFileError(
            "We couldn't read this PDF. It may be corrupted. "
            "Try exporting it again and uploading the new file."
        ) from None

    pages_with_text = sum(1 for page in pages if len(page.strip()) > 20)
    text = _clean_text("\n\n".join(pages))

    if len(re.sub(r"\s", "", text)) < MIN_TEXT_CHARS:
        raise ResumeFileError(
            "We couldn't find readable text in this PDF. It may be a scan or an image. "
            "Please upload a text-based PDF (for example, exported from Word or Google Docs)."
        )

    truncated = len(text) > MAX_TEXT_CHARS
    if truncated:
        text = text[:MAX_TEXT_CHARS]

    logger.info("Extracted resume text: %d pages, %d characters", page_count, len(text))
    return ExtractionResult(
        text=text,
        page_count=page_count,
        pages_with_text=pages_with_text,
        truncated=truncated,
    )
