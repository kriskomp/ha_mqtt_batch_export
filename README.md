# MQTT Batch Export

Home Assistant custom integration: one-way export of selected entities to a remote MQTT broker (e.g. a second HA instance). State is sent 1:1 to `<alias>/<entity_id>` (retained), with MQTT Discovery so the entities appear on the receiving HA automatically. Entities are grouped; each group has its own interval and only changed values are sent, also after a lost connection. `unknown`/`unavailable` are not sent.

## Supported entities

| Source | On the receiving HA |
|---|---|
| `sensor`, `number`, `select`, `climate`, `input_number`, `input_select`, `input_text`, `input_datetime` | `sensor.<alias>_<name>` |
| `binary_sensor`, `switch`, `input_boolean` | `binary_sensor.<alias>_<name>` |

Everything is read-only there. Only the state is sent, no attributes: `climate` gives the mode (e.g. `heat`), not the temperatures. Clearing an `input_text` is not sent, the last text stays.

## Installation

1. [![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=kriskomp&repository=ha_mqtt_batch_export&category=integration) → *Download*, then restart Home Assistant.
2. [![Open your Home Assistant instance and start setting up MQTT Batch Export.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=mqtt_batch_export)

Install it on the *sending* HA only; the receiving one needs just the MQTT integration. Requires [HACS](https://hacs.xyz). Without it, copy `custom_components/mqtt_batch_export` to `/config/custom_components/`.

## Configuration

`configuration.yaml` (only if you do not use the GUI, see below):
```yaml
mqtt_batch_export:
```

`/config/mqtt_batch_export.yaml`:
```yaml
alias: cabin                     # source name, topic prefix and device name on the receiving HA
broker: {host: 192.0.2.10, port: 1883, username: cabin, password: !secret mqtt_password, tls: false}
device:                          # optional, how this source appears as a device on the receiving HA
  model: Holiday cabin           # description line of the device ("model"); default "HA <alias>"
  manufacturer: MQTT Batch Export  # default
  configuration_url: https://example.org  # optional link to the source HA
groups:
  energy: {interval: 60, entities: [sensor.energy_total, switch.boiler]}
  battery: {interval: 30, entities: [sensor.battery_level, number.battery_power]}
```
`sw_version` of the device is the integration version. The file is the single source of truth and is reloaded automatically (~10 s) when it changes; an invalid file is ignored and the previous config keeps running.

Several brokers: one file. Top-level keys are the main source (as above); additional brokers go to an optional `sources:` list (each entry has the same keys: `alias`, `broker`, `groups`, ...). Aliases must be unique. Entities are sent only to the broker of the source whose group lists them.
```yaml
sources:
  - alias: backup
    broker: {host: 10.0.0.5, username: ha, password: !secret mqtt_batch_export_backup_password}
    groups:
      all: {interval: 300, entities: [sensor.energy_total]}
```

**GUI:** Settings → Devices & services → Add integration → *MQTT Batch Export*. One service per source (named after the device model). *Configure* adds, edits and removes groups, sets device info and the broker connection, and writes to the same YAML file (comments, `!secret` and indentation are kept; entity lists longer than 80 characters are written one per line). The file is validated and the connection tested before saving. *Add service* adopts a source already in the file or appends a new broker to `sources:`. The password is stored in `secrets.yaml`; an existing `!secret` reference keeps its key. Removing a service removes its `sources:` entry (the main source stays in the file).

The `mqtt_batch_export:` line in `configuration.yaml` is not needed with the GUI. If present, it exports the sources of the file that have no service; a source with a service follows the service (disabled = not exported).

**Removing and connection state:** an entity removed from the file is deleted from the broker and from the receiving HA. Moving it to another group, disabling the service, an invalid file or a removed/renamed source delete nothing. `binary_sensor.<alias>_connection` on the receiving HA shows whether the source is connected (topic `mqtt_batch_export/<alias>/status`, outside `<alias>/#`); the entities keep their last value.

**Problems** (invalid file, alias missing in the file, login rejected, no connection for 5 minutes) are shown in Settings → Repairs and disappear when solved.

Not yet: changing the alias in GUI, writing back (commands), attributes, other entity types.
