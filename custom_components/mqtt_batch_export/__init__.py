"""MQTT Batch Export: one-way export of selected entities to a remote MQTT broker."""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import paho.mqtt.client as mqtt
import voluptuous as vol

from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
from homeassistant.util.yaml import Secrets, load_yaml_dict

_LOGGER = logging.getLogger(__name__)

DOMAIN = "mqtt_batch_export"
CONFIG_FILE = "mqtt_batch_export.yaml"
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
DOMAINS = ("sensor", "select", "input_number")  # all appear as read-only sensors on the receiver

GROUP_SCHEMA = vol.Schema(
    {
        vol.Required("interval"): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required("entities"): vol.All(cv.ensure_list, [cv.entity_id]),
    }
)
WATCH_INTERVAL = 10  # seconds between checks whether the YAML file changed

SOURCE_SCHEMA = vol.Schema(
    {
        vol.Required("alias"): cv.slug,
        vol.Required("broker"): vol.Schema(
            {
                vol.Required("host"): cv.string,
                vol.Optional("port", default=1883): cv.port,
                vol.Optional("username"): cv.string,
                vol.Optional("password"): cv.string,
                vol.Optional("tls", default=False): cv.boolean,
            }
        ),
        vol.Optional("discovery_prefix", default="homeassistant"): cv.string,
        vol.Optional("device", default=dict): vol.Schema(
            {
                vol.Optional("manufacturer"): cv.string,
                vol.Optional("model"): cv.string,
                vol.Optional("configuration_url"): cv.url,
            }
        ),
        vol.Required("groups"): {cv.string: GROUP_SCHEMA},
    }
)


def parse_sources(raw: dict | None) -> list[dict]:
    """Top-level keys = main source (as before), optional `sources:` list = additional brokers."""
    raw = dict(raw or {})
    extra = raw.pop("sources", None) or []
    if not isinstance(extra, list):
        raise vol.Invalid("`sources` must be a list")
    sources = ([SOURCE_SCHEMA(raw)] if raw else []) + [SOURCE_SCHEMA(s) for s in extra]
    aliases = [s["alias"] for s in sources]
    if not sources:
        raise vol.Invalid("no source defined")
    if len(set(aliases)) != len(aliases):
        raise vol.Invalid("aliases must be unique")
    return sources


def _load(hass: HomeAssistant, file: str = CONFIG_FILE) -> list[dict]:
    path = Path(hass.config.path(file))
    raw = load_yaml_dict(str(path), Secrets(Path(hass.config.config_dir)))
    return parse_sources(raw)


class Manager:
    """Owns the exporter. The YAML file is the single source of truth: it is
    (re)loaded on start, when the file changes on disk and after GUI edits."""

    def __init__(self, hass: HomeAssistant, file: str) -> None:
        self.hass = hass
        self.file = file
        self.exporters: dict[str, Exporter] = {}
        self._cfgs: dict[str, dict] = {}
        self._mtime: float | None = None
        self._unsubs: list = []
        self._lock = asyncio.Lock()

    def _mtime_now(self) -> float | None:
        try:
            return Path(self.hass.config.path(self.file)).stat().st_mtime
        except OSError:
            return None

    async def async_start(self) -> None:
        async def _go(_: Event | None = None) -> None:
            await self.async_reload()
            self._unsubs.append(
                async_track_time_interval(
                    self.hass, self._poll, timedelta(seconds=WATCH_INTERVAL)
                )
            )

        if self.hass.state is CoreState.running:
            await _go()
        else:
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _go)
        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.async_stop)

    async def _poll(self, _now) -> None:
        if await self.hass.async_add_executor_job(self._mtime_now) != self._mtime:
            _LOGGER.info("%s changed, reloading", self.file)
            await self.async_reload()

    async def async_reload(self) -> None:
        async with self._lock:
            self._mtime = await self.hass.async_add_executor_job(self._mtime_now)
            try:
                loaded = await self.hass.async_add_executor_job(_load, self.hass, self.file)
            except Exception as err:  # noqa: BLE001
                _LOGGER.error(
                    "Cannot load %s: %s%s",
                    self.file,
                    err,
                    " (keeping previous configuration)" if self._cfgs else "",
                )
                return
            cfgs = {c["alias"]: c for c in loaded}
            integration = await async_get_integration(self.hass, DOMAIN)
            for alias in list(self.exporters):
                if cfgs.get(alias) != self._cfgs.get(alias):
                    await self.exporters.pop(alias).async_stop()
            for alias, cfg in cfgs.items():
                if self._cfgs.get(alias) == cfg:
                    continue  # unchanged (comments only): no reconnect, nothing resent
                exporter = Exporter(self.hass, cfg, str(integration.version))
                if not exporter.interval_of:
                    _LOGGER.warning("%s: no entities configured, nothing to export", alias)
                    continue
                self.exporters[alias] = exporter
                await exporter.async_start()
            self._cfgs = cfgs

    async def _stop_exporters(self) -> None:
        for alias in list(self.exporters):
            await self.exporters.pop(alias).async_stop()
        self._cfgs = {}

    async def async_stop(self, _: Event | None = None) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        await self._stop_exporters()


