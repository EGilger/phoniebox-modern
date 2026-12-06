"""Action cards: a card that turns the volume up or down, or starts and pauses.

The point of these cards is that a box is usable with no phone in your hand.
They act on the player, never on a source, so a child can turn the music down
without the story being replaced.
"""

from __future__ import annotations

import pytest

from phoniebox import policy
from phoniebox.cards import CardError, CardRecord
from phoniebox.daemon import Context
from phoniebox.paths import Paths
from phoniebox.policy import (
    ACTION_KINDS,
    EMPTY_PROGRESS,
    Card,
    CardConfig,
    Defaults,
    NoOp,
    ReaderState,
    RepeatToggle,
    ShuffleToggle,
    Skip,
    TogglePause,
    VolumeChange,
    on_card_present,
    on_card_removed,
)


def config(kind, volume_step=None):
    return CardConfig(
        card=Card(uid="11111111", kind=kind, volume_step=volume_step),
        mode="swipe", resume="restart", second_swipe="toggle_pause",
        shuffle=False, repeat=False,
    )


def state(loaded=True, playing=True, active_uid="A1B2C3D4"):
    return ReaderState(card_on_reader="11111111", active_uid=active_uid,
                       playing=playing, loaded=loaded, active_card_still_present=False)


# ---------------------------------------------------------------------------
# the rules
# ---------------------------------------------------------------------------
def test_the_action_kinds_exist():
    assert ACTION_KINDS == (
        "volume_up", "volume_down", "play_pause",
        "next_track", "previous_track", "shuffle", "repeat",
    )
    for kind in ACTION_KINDS:
        assert Card(uid="11111111", kind=kind).kind == kind


@pytest.mark.parametrize("kind,direction", [("next_track", 1), ("previous_track", -1)])
def test_skip_action_cards(kind, direction):
    cfg = config(kind)
    action = on_card_present(cfg, state(loaded=True))
    assert isinstance(action, Skip)
    assert action.direction == direction


@pytest.mark.parametrize("kind", ["next_track", "previous_track"])
def test_skip_action_cards_do_nothing_without_a_session(kind):
    cfg = config(kind)
    assert isinstance(on_card_present(cfg, state(loaded=False)), NoOp)


@pytest.mark.parametrize("kind,action_type", [("shuffle", ShuffleToggle), ("repeat", RepeatToggle)])
def test_shuffle_and_repeat_cards_flip_a_setting(kind, action_type):
    cfg = config(kind)
    assert isinstance(on_card_present(cfg, state()), action_type)


def test_second_swipe_previous_track():
    cfg = CardConfig(
        card=Card(uid="11111111", kind="folder", target="x", second_swipe="previous_track"),
        mode="swipe", resume="restart", second_swipe="previous_track",
        shuffle=False, repeat=False,
    )
    action = on_card_present(cfg, state(active_uid="11111111", loaded=True, playing=True),
                             EMPTY_PROGRESS)
    assert isinstance(action, Skip) and action.direction == -1


@pytest.mark.parametrize("kind,delta", [("volume_up", 10), ("volume_down", -10)])
def test_a_volume_card_moves_the_volume(kind, delta):
    action = on_card_present(config(kind), state())
    assert isinstance(action, VolumeChange)
    assert action.delta == delta


def test_the_volume_step_is_per_card():
    assert on_card_present(config("volume_up", volume_step=25), state()).delta == 25
    assert on_card_present(config("volume_down", volume_step=5), state()).delta == -5


def test_an_odd_step_is_refused():
    with pytest.raises(ValueError):
        Card(uid="11111111", kind="volume_up", volume_step=7)


def test_a_volume_card_acts_every_time_it_is_placed():
    """Not a second swipe: a volume card is placed again and again on purpose."""
    cfg = config("volume_up")
    for _ in range(3):
        assert isinstance(on_card_present(cfg, state()), VolumeChange)


def test_a_play_pause_card_toggles():
    assert isinstance(on_card_present(config("play_pause"), state(playing=True)), TogglePause)
    assert isinstance(on_card_present(config("play_pause"), state(playing=False)), TogglePause)


def test_a_play_pause_card_does_nothing_without_a_source():
    action = on_card_present(config("play_pause"), state(loaded=False, playing=False))
    assert isinstance(action, NoOp)
    assert "nothing is loaded" in action.reason


