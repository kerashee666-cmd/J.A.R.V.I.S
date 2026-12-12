"""Win32 lock, display, and suspend notifications for the existing Qt window."""
from __future__ import annotations

import ctypes
import sys
import uuid
from dataclasses import dataclass
from typing import Callable

from PyQt6.QtCore import QAbstractNativeEventFilter


WM_WTSSESSION_CHANGE = 0x02B1
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
WTS_SESSION_LOCK = 0x0007
WTS_SESSION_UNLOCK = 0x0008

GUID_CONSOLE_DISPLAY_STATE = uuid.UUID("6fe69556-704a-47a0-8f24-c28d936fda47")
GUID_SESSION_DISPLAY_STATUS = uuid.UUID("2b84c20e-ad23-4ddf-93db-05ffbd7efca5")


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]


class _PowerSetting(ctypes.Structure):
    _fields_ = [
        ("guid", _Guid),
        ("data_length", ctypes.c_uint32),
        ("data", ctypes.c_ubyte * 4),
    ]


def decode_session_change(message: int, wparam: int) -> str | None:
    if message != WM_WTSSESSION_CHANGE:
        return None
    if wparam == WTS_SESSION_LOCK:
        return "windows_locked"
    if wparam == WTS_SESSION_UNLOCK:
        return "windows_unlocked"
    return None


def decode_power_change(
    message: int,
    wparam: int,
    *,
    setting_guid: uuid.UUID | None = None,
    setting_value: int | None = None,
) -> str | None:
    if message != WM_POWERBROADCAST:
        return None
    if wparam == PBT_APMSUSPEND:
        return "system_sleep"
    if wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND):
        return "system_resumed"
    if (
        wparam == PBT_POWERSETTINGCHANGE
        and setting_guid in (
            GUID_CONSOLE_DISPLAY_STATE,
            GUID_SESSION_DISPLAY_STATUS,
        )
        and setting_value in (0, 1, 2)
    ):
        return "display_off" if setting_value == 0 else "display_on"
    return None


class _NativeEventFilter(QAbstractNativeEventFilter):
    def __init__(self, notify: Callable[[str], None]):
        super().__init__()
        self._notify = notify

    def nativeEventFilter(self, event_type, message):
        if sys.platform != "win32" or bytes(event_type) != b"windows_generic_MSG":
            return False, 0
        try:
            import ctypes
            from ctypes import wintypes

            native = ctypes.cast(
                int(message), ctypes.POINTER(wintypes.MSG)
            ).contents
            event = decode_session_change(native.message, native.wParam)
            if event is None and native.message == WM_POWERBROADCAST:
                setting_guid = None
                setting_value = None
                if native.wParam == PBT_POWERSETTINGCHANGE and native.lParam:
                    setting = ctypes.cast(
                        native.lParam, ctypes.POINTER(_PowerSetting)
                    ).contents
                    if setting.data_length >= 1:
                        setting_guid = uuid.UUID(
                            bytes_le=ctypes.string_at(
                                ctypes.byref(setting.guid),
                                ctypes.sizeof(_Guid),
                            )
                        )
                        setting_value = int(setting.data[0])
                event = decode_power_change(
                    native.message,
                    native.wParam,
                    setting_guid=setting_guid,
                    setting_value=setting_value,
                )
            if event:
                self._notify(event)
        except Exception as exc:
            print(f"[Presence] Windows native notification failed: {exc}")
        return False, 0


@dataclass(frozen=True, slots=True)
class RegistrationStatus:
    available: bool
    session: bool
    suspend_resume: bool
    console_display: bool
    session_display: bool
    event_filter: bool
    message: str


def _native_guid(value: uuid.UUID):
    return _Guid(
        value.fields[0], value.fields[1], value.fields[2],
        (ctypes.c_ubyte * 8)(*value.bytes[8:]),
    )


