"""Data written of SATA SSDs, from the JSON of smartctl."""
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("ssd_test_config", str(ROOT / "src/config.py.example"))
config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("ssd_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class SsdDataWrittenTests(unittest.TestCase):
    def written(self, name, raw, capacity=240057409536):
        return monitor._extract_ssd_metrics({
            **({"user_capacity": {"bytes": capacity}} if capacity else {}),
            "ata_smart_attributes": {"table": [
                {"id": 241, "name": name, "value": 100, "raw": {"value": raw}}]},
        }).get("data_written")

    def test_sectors(self):
        self.assertEqual(self.written("Total_LBAs_Written", 63180483059), 32.34)

    def test_gib(self):
        for name in ("Lifetime_Writes_GiB", "Host_Writes_GiB", "Total_Writes_GiB"):
            self.assertEqual(self.written(name, 18455), 19.81)

    def test_gb(self):
        self.assertEqual(self.written("Total_Writes_GB", 18455), 18.45)

    def test_32_mib(self):
        self.assertEqual(self.written("Host_Writes_32MiB", 849547), 28.5)

    def test_sectors_under_a_gb_name(self):
        self.assertEqual(self.written("Total_Writes_GB", 41054420399), 21.01)
        self.assertEqual(self.written("Host_Writes_32MiB", 1743894756), 0.89)

    def test_unknown_capacity(self):
        self.assertEqual(self.written("Lifetime_Writes_GiB", 18455, capacity=None), 19.81)

    def test_no_counter(self):
        self.assertEqual(monitor._extract_ssd_metrics({}), {})


if __name__ == "__main__":
    unittest.main()
