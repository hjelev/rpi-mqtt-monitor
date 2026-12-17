"""Configuration controls entity existence; read failures do not."""
import sys
import unittest
sys.path.insert(0, "/config")
from custom_components.rpi_mqtt_monitor.features import metric_enabled, validate_features

class FeatureTests(unittest.TestCase):
    def test_disabled_capabilities_and_explicit_custom_inputs(self):
        features = {"metric_flags": {"cpu_temp": True, "amd_gpu_temp": False},
                    "metric_groups": {"drive_temps": False, "ssd_health": False, "ext_sensors": True},
                    "configured_metrics": {"hwmon_sensors": ["custom_temp"], "ext_sensors": ["mfrc522_door"]}}
        validate_features(features)
        self.assertTrue(metric_enabled("cpu_temp", features))
        self.assertFalse(metric_enabled("amd_gpu_temp", features))
        self.assertFalse(metric_enabled("sda_temp", features))
        self.assertFalse(metric_enabled("sda_ssd_wear", features))
        self.assertTrue(metric_enabled("custom_temp", features))
        self.assertFalse(metric_enabled("mfrc522_removed", features))
        self.assertTrue(metric_enabled("mfrc522_door", features))

    def test_bad_commands_progress_and_metadata_are_rejected(self):
        for payload in ({"commands": "restart"}, {"commands": [], "buttons": {"x": {"command": "restart"}}},
                        {"metric_flags": {"x": "false"}}, {"monitor_update": {"installed_ver": "1", "new_ver": "2", "update_percentage": float("nan")}}):
            with self.assertRaises(ValueError):
                validate_features(payload)
