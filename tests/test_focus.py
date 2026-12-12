"""
tests/test_focus.py - the focused control, read without COM.

WHY THESE TESTS EXIST
    The sampler reads the focused control every second or so, on a
    background thread. That read used to go through UI Automation, and a
    COM object created on a background thread and released later on another
    one has been measured on this machine to take the whole process down
    with an access violation.

    So the reading is now the plain Win32 one, and these tests hold it to
    that: the shape of what it returns, what it reads, and - the important
    one - what it does NOT read.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import screenview  # noqa: E402


class RoleFromClass(unittest.TestCase):
    def test_the_standard_classes(self):
        self.assertEqual(screenview._role_from_class("Edit"), "edit")
        self.assertEqual(screenview._role_from_class("Button"), "button")
        self.assertEqual(screenview._role_from_class("ComboBox"), "combobox")
        self.assertEqual(screenview._role_from_class("Static"), "text")
        self.assertEqual(screenview._role_from_class("ListBox"), "list")

    def test_the_dotnet_classes_carry_their_kind_inside_them(self):
        self.assertEqual(
            screenview._role_from_class(
                "WindowsForms10.BUTTON.app.0.141b42a_r6_ad1"), "button")
        self.assertEqual(
            screenview._role_from_class(
                "WindowsForms10.EDIT.app.0.141b42a_r6_ad1"), "edit")
        self.assertEqual(
            screenview._role_from_class(
                "WindowsForms10.COMBOBOX.app.0.141b42a_r6_ad1"), "combobox")

    def test_an_unknown_class_is_unknown(self):
        self.assertEqual(screenview._role_from_class("Chrome_WidgetWin_1"), "")
        self.assertEqual(screenview._role_from_class(""), "")


class PasswordStyle(unittest.TestCase):
    def test_the_password_bit_is_read(self):
        self.assertTrue(screenview._is_password_style(screenview.ES_PASSWORD))
        self.assertTrue(screenview._is_password_style(0x50000020))

    def test_an_ordinary_style_is_not_a_password(self):
        self.assertFalse(screenview._is_password_style(0))
        self.assertFalse(screenview._is_password_style(0x50000000))

    def test_nonsense_is_not_a_password(self):
        self.assertFalse(screenview._is_password_style(None))


class FocusReading(unittest.TestCase):
    def test_it_returns_the_four_answers(self):
        name, role, secret, pid = screenview.focused_control_info()
        self.assertIsInstance(name, str)
        self.assertIsInstance(role, str)
        self.assertIsInstance(secret, bool)
        self.assertIsInstance(pid, int)

    def test_it_never_raises(self):
        # Whatever is in front, the reading must come back.
        for _ in range(3):
            self.assertEqual(len(screenview.focused_control_info()), 4)

    def test_the_reading_collects_no_text(self):
        # A text field's text is the user's typing. The reading must never
        # bring it back, whatever the machine is doing.
        name, _role, _secret, _pid = screenview.focused_control_info()
        if name:
            # Only a caption may come back, and a caption is a label.
            self.assertLessEqual(len(name), 160)
            self.assertFalse(name.strip().isdigit(),
                             "a number is not a caption")


if __name__ == "__main__":
    unittest.main()
