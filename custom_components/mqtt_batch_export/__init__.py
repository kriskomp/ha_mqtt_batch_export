"""MQTT Batch Export: one-way export of selected entities to a remote MQTT broker."""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import paho.mqtt.client as mqtt
import voluptuous as vol

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
from homeassistant.util.yaml import Secrets, load_yaml_dict

_LOGGER = logging.getLogger(__name__)

DOMAIN = "mqtt_batch_export"
CONFIG_FILE = "mqtt_batch_export.yaml"
CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
BINARY_DOMAINS = ("binary_sensor", "switch", "input_boolean")  # binary sensors on the receiver
DOMAINS = (  # the others appear as sensors; everything is read-only there
    "sensor",
    "number",
    "select",
    "climate",
    "input_number",
    "input_select",
    "input_text",
    "input_datetime",
    *BINARY_DOMAINS,
)

GROUP_SCHEMA = vol.Schema(
    {
        vol.Required("interval"): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Required("entities"): vol.All(cv.ensure_list, [cv.entity_id]),
    }
)
WATCH_INTERVAL = 10  # seconds between checks whether the YAML file or secrets.yaml changed
OFFLINE_AFTER = 300  # seconds without a connection before it is reported in Repairs
AUTH_CODES = (134, 135)  # bad user name or password, not authorized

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


def load_file(config_dir: str, path: str) -> list[dict]:
    """Parse and validate a configuration file the way the exporter does."""
    return parse_sources(load_yaml_dict(path, Secrets(Path(config_dir))))


def describe_error(err: BaseException) -> str:
    """Short error text; never quotes file content (it could hold a plain-text password)."""
    for exc in (err, err.__cause__):
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            problem = getattr(exc, "problem", None) or "syntax error"
            if "duplicate key" in problem:
                problem = "duplicate key"  # the original text quotes both values
            return f"line {mark.line + 1}: {problem}"
    if isinstance(err, FileNotFoundError):
        return "file not found"
    return str(err).splitlines()[0] if str(err) else type(err).__name__


def new_client(broker: dict, client_id: str, clean_session: bool = True) -> mqtt.Client:
    """MQTT client with credentials and TLS set (blocking: reads certificates)."""
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=clean_session
    )
    if broker.get("username"):
        client.username_pw_set(broker["username"], broker.get("password"))
    if broker["tls"]:
        client.tls_set()
    return client


