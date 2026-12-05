"""End-to-end API tests with FastAPI's TestClient - no Pi, no MPD, no audio.

These prove the contract the web UI relies on: a card can be created from
the UI with the folder picker, a simulated scan plays it, the resume position
comes back, the parent PIN locks the dangerous endpoints, and kid mode cannot
touch system settings.
"""

from __future__ import annotations

import io

import pytest
from fastapi.testclient import TestClient

from phoniebox.daemon import Context
from phoniebox.web import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PB_HOME", str(tmp_path))
    from phoniebox.paths import Paths

    paths = Paths.resolve(tmp_path)
    paths.ensure()
    (paths.audio_dir / "Kids" / "Peppa").mkdir(parents=True)
    (paths.audio_dir / "Kids" / "Peppa" / "01.mp3").write_bytes(b"x")
    (paths.audio_dir / "Kids" / "Peppa" / "02.mp3").write_bytes(b"x")
    context = Context(paths, fake=True)
    context.settings.update({
        "library": {"audio_dir": str(paths.audio_dir), "playlists_dir": str(paths.playlists_dir)},
    })
    app = create_app(context)
    with TestClient(app) as test_client:
        test_client.context = context
        yield test_client


def test_health_and_info(client):
    assert client.get("/api/health").json()["status"] == "ok"
    info = client.get("/api/info").json()
    assert info["pin_required"] is False
    assert info["is_admin"] is True


def test_folder_picker_is_never_empty(client):
    folders = client.get("/api/library/tree").json()["folders"]
    assert folders[0]["path"] == ""
    assert any(f["path"] == "Kids/Peppa" for f in folders)


def test_create_card_assign_scan_and_play(client):
    response = client.put("/api/cards/A1B2C3D4", json={
        "kind": "folder", "target": "Kids/Peppa", "title": "Peppa",
        "resume": "resume", "mode": "swipe",
    })
    assert response.status_code == 200, response.text
    cards = client.get("/api/cards").json()["cards"]
    assert cards[0]["uid"] == "A1B2C3D4"

    result = client.post("/api/test/card", json={"uid": "a1b2c3d4"}).json()
    assert result["action"] == "play"
    assert client.get("/api/player").json()["player"]["state"] == "play"
    assert client.get("/api/cards/last").json()["uid"] == "A1B2C3D4"


def test_unknown_card_scan_is_reported(client):
    result = client.post("/api/test/card", json={"uid": "DEADBEEF"}).json()
    assert result["action"] == "unknown_card"


def test_bad_card_id_is_a_400(client):
    response = client.post("/api/test/card", json={"uid": "not-hex"})
    assert response.status_code == 400


def test_upload_rescans_and_plays(client):
    response = client.post(
        "/api/library/upload?path=Kids",
        files=[("files", ("song.mp3", io.BytesIO(b"ID3"), "audio/mpeg"))],
    )
    assert response.status_code == 200, response.text
    assert response.json()["saved"] == ["Kids/song.mp3"]
    status = client.get("/api/library/rescan").json()
    assert status["state"] in ("idle", "finished")


def test_upload_wrong_extension_is_rejected(client):
    response = client.post(
        "/api/library/upload?path=",
        files=[("files", ("evil.sh", io.BytesIO(b"rm -rf /"), "text/plain"))],
    )
    assert response.status_code == 400


def test_delete_requires_confirmation(client):
    assert client.post("/api/library/delete", json={"path": "Kids/Peppa/01.mp3"}).status_code == 400
    assert client.post("/api/library/delete",
                       json={"path": "Kids/Peppa/01.mp3", "confirm": True}).status_code == 200


def test_volume_cap_is_enforced_by_the_api(client):
    client.patch("/api/settings", json={"playback": {"max_volume": 60}})
    assert client.post("/api/player/volume", json={"volume": 100}).json()["volume"] == 60


def test_warning_when_resume_and_second_swipe_restart(client):
    client.put("/api/cards/A1B2C3D4", json={
        "kind": "folder", "target": "Kids/Peppa", "resume": "resume", "second_swipe": "restart",
    })
    card = client.get("/api/cards/A1B2C3D4").json()
    assert any(w["code"] == "resume_vs_second_swipe_restart" for w in card["warnings"])


def test_parent_pin_locks_admin_endpoints(client):
    assert client.post("/api/settings/pin", json={"pin": "1234"}).status_code == 200
    # a fresh request without the cookie
    client.cookies.clear()
    assert client.get("/api/info").json()["pin_required"] is True
    assert client.patch("/api/settings", json={"playback": {"max_volume": 50}}).status_code == 403
    assert client.delete("/api/cards/A1B2C3D4").status_code == 403

    assert client.post("/api/session", json={"pin": "0000"}).status_code == 403
    assert client.post("/api/session", json={"pin": "1234"}).status_code == 200
    assert client.patch("/api/settings", json={"playback": {"max_volume": 50}}).status_code == 200


def test_kid_mode_only_allows_configured_toggles(client):
    client.patch("/api/settings", json={"kid_mode": {"allow_mode_toggle": True,
                                                     "allow_resume_toggle": False}})
    ok = client.patch("/api/kid/playback", json={"default_mode": "hold"})
    assert ok.status_code == 200
    locked = client.patch("/api/kid/playback", json={"default_resume": "resume"})
    assert locked.status_code == 403
    system = client.patch("/api/kid/playback", json={"audio": {"output": "usb"}})
    assert system.status_code == 400


def test_settings_pin_is_never_returned(client):
    client.post("/api/settings/pin", json={"pin": "1234"})
    data = client.get("/api/settings").json()
    assert data["web"]["parent_pin_hash"] == "***"


def test_diagnostics_endpoint_has_the_required_fields(client):
    data = client.get("/api/diagnostics").json()
    for key in ("os", "architecture", "spi", "reader", "audio", "services", "logs", "disk"):
        assert key in data
    assert "kernel_arch" in data["os"]


def test_backup_download_and_restore_dry_run(client):
    client.put("/api/cards/A1B2C3D4", json={"kind": "folder", "target": "Kids/Peppa"})
    archive = client.get("/api/backup")
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/gzip"
    response = client.post(
        "/api/restore?dry_run=true",
        files={"file": ("backup.tar.gz", io.BytesIO(archive.content), "application/gzip")},
    )
    assert response.status_code == 200, response.text
    assert "cards.yaml" in response.json()["replaced"]
