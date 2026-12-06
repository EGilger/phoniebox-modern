"""Card database: RFID UID -> what to play and how.

Stored as YAML so it can be edited by hand over Samba/SSH and so that a
backup is just a file copy. Every change is written atomically (temp file +
``os.replace``) and a ``.bak`` of the previous version is kept.

File format (``config/cards.yaml``)::

    version: 1
    cards:
      "A1B2C3D4":
        title: "Peppa Pig"
        kind: folder            # folder | playlist | radio | podcast
                                # or an action card, which plays nothing:
                                # volume_up | volume_down | play_pause
        target: "Kids/Peppa"    # relative to the audio library
        mode: hold              # swipe | hold | hold_restart   (null = default)
        resume: resume          # resume | restart              (null = default)
        second_swipe: next_track  # toggle_pause | restart | next_track | ignore (null = default)
        shuffle: false
        repeat: false
        volume_step: 10         # volume_up / volume_down only: 5 | 10 | 15 | 20 | 25
        created: "2026-12-04T20:00:00+00:00"
        updated: "2026-12-04T20:00:00+00:00"
      "11111111":
        title: "Volume up"      # an action card: it acts on the player
        kind: volume_up
        volume_step: 10
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from .policy import (
    ACTION_KINDS,
    ALL_KINDS,
    PLAY_MODES,
    RESUME_POLICIES,
    SECOND_SWIPE_ACTIONS,
    SOURCE_KINDS,
    VOLUME_STEPS,
    Card,
)

_UID_RE = re.compile(r"^[0-9A-F]{6,32}$")
_LIBRARY_PATH_RE = re.compile(r"^[^/\\][^\\]*$")


class CardError(ValueError):
    """Raised for invalid card data. The message is safe to show in the UI."""


def normalise_uid(uid: str) -> str:
    """Normalise a card UID to upper-case hex without separators.

    Accepts what readers actually produce: ``a1 b2 c3 d4``, ``A1:B2:C3:D4``,
    ``a1b2c3d4`` and the 7-byte form ``04A1B2C3D4E5F6``.
    """
    if uid is None:
        raise CardError("card ID is empty")
    cleaned = re.sub(r"[\s:_-]", "", str(uid)).upper()
    if not cleaned:
        raise CardError("card ID is empty")
    if not re.fullmatch(r"[0-9A-F]+", cleaned):
        raise CardError(f"card ID {uid!r} is not hexadecimal")
    if len(cleaned) % 2:
        # Some readers (and humans typing the printed number) drop a leading zero.
        cleaned = "0" + cleaned
    if not _UID_RE.match(cleaned):
        raise CardError(
            f"card ID {uid!r} has {len(cleaned)} hex characters; expected 6 to 32 "
            "(4-, 7- or 10-byte UIDs are usual)"
        )
    return cleaned


def normalise_target(kind: str, target: str) -> str:
    """Validate a source target for the given kind and return it canonical."""
    target = (target or "").strip()
    if kind in ACTION_KINDS:
        # A volume or play/pause card has nothing to point at.
        return ""
    if kind in ("folder", "playlist"):
        if not target:
            raise CardError(f"a {kind} card needs a {kind} path")
        if target.startswith(("/", "\\")) or ".." in Path(target).parts:
            raise CardError("the path must be relative to the audio library and may not contain '..'")
        return target.strip("/")
    if kind == "radio":
        if not re.match(r"^(https?|rtsp|rtmp)://", target):
            raise CardError("a radio card needs an http(s):// stream URL")
        return target
    if kind == "podcast":
        if not re.match(r"^https?://", target):
            raise CardError("a podcast card needs an http(s):// feed URL")
        return target
    raise CardError(
        f"unknown card kind {kind!r}; expected one of {', '.join(ALL_KINDS)}"
    )


@dataclass
class CardRecord:
    uid: str
    kind: str = "folder"
    target: str = ""
    title: str = ""
    mode: Optional[str] = None
    resume: Optional[str] = None
    second_swipe: Optional[str] = None
    shuffle: Optional[bool] = None
    repeat: Optional[bool] = None
    volume_step: Optional[int] = None
    created: str = ""
    updated: str = ""

    def to_policy_card(self) -> Card:
        return Card(
            uid=self.uid,
            kind=self.kind,
            target=self.target,
            title=self.title,
            mode=self.mode,
            resume=self.resume,
            second_swipe=self.second_swipe,
            shuffle=self.shuffle,
            repeat=self.repeat,
            volume_step=self.volume_step,
        )

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "kind": self.kind,
            "target": self.target,
            "mode": self.mode,
            "resume": self.resume,
            "second_swipe": self.second_swipe,
            "shuffle": self.shuffle,
            "repeat": self.repeat,
            "volume_step": self.volume_step,
            "created": self.created,
            "updated": self.updated,
        }

    @classmethod
    def from_dict(cls, uid: str, data: dict) -> "CardRecord":
        if not isinstance(data, dict):
            raise CardError(f"card {uid}: expected a mapping")
        kind = data.get("kind", "folder")
        if kind not in ALL_KINDS:
            raise CardError(f"card {uid}: unknown kind {kind!r}")
        record = cls(
            uid=normalise_uid(uid),
            kind=kind,
            target=normalise_target(kind, data.get("target", "")),
            title=str(data.get("title") or "").strip(),
            mode=_optional_choice(data, "mode", PLAY_MODES, uid),
            resume=_optional_choice(data, "resume", RESUME_POLICIES, uid),
            second_swipe=_optional_choice(data, "second_swipe", SECOND_SWIPE_ACTIONS, uid),
            shuffle=_optional_bool(data, "shuffle", uid),
            repeat=_optional_bool(data, "repeat", uid),
            volume_step=_optional_volume_step(data, "volume_step", uid),
            created=str(data.get("created") or ""),
            updated=str(data.get("updated") or ""),
        )
        return record


def _optional_choice(data: dict, key: str, allowed: Iterable[str], uid: str) -> Optional[str]:
    value = data.get(key)
    if value is None or value == "":
        return None
    value = str(value)
    if value not in allowed:
        raise CardError(f"card {uid}: {key} must be one of {', '.join(allowed)} (got {value!r})")
    return value


def _optional_volume_step(data: dict, key: str, uid: str) -> Optional[int]:
    value = data.get(key)
    if value is None or value == "":
        return None
    try:
        step = int(value)
    except (TypeError, ValueError):
        raise CardError(f"card {uid}: {key} must be a number of percent") from None
    if step not in VOLUME_STEPS:
        raise CardError(
            f"card {uid}: {key} must be one of {', '.join(str(s) for s in VOLUME_STEPS)} (got {step})"
        )
    return step


def _optional_bool(data: dict, key: str, uid: str) -> Optional[bool]:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false", "yes", "no", "on", "off"):
        return value.lower() in ("true", "yes", "on")
    raise CardError(f"card {uid}: {key} must be true or false")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` so that a power cut cannot leave half a file.

    Writes a temporary file in the same directory, fsyncs it, then renames it
    over the target. ``os.replace`` is atomic on ext4. The directory is
    fsynced too, so the rename itself survives a power cut.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        if hasattr(os, "O_DIRECTORY"):
            # Directory fsync makes the rename itself durable. On Linux this is
            # what protects against a power cut between the rename and the next
            # write; Windows cannot open a directory, so it is skipped there.
            try:
                dir_fd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            except OSError:
                dir_fd = None
            if dir_fd is not None:
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


class CardStore:
    """Thread-safe access to the card database file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._cards: dict[str, CardRecord] = {}
        self._load()

    # -- loading / saving ---------------------------------------------------
    def _load(self) -> None:
        with self._lock:
            self._cards = {}
            if not self.path.exists():
                return
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise CardError(f"{self.path} is not a YAML mapping")
            cards = raw.get("cards") or {}
            if not isinstance(cards, dict):
                raise CardError(f"{self.path}: 'cards' must be a mapping of UID -> settings")
            for uid, data in cards.items():
                record = CardRecord.from_dict(str(uid), data)
                self._cards[record.uid] = record

    def reload(self) -> None:
        self._load()

    def _save(self) -> None:
        payload = {
            "version": 1,
            "cards": {uid: rec.to_dict() for uid, rec in sorted(self._cards.items())},
        }
        text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True, default_flow_style=False)
        if self.path.exists():
            shutil.copy2(self.path, self.path.with_suffix(self.path.suffix + ".bak"))
        atomic_write_text(self.path, text)

    # -- queries ------------------------------------------------------------
    def all(self) -> list[CardRecord]:
        with self._lock:
            return sorted(self._cards.values(), key=lambda r: (r.title.lower(), r.uid))

    def get(self, uid: str) -> Optional[CardRecord]:
        key = normalise_uid(uid)
        with self._lock:
            return self._cards.get(key)

    def __contains__(self, uid: str) -> bool:
        try:
            key = normalise_uid(uid)
        except CardError:
            return False
        with self._lock:
            return key in self._cards

    # -- mutations ----------------------------------------------------------
    def upsert(self, uid: str, data: dict, *, partial: bool = False) -> CardRecord:
        """Create or update a card.

        With ``partial=True`` only the keys present in ``data`` are changed,
        which is what the web UI uses for its per-field toggles.
        """
        key = normalise_uid(uid)
        with self._lock:
            existing = self._cards.get(key)
            if existing is None:
                merged = dict(data)
                merged.setdefault("kind", "folder")
                merged.setdefault("target", "")
                record = CardRecord.from_dict(key, merged)
                record.created = _now()
            elif partial:
                merged = existing.to_dict()
                merged.update({k: v for k, v in data.items() if k in merged})
                merged["created"] = existing.created
                record = CardRecord.from_dict(key, merged)
            else:
                record = CardRecord.from_dict(key, data)
                record.created = existing.created or _now()
            record.updated = _now()
            self._cards[key] = record
            self._save()
            return record

    def delete(self, uid: str) -> bool:
        key = normalise_uid(uid)
        with self._lock:
            if key not in self._cards:
                return False
            del self._cards[key]
            self._save()
            return True

    def replace_all(self, records: list[CardRecord]) -> None:
        with self._lock:
            self._cards = {rec.uid: rec for rec in records}
            self._save()
