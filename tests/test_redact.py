"""
tests/test_redact.py — the choke point.

Everything that could carry a secret out of the machine passes through
core/redact.py. These tests check the four cases that matter:

  * a value in a field the platform marks as secret;
  * a one-time code, on screen and in a caption;
  * a password manager's window, which is not read at all;
  * the ordinary text that must SURVIVE, because a redaction that eats
    everything is not a redaction, it is a blackout.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import unittest

from core import redact


class RedactTextTests(unittest.TestCase):
    """Text on its way to a model."""

    def test_a_password_line_is_blanked(self):
        out = redact.redact_text("Password: hunter2")
        self.assertNotIn("hunter2", out)

    def test_the_line_below_a_password_is_blanked(self):
        out = redact.redact_text("Password:\nhunter2")
        self.assertNotIn("hunter2", out)

    def test_a_one_time_code_is_blanked(self):
        out = redact.redact_text("Your verification code is 482913")
        self.assertNotIn("482913", out)

    def test_a_bare_code_near_the_word_code_is_blanked(self):
        out = redact.redact_text("Enter code 123456 to continue")
        self.assertNotIn("123456", out)

    def test_an_ordinary_line_survives(self):
        text = "The build finished in 42 seconds"
        self.assertEqual(text, redact.redact_text(text))

    def test_a_year_survives(self):
        text = "Copyright 2026"
        self.assertEqual(text, redact.redact_text(text))

    def test_a_long_token_next_to_a_secret_word_is_blanked(self):
        out = redact.redact_text("api key: sk9fd83jd93kfj")
        self.assertNotIn("sk9fd83jd93kfj", out)

    def test_empty_text_is_empty(self):
        self.assertEqual("", redact.redact_text(""))


class RedactElementTests(unittest.TestCase):
    """A UI tree on its way to a model."""

    def test_a_secret_field_keeps_no_value(self):
        rows = redact.redact_elements([
            {"name": "Password", "value": "hunter2"},
            {"name": "Search", "value": "cats"},
        ])
        self.assertNotIn("value", rows[0])
        self.assertEqual("cats", rows[1]["value"])

    def test_a_code_in_a_plain_field_is_blanked(self):
        rows = redact.redact_elements([{"name": "Code", "value": "482913"}])
        self.assertNotIn("value", rows[0])

    def test_a_protected_element_is_blanked_too(self):
        class _E:
            protected = True

            def to_dict(self):
                return {"name": "PIN", "value": "1234"}

        rows = redact.redact_elements([_E()])
        self.assertNotIn("value", rows[0])


class SecretWindowTests(unittest.TestCase):
    """A password manager is not read at all."""

    def test_a_password_manager_is_recognised(self):
        self.assertTrue(redact.is_secret_window("1Password.exe", "1Password — Vault"))
        self.assertTrue(redact.is_secret_window("", "Bitwarden"))
        self.assertTrue(redact.is_secret_window("", "KeePassXC"))

    def test_an_ordinary_window_is_not(self):
        self.assertFalse(redact.is_secret_window("notepad.exe", "Untitled"))


class RedactTitleTests(unittest.TestCase):
    """Titles travel in every situation line."""

    def test_a_code_in_a_title_is_blanked(self):
        self.assertNotIn("482913", redact.redact_title("Login 482913"))

    def test_an_ordinary_title_survives(self):
        self.assertEqual("Notepad", redact.redact_title("Notepad"))


if __name__ == "__main__":
    unittest.main()
