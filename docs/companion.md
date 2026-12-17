# Home Assistant companion integration

The companion gives API-mode readings registered sensor entities, stable unique IDs and one Home Assistant device per monitored host. 

## Install the integration

Copy `custom_components/rpi_mqtt_monitor` from this repository into your Home Assistant configuration directory as `custom_components/rpi_mqtt_monitor`, then restart Home Assistant to load the custom integration.

In **Settings → Devices & services → Add integration**, choose **RPi MQTT Monitor**. Add one entry per monitored machine.

- Choose a permanent host ID, such as `server` or `living-room-pi`. Use 1–64 lowercase letters, numbers, underscores or hyphens, starting with a letter or number. Each machine needs its own ID.
- Enter the device name you want Home Assistant to display.
- Set an offline timeout longer than the monitor's publishing interval. The default is 300 seconds. A timeout of at least twice `service_sleep_time` allows for delays.

Host IDs identify configured devices. The endpoint authenticates each request with a Home Assistant bearer token.

## Configure the monitor

Create a long-lived access token from your Home Assistant user profile. Keep it private and restrict access to the monitor's `src/config.py`.

```python
hass_host = "http://homeassistant.local:8123"
hass_token = "YOUR_LONG_LIVED_ACCESS_TOKEN"
hass_companion_id = "living-room-pi"
```

Use the permanent host ID from the integration entry. Use the final HA base URL, including its port when required. HTTPS certificates must be trusted by the monitored machine.

Test a single publish with `rpi-mqtt-monitor --hass_api`. Run continuously with `rpi-mqtt-monitor --service --hass_api`. The existing installer can configure API service mode; set `hass_companion_id` in `config.py` after installation.

The monitor sends one authenticated snapshot per publishing cycle. If the configured companion is unavailable or rejects the request, the monitor reports the error. Service mode tries again on the next publishing cycle.

An empty `hass_companion_id` selects the original direct REST mode.

## Registered sensors and availability

Open the host's integration entry in **Devices & services**. Its readings appear as sensor entities under one device and can be renamed, assigned to areas, disabled and used in dashboards or automations.

Identity comes from the permanent host ID and reading key. A source hostname change, device display-name change, reconnect or HA restart keeps those identities. User-assigned entity IDs also survive subsequent reports.

The latest batch is a complete snapshot. A previously known reading omitted from a batch becomes unavailable. A missing value also becomes unavailable, while zero and false values are valid states. If the host stops reporting for the configured timeout, all its sensors become unavailable. A fresh snapshot makes reported readings available again.

Sensor descriptions are stored so registered entities can be restored after an HA restart. They stay unavailable until fresh readings arrive. The description store contains sensor keys and metadata. Home Assistant's recorder controls measurement history and session-attribute retention.

The companion supports the monitor's scalar readings, disk temperature and health metrics, additional disk paths, network throughput, user-session counts, and external sensor readings. All are exposed as sensor entities. MQTT mode continues to provide the monitor's power/session/update controls and RFID scan events.

Removing a host's integration entry removes its registered entities and stored descriptions. Requests for that host then receive HTTP 404.

## Existing installations

Companion entities use the `rpi_mqtt_monitor` integration. Existing MQTT devices and direct REST states have their own identities. Home Assistant may assign a suffixed entity ID if a requested name is already occupied.

Before switching an existing host, record the entity IDs used by its dashboards and automations. After the first companion report, inspect the new registry entries and deliberately migrate those references. Check all consumers before removing an older MQTT device or direct REST state. Migrate references and retire the older entries deliberately after verifying their consumers.

## HTTP protocol

Publish to `POST /api/rpi_mqtt_monitor/<permanent_host_id>` with a Home Assistant bearer token. The host must already have an integration entry.

```json
{
  "version": 1,
  "readings": [
    {
      "key": "cpu_load",
      "value": 0,
      "attributes": {
        "friendly_name": "CPU Load",
        "unit_of_measurement": "%",
        "state_class": "measurement"
      }
    }
  ]
}
```

Keys remain stable across reports. Values are scalar JSON values or `null`. Device classes, state classes, units, numeric values and date/timestamp formats are validated before the entire snapshot is applied. Timestamps include a timezone. Additional JSON attributes, such as session details, accompany the current reading. Payloads cannot override HA-owned entity identity or availability.

The endpoint accepts up to 512 distinct known reading keys per host and a 1 MiB request body. Duplicate keys or invalid readings reject the whole snapshot.

- HTTP 200 confirms an accepted batch and reports its reading count.
- HTTP 400 indicates an invalid snapshot or unsupported protocol version.
- HTTP 401 indicates missing or invalid HA authentication.
- HTTP 404 indicates an unconfigured or unloaded host.
- HTTP 413 indicates an oversized body.

The publisher verifies HTTPS certificates and treats redirects as errors. Error messages identify the status and affected entity; keep the final HA URL in the configuration.

## Development and validation

The integration is tested against Home Assistant 2026.4 and 2026.12. Its config flow supports the schema-library transition between those releases.

Run the sender tests in an environment with the monitor's requirements installed.

```sh
python -m unittest discover -s tests
```

Run the companion tests on a Linux host using Docker. The harness creates its own temporary HA configuration and authentication, connects from inside its test container, exercises the real config flow, HTTP API and registries, restarts the test instance, and removes the container and temporary configuration afterward.

```sh
python3 tests/companion/run_container_tests.py
python3 tests/companion/run_container_tests.py --image ghcr.io/home-assistant/home-assistant:2026.4.0
```

The suite tests the actual monitor sender, authentication failures, atomic validation, request limits, concurrent updates, new sensors, user-renamed entities, offline recovery, options reload, stable device/entity identities after a full restart, and cleanup after entry removal.

Validate the custom integration with Hassfest.

```sh
docker run --rm -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest:latest
```
