"""Real Home Assistant, fake MQTT client."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from custom_components.mqtt_batch_export import DOMAIN
import custom_components.mqtt_batch_export as mbe
from homeassistant.setup import async_setup_component

FILE = "mqtt_batch_export.yaml"
MAIN = """\
# main source
alias: mha
device:
  model: HA Test  # shown in the UI
broker:
  host: 192.0.2.1
  username: mha
  password: !secret my_password
groups:
  one:
    interval: 60
    entities:
    - sensor.a  # note
    - sensor.b
  two:
    interval: 30
    entities: [sensor.c]
"""
SECRETS = "# secrets\nmy_password: 'old'\nother: \"x\"\n"
SECOND = """\
sources:
  - alias: b2
    broker: {host: 192.0.2.2}
    groups:
      all: {interval: 60, entities: [sensor.a]}
"""


class FakeClient:
    """Answers with the CONNACK code set in `codes[host]` (0 = ok, None = no answer)."""

    instances: list[FakeClient] = []
    codes: dict[str, int | None] = {}

    def __init__(self, _api, client_id, clean_session) -> None:
        self.client_id = client_id
        self.published: list[tuple[str, str]] = []
        self.running = False
        self.login = None
        self.will = None
        self.ack = True
        self.mid = 0
        FakeClient.instances.append(self)

    def username_pw_set(self, username, password):
        self.login = (username, password)

    def will_set(self, topic, payload, qos, retain):
        self.will = (topic, payload)

    def tls_set(self): ...
    def reconnect_delay_set(self, **_): ...

    def connect_async(self, host, port, keepalive):
        self.host = host

    def connect(self, host, port, keepalive):
        self.host = host
        if self.codes.get(host, 0) is None:
            raise OSError("unreachable")

    def loop_start(self):
        self.running = True
        self.answer(self.codes.get(self.host, 0))

    def answer(self, code, session_present=False):
        if code is not None:
            flags = SimpleNamespace(session_present=session_present)
            self.on_connect(self, None, flags, SimpleNamespace(is_failure=code > 0, value=code))

    def disconnect(self): ...

    def loop_stop(self):
        self.running = False

    def publish(self, topic, payload, qos, retain):
        self.published.append((topic, payload))
        self.mid += 1
        mid = self.mid
        if self.ack:
            self.on_publish(self, None, mid)
        return SimpleNamespace(mid=mid, wait_for_publish=lambda _timeout: None)

    def take(self) -> list[tuple[str, str]]:
        """What was published since the last call."""
        new, self.published = self.published, []
        return new


@pytest.fixture(scope="session")
def mock_bluetooth_adapters():
    """Not needed here; the original depends on a matching version of habluetooth."""


@pytest.fixture(autouse=True)
def fake_mqtt(monkeypatch):
    FakeClient.instances = []
    FakeClient.codes = {}
    monkeypatch.setattr(mbe.mqtt, "Client", FakeClient)


@pytest.fixture
def cfg(hass, tmp_path, enable_custom_integrations) -> Path:
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "secrets.yaml").write_text(SECRETS)
    (tmp_path / FILE).write_text(MAIN)
    for ent in "abc":
        hass.states.async_set(f"sensor.{ent}", "1")
    return tmp_path


def running() -> dict[str, FakeClient]:
    """Active exporters by alias."""
    return {
        c.client_id.removeprefix("ha_").removesuffix("_batch_export"): c
        for c in FakeClient.instances
        if c.running
    }


async def add_entry(hass, alias="mha", yaml_line=False, **kwargs):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    entry = MockConfigEntry(
        domain=DOMAIN, version=3, unique_id=alias, data={"file": FILE, "alias": alias}, **kwargs
    )
    entry.add_to_hass(hass)
    if DOMAIN not in hass.config.components:
        assert await async_setup_component(hass, DOMAIN, {DOMAIN: None} if yaml_line else {})
    elif not entry.disabled_by:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
