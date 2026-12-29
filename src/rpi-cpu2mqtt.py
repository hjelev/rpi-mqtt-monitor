# -*- coding: utf-8 -*-
# rpi-mqtt-monitor is a python script to monitor cpu load, temperature, frequency, free space etc.
# on a Raspberry Pi or Ubuntu computer and publish the data to a MQTT server or Home Assistant API.

from __future__ import division
import subprocess
import time
from datetime import datetime
import socket
import paho.mqtt.client as paho
import json
import unicodedata
import math
import random
import os
import sys
import shutil
import argparse
import threading
import traceback
import update
import config
import re
import html
import uuid
import glob
import hashlib
import requests
import configparser
import psutil
#import external sensor lib only if one uses external sensors
if config.ext_sensors:
    # append folder ext_sensor_lib
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ext_sensor_lib')))
    import ds18b20
    from sht21 import SHT21
    import ina219
    # mfrc522 (RFID) is imported on demand: it needs spidev, which DS18B20/SHT21 users may not have


configlanguage = configparser.ConfigParser()
configlanguage.read(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'translations.ini'))

# Per-thread language override, used to build language-independent entity IDs.
_translation_override = threading.local()


def get_translation(key):
    """ get the correct translation"""
    language = getattr(_translation_override, "language", None) or config.language
    return configlanguage.get(language, key, fallback=key)


def check_wifi_signal(format):
    try:
        full_cmd =  "ls /sys/class/ieee80211/*/device/net/"
        interface = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0].strip().decode("utf-8")
        full_cmd = "/sbin/iwconfig {} | grep -i quality".format(interface)
        wifi_signal = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).communicate()[0]

        if format == 'dbm':
            wifi_signal = wifi_signal.decode("utf-8").strip().split(' ')[4].split('=')[1]
        else:
            wifi_signal = wifi_signal.decode("utf-8").strip().split(' ')[1].split('=')[1].split('/')[0]
            wifi_signal = round((int(wifi_signal) / 70)* 100)

    except Exception:
        wifi_signal = None if config.use_availability else 0

    return wifi_signal


def log_exception(what):
    """Report the exception being handled, so one failure can be skipped without
    being hidden (visible in journalctl)."""
    print("Error: {}: {}".format(what, traceback.format_exc()), file=sys.stderr, flush=True)


def _slugify(text):
    """Lowercase, keep [a-z0-9_], collapse the rest to single underscores. Used to
    turn a user-supplied disk name into a topic-safe sensor key."""
    s = re.sub(r'[^a-z0-9]+', '_', str(text).strip().lower()).strip('_')
    return s or 'disk'


def _short_hash(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:6]


def _unique_slugs(names):
    """One slug per name. Names that only differ in characters a slug can't hold (e.g.
    Cyrillic ones) get a hash added, except the first, which keeps the plain slug."""
    slugs = []
    for name in names:
        slug = _slugify(name)
        if slug in slugs:
            slug += "_" + _short_hash(name)
        slugs.append(slug)
    return slugs


def _object_id(name):
    """name for use in a discovery topic, where Home Assistant only accepts
    [a-zA-Z0-9_-]. A changed name gets a hash, so that two names can't end up equal."""
    safe = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
    return name if safe == name else safe + "_" + _short_hash(name)


def _state_name(name):
    """name for use in a state topic: anything but the MQTT wildcards is fine."""
    return _object_id(name) if re.search(r'[#+]', name) else name


def check_used_space(path):
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize          # total size
        free = st.f_bfree * st.f_frsize            # truly free blocks
        avail = st.f_bavail * st.f_frsize          # available to unprivileged users
        used = total - free
        denominator = used + avail
        if denominator == 0:
            return None if config.use_availability else 0
        # Match df's Use%: used / (used + avail), excluding root-reserved blocks, rounded up
        return math.ceil(used / denominator * 100)
    except Exception:
        return None if config.use_availability else 0


def check_disk_size(path):
    """Return (free_gib, total_gib) for the filesystem holding `path`, matching df's
    Avail and Size columns (free excludes root-reserved blocks). On error both are
    None, or 0 when availability is off."""
    try:
        st = os.statvfs(path)
        gib = 1024 ** 3
        return (round(st.f_bavail * st.f_frsize / gib, 2),
                round(st.f_blocks * st.f_frsize / gib, 2))
    except Exception:
        fail = None if config.use_availability else 0
        return fail, fail


def check_cpu_load():
    return psutil.cpu_percent(interval=1)


def check_voltage():
    # Raspberry Pi: VideoCore firmware via vcgencmd
    if shutil.which("vcgencmd"):
        try:
            full_cmd = "vcgencmd measure_volts | cut -f2 -d= | sed 's/000//'"
            voltage = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0]
            voltage = voltage.strip()[:-1].decode('utf8')
            if voltage:
                return voltage
        except Exception:
            pass
    # Non-Pi (x86 / Ubuntu): CPU Vcore from hwmon (lm-sensors style)
    voltage = _read_cpu_voltage_hwmon()
    if voltage is not None:
        return voltage
    # No real source (e.g. x86 without a Super-I/O Vcore sensor): report no
    # value so HA shows unavailable instead of a misleading 0 V, regardless of
    # use_availability. A zero-length retained publish also clears any stale 0.
    return None


def check_swap():
    try:
        full_cmd = "free | grep -i swap | awk 'NR == 1 {if($2 > 0) {print $3/$2*100} else {print 0}}'"
        swap = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0]
        if not swap:
            return None if config.use_availability else 0
        return round(float(swap.decode("utf-8").replace(",", ".")), 1)
    except Exception as e:
        print(f"Error reading swap: {e}")
        return None if config.use_availability else 0


def check_memory():
    full_cmd = 'free -b | awk \'NR==2 {printf "%.2f\\n", $3/$2 * 100}\''
    memory = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0]

    if memory:
        memory = round(float(memory.decode("utf-8").replace(",", ".")))
    else:
        memory = 0

    return memory


def check_rpi_power_status():
    try:
        full_cmd = "vcgencmd get_throttled | cut -d= -f2"
        throttled = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0]
        throttled = throttled.decode('utf-8').strip()
        throttled_val = int(throttled, 16)

        if throttled_val & 1<<0:
            return "Under-voltage"
        if throttled_val & 1<<3:
            return "Soft temperature limit"
        if throttled_val & 1<<1:
            return "ARM frequency capped"
        if throttled_val & 1<<2:
            return "Throttled"

        # These are "previous" statuses here for completeness
        # Home Assistant has the history so do not report them
        #
        #if throttled_val & 1<<16:
        #    return "Previous under-voltage"
        #if throttled_val & 1<<17:
        #    return "Previous ARM frequency cap"
        #if throttled_val & 1<<18:
        #    return "Previous throttling"
        #if throttled_val & 1<<19:
        #    return "Previous soft temperature limit"

        return "OK"

    except Exception as e:
        return "Error: " + str(e)


def _parse_apc_number(raw):
    """'100.0 Percent' -> 100.0; missing or unparseable -> None."""
    try:
        return float(raw.split()[0])
    except (AttributeError, IndexError, ValueError):
        return None


def check_apcups():
    """
    Read APC UPS information from apcupsd.

    Returns None when apcupsd can't be read (not installed, daemon down,
    no STATUS line). Missing or stale readings are None rather than 0, so
    Home Assistant shows them as unavailable instead of 0% / 0 min, which
    could trigger low-battery automations.
    """

    try:
        result = subprocess.run(
            ["apcaccess", "status"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode != 0:
            return None

        values = {}

        for line in result.stdout.splitlines():
            if ":" not in line:
                continue

            key, value = line.split(":", 1)
            values[key.strip()] = value.strip()

        status = values.get("STATUS")
        if not status:
            return None

        # COMMLOST: apcupsd lost contact with the UPS; its last charge and
        # runtime figures are stale, so don't report them as current.
        comm_lost = "COMMLOST" in status
        return {
            "ups_status": status,
            "ups_bcharge": None if comm_lost else _parse_apc_number(values.get("BCHARGE")),
            "ups_timeleft": None if comm_lost else _parse_apc_number(values.get("TIMELEFT"))
        }

    except Exception:
        return None


def _iperf3_cache_path():
    return os.path.join(os.path.expanduser("~"), ".cache", "rpi-mqtt-monitor", "iperf3.json")


def run_iperf3_test(host, port=None, duration=5, reverse=False):
    """Run one iperf3 TCP test against `host` (needs `iperf3 -s` there) and return the
    throughput in Mbit/s as measured by the receiving side, or None on failure.
    reverse=True measures the server -> this host direction (download)."""
    if not shutil.which("iperf3"):
        print("iperf3: not installed")
        return None
    cmd = ["iperf3", "-c", str(host), "-J", "-t", str(int(duration))]
    if port:
        cmd += ["-p", str(int(port))]
    if reverse:
        cmd.append("-R")
    # The iperf3 server runs one test at a time; when several hosts test against it
    # at once it answers "busy", so retry a few times after a short random wait.
    for attempt in range(3):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=int(duration) + 30).stdout
            result = json.loads(out)
        except (subprocess.TimeoutExpired, ValueError, OSError) as e:
            print(f"iperf3 {host}: test failed: {e}")
            return None
        error = result.get("error")
        if not error:
            try:
                bps = result["end"]["sum_received"]["bits_per_second"]
            except (KeyError, TypeError):
                return None
            return round(bps / 1_000_000, 1)
        if "busy" in error and attempt < 2:
            time.sleep(random.uniform(3, 10))
            continue
        print(f"iperf3 {host}: {error}")
        return None
    return None


def _iperf3_label(slug):
    """The configured name of the iperf3 target with this slug, for display."""
    names = [str(t.get("name") or t.get("host")) for t in getattr(config, "iperf3_targets", None) or []]
    for name, name_slug in zip(names, _unique_slugs(names)):
        if name_slug == slug:
            return name
    return slug.replace('_', ' ').title()


def check_iperf3_throughput():
    """Return {slug: Mbit/s or None} for each entry in config.iperf3_targets.
    Tests run at most every iperf3_interval seconds; in between the last results
    are reused. They are cached on disk so cron mode does not test on every run."""
    targets = getattr(config, "iperf3_targets", None) or []
    interval = getattr(config, "iperf3_interval", 3600)
    duration = getattr(config, "iperf3_duration", 5)
    slugs = _unique_slugs([t.get("name") or t.get("host") for t in targets])

    cache_file = _iperf3_cache_path()
    try:
        with open(cache_file) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    results = cache.get("results", {})
    if time.time() - cache.get("time", 0) < interval and all(s in results for s in slugs):
        return {s: results[s] for s in slugs}

    results = {}
    for slug, target in zip(slugs, targets):
        results[slug] = run_iperf3_test(target["host"], target.get("port"), duration,
                                        target.get("reverse", False))
    try:
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        with open(cache_file, "w") as f:
            json.dump({"time": time.time(), "results": results}, f)
    except OSError as e:
        print("iperf3: could not write cache:", e)
    return results


def check_service_file_exists():
    service_file_path = "/etc/systemd/system/rpi-mqtt-monitor.service"
    return os.path.exists(service_file_path)


def check_crontab_entry(script_name="rpi-cpu2mqtt.py"):
    try:
        # Get the current user's crontab
        result = subprocess.run(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        
        # If the crontab command fails, it means there is no crontab for the user
        if result.returncode != 0:
            return False
        
        # Check if the script name is in the crontab output
        return script_name in result.stdout
    except Exception as e:
        print(f"Error checking crontab: {e}")
        return False
    

def read_ext_sensors():
    """
    here we read the external sensors
    we create a list with the external sensors where we append the values

    """
    # we copy the variable from the config file and replace the values by the real sensor values
    ext_sensors = config.ext_sensors
    # item[0] = name
    # item[1] = sensor_type
    # item[2] = ID
    # item[3] = value
    # now we iterate over the external sensors
    for item in config.ext_sensors:
        # if it is a DS18B20 sensor 
        if item[1] == "ds18b20":
            # if sensor ID in unknown, then we try to get it
            # this only works for a single DS18B20 sensor
            if item[2]==0:
                available = ds18b20.get_available_sensors()
                if not available:
                    print("Error: no DS18B20 sensors found on 1-wire bus")
                    item[3] = None
                    continue
                item[2] = available[0]
            temp = ds18b20.sensor_DS18B20(sensor_id=item[2])
            item[3] = temp
            # -300 means a read error: never report it as a temperature
            if temp==-300:
                print ("Error while reading sensor %s, %s" % (item[1], item[2]))
                item[3] = None
        if item[1] == "sht21":
            try:
                with SHT21(1) as sht21:
                    temp = sht21.read_temperature()
                    temp = '%2.1f' % temp
                    hum = sht21.read_humidity()
                    hum = '%2.1f' % hum
                    item[3] = [temp, hum]
            # don't keep the previous values, or the -300 placeholder from config.py
            except Exception:
                print ("Error while reading sensor %s" % item[1])
                item[3] = [None, None]
        if item[1] == "mfrc522":
            # In service mode a background thread owns the reader and keeps
            # item[3] (last scanned tag) up to date. Otherwise take one reading.
            if not rfid_scanners_started:
                item[3] = read_rfid_once(item)
        if item[1] == "ina219":
            options = _ina219_options(item)
            try:
                item[3] = ina219.read(**options)
            except Exception as e:
                print("Error while reading sensor %s at 0x%02x: %s" % (item[1], options["address"], e))
                item[3] = None
    #print (ext_sensors)
    return ext_sensors


# --- MFRC522 RFID reader --------------------------------------------------
# name slug -> True when the reader answered on SPI, False when it did not
rfid_reader_ok = {}
rfid_scanners_started = False


def _rfid_slug(name):
    """Slug of a reader's name, unique among the configured readers."""
    names = [item[0] for item in (config.ext_sensors or []) if item[1] == "mfrc522"]
    return dict(zip(reversed(names), reversed(_unique_slugs(names)))).get(name, _slugify(name))


def _rfid_reader(item):
    """Open and initialise the reader of an ext_sensors mfrc522 entry."""
    import mfrc522
    bus, device = mfrc522.parse_spi_address(item[2])
    reader = mfrc522.MFRC522(bus, device)
    try:
        reader.init()
    except Exception:
        reader.close()
        raise
    return reader


def read_rfid_once(item):
    """One-shot read (non-service runs): the UID of the tag on the reader, or None."""
    slug = _rfid_slug(item[0])
    try:
        reader = _rfid_reader(item)
    except Exception as e:
        print(f"Error: RFID reader {item[0]}: {e}")
        rfid_reader_ok[slug] = False
        return None
    try:
        import mfrc522
        rfid_reader_ok[slug] = True
        uid = reader.read_uid()
        return mfrc522.format_uid(uid) if uid else None
    finally:
        reader.close()


def rfid_topic(item, suffix=""):
    return f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/mfrc522_{_rfid_slug(item[0])}{suffix}"


def publish_rfid_scan(mqtt_client, item, uid):
    """Publish one tag scan: the tag-scanner event (never retained, or Home
    Assistant would re-fire it on every restart) and the last-tag sensor."""
    mqtt_client.publish(rfid_topic(item, "/tag"), uid, qos=config.qos, retain=False)
    mqtt_client.publish(rfid_topic(item, "_attributes"),
                        json.dumps({"scanned_at": datetime.now().astimezone().isoformat(timespec="seconds")}),
                        qos=config.qos, retain=config.retain)
    mqtt_client.publish(rfid_topic(item), uid, qos=config.qos, retain=config.retain)


def publish_rfid_reader(mqtt_client, item):
    """Discovery, availability and last tag of one reader (every publish cycle)."""
    slug = _rfid_slug(item[0])
    if config.discovery_messages:
        mqtt_client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_mfrc522_{slug}/config",
                            config_json('mfrc522', device=item[0]), qos=config.qos)
        mqtt_client.publish(f"{config.mqtt_discovery_prefix}/tag/{config.mqtt_topic_prefix}/{hostname}_mfrc522_{slug}/config",
                            json.dumps({"topic": rfid_topic(item, "/tag"), "value_template": "{{ value }}",
                                        "device": build_device_info(), "origin": origin_info()}),
                            qos=config.qos)
    if config.use_availability:
        mqtt_client.publish(rfid_topic(item, "_availability"),
                            'online' if rfid_reader_ok.get(slug) else 'offline', qos=config.qos)
    if item[3] is not None:
        mqtt_client.publish(rfid_topic(item), item[3], qos=config.qos, retain=config.retain)


def rfid_scan_loop(item):
    """Service mode: poll one reader and publish every tag presented to it.
    Re-opens the reader after errors (e.g. loose wiring)."""
    import mfrc522
    slug = _rfid_slug(item[0])

    def on_scan(uid):
        item[3] = uid
        print(f"RFID {item[0]}: tag {uid}")
        if system_sleeping.is_set() or client is None:
            return
        publish_rfid_scan(client, item, uid)

    reported = False
    while not stop_event.is_set():
        try:
            reader = _rfid_reader(item)
        except Exception as e:
            rfid_reader_ok[slug] = False
            if not reported:
                print(f"Error: RFID reader {item[0]}: {e} (retrying)")
                reported = True
            stop_event.wait(10)
            continue
        rfid_reader_ok[slug] = True
        reported = False
        print(f"RFID reader {item[0]} ready (MFRC522 version 0x{reader.version:02X})")
        try:
            mfrc522.RfidScanner(reader, on_scan).run(stop_event)
        except Exception as e:
            rfid_reader_ok[slug] = False
            print(f"Error: RFID reader {item[0]}: {e} (reconnecting)")
            stop_event.wait(5)
        finally:
            reader.close()


def start_rfid_scanners():
    """Start one scan thread per mfrc522 entry in ext_sensors."""
    global rfid_scanners_started
    readers = [item for item in (config.ext_sensors or []) if item[1] == "mfrc522"]
    for item in readers:
        threading.Thread(target=rfid_scan_loop, args=(item,), daemon=True).start()
    rfid_scanners_started = bool(readers)


# INA219 readings published per sensor: (field, icon, translation key, unit, device_class).
# 'battery' and 'charging' are only present when battery_cells is configured.
INA219_FIELDS = (
    ("voltage", "mdi:flash", "voltage", "V", "voltage"),
    ("current", "mdi:current-dc", "current", "A", "current"),
    ("power", "mdi:lightning-bolt", "power", "W", "power"),
    ("battery", "mdi:battery", "battery", "%", "battery"),
)

_INA219_OPTION_KEYS = ("bus", "shunt_ohms", "samples", "battery_cells", "cell_empty_v",
                       "cell_full_v", "charge_threshold", "invert_current")


def _ina219_options(item):
    """kwargs for ina219.read() from an ext_sensors entry:
    ["UPS", "ina219", 0x41, None, {"shunt_ohms": 0.01, "battery_cells": 3}]"""
    address = item[2]
    if isinstance(address, str):
        address = int(address, 0)
    options = {"address": address or 0x40}
    extra = item[4] if len(item) > 4 and isinstance(item[4], dict) else {}
    options.update({k: v for k, v in extra.items() if k in _INA219_OPTION_KEYS})
    return options


def _ina219_values(item):
    """Flat [(field, value)] list for an ina219 entry, None values when unreadable."""
    reading = item[3] if isinstance(item[3], dict) else {}
    has_battery = bool(_ina219_options(item).get("battery_cells"))
    fields = [f[0] for f in INA219_FIELDS if f[0] != "battery" or has_battery]
    if has_battery:
        fields.append("charging")
    return [(field, reading.get(field)) for field in fields]


def check_cpu_temp():
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            raise ValueError("No temperature sensors found.")

        if config.cpu_thermal_zone in temps:
            cpu_temp = temps[config.cpu_thermal_zone][0].current
        elif "cpu_thermal" in temps:
            cpu_temp = temps["cpu_thermal"][0].current
        elif "coretemp" in temps:
            cpu_temp = temps["coretemp"][0].current
        else:
            # Unknown SoC (e.g. Rock64 'soc_thermal'): use the first reported
            # sensor so the value works out-of-the-box. Override the choice via
            # config.cpu_thermal_zone (the configurator can list the options).
            cpu_temp = temps[next(iter(temps))][0].current

        return round(cpu_temp, 2) 
    except Exception as e:
        print(f"Error reading CPU temperature: {e}")
        return None if config.use_availability else 0


def check_sys_clock_speed():
    try:
        full_cmd = "awk '{printf (\"%0.0f\",$1/1000); }' </sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"
        byte_data = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0]
        return int(byte_data.decode("utf-8").strip())
    except Exception:
        return None if config.use_availability else 0


