"""Validate a complete snapshot before applying any of its readings."""
import json
import math
import re
from datetime import date

from homeassistant.components.sensor import DEVICE_CLASS_UNITS, DEVICE_CLASS_STATE_CLASSES, SensorDeviceClass, SensorStateClass
from homeassistant.util import dt as dt_util

from .const import MAX_READINGS

HOST_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
KEY_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}")
METADATA_KEYS = ("friendly_name", "icon", "device_class", "state_class", "unit_of_measurement")


def validate_snapshot(payload):
    """Return sanitized readings, or reject the whole batch."""
    if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("Unsupported payload version")
    try:
        json.dumps(payload, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as err:
        raise ValueError("Snapshot must contain finite JSON values") from err
    readings = payload.get("readings")
    if not isinstance(readings, list) or len(readings) > MAX_READINGS:
        raise ValueError("Invalid readings list")
    result = {}
    for reading in readings:
        if not isinstance(reading, dict):
            raise ValueError("Invalid reading")
        key = reading.get("key")
        if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key) or key in result:
            raise ValueError("Invalid or duplicate reading key")
        if "value" not in reading:
            raise ValueError("Missing reading value")
        value = reading["value"]
        if value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("Reading values must be scalar")
        if isinstance(value, str) and len(value) > 255:
            raise ValueError("Reading state exceeds 255 characters")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError("Reading value must be finite")
        attributes = reading.get("attributes", {})
        if not isinstance(attributes, dict):
            raise ValueError("Invalid reading attributes")
        # HA owns identity and availability; payloads cannot override these fields.
        attributes = {k: v for k, v in attributes.items() if k not in
                      ("entity_id", "unique_id", "device", "available", "restored", "state")}
        for field in METADATA_KEYS:
            if field in attributes and (not isinstance(attributes[field], str)
                                        or len(attributes[field]) > 255):
                raise ValueError("Invalid sensor metadata")
        device_class = attributes.get("device_class")
        state_class = attributes.get("state_class")
        if device_class:
            try:
                SensorDeviceClass(device_class)
            except ValueError as err:
                raise ValueError("Invalid sensor device class") from err
        if state_class:
            try:
                SensorStateClass(state_class)
            except ValueError as err:
                raise ValueError("Invalid sensor state class") from err
        allowed_state_classes = DEVICE_CLASS_STATE_CLASSES.get(device_class)
        if state_class and allowed_state_classes is not None and state_class not in allowed_state_classes:
            raise ValueError("State class does not match sensor device class")
        unit = attributes.get("unit_of_measurement")
        units = DEVICE_CLASS_UNITS.get(device_class)
        if units is not None and unit not in units:
            raise ValueError("Unit does not match sensor device class")
        if value is not None:
            if device_class == SensorDeviceClass.TIMESTAMP:
                if not isinstance(value, str) or (parsed := dt_util.parse_datetime(value)) is None or parsed.tzinfo is None:
                    raise ValueError("Timestamp must include a timezone")
            elif device_class == SensorDeviceClass.DATE:
                try:
                    date.fromisoformat(value)
                except (TypeError, ValueError) as err:
                    raise ValueError("Invalid date") from err
            elif state_class or units is not None:
                try:
                    numeric = float(value)
                except (ValueError, TypeError, OverflowError) as err:
                    raise ValueError("Numeric sensor requires a number") from err
                if isinstance(value, bool) or not math.isfinite(numeric):
                    raise ValueError("Numeric sensor requires a finite number")
                value = numeric
        result[key] = {"value": value, "attributes": attributes}
    return result
