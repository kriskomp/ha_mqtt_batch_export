"""Config flow: GUI on top of mqtt_batch_export.yaml (the file stays the source of truth)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import CONFIG_FILE, DOMAIN, DOMAINS
from . import file_edit

TITLE = "MQTT Batch Export"
ENTITIES = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=list(DOMAINS), multiple=True)
)
INTERVAL = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1, max=86400, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="s"
    )
)


def _group_select(names: list[str], multiple: bool = False) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=names, multiple=multiple)
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return OptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        path = self.hass.config.path(CONFIG_FILE)
        if await self.hass.async_add_executor_job(Path(path).exists):
            if user_input is not None:
                return self.async_create_entry(title=TITLE, data={})
            return self.async_show_form(
                step_id="user", description_placeholders={"file": CONFIG_FILE}
            )
        return await self.async_step_new()

    async def async_step_new(self, user_input: dict[str, Any] | None = None):
        """No file yet: create a minimal one. The password stays a !secret reference."""
        if user_input is not None:
            lines = [
                f"alias: {json.dumps(user_input['alias'])}",
                "broker:",
                f"  host: {json.dumps(user_input['host'])}",
                f"  port: {int(user_input['port'])}",
            ]
            if user_input.get("username"):
                lines.append(f"  username: {json.dumps(user_input['username'])}")
                lines.append("  password: !secret mqtt_password")
            lines.append(f"  tls: {'true' if user_input['tls'] else 'false'}")
            lines.append("groups: {}")
            path = self.hass.config.path(CONFIG_FILE)
            await self.hass.async_add_executor_job(
                Path(path).write_text, "\n".join(lines) + "\n", "utf-8"
            )
            return self.async_create_entry(title=TITLE, data={})
        return self.async_show_form(
            step_id="new",
            data_schema=vol.Schema(
                {
                    vol.Required("alias"): str,
                    vol.Required("host"): str,
                    vol.Required("port", default=1883): int,
                    vol.Optional("username"): str,
                    vol.Required("tls", default=False): bool,
                }
            ),
        )


class OptionsFlow(config_entries.OptionsFlow):
    """Edits groups and the device block in the YAML file; the exporter reloads itself."""

    def __init__(self) -> None:
        self._group: str | None = None

    @property
    def _path(self) -> str:
        return self.hass.config.path(CONFIG_FILE)

    async def _save(self, change) -> None:
        await self.hass.async_add_executor_job(file_edit.edit, self._path, change)
        manager = self.hass.data.get(DOMAIN, {}).get("manager")
        if manager:
            await manager.async_reload()

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_group", "edit_group", "remove_group", "device"],
        )

    async def async_step_add_group(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input["name"].strip()
            existing = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
            if not name or name in existing:
                errors["name"] = "name_exists"
            else:
                def change(data):
                    data["groups"][name] = {
                        "interval": int(user_input["interval"]),
                        "entities": file_edit.flow_list(user_input["entities"]),
                    }

                await self._save(change)
                return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="add_group",
            data_schema=vol.Schema(
                {
                    vol.Required("name"): str,
                    vol.Required("interval", default=60): INTERVAL,
                    vol.Required("entities", default=[]): ENTITIES,
                }
            ),
            errors=errors,
        )

    async def async_step_edit_group(self, user_input: dict[str, Any] | None = None):
        groups = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            self._group = user_input["group"]
            return await self.async_step_edit_group_form()
        return self.async_show_form(
            step_id="edit_group",
            data_schema=vol.Schema({vol.Required("group"): _group_select(list(groups))}),
        )

    async def async_step_edit_group_form(self, user_input: dict[str, Any] | None = None):
        name = self._group
        if user_input is not None:
            def change(data):
                g = data["groups"][name]
                g["interval"] = int(user_input["interval"])
                g["entities"] = file_edit.flow_list(user_input["entities"])

            await self._save(change)
            return self.async_create_entry(data={})
        current = (await self.hass.async_add_executor_job(file_edit.read_groups, self._path))[name]
        return self.async_show_form(
            step_id="edit_group_form",
            data_schema=vol.Schema(
                {
                    vol.Required("interval", default=current["interval"]): INTERVAL,
                    vol.Required("entities", default=current["entities"]): ENTITIES,
                }
            ),
            description_placeholders={"group": name},
        )

    async def async_step_remove_group(self, user_input: dict[str, Any] | None = None):
        groups = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            def change(data):
                for n in user_input["groups"]:
                    data["groups"].pop(n, None)

            await self._save(change)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="remove_group",
            data_schema=vol.Schema(
                {vol.Required("groups"): _group_select(list(groups), multiple=True)}
            ),
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            def change(data):
                dev = data.get("device")
                if dev is None:
                    dev = data["device"] = {}
                for key in ("manufacturer", "model", "configuration_url"):
                    val = (user_input.get(key) or "").strip()
                    if val:
                        dev[key] = val
                    else:
                        dev.pop(key, None)
                if not dev:
                    data.pop("device", None)

            await self._save(change)
            return self.async_create_entry(data={})
        cur = await self.hass.async_add_executor_job(file_edit.read_device, self._path)
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Optional("manufacturer", description={"suggested_value": cur.get("manufacturer")}): str,
                    vol.Optional("model", description={"suggested_value": cur.get("model")}): str,
                    vol.Optional("configuration_url", description={"suggested_value": cur.get("configuration_url")}): str,
                }
            ),
        )
