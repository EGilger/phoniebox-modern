"""Regressions for the systemd start-up failures.

Three bugs were reported from a real Pi 4 on Trixie:

1. the daemon kept broadcasting to a closed event loop after the web server
   thread ended, flooding ``web.log`` with ``RuntimeError: Event loop is closed``;
2. the same in ``_on_engine_event``;
3. ``engine.shutdown()`` crashed on SIGTERM when MPD was already gone.

Each test here fails on the old code.
"""

from __future__ import annotations

import asyncio

import pytest

from phoniebox.cards import CardStore
from phoniebox.daemon import Context
from phoniebox.engine import PlaybackEngine
from phoniebox.paths import Paths
from phoniebox.players import PlayerError, PlayerStatus
from phoniebox.progress import ProgressStore
from phoniebox.settings import SettingsStore


class ClosedLoop:
    """A loop that has been closed, like uvicorn's after it shuts down."""

    def is_closed(self) -> bool:
        return True


class Recorder:
    def __init__(self):
        self.messages = []

    async def broadcast(self, payload):
        self.messages.append(payload)


@pytest.fixture()
def context(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    return Context(paths, fake=True)


def test_broadcast_is_skipped_when_the_loop_is_closed(context):
    hub = Recorder()
    context.hub = hub
    context._loop = ClosedLoop()
    # Before the fix this raised RuntimeError from run_coroutine_threadsafe.
    context._broadcast_status()
    context._on_engine_event(type("E", (), {"kind": "card", "message": "x", "data": {}})())
    assert hub.messages == []


def test_broadcast_survives_a_loop_that_closes_mid_call(context, monkeypatch):
    """uvloop raises a bare RuntimeError; it must not reach the polling loop."""
    hub = Recorder()
    context.hub = hub
    context._loop = type("OpenLoop", (), {"is_closed": lambda self: False})()

    def boom(coro, loop):
        coro.close()
        raise RuntimeError("Event loop is closed")

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", boom)
    context._broadcast_status()
    assert context._loop is None  # forgotten, so the next tick does not retry


def test_broadcast_does_nothing_without_a_server(context):
    context.hub = Recorder()
    context._loop = None
    context._broadcast_status()  # must not raise


class UnreachablePlayer:
    """Stands in for MPD after ``systemctl stop mpd``."""

    def get_status(self):
        raise PlayerError("Connection refused")

    def __getattr__(self, name):
        raise PlayerError("Connection refused")


def test_shutdown_survives_an_unreachable_player(tmp_path):
    settings = SettingsStore(tmp_path / "settings.yaml")
    cards = CardStore(tmp_path / "cards.yaml")
    progress = ProgressStore(tmp_path / "progress.json", flush_interval=0.0)
    engine = PlaybackEngine(cards, settings, progress, UnreachablePlayer(), lambda r: [])
    progress.set("A1B2C3D4", 1, 42.0)
    engine.shutdown()  # must not raise
    assert progress.get("A1B2C3D4").position == pytest.approx(42.0)


def test_shutdown_still_saves_when_the_player_answers(tmp_path):
    class GoodPlayer:
        def get_status(self):
            return PlayerStatus(state="play", track_index=0, elapsed=7.5, duration=60.0,
                                volume=40, uri="a.mp3", playlist_length=1)

    settings = SettingsStore(tmp_path / "settings.yaml")
    cards = CardStore(tmp_path / "cards.yaml")
    progress = ProgressStore(tmp_path / "progress.json", flush_interval=0.0)
    engine = PlaybackEngine(cards, settings, progress, GoodPlayer(), lambda r: [])
    engine.active_uid = "A1B2C3D4"
    engine.shutdown()
    assert progress.get("A1B2C3D4").position == pytest.approx(7.5)
