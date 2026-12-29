"""Boot time sent as the uptime sensor, with a fake `uptime` command."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("uptime_test_config", str(ROOT / "src/config.py.example"))
config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(config)
spec = importlib.util.spec_from_file_location("uptime_test_monitor", ROOT / "src/rpi-cpu2mqtt.py")
monitor = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}):
    spec.loader.exec_module(monitor)


class UptimeTimestampTests(unittest.TestCase):
    def read(self, boot_time):
        with tempfile.TemporaryDirectory() as tmp:
            uptime = Path(tmp) / "uptime"
            uptime.write_text(f"#!/bin/sh\necho '{boot_time}'\n")
            uptime.chmod(0o755)
            env = {"PATH": tmp + os.pathsep + os.environ["PATH"],
                   "TZ": "CET-1CEST,M3.5.0,M10.5.0/3"}
            with patch.dict(os.environ, env):
                return monitor.check_uptime("timestamp")

    # Whatever the date today, one of these two is on the other side of a clock change.
    def test_booted_in_winter(self):
        self.assertEqual(self.read("2026-01-15 12:00:00"), "2026-01-15T12:00:00+0100")

    def test_booted_in_summer(self):
        self.assertEqual(self.read("2026-07-15 12:00:00"), "2026-07-15T12:00:00+0200")


if __name__ == "__main__":
    unittest.main()
