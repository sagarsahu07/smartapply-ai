"""Command-line check for the Groq/LangChain connection.

Run from the project root:
    python -m scripts.check_llm
"""

from __future__ import annotations

from core.config import ensure_directories
from core.llm import test_connection
from core.logging_setup import setup_logging


def main() -> int:
    ensure_directories()
    setup_logging()

    result = test_connection()
    print(f"Model   : {result.model}")
    print(f"Status  : {'OK' if result.ok else 'FAILED'}")
    print(f"Message : {result.message}")
    if result.ok:
        print(f"Latency : {result.latency_ms} ms")
        print(f"Reply   : {result.reply}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
