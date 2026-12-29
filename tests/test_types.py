"""How each entity type appears on the receiving HA."""
import json

import pytest

from .conftest import FILE, MAIN, add_entry, running
from .test_export import tick


async def export(hass, cfg, entity, state, attributes):
    hass.states.async_set(entity, state, attributes)
    (cfg / FILE).write_text(MAIN.replace("[sensor.c]", f"[{entity}]"))
    await add_entry(hass)
    client = running()["src"]
    pub = dict(client.published)
    assert pub[f"src/{entity}"] == state
    topic = next(t for t, v in pub.items() if f'"src_{entity}"' in v)
    return client, topic, json.loads(pub[topic])


@pytest.mark.parametrize(
    ("entity", "state", "attributes", "node", "expected"),
    [
        # unchanged since the first versions: receivers rely on these names
        ("sensor.x", "1", {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"}, "x",
         {"unit_of_measurement": "W", "device_class": "power", "state_class": "measurement"}),
        ("select.x", "a", {"options": ["a", "b"]}, "select_x", {"device_class": "enum", "options": ["a", "b"]}),
        ("input_number.x", "5.0", {"unit_of_measurement": "%", "min": 0}, "input_number_x", {"unit_of_measurement": "%"}),
        ("number.x", "100", {"unit_of_measurement": "W", "device_class": "power", "step": 1}, "number_x",
         {"unit_of_measurement": "W", "device_class": "power"}),
        ("climate.x", "heat", {"hvac_modes": ["off", "heat"], "temperature": 21}, "climate_x", {}),
        ("input_select.x", "a", {"options": ["a", "b"]}, "input_select_x", {"device_class": "enum", "options": ["a", "b"]}),
        ("input_text.x", "abc", {"mode": "text"}, "input_text_x", {}),
        ("input_datetime.x", "2026-01-01 10:00:00", {"has_date": True}, "input_datetime_x", {}),
    ],
)
async def test_sensors(hass, cfg, entity, state, attributes, node, expected):
    _, topic, config = await export(hass, cfg, entity, state, attributes)
    assert topic == f"homeassistant/sensor/src_{node}/config"
    assert config.pop("default_entity_id") == "sensor.src_x"
    for key in ("name", "unique_id", "state_topic", "device"):
        config.pop(key)
    assert config == expected


@pytest.mark.parametrize(
    ("entity", "device_class", "expected"),
    [
        ("binary_sensor.x", "door", "door"),
        ("switch.x", "outlet", None),  # not a binary sensor class
        ("input_boolean.x", None, None),
    ],
)
async def test_binary_sensors(hass, cfg, entity, device_class, expected):
    _, topic, config = await export(hass, cfg, entity, "on", {"device_class": device_class})
    assert topic == f"homeassistant/binary_sensor/src_{entity.replace('.', '_')}/config"
    assert config["default_entity_id"] == "binary_sensor.src_x"
    assert (config["payload_on"], config["payload_off"]) == ("on", "off")
    assert config.get("device_class") == expected


async def test_removed_switch_uses_the_same_topic(hass, cfg):
    client, topic, _ = await export(hass, cfg, "switch.x", "on", {})
    client.take()
    (cfg / FILE).write_text(MAIN)
    await tick(hass)
    assert [t for t, v in client.take() if not v] == [topic, "src/switch.x"]


async def test_new_option_is_announced_before_the_state(hass, cfg):
    client, topic, _ = await export(hass, cfg, "input_select.x", "a", {"options": ["a", "b"]})
    client.take()
    hass.states.async_set("input_select.x", "c", {"options": ["a", "b", "c"]})
    await hass.async_block_till_done()
    await tick(hass, 31)
    assert [t for t, _ in client.take()] == [topic, "src/input_select.x"]
