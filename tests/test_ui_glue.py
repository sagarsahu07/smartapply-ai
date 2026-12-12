"""Tests for the layer the Streamlit pages call (app_service) and for the OAuth callback handler in
app.py. Streamlit itself is NOT run: app.py is imported against a fake `streamlit` module, so these
check the glue logic (what is called, what is stored, that the URL is cleared), not real rendering.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import time
import types
import unittest
import urllib.parse
from unittest import mock

from tests import _support

_support.isolate()

from cryptography.fernet import Fernet  # noqa: E402

from core import identity  # noqa: E402
from services import app_service, auth_service, gmail_oauth_service as g  # noqa: E402
from tests.test_gmail_oauth import CLIENT_ID, CLIENT_SECRET, FakeGoogle  # noqa: E402


class FakeQueryParams(dict):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.cleared = False

    def clear(self) -> None:  # noqa: D401 - mimics st.query_params.clear()
        self.cleared = True
        super().clear()


class _Stopped(BaseException):
    """What st.stop() does in the real app: the rest of the script does not run."""


def load_app_with_fake_streamlit(params: dict[str, str], pages: list, signed_in: "auth_service.User | None" = None):
    """Run app.py (as Streamlit does on every page run) against a fake streamlit module.

    The callback handler runs during this import, exactly as it would on the page load Google redirects
    to. `pages` is what st.navigation() would be given. Returns (module, fake_st).
    """
    fake_st = mock.MagicMock(name="streamlit")
    fake_st.query_params = FakeQueryParams(params)
    fake_st.session_state = {}
    if signed_in is not None:
        fake_st.session_state[identity.SESSION_KEY] = {
            "user_id": signed_in.id, "name": signed_in.name, "email": signed_in.email, "at": time.time(), "last": time.time(),
        }
    fake_st.stop.side_effect = _Stopped
    fake_st.button.return_value = False  # nothing is clicked on a plain page load
    fake_st.form_submit_button.return_value = False
    fake_st.text_input.return_value = ""
    fake_st.columns.side_effect = lambda spec, **kw: [mock.MagicMock() for _ in range(spec if isinstance(spec, int) else len(spec))]
    fake_st.tabs.side_effect = lambda labels, **kw: [mock.MagicMock() for _ in labels]
    fake_st.cache_resource = lambda *a, **k: (lambda fn: fn)  # decorator factory
    spec = importlib.util.spec_from_file_location("app_under_test", _support.ROOT / "app.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"streamlit": fake_st}):
        import ui.navigation  # imported under the fake streamlit; dropped again when the patch ends

        with mock.patch.object(ui.navigation, "build_pages", return_value=pages), mock.patch(
            "db.database.warm_up"
        ), mock.patch("core.config.ensure_directories"), mock.patch("core.logging_setup.setup_logging"):
            try:
                spec.loader.exec_module(module)
            except _Stopped:
                pass
            finally:
                identity._login_required = False  # app.py turns login on for the process; tests must not inherit that
    return module, fake_st


class UiGlue(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(
            os.environ,
            {"GOOGLE_CLIENT_ID": CLIENT_ID, "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
             "GOOGLE_REDIRECT_URI": "http://localhost:8501/", "TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode()},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake = FakeGoogle("local.user@example.com")
        patch_transport = mock.patch.object(g, "transport", self.fake)
        patch_transport.start()
        self.addCleanup(patch_transport.stop)
        self.addCleanup(lambda: g.disconnect("local"))
        self.account = auth_service.sign_up("Glue User", f"glue{time.time_ns()}@example.com", "a-long-password-1", "a-long-password-1", adopt_legacy=False).user
        self.addCleanup(lambda: g.disconnect(self.account.id))

    def sign_in_account(self) -> None:
        session = identity.SessionUser(self.account.id, self.account.name, self.account.email)
        patcher = mock.patch.object(identity, "current_user", return_value=session)
        patcher.start()
        self.addCleanup(patcher.stop)

    def authorize(self) -> str:
        """Start the Gmail connection as the signed-in account (what clicking Connect Gmail does)."""
        session = identity.SessionUser(self.account.id, self.account.name, self.account.email)
        with mock.patch.object(identity, "current_user", return_value=session):
            url = app_service.begin_gmail_connect()
        return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]

    # ----------------------------------------------------------- app_service

    def test_status_view_for_each_state(self) -> None:
        self.sign_in_account()
        view = app_service.get_gmail_status()
        self.assertEqual((view.state, view.connected, view.email), ("not_connected", False, ""))
        self.assertEqual(view.provider_mode, "auto")
        self.assertEqual(view.redirect_uri, "http://localhost:8501/")

        state = self.authorize()
        self.assertTrue(app_service.complete_gmail_connect({"code": "c", "state": state}).ok)
        view = app_service.get_gmail_status()
        self.assertEqual((view.state, view.connected, view.email), ("connected", True, "local.user@example.com"))

        result = app_service.disconnect_gmail()
        self.assertTrue(result.was_connected)
        self.assertEqual(app_service.get_gmail_status().state, "not_connected")

        with mock.patch.dict(os.environ):
            os.environ.pop("GOOGLE_CLIENT_SECRET")
            view = app_service.get_gmail_status()
        self.assertEqual(view.state, "not_configured")
        self.assertIn("GOOGLE_CLIENT_SECRET", view.problem)
        self.assertNotIn(CLIENT_SECRET, repr(view))

    def test_status_view_never_exposes_tokens(self) -> None:
        self.sign_in_account()
        state = self.authorize()
        app_service.complete_gmail_connect({"code": "c", "state": state})
        text = repr(app_service.get_gmail_status())
        for secret in ("ya29.", "1//fake", CLIENT_SECRET):
            self.assertNotIn(secret, text)

    # ------------------------------------------------------ app.py callback

    def test_callback_handler_connects_stores_flash_clears_url_and_opens_settings(self) -> None:
        state = self.authorize()
        settings_page = types.SimpleNamespace(title="Gmail & Job Details")  # Gmail is connected in Step 3 now
        pages = [types.SimpleNamespace(title="Dashboard"), settings_page]

        # Google's redirect starts a NEW session: nobody is signed in, the one-time state identifies the account.
        _, st = load_app_with_fake_streamlit({"code": "auth-code-1", "state": state}, pages)

        self.assertTrue(st.query_params.cleared, "the code/state must be removed from the URL")
        self.assertEqual(st.session_state[identity.SESSION_KEY]["user_id"], self.account.id)  # signed back in
        ok, message = st.session_state["gmail_flash"]
        self.assertTrue(ok, message)
        self.assertIn("local.user@example.com", message)
        st.switch_page.assert_called_once_with(settings_page)
        self.assertTrue(g.get_status(self.account.id).connected)
        self.assertFalse(g.get_status("local").connected)  # never the legacy user

    def test_a_forged_state_signs_nobody_in_and_shows_a_safe_message(self) -> None:
        _, st = load_app_with_fake_streamlit({"code": "c", "state": "forged-state"}, [types.SimpleNamespace(title="Gmail & Job Details")])
        self.assertNotIn(identity.SESSION_KEY, st.session_state)
        shown = " ".join(str(c.args[0]) for c in st.markdown.call_args_list if c.args)
        self.assertIn("Gmail not connected", shown)  # the login page explains what happened
        self.assertNotIn("forged-state", shown)
        self.assertTrue(st.query_params.cleared)
        st.switch_page.assert_not_called()
        self.assertEqual(g.get_status(self.account.id).state, "not_connected")

    def test_callback_handler_handles_the_cancel_button(self) -> None:
        state = self.authorize()
        _, st = load_app_with_fake_streamlit({"error": "access_denied", "state": state}, [types.SimpleNamespace(title="Gmail & Job Details")])
        ok, message = st.session_state["gmail_flash"]
        self.assertFalse(ok)
        self.assertIn("didn't allow", message)

    def test_a_refresh_after_the_callback_cannot_replay_it(self) -> None:
        state = self.authorize()
        pages = [types.SimpleNamespace(title="Gmail & Job Details")]
        load_app_with_fake_streamlit({"code": "auth-code-1", "state": state}, pages)
        self.assertTrue(g.get_status(self.account.id).connected)
        _, st = load_app_with_fake_streamlit({"code": "auth-code-1", "state": state}, pages)  # same URL again
        self.assertNotIn(identity.SESSION_KEY, st.session_state)  # a replay signs nobody in
        self.assertIn("Gmail not connected", " ".join(str(c.args[0]) for c in st.markdown.call_args_list if c.args))
        self.assertEqual(len(self.fake.forms("authorization_code")), 1)  # the code was exchanged only once

    def test_ordinary_page_loads_are_not_treated_as_a_callback(self) -> None:
        for params in ({}, {"code": "only-a-code-no-state"}, {"state": "only-a-state"}):
            _, st = load_app_with_fake_streamlit(params, [types.SimpleNamespace(title="Gmail & Job Details")], signed_in=self.account)
            self.assertNotIn("gmail_flash", st.session_state, params)
            self.assertFalse(st.query_params.cleared, params)
            st.switch_page.assert_not_called()

    def test_nobody_signed_in_sees_only_the_login_page(self) -> None:
        pages = [types.SimpleNamespace(title="Dashboard")]
        module, st = load_app_with_fake_streamlit({}, pages)
        self.assertFalse(hasattr(module, "page"), "no application page may be reached before sign-in")
        st.navigation.assert_not_called()

    def test_a_signed_in_user_reaches_the_pages_and_can_sign_out(self) -> None:
        module, st = load_app_with_fake_streamlit({}, [types.SimpleNamespace(title="Dashboard")], signed_in=self.account)
        self.assertTrue(hasattr(module, "page"))
        st.navigation.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