class Manager:
    """Runs one exporter per source. The YAML file is the single source of truth: it is
    (re)loaded on start, when it (or secrets.yaml) changes on disk and after GUI edits."""

    def __init__(self, hass: HomeAssistant, file: str) -> None:
        self.hass = hass
        self.file = file
        self.active: set[str] = set()  # aliases of loaded config entries
        self.exporters: dict[str, Exporter] = {}
        self._cfgs: dict[str, dict] = {}  # last valid configuration
        self._running: dict[str, dict] = {}  # configuration each exporter was started with
        self._timers: dict[str, Callable[[], None]] = {}
        # entities present on the broker, by alias: tells what to remove after a file edit
        self._store: Store[dict[str, dict]] = Store(hass, 1, f"{DOMAIN}.published")
        self._published: dict[str, dict] = {}
        self._mtimes: tuple | None = None
        self._unsubs: list[Callable[[], None]] = []
        self._started = False
        self._stopped = False
        self._lock = asyncio.Lock()

    def _mtimes_now(self) -> tuple:
        def mtime(name: str) -> float | None:
            try:
                return Path(self.hass.config.path(name)).stat().st_mtime
            except OSError:
                return None

        return mtime(self.file), mtime("secrets.yaml")

    async def async_start(self) -> None:
        @callback
        def _stop_listener(_: Event) -> None:
            self.hass.async_create_task(self.async_stop())

        self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop_listener)
        if self.hass.state is CoreState.running:
            await self._go()
        else:
            self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, self._go)

    async def _go(self, _: Event | None = None) -> None:
        if self._stopped:
            return
        self._published = await self._store.async_load() or {}
        self._started = True
        self._unsubs.append(
            async_track_time_interval(self.hass, self._poll, timedelta(seconds=WATCH_INTERVAL))
        )
        await self.async_reload()

    async def _poll(self, _now) -> None:
        if await self.hass.async_add_executor_job(self._mtimes_now) != self._mtimes:
            await self.async_reload()

    async def async_reload(self) -> None:
        """Read the file and apply it; an invalid file keeps the previous configuration."""
        if not self._started:
            return  # everything is loaded once Home Assistant has started
        async with self._lock:
            if self._stopped:
                return
            self._mtimes = await self.hass.async_add_executor_job(self._mtimes_now)
            issue = f"file_invalid_{self.file}"
            try:
                loaded = await self.hass.async_add_executor_job(
                    load_file, self.hass.config.config_dir, self.hass.config.path(self.file)
                )
            except Exception as err:  # noqa: BLE001
                text = describe_error(err)
                _LOGGER.error(
                    "Cannot load %s: %s%s",
                    self.file,
                    text,
                    " (keeping previous configuration)" if self._cfgs else "",
                )
                self._issue(issue, "file_invalid", {"file": self.file, "error": text})
            else:
                self._cfgs = {c["alias"]: c for c in loaded}
                ir.async_delete_issue(self.hass, DOMAIN, issue)
                for alias in self.active:
                    if alias in self._cfgs:
                        ir.async_delete_issue(self.hass, DOMAIN, f"alias_missing_{alias}")
                    else:
                        self._issue(
                            f"alias_missing_{alias}",
                            "alias_missing",
                            {"file": self.file, "alias": alias},
                        )
            await self._apply()

    def _wanted(self, alias: str) -> bool:
        """A config entry decides about its source; without one the YAML line does, as before."""
        if alias in self.active:
            return True
        return (
            self.hass.data[DOMAIN]["yaml"]
            and self.file == CONFIG_FILE
            and not any(
                e.data.get("alias") == alias for e in self.hass.config_entries.async_entries(DOMAIN)
            )
        )

    async def _apply(self) -> None:
        wanted = {a: c for a, c in self._cfgs.items() if self._wanted(a)}
        for alias, exporter in list(self.exporters.items()):
            old, new = self._running[alias], wanted.get(alias)
            if new == old:
                continue
            if new and all(new[k] == old[k] for k in ("broker", "discovery_prefix")):
                self._running[alias] = new
                exporter.update(new)  # groups or device info only: stay connected
            else:
                await self._stop_exporter(alias)
        version = str((await async_get_integration(self.hass, DOMAIN)).version)
        for alias, cfg in wanted.items():
            if alias in self.exporters:
                continue
            exporter = Exporter(
                self.hass, cfg, version, self._status, self._published_on(cfg), self._save_published
            )
            self.exporters[alias] = exporter
            self._running[alias] = cfg
            self._watch_offline(alias)
            await exporter.async_start()

    def _published_on(self, cfg: dict) -> dict[str, None]:
        """Remembered entities of a source; a list made for another broker is not used."""
        broker = cfg["broker"]
        target = f"{broker['host']}:{broker['port']}/{cfg['discovery_prefix']}"
        stored = self._published.get(cfg["alias"])
        if stored is None or stored["target"] != target:
            stored = self._published[cfg["alias"]] = {"target": target, "entities": {}}
        return stored["entities"]

    @callback
    def _save_published(self) -> None:
        self._store.async_delay_save(lambda: self._published, 5)

    async def _stop_exporter(self, alias: str) -> None:
        del self._running[alias]
        if timer := self._timers.pop(alias, None):
            timer()
        await self.exporters.pop(alias).async_stop()
        self._clear_broker_issues(alias)

    async def async_detach(self, alias: str) -> None:
        """Config entry unloaded or disabled: stop its exporter (even if the file is broken)."""
        self.active.discard(alias)
        ir.async_delete_issue(self.hass, DOMAIN, f"alias_missing_{alias}")
        async with self._lock:
            if self._started and not self._stopped:
                await self._apply()

    async def async_stop(self) -> None:
        self._stopped = True
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        async with self._lock:
            for alias in list(self.exporters):
                await self._stop_exporter(alias)
        ir.async_delete_issue(self.hass, DOMAIN, f"file_invalid_{self.file}")

    # --- Repairs ---
    @callback
    def _issue(self, issue_id: str, key: str, placeholders: dict[str, str]) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=key,
            translation_placeholders=placeholders,
        )

    @callback
    def _clear_broker_issues(self, alias: str) -> None:
        for key in ("auth_failed", "cannot_connect"):
            ir.async_delete_issue(self.hass, DOMAIN, f"{key}_{alias}")

    @callback
    def _broker_issue(self, alias: str, auth: bool) -> None:
        broker = self._running[alias]["broker"]
        self._clear_broker_issues(alias)
        key = "auth_failed" if auth else "cannot_connect"
        self._issue(
            f"{key}_{alias}",
            key,
            {"alias": alias, "host": broker["host"], "port": str(broker["port"])},
        )

    @callback
    def _watch_offline(self, alias: str) -> None:
        if alias in self._timers:
            return

        @callback
        def _expired(_now) -> None:
            self._timers.pop(alias, None)
            if exporter := self.exporters.get(alias):
                self._broker_issue(alias, exporter.auth_failed)

        self._timers[alias] = async_call_later(self.hass, OFFLINE_AFTER, _expired)

    @callback
    def _status(self, exporter: Exporter) -> None:
        """Connection state of an exporter changed."""
        alias = exporter.alias
        if self.exporters.get(alias) is not exporter:
            return
        if exporter.connected:
            if timer := self._timers.pop(alias, None):
                timer()
            self._clear_broker_issues(alias)
        elif exporter.auth_failed and not exporter.was_connected:
            self._broker_issue(alias, True)  # never worked with these settings: report now
        else:
            self._watch_offline(alias)  # worked before: a broker restart is not worth an alarm


