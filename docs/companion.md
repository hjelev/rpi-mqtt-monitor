# Home Assistant companion integration

The companion gives each monitored machine one Home Assistant device with registered sensors, binary sensors, buttons and monitor update entities. It connects directly to the monitor; MQTT and Home Assistant access tokens are not required.

## Setup

1. Copy `custom_components/rpi_mqtt_monitor` into your Home Assistant configuration directory, then restart Home Assistant to load the custom integration. The included `brand` directory contains the project's icon and logo.
2. Select **Home Assistant companion** in the monitor installer, or run the monitor with `--hass_companion`. This flag runs continuously and enables the local agent on TCP port 9648. Existing MQTT and direct REST modes remain available separately.
3. Open **Settings → Devices & services** in Home Assistant. On the discovered monitor card, select **Add** and confirm. There are no credentials or pairing codes to create or paste.

On networks where mDNS cannot reach Home Assistant (including routed Tailscale networks), choose **Add integration → RPi MQTT Monitor**, enter the monitor's reachable address and port, then confirm. Allow Home Assistant to reach TCP 9648. Automatic discovery uses `_rpimonitor._tcp.local.` and stays on the local network.

Optional monitor configuration:

```python
ha_device_name = "Server"  # Defaults to the hostname; no connection-mode suffix.
companion_port = 9648
service_sleep_time = 60
```

Keep `.companion/pairing.json` with the monitor installation. It holds its permanent UUID and a hash of the pairing key, has mode 0600, and is excluded from Git. Home Assistant generates and stores the per-device key during confirmation. No Home Assistant user credential is sent to the monitor. Pairing is intended for trusted private networks; the local HTTP service does not provide TLS. Do not expose its port publicly.

## Registered sensors and availability

The host's readings appear under its integration device and can be renamed, assigned to areas, disabled and used in dashboards or automations. Identity comes from the permanent UUID and reading key. Hostname changes, device display-name changes, reconnects and Home Assistant restarts preserve identities and user-assigned entity IDs.

Home Assistant polls every 15 seconds. Collection uses the monitor's configured interval. A full snapshot replaces the readings: omitted or null values become unavailable; zero and false are valid. The default offline timeout is 300 seconds, configurable from the integration's options. Set it longer than the collection interval. Snapshot age is measured on the agent so an HTTP server that is responding with stale readings cannot keep the sensors online.

Descriptions are persisted so sensors can be restored after a Home Assistant restart. Values remain unavailable until fresh data arrives. Recorder controls history retention.

Companion mode preserves missing values even when the legacy MQTT configuration has `use_availability = False`; absent hardware must not be advertised as a zero measurement. Check drivers and tools before concluding a metric is unsupported.

Each sensor is advertised after its first real reading, so configured but unsupported hardware metrics do not create permanently unavailable entities. Zero and false count as real readings. Once discovered, a sensor remains registered and becomes unavailable on a missing value or offline host. PC voltage is supported when Linux exposes an appropriate hwmon source; the motherboard may require its normal hwmon driver to be loaded.

The companion carries the MQTT feature set directly over the paired connection; no MQTT broker or MQTT client connection is used in this mode:

| Endpoint option | Companion entity or action |
| --- | --- |
| Scalar hardware, GPU, disk, network, UPS and external readings | Registered sensors with the same units and attributes |
| `restart_button`, `shutdown_button`, `suspend_button`, `hibernate_button` | Buttons using the existing host action handlers |
| `display_control` | On/off buttons and a power binary sensor |
| `user_sessions`, `session_control` | Session count/details, group control buttons, and `rpi_mqtt_monitor.control_session` for one session |
| `custom_scripts` | One button per configured script, with its icon and payload |
| `update`, `git_update` | Native update entity with install/progress/release information, and optional update-available binary sensor |
| `apt_updates` | Pending APT count; it does not install OS updates |
| `sleep_state` | Immediate awake/sleeping sensor and connectivity status via the event stream |
| MFRC522 in `ext_sensors` | Last-tag sensor and native Home Assistant `tag_scanned` events |
| Optional `ha_updates` | Local HA CLI available-update count, only on supported HA hosts |

A disabled endpoint feature creates no entity. Explicitly disabling a previously enabled option removes its entities through the registry API. Temporary missing readings and connection failures keep enabled entities registered and unavailable. Re-enabling a feature restores its stable unique IDs.

For a single session, call `rpi_mqtt_monitor.control_session` with `entry_id`, `action: lock_session` or `logout_session`, and a `session_id` from the session sensor. Commands are authenticated, advertised only when enabled, bounded, and deduplicated by request ID. The monitor also enforces its existing config gates.

The event channel delivers sleep and update changes immediately and forwards RFID scans without retaining/replaying old scans on reconnect. Before suspend, the monitor waits up to three seconds for HA's event acknowledgement. Wake restores normal collection. Actual sleep/wake requires logind and jeepney, just as MQTT mode does.

The update action uses the normal Git updater and restarts only the monitor process after success. Keep the installation as a real Git checkout with its `rpi_mon_env` virtual environment and a systemd unit using `Restart=always`. Failed Git/pip updates clear progress and keep the running process alive.

