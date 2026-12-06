"""The 3.5 mm jack level and the Bluetooth panel.

The jack is quiet because MPD runs with mixer_type "software": its volume never
reaches the card's hardware mixer, which powers up at about 40 %. These tests
pin the reading and setting of that hardware control, and the API around it.

The Bluetooth tests use a stand-in for dbus-next: there is no BlueZ on a laptop,
and what needs pinning is the sequence of calls (scan, pair, trust, connect) and
the errors a missing adapter or an unknown device produce.
"""

from __future__ import annotations

import sys
import types

import pytest

from phoniebox import audio as audio_module


# ---------------------------------------------------------------------------
# the jack
# ---------------------------------------------------------------------------
@pytest.fixture()
def fake_amixer(monkeypatch):
    """A card whose PCM control answers like the Pi's 'Headphones' card."""
    state = {"level": 40, "muted": False, "path": "Headphone", "calls": []}

    class Finished:
        def __init__(self, stdout=""):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = 0

    def fake_run(cmd, **_kwargs):
        state["calls"].append(cmd)
        args = cmd[1:]
        if "sget" in args and audio_module.JACK_VOLUME_CONTROL in args:
            mute = "[off]" if state["muted"] else "[on]"
            return Finished(f"  Front Left: Playback {state['level']} [{state['level']}%] {mute}\n")
        if "sset" in args and audio_module.JACK_VOLUME_CONTROL in args:
            state["level"] = int(str(args[-1]).rstrip("%"))
            return Finished("")
        if "sget" in args and audio_module.JACK_PATH_CONTROL in args:
            return Finished(f"  Playback Path: {state['path']}\n")
        if "sset" in args and audio_module.JACK_PATH_CONTROL in args:
            state["path"] = args[-1]
            return Finished("")
        return Finished("")

    monkeypatch.setattr(audio_module.shutil, "which", lambda name: "/usr/bin/amixer")
    monkeypatch.setattr(audio_module.subprocess, "run", fake_run)
    monkeypatch.setattr(audio_module, "aplay_devices",
                        lambda: [{"card": 0, "id": "Headphones", "name": "bcm2835", "device": 0}])
    return state


def test_the_jack_card_is_found_by_its_name(fake_amixer):
    assert audio_module.jack_card() == "Headphones"


def test_the_level_is_read_in_percent(fake_amixer):
    assert audio_module.jack_level() == 40


def test_setting_the_level_raises_the_card_and_reports_the_result(fake_amixer):
    result = audio_module.set_jack_level(85)
    assert result["percent"] == 85
    assert result["card"] == "Headphones"
    assert any("sset" in call for call in fake_amixer["calls"])


def test_the_output_path_is_set_to_hp_when_the_card_has_it(fake_amixer):
    audio_module.set_jack_level(70)
    assert fake_amixer["path"] == audio_module.JACK_PATH_VALUE


def test_a_muted_card_is_reported_not_unmuted(fake_amixer):
    """Muting is the user's choice: the app says so instead of overriding it."""
    fake_amixer["muted"] = True
    result = audio_module.set_jack_level(80)
    assert result["muted"] is True
    assert any("muted" in step for step in result["steps"])


def test_no_jack_card_is_said_plainly(monkeypatch):
    monkeypatch.setattr(audio_module, "aplay_devices", lambda: [])
    result = audio_module.set_jack_level(80)
    assert result["card"] is None
    assert "dtparam=audio=on" in result["steps"][0]


def test_the_level_is_clamped(fake_amixer):
    assert audio_module.set_jack_level(500)["percent"] == 100
    assert audio_module.set_jack_level(-20)["percent"] == 0


# ---------------------------------------------------------------------------
# the API around it
# ---------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    from phoniebox.daemon import Context
    from phoniebox.paths import Paths
    from phoniebox.web import create_app

    paths = Paths.resolve(tmp_path)
    paths.ensure()
    context = Context(paths, fake=True)
    return TestClient(create_app(context)), context


def test_the_jack_endpoint_reports_what_the_card_says(client, fake_amixer):
    http, _ctx = client
    body = http.get("/api/audio/jack").json()
    assert body["card"] == "Headphones"
    assert body["level"] == 40
    assert body["recommended"] == audio_module.JACK_DEFAULT_LEVEL


def test_the_jack_endpoint_sets_the_level(client, fake_amixer):
    http, _ctx = client
    body = http.post("/api/audio/jack", json={"level": 85}).json()
    assert body["percent"] == 85


