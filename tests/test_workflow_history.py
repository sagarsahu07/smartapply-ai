"""Four-step workflow: history statuses (Generated / Sent / Failed), duplicate-send protection, per-user isolation
and the additive database migration. Services run for real against a temporary database; the mail server and the
AI are replaced by in-memory fakes (no network, no real email)."""

from __future__ import annotations

import os
import sqlite3
import time
import unittest
from unittest import mock

from tests import _support

_support.isolate()

from core import identity  # noqa: E402
from core.errors import EmailSendError, SmartApplyError  # noqa: E402
from db.database import connection  # noqa: E402
from services import (  # noqa: E402
    application_service, auth_service, email_generation_service, email_sending_service, profile_service, resume_service,
)
from tests.test_services_smoke import GOOD_DRAFT, JD_TEXT, PROFILE, FakeProvider  # noqa: E402

SMTP_ENV = {"SMTP_HOST": "smtp.example.test", "SMTP_PORT": "587", "SMTP_USERNAME": "s@example.com", "SMTP_PASSWORD": "x-not-real"}


def make_user(name: str = "Hist User"):
    result = auth_service.sign_up(name, f"hist{time.time_ns()}@example.com", "correct horse 9", "correct horse 9", adopt_legacy=False)
    assert result.ok
    return result.user


class HistoryStatuses(unittest.TestCase):
    def setUp(self) -> None:
        self.user = make_user()
        patcher = mock.patch.dict(os.environ, {**SMTP_ENV, "GROQ_API_KEY": "gsk_test_not_real_1234567890"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(identity.sign_out)
        identity.sign_in(self.user.id, self.user.name, self.user.email)
        self.assertTrue(profile_service.save_profile_form({**PROFILE, "email": "jane@example.com"}).ok)
        resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "CV")
        outcome = application_service.create_application(
            {"company_name": "Acme", "job_role": "Intern", "recruiter_email": "hr@acme.com", "job_url": "",
             "job_description": JD_TEXT, "additional_message": "", "resume_id": resume_service.list_resumes()[0].id})
        self.assertTrue(outcome.ok, outcome.errors)
        self.app_id = outcome.application.id

    def state(self) -> str:
        return application_service.email_states(application_service.list_applications())[self.app_id]

    def generate(self) -> None:
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT):
            email_generation_service.generate_email(application_service.get_application(self.app_id))

    def test_a_new_application_has_no_email_state(self) -> None:
        self.assertEqual(self.state(), application_service.EMAIL_STATE_NONE)

    def test_b_generated_then_failed_then_sent(self) -> None:
        self.generate()
        self.assertEqual(self.state(), application_service.EMAIL_STATE_GENERATED)
        FakeProvider.sent, FakeProvider.mode = [], "fail"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            with self.assertRaises(EmailSendError):
                email_sending_service.send_application(self.app_id)
        self.assertEqual(self.state(), application_service.EMAIL_STATE_FAILED)
        self.assertEqual(FakeProvider.sent, [])
        self.assertFalse(application_service.get_application(self.app_id).was_sent)  # still a draft, can be retried
        with connection() as conn:  # only a category and a time are stored, never message text
            row = conn.execute("SELECT * FROM send_failures WHERE application_id = ?", (self.app_id,)).fetchone()
        self.assertEqual(set(row.keys()), {"application_id", "user_id", "category", "failed_at"})
        FakeProvider.mode = "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            email_sending_service.send_application(self.app_id)
        self.assertEqual(self.state(), application_service.EMAIL_STATE_SENT)
        self.assertEqual(len(FakeProvider.sent), 1)
        with connection() as conn:  # the failure marker is cleared by the successful retry
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM send_failures WHERE application_id = ?", (self.app_id,)).fetchone()[0], 0)

    def test_c_a_sent_application_can_never_be_sent_twice(self) -> None:
        self.generate()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            email_sending_service.send_application(self.app_id)
            with self.assertRaises(SmartApplyError):
                email_sending_service.send_application(self.app_id)
        self.assertEqual(len(FakeProvider.sent), 1)

    def test_d_generating_an_email_never_sends_it(self) -> None:
        FakeProvider.sent = []
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.generate()
        self.assertEqual(FakeProvider.sent, [])
        self.assertFalse(application_service.get_application(self.app_id).was_sent)

    def test_e_another_account_sees_no_states_and_cannot_send(self) -> None:
        self.generate()
        other = make_user("Other")
        identity.sign_in(other.id, other.name, other.email)
        self.assertEqual(application_service.list_applications(), [])
        FakeProvider.sent = []
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            with self.assertRaises(SmartApplyError):
                email_sending_service.send_application(self.app_id)
        self.assertEqual(FakeProvider.sent, [])

    def test_f_deleting_an_application_removes_its_failure_marker(self) -> None:
        self.generate()
        FakeProvider.mode = "fail"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            with self.assertRaises(EmailSendError):
                email_sending_service.send_application(self.app_id)
        application_service.delete_application(self.app_id)
        with connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM send_failures WHERE application_id = ?", (self.app_id,)).fetchone()[0], 0)


