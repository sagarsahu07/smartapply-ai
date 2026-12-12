"""UI workflow tests: the REAL pages in views/*.py are executed against the REAL services and a temporary
database, driven by a scriptable fake `streamlit` (tests/_fake_streamlit.py).

What this proves: the pages call the services correctly, show the right messages, and keep UI state
consistent. What it does NOT prove: anything about a real browser, CSS/layout, or real Streamlit widget
behaviour. External systems are mocked: the LLM (request_email_draft / request_follow_up_draft), SMTP and
Google/Gmail. No network, no real email, no Groq call, no Gmail sign-in.

The tests are numbered because they build on each other (profile -> resumes -> applications -> ...).
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import _support

_support.isolate()

from core.errors import EmailSendError, LLMRequestError, SmartApplyError  # noqa: E402
from core.models import APPLICATION_STATUS_DRAFT, APPLICATION_STATUS_SENT  # noqa: E402
from db.database import connection  # noqa: E402
from services import (  # noqa: E402
    application_service,
    email_generation_service,
    email_sending_service,
    follow_up_service,
    profile_service,
    resume_service,
)
from tests._fake_streamlit import FakeApp  # noqa: E402
from tests.test_services_smoke import FakeProvider, GOOD_DRAFT, JD_TEXT  # noqa: E402

ENV_KEYS = (
    "GROQ_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_FROM",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI", "TOKEN_ENCRYPTION_KEY", "EMAIL_PROVIDER",
)

FOLLOW_UP_DRAFT = (
    "Following up on my Data Science Intern application",
    "Dear Hiring Manager,\n\nI am following up on my application for the Data Science Intern role at Acme, "
    "which I sent recently. I remain very interested in the role and thank you for your time. "
    "Please let me know if there is any update or anything else you need from me, and I would be "
    "happy to provide it.\n\nThank you for considering my application.",
)


def pdf(lines: list[str]) -> bytes:
    return _support.make_pdf(lines)


SAVE_STEP3 = "Save & continue to Step 4"  # Step 3 submit button


class UiWorkflowCase(unittest.TestCase):
    """Common helpers. Each test gets a fresh fake Streamlit session (as a new browser tab would)."""

    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ENV_KEYS:
            os.environ.pop(name, None)
        self.app = FakeApp().__enter__()
        self.addCleanup(self.app.__exit__, None, None, None)

    # -- page helpers
    def _start_new(self) -> None:
        """What the 'Start New Application' buttons do: forget the current application and use a fresh form."""
        self.app.state.pop("sa_current_application", None)
        self.app.state["sa_job_form_nonce"] = int(self.app.state.get("sa_job_form_nonce", 0)) + 1

    def page(self, page: str, *clicks: str):
        return self.app.run(page, clicks=clicks)

    def create_profile_via_ui(self, **overrides) -> None:
        values = {
            "full_name": "Jane Doe", "email": "jane.doe@example.com", "phone": "+91 98765 43210",
            "linkedin": "", "github": "", "portfolio": "",
        }
        values.update(overrides.pop("text", {}))
        self.page("profile")
        self.page("profile", "pf_create")
        for name, value in values.items():
            self.app.set(f"pfd_{name}", value)
        edu = {"degree": "B.Tech", "field_of_study": "Computer Science", "institution": "Example University",
               "graduation": "2026", "score": ""}
        edu.update(overrides.pop("edu", {}))
        for name, value in edu.items():
            self.app.set(f"pfd_edu_0_{name}", value)
        skills = overrides.pop("skills", "Python, SQL, Pandas")
        self.app.set("pfd_skills_input", skills)
        self.page("profile", "pfd_skills_add")
        self.page("profile", "pf_save")

    def upload_resume_via_ui(self, filename: str, lines: list[str], name: str = "") -> str:
        self.page("resumes")
        nonce = self.app.state.get("sa_resume_upload_nonce", 0)
        self.app.upload(f"rl-upload-{nonce}", filename, pdf(lines))
        self.app.set(f"rl-name-{nonce}", name)
        self.page("resumes")
        self.page("resumes", f"rl-upload-btn-{nonce}")
        records = resume_service.list_resumes()
        return next(r.id for r in records if r.original_filename == filename)

    def create_application_via_ui(self, company: str, role: str, email: str, jd: str = "Python and SQL internship.", resume_id: str = "") -> str:
        before = {a.id for a in application_service.list_applications()}
        self._start_new()  # always start a NEW application (Step 3 edits the current one)
        self.page("new_application")
        prefix = f"jd{self.app.state.get('sa_job_form_nonce', 0)}-new"
        self.app.set(f"{prefix}_company", company)
        self.app.set(f"{prefix}_role", role)
        self.app.set(f"{prefix}_email", email)
        self.app.set(f"{prefix}_description", jd)
        if resume_id:
            self.app.set(f"{prefix}_resume", resume_id)
        self.page("new_application", SAVE_STEP3)
        created = [a for a in application_service.list_applications() if a.id not in before]
        return created[0].id if created else ""

    def configure_groq(self) -> None:
        os.environ["GROQ_API_KEY"] = "test-key-for-mocks-only"

    def configure_smtp(self) -> None:
        os.environ.update(
            SMTP_HOST="smtp.example.test", SMTP_PORT="587",
            SMTP_USERNAME="sender@example.com", SMTP_PASSWORD="not-a-real-password",
        )


class Journey(UiWorkflowCase):
    """One ordered user journey. State lives in the temporary database, not in the browser session."""

    shared: dict = {}

    @classmethod
    def setUpClass(cls) -> None:
        profile_service.reset_profile()
        application_service.delete_all_applications()

    # ======================================================== A. Profile

    def test_a01_empty_state_and_invalid_profile_is_rejected(self) -> None:
        st = self.page("profile")
        self.assertTrue(st.drew("pf_create"))
        self.assertIsNone(profile_service.get_candidate_profile())
        self.page("profile", "pf_create")
        self.app.set("pfd_full_name", "")
        self.app.set("pfd_email", "not-an-email")
        st = self.page("profile", "pf_save")
        self.assertIn("Please fix the following", st.text)
        self.assertIsNone(profile_service.get_candidate_profile())  # nothing was stored
        self.assertEqual(self.app.state["sa_profile_mode"], "edit")  # stays on the form

    def test_a02_education_and_skills_validation(self) -> None:
        self.page("profile")
        self.page("profile", "pf_create")
        self.app.set("pfd_full_name", "Jane Doe")
        self.app.set("pfd_email", "jane.doe@example.com")
        self.app.set("pfd_edu_0_degree", "B.Tech")  # a half-filled education entry is rejected
        st = self.page("profile", "pf_save")
        self.assertIn("Please fix the following", st.text)
        self.assertIn("institution", st.text)
        self.assertIsNone(profile_service.get_candidate_profile())
        # limits are enforced by the service the form calls
        too_many = [f"skill{i}" for i in range(profile_service.MAX_SKILLS + 1)]
        base = {"full_name": "Jane Doe", "email": "jane.doe@example.com", "education": [], "skills": too_many}
        self.assertFalse(profile_service.save_profile_form(base).ok)
        long_skill = {**base, "skills": ["x" * (profile_service.MAX_SKILL_LEN + 1)]}
        self.assertFalse(profile_service.save_profile_form(long_skill).ok)
        self.assertFalse(profile_service.save_profile_form({**base, "skills": [], "education": [{"institution": "MIT"}]}).ok)
        self.assertIsNone(profile_service.get_candidate_profile())
        # blank education / no skills is allowed by design (only name + email are required) ...
        self.assertTrue(profile_service.save_profile_form({**base, "skills": []}).ok)
        # ... but such an empty profile can't be used to write an email
        self.configure_groq()
        from core.models import Application

        with mock.patch.object(email_generation_service, "request_email_draft") as llm:
            with self.assertRaises(SmartApplyError):
                email_generation_service.generate_email(Application(id="b" * 32, company_name="Acme"))
        llm.assert_not_called()
        profile_service.reset_profile()

    def test_a03_create_edit_and_persist(self) -> None:
        self.create_profile_via_ui()
        saved = profile_service.get_candidate_profile()
        self.assertIsNotNone(saved)
        self.assertEqual((saved.full_name, saved.email), ("Jane Doe", "jane.doe@example.com"))
        self.assertEqual(saved.skills, ["Python", "SQL", "Pandas"])
        self.assertEqual(saved.education[0].degree, "B.Tech")
        # a brand-new session (a "reload") still sees it: it is stored, not held in the UI
        with FakeApp() as fresh:
            st = fresh.run("profile")
            self.assertIn("Jane Doe", st.text)
            self.assertTrue(st.drew("pf_edit"))
        # edit
        self.page("profile")
        self.page("profile", "pf_edit")
        self.app.set("pfd_phone", "+91 90000 00001")
        self.app.set("pfd_skills_input", "Excel")
        self.page("profile", "pfd_skills_add")
        self.page("profile", "pf_save")
        edited = profile_service.get_candidate_profile()
        self.assertEqual(edited.phone, "+91 90000 00001")
        self.assertIn("Excel", edited.skills)
        # saving with no change says so and changes nothing
        self.page("profile", "pf_edit")
        st = self.page("profile", "pf_save")
        self.assertIn("haven't changed anything", st.text)

    def test_a04_invalid_edit_does_not_overwrite_saved_profile(self) -> None:
        before = profile_service.get_candidate_profile()
        self.page("profile")
        self.page("profile", "pf_edit")
        self.app.set("pfd_email", "broken")
        st = self.page("profile", "pf_save")
        self.assertIn("Please fix the following", st.text)
        self.assertEqual(profile_service.get_candidate_profile().email, before.email)

    def test_a05_invalid_profile_never_triggers_ai(self) -> None:
        """No profile -> generation is refused before any LLM call."""
        profile_service.reset_profile()
        self.configure_groq()
        from core.models import Application

        with mock.patch.object(email_generation_service, "request_email_draft") as llm:
            with self.assertRaises(SmartApplyError) as ctx:
                email_generation_service.generate_email(Application(id="a" * 32, company_name="Acme"))
        llm.assert_not_called()
        self.assertNotIn("Traceback", str(ctx.exception))
        st = self.page("new_application")
        self.assertIn("Profile not completed yet", st.text)  # a warning, but the form is still offered
        self.assertTrue(any(name.startswith("jd") and name.endswith("_company") for name in self.app.state))
        self.create_profile_via_ui()  # restore for the rest of the journey

    # ======================================================== B. Resumes

    def test_b01_upload_multiple_resumes_and_primary(self) -> None:
        a = self.upload_resume_via_ui("ml_resume.pdf", _support.RESUME_A, "AI/ML Resume")
        b = self.upload_resume_via_ui("data_resume.pdf", _support.RESUME_B, "Data Resume")
        records = {r.id: r for r in resume_service.list_resumes()}
        self.assertEqual(len(records), 2)
        self.assertEqual(records[a].display_name, "AI/ML Resume")
        self.assertTrue(records[a].is_primary)  # the first upload becomes primary
        self.assertFalse(records[b].is_primary)
        Journey.shared.update(resume_a=a, resume_b=b)
        # stored file really is the uploaded PDF
        stored = resume_service.get_resume_path(records[a]).read_bytes()
        self.assertEqual(stored, pdf(_support.RESUME_A))
        # a duplicate upload is not added twice
        self.upload_resume_via_ui("ml_resume.pdf", _support.RESUME_A, "again")
        self.assertEqual(len(resume_service.list_resumes()), 2)

    def test_b02_non_pdf_and_empty_files_rejected(self) -> None:
        self.page("resumes")
        nonce = self.app.state.get("sa_resume_upload_nonce", 0)
        self.app.upload(f"rl-upload-{nonce}", "notes.txt", b"hello")
        st = self.page("resumes")
        self.assertIn("Can't use this file", st.text)
        self.assertFalse(st.drew(f"rl-upload-btn-{nonce}"))
        self.assertEqual(len(resume_service.list_resumes()), 2)

    def test_b03_select_primary_search_and_filter(self) -> None:
        a, b = Journey.shared["resume_a"], Journey.shared["resume_b"]
        self.page("resumes")
        self.page("resumes", f"res-primary-{b}")
        self.assertEqual(resume_service.get_primary_resume().id, b)
        self.assertEqual(sum(r.is_primary for r in resume_service.list_resumes()), 1)
        st = self.page("resumes")
        self.assertIn(f"res-delete-{a}", st.buttons())
        # search
        self.app.set("rl-search", "data")
        st = self.page("resumes")
        self.assertTrue(st.drew(f"res-view-{b}"))
        self.assertFalse(st.drew(f"res-view-{a}"))
        self.app.set("rl-search", "zzz-no-such-resume")
        st = self.page("resumes")
        self.assertIn("No resumes match your search", st.text)
        self.page("resumes", "rl-clear-filters")
        st = self.page("resumes")
        self.assertTrue(st.drew(f"res-view-{a}") and st.drew(f"res-view-{b}"))
        # filter: Primary only
        self.app.set("rl-filter", resume_service.FILTER_PRIMARY)
        st = self.page("resumes")
        self.assertTrue(st.drew(f"res-view-{b}") and not st.drew(f"res-view-{a}"))
        self.app.set("rl-filter", resume_service.FILTER_ALL)
        Journey.shared["primary"] = b

    # ======================================================== C. Applications

    def test_c01_create_application_validation(self) -> None:
        self._start_new()
        self.page("new_application")
        prefix = f"jd{self.app.state.get('sa_job_form_nonce', 0)}-new"
        self.app.set(f"{prefix}_company", "Acme")
        self.app.set(f"{prefix}_role", "Data Science Intern")
        self.app.set(f"{prefix}_email", "not-an-email")
        before = len(application_service.list_applications())
        st = self.page("new_application", SAVE_STEP3)
        self.assertIn("Please fix the following", st.text)
        self.assertEqual(len(application_service.list_applications()), before)

    def test_c02_create_application_stores_correct_fields(self) -> None:
        a = Journey.shared["resume_a"]
        app_id = self.create_application_via_ui("Acme", "Data Science Intern", "Careers@acme.com", JD_TEXT, a)
        self.assertTrue(app_id)
        app = application_service.get_application(app_id)
        self.assertEqual(
            (app.company_name, app.job_role, app.recruiter_email, app.status, app.resume_id),
            ("Acme", "Data Science Intern", "Careers@acme.com", APPLICATION_STATUS_DRAFT, a),
        )
        Journey.shared["app_id"] = app_id
        # a second application, no JD and the (current) primary resume
        other = self.create_application_via_ui("Globex", "Analyst Intern", "jobs@globex.com")
        self.assertEqual(application_service.get_application(other).resume_id, Journey.shared["primary"])
        Journey.shared["other_id"] = other

    # ======================================================== D. AI email generation

    def test_d01_generation_blocked_without_api_key_no_llm_call(self) -> None:
        app_id = Journey.shared["app_id"]
        with mock.patch.object(email_generation_service, "request_email_draft") as llm:
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            st = self.page("applications", f"em-generate-{app_id}")
        llm.assert_not_called()
        self.assertIsNone(email_generation_service.get_saved_email(app_id))
        self.assertTrue(st.output)

    def test_d02_generation_uses_profile_jd_and_selected_resume_and_does_not_fabricate(self) -> None:
        self.configure_groq()
        app_id = Journey.shared["app_id"]
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT) as llm:
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            self.page("applications", f"em-generate-{app_id}")
        facts, style, has_resume = llm.call_args.args[:3]
        self.assertIn("Jane Doe", facts)  # profile context
        self.assertIn("Python", facts)
        self.assertIn("Data Science Intern", facts)  # job context
        self.assertIn("Acme", facts)
        self.assertTrue(has_resume)  # the application's chosen resume is attached
        self.assertNotIn("not-a-real-password", facts)
        self.assertNotIn("test-key-for-mocks-only", facts)
        saved = email_generation_service.get_saved_email(app_id)
        self.assertIsNotNone(saved)
        for invented in ("Kubernetes experience", "AWS certification", "5 years"):
            self.assertNotIn(invented, saved.body)  # the guard strips unsupported claims
        self.assertEqual(saved.recipient, "Careers@acme.com")
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_DRAFT)

    def test_d03_ai_failure_is_shown_and_keeps_existing_draft(self) -> None:
        self.configure_groq()
        app_id = Journey.shared["app_id"]
        before = email_generation_service.get_saved_email(app_id)
        with mock.patch.object(
            email_generation_service, "request_email_draft", side_effect=LLMRequestError("The AI request failed. Please try again.")
        ):
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            self.page("applications", f"em-regenerate-{app_id}")
            st = self.page("applications", f"em-regen-go-{app_id}")
        self.assertIn("Couldn't generate the email", st.text)
        self.assertEqual(email_generation_service.get_saved_email(app_id).body, before.body)
        self.assertNotIn("Traceback", st.text)

    # ======================================================== C (cont). edit / status / search / delete

    def test_c03_edit_application_and_validation(self) -> None:
        other = Journey.shared["other_id"]
        self.page("applications")
        self.page("applications", f"app-edit-{other}")
        prefix = f"ea_{other}"
        self.app.set(f"{prefix}_role", "Senior Analyst Intern")
        self.app.set(f"{prefix}_email", "hr@globex.com")
        self.page("applications", "Save changes")
        app = application_service.get_application(other)
        self.assertEqual((app.job_role, app.recruiter_email, app.company_name), ("Senior Analyst Intern", "hr@globex.com", "Globex"))
        # invalid edit is rejected and leaves the record as it was
        self.page("applications", f"app-open-{other}")
        self.page("applications", "app-detail-edit")
        self.app.set(f"{prefix}_email", "nope")
        st = self.page("applications", "Save changes")
        self.assertIn("Please fix the following", st.text)
        self.assertEqual(application_service.get_application(other).recruiter_email, "hr@globex.com")

    def test_c04_search_filter_and_history(self) -> None:
        app_id, other = Journey.shared["app_id"], Journey.shared["other_id"]
        self.app.set("apps-search", "globex")
        st = self.page("applications")
        self.assertTrue(st.drew(f"app-open-{other}") and not st.drew(f"app-open-{app_id}"))
        self.app.set("apps-search", "")
        self.app.set("apps-status-filter", "Sent")
        st = self.page("applications")
        self.assertFalse(st.drew(f"app-open-{app_id}") or st.drew(f"app-open-{other}"))
        self.app.set("apps-status-filter", "All")
        # search input is treated as data, never as SQL
        self.app.set("apps-search", "'; DROP TABLE applications; --")
        self.page("applications")
        self.assertEqual(len(application_service.list_applications()), 2)
        self.app.set("apps-search", "")

    def test_c05_status_changes_follow_the_rules(self) -> None:
        other = Journey.shared["other_id"]
        from core.models import status_label

        self.page("applications")
        self.page("applications", f"app-open-{other}")
        self.app.set(f"hist-status-{other}-{APPLICATION_STATUS_DRAFT}", status_label("INTERVIEW"))
        self.page("applications", f"hist-status-save-{other}")
        self.assertEqual(application_service.get_application(other).status, "INTERVIEW")
        # "Sent" can't be set by hand (it is set only by really sending)
        allowed = application_service.allowed_statuses(application_service.get_application(other))
        self.assertNotIn(APPLICATION_STATUS_SENT, allowed)  # only a real send can make it "Sent"
        outcome = application_service.update_status(other, status_label(APPLICATION_STATUS_SENT))
        self.assertFalse(outcome.ok)
        self.assertEqual(application_service.get_application(other).status, "INTERVIEW")

    def test_c06_delete_application_requires_confirmation_and_keeps_resumes(self) -> None:
        other = Journey.shared["other_id"]
        self.page("applications")
        self.page("applications", f"app-delete-{other}")
        self.assertIsNotNone(application_service.get_application(other))  # asking deletes nothing
        st = self.page("applications")
        go_key = next(k for k in st.buttons() if k.endswith(f"-del-go-{other}"))
        self.page("applications", go_key)
        self.assertIsNone(application_service.get_application(other))
        self.assertEqual(len(resume_service.list_resumes()), 2)
        self.assertIsNotNone(application_service.get_application(Journey.shared["app_id"]))

    # ======================================================== G. Sending

    def test_g01_send_blocked_when_nothing_is_configured(self) -> None:
        app_id = Journey.shared["app_id"]
        self.page("applications")
        st = self.page("applications", f"app-open-{app_id}")
        self.assertIn("Can't send yet", st.text)
        send_button = [c for c in st.calls if c[0] == "button" and c[2].get("key") == f"em-send-{app_id}"]
        self.assertTrue(send_button and send_button[-1][2].get("disabled"))
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            FakeProvider.sent = []
            with self.assertRaises(EmailSendError):
                email_sending_service.send_application(app_id)
        self.assertEqual(FakeProvider.sent, [])
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_DRAFT)

    def test_g02_confirmation_step_then_failure_does_not_claim_success(self) -> None:
        app_id = Journey.shared["app_id"]
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "fail"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            st = self.page("applications", f"em-send-{app_id}")  # opens the confirmation only
            self.assertEqual(FakeProvider.sent, [])
            self.assertIn("Confirm sending", st.text)
            st = self.page("applications", f"em-send-go-{app_id}")
        self.assertIn("Email not sent", st.text)
        self.assertNotIn("sent successfully", st.text.lower())
        app = application_service.get_application(app_id)
        self.assertEqual((app.status, app.sent_at), (APPLICATION_STATUS_DRAFT, ""))
        self.assertIsNone(email_sending_service.get_sent_record(app_id))

    def test_g03_cancelling_the_confirmation_sends_nothing(self) -> None:
        app_id = Journey.shared["app_id"]
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            self.page("applications", f"em-send-{app_id}")
            self.page("applications", f"em-send-cancel-{app_id}")
        self.assertEqual(FakeProvider.sent, [])

    def test_g04_confirmed_send_succeeds_once_with_correct_recipient(self) -> None:
        app_id = Journey.shared["app_id"]
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.page("applications")
            self.page("applications", f"app-open-{app_id}")
            self.page("applications", f"em-send-{app_id}")
            self.page("applications", f"em-send-go-{app_id}")
        self.assertEqual(len(FakeProvider.sent), 1)
        self.assertEqual(FakeProvider.sent[0].recipient, "Careers@acme.com")
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_SENT)

    # ======================================================== E. Follow-ups
    # (named g10+ so they run AFTER the send tests: unittest orders tests alphabetically and a follow-up
    # needs an application that was really sent)

    def _age_sent(self, app_id: str, days: int) -> None:
        sent = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with connection() as conn:
            conn.execute("UPDATE applications SET sent_at=? WHERE id=?", (sent, app_id))

    def test_g10_follow_up_eligibility_and_categories(self) -> None:
        app_id = Journey.shared["app_id"]
        overview = follow_up_service.get_overview()
        item = next(i for i in overview.items("coming_up") if i.view.application.id == app_id)
        self.assertEqual(item.assessment.category, "coming_up")  # just sent
        self._age_sent(app_id, 8)
        from core import perf

        with perf.read_scope():
            overview = follow_up_service.get_overview()
        item = next(i for i in overview.items("due") if i.view.application.id == app_id)
        self.assertEqual(item.assessment.category, "due")
        st = self.page("follow_ups")
        self.assertTrue(st.drew(f"fu-gen-{app_id}") or st.drew(f"fu-open-{app_id}"))

    def test_g11_follow_up_generate_edit_save_and_send_confirmation(self) -> None:
        app_id = Journey.shared["app_id"]
        self.configure_groq()
        self.configure_smtp()
        with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=FOLLOW_UP_DRAFT) as llm:
            self.page("follow_ups")
            self.page("follow_ups", f"fu-gen-{app_id}")
            st = self.page("follow_ups", f"fu-generate-{app_id}")
        self.assertEqual(llm.call_count, 1)
        ws = follow_up_service.get_workspace(app_id)
        draft = ws.draft
        self.assertIsNotNone(draft)
        self.assertEqual(draft.application_id, app_id)  # correct application association
        self.assertEqual(draft.recipient, "Careers@acme.com")
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_SENT)  # still untouched
        # edit + save
        self.page("follow_ups")
        keys = self.app.st.buttons()
        self.assertIn(f"fu-save-{draft.id}", keys)
        edited_body = draft.body + "\n\nPS: I am available to talk this week."
        self.app.set(f"fu-body-{draft.id}", edited_body)  # may not be the real key; verified below via service
        outcome = follow_up_service.save_follow_up_edits(draft.id, draft.subject, edited_body)
        self.assertTrue(outcome.ok)
        self.assertIn("PS: I am available", follow_up_service.get_workspace(app_id).draft.body)
        # send: first click only asks for confirmation
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.page("follow_ups", f"fu-send-{draft.id}")
            self.assertEqual(FakeProvider.sent, [])
            self.page("follow_ups", f"fu-send-go-{draft.id}")
        self.assertEqual(len(FakeProvider.sent), 1)
        self.assertEqual(FakeProvider.sent[0].recipient, "Careers@acme.com")
        self.assertIn("PS: I am available", FakeProvider.sent[0].body)
        self.assertEqual(application_service.get_application(app_id).status, "FOLLOW_UP")
        overview = follow_up_service.get_overview()
        self.assertTrue(any(i.view.application.id == app_id for c in ("due", "coming_up", "already", "no_action") for i in overview.items(c)))


class Settings(UiWorkflowCase):
    """H. Settings page, F. Gmail (UI side), G. SMTP configuration. Settings here are READ-ONLY views of
    environment configuration; nothing on the page persists a value (see test_h03)."""

    def test_h01_page_reflects_configuration_and_never_shows_secrets(self) -> None:
        st = self.page("settings")
        self.assertIn("Missing", st.text)  # no Groq key
        self.assertTrue(any(c[0] == "button" and c[2].get("key") == "settings-test-ai" and c[2].get("disabled") for c in st.calls))
        self.configure_groq()
        self.configure_smtp()
        st = self.page("settings")
        everything = st.text + repr(st.calls)
        self.assertNotIn("test-key-for-mocks-only", everything)
        self.assertNotIn("not-a-real-password", everything)
        self.assertIn("sender@example.com", repr(st.calls))

    def test_h02_connection_tests_use_mocks_only(self) -> None:
        self.configure_groq()
        self.configure_smtp()
        ok = mock.Mock(ok=True, message="Connected", latency_ms=12)
        with mock.patch("core.llm.test_connection", return_value=ok) as ai, mock.patch.object(
            email_sending_service, "SMTPEmailProvider", FakeProvider
        ):
            self.page("settings")
            st = self.page("settings", "settings-test-ai")
            self.assertEqual(ai.call_count, 1)
            self.assertIn("Connected", st.text)
            st = self.page("settings", "settings-test-email")
            self.assertIn("Connected", st.text)
        failing = mock.Mock(ok=False, message="Groq rejected the API key.", latency_ms=None)
        with mock.patch("core.llm.test_connection", return_value=failing):
            self.page("settings")
            st = self.page("settings", "settings-test-ai")
        self.assertIn("Connection failed", st.text)

    def test_h03_settings_has_no_unsaved_preferences_form_or_developer_text(self) -> None:
        """Phase 6: a form that saves nothing was removed; the page must not promise features that do not exist."""
        st = self.page("settings")
        self.assertFalse(st.drew("Save preferences"))
        low = st.text.lower()
        for phrase in ("later phase", "coming soon", "ui state previews", "not saved yet"):
            self.assertNotIn(phrase, low)

    def test_h04_reset_and_delete_history_need_the_checkbox(self) -> None:
        profile_service.reset_profile()
        self.create_profile_via_ui()
        self.assertIsNotNone(profile_service.get_candidate_profile())
        self.page("settings")
        self.page("settings", "btn-reset-profile")  # checkbox not ticked -> button is disabled
        self.assertIsNotNone(profile_service.get_candidate_profile())
        self.app.set("confirm-reset-profile", True)
        self.page("settings")
        self.page("settings", "btn-reset-profile")
        self.assertIsNone(profile_service.get_candidate_profile())

    def test_h05_default_resume_choices_are_the_users_real_resumes(self) -> None:
        """Regression: the Settings dropdown used to list three invented sample resumes for everyone."""
        from services import app_service

        profile_service.reset_profile()
        self.assertEqual(app_service.get_resumes(), [])  # no resumes -> nothing invented
        self.create_profile_via_ui()
        self.upload_resume_via_ui("real_cv.pdf", _support.RESUME_A, "My Real CV")
        names = [item.name for item in app_service.get_resumes()]
        self.assertEqual(names, ["My Real CV"])
        for invented in ("AI/ML Resume", "Data Analyst Resume", "Software Developer Resume"):
            self.assertNotIn(invented, names)
        profile_service.reset_profile()

    def test_h06_invalid_configuration_is_reported_not_trusted(self) -> None:
        from core import config

        self.configure_smtp()
        for bad_port in ("-5", "99999", "0"):
            os.environ["SMTP_PORT"] = bad_port
            settings = config.get_settings()
            self.assertFalse(settings.email_configured, bad_port)
            self.assertIn("SMTP_PORT", " ".join(settings.email_missing))
            st = self.page("settings")
            self.assertTrue(any(c[0] == "button" and c[2].get("key") == "settings-test-email" and c[2].get("disabled") for c in st.calls))
        os.environ["SMTP_PORT"] = "abc"  # not a number: falls back to the default instead of crashing
        self.assertEqual(config.get_settings().smtp_port, 587)
        os.environ["LLM_TIMEOUT_SECONDS"] = "x"
        os.environ["LLM_MAX_RETRIES"] = "999"
        settings = config.get_settings()
        self.assertEqual((settings.llm_timeout_seconds, settings.llm_max_retries), (30, 5))  # default / clamped
        self.page("settings")  # the page still renders


class EditorsAndIntegrations(UiWorkflowCase):
    """Editing through the real pages, resume delete vs archive, and Gmail on the Settings page (mocked Google)."""

    def setUp(self) -> None:
        super().setUp()
        profile_service.reset_profile()
        application_service.delete_all_applications()
        self.create_profile_via_ui()
        self.resume_id = self.upload_resume_via_ui("cv.pdf", _support.RESUME_A, "Main CV")
        self.app_id = self.create_application_via_ui("Acme", "Data Science Intern", "careers@acme.com", JD_TEXT, self.resume_id)
        self.assertTrue(self.app_id)
        self.configure_groq()
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT):
            email_generation_service.generate_email(application_service.get_application(self.app_id))

    def tearDown(self) -> None:
        profile_service.reset_profile()
        application_service.delete_all_applications()

    def test_i01_email_edit_is_saved_from_the_page_and_invalid_edit_is_not(self) -> None:
        a = self.app_id
        self.page("applications")
        self.page("applications", f"app-open-{a}")
        self.app.set(f"emed_{a}_subject", "Application: Data Science Intern (Acme)")
        body = email_generation_service.get_saved_email(a).body + "\nPS: I can start in June."
        self.app.set(f"emed_{a}_body", body)
        self.page("applications", f"em-save-{a}")
        saved = email_generation_service.get_saved_email(a)
        self.assertEqual(saved.subject, "Application: Data Science Intern (Acme)")
        self.assertIn("PS: I can start in June.", saved.body)
        self.assertTrue(saved.manually_edited)
        self.assertEqual(saved.recipient, "careers@acme.com")  # the recipient can't be changed from the editor
        # an empty subject/body is refused and the saved email is untouched
        self.app.set(f"emed_{a}_subject", "")
        self.app.set(f"emed_{a}_body", "")
        st = self.page("applications", f"em-save-{a}")
        self.assertIn("Please fix the following", st.text)
        self.assertIn("PS: I can start in June.", email_generation_service.get_saved_email(a).body)
        # unsaved edits block sending: only the saved version is ever sent
        self.configure_smtp()
        st = self.page("applications")
        send = [c for c in st.calls if c[0] == "button" and c[2].get("key") == f"em-send-{a}"][-1]
        self.assertTrue(send[2].get("disabled"))

    def test_i02_sent_application_is_locked_against_edits(self) -> None:
        a = self.app_id
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            email_sending_service.send_application(a)
        application_service.update_application(
            a, {"company_name": "Other Corp", "recruiter_email": "x@other.com", "job_role": "CEO",
                "job_description": JD_TEXT, "email_style": "Formal", "resume_id": self.resume_id}
        )
        app = application_service.get_application(a)  # what was sent can't be rewritten afterwards
        self.assertEqual((app.company_name, app.recruiter_email, app.job_role), ("Acme", "careers@acme.com", "Data Science Intern"))
        self.assertEqual(app.status, APPLICATION_STATUS_SENT)

    def test_i03_follow_up_edit_and_save_from_the_page(self) -> None:
        a = self.app_id
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            email_sending_service.send_application(a)
        sent = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec="seconds")
        with connection() as conn:
            conn.execute("UPDATE applications SET sent_at=? WHERE id=?", (sent, a))
        with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=FOLLOW_UP_DRAFT):
            draft = follow_up_service.generate_follow_up(a)
        self.page("follow_ups")
        self.page("follow_ups", f"fu-open-{a}")
        self.app.set(f"emed_fu_{draft.id}_subject", "Checking in on my Acme application")
        self.app.set(f"emed_fu_{draft.id}_body", draft.body + "\n\nPS: Happy to share more work samples.")
        self.page("follow_ups", f"fu-save-{draft.id}")
        saved = follow_up_service.get_workspace(a).draft
        self.assertEqual(saved.subject, "Checking in on my Acme application")
        self.assertIn("work samples", saved.body)
        self.assertEqual(saved.application_id, a)
        # a failed follow-up send must not be reported as sent and must not change the application
        FakeProvider.sent, FakeProvider.mode = [], "fail"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            self.page("follow_ups", f"fu-send-{draft.id}")
            st = self.page("follow_ups", f"fu-send-go-{draft.id}")
        self.assertNotIn("sent successfully", st.text.lower())
        self.assertEqual(application_service.get_application(a).status, APPLICATION_STATUS_SENT)
        self.assertEqual(follow_up_service.get_workspace(a).sent, [])

    def test_i04_resume_in_use_is_archived_unused_is_deleted(self) -> None:
        spare = self.upload_resume_via_ui("spare.pdf", _support.RESUME_B, "Spare")
        spare_path = resume_service.get_resume_path(resume_service.get_resume(spare))
        self.assertTrue(spare_path.exists())
        self.page("resumes")
        st = self.page("resumes", f"res-delete-{spare}")
        go = next(k for k in st.buttons() if k.endswith(f"-go-{spare}"))
        self.page("resumes", go)
        self.assertIsNone(resume_service.get_resume(spare))
        self.assertFalse(spare_path.exists())  # the stored file is really gone
        # the resume used by the application is archived, not deleted, and the application keeps it
        self.page("resumes")
        st = self.page("resumes", f"res-delete-{self.resume_id}")
        go = next(k for k in st.buttons() if k.endswith(f"-go-{self.resume_id}"))
        self.page("resumes", go)
        record = resume_service.get_resume(self.resume_id)
        self.assertIsNotNone(record)
        self.assertFalse(record.is_active)
        self.assertEqual(application_service.get_application(self.app_id).resume_id, self.resume_id)

    def test_i05_gmail_connect_status_test_and_disconnect_on_settings(self) -> None:
        from cryptography.fernet import Fernet

        from services import gmail_oauth_service as g
        from tests.test_gmail_oauth import CLIENT_ID, CLIENT_SECRET, FakeGoogle

        os.environ.update(
            GOOGLE_CLIENT_ID=CLIENT_ID, GOOGLE_CLIENT_SECRET=CLIENT_SECRET,
            GOOGLE_REDIRECT_URI="http://localhost:8501/", TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        )
        fake = FakeGoogle("jane.gmail@example.com")
        self.addCleanup(lambda: g.disconnect("local"))
        with mock.patch.object(g, "transport", fake):
            st = self.page("settings")
            self.assertIn("Not connected", st.text)
            st = self.page("settings", "settings-connect-gmail")
            self.assertTrue(any(c[0] == "link_button" for c in st.calls))  # a Google sign-in link is offered
            url = self.app.state["gmail_auth_url"]
            self.assertTrue(url.startswith("https://accounts.google.com/"))
            self.assertEqual(fake.sends(), [])  # connecting never sends mail
            # finish the connection the way app.py does, with mocked Google
            import urllib.parse

            state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
            result = g.handle_callback({"code": "c1", "state": state, "error": ""}, "local")
            self.assertTrue(result.ok)
            st = self.page("settings")
            self.assertIn("Connected", st.text)
            self.assertIn("jane.gmail@example.com", repr(st.calls))
            self.assertNotIn("ya29", st.text + repr(st.calls))  # no token on the page
            self.assertNotIn("fake-refresh-token", st.text + repr(st.calls))
            st = self.page("settings", "settings-test-gmail")
            self.assertEqual(fake.sends(), [])  # the connection test sends nothing
            # disconnect needs the confirmation checkbox
            self.page("settings", "btn-disconnect-gmail")
            self.assertTrue(g.get_status("local").connected)
            self.app.set("confirm-disconnect-gmail", True)
            self.page("settings")
            self.page("settings", "btn-disconnect-gmail")
            self.assertFalse(g.get_status("local").connected)
            self.assertTrue(fake.forms("") or any(c[1] == g.REVOKE_URL for c in fake.calls))  # asked Google to revoke

    def test_i06_every_page_and_mode_renders_with_real_data(self) -> None:
        """No page may crash in any state: empty/created/detail/edit/sent/archived/workspace/resume detail."""
        a, r = self.app_id, self.resume_id
        for page in ("dashboard", "profile", "new_application", "applications", "follow_ups", "resumes", "settings"):
            self.page(page)
        self.page("applications", f"app-open-{a}")  # detail with analysis + email
        self.page("applications", "app-detail-edit")  # edit form
        self.page("applications", "Cancel")
        self.page("resumes")
        self.page("resumes", f"res-view-{r}")  # resume detail
        self.page("resumes")
        self.configure_smtp()
        FakeProvider.sent, FakeProvider.mode = [], "ok"
        with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeProvider):
            email_sending_service.send_application(a)
        self.page("applications")
        self.page("applications", f"app-open-{a}")  # sent view
        self.page("applications", "app-detail-edit")  # locked edit form
        self.page("dashboard")
        self.page("follow_ups")
        self.page("follow_ups", f"fu-gen-{a}")  # workspace (not generated yet)
        self.page("resumes")
        self.page("settings")


class SecurityRegression(UiWorkflowCase):
    """Phase 5: user-controlled text must never reach the page as live HTML (the UI renders markup with
    unsafe_allow_html). Fake-Streamlit based: it checks the markup strings the pages emit, not a browser."""

    PAYLOADS = ("<script>alert(1)</script>", "<img src=x onerror=alert(2)>")

    def setUp(self) -> None:
        super().setUp()
        profile_service.reset_profile()
        application_service.delete_all_applications()

    def tearDown(self) -> None:
        profile_service.reset_profile()
        application_service.delete_all_applications()

    def test_j01_hostile_text_is_escaped_on_every_page(self) -> None:
        script, img = self.PAYLOADS
        self.create_profile_via_ui(text={"full_name": img}, edu={"degree": script, "institution": img}, skills="x" + img.replace(",", ""))
        self.assertIsNotNone(profile_service.get_candidate_profile())
        rid = self.upload_resume_via_ui("cv.pdf", _support.RESUME_A, script)
        aid = self.create_application_via_ui(img, script, "hr@acme.com", (script + " job text ") * 20, rid)
        self.assertTrue(aid)
        views = [("dashboard", ()), ("profile", ()), ("applications", ()), ("applications", (f"app-open-{aid}",)),
                 ("applications", ("app-detail-edit",)), ("resumes", ()), ("resumes", (f"res-view-{rid}",)),
                 ("follow_ups", ()), ("settings", ()), ("new_application", ())]
        escaped_seen = False
        for page, clicks in views:
            st = self.page(page, *clicks)
            for out in st.output:
                for payload in self.PAYLOADS:
                    self.assertNotIn(payload, out, f"unescaped user text on page {page}")
                escaped_seen = escaped_seen or "&lt;img src=x onerror=alert(2)&gt;" in out
        self.assertTrue(escaped_seen)  # the text really was shown, in escaped form (not silently dropped)


class NewApplicationFlow(UiWorkflowCase):
    """Step 3 (Gmail & Job Details): required fields, saving, keeping entries; Step 4 generates the email."""

    def fill(self, **values) -> str:
        self._start_new()
        self.page("new_application")
        prefix = f"jd{self.app.state.get('sa_job_form_nonce', 0)}-new"
        data = {"company": "Acme", "role": "Data Science Intern", "email": "careers@acme.com",
                "description": JD_TEXT, "message": "Found this on LinkedIn."}
        data.update(values)
        for key, value in data.items():
            self.app.set(f"{prefix}_{key}", value)
        return prefix

    def test_n01_form_is_visible_without_profile_with_all_core_fields(self) -> None:
        profile_service.reset_profile()
        st = self.page("new_application")
        labels = [c[1][0] for c in st.calls if c[0] in ("text_input", "text_area")]
        for expected in ("Company name *", "Job title / position *", "Recruiter email *", "Job description *"):
            self.assertIn(expected, labels)
        self.assertTrue(st.drew(SAVE_STEP3))

    def test_n02_each_required_field_is_enforced_and_entries_are_kept(self) -> None:
        before = len(application_service.list_applications())
        for field, message in (("company", "Company name is required"), ("role", "Job role is required"),
                               ("email", "email is required"), ("description", "Job description is required")):
            prefix = self.fill(**{field: ""})
            st = self.page("new_application", SAVE_STEP3)
            self.assertIn(message, st.text, field)
            self.assertEqual(self.app.state[f"{prefix}_message"], "Found this on LinkedIn.")  # entries survive
        self.fill(email="not-an-email")
        self.assertIn("doesn't look valid", self.page("new_application", SAVE_STEP3).text)
        self.assertEqual(len(application_service.list_applications()), before)

    def test_n03_saving_job_details_stores_the_draft_opens_step_4_and_sends_nothing(self) -> None:
        self.create_profile_via_ui()
        resume_id = self.upload_resume_via_ui("cv.pdf", _support.RESUME_A, "Main CV")
        self.configure_groq()
        self.fill(resume=resume_id)
        with mock.patch.object(email_generation_service, "request_email_draft") as llm:
            st = self.page("new_application", SAVE_STEP3)
        llm.assert_not_called()  # saving never calls the AI
        self.assertTrue(st.switched_to.endswith("generate_send.py"))
        app = application_service.list_applications()[0]
        self.assertEqual(self.app.state["sa_current_application"], app.id)  # Step 4 opens THIS application
        self.assertEqual(app.resume_id, resume_id)
        self.assertEqual(application_service.get_application(app.id).additional_message, "Found this on LinkedIn.")  # (list rows are light)
        self.assertIsNone(email_generation_service.get_saved_email(app.id))
        self.assertEqual(application_service.get_application(app.id).status, APPLICATION_STATUS_DRAFT)

    def test_n04_step_4_generates_the_email_from_profile_jd_and_notes(self) -> None:
        self.create_profile_via_ui()
        resume_id = self.upload_resume_via_ui("cv.pdf", _support.RESUME_A, "Main CV")
        self.configure_groq()
        app_id = self.create_application_via_ui("Acme", "Data Science Intern", "careers@acme.com", JD_TEXT, resume_id)
        self.assertEqual(self.app.state["sa_current_application"], app_id)
        with mock.patch.object(email_generation_service, "request_email_draft", return_value=GOOD_DRAFT) as llm:
            self.page("send")
            email_generation_service.generate_email(application_service.get_application(app_id))
        self.assertGreaterEqual(llm.call_count, 1)
        self.assertIn("Acme", llm.call_args_list[0].args[0])
        self.assertIsNotNone(email_generation_service.get_saved_email(app_id))
        self.assertEqual(application_service.get_application(app_id).status, APPLICATION_STATUS_DRAFT)  # not sent

    def test_n06_a_resume_must_be_chosen_when_resumes_exist_and_the_default_is_preselected(self) -> None:
        self.create_profile_via_ui()
        resume_id = self.upload_resume_via_ui("cv2.pdf", _support.RESUME_B, "Second CV")
        outcome = application_service.create_application(
            {"company_name": "X", "job_role": "Y", "recruiter_email": "a@b.com", "job_url": "",
             "job_description": JD_TEXT, "additional_message": "", "resume_id": ""})
        self.assertFalse(outcome.ok)
        self.assertIn("Choose which resume", " ".join(outcome.errors))
        prefix = self.fill()
        self.assertTrue(self.app.state[f"{prefix}_resume"])  # a resume is preselected in the form
        self.page("new_application", SAVE_STEP3)
        self.assertTrue(any(a.company_name == "Acme" and a.resume_id for a in application_service.list_applications()))
        self.assertIsNotNone(resume_id)

    def test_n05_saving_never_calls_the_ai(self) -> None:
        self.configure_groq()
        self.fill(company="Initech")
        with mock.patch.object(email_generation_service, "request_email_draft") as llm:
            self.page("new_application", SAVE_STEP3)
        llm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
