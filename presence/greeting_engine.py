"""Policy-gated, fresh greetings through injected Gemini and JARVIS speech paths."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Callable

from presence.session_store import PresenceStore


@dataclass(frozen=True, slots=True)
class GreetingContext:
    current_time_local: str
    day_of_week: str
    time_of_day: str
    absence_duration_human: str
    trigger_reason: str
    recent_interactions: tuple[str, ...] = ()
    active_app_context: str = ""

    def __post_init__(self) -> None:
        for field in (
            "current_time_local", "day_of_week", "time_of_day",
            "absence_duration_human", "trigger_reason", "active_app_context",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or len(value) > 160:
                raise ValueError(f"{field} must be text of at most 160 characters")
        if not isinstance(self.recent_interactions, tuple) or len(self.recent_interactions) > 3:
            raise ValueError("recent_interactions must contain at most three strings")
        if any(not isinstance(item, str) or len(item) > 240 for item in self.recent_interactions):
            raise ValueError("each recent interaction must be text of at most 240 characters")

    def sanitized(self) -> dict[str, object]:
        """Return a text-only allowlist; images, embeddings, and arbitrary extras cannot enter."""
        return {
            "current_time_local": self.current_time_local,
            "day_of_week": self.day_of_week,
            "time_of_day": self.time_of_day,
            "absence_duration_human": self.absence_duration_human,
            "trigger_reason": self.trigger_reason,
            "recent_interactions": self.recent_interactions,
            "active_app_context": self.active_app_context,
        }


def build_greeting_prompt(
    context: GreetingContext, recent_greetings: list[dict],
) -> str:
    recent_text = [
        str(item.get("greeting_text") or "")[:240]
        for item in recent_greetings[:5]
        if isinstance(item, dict) and item.get("greeting_text")
    ]
    context_data = context.sanitized()
    return (
        "You are JARVIS. Write one concise, natural, warm spoken greeting "
        "of one or two short sentences. Use no markdown or emoji. "
        "Use the supplied context subtly; do not imply surveillance, claim "
        "Windows was unlocked, or invent events. Do not repeat the structure, "
        "opening phrase, or wording of these recent greetings: "
        f"{recent_text!r}. Context: {context_data!r}"
    )


class GreetingEngine:
    """Coordinates eligibility, per-session claiming, generation, and dispatch."""

    def __init__(
        self,
        store: PresenceStore,
        *,
        generate: Callable[[str], str],
        dispatch: Callable[[str], bool],
        enabled: Callable[[], bool],
        ready: Callable[[], bool],
        cooldown_seconds: float = 1200.0,
        generation_timeout_seconds: float = 5.0,
        readiness_wait_seconds: float = 4.0,
        logger: Callable[[str], None] | None = None,
    ):
        for value, name in (
            (cooldown_seconds, "cooldown_seconds"),
            (generation_timeout_seconds, "generation_timeout_seconds"),
            (readiness_wait_seconds, "readiness_wait_seconds"),
        ):
            if (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or value < 0
            ):
                raise ValueError(f"{name} must be non-negative")
        self.store = store
        self.generate = generate
        self.dispatch = dispatch
        self.enabled = enabled
        self.ready = ready
        self.cooldown_seconds = float(cooldown_seconds)
        self.generation_timeout_seconds = float(generation_timeout_seconds)
        self.readiness_wait_seconds = float(readiness_wait_seconds)
        self.logger = logger or (lambda _message: None)

    async def greet(
        self,
        session_id: str,
        context: GreetingContext,
        *,
        now: Callable[[], float] = time.time,
    ) -> bool:
        """Speak once only when all gates pass; suppress on any generation failure."""
        if not self.enabled():
            return False
        if not await self._wait_until_ready():
            return False
        claimed_at = now()
        if not self.store.claim_greeting(
            session_id,
            now=claimed_at,
            cooldown_seconds=self.cooldown_seconds,
        ):
            return False
        try:
            history = self.store.recent_greetings(5)
            prompt = build_greeting_prompt(context, history)
            try:
                generated = await asyncio.wait_for(
                    asyncio.to_thread(self.generate, prompt),
                    timeout=self.generation_timeout_seconds,
                )
            except Exception as exc:
                self.logger(
                    f"Greeting generation unavailable; speech suppressed: "
                    f"{type(exc).__name__}: {exc}"
                )
                return False
            greeting = self._clean_text(generated)
            if not greeting or not self._novel(greeting, history):
                self.logger("Greeting was empty or repetitive; speech suppressed.")
                return False
            if not self.enabled() or not await self._wait_until_ready():
                return False
            if not self.dispatch(greeting):
                self.logger("Greeting was not accepted by the speech path.")
                return False
            recorded_at = now()
            return self.store.record_greeting(
                session_id,
                greeting,
                repr(context.sanitized()),
                used_gemini=True,
                now=recorded_at,
            )
        finally:
            self.store.release_greeting_claim(session_id)

    async def _wait_until_ready(self) -> bool:
        if self.ready():
            return True
        deadline = time.monotonic() + self.readiness_wait_seconds
        while time.monotonic() < deadline:
            if self.ready():
                return True
            await asyncio.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        return False

    @staticmethod
    def _clean_text(value: object) -> str:
        if not isinstance(value, str):
            return ""
        clean = re.sub(r"\s+", " ", value).strip()
        clean = clean.strip("`*_# ")
        return clean[:240]

    @staticmethod
    def _novel(candidate: str, history: list[dict]) -> bool:
        from core.presence import greeting_is_novel
        return all(
            greeting_is_novel(candidate, str(item.get("greeting_text") or ""))
            for item in history
        )
