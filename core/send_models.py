"""Models for sent emails (Phase 9).

A SentEmailRecord is a permanent snapshot of exactly what was sent. Phase 10
(application history) reads it. Timestamps are UTC ISO strings.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.models import APPLICATION_STATUS_SENT  # noqa: F401  (statuses are defined once, in core.models)


@dataclass(frozen=True)
class SentEmailRecord:
    application_id: str
    user_id: str
    recipient: str
    sender: str  # the From address only; never any credentials
    subject: str
    body: str
    attachment_filename: str  # "" = no attachment was sent
    sent_at: str
