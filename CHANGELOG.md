# Changelog

## 2026.12.23.1
- Config flow: groups and device info editable in the GUI, written to `mqtt_batch_export.yaml` (YAML stays the source of truth, `configuration.yaml` line still works).
- File changes are picked up automatically; unchanged config does not reconnect.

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
