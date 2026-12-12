"""Accounts, sessions, per-user isolation, legacy-data migration, onboarding and the login screens.

Mocks only: no real Streamlit, browser or Google. The login screens run against the fake Streamlit harness.
"""

from __future__ import annotations

import time
import unittest

from tests import _support

_support.isolate()

from core import config, identity  # noqa: E402
from db.database import connection  # noqa: E402
from services import application_service, auth_service, profile_service, resume_service  # noqa: E402
from tests._fake_streamlit import FakeApp  # noqa: E402
from tests.test_services_smoke import JD_TEXT, PROFILE  # noqa: E402

PW = "correct horse 9"
_counter = iter(range(10_000))


def email() -> str:
    return f"user{next(_counter)}.{time.time_ns()}@example.com"


def make_user(name: str = "Test User", adopt: bool = False) -> tuple[auth_service.User, str]:
    result = auth_service.sign_up(name, email(), PW, PW, adopt_legacy=adopt)
    assert result.ok, result.errors
    return result.user, result.recovery_code


APP = {"company_name": "Acme", "job_role": "Intern", "recruiter_email": "hr@acme.com", "job_url": "",
       "job_description": JD_TEXT, "additional_message": "", "resume_id": ""}


class SignUpAndSignIn(unittest.TestCase):
    def test_a01_signup_validation(self) -> None:
        before = auth_service.user_count()
        for args, expected in (
            (("", email(), PW, PW), "Name is required"),
            (("A", "", PW, PW), "Email is required"),
            (("A", "not-an-email", PW, PW), "doesn't look valid"),
            (("A", email(), "short", "short"), "at least 8"),
            (("A", email(), PW, PW + "x"), "don't match"),
            (("A", "same@example.com", "same@example.com", "same@example.com"), "same as your email"),
            (("A", email(), "aaaaaaaaaa", "aaaaaaaaaa"), "less repetitive"),
        ):
            result = auth_service.sign_up(*args, adopt_legacy=False)
            self.assertFalse(result.ok, args)
            self.assertIn(expected, " ".join(result.errors), args)
        self.assertEqual(auth_service.user_count(), before)

    def test_a02_password_and_recovery_code_are_stored_only_as_hashes(self) -> None:
        mail = email()
        result = auth_service.sign_up("Ada", mail, PW, PW, adopt_legacy=False)
        self.assertTrue(result.ok)
        with connection() as conn:
            row = dict(conn.execute("SELECT * FROM users WHERE email = ?", (mail,)).fetchone())
        blob = " ".join(str(v) for v in row.values())
        self.assertNotIn(PW, blob)
        self.assertNotIn(result.recovery_code.replace("-", ""), blob.replace("-", ""))
        self.assertTrue(row["password_hash"].startswith("scrypt$"))
        other = auth_service.sign_up("Bob", email(), PW, PW, adopt_legacy=False)
        with connection() as conn:
            other_hash = conn.execute("SELECT password_hash FROM users WHERE id = ?", (other.user.id,)).fetchone()[0]
        self.assertNotEqual(row["password_hash"], other_hash)  # a random salt per password

    def test_a03_duplicate_email_is_refused_case_insensitively(self) -> None:
        mail = email()
        self.assertTrue(auth_service.sign_up("One", mail, PW, PW, adopt_legacy=False).ok)
        again = auth_service.sign_up("Two", mail.upper(), PW, PW, adopt_legacy=False)
        self.assertFalse(again.ok)
        self.assertIn("already exists", " ".join(again.errors))

    def test_a04_sign_in_and_generic_errors(self) -> None:
        user, _ = make_user()
        self.assertTrue(auth_service.sign_in(user.email.upper(), PW).ok)
        wrong = auth_service.sign_in(user.email, "wrong password")
        unknown = auth_service.sign_in(email(), PW)
        self.assertFalse(wrong.ok or unknown.ok)
        self.assertEqual(wrong.errors, unknown.errors)  # no hint whether the email has an account
        self.assertFalse(auth_service.sign_in("", "").ok)

    def test_a05_lockout_after_repeated_failures(self) -> None:
        user, _ = make_user()
        for _ in range(auth_service.MAX_FAILURES):
            auth_service.sign_in(user.email, "nope nope 1")
        locked = auth_service.sign_in(user.email, PW)  # even the right password is refused while locked
        self.assertFalse(locked.ok)
        self.assertEqual(locked.errors, (auth_service.LOCKED_ERROR,))
        with connection(immediate=True) as conn:
            conn.execute("UPDATE users SET locked_until = ? WHERE id = ?", (time.time() - 1, user.id))
        self.assertTrue(auth_service.sign_in(user.email, PW).ok)

    def test_a06_unknown_email_is_throttled_too(self) -> None:
        ghost = email()
        for _ in range(auth_service.MAX_FAILURES):
            auth_service.sign_in(ghost, PW)
        self.assertEqual(auth_service.sign_in(ghost, PW).errors, (auth_service.LOCKED_ERROR,))

    def test_a07_password_reset_with_recovery_code(self) -> None:
        user, code = make_user()
        new_pw = "brand new pass 7"
        bad = auth_service.reset_password(user.email, "AAAA-BBBB-CCCC-DDDD", new_pw, new_pw)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.errors, (auth_service.GENERIC_RESET_ERROR,))
        self.assertFalse(auth_service.reset_password(user.email, code, "weak", "weak").ok)
        good = auth_service.reset_password(user.email, code.lower().replace("-", " "), new_pw, new_pw)
        self.assertTrue(good.ok)
        self.assertFalse(auth_service.sign_in(user.email, PW).ok)  # the old password is gone
        self.assertTrue(auth_service.sign_in(user.email, new_pw).ok)
        self.assertNotEqual(good.recovery_code, code)
        self.assertFalse(auth_service.reset_password(user.email, code, new_pw + "x", new_pw + "x").ok)  # a used code is dead

    def test_a08_reset_failures_are_counted_and_unknown_email_looks_the_same(self) -> None:
        user, _ = make_user()
        for _ in range(auth_service.MAX_FAILURES):
            auth_service.reset_password(user.email, "WRONG-CODE-0000-0000", PW, PW)
        self.assertEqual(
            auth_service.reset_password(user.email, "WRONG-CODE-0000-0000", PW, PW).errors, (auth_service.LOCKED_ERROR,)
        )
        self.assertEqual(
            auth_service.reset_password(email(), "WRONG-CODE-0000-0000", PW, PW).errors, (auth_service.GENERIC_RESET_ERROR,)
        )


