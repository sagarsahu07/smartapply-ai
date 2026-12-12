"""LangChain + Groq connection.

Client creation and a minimal connection test. The client is wrapped so every request's
duration is logged (label and milliseconds only, never prompts or answers).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from langchain_groq import ChatGroq

from core import perf
from core.config import get_settings
from core.errors import ConfigError, LLMInitError, LLMRequestError, SmartApplyError
from core.logging_setup import get_logger

logger = get_logger("llm")


class _TimedLLM:
    """Thin wrapper around the chat model that logs how long each invoke() takes."""

    def __init__(self, llm: ChatGroq) -> None:
        self._llm = llm

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        with perf.timed("llm.invoke"):
            return self._llm.invoke(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)


@lru_cache(maxsize=1)
def get_llm() -> Any:
    """Create (and cache) the Groq chat model.

    Raises ConfigError if the API key is missing, LLMInitError if creation fails.
    Exceptions are not cached, so fixing .env and retrying works.
    """
    settings = get_settings()

    if not settings.groq_configured:
        raise ConfigError(
            "GROQ_API_KEY is missing. Add it to your .env file "
            "(see .env.example) and restart the app."
        )

    try:
        return _TimedLLM(
            ChatGroq(
                model=settings.groq_model,
                api_key=settings.groq_api_key,
                temperature=0.2,
                timeout=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            )
        )
    except Exception as exc:  # noqa: BLE001 - convert any init failure
        logger.error("LLM initialization failed: %s", type(exc).__name__)
        raise LLMInitError(
            "Could not initialize the Groq model. Check GROQ_API_KEY and GROQ_MODEL in .env."
        ) from None


def reset_llm_cache() -> None:
    """Drop the cached client (useful after changing settings)."""
    get_llm.cache_clear()


def classify_llm_error(exc: BaseException) -> SmartApplyError:
    """Map a provider/network exception to a safe, user-friendly error."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__.lower()

    if status in (401, 403):
        message = "Groq rejected the API key. Check that GROQ_API_KEY in .env is correct."
    elif status == 429:
        message = "Groq rate limit reached. Wait a moment and try again."
    elif status in (400, 404):
        message = "Groq could not use this model. Check GROQ_MODEL in .env."
    elif isinstance(status, int) and status >= 500:
        message = "The Groq service is having problems right now. Try again shortly."
    elif "timeout" in name:
        message = "The AI request timed out. Check your connection and try again."
    elif "connection" in name:
        message = "Could not reach Groq. Check your internet connection."
    else:
        message = "The AI request failed. Please try again."

    return LLMRequestError(message)


@dataclass(frozen=True)
class ConnectionResult:
    ok: bool
    message: str
    model: str
    latency_ms: int | None = None
    reply: str | None = None


def test_connection() -> ConnectionResult:
    """Send one tiny prompt to confirm the LLM works. Never raises."""
    settings = get_settings()
    model = settings.groq_model

    try:
        llm = get_llm()
    except SmartApplyError as exc:
        return ConnectionResult(ok=False, message=exc.user_message, model=model)

    started = time.perf_counter()
    try:
        response = llm.invoke("Reply with exactly one word: OK")
    except Exception as exc:  # noqa: BLE001 - convert any request failure
        logger.error("LLM request failed: %s", type(exc).__name__)
        error = classify_llm_error(exc)
        return ConnectionResult(ok=False, message=error.user_message, model=model)

    latency_ms = int((time.perf_counter() - started) * 1000)
    reply = str(getattr(response, "content", "")).strip()
    logger.info("LLM connection test succeeded in %d ms", latency_ms)

    return ConnectionResult(
        ok=True,
        message="Connected to Groq successfully.",
        model=model,
        latency_ms=latency_ms,
        reply=reply[:100],
    )