def check_uptime(format):
    try:
        if format == 'timestamp':
            full_cmd = "uptime -s"
            timestamp_str = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0].decode('utf-8').strip()
            timestamp = datetime.strptime(timestamp_str, '%Y-%m-%d %H:%M:%S')
            # Offset at boot time: it differs from the current one after a daylight saving change
            tz_cmd = "date -d '" + timestamp_str + "' +%z"
            tz_str = subprocess.Popen(tz_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0].decode('utf-8').strip()
            iso_timestamp = timestamp.isoformat() + tz_str  # Append correct offset to indicate `local` time
            return iso_timestamp
        else:
            full_cmd = "awk '{print int($1"+format+")}' /proc/uptime"
        return int(subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE).communicate()[0])
    except Exception:
        return None if config.use_availability else 0


def check_model_name():
   full_cmd = "cat /sys/firmware/devicetree/base/model"
   model_name = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8")
   if model_name == '':
        full_cmd = "cat /proc/cpuinfo  | grep 'name'| uniq"
        model_name = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8")
        try:
            model_name = model_name.split(':')[1]
        except Exception:
            model_name = None if config.use_availability else 'Unknown'

   # devicetree appends a trailing NUL and cpuinfo a leading space/newline; strip both so
   # display width and MQTT payloads stay clean.
   if isinstance(model_name, str):
        model_name = model_name.replace('\x00', '').strip()

   return model_name


def check_rpi5_fan_speed():
    try:
        full_cmd = "cat /sys/devices/platform/cooling_fan/hwmon/*/fan1_input"
        rpi5_fan_speed = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8").strip()
        if not rpi5_fan_speed:
            return None if config.use_availability else 0
        return rpi5_fan_speed
    except Exception:
        return None if config.use_availability else 0


def get_os():
    full_cmd = 'cat /etc/os-release | grep -i pretty_name'
    pretty_name = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8")
    try:
        pretty_name = pretty_name.split('=')[1].replace('"', '').replace('\n', '')
    except Exception:
        pretty_name = None if config.use_availability else 'Unknown'
        
    return(pretty_name)


def get_manufacturer():
    try:
        model = check_model_name()
        if model and 'Raspberry' not in model:
            full_cmd = "cat /proc/cpuinfo  | grep 'vendor'| uniq"
            pretty_name = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8")
            pretty_name = pretty_name.split(':')[1].strip()
        else:
            pretty_name = 'Raspberry Pi'
    except Exception:
        pretty_name = None if config.use_availability else 'Unknown'

    return(pretty_name)


def check_git_update(script_dir):
    remote_version = update.check_git_version_remote(script_dir)
    if config.version == remote_version:
        git_update = {
                    "installed_ver": config.version,
                    "new_ver": config.version,
                    }
    else:
        git_update = {
                    "installed_ver": config.version,
                    "new_ver": remote_version,
                    }

    return(json.dumps(git_update))


def check_git_version(script_dir):
    full_cmd = "/usr/bin/git -C {} describe --tags `/usr/bin/git -C {} rev-list --tags --max-count=1`".format(script_dir, script_dir)
    git_version = subprocess.Popen(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).communicate()[0].decode("utf-8").replace('\n', '')

    return(git_version)


def get_network_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # doesn't even have to be reachable
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        IP = None if config.use_availability else '127.0.0.1'
    finally:
        s.close()
    return IP


