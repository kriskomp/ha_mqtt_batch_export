"""Config flow: GUI on top of mqtt_batch_export.yaml (the file stays the source of truth)."""
from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import selector

from . import (
    AUTH_CODES,
    CONFIG_FILE,
    DOMAIN,
    DOMAINS,
    SOURCE_SCHEMA,
    describe_error,
    load_file,
    new_client,
)
from . import file_edit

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
PROBE_TIMEOUT = 8  # seconds
PORT = selector.NumberSelector(
    selector.NumberSelectorConfig(min=1, max=65535, step=1, mode=selector.NumberSelectorMode.BOX)
)


def probe(broker: dict) -> str | None:
    """Try to log in to the broker (blocking). Error key or None. Uses its own client id, so
    a running export is not disconnected."""
    done = threading.Event()
    result = "cannot_connect"

    def on_connect(client, userdata, flags, reason_code, properties=None):
        nonlocal result
        if not reason_code.is_failure:
            result = None
        elif reason_code.value in AUTH_CODES:
            result = "auth_failed"
        done.set()

    try:
        client = new_client(broker, f"ha_mbe_test_{uuid.uuid4().hex[:8]}")
        client.on_connect = on_connect
        client.connect_timeout = PROBE_TIMEOUT
        client.connect(broker["host"], broker["port"], keepalive=30)
    except (OSError, ValueError):
        return "cannot_connect"
    client.loop_start()
    done.wait(PROBE_TIMEOUT)
    client.disconnect()
    client.loop_stop()
    return result


def _error_fields(err: vol.Invalid, fields: tuple[str, ...]) -> dict[str, str]:
    """Validation error -> error next to the form field it is about, or a general one."""
    for part in reversed([str(p) for p in (err.path or [])]):
        if part in fields:
            return {part: f"bad_{part}" if part in ("alias", "configuration_url") else "bad_value"}
    return {"base": "file_invalid"}


async def _change_file(
    hass: HomeAssistant, fields: tuple[str, ...], func: Callable, *args
) -> tuple[dict[str, str], str]:
    """Run a file edit. Returns (form errors, error text); nothing is written on an error."""
    try:
        await hass.async_add_executor_job(func, *args)
    except file_edit.SecretsError as err:
        return {"base": "secrets_invalid"}, describe_error(err.__cause__)
    except vol.Invalid as err:
        return _error_fields(err, fields), describe_error(err)
    except Exception as err:  # noqa: BLE001
        return {"base": "file_invalid"}, describe_error(err)
    return {}, ""


def _broker_schema(alias: bool, force: bool) -> dict:
    schema: dict = {vol.Required("alias"): str} if alias else {}
    schema |= {
        vol.Required("host"): str,
        vol.Required("port", default=1883): PORT,
        vol.Optional("username"): str,
        vol.Optional("password"): PASSWORD,
        vol.Required("tls", default=False): bool,
    }
    if force:
        schema[vol.Optional("force", default=False)] = bool
    return schema


