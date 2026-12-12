"""
tests/test_provenance.py — proof that an act came from the user.

A token exists for the length of a turn and for nothing else. These tests
check that a stale token stops working, that a closed turn stops working,
and that nothing can mint a token except the app itself.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import time
import unittest

from core import provenance


class TurnTests(unittest.TestCase):
    """The token's life."""

    def tearDown(self):
        provenance.end_turn()

    def test_a_turn_mints_a_token(self):
        token = provenance.begin_turn("voice")
        self.assertTrue(token)
        self.assertEqual(token, provenance.current())
        self.assertTrue(provenance.valid(token))

    def test_a_closed_turn_invalidates_its_token(self):
        token = provenance.begin_turn("voice")
        provenance.end_turn()
        self.assertFalse(provenance.valid(token))
        self.assertIsNone(provenance.current())

    def test_a_stale_token_stops_working(self):
        token = provenance.begin_turn("voice")
        # Pretend the turn has been running for longer than it may.
        provenance._started = time.monotonic() - (provenance.TOKEN_TTL_S + 1)
        self.assertFalse(provenance.valid(token))

    def test_nothing_is_user_initiated_without_a_turn(self):
        self.assertFalse(provenance.is_user_initiated(None))
        self.assertFalse(provenance.is_user_initiated("a-made-up-token"))

    def test_an_old_token_does_not_work_in_a_new_turn(self):
        first = provenance.begin_turn("voice")
        provenance.end_turn()
        provenance.begin_turn("voice")
        self.assertFalse(provenance.valid(first))

    def test_the_source_is_remembered(self):
        provenance.begin_turn("text")
        self.assertEqual("text", provenance.source())


if __name__ == "__main__":
    unittest.main()