@pytest.mark.parametrize("level", [101, -1])
def test_the_jack_endpoint_refuses_an_impossible_level(client, fake_amixer, level):
    http, _ctx = client
    assert http.post("/api/audio/jack", json={"level": level}).status_code == 400


# ---------------------------------------------------------------------------
# Bluetooth: the call sequence and the errors
# ---------------------------------------------------------------------------
class FakeDevice:
    def __init__(self, mac="AA:BB:CC:DD:EE:FF", alias="Sony WH-1000XM4",
                 paired=False, connected=False):
        self.mac = mac
        self.alias = alias
        self.paired = paired
        self.connected = connected
        self.trusted = False
        self.calls: list[str] = []

    async def get_address(self):
        return self.mac

    async def get_alias(self):
        return self.alias

    async def get_name(self):
        return self.alias

    async def get_icon(self):
        return "audio-card"

    async def get_paired(self):
        return self.paired

    async def get_trusted(self):
        return self.trusted

    async def get_connected(self):
        return self.connected

    async def set_trusted(self, value):
        self.calls.append(f"trust={value}")
        self.trusted = value

    async def call_pair(self):
        self.calls.append("pair")
        self.paired = True

    async def call_connect(self):
        self.calls.append("connect")
        self.connected = True

    async def call_disconnect(self):
        self.calls.append("disconnect")
        self.connected = False


@pytest.fixture()
def manager(monkeypatch):
    """A BluetoothManager whose bus and device lookup are stubbed out."""
    device = FakeDevice()
    mgr = audio_module.BluetoothManager(settings=None)

    class FakeBus:
        def disconnect(self):
            pass

    async def fake_bus():
        return FakeBus()

    async def fake_device(_bus, mac):
        return device if mac == device.mac else None

    async def noop(_bus):
        return None

    monkeypatch.setattr(mgr, "_bus", fake_bus)
    monkeypatch.setattr(mgr, "_device", fake_device)
    monkeypatch.setattr(mgr, "_ensure_agent", noop)
    return mgr, device


def test_pair_trusts_and_connects_in_order(manager):
    mgr, device = manager
    result = audio_module.run_bluetooth(mgr.pair("aa:bb:cc:dd:ee:ff"))
    assert device.calls == ["pair", "trust=True", "connect"]
    assert result["connected"] is True
    assert result["steps"] == ["pair", "trust", "connect"]


def test_a_bad_address_is_refused_before_talking_to_bluez(manager):
    mgr, _device = manager
    with pytest.raises(audio_module.BluetoothError) as caught:
        audio_module.run_bluetooth(mgr.pair("not-a-mac"))
    assert "Bluetooth address" in str(caught.value)


def test_an_unknown_device_is_explained(manager):
    mgr, _device = manager
    with pytest.raises(audio_module.BluetoothError) as caught:
        audio_module.run_bluetooth(mgr.pair("11:22:33:44:55:66"))
    assert "scan for it first" in str(caught.value)


def test_disconnect(manager):
    mgr, device = manager
    device.connected = True
    result = audio_module.run_bluetooth(mgr.disconnect(device.mac))
    assert result["connected"] is False


def test_a_missing_dbus_next_says_what_to_do(monkeypatch):
    """Without the package the panel must say so, not crash."""
    monkeypatch.setitem(sys.modules, "dbus_next", None)
    with pytest.raises(audio_module.BluetoothError) as caught:
        audio_module._dbus()
    assert "dbus-next" in str(caught.value)


def test_the_bluetooth_endpoint_reports_unavailable_without_bluez(client, monkeypatch):
    monkeypatch.setitem(sys.modules, "dbus_next", None)
    http, _ctx = client
    body = http.get("/api/bluetooth").json()
    assert body["available"] is False
    assert "dbus-next" in body["error"]
    assert body["devices"] == []


def test_pairing_through_the_api_returns_the_steps(client, manager):
    mgr, device = manager
    http, context = client

    from phoniebox import web as web_module

    monkeypatch_target = web_module.audio_module.BluetoothManager
    original = monkeypatch_target

    class StubManager:
        def __init__(self, settings=None):
            self.settings = settings

        def pair(self, mac):
            return mgr.pair(mac)

    web_module.audio_module.BluetoothManager = StubManager
    try:
        response = http.post("/api/bluetooth/pair", json={"mac": device.mac})
    finally:
        web_module.audio_module.BluetoothManager = original
    assert response.status_code == 200
    assert response.json()["steps"] == ["pair", "trust", "connect"]