class Isolation(unittest.TestCase):
    def setUp(self) -> None:
        self.a, _ = make_user("Alice A")
        self.b, _ = make_user("Bob B")
        self.addCleanup(lambda: setattr(identity, "_login_required", False))

    def test_b01_each_user_only_sees_their_own_records(self) -> None:
        self.assertTrue(profile_service.save_profile_form({**PROFILE, "email": "alice@example.com"}, user_id=self.a.id).ok)
        record = resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "Alice CV", user_id=self.a.id).record
        self.assertTrue(application_service.create_application({**APP, "resume_id": record.id}, user_id=self.a.id).ok)
        self.assertIsNone(profile_service.get_candidate_profile(user_id=self.b.id))
        self.assertEqual(resume_service.list_resumes(user_id=self.b.id), [])
        self.assertEqual(application_service.list_applications(user_id=self.b.id), [])
        self.assertEqual(len(application_service.list_applications(user_id=self.a.id)), 1)

    def test_b02_ids_from_another_account_are_not_reachable(self) -> None:
        created = application_service.create_application(APP, user_id=self.a.id).application
        resume = resume_service.add_resume("cv.pdf", _support.make_pdf(_support.RESUME_A), "A", user_id=self.a.id).record
        self.assertIsNone(application_service.get_application(created.id, user_id=self.b.id))
        self.assertIsNone(resume_service.get_resume(resume.id, user_id=self.b.id))
        with self.assertRaises(Exception):
            resume_service.rename_resume(resume.id, "stolen", user_id=self.b.id)
        self.assertEqual(resume_service.get_resume(resume.id, user_id=self.a.id).display_name, "A")

    def test_b03_the_signed_in_session_decides_whose_data_is_used(self) -> None:
        application_service.create_application(APP, user_id=self.a.id)
        with FakeApp():
            identity.sign_in(self.b.id, self.b.name, self.b.email)
            self.assertEqual(application_service.list_applications(), [])  # no user_id passed: the session's user
            identity.sign_in(self.a.id, self.a.name, self.a.email)
            self.assertEqual(len(application_service.list_applications()), 1)

    def test_b04_without_a_session_the_real_app_refuses_instead_of_using_a_default_user(self) -> None:
        identity.require_login()
        with FakeApp():
            with self.assertRaises(identity.NotAuthenticated):
                application_service.list_applications()
            with self.assertRaises(identity.NotAuthenticated):
                profile_service.get_candidate_profile()

    def test_b05_sign_out_and_session_expiry(self) -> None:
        with FakeApp() as app:
            identity.sign_in(self.a.id, self.a.name, self.a.email)
            app.set("some-draft", "private text")
            self.assertEqual(identity.current_user().user_id, self.a.id)
            identity.sign_out()
            self.assertIsNone(identity.current_user())
            self.assertNotIn("some-draft", app.state)  # per-user UI values are wiped
            identity.sign_in(self.a.id, self.a.name, self.a.email)
            app.state[identity.SESSION_KEY]["last"] -= identity.IDLE_TIMEOUT + 5
            self.assertIsNone(identity.current_user())  # idle too long
            identity.sign_in(self.a.id, self.a.name, self.a.email)
            app.state[identity.SESSION_KEY]["at"] -= identity.MAX_SESSION_AGE + 5
            self.assertIsNone(identity.current_user())  # absolute limit

    def test_b06_signing_in_as_someone_else_drops_the_previous_users_ui_state(self) -> None:
        with FakeApp() as app:
            identity.sign_in(self.a.id, self.a.name, self.a.email)
            app.set("sa_flash", ("success", "secret of A", None))
            identity.sign_in(self.b.id, self.b.name, self.b.email)
            self.assertNotIn("sa_flash", app.state)


