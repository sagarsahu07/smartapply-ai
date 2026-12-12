"""Navigation, Dashboard, onboarding wizard and the end-to-end journey, against the fake Streamlit (not a browser)."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from tests import _support

_support.isolate()

from core import identity  # noqa: E402
from core.models import APPLICATION_STATUS_DRAFT  # noqa: E402
from services import application_service, auth_service, email_generation_service, profile_service, resume_service  # noqa: E402
from tests._fake_streamlit import FakeApp  # noqa: E402
from tests.test_services_smoke import GOOD_DRAFT, JD_TEXT, PROFILE  # noqa: E402


def new_account() -> auth_service.User:
    result = auth_service.sign_up("Nora Nav", f"nav{time.time_ns()}@example.com", "correct horse 9", "correct horse 9", adopt_legacy=False)
    assert result.ok
    return result.user


class Navigation(unittest.TestCase):
    def test_e01_sidebar_follows_the_four_step_workflow(self) -> None:
        with FakeApp():
            from ui import navigation

            titles = [route.title for route in navigation.ROUTES if route.in_sidebar]
            steps = {route.key: route.step for route in navigation.ROUTES if route.step}
        self.assertEqual(
            titles,
            ["Dashboard", "My Profile", "Upload Resume", "Gmail & Job Details", "Generate & Send", "Application History", "Account & Settings"],
        )
        self.assertEqual(steps, {"profile": 1, "resumes": 2, "connect": 3, "send": 4})
        self.assertNotIn("Follow-ups", titles)

    def test_e02_history_is_a_page_and_follow_ups_open_inside_the_dashboard(self) -> None:
        user = new_account()
        application_service.create_application(
            {"company_name": "Acme", "job_role": "Intern", "recruiter_email": "hr@acme.com", "job_url": "",
             "job_description": JD_TEXT, "additional_message": "", "resume_id": ""}, user_id=user.id)
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            from ui.navigation import go_to

            app.st.switched_to = None
            try:
                go_to("applications")  # the old name still works and lands on Application History
            except BaseException:  # noqa: BLE001 - switch_page stops the script, as in Streamlit
                pass
            self.assertTrue(app.st.switched_to.endswith("history.py"))
            self.assertIn("Acme", app.run("history").text)

            app.st.switched_to = None
            try:
                go_to("follow_ups")
            except BaseException:  # noqa: BLE001
                pass
            self.assertTrue(app.st.switched_to.endswith("dashboard.py"))
            self.assertEqual(app.state["sa_workspace"], "follow_ups")
            st = app.run("dashboard")
            self.assertTrue(st.drew("ws-back"))  # a way back is always offered
            st = app.run("dashboard", ["ws-back"])
            self.assertNotIn("sa_workspace", app.state)
            self.assertIn("Your Next Career Opportunity Starts Here.", st.text)


class DashboardPage(unittest.TestCase):
    def test_f01_new_user_sees_hero_workflow_status_cards_and_empty_history(self) -> None:
        user = new_account()
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            st = app.run("dashboard")
            self.assertIn("Your Next Career Opportunity Starts Here.", st.text)
            self.assertIn("Welcome back, Nora", st.text)
            self.assertTrue(st.drew("dash-new-application"))
            for key in ("st-profile", "st-resume", "st-gmail"):
                self.assertTrue(st.drew(key), key)
            self.assertIn("Not started", st.text)  # profile
            self.assertIn("step 0 of 4", st.text)  # progress strip
            self.assertIn("No applications yet", st.text)
            self.assertFalse(st.drew("dash-view-all"))  # nothing to list yet

    def test_f02_start_new_application_goes_to_the_first_unfinished_step(self) -> None:
        user = new_account()
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            app.run("dashboard")
            self.assertTrue(app.run("dashboard", ["dash-new-application"]).switched_to.endswith("profile.py"))  # no profile yet
            self.assertTrue(profile_service.save_profile_form({**PROFILE, "email": "jane@example.com"}).ok)
            app.run("dashboard")
            self.assertTrue(app.run("dashboard", ["dash-new-application"]).switched_to.endswith("resumes.py"))  # no resume yet
            resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "My CV")
            app.run("dashboard")
            self.assertTrue(app.run("dashboard", ["dash-new-application"]).switched_to.endswith("connect_details.py"))

    def test_f02b_status_card_buttons_open_the_right_step(self) -> None:
        user = new_account()
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            app.run("dashboard")
            for key, target in (("st-profile", "profile.py"), ("st-resume", "resumes.py"), ("st-gmail", "connect_details.py")):
                st = app.run("dashboard", [key])
                self.assertTrue((st.switched_to or "").endswith(target), key)
                app.run("dashboard")

    def test_f02c_recent_applications_follow_real_data(self) -> None:
        user = new_account()
        application_service.create_application(
            {"company_name": "TileCorp", "job_role": "Intern", "recruiter_email": "hr@tile.com", "job_url": "",
             "job_description": JD_TEXT, "additional_message": "", "resume_id": ""}, user_id=user.id)
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            st = app.run("dashboard")
            self.assertIn("TileCorp", st.text)
            self.assertIn("No email yet", st.text)  # the history badge: nothing generated or sent
            self.assertNotIn("No applications yet", st.text)
            self.assertTrue(st.drew("dash-open-" + str(_first_app_id(user.id))))

    def test_f03_dashboard_shows_only_this_users_applications(self) -> None:
        a, b = new_account(), new_account()
        application_service.create_application(
            {"company_name": "SecretCorp", "job_role": "Intern", "recruiter_email": "hr@secret.com", "job_url": "",
             "job_description": JD_TEXT, "additional_message": "", "resume_id": ""}, user_id=a.id)
        with FakeApp() as app:
            identity.sign_in(b.id, b.name, b.email)
            self.assertNotIn("SecretCorp", app.run("dashboard").text)
            identity.sign_in(a.id, a.name, a.email)
            st = app.run("dashboard")
            self.assertIn("SecretCorp", st.text)
            self.assertTrue(st.drew("dash-view-all"))


class FirstTimeJourney(unittest.TestCase):
    """Sign up -> profile -> resume -> job details (Step 3) -> generate (Step 4) -> review; nothing is sent."""

    def test_h01_full_journey_with_a_new_account(self) -> None:
        user = new_account()
        with FakeApp() as app:
            identity.sign_in(user.id, user.name, user.email)
            app.run("profile")
            self.assertTrue(profile_service.save_profile_form({**PROFILE, "email": "jane@example.com"}).ok)
            resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "My CV")
            app.run("connect_details")
            prefix = f"jd{app.state.get('sa_job_form_nonce', 0)}-new"
            for key, value in (("company", "Acme"), ("role", "Data Intern"), ("email", "careers@acme.com"), ("description", JD_TEXT)):
                app.set(f"{prefix}_{key}", value)
            st = app.run("connect_details", ["Save & continue to Step 4"])
            self.assertTrue(st.switched_to.endswith("generate_send.py"))
            saved = application_service.list_applications()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].recruiter_email, "careers@acme.com")
            self.assertEqual(app.state["sa_current_application"], saved[0].id)
            # Step 4 shows this application and offers to generate; nothing is sent
            st = app.run("generate_send")
            self.assertIn("careers@acme.com", st.text)
            with mock.patch.dict("os.environ", {"GROQ_API_KEY": "gsk_test_key_not_real_1234567890"}), mock.patch.object(
                email_generation_service, "request_email_draft", return_value=GOOD_DRAFT
            ):
                email_generation_service.generate_email(application_service.get_application(saved[0].id))
            self.assertIsNotNone(email_generation_service.get_saved_email(saved[0].id))
            self.assertEqual(application_service.get_application(saved[0].id).status, APPLICATION_STATUS_DRAFT)


if __name__ == "__main__":
    unittest.main()


def _first_app_id(user_id):
    from services import application_service as svc
    return svc.list_applications(user_id=user_id)[0].id
