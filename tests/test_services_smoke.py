"""Service-layer smoke tests with an isolated temp database, synthetic PDFs, a mocked LLM and a
mocked SMTP provider. Nothing here calls Groq or sends a real email.

Run from the project root:   python -m unittest discover -s tests -v
(The tests are numbered because they build on each other, like a short user journey.)
"""

from __future__ import annotations

import os
import sqlite3
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from tests import _support

_support.isolate()

from core import perf  # noqa: E402
from core.chains.email import MalformedEmailError  # noqa: E402
from core.errors import EmailSendError, ResumeFileError, SmartApplyError  # noqa: E402
from core.models import (  # noqa: E402
    APPLICATION_STATUS_DRAFT,
    APPLICATION_STATUS_FOLLOW_UP,
    APPLICATION_STATUS_INTERVIEW,
    APPLICATION_STATUS_SENT,
    Application,
)
from db.database import connection  # noqa: E402
from db.repositories import application_repository  # noqa: E402
from services import (  # noqa: E402
    application_service,
    dashboard_service,
    email_draft_service,
    email_generation_service,
    email_sending_service,
    follow_up_service,
    jd_analysis_service,
    profile_service,
    resume_intelligence,
    resume_service,
)

PROFILE = {
    "full_name": "Jane Doe",
    "email": "jane.doe@example.com",
    "phone": "+91 98765 43210",
    "education": [
        {
            "degree": "B.Tech",
            "institution": "Example University",
            "field_of_study": "Computer Science",
            "graduation": "2026",
            "score": "",
        }
    ],
    "skills": ["Python", "SQL", "Pandas"],
    "preferred_roles": ["Data Intern"],
}

JD_TEXT = (
    "Data Science Intern\n"
    "Location: Remote\n\n"
    "Requirements:\n- Python\n- SQL\n- Kubernetes\n\n"
    "Preferred:\n- Docker\n\n"
    "Responsibilities:\n- Analyze customer data and build simple forecasting models for the team\n"
    "Freshers are welcome to apply for this internship."
)

GOOD_DRAFT = (
    "Subject: Application for Data Science Intern",
    "Dear Hiring Manager,\n\n"
    "I am writing to apply for the Data Science Intern role at Acme. I have studied Computer Science and "
    "I enjoy working with Python and SQL to understand data. I built a Sales Forecaster project with Pandas "
    "that predicts sales from past numbers, and I would like to keep learning on your team.\n\n"
    "I also have Kubernetes experience in production. I hold an AWS certification and have 5 years of experience.\n\n"
    "Thank you for your time. I would be glad to discuss how I can contribute.\n\nRegards,\nJane Doe",
)


class FakeProvider:
    """Stands in for SMTPEmailProvider. Records messages; can be told to fail. Never touches a network."""

    mode = "ok"
    sent: list = []

    def __init__(self, config) -> None:
        self.config = config

    def send(self, message) -> None:
        if FakeProvider.mode == "fail":
            raise EmailSendError("The mail server rejected the message. Please try again later.", "rejected")
        FakeProvider.sent.append(message)

    def check_connection(self) -> None:
        pass


