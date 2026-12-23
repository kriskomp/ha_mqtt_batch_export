# MQTT Batch Export

Home Assistant custom integration: one-way export of selected `sensor.*`, `select.*` and `input_number.*` entities to a remote MQTT broker (e.g. a second HA instance). State is sent 1:1 to `<alias>/<entity_id>` (retained), with MQTT Discovery so the entities appear on the receiving HA automatically. Entities are grouped; each group has its own interval and only changed values are sent. `unknown`/`unavailable` are not sent.

## Setup

`configuration.yaml`:
```yaml
mqtt_batch_export:
```

`/config/mqtt_batch_export.yaml`:
```yaml
alias: mha                       # source name, topic prefix and device name on the receiving HA
broker: {host: 100.x.x.x, port: 1883, username: mha, password: !secret mqtt_password, tls: false}
device:                          # optional, how this source appears as a device on the receiving HA
  model: HA Magnuszew            # description line of the device ("model"); default "HA <alias>"
  manufacturer: MQTT Batch Export  # default
  configuration_url: https://example.org  # optional link to the source HA
groups:
  pstryk: {interval: 60, entities: [sensor.pstryk_total_buy_cost]}
  inverter: {interval: 30, entities: [sensor.solax_...]}
```
`sw_version` of the device is the integration version. The file is the single source of truth and is reloaded automatically (~10 s) when it changes; an invalid file is ignored and the previous config keeps running.

**GUI:** Settings → Devices & services → Add integration → *MQTT Batch Export* (no line in `configuration.yaml` needed; the old `mqtt_batch_export:` line still works). *Configure* adds, edits and removes groups and sets the device info, and writes them to the same YAML file (comments and `!secret` are kept). Each source (own file, broker, alias) is a separate entry: *Add service* again creates `mqtt_batch_export_<alias>.yaml`. The broker password is set in the wizard and via *Configure → Broker password* (stored in `secrets.yaml`). Not editable in GUI: alias, host/port/username (edit the file).

`select` and `input_number` are read-only on the receiver (shown as `sensor`; `select` as enum with its options).

Not yet: alias/broker in GUI, writing back (commands), other domains, attributes, availability/heartbeat, tests.
