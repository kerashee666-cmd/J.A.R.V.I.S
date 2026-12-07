import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import config_manager


class SpatialConfigTests(unittest.TestCase):
    def test_spatial_layout_round_trip_preserves_other_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                    patch.object(config_manager, "CONFIG_FILE", config_file):
                config_manager.update_config(gemini_api_key="unchanged")
                layout = {"version": 1, "scenes": [{"id": "main"}]}
                config_manager.save_spatial_layout(layout)
                loaded = config_manager.get_spatial_layout()

                loaded["scenes"].clear()
                self.assertEqual(config_manager.get_spatial_layout(), layout)
                self.assertEqual(config_manager.load_api_keys()["gemini_api_key"], "unchanged")

    def test_spatial_layout_rejects_non_json_data(self):
        with self.assertRaises(ValueError):
            config_manager.save_spatial_layout({"bad": object()})


if __name__ == "__main__":
    unittest.main()
