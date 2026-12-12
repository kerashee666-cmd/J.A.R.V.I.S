"""
tests/test_live_setup.py - what a Live model will accept, and what a refusal means.

WHY THIS FILE EXISTS
    A Live model that refuses part of the session setup does not refuse the
    CONNECTION. The socket opens, the app says "JARVIS online", and then
    every turn is answered with a WebSocket close of 1007 "Precondition check
    failed". The conversation never starts.

    That failure was read as a bad API key, so the app asked the user to
    re-enter a perfectly good key and reconnected into the same broken setup,
    forever. These tests hold the two halves of the fix in place: the
    capability table that keeps the setup inside what the model accepts, and
    the refusal test that tells a refused setup from a refused key.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import unittest

from core import gemini


class TheCapabilityTable(unittest.TestCase):
    def test_a_known_model_says_what_it_takes(self):
        limits = gemini.live_model_limits("models/gemini-3.1-flash-live-preview")
        self.assertFalse(limits.get("voice", True))
        self.assertEqual("v1beta", limits.get("api_version"))

    def test_an_unknown_model_is_allowed_everything(self):
        # A model this table has never seen is more likely to be NEW than to
        # be broken, and the refusal path catches it if that is wrong.
        limits = gemini.live_model_limits("models/something-brand-new")
        self.assertEqual({}, limits)

    def test_a_model_that_can_take_the_voice_is_chosen(self):
        chosen = gemini.live_model(require="voice")
        limits = gemini.live_model_limits(chosen)
        self.assertTrue(limits.get("voice", True),
                        f"{chosen} cannot take a voice")

    def test_a_model_that_cannot_take_the_voice_is_skipped(self):
        # Excluding the model that CAN take the voice leaves one that cannot,
        # and the limits table says so - so the caller drops the voice
        # KNOWINGLY, rather than discovering it at the first turn.
        chosen = gemini.live_model(
            require="voice",
            exclude="models/gemini-2.5-flash-native-audio-preview-12-2025")
        self.assertNotEqual(
            "models/gemini-2.5-flash-native-audio-preview-12-2025", chosen)
        self.assertFalse(gemini.live_model_limits(chosen).get("voice", True))


class WhatARefusalMeans(unittest.TestCase):
    def test_a_refused_setup_is_recognised(self):
        for text in ("1007 None. Precondition check failed.",
                     "websockets.exceptions.ConnectionClosedError: received 1007",
                     "invalid frame payload data"):
            self.assertTrue(gemini.is_session_setup_refused(text), text)

    def test_a_refused_key_is_not_a_refused_setup(self):
        # The key has its own message, and reading a refused setup as a
        # refused key sends the user off to re-enter a key that is fine.
        self.assertFalse(gemini.is_session_setup_refused("API key not valid"))
        self.assertFalse(gemini.is_session_setup_refused("API key expired"))

    def test_a_quota_problem_is_not_a_refused_setup(self):
        self.assertFalse(gemini.is_session_setup_refused("429 RESOURCE_EXHAUSTED"))

    def test_a_network_problem_is_not_a_refused_setup(self):
        self.assertFalse(gemini.is_session_setup_refused("ConnectionRefusedError"))

    def test_a_refused_key_is_still_a_refused_key(self):
        self.assertTrue(gemini.is_key_error("API key not valid"))
        self.assertFalse(gemini.is_key_error("1007 None. Precondition check failed."))


if __name__ == "__main__":
    unittest.main()