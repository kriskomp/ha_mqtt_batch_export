"""What goes to the broker: only changes, removed entities, connection state."""
import json

from pytest_homeassistant_custom_component.common import flush_store

from custom_components.mqtt_batch_export import DOMAIN
from homeassistant.config_entries import ConfigEntryDisabler

from .conftest import FILE, MAIN, FakeClient, add_entry, running
from .test_export import tick

STATUS = "mqtt_batch_export/src/status"
STORE = f"{DOMAIN}.published"


async def stored(hass, hass_storage) -> list[str]:
    await flush_store(hass.data[DOMAIN]["managers"][FILE]._store)
    return sorted(hass_storage[STORE]["data"]["src"]["entities"])


async def test_adding_an_entity_sends_only_that_entity(hass, cfg):
    hass.states.async_set("sensor.n", "5")
    await add_entry(hass)
    client = running()["src"]
    client.take()
    (cfg / FILE).write_text(MAIN.replace("[sensor.c]", "[sensor.c, sensor.n]"))
    await tick(hass)
    assert running() == {"src": client}
    assert [t for t, _ in client.take()] == ["homeassistant/sensor/src_n/config", "src/sensor.n"]
    hass.states.async_set("sensor.n", "6")
    await hass.async_block_till_done()
    await tick(hass, 31)
    assert client.take() == [("src/sensor.n", "6")]


async def test_moving_to_another_group_sends_nothing(hass, cfg):
    await add_entry(hass)
    client = running()["src"]
    client.take()
    moved = MAIN.replace("    - sensor.b\n", "").replace("[sensor.c]", "[sensor.c, sensor.b]")
    (cfg / FILE).write_text(moved)
    await tick(hass)
    assert client.take() == []


async def test_removed_entity_is_deleted_from_the_broker(hass, cfg, hass_storage):
    await add_entry(hass)
    client = running()["src"]
    assert await stored(hass, hass_storage) == ["sensor.a", "sensor.b", "sensor.c"]
    client.take()
    (cfg / FILE).write_text(MAIN.replace("    - sensor.b\n", ""))
    await tick(hass)
    assert client.take() == [("homeassistant/sensor/src_b/config", ""), ("src/sensor.b", "")]
    assert await stored(hass, hass_storage) == ["sensor.a", "sensor.c"]


async def test_removal_waits_for_the_broker(hass, cfg, hass_storage):
    await add_entry(hass)
    client = running()["src"]
    client.ack = False
    (cfg / FILE).write_text(MAIN.replace("    - sensor.b\n", ""))
    await tick(hass)
    client.on_disconnect(client, None, None, None)
    client.take()
    client.ack = True
    client.answer(0, session_present=True)
    await hass.async_block_till_done()
    assert ("src/sensor.b", "") in client.take()  # not confirmed before, so repeated
    await hass.async_block_till_done()  # the confirmation comes from another thread
    assert await stored(hass, hass_storage) == ["sensor.a", "sensor.c"]


async def test_entity_removed_while_ha_was_off(hass, cfg, hass_storage):
    target = "192.0.2.1:1883/homeassistant"
    entities = {"sensor.a": None, "select.gone": None}
    hass_storage[STORE] = {
        "version": 1,
        "key": STORE,
        "data": {"src": {"target": target, "entities": entities}},
    }
    await add_entry(hass)
    pub = running()["src"].take()
    assert ("homeassistant/sensor/src_select_gone/config", "") in pub
    assert [t for t, v in pub if t.startswith("src/") and not v] == ["src/select.gone"]


async def test_nothing_is_deleted_by_accident(hass, cfg):
    entry = await add_entry(hass)
    client = running()["src"]
    client.take()
    (cfg / FILE).write_text("alias: [")
    await tick(hass)
    (cfg / FILE).write_text(MAIN.replace("alias: src", "alias: other"))
    await tick(hass)
    (cfg / FILE).write_text(MAIN)
    await tick(hass)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert not [t for c in FakeClient.instances for t, v in c.published if not v]


async def test_reconnect_sends_only_changes(hass, cfg):
    await add_entry(hass)
    client = running()["src"]
    client.on_disconnect(client, None, None, None)
    await hass.async_block_till_done()
    client.take()
    hass.states.async_set("sensor.a", "2")
    hass.states.async_set("sensor.b", "unavailable")
    client.answer(0, session_present=True)
    await hass.async_block_till_done()
    assert client.take() == [(STATUS, "online"), ("src/sensor.a", "2")]


async def test_everything_again_when_the_broker_lost_its_data(hass, cfg):
    await add_entry(hass)
    client = running()["src"]
    first = client.take()
    client.on_disconnect(client, None, None, None)
    client.answer(0, session_present=False)
    await hass.async_block_till_done()
    assert client.take() == first


async def test_connection_sensor(hass, cfg):
    entry = await add_entry(hass)
    client = running()["src"]
    pub = dict(client.published)
    assert client.will == (STATUS, "offline") and pub[STATUS] == "online"
    config = json.loads(pub["homeassistant/binary_sensor/src_connection/config"])
    assert config["state_topic"] == STATUS
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert client.published[-1] == (STATUS, "offline")


async def test_new_device_info_updates_only_discovery(hass, cfg):
    await add_entry(hass)
    client = running()["src"]
    client.take()
    (cfg / FILE).write_text(MAIN.replace("HA Test", "HA New"))
    await tick(hass)
    pub = client.take()
    assert len(pub) == 4 and all(t.endswith("/config") and "HA New" in v for t, v in pub)
