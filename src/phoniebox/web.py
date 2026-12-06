"""HTTP + websocket API server (FastAPI + uvicorn).

The web UI in ``web/`` is *only* a client of this API: every button the child
page or the admin page offers maps to one endpoint documented in
``docs/api/API.md`` and in the live OpenAPI page at ``/api/docs``.

Security model, in one paragraph: the jukebox lives on a home LAN, so the
read/write API is open on that LAN by default - that is the product (a child
must be able to swipe a card without a login). System-level actions that could
hurt (audio output change, Wi-Fi, backup restore, deleting library content,
card administration) are behind the optional parent PIN. The PIN is stored as
a PBKDF2 hash; a successful check sets a signed, HttpOnly cookie. The app runs
as a normal user, never as root.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, backup, diagnostics, policy
from . import audio as audio_module
from .audio import AudioManager
from .cards import CardError, CardRecord, normalise_uid
from .library import Library, LibraryError
from .players import PlayerError
from .settings import SettingsError, password_hash, password_matches

logger = logging.getLogger(__name__)

#: What an action card is called in the UI.
ACTION_LABELS = {
    "volume_up": "Volume up",
    "volume_down": "Volume down",
    "play_pause": "Start / Pause",
    "next_track": "Next track",
    "previous_track": "Previous track",
    "shuffle": "Shuffle",
    "repeat": "Repeat",
}

COOKIE_NAME = "phoniebox_admin"
COOKIE_MAX_AGE = 60 * 60 * 12


class WebSocketHub:
    """Broadcasts state changes (player status, card scans) to every open UI."""

    def __init__(self):
        self._clients: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._clients.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._clients.discard(websocket)

    async def broadcast(self, payload: dict) -> None:
        message = json.dumps(payload, default=str)
        dead = []
        for client in list(self._clients):
            try:
                await client.send_text(message)
            except Exception:  # noqa: BLE001
                dead.append(client)
        for client in dead:
            self._clients.discard(client)

    @property
    def count(self) -> int:
        return len(self._clients)


def _broadcast(hub: "WebSocketHub", payload: dict) -> None:
    """Fire-and-forget broadcast that also works outside a running loop (tests)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(hub.broadcast(payload))


def _secret(settings) -> bytes:
    """Signing secret for the admin cookie: derived from the PIN hash."""
    return ("phoniebox|" + (settings.get("web.parent_pin_hash") or "no-pin")).encode("utf-8")


def _make_token(settings) -> str:
    stamp = str(int(time.time()))
    signature = hmac.new(_secret(settings), stamp.encode(), hashlib.sha256).hexdigest()
    return f"{stamp}.{signature}"