async def _ensure_manager(hass: HomeAssistant, file: str) -> Manager:
    managers = hass.data[DOMAIN]["managers"]
    if file not in managers:
        managers[file] = Manager(hass, file)
        await managers[file].async_start()
    return managers[file]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.data[DOMAIN] = {"yaml": DOMAIN in config, "managers": {}}
    if DOMAIN in config:  # `mqtt_batch_export:` line in configuration.yaml, as before
        await _ensure_manager(hass, CONFIG_FILE)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version < 3:  # one entry per source (alias) in the one YAML file
        file = entry.data.get("file", CONFIG_FILE)
        alias, title = "", entry.title
        try:
            from .file_edit import read_meta

            alias, title = await hass.async_add_executor_job(
                read_meta, hass.config.path(file), None
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Cannot read %s: %s", file, err)
        if not alias:
            return False
        hass.config_entries.async_update_entry(
            entry, data={"file": file, "alias": alias}, unique_id=alias, title=title, version=3
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await _ensure_manager(hass, entry.data["file"])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = hass.data[DOMAIN]
    file = entry.data["file"]
    others = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.entry_id != entry.entry_id and e.state.value == "loaded" and e.data["file"] == file
    ]
    if not others and not (data["yaml"] and file == CONFIG_FILE) and file in data["managers"]:
        await data["managers"].pop(file).async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Removing an additional service drops its section from the YAML file (main source stays)."""
    from .file_edit import remove_source

    try:
        removed = await hass.async_add_executor_job(
            remove_source, hass.config.path(entry.data["file"]), entry.data["alias"]
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Cannot update %s: %s", entry.data["file"], err)
        return
    manager = hass.data.get(DOMAIN, {}).get("managers", {}).get(entry.data["file"])
    if removed and manager:
        await manager.async_reload()


class Exporter:
    """Publishes state of listed entities as <alias>/<entity_id> (retained)."""

    def __init__(self, hass: HomeAssistant, cfg: dict, version: str) -> None:
        self.hass = hass
        self.alias: str = cfg["alias"]
        self.prefix: str = cfg["discovery_prefix"]
        self.broker: dict = cfg["broker"]
        dev = cfg["device"]
        self.device: dict = {
            "identifiers": [f"mqtt_batch_export_{self.alias}"],
            "name": self.alias,
            "manufacturer": dev.get("manufacturer", "MQTT Batch Export"),
            "model": dev.get("model", f"HA {self.alias}"),
            "sw_version": version,
        }
        if dev.get("configuration_url"):
            self.device["configuration_url"] = dev["configuration_url"]
        self.interval_of: dict[str, int] = {}
        self.by_interval: dict[int, list[str]] = defaultdict(list)
        for group in cfg["groups"].values():
            for ent in group["entities"]:
                if ent.split(".", 1)[0] not in DOMAINS:
                    _LOGGER.warning("Skipping %s: only %s are exported", ent, ", ".join(DOMAINS))
                    continue
                if ent in self.interval_of:
                    continue
                self.interval_of[ent] = group["interval"]
                self.by_interval[group["interval"]].append(ent)
        self.pending: dict[str, object] = {}
        self.sent: dict[str, str] = {}
        self.disco: set[str] = set()
        self.connected = False
        self._unsubs: list = []
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"ha_{self.alias}_batch_export",
        )
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

    # --- paho thread callbacks ---
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            _LOGGER.error("MQTT connect refused: %s", reason_code)
            return
        self.hass.loop.call_soon_threadsafe(self._connected)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.hass.loop.call_soon_threadsafe(self._disconnected)

    # --- event loop ---
    @callback
    def _connected(self) -> None:
        _LOGGER.info("Connected to %s:%s", self.broker["host"], self.broker["port"])
        self.connected = True
        self.sent.clear()
        self.disco.clear()
        for ent in self.interval_of:
            st = self.hass.states.get(ent)
            if self._valid(st):
                self.pending[ent] = st
        self._flush(list(self.interval_of))

    @callback
    def _disconnected(self) -> None:
        if self.connected:
            _LOGGER.warning("Disconnected from broker, will resend latest values on reconnect")
        self.connected = False

    @staticmethod
    def _valid(st) -> bool:
        return st is not None and st.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, "")

    async def async_start(self) -> None:
        await self.hass.async_add_executor_job(self._start_client)
        self._unsubs.append(
            async_track_state_change_event(
                self.hass, list(self.interval_of), self._state_changed
            )
        )
        for interval in self.by_interval:
            self._unsubs.append(
                async_track_time_interval(
                    self.hass, self._make_tick(interval), timedelta(seconds=interval)
                )
            )

    def _start_client(self) -> None:
        b = self.broker
        if b.get("username"):
            self.client.username_pw_set(b["username"], b.get("password"))
        if b["tls"]:
            self.client.tls_set()
        self.client.reconnect_delay_set(min_delay=1, max_delay=120)
        self.client.connect_async(b["host"], b["port"], keepalive=60)
        self.client.loop_start()

    def _make_tick(self, interval: int):
        @callback
        def _tick(_now) -> None:
            self._flush(self.by_interval[interval])

        return _tick

    @callback
    def _state_changed(self, event: Event) -> None:
        new = event.data.get("new_state")
        if self._valid(new):
            self.pending[new.entity_id] = new

    @callback
    def _flush(self, entities: list[str]) -> None:
        if not self.connected:
            return  # latest values stay pending, everything resent on reconnect
        for ent in entities:
            st = self.pending.pop(ent, None)
            if st is None or self.sent.get(ent) == st.state:
                continue
            if ent not in self.disco:
                self._publish_discovery(ent, st)
                self.disco.add(ent)
            self.client.publish(f"{self.alias}/{ent}", st.state, qos=1, retain=True)
            self.sent[ent] = st.state

    def _publish_discovery(self, ent: str, st) -> None:
        a = st.attributes
        domain, obj = ent.split(".", 1)
        node = f"{self.alias}_{obj}" if domain == "sensor" else f"{self.alias}_{domain}_{obj}"
        cfg = {
            "name": a.get("friendly_name") or ent,
            "unique_id": f"{self.alias}_{ent}",
            "default_entity_id": f"sensor.{self.alias}_{obj}",
            "state_topic": f"{self.alias}/{ent}",
            "device": self.device,
        }
        for key in ("unit_of_measurement", "device_class", "state_class"):
            if a.get(key):
                cfg[key] = a[key]
        if domain == "select" and a.get("options"):
            cfg["device_class"] = "enum"
            cfg["options"] = list(a["options"])
        elif a.get("device_class") == "enum" and a.get("options"):
            cfg["options"] = list(a["options"])
        self.client.publish(
            f"{self.prefix}/sensor/{node}/config",
            json.dumps(cfg),
            qos=1,
            retain=True,
        )

    async def async_stop(self, _: Event | None = None) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self.connected = False
        await self.hass.async_add_executor_job(self._stop_client)

    def _stop_client(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()
