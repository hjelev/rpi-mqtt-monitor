# <img src="./images/logo_small.png" alt="" height="40" align="left" hspace="10" /> Raspberry Pi MQTT Monitor

[![GitHub release (latest by date)](https://img.shields.io/github/v/release/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/releases)
[![GitHub repo size](https://img.shields.io/github/repo-size/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor)
[![GitHub issues](https://img.shields.io/github/issues/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/issues)
[![GitHub closed issues](https://img.shields.io/github/issues-closed/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor/issues?q=is%3Aissue+is%3Aclosed)
[![GitHub language count](https://img.shields.io/github/languages/count/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor)
[![GitHub top language](https://img.shields.io/github/languages/top/hjelev/rpi-mqtt-monitor)](https://github.com/hjelev/rpi-mqtt-monitor)

<p align="center">
  <img src="./images/rpi-mqtt-monitor-min.png" alt="Raspberry Pi MQTT Monitor" />
</p>

The easiest way to monitor your Raspberry Pi or Linux system health in [Home Assistant](https://www.home-assistant.io/) — up and running in minutes with zero manual HA configuration.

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

| Metric | Config key | Default |
|---|---|---|
| CPU load | `cpu_load` | enabled |
| CPU temperature | `cpu_temp` | enabled |
| Used disk space | `used_space` | enabled |
| Used disk space on extra paths/drives | `used_space_paths` | disabled |
| Free space and total size (GiB) of each monitored disk | `used_space_details` | disabled |
| Memory usage | `memory` | enabled |
| Uptime (timestamp) | `uptime` | enabled |
| Uptime (seconds) | `uptime_seconds` | disabled |
| Network data sent/received | `net_io` | enabled |
| LAN throughput to other hosts (iperf3, Mbit/s) | `iperf3_targets` | disabled |
| Swap usage | `swap` | disabled |
| CPU clock speed | `sys_clock_speed` | disabled |
| CPU voltage | `voltage` | disabled |
| WiFi signal quality (%) | `wifi_signal` | disabled |
| WiFi signal strength (dBm) | `wifi_signal_dbm` | disabled |
| Local IPv4 address | `local_ipv4` | disabled |
| Local IPv6 address | `local_ipv6` | disabled |
| External IPv4 address | `external_ipv4` | disabled |
| External IPv6 address | `external_ipv6` | disabled |
| RPi 5 fan speed | `rpi5_fan_speed` | disabled |
| RPi power/throttle status | `rpi_power_status` | disabled |
| HDD/SSD temperature | `drive_temps` | disabled |
| SSD SMART status | `ssd_health` | disabled |
| SSD wear / life used (%) | `ssd_health` | disabled |
| SSD power-on hours | `ssd_health` | disabled |
| SSD data written (TB) | `ssd_health` | disabled |
| APT updates available | `apt_updates` | disabled |
| Intel GPU render busy (%) | `intel_gpu_render` | disabled |
| Intel GPU video busy (%) | `intel_gpu_video` | disabled |
| Intel GPU frequency (MHz) | `intel_gpu_freq` | disabled |
| Intel GPU power (W) | `intel_gpu_power` | disabled |
| NVIDIA GPU utilization (%) | `nvidia_gpu_util` | disabled |
| NVIDIA GPU memory (%) | `nvidia_gpu_mem` | disabled |
| NVIDIA GPU frequency (MHz) | `nvidia_gpu_freq` | disabled |
| NVIDIA GPU power (W) | `nvidia_gpu_power` | disabled |
| NVIDIA GPU temperature (°C) | `nvidia_gpu_temp` | disabled |
| AMD GPU utilization (%) | `amd_gpu_util` | disabled |
| AMD GPU memory (%) | `amd_gpu_mem` | disabled |
| AMD GPU frequency (MHz) | `amd_gpu_freq` | disabled |
| AMD GPU power (W) | `amd_gpu_power` | disabled |
| AMD GPU temperature (°C) | `amd_gpu_temp` | disabled |
| Script update available | `git_update` | enabled |
| External sensors | `ext_sensors` | disabled |

> **GPU sensors.** The installer autodetects your GPU vendor and enables the matching sensors.
> - **Intel** uses `intel-gpu-tools` (`intel_gpu_top`); it requires root, so values only populate when running as the systemd service.
> - **NVIDIA** uses the native `pynvml` library (`nvidia-ml-py`) and the NVIDIA driver — no root required.
> - **AMD** reads `sysfs` (`/sys/class/drm`, in-kernel `amdgpu` driver) with no extra tools — no root required.

> **CPU temperature.** The reading comes from a `psutil` sensor whose key varies by board. Set `cpu_thermal_zone` to the right key — run `rpi-mqtt-monitor --config`, select `cpu_thermal_zone`, and pick from the sensors detected live on your machine (e.g. `soc_thermal` on a Rock64). If the configured key is unknown, the first available sensor is used automatically.

> **CPU voltage.** On a Raspberry Pi this reads `vcgencmd measure_volts`. On other hosts (e.g. x86 / Ubuntu) it falls back to a `Vcore` reading from `hwmon` (lm-sensors), which requires a supported Super-I/O driver — install `lm-sensors` and run `sensors-detect`; if `sensors` then shows a `Vcore` line it is picked up automatically. Many x86 boxes (especially no-name mini-PCs) have no Super-I/O voltage chip at all, so CPU voltage is simply unavailable there. In that case the sensor reports no value (rather than a misleading `0 V`); either disable `voltage` or set `use_availability = True` for an explicit "unavailable" state in Home Assistant.

> **SSD health.** The installer autodetects non-rotating drives (NVMe and SATA SSDs) and offers to install `smartmontools` and enable the `ssd_health` sensors. `smartctl` needs root, so values populate when running as the systemd service, or in cron mode via the passwordless sudoers entry the installer adds for `smartctl`. NVMe metrics come from the uniform SMART health log; SATA wear and data-written are read from the vendor attribute table and are best-effort (they vary by manufacturer).

## Table of Contents

- [Installation](#installation)
  - [Automated](#automated)
  - [Manual](https://github.com/hjelev/rpi-mqtt-monitor/wiki/Manual-Installation)
- [Uninstallation](#uninstallation)
- [CLI Reference](#cli-reference)
- [Configuration](https://github.com/hjelev/rpi-mqtt-monitor/wiki/Configuration)
  - [External Sensors](https://github.com/hjelev/rpi-mqtt-monitor/wiki/External-Sensors)
- [Home Assistant Integration](#home-assistant-integration)
- [How to Update](https://github.com/hjelev/rpi-mqtt-monitor/wiki/How-to-update)
- [Feature Requests](#feature-requests)

## Installation

### Automated

```bash
bash <(curl -s https://raw.githubusercontent.com/hjelev/rpi-mqtt-monitor/master/remote_install.sh)
```

The installer will:
- Install missing dependencies (`git`, `python3`, `pip`, `paho-mqtt`, `requests`, `psutil`, `jeepney`)
- Create a Python virtual environment (`rpi_mon_env`)
- Prompt you to configure MQTT host and credentials in `config.py`
- Set up a systemd service or cron job

> Running as a **service** is recommended — it enables the restart, shutdown, and display control buttons in Home Assistant.

### Automated Installation Preview

[![asciicast](https://asciinema.org/a/726rhsITLusB88xL4VGPdU2sJ.png)](https://asciinema.org/a/726rhsITLusB88xL4VGPdU2sJ)

### Manual

See the [Manual Installation wiki page](https://github.com/hjelev/rpi-mqtt-monitor/wiki/Manual-Installation) for step-by-step instructions including service and cron configuration.

## Uninstallation

```bash
rpi-mqtt-monitor --uninstall
```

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

### Interactive configurator

Run `rpi-mqtt-monitor --config` to open a terminal UI for editing `config.py`. Move
through the settings with the **↑/↓** arrows; each setting shows its description and
default value. Press **Enter** to edit the selected value — booleans toggle, while numbers
and strings open an inline editor pre-filled with the current value (**Esc** cancels an
edit). Press **s** to save and **q** to quit. Comments, ordering, formatting and the
existing quote style in `config.py` are preserved; complex settings (lists and the output
function) are shown read-only with a note to edit them directly in the file.

<p align="center">
  <img src="./images/configurator.png" alt="Interactive TUI configurator" />
</p>

## Configuration

All options live in `src/config.py`. Key settings:

| Setting | Description |
|---|---|
| `mqtt_host` | MQTT broker address |
| `mqtt_user` / `mqtt_password` | MQTT credentials |
| `mqtt_port` | MQTT port (default `1883`, `8883` for TLS) |
| `mqtt_tls` | Enable TLS/SSL for the MQTT connection |
| `mqtt_tls_ca_certs` / `mqtt_tls_insecure` | Optional CA file for a self-signed broker cert, or skip cert verification |
| `mqtt_websockets` / `mqtt_websocket_path` | Connect over MQTT-over-WebSockets (ports ~9001/8084) and its URL path |
| `mqtt_discovery_prefix` | HA discovery prefix (default `homeassistant`) |
| `mqtt_topic_prefix` | Topic prefix (default `rpi-MQTT-monitor`) |
| `mqtt_uns_structure` | Optional UNS prefix prepended to all topics |
| `discovery_messages` | Publish HA auto-discovery config messages |
| `service_sleep_time` | Seconds between readings when running as a service |
| `update_check_interval` | Seconds between update checks (default `3600`) |
| `use_availability` | Mark sensors unavailable in HA on read failure |
| `retain` | Set MQTT retain flag on published messages |
| `qos` | MQTT QoS level (`0`, `1`, or `2`) |
| `language` | UI language: `en`, `de`, `fr`, `bg` |
| `ha_device_name` | Override hostname as the HA device name |
| `hass_host` / `hass_token` | Home Assistant API URL and long-lived token |
| `restart_button` | Add a restart button to HA |
| `shutdown_button` | Add a shutdown button to HA |
| `suspend_button` / `hibernate_button` | Add suspend (sleep to RAM) / hibernate (sleep to disk) buttons to HA (see below) |
| `user_sessions` | Add a Logged-in Users sensor listing each session as attributes (see below) |
| `session_control` | Add lock / log out session buttons to HA (see below) |
| `display_control` | Add display on/off buttons to HA (auto-detects backend: see below) |
| `display_on_command` / `display_off_command` | Optional custom commands for display control (override auto-detection) |
| `display_state_command` | Optional custom command that prints `on`/`off` for the Display state sensor (overrides auto-detection) |
| `iperf3_targets` | Hosts to measure LAN throughput to with iperf3 (see below) |
| `iperf3_interval` / `iperf3_duration` | Seconds between iperf3 tests (default `3600`) and length of each test (default `5`) |
| `custom_scripts` | Add buttons to HA that run custom scripts/programs on the host |
| `sleep_state` | Publish an `awake` / `sleeping` sensor on suspend/resume (service + MQTT only, see below) |
| `group_messages` | Send all values as a single CSV message (disables discovery) |

Full configuration reference: [Configuration wiki](https://github.com/hjelev/rpi-mqtt-monitor/wiki/Configuration)

### Display control backends

With `display_control = True`, the monitor on/off buttons auto-detect a working backend for the current environment:

| Environment | Backend used |
| --- | --- |
| X11 desktop | `xset dpms force on/off` |
| wlroots Wayland (Pi labwc/wayfire, sway) | `wlr-randr --output <out> --on/--off` |
| Raspberry Pi | `vcgencmd display_power 1/0` |
| GNOME / generic Wayland | `ddcutil` (DDC/CI, hardware level) |

GNOME and most non-wlroots Wayland compositors expose no CLI to force monitors off, so external monitors are controlled over **DDC/CI** with `ddcutil`. When you enable display control during `install.sh`, the installer detects your backend and offers to perform this setup for you. To do it manually:

```bash
sudo apt install ddcutil
echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf
sudo modprobe i2c-dev
sudo usermod -aG i2c $USER     # the service runs as this user; re-login or restart the service afterwards
ddcutil detect                 # confirm your monitor(s) are listed
```

Each monitor must have **DDC/CI enabled in its on-screen (OSD) menu** — some ship with it off.

If none of the above fits your setup, set `display_on_command` / `display_off_command` in `config.py` to any custom command, which always takes precedence over auto-detection.

### Display state sensor

With `display_control = True`, a **Display** `binary_sensor` (`ON` / `OFF`) is also published to `<prefix>/<host>/display_state`, so Home Assistant automations can check whether the monitor is on. It reads the state from the same backend as the buttons: `xset q` (DPMS "Monitor is On/Off") on X11, `wlr-randr` ("Enabled: yes/no") on wlroots Wayland, `vcgencmd display_power` on a Raspberry Pi, and `ddcutil getvcp d6` (power mode) over DDC/CI. If none of these is available, it falls back to the kernel's DRM connector DPMS state in `/sys/class/drm`. With several monitors, the sensor is `ON` while any of them is on. The state is refreshed every cycle and right after a display on/off button press. To use your own check, set `display_state_command` to a command that prints `on` or `off` (or `1`/`0`).

### LAN throughput (iperf3)

To keep an eye on network speed between your machines, rpi-mqtt-monitor can run an [iperf3](https://iperf.fr/) test from the monitored host to one or more targets and publish the result as a **LAN Throughput** sensor in Mbit/s per target. On each target (for example your Home Assistant host), install iperf3 and run it as a server: `sudo apt install iperf3`, then `iperf3 -s` (on Debian/Ubuntu the package offers to start it as a service). On the monitored host, install `iperf3` (the installer can do this for you) and list the targets in `config.py`:

```python
iperf3_targets = [
    {'name': 'HA', 'host': '192.168.1.10'},
    {'name': 'NAS', 'host': '192.168.1.20', 'reverse': True},  # target -> this host
]
```

By default the test measures upload (this host → target); `'reverse': True` measures the other direction, and `'port'` sets a non-default server port. A test sends as much data as the link allows for `iperf3_duration` seconds, so it runs only every `iperf3_interval` seconds (default one hour); the last result is republished in between and kept in `~/.cache/rpi-mqtt-monitor/iperf3.json`, so cron mode does not test on every run either. An iperf3 server handles one test at a time; if it is busy with another host the test is retried a few times. A failed test makes the sensor unavailable until the next one.

## Home Assistant Integration

When `discovery_messages = True` (the default), a new MQTT device is created in Home Assistant automatically — no `configuration.yaml` edits required. Just add it to a dashboard.

The auto-created device groups all readings, controls (restart, shutdown, update), and sensors under a single Home Assistant entry:

<p align="center">
  <img src="./images/hass-view.png" alt="Auto-created Home Assistant device" />
</p>

### Home Assistant API

API mode publishes readings to Home Assistant over HTTP. It requires a Home Assistant URL reachable from the monitored machine and a long-lived access token.

1. Open your Home Assistant user profile, find **Long-Lived Access Tokens**, and create a token for this monitor. Copy it when it is shown.
2. Set these values in `src/config.py`:

   ```python
   hass_host = "http://homeassistant.local:8123"
   hass_token = "YOUR_LONG_LIVED_ACCESS_TOKEN"
   ```

   Use your installation's base URL, including its port when required. The URL should open Home Assistant directly. HTTPS certificates must be trusted by the monitored machine. Keep the token private and restrict access to `config.py`.
3. Test a single publish from the monitored machine:

   ```sh
   rpi-mqtt-monitor --hass_api
   ```

   A failed publish returns a nonzero exit status. For continuous publishing, run `rpi-mqtt-monitor --service --hass_api`; the installer configures this when you choose the Home Assistant API connection method.
4. Find the readings under **Tools → States** (called **Developer Tools → States** on older Home Assistant versions). Entity IDs follow `sensor.<hostname>_<reading>`, for example `sensor.my_pi_cpu_load`. Existing API entity IDs are preserved.

Zero and false readings are published. A missing reading is published as `unavailable` so an old measurement does not continue to look current. Each publishing cycle reuses an HTTP connection and reports failures while continuing with the remaining readings.

API mode creates states through `/api/states/<entity_id>`. These states have display names, units and sensor metadata, but have no entity-registry unique ID or device-registry grouping. They disappear when Home Assistant restarts and are recreated on the next successful publish. MQTT discovery provides device grouping, registry-managed entities, availability handling and remote controls, including update and power buttons. Full registry support over HTTP would require a Home Assistant integration.

Troubleshooting

- **401** — create or verify the long-lived access token in `hass_token`.
- **403** — check the token user's permissions and your reverse proxy's access rules.
- **Redirect responses** — set `hass_host` to the final Home Assistant URL. Publishing does not follow redirects.
- **Connection or TLS errors** — verify the hostname, port, network route and certificate trust from the monitored machine.
- **HTTP 400** — check Home Assistant's logs and the state payload. The monitor reports HTTP errors without printing response bodies or token values.

See Home Assistant's [REST API documentation](https://developers.home-assistant.io/docs/api/rest/) for endpoint and authentication details.

### Wake on LAN

Run `rpi-mqtt-monitor --hass_wake` to print the YAML snippet for a Home Assistant Wake-on-LAN switch preconfigured with your device's MAC address and IP.

### Suspend and hibernate

Set `suspend_button = True` and/or `hibernate_button = True` to add **System Suspend** and **System Hibernate** buttons next to Restart and Shutdown. They run `systemctl suspend` / `systemctl hibernate` the same way the restart and shutdown buttons run `reboot` / `poweroff`, so they need the systemd service (`--service`) and MQTT. Suspend keeps your session (open apps and browser tabs) in RAM and resumes in seconds; hibernate saves it to disk and powers off, which needs a swap partition or file at least as large as RAM and hibernation set up in the OS (`busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanHibernate` should print `"yes"`). Wake the machine with Wake on LAN (below) or its power button, and enable `sleep_state` to see in Home Assistant when it is asleep.

### Logged-in users and session control

Set `user_sessions = True` to add a **Logged-in Users** sensor. Its state is the number of user sessions, read from systemd-logind (`loginctl`), or from utmp on systems without it. Its attributes list the user names and each session: `id`, `user`, `kind` (`desktop`, `remote` for SSH and other remote logins, or `console`), `remote_host`, `tty`, `locked` and `since` (login time). Background sessions, like the systemd user manager and the display manager's login screen, are not counted.

Set `session_control = True` to add three buttons:

| Button | Does |
|---|---|
| **Lock Sessions** | Locks every session (`loginctl lock-sessions`) |
| **Log Out Remote Sessions** | Ends every remote (SSH) session |
| **Log Out All Sessions** | Ends every user session, desktop ones included: unsaved work in them is lost |

To act on one session, publish `lock_session:<id>` or `logout_session:<id>` to the command topic (`<discovery_prefix>/update/<host>/command`), with an `id` from the sensor's attributes. Ids are checked against the live session list. Session control needs the systemd service (`--service`) and MQTT. Locking, and logging out other users, need root: run the service as root or give its user passwordless `sudo` for `loginctl`.

### Sleep / wake state

For machines that suspend and resume (e.g. a desktop that sleeps every night), set `sleep_state = True` (or answer yes in `install.sh`). The service then watches systemd-logind over D-Bus and publishes a **Sleep State** sensor to `<prefix>/<host>/sleep_state`:

- **Before suspend/hibernate:** `sleeping` is published and `status` goes to disconnected immediately. The service holds a short logind "delay" lock so this goes out before the machine sleeps (logind caps the delay at `InhibitDelayMaxSec`, so suspend can never be blocked).
- **After resume:** the service reconnects, publishes `awake` and sends fresh readings straight away.

Requires running as the systemd service (`--service`) in MQTT mode on a systemd host. Check it is active with `systemd-inhibit --list` — an `rpi-mqtt-monitor` entry should be listed.

### Home Assistant Dashboard

<p align="center">
  <img src="./images/hass-dashboard.png" alt="Home Assistant dashboard" />
</p>

## External Sensors

Supports DS18B20 (1-Wire temperature), SHT21 (I²C temperature + humidity) and INA219 (I²C current / voltage, e.g. UPS boards) sensors, and MFRC522 / RC522 RFID readers.

Configure in `config.py`:

```python
ext_sensors = [
    ["Housing", "ds18b20", "0014531448ff", -300],
    ["ext2",    "sht21",   0,              [-300, 0]],
    ["Door",    "mfrc522", 0,              None],
]
```

### RFID reader (MFRC522 / RC522)

Tags scanned on an RC522 module are sent to Home Assistant as MQTT **tag scanner** events: they appear under *Settings → Tags* and can trigger *Tag scanned* automations. A **Last RFID Tag** sensor holds the UID of the last tag (uppercase hex, e.g. `04A2B3C4D5E680`) with a `scanned_at` attribute. A tag left on the reader counts as one scan.

- Wiring (SPI0): SDA → GPIO8 (CE0), SCK → GPIO11, MOSI → GPIO10, MISO → GPIO9, RST → 3.3V, 3.3V → 3.3V, GND → GND; IRQ unused.
- Enable SPI (`sudo raspi-config` → Interface Options → SPI) and install spidev into the monitor's venv: `rpi_mon_env/bin/pip install spidev` (run in the install folder).
- The third field picks the SPI device: `0` = `/dev/spidev0.0`, `"0.1"` = `/dev/spidev0.1`.
- Live scans need the systemd service and MQTT. Run `rpi-mqtt-monitor --display` to check the reader is detected.

### INA219 (UPS current / voltage)

An INA219 on I²C — for example on a Waveshare UPS Module 3S — reports voltage, current
and power. Set `battery_cells` to also get battery percent and a charging sensor.
Enable I²C (`sudo raspi-config` → Interface Options → I2C) and find the address with
`i2cdetect -y 1`.

```python
ext_sensors = [
    ["UPS", "ina219", 0x41, None, {"shunt_ohms": 0.01, "battery_cells": 3}],
]
```

| Option | Default | Meaning |
|---|---|---|
| `shunt_ohms` | `0.1` | Shunt resistor on the board (Waveshare UPS 3S: `0.01`) |
| `battery_cells` | `0` | Li-ion cells in series; `0` turns off the battery and charging sensors |
| `cell_empty_v` / `cell_full_v` | `3.0` / `4.2` | Cell voltage counted as 0 % / 100 % |
| `charge_threshold` | `0.05` | Current (A) above which the battery counts as charging |
| `invert_current` | `False` | Flip the sign if charging shows as negative current |
| `bus` / `samples` | `1` / `5` | I²C bus number / readings averaged per update |

Battery percent is estimated from pack voltage, so it reads high while charging.

Full setup guide: [External Sensors wiki](https://github.com/hjelev/rpi-mqtt-monitor/wiki/External-Sensors)

## Feature Requests

Open an [issue](https://github.com/hjelev/rpi-mqtt-monitor/issues) or submit a pull request — contributions are welcome.
