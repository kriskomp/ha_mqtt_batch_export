"""Config and options flow: the file changes only where it should, or not at all."""
import difflib

import pytest

from custom_components.mqtt_batch_export import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from .conftest import FILE, MAIN, SECRETS, FakeClient, add_entry, running


async def step(hass, entry, name, data=None):
    """Open Configure, pick a menu item and submit the form."""
    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    if result["type"] is FlowResultType.ABORT:
        return result
    result = await flow.async_configure(result["flow_id"], {"next_step_id": name})
    if data is not None:
        result = await flow.async_configure(result["flow_id"], data)
    await hass.async_block_till_done()
    return result


def diff(cfg) -> list[str]:
    new = (cfg / FILE).read_text()
    lines = difflib.unified_diff(MAIN.splitlines(), new.splitlines(), n=0, lineterm="")
    return [ln for ln in lines if ln[:3] not in ("---", "+++") and ln[0] != "@"]


BROKER = {"host": "192.0.2.1", "port": 1883, "username": "mha", "tls": False}


async def test_edit_group_changes_one_line(hass, cfg):
    entry = await add_entry(hass)
    result = await step(hass, entry, "edit_group", {"group": "one"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"interval": 60, "entities": ["sensor.a", "sensor.b", "sensor.c"]}
    )
    assert result["type"] is FlowResultType.MENU
    assert diff(cfg) == ["+    - sensor.c"]


async def test_add_and_remove_group(hass, cfg):
    entry = await add_entry(hass)
    data = {"name": "three", "interval": 5, "entities": ["sensor.a"]}
    assert (await step(hass, entry, "add_group", data))["type"] is FlowResultType.MENU
    assert diff(cfg) == ["+  three:", "+    interval: 5", "+    entities: [sensor.a]"]
    assert (await step(hass, entry, "add_group", data))["errors"] == {"name": "name_exists"}
    await step(hass, entry, "remove_group", {"group": "three"})
    assert diff(cfg) == []


async def test_group_named_with_a_number(hass, cfg):
    (cfg / FILE).write_text(MAIN.replace("  two:", "  2:"))
    entry = await add_entry(hass)
    result = await step(hass, entry, "edit_group", {"group": "2"})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"interval": 10, "entities": ["sensor.c"]}
    )
    assert result["type"] is FlowResultType.MENU
    assert "  2:\n    interval: 10\n" in (cfg / FILE).read_text()
    await step(hass, entry, "remove_group", {"group": "2"})
    assert "  2:" not in (cfg / FILE).read_text()


async def test_bad_url_is_not_saved_and_can_be_fixed(hass, cfg):
    entry = await add_entry(hass)
    data = {"model": "HA Test", "configuration_url": "example.org"}
    result = await step(hass, entry, "device", data)
    assert result["errors"] == {"configuration_url": "bad_configuration_url"}
    assert (cfg / FILE).read_text() == MAIN
    assert not (cfg / f"{FILE}.tmp").exists()
    # a file already broken this way by an older version is fixed from the same form
    (cfg / FILE).write_text(MAIN.replace("device:\n", "device:\n  configuration_url: example.org\n"))
    data["configuration_url"] = "https://example.org"
    assert (await step(hass, entry, "device", data))["type"] is FlowResultType.MENU
    assert diff(cfg) == ["+  configuration_url: https://example.org"]


@pytest.mark.parametrize(
    ("text", "reason"),
    [("alias: [", "file_invalid"), (MAIN.replace("alias: mha", "alias: x"), "alias_missing")],
)
async def test_unusable_file_ends_the_dialog(hass, cfg, text, reason):
    entry = await add_entry(hass)
    (cfg / FILE).write_text(text)
    result = await step(hass, entry, "device")
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, reason)


async def test_change_password_keeps_the_secret_name(hass, cfg):
    entry = await add_entry(hass)
    result = await step(hass, entry, "broker", BROKER | {"password": "n:#1"})
    assert result["type"] is FlowResultType.MENU
    assert diff(cfg) == []
    assert (cfg / "secrets.yaml").read_text() == SECRETS.replace("old", "n:#1")
    assert running()["mha"].login == ("mha", "n:#1")


async def test_change_address_without_password(hass, cfg):
    entry = await add_entry(hass)
    await step(hass, entry, "broker", BROKER | {"host": "192.0.2.9", "port": 8883, "tls": True})
    assert sorted(diff(cfg)) == ["+  host: 192.0.2.9", "+  port: 8883", "+  tls: true", "-  host: 192.0.2.1"]
    assert (cfg / "secrets.yaml").read_text() == SECRETS
    assert running()["mha"].host == "192.0.2.9"
    assert running()["mha"].login == ("mha", "old")


async def test_duplicate_key_in_secrets(hass, cfg):
    entry = await add_entry(hass)
    broken = SECRETS + "my_password: other\n"
    (cfg / "secrets.yaml").write_text(broken)
    result = await step(hass, entry, "broker", BROKER | {"password": "new"})
    assert result["errors"] == {"base": "secrets_invalid"}
    assert result["description_placeholders"]["error"] == "line 4: duplicate key"
    assert (cfg / "secrets.yaml").read_text() == broken
    assert diff(cfg) == []


async def new_broker(hass, data):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    if result["type"] is FlowResultType.FORM:
        result = await flow.async_configure(result["flow_id"], data)
        await hass.async_block_till_done()
    return result


NEW = {"alias": "b2", "host": "192.0.2.2", "port": 1883, "username": "u", "password": "p", "tls": False}


async def test_new_broker(hass, cfg):
    await add_entry(hass)
    old = running()["mha"]
    FakeClient.codes["192.0.2.2"] = None
    result = await new_broker(hass, NEW)
    assert result["errors"] == {"base": "cannot_connect"}
    assert diff(cfg) == [] and (cfg / "secrets.yaml").read_text() == SECRETS
    result = await hass.config_entries.flow.async_configure(result["flow_id"], NEW | {"force": True})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "HA b2"
    assert "+    password: !secret mqtt_batch_export_b2_password" in diff(cfg)
    assert all(ln.startswith("+") for ln in diff(cfg))
    assert "mqtt_batch_export_b2_password: p\n" in (cfg / "secrets.yaml").read_text()
    assert running()["mha"] is old


@pytest.mark.parametrize(
    ("change", "errors"),
    [
        ({"alias": "mha"}, {"alias": "alias_exists"}),
        ({"alias": "a__b"}, {"alias": "bad_alias"}),
        ({"password": ""}, {"password": "password_required"}),
    ],
)
async def test_new_broker_errors(hass, cfg, change, errors):
    await add_entry(hass)
    assert (await new_broker(hass, NEW | change))["errors"] == errors
    assert diff(cfg) == []


async def test_new_broker_with_broken_file(hass, cfg):
    await add_entry(hass)
    (cfg / FILE).write_text("alias: [")
    result = await new_broker(hass, NEW)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "file_invalid")


async def test_first_broker_creates_the_files(hass, cfg):
    (cfg / FILE).unlink()
    (cfg / "secrets.yaml").unlink()
    result = await new_broker(hass, NEW)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (cfg / FILE).read_text().startswith("alias: b2\n")
    assert (cfg / "secrets.yaml").read_text() == "mqtt_batch_export_b2_password: p\n"


async def test_adopt_source_from_file(hass, cfg):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "adopt"})
    result = await flow.async_configure(result["flow_id"], {"alias": "mha"})
    await hass.async_block_till_done()
    assert result["title"] == "HA Test"
    assert set(running()) == {"mha"}
    assert diff(cfg) == []