Removing the integration entry releases the agent's pairing and removes its descriptions and registered entities. The agent must be reachable to release the pairing. Preserve its identity file when moving or updating it. If the paired Home Assistant installation was lost, stop the monitor and clear only `key_hash` in its private pairing file to permit a new pairing; keep `id` unchanged.

## Connection changes and retired sensors

Use **Reconfigure** on a monitor's integration entry to change its address or port. The integration verifies the original device UUID before reusing its pairing key, then reloads the connection. Device/entity identities and user names are preserved; selecting another machine is rejected.

Restart the monitor after changing its configuration. Explicitly disabled features are removed automatically. An older agent without capability metadata can still have manually deleted retired entities; their stored descriptions are forgotten so they do not return after reload or restart. A metric still actively sent by the monitor can be discovered again; temporary outages alone never delete entities.

## Existing installations

When switching an existing MQTT monitor to companion mode, keep its MQTT registry records until pairing completes. The updated agent sends its legacy MAC identity over the authenticated readings channel. The integration matches exactly one RPi MQTT Monitor device by MAC and manufacturer, unloads only that MQTT device, and transfers each supported metric through Home Assistant's native entity-platform migration API before creating companion entities. The broker and other MQTT devices keep running.

The transfer keeps the exact entity IDs, registry IDs, original display names, user overrides, icons, areas, labels, and user-disabled settings. Device names and user overrides are retained too. Dashboards and automations continue using the same IDs, and recorder history/statistics remain under those IDs without copying or deleting data. The old MQTT device stays disabled so retained discovery cannot reclaim migrated entities. Endpoint-disabled features are not recreated, and unavailable readings never authorize deleting history.

Ambiguous MAC/metric matches, an existing companion duplicate, or an HA version without the native migration API stop the transfer rather than creating replacement IDs. A failed transfer restores the source records and the old device's previous disabled setting. If the old MQTT records have already been deleted, the integration cannot infer user-chosen IDs or names; restore or reconcile them from a known migration inventory before retiring anything else. Direct REST states have no registry identity to transfer and need separate reconciliation. Keep the monitor's persistent pairing UUID when updating it.

## Additional Linux hwmon readings

A supported driver can expose additional read-only inputs. Configure them explicitly in the monitor's `config.py`, then restart the monitor service:

```python
hwmon_sensors = [{"chip": "dnb20_ec", "input": "fan1_input",
                  "key": "cpu_fan_speed", "name": "CPU fan speed", "unit": "rpm"}]
```

Match the driver's `name` file and input name. Supported input names are `fanN_input`, `tempN_input` and `inN_input`. Use `scale: 0.001` for millidegree/millivolt inputs, and the appropriate `unit` and optional `device_class`. Chip matches must be unambiguous. A missing source, read error or asserted hwmon fault produces an unavailable reading. This optional collector supports the companion and direct REST modes; it does not add generic MQTT discovery. It neither loads kernel drivers nor changes cooling controls.

## Agent protocol

- `GET /info`: public discovery metadata (`id`, `name`, `protocol: 1`, `paired`).
- `POST /pair`: private-network request containing `id` and a generated URL-safe `key`. A new device accepts one key, retrying that same key succeeds, and a different key receives HTTP 409.
- `GET /readings`: requires the paired bearer key; returns `version: 1`, `device_id`, `age_seconds` and a full `readings` list. HTTP 503 means no collection yet; HTTP 401 means authentication failed.
- `POST /command`: paired key required; `{command, request_id}` and optional validated `session_id`. Only advertised commands are accepted; an identical retry is acknowledged without executing twice.
- `GET /events?boot=...&after=...`: paired key required; long-polls a bounded event stream. A new consumer starts at the current cursor, skipping old RFID events. The next request acknowledges the previous cursor. A full reading refresh recovers state after an event gap.
- `DELETE /pair`: requires the current bearer key and releases pairing.

A reading has a stable `key`, scalar or null `value`, and `attributes` containing metadata such as `friendly_name`, `unit_of_measurement`, `device_class` and `state_class`. The integration validates the complete snapshot before applying it. Duplicate keys, invalid units/classes, nonfinite numbers and invalid timestamp formats reject the snapshot. Up to 512 known reading keys are allowed per host. Payload attributes cannot replace Home Assistant's entity identity or availability.

## Development and validation

```sh
python -m unittest discover -s tests
python3 tests/companion/run_container_tests.py
python3 tests/companion/run_container_tests.py --image ghcr.io/home-assistant/home-assistant:2026.4.0
docker run --rm -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest:latest
```

The container harness creates its own temporary Home Assistant configuration and test authentication. It exercises real mDNS discovery, an empty confirmation form, manual address setup, pairing, registered device grouping, user renames, zero/null/omitted readings, offline recovery, options reload, identity persistence across a full restart and removal/unpairing. The feature test invokes real HA button, session and update services against safe action callbacks; checks progress, disabled-feature removal/re-enabling, sleep acknowledgement and native RFID events. Agent tests exercise authentication, key persistence, concurrent pairing, malformed requests, duplicate-command rejection and updater failure recovery. Host power/session actions are never executed by the tests. It never targets a household Home Assistant instance.

An SSD behind a bridge that misreports `/sys/block/.../queue/rotational` can be explicitly selected with `ssd_devices = ["sde"]`, after verifying its identity and non-rotational status with `smartctl`. This does not probe or wake unrelated rotational disks.
