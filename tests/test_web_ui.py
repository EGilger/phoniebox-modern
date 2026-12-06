"""Serve the web UI and check it against a real (fake-hardware) backend.

The UI is plain HTML/CSS/JS with no build step, so these tests check three
things that a browser would otherwise find only by hand:

* every file the page references exists and is served;
* the JavaScript parses (``node --check``);
* the pages are reachable and the API answers the shapes the UI reads.

They do **not** render the page - a headless browser is not part of the test
environment. Anything visual is marked untested.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from phoniebox.daemon import Context
from phoniebox.paths import Paths
from phoniebox.web import create_app

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


@pytest.fixture()
def client(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    (paths.audio_dir / "Kids" / "Peppa").mkdir(parents=True)
    (paths.audio_dir / "Kids" / "Peppa" / "01.mp3").write_bytes(b"x")
    context = Context(paths, fake=True)
    with TestClient(create_app(context)) as test_client:
        yield test_client


def test_the_ui_files_exist():
    for name in ("index.html", "style.css", "app.js"):
        assert (WEB_DIR / name).is_file(), f"web/{name} is missing"


def test_index_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    body = response.text
    assert "app.js" in body and "style.css" in body
    # No external resources: the UI must work on a LAN without internet.
    assert "http://" not in body.replace("http://www.w3.org", "")
    assert "cdn" not in body.lower()


def test_assets_are_served(client):
    assert client.get("/style.css").status_code == 200
    assert client.get("/app.js").status_code == 200


def test_ui_loads_nothing_from_the_internet():
    for name in ("index.html", "app.js", "style.css"):
        text = (WEB_DIR / name).read_text(encoding="utf-8")
        for marker in ("//cdn.", "cdnjs", "unpkg.com", "jsdelivr", "googleapis"):
            assert marker not in text, f"web/{name} references {marker}"


def test_javascript_parses():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed - cannot syntax-check app.js")
    result = subprocess.run([node, "--check", str(WEB_DIR / "app.js")],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_ui_never_injects_server_text_as_html():
    """All server text goes through textContent; innerHTML is only for our own markup."""
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" in source
    # The only innerHTML use is the helper's `html:` attribute, documented as static.
    uses = [line.strip() for line in source.splitlines() if "innerHTML" in line]
    assert len(uses) <= 2, uses


def resolve_route(schema, concrete: str):
    """Find the OpenAPI route for a UI path.

    A path with a template (``/api/cards/${uid}``) is matched against the
    parameterised routes (``/api/cards/{uid}``); the exact route wins over a
    prefix match, so ``/api/timers`` is not confused with ``/api/timers/sleep``.
    """
    head = concrete.rstrip("/")
    if "{" in concrete:
        # A template path: its concrete prefix is a collection, so only a
        # parameterised route that starts with it can be the match.
        for route in schema:
            if "{" in route and route.startswith(head + "/"):
                return route
        return None
    # Exact first: /api/timers must not resolve to /api/timers/sleep.
    for route in schema:
        if route.rstrip("/") == head:
            return route
    return None


def test_endpoints_the_ui_needs_are_present(client):
    """Every route the UI calls exists - catches a typo between UI and API."""
    import re

    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    schema = client.get("/openapi.json").json()["paths"]
    # Template literals such as `/api/cards/${uid}` -> a concrete path.
    calls = re.findall(r"api\.(?:get|post|put|patch|del|form)\(\s*[`']([^`']+)[`']", source)
    assert len(calls) > 20, f"only {len(calls)} API calls found in app.js"
    missing = []
    for path in sorted(set(calls)):
        concrete = path.split("${")[0].rstrip("/")
        if not concrete:
            continue
        if resolve_route(schema, concrete) is None:
            missing.append(path)
    assert not missing, f"the UI calls routes the API does not have: {missing}"


def test_ui_paths_are_called_with_the_documented_methods(client):
    """A GET endpoint called with POST would fail silently in the browser."""
    import re

    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    schema = client.get("/openapi.json").json()["paths"]
    method_map = {"get": "get", "post": "post", "put": "put", "patch": "patch",
                  "del": "delete", "form": "post"}
    problems = []
    for verb, path in re.findall(r"api\.(get|post|put|patch|del|form)\(\s*[`']([^`']+)[`']", source):
        concrete = path.split("${")[0].rstrip("/")
        if not concrete:
            continue
        if "${" in path:  # keep the marker so the route match knows it is a template
            concrete = path.split("${")[0].rstrip("/") + "/${...}"
        route = resolve_route(schema, concrete)
        if route is None:
            continue
        if method_map[verb] not in schema[route]:
            problems.append(f"{verb.upper()} {path} (route {route} has {sorted(schema[route])})")
    assert not problems, problems


def test_kid_state_shape_the_ui_reads(client):
    data = client.get("/api/kid/state").json()
    assert set(data) >= {"allowed", "playback", "player"}
    assert "allow_mode_toggle" in data["allowed"]
    assert "default_resume" in data["playback"]


def test_player_shape_the_ui_reads(client):
    data = client.get("/api/player").json()
    assert set(data) >= {"player", "max_volume", "last_scanned_uid", "active_title"}
    assert set(data["player"]) >= {"state", "elapsed", "duration", "volume", "track_index"}


def test_library_shapes_the_ui_reads(client):
    listing = client.get("/api/library").json()
    assert set(listing) >= {"path", "folders", "files"}
    tree = client.get("/api/library/tree").json()
    assert tree["folders"][0]["path"] == "", "the folder picker must always have the root"
    assert any(folder["path"] == "Kids/Peppa" for folder in tree["folders"])


def test_settings_shape_the_ui_reads(client):
    data = client.get("/api/settings").json()
    for section in ("playback", "kid_mode", "box", "audio", "samba", "warnings", "problems"):
        assert section in data, section


def test_diagnostics_shape_the_ui_reads(client):
    data = client.get("/api/diagnostics").json()
    for key in ("os", "architecture", "spi", "reader", "audio", "services", "logs", "disk"):
        assert key in data, key


# ---------------------------------------------------------------------------
# The music page is the child's page
# ---------------------------------------------------------------------------
def test_the_music_page_has_no_way_into_the_parent_screens_but_the_gear():
    """One discreet gear - not a tab bar and not a 'Parent area' button."""
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    index = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="gear"' in index, "the gear button is gone from index.html"
    assert "$('#gear')?.addEventListener('click', openParentScreens)" in source
    assert "gear.hidden = state.view !== 'kid'" in source
    # The tab bar is hidden unless a parent screen is open.
    assert 'id="nav"' in index and "hidden" in index.split('id="nav"')[1][:40]
    assert "nav.hidden = !parentNav" in source
    # The card-behaviour choices moved to Settings.
    assert "How a card behaves" not in source
    assert "href: '#login', text:" not in source


def test_test_mode_is_gone():
    """The test screen was a debugging aid; the box is working and it is removed."""
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "renderTest" not in source
    assert "/api/test/card" not in source
    assert "'Test mode'" not in source


def test_card_behaviour_lives_in_settings():
    source = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "selectNamed('default_mode'" in source
    assert "selectNamed('default_resume'" in source
    assert "selectNamed('default_second_swipe'" in source
