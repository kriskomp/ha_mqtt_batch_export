"""Exporter life cycle: file errors, Repairs, enabling and disabling services."""
from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.mqtt_batch_export import DOMAIN, OFFLINE_AFTER
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import FILE, MAIN, SECOND, SECRETS, FakeClient, add_entry, running


def issues(hass) -> set[str]:
    return {i for d, i in ir.async_get(hass).issues if d == DOMAIN}


async def tick(hass, seconds=11):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_payload_format(hass, cfg):
    await add_entry(hass)
    pub = dict(running()["mha"].published)
    assert {t: v for t, v in pub.items() if t.startswith("mha/")} == {
        "mha/sensor.a": "1",
        "mha/sensor.b": "1",
        "mha/sensor.c": "1",
    }
    assert '"unique_id": "mha_sensor.a"' in pub["homeassistant/sensor/mha_a/config"]
    assert running()["mha"].login == ("mha", "old")


async def test_yaml_line_only(hass, cfg):
    assert await async_setup_component(hass, DOMAIN, {DOMAIN: None})
    await hass.async_block_till_done()
    assert set(running()) == {"mha"}


async def test_broken_file_is_reported_and_export_continues(hass, cfg):
    await add_entry(hass)
    client = running()["mha"]
    (cfg / FILE).write_text(MAIN + "  bad: [\n")
    await tick(hass)
    assert issues(hass) == {f"file_invalid_{FILE}"}
    assert running() == {"mha": client}
    (cfg / FILE).write_text(MAIN + "# comment\n")
    await tick(hass)
    assert not issues(hass)
    assert running() == {"mha": client}  # comments only: no reconnect


async def test_error_text_never_quotes_the_file(hass, cfg):
    (cfg / FILE).write_text(MAIN.replace("!secret my_password", "TopSecret: x: ["))
    await add_entry(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"file_invalid_{FILE}")
    assert "TopSecret" not in issue.translation_placeholders["error"]


async def test_alias_changed_in_file(hass, cfg):
    entry = await add_entry(hass)
    (cfg / FILE).write_text(MAIN.replace("alias: mha", "alias: new"))
    await tick(hass)
    assert issues(hass) == {"alias_missing_mha"}
    assert not running()
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not issues(hass)


async def test_auth_failure(hass, cfg):
    FakeClient.codes["192.0.2.1"] = 135
    await add_entry(hass)
    assert issues(hass) == {"auth_failed_mha"}
    FakeClient.codes.clear()
    (cfg / "secrets.yaml").write_text(SECRETS.replace("old", "new"))  # picked up by itself
    await tick(hass)
    assert not issues(hass)
    assert running()["mha"].login == ("mha", "new")


async def test_offline_reported_after_a_while(hass, cfg):
    await add_entry(hass)
    client = running()["mha"]
    client.on_disconnect(client, None, None, None)
    client.answer(135)  # broker restarting: refuses for a moment
    await hass.async_block_till_done()
    assert not issues(hass)
    await tick(hass, OFFLINE_AFTER + 1)
    assert issues(hass) == {"auth_failed_mha"}
    client.answer(0)
    await hass.async_block_till_done()
    assert not issues(hass)


async def test_unreachable(hass, cfg):
    FakeClient.codes["192.0.2.1"] = None
    await add_entry(hass)
    assert not issues(hass)
    await tick(hass, OFFLINE_AFTER + 1)
    assert issues(hass) == {"cannot_connect_mha"}


async def test_disable_stops_only_its_source(hass, cfg):
    (cfg / FILE).write_text(MAIN + SECOND)
    entry = await add_entry(hass)
    await add_entry(hass, "b2")
    assert set(running()) == {"mha", "b2"}
    other = running()["b2"]
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert running() == {"b2": other}
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert set(running()) == {"mha", "b2"}


async def test_disable_with_yaml_line_and_broken_file(hass, cfg):
    entry = await add_entry(hass, yaml_line=True)
    (cfg / FILE).write_text("alias: [")
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert not running()


async def test_disabled_entry_with_yaml_line_at_start(hass, cfg):
    await add_entry(hass, yaml_line=True, disabled_by=ConfigEntryDisabler.USER)
    assert not running()


async def test_remove_service(hass, cfg):
    (cfg / FILE).write_text(MAIN + SECOND)
    main = await add_entry(hass)
    second = await add_entry(hass, "b2")
    await hass.config_entries.async_remove(second.entry_id)
    await hass.async_block_till_done()
    assert set(running()) == {"mha"}
    assert (cfg / FILE).read_text() == MAIN
    await hass.config_entries.async_remove(main.entry_id)
    await hass.async_block_till_done()
    assert not running()
    assert (cfg / FILE).read_text() == MAIN


async def test_migration_from_first_version(hass, cfg):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(domain=DOMAIN, version=1, data={})
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert entry.version == 3 and entry.data["alias"] == "mha" and entry.title == "HA Test"
    assert set(running()) == {"mha"}
