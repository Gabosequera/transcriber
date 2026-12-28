"""Los ajustes de la app, en config.json."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cara
import hardware


class SettingsTests(unittest.TestCase):
    def test_a_setting_does_not_erase_the_gaze_calibration(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            with patch.multiple(hardware, _CONFIG=config, _cache=None), patch.object(cara, "CONFIG_PATH", config):
                hardware.set_(export_format="hevc")
                cara.mira_preset_guardar("Cámara del estudio")
                hardware.set_(gpu_prefer=False)
                self.assertEqual(cara.mira_presets_listar(), (["Cámara del estudio"], "Cámara del estudio"))
                saved = json.loads(config.read_text(encoding="utf-8"))
                self.assertEqual((saved["export_format"], saved["gpu_prefer"]), ("hevc", False))
                config.write_text("[", encoding="utf-8")  # Dañado, se vuelve a escribir entero.
                hardware.set_(cpu_max=False)
                self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["export_format"], "hevc")


if __name__ == "__main__":
    unittest.main()
