"""Gmail OAuth tests. Google is fully mocked: a fake transport answers the token, revoke and Gmail
send endpoints, so nothing real is contacted and no email is sent. Every test uses its own user id.

Run from the project root:   python -m unittest discover -s tests -v
"""

from __future__ import annotations

import base64
import email as email_lib
import email.header
import email.utils
import hashlib
import json
import logging
import os
import sqlite3
import time
import unittest
import urllib.parse
import uuid
from unittest import mock

from tests import _support

_support.isolate()

from cryptography.fernet import Fernet  # noqa: E402

from core import identity, token_crypto  # noqa: E402
from core.email_models import GeneratedEmail  # noqa: E402
from core.errors import EmailSendError, GmailReconnectRequired, OAuthError  # noqa: E402
from core.models import APPLICATION_STATUS_DRAFT, APPLICATION_STATUS_FOLLOW_UP, APPLICATION_STATUS_SENT, utc_now_iso  # noqa: E402
from core.prompt_safety import contains_secret, redact  # noqa: E402
from db.database import connection  # noqa: E402
from db.email_repository import email_repository  # noqa: E402
from db.oauth_repository import oauth_repository  # noqa: E402
from services import (  # noqa: E402
    application_service,
    email_sending_service,
    follow_up_service,
    gmail_oauth_service as g,
    profile_service,
)
from services.email_provider import GmailAPIEmailProvider, OutgoingMessage  # noqa: E402

CLIENT_ID = "test-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret-value"
SEND_SCOPES = "openid https://www.googleapis.com/auth/userinfo.email " + g.SCOPE_SEND
BODY_MARK = "UNIQUE-BODY-PHRASE-12345"

PROFILE = {
    "full_name": "Gina Test", "email": "gina@example.com", "phone": "",
    "education": [{"degree": "B.Tech", "institution": "Example University", "field_of_study": "Computer Science",
                   "graduation": "2026", "score": ""}],
    "skills": ["Python"], "preferred_roles": [],
}
FOLLOW_UP_DRAFT = (
    "Following up on my Data Science Intern application",
    "Dear Hiring Manager,\n\nI am following up on my application for the Data Science Intern role at Acme, "
    "which I sent recently. I remain very interested in the role and thank you for your time. "
    "Please let me know if there is any update or anything else you need from me, and I would be "
    "happy to provide it.\n\nThank you for considering my application.",
)


def make_id_token(aud: str, address: str, verified: bool = True, iss: str = "https://accounts.google.com") -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    claims = {"iss": iss, "aud": aud, "email": address, "email_verified": verified, "exp": time.time() + 3600, "sub": "1"}
    return f"{part({'alg': 'RS256'})}.{part(claims)}.fakesignature"


