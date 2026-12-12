"""Check whether this PC can unlock itself with Windows Hello Face, and
walk through the setup.

Why this exists
---------------
JARVIS cannot unlock the Windows session. The credential chain on the Windows
secure desktop belongs to Windows Hello, and nothing a plugin or a Python
process runs can take its place - not with the right face, not with the right
templates. That is a property of Windows, not a gap in this project.

So the machine's own face unlock is set up the Windows way, and this script
tells you exactly what is missing and opens the page where you set it up.

Windows Hello Face on Windows 10 needs three things:
  1. Windows 10 version 1903 or newer (the Face option exists on Home too)
  2. A Hello-compatible camera - the infrared one, which is what makes it
     work in a dark room
  3. A Windows Hello PIN, set BEFORE the face, because the PIN is the
     fallback the face signs into

Usage:
    python tools/hello_face_check.py
    python tools/hello_face_check.py --open
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


_OK = "ok  "
_NO = "--  "
_WARN = "!!  "


def _reg_value(root: int, path: str, name: str):
    import winreg

    try:
        with winreg.OpenKey(root, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _key_exists(root: int, path: str) -> bool:
    import winreg

    try:
        with winreg.OpenKey(root, path):
            return True
    except OSError:
        return False


def _service_start_type(name: str):
    import winreg

    path = "SYSTEM\\CurrentControlSet\\Services\\" + name
    value = _reg_value(winreg.HKEY_LOCAL_MACHINE, path, "Start")
    return {2: "automatic", 3: "manual", 4: "disabled"}.get(value, "unknown")


def _ir_camera() -> tuple[bool, str]:
    """Is there an infrared camera? That is the one Windows Hello Face wants."""
    try:
        from vision.camera_discovery import discover_cameras

        report = discover_cameras()
        ir = report.ir_sources
        if ir:
            names = ", ".join(source.name for source in ir)
            return True, names
        rgb = report.rgb_sources
        if rgb:
            return False, (
                "no infrared camera found - only "
                + ", ".join(source.name for source in rgb)
            )
        return False, "no camera was found at all"
    except Exception as exc:
        return False, "could not enumerate cameras: " + str(exc)


def check() -> dict:
    import winreg

    version = sys.getwindowsversion()
    build = version.build
    release = _reg_value(
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
        "DisplayVersion",
    ) or "?"

    biometric_service = _service_start_type("WbioSrvc")
    hello_face_data = Path(os.environ.get("ProgramData", r"C:\ProgramData")) \
        / "Microsoft" / "HelloFace"
    face_enrolled = hello_face_data.is_dir() and any(hello_face_data.iterdir())

    pin_paths = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\PassportForWork\Pin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\PassportForWork\Pin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\PassportForWork\Ngc"),
    )
    pin_set = any(_key_exists(root, path) for root, path in pin_paths)
    ngc = _key_exists(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Ngc")

    has_ir, ir_detail = _ir_camera()

    return {
        "build": build,
        "release": release,
        "modern_enough": build >= 1903,
        "biometric_service": biometric_service,
        "has_ir_camera": has_ir,
        "ir_detail": ir_detail,
        "pin_set": pin_set,
        "ngc_present": ngc,
        "face_enrolled": face_enrolled,
    }


def report(result: dict) -> None:
    print("=" * 68)
    print("  WINDOWS HELLO FACE - can this PC unlock itself by seeing you?")
    print("=" * 68)

    build = result["build"]
    release = result["release"]
    print()
    print(f"  Windows 10 {release} (build {build})")
    if result["modern_enough"]:
        print(f"  [{_OK}] Windows Hello Face is supported on this version")
    else:
        print(f"  [{_NO}] Too old - Windows Hello Face needs build 1903 or newer")

    service = result["biometric_service"]
    if service == "disabled":
        print(f"  [{_NO}] The Windows Biometric Service is DISABLED")
    elif service == "unknown":
        print(f"  [{_WARN}] The Windows Biometric Service was not found")
    else:
        print(f"  [{_OK}] Windows Biometric Service: {service}")

    if result["has_ir_camera"]:
        print(f"  [{_OK}] Infrared camera: {result['ir_detail']}")
        print("        This is the camera Windows Hello Face uses, and it is")
        print("        why face unlock still works in a dark room.")
    else:
        print(f"  [{_NO}] {result['ir_detail']}")
        print("        Without an infrared camera Windows cannot do a face")
        print("        unlock on its own. A PIN, a fingerprint reader or a")
        print("        security key would still work.")

    if result["pin_set"]:
        print(f"  [{_OK}] A Windows Hello PIN is set")
    else:
        print(f"  [{_NO}] No Windows Hello PIN yet")
        print("        The PIN comes FIRST. Windows signs your face into the")
        print("        PIN, so the Face option stays greyed out until there")
        print("        is one.")

    if result["face_enrolled"]:
        print(f"  [{_OK}] A face is enrolled - Windows can already see you")
    else:
        print(f"  [{_NO}] No face enrolled yet")

    ready = (
        result["modern_enough"]
        and result["has_ir_camera"]
        and result["pin_set"]
        and result["face_enrolled"]
    )
    print()
    if ready:
        print("  READY. This PC already unlocks when it sees you.")
        return

    print("  TO FINISH (two minutes, by hand):")
    print("    1. Settings - Accounts - Sign-in options")
    print("    2. Windows Hello PIN - Add")
    print("       (a PIN you will remember; it is the fallback)")
    print("    3. Windows Hello Face - Set up, and look at the camera")
    print()
    print("  Then the PC unlocks by itself when you walk up to it.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true",
                        help="open Settings - Accounts - Sign-in options")
    parser.add_argument("--json", action="store_true",
                        help="print the machine-readable result")
    args = parser.parse_args()

    if sys.platform != "win32":
        print("Windows Hello is a Windows feature; this is not Windows.")
        return 2

    result = check()
    report(result)

    if args.json:
        import json
        print()
        print(json.dumps(result, indent=2, default=str))

    if args.open:
        try:
            os.startfile("ms-settings:signinoptions")
            print()
            print("  Opened Settings - Accounts - Sign-in options.")
        except Exception as exc:
            print()
            print("  Could not open the Settings page: " + str(exc))
            print("  Open it yourself: Start - type 'sign-in options'.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
