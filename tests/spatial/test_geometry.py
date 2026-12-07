import unittest

from gui.spatial.geometry import rail_widths, stage_change_allowed


class SpatialGeometryTests(unittest.TestCase):
    def test_stage_retains_target_share_at_common_window_widths(self):
        for width in (820, 980, 1366, 1920, 3440):
            with self.subTest(width=width):
                left, right = rail_widths(width)
                stage_share = (width - 40 - left - right) / (width - 40)
                self.assertGreaterEqual(stage_share, 0.65)
                self.assertLessEqual(stage_share, 0.75)

    def test_collapsed_rails_release_their_width(self):
        width = 1280
        full = rail_widths(width)
        left_collapsed = rail_widths(width, left_collapsed=True)
        both_collapsed = rail_widths(
            width, left_collapsed=True, right_collapsed=True
        )

        self.assertEqual(left_collapsed[0], 0)
        self.assertEqual(both_collapsed, (0, 0))
        self.assertLess(left_collapsed[1], sum(full))

    def test_invalid_width_and_flags_are_rejected(self):
        for value in (0, -1, True, 100.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                rail_widths(value)
        with self.assertRaises(ValueError):
            rail_widths(1000, left_collapsed=1)

    def test_pins_and_frozen_autonomy_protect_the_active_stage(self):
        self.assertFalse(stage_change_allowed("pinned", "new", pinned=True))
        self.assertTrue(stage_change_allowed("pinned", "pinned", pinned=True))
        self.assertFalse(stage_change_allowed(
            "current", "new", frozen=True, automatic=True
        ))
        self.assertTrue(stage_change_allowed(
            "current", "new", frozen=True, automatic=False
        ))


if __name__ == "__main__":
    unittest.main()
