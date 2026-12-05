"""Generate docs/api/API.md from the real routes.

Run after changing web.py:

    .venv/Scripts/python.exe tools/gen_api_docs.py       # Windows
    .venv/bin/python tools/gen_api_docs.py               # on the Pi

The reference is read out of the FastAPI app, so it cannot drift from the code.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from phoniebox.daemon import Context  # noqa: E402
from phoniebox.paths import Paths  # noqa: E402
from phoniebox.web import create_app  # noqa: E402

GROUPS = [
    ("Meta", "Health and what the box is"),
    ("Player", "Playback control; the child screen uses these"),
    ("Library", "Folders, files, uploads and the MPD rescan"),
    ("Cards", "The card database"),
    ("Settings", "Playback defaults, the parent PIN, sessions"),
    ("Kid mode", "What a child may change"),
    ("Test mode", "Simulate a card scan without hardware"),
    ("Audio", "Which output the box plays on"),
    ("Timers", "Sleep timer"),
    ("Wi-Fi", "Network status and joining a network"),
    ("Diagnostics", "Everything needed to debug a box"),
    ("Backup", "Backup and restore of settings, cards and positions"),
    ("Live updates", "Websocket"),
]


def group_for(path: str) -> str:
    if path.startswith("/api/player"):
        return "Player"
    if path.startswith("/api/library"):
        return "Library"
    if path.startswith("/api/cards"):
        return "Cards"
    if path.startswith("/api/kid"):
        return "Kid mode"
    if path.startswith("/api/test"):
        return "Test mode"
    if path.startswith("/api/audio"):
        return "Audio"
    if path.startswith("/api/timers"):
        return "Timers"
    if path.startswith("/api/wifi"):
        return "Wi-Fi"
    if path.startswith("/api/diagnostics"):
        return "Diagnostics"
    if path in ("/api/backup", "/api/restore"):
        return "Backup"
    if path.startswith("/api/ws"):
        return "Live updates"
    if path.startswith(("/api/settings", "/api/session")):
        return "Settings"
    return "Meta"


def main() -> int:
    home = Path(tempfile.mkdtemp(prefix="pb-docs-"))
    paths = Paths.resolve(home)
    paths.ensure()
    context = Context(paths, fake=True)
    app = create_app(context)
    schema = app.openapi()

    by_group: dict[str, list[tuple[str, str, dict]]] = {name: [] for name, _ in GROUPS}
    for path, operations in sorted(schema["paths"].items()):
        for method, operation in sorted(operations.items()):
            by_group[group_for(path)].append((method.upper(), path, operation))

    lines = [
        "# API reference",
        "",
        "Generated from the running FastAPI app by `tools/gen_api_docs.py` — do not",
        "edit by hand. The live, interactive version is at `/api/docs` on the box",
        "(OpenAPI JSON at `/openapi.json`).",
        "",
        "## Access",
        "",
        "* Everything is served on the home LAN. A child must be able to swipe a card",
        "  without logging in, so **playback and reading are open**.",
        "* System-level actions are behind the optional **parent PIN**: audio output,",
        "  Wi-Fi, settings, deleting library content, card administration, restore.",
        "  Without a PIN set they are open too (first run).",
        "* The PIN is checked by `POST /api/session`, which sets a signed HttpOnly",
        "  cookie. Endpoints that need it answer **403** when it is missing or wrong.",
        "* Errors are always `{\"detail\": \"…\"}` with a plain-language message.",
        "",
        "## Endpoints",
        "",
    ]
    for name, description in GROUPS:
        entries = by_group[name]
        if not entries:
            continue
        lines.append(f"### {name}")
        lines.append("")
        lines.append(description)
        lines.append("")
        lines.append("| Method | Path | Summary |")
        lines.append("|---|---|---|")
        for method, path, operation in entries:
            summary = (operation.get("summary") or "").replace("|", "\\|")
            lines.append(f"| `{method}` | `{path}` | {summary} |")
        lines.append("")

        for method, path, operation in entries:
            lines.append(f"#### `{method} {path}`")
            lines.append("")
            doc = (operation.get("description") or operation.get("summary") or "").strip()
            if doc:
                lines.append(doc)
                lines.append("")
            params = operation.get("parameters") or []
            if params:
                lines.append("Parameters:")
                lines.append("")
                for param in params:
                    where = param.get("in")
                    required = "required" if param.get("required") else "optional"
                    lines.append(f"* `{param['name']}` ({where}, {required})")
                lines.append("")
            body = operation.get("requestBody")
            if body:
                lines.append("Request body: JSON (see `/openapi.json` for the schema).")
                lines.append("")
            responses = operation.get("responses") or {}
            codes = ", ".join(sorted(responses))
            lines.append(f"Responses: {codes}.")
            lines.append("")

    lines += [
        "## Shapes the web UI relies on",
        "",
        "```text",
        "GET /api/player",
        "{",
        '  "player": {"state": "play|pause|stop", "track_index": 0, "elapsed": 12.3,',
        '             "duration": 214.0, "title": "", "artist": "", "album": "",',
        '             "uri": "", "volume": 40, "playlist_length": 12},',
        '  "active_uid": "A1B2C3D4", "active_title": "Peppa", "active_target": "Kids/Peppa",',
        '  "last_scanned_uid": "A1B2C3D4", "last_action": "first swipe", "max_volume": 60',
        "}",
        "",
        "GET /api/cards  ->  {\"cards\": [{uid, kind, target, title, mode, resume,",
        '                        second_swipe, shuffle, repeat, warnings[], progress{}}]}',
        "",
        "GET /api/library/tree  ->  {\"folders\": [{\"path\": \"\", \"name\": \"/\", \"depth\": 0}, …]}",
        "GET /api/kid/state     ->  {\"allowed\": {…}, \"playback\": {…}, \"player\": {…}}",
        "```",
        "",
    ]

    target = ROOT / "docs" / "api" / "API.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {target} ({len(lines)} lines, {sum(len(v) for v in by_group.values())} endpoints)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
