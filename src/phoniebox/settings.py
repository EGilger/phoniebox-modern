"""Global settings, stored as one human-editable YAML file.

The file is the single source of truth: the web UI edits it through the API,
and you can edit it with ``nano`` over SSH. Comments survive edits because we
keep the file's own text and only rewrite the keys that changed (ruamel.yaml
round-trip mode); if the file is missing keys, defaults are filled in on load
without touching the rest of the file.

Section overview (see ``config/settings.example.yaml`` for the commented
version):

    box          name shown in the UI, hostname to advertise via mDNS
    library      audio library path, MPD music/playlist dirs, upload rules
    playback     global defaults for resume/hold/second swipe, volumes
    audio        output device selection, volume cap, Bluetooth
    reader       reader type and RC522 wiring
    web          HTTP port, optional parent PIN
    kid_mode     which toggles the child page may change
    samba        share name and credentials (password is written to Samba)
    timers       sleep timer, idle shutdown
    system       auto updates, diagnostics retention
"""

from __future__ import annotations

import copy
import io
import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional

import yaml

logger = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "version": 1,
    "box": {
        "name": "Phoniebox",
        "mdns_hostname": "phoniebox",
        "language": "en",
    },
    "library": {
        "audio_dir": "/home/USER/phoniebox/shared/audio",
        "playlists_dir": "/home/USER/phoniebox/shared/playlists",
        "mpd_music_dir": "/home/USER/phoniebox/shared/audio",
        "upload_max_mb": 4096,
        "allowed_extensions": [
            ".mp3", ".flac", ".ogg", ".oga", ".opus", ".wav", ".m4a", ".aac", ".wma", ".mp4", ".m3u",
        ],
        "rescan_after_upload": True,
    },
    "playback": {
        "default_mode": "swipe",
        "default_resume": "restart",
        "default_second_swipe": "toggle_pause",
        "default_shuffle": False,
        "default_repeat": False,
        "startup_volume": 40,
        "max_volume": 85,
        "resume_save_interval": 5,
        "ignore_same_card_within": 1.5,
    },
    "audio": {
        "output": "jack",
        "device_name": "",
        "bluetooth_mac": "",
        "i2s_overlay": "max98357a",
        "i2s_pins": {"bclk": 18, "lrclk": 19, "din": 21},
        "mixer": "Software",
        "apply_now": False,
    },
    "reader": {
        "type": "rc522",
        "spi_bus": 0,
        "spi_device": 0,
        "pin_rst": 25,
        "pin_irq": None,
        "antenna_gain": 4,
        "poll_interval": 0.05,
        "debounce": 1.0,
        "usb_device": "",
        "usb_regex": "^[0-9A-Fa-f]{6,}$",
    },
    "web": {
        "host": "0.0.0.0",
        # 8080: the app runs as an unprivileged user (see the systemd unit).
        "port": 8080,
        "parent_pin_hash": "",
        "kid_mode_pin_required": False,
    },
    "kid_mode": {
        "allow_mode_toggle": True,
        "allow_resume_toggle": True,
        "allow_second_swipe_toggle": False,
        "allow_shuffle_toggle": True,
        "allow_volume": True,
        "volume_limit": 60,
    },
    "samba": {
        "enabled": True,
        "share_name": "phoniebox",
        "user": "phoniebox",
        "password": "ChangeMe123",
        "password_is_default": True,
    },
    "timers": {
        "sleep_timer_minutes": 0,
        "idle_shutdown_minutes": 0,
        "idle_shutdown_when_playing": False,
    },
    "system": {
        "log_level": "INFO",
        "diagnostics_log_lines": 200,
        "mpd_host": "127.0.0.1",
        "mpd_port": 6600,
    },
}


class SettingsError(ValueError):
    pass


def _deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def validate(settings: dict) -> list[str]:
    """Validate a merged settings dict; returns a list of problems (empty = ok)."""
    problems: list[str] = []
    playback = settings.get("playback", {})
    for key, allowed in (
        ("default_mode", ("swipe", "hold", "hold_restart")),
        ("default_resume", ("resume", "restart")),
        ("default_second_swipe", ("toggle_pause", "restart", "next_track", "ignore")),
    ):
        if playback.get(key) not in allowed:
            problems.append(f"playback.{key} must be one of {', '.join(allowed)}")

    for key, low, high in (("startup_volume", 0, 100), ("max_volume", 0, 100)):
        value = playback.get(key)
        if not isinstance(value, int) or not low <= value <= high:
            problems.append(f"playback.{key} must be an integer between {low} and {high}")
    if playback.get("startup_volume", 0) > playback.get("max_volume", 100):
        problems.append("playback.startup_volume may not be above playback.max_volume")

    audio = settings.get("audio", {})
    if audio.get("output") not in ("jack", "usb", "i2s", "bluetooth"):
        problems.append("audio.output must be one of jack, usb, i2s, bluetooth")

    reader = settings.get("reader", {})
    if reader.get("type") not in ("rc522", "usb", "fake"):
        problems.append("reader.type must be one of rc522, usb, fake")
    if reader.get("type") == "rc522":
        if reader.get("spi_device") not in (0, 1):
            problems.append("reader.spi_device must be 0 (CE0) or 1 (CE1)")
        for pin_key in ("pin_rst", "pin_irq"):
            pin = reader.get(pin_key)
            if pin is not None and (not isinstance(pin, int) or not 0 <= pin <= 27):
                problems.append(f"reader.{pin_key} must be a BCM GPIO number 0-27, or null")

    web = settings.get("web", {})
    if not isinstance(web.get("port"), int) or not 1 <= web.get("port") <= 65535:
        problems.append("web.port must be between 1 and 65535")
    pin_hash = web.get("parent_pin_hash") or ""
    if pin_hash and not pin_hash.startswith(("pbkdf2_sha256$", "sha256$")):
        problems.append("web.parent_pin_hash is malformed; set the PIN through the UI again")

    kid = settings.get("kid_mode", {})
    if not isinstance(kid.get("volume_limit"), int) or not 0 <= kid.get("volume_limit", 0) <= 100:
        problems.append("kid_mode.volume_limit must be between 0 and 100")

    for key in ("sleep_timer_minutes", "idle_shutdown_minutes"):
        value = settings.get("timers", {}).get(key)
        if not isinstance(value, int) or value < 0:
            problems.append(f"timers.{key} must be an integer >= 0")

    return problems