def get_local_ipv6():
    s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
    try:
        # Google public DNS over IPv6; need not be reachable, no packets are sent
        s.connect(('2001:4860:4860::8888', 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = None if config.use_availability else ''
    finally:
        s.close()
    return ip


def get_external_ip(version=4):
    url = 'https://api.ipify.org' if version == 4 else 'https://api6.ipify.org'
    try:
        return requests.get(url, timeout=10).text.strip()
    except Exception:
        return None if config.use_availability else ''


def get_mac_address():
    mac_num = uuid.getnode()
    mac = '-'.join((('%012X' % mac_num)[i:i+2] for i in range(0, 12, 2)))
    return mac


def get_apt_updates():
    try:
        subprocess.run(['sudo', 'apt', 'update'], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        full_cmd = "apt-get -q -y --ignore-hold --allow-change-held-packages --allow-unauthenticated -s dist-upgrade | /bin/grep ^Inst | wc -l"
        result = subprocess.run(full_cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        
        updates_count = int(result.stdout.strip())
    except Exception as e:
        print(f"Error checking for updates: {e}")
        updates_count = None if config.use_availability else 0

    return updates_count


def get_hwmon_device_name(hwmon_path):
    try:
        with open(os.path.join(hwmon_path, 'name'), 'r') as f:
            return f.read().strip()
    except Exception as e:
        print(f"Error reading name for {hwmon_path}: {e}")
        return None


def get_hwmon_temp(hwmon_path):
    try:
        temp_files = glob.glob(os.path.join(hwmon_path, 'temp*_input'))
        for temp_file in temp_files:
            with open(temp_file, 'r') as tf:
                temp = int(tf.read().strip()) / 1000.0
                return temp
    except Exception as e:
        print(f"Error reading temperature for {hwmon_path}: {e}")
        return None


def check_all_drive_temps():
    drives = []
    hwmon_devices = glob.glob('/sys/class/hwmon/hwmon*')
    for hwmon in hwmon_devices:
        device_name = get_hwmon_device_name(hwmon)
        if device_name and any(keyword in device_name.lower() for keyword in ['nvme', 'sd', 'drivetemp']):
            drives.append((device_name, hwmon))

    # Count before reading, so a drive keeps its name when another one cannot be read.
    names = [name for name, _ in drives]
    drive_temps = {}
    for name, hwmon in drives:
        temp = get_hwmon_temp(hwmon)
        if temp is None:
            continue
        # All NVMe drives share the hwmon name "nvme": with more than one, use the
        # name of the device behind it (nvme0, nvme1). SATA drives share "drivetemp",
        # and their name is in the block folder (sda, sdb).
        if names.count(name) > 1:
            block = glob.glob(os.path.join(hwmon, 'device', 'block', '*'))
            device = os.path.basename(block[0] if block else os.path.realpath(os.path.join(hwmon, 'device')))
            name = re.sub(r'[^a-zA-Z0-9_-]', '_', device)
        drive_temps[name] = temp
    return drive_temps


def _list_ssd_devices():
    """Return [(device_path, friendly_name), ...] for non-rotational disks
    (NVMe and SATA SSDs). Rotational HDDs and virtual loop/ram devices are skipped."""
    devices = []
    for block in sorted(glob.glob('/sys/block/*')):
        name = os.path.basename(block)
        if name.startswith('loop') or name.startswith('ram') or name.startswith('zram'):
            continue
        try:
            with open(os.path.join(block, 'queue/rotational'), 'r') as f:
                if f.read().strip() != '0':
                    continue
        except Exception:
            continue
        devices.append(("/dev/" + name, name))
    return devices


def get_smartctl_data(device_path):
    """Run smartctl and return the parsed JSON dict, or None on failure.
    smartctl sets low exit-code bits when SMART flags trip but still emits valid
    JSON, so the return code is ignored and only stdout is parsed."""
    try:
        out = subprocess.run(
            ["sudo", "-n", "smartctl", "-j", "-H", "-A", "-i", device_path],
            capture_output=True, text=True, timeout=15).stdout.strip()
        # Empty stdout means smartctl couldn't run (missing binary, no passwordless
        # sudo, etc.). Treat as "no data" and skip the drive silently so the message
        # never leaks onto the -d display.
        if not out:
            return None
        return json.loads(out)
    except Exception:
        return None


# Units of the "written" counter (attribute 241). smartctl puts them in its name, for
# example Lifetime_Writes_GiB or Host_Writes_32MiB; without one it counts 512-byte sectors.
_ATA_WRITTEN_UNITS = (("32MiB", 32 * 1024 ** 2), ("GiB", 1024 ** 3), ("GB", 1000 ** 3))


def _ata_bytes_written(data, attribute):
    """Return the bytes written to a SATA drive, or None when it does not report them."""
    raw = attribute.get("raw", {}).get("value")
    if raw is None:
        return None
    # Some SK hynix and ADATA drives count sectors under such a name. No drive survives
    # 20000 full drive writes, so a larger result means sectors.
    limit = 20000 * data.get("user_capacity", {}).get("bytes", float("inf"))
    for unit, size in _ATA_WRITTEN_UNITS:
        if unit in attribute.get("name", "") and raw * size <= limit:
            return raw * size
    return raw * 512


def _extract_ssd_metrics(data):
    """Pull health, wear (% life used), power-on hours and data written (TB) from
    a smartctl JSON dict. NVMe values come from the uniform health log; SATA values
    are best-effort from the vendor attribute table. Missing metrics are omitted."""
    metrics = {}
    status = data.get("smart_status", {})
    if "passed" in status:
        metrics["health"] = "PASSED" if status["passed"] else "FAILED"

    nvme_log = data.get("nvme_smart_health_information_log")
    if nvme_log:
        if nvme_log.get("percentage_used") is not None:
            metrics["wear"] = nvme_log["percentage_used"]
        if nvme_log.get("power_on_hours") is not None:
            metrics["power_on_hours"] = nvme_log["power_on_hours"]
        units = nvme_log.get("data_units_written")
        if units is not None:
            # each NVMe data unit = 1000 * 512 bytes; truncate (not round) to 2
            # decimals to match smartctl's own "[x.xx TB]" display
            metrics["data_written"] = int(units * 512000 / 1e10) / 100
    else:
        attrs = {a.get("id"): a for a in data.get("ata_smart_attributes", {}).get("table", [])}
        poh = attrs.get(9, {}).get("raw", {}).get("value")
        if poh is not None:
            metrics["power_on_hours"] = poh
        # normalized 'value' = % life remaining (100 = new); wear = 100 - remaining
        for wid in (231, 233, 177, 202):
            remaining = attrs.get(wid, {}).get("value")
            if remaining is not None:
                metrics["wear"] = 100 - remaining
                break
        written = _ata_bytes_written(data, attrs.get(241, {}))
        if written is not None:
            metrics["data_written"] = int(written / 1e10) / 100
    return metrics


def check_all_ssd_health():
    """Return {friendly_name: {metric: value, ...}, ...} for every SSD, gathered
    from smartctl. Drives that return no usable data are skipped."""
    ssd_health = {}
    for device_path, name in _list_ssd_devices():
        data = get_smartctl_data(device_path)
        if not data:
            continue
        metrics = _extract_ssd_metrics(data)
        if metrics:
            ssd_health[name] = metrics
    return ssd_health


_SESSION_PROPS = ("Id", "Name", "Class", "Type", "Remote", "RemoteHost", "TTY",
                  "Seat", "Service", "State", "LockedHint", "Leader")
_GRAPHICAL_SESSION_TYPES = ("x11", "wayland", "mir")


def _parse_loginctl_show(text):
    """Parse `loginctl show-session ID... -p ...` output: one KEY=VALUE block per
    session, blocks separated by blank lines. Returns a list of dicts."""
    blocks, current = [], {}
    for line in (text or "").splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        key, sep, value = line.partition("=")
        if sep:
            current[key] = value
    if current:
        blocks.append(current)
    return blocks


def _session_kind(props):
    """'desktop', 'remote' (SSH etc.) or 'console' for a logind session."""
    if props.get("Type") in _GRAPHICAL_SESSION_TYPES:
        return "desktop"
    if props.get("Remote") == "yes":
        return "remote"
    return "console"


def _session_since(leader):
    """Login time as an ISO timestamp, from the session leader's start time."""
    try:
        started = psutil.Process(int(leader)).create_time()
        return datetime.fromtimestamp(started).astimezone().isoformat(timespec="seconds")
    except (ValueError, TypeError, psutil.Error):
        return None


def _session_from_props(props):
    return {
        "id": props.get("Id"),
        "user": props.get("Name"),
        "kind": _session_kind(props),
        "type": props.get("Type") or None,
        "remote_host": props.get("RemoteHost") or None,
        "tty": props.get("TTY") or None,
        "seat": props.get("Seat") or None,
        "service": props.get("Service") or None,
        "state": props.get("State") or None,
        "locked": props.get("LockedHint") == "yes",
        "since": _session_since(props.get("Leader")),
    }


def get_user_sessions():
    """Logged-in user sessions from systemd-logind, as a list of dicts.
    Background sessions (user manager, display-manager greeter) are left out.
    Falls back to utmp (psutil.users()) without logind; returns None on failure."""
    if shutil.which("loginctl"):
        try:
            listing = subprocess.run(["loginctl", "list-sessions", "--no-legend", "--no-pager"],
                                     capture_output=True, text=True, timeout=10)
            if listing.returncode == 0:
                ids = [ln.split()[0] for ln in listing.stdout.splitlines() if ln.strip()]
                if not ids:
                    return []
                cmd = ["loginctl", "show-session", "--no-pager", *ids]
                for prop in _SESSION_PROPS:
                    cmd += ["-p", prop]
                # A session that ended between the two calls makes this exit non-zero
                # but the others are still printed, so the return code is not checked.
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
                return [_session_from_props(p) for p in _parse_loginctl_show(out)
                        if p.get("Class", "").startswith("user")]
        except Exception as e:
            print("loginctl failed:", e)
    try:
        sessions = []
        for u in psutil.users():
            sessions.append({
                "id": None, "user": u.name,
                "kind": "remote" if u.host and not u.host.startswith(":") else "console",
                "type": None, "remote_host": u.host or None, "tty": u.terminal or None,
                "seat": None, "service": None, "state": None, "locked": False,
                "since": datetime.fromtimestamp(u.started).astimezone().isoformat(timespec="seconds"),
            })
        return sessions
    except Exception as e:
        print("Error reading logged-in users:", e)
        return None


def user_sessions_attributes(sessions):
    """HA attributes for the user_sessions sensor."""
    sessions = sessions or []
    return {
        "users": sorted({s["user"] for s in sessions if s.get("user")}),
        "sessions": sessions,
    }


def _loginctl_action(*args):
    """Run a loginctl action. Locking, and ending another user's session, need
    root (polkit), so when run as a normal user retry through passwordless sudo."""
    cmd = ["loginctl", "--no-ask-password", *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if result.returncode != 0 and os.geteuid() != 0:
        result = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        print("loginctl {} failed (rc={}): {}".format(
            " ".join(args), result.returncode, result.stderr.strip()))
    return result.returncode == 0


def control_user_sessions(command):
    """Handle a session_control command. Returns True if the command was one of them.
      lock_sessions           lock every session (screen lock)
      logout_remote_sessions  end every remote (SSH) session
      logout_all_sessions     end every user session, desktop ones included
      lock_session:<id>       lock one session
      logout_session:<id>     end one session
    Session ids are checked against the live session list before use."""
    action, _, session_id = command.partition(":")
    if action == "lock_sessions" and not session_id:
        print("Locking all sessions")
        _loginctl_action("lock-sessions")
        return True
    if action in ("logout_remote_sessions", "logout_all_sessions") and not session_id:
        sessions = get_user_sessions() or []
        targets = [s for s in sessions if s.get("id") and
                   (action == "logout_all_sessions" or s["kind"] == "remote")]
        print("Logging out {} session(s)".format(len(targets)))
        for s in targets:
            _loginctl_action("terminate-session", s["id"])
        return True
    if action in ("lock_session", "logout_session"):
        known = {s["id"] for s in (get_user_sessions() or []) if s.get("id")}
        if session_id not in known:
            print("Ignored '{}': no user session with id '{}'.".format(command, session_id))
            return True
        verb = "lock-session" if action == "lock_session" else "terminate-session"
        print("{} session {}".format("Locking" if action == "lock_session" else "Logging out", session_id))
        _loginctl_action(verb, session_id)
        return True
    return False


def print_measured_values(monitored_values):
    import re as _re

    R      = '\033[0m'
    BOLD   = '\033[1m'
    DIM    = '\033[2m'
    CYAN   = '\033[0;36m'
    BCYAN  = '\033[1;36m'
    WHITE  = '\033[1;37m'
    BGREEN = '\033[1;32m'
    YELLOW = '\033[0;33m'
    RED    = '\033[0;31m'
    GRAY   = '\033[0;37m'

    W  = 60
    LD = '═' * W
    LS = '─' * W

    def _vlen(s):
        return len(_re.sub(r'\033\[[0-9;]*m', '', s))

    def _rpad(s):
        return s + ' ' * max(0, W - _vlen(s))

    def _center(colored_s, visible_s):
        l = (W - len(visible_s)) // 2
        r = W - len(visible_s) - l
        return ' ' * l + colored_s + ' ' * r

    def _row(label, value):
        inner = f"  {GRAY}{label:<16}{R}{value}"
        return f"{BCYAN}║{R}{_rpad(inner)}{BCYAN}║{R}"

    def _section(title):
        inner = f"  {BOLD}{CYAN}{title}{R}"
        return (f"{BCYAN}╠{LD}╣{R}\n"
                f"{BCYAN}║{R}{_rpad(inner)}{BCYAN}║{R}\n"
                f"{BCYAN}╠{LS}╣{R}")

    def _bar(value, width=12, warn=70, crit=90):
        try:
            pct = min(float(value) / 100.0, 1.0)
        except (TypeError, ValueError):
            return ''
        filled = round(pct * width)
        c = BGREEN if pct * 100 < warn else (YELLOW if pct * 100 < crit else RED)
        return f"{c}{'█' * filled}{DIM}{'░' * (width - filled)}{R}"

    def _cpct(value, unit='%', warn=70, crit=90):
        try:
            v = float(value)
            c = RED if v >= crit else (YELLOW if v >= warn else BGREEN)
            return f"{BOLD}{c}{value}{unit}{R}"
        except (TypeError, ValueError):
            return f"{value}{unit}"

    def _disk_size_text(details, suffix):
        """'  12.3/58.4 GiB free' for one disk (TiB from 1024 GiB up), or ''."""
        free, total = details.get("disk_free" + suffix), details.get("disk_total" + suffix)
        if not isinstance(free, (int, float)) or not isinstance(total, (int, float)) or not total:
            return ''
        unit = "GiB"
        if total >= 1024:
            free, total, unit = free / 1024, total / 1024, "TiB"
        return f"  {GRAY}{free:.1f}/{total:.1f} {unit} free{R}"

    def _ctemp(value, warn=65, crit=80):
        try:
            v = float(value)
            c = RED if v >= crit else (YELLOW if v >= warn else BGREEN)
            return f"{BOLD}{c}{value}°C{R}"
        except (TypeError, ValueError):
            return f"{value}°C"

    remote_version = update.check_git_version_remote(script_dir)
    lines = [f"\n{BCYAN}╔{LD}╗{R}"]

    title_v = f"rpi-mqtt-monitor  v{config.version}"
    title_c = f"{BOLD}{WHITE}rpi-mqtt-monitor{R}  {CYAN}v{config.version}{R}"
    lines.append(f"{BCYAN}║{R}{_center(title_c, title_v)}{BCYAN}║{R}")

    # Device section
    lines.append(_section("DEVICE"))
    lines.append(_row("Model",       f"{WHITE}{check_model_name()}{R}"))
    lines.append(_row("Manufacturer",f"{WHITE}{get_manufacturer()}{R}"))
    lines.append(_row("OS",          f"{WHITE}{get_os()}{R}"))
    lines.append(_row("Hostname",    f"{CYAN}{hostname}{R}"))
    lines.append(_row("IP Address",  f"{CYAN}{get_network_ip()}{R}"))
    lines.append(_row("MAC Address", f"{GRAY}{get_mac_address()}{R}"))
    lines.append(_row("Sleep",       f"{WHITE}{config.service_sleep_time}s{R}"))
    if config.update:
        lines.append(_row("Update Check", f"{WHITE}{config.update_check_interval}s{R}"))

    # Measurements section
    lines.append(_section("MEASUREMENTS"))

    bar_metrics = [
        ("cpu_load",    "CPU Load",    "%",   70, 90),
        ("memory",      "Memory",      "%",   70, 90),
        ("used_space",  "Disk",        "%",   70, 90),
        ("swap",        "Swap",        "%",   50, 80),
        ("wifi_signal", "WiFi Signal", "%",   None, None),
    ]
    details = monitored_values.get("disk_details") or {}
    for key, label, unit, warn, crit in bar_metrics:
        if key in monitored_values:
            v = monitored_values[key]
            w, c = (warn or 70), (crit or 90)
            extra = _disk_size_text(details, "") if key == "used_space" else ""
            lines.append(_row(label, f"{_bar(v, warn=w, crit=c)}  {_cpct(v, unit, w, c)}{extra}"))

    if "cpu_temp" in monitored_values:
        lines.append(_row("CPU Temp", _ctemp(monitored_values["cpu_temp"])))

    plain_metrics = [
        ("sys_clock_speed", "Clock Speed", "MHz"),
        ("voltage",         "Voltage",     "V"),
        ("wifi_signal_dbm", "WiFi",        "dBm"),
        ("rpi5_fan_speed",  "Fan Speed",   "RPM"),
        ("data_sent",       "Data Sent",   "MiB"),
        ("data_received",   "Data Recv",   "MiB"),
        ("intel_gpu_render", "GPU Render", "%"),
        ("intel_gpu_video",  "GPU Video",  "%"),
        ("intel_gpu_freq",   "GPU Freq",   "MHz"),
        ("intel_gpu_power",  "GPU Power",  "W"),
        ("nvidia_gpu_util",  "GPU Util",   "%"),
        ("nvidia_gpu_mem",   "GPU Mem",    "%"),
        ("nvidia_gpu_freq",  "GPU Freq",   "MHz"),
        ("nvidia_gpu_power", "GPU Power",  "W"),
        ("nvidia_gpu_temp",  "GPU Temp",   "°C"),
        ("amd_gpu_util",     "GPU Util",   "%"),
        ("amd_gpu_mem",      "GPU Mem",    "%"),
        ("amd_gpu_freq",     "GPU Freq",   "MHz"),
        ("amd_gpu_power",    "GPU Power",  "W"),
        ("amd_gpu_temp",     "GPU Temp",   "°C"),
    ]
    for key, label, unit in plain_metrics:
        if key in monitored_values:
            lines.append(_row(label, f"{WHITE}{monitored_values[key]} {unit}{R}"))

    if "uptime" in monitored_values:
        lines.append(_row("Uptime", f"{WHITE}{monitored_values['uptime']}{R}"))

    if "rpi_power_status" in monitored_values:
        lines.append(_row("Power Status", f"{WHITE}{monitored_values['rpi_power_status']}{R}"))

    if "display_state" in monitored_values:
        v = monitored_values["display_state"]
        c = BGREEN if v == "ON" else (GRAY if v == "OFF" else YELLOW)
        lines.append(_row("Display", f"{BOLD}{c}{v or 'unknown'}{R}"))

    if "user_sessions" in monitored_values:
        sessions = monitored_values["user_sessions"]
        if sessions is None:
            lines.append(_row("Users", f"{YELLOW}unknown{R}"))
        elif not sessions:
            lines.append(_row("Users", f"{GRAY}nobody logged in{R}"))
        for s in sessions or []:
            where = s.get("remote_host") or s.get("tty") or s.get("seat") or ""
            lock = f"  {YELLOW}locked{R}" if s.get("locked") else ""
            lines.append(_row("User", f"{WHITE}{s.get('user')}{R}  {CYAN}{s.get('kind')}{R}"
                                      f"  {GRAY}{where}{R}{lock}"))

    if "update" in monitored_values:
        v = monitored_values["update"]
        c, label = (YELLOW, f"available  {GRAY}({v}){R}") if v else (BGREEN, "up to date")
        lines.append(_row("Update", f"{BOLD}{c}{label}{R}"))

    if "used_space_paths" in monitored_values:
        for name, used in (monitored_values["used_space_paths"] or {}).items():
            lines.append(_row(f"{_disk_label(name)} Disk",
                              f"{_bar(used, warn=70, crit=90)}  {_cpct(used, '%', 70, 90)}"
                              f"{_disk_size_text(details, '_' + name)}"))

    if "iperf3" in monitored_values:
        for name, mbps in (monitored_values["iperf3"] or {}).items():
            value = f"{WHITE}{mbps} Mbit/s{R}" if mbps is not None else f"{YELLOW}failed{R}"
            lines.append(_row(f"LAN {_iperf3_label(name)}", value))

    if "drive_temps" in monitored_values:
        for device, temp in (monitored_values["drive_temps"] or {}).items():
            lines.append(_row(f"{device.capitalize()} Temp", _ctemp(f"{temp:.1f}")))

    if "ext_sensors" in monitored_values:
        for item in (monitored_values["ext_sensors"] or []):
            if item[1] == "mfrc522":
                ok = rfid_reader_ok.get(_rfid_slug(item[0]))
                value = (f"{YELLOW}not detected{R}" if not ok else
                         f"{WHITE}{item[3]}{R}" if item[3] else f"{WHITE}no tag{R}")
                lines.append(_row(f"RFID {item[0]}", value))
            elif item[3] is None:
                continue
            elif item[1] == "ina219":
                values = dict(_ina219_values(item))
                if values.get("voltage") is None:
                    continue
                text = f"{values['voltage']:.2f} V  {values['current']:+.3f} A  {values['power']:+.2f} W"
                if "battery" in values:
                    text += f"  {values['battery']:.0f}%"
                    if values["charging"] == "ON":
                        text += " charging"
                lines.append(_row(item[0], f"{WHITE}{text}{R}"))
            elif item[1] == "sht21":
                if item[3][0] is None:
                    continue
                lines.append(_row(item[0], f"{WHITE}{item[3][0]}°C  {item[3][1]}%{R}"))
            else:
                lines.append(_row(item[0], f"{WHITE}{item[3]}°C{R}"))

    # Scheduling section
    lines.append(_section("SCHEDULING"))
    scheduled = False
    if check_service_file_exists():
        lines.append(f"{BCYAN}║{R}{_rpad(f'  {BGREEN}●{R}  systemd service')}{BCYAN}║{R}")
        scheduled = True
    if check_crontab_entry():
        lines.append(f"{BCYAN}║{R}{_rpad(f'  {BGREEN}●{R}  cron job')}{BCYAN}║{R}")
        scheduled = True
    if not scheduled:
        lines.append(f"{BCYAN}║{R}{_rpad(f'  {YELLOW}○{R}  not scheduled')}{BCYAN}║{R}")

    # Release notes
    import textwrap as _tw
    rn = get_release_notes(remote_version).strip()
    if rn:
        lines.append(_section(f"RELEASE NOTES  {GRAY}v{remote_version}{R}"))
        for rline in rn.splitlines():
            for wline in (_tw.wrap(rline, W - 2) or ['']):
                lines.append(f"{BCYAN}║{R}{_rpad('  ' + wline)}{BCYAN}║{R}")

    lines.append(f"{BCYAN}╚{LD}╝{R}\n")
    print('\n'.join(lines))
    

def extract_text(html_string):
    html_string = html.unescape(html_string)
    text = re.sub('<[^<]+?>', '', html_string)

    return text


def get_release_notes(version):
    url = "https://github.com/hjelev/rpi-mqtt-monitor/releases/tag/" + version

    try:
        response = subprocess.run(['curl', '-s', url], capture_output=True)
        release_notes = response.stdout.decode('utf-8').split("What's Changed")[1].split("</div>")[0].replace("</h2>","").split("<p>")[0]
    except Exception:
        release_notes = "No release notes available"

    lines = extract_text(release_notes).split('\n')
    lines = ["   * "+ line for line in lines if line.strip() != ""]

    release_notes = '\n'.join(lines)

    if len(release_notes) > 255:
        release_notes = release_notes[:250] + " ..."

    return release_notes


def build_device_info():
    return {
        "identifiers": [hostname],
        "manufacturer": 'github.com/hjelev',
        "model": f'RPi MQTT Monitor {config.version}',
        "name": hostname,
        "sw_version": get_os(),
        "hw_version": f"{check_model_name()} by {get_manufacturer()} IP:{get_network_ip()}",
        "configuration_url": "https://github.com/hjelev/rpi-mqtt-monitor",
        "connections": [["mac", get_mac_address()]]
    }

def build_data_template(what_config):
    return {
        "state_topic": f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{what_config}",
        "unique_id": f"{hostname}_{what_config}",
        "device": build_device_info()
    }

def add_common_attributes(data, icon, name, unit=None, device_class=None, state_class=None):
    data.update({
        "icon": icon,
        "name": name,
    })
    if unit:
        data["unit_of_measurement"] = unit
    if device_class:
        data["device_class"] = device_class
    if state_class:
        data["state_class"] = state_class

def handle_specific_configurations(data, what_config, device):
    if what_config == "cpu_load":
        add_common_attributes(data, "mdi:speedometer", get_translation("cpu_load"), "%", None, "measurement")
    elif what_config == "cpu_temp":
        add_common_attributes(data, "hass:thermometer", get_translation("cpu_temperature"), "°C", "temperature", "measurement")
    elif what_config == "used_space":
        add_common_attributes(data, "mdi:harddisk", get_translation("disk_usage"), "%", None, "measurement")
    elif what_config.startswith(("disk_free", "disk_total")):
        kind = "disk_free" if what_config.startswith("disk_free") else "disk_total"
        prefix = "" if device == "0" else _disk_label(device) + " "
        add_common_attributes(data, "mdi:harddisk", prefix + get_translation(kind),
                              "GiB", "data_size", "measurement")
    elif what_config.startswith("used_space_"):
        add_common_attributes(data, "mdi:harddisk",
                              _disk_label(device) + " " + get_translation("disk_usage"),
                              "%", None, "measurement")
    elif what_config == "voltage":
        add_common_attributes(data, "mdi:flash", get_translation("cpu_voltage"), "V", "voltage", "measurement")
    elif what_config == "swap":
        add_common_attributes(data, "mdi:harddisk", get_translation("disk_swap"), "%", None, "measurement")
    elif what_config == "memory":
        add_common_attributes(data, "mdi:memory", get_translation("memory_usage"), "%", None, "measurement")
    elif what_config == "ups_status":
        add_common_attributes(
            data,
            "mdi:battery",
            "UPS Status"
        )

    elif what_config == "ups_bcharge":
        add_common_attributes(
            data,
            "mdi:battery-high",
            "UPS Battery Charge",
            "%",
            "battery",
            "measurement"
        )

    elif what_config == "ups_timeleft":
        add_common_attributes(
            data,
            "mdi:timer-outline",
            "UPS Runtime Remaining",
            "min",
            "duration",
            "measurement"
        )
    elif what_config == "sys_clock_speed":
        add_common_attributes(data, "mdi:speedometer", get_translation("cpu_clock_speed"), "MHz", "frequency", "measurement")
    elif what_config == "uptime":
        add_common_attributes(data, "mdi:calendar", get_translation("uptime"))
        data["value_template"] = "{{ as_datetime(value) }}"
        data["device_class"] = "timestamp"
    elif what_config == "uptime_seconds":
        add_common_attributes(data, "mdi:timer-outline", get_translation("uptime"), "s", "duration", "total_increasing")
    elif what_config == "wifi_signal":
        add_common_attributes(data, "mdi:wifi", get_translation("wifi_signal"), "%", None, "measurement")
    elif what_config == "wifi_signal_dbm":
        add_common_attributes(data, "mdi:wifi", get_translation("wifi_signal_strength"), "dBm", "signal_strength", "measurement")
    elif what_config == "rpi5_fan_speed":
        add_common_attributes(data, "mdi:fan", get_translation("fan_speed"), "RPM", None, "measurement")
    elif what_config == "local_ipv4":
        add_common_attributes(data, "mdi:ip-network", "Local IPv4 Address")
    elif what_config == "local_ipv6":
        add_common_attributes(data, "mdi:ip-network", "Local IPv6 Address")
    elif what_config == "external_ipv4":
        add_common_attributes(data, "mdi:wan", "External IPv4 Address")
    elif what_config == "external_ipv6":
        add_common_attributes(data, "mdi:wan", "External IPv6 Address")
    elif what_config == "status":
        add_common_attributes(data, "mdi:lan-connect", get_translation("status"), None, "connectivity")
        data["payload_on"] = "1"
        data["payload_off"] = "0"
    elif what_config == "sleep_state":
        add_common_attributes(data, "mdi:power-sleep", get_translation("sleep_state"), None, "enum")
        data["options"] = ["awake", "sleeping"]
    elif what_config == "git_update":
        add_common_attributes(data, "mdi:git", get_translation("rpi_mqtt_monitor"), None, "update")
        data["title"] = "Device Update"
        data["value_template"] = "{{ 'ON' if value_json.installed_ver != value_json.new_ver else 'OFF' }}"
    elif what_config == "update":
        version = update.check_git_version_remote(script_dir)
        add_common_attributes(data, "mdi:update", get_translation("rpi_mqtt_monitor"), None, "firmware")
        data["title"] = "New Version"
        data["state_topic"] = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + "git_update"
        data["value_template"] = (
            "{{ {'installed_version': value_json.installed_ver, "
            "'latest_version': value_json.new_ver, "
            "'in_progress': value_json.in_progress | default(false), "
            "'update_percentage': value_json.update_percentage | default(none)} | to_json }}"
        )
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_install"] = "install"
        data['release_url'] = "https://github.com/hjelev/rpi-mqtt-monitor/releases/tag/" + version
        data['entity_picture'] = "https://raw.githubusercontent.com/hjelev/rpi-mqtt-monitor/refs/heads/master/images/logo_small.png"
        data['release_summary'] = get_release_notes(version)
    elif what_config == "restart_button":
        add_common_attributes(data, "mdi:restart", get_translation("system_restart"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "restart"
        data["device_class"] = "restart"
    elif what_config == "shutdown_button":
        add_common_attributes(data, "mdi:power", get_translation("system_shutdown"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "shutdown"
    elif what_config == "suspend_button":
        add_common_attributes(data, "mdi:power-sleep", get_translation("system_suspend"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "suspend"
    elif what_config == "hibernate_button":
        add_common_attributes(data, "mdi:snowflake", get_translation("system_hibernate"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "hibernate"
    elif what_config == "user_sessions":
        add_common_attributes(data, "mdi:account-multiple", get_translation("logged_in_users"), None, None, "measurement")
        data["json_attributes_topic"] = data["state_topic"] + "_attributes"
    elif what_config in ("lock_sessions", "logout_remote_sessions", "logout_all_sessions"):
        icons = {"lock_sessions": "mdi:lock", "logout_remote_sessions": "mdi:account-network-off",
                 "logout_all_sessions": "mdi:logout"}
        add_common_attributes(data, icons[what_config], get_translation(what_config))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = what_config
    elif what_config == "display_on":
        add_common_attributes(data, "mdi:monitor", get_translation("monitor_on"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "display_on"
    elif what_config == "display_off":
        add_common_attributes(data, "mdi:monitor", get_translation("monitor_off"))
        data["command_topic"] = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
        data["payload_press"] = "display_off"
    elif what_config == "display_state":
        add_common_attributes(data, "mdi:monitor", get_translation("display_state"), None, "power")
        data["payload_on"] = "ON"
        data["payload_off"] = "OFF"
    elif what_config == device + "_temp":
        add_common_attributes(data, "hass:thermometer", device + " " + get_translation("temperature"), "°C", "temperature", "measurement")
    elif what_config == "iperf3_" + device:
        add_common_attributes(data, "mdi:speedometer", get_translation("lan_throughput") + " " + _iperf3_label(device),
                              "Mbit/s", "data_rate", "measurement")
    elif what_config == device + "_ssd_health":
        add_common_attributes(data, "mdi:harddisk", device + " SSD Health")
    elif what_config == device + "_ssd_wear":
        add_common_attributes(data, "mdi:gauge", device + " SSD Wear", "%", None, "measurement")
    elif what_config == device + "_ssd_power_on_hours":
        add_common_attributes(data, "mdi:timer-outline", device + " SSD Power-On Hours", "h", "duration", "total_increasing")
    elif what_config == device + "_ssd_data_written":
        add_common_attributes(data, "mdi:database-arrow-up", device + " SSD Data Written", "TB", None, "total_increasing")
    elif what_config == "rpi_power_status":
        add_common_attributes(data, "mdi:flash", get_translation("rpi_power_status"))
    elif what_config == "apt_updates":
        add_common_attributes(data, "mdi:update", get_translation("apt_updates"))
    elif what_config == "ds18b20_status":
        add_common_attributes(data, "hass:thermometer", device + " " + get_translation("temperature"), "°C", "temperature", "measurement")
        data["state_topic"] = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + what_config + "_" + _state_name(device)
        data["unique_id"] = hostname + "_" + what_config + "_" + device
    elif what_config == "sht21_temp_status":
        add_common_attributes(data, "hass:thermometer", device + " " + get_translation("temperature"), "°C", "temperature", "measurement")
        data["state_topic"] = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + what_config + "_" + _state_name(device)
        data["unique_id"] = hostname + "_" + what_config + "_" + device
    elif what_config == "sht21_hum_status":
        add_common_attributes(data, "mdi:water-percent", device + " " + get_translation("humidity"), "%", "humidity", "measurement")
        data["state_topic"] = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + what_config + "_" + _state_name(device)
        data["unique_id"] = hostname + "_" + what_config + "_" + device
    elif what_config == "mfrc522":
        add_common_attributes(data, "mdi:nfc-variant", device + " " + get_translation("last_rfid_tag"))
        data["state_topic"] = f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/mfrc522_{_rfid_slug(device)}"
        data["json_attributes_topic"] = data["state_topic"] + "_attributes"
        data["unique_id"] = f"{hostname}_mfrc522_{_rfid_slug(device)}"
    elif what_config.startswith("ina219_") and what_config.endswith("_status"):
        field = what_config[len("ina219_"):-len("_status")]
        if field == "charging":
            add_common_attributes(data, "mdi:battery-charging", device + " " + get_translation("battery_charging"),
                                  None, "battery_charging")
            data["payload_on"] = "ON"
            data["payload_off"] = "OFF"
        else:
            _, icon, key, unit, device_class = next(f for f in INA219_FIELDS if f[0] == field)
            add_common_attributes(data, icon, device + " " + get_translation(key), unit, device_class, "measurement")
        data["state_topic"] = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + what_config + "_" + _state_name(device)
        data["unique_id"] = hostname + "_" + what_config + "_" + device
    elif what_config == "data_sent":
        add_common_attributes(data, "mdi:upload", get_translation("data_sent"), "MiB", "data_size", "total_increasing")
    elif what_config == "data_received":
        add_common_attributes(data, "mdi:download", get_translation("data_received"), "MiB", "data_size", "total_increasing")
    elif what_config == "intel_gpu_render":
        add_common_attributes(data, "mdi:expansion-card", "Intel GPU Render", "%", None, "measurement")
    elif what_config == "intel_gpu_video":
        add_common_attributes(data, "mdi:video", "Intel GPU Video", "%", None, "measurement")
    elif what_config == "intel_gpu_freq":
        add_common_attributes(data, "mdi:speedometer", "Intel GPU Frequency", "MHz", "frequency", "measurement")
    elif what_config == "intel_gpu_power":
        add_common_attributes(data, "mdi:flash", "Intel GPU Power", "W", "power", "measurement")
    elif what_config == "nvidia_gpu_util":
        add_common_attributes(data, "mdi:expansion-card", "NVIDIA GPU Utilization", "%", None, "measurement")
    elif what_config == "nvidia_gpu_mem":
        add_common_attributes(data, "mdi:memory", "NVIDIA GPU Memory", "%", None, "measurement")
    elif what_config == "nvidia_gpu_freq":
        add_common_attributes(data, "mdi:speedometer", "NVIDIA GPU Frequency", "MHz", "frequency", "measurement")
    elif what_config == "nvidia_gpu_power":
        add_common_attributes(data, "mdi:flash", "NVIDIA GPU Power", "W", "power", "measurement")
    elif what_config == "nvidia_gpu_temp":
        add_common_attributes(data, "mdi:thermometer", "NVIDIA GPU Temperature", "°C", "temperature", "measurement")
    elif what_config == "amd_gpu_util":
        add_common_attributes(data, "mdi:expansion-card", "AMD GPU Utilization", "%", None, "measurement")
    elif what_config == "amd_gpu_mem":
        add_common_attributes(data, "mdi:memory", "AMD GPU Memory", "%", None, "measurement")
    elif what_config == "amd_gpu_freq":
        add_common_attributes(data, "mdi:speedometer", "AMD GPU Frequency", "MHz", "frequency", "measurement")
    elif what_config == "amd_gpu_power":
        add_common_attributes(data, "mdi:flash", "AMD GPU Power", "W", "power", "measurement")
    elif what_config == "amd_gpu_temp":
        add_common_attributes(data, "mdi:thermometer", "AMD GPU Temperature", "°C", "temperature", "measurement")

BINARY_SENSOR_CONFIGS = ("status", "display_state", "git_update", "ina219_charging_status")
BUTTON_CONFIGS = ("restart_button", "shutdown_button", "suspend_button", "hibernate_button",
                  "display_on", "display_off",
                  "lock_sessions", "logout_remote_sessions", "logout_all_sessions")
DIAGNOSTIC_CONFIGS = ("local_ipv4", "local_ipv6", "external_ipv4", "external_ipv6",
                      "uptime", "uptime_seconds", "wifi_signal", "wifi_signal_dbm",
                      "rpi_power_status", "status", "git_update")
# These report the offline/sleeping state themselves, so they must stay available.
ALWAYS_AVAILABLE_CONFIGS = ("status", "sleep_state")
# No "<state topic>_availability" is published for these, everything else has one.
NO_AVAILABILITY_CONFIGS = ALWAYS_AVAILABLE_CONFIGS + ("git_update", "update", "apt_updates") + BUTTON_CONFIGS


def entity_domain(what_config):
    """Home Assistant domain an entity is published under."""
    if what_config in BINARY_SENSOR_CONFIGS:
        return "binary_sensor"
    if what_config in BUTTON_CONFIGS:
        return "button"
    return "update" if what_config == "update" else "sensor"


def english_name(what_config, device, name):
    """Entity name in English, whatever language is configured."""
    if config.language == "en":
        return name
    _translation_override.language = "en"
    try:
        if what_config == "update":  # building its full config needs the network
            return get_translation("rpi_mqtt_monitor")
        data = {"state_topic": ""}
        handle_specific_configurations(data, what_config, device)
        return data.get("name", name)
    finally:
        _translation_override.language = None


def default_entity_id(domain, name):
    """Entity ID for newly added entities: the one Home Assistant derives from the
    device name and the English entity name. Existing entities keep their ID."""
    text = unicodedata.normalize("NFKD", f"{hostname} {name}").encode("ascii", "ignore").decode()
    return f"{domain}.{re.sub(r'[^a-z0-9]+', '_', text.lower()).strip('_')}"


def origin_info():
    """Tells Home Assistant which software sent a discovery message."""
    return {
        "name": "rpi-mqtt-monitor",
        "sw_version": config.version,
        "support_url": "https://github.com/hjelev/rpi-mqtt-monitor",
    }


def add_offline_availability(data):
    """Make an entity unavailable while the service is offline or the system sleeps.
    Service mode only: cron runs have no last will to report going offline."""
    if not service_mode:
        return
    availability = [{
        "topic": service_topics()[1],
        "payload_available": "1",
        "payload_not_available": "0",
    }]
    # availability_topic can't be combined with an availability list
    own_topic = data.pop("availability_topic", None)
    if own_topic:
        availability.append({"topic": own_topic})
    data["availability"] = availability
    data["availability_mode"] = "all"


def config_json(what_config, device="0", hass_api=False):
    data = build_data_template(what_config)
    handle_specific_configurations(data, what_config, device)

    if data.get("state_class") == "measurement" or what_config in ("data_sent", "data_received"):
        if config.expire_after_time:
            data["expire_after"] = config.expire_after_time
    if config.use_availability and what_config not in NO_AVAILABILITY_CONFIGS:
        data["availability_topic"] = f"{data['state_topic']}_availability"

    if hass_api:
        result = {key: data[key] for key in ["icon", "state_class", "unit_of_measurement", "device_class"] if key in data}
        if "name" in data:
            result["friendly_name"] = data["name"]
        return result

    data["origin"] = origin_info()
    if "name" in data:
        data["default_entity_id"] = default_entity_id(
            entity_domain(what_config), english_name(what_config, device, data["name"]))
    if what_config in DIAGNOSTIC_CONFIGS or what_config.startswith(device + "_ssd_"):
        data["entity_category"] = "diagnostic"
    if what_config not in ALWAYS_AVAILABLE_CONFIGS:
        add_offline_availability(data)

    return json.dumps(data)


def mqtt_transport():
    """Return the paho transport for the configured connection: "websockets" when
    mqtt_websockets is set, otherwise "tcp". Must be passed to the Client() constructor."""
    return "websockets" if getattr(config, "mqtt_websockets", False) else "tcp"


def configure_mqtt_connection(client):
    """Apply post-construction connection options to the MQTT client. Sets the WebSocket
    path when mqtt_websockets is enabled, and TLS when mqtt_tls is set (e.g. port 8883):
    system CA certs by default, honouring an optional CA file and insecure mode.
    (The transport itself is set in the Client() constructor via mqtt_transport().)"""
    if getattr(config, "mqtt_websockets", False):
        path = getattr(config, "mqtt_websocket_path", "") or "/mqtt"
        client.ws_set_options(path=path)
    if getattr(config, "mqtt_tls", False):
        ca_certs = getattr(config, "mqtt_tls_ca_certs", "") or None
        client.tls_set(ca_certs=ca_certs)
        if getattr(config, "mqtt_tls_insecure", False):
            client.tls_insecure_set(True)


def create_mqtt_client():

    def on_log(client, userdata, level, buf):
        if level == paho.MQTT_LOG_ERR:
            print("MQTT error: ", buf)


    def on_connect(client, userdata, flags, rc):
        if rc != 0:
            print("Error: Unable to connect to MQTT broker, return code:", rc)


    client = paho.Client(client_id="rpi-mqtt-monitor-" + hostname + "-" + uuid.uuid4().hex[:8], transport=mqtt_transport())
    client.username_pw_set(config.mqtt_user, config.mqtt_password)
    configure_mqtt_connection(client)
    client.on_log = on_log
    client.on_connect = on_connect
    # Set a short socket timeout to avoid hanging if MQTT server is unreachable
    client.socket_timeout = 5  # seconds
    try:
        # Use connect_async and loop_start to avoid blocking
        client.connect_async(config.mqtt_host, int(config.mqtt_port))
        client.loop_start()
        # Wait for connection or timeout
        max_wait = 10  # seconds
        waited = 0
        while not client.is_connected() and waited < max_wait:
            time.sleep(0.2)
            waited += 0.2
        if not client.is_connected():
            print("Error: MQTT connection timed out.")
            client.loop_stop()
            return None
    except Exception as e:
        print("Error connecting to MQTT broker:", e)
        try:
            client.loop_stop()
        except Exception:
            pass
        return None
    return client


def publish_update_status_to_mqtt(git_update, apt_updates):
    client = create_mqtt_client()
    if client is None:
        print("Error: Unable to connect to MQTT broker")
        return
    try:
        _publish_update_status_to_mqtt(client, git_update, apt_updates)
    finally:
        client.loop_stop()
        client.disconnect()


def _publish_update_status_to_mqtt(client, git_update, apt_updates):
    if config.git_update:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/binary_sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_git_update/config",
                           config_json('git_update'), qos=config.qos)

    if config.update:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/update/" + hostname + "/config",
                           config_json('update'), qos=1)

    # state of both the git_update sensor and the update entity
    if config.git_update or config.update:
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/git_update", git_update, qos=1, retain=config.retain)

    if config.apt_updates:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_apt_updates/config",
                           config_json('apt_updates'), qos=config.qos)
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/apt_updates", apt_updates, qos=config.qos, retain=config.retain)


    # Wait for all messages to be delivered
    while len(client._out_messages) > 0:
        time.sleep(0.1)
        client.loop()


def publish_update_progress(client, in_progress, new_ver, percentage=None):
    """Publish update progress to the update entity's state topic so Home Assistant
    shows an 'installing' state and progress bar while the update runs.

    HA's MQTT update integration reads in_progress/update_percentage from the state
    payload (via value_template), not from the discovery config, so progress must be
    sent here. The version fields are kept so the git_update binary_sensor and the
    version display keep working."""
    if not config.update:
        return
    try:
        payload = {
            "installed_ver": config.version,
            "new_ver": new_ver,
            "in_progress": bool(in_progress),
            "update_percentage": percentage,
        }
        client.publish(
            config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/git_update",
            json.dumps(payload), qos=1, retain=config.retain)
    except Exception as e:
        print("Could not publish update progress state:", e)


def _disk_detail_name(key):
    """'disk_free_home' -> 'home'; '0' for the main disk (disk_free/disk_total)."""
    for prefix in ("disk_free_", "disk_total_"):
        if key.startswith(prefix):
            return key[len(prefix):]
    return "0"


def ext_sensor_api_states(item):
    """[(entity_id, state, attributes)] of one ext_sensors entry for the HA API."""
    name, sensor_type, value = item[0], item[1], item[3]
    if sensor_type == "ds18b20":
        readings = [("ds18b20_status", value)]
    elif sensor_type == "sht21":
        readings = [("sht21_temp_status", value[0]), ("sht21_hum_status", value[1])]
    elif sensor_type == "ina219":
        readings = [(f"ina219_{field}_status", reading) for field, reading in _ina219_values(item)]
    elif sensor_type == "mfrc522":
        if value is None and rfid_reader_ok.get(_rfid_slug(name)):
            return []  # reader works, no tag on it: keep the last one
        readings = [("mfrc522", value)]
    else:
        return []
    object_name = _rfid_slug(name) if sensor_type == "mfrc522" else _object_id(name)
    states = []
    for key, reading in readings:
        domain = entity_domain(key)
        if domain == "binary_sensor" and reading is not None:
            reading = reading.lower()  # the API takes on/off as they are, without payload_on
        entity_id = f"{domain}.{hostname}_{key}_{object_name}".replace('-', '_').lower()
        states.append((entity_id, reading, config_json(key, name, True)))
    return states


def publish_to_hass_api(monitored_values):
    results = []
    with requests.Session() as session:
        for param, value in monitored_values.items():
            if param == 'user_sessions':
                attributes = config_json("user_sessions", "0", True)
                if value is not None:
                    attributes.update(user_sessions_attributes(value))
                results.append(send_sensor_data_to_home_assistant(
                    f"sensor.{hostname.replace('-','_')}_user_sessions",
                    len(value) if value is not None else None, attributes, session=session))
                continue
            if param == 'drive_temps' and isinstance(value, dict):
                for device, temp in value.items():
                    entity_id = f"sensor.{hostname.replace('-','_')}_{device}_temp"
                    state = temp
                    attributes = config_json(device + "_temp", device, True)
                    results.append(send_sensor_data_to_home_assistant(entity_id, state, attributes, session=session))
            elif param == 'ssd_health' and isinstance(value, dict):
                for device, metrics in value.items():
                    for metric, mval in metrics.items():
                        key = device + "_ssd_" + metric
                        entity_id = f"sensor.{hostname.replace('-','_')}_{key}"
                        attributes = config_json(key, device, True)
                        results.append(send_sensor_data_to_home_assistant(entity_id, mval, attributes, session=session))
            elif param == 'used_space_paths' and isinstance(value, dict):
                for name, used in value.items():
                    entity_id = f"sensor.{hostname.replace('-','_')}_used_space_{name}"
                    attributes = config_json("used_space_" + name, name, True)
                    results.append(send_sensor_data_to_home_assistant(entity_id, used, attributes, session=session))
            elif param == 'disk_details' and isinstance(value, dict):
                for key, size in value.items():
                    entity_id = f"sensor.{hostname.replace('-','_')}_{key}"
                    attributes = config_json(key, _disk_detail_name(key), True)
                    results.append(send_sensor_data_to_home_assistant(entity_id, size, attributes, session=session))
            elif param == 'ext_sensors':
                for item in value or []:
                    try:
                        states = ext_sensor_api_states(item)
                    except Exception:
                        log_exception("could not read external sensor {!r}, skipping it".format(item[0]))
                        results.append(False)
                        continue
                    for entity_id, state, attributes in states:
                        results.append(send_sensor_data_to_home_assistant(entity_id, state, attributes, session=session))
            elif param == 'iperf3' and isinstance(value, dict):
                for name, mbps in value.items():
                    entity_id = f"sensor.{hostname.replace('-','_')}_iperf3_{name}"
                    attributes = config_json("iperf3_" + name, name, True)
                    results.append(send_sensor_data_to_home_assistant(entity_id, mbps, attributes, session=session))
            else:
                entity_id = f"sensor.{hostname.replace('-','_')}_{param}"
                state = value
                attributes = config_json(param, "0", True)
                results.append(send_sensor_data_to_home_assistant(entity_id, state, attributes, session=session))
    return all(results)


def send_sensor_data_to_home_assistant(entity_id, state, attributes, session=None):
    url = f"{config.hass_host.strip().rstrip('/')}/api/states/{entity_id}"
    headers = {
        "Authorization": f"Bearer {config.hass_token}",
        "Content-Type": "application/json"
    }
    data = {
        "state": "unavailable" if state is None else state,
        "attributes": attributes
    }
    client = session if session is not None else requests
    try:
        response = client.post(url, headers=headers, json=data, timeout=10,
                               allow_redirects=False)
    except requests.RequestException as e:
        # Exception text and response bodies can contain credentials or proxy details.
        print(f"Failed to update {entity_id}: {type(e).__name__}. Check the HA URL and network connection.")
        return False
    if response.status_code in (200, 201):
        return True
    if response.status_code == 401:
        print(f"Failed to update {entity_id}: unauthorized. Check hass_token and create a new long-lived access token if needed.")
    elif response.status_code == 403:
        print(f"Failed to update {entity_id}: forbidden. Check the token user's permissions and reverse proxy access rules.")
    else:
        print(f"Failed to update {entity_id}: HTTP {response.status_code}. Check hass_host and Home Assistant's logs.")
    return False


def publish_to_mqtt(monitored_values):
    client = create_mqtt_client()
    if client is None:
        return
    try:
        _publish_to_mqtt(client, monitored_values)
    finally:
        # always tear down the network loop/connection, even if a publish raised
        client.loop_stop()
        client.disconnect()


def publish_ext_sensor(client, item):
    """Publish discovery, availability and state of one ext_sensors entry."""
    # item[0] = name
    # item[1] = sensor_type
    # item[2] = ID
    # item[3] = value, like temperature or humidity
    object_id, name = _object_id(item[0]), _state_name(item[0])
    if item[1] == "ds18b20":
        if config.discovery_messages:
            client.publish(
                config.mqtt_discovery_prefix + "/sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_" + object_id + "_status/config",
                config_json('ds18b20_status', device=item[0]), qos=config.qos)
        if config.use_availability:
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/ds18b20_status_{name}_availability", 'offline' if item[3] is None else 'online', qos=config.qos)
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + "ds18b20_status_" + name, item[3], qos=config.qos, retain=config.retain)
    if item[1] == "sht21":
        if config.discovery_messages:
            # temperature
            client.publish(
                config.mqtt_discovery_prefix + "/sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_" + object_id + "_temp_status/config",
                config_json('sht21_temp_status', device=item[0]), qos=config.qos)
            # humidity
            client.publish(
                config.mqtt_discovery_prefix + "/sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_" + object_id + "_hum_status/config",
                config_json('sht21_hum_status', device=item[0]), qos=config.qos)
        if config.use_availability:
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/sht21_temp_status_{name}_availability", 'offline' if item[3][0] is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/sht21_hum_status_{name}_availability", 'offline' if item[3][1] is None else 'online', qos=config.qos)
        # temperature
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + "sht21_temp_status_" + name, item[3][0], qos=config.qos, retain=config.retain)
        # humidity
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + "sht21_hum_status_" + name, item[3][1], qos=config.qos, retain=config.retain)
    if item[1] == "mfrc522":
        publish_rfid_reader(client, item)
    if item[1] == "ina219":
        for field, value in _ina219_values(item):
            key = f"ina219_{field}_status"
            component = "binary_sensor" if field == "charging" else "sensor"
            if config.discovery_messages:
                client.publish(f"{config.mqtt_discovery_prefix}/{component}/{config.mqtt_topic_prefix}/{hostname}_{object_id}_{field}_status/config",
                               config_json(key, device=item[0]), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_{name}_availability",
                               'offline' if value is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_{name}",
                           value, qos=config.qos, retain=config.retain)


def _publish_to_mqtt(client, monitored_values):
    non_standard_values = ['restart_button', 'shutdown_button', 'suspend_button', 'hibernate_button', 'display_control', 'display_state', 'user_sessions', 'session_control', 'drive_temps', 'ssd_health', 'ext_sensors', 'used_space_paths', 'disk_details', 'iperf3', 'custom_scripts']
  # Publish standard monitored values
    for key, value in monitored_values.items():
        if key not in non_standard_values and key in config.__dict__ and config.__dict__[key]:
            if config.discovery_messages:
                client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_{key}/config",
                            config_json(key), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_availability", 'offline' if value is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}", value, qos=config.qos, retain=config.retain)

  # Publish non standard values    
    if config.restart_button:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/button/" + config.mqtt_topic_prefix + "/" + hostname + "_restart/config",
                           config_json('restart_button'), qos=config.qos)
    if config.shutdown_button:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/button/" + config.mqtt_topic_prefix + "/" + hostname + "_shutdown/config",
                           config_json('shutdown_button'), qos=config.qos)
    for action in ("suspend", "hibernate"):
        if getattr(config, action + "_button", False) and config.discovery_messages:
            client.publish(f"{config.mqtt_discovery_prefix}/button/{config.mqtt_topic_prefix}/{hostname}_{action}/config",
                           config_json(action + "_button"), qos=config.qos)
    if config.display_control:
        if config.discovery_messages:
            client.publish(config.mqtt_discovery_prefix + "/button/" + config.mqtt_topic_prefix + "/" + hostname + "_display_on/config",
                           config_json('display_on'), qos=config.qos)
            client.publish(config.mqtt_discovery_prefix + "/button/" + config.mqtt_topic_prefix + "/" + hostname + "_display_off/config",
                           config_json('display_off'), qos=config.qos)
            client.publish(f"{config.mqtt_discovery_prefix}/binary_sensor/{config.mqtt_topic_prefix}/{hostname}_display_state/config",
                           config_json('display_state'), qos=config.qos)
        if "display_state" in monitored_values:
            publish_display_state(client, monitored_values["display_state"])
    if getattr(config, "session_control", False) and config.discovery_messages:
        for action in ("lock_sessions", "logout_remote_sessions", "logout_all_sessions"):
            client.publish(f"{config.mqtt_discovery_prefix}/button/{config.mqtt_topic_prefix}/{hostname}_{action}/config",
                           config_json(action), qos=config.qos)
    if "user_sessions" in monitored_values:
        if config.discovery_messages:
            client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_user_sessions/config",
                           config_json("user_sessions"), qos=config.qos)
        publish_user_sessions(client, monitored_values["user_sessions"])
    if getattr(config, 'custom_scripts', None):
        for script_path, icon, payload in config.custom_scripts:
            key = "custom_script_" + re.sub(r'[^a-zA-Z0-9_-]', '_', payload)
            if config.discovery_messages:
                data = {
                    "name": payload.replace('_', ' ').title(),
                    "icon": icon,
                    "command_topic": config.mqtt_discovery_prefix + "/update/" + hostname + "/command",
                    "payload_press": payload,
                    "unique_id": hostname + "_" + key,
                    "device": build_device_info(),
                    "origin": origin_info(),
                }
                data["default_entity_id"] = default_entity_id("button", data["name"])
                add_offline_availability(data)
                client.publish(
                    config.mqtt_discovery_prefix + "/button/" + config.mqtt_topic_prefix
                    + "/" + hostname + "_" + key + "/config",
                    json.dumps(data), qos=config.qos)
    if "used_space_paths" in monitored_values:
        for name, value in monitored_values["used_space_paths"].items():
            key = "used_space_" + name
            if config.discovery_messages:
                client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_{key}/config",
                               config_json(key, name), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_availability",
                               'offline' if value is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}",
                           value, qos=config.qos, retain=config.retain)

    if "disk_details" in monitored_values:
        for key, value in monitored_values["disk_details"].items():
            if config.discovery_messages:
                client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_{key}/config",
                               config_json(key, _disk_detail_name(key)), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_availability",
                               'offline' if value is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}",
                           value, qos=config.qos, retain=config.retain)

    if "iperf3" in monitored_values:
        for name, value in monitored_values["iperf3"].items():
            key = "iperf3_" + name
            if config.discovery_messages:
                client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_{key}/config",
                               config_json(key, name), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_availability",
                               'offline' if value is None else 'online', qos=config.qos)
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}",
                           value, qos=config.qos, retain=config.retain)

    if config.drive_temps:
        for device, temp in monitored_values['drive_temps'].items():
            if config.discovery_messages:
                client.publish(config.mqtt_discovery_prefix + "/sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_" + device + "_temp/config",
                           config_json(device + "_temp", device), qos=config.qos)
            if config.use_availability:
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{device}_temp_availability", 'offline' if temp is None else 'online', qos=config.qos)
            client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/" + device + "_temp", temp, qos=config.qos, retain=config.retain)

    if getattr(config, "ssd_health", False) and "ssd_health" in monitored_values:
        for device, metrics in monitored_values["ssd_health"].items():
            for metric, value in metrics.items():
                key = device + "_ssd_" + metric
                if config.discovery_messages:
                    client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_{key}/config",
                                   config_json(key, device), qos=config.qos)
                if config.use_availability:
                    client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}_availability",
                                   'offline' if value is None else 'online', qos=config.qos)
                client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/{key}",
                               value, qos=config.qos, retain=config.retain)

    if config.ext_sensors:
        for item in monitored_values['ext_sensors']:
            try:
                publish_ext_sensor(client, item)
            except Exception:
                log_exception("could not publish external sensor {!r}, skipping it".format(item[0]))

    status_sensor_topic = config.mqtt_discovery_prefix + "/binary_sensor/" + config.mqtt_topic_prefix + "/" + hostname + "_status/config"
    client.publish(status_sensor_topic, config_json('status'), qos=config.qos)
    # not while suspending: on_system_sleep() has just published "0"
    if not system_sleeping.is_set():
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname + "/status", "1", qos=config.qos, retain=status_retain())

    # 'sleeping' is published by the service just before suspend. Re-asserting
    # 'awake' every cycle self-heals a late or lost message around resume.
    if getattr(config, 'sleep_state', False):
        if config.discovery_messages:
            client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_sleep_state/config",
                           config_json('sleep_state'), qos=config.qos)
        if not system_sleeping.is_set():
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/sleep_state", "awake", qos=config.qos, retain=True)

    if "data_sent" in monitored_values:
        if config.discovery_messages:
            client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_data_sent/config",
                           config_json("data_sent"), qos=config.qos)
        if config.use_availability:
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/data_sent_availability", 'offline' if monitored_values["data_sent"] is None else 'online', qos=config.qos)
        client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/data_sent",
                       monitored_values["data_sent"], qos=config.qos, retain=config.retain)

    if "data_received" in monitored_values:
        if config.discovery_messages:
            client.publish(f"{config.mqtt_discovery_prefix}/sensor/{config.mqtt_topic_prefix}/{hostname}_data_received/config",
                           config_json("data_received"), qos=config.qos)
        if config.use_availability:
            client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/data_received_availability", 'offline' if monitored_values["data_received"] is None else 'online', qos=config.qos)
        client.publish(f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/data_received",
                       monitored_values["data_received"], qos=config.qos, retain=config.retain)
    
    while len(client._out_messages) > 0:
        time.sleep(0.1)
        client.loop()


