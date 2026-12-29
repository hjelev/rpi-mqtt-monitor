"""Drive temperature sensors, read from a fake hwmon tree."""
import glob
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("drive_test_config", str(ROOT / "src/config.py.example"))
config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("drive_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class DriveTempsTests(unittest.TestCase):
    def read(self, sensors):
        """sensors: [(hwmon name, kernel device, temperature in °C[, block device]), ...]"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, (name, device, temp, *block) in enumerate(sensors):
                hwmon = root / "devices" / device / f"hwmon{i}"
                hwmon.mkdir(parents=True)
                (hwmon / "name").write_text(name + "\n")
                if temp is not None:
                    (hwmon / "temp1_input").write_text(f"{temp * 1000}\n")
                for block_name in block:
                    (hwmon.parent / "block" / block_name).mkdir(parents=True)
                (hwmon / "device").symlink_to("..")
                (root / f"hwmon{i}").symlink_to(hwmon)
            real_glob = glob.glob
            with patch.object(monitor.glob, "glob", lambda pattern: real_glob(
                    pattern.replace("/sys/class/hwmon", tmp))):
                return monitor.check_all_drive_temps()

    def test_single_nvme_keeps_its_name(self):
        self.assertEqual(self.read([("coretemp", "coretemp.0", 60), ("nvme", "nvme0", 40)]),
                         {"nvme": 40})

    def test_every_nvme_drive_has_a_sensor(self):
        self.assertEqual(self.read([("nvme", "nvme0", 40), ("nvme", "nvme1", 55)]),
                         {"nvme0": 40, "nvme1": 55})

    def test_name_does_not_change_when_the_other_drive_cannot_be_read(self):
        self.assertEqual(self.read([("nvme", "nvme0", 40), ("nvme", "nvme1", None)]),
                         {"nvme0": 40})

    def test_device_name_is_safe_for_topics(self):
        self.assertEqual(self.read([("nvme", "0000:01:00.0", 40), ("nvme", "0000:02:00.0", 55)]),
                         {"0000_01_00_0": 40, "0000_02_00_0": 55})

    def test_sata_drive_is_found(self):
        self.assertEqual(self.read([("nvme", "nvme0", 40), ("drivetemp", "0:0:0:0", 35, "sda")]),
                         {"nvme": 40, "drivetemp": 35})

    def test_every_sata_drive_has_a_sensor(self):
        self.assertEqual(self.read([("drivetemp", "0:0:0:0", 35, "sda"), ("drivetemp", "1:0:0:0", 38, "sdb")]),
                         {"sda": 35, "sdb": 38})


if __name__ == "__main__":
    unittest.main()