def test_an_action_card_does_not_take_over_the_session():
    """The card that owns the music stays the owner."""
    for kind in ACTION_KINDS:
        action = on_card_present(config(kind), state(active_uid="A1B2C3D4"))
        assert not isinstance(action, policy.Play)


def test_removing_an_action_card_does_nothing():
    for kind in ACTION_KINDS:
        assert isinstance(on_card_removed(config(kind), state()), NoOp)


def test_an_action_card_warns_that_play_settings_are_ignored():
    warnings = policy.card_warnings(config("volume_up"))
    assert any(w.code == "settings_on_action_card" for w in warnings)


# ---------------------------------------------------------------------------
# the card store
# ---------------------------------------------------------------------------
def test_a_record_needs_no_target_for_an_action_card():
    record = CardRecord.from_dict("11111111", {"kind": "volume_up", "volume_step": 15})
    assert record.target == ""
    assert record.volume_step == 15
    assert record.to_policy_card().volume_step == 15


def test_a_record_rejects_an_unknown_kind_and_a_bad_step():
    with pytest.raises(CardError):
        CardRecord.from_dict("11111111", {"kind": "volume_louder"})
    with pytest.raises(CardError):
        CardRecord.from_dict("11111111", {"kind": "volume_up", "volume_step": 7})


def test_volume_step_survives_a_round_trip():
    record = CardRecord.from_dict("11111111", {"kind": "volume_down", "volume_step": 20})
    again = CardRecord.from_dict(record.uid, record.to_dict())
    assert again.volume_step == 20


# ---------------------------------------------------------------------------
# through the engine and the API
# ---------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    folder = paths.audio_dir / "Kids" / "Peppa"
    folder.mkdir(parents=True)
    for name in ("01.mp3", "02.mp3"):
        (folder / name).write_bytes(b"\xff\xfb" + b"0" * 200)
    context = Context(paths, fake=True)
    from fastapi.testclient import TestClient

    from phoniebox.web import create_app

    return TestClient(create_app(context)), context


def test_the_api_accepts_the_three_cards(client):
    http, _context = client
    for uid, kind in (("11111111", "volume_up"), ("22222222", "volume_down"),
                      ("33333333", "play_pause")):
        answer = http.put(f"/api/cards/{uid}", json={"kind": kind})
        assert answer.status_code == 200, answer.text
    listed = {card["uid"]: card for card in http.get("/api/cards").json()["cards"]}
    assert listed["11111111"]["label"] == "Volume up"
    assert listed["33333333"]["is_action"] is True
    assert "target_problem" not in listed["11111111"]


def test_a_volume_card_changes_the_volume_and_keeps_the_music(client):
    http, context = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    http.put("/api/cards/11111111", json={"kind": "volume_up", "volume_step": 10})
    http.put("/api/cards/22222222", json={"kind": "volume_down", "volume_step": 10})

    context.engine.card_present("A1B2C3D4")
    start = http.get("/api/player").json()["player"]["volume"]

    assert context.engine.card_present("11111111") == {"action": "volume",
                                                      "volume": start + 10, "previous": start}
    assert context.engine.card_present("11111111")["volume"] == start + 20
    assert context.engine.card_present("22222222")["volume"] == start + 10

    # the story is untouched: same card, still playing, same track
    status = http.get("/api/player").json()
    assert status["active_uid"] == "A1B2C3D4"
    assert status["player"]["state"] == "play"


def test_a_play_pause_card_pauses_and_resumes(client):
    http, context = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    http.put("/api/cards/33333333", json={"kind": "play_pause"})
    context.engine.card_present("A1B2C3D4")

    context.engine.card_present("33333333")
    assert http.get("/api/player").json()["player"]["state"] == "pause"
    context.engine.card_present("33333333")
    assert http.get("/api/player").json()["player"]["state"] == "play"
    assert http.get("/api/player").json()["active_uid"] == "A1B2C3D4"


def test_the_volume_cap_still_holds(client):
    """A volume card cannot take the box past the kid-mode limit."""
    http, context = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    http.put("/api/cards/11111111", json={"kind": "volume_up", "volume_step": 25})
    context.engine.card_present("A1B2C3D4")
    cap = http.get("/api/player").json()["max_volume"]
    for _ in range(10):
        volume = context.engine.card_present("11111111")["volume"]
    assert volume == cap