def publish_display_state(client, state):
    """Publish the display binary_sensor state ("ON"/"OFF"); None = unknown."""
    topic = f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/display_state"
    if config.use_availability:
        client.publish(topic + "_availability", 'offline' if state is None else 'online', qos=config.qos)
    if state is not None:
        client.publish(topic, state, qos=config.qos, retain=config.retain)


def publish_user_sessions(client, sessions):
    """Publish the user_sessions count and its session list attributes; None = unknown."""
    topic = f"{config.mqtt_uns_structure}{config.mqtt_topic_prefix}/{hostname}/user_sessions"
    if config.use_availability:
        client.publish(topic + "_availability", 'offline' if sessions is None else 'online', qos=config.qos)
    if sessions is not None:
        client.publish(topic + "_attributes", json.dumps(user_sessions_attributes(sessions)),
                       qos=config.qos, retain=config.retain)
        client.publish(topic, len(sessions), qos=config.qos, retain=config.retain)


def bulk_publish_to_mqtt(monitored_values):
    values = [monitored_values.get(key, 0) for key in [
        'cpu_load', 'cpu_temp', 'used_space', 'voltage', 'sys_clock_speed', 'swap', 'memory', 'uptime', 'uptime_seconds',
        'wifi_signal', 'wifi_signal_dbm', 'rpi5_fan_speed', 'git_update', 'rpi_power_status', 'data_sent', 'data_received',
        'intel_gpu_render', 'intel_gpu_video', 'intel_gpu_freq', 'intel_gpu_power',
        'local_ipv4', 'local_ipv6', 'external_ipv4', 'external_ipv6'
    ]]

    values.extend(monitored_values.get('used_space_paths', {}).values())
    values.extend(monitored_values.get('disk_details', {}).values())
    values.extend(monitored_values.get('iperf3', {}).values())

    ext_sensors = monitored_values.get('ext_sensors', [])
    for sensor in ext_sensors:
        if sensor[1] == "ina219":
            values.extend(value for _, value in _ina219_values(sensor))
        else:
            values.append(sensor[3])

    # Newer values go last, and only when enabled, so existing columns keep their place.
    for key in ('ups_status', 'ups_bcharge', 'ups_timeleft',
                'nvidia_gpu_util', 'nvidia_gpu_mem', 'nvidia_gpu_freq', 'nvidia_gpu_power', 'nvidia_gpu_temp',
                'amd_gpu_util', 'amd_gpu_mem', 'amd_gpu_freq', 'amd_gpu_power', 'amd_gpu_temp',
                'display_state'):
        if key in monitored_values:
            values.append(monitored_values[key])
    if 'user_sessions' in monitored_values:
        sessions = monitored_values['user_sessions']
        values.append(None if sessions is None else len(sessions))
    values.extend((monitored_values.get('drive_temps') or {}).values())
    for metrics in (monitored_values.get('ssd_health') or {}).values():
        values.extend(metrics.values())
    values_str = ', '.join('' if v is None else str(v) for v in values)

    client = create_mqtt_client()
    if client is None:
        return

    try:
        client.publish(config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname, values_str, qos=config.qos, retain=config.retain)

        while len(client._out_messages) > 0:
            time.sleep(0.1)
            client.loop()
    finally:
        client.loop_stop()
        client.disconnect()


