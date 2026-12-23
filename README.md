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

Several brokers: one file. Top-level keys are the main source (as above); additional brokers go to an optional `sources:` list (each entry has the same keys: `alias`, `broker`, `groups`, ...). Aliases must be unique. Entities are sent only to the broker of the source whose group lists them.
```yaml
sources:
  - alias: backup
    broker: {host: 10.0.0.5, username: ha, password: !secret mqtt_batch_export_backup_password}
    groups:
      all: {interval: 300, entities: [sensor.pstryk_total_buy_cost]}
```

**GUI:** Settings → Devices & services → Add integration → *MQTT Batch Export* (no line in `configuration.yaml` needed; the old `mqtt_batch_export:` line still works). One service per source (named after the device model). *Configure* adds, edits and removes groups, sets device info and the broker password, and writes to the same YAML file (comments, `!secret` and indentation are kept; entity lists longer than 80 characters are written one per line). *Add service* adopts a source already in the file or appends a new broker to `sources:`. The password is stored in `secrets.yaml`; an existing `!secret` reference keeps its key. Removing a service removes its `sources:` entry (the main source stays in the file). Not editable in GUI: alias, host/port/username (edit the file).

Not yet: editing alias/broker settings of an existing source in GUI, writing back (commands), other domains, attributes, availability/heartbeat, tests.
