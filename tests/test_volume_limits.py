"""One volume ceiling, whichever screen the parent edits it on.

The child screen's slider was built from min(playback.max_volume,
kid_mode.volume_limit). Raising "Maximum volume" to 85 therefore left the
slider at 60, because the child limit was still 60 - and nothing on the
Settings page said why.
"""

from __future__ import annotations

import pytest

from phoniebox.daemon import Context
from phoniebox.paths import Paths


@pytest.fixture()
def client(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    folder = paths.audio_dir / "Kids"
    folder.mkdir(parents=True)
    (folder / "a.mp3").write_bytes(b"\xff\xfb" + b"0" * 200)
    context = Context(paths, fake=True)
    from fastapi.testclient import TestClient

    from phoniebox.web import create_app

    return TestClient(create_app(context)), context


def cap(client):
    """The ceiling the API reports - what the child screen's slider is built from."""
    return client.get("/api/player").json()["max_volume"]


def test_fresh_box_starts_at_the_child_limit(client):
    """Default: 60, so the shipped box is quiet until a parent raises it."""
    client, _ = client
    assert cap(client) == 60


def test_raising_the_maximum_raises_the_child_limit_with_it(client):
    """The reported bug: 85 saved, slider stuck at 60."""
    client, _ = client
    client.patch("/api/settings", json={"playback": {"max_volume": 85}})
    assert cap(client) == 85
    assert client.post("/api/player/volume", json={"volume": 95}).json() == {"volume": 85}


def test_raising_the_child_limit_raises_the_maximum(client):
    """The same in the other direction - either number moves both."""
    client, context = client
    client.patch("/api/settings", json={"kid_mode": {"volume_limit": 75}})
    assert cap(client) == 75
    assert context.settings.get("playback.max_volume") == 75


def test_lowering_a_limit_pulls_the_playing_volume_down_at_once(client):
    """A limit that only bites at the next card is not a limit."""
    client, _ = client
    client.patch("/api/settings", json={"playback": {"max_volume": 85}})
    client.post("/api/player/volume", json={"volume": 85})
    client.patch("/api/settings", json={"playback": {"max_volume": 50}})
    assert cap(client) == 50
    assert client.get("/api/player").json()["player"]["volume"] == 50
    assert client.post("/api/player/volume", json={"volume": 90}).json() == {"volume": 50}


def test_a_patch_that_sets_both_keeps_the_lower_one(client):
    client, context = client
    client.patch("/api/settings",
                 json={"playback": {"max_volume": 90}, "kid_mode": {"volume_limit": 40}})
    assert cap(client) == 40
    assert context.settings.get("playback.max_volume") == 90
    assert context.settings.get("kid_mode.volume_limit") == 40


def test_the_old_settings_file_is_read_as_it_is(client, tmp_path):
    """A box installed before this change keeps both numbers from its file."""
    client, context = client
    context.settings.update({"playback": {"max_volume": 70}})
    context.settings.update({"kid_mode": {"volume_limit": 45}})
    assert cap(client) == 45


def test_a_volume_limit_cannot_exceed_one_hundred(client):
    """Out of range is refused and nothing is written - not quietly clamped."""
    client, context = client
    response = client.patch("/api/settings", json={"playback": {"max_volume": 140}})
    assert response.status_code == 400
    assert context.settings.get("playback.max_volume") == 85
    assert context.settings.get("kid_mode.volume_limit") == 60
