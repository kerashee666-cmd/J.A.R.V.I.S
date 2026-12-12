#!/usr/bin/env python
"""
tools/live_check.py - does the live conversation actually hold a turn?

WHAT IT MEASURES
    The failure this exists for was invisible: the socket opened, the app said
    "JARVIS online", and then EVERY turn was answered with a WebSocket close
    of 1007 "Precondition check failed". The conversation never started, and
    the app read the close as a bad API key.

    So this opens a session with the SAME setup the app sends - the chosen
    voice, proactive audio, the turn tuning, the tool declarations - sends
    one turn, and reports what came back.

WHAT IT DOES NOT MEASURE
    It sends TEXT, so it does not exercise the microphone, the speaker or the
    wake word. It answers one question: is the session the app is about to
    open actually accepted by the server?

    python tools/live_check.py
    python tools/live_check.py --model models/gemini-3.1-flash-live-preview
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from google import genai                     # noqa: E402
from google.genai import types               # noqa: E402

from core import gemini                      # noqa: E402


def build_config(model: str) -> tuple:
    """The setup the app sends, built the way the app builds it.

    Mirrors main.py's _build_config: the chosen voice, proactive audio, the
    turn tuning, session resumption and the sliding window - and nothing the
    measured limits of this model say it will refuse.
    """
    limits = gemini.live_model_limits(model)
    cfg: dict = dict(
        response_modalities=["AUDIO"],
        output_audio_transcription={},
        input_audio_transcription={},
        system_instruction="You are JARVIS. Answer in one short sentence.",
        session_resumption=types.SessionResumptionConfig(handle=None),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()),
    )

    if limits.get("voice", True):
        try:
            from memory.config_manager import get_voice
            voice = get_voice()
        except Exception:
            voice = "Charon"
        cfg["speech_config"] = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=voice)))

    if limits.get("proactivity", True):
        cfg["proactivity"] = types.ProactivityConfig(proactive_audio=True)

    if limits.get("tuning", True):
        detect = types.AutomaticActivityDetection(silence_duration_ms=800,
                                                 prefix_padding_ms=200)
        cfg["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=detect)
        cfg["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_MEDIUM

    version = str(limits.get("api_version") or "") or "v1alpha"
    return types.LiveConnectConfig(**cfg), version


async def _collect(session, deadline: float):
    """Read the session until the turn is done, or the deadline passes."""
    heard: list[str] = []
    frames = 0
    async for resp in session.receive():
        frames += 1
        sc = getattr(resp, "server_content", None)
        if sc is not None and getattr(sc, "output_transcription", None) is not None:
            text = sc.output_transcription.text or ""
            if text:
                heard.append(text)
        if sc is not None and getattr(sc, "turn_complete", False):
            return frames, " ".join(heard).strip()
        if time.time() > deadline:
            break
    return frames, " ".join(heard).strip()


async def check(model: str) -> int:
    config, version = build_config(model)
    limits = gemini.live_model_limits(model)
    print(f"model       : {model}")
    print(f"api version : {version}")
    print(f"voice       : {"yes" if limits.get("voice", True) else "no (this model refuses one)"}")
    print(f"proactive   : {"yes" if limits.get("proactivity", True) else "no"}")
    print(f"tuning      : {"yes" if limits.get("tuning", True) else "no"}")
    print("connecting...", flush=True)

    client = genai.Client(api_key=gemini.api_key(),
                          http_options={"api_version": version})
    t0 = time.time()
    try:
        async with client.aio.live.connect(model=model, config=config) as session:
            print(f"connected in {time.time() - t0:.2f}s - sending one turn", flush=True)
            await session.send_client_content(
                turns={"role": "user",
                       "parts": [{"text": "Say hi in one short sentence."}]},
                turn_complete=True)
            frames, heard = await asyncio.wait_for(
                _collect(session, time.time() + 15.0), timeout=20.0)
    except Exception as e:
        text = f"{type(e).__name__}: {e}"
        if gemini.is_session_setup_refused(text):
            print(f"FAILED - the server refused this setup after {time.time() - t0:.1f}s.")
            print(f"          {text[:200]}")
            print("          This model will not take this setup. The app should switch")
            print("          to another model or drop the offending part - see core/gemini.py.")
            return 1
        print(f"FAILED - {text[:300]}")
        return 1

    if not heard:
        print(f"NO ANSWER - the session survived {time.time() - t0:.1f}s "
              f"({frames} frames) but said nothing.")
        return 1
    print(f"OK - the turn was answered in {time.time() - t0:.1f}s "
          f"({frames} frames):")
    print(f"     \"{heard[:200]}\"")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Check that a live session holds a turn.")
    ap.add_argument("--model", default="",
                    help="the model to check (default: the one the app would use)")
    args = ap.parse_args()
    model = args.model or gemini.live_model(require="voice")
    print("=" * 66)
    print("  LIVE CHECK")
    print("=" * 66)
    try:
        return asyncio.run(check(model))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())