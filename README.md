# <img src="./images/logo_small.png" alt="" height="40" align="left" hspace="10" /> Raspberry Pi MQTT Monitor

[![GitHub release (latest by date)](https://img.shields.io/github/v/release/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/releases)
[![License](https://img.shields.io/github/license/hjelev/rpi-mqtt-monitor)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/stargazers)
[![GitHub issues](https://img.shields.io/github/issues/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/issues)
[![GitHub closed issues](https://img.shields.io/github/issues-closed/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/issues?q=is%3Aissue+is%3Aclosed)

The easiest way to monitor your Raspberry Pi or Linux system health in [Home Assistant](https://www.home-assistant.io/) — up and running in minutes with zero manual HA configuration.

<p align="center">
  <img src="./images/hass-view.png" alt="A monitored machine in Home Assistant: device info, control buttons and sensors" />
</p>

**[Documentation](https://masoko.net/rpi-mqtt-monitor/)** · **[Changelog](CHANGELOG.md)** · **[Issues](https://github.com/hjelev/rpi-mqtt-monitor/issues)**

## Table of Contents

- [Installation](#installation)
- [Features](#features)
- [What Gets Monitored](#what-gets-monitored)
- [MQTT or Home Assistant API](#mqtt-or-home-assistant-api)
- [Configuration](#configuration)
- [Home Assistant Integration](#home-assistant-integration)
- [External Sensors](#external-sensors)
- [CLI Reference](#cli-reference)
- [Updating](#updating)
- [Uninstallation](#uninstallation)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)

## Installation

### Requirements

- Raspberry Pi OS, Debian, Ubuntu or another Debian-based system (the installer uses `apt`)
- Python 3.7 or newer and a user with `sudo` rights
- One of:
  - an MQTT broker, such as Mosquitto, connected to Home Assistant's MQTT integration (recommended)
  - a Home Assistant URL and a long-lived access token — see [MQTT or Home Assistant API](#mqtt-or-home-assistant-api)

### Automated

```bash
bash <(curl -s https://raw.githubusercontent.com/hjelev/rpi-mqtt-monitor/master/remote_install.sh)
```

The installer will:
- Install missing dependencies (`git`, `python3`, `pip`, `paho-mqtt`, `requests`, `psutil`, `jeepney`)
- Create a Python virtual environment (`rpi_mon_env`)
- Ask for your MQTT or Home Assistant API settings and save them in `src/config.py`
- Offer optional sensors for the hardware it finds, such as GPUs and SSDs
- Set up a systemd service or cron job

[Watch a recording of the installation](https://asciinema.org/a/726rhsITLusB88xL4VGPdU2sJ).

> **Service or cron?** Choose the **service**: the buttons in Home Assistant, the sleep state sensor and the update notifications need it. The installer runs the service as **root**, which restart, shutdown and some sensors rely on.

### Manual

On other distributions, or to see each step, follow the [manual installation guide](https://masoko.net/rpi-mqtt-monitor/installation.html#manual).

## Features

- **Zero-config Home Assistant setup** — MQTT discovery messages create devices and sensors automatically
- **Remote control** — restart, shutdown, and update your device from Home Assistant
- **Custom scripts** — run your own scripts/programs on the host from Home Assistant buttons
- **Sleep / wake state** — instant `awake` / `sleeping` sensor on suspend and resume (systemd hosts)
- **Flexible delivery** — publish over MQTT or directly via the Home Assistant REST API
- **Run as a service or cron job** — auto-configured by the installer
- **External sensor support** — DS18B20 (temperature), SHT21 (temperature + humidity), INA219 (UPS current / voltage / battery) and MFRC522 / RC522 RFID readers
- **Sensor availability** — sensors are marked unavailable in HA when readings fail
- **Multi-language** — English, German, French, and Bulgarian
- **Easy updates** — run `rpi-mqtt-monitor --update` or trigger from the Home Assistant UI

## What Gets Monitored

Turn each metric on or off in `src/config.py` or with `rpi-mqtt-monitor --config`. Metrics in **bold** are on by default.

| Group | Metric | Config key |
|---|---|---|
| **System** | **CPU load** | `cpu_load` |
| | **CPU temperature** | `cpu_temp` |
| | CPU clock speed | `sys_clock_speed` |
| | CPU voltage | `voltage` |
| | **Memory usage** | `memory` |
| | Swap usage | `swap` |
| | **Uptime** (timestamp) | `uptime` |
| | Uptime (seconds) | `uptime_seconds` |
| | Logged-in users | `user_sessions` |
| **Storage** | **Used disk space** | `used_space` |
| | Used disk space on extra paths/drives | `used_space_paths` |
| | Free space and total size (GiB) of each monitored disk | `used_space_details` |
| | HDD/SSD temperature | `drive_temps` |
| | SSD health: SMART status, wear, power-on hours, data written | `ssd_health` |
| **Network** | **Data sent/received** | `net_io` |
| | WiFi signal quality (%) / strength (dBm) | `wifi_signal` / `wifi_signal_dbm` |
| | Local IPv4 / IPv6 address | `local_ipv4` / `local_ipv6` |
| | External IPv4 / IPv6 address | `external_ipv4` / `external_ipv6` |
| | LAN throughput to other hosts (iperf3, Mbit/s) | `iperf3_targets` |
| **Power** | APC UPS status, battery charge (%), runtime left (min) — needs `apcupsd` | `ups_status` / `ups_bcharge` / `ups_timeleft` |
| **Raspberry Pi** | RPi 5 fan speed | `rpi5_fan_speed` |
| | Power/throttle status | `rpi_power_status` |
| **Updates** | **Script update available** | `git_update` |
| | APT updates available | `apt_updates` |
| **External** | [External sensors](#external-sensors) | `ext_sensors` |

<details>
<summary><b>GPU metrics</b> (Intel, NVIDIA and AMD)</summary>

The installer autodetects your GPU vendor and offers to enable the matching sensors.

| Metric | Intel | NVIDIA | AMD |
|---|---|---|---|
| Utilization (%) | `intel_gpu_render`, `intel_gpu_video` | `nvidia_gpu_util` | `amd_gpu_util` |
| Memory (%) | — | `nvidia_gpu_mem` | `amd_gpu_mem` |
| Frequency (MHz) | `intel_gpu_freq` | `nvidia_gpu_freq` | `amd_gpu_freq` |
| Power (W) | `intel_gpu_power` | `nvidia_gpu_power` | `amd_gpu_power` |
| Temperature (°C) | — | `nvidia_gpu_temp` | `amd_gpu_temp` |
| Needs | `intel-gpu-tools` and root | `nvidia-ml-py` and the NVIDIA driver | in-kernel `amdgpu` driver |

</details>

<details>
<summary><b>Notes on SSD health, CPU temperature and CPU voltage</b></summary>

- **SSD health** needs `smartmontools` and root. The installer can set up both, for the service and for cron. Wear and data written are best-effort on SATA drives, because they vary by manufacturer.
- **CPU temperature** uses the first available sensor if the one in `cpu_thermal_zone` isn't found. To pick another, run `rpi-mqtt-monitor --config` and select `cpu_thermal_zone`.
- **CPU voltage** comes from `vcgencmd` on a Raspberry Pi and from `lm-sensors` elsewhere. Many x86 mini-PCs have no voltage sensor, so no value is reported there.

More detail: [What Gets Monitored](https://masoko.net/rpi-mqtt-monitor/monitoring.html#notes).

</details>

## MQTT or Home Assistant API

Use MQTT if you can. API mode is for setups without a broker and only sends readings.

| | MQTT | Home Assistant API |
|---|---|---|
| Needs | An MQTT broker | A Home Assistant URL and long-lived token |
| Sensors created automatically | Yes | Yes |
| Grouped under one device | Yes | No |
| After a Home Assistant restart | Sensors return within seconds (service) or at the next run (cron) | Sensors return with the next reading |
| When the monitored machine goes offline | Sensors become unavailable (service) or expire (cron) | Last values stay |
| Buttons: restart, shutdown, display, sessions, custom scripts | Yes, with the service | No |
| Sleep state, RFID tag scans, script and APT update sensors | Yes, with the service | No |

## Configuration

All options live in `src/config.py`. Edit the file, or run `rpi-mqtt-monitor --config` for a terminal UI that explains each setting and shows its default. If you run the service, restart it to apply changes: `sudo systemctl restart rpi-mqtt-monitor`.

<p align="center">
  <img src="./images/configurator.png" alt="Interactive TUI configurator" />
</p>

Use **↑/↓** to move, **Enter** to edit, **Esc** to cancel an edit, **s** to save and **q** to quit. Comments and formatting in `config.py` are kept. Lists and the output function are read-only here; edit them in the file.

### Key settings

| Setting | Description |
|---|---|
| **Connection** | |
| `mqtt_host` / `mqtt_port` | MQTT broker address and port (default `1883`, `8883` for TLS) |
| `mqtt_user` / `mqtt_password` | MQTT credentials |
| `mqtt_tls` | Enable TLS/SSL for the MQTT connection |
| `mqtt_tls_ca_certs` / `mqtt_tls_insecure` | Optional CA file for a self-signed broker cert, or skip cert verification |
| `mqtt_websockets` / `mqtt_websocket_path` | Connect over MQTT-over-WebSockets (ports ~9001/8084) and its URL path |
| `hass_host` / `hass_token` | Home Assistant API URL and long-lived token |
| **Messages** | |
| `mqtt_discovery_prefix` | HA discovery prefix (default `homeassistant`) |
| `mqtt_topic_prefix` | Topic prefix (default `rpi-MQTT-monitor`) |
| `mqtt_uns_structure` | Optional UNS prefix prepended to all topics |
| `discovery_messages` | Publish HA auto-discovery config messages |
| `hass_status_topic` | Topic of HA's birth message (default `homeassistant/status`). The service resends discovery messages when HA restarts; `""` disables this |
| `group_messages` | Send all values as a single CSV message (disables discovery) |
| `retain` / `qos` | MQTT retain flag and QoS level (`0`, `1`, or `2`) |
| `language` | Language of the sensor names: `en`, `de`, `fr`, `bg` |
| `ha_device_name` | Override hostname as the HA device name |
| **Timing and availability** | |
| `service_sleep_time` | Seconds between readings when running as a service (default `120`) |
| `expire_after_time` | Seconds without a new reading before HA marks a sensor unavailable (default 3 × `service_sleep_time`) |
| `update_check_interval` | Seconds between update checks (default `3600`) |
| `random_delay` | Optional delay in seconds before each publish, to spread the load when many hosts run at the same time |
| `use_availability` | Mark sensors unavailable in HA on read failure |
| **Sensors** | |
| `used_space_path` | Main disk path to monitor (default `/`) |
| `cpu_thermal_zone` | Sensor used for the CPU temperature |
| `iperf3_targets` | Hosts to measure [LAN throughput](#lan-throughput-iperf3) to |
| `iperf3_interval` / `iperf3_duration` | Seconds between iperf3 tests (default `3600`) and length of each test (default `5`) |
| `user_sessions` | Add a [Logged-in Users](#logged-in-users-and-session-control) sensor |
| `sleep_state` | Publish an `awake` / `sleeping` [sensor](#sleep--wake-state) on suspend/resume |
| **Controls** (service + MQTT) | |
| `restart_button` / `shutdown_button` | Add restart / shutdown buttons to HA |
| `suspend_button` / `hibernate_button` | Add [suspend / hibernate](#suspend-hibernate-and-wake-on-lan) buttons to HA |
| `session_control` | Add lock / log out [session buttons](#logged-in-users-and-session-control) to HA |
| `display_control` | Add [display on/off](#display-control) buttons and a display state sensor to HA |
| `update` | Allow updating the script from HA |
| `custom_scripts` / `custom_script_timeout` | Add buttons that run [your own scripts](#custom-scripts), and the most seconds one may run (default `300`) |
| **File output** | |
| `output_filename` / `output_mode` | Also write values to a local file, overwriting (`w`) or appending (`a`). `get_content_outputfile()` in `config.py` sets the content |

Every setting is explained in [`src/config.py.example`](src/config.py.example).

### Custom scripts

Each entry adds a button to Home Assistant that runs a program on the monitored machine:

```python
custom_scripts = [
    # path, icon, unique id
    ["/home/pi/scripts/backup.sh", "mdi:backup-restore", "run_backup"],
]
```

This one adds a **Run Backup** button. The file must be executable and start with a shebang such as `#!/bin/bash`. It is run directly, without a shell, as the user the service runs as (**root** by default), so make sure other users can't edit it.

### Display control

Set `display_control = True` to add **Monitor On** / **Monitor Off** buttons and a **Display** sensor that shows whether the screen is on. It works on X11, wlroots Wayland and the Raspberry Pi. GNOME and other Wayland desktops use `ddcutil`, which the installer can set up.

See [display control](https://masoko.net/rpi-mqtt-monitor/configuration.html#display-control) for the backends, the manual `ddcutil` setup and custom commands.

### LAN throughput (iperf3)

Measure network speed from the monitored machine to other hosts, by default once an hour. Each target needs an [iperf3](https://iperf.fr/) server (`iperf3 -s`):

```python
iperf3_targets = [
    {'name': 'HA', 'host': '192.168.1.10'},
]
```

See [LAN throughput](https://masoko.net/rpi-mqtt-monitor/configuration.html#iperf3) for the test direction, ports and intervals.

## Home Assistant Integration

With MQTT and `discovery_messages = True` (the default), a device with all readings and controls appears in Home Assistant automatically — no `configuration.yaml` edits required. Just add it to a dashboard:

<p align="center">
  <img src="./images/hass-dashboard.png" alt="Home Assistant dashboard" />
</p>

### Home Assistant API

1. Open your Home Assistant user profile, find **Long-Lived Access Tokens**, and create a token for this monitor. Copy it when it is shown.
2. Set these values in `src/config.py`:

   ```python
   hass_host = "http://homeassistant.local:8123"
   hass_token = "YOUR_LONG_LIVED_ACCESS_TOKEN"
   ```

   Use the base URL that opens Home Assistant directly, including its port when required. HTTPS certificates must be trusted by the monitored machine. Keep the token private and restrict access to `config.py`.
3. Test a single publish from the monitored machine. It returns a nonzero exit status if it fails:

   ```bash
   rpi-mqtt-monitor --hass_api
   ```

4. Find the readings under **Tools → States** (called **Developer Tools → States** on older Home Assistant versions), for example `sensor.my_pi_cpu_load`.

For continuous publishing, run `rpi-mqtt-monitor --service --hass_api`; the installer configures this when you choose the API. If publishing fails, see [Home Assistant API errors](#home-assistant-api-errors).

### Suspend, hibernate and Wake on LAN

Set `suspend_button = True` and/or `hibernate_button = True` to add **System Suspend** and **System Hibernate** buttons. Suspend keeps your session in RAM and resumes in seconds. Hibernate saves it to disk and powers off, which needs swap at least as large as RAM and [hibernation set up in the OS](https://masoko.net/rpi-mqtt-monitor/home-assistant.html#suspend).

To wake the machine from Home Assistant, run `rpi-mqtt-monitor --hass_wake`. It prints the YAML for a Wake-on-LAN switch with your device's MAC address and IP.

### Sleep / wake state

For machines that suspend and resume, set `sleep_state = True`. The **Sleep State** sensor changes to `sleeping` just before the machine suspends and to `awake` right after it resumes, followed by fresh readings. It needs the service, MQTT and systemd. [How it works](https://masoko.net/rpi-mqtt-monitor/home-assistant.html#sleep-state).

### Logged-in users and session control

- `user_sessions = True` adds a **Logged-in Users** sensor: the number of desktop, SSH and console sessions, with the details of each as attributes.
- `session_control = True` adds **Lock Sessions**, **Log Out Remote Sessions** and **Log Out All Sessions** buttons. Logging out a desktop session loses its unsaved work.

Automations can also lock or log out a single session: see [session control](https://masoko.net/rpi-mqtt-monitor/home-assistant.html#sessions).

## External Sensors

Set `ext_sensors` in `config.py`. Each entry is a name, a type, an ID or address, and a placeholder that the reading replaces:

```python
ext_sensors = [
    ["Housing", "ds18b20", "0014531448ff", -300],
    ["ext2",    "sht21",   0,              [-300, 0]],
    ["Door",    "mfrc522", 0,              None],
    ["UPS",     "ina219",  0x41,           None, {"shunt_ohms": 0.01, "battery_cells": 3}],
]
```

| Type | Reads | Setup |
|---|---|---|
| `ds18b20` | Temperature (1-Wire) | [Sensor ID](https://masoko.net/rpi-mqtt-monitor/external-sensors.html#ds18b20), or `0` if there is only one |
| `sht21` | Temperature and humidity (I²C) | ID isn't used, set `0` |
| `mfrc522` | RFID tags (SPI), sent to Home Assistant as tag scans | [Wiring and setup](https://masoko.net/rpi-mqtt-monitor/external-sensors.html#rfid) |
| `ina219` | Voltage, current, power and battery percent (I²C), e.g. on UPS boards | [Options](https://masoko.net/rpi-mqtt-monitor/external-sensors.html#ina219) |

## CLI Reference

```
usage: rpi-mqtt-monitor [-h] [-H] [-d] [-s] [-v] [-u] [-w] [-c] [--uninstall]

Monitor CPU load, temperature, frequency, free space, etc., and publish the
data to an MQTT server or Home Assistant API.

options:
  -h, --help       show this help message and exit
  -H, --hass_api   send readings via Home Assistant API (not via MQTT)
  -d, --display    display values on screen
  -s, --service    run as a service; sleep interval set in config.py
  -v, --version    display installed version and exit
  -u, --update     update script and config then exit
  -w, --hass_wake  display Home Assistant wake-on-LAN configuration
  -c, --config     open the interactive TUI configurator and exit
  --uninstall      uninstall rpi-mqtt-monitor and remove all related files
```

## Updating

- **From Home Assistant:** when a new version is out, the device's update entity shows an install button. The service restarts by itself afterwards.
- **From the command line:**

  ```bash
  rpi-mqtt-monitor --update
  sudo systemctl restart rpi-mqtt-monitor   # only if you run it as a service
  ```

Your settings are kept, and new ones are added to `config.py` with their defaults. If an update fails, the previous version stays in place. See the [changelog](CHANGELOG.md) for what's new.

## Uninstallation

```bash
rpi-mqtt-monitor --uninstall
```

This removes the service or cron job, the `rpi-mqtt-monitor` command and the installation folder, including `config.py`.

## Troubleshooting

Start with these:

```bash
rpi-mqtt-monitor --display               # take one reading, print it and publish it
systemctl status rpi-mqtt-monitor        # is the service running?
journalctl -u rpi-mqtt-monitor -f        # follow the service log
```

In API mode, use `rpi-mqtt-monitor --display --hass_api`.

- **Nothing in Home Assistant** — check that its MQTT integration uses the same broker, and that `mqtt_discovery_prefix` matches (default `homeassistant`).
- **Buttons do nothing** — they need the service and MQTT; a cron job can't receive commands.
- **A sensor is missing or empty** — some need root or extra tools; see the notes under [What Gets Monitored](#what-gets-monitored).

### Home Assistant API errors

- **400** — check Home Assistant's logs. The monitor reports HTTP errors without printing response bodies or token values.
- **401** — create or verify the long-lived access token in `hass_token`.
- **403** — check the token user's permissions and your reverse proxy's access rules.
- **Redirect responses** — set `hass_host` to the final Home Assistant URL. Publishing does not follow redirects.
- **Connection or TLS errors** — verify the hostname, port, network route and certificate trust from the monitored machine.

See Home Assistant's [REST API documentation](https://developers.home-assistant.io/docs/api/rest/) for endpoint and authentication details.

## Contributing

Open an [issue](https://github.com/hjelev/rpi-mqtt-monitor/issues) for bugs and feature requests, or submit a pull request — contributions are welcome.

## License

[GPL-3.0](LICENSE)
