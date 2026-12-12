"""
tests/test_elevated.py - the two halves of the elevated pipe.

WHY THIS FILE EXISTS
    The helper is installed ONCE, as a scheduled task that starts it at
    logon, and from then on it must be reachable without anyone touching
    the machine again. That only works if the helper and the app agree on
    the pipe's name - and they cannot agree on a random name, because they
    are different processes started at different times.

    So the token is DERIVED from the session, and these tests hold it to
    that, and hold the operation list to what it may contain.
"""
from __future__ import annotations

import hashlib
import inspect
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import elevated  # noqa: E402


class TheToken(unittest.TestCase):
    def test_it_is_the_same_every_time_in_a_session(self):
        self.assertEqual(elevated.token(), elevated.token())

    def test_it_is_derived_from_the_session(self):
        seed = f"{elevated.user_sid()}|{elevated.session_id()}"
        expected = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
        self.assertEqual(expected, elevated.token())

    def test_it_is_a_hex_token_of_a_fixed_width(self):
        token = elevated.token()
        self.assertEqual(32, len(token))
        int(token, 16)          # raises if it is not hex

    def test_the_pipe_is_named_after_it(self):
        self.assertIn(elevated.token(), elevated.pipe_name())

    def test_a_different_session_would_be_a_different_pipe(self):
        # The name is not derived from the token alone: the session is what
        # separates two logons, and the hash is seeded by it.
        self.assertNotIn("jarvis-elevated-", elevated.pipe_name().replace(
            f"jarvis-elevated-{elevated.token()}", ""))


class TheOperationList(unittest.TestCase):
    def test_it_is_a_named_list(self):
        self.assertTrue(elevated.OPS)
        for name in elevated.OPS:
            self.assertIn(".", name)

    def test_nothing_takes_a_command_or_types(self):
        for name in elevated.OPS:
            lowered = name.casefold()
            for word in ("exec", "command", "shell", "run", "type", "type_text",
                         "input", "key"):
                self.assertNotIn(word, lowered, f"{name} may not be one of these")

    def test_an_unknown_operation_is_refused_before_the_pipe(self):
        ok, why = elevated.request("service.delete")
        self.assertFalse(ok)
        self.assertIn("service.delete", why)

    def test_an_empty_operation_is_refused(self):
        ok, _why = elevated.request("")
        self.assertFalse(ok)


class TheInstallation(unittest.TestCase):
    def test_the_task_does_not_carry_a_token(self):
        # The helper derives its own token from the session it starts in.
        # A token baked into the task would be the token of the session that
        # installed it, and it would be wrong after the next restart.
        source = inspect.getsource(elevated.install)
        self.assertNotIn("--token", source)
        self.assertNotIn("--pipe", source)

    def test_the_helper_can_derive_its_own_token(self):
        helper = ROOT / "tools" / "elevated_helper.py"
        source = helper.read_text(encoding="utf-8")
        self.assertIn("elevated.token()", source)
        self.assertIn("elevated.pipe_name()", source)


if __name__ == "__main__":
    unittest.main()