def parse_arguments():
    parser = argparse.ArgumentParser(
        prog='rpi-mqtt-monitor',
        description='Monitor CPU load, temperature, frequency, free space, etc., and publish the data to an MQTT server or Home Assistant API.'
    )
    parser.add_argument('-H', '--hass_api', action='store_true',  help='send readings via Home Assistant API (not via MQTT)', default=False)
    parser.add_argument('-d', '--display',  action='store_true',  help='display values on screen', default=False)
    parser.add_argument('-s', '--service',  action='store_true',  help='run script as a service, sleep interval is configurable in config.py', default=False)
    parser.add_argument('-v', '--version',  action='store_true',  help='display installed version and exit', default=False)
    parser.add_argument('-u', '--update',   action='store_true',  help='update script and config then exit', default=False)
    parser.add_argument('-w', '--hass_wake', action='store_true', help='display Home assistant wake on lan configuration', default=False)
    parser.add_argument('-c', '--config', action='store_true', help='open the interactive TUI configurator and exit', default=False)
    parser.add_argument('--uninstall', action='store_true', help='uninstall rpi-mqtt-monitor and remove all related files')
    args = parser.parse_args()

    if args.config:
        import configurator
        configurator.run(os.path.join(script_dir, 'config.py'),
                         os.path.join(script_dir, 'config.py.example'))
        exit()

    if args.update:
        version = update.check_git_version_remote(script_dir).strip()
        if not update.do_update(script_dir, version, True):
            print("Update failed.")
            sys.exit(1)

        sys.exit(0)

    if args.version:
        installed_version = config.version
        latest_versino = update.check_git_version_remote(script_dir).strip()
        print("Installed version: " + installed_version)
        print("Latest version: " + latest_versino)
        if installed_version != latest_versino:
            print("Update available")
        else:
            print("No update available")
        exit()

    if args.hass_wake:
        hass_config = """Add this to your Home Assistant switches.yaml file: 

  - platform: wake_on_lan
    mac: "{}"
    host: "{}"
    name: "{}-switch"
    turn_off:
      service: mqtt.publish
      data:
        topic: "{}/update/{}/command"
        payload: "shutdown"
    """.format(get_mac_address(), get_network_ip(), hostname, config.mqtt_discovery_prefix, hostname )
        print(hass_config)
        exit()

    return args


