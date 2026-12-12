"""Follow-up service: recommendations, AI drafts, editing and (user-confirmed) sending.

    Follow-ups page -> follow_up_service -> application_service      (sent applications, search)
                                         -> follow_up_repository      (drafts / sent follow-ups)
                                         -> core/chains/followup      (one Groq call, only when the user clicks Generate)
                                         -> email_guard               (same no-hallucination checks as Phase 7)
                                         -> email_sending_service     (the Phase 9 SMTP delivery)

Rules
- Recommendations are deterministic date arithmetic on sent_at. No LLM, no network, no scheduler.
- The LLM runs only inside generate_follow_up(); nothing is sent automatically.
- Nothing changes the application until a follow-up is really sent: then (and only then) the
  follow-up is recorded as SENT and the application moves Sent -> Follow-up. The original
  sent_at is never touched.
- The resume used (facts and the optional re-attachment) is the one stored on the original
  application (Phase 13), never the current primary resume.
- Phase 14: only SENT applications are loaded for the overview, and the dashboard's due-count
  reads just the Sent / Follow-up rows (no resume lookups).
- Email text and candidate data are never logged. This module must not import Streamlit.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

from core import perf
from core.identity import resolve_user
from core.chains.email import MalformedEmailError
from core.chains.followup import request_follow_up_draft
from core.config import get_settings
from core.errors import ApplicationNotFoundError, ConfigError, EmailSendError, SmartApplyError, StorageError
from core.followup_models import (
    CATEGORY_ALREADY,
    CATEGORY_COMING_UP,
    CATEGORY_DUE,
    CATEGORY_NO_ACTION,
    CATEGORY_ORDER,
    DEFAULT_FOLLOW_UP_STYLE,
    FIRST_FOLLOW_UP_DAYS,
    FOLLOW_UP_DRAFT,
    FOLLOW_UP_GENERATOR_VERSION,
    MAX_FOLLOW_UPS,
    MIN_DAYS_BETWEEN_FOLLOW_UPS,
    SECOND_FOLLOW_UP_DAYS,
    STAGE_COMPLETE,
    STAGE_FIRST,
    STAGE_NO_ACTION,
    STAGE_NOT_READY,
    STAGE_SECOND,
    FollowUpRecord,
    FollowUpSummary,
)
from core.logging_setup import get_logger
from core.models import (
    APPLICATION_STATUS_FOLLOW_UP,
    APPLICATION_STATUS_INTERVIEW,
    APPLICATION_STATUS_REJECTED,
    APPLICATION_STATUS_SELECTED,
    APPLICATION_STATUS_SENT,
    EMAIL_STYLES,
    Application,
    new_id,
    status_label,
    utc_now_iso,
)
from core.send_models import SentEmailRecord
from db.followup_repository import follow_up_repository
from db.send_repository import send_repository
from services import application_service, jd_analysis_service, profile_service, resume_intelligence
from services import email_draft_service as drafts
from services import email_generation_service as emailgen
from services import email_sending_service as sender
from services.application_service import ApplicationView
from services.email_context import build_email_context
from services.email_guard import feedback_for, finalize_email, find_issues
from services.validation import is_valid_email

logger = get_logger("follow-up")

UNUSABLE_DRAFT_MESSAGE = "The AI didn't produce a usable follow-up this time. Please try again."
DRAFT_GONE_MESSAGE = "This follow-up draft no longer exists. Please reload the page."
ALREADY_SENT_MESSAGE = "This follow-up has already been sent."
IN_PROGRESS_MESSAGE = "This follow-up is already being sent. Please wait a moment."
UNRECORDED_MESSAGE = (
    "This follow-up was already sent, but SmartApply couldn't save that. Do not send it again. "
    "Restart the app and check your mail account's Sent folder."
)
RECORD_FAILED_MESSAGE = (
    "Your follow-up WAS sent, but SmartApply couldn't save that on this device. "
    "Do not send it again. Check your mail account's Sent folder."
)

# In-process guards (this is a local, single-process app).
_lock = threading.Lock()
_in_flight: set[str] = set()  # follow-ups being sent right now (held until the result is recorded)
_unrecorded: set[str] = set()  # sent, but not recorded


# ------------------------------------------------------------------- types


@dataclass(frozen=True)
class FollowUpAssessment:
    category: str
    stage: str
    days_since_sent: int | None
    follow_ups_sent: int
    next_number: int | None  # the follow-up that would be written next (None = none possible)
    due_in_days: int | None  # <= 0 means due now
    due_date: date | None
    recommendation: str
    can_generate: bool
    last_follow_up_at: str = ""

    @property
    def is_due(self) -> bool:
        return self.category == CATEGORY_DUE


@dataclass(frozen=True)
class FollowUpItem:
    view: ApplicationView
    assessment: FollowUpAssessment
    has_draft: bool


@dataclass
class FollowUpOverview:
    due: list[FollowUpItem] = field(default_factory=list)
    coming_up: list[FollowUpItem] = field(default_factory=list)
    already: list[FollowUpItem] = field(default_factory=list)
    no_action: list[FollowUpItem] = field(default_factory=list)

    def items(self, category: str) -> list[FollowUpItem]:
        return {
            CATEGORY_DUE: self.due,
            CATEGORY_COMING_UP: self.coming_up,
            CATEGORY_ALREADY: self.already,
            CATEGORY_NO_ACTION: self.no_action,
        }.get(category, [])

    @property
    def total(self) -> int:
        return sum(len(self.items(category)) for category in CATEGORY_ORDER)


@dataclass(frozen=True)
class FollowUpWorkspace:
    view: ApplicationView
    assessment: FollowUpAssessment
    sent: list[FollowUpRecord]
    draft: FollowUpRecord | None
    original: SentEmailRecord | None
    attachment: drafts.AttachmentInfo
    has_profile: bool
    api_configured: bool
    send_problems: list[str]  # why the current draft can't be sent right now (empty = ready)


@dataclass(frozen=True)
class FollowUpReceipt:
    follow_up_id: str
    application_id: str
    follow_up_number: int
    recipient: str
    company: str
    job_role: str
    subject: str
    sent_at: str
    attachment_filename: str


# ------------------------------------------------------------ timing rules


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _parse_day(iso_value: str) -> date | None:
    """UTC calendar day of a stored UTC timestamp (None if empty or unreadable)."""
    if not iso_value:
        return None
    try:
        return datetime.fromisoformat(iso_value).astimezone(timezone.utc).date()
    except ValueError:
        return None


def days_since_sent(application: Application, today: date | None = None) -> int | None:
    """Whole days since the ORIGINAL email was sent (from sent_at, never created_at)."""
    sent_day = _parse_day(application.sent_at)
    if sent_day is None:
        return None
    return max(0, ((today or _today()) - sent_day).days)


def _no_action(app: Application, sent_count: int, last_at: str, days: int | None) -> FollowUpAssessment:
    reasons = {
        APPLICATION_STATUS_INTERVIEW: "Interview in progress",
        APPLICATION_STATUS_SELECTED: "Selected",
        APPLICATION_STATUS_REJECTED: "No further follow-up recommended",
    }
    recommendation = reasons.get(app.status, "Not sent from SmartApply")
    return FollowUpAssessment(
        category=CATEGORY_NO_ACTION,
        stage=STAGE_NO_ACTION,
        days_since_sent=days,
        follow_ups_sent=sent_count,
        next_number=None,
        due_in_days=None,
        due_date=None,
        recommendation=recommendation,
        can_generate=False,
        last_follow_up_at=last_at,
    )


def evaluate(
    application: Application, sent_count: int, last_follow_up_at: str = "", today: date | None = None
) -> FollowUpAssessment:
    """Deterministic follow-up recommendation for one application.

    - Only applications really sent from SmartApply, currently Sent or Follow-up, are eligible.
      Interview / Selected / Rejected (and never-sent drafts) need no follow-up.
    - 1st follow-up: 7 days after the original send. 2nd: 14 days after it, but never sooner than
      7 days after the 1st follow-up (so messages aren't piled on top of each other).
    - After 2 sent follow-ups, no more are recommended or generated.
    """
    today = today or _today()
    days = days_since_sent(application, today)

    if not application.was_sent or application.status not in (
        APPLICATION_STATUS_SENT,
        APPLICATION_STATUS_FOLLOW_UP,
    ):
        return _no_action(application, sent_count, last_follow_up_at, days)

    sent_day = _parse_day(application.sent_at)
    if sent_day is None:
        assessment = _no_action(application, sent_count, last_follow_up_at, days)
        return replace(assessment, recommendation="Sent date unavailable")

    if sent_count >= MAX_FOLLOW_UPS:
        return FollowUpAssessment(
            category=CATEGORY_ALREADY,
            stage=STAGE_COMPLETE,
            days_since_sent=days,
            follow_ups_sent=sent_count,
            next_number=None,
            due_in_days=None,
            due_date=None,
            recommendation="Maximum recommended follow-ups reached.",
            can_generate=False,
            last_follow_up_at=last_follow_up_at,
        )

    number = sent_count + 1

    if application.status == APPLICATION_STATUS_FOLLOW_UP and sent_count == 0:
        # The user marked it Follow-up themselves (maybe outside SmartApply): don't nag.
        return FollowUpAssessment(
            category=CATEGORY_ALREADY,
            stage=STAGE_NOT_READY,
            days_since_sent=days,
            follow_ups_sent=0,
            next_number=1,
            due_in_days=None,
            due_date=None,
            recommendation="You marked this as Follow-up",
            can_generate=True,
            last_follow_up_at=last_follow_up_at,
        )

    threshold = FIRST_FOLLOW_UP_DAYS if number == 1 else SECOND_FOLLOW_UP_DAYS
    due_day = sent_day + timedelta(days=threshold)
    last_day = _parse_day(last_follow_up_at)
    if last_day is not None:
        due_day = max(due_day, last_day + timedelta(days=MIN_DAYS_BETWEEN_FOLLOW_UPS))
    due_in = (due_day - today).days
    ordinal = "Follow-up" if number == 1 else "Second follow-up"

    if due_in <= 0:
        return FollowUpAssessment(
            category=CATEGORY_DUE,
            stage=STAGE_FIRST if number == 1 else STAGE_SECOND,
            days_since_sent=days,
            follow_ups_sent=sent_count,
            next_number=number,
            due_in_days=due_in,
            due_date=due_day,
            recommendation="Follow up now" if number == 1 else "Second follow-up recommended",
            can_generate=True,
            last_follow_up_at=last_follow_up_at,
        )
    unit = "day" if due_in == 1 else "days"
    return FollowUpAssessment(
        category=CATEGORY_COMING_UP if number == 1 else CATEGORY_ALREADY,
        stage=STAGE_NOT_READY,
        days_since_sent=days,
        follow_ups_sent=sent_count,
        next_number=number,
        due_in_days=due_in,
        due_date=due_day,
        recommendation=f"{ordinal} recommended in {due_in} {unit}",
        can_generate=True,
        last_follow_up_at=last_follow_up_at,
    )


def _why_not(application: Application, assessment: FollowUpAssessment) -> str:
    if assessment.stage == STAGE_COMPLETE:
        return "Maximum recommended follow-ups reached."
    if not application.was_sent:
        return "A follow-up can only be written for an application that was sent from SmartApply."
    if application.status in (APPLICATION_STATUS_INTERVIEW, APPLICATION_STATUS_SELECTED, APPLICATION_STATUS_REJECTED):
        return (
            f"This application is marked {status_label(application.status)}, so a follow-up isn't "
            "recommended. If you still want one, set its status back to Sent or Follow-up on the "
            "Applications page first."
        )
    return assessment.recommendation or "A follow-up isn't available for this application."


# ----------------------------------------------------------------- overview


def _summary_for(application_id: str, user_id: str) -> FollowUpSummary:
    return follow_up_repository.summary(user_id).get(application_id, FollowUpSummary())


def get_overview(query: str = "", user_id: str | None = None, today: date | None = None) -> FollowUpOverview:
    """Sent applications grouped into Follow Up Now / Coming Up / Already Followed Up / No Action.

    Only applications that were sent are loaded (never-sent drafts can't appear here anyway).
    Search reuses the Application History search (company, role, recruiter email). Never calls
    the LLM. May raise StorageError.
    """
    user_id = resolve_user(user_id)
    views = application_service.list_application_views(
        query=query, sort=application_service.SORT_SENT, sent_only=True, user_id=user_id
    )
    summaries = follow_up_repository.summary(user_id)
    overview = FollowUpOverview()
    for view in views:
        app = view.application
        if not app.was_sent:
            continue
        summary = summaries.get(app.id, FollowUpSummary())
        assessment = evaluate(app, summary.sent_count, summary.last_sent_at, today)
        overview.items(assessment.category).append(FollowUpItem(view, assessment, summary.draft_count > 0))

    overview.due.sort(key=lambda item: -(item.assessment.days_since_sent or 0))
    overview.coming_up.sort(key=lambda item: item.assessment.due_in_days or 0)
    overview.already.sort(key=lambda item: item.assessment.last_follow_up_at, reverse=True)
    return overview


def count_due(user_id: str | None = None, today: date | None = None) -> int:
    """How many applications need a follow-up now (used by the dashboard).

    Reads only the Sent / Follow-up rows that have a sent date: the other statuses can never be
    due, and no resume lookups are needed. Same rules as the Follow-ups page.
    """
    user_id = resolve_user(user_id)
    candidates = application_service.list_follow_up_candidates(user_id)
    if not candidates:
        return 0
    summaries = follow_up_repository.summary(user_id)
    today = today or _today()
    due = 0
    for app in candidates:
        summary = summaries.get(app.id, FollowUpSummary())
        if evaluate(app, summary.sent_count, summary.last_sent_at, today).is_due:
            due += 1
    return due


# ---------------------------------------------------------------- workspace


def _send_problems(
    app: Application,
    draft: FollowUpRecord,
    assessment: FollowUpAssessment,
    attachment: drafts.AttachmentInfo,
    sent_count: int,
    user_id: str | None = None,
) -> list[tuple[str, str]]:
    """Everything that blocks sending this draft right now, as (category, message). Read-only."""
    user_id = resolve_user(user_id)
    problems: list[tuple[str, str]] = []
    if not assessment.can_generate:
        problems.append(("validation", _why_not(app, assessment)))
    elif draft.follow_up_number != sent_count + 1:
        problems.append(("validation", "This draft is out of date. Please regenerate it."))

    if not is_valid_email(app.recruiter_email):
        problems.append(
            ("validation", "The recipient email address is missing or invalid. Edit the application to fix it.")
        )
    _, _, text_errors = drafts.validate_email_text(draft.subject, draft.body)
    problems += [("validation", error) for error in text_errors]

    if draft.attach_resume and not (attachment.exists and attachment.path is not None):
        problems.append(("attachment", sender.ATTACHMENT_MISSING_MESSAGE))

    backend = sender.resolve_backend(user_id)  # the user's connected Gmail account, or SMTP
    if backend.problem is not None:
        problems.append(backend.problem)
    return problems


def get_workspace(application_id: str, user_id: str | None = None) -> FollowUpWorkspace | None:
    """Everything the follow-up workspace shows. Read-only; never calls the LLM. None if not found.

    May raise StorageError.
    """
    user_id = resolve_user(user_id)
    view = application_service.get_application_view(application_id, user_id)
    if view is None:
        return None
    app = view.application
    summary = _summary_for(app.id, user_id)
    assessment = evaluate(app, summary.sent_count, summary.last_sent_at)

    records = follow_up_repository.list_for_application(user_id, app.id)
    sent = [record for record in records if record.is_sent]
    draft = next((record for record in records if not record.is_sent), None)
    attachment = drafts.get_attachment(app, user_id)
    problems = (
        [message for _, message in _send_problems(app, draft, assessment, attachment, summary.sent_count, user_id)]
        if draft
        else []
    )
    return FollowUpWorkspace(
        view=view,
        assessment=assessment,
        sent=sent,
        draft=draft,
        original=send_repository.get(app.id),
        attachment=attachment,
        has_profile=profile_service.try_get_candidate_profile(user_id) is not None,
        api_configured=get_settings().groq_configured,
        send_problems=problems,
    )


# --------------------------------------------------------------- generation


def _day_text(iso_value: str) -> str:
    day = _parse_day(iso_value)
    return f"{day.day} {day.strftime('%B %Y')}" if day else ""


def _build_facts(
    app: Application,
    profile_name: str,
    skills: list[str],
    assessment: FollowUpAssessment,
    original: SentEmailRecord | None,
    sent_followups: list[FollowUpRecord],
    job_title_in_posting: str,
) -> str:
    number = assessment.next_number or 1
    days = assessment.days_since_sent
    sent_text = _day_text(app.sent_at)
    lines = [
        "FOLLOW-UP FACTS",
        f"Candidate name: {profile_name}",
        f"Company: {app.company_name}",
        f"Role applied for: {app.job_role}",
    ]
    if job_title_in_posting and job_title_in_posting.lower() != app.job_role.lower():
        lines.append(f"Title used in the job posting: {job_title_in_posting}")
    lines += [
        f"This is follow-up number {number} (maximum recommended: {MAX_FOLLOW_UPS}).",
        f"The original application email was sent on {sent_text}"
        + (f" ({days} days ago)." if days is not None else "."),
        f"Application status in SmartApply: {status_label(app.status)}.",
        "Recruiter reply: none recorded. SmartApply has no record of any reply.",
        "Interview: none recorded.",
    ]
    if original is not None:
        lines.append(f"Original email subject: {original.subject}")
    if sent_followups:
        lines.append("Follow-ups already sent:")
        for record in sent_followups:
            lines.append(f"- Follow-up {record.follow_up_number} sent on {_day_text(record.sent_at)}: {record.subject}")
    else:
        lines.append("Follow-ups already sent: none.")
    if skills:
        lines.append(
            "Skills the candidate has (optional; mention at most one or two, only if natural): "
            + ", ".join(skills[:8])
        )
    if original is not None:
        excerpt = " ".join(original.body.split())[:700]
        lines.append(f"Original email, for reference only (do not repeat it): {excerpt}")
    return "\n".join(lines)


@perf.timed_call("follow_up.generate")
def generate_follow_up(
    application_id: str,
    style: str = DEFAULT_FOLLOW_UP_STYLE,
    attach_resume: bool = False,
    regenerate: bool = False,
    user_id: str | None = None,
) -> FollowUpRecord:
    """Write (or rewrite) the follow-up DRAFT for an application. The only place the LLM is called.

    Changes nothing about the application. Raises SmartApplyError with a friendly message.
    """
    user_id = resolve_user(user_id)
    settings = get_settings()
    if not settings.groq_configured:
        raise ConfigError(emailgen.API_REQUIRED_MESSAGE)
    if style not in EMAIL_STYLES:
        style = DEFAULT_FOLLOW_UP_STYLE

    app = application_service.get_application(application_id, user_id)
    if app is None:
        raise ApplicationNotFoundError()
    profile = profile_service.get_candidate_profile(user_id)
    if profile is None:
        raise SmartApplyError("Please complete your Candidate Profile before generating a follow-up email.")

    summary = _summary_for(app.id, user_id)
    assessment = evaluate(app, summary.sent_count, summary.last_sent_at)
    if not assessment.can_generate or assessment.next_number is None:
        raise SmartApplyError(_why_not(app, assessment))

    existing = follow_up_repository.get_draft(user_id, app.id)
    if existing is not None and not regenerate:
        raise SmartApplyError("This application already has a follow-up draft. Open it or regenerate it.")

    attachment = drafts.get_attachment(app, user_id)  # the application's own resume
    if attach_resume and not (attachment.exists and attachment.path is not None):
        raise SmartApplyError(sender.ATTACHMENT_MISSING_MESSAGE)

    # The resume chosen for the ORIGINAL application, never the current primary.
    resume_status = resume_intelligence.get_status_for_application(app, user_id)
    resume_data = resume_status.data
    jd_status = jd_analysis_service.get_status(app)  # reads the cache only; never analyzes
    analysis = jd_status.analysis if jd_status.state == jd_analysis_service.STATE_ANALYZED else None

    original = send_repository.get(app.id)
    sent_followups = [r for r in follow_up_repository.list_for_application(user_id, app.id) if r.is_sent]

    ctx = build_email_context(
        app,
        profile,
        resume_data,
        analysis,
        None,
        has_resume=attach_resume,
        resume_filename=attachment.filename if attach_resume else "",
    )
    skills = (resume_data.all_skills() if resume_data else []) or list(profile.skills)
    facts = _build_facts(
        app, profile.full_name, skills, assessment, original, sent_followups,
        analysis.job_title if analysis else "",
    )
    verified_text = "\n".join(
        [ctx.numbers_text, facts.lower(), (original.body.lower() if original else "")]
    )
    ctx = replace(ctx, facts=facts, style=style, numbers_text=verified_text)

    previous = (existing.subject, existing.body) if existing is not None else None

    # --- draft, verify, retry once, then repair (same approach as the application email)
    draft: tuple[str, str] | None = None
    feedback = ""
    for attempt in (1, 2):
        try:
            draft = request_follow_up_draft(ctx.facts, style, attach_resume, feedback, previous)
        except MalformedEmailError:
            if attempt == 2 and draft is None:
                raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE) from None
            if attempt == 2:
                break  # keep the first draft
            feedback = 'Your previous reply was not valid. Return only {"subject": "...", "body": "..."}.'
            continue

        issues = find_issues(draft[0], draft[1], ctx)
        if not issues:
            break
        if attempt == 1:
            feedback = feedback_for(issues)

    if draft is None:
        raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE)

    final = finalize_email(draft[0], draft[1], ctx)
    if not final.ok:
        raise SmartApplyError(UNUSABLE_DRAFT_MESSAGE)

    subject = final.subject
    warnings: list[str] = []
    if final.notes:  # the guard replaced the subject with its application-email fallback
        subject = f"Following up on my {' '.join(app.job_role.split())[:80]} application – {profile.full_name}"
    if final.removed:
        warnings.append(
            f"{final.removed} sentence(s) were removed because they mentioned details "
            "not found in your profile, resume or application."
        )
    if resume_data is None and not profile.skills:
        warnings.append("No skills were available, so the follow-up stays general.")

    now = utc_now_iso()
    record = FollowUpRecord(
        id=existing.id if existing is not None else new_id(),
        application_id=app.id,
        user_id=user_id,
        follow_up_number=assessment.next_number,
        status=FOLLOW_UP_DRAFT,
        recipient=app.recruiter_email,  # from the application, never from the AI
        subject=subject,
        body=final.body,
        email_style=style,
        attach_resume=attach_resume,
        manually_edited=False,
        model=settings.groq_model,
        warnings=warnings,
        created_at=existing.created_at if existing is not None else now,
        updated_at=now,
    )
    if not follow_up_repository.save_draft(record):
        raise SmartApplyError("That follow-up was already sent. Please reload the page.")
    logger.info("Follow-up draft %s (number %d)", "regenerated" if existing else "generated", record.follow_up_number)
    return record


# ------------------------------------------------------------------ editing


def save_follow_up_edits(
    follow_up_id: str, subject: str, body: str, user_id: str | None = None
) -> drafts.EmailEditOutcome:
    """Validate and save the user's edits to a follow-up DRAFT. Never calls the LLM or sends anything."""
    user_id = resolve_user(user_id)
    record = follow_up_repository.get(user_id, follow_up_id)
    if record is None:
        raise SmartApplyError(DRAFT_GONE_MESSAGE)
    if record.is_sent:
        raise SmartApplyError("This follow-up was already sent and can't be edited.")

    clean_subject, clean_body, errors = drafts.validate_email_text(subject, body)
    if errors:
        return drafts.EmailEditOutcome(ok=False, errors=errors)
    if clean_subject == drafts.normalize_subject(record.subject) and clean_body == drafts.normalize_body(record.body):
        return drafts.EmailEditOutcome(ok=True, changed=False)

    if not follow_up_repository.update_draft_text(user_id, follow_up_id, clean_subject, clean_body, utc_now_iso()):
        raise SmartApplyError("This follow-up was already sent and can't be edited.")
    logger.info("Follow-up draft edited")
    return drafts.EmailEditOutcome(ok=True, changed=True)


# ------------------------------------------------------------------ sending


def _record_sent(
    user_id: str, record: FollowUpRecord, receipt: sender.DeliveryReceipt, recipient: str, subject: str, body: str
) -> None:
    """Record the follow-up as SENT after the server accepted it (one retry). Never lets a recording
    failure look like a send failure."""
    for attempt in (1, 2):
        try:
            recorded = follow_up_repository.mark_sent(
                user_id,
                record.id,
                record.application_id,
                receipt.sent_at,
                receipt.sender,
                receipt.attachment_filename,
                recipient,
                subject,
                body,
            )
        except StorageError:
            if attempt == 1:
                time.sleep(0.3)
            continue
        if recorded:
            logger.info("Follow-up recorded as sent")
        else:
            logger.warning("Follow-up was no longer a draft when the send was recorded")
        return

    with _lock:
        _unrecorded.add(record.id)
    logger.error("Follow-up was sent but could not be recorded")
    raise EmailSendError(RECORD_FAILED_MESSAGE, "record")


def _send(follow_up_id: str, user_id: str) -> FollowUpReceipt:
    record = follow_up_repository.get(user_id, follow_up_id)
    if record is None:
        raise SmartApplyError(DRAFT_GONE_MESSAGE)
    if record.is_sent:
        raise EmailSendError(ALREADY_SENT_MESSAGE, "duplicate")
    if record.id in _unrecorded:
        raise EmailSendError(UNRECORDED_MESSAGE, "duplicate")

    app = application_service.get_application(record.application_id, user_id)
    if app is None:
        raise ApplicationNotFoundError()

    summary = _summary_for(app.id, user_id)
    assessment = evaluate(app, summary.sent_count, summary.last_sent_at)
    attachment = drafts.get_attachment(app, user_id)
    problems = _send_problems(app, record, assessment, attachment, summary.sent_count, user_id)
    if problems:
        category, message = problems[0]
        logger.warning("Follow-up send blocked (%s)", category)
        raise EmailSendError(message, category)

    subject, body, _ = drafts.validate_email_text(record.subject, record.body)  # exactly the saved text
    delivery = sender.deliver_email(
        recipient=app.recruiter_email,
        subject=subject,
        body=body,
        attachment_path=attachment.path if record.attach_resume else None,
        attachment_filename=attachment.filename if record.attach_resume else "",
        user_id=user_id,
    )
    _record_sent(user_id, record, delivery, app.recruiter_email, subject, body)
    return FollowUpReceipt(
        follow_up_id=record.id,
        application_id=app.id,
        follow_up_number=record.follow_up_number,
        recipient=app.recruiter_email,
        company=app.company_name,
        job_role=app.job_role,
        subject=subject,
        sent_at=delivery.sent_at,
        attachment_filename=delivery.attachment_filename,
    )


@perf.timed_call("follow_up.send")
def send_follow_up(follow_up_id: str, user_id: str | None = None) -> FollowUpReceipt:
    """Send the saved, approved follow-up draft.

    Call ONLY from an explicit "Confirm & Send" click. On success the follow-up is recorded as
    SENT (counting toward the follow-up total) and the application moves Sent -> Follow-up;
    the original sent_at is untouched. On any failure nothing is recorded and the draft stays.
    """
    user_id = resolve_user(user_id)
    with _lock:
        if follow_up_id in _in_flight:
            raise EmailSendError(IN_PROGRESS_MESSAGE, "duplicate")
        _in_flight.add(follow_up_id)
    try:  # the guard is held until the result is recorded, so a repeated click can't send twice
        return _send(follow_up_id, user_id)
    finally:
        with _lock:
            _in_flight.discard(follow_up_id)
