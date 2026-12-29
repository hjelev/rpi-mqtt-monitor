# Changelog

## v1.5.5 (2026-12-29)

### 🐛 Bug Fixes

#### Service
- **The service could look active but send nothing** after an error in one sensor. Bad
  sensor or disk entries are now skipped, failed cycles are retried, and the service
  restarts itself if a worker stops.
- **One unreadable MQTT message stopped all buttons and commands** until a restart.
- **Lost messages and wrong status** when two connections shared a client ID, or when the
  machine was suspended while publishing.

#### Installer and updater
- **Failed updates no longer leave a half-updated installation**. If packages can't be
  installed, or your local edits conflict with the new version, the updater goes back to
  the previous version and keeps your edits.
- **Updating from Home Assistant left files owned by root**, which made later updates from
  the shell fail. Affected installations are repaired by the next update.
- **Passwords with quotes or backslashes** are saved correctly by the installer.
- **The installer stops with an error** when the download, the virtual environment or the
  packages fail, instead of reporting success.
- **Cron mode**: sensors no longer expire between runs with intervals over 6 minutes, and
  only intervals that cron supports are accepted.
- **Keeping `config.py` when reinstalling** also keeps Home Assistant API mode.
- **New installations** no longer report an update that isn't there.
- **`config.py` keeps its permissions and owner** when it is updated or edited with
  `--config`.
- **Uninstalling with a downloaded copy of `remote_install.sh`** could delete the folder
  the copy was in. It now only removes an actual installation.

#### Configurator (`--config`)
- **`ext_sensors` and `output_filename` were replaced by `True`** when pressing Enter on
  them. `ext_sensors` is now read-only there, and `output_filename` is edited as text.
- **Values containing `#` or a backslash** are saved as typed.