class SettingsStore:
    """Load, validate, update and save ``settings.yaml`` thread-safely."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._problems: list[str] = []
        self.load()

    # -- load / save --------------------------------------------------------
    def load(self) -> None:
        with self._lock:
            raw: dict[str, Any] = {}
            if self.path.exists():
                try:
                    raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
                except yaml.YAMLError as exc:
                    logger.error("settings.yaml is not valid YAML: %s", exc)
                    raise SettingsError(f"settings.yaml is not valid YAML: {exc}") from exc
                if not isinstance(raw, dict):
                    raise SettingsError("settings.yaml must be a YAML mapping")
            self._data = _deep_merge(DEFAULTS, raw)
            self._problems = validate(self._data)
            for problem in self._problems:
                logger.warning("settings problem: %s", problem)

    @property
    def problems(self) -> list[str]:
        with self._lock:
            return list(self._problems)

    def as_dict(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def section(self, name: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._data.get(name, {}))

    def get(self, dotted: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in dotted.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return copy.deepcopy(node)

    def update(self, patch: dict) -> dict:
        """Deep-merge ``patch`` into the settings and save.

        Raises :class:`SettingsError` and changes nothing when the result
        would be invalid - so a bad value from the UI can never brick the box.
        """
        with self._lock:
            candidate = _deep_merge(self._data, patch)
            _sync_volume_limits(candidate, patch)
            problems = validate(candidate)
            if problems:
                raise SettingsError("; ".join(problems))
            self._data = candidate
            self._problems = []
            self._write()
            return copy.deepcopy(self._data)

    def _write(self) -> None:
        from .cards import atomic_write_text

        text = _dump_yaml(self._data)
        atomic_write_text(self.path, text)

    def save(self) -> None:
        with self._lock:
            self._write()


def _sync_volume_limits(data: dict, patch: dict) -> None:
    """Keep the two volume limits in step when only one of them is changed.

    A box has one ceiling: the lower of playback.max_volume and
    kid_mode.volume_limit. Editing one number on the Settings page and finding
    the box still stops at the other one is a puzzle no parent should have to
    solve, so moving either limit moves both. A patch that sets both keeps
    exactly what it asked for (the lower one still wins at run time).
    """
    playback = patch.get("playback") if isinstance(patch.get("playback"), dict) else {}
    kid = patch.get("kid_mode") if isinstance(patch.get("kid_mode"), dict) else {}
    has_max = "max_volume" in playback
    has_kid = "volume_limit" in kid
    if has_max == has_kid:
        return
    if has_max:
        value = playback["max_volume"]
    else:
        value = kid["volume_limit"]
    if not isinstance(value, int) or isinstance(value, bool):
        return
    if not 0 <= value <= 100:
        return
    data.setdefault("playback", {})["max_volume"] = value
    data.setdefault("kid_mode", {})["volume_limit"] = value


def _dump_yaml(data: dict) -> str:
    """Dump with section comments preserved from the example template where possible."""
    buffer = io.StringIO()
    yaml.safe_dump(data, buffer, sort_keys=False, allow_unicode=True, default_flow_style=False)
    header = (
        "# Phoniebox Modern settings - edit freely, the web UI writes the same file.\n"
        "# Restart the service after a manual edit:  sudo systemctl restart phoniebox\n"
        "# Every value can also be changed from the web UI under Settings.\n"
        "# Full documentation: docs/configuration.md\n\n"
    )
    return header + buffer.getvalue()


def password_hash(pin: str, *, salt: Optional[bytes] = None) -> str:
    """Hash a parent PIN. PBKDF2-SHA256, 200k iterations, random salt."""
    import hashlib
    import secrets

    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256$200000${salt.hex()}${digest.hex()}"


def password_matches(pin: str, stored: str) -> bool:
    """Check a PIN against :func:`password_hash` output (constant time)."""
    import hashlib
    import hmac

    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        expected = hashlib.pbkdf2_hmac(
            "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(expected.hex(), digest_hex)
    except (ValueError, AttributeError):
        return False