class WindowsSessionNotifications:
    """Owns registrations and filter lifetime for one existing top-level HWND."""

    def __init__(self, hwnd: int, notify: Callable[[str], None]):
        if type(hwnd) is not int or hwnd <= 0:
            raise ValueError("a valid native window handle is required")
        self.hwnd = hwnd
        self.notify = notify
        self._filter: _NativeEventFilter | None = None
        self._app = None
        self._wts = None
        self._user32 = None
        self._wts_registered = False
        self._suspend_handle = None
        self._display_handles: list[object] = []
        self.status = RegistrationStatus(
            False, False, False, False, False, False,
            "Windows notifications have not been registered",
        )

    def register(self, app) -> RegistrationStatus:
        if sys.platform != "win32":
            self.status = RegistrationStatus(
                False, False, False, False, False, False,
                "Windows session notifications are only available on Windows",
            )
            return self.status
        import ctypes

        self._app = app
        details = []
        try:
            self._wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
            self._wts.WTSRegisterSessionNotification.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32,
            ]
            self._wts.WTSRegisterSessionNotification.restype = ctypes.c_int
            self._wts_registered = bool(
                self._wts.WTSRegisterSessionNotification(
                    ctypes.c_void_p(self.hwnd), 0,
                )
            )
        except (AttributeError, OSError) as exc:
            details.append(f"WTS registration failed: {exc}")

        try:
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._user32.RegisterSuspendResumeNotification.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32,
            ]
            self._user32.RegisterSuspendResumeNotification.restype = ctypes.c_void_p
            self._suspend_handle = self._user32.RegisterSuspendResumeNotification(
                ctypes.c_void_p(self.hwnd), 0,
            )
            if not self._suspend_handle:
                details.append("suspend/resume registration failed")
        except (AttributeError, OSError) as exc:
            details.append(f"suspend/resume registration failed: {exc}")

        display_status = []
        try:
            self._user32.RegisterPowerSettingNotification.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ]
            self._user32.RegisterPowerSettingNotification.restype = ctypes.c_void_p
            for guid_value in (
                GUID_CONSOLE_DISPLAY_STATE,
                GUID_SESSION_DISPLAY_STATUS,
            ):
                guid = _native_guid(guid_value)
                handle = self._user32.RegisterPowerSettingNotification(
                    ctypes.c_void_p(self.hwnd), ctypes.byref(guid), 0,
                )
                display_status.append(bool(handle))
                if handle:
                    self._display_handles.append(handle)
            if not all(display_status):
                details.append("one or more display-state registrations failed")
        except (AttributeError, OSError) as exc:
            details.append(f"display-state registration failed: {exc}")
            display_status = [False, False]

        filter_installed = False
        self._filter = _NativeEventFilter(self.notify)
        try:
            if app is None:
                raise RuntimeError("Qt application instance is unavailable")
            app.installNativeEventFilter(self._filter)
            filter_installed = True
        except Exception as exc:
            details.append(f"Qt native event filter installation failed: {exc}")

        session_ok = self._wts_registered
        suspend_ok = bool(self._suspend_handle)
        console_ok = len(display_status) > 0 and display_status[0]
        session_display_ok = len(display_status) > 1 and display_status[1]
        available = (
            session_ok and suspend_ok and console_ok and session_display_ok
            and filter_installed
        )
        if not session_ok:
            details.append("lock/unlock notifications unavailable")
        if not suspend_ok:
            details.append("sleep/resume notifications unavailable")
        self.status = RegistrationStatus(
            bool(available), bool(session_ok), bool(suspend_ok),
            bool(console_ok), bool(session_display_ok), filter_installed,
            "All required Windows notifications registered"
            if available else "; ".join(details) or "Windows notifications unavailable",
        )
        return self.status

    def close(self) -> None:
        import ctypes

        if self._app is not None and self._filter is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception as exc:
                print(f"[Presence] could not remove Windows native event filter: {exc}")
        if self._wts_registered and self._wts is not None:
            try:
                self._wts.WTSUnRegisterSessionNotification.argtypes = [
                    ctypes.c_void_p,
                ]
                self._wts.WTSUnRegisterSessionNotification.restype = ctypes.c_int
                if not self._wts.WTSUnRegisterSessionNotification(
                    ctypes.c_void_p(self.hwnd)
                ):
                    print("[Presence] Windows lock notification unregistration failed")
            except (AttributeError, OSError) as exc:
                print(f"[Presence] could not unregister Windows lock notifications: {exc}")
        if self._user32 is not None:
            for handle in self._display_handles:
                try:
                    self._user32.UnregisterPowerSettingNotification.argtypes = [
                        ctypes.c_void_p,
                    ]
                    self._user32.UnregisterPowerSettingNotification.restype = ctypes.c_int
                    if not self._user32.UnregisterPowerSettingNotification(handle):
                        print("[Presence] display notification unregistration failed")
                except (AttributeError, OSError) as exc:
                    print(f"[Presence] could not unregister display notifications: {exc}")
            if self._suspend_handle:
                try:
                    self._user32.UnregisterSuspendResumeNotification.argtypes = [
                        ctypes.c_void_p,
                    ]
                    self._user32.UnregisterSuspendResumeNotification.restype = ctypes.c_int
                    if not self._user32.UnregisterSuspendResumeNotification(
                        self._suspend_handle
                    ):
                        print("[Presence] suspend/resume unregistration failed")
                except (AttributeError, OSError) as exc:
                    print(f"[Presence] could not unregister suspend notifications: {exc}")
        self._display_handles.clear()
        self._suspend_handle = None
        self._wts_registered = False
        self._filter = None
        self._app = None
        self.status = RegistrationStatus(
            False, False, False, False, False, False,
            "Windows notifications have been closed",
        )