#### Sensors
- **SATA drive temperatures** are now reported by `drive_temps`. Needs the `drivetemp`
  kernel module (#288).
- **Uptime was an hour off** after a daylight saving change (#287).
- **Failed DS18B20 and SHT21 readings** are no longer reported as -300 °C.
- **External sensors work in Home Assistant API mode**, with one entity per reading.
- **Any characters work in external sensor names**, including spaces and non-Latin letters.
  Disks, iperf3 targets and RFID readers with such names no longer overwrite each other.
- **`use_availability`** now also works for uptime, IP addresses, power, UPS, SSD health
  and display sensors.
- **The update entity** works with `git_update = False`.
- **NVIDIA**: one unsupported metric no longer hides the others.
- **A disconnected RFID reader** is detected and reconnected.
- **`group_messages`** now includes the UPS, NVIDIA, AMD, drive temperature, SSD health,
  user session and display values.

### ⚠️ Before you update

- Home Assistant API mode: external sensors are now separate entities. The old combined
  `ext_sensors` entity gets no new values and can be deleted.
- `group_messages`: newly included values are added at the end of the message, only if
  they are enabled. Existing columns keep their place.
- Home Assistant API mode without a host or token set: the service now restarts with an
  error in the log instead of sitting idle.
- The updater improvements apply from the next update on, as this one is still installed
  by the old updater. If you run 1.5.2 or 1.5.3 with git older than 2.27, see the 1.5.4
  notes first.

## v1.5.4 (2026-12-27)

### 🐛 Bug Fixes

- **Updating failed on systems with git older than 2.27** (for example Raspberry Pi OS /
  Debian Buster). Since v1.5.2 the updater used a `git pull` option that those versions
  refuse, so the Home Assistant update button and `--update` did nothing.

### ⚠️ Before you update

- If you run v1.5.2 or v1.5.3 with git older than 2.27 (check with `git --version`), the
  broken updater cannot install this fix. Update once by hand from the
  `rpi-mqtt-monitor` folder; later updates work normally again:

  ```bash
  sudo env HOME="$HOME" git pull --ff-only
  sudo env HOME="$HOME" rpi_mon_env/bin/python3 src/rpi-cpu2mqtt.py --update
  sudo systemctl restart rpi-mqtt-monitor
  ```

## v1.5.3 (2026-12-24)

### 🐛 Bug Fixes

- **Only one NVMe temperature was reported** on machines with several NVMe drives.
  With `drive_temps` enabled each drive now has its own sensor, named after its device
  (`nvme0`, `nvme1`). With a single drive the sensor is still `nvme` (#285).
- **`git_update` and `apt_updates` were not published with `update = False`** — the
  three settings now work independently (#284).

### ⚠️ Before you update

- With several NVMe drives, the old `nvme` temperature sensor gets no new values and can
  be deleted in Home Assistant.
- `git_update` is on by default. If you only set `update = False`, the "update available"
  sensor will now appear and the remote repository is checked every
  `update_check_interval`. Set `git_update = False` to turn it off.

## v1.5.2 (2026-12-24)

### ✨ New Features

#### INA219 current / voltage sensor (UPS)
- New `ina219` type for `ext_sensors` reads an INA219 over I²C, as found on UPS
  boards such as the Waveshare UPS Module 3S and UPS HAT (B)/(C) (#269).
- Publishes **Voltage**, **Current** and **Power**. With `battery_cells` set it also
  publishes **Battery** (%) and a **Charging** binary sensor.
- Read-only and dependency-free: it does not reconfigure the chip, so a vendor UPS
  script can keep running alongside it.

#### Home Assistant integration
- **Entities return right after a Home Assistant restart** — the service listens for Home
  Assistant's birth message (`hass_status_topic`, default `homeassistant/status`) and
  resends everything within seconds. Before, the update entity could stay unavailable
  for up to an hour.
- **Entities become unavailable when the machine is offline or asleep** (service mode
  only). The Status and Sleep State entities stay available. The `status` topic is now
  always retained in service mode.
- IP addresses, uptime, WiFi signal, power status, SSD health and similar entities are
  listed under **Diagnostic** on the device page.
- New installs get the same entity IDs in every language. Existing entity IDs do not change.
- Discovery messages identify `rpi-mqtt-monitor` as their origin.

### 🐛 Bug Fixes

- **Data Sent / Data Received** are now reported as MiB running totals. The values were
  always calculated in MiB but labelled MB. Home Assistant may ask you to fix the
  long-term statistics of these two sensors after updating.
- UPS Runtime Remaining has the `duration` device class, and the update binary sensor
  no longer sends an invalid `state_class`.

### Notes

- Home Assistant is dropping support for brokers without MQTT 5. Mosquitto 1.6 or newer
  is fine; rpi-mqtt-monitor itself needs no change.

## v1.5.1 (2026-12-23)

### 🐛 Bug Fixes

- **Update check reported `1.5.0^{}`** — git lists an extra `^{}` entry for annotated
  tags, which was picked up as the latest version. Home Assistant showed a wrong
  version and a broken release link. Updating to 1.5.1 also corrects the version
  stored in `config.py`.
- **`~/.gitconfig` kept growing** — every update check added another `safe.directory`
  entry. The entry is now added only once, and `~/.gitconfig` stays owned by your user
  when the service runs as root. Duplicates left by earlier versions are harmless and
  are not removed automatically.
- **`safe.directory` pointed at `src/`**, which git ignores. It now points at the
  repository root, so version checks and updates work when the service user does not
  own the files.

## v1.5.0 (2026-12-16)

A big feature release for desktops, home labs and tinkerers: **sleep/wake awareness**,
**suspend & hibernate**, **APC UPS monitoring**, **LAN throughput tests**, **logged-in user
sessions**, richer **disk space** sensors and an **RFID reader** for Home Assistant tags.
Every new feature is opt-in, so existing installs keep working unchanged.

### ✨ New Features

#### Sleep / wake state sensor
- New `sleep_state` option adds a **Sleep State** sensor (`awake` / `sleeping`) that
  updates the moment the machine suspends or hibernates, and again on resume —
  handy for desktops/laptops that sleep daily.
- The service listens to **systemd-logind over D-Bus** (`PrepareForSleep`) and holds a
  short "delay" inhibitor lock, so `sleeping` is published (and `status` set to
  disconnected) before the system actually sleeps — no waiting for the MQTT keepalive.
- On resume it reconnects straight away, publishes `awake` and sends a fresh set of
  readings instead of waiting for the next `service_sleep_time` cycle.
- Uses the pure-Python `jeepney` package (added to `requirements.txt`). Requires the
  service (`--service`) and MQTT mode; enable it from `install.sh` or `--config`.

#### Display state sensor
- With `display_control` enabled, a new **Display** `binary_sensor` (`ON` / `OFF`)
  reports whether the monitor is on, for use in Home Assistant automations (#100).
- The state is read with the same backend as the on/off buttons (`xset q`, `wlr-randr`,
  `vcgencmd display_power`, `ddcutil getvcp d6`), with the kernel DRM connector DPMS
  state as a fallback. It is republished right after a display button press.
- New optional `display_state_command` lets you use your own check (prints `on`/`off`).

#### LAN throughput sensor (iperf3)
- New `iperf3_targets` option runs an **iperf3** test from the monitored host to each
  listed target (e.g. the Home Assistant host running `iperf3 -s`) and publishes a
  **LAN Throughput** sensor in Mbit/s per target (#270).
- Tests run every `iperf3_interval` seconds (default 1 hour) for `iperf3_duration`
  seconds; results are cached on disk in between, so cron mode does not test every run.
- Optional per-target `reverse` (measure download) and `port`. A busy server is retried.
- The installer can install `iperf3` and add a target.

#### Suspend and hibernate buttons
- New `suspend_button` and `hibernate_button` options add **System Suspend** and
  **System Hibernate** buttons in Home Assistant, next to Restart and Shutdown (#250).
- They run `systemctl suspend` / `systemctl hibernate`, ignoring desktop "block"
  inhibitors like the restart and shutdown buttons. Both are off by default.
- Pair them with `sleep_state` and Wake on LAN to put a machine to sleep and wake it
  from Home Assistant.

#### Disk free space and size in GiB
- New `used_space_details` option publishes **free space** and **total size** (GiB) for
  every monitored disk, next to the used % sensor: `disk_free` / `disk_total` for
  `used_space_path`, and `disk_free_<name>` / `disk_total_<name>` for each
  `used_space_paths` entry (#245).
- Values match `df`'s Avail and Size columns. They use the `data_size` device class,
  so Home Assistant can show them in GB or TB and use them in automations.
- The `-d` display shows free/total next to each disk bar. Off by default.

#### Logged-in users and session control
- New `user_sessions` option adds a **Logged-in Users** sensor: the number of user
  sessions, with each session (user, desktop / remote / console, remote host, tty,
  locked, login time) as attributes. Read from systemd-logind, else from utmp (#249).
- New `session_control` option adds **Lock Sessions**, **Log Out Remote Sessions**
  (SSH) and **Log Out All Sessions** buttons. Automations can lock or log out a
  single session with `lock_session:<id>` / `logout_session:<id>`.
- Both are off by default.

#### RFID reader (MFRC522 / RC522)
- New `mfrc522` type for `ext_sensors` forwards RFID tags scanned on an attached
  RC522 module to Home Assistant (#268). Each scan is published as an MQTT
  **tag scanner**, so it shows up under *Settings → Tags* and triggers
  *Tag scanned* automations, plus a **Last RFID Tag** sensor (with a `scanned_at`
  attribute).
- Talks to the reader over SPI with `spidev` only (no RPi.GPIO, works on the Pi 5).
  Reads 4, 7 and 10 byte UIDs (MIFARE Classic, Ultralight, NTAG). A tag left on
  the reader counts as one scan.
- Live scans need the systemd service and MQTT.

#### APC UPS monitoring
- New `ups_status`, `ups_bcharge` and `ups_timeleft` options read your UPS through
  **apcupsd** (`apcaccess status`) and publish **UPS Status** (e.g. `ONLINE`, `ONBATT`),
  **UPS Battery Charge** (%) and **UPS Runtime Remaining** (min) (#267).
- When apcupsd can't be reached, or reports `COMMLOST`, charge and runtime are published
  as unavailable instead of `0`, so low-battery automations don't fire on stale data.
- Requires `apcupsd` to be installed and talking to the UPS. All three are off by default.

### 🐛 Bug Fixes
- **Swap sensor** no longer crashes or prints shell errors when `swap` output is empty or
  the command fails; it now reports no value / `0` like the other sensors (#273).

### ⚙️ New config keys
`sleep_state`, `display_state_command`, `iperf3_targets`, `iperf3_interval`,
`iperf3_duration`, `suspend_button`, `hibernate_button`, `used_space_details`,
`user_sessions`, `session_control`, `ups_status`, `ups_bcharge`, `ups_timeleft`

## v1.4.0 (2026-06-14)

### ✨ New Features

#### Status is now a binary_sensor
- The device **status** entity is now published as a Home Assistant
  `binary_sensor` with `device_class: connectivity` (Connected / Disconnected),
  instead of a plain text sensor reporting `online` / `offline`. This makes it
  usable in HA groups and group-state alerts without extra templating.
- **Migration note:** because the entity's domain changes from `sensor` to
  `binary_sensor`, existing installs will see the old `sensor.<host>_status`
  go unavailable. The new `binary_sensor.<host>_status` is created
  automatically via MQTT discovery; the orphaned sensor can be deleted once
  in HA.

#### Configurable CPU temperature sensor
- The CPU temperature source (`cpu_thermal_zone`) can now be picked from the sensors
  **detected live on your machine**: in `rpi-mqtt-monitor --config`, select
  `cpu_thermal_zone` to choose from the `psutil` keys with their current readings
  (e.g. `soc_thermal` on a Rock64), or enter a custom value.
- When the configured key is unknown, the sensor now **falls back to the first
  available sensor** instead of failing, so unusual SoCs report a temperature
  out-of-the-box.

#### CPU voltage on non-Pi hosts
- `voltage` now reads CPU core voltage from **hwmon (lm-sensors)** when `vcgencmd`
  is not available, so the sensor works on x86 / Ubuntu hosts with a supported
  Super-I/O driver exposing a `Vcore` rail (e.g. via `sensors-detect`).
- When neither `vcgencmd` nor an hwmon Vcore sensor is present (typical on x86
  mini-PCs with no Super-I/O voltage chip), the sensor no longer reports a
  misleading `0 V` — it reports no value (shown as **unavailable** in Home
  Assistant when `use_availability` is enabled).

#### Interactive configurator
- New `rpi-mqtt-monitor --config` (`-c`) launches a **terminal UI for editing `config.py`**.
- Navigate settings with the **↑/↓** arrows; each setting shows its description and default value.
- Press **Enter** to edit — booleans toggle; numbers and strings open an inline editor pre-filled
  with the current value (**Esc** cancels). Press **s** to save, **q** to quit.
- Edits are written back **preserving comments, ordering, formatting, inline comments and the
  existing quote style**; complex settings (lists, the output function) are shown read-only with a
  note to edit them in the file.

#### IP address sensors
- New opt-in sensors expose the device's network addresses: **Local IPv4**, **Local IPv6**,
  **External IPv4**, and **External IPv6**.
- Local addresses are detected locally via a UDP socket (no traffic sent); external
  addresses are resolved through an outbound HTTPS call to `api.ipify.org` / `api6.ipify.org`.
- All four are **disabled by default**; the installer now prompts to enable the local and/or
  external IP sensors.

#### SSD health monitoring
- New per-drive **SSD health** sensors gathered from `smartctl` (`smartmontools`): **SMART overall
  status**, **wear / life used (%)**, **power-on hours**, and **data written (TB)**.
- Works with both **NVMe** and **SATA SSDs** — NVMe values come from the uniform SMART health log;
  SATA wear and data-written are best-effort from the vendor attribute table.
- Installer **autodetects non-rotating drives** and prompts to install `smartmontools` and enable
  the sensors.
- `smartctl` needs root: the installer also adds a passwordless `sudoers` drop-in so the sensors
  populate under **cron** as well as the systemd service.

#### Custom scripts via MQTT
- New `custom_scripts` config lets you run your own scripts/programs on the host
  from Home Assistant. Each entry `["/path/to/script", "mdi:icon", "payload"]`
  creates a **button** in HA; pressing it triggers the script.
- Scripts run in a background thread (so they never block monitoring), are
  executed **directly without a shell**, and are bounded by `custom_script_timeout`
  (default 300s). Only payloads listed in `custom_scripts` are accepted, so stray
  or retained MQTT messages can't trigger anything.
- Requires the service to be running (`--service`).

### ⚙️ New config keys
`local_ipv4`, `local_ipv6`, `external_ipv4`, `external_ipv6`, `ssd_health`,
`custom_scripts`, `custom_script_timeout`

## v1.3.3 (2026-06-13)

### ✨ New Features

#### NVIDIA & AMD GPU monitoring
- GPU monitoring now supports **NVIDIA** and **AMD** alongside Intel.
- **NVIDIA** sensors via the native `pynvml` library (`nvidia-ml-py`): **Utilization %**,
  **Memory %**, **Frequency (MHz)**, **Power (W)**, **Temperature (°C)**.
- **AMD** sensors read straight from **sysfs** (`/sys/class/drm`, in-kernel `amdgpu` driver) —
  no external tools: **Utilization %**, **Memory %**, **Frequency (MHz)**, **Power (W)**,
  **Temperature (°C)**.
- Unlike Intel (`intel_gpu_top`, root-only), NVIDIA and AMD reads **do not require root**, so
  they also populate under cron.
- Installer now **autodetects the GPU vendor** (`lspci` / `nvidia-smi` / `amdgpu`) and prompts
  to enable the matching sensors, installing only what each vendor needs.

### 🛠 Improvements
- **Intel GPU sensor** now works with older `intel-gpu-tools` builds that don't support the
  `-m` flag.

### 🐛 Bug Fixes
- Fixed **on-screen display (`-d`) rendering**: the model name carried a trailing NUL byte on
  Raspberry Pi (pulling the box border left) and a leading space on other platforms (shifting
  the Model/Manufacturer rows one character right). Both values are now cleaned at the source,
  which also tidies the MQTT payloads.

### ⚙️ New config keys
`nvidia_gpu_util`, `nvidia_gpu_mem`, `nvidia_gpu_freq`, `nvidia_gpu_power`, `nvidia_gpu_temp`,
`amd_gpu_util`, `amd_gpu_mem`, `amd_gpu_freq`, `amd_gpu_power`, `amd_gpu_temp`

## v1.3.2 (2026-06-13)

### ✨ New Features
- **Track free space on multiple paths/drives** via the new `used_space_paths` option — each
  entry (`{'name': ..., 'path': ...}`) becomes its own "used space" sensor.

### 🛠 Improvements
- Disk usage is now measured with **`df`**, improving support for multiple mounts.

### ⚙️ New config keys
`used_space_paths`

## v1.3.1 (2026-06-12)

### 🛠 Improvements
- Improved **display / monitor on-off control**.
- Published the **documentation site** under `docs/`.

## v1.3.0 (2026-06-12)

A feature-packed release focused on **display control**, **secure/flexible MQTT connectivity**,
**Intel GPU monitoring**, and a substantially improved installer & on-screen display.

### ✨ New Features

#### Display / monitor on-off control
- Turn attached displays **on/off from Home Assistant** via new `Monitor On` / `Monitor Off` buttons.
- Auto-detecting backend that works across environments: **X11** (`xset` DPMS), **wlroots Wayland**
  (`wlr-randr`), **Raspberry Pi** (`vcgencmd`), and **GNOME / generic Wayland** (`ddcutil` over DDC/CI).
- Optional `display_on_command` / `display_off_command` config overrides for custom setups.
- Installer now **detects your display backend and offers to install the required tool and
  permissions** (including `ddcutil` + `i2c-dev` + `i2c` group setup).

#### MQTT over TLS/SSL
- New `mqtt_tls` option to connect to brokers over **SSL (port 8883)**, with `mqtt_tls_ca_certs`
  (self-signed CA) and `mqtt_tls_insecure` options.
- Installer prompts for SSL and auto-suggests port **8883**.

#### MQTT over WebSockets
- New `mqtt_websockets` + `mqtt_websocket_path` options to connect via **MQTT-over-WebSockets**
  (`ws`/`wss`).
- Installer prompts for WebSockets and path, with WebSocket-aware port defaults (**9001** for ws,
  **8084** for wss).

#### Intel GPU monitoring
- Four new sensors from `intel_gpu_top`: **Render/3D busy %**, **Video busy %**, **Frequency (MHz)**,
  and **Power (W)**.
- Installer can install `intel-gpu-tools` and enable the sensors on request.
- *Note:* requires running as the systemd service (root).

### 🛠 Improvements
- **Reworked installer** — new welcome screen, clearer prompts, better error handling, and a smarter
  scheduling step that recommends the **systemd service** when service-only features (display control,
  Intel GPU) are enabled.
- **Improved on-screen display** (`-d`) with refreshed UI, progress bars, and an **update-progress view**.
- Expanded and clarified **README** documentation.

### 🐛 Bug Fixes
- Fixed **restart and shutdown** behavior on Ubuntu.
- **Uninstaller** now removes the symlink in `bin`.
- Various smaller bug fixes across the installer and main script.

### ⚙️ New config keys
`display_control`, `display_on_command`, `display_off_command`, `os_user`, `mqtt_tls`,
`mqtt_tls_ca_certs`, `mqtt_tls_insecure`, `mqtt_websockets`, `mqtt_websocket_path`,
`intel_gpu_render`, `intel_gpu_video`, `intel_gpu_freq`, `intel_gpu_power`

**Full changelog:** `1.2.4..v1.3.0` (16 commits, 2026-03-26 → 2026-06-12)
