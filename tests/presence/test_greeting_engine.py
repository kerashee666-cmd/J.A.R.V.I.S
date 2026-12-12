import asyncio
import base64
import tempfile
import unittest
from pathlib import Path

from presence.greeting_engine import (
    GreetingContext,
    GreetingEngine,
    build_greeting_prompt,
)
from presence.session_store import PresenceStore


_CONTEXT = GreetingContext(
    current_time_local="09:30",
    day_of_week="Monday",
    time_of_day="morning",
    absence_duration_human="first session today",
    trigger_reason="startup_arrival",
    recent_interactions=("Reviewing a software design",),
    active_app_context="Code.exe",
)


class _Protector:
    @staticmethod
    def protect(value):
        return b"enc:" + base64.b64encode(value)

    @staticmethod
    def unprotect(value):
        return base64.b64decode(value[4:])


class GreetingEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = PresenceStore(Path(self.temp.name) / "presence.sqlite3", _Protector)
        self.session = self.store.create_session(now=100, state="OWNER_PRESENT")

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_prompt_contains_only_sanitized_text_context_and_recent_greetings(self):
        prompt = build_greeting_prompt(_CONTEXT, [{
            "greeting_text": "Welcome back.",
        }])
        self.assertIn("Welcome back.", prompt)
        self.assertIn("Code.exe", prompt)
        self.assertIn("startup_arrival", prompt)
        self.assertNotIn("embedding", prompt.casefold())
        self.assertNotIn("image", prompt.casefold())

    def test_success_dispatches_once_and_persists_greeting(self):
        spoken = []
        engine = GreetingEngine(
            self.store,
            generate=lambda prompt: "Good to see you at the console.",
            dispatch=lambda text: spoken.append(text) or True,
            enabled=lambda: True,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
        )
        result = asyncio.run(engine.greet(
            self.session, _CONTEXT, now=lambda: 100,
        ))
        self.assertTrue(result)
        self.assertEqual(spoken, ["Good to see you at the console."])
        self.assertEqual(self.store.get_session(self.session)["greeted"], 1)
        self.assertEqual(
            self.store.recent_greetings()[0]["greeting_text"],
            "Good to see you at the console.",
        )

    def test_disabled_or_busy_greeting_is_never_dispatched(self):
        spoken = []
        engine = GreetingEngine(
            self.store,
            generate=lambda _prompt: "Fresh wording.",
            dispatch=lambda text: spoken.append(text) or True,
            enabled=lambda: False,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
        )
        self.assertFalse(asyncio.run(engine.greet(
            self.session, _CONTEXT, now=lambda: 100,
        )))
        self.assertEqual(spoken, [])
        self.assertFalse(self.store.get_session(self.session)["greeted"])

    def test_generation_failure_suppresses_speech_and_releases_atomic_claim(self):
        messages = []

        def fail(_prompt):
            raise TimeoutError("offline")

        engine = GreetingEngine(
            self.store,
            generate=fail,
            dispatch=lambda _text: self.fail("must not dispatch"),
            enabled=lambda: True,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
            logger=messages.append,
        )
        self.assertFalse(asyncio.run(engine.greet(
            self.session, _CONTEXT, now=lambda: 100,
        )))
        self.assertIn("suppressed", messages[0])
        self.assertFalse(self.store.get_session(self.session)["greeted"])
        self.assertTrue(self.store.claim_greeting(
            self.session, now=101, cooldown_seconds=0,
        ))

    def test_near_duplicate_greeting_is_suppressed(self):
        first = GreetingEngine(
            self.store,
            generate=lambda _prompt: "Good morning, welcome back.",
            dispatch=lambda _text: True,
            enabled=lambda: True,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
        )
        self.assertTrue(asyncio.run(first.greet(
            self.session, _CONTEXT, now=lambda: 100,
        )))
        next_session = self.store.create_session(now=200, state="OWNER_PRESENT")
        spoken = []
        duplicate = GreetingEngine(
            self.store,
            generate=lambda _prompt: "Good morning welcome back",
            dispatch=lambda text: spoken.append(text) or True,
            enabled=lambda: True,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
        )
        self.assertFalse(asyncio.run(duplicate.greet(
            next_session, _CONTEXT, now=lambda: 200,
        )))
        self.assertEqual(spoken, [])

    def test_dispatch_rejection_does_not_mark_session_greeted(self):
        engine = GreetingEngine(
            self.store,
            generate=lambda _prompt: "A new greeting.",
            dispatch=lambda _text: False,
            enabled=lambda: True,
            ready=lambda: True,
            cooldown_seconds=0,
            readiness_wait_seconds=0,
        )
        self.assertFalse(asyncio.run(engine.greet(
            self.session, _CONTEXT, now=lambda: 100,
        )))
        self.assertFalse(self.store.get_session(self.session)["greeted"])

    def test_context_rejects_unbounded_or_non_text_inputs(self):
        with self.assertRaises(ValueError):
            GreetingContext(
                current_time_local="x" * 161,
                day_of_week="Monday",
                time_of_day="morning",
                absence_duration_human="",
                trigger_reason="arrival",
            )
        with self.assertRaises(ValueError):
            GreetingContext(
                current_time_local="09:30",
                day_of_week="Monday",
                time_of_day="morning",
                absence_duration_human="",
                trigger_reason="arrival",
                recent_interactions=("x", "y", "z", "too many"),
            )


if __name__ == "__main__":
    unittest.main()
