"""The same rules, driven through the real engine with a fake player.

:mod:`test_policy` proves the decisions; this file proves the wiring:
progress is saved and read back, hold mode pauses and continues on the
same track and second, the volume cap holds, and a corrupt resume file
does not stop the box from booting.
"""

from __future__ import annotations

import json

import pytest

from phoniebox.cards import CardStore
from phoniebox.engine import PlaybackEngine
from phoniebox.players import FakePlayer
from phoniebox.progress import ProgressStore
from phoniebox.settings import SettingsStore


class Clock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture()
def rig(tmp_path):
    clock = Clock()
    settings = SettingsStore(tmp_path / "settings.yaml")
    settings.update({
        "playback": {"default_mode": "swipe", "default_resume": "restart",
                     "default_second_swipe": "toggle_pause", "max_volume": 80,
                     "startup_volume": 40, "ignore_same_card_within": 1.5},
        "kid_mode": {"volume_limit": 100},
    })
    cards = CardStore(tmp_path / "cards.yaml")
    progress = ProgressStore(tmp_path / "progress.json", flush_interval=0.0, clock=clock)
    player = FakePlayer(track_durations=[10.0, 20.0, 30.0], clock=clock)
    tracks = {
        "Music/Album": ["Music/Album/01.mp3", "Music/Album/02.mp3", "Music/Album/03.mp3"],
        "Audio/Book": ["Audio/Book/01.mp3", "Audio/Book/02.mp3", "Audio/Book/03.mp3"],
    }

    def resolve(record):
        return tracks.get(record.target, [])

    events = []
    engine = PlaybackEngine(cards, settings, progress, player, resolve, clock=clock,
                            on_event=events.append, save_interval=0.0)
    engine.player = player
    return {
        "clock": clock, "settings": settings, "cards": cards, "progress": progress,
        "player": player, "engine": engine, "events": events,
    }


