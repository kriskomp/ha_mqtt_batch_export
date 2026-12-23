"""Config flow: GUI on top of mqtt_batch_export.yaml (the file stays the source of truth)."""
from __future__ import annotations

import json
import re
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
PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)
INTERVAL = selector.NumberSelector(
    selector.NumberSelectorConfig(
        min=1, max=86400, step=1, mode=selector.NumberSelectorMode.BOX, unit_of_measurement="s"
    )
)


BACK = "__back"


def _group_select(names: list[str], back_label: str | None = None, multiple: bool = False):
    options = [{"value": n, "label": n} for n in names]
    if back_label:
        options.append({"value": BACK, "label": back_label})
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, multiple=multiple)
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return OptionsFlow()

    def _used_files(self) -> set[str]:
        return {e.data.get("file") for e in self._async_current_entries()}

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Existing default file not yet used by an entry: offer it, else create a new file."""
        path = self.hass.config.path(CONFIG_FILE)
        if CONFIG_FILE not in self._used_files() and await self.hass.async_add_executor_job(
            Path(path).exists
        ):
            if user_input is not None:
                return await self._create(CONFIG_FILE)
            return self.async_show_form(
                step_id="user", description_placeholders={"file": CONFIG_FILE}
            )
        return await self.async_step_new()

    async def _create(self, file: str):
        await self.async_set_unique_id(file)
        self._abort_if_unique_id_configured()
        path = self.hass.config.path(file)
        _, title = await self.hass.async_add_executor_job(file_edit.read_meta, path)
        return self.async_create_entry(title=title, data={"file": file})

    async def async_step_new(self, user_input: dict[str, Any] | None = None):
        """New source: create its own YAML file. The password stays a !secret reference."""
        errors: dict[str, str] = {}
        if user_input is not None:
            alias = user_input["alias"].strip().lower()
            if not re.fullmatch(r"[a-z0-9_]+", alias):
                errors["alias"] = "bad_alias"
            elif user_input.get("username") and not user_input.get("password"):
                errors["password"] = "password_required"
            else:
                file = (
                    CONFIG_FILE
                    if CONFIG_FILE not in self._used_files()
                    and not await self.hass.async_add_executor_job(
                        Path(self.hass.config.path(CONFIG_FILE)).exists
                    )
                    else f"mqtt_batch_export_{alias}.yaml"
                )
                path = self.hass.config.path(file)
                if await self.hass.async_add_executor_job(Path(path).exists):
                    errors["alias"] = "file_exists"
                else:
                    lines = [
                        f"alias: {alias}",
                        "broker:",
                        f"  host: {json.dumps(user_input['host'])}",
                        f"  port: {int(user_input['port'])}",
                    ]
                    if user_input.get("username"):
                        key = f"mqtt_batch_export_{alias}_password"
                        lines.append(f"  username: {json.dumps(user_input['username'])}")
                        lines.append(f"  password: !secret {key}")
                        await self.hass.async_add_executor_job(
                            file_edit.set_secret,
                            self.hass.config.path("secrets.yaml"),
                            key,
                            user_input["password"],
                        )
                    lines.append(f"  tls: {'true' if user_input['tls'] else 'false'}")
                    lines.append("groups: {}")
                    await self.hass.async_add_executor_job(
                        Path(path).write_text, "\n".join(lines) + "\n", "utf-8"
                    )
                    return await self._create(file)
        return self.async_show_form(
            step_id="new",
            data_schema=vol.Schema(
                {
                    vol.Required("alias"): str,
                    vol.Required("host"): str,
                    vol.Required("port", default=1883): int,
                    vol.Optional("username"): str,
                    vol.Optional("password"): PASSWORD,
                    vol.Required("tls", default=False): bool,
                }
            ),
            errors=errors,
        )


class OptionsFlow(config_entries.OptionsFlow):
    """Edits groups and the device block in the YAML file; the exporter reloads itself."""

    def __init__(self) -> None:
        self._group: str | None = None

    @property
    def _file(self) -> str:
        return self.config_entry.data["file"]

    @property
    def _path(self) -> str:
        return self.hass.config.path(self._file)

    @property
    def _back(self) -> str:
        return "← Wstecz" if self.hass.config.language.startswith("pl") else "← Back"

    async def _save(self, change) -> None:
        await self.hass.async_add_executor_job(file_edit.edit, self._path, change)
        manager = self.hass.data.get(DOMAIN, {}).get("managers", {}).get(self._file)
        if manager:
            await manager.async_reload()

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_group", "edit_group", "remove_group", "device", "password", "done"],
        )

    async def async_step_done(self, user_input: dict[str, Any] | None = None):
        return self.async_create_entry(data={})

    async def async_step_add_group(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()
            name = (user_input.get("name") or "").strip()
            entities = user_input.get("entities") or []
            existing = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
            if not name or name in existing:
                errors["name"] = "name_exists"
            if not entities:
                errors["entities"] = "no_entities"
            if not errors:
                def change(data):
                    data["groups"][name] = {
                        "interval": int(user_input["interval"]),
                        "entities": file_edit.flow_list(entities),
                    }

                await self._save(change)
                return await self.async_step_init()
        return self.async_show_form(
            step_id="add_group",
            data_schema=vol.Schema(
                {
                    vol.Optional("name"): str,
                    vol.Required("interval", default=60): INTERVAL,
                    vol.Optional("entities", default=[]): ENTITIES,
                    vol.Optional("back", default=False): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_edit_group(self, user_input: dict[str, Any] | None = None):
        groups = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            if user_input["group"] == BACK:
                return await self.async_step_init()
            self._group = user_input["group"]
            return await self.async_step_edit_group_form()
        return self.async_show_form(
            step_id="edit_group",
            data_schema=vol.Schema({vol.Required("group"): _group_select(list(groups), self._back)}),
        )

    async def async_step_edit_group_form(self, user_input: dict[str, Any] | None = None):
        name = self._group
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()

            def change(data):
                g = data["groups"][name]
                g["interval"] = int(user_input["interval"])
                g["entities"] = file_edit.flow_list(user_input["entities"])

            await self._save(change)
            return await self.async_step_init()
        current = (await self.hass.async_add_executor_job(file_edit.read_groups, self._path))[name]
        return self.async_show_form(
            step_id="edit_group_form",
            data_schema=vol.Schema(
                {
                    vol.Required("interval", default=current["interval"]): INTERVAL,
                    vol.Required("entities", default=current["entities"]): ENTITIES,
                    vol.Optional("back", default=False): bool,
                }
            ),
            description_placeholders={"group": name},
        )

    async def async_step_remove_group(self, user_input: dict[str, Any] | None = None):
        groups = await self.hass.async_add_executor_job(file_edit.read_groups, self._path)
        if not groups:
            return self.async_abort(reason="no_groups")
        if user_input is not None:
            name = user_input["group"]
            if name == BACK:
                return await self.async_step_init()

            def change(data):
                data["groups"].pop(name, None)

            await self._save(change)
            return await self.async_step_init()
        return self.async_show_form(
            step_id="remove_group",
            data_schema=vol.Schema({vol.Required("group"): _group_select(list(groups), self._back)}),
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None):
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()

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
            return await self.async_step_init()
        cur = await self.hass.async_add_executor_job(file_edit.read_device, self._path)
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Optional("manufacturer", description={"suggested_value": cur.get("manufacturer")}): str,
                    vol.Optional("model", description={"suggested_value": cur.get("model")}): str,
                    vol.Optional("configuration_url", description={"suggested_value": cur.get("configuration_url")}): str,
                    vol.Optional("back", default=False): bool,
                }
            ),
        )

    async def async_step_password(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()
            if not user_input.get("password"):
                errors["password"] = "password_required"
            else:
                err = await self.hass.async_add_executor_job(
                    file_edit.set_password,
                    self.hass.config.config_dir,
                    self._file,
                    user_input["password"],
                )
                if err:
                    errors["base"] = err
                else:
                    manager = self.hass.data.get(DOMAIN, {}).get("managers", {}).get(self._file)
                    if manager:
                        await manager.async_reload()
                    return await self.async_step_init()
        return self.async_show_form(
            step_id="password",
            data_schema=vol.Schema(
                {
                    vol.Optional("password"): PASSWORD,
                    vol.Optional("back", default=False): bool,
                }
            ),
            errors=errors,
        )
