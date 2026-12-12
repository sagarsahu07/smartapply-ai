"""Phase 5: input validation regressions (email addresses and email-header safety). Pure functions, no I/O."""

from __future__ import annotations

import re
import unittest

from core.errors import EmailSendError
from services.email_provider import OutgoingMessage, build_mime_message
from services.validation import is_valid_email

VALID = ["a@b.com", "jane.doe+tag@example.co.in", "o'brien@example.com", "x@sub.domain.example.org", "a@b-c.com", "a@1.example.com", "A_B%C@Example.COM"]
INVALID = [
    "", "a", "a@b", "a@b.c", "@b.com", "a@", "a b@c.com", "a@b.com, c@d.com", "a@b.com;c@d.com", "<a@b.com>", "a@b.com>",
    "a@b.com.", ".a@b.com", "a.@b.com", "a..b@c.com", "a@b..com", "a@b.com\r\nBcc: x@y.com", "a@b.com\nBcc: x@y.com",
    "​a@b.com", "a@[127.0.0.1]", '"a b"@c.com', "a@" + "x" * 64 + ".com", "x" * 65 + "@b.com", "a@" + "b." * 130 + "com",
    # domain labels must not start or end with a hyphen
    "a@-b.com", "a@b-.com", "a@b.-c.com", "a@b.c-.com", "a@-.com",
]
SEPARATORS = ["\r", "\n", " ", " ", "\x85", "\x0b", "\x0c"]


class EmailAddressValidation(unittest.TestCase):
    def test_valid_addresses(self) -> None:
        for address in VALID:
            self.assertTrue(is_valid_email(address), address)

    def test_invalid_addresses(self) -> None:
        for address in INVALID:
            self.assertFalse(is_valid_email(address), repr(address))


class HeaderInjection(unittest.TestCase):
    def _message(self, **kw) -> OutgoingMessage:
        fields = dict(sender_address="me@example.com", recipient="to@example.com", subject="Hello", body="Body", sender_name="Jane")
        fields.update(kw)
        return OutgoingMessage(**fields)

    def _headers(self, message: OutgoingMessage) -> bytes:
        return build_mime_message(message).as_bytes().split(b"\n\n", 1)[0]

    def test_line_breaking_characters_never_create_a_header(self) -> None:
        for sep in SEPARATORS:
            for field in ("subject", "sender_name"):
                message = self._message(**{field: f"Hi{sep}Bcc: evil@example.com"})
                try:
                    headers = self._headers(message)
                except EmailSendError:
                    continue  # refused: fine
                self.assertIsNone(re.search(rb"^Bcc:", headers, re.M), f"{field} with {sep!r}")

    def test_recipient_and_reply_to_cannot_smuggle_addresses(self) -> None:
        for bad in ("a@b.com\r\nBcc: x@y.com", "a@b.com, c@d.com", "a@b.com ", " a@b.com"):
            with self.assertRaises(EmailSendError, msg=repr(bad)):
                build_mime_message(self._message(recipient=bad))
            with self.assertRaises(EmailSendError, msg=repr(bad)):
                build_mime_message(self._message(reply_to=bad))

    def test_normal_message_has_exactly_the_expected_recipients(self) -> None:
        headers = self._headers(self._message())
        self.assertEqual(len(re.findall(rb"^To:", headers, re.M)), 1)
        self.assertIsNone(re.search(rb"^(Cc|Bcc):", headers, re.M))


if __name__ == "__main__":
    unittest.main()
