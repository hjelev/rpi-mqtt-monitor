"""The service starts the update check for every sensor that needs it; no broker is required."""
import importlib.machinery
import importlib.util
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class UpdateThreadTests(unittest.TestCase):
    def started(self, **flags):
        """Run the script with --service and return the names of its thread targets.
        A flag that is None is missing in config.py."""
        loader = importlib.machinery.SourceFileLoader("config", str(ROOT / "src/config.py.example"))
        config = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(config)
        for name, value in flags.items():
            if value is None:
                delattr(config, name)
            else:
                setattr(config, name, value)
        with patch.dict(sys.modules, {"config": config, "update": types.ModuleType("update")}), \
                patch.object(sys, "argv", ["rpi-cpu2mqtt.py", "--service"]), \
                patch("paho.mqtt.client.Client", Mock()), \
                patch("threading.Thread") as thread, \
                patch("time.sleep", side_effect=KeyboardInterrupt), \
                patch("builtins.print"), \
                self.assertRaises(SystemExit):
            runpy.run_path(str(ROOT / "src/rpi-cpu2mqtt.py"), run_name="__main__")
        return [c.kwargs["target"].__name__ for c in thread.call_args_list]

    def test_each_sensor_starts_the_check(self):
        for name in ("update", "git_update", "apt_updates"):
            flags = dict.fromkeys(("update", "git_update", "apt_updates"), False)
            flags[name] = True
            with self.subTest(name):
                self.assertIn("update_status", self.started(**flags))

    def test_no_check_when_all_are_disabled(self):
        self.assertNotIn("update_status",
                         self.started(update=False, git_update=False, apt_updates=False))

    def test_settings_missing_in_an_old_config(self):
        self.assertNotIn("update_status",
                         self.started(update=False, git_update=None, apt_updates=None))


if __name__ == "__main__":
    unittest.main()