def test_resume_card_continues_after_removal_and_reboot(rig):
    """Resume: swipe, listen 90 s, lift, 'reboot', swipe again - same spot."""
    cards, engine, player, clock = rig["cards"], rig["engine"], rig["player"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Audio/Book", "resume": "resume"})

    engine.card_present("A1B2C3D4")
    assert player.state == "play"
    assert player.uris[0].endswith("01.mp3")

    clock.advance(12.0)
    engine.tick()  # saves position
    engine.card_removed("A1B2C3D4")  # swipe mode: keeps playing
    assert player.state == "play"

    # "Reboot": a brand new engine and progress store on the same files.
    progress2 = ProgressStore(rig["progress"].path, flush_interval=0.0, clock=clock)
    engine2 = PlaybackEngine(cards, rig["settings"], progress2, player, lambda r: [
        "Audio/Book/01.mp3", "Audio/Book/02.mp3", "Audio/Book/03.mp3",
    ], clock=clock)
    player.stop()
    result = engine2.card_present("A1B2C3D4")
    assert result["action"] == "play"
    assert result["track_index"] == 0
    assert result["position"] == pytest.approx(12.0, abs=0.5)


def test_restart_card_ignores_saved_position(rig):
    cards, engine, player = rig["cards"], rig["engine"], rig["player"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Music/Album", "resume": "restart"})
    rig["progress"].set("A1B2C3D4", 2, 25.0)

    result = engine.card_present("A1B2C3D4")
    assert (result["track_index"], result["position"]) == (0, 0.0)


def test_hold_card_pauses_on_removal_and_continues_on_return(rig):
    cards, engine, player, clock = rig["cards"], rig["engine"], rig["player"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Audio/Book",
                              "mode": "hold", "resume": "resume"})
    engine.card_present("A1B2C3D4")
    clock.advance(30.0)
    engine.tick()
    assert player.state == "play"

    engine.card_removed("A1B2C3D4")
    assert player.state == "pause"
    assert rig["progress"].get("A1B2C3D4").position == pytest.approx(30.0, abs=0.5)

    clock.advance(600.0)  # card is away for ten minutes
    engine.card_present("A1B2C3D4")
    assert player.state == "play"
    assert player.position == pytest.approx(30.0, abs=0.5)


def test_hold_restart_rewinds_track_on_removal(rig):
    cards, engine, player, clock = rig["cards"], rig["engine"], rig["player"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Audio/Book", "mode": "hold_restart"})
    engine.card_present("A1B2C3D4")
    clock.advance(45.0)
    engine.tick()
    engine.card_removed("A1B2C3D4")
    assert player.state == "pause"
    assert rig["progress"].get("A1B2C3D4").position == 0.0


def test_second_swipe_toggles_pause(rig):
    cards, engine, player, clock = rig["cards"], rig["engine"], rig["player"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Music/Album", "second_swipe": "toggle_pause"})
    engine.card_present("A1B2C3D4")
    clock.advance(2.0)
    assert engine.card_present("A1B2C3D4")["action"] == "toggle_pause"
    assert player.state == "pause"
    clock.advance(2.0)
    assert engine.card_present("A1B2C3D4")["action"] == "toggle_pause"
    assert player.state == "play"


def test_debounce_ignores_a_double_report_of_the_same_card(rig):
    cards, engine, clock = rig["cards"], rig["engine"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Music/Album"})
    engine.card_present("A1B2C3D4")
    clock.advance(0.2)
    assert engine.card_present("A1B2C3D4")["action"] == "debounced"


def test_unknown_card_is_reported_not_played(rig):
    result = rig["engine"].card_present("DEADBEEF")
    assert result["action"] == "unknown_card"
    assert rig["engine"].last_scanned_uid == "DEADBEEF"


def test_volume_is_capped_by_settings(rig):
    rig["settings"].update({"playback": {"max_volume": 65}, "kid_mode": {"volume_limit": 100}})
    assert rig["engine"].set_volume(100) == 65
    assert rig["player"].volume == 65


def test_kid_mode_volume_limit_wins_when_lower(rig):
    rig["settings"].update({"playback": {"max_volume": 90}, "kid_mode": {"volume_limit": 45}})
    assert rig["engine"].set_volume(80) == 45


def test_finished_source_starts_over_next_time(rig):
    """After the last track ends, the saved position is cleared so the next
    start is from the top (while a loaded, stopped session is still a second
    swipe - see test_second_swipe_after_the_source_stopped_is_a_first_swipe)."""
    cards, engine, player, clock = rig["cards"], rig["engine"], rig["player"], rig["clock"]
    cards.upsert("A1B2C3D4", {"kind": "folder", "target": "Music/Album", "resume": "resume"})
    engine.card_present("A1B2C3D4")
    player.seek(2, 29.9)  # last track
    clock.advance(1.0)
    engine.tick()  # saves position on the last track
    assert rig["progress"].get("A1B2C3D4").track_index == 2
    player.stop()
    player.position = 0.0
    player.track_index = 2
    engine.tick()  # end of source detected -> position marked completed
    assert rig["progress"].get("A1B2C3D4").is_empty

    # A fresh engine (after a reboot) starts the card from the top.
    player.stop()
    engine2 = PlaybackEngine(cards, rig["settings"], rig["progress"], player,
                             lambda r: ["Music/Album/01.mp3", "Music/Album/02.mp3", "Music/Album/03.mp3"],
                             clock=clock)
    result = engine2.card_present("A1B2C3D4")
    assert result["action"] == "play"
    assert player.track_index == 0
    assert player.position == 0.0


def test_corrupt_progress_file_is_survived(tmp_path):
    path = tmp_path / "progress.json"
    path.write_text("{ this is not json", encoding="utf-8")
    store = ProgressStore(path, flush_interval=0.0)
    assert store.all() == {}
    assert list(tmp_path.glob("progress.json.corrupt-*")), "corrupt file should be moved aside"
    store.set("A1", 1, 5.0)
    assert json.loads(path.read_text())["entries"]["A1"]["track_index"] == 1


def test_progress_write_is_atomic(tmp_path):
    path = tmp_path / "progress.json"
    store = ProgressStore(path, flush_interval=0.0)
    store.set("A1", 3, 12.5)
    store.set("A2", 0, 1.0)
    data = json.loads(path.read_text())
    assert set(data["entries"]) == {"A1", "A2"}
    # No temporary files left behind
    assert not list(tmp_path.glob(".progress.json.*"))
