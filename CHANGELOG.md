# Changelog

## 2026.12.29.1
Topics, names and values of entities exported so far are unchanged.
- More entity types: `number`, `climate`, `input_select`, `input_text`, `input_datetime` (sensors on the receiving HA), `binary_sensor`, `switch`, `input_boolean` (binary sensors). Read-only, state only.
- A new option of a `select` is announced before the state that uses it.
- README: list of supported types, neutral examples.

## 2026.12.23.8
Topics, names and values of exported entities are unchanged.
- Less traffic: editing groups or device info keeps the connection and sends only what is new; after a lost connection only changed values are sent (everything if the broker has lost its data).
- An entity removed from the file is deleted from the broker and disappears from the receiving HA. Moving it to another group, disabling the service, an invalid file or a removed/renamed source delete nothing. Entities removed before this version are not cleaned up.
- New connectivity sensor `binary_sensor.<alias>_connection` on the receiving HA (topic `mqtt_batch_export/<alias>/status`); the entities keep their last value.
- README: installation buttons.

## 2026.12.23.7
Topics, entity names and values are unchanged.
- The GUI validates the whole file before saving; nothing is written if it would be invalid (e.g. a wrong device URL). Clear messages instead of a failed dialog for a broken file, changed alias, numeric group names, duplicate keys in `secrets.yaml`.
- *Configure → Broker connection*: address, port, username, password and TLS (replaces *Broker password*). The connection is tested before saving, with *Save anyway*; also when adding a broker.
- Repairs: invalid file, alias missing in the file, login rejected, no connection for 5 minutes. They disappear by themselves.
- Disabling a service stops its export, also with several brokers or with the `configuration.yaml` line. A source in the file without a service is exported only if that line is present.
- Changes in `secrets.yaml` are picked up automatically.
- Tests on Home Assistant in CI.

## 2026.12.23.6
- GUI saves change only the edited lines: the file's indentation is kept, entities are added/removed in place (comments stay), entity lists longer than 80 characters are written one per line (existing ones are expanded on the next save of that group).
- README: `sources:` example for several brokers, accurate list of what is not yet in the GUI.

## 2026.12.23.4
- Config flow: GUI on top of the YAML file (groups, device info, broker password), auto-reload on file change, *Back* in every options step. One YAML file for all brokers: top-level keys = main source (unchanged), extra brokers in an optional `sources:` list; one service per source, named after the device model (`HA <alias>` by default). Passwords stay `!secret` (an existing reference keeps its key; new ones go to `secrets.yaml` as `mqtt_batch_export_<alias>_password`). Removing a service drops its `sources:` entry (the main source is never removed). `configuration.yaml` line still works.

## 2026.11.30.1
- Export `select.*` (as enum sensor with options) and `input_number.*` (as sensor with unit), read-only.

## 2026.11.17.1
- Brand icon (`brand/icon.png`) and repo topics for HACS validation.

## 2026.11.12.1
- Repo ready for HACS default list: validate (HACS + hassfest) and release workflows, manifest key order.

## 2026.11.09.2
- Optional `device:` block (`manufacturer`, `model`, `configuration_url`); `sw_version` from integration version.

## 2026.11.09.1
- First release: batched export of selected `sensor.*` to a remote MQTT broker with discovery.