class LegacyMigration(unittest.TestCase):
    def test_c01_first_account_adopts_single_user_data_and_files(self) -> None:
        profile_service.save_profile_form({**PROFILE, "email": "legacy@example.com"}, user_id="local")
        legacy_resume = resume_service.add_resume("legacy.pdf", _support.make_pdf(_support.RESUME_A), "Legacy CV", user_id="local").record
        application_service.create_application({**APP, "resume_id": legacy_resume.id}, user_id="local")
        result = auth_service.sign_up("Owner", email(), PW, PW, adopt_legacy=True)
        self.assertTrue(result.ok and result.adopted_legacy_data)
        uid = result.user.id
        self.assertEqual(profile_service.get_candidate_profile(user_id=uid).email, "legacy@example.com")
        self.assertEqual([r.display_name for r in resume_service.list_resumes(user_id=uid)], ["Legacy CV"])
        record = resume_service.get_resume(legacy_resume.id, user_id=uid)
        self.assertTrue(resume_service.resume_file_exists(record), "the PDF must have moved with the account")
        self.assertTrue(str(record.stored_path).startswith(f"{uid}/"))
        self.assertEqual(len(application_service.list_applications(user_id=uid)), 1)
        self.assertEqual(resume_service.list_resumes(user_id="local"), [])  # nothing left behind
        self.assertFalse((config.RESUME_DIR / "local").exists())

    def test_c02_a_later_account_adopts_nothing(self) -> None:
        profile_service.save_profile_form({**PROFILE, "email": "still-local@example.com"}, user_id="local")
        auth_service.sign_up("First", email(), PW, PW, adopt_legacy=False)
        result = auth_service.sign_up("Second", email(), PW, PW)  # not the first account: default is no adoption
        self.assertFalse(result.adopted_legacy_data)
        self.assertEqual(profile_service.get_candidate_profile(user_id="local").email, "still-local@example.com")
        self.assertIsNone(profile_service.get_candidate_profile(user_id=result.user.id))
        profile_service.reset_profile(user_id="local")


