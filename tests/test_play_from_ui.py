"""Playing music straight from the web UI - the "does the speaker work?" button.

A parent has to be able to check the audio output without owning a card, and
without disturbing the card a child left half-way through a story.
"""

from __future__ import annotations

import pytest

from phoniebox.daemon import Context
from phoniebox.paths import Paths


@pytest.fixture()
def client(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    folder = paths.audio_dir / "Kids" / "Peppa"
    folder.mkdir(parents=True)
    for name in ("01.mp3", "02.mp3"):
        (folder / name).write_bytes(b"\xff\xfb" + b"0" * 200)
    (paths.audio_dir / "single.mp3").write_bytes(b"\xff\xfb" + b"0" * 200)
    (paths.playlists_dir / "mix.m3u").write_text(
        "Kids/Peppa/01.mp3\nKids/Peppa/02.mp3\n", encoding="utf-8")

    context = Context(paths, fake=True)
    from fastapi.testclient import TestClient

    from phoniebox.web import create_app

    return TestClient(create_app(context)), context


def test_what_can_be_played_is_listed(client):
    http, _context = client
    body = http.get("/api/player/audio").json()
    assert any(folder["path"] == "Kids/Peppa" for folder in body["folders"])
    assert any(item["name"] == "single.mp3" for item in body["files"])
    assert any(item["name"] == "mix.m3u" for item in body["playlists"])


def test_play_a_folder(client):
    http, context = client
    answer = http.post("/api/player/play-source",
                       json={"kind": "folder", "target": "Kids/Peppa", "label": "Peppa"})
    assert answer.status_code == 200
    assert answer.json()["tracks"] == 2
    status = http.get("/api/player").json()
    assert status["player"]["state"] == "play"
    assert status["source"] == "ui"
    assert status["active_title"] == "Peppa"
    assert context.engine.session_tracks == ["Kids/Peppa/01.mp3", "Kids/Peppa/02.mp3"]


def test_play_one_file(client):
    http, _context = client
    answer = http.post("/api/player/play-source", json={"kind": "file", "target": "single.mp3"})
    assert answer.status_code == 200
    assert answer.json()["tracks"] == 1


def test_play_a_playlist(client):
    http, _context = client
    answer = http.post("/api/player/play-source", json={"kind": "playlist", "target": "mix.m3u"})
    assert answer.status_code == 200
    assert answer.json()["tracks_list"] == ["Kids/Peppa/01.mp3", "Kids/Peppa/02.mp3"]


def test_an_explicit_track_list(client):
    http, _context = client
    answer = http.post("/api/player/play-source",
                       json={"kind": "tracks", "tracks": ["Kids/Peppa/01.mp3"]})
    assert answer.status_code == 200
    assert answer.json()["tracks"] == 1


@pytest.mark.parametrize("payload,expected", [
    ({"kind": "folder", "target": "Nope"}, 400),
    ({"kind": "folder"}, 400),
    ({"kind": "song", "target": "Kids/Peppa"}, 400),
    ({"kind": "tracks", "tracks": ["not-there.mp3"]}, 400),
    ({"kind": "tracks", "tracks": "Kids/Peppa/01.mp3"}, 400),
])
def test_bad_requests_are_rejected(client, payload, expected):
    http, _context = client
    assert http.post("/api/player/play-source", json=payload).status_code == expected


def test_a_preview_does_not_touch_a_card_position(client):
    """A child's story is left exactly where it was."""
    http, context = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    context.engine.card_present("A1B2C3D4")
    context.progress.set("A1B2C3D4", 1, 42.5)

    http.post("/api/player/play-source", json={"kind": "folder", "target": "Kids/Peppa"})
    assert context.engine.active_uid == "ui-preview"
    saved = context.progress.get("A1B2C3D4")
    assert (saved.track_index, saved.position) == (1, 42.5)
    assert context.progress.get_raw("A1B2C3D4")["completed"] is False


def test_a_real_card_swipe_takes_over_from_a_preview(client):
    http, context = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    http.post("/api/player/play-source", json={"kind": "folder", "target": "Kids/Peppa"})
    context.engine.card_present("A1B2C3D4")
    status = http.get("/api/player").json()
    assert status["source"] == "card"
    assert status["active_uid"] == "A1B2C3D4"
    # the card has no name, so its target is what the UI shows
    assert status["active_target"] == "Kids/Peppa"
    assert status["active_title"] == ""


# ---------------------------------------------------------------------------
# session controls: skip, shuffle, repeat
# ---------------------------------------------------------------------------
def test_skip_moves_through_the_session(client):
    _http, ctx = client
    ctx.engine.play_source("tracks", "session", tracks=["a.mp3", "b.mp3", "c.mp3"])
    assert ctx.engine.skip(1)["track_index"] == 1
    assert ctx.engine.skip(1)["track_index"] == 2
    assert ctx.engine.skip(-1)["track_index"] == 1


def test_skip_with_nothing_loaded_does_nothing(client):
    _http, ctx = client
    assert ctx.engine.skip(1)["action"] == "noop"


def test_shuffle_and_repeat_toggle_and_are_reported(client):
    _http, ctx = client
    ctx.engine.play_source("tracks", "session", tracks=["a.mp3", "b.mp3"])
    assert ctx.engine.set_shuffle()["shuffle"] is True
    assert ctx.engine.status()["controls"]["shuffle"] is True
    assert ctx.engine.set_shuffle()["shuffle"] is False
    assert ctx.engine.set_repeat(True)["repeat"] is True
    assert ctx.engine.status()["controls"]["repeat"] is True
    assert ctx.engine.status()["controls"]["can_skip"] is True


def test_the_player_reports_its_own_shuffle_and_repeat(client):
    """The UI lights the buttons from the player, not from what it asked for."""
    _http, ctx = client
    ctx.engine.play_source("tracks", "session", tracks=["a.mp3", "b.mp3"])
    ctx.engine.player.set_shuffle(True)
    ctx.engine.player.set_repeat(True)
    status = ctx.engine.player.get_status().to_dict()
    assert status["shuffle"] is True and status["repeat"] is True


def test_the_skip_endpoints_work(client):
    http, _ctx = client
    http.post("/api/player/play-source", json={"kind": "folder", "target": "Kids/Peppa"})
    assert http.post("/api/player/next").json()["player"]["track_index"] == 1
    assert http.post("/api/player/previous").json()["player"]["track_index"] == 0
    assert http.post("/api/player/shuffle", json={}).json()["controls"]["shuffle"] is True
    assert http.post("/api/player/repeat", json={"enabled": True}).json()["controls"]["repeat"] is True
