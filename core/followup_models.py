"""Follow-up models and timing rules (Phase 12).

A follow-up is stored as its own record: a DRAFT until the user really sends it, then SENT.
Only SENT records count toward the follow-up count. The original application's sent_at is
never touched by follow-ups.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# ---- timing rules (days after the ORIGINAL email was sent)
FIRST_FOLLOW_UP_DAYS = 7
SECOND_FOLLOW_UP_DAYS = 14
MIN_DAYS_BETWEEN_FOLLOW_UPS = 7  # a second follow-up is never due sooner than this after the first
MAX_FOLLOW_UPS = 2  # recommended maximum; no further follow-ups are generated

DEFAULT_FOLLOW_UP_STYLE = "Professional"
FOLLOW_UP_GENERATOR_VERSION = "1.0"

FOLLOW_UP_DRAFT = "DRAFT"
FOLLOW_UP_SENT = "SENT"

# ---- stages
STAGE_NOT_READY = "NOT_READY"
STAGE_FIRST = "FIRST_FOLLOW_UP"
STAGE_SECOND = "SECOND_FOLLOW_UP"
STAGE_NO_ACTION = "NO_ACTION"
STAGE_COMPLETE = "MAX_REACHED"

# ---- page categories
CATEGORY_DUE = "due"
CATEGORY_COMING_UP = "coming_up"
CATEGORY_ALREADY = "already"
CATEGORY_NO_ACTION = "no_action"
CATEGORY_ORDER = (CATEGORY_DUE, CATEGORY_COMING_UP, CATEGORY_ALREADY, CATEGORY_NO_ACTION)
CATEGORY_LABELS = {
    CATEGORY_DUE: "Follow Up Now",
    CATEGORY_COMING_UP: "Coming Up",
    CATEGORY_ALREADY: "Already Followed Up",
    CATEGORY_NO_ACTION: "No Action Needed",
}


@dataclass
class FollowUpRecord:
    id: str
    application_id: str
    user_id: str
    follow_up_number: int  # 1 or 2
    status: str = FOLLOW_UP_DRAFT
    recipient: str = ""
    subject: str = ""
    body: str = ""
    email_style: str = DEFAULT_FOLLOW_UP_STYLE
    attach_resume: bool = False
    attachment_filename: str = ""  # filled when sent ("" = no attachment)
    sender: str = ""  # filled when sent (From address only)
    manually_edited: bool = False
    model: str = ""
    warnings: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    sent_at: str = ""  # UTC ISO; set only after the mail server accepted the message

    @property
    def is_sent(self) -> bool:
        return self.status == FOLLOW_UP_SENT


@dataclass(frozen=True)
class FollowUpSummary:
    """Per-application follow-up facts used for recommendations."""

    sent_count: int = 0
    last_sent_at: str = ""
    draft_count: int = 0
