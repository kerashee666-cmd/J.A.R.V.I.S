#!/usr/bin/env python
"""
tools/acceptance.py - one command that says whether the build is good.

WHAT IT RUNS, IN ORDER
    1. the unit suite (every tests/*.py and tests/spatial/*.py)
    2. tools/agency_bench.py  - the screen control, on windows it makes
    3. tools/perception_bench.py - the being: noticing, deciding, not overreaching
    4. tools/live_check.py     - only with --live, because it spends API quota:
                                does the live conversation hold a turn at all

    The two benches drive REAL windows they create themselves, so they open
    and close windows on the desktop and take a minute. That is the point:
    the loop is honest on windows it controls, and nothing else is.

    python tools/acceptance.py
    python tools/acceptance.py --live
    python tools/acceptance.py --json report.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_modules() -> list[str]:
    """Every test module in the repo, as importable names.

    tests/ is not a package (there is no __init__.py), so discovery from the
    command line does not find them; naming them does.
    """
    names: list[str] = []
    for path in sorted((ROOT / "tests").rglob("test_*.py")):
        rel = path.relative_to(ROOT).with_suffix("")
        names.append(".".join(rel.parts))
    return names


def run_suite() -> tuple[bool, str]:
    """The unit suite - each module in its OWN process.

    One process for everything is not an option here: the whole set in one
    interpreter takes the process down (a fast-fail from a COM teardown
    between modules), which is not a test failure but the end of the run.
    A module per process keeps the result honest: one bad module is one
    failed module, and the rest are still measured.
    """
    total = 0
    failed: list[str] = []
    for name in test_modules():
        proc = subprocess.run([sys.executable, "-m", "unittest", name],
                              cwd=str(ROOT), capture_output=True, text=True)
        tail = [line for line in (proc.stdout or "").splitlines() if line.strip()]
        ran = ""
        for line in reversed(tail):
            if line.startswith("Ran ") or line.startswith("OK") or line.startswith("FAILED"):
                ran = line
                break
        if proc.returncode == 0:
            total += 1
        else:
            failed.append(f"{name} - {ran or (proc.stderr or '').strip()[:120]}")
    detail = f"{total}/{len(test_modules())} modules passed"
    if failed:
        detail += "; failed: " + "; ".join(failed)
    return (not failed), detail


def run_tool(name: str, extra: list | None = None) -> tuple[bool, str]:
    """One of the benches, in its own process."""
    cmd = [sys.executable, "-u", str(ROOT / "tools" / name)] + list(extra or [])
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    tail = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    summary = ""
    for line in reversed(tail):
        if "checks passed" in line or "FAILED" in line or "OK -" in line:
            summary = line.strip()
            break
    if not summary:
        summary = tail[-1] if tail else (proc.stderr or "").strip()
    label = f"{name} ({time.time() - started:.0f}s)"
    if proc.returncode == 0:
        return True, f"{label}: {summary}"
    return False, f"{label}: FAILED - {summary}"


# ---- MAIN ----

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Run everything and say whether it is good.")
    ap.add_argument("--live", action="store_true",
                    help="also spend API quota on a real live conversation")
    ap.add_argument("--json", help="write the report to this file")
    args = ap.parse_args()

    print("=" * 66)
    print("  ACCEPTANCE")
    print("=" * 66)

    results: list[dict] = []

    print("[1/4] the unit suite", flush=True)
    ok, detail = run_suite()
    results.append({"name": "unit suite", "ok": ok, "detail": detail})
    print(f"      -> {detail}", flush=True)

    print("[2/4] the agency bench (screen control)", flush=True)
    ok, detail = run_tool("agency_bench.py")
    results.append({"name": "agency bench", "ok": ok, "detail": detail})
    print(f"      -> {detail}", flush=True)

    print("[3/4] the perception bench (the being)", flush=True)
    ok, detail = run_tool("perception_bench.py")
    results.append({"name": "perception bench", "ok": ok, "detail": detail})
    print(f"      -> {detail}", flush=True)

    if args.live:
        print("[4/4] the live check (a real conversation, spends quota)", flush=True)
        ok, detail = run_tool("live_check.py")
        results.append({"name": "live check", "ok": ok, "detail": detail})
        print(f"      -> {detail}", flush=True)
    else:
        print("[4/4] the live check - skipped (add --live to spend quota on one)",
              flush=True)

    failed = [r for r in results if not r["ok"]]
    print("")
    print("=" * 66)
    if failed:
        print(f"  {len(failed)} of {len(results)} checks FAILED")
        for r in failed:
            print("    - " + r["name"] + ": " + r["detail"])
    else:
        print(f"  all {len(results)} checks passed")
    print("=" * 66)

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"checks": len(results),
                                   "results": results}, indent=2),
                       encoding="utf-8")
        print(f"  Report written to {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
