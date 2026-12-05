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