async def _ensure_manager(hass: HomeAssistant, file: str, alias: str | None = None) -> None:
    managers = hass.data[DOMAIN]["managers"]
    if new := file not in managers:
        managers[file] = Manager(hass, file)
    manager = managers[file]
    if alias:
        manager.active.add(alias)
    if new:
        await manager.async_start()
    else:
        await manager.async_reload()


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
            _LOGGER.warning("Cannot read %s: %s", file, describe_error(err))
        if not alias:
            return False
        hass.config_entries.async_update_entry(
            entry, data={"file": file, "alias": alias}, unique_id=alias, title=title, version=3
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await _ensure_manager(hass, entry.data["file"], entry.data["alias"])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    data = hass.data[DOMAIN]
    file = entry.data["file"]
    if manager := data["managers"].get(file):
        await manager.async_detach(entry.data["alias"])
        if not manager.active and not (data["yaml"] and file == CONFIG_FILE):
            del data["managers"][file]
            await manager.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Removing an additional service drops its section from the YAML file (main source stays)."""
    from .file_edit import remove_source

    file, alias = entry.data.get("file", CONFIG_FILE), entry.data.get("alias")
    try:
        if alias:
            await hass.async_add_executor_job(remove_source, hass.config.path(file), alias)
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Cannot update %s: %s", file, describe_error(err))
    if manager := hass.data.get(DOMAIN, {}).get("managers", {}).get(file):
        await manager.async_reload()


class Exporter:
    """Publishes state of listed entities as <alias>/<entity_id> (retained)."""

    def __init__(
        self,
        hass: HomeAssistant,
        cfg: dict,
        version: str,
        on_status: Callable[[Exporter], None],
        published: dict[str, None],
        save_published: Callable[[], None],
    ) -> None:
        self.hass = hass
        self.version = version
        self._on_status = on_status
        self.published = published  # entities present on the broker, shared with the manager
        self._save_published = save_published
        self.alias: str = cfg["alias"]
        self.prefix: str = cfg["discovery_prefix"]
        self.broker: dict = cfg["broker"]
        # outside <alias>/ on purpose: consumers of <alias>/# get entity states only
        self.status_topic = f"{DOMAIN}/{self.alias}/status"
        self.device: dict = {}
        self.interval_of: dict[str, int] = {}
        self.by_interval: dict[int, list[str]] = {}
        self._configure(cfg)
        self.pending: dict[str, object] = {}
        self.sent: dict[str, str] = {}
        self.disco: dict[str, str] = {}
        self._removing: dict[int, str] = {}
        self.connected = False
        self.was_connected = False
        self.auth_failed = False
        self._stopped = False
        self._unsubs: list = []
        self.client: mqtt.Client | None = None

    def _configure(self, cfg: dict) -> None:
        dev = cfg["device"]
        self.device = {
            "identifiers": [f"mqtt_batch_export_{self.alias}"],
            "name": self.alias,
            "manufacturer": dev.get("manufacturer", "MQTT Batch Export"),
            "model": dev.get("model", f"HA {self.alias}"),
            "sw_version": self.version,
        }
        if dev.get("configuration_url"):
            self.device["configuration_url"] = dev["configuration_url"]
        self.interval_of = {}
        self.by_interval = defaultdict(list)
        for group in cfg["groups"].values():
            for ent in group["entities"]:
                if ent.split(".", 1)[0] not in DOMAINS:
                    _LOGGER.warning("Skipping %s: only %s are exported", ent, ", ".join(DOMAINS))
                    continue
                if ent in self.interval_of:
                    continue
                self.interval_of[ent] = group["interval"]
                self.by_interval[group["interval"]].append(ent)

    @callback
    def update(self, cfg: dict) -> None:
        """New groups or device info on a running connection."""
        self._configure(cfg)
        self._unsubscribe()
        self._subscribe()
        if self.connected:
            self._sync()

    # --- paho thread callbacks ---
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            self.hass.loop.call_soon_threadsafe(
                self._refused, str(reason_code), reason_code.value in AUTH_CODES
            )
            return
        self.hass.loop.call_soon_threadsafe(self._connected, bool(flags.session_present))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.hass.loop.call_soon_threadsafe(self._disconnected)

    def _on_publish(self, client, userdata, mid, reason_code=None, properties=None):
        self.hass.loop.call_soon_threadsafe(self._acknowledged, mid)

    # --- event loop ---
    @callback
    def _refused(self, reason: str, auth: bool) -> None:
        if self._stopped:
            return
        if auth != self.auth_failed or not auth:
            _LOGGER.error("%s: MQTT connect refused: %s", self.alias, reason)
        self.auth_failed = auth
        self._on_status(self)

    @callback
    def _connected(self, session_present: bool) -> None:
        if self._stopped:
            return
        _LOGGER.info("Connected to %s:%s", self.broker["host"], self.broker["port"])
        self.connected = self.was_connected = True
        self.auth_failed = False
        self._on_status(self)
        if not session_present:  # first connection, or the broker lost its data: send everything
            self.sent.clear()
            self.disco.clear()
        self._publish(self.status_topic, "online")
        self._sync()

    @callback
    def _sync(self) -> None:
        """Bring the broker in line with the configuration; sends only what differs."""
        self._announce_status()
        for ent in [e for e in self.published if e not in self.interval_of]:
            self._remove(ent)
        for ent in self.interval_of:
            st = self.hass.states.get(ent)
            if self._valid(st):
                self.pending[ent] = st
                if ent in self.disco:
                    self._announce(ent, st)
        self._flush(list(self.interval_of))

    def _publish(self, topic: str, payload: str) -> int:
        return self.client.publish(topic, payload, qos=1, retain=True).mid

    @callback
    def _remove(self, ent: str) -> None:
        """Delete an entity from the broker; forgotten once the broker has confirmed."""
        self._publish(self._config_topic(ent), "")
        self._removing[self._publish(f"{self.alias}/{ent}", "")] = ent
        self.pending.pop(ent, None)
        self.sent.pop(ent, None)
        self.disco.pop(ent, None)

    @callback
    def _acknowledged(self, mid: int) -> None:
        ent = self._removing.pop(mid, None)
        if ent and ent not in self.interval_of and self.published.pop(ent, self) is None:
            self._save_published()

    @callback
    def _disconnected(self) -> None:
        if self._stopped or not self.connected:
            return
        _LOGGER.warning(
            "%s: disconnected from broker, changed values are sent on reconnect", self.alias
        )
        self.connected = False
        self._on_status(self)

    @staticmethod
    def _valid(st) -> bool:
        return st is not None and st.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, "")

    async def async_start(self) -> None:
        await self.hass.async_add_executor_job(self._start_client)
        self._subscribe()

    @callback
    def _subscribe(self) -> None:
        self._unsubs = [
            async_track_state_change_event(self.hass, list(self.interval_of), self._state_changed)
        ]
        for interval in self.by_interval:
            self._unsubs.append(
                async_track_time_interval(
                    self.hass, self._make_tick(interval), timedelta(seconds=interval)
                )
            )

    @callback
    def _unsubscribe(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def _start_client(self) -> None:
        b = self.broker
        # persistent session: tells after a reconnect whether the broker still has our data
        self.client = new_client(b, f"ha_{self.alias}_batch_export", clean_session=False)
        self.client.will_set(self.status_topic, "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_publish = self._on_publish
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
            return  # latest values stay pending until the connection is back
        for ent in entities:
            st = self.pending.pop(ent, None)
            if st is None or self.sent.get(ent) == st.state:
                continue
            if ent not in self.published:
                self.published[ent] = None
                self._save_published()
            if ent not in self.disco or st.attributes.get("options"):
                self._announce(ent, st)  # sent only if changed: a state must be among the options
            self._publish(f"{self.alias}/{ent}", st.state)
            self.sent[ent] = st.state

    def _config_topic(self, ent: str) -> str:
        domain, obj = ent.split(".", 1)
        node = f"{self.alias}_{obj}" if domain == "sensor" else f"{self.alias}_{domain}_{obj}"
        return f"{self.prefix}/{self._component(domain)}/{node}/config"

    @staticmethod
    def _component(domain: str) -> str:
        return "binary_sensor" if domain in BINARY_DOMAINS else "sensor"

    def _announce_status(self) -> None:
        """Connectivity sensor of this source; entities keep their last value when offline."""
        self._publish_config(
            "",
            f"{self.prefix}/binary_sensor/{self.alias}_connection/config",
            {
                "unique_id": f"{self.alias}_connection",
                "default_entity_id": f"binary_sensor.{self.alias}_connection",
                "state_topic": self.status_topic,
                "payload_on": "online",
                "payload_off": "offline",
                "device_class": "connectivity",
                "entity_category": "diagnostic",
                "device": self.device,
            },
        )

    def _publish_config(self, key: str, topic: str, cfg: dict) -> None:
        payload = json.dumps(cfg)
        if self.disco.get(key) != payload:
            self.disco[key] = payload
            self._publish(topic, payload)

    def _announce(self, ent: str, st) -> None:
        a = st.attributes
        domain, obj = ent.split(".", 1)
        component = self._component(domain)
        cfg = {
            "name": a.get("friendly_name") or ent,
            "unique_id": f"{self.alias}_{ent}",
            "default_entity_id": f"{component}.{self.alias}_{obj}",
            "state_topic": f"{self.alias}/{ent}",
            "device": self.device,
        }
        # a class unknown to the receiving domain (e.g. `outlet` of a switch) would be rejected
        classes = BinarySensorDeviceClass if component == "binary_sensor" else SensorDeviceClass
        if a.get("device_class") in list(classes):
            cfg["device_class"] = a["device_class"]
        if component == "binary_sensor":
            cfg["payload_on"] = STATE_ON
            cfg["payload_off"] = STATE_OFF
        else:
            for key in ("unit_of_measurement", "state_class"):
                if a.get(key):
                    cfg[key] = a[key]
            if domain in ("select", "input_select") and a.get("options"):
                cfg["device_class"] = "enum"
            if cfg.get("device_class") == "enum" and a.get("options"):
                cfg["options"] = list(a["options"])
        self._publish_config(ent, self._config_topic(ent), cfg)

    async def async_stop(self) -> None:
        self._stopped = True
        self._unsubscribe()
        await self.hass.async_add_executor_job(self._stop_client)

    def _stop_client(self) -> None:
        if self.client is None:
            return
        if self.connected:  # a clean disconnect does not trigger the last will
            self.connected = False
            info = self.client.publish(self.status_topic, "offline", qos=1, retain=True)
            try:
                info.wait_for_publish(2)
            except (RuntimeError, ValueError):
                pass
        self.client.disconnect()
        self.client.loop_stop()
