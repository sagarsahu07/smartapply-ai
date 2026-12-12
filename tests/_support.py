"""Test helpers: isolated data folder, stubs for packages that may not be installed, synthetic PDFs.

Imported BEFORE any project module so the real data/ folder and database are never touched.
No network calls and no real email are ever made by the tests.
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="smartapply_test_"))


def _stub_missing_packages() -> None:
    """Only used when the real package isn't installed. The stub LLM always fails (never calls out)."""
    try:
        import langchain_groq  # noqa: F401
        import langchain_core.messages  # noqa: F401
    except ImportError:
        groq = types.ModuleType("langchain_groq")

        class ChatGroq:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def invoke(self, *args, **kwargs):
                raise RuntimeError("tests must not call the real LLM")

        groq.ChatGroq = ChatGroq
        core = types.ModuleType("langchain_core")
        messages = types.ModuleType("langchain_core.messages")

        class _Message:
            def __init__(self, content: str = "") -> None:
                self.content = content

        messages.SystemMessage = type("SystemMessage", (_Message,), {})
        messages.HumanMessage = type("HumanMessage", (_Message,), {})
        sys.modules.update({"langchain_groq": groq, "langchain_core": core, "langchain_core.messages": messages})


def isolate() -> None:
    """Point every data path at a temp folder, clear secrets, and stub missing packages."""
    for name in (
        "GROQ_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_FROM",
        "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "TOKEN_ENCRYPTION_KEY", "EMAIL_PROVIDER",
    ):
        os.environ.pop(name, None)
    _stub_missing_packages()

    import core.config as config

    config.DATA_DIR = TMP / "data"
    config.RESUME_DIR = config.DATA_DIR / "resumes"
    config.DB_PATH = config.DATA_DIR / "smartapply.db"
    config.LOG_DIR = TMP / "logs"
    config.ensure_directories()


def make_pdf(lines: list[str]) -> bytes:
    """A tiny valid text PDF (Helvetica) built by hand, so no PDF library is needed to create it."""

    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content = "BT /F1 11 Tf 50 750 Td 14 TL\n" + "\n".join(f"({esc(line)}) Tj T*" for line in lines) + "\nET"
    stream = content.encode("latin-1")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length " + str(len(stream)).encode() + b">>\nstream\n" + stream + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


RESUME_A = [
    "Jane Doe",
    "jane.doe@example.com | +91 98765 43210",
    "SKILLS",
    "Python, SQL, Pandas, Machine Learning",
    "EDUCATION",
    "B.Tech in Computer Science, Example University (2026)",
    "PROJECTS",
    "Sales Forecaster | Python, Pandas",
    "- Built a forecasting model using Pandas and Python",
]
RESUME_B = [
    "Jane Doe",
    "jane.doe@example.com",
    "SKILLS",
    "Python, SQL, Excel, Statistics, Data Analysis",
    "EDUCATION",
    "B.Tech in Computer Science, Example University (2026)",
    "PROJECTS",
    "Churn Dashboard | SQL, Excel",
    "- Created a dashboard that summarizes customer churn",
]
