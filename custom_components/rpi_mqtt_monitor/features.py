"""Validate optional controls independently of scalar sensor metadata."""
import re

from homeassistant.components.button import ButtonDeviceClass


def validate_features(value):
    if not isinstance(value, dict):
        raise ValueError("Invalid feature object")
    commands = value.get("commands", [])
    if (not isinstance(commands, list) or len(commands) > 256
            or any(not isinstance(c, str) or not 0 < len(c) <= 128 for c in commands)):
        raise ValueError("Invalid command list")
    buttons = value.get("buttons", {})
    if not isinstance(buttons, dict) or len(buttons) > 256:
        raise ValueError("Invalid buttons")
    for key, button in buttons.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}", key)
                or not isinstance(button, dict) or button.get("command") not in commands):
            raise ValueError("Invalid button command")
        for field in ("name", "icon"):
            if field in button and (not isinstance(button[field], str) or len(button[field]) > 255):
                raise ValueError("Invalid button metadata")
        if button.get("device_class"):
            ButtonDeviceClass(button["device_class"])
    for flag in ("git_update", "display_state", "sleep_state"):
        if flag in value and type(value[flag]) is not bool:
            raise ValueError("Invalid feature flag")
    for field in ("metric_flags", "metric_groups"):
        flags = value.get(field, {})
        if not isinstance(flags, dict) or len(flags) > 512 or any(not isinstance(k, str) or type(v) is not bool for k, v in flags.items()):
            raise ValueError("Invalid metric configuration")
    configured = value.get("configured_metrics", {})
    if not isinstance(configured, dict) or any(not isinstance(v, list) or len(v) > 512 or any(not isinstance(k, str) or len(k) > 128 for k in v) for v in configured.values()):
        raise ValueError("Invalid configured metrics")
    update = value.get("monitor_update")
    if update is not None:
        if not isinstance(update, dict):
            raise ValueError("Invalid update metadata")
        for field in ("installed_ver", "new_ver"):
            if not isinstance(update.get(field), str) or not 0 < len(update[field]) <= 255:
                raise ValueError("Invalid update version")
        if type(update.get("in_progress", False)) is not bool:
            raise ValueError("Invalid update progress")
        percentage = update.get("update_percentage")
        if percentage is not None and (type(percentage) not in (int, float) or not 0 <= percentage <= 100):
            raise ValueError("Invalid update percentage")
    return value


def metric_enabled(key, features):
    """Remove only explicit endpoint-disabled capabilities; retain failed readings."""
    if key in features.get("metric_flags", {}):
        return features["metric_flags"][key]
    configured = features.get("configured_metrics", {})
    if key in configured.get("hwmon_sensors", []):
        return features.get("metric_groups", {}).get("hwmon_sensors", True)
    group = None
    if re.fullmatch(r".+_ssd_(health|wear|power_on_hours|data_written)", key):
        group = "ssd_health"
    elif re.fullmatch(r".+_temp", key) and not key.startswith(("sht21_", "amd_gpu_", "nvidia_gpu_")):
        group = "drive_temps"
    elif key.startswith(("ds18b20_status_", "sht21_temp_status_", "sht21_hum_status_", "mfrc522_")):
        group = "ext_sensors"
    elif key.startswith("used_space_"):
        group = "used_space_paths"
    elif key.startswith(("disk_free", "disk_total")):
        group = "used_space_details"
    elif key.startswith("iperf3_"):
        group = "iperf3_targets"
    configured = features.get("configured_metrics", {})
    if group is None and key in configured.get("hwmon_sensors", []):
        group = "hwmon_sensors"
    if group is not None:
        if features.get("metric_groups", {}).get(group) is False:
            return False
        if group in configured and key not in configured[group]:
            return False
    return True
