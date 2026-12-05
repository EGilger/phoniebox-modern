"""The 'add a card' path the UI uses, driven through the real API.

The UI adds a card by swiping it (or typing its ID) and then calling
``PUT /api/cards/{uid}``. These tests prove that path works for every kind of
card, and that the websocket message the UI listens for carries the UID.
"""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient

from phoniebox.daemon import Context
from phoniebox.paths import Paths
from phoniebox.web import create_app


@pytest.fixture()
def client(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    context = Context(paths, fake=True)
    (paths.audio_dir / "Kids" / "Peppa").mkdir(parents=True)
    (paths.audio_dir / "Kids" / "Peppa" / "01.mp3").write_bytes(b"\xff\xfb" + b"0" * 200)
    return TestClient(create_app(context)), context, paths


def test_swipe_then_add_a_folder_card(client):
    http, context, paths = client
    # A card the box has never seen: the scan is reported as unknown.
    first = http.post("/api/test/card", json={"uid": "a1b2c3d4"}).json()
    assert first["action"] == "unknown_card"
    assert http.get("/api/cards/last").json()["uid"] == "A1B2C3D4"

    # The UI's "Add this card" button.
    created = http.put("/api/cards/A1B2C3D4", json={
        "kind": "folder",
        "target": "Kids/Peppa",
        "title": "Peppa",
        "mode": "swipe",
        "resume": "restart",
        "second_swipe": "toggle_pause",
    })
    assert created.status_code == 200
    body = created.json()
    assert body["uid"] == "A1B2C3D4"
    assert body["target"] == "Kids/Peppa"
    assert body["warnings"] == []

    # Now the same card plays.
    again = http.post("/api/test/card", json={"uid": "A1B2C3D4"}).json()
    assert again["action"] == "play"
    assert http.get("/api/player").json()["player"]["state"] == "play"

    listed = http.get("/api/cards").json()["cards"]
    assert [card["uid"] for card in listed] == ["A1B2C3D4"]


def test_add_card_with_a_lowercase_id_is_normalised(client):
    http, _context, _paths = client
    created = http.put("/api/cards/deadbeef", json={"kind": "folder", "target": "Kids/Peppa"})
    assert created.status_code == 200
    assert created.json()["uid"] == "DEADBEEF"
    assert http.get("/api/cards/DEADBEEF").status_code == 200


def test_add_card_with_a_missing_folder_is_saved_but_flagged(client):
    """Saving still succeeds (the card can be fixed), but the UI hears about it."""
    http, _context, _paths = client
    answer = http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Nope/Missing"})
    assert answer.status_code == 200
    body = answer.json()
    assert "does not exist" in body["target_problem"]
    listed = http.get("/api/cards").json()["cards"]
    assert listed[0]["target_problem"]


def test_a_good_folder_has_no_target_problem(client):
    http, _context, _paths = client
    body = http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"}).json()
    assert "target_problem" not in body


def test_add_card_rejects_an_empty_uid(client):
    http, _context, _paths = client
    assert http.put("/api/cards/", json={"kind": "folder", "target": "Kids/Peppa"}).status_code in (404, 405)


def test_add_radio_card_needs_no_library(client):
    http, _context, _paths = client
    created = http.put("/api/cards/11223344", json={
        "kind": "radio", "target": "http://stream.example.com/live.mp3", "title": "Radio",
    })
    assert created.status_code == 200
    assert created.json()["kind"] == "radio"


def test_adding_the_same_card_twice_updates_it(client):
    http, _context, _paths = client
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa", "title": "Peppa"})
    updated = http.put("/api/cards/A1B2C3D4", json={
        "kind": "folder", "target": "Kids/Peppa", "title": "Peppa Pig",
    })
    assert updated.json()["title"] == "Peppa Pig"
    assert len(http.get("/api/cards").json()["cards"]) == 1


def test_engine_event_for_a_scan_carries_the_uid(client):
    """The UI's 'waiting for a card' button reads payload.uid."""
    http, context, _paths = client
    seen = []

    class Hub:  # the daemon only broadcasts when a hub exists
        async def broadcast(self, payload):
            seen.append(payload)

    context.hub = Hub()
    context._schedule_broadcast = seen.append  # no event loop needed

    # A real event, produced by the engine itself when a card is added.
    http.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    http.post("/api/test/card", json={"uid": "A1B2C3D4"})
    assert seen, "the engine emitted no event at all"
    assert seen[-1]["uid"] == "A1B2C3D4"
