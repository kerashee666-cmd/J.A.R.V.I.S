"""Which model writes the visualizations, and does it answer?

    python tools/visualization_provider_check.py
    python tools/visualization_provider_check.py --live
    python tools/visualization_provider_check.py --models

WHY THIS EXISTS
    The scenes are written by the service under ENGINE & PROVIDERS ->
    CODING, and Gemini stands behind it. That is a setting in one place
    and a key in another, and the only way to know the key works is to
    ask the service something.

    So this does exactly that, through the same path the generator uses.
    The key is never printed - only whether one is stored.

WHAT IT MEANS
    With no coding provider set, Gemini writes the scenes and nothing is
    broken. With one set, it goes first and Gemini is the fallback: if
    the service is down, has no key, or answers with nothing usable, the
    ladder still ends in an answer rather than in silence.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization.generator import (coding_provider, provider_label,
                                          provider_model)


def _stored_settings(provider_id: str) -> dict:
    """The settings behind a provider, as the panel stored them."""
    try:
        from memory.config_manager import get_provider_config
        return get_provider_config(provider_id) or {}
    except Exception:
        return {}


def report() -> None:
    provider = coding_provider()
    if not provider:
        print("CODING PROVIDER: none is set.")
        print("  Gemini writes the scenes. Set a service under")
        print("  ENGINE & PROVIDERS -> CODING to change that.")
        return

    cfg = _stored_settings(provider)
    key = str(cfg.get("api_key") or "")
    print("CODING PROVIDER: this is what writes the scenes.")
    print("  service   " + provider)
    print("  name      " + (provider_label(provider) or provider))
    print("  model     " + (provider_model(provider) or "(not set)"))
    print("  address   " + str(cfg.get("base_url") or "(not set)"))
    print("  key       " + ("stored" if key.strip()
                            else "NOT SET - Gemini will write the scenes"))
    if not key.strip():
        print()
        print("  Paste the key into the panel: ENGINE & PROVIDERS -> CODING")
        print("  -> the service -> API key. The key is never read from a")
        print("  chat message and never written by a script.")


def live(timeout_ms: int) -> int:
    """One real question, through the ladder the generator uses."""
    from core import gemini

    provider = coding_provider()
    prompt = ("Reply with exactly this JSON object and nothing else: "
              '{"ok": true}')
    start = time.time()
    if provider:
        response = gemini.call(prompt, tier=gemini.SMART,
                               timeout_ms=timeout_ms, provider=provider)
    else:
        response = gemini.call(prompt, tier=gemini.SMART,
                               timeout_ms=timeout_ms)
    elapsed = time.time() - start

    text = str(getattr(response, "text", "") or "").strip()
    if not text:
        print("LIVE CHECK: nothing answered after %.1f s." % elapsed)
        print("  The key was refused, the service is down, or the model")
        print("  name is not one this endpoint serves.")
        return 1

    source = str(getattr(response, "source", "") or "gemini")
    print("LIVE CHECK: answered in %.1f s by %s." % (elapsed, source))
    print("  reply: " + text[:200].replace("\n", " "))
    value = gemini.parse_json(text)
    readable = isinstance(value, dict) and bool(value.get("ok"))
    print("  json:   " + ("readable" if readable else "NOT readable as JSON"))
    return 0 if readable else 1


def models() -> int:
    """What the endpoint says it serves - the list the panel shows."""
    provider = coding_provider()
    if not provider:
        print("No coding provider is set, so there is no endpoint to ask.")
        return 1
    try:
        from providers import registry
        cfg = _stored_settings(provider)
        llm = registry.build(provider, cfg)
        names = llm.models()
    except Exception as exc:
        print("The endpoint could not be asked: " + str(exc))
        return 1
    if not names:
        print("The endpoint offered no models.")
        return 1
    print("The endpoint serves %d models. Pick one in the panel:" % len(names))
    for name in names:
        print("  " + name)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Which model writes the visualizations, and does it answer?")
    parser.add_argument("--live", action="store_true",
                        help="ask the service one real question")
    parser.add_argument("--models", action="store_true",
                        help="list the models the endpoint serves")
    parser.add_argument("--timeout", type=int, default=120_000,
                        help="milliseconds for the live question")
    args = parser.parse_args()

    report()
    if args.models:
        print()
        models()
    if args.live:
        print()
        return live(args.timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