def _parse_intel_gpu_json(out):
    """Parse intel_gpu_top -J output into the most recent sample dict, or None."""
    out = (out or "").strip()
    if not out:
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        # -J streams concatenated objects / an unterminated array when interrupted.
        # Extract the LAST complete top-level {...} object (most recent sample).
        last, depth, start = None, 0, None
        for i, ch in enumerate(out):
            if ch == '{':
                if depth == 0:
                    start = i
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0 and start is not None:
                    last = out[start:i + 1]
        if last is None:
            return None
        try:
            data = json.loads(last)
        except json.JSONDecodeError:
            return None
    if isinstance(data, list):
        data = data[-1] if data else {}
    return data if isinstance(data, dict) else None


def get_intel_gpu_stats():
    """Return intel_gpu_top's latest JSON sample, or None on failure.
    Needs root: works under the systemd service; under cron `sudo -n` fails fast
    (non-interactive) so the cycle is not blocked waiting for a password.

    Fast path uses `-n 1` (print one sample and exit). Older intel-gpu-tools lack
    `-n`; for those, fall back to running without it, bounding the run with the
    `timeout` command (SIGINT, like Ctrl-C) and parsing the streamed sample."""
    # Fast path: modern intel_gpu_top prints one sample and exits immediately.
    try:
        out = subprocess.run(
            ["sudo", "-n", "intel_gpu_top", "-s", "0", "-n", "1", "-J"],
            capture_output=True, text=True, timeout=10).stdout
        data = _parse_intel_gpu_json(out)
        if data:
            return data
    except Exception:
        pass
    # Fallback for older versions without `-n`: run its loop and stop via `timeout`.
    try:
        out = subprocess.run(
            ["sudo", "-n", "timeout", "--signal=INT", "2",
             "intel_gpu_top", "-s", "500", "-J"],
            capture_output=True, text=True, timeout=10).stdout
        return _parse_intel_gpu_json(out)
    except Exception:
        return None


def _intel_gpu_engine_busy(gpu, prefix):
    """Max busy% across intel_gpu_top engines whose name starts with prefix
    ("Render" -> Render/3D, "Video" -> Video + VideoEnhance)."""
    engines = gpu.get("engines", {}) if isinstance(gpu, dict) else {}
    vals = [e.get("busy", 0) for name, e in engines.items()
            if name.startswith(prefix) and isinstance(e, dict)]
    if not vals:
        return None if config.use_availability else 0
    return round(max(vals), 1)


def _intel_gpu_value(gpu, path, ndigits, fallback_path=None):
    """Pull a nested numeric from the intel_gpu_top JSON (e.g. ["frequency","actual"]),
    optionally falling back to another path."""
    for p in (path, fallback_path):
        if not p:
            continue
        node = gpu
        ok = True
        for key in p:
            if isinstance(node, dict) and key in node:
                node = node[key]
            else:
                ok = False
                break
        if ok and isinstance(node, (int, float)):
            return round(node, ndigits)
    return None if config.use_availability else 0


def get_nvidia_gpu_stats():
    """Read NVIDIA GPU stats via pynvml (nvidia-ml-py). No root required.
    Returns a dict of metric->value, or None if pynvml/the driver is unavailable so the
    monitor degrades gracefully on non-NVIDIA hosts."""
    pynvml = None
    try:
        import pynvml
        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)

        def memory():
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            return round(mem.used / mem.total * 100, 1) if mem.total else 0

        readers = {
            "util": lambda: round(pynvml.nvmlDeviceGetUtilizationRates(handle).gpu, 1),
            "mem": memory,
            "freq": lambda: pynvml.nvmlDeviceGetClockInfo(handle, pynvml.NVML_CLOCK_SM),
            "power": lambda: round(pynvml.nvmlDeviceGetPowerUsage(handle) / 1000, 2),
            "temp": lambda: pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU),
        }
        stats = {}
        for metric, read in readers.items():
            try:
                stats[metric] = read()
            except Exception:  # many cards don't support every metric
                stats[metric] = None
        return stats
    except Exception:
        return None
    finally:
        try:
            if pynvml is not None:
                pynvml.nvmlShutdown()
        except Exception:
            pass


def _read_sysfs_num(path, scale=1, ndigits=0):
    """Read a single number from a sysfs file, apply scale, and round.
    Returns None on any failure so callers can fall back to availability handling."""
    try:
        with open(path) as f:
            value = float(f.read().strip()) * scale
        return round(value, ndigits) if ndigits else int(value)
    except Exception:
        return None


def _read_cpu_voltage_hwmon():
    """CPU core voltage (V) from hwmon Super-I/O sensors on non-Pi hardware.
    Scans /sys/class/hwmon/*/in*_input and picks the input whose *_label looks
    like a CPU core rail (Vcore / CPU). Returns None if none is exposed."""
    try:
        for hwmon in sorted(glob.glob('/sys/class/hwmon/hwmon*')):
            for inp in sorted(glob.glob(os.path.join(hwmon, 'in*_input'))):
                label_path = inp[:-len('_input')] + '_label'
                try:
                    with open(label_path) as f:
                        label = f.read().strip().lower()
                except Exception:
                    continue
                if 'vcore' in label or 'cpu' in label:
                    return _read_sysfs_num(inp, 1e-3, 3)  # mV -> V
    except Exception:
        pass
    return None


