# Changelog

## 2026.12.23.7
- GUI saves keep the file's indentation (no reindenting of untouched groups); long entity lists (> 80 chars) are written one per line, short ones stay `[a, b]`.

## 2026.12.23.6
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
