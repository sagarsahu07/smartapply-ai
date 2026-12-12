"""Phase 5 reliability tests: what happens when sending and recording disagree.

The worst failure of an email tool is a DUPLICATE email to a recruiter. These tests prove:
  * an email the server accepted but whose "sent" status could not be saved is never sent a second time;
  * a repeated / re-entrant click while a send is running cannot send twice;
  * a single transient database error while recording is retried and hidden from the user;
  * the same holds for follow-ups.

SMTP is replaced by FakeProvider (no network, no real email). The database is a temporary file.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import _support

_support.isolate()

from core.errors import EmailSendError, StorageError  # noqa: E402
from core.models import APPLICATION_STATUS_DRAFT, APPLICATION_STATUS_SENT  # noqa: E402
from db.database import connection  # noqa: E402
from services import (  # noqa: E402
    application_service,
    email_generation_service,
    email_sending_service,
    follow_up_service,
    profile_service,
    resume_intelligence,
)
from tests.test_services_smoke import GOOD_DRAFT, JD_TEXT, FakeProvider  # noqa: E402

FOLLOW_UP_DRAFT = (
    "Following up on my Data Science Intern application",
    "Dear Hiring Manager,\n\nI am following up on my application for the Data Science Intern role at Acme, "
    "which I sent recently. I remain very interested in the role and thank you for your time. "
    "Please let me know if there is any update or anything else you need from me, and I would be "
    "happy to provide it.\n\nThank you for considering my application.",
)


class SendReliability(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "TOKEN_ENCRYPTION_KEY", "EMAIL_PROVIDER"):
            os.environ.pop(name, None)
        os.environ.update(
            GROQ_API_KEY="test-key-for-mocks-only", SMTP_HOST="smtp.example.test", SMTP_PORT="587",
            SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="not-a-real-password",
        )
        profile_service.reset_profile()
        application_service.delete_all_applications()
        outcome = profile_service.save_profile_form({
            "full_name": "Jane Doe", "email": "jane.doe@example.com", "phone": "+91 98765 43210",
            "education": [{"degree": "B.Tech", "field_of_study": "Computer Science", "institution": "Example University", "graduation": "2026"}],
            "skills": ["Python", "SQL", "Pandas"],
        })
        self.assertTrue(outcome.ok, outcome)
        resume = resume_intelligence.save_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "Main CV").save.record
        created = application_service.create_application({
            "company_name": "Acme", "job_role": "Data Science Intern", "recruiter_email": "careers@acme.com",
            "job_description": JD_TEXT, "email_style": "Professional", "resume_id": resume.id,
        })
        self.assertTrue(created.ok, created)
        self.app_id = application_service.list_applications()[0].id
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT):
            email_generation_service.generate_email(application_service.get_application(self.app_id))
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        patch = mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider)
        patch.start()
        self.addCleanup(patch.stop)
        no_wait = mock.patch("time.sleep", lambda _s: None)  # the recording retry waits 0.3 s
        no_wait.start()
        self.addCleanup(no_wait.stop)
        self.addCleanup(email_sending_service._unrecorded.clear)
        self.addCleanup(follow_up_service._unrecorded.clear)

    def tearDown(self) -> None:
        profile_service.reset_profile()
        application_service.delete_all_applications()

    # ------------------------------------------------------------ applications

    def test_sent_but_not_recorded_is_never_sent_twice(self) -> None:
        with mock.patch.object(email_sending_service.send_repository, "mark_sent", side_effect=StorageError("disk full")) as mark:
            with self.assertRaises(EmailSendError) as ctx:
                email_sending_service.send_application(self.app_id)
        self.assertEqual(ctx.exception.category, "record")
        self.assertEqual(mark.call_count, 2)  # one retry, then give up
        self.assertEqual(len(FakeProvider.sent), 1)  # the server DID accept it
        self.assertIn("sent", ctx.exception.user_message.lower())  # the user is told it went out
        # the database still says DRAFT, but a second click must not send again
        self.assertEqual(application_service.get_application(self.app_id).status, APPLICATION_STATUS_DRAFT)
        with self.assertRaises(EmailSendError) as again:
            email_sending_service.send_application(self.app_id)
        self.assertEqual(again.exception.category, "duplicate")
        self.assertEqual(len(FakeProvider.sent), 1)

    def test_one_transient_recording_error_is_retried_and_invisible(self) -> None:
        real = email_sending_service.send_repository.mark_sent
        calls: list[int] = []

        def flaky(record):
            calls.append(1)
            if len(calls) == 1:
                raise StorageError("database is locked")
            return real(record)

        with mock.patch.object(email_sending_service.send_repository, "mark_sent", side_effect=flaky):
            receipt = email_sending_service.send_application(self.app_id)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(FakeProvider.sent), 1)
        self.assertEqual(application_service.get_application(self.app_id).status, APPLICATION_STATUS_SENT)
        self.assertEqual(application_service.get_application(self.app_id).sent_at, receipt.sent_at)

    def test_reentrant_send_while_one_is_running_is_refused(self) -> None:
        inner: list[Exception] = []

        class Reentrant(FakeProvider):
            def send(self, message) -> None:
                try:  # a second click arriving while the first send is still talking to the server
                    email_sending_service.send_application(self_app_id)
                except EmailSendError as exc:
                    inner.append(exc)
                super().send(message)

        self_app_id = self.app_id
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", Reentrant):
            email_sending_service.send_application(self.app_id)
        self.assertEqual(len(inner), 1)
        self.assertEqual(inner[0].category, "duplicate")
        self.assertEqual(len(FakeProvider.sent), 1)  # exactly one email left the building

    def test_failed_send_releases_the_lock_so_the_user_can_retry(self) -> None:
        FakeProvider.mode = "fail"
        with self.assertRaises(EmailSendError):
            email_sending_service.send_application(self.app_id)
        self.assertEqual(application_service.get_application(self.app_id).status, APPLICATION_STATUS_DRAFT)
        FakeProvider.mode = "ok"
        email_sending_service.send_application(self.app_id)  # not stuck "in progress"
        self.assertEqual(len(FakeProvider.sent), 1)
        self.assertEqual(application_service.get_application(self.app_id).status, APPLICATION_STATUS_SENT)

    # -------------------------------------------------------------- follow-ups

    def _follow_up_draft(self):
        email_sending_service.send_application(self.app_id)
        FakeProvider.sent = []
        old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec="seconds")
        with connection() as conn:
            conn.execute("UPDATE applications SET sent_at=? WHERE id=?", (old, self.app_id))
        with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=FOLLOW_UP_DRAFT):
            return follow_up_service.generate_follow_up(self.app_id)

    def test_follow_up_sent_but_not_recorded_is_never_sent_twice(self) -> None:
        draft = self._follow_up_draft()
        with mock.patch.object(follow_up_service.follow_up_repository, "mark_sent", side_effect=StorageError("disk full")) as mark:
            with self.assertRaises(EmailSendError) as ctx:
                follow_up_service.send_follow_up(draft.id)
        self.assertEqual(ctx.exception.category, "record")
        self.assertEqual(mark.call_count, 2)
        self.assertEqual(len(FakeProvider.sent), 1)
        with self.assertRaises(EmailSendError) as again:
            follow_up_service.send_follow_up(draft.id)
        self.assertEqual(again.exception.category, "duplicate")
        self.assertEqual(len(FakeProvider.sent), 1)

    def test_follow_up_reentrant_send_is_refused_and_failure_releases_the_lock(self) -> None:
        draft = self._follow_up_draft()
        inner: list[Exception] = []

        class Reentrant(FakeProvider):
            def send(self, message) -> None:
                try:
                    follow_up_service.send_follow_up(draft_id)
                except EmailSendError as exc:
                    inner.append(exc)
                super().send(message)

        draft_id = draft.id
        FakeProvider.mode = "fail"  # first a failure: must leave the draft sendable
        with self.assertRaises(EmailSendError):
            follow_up_service.send_follow_up(draft.id)
        self.assertEqual(FakeProvider.sent, [])
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", Reentrant):
            FakeProvider.mode = "ok"
            follow_up_service.send_follow_up(draft.id)
        self.assertEqual([e.category for e in inner], ["duplicate"])
        self.assertEqual(len(FakeProvider.sent), 1)
        self.assertEqual(application_service.get_application(self.app_id).status, "FOLLOW_UP")


SECRET_SMTP = "hunter2-smtp-secret-pw"
SECRET_GROQ = "gsk_AbCdEf0123456789SecretGroqKeyValue"


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())
        if record.exc_info:  # tracebacks are formatted into log files too
            self.messages.append(logging.Formatter().formatException(record.exc_info))


class SecretLeakChecks(unittest.TestCase):
    """A library error that CONTAINS the real SMTP password / Groq key must reach neither logs nor the user."""

    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "TOKEN_ENCRYPTION_KEY", "EMAIL_PROVIDER"):
            os.environ.pop(name, None)
        os.environ.update(
            GROQ_API_KEY=SECRET_GROQ, SMTP_HOST="smtp.example.test", SMTP_PORT="587",
            SMTP_USERNAME="sender@example.com", SMTP_PASSWORD=SECRET_SMTP,
        )
        self.capture = _Capture()
        root = logging.getLogger("smartapply")
        root.addHandler(self.capture)
        self.addCleanup(root.removeHandler, self.capture)
        self._level = root.level
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, self._level)

    def assert_clean(self, *texts: str) -> None:
        everything = "\n".join([*self.capture.messages, *texts])
        for secret in (SECRET_SMTP, SECRET_GROQ):
            self.assertNotIn(secret, everything)
        self.assertGreater(len(self.capture.messages), 0)  # something WAS logged (the check isn't vacuous)

    def _provider(self):
        from services.email_provider import SMTPEmailProvider, smtp_config_from_settings
        from core.config import get_settings

        return SMTPEmailProvider(smtp_config_from_settings(get_settings()))

    def test_smtp_errors_containing_the_password_do_not_leak(self) -> None:
        errors = [
            smtplib.SMTPAuthenticationError(535, f"5.7.8 bad credentials for password {SECRET_SMTP}".encode()),
            smtplib.SMTPRecipientsRefused({"a@b.com": (550, f"no such user {SECRET_SMTP}".encode())}),
            smtplib.SMTPResponseException(554, f"rejected {SECRET_SMTP}".encode()),
            smtplib.SMTPException(f"weird failure {SECRET_SMTP}"),
            ssl.SSLError(f"handshake failed {SECRET_SMTP}"),
            OSError(f"network down {SECRET_SMTP}"),
        ]
        for error in errors:
            class Server:
                def __init__(self, *a, **k): pass
                def ehlo(self): pass
                def starttls(self, **k): pass
                def close(self): pass
                def __enter__(self): return self
                def __exit__(self, *e): return False
                def login(self, user, password): raise error

            with mock.patch("smtplib.SMTP", Server):
                with self.assertRaises(EmailSendError) as ctx:
                    self._provider().check_connection()
            self.assert_clean(ctx.exception.user_message, str(ctx.exception), repr(ctx.exception))

    def test_llm_errors_containing_the_api_key_do_not_leak(self) -> None:
        from core.chains import email as email_chain
        from core.errors import SmartApplyError

        class Exploding:
            def invoke(self, _messages):
                raise RuntimeError(f"401 Unauthorized: invalid api key {SECRET_GROQ}")

        with mock.patch.object(email_chain, "get_llm", return_value=Exploding()):
            with self.assertRaises(SmartApplyError) as ctx:
                email_chain.request_email_draft("facts", "Professional", False)
        self.assert_clean(ctx.exception.user_message, str(ctx.exception), repr(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)  # the original exception (with the key) is not chained on

    def test_smtp_uses_verified_tls(self) -> None:
        seen: dict = {}

        class Server:
            def __init__(self, *a, **k): pass
            def ehlo(self): pass
            def close(self): pass
            def starttls(self, context=None): seen["context"] = context
            def __enter__(self): return self
            def __exit__(self, *e): return False
            def login(self, user, password): pass

        with mock.patch("smtplib.SMTP", Server):
            self._provider().check_connection()
        context = seen["context"]
        self.assertIsNotNone(context)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)  # the server certificate is checked
        self.assertTrue(context.check_hostname)  # ... and must match the host name


if __name__ == "__main__":
    unittest.main()