def _amd_gpu_device():
    """Return the /sys/class/drm/cardN/device path of the first amdgpu card, or None."""
    try:
        for card in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
            driver = os.path.join(card, "driver")
            if os.path.islink(driver) and os.path.basename(os.readlink(driver)) == "amdgpu":
                return card
    except Exception:
        pass
    return None


def get_amd_gpu_stats():
    """Read AMD GPU stats from sysfs (in-kernel amdgpu driver). No tools, no root.
    Returns a dict of metric->value, or None if no amdgpu card is present."""
    device = _amd_gpu_device()
    if not device:
        return None
    try:
        hwmons = glob.glob(os.path.join(device, "hwmon", "hwmon*"))
        hwmon = hwmons[0] if hwmons else None
        freq = _read_sysfs_num(os.path.join(hwmon, "freq1_input"), 1e-6, 0) if hwmon else None
        if freq is None:
            freq = _amd_pp_dpm_sclk(os.path.join(device, "pp_dpm_sclk"))
        return {
            "util": _read_sysfs_num(os.path.join(device, "gpu_busy_percent")),
            "mem": _read_sysfs_num(os.path.join(device, "mem_busy_percent")),
            "freq": freq,
            "power": _read_sysfs_num(os.path.join(hwmon, "power1_average"), 1e-6, 2) if hwmon else None,
            "temp": _read_sysfs_num(os.path.join(hwmon, "temp1_input"), 1e-3, 1) if hwmon else None,
        }
    except Exception:
        return None


def _amd_pp_dpm_sclk(path):
    """Parse the active core-clock (marked with '*') from pp_dpm_sclk, e.g. '1: 800Mhz *'.
    The leading 'N:' is the DPM index, so read the digits from the token carrying the unit."""
    try:
        with open(path) as f:
            for line in f:
                if "*" in line:
                    for token in line.split():
                        if "hz" in token.lower():
                            digits = "".join(c for c in token if c.isdigit())
                            if digits:
                                return int(digits)
    except Exception:
        pass
    return None


def extra_disks(quiet=False):
    """(slug, path, name) for each used_space_paths entry; invalid ones are skipped."""
    disks = []
    for entry in getattr(config, "used_space_paths", []) or []:
        if not isinstance(entry, dict) or not entry.get("path"):
            if not quiet:
                print("Error: ignoring used_space_paths entry without a 'path':", entry)
            continue
        disks.append((str(entry.get("name") or entry["path"]), entry["path"]))
    slugs = _unique_slugs([name for name, _ in disks])
    return [(slug, path, name) for slug, (name, path) in zip(slugs, disks)]


def _disk_label(slug):
    """Display name of a disk: from its slug, or as configured when it isn't ASCII."""
    for disk_slug, _, name in extra_disks(quiet=True):
        if disk_slug == slug and any(ord(c) > 127 for c in name):
            return name
    return slug.replace('_', ' ').title()


def collect_disk_details():
    """Free/total GiB for every monitored disk, keyed by sensor name:
    disk_free/disk_total for used_space_path, disk_free_<name>/disk_total_<name>
    for each used_space_paths entry."""
    disks = []
    if config.used_space:
        disks.append(("", config.used_space_path))
    for slug, path, _ in extra_disks():
        disks.append(("_" + slug, path))
    details = {}
    for suffix, path in disks:
        free, total = check_disk_size(path)
        details["disk_free" + suffix] = free
        details["disk_total" + suffix] = total
    return details


def collect_monitored_values():
    monitored_values = {}

    if config.cpu_load:
        monitored_values["cpu_load"] = check_cpu_load()
    if config.cpu_temp:
        monitored_values["cpu_temp"] = check_cpu_temp()
    if config.used_space:
        monitored_values["used_space"] = check_used_space(config.used_space_path)
    extra_space = {}
    for slug, path, _ in extra_disks():
        extra_space[slug] = check_used_space(path)
    if extra_space:
        monitored_values["used_space_paths"] = extra_space
    if getattr(config, "used_space_details", False):
        monitored_values["disk_details"] = collect_disk_details()
    if config.voltage:
        monitored_values["voltage"] = check_voltage()
    if config.sys_clock_speed:
        monitored_values["sys_clock_speed"] = check_sys_clock_speed()
    if config.swap:
        monitored_values["swap"] = check_swap()
    if config.memory:
        monitored_values["memory"] = check_memory()
    if config.uptime:
        monitored_values["uptime"] = check_uptime('timestamp')
    if config.uptime_seconds:
        monitored_values["uptime_seconds"] = check_uptime('')
    if config.wifi_signal:
        monitored_values["wifi_signal"] = check_wifi_signal('')
    if config.wifi_signal_dbm:
        monitored_values["wifi_signal_dbm"] = check_wifi_signal('dbm')
    if config.rpi5_fan_speed:
        monitored_values["rpi5_fan_speed"] = check_rpi5_fan_speed()
    if getattr(config, "local_ipv4", False):
        monitored_values["local_ipv4"] = get_network_ip()
    if getattr(config, "local_ipv6", False):
        monitored_values["local_ipv6"] = get_local_ipv6()
    if getattr(config, "external_ipv4", False):
        monitored_values["external_ipv4"] = get_external_ip(4)
    if getattr(config, "external_ipv6", False):
        monitored_values["external_ipv6"] = get_external_ip(6)
    if config.drive_temps:
        monitored_values["drive_temps"] = check_all_drive_temps()
    if getattr(config, "ssd_health", False):
        monitored_values["ssd_health"] = check_all_ssd_health()
    if config.rpi_power_status:
        monitored_values["rpi_power_status"] = check_rpi_power_status()
    if config.display_control:
        state = get_display_state()
        monitored_values["display_state"] = None if state is None else ("ON" if state else "OFF")
    if getattr(config, "user_sessions", False):
        monitored_values["user_sessions"] = get_user_sessions()
    if config.ext_sensors:
        monitored_values["ext_sensors"] = read_ext_sensors()
    if config.net_io:
        data_sent, data_received = get_network_data()
        monitored_values["data_sent"] = data_sent
        monitored_values["data_received"] = data_received
    if getattr(config, "iperf3_targets", None):
        monitored_values["iperf3"] = check_iperf3_throughput()
    if getattr(config, "ups_status", False) or \
       getattr(config, "ups_bcharge", False) or \
       getattr(config, "ups_timeleft", False):

        # On failure still publish None for each enabled sensor, so HA marks it
        # unavailable instead of keeping the last (possibly stale) value.
        ups = check_apcups() or {}
        for key in ("ups_status", "ups_bcharge", "ups_timeleft"):
            if getattr(config, key, False):
                monitored_values[key] = ups.get(key)
    if (getattr(config, "intel_gpu_render", False) or getattr(config, "intel_gpu_video", False)
            or getattr(config, "intel_gpu_freq", False) or getattr(config, "intel_gpu_power", False)):
        gpu = get_intel_gpu_stats() or {}
        if getattr(config, "intel_gpu_render", False):
            monitored_values["intel_gpu_render"] = _intel_gpu_engine_busy(gpu, "Render")
        if getattr(config, "intel_gpu_video", False):
            monitored_values["intel_gpu_video"] = _intel_gpu_engine_busy(gpu, "Video")
        if getattr(config, "intel_gpu_freq", False):
            monitored_values["intel_gpu_freq"] = _intel_gpu_value(gpu, ["frequency", "actual"], 0)
        if getattr(config, "intel_gpu_power", False):
            monitored_values["intel_gpu_power"] = _intel_gpu_value(gpu, ["power", "GPU"], 2, ["power", "Package"])
    nvidia_keys = ["util", "mem", "freq", "power", "temp"]
    if any(getattr(config, "nvidia_gpu_" + k, False) for k in nvidia_keys):
        gpu = get_nvidia_gpu_stats() or {}
        for k in nvidia_keys:
            if getattr(config, "nvidia_gpu_" + k, False):
                value = gpu.get(k)
                monitored_values["nvidia_gpu_" + k] = value if value is not None else (None if config.use_availability else 0)
    amd_keys = ["util", "mem", "freq", "power", "temp"]
    if any(getattr(config, "amd_gpu_" + k, False) for k in amd_keys):
        gpu = get_amd_gpu_stats() or {}
        for k in amd_keys:
            if getattr(config, "amd_gpu_" + k, False):
                value = gpu.get(k)
                monitored_values["amd_gpu_" + k] = value if value is not None else (None if config.use_availability else 0)

    return monitored_values


def get_network_data():
    net_io = psutil.net_io_counters()
    data_sent = net_io.bytes_sent / (1024 * 1024)  # Convert bytes to mebibytes
    data_received = net_io.bytes_recv / (1024 * 1024)  # Convert bytes to mebibytes
    return round(data_sent, 2), round(data_received, 2)


def run_cycle():
    """Collect all enabled values once and send them."""
    monitored_values = collect_monitored_values()

    if hasattr(config, 'random_delay'):
        time.sleep(config.random_delay)

    if args.display:
        print_measured_values(monitored_values)

    # write some output to a file
    if config.output_filename:
        # the only options are "a" for append or "w" for (over)write
        # check if one of this options is defined
        if config.output_mode not in ["a", "w"]:
            print("Error, output_type not known. Default w is set.")
            config.output_type = "w"
        try:
            # open the text file
            output_file = open(config.output_filename, config.output_mode)
            # read what should be written into the textfile
            # we need to define this is a function, otherwise the values are not updated and default values are taken
            output_content = config.get_content_outputfile()
            output_file.write(output_content)
            output_file.close()
        except Exception as e:
            print("Error writing to output file:", e)

    if args.hass_api:
        if config.hass_host != "your_hass_host" and config.hass_token != "your_hass_token":
            if not publish_to_hass_api(monitored_values) and not args.service:
                sys.exit(1)
        else:
            print("Error: Home Assistant API host or token not configured.")
            sys.exit(1) 
    else:
        if config.mqtt_host != "ip address or host":
            if hasattr(config, 'group_messages') and config.group_messages:
                bulk_publish_to_mqtt(monitored_values)
            else:
                publish_to_mqtt(monitored_values)
        else:
            pass


def gather_and_send_info():
    while not stop_event.is_set():
        refresh_event.clear()
        if system_sleeping.is_set():
            # Suspending: don't publish (it would flip status back to online).
            # resume_publishing() sets refresh_event once reconnected after resume.
            refresh_event.wait(1)
            continue
        try:
            run_cycle()
        except Exception:
            if not args.service:
                raise
            log_exception("monitoring cycle failed, retrying at the next interval")
        if not args.service:
            break
        # Break the sleep into 1-second intervals and check stop_event after each interval
        # refresh_event cuts the wait short, e.g. to send fresh values after resume.
        for _ in range(config.service_sleep_time):
            if stop_event.is_set() or refresh_event.is_set():
                break
            time.sleep(1)


def update_status():
    while not stop_event.is_set():
        status = None
        try:
            git_update = check_git_update(script_dir)
            # only run `sudo apt update` when the feature is enabled; otherwise it
            # fires every update_check_interval and can trigger sudo mail to root
            apt_updates = get_apt_updates() if config.apt_updates else None
            status = (git_update, apt_updates)
            update_refresh_event.clear()
            publish_update_status_to_mqtt(*status)
        except Exception:
            log_exception("update check failed, retrying at the next interval")
        # Wait for the next check; resend the last result when Home Assistant restarts.
        next_check = time.monotonic() + config.update_check_interval
        while not stop_event.is_set():
            remaining = next_check - time.monotonic()
            if remaining <= 0:
                break
            if update_refresh_event.wait(min(remaining, 1)):
                update_refresh_event.clear()
                if status is None:
                    continue
                try:
                    publish_update_status_to_mqtt(*status)
                except Exception:
                    log_exception("could not resend the update status")


def uninstall_script():
    """Call the remote_install.sh script to uninstall the application."""
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../remote_install.sh")
    
    if not os.path.exists(script_path):
        print("Error: remote_install.sh script not found.")
        return

    try:
        # Run the uninstall command
        subprocess.run(["bash", script_path, "uninstall"], check=True)
        print("Uninstallation process completed.")
    except subprocess.CalledProcessError as e:
        print(f"Error during uninstallation: {e}")
    except Exception as e:
        print(f"Unexpected error: {e}")


_ddcutil_display_cache = None


def _ddcutil_displays():
    """Return the DDC display indexes reported by `ddcutil detect`, cached after
    the first call because detection is slow (~1-2s). Falls back to [1]."""
    global _ddcutil_display_cache
    if _ddcutil_display_cache is not None:
        return _ddcutil_display_cache
    displays = []
    try:
        out = subprocess.run(["ddcutil", "detect", "--brief"],
                             capture_output=True, text=True, timeout=30).stdout
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("Display "):
                try:
                    displays.append(int(line.split()[1]))
                except (IndexError, ValueError):
                    pass
    except Exception as e:
        print("ddcutil detect failed:", e)
    _ddcutil_display_cache = displays or [1]
    return _ddcutil_display_cache


def _wayland_env():
    """Environment for talking to the user's Wayland session (wlr-randr)."""
    env = os.environ.copy()
    env.setdefault("WAYLAND_DISPLAY", "wayland-0")
    if "XDG_RUNTIME_DIR" not in env:
        # When the service runs as root, getuid() is 0 -> /run/user/0, which is not
        # the graphical session. Resolve os_user's uid so we point at /run/user/<uid>.
        uid = os.getuid()
        if uid == 0 and getattr(config, "os_user", ""):
            try:
                import pwd
                uid = pwd.getpwnam(config.os_user).pw_uid
            except Exception:
                pass
        env["XDG_RUNTIME_DIR"] = "/run/user/{}".format(uid)
    return env


def _use_xset():
    session = os.environ.get("XDG_SESSION_TYPE", "")
    return session == "x11" or (session != "wayland" and os.environ.get("DISPLAY") and shutil.which("xset"))


def _parse_display_state(text):
    """Map a custom command's output to True (on) / False (off) / None (unknown)."""
    word = (text or "").strip().lower()
    if word in ("on", "1", "true", "yes"):
        return True
    if word in ("off", "0", "false", "no", "standby", "suspend"):
        return False
    return None


def _parse_xset_q(out):
    """Parse `xset q`: 'Monitor is On' -> True; Off/Standby/Suspend -> False.
    With DPMS disabled X never blanks the monitor, so report it as on."""
    m = re.search(r"Monitor is (?:in )?(\w+)", out or "")
    if m:
        return m.group(1).lower() == "on"
    if "DPMS is Disabled" in (out or ""):
        return True
    return None


def get_display_state():
    """Return True if any attached display is on, False if all are off, None if
    it can't be determined. Uses the same backend order as set_display_power()."""
    def run(cmd, timeout=15, **kw):
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw).stdout

    try:
        # 1. Explicit user override
        override = getattr(config, "display_state_command", "")
        if override:
            return _parse_display_state(run(override, shell=True))

        # 2a. X11 -> xset q (DPMS "Monitor is On/Off")
        if _use_xset():
            if os.getuid() == 0 and getattr(config, "os_user", ""):
                out = run(["su", "-l", config.os_user, "-c", "xset -display :0 q"])
            else:
                out = run(["xset", "-display", os.environ.get("DISPLAY", ":0"), "q"])
            return _parse_xset_q(out)

        # 2b. wlroots Wayland -> wlr-randr "Enabled: yes/no" per output
        if shutil.which("wlr-randr"):
            enabled = re.findall(r"^\s+Enabled:\s*(yes|no)", run(["wlr-randr"], env=_wayland_env()), re.M)
            return ("yes" in enabled) if enabled else None

        # 2c. Raspberry Pi -> vcgencmd display_power ("display_power=1")
        if shutil.which("vcgencmd"):
            m = re.search(r"display_power=(\d)", run(["vcgencmd", "display_power"]))
            return (m.group(1) == "1") if m else None

        # 2d. ddcutil DDC/CI -> VCP d6 power mode, terse output "VCP D6 SNC x01" (x01 = on)
        if shutil.which("ddcutil"):
            states = []
            for disp in _ddcutil_displays():
                m = re.search(r"VCP D6 SNC x([0-9a-fA-F]+)",
                              run(["ddcutil", "--display", str(disp), "getvcp", "d6", "--terse"], timeout=30))
                if m:
                    states.append(int(m.group(1), 16) == 1)
            if states:
                return any(states)
    except Exception as e:
        print("display state: query failed:", e)
        return None

    # 3. Generic KMS fallback: connector DPMS state in sysfs
    states = []
    for conn in glob.glob("/sys/class/drm/card*-*"):
        try:
            with open(os.path.join(conn, "status")) as f:
                if f.read().strip() != "connected":
                    continue
            with open(os.path.join(conn, "dpms")) as f:
                states.append(f.read().strip().lower() == "on")
        except OSError:
            pass
    return any(states) if states else None