class Journey(unittest.TestCase):
    state: dict = {}

    @classmethod
    def tearDownClass(cls) -> None:
        for name in ("GROQ_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD"):
            os.environ.pop(name, None)

    # ------------------------------------------------------------ database

    def test_01_database_schema_and_indexes(self) -> None:
        with connection() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        for table in (
            "profiles", "resumes", "parsed_resumes", "applications", "jd_analyses",
            "generated_emails", "sent_emails", "follow_ups",
        ):
            self.assertIn(table, tables)
        self.assertIn("idx_applications_user_status_sent", indexes)
        self.assertIn("idx_resumes_user_hash_unique", indexes)
        self.assertEqual(fk, 1)
        self.assertEqual(journal.lower(), "wal")

    def test_02_migration_is_idempotent(self) -> None:
        from db import database

        conn = sqlite3.connect(database.DB_PATH)
        try:
            database._migrate(conn)
            database._migrate(conn)
        finally:
            conn.close()

    # ------------------------------------------------------------- profile

    def test_10_profile_validation_and_save(self) -> None:
        bad = profile_service.save_profile_form({**PROFILE, "email": "not-an-email", "full_name": ""})
        self.assertFalse(bad.ok)
        self.assertTrue(any("Full name" in e for e in bad.errors))
        self.assertTrue(any("Email" in e for e in bad.errors))
        self.assertFalse(profile_service.save_profile_form({**PROFILE, "github": "http://u:p@github.com/x"}).ok)
        ok = profile_service.save_profile_form(PROFILE)
        self.assertTrue(ok.ok and ok.created)
        again = profile_service.save_profile_form(PROFILE)
        self.assertTrue(again.ok and not again.changed)
        self.assertEqual(profile_service.get_candidate_profile().full_name, "Jane Doe")

    # ------------------------------------------------------------- resumes

    def test_20_invalid_uploads_rejected(self) -> None:
        for name, data in (
            ("cv.txt", b"%PDF-1.4 hello"),
            ("cv.pdf", b""),
            ("cv.pdf", b"this is not a pdf at all"),
            ("cv.pdf", b"%PDF-1.4\n" + b"0" * (resume_service.MAX_RESUME_BYTES + 10)),
        ):
            with self.assertRaises(ResumeFileError):
                resume_service.add_resume(name, data)

    def test_21_upload_parse_duplicate_and_primary(self) -> None:
        pdf_a, pdf_b = _support.make_pdf(_support.RESUME_A), _support.make_pdf(_support.RESUME_B)
        first = resume_intelligence.save_resume("../../evil name.pdf", pdf_a, "AI Resume")
        self.assertEqual(first.save.status, "added")
        self.assertEqual(first.error, "")
        self.assertIsNotNone(first.parsed)
        self.assertIn("Python", first.parsed.all_skills())
        record_a = first.save.record
        self.assertTrue(record_a.is_primary)
        self.assertEqual(record_a.original_filename, "evil name.pdf")
        stored = resume_service.get_resume_path(record_a)
        self.assertTrue(stored.is_file())
        self.assertIn(resume_service.RESUME_DIR.resolve(), stored.parents)

        dup = resume_intelligence.save_resume("again.pdf", pdf_a)
        self.assertEqual(dup.save.status, "duplicate")
        self.assertEqual(len(resume_service.list_resumes()), 1)

        second = resume_intelligence.save_resume("b.pdf", pdf_b, "Data Resume")
        record_b = second.save.record
        self.assertFalse(record_b.is_primary)

        cached = resume_intelligence.parse_resume(record_a.id)
        self.assertTrue(cached.from_cache)  # no second parse for an unchanged file
        self.state.update(resume_a=record_a.id, resume_b=record_b.id)

    # -------------------------------------------------------- applications

    def test_30_application_validation_and_create(self) -> None:
        base = {
            "company_name": "Acme", "recruiter_email": "Careers@Acme.com", "job_role": "Data Science Intern",
            "job_url": "acme.com/jobs/1", "job_description": JD_TEXT, "additional_message": "",
            "resume_id": self.state["resume_a"], "email_style": "Professional",
        }
        for patch_, fragment in (
            ({"company_name": ""}, "Company name"),
            ({"recruiter_email": "x@y"}, "email"),
            ({"job_role": "R" * 500}, "Job role"),
            ({"job_url": "javascript:alert(1)"}, "Job URL"),
            ({"email_style": "Pirate"}, "email style"),
            ({"resume_id": "f" * 32}, "resume"),
        ):
            outcome = application_service.create_application({**base, **patch_})
            self.assertFalse(outcome.ok, patch_)
            self.assertTrue(any(fragment.lower() in e.lower() for e in outcome.errors), (patch_, outcome.errors))
        created = application_service.create_application(base)
        self.assertTrue(created.ok)
        app = created.application
        self.assertEqual(app.status, APPLICATION_STATUS_DRAFT)
        self.assertEqual(app.recruiter_email, "Careers@acme.com")
        self.assertEqual(app.job_url, "https://acme.com/jobs/1")
        self.assertEqual(app.resume_id, self.state["resume_a"])
        self.state["app_id"] = app.id

    def test_31_changing_primary_does_not_change_application_resume(self) -> None:
        resume_service.set_primary(self.state["resume_b"])
        self.assertTrue(resume_service.get_resume(self.state["resume_b"]).is_primary)
        self.assertFalse(resume_service.get_resume(self.state["resume_a"]).is_primary)
        self.assertEqual(application_service.get_application(self.state["app_id"]).resume_id, self.state["resume_a"])
        status = resume_intelligence.get_status_for_application(application_service.get_application(self.state["app_id"]))
        self.assertEqual(status.resume.id, self.state["resume_a"])

    def test_32_status_rules(self) -> None:
        app_id = self.state["app_id"]
        self.assertFalse(application_service.update_status(app_id, "Sent").ok)  # only sending can set Sent
        self.assertFalse(application_service.update_status(app_id, "nonsense").ok)
        self.assertTrue(application_service.update_status(app_id, "Interview").ok)
        self.assertTrue(application_service.update_status(app_id, "Draft").ok)  # never sent: Draft is allowed

    def test_33_search_is_safe_and_ownership_scoped(self) -> None:
        self.assertEqual(application_service.list_applications(query="'; DROP TABLE applications;--"), [])
        self.assertEqual(len(application_service.list_applications(query="acme")), 1)
        self.assertEqual(len(application_service.list_applications(query="100% _ \\")), 0)
        self.assertIsNone(application_service.get_application(self.state["app_id"], user_id="someone_else"))
        self.assertEqual(application_service.list_applications(user_id="someone_else"), [])
        # unknown sort key falls back to a safe default instead of reaching SQL
        self.assertEqual(len(application_service.list_applications(sort="x; DROP TABLE applications")), 1)

    # ------------------------------------------------------------- JD + match

    def test_40_jd_analysis_and_match(self) -> None:
        app = application_service.get_application(self.state["app_id"])
        self.assertEqual(jd_analysis_service.get_status(app).state, jd_analysis_service.STATE_READY)
        result = jd_analysis_service.analyze_application(app)
        analysis = result.analysis
        self.assertEqual(analysis.method, "rule-based")  # no Groq key is configured here
        self.assertIn("Python", analysis.required_skills)
        self.assertIn("Kubernetes", analysis.required_skills)
        self.assertIn("Docker", analysis.preferred_skills)
        self.assertTrue(jd_analysis_service.analyze_application(app).from_cache)
        match = jd_analysis_service.get_candidate_match(app, analysis)
        self.assertTrue(match.available)
        self.assertIn("Python", match.matching_required_skills)
        self.assertIn("Kubernetes", match.missing_required_skills)
        self.assertTrue(0 <= match.score <= 100)
        too_short = replace(app, id="a" * 32, job_description="short")
        with self.assertRaises(SmartApplyError):
            jd_analysis_service.analyze_application(too_short)

    # ------------------------------------------------------------ email draft

    def test_50_generation_requires_api_key_and_is_guarded(self) -> None:
        app = application_service.get_application(self.state["app_id"])
        with self.assertRaises(SmartApplyError):
            email_generation_service.generate_email(app)  # no key configured
        os.environ["GROQ_API_KEY"] = "test-key-for-mocks-only"
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT) as fake:
            email = email_generation_service.generate_email(app)
        self.assertLessEqual(fake.call_count, 2)
        body = email.body
        self.assertNotIn("Kubernetes", body)
        self.assertNotIn("AWS", body)
        self.assertNotIn("5 years", body)
        self.assertIn("Python", body)
        self.assertTrue(body.startswith("Dear Hiring Manager,"))
        self.assertIn("Jane Doe", body)
        self.assertIn("attached", body.lower())  # the application has a resume
        self.assertEqual(email.recipient, "Careers@acme.com")
        self.assertEqual(application_service.get_application(self.state["app_id"]).status, APPLICATION_STATUS_DRAFT)

    def test_51_malformed_ai_reply_is_handled(self) -> None:
        app = application_service.get_application(self.state["app_id"])
        before = email_generation_service.get_saved_email(app.id)
        with mock.patch.object(email_generation_service, "request_email_draft", side_effect=MalformedEmailError()):
            with self.assertRaises(SmartApplyError) as ctx:
                email_generation_service.generate_email(app, regenerate=True)
        self.assertNotIn("Traceback", ctx.exception.user_message)
        self.assertEqual(email_generation_service.get_saved_email(app.id).body, before.body)  # draft untouched

    def test_52_status_reads_do_not_call_the_llm(self) -> None:
        app = application_service.get_application(self.state["app_id"])
        with mock.patch.object(email_generation_service, "request_email_draft") as fake:
            email_generation_service.get_email_status(app)
            email_draft_service.get_outgoing_email(app.id)
        fake.assert_not_called()

    def test_53_edit_and_validation(self) -> None:
        app_id = self.state["app_id"]
        saved = email_generation_service.get_saved_email(app_id)
        bad = email_draft_service.save_email_edits(app_id, "", "")
        self.assertFalse(bad.ok)
        self.assertFalse(email_draft_service.save_email_edits(app_id, "S" * 400, saved.body).ok)
        edited = email_draft_service.save_email_edits(app_id, "Edited subject\r\nBcc: evil@x.com", saved.body + "\nPS: thanks.")
        self.assertTrue(edited.ok and edited.changed)
        self.assertNotIn("\n", email_generation_service.get_saved_email(app_id).subject)  # header injection impossible
        self.assertTrue(email_generation_service.get_saved_email(app_id).manually_edited)

    # ------------------------------------------------------------- sending

    def _configure_smtp(self) -> None:
        os.environ.update(
            SMTP_HOST="smtp.example.test", SMTP_PORT="587",
            SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="not-a-real-password",
        )

    def test_60_send_blocked_without_configuration(self) -> None:
        for name in ("SMTP_USERNAME", "SMTP_PASSWORD"):
            os.environ.pop(name, None)
        with self.assertRaises(EmailSendError) as ctx:
            email_sending_service.send_application(self.state["app_id"])
        self.assertEqual(ctx.exception.category, "configuration")
        self.assertEqual(application_service.get_application(self.state["app_id"]).status, APPLICATION_STATUS_DRAFT)

    def test_61_failed_send_keeps_draft_and_missing_attachment_blocks(self) -> None:
        self._configure_smtp()
        app_id = self.state["app_id"]
        FakeProvider.sent = []
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            FakeProvider.mode = "fail"
            with self.assertRaises(EmailSendError):
                email_sending_service.send_application(app_id)
            app = application_service.get_application(app_id)
            self.assertEqual(app.status, APPLICATION_STATUS_DRAFT)
            self.assertEqual(app.sent_at, "")
            self.assertIsNone(email_sending_service.get_sent_record(app_id))

            record = resume_service.get_resume(self.state["resume_a"])
            path = resume_service.get_resume_path(record)
            hidden = path.with_suffix(".hidden")
            path.rename(hidden)
            try:
                FakeProvider.mode = "ok"
                with self.assertRaises(EmailSendError) as ctx:
                    email_sending_service.send_application(app_id)
                self.assertEqual(ctx.exception.category, "attachment")
            finally:
                hidden.rename(path)
        self.assertEqual(FakeProvider.sent, [])
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_DRAFT)

    def test_62_successful_send_records_exact_content_once(self) -> None:
        self._configure_smtp()
        app_id = self.state["app_id"]
        saved = email_generation_service.get_saved_email(app_id)
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            receipt = email_sending_service.send_application(app_id)
            self.assertEqual(len(FakeProvider.sent), 1)
            message = FakeProvider.sent[0]
            self.assertEqual(message.recipient, "Careers@acme.com")
            self.assertEqual(message.subject, saved.subject)
            self.assertEqual(message.body, email_draft_service.normalize_body(saved.body))
            self.assertTrue(message.attachment.data.startswith(b"%PDF-"))
            self.assertEqual(message.attachment.filename, "evil name.pdf")
            self.assertEqual(message.sender_address, "sender@example.com")
            self.assertEqual(message.reply_to, "jane.doe@example.com")

            app = application_service.get_application(app_id)
            self.assertEqual(app.status, APPLICATION_STATUS_SENT)
            self.assertEqual(app.sent_at, receipt.sent_at)
            snapshot = email_sending_service.get_sent_record(app_id)
            self.assertEqual(snapshot.subject, saved.subject)

            with self.assertRaises(EmailSendError):  # a second send is refused
                email_sending_service.send_application(app_id)
            self.assertEqual(len(FakeProvider.sent), 1)
            with self.assertRaises(SmartApplyError):  # a sent email can't be edited
                email_draft_service.save_email_edits(app_id, "x", "y")
        self.state["sent_at"] = receipt.sent_at

    # ----------------------------------------------------------- follow-ups

    def test_70_follow_up_timing_rules(self) -> None:
        today = date(2026, 10, 20)

        def app(days_ago: int, status: str = APPLICATION_STATUS_SENT) -> Application:
            sent = datetime(2026, 10, 20, 9, tzinfo=timezone.utc) - timedelta(days=days_ago)
            return Application(id="x" * 32, status=status, sent_at=sent.isoformat(timespec="seconds"))

        ev = follow_up_service.evaluate
        self.assertEqual(ev(app(3), 0, "", today).category, "coming_up")
        self.assertEqual(ev(app(3), 0, "", today).due_in_days, 4)
        self.assertEqual(ev(app(7), 0, "", today).category, "due")
        self.assertEqual(ev(app(9), 1, app(2).sent_at, today).category, "already")  # 2nd not due yet (day 14)
        self.assertEqual(ev(app(14), 1, app(6).sent_at, today).category, "already")  # must wait 7 days after the 1st
        self.assertEqual(ev(app(15), 1, app(8).sent_at, today).category, "due")
        self.assertEqual(ev(app(30), 2, "", today).stage, "MAX_REACHED")
        self.assertFalse(ev(app(30), 2, "", today).can_generate)
        for status in (APPLICATION_STATUS_INTERVIEW, "SELECTED", "REJECTED", APPLICATION_STATUS_DRAFT):
            self.assertEqual(ev(app(30, status), 0, "", today).category, "no_action")

    def test_71_follow_up_generate_edit_send(self) -> None:
        app_id = self.state["app_id"]
        draft_pair = (
            "Following up on my Data Science Intern application",
            "Dear Hiring Manager,\n\nI am following up on my application for the Data Science Intern role at Acme, "
            "which I sent recently. I remain very interested in the role and thank you for your time. "
            "Please let me know if there is any update or anything else you need from me, and I would be "
            "happy to provide it.\n\nThank you for considering my application.",
        )
        with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=draft_pair) as fake:
            record = follow_up_service.generate_follow_up(app_id)
            self.assertEqual(fake.call_count, 1)
        self.assertEqual(record.follow_up_number, 1)
        self.assertEqual(record.recipient, "Careers@acme.com")
        self.assertFalse(record.attach_resume)
        with self.assertRaises(SmartApplyError):  # a second draft needs an explicit regenerate
            follow_up_service.generate_follow_up(app_id)
        edit = follow_up_service.save_follow_up_edits(record.id, record.subject, record.body + "\nBest wishes.")
        self.assertTrue(edit.ok and edit.changed)

        self._configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "fail"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            with self.assertRaises(EmailSendError):
                follow_up_service.send_follow_up(record.id)
            self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_SENT)
            self.assertEqual(follow_up_service._summary_for(app_id, "local").sent_count, 0)

            FakeProvider.mode = "ok"
            receipt = follow_up_service.send_follow_up(record.id)
        self.assertEqual(len(FakeProvider.sent), 1)
        app = application_service.get_application(app_id)
        self.assertEqual(app.status, APPLICATION_STATUS_FOLLOW_UP)
        self.assertEqual(app.sent_at, self.state["sent_at"])  # the ORIGINAL sent date is untouched
        self.assertEqual(follow_up_service._summary_for(app_id, "local").sent_count, 1)
        self.assertEqual(receipt.follow_up_number, 1)

    def test_72_no_automatic_follow_up_for_terminal_status(self) -> None:
        app_id = self.state["app_id"]
        application_service.update_status(app_id, "Rejected")
        with self.assertRaises(SmartApplyError):
            follow_up_service.generate_follow_up(app_id, regenerate=True)
        application_service.update_status(app_id, "Follow-up")

    # ------------------------------------------------------------ dashboard

    def test_80_dashboard_counts_use_real_data(self) -> None:
        data = dashboard_service.get_dashboard()
        self.assertEqual(data.total, 1)
        self.assertEqual(data.ever_sent, 1)
        self.assertEqual(data.count(APPLICATION_STATUS_FOLLOW_UP), 1)
        self.assertEqual(data.metrics.send_rate, 1.0)
        self.assertIsNone(data.metrics.interview_rate or None)
        self.assertEqual(len(data.recent), 1)
        activity = dashboard_service.get_activity()
        self.assertEqual(activity.total_created, 1)
        self.assertEqual(activity.total_sent, 1)
        self.assertEqual(follow_up_service.count_due(), 0)

    def test_81_larger_dataset_search_sort_paging_and_counts(self) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for index in range(60):
            application_repository.add(
                Application(
                    id=f"{index:032x}", company_name=f"Company {index:02d}", recruiter_email=f"hr{index}@co{index}.com",
                    job_role="Engineer" if index % 2 else "Analyst", created_at=now, updated_at=now,
                )
            )
        self.assertEqual(application_service.get_history_summary().total, 61)
        self.assertEqual(application_service.count_applications(query="engineer"), 30)
        page1 = application_service.list_applications(sort="Company A–Z", limit=20, offset=0)
        page2 = application_service.list_applications(sort="Company A–Z", limit=20, offset=20)
        self.assertEqual(len(page1), 20)
        self.assertFalse({a.id for a in page1} & {a.id for a in page2})  # stable, non-overlapping pages
        self.assertEqual(page1[0].company_name, "Acme")
        self.assertEqual(application_service.list_applications(status="Draft", limit=100)[0].status, "DRAFT")

    def test_82_read_scope_cache_never_returns_stale_data(self) -> None:
        app_id = "0" * 31 + "1"
        with perf.read_scope():
            self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_DRAFT)
            application_service.update_status(app_id, "Rejected")
            self.assertEqual(application_service.get_application(app_id).status, "REJECTED")

    # ----------------------------------------------------- deletion integrity

    def test_90_resume_archive_delete_and_cascade(self) -> None:
        outcome = resume_service.remove_resume(self.state["resume_a"])  # used by an application
        self.assertEqual(outcome.action, "archived")
        archived = resume_service.get_resume(self.state["resume_a"])
        self.assertFalse(archived.is_active)
        self.assertTrue(resume_service.resume_file_exists(archived))  # history keeps its file
        self.assertEqual(application_service.get_application(self.state["app_id"]).resume_id, self.state["resume_a"])
        self.assertTrue(email_draft_service.get_attachment(application_service.get_application(self.state["app_id"])).exists)

        path_b = resume_service.get_resume_path(resume_service.get_resume(self.state["resume_b"]))
        self.assertEqual(resume_service.remove_resume(self.state["resume_b"]).action, "deleted")
        self.assertFalse(path_b.exists())  # unused: file really removed

    def test_91_deleting_application_cascades_but_keeps_resumes(self) -> None:
        app_id = self.state["app_id"]
        self.assertTrue(application_service.delete_application(app_id))
        with connection() as conn:
            for table in ("jd_analyses", "generated_emails", "sent_emails", "follow_ups"):
                count = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE application_id = ?", (app_id,)).fetchone()[0]
                self.assertEqual(count, 0, table)
        self.assertIsNotNone(resume_service.get_resume(self.state["resume_a"]))  # the resume is never deleted

    def test_92_secrets_never_reach_the_log(self) -> None:
        import logging

        from core.logging_setup import RedactingFormatter

        os.environ["GROQ_API_KEY"] = "gsk_" + "A" * 24
        os.environ["SMTP_PASSWORD"] = "hunter2-hunter2"
        formatter = RedactingFormatter("%(message)s")
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "key=%s pw=%s", (os.environ["GROQ_API_KEY"], "hunter2-hunter2"), None)
        out = formatter.format(record)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("A" * 24, out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
