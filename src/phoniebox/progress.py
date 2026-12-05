"""Resume positions: where every audiobook/podcast card was left.

Design goals, in order: survive a power cut, survive a corrupt file, never
slow playback down. So:

* the file is a small JSON document, written atomically (temp + fsync +
  rename + directory fsync) - a power cut leaves either the old or the new
  version, never a half-written one;
* writes are coalesced: :meth:`ProgressStore.save` is cheap to call often
  (the engine calls it every few seconds while playing) and only touches the
  disk when something actually changed;
* a corrupt file is moved aside (``progress.json.corrupt-<timestamp>``) and
  an empty store is used, so the jukebox still boots.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .cards import atomic_write_text
from .policy import Progress

logger = logging.getLogger(__name__)


@dataclass
class _Entry:
    track_index: int
    position: float
    updated: float
    completed: bool = False

    def to_json(self) -> dict:
        return {
            "track_index": self.track_index,
            "position": round(self.position, 2),
            "updated": round(self.updated, 3),
            "completed": self.completed,
        }

    def to_policy(self) -> Progress:
        if self.completed:
            return Progress(track_index=None, position=0.0)
        return Progress(track_index=self.track_index, position=self.position)


class ProgressStore:
    """Per-card resume positions, keyed by card UID (or by source target).

    ``flush_interval`` throttles disk writes: a call to :meth:`save` inside
    the interval only updates memory. :meth:`flush` forces a write, and the
    engine calls it on pause, on card removal, on shutdown and on a timer, so
    the worst case loss on power failure is ``flush_interval`` seconds.
    """

    def __init__(self, path: Path, flush_interval: float = 5.0, clock=time.monotonic):
        self.path = Path(path)
        self.flush_interval = flush_interval
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, _Entry] = {}
        self._dirty = False
        self._last_write = 0.0
        self._load()

    # -- persistence --------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            entries = raw.get("entries", {})
            for key, value in entries.items():
                self._entries[key] = _Entry(
                    track_index=int(value["track_index"]),
                    position=float(value.get("position", 0.0)),
                    updated=float(value.get("updated", 0.0)),
                    completed=bool(value.get("completed", False)),
                )
        except (ValueError, KeyError, TypeError, OSError) as exc:
            logger.error("Resume file %s is unreadable (%s); moving it aside", self.path, exc)
            try:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                shutil.move(str(self.path), f"{self.path}.corrupt-{stamp}")
            except OSError:
                logger.exception("Could not move the corrupt resume file aside")
            self._entries = {}

    def flush(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            payload = {
                "version": 1,
                "entries": {key: entry.to_json() for key, entry in sorted(self._entries.items())},
            }
            atomic_write_text(self.path, json.dumps(payload, indent=2, sort_keys=False))
            self._dirty = False
            self._last_write = self._clock()

    def save(self) -> None:
        """Write to disk if the throttle interval has passed."""
        with self._lock:
            if not self._dirty:
                return
            if self._clock() - self._last_write < self.flush_interval:
                return
        self.flush()

    # -- API ----------------------------------------------------------------
    def get(self, key: str) -> Progress:
        with self._lock:
            entry = self._entries.get(key)
            return entry.to_policy() if entry else Progress()

    def get_raw(self, key: str) -> Optional[dict]:
        with self._lock:
            entry = self._entries.get(key)
            return entry.to_json() if entry else None

    def set(self, key: str, track_index: int, position: float, *, completed: bool = False) -> None:
        with self._lock:
            self._entries[key] = _Entry(
                track_index=int(track_index),
                position=max(0.0, float(position)),
                updated=time.time(),
                completed=completed,
            )
            self._dirty = True
        self.save()

    def mark_completed(self, key: str) -> None:
        """The source finished: the next first swipe starts from the beginning."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._entries[key] = _Entry(track_index=0, position=0.0, updated=time.time(), completed=True)
            else:
                entry.completed = True
                entry.updated = time.time()
            self._dirty = True
        self.save()

    def clear(self, key: str) -> None:
        with self._lock:
            if self._entries.pop(key, None) is not None:
                self._dirty = True
        self.save()

    def all(self) -> dict[str, dict]:
        with self._lock:
            return {key: entry.to_json() for key, entry in sorted(self._entries.items())}

    def replace_all(self, entries: dict[str, dict]) -> None:
        """Used by restore-from-backup."""
        with self._lock:
            self._entries = {}
            for key, value in (entries or {}).items():
                self._entries[key] = _Entry(
                    track_index=int(value["track_index"]),
                    position=float(value.get("position", 0.0)),
                    updated=float(value.get("updated", 0.0)),
                    completed=bool(value.get("completed", False)),
                )
            self._dirty = True
        self.flush()