def set_display_power(turn_on):
    """Turn attached display(s) on/off across X11, wlroots-Wayland, Raspberry Pi
    and GNOME/generic Wayland (DDC/CI). Logs which backend ran."""
    state = "on" if turn_on else "off"

    # 1. Explicit user override always wins (empty string = auto-detect)
    override = getattr(config, "display_{}_command".format(state), "")
    if override:
        rc = os.system(override)
        print("display {}: custom command rc={}".format(state, rc))
        return

    # 2a. X11 -> legacy xset DPMS (keep su -l for service-as-root setups)
    if _use_xset():
        os.system('su -l {} -c "xset -display :0 dpms force {}"'.format(config.os_user, state))
        print("display {}: xset/DPMS (X11)".format(state))
        return

    # 2b. wlroots Wayland (Pi labwc/wayfire, sway) -> wlr-randr per connected output
    if shutil.which("wlr-randr"):
        env = _wayland_env()
        try:
            listing = subprocess.run(["wlr-randr"], capture_output=True, text=True,
                                     env=env, timeout=15).stdout
            outputs = [ln.split()[0] for ln in listing.splitlines()
                       if ln and not ln[0].isspace()]
            for out in outputs:
                subprocess.run(["wlr-randr", "--output", out,
                                "--on" if turn_on else "--off"], env=env, timeout=15)
            print("display {}: wlr-randr ({} output(s))".format(state, len(outputs)))
        except Exception as e:
            print("display {}: wlr-randr failed: {}".format(state, e))
        return

    # 2c. Raspberry Pi -> vcgencmd
    if shutil.which("vcgencmd"):
        os.system("vcgencmd display_power {}".format(1 if turn_on else 0))
        print("display {}: vcgencmd".format(state))
        return

    # 2d. GNOME / generic Wayland -> ddcutil DDC/CI (d6 = power mode: 01 on,
    #     04 off -- DPM Off keeps the DDC bus alive so we can power back on;
    #     05/hard-off can leave the monitor unreachable until a physical button press)
    if shutil.which("ddcutil"):
        val = "01" if turn_on else "04"
        for disp in _ddcutil_displays():
            os.system("ddcutil --display {} setvcp d6 {}".format(disp, val))
        print("display {}: ddcutil DDC/CI".format(state))
        return

    print("display {}: no supported backend (install ddcutil or set "
          "display_{}_command in config.py)".format(state, state))


def run_custom_script(script_path):
    def _run():
        try:
            timeout = getattr(config, 'custom_script_timeout', 300)
            result = subprocess.run([script_path], capture_output=True,
                                    text=True, timeout=timeout)
            print("Custom script {} finished rc={}".format(script_path, result.returncode))
            if result.returncode != 0 and result.stderr:
                print("stderr: " + result.stderr.strip())
        except Exception as e:
            print("Error running custom script {}: {}".format(script_path, e))
    threading.Thread(target=_run, daemon=True).start()


def on_message(client, userdata, msg):
    # paho re-raises callback exceptions, which ends its network thread: no more
    # commands until a restart, while the service still looks active.
    try:
        handle_message(client, msg)
    except Exception:
        log_exception("could not handle the message on {}".format(msg.topic))


def handle_message(client, msg):
    if msg.topic == hass_status_topic():
        on_hass_status(msg)
        return
    command = msg.payload.decode(errors="replace")
    print("Received message: ", command)

    # Map each command to the config flag that must be enabled for it to run,
    # so a stray or retained payload can't trigger a control the user disabled.
    command_gates = {
        "install": "update",
        "restart": "restart_button",
        "shutdown": "shutdown_button",
        "suspend": "suspend_button",
        "hibernate": "hibernate_button",
        "display_on": "display_control",
        "display_off": "display_control",
        "lock_sessions": "session_control",
        "logout_remote_sessions": "session_control",
        "logout_all_sessions": "session_control",
        "lock_session": "session_control",
        "logout_session": "session_control",
    }
    # Per-session commands carry the session id after a colon (lock_session:<id>).
    gate_key = command.split(":", 1)[0]
    if gate_key in command_gates and not getattr(config, command_gates[gate_key], False):
        print("Ignored '{}': {} is disabled in config.".format(command, command_gates[gate_key]))
        return

    if command == "install":
        def update_and_exit():
            version = update.check_git_version_remote(script_dir).strip()
            publish_update_progress(client, True, version, 0)

            def report(pct):
                publish_update_progress(client, True, version, pct)

            success = update.do_update(script_dir, version, git_update=True,
                                       config_update=True, progress_cb=report)
            if not success:
                print("Update failed; keeping service running on current version.")
                publish_update_progress(client, False, version, None)
                return
            publish_update_progress(client, True, version, 100)
            print("Update completed. Stopping MQTT client loop...")
            client.loop_stop()  # Stop the MQTT client loop
            print("Setting exit flag...")
            stop_event.set()  # Signal the threads to stop
            if thread1 is not None:
                thread1.join()  # Wait for thread1 to finish
            if thread2 is not None:
                thread2.join()  # Wait for thread2 to finish
            os._exit(0)  # Exit the script immediately

        update_thread = threading.Thread(target=update_and_exit)
        update_thread.start()
    elif command in ("restart", "shutdown"):
        # systemctl reboot/poweroff honor logind "block" inhibitors (GNOME always holds
        # a session shutdown lock on Ubuntu Desktop), so plain `reboot`/`shutdown` are
        # silently refused with "Operation denied due to active block inhibitor".
        # -i / --ignore-inhibitors bypasses them; root is allowed to do this.
        action = "reboot" if command == "restart" else "poweroff"
        print("Restarting the system..." if command == "restart" else "Shutting down the system...")
        result = subprocess.run(["sudo", "systemctl", action, "-i"],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print("System {} failed (rc={}): {}".format(
                action, result.returncode, result.stderr.strip()))
    elif command in ("suspend", "hibernate"):
        # Same as restart/shutdown: -i skips logind "block" inhibitors (the desktop's
        # session lock would otherwise refuse it). "delay" inhibitors, like the one
        # sleep_state holds to publish "sleeping", are still honored.
        print("Suspending the system..." if command == "suspend" else "Hibernating the system...")
        result = subprocess.run(["sudo", "systemctl", command, "-i"],
                                capture_output=True, text=True)
        if result.returncode != 0:
            print("System {} failed (rc={}): {}".format(
                command, result.returncode, result.stderr.strip()))
    elif command in ("display_off", "display_on"):
        turn_on = command == "display_on"
        print("Turn on display" if turn_on else "Turn off display")
        set_display_power(turn_on)
        # Report the new state now instead of waiting for the next cycle.
        # Give the monitor a moment to change power mode before reading it back.
        def report_display_state():
            time.sleep(2)
            state = get_display_state()
            publish_display_state(client, None if state is None else ("ON" if state else "OFF"))
        threading.Thread(target=report_display_state, daemon=True).start()
    elif gate_key in ("lock_sessions", "logout_remote_sessions", "logout_all_sessions",
                      "lock_session", "logout_session"):
        def control_and_report():
            control_user_sessions(command)
            if getattr(config, "user_sessions", False):
                # Report the new session list now instead of waiting for the next cycle.
                time.sleep(2)
                publish_user_sessions(client, get_user_sessions())
        threading.Thread(target=control_and_report, daemon=True).start()
    else:
        scripts = {entry[2]: entry[0] for entry in (getattr(config, 'custom_scripts', None) or [])}
        if command in scripts:
            print("Running custom script for payload: " + command)
            run_custom_script(scripts[command])

def service_topics():
    """(command_topic, status_topic, sleep_state_topic) for the service client."""
    base = config.mqtt_uns_structure + config.mqtt_topic_prefix + "/" + hostname
    command_topic = config.mqtt_discovery_prefix + "/update/" + hostname + "/command"
    return command_topic, base + "/status", base + "/sleep_state"


def status_retain():
    """The status topic doubles as availability topic in service mode, so it must be
    retained there: Home Assistant needs its value whenever it (re)adds an entity."""
    return True if service_mode else config.retain


def hass_status_topic():
    """Topic of Home Assistant's birth message, or "" when there is nothing to resend."""
    if not config.discovery_messages or getattr(config, "group_messages", False):
        return ""
    return getattr(config, "hass_status_topic", "homeassistant/status")


def request_republish():
    """Make both publishing threads resend their discovery messages and states."""
    refresh_event.set()
    update_refresh_event.set()


def on_hass_status(msg):
    """Home Assistant (re)started: it needs the discovery messages again."""
    # A retained birth message only says HA started at some point in the past.
    if msg.retain or msg.payload.decode(errors="replace").strip() != "online":
        return
    print("Home Assistant started, resending discovery messages")
    # Random delay, so many hosts don't all flood the broker at the same moment.
    timer = threading.Timer(random.uniform(1, 5), request_republish)
    timer.daemon = True
    timer.start()


def start_service_client():
    """Create, connect and start the long-lived MQTT client used by --service
    (listens for commands, owns the status last will)."""
    command_topic, status_topic, sleep_topic = service_topics()

    def on_service_connect(client, userdata, flags, rc):
        # Re-subscribe on every (re)connect: paho does not restore
        # subscriptions automatically after an auto-reconnect, so without
        # this the command buttons silently stop working after a broker
        # restart or network blip.
        if rc != 0:
            print("Error: Unable to connect to MQTT broker, return code:", rc)
            return
        client.subscribe(command_topic)
        if hass_status_topic():
            client.subscribe(hass_status_topic())
        client.publish(status_topic, "1", qos=config.qos, retain=status_retain())
        if getattr(config, 'sleep_state', False):
            client.publish(sleep_topic, "awake", qos=1, retain=True)
            if system_sleeping.is_set():
                print("Sleep state: reconnected after resume, published 'awake'")
                resume_publishing()
        print("Listening to topic : " + command_topic)

    client = paho.Client(transport=mqtt_transport())
    client.username_pw_set(config.mqtt_user, config.mqtt_password)
    configure_mqtt_connection(client)
    client.on_message = on_message
    client.on_connect = on_service_connect
    if getattr(config, 'sleep_state', False):
        # Reconnect quickly once the network comes back after resume.
        client.reconnect_delay_set(min_delay=1, max_delay=30)
    # set will_set to send a message when the client disconnects
    client.will_set(status_topic, "0", qos=config.qos, retain=status_retain())
    # connect_async + loop_start so the service keeps retrying if the
    # broker is not yet reachable at boot (covered by systemd Restart too).
    client.connect_async(config.mqtt_host, int(config.mqtt_port))
    client.loop_start()
    return client


def resume_publishing():
    """Leave the post-suspend state and trigger an immediate sensor refresh."""
    if system_sleeping.is_set():
        system_sleeping.clear()
        refresh_event.set()


def on_system_sleep():
    """Called (with logind's delay lock held) just before suspend/hibernate."""
    system_sleeping.set()
    _, status_topic, sleep_topic = service_topics()
    old = client
    if old.is_connected():
        infos = [old.publish(sleep_topic, "sleeping", qos=1, retain=True),
                 old.publish(status_topic, "0", qos=1, retain=status_retain())]
        deadline = time.monotonic() + 3
        for info in infos:
            try:
                info.wait_for_publish(timeout=max(0.1, deadline - time.monotonic()))
            except (RuntimeError, ValueError):
                pass
        if all(info.is_published() for info in infos):
            print("Sleep state: published 'sleeping'")
        else:
            print("Sleep state: broker did not confirm 'sleeping' (network already down?)")
    else:
        print("Sleep state: MQTT not connected, could not publish 'sleeping'")
    # Clean disconnect: no dead session left on the broker while we sleep, and
    # this client will not auto-reconnect. A fresh client is created on wake so
    # that any unconfirmed 'sleeping' message is never resent after 'awake'.
    old.disconnect()


def on_system_wake():
    """Called after resume: reconnect with a fresh client, which publishes
    'awake' and triggers a sensor refresh once connected."""
    global client
    old = client
    client = start_service_client()
    # Reap the old client's network thread in the background (it exits on its own
    # after the disconnect; never block the D-Bus thread on it).
    threading.Thread(target=old.loop_stop, daemon=True).start()
    # Fallback: resume normal publishing even if MQTT stays unreachable.
    fallback = threading.Timer(60, resume_publishing)
    fallback.daemon = True
    fallback.start()


def wait_for_threads(threads):
    """Block while the worker threads run. Exit with an error if one of them died, so
    systemd (Restart=always) restarts the service instead of leaving it idle."""
    while True:
        time.sleep(1)
        died = not all(thread.is_alive() for thread in threads)
        # stop_event: the threads end on purpose after an update, update_and_exit() exits
        if died and not stop_event.is_set():
            print("Error: a worker thread has stopped, exiting so the service is restarted.",
                  file=sys.stderr, flush=True)
            sys.exit(1)


thread1 = None
thread2 = None
client = None
stop_event = threading.Event()
# Set while the system is suspending/suspended (sleep_state feature).
system_sleeping = threading.Event()
# Set to make gather_and_send_info() publish now instead of waiting.
refresh_event = threading.Event()
# Same for update_status(), which publishes the update entity.
update_refresh_event = threading.Event()
# True when running as a service (--service) over MQTT.
service_mode = False
script_dir = os.path.dirname(os.path.realpath(__file__))
# get device host name - used in mqtt topic
# and adhere to the allowed character set
if hasattr(config, 'ha_device_name') and config.ha_device_name:
    hostname = re.sub(r'[^a-zA-Z0-9_-]', '_', config.ha_device_name)
else:
    hostname = re.sub(r'[^a-zA-Z0-9_-]', '_', socket.gethostname())

if __name__ == '__main__':
    args = parse_arguments();

    if args.uninstall:
        uninstall_script()
        sys.exit(0)

    if args.service:
        if not args.hass_api:
            service_mode = True
            client = start_service_client()

            if getattr(config, 'sleep_state', False):
                import sleep_monitor
                monitor = sleep_monitor.SleepMonitor(on_system_sleep, on_system_wake, stop_event)
                thread3 = threading.Thread(target=monitor.run, daemon=True)
                thread3.start()
        elif getattr(config, 'sleep_state', False):
            print("Sleep state: only supported with MQTT, not the Home Assistant API; ignoring.")

        if not args.hass_api:
            start_rfid_scanners()

        thread1 = threading.Thread(target=gather_and_send_info)
        thread1.daemon = True  # Set thread1 as a daemon thread
        thread1.start()

        if not args.hass_api:
            # update_status() publishes all three, each one only if it is enabled
            if config.update or getattr(config, 'git_update', False) or getattr(config, 'apt_updates', False):
                thread2 = threading.Thread(target=update_status)
                thread2.daemon = True  # Set thread2 as a daemon thread
                thread2.start()

        try:
            wait_for_threads([thread for thread in (thread1, thread2) if thread is not None])
        except KeyboardInterrupt:
            print(" Ctrl+C pressed. Setting exit flag...")
            if not args.hass_api:
                client.loop_stop()
            stop_event.set()  # Signal the threads to stop
            sys.exit(0)  # Exit the script
    else:
        gather_and_send_info()