def _token_valid(settings, token: Optional[str]) -> bool:
    if not token or "." not in token:
        return False
    stamp, signature = token.split(".", 1)
    expected = hmac.new(_secret(settings), stamp.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return False
    try:
        return (time.time() - int(stamp)) < COOKIE_MAX_AGE
    except ValueError:
        return False


def create_app(context) -> FastAPI:
    """Build the FastAPI app around a :class:`phoniebox.daemon.Context`."""
    settings = context.settings
    cards = context.cards
    engine = context.engine
    hub = WebSocketHub()
    audio = AudioManager(settings, asoundrc=context.paths.home / ".asoundrc")
    web_dir = Path(context.paths.web_dir)

    app = FastAPI(
        title="Phoniebox Modern API",
        version=__version__,
        description="REST + websocket API. The web UI is only a client of this API.",
    )
    app.state.hub = hub
    app.state.context = context

    # The UI is normally served by this same app (same origin, no CORS needed).
    # It is only relaxed when someone deliberately sets PHONIEBOX_UI_ORIGINS
    # - e.g. the preview page, or a development server on another port.
    origins = [o.strip() for o in os.environ.get("PHONIEBOX_UI_ORIGINS", "").split(",") if o.strip()]
    if origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # ------------------------------------------------------------------ auth
    def pin_set() -> bool:
        return bool(settings.get("web.parent_pin_hash"))

    def is_admin(request: Request) -> bool:
        if not pin_set():
            return True
        return _token_valid(settings, request.cookies.get(COOKIE_NAME))

    def require_admin(request: Request) -> None:
        if not is_admin(request):
            raise HTTPException(status_code=403, detail="parent PIN required")

    def require_admin_if_pin(request: Request) -> None:
        require_admin(request)

    def kid_allowed(action: str) -> bool:
        return bool(settings.get(f"kid_mode.{action}", False))

    # ------------------------------------------------------------- meta / ui
    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.get("/api/info")
    def info(request: Request):
        return {
            "version": __version__,
            "box_name": settings.get("box.name"),
            "mdns": f"{settings.get('box.mdns_hostname')}.local",
            "pin_required": pin_set(),
            "is_admin": is_admin(request),
            "kid_mode": settings.section("kid_mode"),
            "reader_type": settings.get("reader.type"),
            "fake_mode": context.fake_mode,
        }

    # ---------------------------------------------------------------- player
    @app.get("/api/player")
    def player_status():
        return engine.status()

    @app.get("/api/player/tracks")
    def player_tracks():
        status = engine.player.get_status()
        return {"tracks": engine.session_tracks, "current": status.track_index}

    @app.post("/api/player/play")
    def player_play():
        engine.player.play()
        context.timers.activity()
        return engine.status()

    @app.post("/api/player/pause")
    def player_pause():
        engine.player.pause()
        engine._save_position(engine.player.get_status(), force=True)  # noqa: SLF001 - same package
        return engine.status()

    @app.post("/api/player/toggle")
    def player_toggle():
        engine.player.toggle_pause()
        return engine.status()

    @app.post("/api/player/next")
    def player_next():
        engine.skip(1)
        return engine.status()

    @app.post("/api/player/previous")
    def player_previous():
        engine.skip(-1)
        return engine.status()

    @app.post("/api/player/shuffle")
    def player_shuffle(payload: dict | None = None):
        """``{"enabled": true|false}``, or an empty body to flip it."""
        enabled = None if not payload or "enabled" not in payload else bool(payload["enabled"])
        engine.set_shuffle(enabled)
        return engine.status()

    @app.post("/api/player/repeat")
    def player_repeat(payload: dict | None = None):
        enabled = None if not payload or "enabled" not in payload else bool(payload["enabled"])
        engine.set_repeat(enabled)
        return engine.status()

    @app.post("/api/player/seek")
    def player_seek(payload: dict):
        try:
            engine.player.seek(int(payload.get("track_index", 0)), float(payload.get("position", 0)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return engine.status()

    @app.post("/api/player/volume")
    def player_volume(payload: dict):
        try:
            volume = engine.set_volume(int(payload.get("volume", 0)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"volume": volume}

    @app.get("/api/player/audio")
    def player_audio():
        """What the UI needs to play something without a card: every folder, every
        playlist and the audio files directly in the library root."""
        library = current_library()
        folders = _lib_call(library.tree)
        root = _lib_call(library.list_dir, "")
        playlists = _lib_call(library.playlists)
        return {
            "folders": folders,
            "files": root.get("files", []),
            "playlists": playlists,
        }

    @app.post("/api/player/play-source")
    def player_play_source(payload: dict):
        """Play a folder, playlist or file from the library - the output test."""
        kind = str(payload.get("kind") or "folder").strip().lower()
        target = str(payload.get("target") or "").strip()
        label = str(payload.get("label") or "")
        if kind not in ("folder", "playlist", "file", "tracks"):
            raise HTTPException(status_code=400, detail="kind must be folder, playlist or file")
        if kind == "tracks":
            tracks = payload.get("tracks") or []
            if not isinstance(tracks, list) or not all(isinstance(item, str) for item in tracks):
                raise HTTPException(status_code=400, detail="tracks must be a list of paths")
            library = current_library()
            checked: list[str] = []
            for item in tracks:
                found = _lib_call(library.tracks, item, recursive=False)
                if not found:
                    raise HTTPException(status_code=400, detail=f"{item} is not an audio file in the library")
                checked.extend(found)
            tracks = checked
        else:
            if not target:
                raise HTTPException(status_code=400, detail="a target is needed")
            tracks = None
        try:
            result = engine.play_source(kind if kind != "tracks" else "file",
                                        target or f"{len(tracks)} tracks", label=label,
                                        tracks=tracks)
        except (PlayerError, LibraryError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        context.timers.activity()
        _broadcast(hub, {"type": "play", "message": "play from the web UI",
                         "data": {"source": "ui"}, "status": engine.status(),
                         "uid": engine.last_scanned_uid})
        return result

    # ---------------------------------------------------------------- library
    def current_library() -> Library:
        """The library follows the settings, so a changed audio_dir takes effect at once."""
        section = settings.section("library")
        return Library(
            audio_dir=Path(section.get("audio_dir") or context.paths.audio_dir),
            playlists_dir=Path(section.get("playlists_dir") or context.paths.playlists_dir),
            allowed_extensions=section.get("allowed_extensions") or [".mp3"],
        )

    def _lib_call(function, *args, **kwargs):
        try:
            return function(*args, **kwargs)
        except LibraryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/library")
    def library_list(path: str = ""):
        return _lib_call(current_library().list_dir, path)

    @app.get("/api/library/tree")
    def library_tree():
        return {"folders": current_library().tree()}

    @app.get("/api/library/playlists")
    def library_playlists():
        return {"playlists": current_library().playlists()}

    @app.post("/api/library/folder")
    def library_folder(payload: dict, request: Request = None):  # type: ignore[assignment]
        require_admin_if_pin(request)
        name = payload.get("name", "")
        parent = payload.get("parent", "")
        return {"path": _lib_call(current_library().create_folder, parent, name)}

    @app.post("/api/library/rename")
    def library_rename(payload: dict, request: Request):
        require_admin_if_pin(request)
        return {"path": _lib_call(current_library().rename, payload.get("path", ""), payload.get("name", ""))}

    @app.post("/api/library/move")
    def library_move(payload: dict, request: Request):
        require_admin_if_pin(request)
        return {"path": _lib_call(current_library().move, payload.get("path", ""), payload.get("destination", ""))}

    @app.post("/api/library/delete")
    def library_delete(payload: dict, request: Request):
        """Deleting content is always admin-only and needs ``confirm: true``."""
        require_admin(request)
        if payload.get("confirm") is not True:
            raise HTTPException(status_code=400, detail="deleting needs {'confirm': true}")
        _lib_call(current_library().delete, payload.get("path", ""))
        context.request_rescan()
        return {"deleted": payload.get("path", "")}

    @app.post("/api/library/upload")
    async def library_upload(request: Request, files: list[UploadFile], path: str = ""):
        max_bytes = int(settings.get("library.upload_max_mb", 4096)) * 1024 * 1024
        saved = []
        total = 0
        for upload in files:
            total += 0
            data = await upload.read()
            if total + len(data) > max_bytes:
                raise HTTPException(status_code=413, detail=f"upload exceeds {max_bytes // 1024 // 1024} MB")
            total += len(data)
            import io

            try:
                saved.append(_lib_call(current_library().save_upload, path, upload.filename or "upload.bin", io.BytesIO(data)))
            except LibraryError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if settings.get("library.rescan_after_upload", True):
            context.request_rescan()
        return {"saved": saved, "bytes": total}

    @app.post("/api/library/rescan")
    def library_rescan():
        return context.request_rescan()

    @app.get("/api/library/rescan")
    def library_rescan_status():
        return context.rescan_status()

    # ------------------------------------------------------------------ cards
    def _missing_target(record) -> str:
        """A plain-language message when a card points at something absent."""
        if record.kind in policy.ACTION_KINDS:
            return ""
        library = context.library
        try:
            if record.kind == "folder":
                if not record.target:
                    return "this card has no folder yet"
                library.tracks(record.target, recursive=False)
            elif record.kind == "playlist":
                library.playlist_tracks(record.target)
        except LibraryError as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 - never break saving over a lookup
            logger.debug("could not check card target", exc_info=True)
        return ""

    def _card_payload(record) -> dict:
        """A card as the UI needs it: settings, combined-setting warnings, position."""
        item = record.to_dict()
        item["uid"] = record.uid
        if record.kind in policy.ACTION_KINDS:
            # An action card is described by what it does, not by a path.
            item["label"] = ACTION_LABELS.get(record.kind, record.kind)
            item["action"] = record.kind
            item["is_action"] = True
        item["warnings"] = [
            {"code": w.code, "message": w.message, "field": w.field}
            for w in policy.card_warnings(engine.config_for(record))
        ]
        progress = context.progress.get(record.uid)
        item["progress"] = {"track_index": progress.track_index, "position": progress.position}
        missing = _missing_target(record)
        if missing:
            item["target_problem"] = missing
        return item

    @app.get("/api/cards")
    def cards_list():
        return {"cards": [_card_payload(record) for record in cards.all()]}

    @app.get("/api/cards/last")
    def cards_last():
        return {"uid": engine.last_scanned_uid}

    @app.get("/api/cards/{uid}")
    def cards_get(uid: str):
        record = cards.get(uid)
        if record is None:
            raise HTTPException(status_code=404, detail=f"card {uid} is not registered")
        return _card_payload(record)

    @app.put("/api/cards/{uid}")
    def cards_put(uid: str, payload: dict, request: Request):
        require_admin_if_pin(request)
        partial = bool(payload.pop("partial", False))
        try:
            record = cards.upsert(uid, payload, partial=partial)
        except CardError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # A folder that does not exist is a typo the user should hear about now,
        # not a card that silently plays nothing when a child swipes it. The card
        # is still saved, so it can be fixed in the UI.
        target_problem = _missing_target(record)
        _broadcast(hub, {"type": "cards_changed", "uid": record.uid})
        if target_problem:
            logger.warning("card %s: %s", record.uid, target_problem)
        return _card_payload(record)

    @app.delete("/api/cards/{uid}")
    def cards_delete(uid: str, request: Request):
        require_admin(request)
        if not cards.delete(uid):
            raise HTTPException(status_code=404, detail="card not found")
        return {"deleted": uid}

    # ------------------------------------------------------------- playback defaults
    @app.get("/api/settings")
    def settings_get():
        data = settings.as_dict()
        data["web"] = dict(data["web"], parent_pin_hash="***" if data["web"].get("parent_pin_hash") else "")
        data["samba"] = dict(data["samba"], password="***" if data["samba"].get("password") else "")
        playback = settings.section("playback")
        data["warnings"] = [
            {"code": w.code, "message": w.message, "field": w.field}
            for w in policy.settings_warnings(policy.Defaults(
                mode=playback["default_mode"], resume=playback["default_resume"],
                second_swipe=playback["default_second_swipe"],
            ))
        ]
        data["problems"] = settings.problems
        return data

    @app.patch("/api/settings")
    def settings_patch(payload: dict, request: Request):
        require_admin(request)
        try:
            settings.update(payload)
        except SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        context.on_settings_changed(payload)
        return {"ok": True}

    @app.post("/api/settings/pin")
    def settings_pin(payload: dict, request: Request):
        new_pin = str(payload.get("pin", ""))
        current = str(payload.get("current_pin", ""))
        if pin_set() and not password_matches(current, settings.get("web.parent_pin_hash")):
            raise HTTPException(status_code=403, detail="current PIN is wrong")
        if new_pin and (not new_pin.isdigit() or not 4 <= len(new_pin) <= 8):
            raise HTTPException(status_code=400, detail="the PIN must be 4 to 8 digits")
        settings.update({"web": {"parent_pin_hash": password_hash(new_pin) if new_pin else ""}})
        return {"pin_set": bool(new_pin)}

    @app.post("/api/session")
    def session_login(payload: dict, response: Response):
        pin = str(payload.get("pin", ""))
        stored = settings.get("web.parent_pin_hash")
        if stored and not password_matches(pin, stored):
            raise HTTPException(status_code=403, detail="wrong PIN")
        response.set_cookie(COOKIE_NAME, _make_token(settings), max_age=COOKIE_MAX_AGE,
                            httponly=True, samesite="lax")
        return {"is_admin": True}

    @app.delete("/api/session")
    def session_logout(response: Response):
        response.delete_cookie(COOKIE_NAME)
        return {"is_admin": not pin_set()}

    # -------------------------------------------------------------- kid mode
    @app.get("/api/kid/state")
    def kid_state():
        playback = settings.section("playback")
        return {
            "allowed": settings.section("kid_mode"),
            "playback": {
                "default_mode": playback["default_mode"],
                "default_resume": playback["default_resume"],
                "default_second_swipe": playback["default_second_swipe"],
                "default_shuffle": playback["default_shuffle"],
            },
            "player": engine.status(),
        }

    @app.patch("/api/kid/playback")
    def kid_playback(payload: dict):
        """The only settings a child may change - and only the allowed ones."""
        allowed_keys = {
            "default_mode": "allow_mode_toggle",
            "default_resume": "allow_resume_toggle",
            "default_second_swipe": "allow_second_swipe_toggle",
            "default_shuffle": "allow_shuffle_toggle",
        }
        patch = {}
        for key, value in payload.items():
            if key not in allowed_keys:
                raise HTTPException(status_code=400, detail=f"{key} cannot be changed in kid mode")
            if not kid_allowed(allowed_keys[key]):
                raise HTTPException(status_code=403, detail=f"{key} is locked by the parent")
            patch[key] = value
        try:
            settings.update({"playback": patch})
        except SettingsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return kid_state()

    # ------------------------------------------------------------- test mode
    @app.post("/api/test/card")
    def test_card(payload: dict):
        """Simulate a card scan exactly as the reader would report it."""
        uid = payload.get("uid", "")
        try:
            uid = normalise_uid(uid)
        except CardError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        context.timers.activity()
        result = engine.card_present(uid)
        if payload.get("hold"):
            context.simulated_present = uid
        _broadcast(hub, {"type": "card", "uid": uid, "result": result})
        return result

    @app.post("/api/test/remove")
    def test_remove(payload: dict):
        uid = payload.get("uid") or context.simulated_present
        if not uid:
            raise HTTPException(status_code=400, detail="no card is simulated as present")
        context.simulated_present = None
        return engine.card_removed(uid)

    # -------------------------------------------------------------- settings extras
    @app.get("/api/audio")
    def audio_get():
        return audio.current()

    # -- the 3.5 mm jack level ---------------------------------------------
    # MPD runs with mixer_type "software", so its volume never reaches the
    # card's hardware mixer, which powers up at ~40 % - that is why the jack is
    # quiet. These two endpoints read and set that hardware level directly.
    @app.get("/api/audio/jack")
    def audio_jack_get():
        card = audio_module.jack_card()
        return {
            "card": card,
            "level": audio_module.jack_level(card),
            "control": audio_module.JACK_VOLUME_CONTROL,
            "recommended": audio_module.JACK_DEFAULT_LEVEL,
            "present": card is not None,
        }

    @app.post("/api/audio/jack")
    def audio_jack_post(payload: dict, request: Request):
        require_admin(request)
        try:
            level = int(payload.get("level", audio_module.JACK_DEFAULT_LEVEL))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="level must be a number from 0 to 100") from exc
        if not 0 <= level <= 100:
            raise HTTPException(status_code=400, detail="level must be from 0 to 100")
        return audio_module.set_jack_level(level)

    # -- Bluetooth headphones ----------------------------------------------
    # Pairing needs a human in the loop (a headset may want a confirmation), so
    # these are separate calls the UI makes in order: scan, pair, connect.
    def _bluetooth_call(coro_factory):
        """Run one Bluetooth call and turn a BlueZ refusal into a 400 the UI can show."""
        from .audio import BluetoothError, run_bluetooth

        try:
            return run_bluetooth(coro_factory())
        except BluetoothError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/bluetooth")
    def bluetooth_get():
        from .audio import BluetoothError

        manager = audio_module.BluetoothManager(settings)
        try:
            adapter = _bluetooth_call(manager.adapter_state)
            devices = _bluetooth_call(manager.known_devices)
        except HTTPException as exc:
            # No bluez / no D-Bus: say so instead of failing the page.
            return {"available": False, "error": str(exc.detail), "adapter": None,
                    "devices": [], "selected": ""}
        return {"available": True, "error": None, "adapter": adapter, "devices": devices,
                "selected": settings.section("audio").get("bluetooth_mac", "")}

    @app.post("/api/bluetooth/power")
    def bluetooth_power(payload: dict, request: Request):
        require_admin(request)
        manager = audio_module.BluetoothManager(settings)
        return _bluetooth_call(lambda: manager.set_powered(bool(payload.get("on", True))))

    @app.post("/api/bluetooth/scan")
    def bluetooth_scan(payload: dict | None = None, request: Request = None):
        require_admin(request)
        seconds = float((payload or {}).get("seconds", 12))
        manager = audio_module.BluetoothManager(settings)
        devices = _bluetooth_call(lambda: manager.scan(seconds))
        return {"devices": devices}

    @app.post("/api/bluetooth/pair")
    def bluetooth_pair(payload: dict, request: Request):
        require_admin(request)
        manager = audio_module.BluetoothManager(settings)
        return _bluetooth_call(lambda: manager.pair(str(payload.get("mac", ""))))

    @app.post("/api/bluetooth/connect")
    def bluetooth_connect(payload: dict, request: Request):
        require_admin(request)
        manager = audio_module.BluetoothManager(settings)
        return _bluetooth_call(lambda: manager.connect(str(payload.get("mac", ""))))

    @app.post("/api/bluetooth/disconnect")
    def bluetooth_disconnect(payload: dict, request: Request):
        require_admin(request)
        manager = audio_module.BluetoothManager(settings)
        return _bluetooth_call(lambda: manager.disconnect(str(payload.get("mac", ""))))

    @app.post("/api/bluetooth/forget")
    def bluetooth_forget(payload: dict, request: Request):
        require_admin(request)
        manager = audio_module.BluetoothManager(settings)
        return _bluetooth_call(lambda: manager.forget(str(payload.get("mac", ""))))

    @app.post("/api/audio")
    def audio_post(payload: dict, request: Request):
        require_admin(request)
        try:
            return audio.apply(
                payload.get("output", "jack"),
                device_name=payload.get("device_name", ""),
                bluetooth_mac=payload.get("bluetooth_mac", ""),
                i2s_overlay=payload.get("i2s_overlay", "max98357a"),
                apply_now=bool(payload.get("apply_now", False)),
            )
        except (ValueError, SettingsError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/timers/sleep")
    def timers_sleep(payload: dict):
        minutes = int(payload.get("minutes", 0))
        context.timers.set_sleep_timer(minutes)
        settings.update({"timers": {"sleep_timer_minutes": max(0, minutes)}})
        return context.timers.state()

    @app.get("/api/timers")
    def timers_get():
        return context.timers.state()

    @app.get("/api/wifi/status")
    def wifi_status():
        return diagnostics.network()

    @app.get("/api/wifi/networks")
    def wifi_networks():
        import subprocess

        try:
            output = subprocess.run(
                ["nmcli", "-t", "-f", "SSID,SECURITY,SIGNAL", "device", "wifi", "list"],
                capture_output=True, text=True, timeout=20,
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=503, detail=f"NetworkManager is not available: {exc}") from exc
        networks = []
        for line in output.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[0]:
                networks.append({"ssid": parts[0], "security": parts[1], "signal": int(parts[2] or 0)})
        return {"networks": networks}

    @app.post("/api/wifi/connect")
    def wifi_connect(payload: dict, request: Request):
        require_admin(request)
        import subprocess

        ssid = str(payload.get("ssid", ""))
        password = str(payload.get("password", ""))
        if not ssid:
            raise HTTPException(status_code=400, detail="ssid is required")
        command = ["nmcli", "device", "wifi", "connect", ssid]
        if password:
            command += ["password", password]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "connection failed")
        return {"connected": True, "output": result.stdout.strip()}

    # ------------------------------------------------------------ diagnostics
    @app.get("/api/diagnostics")
    def diagnostics_get(lines: int = 200):
        lines = max(20, min(int(lines), 2000))
        payload = diagnostics.collect(
            context.reader.status() if context.reader else None,
            {"output": settings.get("audio.output"), "cards": audio.current()["available"]["alsa_cards"]},
            __version__,
        )
        payload["logs"] = diagnostics.recent_logs(lines)
        payload["resume"] = context.progress.all()
        payload["playback_rules"] = {
            "defaults": settings.section("playback"),
            "reader": settings.section("reader"),
        }
        payload["websocket_clients"] = hub.count
        return payload

    # ---------------------------------------------------------------- backup
    @app.get("/api/backup")
    def backup_download():
        path = backup.create_backup(context.paths.config_dir)
        return FileResponse(path, filename=path.name, media_type="application/gzip")

    @app.post("/api/restore")
    async def restore_upload(file: UploadFile, dry_run: bool = True, request: Request = None):  # type: ignore[assignment]
        require_admin(request)
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as handle:
            handle.write(await file.read())
            temp_path = Path(handle.name)
        try:
            summary = backup.restore_backup(temp_path, context.paths.config_dir, dry_run=dry_run)
        except backup.BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            temp_path.unlink(missing_ok=True)
        if not dry_run:
            context.reload_from_disk()
        summary["restart_required"] = not dry_run
        return summary

    # ------------------------------------------------------------- websocket
    @app.websocket("/api/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await hub.connect(websocket)
        try:
            await websocket.send_text(json.dumps({"type": "status", "data": engine.status()}, default=str))
            while True:
                message = await websocket.receive_text()
                if message == "ping":
                    await websocket.send_text(json.dumps({"type": "pong", "t": time.time()}))
        except WebSocketDisconnect:
            hub.disconnect(websocket)
        except Exception:  # noqa: BLE001
            hub.disconnect(websocket)

    @app.get("/api/docs", include_in_schema=False)
    def api_docs_redirect():
        return JSONResponse({"openapi": "/openapi.json", "swagger": "/docs", "redoc": "/redoc"})

    # --------------------------------------------------------------- static
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    else:
        logger.warning("web folder %s not found - serving API only", web_dir)

    return app
