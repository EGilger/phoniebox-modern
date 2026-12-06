"""Player abstraction: an MPD client and an in-memory fake for tests.

The engine never talks to MPD directly. It talks to a :class:`Player` - a
tiny protocol that both :class:`MpdPlayer` and :class:`FakePlayer` implement.
That keeps the playback rules testable on a laptop and keeps the MPD specifics
in one file.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


class PlayerError(RuntimeError):
    pass


@dataclass
class PlayerStatus:
    state: str = "stop"  # stop | play | pause
    track_index: int = 0
    elapsed: float = 0.0
    duration: Optional[float] = None
    title: str = ""
    artist: str = ""
    album: str = ""
    uri: str = ""
    volume: int = 0
    playlist_length: int = 0
    shuffle: bool = False
    repeat: bool = False

    @property
    def playing(self) -> bool:
        return self.state == "play"

    @property
    def loaded(self) -> bool:
        return self.state in ("play", "pause")

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "track_index": self.track_index,
            "elapsed": round(self.elapsed, 2),
            "duration": self.duration,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "uri": self.uri,
            "volume": self.volume,
            "playlist_length": self.playlist_length,
            "shuffle": self.shuffle,
            "repeat": self.repeat,
        }


@runtime_checkable
class Player(Protocol):
    def load(self, uris: list[str], *, start_index: int = 0, position: float = 0.0,
             shuffle: bool = False, repeat: bool = False) -> None: ...
    def play(self) -> None: ...
    def pause(self) -> None: ...
    def toggle_pause(self) -> None: ...
    def stop(self) -> None: ...
    def next(self) -> None: ...
    def previous(self) -> None: ...
    def seek(self, track_index: int, position: float) -> None: ...
    def set_volume(self, volume: int) -> None: ...
    def get_status(self) -> PlayerStatus: ...
    def set_shuffle(self, enabled: bool) -> None: ...
    def set_repeat(self, enabled: bool) -> None: ...
    def update_database(self) -> None: ...


class FakePlayer:
    """A player that does nothing but remember what it was told.

    Used by the unit tests and by ``--fake`` mode, which lets you try the whole
    web UI on a PC or on a Pi without MPD or audio hardware.
    """

    def __init__(self, track_durations: Optional[list[float]] = None, clock=time.monotonic):
        self._clock = clock
        self._durations = track_durations or []
        self.state = "stop"
        self.uris: list[str] = []
        self.track_index = 0
        self.position = 0.0
        self.volume = 40
        self.shuffle = False
        self.repeat = False
        self._started_at: Optional[float] = None
        self.calls: list[tuple] = []

    # -- helpers -----------------------------------------------------------
    def _record(self, *call: Any) -> None:
        self.calls.append(call)

    def _duration(self, index: Optional[int] = None) -> Optional[float]:
        index = self.track_index if index is None else index
        if 0 <= index < len(self._durations):
            return self._durations[index]
        return None

    def _advance(self) -> None:
        """Move the position forward for the time that has passed while playing."""
        if self.state != "play" or self._started_at is None:
            return
        now = self._clock()
        self.position += now - self._started_at
        self._started_at = now

    # -- Player protocol ---------------------------------------------------
    def load(self, uris, *, start_index=0, position=0.0, shuffle=False, repeat=False) -> None:
        self._record("load", list(uris), start_index, position, shuffle, repeat)
        self.uris = list(uris)
        self.track_index = max(0, min(start_index, len(self.uris) - 1)) if self.uris else 0
        self.position = max(0.0, position)
        self.shuffle = shuffle
        self.repeat = repeat
        self.state = "stop"
        self._started_at = None

    def play(self) -> None:
        self._record("play")
        self._advance()
        self.state = "play"
        self._started_at = self._clock()

    def pause(self) -> None:
        self._record("pause")
        self._advance()
        self.state = "pause"
        self._started_at = None

    def toggle_pause(self) -> None:
        self._record("toggle_pause")
        if self.state == "play":
            self.pause()
        elif self.state == "pause":
            self.play()
        else:
            self.play()

    def stop(self) -> None:
        self._record("stop")
        self._advance()
        self.state = "stop"
        self._started_at = None

    def next(self) -> None:
        self._record("next")
        if not self.uris:
            return
        self._advance()
        if self.track_index + 1 < len(self.uris):
            self.track_index += 1
        elif self.repeat:
            self.track_index = 0
        self.position = 0.0
        self._started_at = self._clock() if self.state == "play" else None

    def previous(self) -> None:
        self._record("previous")
        self._advance()
        if self.track_index > 0:
            self.track_index -= 1
        self.position = 0.0
        self._started_at = self._clock() if self.state == "play" else None

    def seek(self, track_index: int, position: float) -> None:
        self._record("seek", track_index, position)
        if self.uris:
            self.track_index = max(0, min(track_index, len(self.uris) - 1))
        self.position = max(0.0, position)
        self._started_at = self._clock() if self.state == "play" else None

    def set_volume(self, volume: int) -> None:
        self._record("set_volume", volume)
        self.volume = max(0, min(100, int(volume)))

    def set_shuffle(self, enabled: bool) -> None:
        self._record("set_shuffle", enabled)
        self.shuffle = enabled

    def set_repeat(self, enabled: bool) -> None:
        self._record("set_repeat", enabled)
        self.repeat = enabled

    def update_database(self) -> None:
        self._record("update_database")

    def get_status(self) -> PlayerStatus:
        self._advance()
        duration = self._duration()
        title = ""
        if self.uris:
            title = self.uris[self.track_index].rsplit("/", 1)[-1]
        return PlayerStatus(
            state=self.state,
            track_index=self.track_index,
            elapsed=self.position,
            duration=duration,
            title=title,
            uri=self.uris[self.track_index] if self.uris else "",
            volume=self.volume,
            playlist_length=len(self.uris),
            shuffle=self.shuffle,
            repeat=self.repeat,
        )


class MpdPlayer:
    """MPD client using python-mpd2.

    MPD keeps its own queue. We build the queue on every card start (``clear``
    then ``add``), which is cheap for a folder and makes resume behaviour
    predictable: track N of the source is always queue position N.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 6600, music_dir: str = ""):
        import mpd  # python-mpd2

        self._mpd_module = mpd
        self.host = host
        self.port = port
        self.music_dir = music_dir.rstrip("/")
        self._client: Any = None

    # -- connection --------------------------------------------------------
    def _connect(self) -> Any:
        if self._client is None:
            client = self._mpd_module.MPDClient()
            client.timeout = 5
            client.idletimeout = None
            try:
                client.connect(self.host, self.port)
            except Exception as exc:  # noqa: BLE001 - re-raised as PlayerError
                raise PlayerError(f"cannot connect to MPD at {self.host}:{self.port}: {exc}") from exc
            self._client = client
        return self._client

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    def _call(self, method: str, *args: Any) -> Any:
        client = self._connect()
        try:
            return getattr(client, method)(*args)
        except self._mpd_module.ConnectionError:
            # MPD restarted (it does after a rescan): reconnect once.
            self.close()
            client = self._connect()
            return getattr(client, method)(*args)

    # -- helpers -----------------------------------------------------------
    def to_uri(self, path: str) -> str:
        """Card targets are relative to the audio library; MPD wants relative URIs."""
        path = path.lstrip("/")
        return path

    # -- Player protocol ---------------------------------------------------
    def load(self, uris, *, start_index=0, position=0.0, shuffle=False, repeat=False) -> None:
        self._call("clear")
        for uri in uris:
            self._call("add", self.to_uri(uri))
        self._call("random", 1 if shuffle else 0)
        self._call("repeat", 1 if repeat else 0)
        if uris:
            self._call("seek", max(0, min(start_index, len(uris) - 1)), max(0.0, position))

    def play(self) -> None:
        self._call("play")

    def pause(self) -> None:
        self._call("pause", 1)

    def toggle_pause(self) -> None:
        self._call("pause")

    def stop(self) -> None:
        self._call("stop")

    def next(self) -> None:
        self._call("next")

    def previous(self) -> None:
        self._call("previous")

    def seek(self, track_index: int, position: float) -> None:
        self._call("seek", max(0, int(track_index)), max(0.0, float(position)))

    def set_volume(self, volume: int) -> None:
        self._call("setvol", max(0, min(100, int(volume))))

    def set_shuffle(self, enabled: bool) -> None:
        self._call("random", 1 if enabled else 0)

    def set_repeat(self, enabled: bool) -> None:
        self._call("repeat", 1 if enabled else 0)

    def update_database(self) -> None:
        self._call("update")

    def stats(self) -> dict:
        return dict(self._call("stats"))

    def get_status(self) -> PlayerStatus:
        status = self._call("status") or {}
        current = self._call("currentsong") or {}
        state = status.get("state", "stop")
        # MPD reports random/repeat only when they are on; absent means off.
        shuffle = bool(int(status.get("random", 0)))
        repeat = bool(int(status.get("repeat", 0)))
        return PlayerStatus(
            state=state,
            track_index=int(status.get("song", current.get("pos", 0)) or 0),
            elapsed=float(status.get("elapsed", 0.0) or 0.0),
            duration=float(current["duration"]) if current.get("duration") else None,
            title=current.get("title", ""),
            artist=current.get("artist", ""),
            album=current.get("album", ""),
            uri=current.get("file", ""),
            volume=int(status.get("volume", 0) or 0),
            playlist_length=int(status.get("playlistlength", 0) or 0),
            shuffle=shuffle,
            repeat=repeat,
        )