class LoginScreens(unittest.TestCase):
    """ui/auth_pages.py against the fake Streamlit: the forms really call the service and start a session."""

    def render(self, app: FakeApp, clicks=()):
        from ui import auth_pages

        return app.run_callable(auth_pages.render, clicks)

    def test_d01_sign_up_shows_the_recovery_code_once_then_signs_in(self) -> None:
        mail = email()
        with FakeApp() as app:
            self.render(app)
            for key, value in (("auth-up-name", "New Person"), ("auth-up-email", mail), ("auth-up-password", PW), ("auth-up-confirm", PW)):
                app.set(key, value)
            st = self.render(app, ["Create account"])
            self.assertIn("Save your recovery code", st.text)
            self.assertIsNone(identity.current_user())  # not signed in until the code is acknowledged
            st = self.render(app, ["auth-code-continue"])
            self.assertIsNone(identity.current_user())  # button disabled until the box is ticked
            app.set("auth-code-saved", True)
            self.render(app, ["auth-code-continue"])
            self.assertEqual(identity.current_user().email, mail)
            self.assertFalse(app.state.get("sa_onboarding"))  # no wizard: the sidebar steps guide the user

    def test_d02_sign_up_errors_keep_the_typed_values_and_create_nothing(self) -> None:
        before = auth_service.user_count()
        with FakeApp() as app:
            self.render(app)
            for key, value in (("auth-up-name", "X"), ("auth-up-email", "bad"), ("auth-up-password", "short"), ("auth-up-confirm", "other")):
                app.set(key, value)
            st = self.render(app, ["Create account"])
            self.assertIn("doesn't look valid", st.text)
            self.assertIn("at least 8", st.text)
            self.assertEqual(app.state["auth-up-name"], "X")
        self.assertEqual(auth_service.user_count(), before)

    def test_d03_sign_in_good_and_bad(self) -> None:
        user, _ = make_user("Signer")
        with FakeApp() as app:
            self.render(app)
            app.set("auth-in-email", user.email)
            app.set("auth-in-password", "wrong wrong 1")
            st = self.render(app, ["Sign in"])
            self.assertIn(auth_service.GENERIC_LOGIN_ERROR, st.text)
            self.assertIsNone(identity.current_user())
            app.set("auth-in-password", PW)
            self.render(app, ["Sign in"])
            self.assertEqual(identity.current_user().user_id, user.id)

    def test_d04_forgot_password_flow(self) -> None:
        user, code = make_user("Forgetful")
        with FakeApp() as app:
            self.render(app)
            for key, value in (("auth-rs-email", user.email), ("auth-rs-code", code), ("auth-rs-password", "fresh pass 42"), ("auth-rs-confirm", "fresh pass 42")):
                app.set(key, value)
            st = self.render(app, ["Reset password"])
            self.assertIn("Save your recovery code", st.text)  # a new code replaces the used one
            self.assertTrue(auth_service.sign_in(user.email, "fresh pass 42").ok)

    def test_d05_there_is_no_fake_google_sign_in_button(self) -> None:
        with FakeApp() as app:
            st = self.render(app)
            self.assertNotIn("Sign in with Google", st.text)
            self.assertNotIn("Continue with Google", st.text)