class WorkflowProgress(unittest.TestCase):
    def test_progress_steps_follow_real_data(self) -> None:
        from tests._fake_streamlit import FakeApp

        user = make_user("Prog User")
        with FakeApp() as app, mock.patch.dict(os.environ, SMTP_ENV):
            identity.sign_in(user.id, user.name, user.email)
            from ui import workflow

            p = workflow.get_progress()
            self.assertEqual((p.done(1), p.done(2), p.done(3), p.done(4), p.next_step), (False, False, False, False, 1))
            profile_service.save_profile_form({**PROFILE, "email": "jane@example.com"})
            resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "CV")
            p = workflow.get_progress()
            self.assertTrue(p.done(1) or p.has_profile)
            self.assertTrue(p.done(2))
            outcome = application_service.create_application(
                {"company_name": "Acme", "job_role": "Intern", "recruiter_email": "hr@acme.com", "job_url": "",
                 "job_description": JD_TEXT, "additional_message": "", "resume_id": resume_service.list_resumes()[0].id})
            workflow.set_current_application(outcome.application.id)
            p = workflow.get_progress()
            self.assertTrue(p.done(3))  # job saved and SMTP configured
            self.assertFalse(p.done(4))
            self.assertEqual(app.state["sa_current_application"], outcome.application.id)


class Migration(unittest.TestCase):
    def test_an_old_database_without_send_failures_keeps_its_rows_and_gains_the_table(self) -> None:
        import tempfile
        from pathlib import Path

        from db import database

        folder = Path(tempfile.mkdtemp(prefix="sa_mig_"))
        path = folder / "old.db"
        # Build the database the way the ORIGINAL release did: the current schema minus the new table.
        schema = database._SCHEMA
        start = schema.index("CREATE TABLE IF NOT EXISTS send_failures")
        end = schema.index(");", start) + 2
        conn = sqlite3.connect(path)
        conn.executescript(schema[:start] + schema[end:])
        conn.execute("INSERT INTO users (id, name, email, password_hash, created_at) VALUES ('u1','Old','old@example.com','h','2026-01-01')") if _has_cols(conn, "users", {"id", "name", "email", "password_hash", "created_at"}) else None
        conn.commit()
        before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='send_failures'").fetchone())
        conn.executescript(schema)  # what initialisation does on every start
        conn.commit()
        self.assertIsNotNone(conn.execute("SELECT name FROM sqlite_master WHERE name='send_failures'").fetchone())
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], before)  # nothing lost
        conn.executescript(schema)  # idempotent: running it again changes nothing
        conn.close()


def _has_cols(conn, table: str, wanted: set[str]) -> bool:
    return wanted <= {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


if __name__ == "__main__":
    unittest.main()
