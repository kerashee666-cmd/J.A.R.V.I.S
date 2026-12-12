import ctypes
import sys
import unittest
import uuid
from unittest.mock import patch

from core.windows_session import (
    GUID_CONSOLE_DISPLAY_STATE,
    GUID_SESSION_DISPLAY_STATUS,
    PBT_APMSUSPEND,
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    PBT_POWERSETTINGCHANGE,
    WM_POWERBROADCAST,
    WM_WTSSESSION_CHANGE,
    WTS_SESSION_LOCK,
    WTS_SESSION_UNLOCK,
    WindowsSessionNotifications,
    decode_power_change,
    decode_session_change,
)


class WindowsSessionTests(unittest.TestCase):
    def test_session_lock_and_unlock_messages(self):
        self.assertEqual(
            decode_session_change(WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK),
            "windows_locked",
        )
        self.assertEqual(
            decode_session_change(WM_WTSSESSION_CHANGE, WTS_SESSION_UNLOCK),
            "windows_unlocked",
        )
        self.assertIsNone(decode_session_change(WM_WTSSESSION_CHANGE, 99))
        self.assertIsNone(decode_session_change(0, WTS_SESSION_LOCK))

    def test_suspend_resume_broadcasts(self):
        self.assertEqual(
            decode_power_change(WM_POWERBROADCAST, PBT_APMSUSPEND),
            "system_sleep",
        )
        self.assertEqual(
            decode_power_change(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC),
            "system_resumed",
        )
        self.assertEqual(
            decode_power_change(WM_POWERBROADCAST, PBT_APMRESUMESUSPEND),
            "system_resumed",
        )

    def test_display_state_change_accepts_console_and_session_guids(self):
        for guid in (GUID_CONSOLE_DISPLAY_STATE, GUID_SESSION_DISPLAY_STATUS):
            self.assertEqual(decode_power_change(
                WM_POWERBROADCAST,
                PBT_POWERSETTINGCHANGE,
                setting_guid=guid,
                setting_value=0,
            ), "display_off")
            self.assertEqual(decode_power_change(
                WM_POWERBROADCAST,
                PBT_POWERSETTINGCHANGE,
                setting_guid=guid,
                setting_value=1,
            ), "display_on")
        self.assertIsNone(decode_power_change(
            WM_POWERBROADCAST,
            PBT_POWERSETTINGCHANGE,
            setting_guid=uuid.uuid4(),
            setting_value=0,
        ))
        self.assertIsNone(decode_power_change(
            WM_POWERBROADCAST,
            PBT_POWERSETTINGCHANGE,
            setting_guid=GUID_CONSOLE_DISPLAY_STATE,
        ))
        self.assertIsNone(decode_power_change(
            WM_POWERBROADCAST,
            PBT_POWERSETTINGCHANGE,
            setting_guid=GUID_CONSOLE_DISPLAY_STATE,
            setting_value=99,
        ))

    def test_registration_fails_closed_outside_windows(self):
        adapter = WindowsSessionNotifications(123, lambda _event: None)
        with patch.object(sys, "platform", "linux"):
            result = adapter.register(None)
        self.assertFalse(result.available)
        self.assertFalse(result.session)
        self.assertFalse(result.suspend_resume)
        self.assertFalse(result.event_filter)

    def test_invalid_hwnd_is_rejected(self):
        with self.assertRaises(ValueError):
            WindowsSessionNotifications(0, lambda _event: None)
        with self.assertRaises(ValueError):
            WindowsSessionNotifications(True, lambda _event: None)

    def test_registration_and_cleanup_with_mocked_win32_apis(self):
        class FakeFunction:
            def __init__(self, result=1):
                self.result = result
                self.calls = 0

            def __call__(self, *args):
                self.calls += 1
                return self.result

        class FakeLibrary:
            pass

        wts = FakeLibrary()
        wts.WTSRegisterSessionNotification = FakeFunction()
        wts.WTSUnRegisterSessionNotification = FakeFunction()
        user32 = FakeLibrary()
        user32.RegisterSuspendResumeNotification = FakeFunction(21)
        user32.RegisterPowerSettingNotification = FakeFunction(22)
        user32.UnregisterPowerSettingNotification = FakeFunction()
        user32.UnregisterSuspendResumeNotification = FakeFunction()
        libraries = {"wtsapi32": wts, "user32": user32}
        class FakeApp:
            def __init__(self):
                self.installed = None
                self.removed = None

            def installNativeEventFilter(self, event_filter):
                self.installed = event_filter

            def removeNativeEventFilter(self, event_filter):
                self.removed = event_filter

        app = FakeApp()
        adapter = WindowsSessionNotifications(123, lambda _event: None)
        with patch.object(sys, "platform", "win32"), patch.object(
            ctypes, "WinDLL", side_effect=lambda name, **_kwargs: libraries[name],
            create=True,
        ):
            status = adapter.register(app)
            self.assertTrue(status.available)
            self.assertTrue(status.event_filter)
            self.assertIs(app.installed, adapter._filter)
            adapter.close()

        self.assertIs(app.removed, app.installed)
        self.assertEqual(wts.WTSRegisterSessionNotification.calls, 1)
        self.assertEqual(wts.WTSUnRegisterSessionNotification.calls, 1)
        self.assertEqual(user32.RegisterPowerSettingNotification.calls, 2)
        self.assertEqual(user32.UnregisterPowerSettingNotification.calls, 2)
        self.assertEqual(user32.UnregisterSuspendResumeNotification.calls, 1)
        self.assertFalse(adapter.status.available)


if __name__ == "__main__":
    unittest.main()