if __name__ == "__main__":
    unittest.main()


class ChangePassword(unittest.TestCase):
    def test_h01_change_password_requires_current_and_replaces_recovery_code(self) -> None:
        user, old_code = make_user()
        em = auth_service.get_user(user.id).email
        bad = auth_service.change_password(user.id, "wrong password 1", "brand new pw 7", "brand new pw 7")
        self.assertFalse(bad.ok)
        self.assertTrue(auth_service.sign_in(em, PW).ok)  # unchanged
        for current, new, confirm in ((PW, "brand new pw 7", "different 7 pw"), (PW, PW, PW), (PW, "short", "short")):
            self.assertFalse(auth_service.change_password(user.id, current, new, confirm).ok)
        ok = auth_service.change_password(user.id, PW, "brand new pw 7", "brand new pw 7")
        self.assertTrue(ok.ok)
        self.assertNotEqual(ok.recovery_code, old_code)
        self.assertFalse(auth_service.sign_in(em, PW).ok)
        self.assertTrue(auth_service.sign_in(em, "brand new pw 7").ok)
        self.assertFalse(auth_service.reset_password(em, old_code, "another pw 55 x", "another pw 55 x").ok)  # old code dead
        self.assertTrue(auth_service.reset_password(em, ok.recovery_code, "another pw 55 x", "another pw 55 x").ok)

    def test_h02_wrong_current_password_counts_towards_lockout_and_is_per_user(self) -> None:
        a, _ = make_user()
        b, _ = make_user()
        for _ in range(auth_service.MAX_FAILURES):
            auth_service.change_password(a.id, "nope nope 1", "brand new pw 7", "brand new pw 7")
        locked = auth_service.change_password(a.id, PW, "brand new pw 7", "brand new pw 7")
        self.assertFalse(locked.ok)
        self.assertTrue(auth_service.change_password(b.id, PW, "brand new pw 7", "brand new pw 7").ok)

    def test_h03_passwords_and_codes_never_reach_the_logs(self) -> None:
        import logging

        records: list[str] = []

        class Grab(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        handler, logger = Grab(), logging.getLogger("smartapply")
        logger.addHandler(handler)
        level = logger.level
        logger.setLevel(logging.DEBUG)
        try:
            user, code = make_user()
            em = auth_service.get_user(user.id).email
            auth_service.sign_in(em, "wrong password 1")
            changed = auth_service.change_password(user.id, PW, "brand new pw 7", "brand new pw 7")
            auth_service.reset_password(em, changed.recovery_code, "another pw 55 x", "another pw 55 x")
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
        blob = "\n".join(records)
        for secret in (PW, "wrong password 1", "brand new pw 7", "another pw 55 x", code, changed.recovery_code):
            self.assertNotIn(secret, blob)

    def test_h04_settings_account_form_changes_the_password(self) -> None:
        user, _ = make_user()
        em = auth_service.get_user(user.id).email
        self.addCleanup(lambda: setattr(identity, "_login_required", False))
        with FakeApp() as app:
            identity.require_login()
            identity.sign_in(user.id, user.name, em)
            app.st.session_state.update({"cp-current": PW, "cp-new": "brand new pw 7", "cp-confirm": "brand new pw 7"})
            st = app.run("settings", ["Change password"])
            self.assertIn("Password changed.", st.text)
        self.assertTrue(auth_service.sign_in(em, "brand new pw 7").ok)

    def test_h05_settings_repr_hides_secrets(self) -> None:
        text = repr(config.Settings(groq_api_key="gsk_SECRETVALUE123456", google_client_secret="GOCSPX-abcdef", token_encryption_key="KEYKEYKEY", smtp_password="pw-secret"))
        for secret in ("gsk_SECRETVALUE123456", "GOCSPX-abcdef", "KEYKEYKEY", "pw-secret"):
            self.assertNotIn(secret, text)