def _group_select(names: list[str], back_label: str | None = None, multiple: bool = False):
    options = [{"value": n, "label": n} for n in names]
    if back_label:
        options.append({"value": BACK, "label": back_label})
    return selector.SelectSelector(
        selector.SelectSelectorConfig(options=options, multiple=multiple)
    )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 3

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return OptionsFlow()

    def _used_aliases(self) -> set[str]:
        return {e.data.get("alias") for e in self._async_current_entries()}

    async def _file_aliases(self) -> list[str]:
        path = self.hass.config.path(CONFIG_FILE)
        if not await self.hass.async_add_executor_job(Path(path).exists):
            return []
        try:
            return await self.hass.async_add_executor_job(file_edit.list_aliases, path)
        except Exception as err:  # noqa: BLE001
            raise AbortFlow(
                "file_invalid", {"file": CONFIG_FILE, "error": describe_error(err)}
            ) from err

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Sources already in the YAML file but without a service: offer them, else add a new one."""
        free = [a for a in await self._file_aliases() if a not in self._used_aliases()]
        if not free:
            return await self.async_step_new()
        return self.async_show_menu(step_id="user", menu_options=["adopt", "new"])

    async def async_step_adopt(self, user_input: dict[str, Any] | None = None):
        free = [a for a in await self._file_aliases() if a not in self._used_aliases()]
        if user_input is not None:
            return await self._create(user_input["alias"])
        return self.async_show_form(
            step_id="adopt",
            data_schema=vol.Schema(
                {
                    vol.Required("alias", default=free[0]): selector.SelectSelector(
                        selector.SelectSelectorConfig(options=free)
                    )
                }
            ),
        )

    async def _create(self, alias: str):
        await self.async_set_unique_id(alias)
        self._abort_if_unique_id_configured()
        _, title = await self.hass.async_add_executor_job(
            file_edit.read_meta, self.hass.config.path(CONFIG_FILE), alias
        )
        return self.async_create_entry(title=title, data={"file": CONFIG_FILE, "alias": alias})

    async def async_step_new(self, user_input: dict[str, Any] | None = None):
        """New source (broker): added to the one YAML file; the password goes to secrets.yaml."""
        errors: dict[str, str] = {}
        error = ""
        if user_input is not None:
            alias = user_input["alias"].strip().lower()
            username = (user_input.get("username") or "").strip() or None
            password = user_input.get("password") or None
            broker = {
                "host": user_input["host"].strip(),
                "port": int(user_input["port"]),
                "tls": user_input["tls"],
            }
            if username:
                broker |= {"username": username, "password": password or ""}
            try:
                SOURCE_SCHEMA({"alias": alias, "broker": broker, "groups": {}})
            except vol.Invalid as err:
                errors, error = _error_fields(err, ("alias", "host", "port")), describe_error(err)
            if not errors and alias in await self._file_aliases():
                errors["alias"] = "alias_exists"
            if not errors and username and not password:
                errors["password"] = "password_required"
            if not errors and not user_input.get("force"):
                if failed := await self.hass.async_add_executor_job(probe, broker):
                    errors["base"] = failed
            if not errors:
                errors, error = await _change_file(
                    self.hass,
                    ("alias", "host", "port"),
                    file_edit.add_source,
                    self.hass.config.path(CONFIG_FILE),
                    alias,
                    broker["host"],
                    broker["port"],
                    username,
                    broker["tls"],
                    password,
                )
            if not errors:
                return await self._create(alias)
        force = errors.get("base") in ("cannot_connect", "auth_failed")
        return self.async_show_form(
            step_id="new",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_broker_schema(True, force)), user_input
            ),
            errors=errors,
            description_placeholders={"file": CONFIG_FILE, "error": error},
        )


class OptionsFlow(config_entries.OptionsFlow):
    """Edits groups and the device block in the YAML file; the exporter reloads itself."""

    def __init__(self) -> None:
        self._group: str | None = None
        self._error = ""

    @property
    def _file(self) -> str:
        return self.config_entry.data["file"]

    @property
    def _alias(self) -> str:
        return self.config_entry.data["alias"]

    @property
    def _path(self) -> str:
        return self.hass.config.path(self._file)

    @property
    def _back(self) -> str:
        return "← Wstecz" if self.hass.config.language.startswith("pl") else "← Back"

    async def _read(self, func: Callable):
        """Read the source from the file; a broken file ends the dialog with an explanation."""
        try:
            return await self.hass.async_add_executor_job(func, self._path, self._alias)
        except KeyError as err:
            raise AbortFlow("alias_missing", {"file": self._file, "alias": self._alias}) from err
        except Exception as err:  # noqa: BLE001
            raise AbortFlow(
                "file_invalid", {"file": self._file, "error": describe_error(err)}
            ) from err

    async def _changed(self, fields: tuple[str, ...], func: Callable, *args) -> dict[str, str]:
        errors, self._error = await _change_file(
            self.hass, fields, func, self._path, self._alias, *args
        )
        manager = self.hass.data[DOMAIN]["managers"].get(self._file)
        if manager and not errors:
            await manager.async_reload()
        return errors

    async def _save(self, change, *fields: str) -> dict[str, str]:
        return await self._changed(fields, file_edit.edit, change)

    def _form(self, step_id: str, schema: dict, errors=None, values=None, **placeholders):
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(schema), values),
            errors=errors or {},
            description_placeholders={"file": self._file, "error": self._error, **placeholders},
        )

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        await self._read(file_edit.read_groups)
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_group", "edit_group", "remove_group", "device", "broker", "done"],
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
            if not name or name in await self._read(file_edit.read_groups):
                errors["name"] = "name_exists"
            if not entities:
                errors["entities"] = "no_entities"
            if not errors:

                def change(data):
                    data["groups"][name] = {
                        "interval": int(user_input["interval"]),
                        "entities": file_edit.flow_list(entities),
                    }

                errors = await self._save(change, "interval", "entities")
            if not errors:
                return await self.async_step_init()
        return self._form(
            "add_group",
            {
                vol.Optional("name"): str,
                vol.Required("interval", default=60): INTERVAL,
                vol.Optional("entities", default=[]): ENTITIES,
                vol.Optional("back", default=False): bool,
            },
            errors,
            user_input,
        )

    async def _pick_group(self, step_id: str):
        groups = await self._read(file_edit.read_groups)
        if not groups:
            return self.async_abort(reason="no_groups")
        return self._form(
            step_id, {vol.Required("group"): _group_select(list(groups), self._back)}
        )

    async def async_step_edit_group(self, user_input: dict[str, Any] | None = None):
        if user_input is None:
            return await self._pick_group("edit_group")
        if user_input["group"] == BACK:
            return await self.async_step_init()
        self._group = user_input["group"]
        return await self.async_step_edit_group_form()

    async def async_step_edit_group_form(self, user_input: dict[str, Any] | None = None):
        name = self._group
        errors: dict[str, str] = {}
        current = (await self._read(file_edit.read_groups)).get(name)
        if current is None or (user_input or {}).get("back"):  # gone from the file meanwhile
            return await self.async_step_init()
        if user_input is not None:

            def change(data):
                group = data["groups"][file_edit.group_key(data, name)]
                if group.get("interval") != int(user_input["interval"]):
                    group["interval"] = int(user_input["interval"])
                file_edit.set_entities(group, user_input["entities"])

            errors = await self._save(change, "interval", "entities")
            if not errors:
                return await self.async_step_init()
        return self._form(
            "edit_group_form",
            {
                vol.Required("interval", default=current["interval"]): INTERVAL,
                vol.Required("entities", default=current["entities"]): ENTITIES,
                vol.Optional("back", default=False): bool,
            },
            errors,
            user_input,
            group=name,
        )

    async def async_step_remove_group(self, user_input: dict[str, Any] | None = None):
        if user_input is None:
            return await self._pick_group("remove_group")
        name = user_input["group"]
        if name != BACK and name in await self._read(file_edit.read_groups):

            def change(data):
                del data["groups"][file_edit.group_key(data, name)]

            if await self._save(change):
                return self.async_abort(
                    reason="file_invalid",
                    description_placeholders={"file": self._file, "error": self._error},
                )
        return await self.async_step_init()

    async def async_step_device(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        keys = ("manufacturer", "model", "configuration_url")
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()

            def change(data):
                dev = data.get("device")
                if dev is None:
                    dev = data["device"] = {}
                for key in keys:
                    val = (user_input.get(key) or "").strip()
                    if not val:
                        dev.pop(key, None)
                    elif str(dev.get(key)) != val:
                        dev[key] = val
                if not dev:
                    data.pop("device", None)

            errors = await self._save(change, *keys)
            if not errors:
                return await self.async_step_init()
        return self._form(
            "device",
            {vol.Optional(k): str for k in keys} | {vol.Optional("back", default=False): bool},
            errors,
            user_input or await self._read(file_edit.read_device),
        )

    async def async_step_broker(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        current = await self._read(file_edit.read_broker)
        had_password = current.pop("password")
        if user_input is not None:
            if user_input.get("back"):
                return await self.async_step_init()
            username = (user_input.get("username") or "").strip() or None
            password = user_input.get("password") or None
            broker = {
                "host": user_input["host"].strip(),
                "port": int(user_input["port"]),
                "tls": user_input["tls"],
            }
            if username and not password and not had_password:
                errors["password"] = "password_required"
            if not errors and not user_input.get("force"):
                if username:
                    broker |= {
                        "username": username,
                        "password": password or await self._current_password(),
                    }
                if failed := await self.hass.async_add_executor_job(probe, broker):
                    errors["base"] = failed
            if not errors:
                errors = await self._changed(
                    ("host", "port"),
                    file_edit.set_broker,
                    broker["host"],
                    broker["port"],
                    username,
                    broker["tls"],
                    password,
                )
            if not errors:
                return await self.async_step_init()
        force = errors.get("base") in ("cannot_connect", "auth_failed")
        return self._form(
            "broker",
            _broker_schema(False, force) | {vol.Optional("back", default=False): bool},
            errors,
            user_input or current,
        )

    async def _current_password(self) -> str | None:
        try:
            sources = await self.hass.async_add_executor_job(
                load_file, self.hass.config.config_dir, self._path
            )
        except Exception:  # noqa: BLE001
            return None  # e.g. the secret is missing; the login test will tell
        return next((s["broker"].get("password") for s in sources if s["alias"] == self._alias), None)