class FakeGoogle:
    """Stands in for the HTTPS transport. Records every call; behaviour is set per test."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.calls: list[tuple] = []
        self.exchange_scope = SEND_SCOPES
        self.exchange_refresh = "1//fake-refresh-token-1"
        self.exchange_aud = CLIENT_ID
        self.exchange_verified = True
        self.exchange_iss = "https://accounts.google.com"
        self.exchange_id_token: str | None = None
        self.exchange_status = 200
        self.refresh_response: g.HttpResponse | None = None
        self.refresh_error: g.TransportError | None = None
        self.revoke_status = 200
        self.revoke_error: g.TransportError | None = None
        self.send_queue: list = []  # HttpResponse or TransportError, consumed in order
        self.access_counter = 0

    def _access(self) -> str:
        self.access_counter += 1
        return f"ya29.fake-access-token-{self.access_counter}"

    def post_form(self, url, data):
        self.calls.append(("form", url, dict(data)))
        if url == g.TOKEN_URL and data.get("grant_type") == "authorization_code":
            if self.exchange_status != 200:
                return g.HttpResponse(self.exchange_status, {"error": "invalid_grant"})
            body = {"access_token": self._access(), "expires_in": 3600, "scope": self.exchange_scope,
                    "id_token": self.exchange_id_token
                    or make_id_token(self.exchange_aud, self.address, self.exchange_verified, self.exchange_iss)}
            if self.exchange_refresh:
                body["refresh_token"] = self.exchange_refresh
            return g.HttpResponse(200, body)
        if url == g.TOKEN_URL:
            if self.refresh_error:
                raise self.refresh_error
            if self.refresh_response is not None:
                return self.refresh_response
            return g.HttpResponse(200, {"access_token": self._access(), "expires_in": 3600})
        if url == g.REVOKE_URL:
            if self.revoke_error:
                raise self.revoke_error
            return g.HttpResponse(self.revoke_status, {})
        raise AssertionError(f"unexpected URL {url}")

    def post_json(self, url, headers, payload):
        self.calls.append(("json", url, dict(headers), dict(payload)))
        if self.send_queue:
            item = self.send_queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return g.HttpResponse(200, {"id": "gmail-message-id-1", "threadId": "t1"})

    def sends(self) -> list[tuple]:
        return [c for c in self.calls if c[0] == "json"]

    def forms(self, grant: str) -> list[dict]:
        return [c[2] for c in self.calls if c[0] == "form" and c[2].get("grant_type") == grant]


class LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())
        if record.exc_text:
            self.lines.append(record.exc_text)


class GmailTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.key = Fernet.generate_key().decode()
        patcher = mock.patch.dict(
            os.environ,
            {"GOOGLE_CLIENT_ID": CLIENT_ID, "GOOGLE_CLIENT_SECRET": CLIENT_SECRET,
             "GOOGLE_REDIRECT_URI": "http://localhost:8501/", "TOKEN_ENCRYPTION_KEY": self.key},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.uid = f"u_{uuid.uuid4().hex[:10]}"
        self.address = f"{self.uid}@example.com"
        self.fake = FakeGoogle(self.address)
        patch_transport = mock.patch.object(g, "transport", self.fake)
        patch_transport.start()
        self.addCleanup(patch_transport.stop)
        self.logs = LogCapture()
        logger = logging.getLogger("smartapply")
        self.old_level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(self.logs)
        self.addCleanup(lambda: (logger.removeHandler(self.logs), logger.setLevel(self.old_level)))

    # ---------------------------------------------------------------- helpers

    def start(self, user: str | None = None) -> tuple[str, dict[str, str]]:
        url = g.start_authorization(user or self.uid)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        return url, query

    def connect(self, user: str | None = None, code: str = "auth-code-1") -> g.CallbackResult:
        _, query = self.start(user)
        return g.handle_callback({"code": code, "state": query["state"]}, user or self.uid)

    def make_app(self, user: str | None = None, company: str = "Acme") -> str:
        user = user or self.uid
        profile_service.save_profile_form(PROFILE, user_id=user)
        outcome = application_service.create_application(
            {"company_name": company, "recruiter_email": "recruiter@acme-corp.com", "job_role": "Data Science Intern",
             "job_url": "", "job_description": "Python and SQL role for an intern.", "additional_message": "", "resume_id": "",
             "email_style": "Professional"},
            user_id=user,
        )
        self.assertTrue(outcome.ok, outcome.errors)
        app = outcome.application
        email_repository.save(
            app.id, user,
            GeneratedEmail(
                recipient=app.recruiter_email, subject="Application for Data Science Intern – Gina Test",
                body=f"Dear Hiring Manager,\n\nI would like to apply for the role. {BODY_MARK}\n\nRegards,\nGina Test",
                email_style="Professional", generated_at=utc_now_iso(),
            ),
        )
        return app.id

    def status_of(self, app_id: str, user: str | None = None):
        return application_service.get_application(app_id, user or self.uid)

    def expire_access_token(self, user: str | None = None) -> None:
        user = user or self.uid
        row = oauth_repository.get_token(user, g.PROVIDER)
        data = token_crypto.unseal(user, row.token_blob)
        data["expires_at"] = time.time() - 10
        oauth_repository.update_blob(user, g.PROVIDER, token_crypto.seal(user, data))

    def all_oauth_text(self) -> str:
        with connection() as conn:
            rows = [tuple(r) for r in conn.execute("SELECT * FROM oauth_tokens")]
            rows += [tuple(r) for r in conn.execute("SELECT * FROM oauth_states")]
        return json.dumps(rows, default=str)


# =============================================================== configuration


class Configuration(GmailTestCase):
    def test_missing_settings_are_reported_by_name_only(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("GOOGLE_CLIENT_ID")
            os.environ.pop("TOKEN_ENCRYPTION_KEY")
            status = g.get_status(self.uid)
            self.assertEqual(status.state, "not_configured")
            self.assertEqual(set(status.missing), {"GOOGLE_CLIENT_ID", "TOKEN_ENCRYPTION_KEY"})
            self.assertNotIn(CLIENT_SECRET, status.problem)
            with self.assertRaises(OAuthError):
                g.start_authorization(self.uid)

    def test_invalid_encryption_key_blocks_connecting(self) -> None:
        with mock.patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": "not-a-fernet-key"}):
            self.assertEqual(g.get_status(self.uid).state, "blocked")
            with self.assertRaises(OAuthError):
                g.start_authorization(self.uid)

    def test_public_address_is_refused_without_real_multi_user_auth(self) -> None:
        for uri, fragment in (("https://app.example.com/", "no user login"), ("http://app.example.com/", "https")):
            with mock.patch.dict(os.environ, {"GOOGLE_REDIRECT_URI": uri}):
                self.assertIn(fragment, g.get_status(self.uid).connect_problem)
                with self.assertRaises(OAuthError):
                    g.start_authorization(self.uid)
        with mock.patch.dict(os.environ, {"GOOGLE_REDIRECT_URI": "http://127.0.0.1:8501/"}):
            self.assertEqual(g.get_status(self.uid).connect_problem, "")
        # the guard is the identity layer: only real multi-user authentication lifts it
        with mock.patch.dict(os.environ, {"GOOGLE_REDIRECT_URI": "https://app.example.com/"}):
            with mock.patch.object(identity, "multi_user_ready", return_value=True):
                self.assertEqual(g.get_status(self.uid).connect_problem, "")

    def test_default_provider_mode_and_unknown_values(self) -> None:
        from core.config import get_settings

        self.assertEqual(get_settings().email_provider, "auto")
        with mock.patch.dict(os.environ, {"EMAIL_PROVIDER": "Gmail-OAuth"}):
            self.assertEqual(get_settings().email_provider, "gmail_oauth")
        with mock.patch.dict(os.environ, {"EMAIL_PROVIDER": "carrier-pigeon"}):
            self.assertEqual(get_settings().email_provider, "auto")

    def test_upgrade_creates_oauth_tables_in_an_existing_database(self) -> None:
        from db import database

        conn = sqlite3.connect(database.DB_PATH)
        try:
            conn.executescript("DROP TABLE oauth_tokens; DROP TABLE oauth_states;")
            conn.executescript(database._SCHEMA)
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
        self.assertTrue({"oauth_tokens", "oauth_states"} <= names)


# ============================================================ authorization flow


class AuthorizationFlow(GmailTestCase):
    def test_authorization_url_uses_state_pkce_offline_access_and_minimal_scopes(self) -> None:
        url, q = self.start()
        self.assertTrue(url.startswith(g.AUTH_URL + "?"))
        self.assertEqual(q["client_id"], CLIENT_ID)
        self.assertEqual(q["redirect_uri"], "http://localhost:8501/")
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertEqual(q["access_type"], "offline")
        self.assertEqual(set(q["scope"].split()), {"openid", "email", g.SCOPE_SEND})
        self.assertNotIn("mail.google.com", q["scope"])
        self.assertNotIn("readonly", q["scope"])
        self.assertNotIn(CLIENT_SECRET, url)
        self.assertGreaterEqual(len(q["state"]), 40)

    def test_state_is_stored_hashed_and_verifier_encrypted(self) -> None:
        _, q = self.start()
        text = self.all_oauth_text()
        self.assertNotIn(q["state"], text)  # only its hash is stored
        self.assertIn(hashlib.sha256(q["state"].encode()).hexdigest(), text)
        pending = oauth_repository.consume_state(hashlib.sha256(q["state"].encode()).hexdigest())
        verifier = token_crypto.decrypt_text(pending.verifier_blob)
        self.assertNotIn(verifier, pending.verifier_blob)
        digest = hashlib.sha256(verifier.encode()).digest()
        self.assertEqual(q["code_challenge"], base64.urlsafe_b64encode(digest).rstrip(b"=").decode())

    def test_successful_connection_exchanges_code_with_pkce_and_stores_tokens_encrypted(self) -> None:
        url, q = self.start()
        result = g.handle_callback({"code": "auth-code-1", "state": q["state"]}, self.uid)
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.email, self.address)

        (form,) = self.fake.forms("authorization_code")
        self.assertEqual(form["code"], "auth-code-1")
        self.assertEqual(form["redirect_uri"], q["redirect_uri"])
        self.assertEqual(form["client_secret"], CLIENT_SECRET)  # sent only server-to-server
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        self.assertEqual(q["code_challenge"], base64.urlsafe_b64encode(digest).rstrip(b"=").decode())

        status = g.get_status(self.uid)
        self.assertTrue(status.connected)
        self.assertEqual(status.email, self.address)
        row = oauth_repository.get_token(self.uid, g.PROVIDER)
        self.assertIn(g.SCOPE_SEND, row.scopes)
        text = self.all_oauth_text()
        for secret in ("ya29.", "1//fake", "fake-refresh", "fake-access"):
            self.assertNotIn(secret, text, "a token was stored in plain text")
        data = token_crypto.unseal(self.uid, row.token_blob)
        self.assertEqual(data["refresh_token"], "1//fake-refresh-token-1")

    def test_callback_rejects_bad_state_replay_wrong_user_expiry_and_denial(self) -> None:
        self.assertFalse(g.handle_callback({"code": "c", "state": "unknown-state"}, self.uid).ok)
        self.assertFalse(g.handle_callback({"code": "c", "state": ""}, self.uid).ok)
        self.assertFalse(g.handle_callback({}, self.uid).ok)

        _, q = self.start()  # replay: a state works once
        self.assertTrue(g.handle_callback({"code": "c", "state": q["state"]}, self.uid).ok)
        self.assertFalse(g.handle_callback({"code": "c", "state": q["state"]}, self.uid).ok)

        other = f"u_{uuid.uuid4().hex[:10]}"  # a different session can't finish someone else's sign-in
        _, q = self.start()
        self.assertFalse(g.handle_callback({"code": "c", "state": q["state"]}, other).ok)
        self.assertFalse(g.handle_callback({"code": "c", "state": q["state"]}, self.uid).ok)  # and it is now burned
        self.assertEqual(g.get_status(other).state, "not_connected")

        _, q = self.start()  # expired
        with connection() as conn:
            conn.execute("UPDATE oauth_states SET expires_at = '2000-01-01T00:00:00+00:00'")
        self.assertFalse(g.handle_callback({"code": "c", "state": q["state"]}, self.uid).ok)

        _, q = self.start()  # user pressed Cancel on Google's page
        denied = g.handle_callback({"error": "access_denied", "state": q["state"]}, self.uid)
        self.assertFalse(denied.ok)
        self.assertIn("didn't allow", denied.message)
        self.assertFalse(g.handle_callback({"code": "c", "state": q["state"]}, self.uid).ok)

    def test_exchange_failures_store_nothing_and_leak_nothing(self) -> None:
        self.fake.exchange_status = 400
        result = self.connect(code="used-code")
        self.assertFalse(result.ok)
        self.assertNotIn("used-code", result.message)
        self.assertEqual(g.get_status(self.uid).state, "not_connected")

    def test_connection_requires_the_send_permission(self) -> None:
        self.fake.exchange_scope = "openid https://www.googleapis.com/auth/userinfo.email"
        result = self.connect()
        self.assertFalse(result.ok)
        self.assertIn("permission to send", result.message)
        self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER))

    def test_id_token_is_checked(self) -> None:
        for change in ({"exchange_aud": "someone-elses-client"}, {"exchange_verified": False},
                       {"exchange_iss": "https://evil.example"}, {"exchange_id_token": "garbage"}):
            fake = FakeGoogle(self.address)
            for key, value in change.items():
                setattr(fake, key, value)
            with mock.patch.object(g, "transport", fake):
                self.assertFalse(self.connect().ok, change)
            self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER), change)

    def test_refresh_token_is_required_but_a_saved_one_is_reused(self) -> None:
        self.fake.exchange_refresh = ""
        self.assertFalse(self.connect().ok)  # first connection without a refresh token is useless
        self.fake.exchange_refresh = "1//fake-refresh-token-1"
        self.assertTrue(self.connect().ok)
        self.fake.exchange_refresh = ""  # Google omits it on a repeat consent: keep the saved one
        self.assertTrue(self.connect(code="auth-code-2").ok)
        data = token_crypto.unseal(self.uid, oauth_repository.get_token(self.uid, g.PROVIDER).token_blob)
        self.assertEqual(data["refresh_token"], "1//fake-refresh-token-1")


# ================================================================== token safety


class TokenSafety(GmailTestCase):
    def test_users_cannot_see_or_use_each_others_connection(self) -> None:
        self.assertTrue(self.connect().ok)
        other = f"u_{uuid.uuid4().hex[:10]}"
        self.assertEqual(g.get_status(other).state, "not_connected")
        self.assertEqual(g.connected_email(other), "")
        with self.assertRaises(EmailSendError):
            g.get_access_token(other)

    def test_a_copied_token_blob_is_useless_to_another_user(self) -> None:
        self.assertTrue(self.connect().ok)
        other = f"u_{uuid.uuid4().hex[:10]}"
        stolen = oauth_repository.get_token(self.uid, g.PROVIDER)
        oauth_repository.save_token(other, g.PROVIDER, stolen.email, stolen.scopes, stolen.token_blob)
        with self.assertRaises(GmailReconnectRequired):
            g.get_access_token(other)
        self.assertEqual(g.get_status(other).state, "needs_reconnect")
        self.assertTrue(g.get_status(self.uid).connected)  # the real owner is unaffected

    def test_key_rotation_and_wrong_key(self) -> None:
        sealed = token_crypto.seal(self.uid, {"refresh_token": "x"})
        new_key = Fernet.generate_key().decode()
        with mock.patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": f"{new_key},{self.key}"}):
            self.assertEqual(token_crypto.unseal(self.uid, sealed), {"refresh_token": "x"})
            self.assertNotEqual(token_crypto.seal(self.uid, {"a": 1}), sealed)
        with mock.patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": new_key}):
            with self.assertRaises(token_crypto.TokenCryptoError):
                token_crypto.unseal(self.uid, sealed)

    def test_changed_key_asks_to_reconnect_instead_of_crashing(self) -> None:
        self.assertTrue(self.connect().ok)
        with mock.patch.dict(os.environ, {"TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode()}):
            with self.assertRaises(GmailReconnectRequired) as ctx:
                g.get_access_token(self.uid)
        self.assertIn("encryption key", ctx.exception.user_message)

    def test_missing_key_is_a_configuration_error_and_keeps_the_saved_secrets(self) -> None:
        self.assertTrue(self.connect().ok)
        with mock.patch.dict(os.environ):
            os.environ.pop("TOKEN_ENCRYPTION_KEY")
            with self.assertRaises(EmailSendError) as ctx:
                g.get_access_token(self.uid)
        self.assertEqual(ctx.exception.category, "configuration")
        self.assertTrue(oauth_repository.get_token(self.uid, g.PROVIDER).token_blob)  # not discarded

    def test_valid_access_token_is_reused_and_expired_one_is_refreshed_once(self) -> None:
        self.assertTrue(self.connect().ok)
        first = g.get_access_token(self.uid)
        self.assertEqual(first, g.get_access_token(self.uid))
        self.assertEqual(self.fake.forms("refresh_token"), [])  # no network call needed

        self.expire_access_token()
        refreshed = g.get_access_token(self.uid)
        self.assertNotEqual(refreshed, first)
        self.assertEqual(len(self.fake.forms("refresh_token")), 1)
        self.assertEqual(g.get_access_token(self.uid), refreshed)  # persisted
        self.assertEqual(len(self.fake.forms("refresh_token")), 1)

    def test_revoked_or_expired_refresh_token_requires_reconnect(self) -> None:
        self.assertTrue(self.connect().ok)
        self.expire_access_token()
        self.fake.refresh_response = g.HttpResponse(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
        with self.assertRaises(GmailReconnectRequired) as ctx:
            g.get_access_token(self.uid)
        self.assertIn("reconnect", ctx.exception.user_message.lower())
        row = oauth_repository.get_token(self.uid, g.PROVIDER)
        self.assertEqual((row.status, row.token_blob, row.email), ("NEEDS_RECONNECT", "", self.address))
        status = g.get_status(self.uid)
        self.assertEqual(status.state, "needs_reconnect")
        self.assertFalse(status.connected)
        calls = len(self.fake.calls)
        with self.assertRaises(GmailReconnectRequired):  # no further network use
            g.get_access_token(self.uid)
        self.assertEqual(len(self.fake.calls), calls)
        self.fake.refresh_response = None
        self.assertTrue(self.connect(code="auth-code-2").ok)  # reconnecting works
        self.assertTrue(g.get_status(self.uid).connected)

    def test_network_trouble_during_refresh_does_not_discard_the_connection(self) -> None:
        self.assertTrue(self.connect().ok)
        self.expire_access_token()
        self.fake.refresh_error = g.TransportError("timeout")
        with self.assertRaises(EmailSendError) as ctx:
            g.get_access_token(self.uid)
        self.assertEqual(ctx.exception.category, "connection")
        self.assertTrue(g.get_status(self.uid).connected)

    def test_disconnect_revokes_at_google_and_deletes_locally(self) -> None:
        self.assertTrue(self.connect().ok)
        result = g.disconnect(self.uid)
        self.assertTrue(result.was_connected)
        self.assertTrue(result.revoked)
        revoke = [c for c in self.fake.calls if c[1] == g.REVOKE_URL][0]
        self.assertEqual(revoke[2]["token"], "1//fake-refresh-token-1")
        self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER))
        self.assertEqual(g.get_status(self.uid).state, "not_connected")
        self.assertFalse(g.disconnect(self.uid).was_connected)

    def test_disconnect_still_deletes_when_google_cannot_be_reached(self) -> None:
        for revoke_status, revoke_error in ((400, None), (200, g.TransportError("connection"))):
            self.fake.revoke_status, self.fake.revoke_error = revoke_status, revoke_error
            self.assertTrue(self.connect().ok)
            result = g.disconnect(self.uid)
            self.assertIs(result.revoked, False)
            self.assertIn("myaccount.google.com/permissions", result.message)
            self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER))

    def test_profile_reset_removes_the_gmail_connection(self) -> None:
        profile_service.save_profile_form(PROFILE, user_id=self.uid)
        self.assertTrue(self.connect().ok)
        _, pending = self.start()  # and any unfinished sign-in
        profile_service.reset_profile(self.uid)
        self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER))
        self.assertIsNone(profile_service.get_candidate_profile(self.uid))
        self.assertFalse(g.handle_callback({"code": "c", "state": pending["state"]}, self.uid).ok)
        self.assertTrue([c for c in self.fake.calls if c[1] == g.REVOKE_URL])

    def test_reset_never_fails_even_if_google_is_down(self) -> None:
        self.assertTrue(self.connect().ok)
        self.fake.revoke_error = g.TransportError("connection")
        g.delete_for_reset(self.uid)
        self.assertIsNone(oauth_repository.get_token(self.uid, g.PROVIDER))


# ============================================================ sending via Gmail


class GmailSending(GmailTestCase):
    def test_send_uses_connected_sender_exact_recipient_and_saved_content(self) -> None:
        self.assertTrue(self.connect().ok)
        app_id = self.make_app()
        saved = email_repository.get(app_id)

        receipt = email_sending_service.send_application(app_id, self.uid)

        (call,) = self.fake.sends()
        self.assertEqual(call[1], g.SEND_URL)
        self.assertTrue(call[2]["Authorization"].startswith("Bearer ya29.fake-access-token-"))
        sent = email_lib.message_from_bytes(base64.urlsafe_b64decode(call[3]["raw"]))
        self.assertEqual(email.utils.parseaddr(sent["To"])[1], "recruiter@acme-corp.com")
        self.assertEqual(email.utils.parseaddr(sent["From"])[1], self.address)
        decoded_subject = str(email.header.make_header(email.header.decode_header(sent["Subject"])))
        self.assertEqual(decoded_subject, saved.subject)  # a non-ASCII dash is MIME-encoded in transit
        self.assertIn(BODY_MARK, sent.get_payload(decode=True).decode())

        app = self.status_of(app_id)
        self.assertEqual(app.status, APPLICATION_STATUS_SENT)
        self.assertEqual(app.sent_at, receipt.sent_at)
        snapshot = email_sending_service.get_sent_record(app_id)
        self.assertEqual((snapshot.sender, snapshot.recipient), (self.address, "recruiter@acme-corp.com"))

    def test_second_send_is_refused(self) -> None:
        self.assertTrue(self.connect().ok)
        app_id = self.make_app()
        email_sending_service.send_application(app_id, self.uid)
        with self.assertRaises(EmailSendError):
            email_sending_service.send_application(app_id, self.uid)
        self.assertEqual(len(self.fake.sends()), 1)

    def test_readiness_shows_the_connected_sender(self) -> None:
        self.assertTrue(self.connect().ok)
        readiness = email_sending_service.get_send_readiness(self.make_app(), self.uid)
        self.assertTrue(readiness.ready, readiness.problems)
        self.assertEqual((readiness.sender, readiness.provider_label), (self.address, "Gmail"))
        self.assertEqual(readiness.recipient, "recruiter@acme-corp.com")

    def test_not_connected_blocks_sending_and_makes_no_request(self) -> None:
        app_id = self.make_app()
        readiness = email_sending_service.get_send_readiness(app_id, self.uid)
        self.assertFalse(readiness.ready)
        self.assertFalse(readiness.configured)
        with self.assertRaises(EmailSendError) as ctx:
            email_sending_service.send_application(app_id, self.uid)
        self.assertEqual(ctx.exception.category, "configuration")
        self.assertEqual(self.fake.sends(), [])
        self.assertEqual(self.status_of(app_id).status, APPLICATION_STATUS_DRAFT)

    def test_another_users_connection_is_never_used(self) -> None:
        self.assertTrue(self.connect().ok)  # self.uid is connected ...
        other = f"u_{uuid.uuid4().hex[:10]}"
        app_id = self.make_app(other)  # ... but this user is not
        with self.assertRaises(EmailSendError):
            email_sending_service.send_application(app_id, other)
        self.assertEqual(self.fake.sends(), [])

    def test_provider_refuses_a_different_sender_address(self) -> None:
        self.assertTrue(self.connect().ok)
        message = OutgoingMessage("someone.else@example.com", "recruiter@acme-corp.com", "Subject", "Body")
        with self.assertRaises(EmailSendError) as ctx:
            GmailAPIEmailProvider(self.uid).send(message)
        self.assertEqual(ctx.exception.category, "validation")
        self.assertEqual(self.fake.sends(), [])

    def test_failed_sends_leave_the_application_a_draft(self) -> None:
        self.assertTrue(self.connect().ok)
        limit = g.HttpResponse(403, {"error": {"code": 403, "message": "SECRET-GOOGLE-TEXT", "errors": [{"reason": "rateLimitExceeded"}]}})
        cases = [
            (limit, "limit", EmailSendError),
            (g.HttpResponse(429, {}), "limit", EmailSendError),
            (g.HttpResponse(400, {"error": {"message": "SECRET-GOOGLE-TEXT"}}), "rejected", EmailSendError),
            (g.HttpResponse(500, {}), "problems", EmailSendError),
            (g.HttpResponse(200, {}), None, EmailSendError),  # 200 without a message id is NOT acceptance
            (g.TransportError("connection"), "internet", EmailSendError),
            (g.TransportError("timeout"), "Sent folder", EmailSendError),
        ]
        for response, fragment, error_type in cases:
            app_id = self.make_app()
            self.fake.send_queue = [response]
            with self.assertRaises(error_type) as ctx:
                email_sending_service.send_application(app_id, self.uid)
            message = ctx.exception.user_message
            self.assertNotIn("SECRET-GOOGLE-TEXT", message)
            if fragment:
                self.assertIn(fragment.lower(), message.lower(), response)
            app = self.status_of(app_id)
            self.assertEqual((app.status, app.sent_at), (APPLICATION_STATUS_DRAFT, ""), response)
            self.assertIsNone(email_sending_service.get_sent_record(app_id))

    def test_expired_access_token_during_send_is_refreshed_and_retried_once(self) -> None:
        self.assertTrue(self.connect().ok)
        app_id = self.make_app()
        self.fake.send_queue = [g.HttpResponse(401, {"error": {"message": "x"}})]
        email_sending_service.send_application(app_id, self.uid)
        first, second = self.fake.sends()
        self.assertNotEqual(first[2]["Authorization"], second[2]["Authorization"])  # a fresh token was used
        self.assertEqual(len(self.fake.forms("refresh_token")), 1)
        self.assertEqual(self.status_of(app_id).status, APPLICATION_STATUS_SENT)

    def test_rejected_credentials_mean_reconnect_and_stay_draft(self) -> None:
        for responses in ([g.HttpResponse(401, {}), g.HttpResponse(401, {})],
                          [g.HttpResponse(403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}})]):
            self.assertTrue(self.connect().ok)
            app_id = self.make_app()
            self.fake.send_queue = list(responses)
            with self.assertRaises(GmailReconnectRequired):
                email_sending_service.send_application(app_id, self.uid)
            self.assertEqual(self.status_of(app_id).status, APPLICATION_STATUS_DRAFT)
            self.assertEqual(g.get_status(self.uid).state, "needs_reconnect")
            readiness = email_sending_service.get_send_readiness(app_id, self.uid)
            self.assertFalse(readiness.ready)
            self.assertFalse(readiness.configured)  # the UI points to Settings

    def test_connection_test_sends_nothing(self) -> None:
        self.assertTrue(self.connect().ok)
        result = email_sending_service.check_email_connection(self.uid, force="gmail_oauth")
        self.assertTrue(result.ok, result.message)
        self.assertIn(self.address, result.message)
        self.assertEqual(self.fake.sends(), [])
        self.fake.refresh_response = g.HttpResponse(400, {"error": "invalid_grant"})
        failed = email_sending_service.check_email_connection(self.uid, force="gmail_oauth")
        self.assertFalse(failed.ok)

    def test_follow_up_is_sent_from_the_connected_gmail_account(self) -> None:
        self.assertTrue(self.connect().ok)
        app_id = self.make_app()
        email_sending_service.send_application(app_id, self.uid)
        original_sent_at = self.status_of(app_id).sent_at

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key-for-mocks-only"}):
            with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=FOLLOW_UP_DRAFT):
                record = follow_up_service.generate_follow_up(app_id, user_id=self.uid)
        self.assertEqual(len(self.fake.sends()), 1)  # drafting sent nothing

        follow_up_service.send_follow_up(record.id, self.uid)
        self.assertEqual(len(self.fake.sends()), 2)
        sent = email_lib.message_from_bytes(base64.urlsafe_b64decode(self.fake.sends()[1][3]["raw"]))
        self.assertEqual(email.utils.parseaddr(sent["From"])[1], self.address)
        self.assertEqual(email.utils.parseaddr(sent["To"])[1], "recruiter@acme-corp.com")
        app = self.status_of(app_id)
        self.assertEqual(app.status, APPLICATION_STATUS_FOLLOW_UP)
        self.assertEqual(app.sent_at, original_sent_at)

    def test_follow_up_is_blocked_without_a_usable_sender(self) -> None:
        self.assertTrue(self.connect().ok)
        app_id = self.make_app()
        email_sending_service.send_application(app_id, self.uid)
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "test-key-for-mocks-only"}):
            with mock.patch.object(follow_up_service, "request_follow_up_draft", return_value=FOLLOW_UP_DRAFT):
                record = follow_up_service.generate_follow_up(app_id, user_id=self.uid)
        g.disconnect(self.uid)
        workspace = follow_up_service.get_workspace(app_id, self.uid)
        self.assertTrue(workspace.send_problems)
        with self.assertRaises(EmailSendError):
            follow_up_service.send_follow_up(record.id, self.uid)
        self.assertEqual(len(self.fake.sends()), 1)


# ======================================================= provider selection / SMTP


class FakeSMTP:
    mode = "ok"
    sent: list = []

    def __init__(self, config) -> None:
        pass

    def send(self, message) -> None:
        FakeSMTP.sent.append(message)

    def check_connection(self) -> None:
        pass


class ProviderSelection(GmailTestCase):
    SMTP = {"SMTP_HOST": "smtp.example.test", "SMTP_PORT": "587", "SMTP_USERNAME": "smtp.sender@example.com",
            "SMTP_PASSWORD": "not-a-real-password"}

    def backend(self, **env):
        with mock.patch.dict(os.environ, env):
            return email_sending_service.resolve_backend(self.uid)

    def test_auto_prefers_connected_gmail_then_smtp(self) -> None:
        self.assertTrue(self.connect().ok)
        gmail = self.backend(**self.SMTP)
        self.assertEqual((gmail.kind, gmail.sender_address), ("gmail", self.address))
        g.disconnect(self.uid)
        smtp = self.backend(**self.SMTP)
        self.assertEqual((smtp.kind, smtp.sender_address), ("smtp", "smtp.sender@example.com"))

    def test_explicit_modes_are_respected(self) -> None:
        self.assertTrue(self.connect().ok)
        self.assertEqual(self.backend(EMAIL_PROVIDER="smtp", **self.SMTP).kind, "smtp")
        self.assertEqual(self.backend(EMAIL_PROVIDER="smtp").problem[0], "configuration")  # SMTP not set up
        g.disconnect(self.uid)
        only_gmail = self.backend(EMAIL_PROVIDER="gmail_oauth", **self.SMTP)  # SMTP is ignored in this mode
        self.assertEqual(only_gmail.kind, "gmail")
        self.assertIsNotNone(only_gmail.problem)

    def test_nothing_configured_explains_how_to_fix_it(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("GOOGLE_CLIENT_ID")
            backend = email_sending_service.resolve_backend(self.uid)
        self.assertEqual(backend.problem[0], "configuration")
        self.assertIn("Connect your Gmail", backend.problem[1])

    def test_reconnect_state_is_reported_as_reauth(self) -> None:
        self.assertTrue(self.connect().ok)
        oauth_repository.mark_needs_reconnect(self.uid, g.PROVIDER)
        self.assertEqual(self.backend().problem[0], "reauth")

    def test_smtp_still_sends_when_gmail_is_not_connected(self) -> None:
        app_id = self.make_app()
        FakeSMTP.sent = []
        with mock.patch.dict(os.environ, self.SMTP):
            with mock.patch.object(email_sending_service, "SMTPEmailProvider", FakeSMTP):
                email_sending_service.send_application(app_id, self.uid)
        self.assertEqual(len(FakeSMTP.sent), 1)
        self.assertEqual(self.fake.sends(), [])
        self.assertEqual(self.status_of(app_id).status, APPLICATION_STATUS_SENT)


# ===================================================================== log safety


class LogSafety(GmailTestCase):
    def test_no_secret_token_state_code_or_email_body_is_ever_logged(self) -> None:
        _, q = self.start()
        self.assertTrue(g.handle_callback({"code": "auth-code-secret-9", "state": q["state"]}, self.uid).ok)
        app_id = self.make_app()
        email_sending_service.send_application(app_id, self.uid)
        self.expire_access_token()
        g.get_access_token(self.uid)
        self.fake.send_queue = [g.HttpResponse(401, {}), g.HttpResponse(401, {})]
        with self.assertRaises(GmailReconnectRequired):
            email_sending_service.send_application(self.make_app(), self.uid)
        self.assertTrue(self.connect(code="auth-code-3").ok)
        g.disconnect(self.uid)

        log = "\n".join(self.logs.lines)
        self.assertGreater(len(self.logs.lines), 5)  # the flow really did log something
        for secret in (CLIENT_SECRET, self.key, "ya29.", "1//fake", "auth-code-secret-9", "auth-code-3",
                       q["state"], q["code_challenge"], BODY_MARK, "fake-refresh", "Bearer "):
            self.assertNotIn(secret, log)

    def test_redaction_covers_google_credentials(self) -> None:
        samples = [
            "Authorization: Bearer ya29.a0AfH6SMBxxxxxxxxxxxx",
            '{"refresh_token": "1//0gAbCdEfGhIjKlMnOp", "n": 1}',
            "GET /cb?code=4/0AbCdEf&state=abc123XYZ&scope=x",
            "client_secret=GOCSPX-abcdefgh1234",
            "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig_abc-123",
            f"key is {self.key}",
            f"secret is {CLIENT_SECRET}",
        ]
        for text in samples:
            cleaned = redact(text)
            for fragment in ("ya29.a0", "1//0gAb", "4/0AbCdEf", "abc123XYZ", "GOCSPX-abcdefgh", "eyJzdWIi",
                             self.key, CLIENT_SECRET):
                self.assertNotIn(fragment, cleaned, text)
        self.assertTrue(contains_secret("use ya29.a0AfH6SMBxxxxxxxxxxxx please"))
        self.assertTrue(contains_secret("set TOKEN_ENCRYPTION_KEY to"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
