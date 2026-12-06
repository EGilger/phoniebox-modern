"""The playback engine: card events in, player commands out.

This module is the only place that combines the pure rules of
:mod:`phoniebox.policy` with I/O (the player, the progress store, the card
database). It is written so that a test can drive it with a
:class:`phoniebox.players.FakePlayer`, a temporary progress file and a
``clock`` it controls.

State it keeps:

    active_uid       which card owns the current session
    session_tracks   the flattened track list of that session
    last_card_event  when the active card was last presented (debounce)

Everything else (is it playing? where?) is asked from the player.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from . import policy
from .cards import CardRecord, CardStore
from .players import Player, PlayerError, PlayerStatus
from .progress import ProgressStore
from .settings import SettingsStore

logger = logging.getLogger(__name__)

#: Not a card: the UID the web UI's play button uses, so a preview never
#: overwrites a child's saved position. It is not a valid 4-8 hex UID, so it
#: can never collide with a real card.
PREVIEW_UID = "ui-preview"


@dataclass
class EngineEvent:
    """Something worth telling the UI about (published over the websocket)."""

    kind: str
    message: str
    data: dict


class PlaybackEngine:
    def __init__(
        self,
        cards: CardStore,
        settings: SettingsStore,
        progress: ProgressStore,
        player: Player,
        resolve_tracks: Callable[[CardRecord], list[str]],
        *,
        clock: Callable[[], float] = time.monotonic,
        on_event: Optional[Callable[[EngineEvent], None]] = None,
        save_interval: Optional[float] = None,
    ):
        self.cards = cards
        self.settings = settings
        self.progress = progress
        self.player = player
        self.resolve_tracks = resolve_tracks
        self._clock = clock
        self._on_event = on_event
        self._save_interval = save_interval
        self._lock = threading.RLock()

        self.active_uid: Optional[str] = None
        self.preview_label: str = ""
        self.session_tracks: list[str] = []
        self.last_card_event: float = -1e9
        self.last_scanned_uid: Optional[str] = None
        self.last_action: str = ""
        self._last_saved_position: tuple[int, float] = (-1, -1.0)

    # -- helpers -----------------------------------------------------------
    def _emit(self, kind: str, message: str, **data) -> None:
        self.last_action = message
        logger.info("%s: %s", kind, message)
        if self._on_event:
            try:
                self._on_event(EngineEvent(kind=kind, message=message, data=data))
            except Exception:  # noqa: BLE001 - a broken listener must not stop playback
                logger.exception("event listener failed")

    def defaults(self) -> policy.Defaults:
        playback = self.settings.section("playback")
        return policy.Defaults(
            mode=playback.get("default_mode", "swipe"),
            resume=playback.get("default_resume", "restart"),
            second_swipe=playback.get("default_second_swipe", "toggle_pause"),
            shuffle=bool(playback.get("default_shuffle", False)),
            repeat=bool(playback.get("default_repeat", False)),
        )

    def config_for(self, record: CardRecord) -> policy.CardConfig:
        return policy.resolve_card(record.to_policy_card(), self.defaults())

    def _reader_state(self, status: PlayerStatus, card_on_reader: Optional[str]) -> policy.ReaderState:
        return policy.ReaderState(
            card_on_reader=card_on_reader,
            active_uid=self.active_uid,
            playing=status.playing,
            loaded=status.loaded,
            active_card_still_present=(
                card_on_reader is not None and card_on_reader == self.active_uid
            ),
            track_count=len(self.session_tracks) or None,
        )

    def volume_cap(self) -> int:
        """The highest volume the box allows: the lower of the two limits.

        A child's volume limit is a ceiling for every screen, not a second
        setting the parent has to raise as well: a parent who lifts the
        maximum to 85 does not expect the box to stop at 60.
        """
        cap = int(self.settings.get("playback.max_volume", 100))
        kid_cap = int(self.settings.get("kid_mode.volume_limit", 100))
        return max(0, min(100, cap, kid_cap))

    def apply_volume_cap(self) -> None:
        """Pull the running player down to the current cap, if it is above it."""
        with self._lock:
            cap = self.volume_cap()
            status = self.player.get_status()
            if status.volume > cap:
                self.player.set_volume(cap)

    def _save_position(self, status: PlayerStatus, *, force: bool = False) -> None:
        if self.active_uid is None:
            return
        position = (status.track_index, round(status.elapsed, 1))
        if not force and position == self._last_saved_position:
            return
        self._last_saved_position = position
        self.progress.set(self.active_uid, status.track_index, status.elapsed)

    # -- card events -------------------------------------------------------
    def card_present(self, uid: str) -> dict:
        """A card has been put on the reader."""
        with self._lock:
            record = self.cards.get(uid)
            if record is None:
                self.last_scanned_uid = uid
                self._emit("unknown_card", f"Unknown card {uid}", uid=uid)
                return {"action": "unknown_card", "uid": uid}
            self.last_scanned_uid = record.uid
            cfg = self.config_for(record)

            now = self._clock()
            debounce = float(self.settings.get("playback.ignore_same_card_within", 1.5))
            same_card = self.active_uid == record.uid
            # A volume card is placed again and again on purpose; only a source
            # card that is still playing is debounced.
            if record.kind not in policy.ACTION_KINDS and same_card \
                    and (now - self.last_card_event) < debounce:
                return {"action": "debounced", "uid": record.uid}
            self.last_card_event = now

            status = self.player.get_status()
            state = self._reader_state(status, record.uid)
            progress = self.progress.get(record.uid)
            action = policy.on_card_present(cfg, state, progress)
            return self._execute(record, cfg, action)

    def card_removed(self, uid: str) -> dict:
        """The card that was on the reader has been taken off."""
        with self._lock:
            record = self.cards.get(uid)
            if record is None:
                return {"action": "unknown_card", "uid": uid}
            cfg = self.config_for(record)
            status = self.player.get_status()
            state = self._reader_state(status, None)
            action = policy.on_card_removed(cfg, state)
            return self._execute(record, cfg, action)

    # -- applying actions --------------------------------------------------
    def _execute(self, record: CardRecord, cfg: policy.CardConfig, action: object) -> dict:
        uid = record.uid
        if isinstance(action, policy.NoOp):
            self._emit("noop", action.reason, uid=uid)
            return {"action": "noop", "reason": action.reason}

        if isinstance(action, policy.Play):
            tracks = self.resolve_tracks(record)
            if not tracks:
                self._emit("error", f"Card {uid}: nothing to play for {record.target!r}", uid=uid)
                return {"action": "error", "reason": "empty source"}
            self.active_uid = uid
            self.preview_label = ""
            self.session_tracks = tracks
            self._last_saved_position = (-1, -1.0)
            self.player.load(
                tracks,
                start_index=action.track_index,
                position=action.position,
                shuffle=action.shuffle,
                repeat=action.repeat,
            )
            self.player.set_volume(int(self.settings.get("playback.startup_volume", 40))
                                   if action.position == 0 and action.track_index == 0
                                   else self.player.get_status().volume)
            self.apply_volume_cap()
            self.player.play()
            self._save_position(self.player.get_status(), force=True)
            self._emit("play", action.reason, uid=uid, target=record.target,
                       track_index=action.track_index, position=action.position)
            return {"action": "play", "reason": action.reason, "track_index": action.track_index,
                    "position": action.position}

        if isinstance(action, policy.Skip):
            return self.skip(1 if action.direction > 0 else -1)

        if isinstance(action, policy.ShuffleToggle):
            return self.set_shuffle(None)

        if isinstance(action, policy.RepeatToggle):
            return self.set_repeat(None)

        if isinstance(action, policy.VolumeChange):
            before = self.player.get_status().volume
            after = self.set_volume(before + action.delta)
            self._emit("volume", f"{action.reason} - {before}% -> {after}%", uid=uid,
                       volume=after, delta=action.delta)
            return {"action": "volume", "volume": after, "previous": before}

        if isinstance(action, policy.Resume):
            self.player.play()
            self._emit("resume", action.reason, uid=uid)
            return {"action": "resume", "reason": action.reason}

        if isinstance(action, policy.TogglePause):
            self.player.toggle_pause()
            status = self.player.get_status()
            self._save_position(status, force=True)
            self._emit("toggle_pause", action.reason, uid=uid, state=status.state)
            return {"action": "toggle_pause", "state": status.state}

        if isinstance(action, policy.Pause):
            self.player.pause()
            self._save_position(self.player.get_status(), force=True)
            self._emit("pause", action.reason, uid=uid)
            return {"action": "pause", "reason": action.reason}

        if isinstance(action, policy.Stop):
            if action.save_position:
                self._save_position(self.player.get_status(), force=True)
            else:
                # hold_restart: rewind the saved position to the start of the track
                status = self.player.get_status()
                self.progress.set(uid, status.track_index, 0.0)
            self.player.pause()
            self._emit("stop", action.reason, uid=uid)
            return {"action": "stop", "reason": action.reason}

        if isinstance(action, policy.Restart):
            if self.session_tracks:
                self.player.seek(0, 0.0)
                self.player.play()
            self.progress.clear(uid)
            self._emit("restart", action.reason, uid=uid)
            return {"action": "restart", "reason": action.reason}

        if isinstance(action, policy.NextTrack):
            self.player.next()
            status = self.player.get_status()
            self._save_position(status, force=True)
            self._emit("next", action.reason, uid=uid, track_index=status.track_index)
            return {"action": "next", "track_index": status.track_index}

        raise TypeError(f"unhandled action {action!r}")

    # -- session controls --------------------------------------------------
    def skip(self, direction: int) -> dict:
        """Next (``direction=1``) or previous (``direction=-1``) track.

        Used by the transport buttons, the action cards and the second-swipe
        option, so all three go through one place that saves the position and
        refuses to lie about an empty session.
        """
        with self._lock:
            if not self.session_tracks:
                return {"action": "noop", "reason": "nothing loaded"}
            if direction > 0:
                self.player.next()
            else:
                self.player.previous()
            status = self.player.get_status()
            self._save_position(status, force=True)
            self._emit("next" if direction > 0 else "previous",
                       "skipped by the user", uid=self.active_uid,
                       track_index=status.track_index)
            return {"action": "next" if direction > 0 else "previous",
                    "track_index": status.track_index}

    def set_shuffle(self, enabled: Optional[bool] = None) -> dict:
        """Turn shuffle on or off; ``None`` flips it."""
        with self._lock:
            current = bool(self.player.get_status().shuffle)
            value = (not current) if enabled is None else bool(enabled)
            self.player.set_shuffle(value)
            self._emit("shuffle", f"shuffle {'on' if value else 'off'}",
                       uid=self.active_uid, shuffle=value)
            return {"shuffle": value}

    def set_repeat(self, enabled: Optional[bool] = None) -> dict:
        """Repeat the session (whole queue) on or off; ``None`` flips it."""
        with self._lock:
            current = bool(self.player.get_status().repeat)
            value = (not current) if enabled is None else bool(enabled)
            self.player.set_repeat(value)
            self._emit("repeat", f"repeat {'on' if value else 'off'}",
                       uid=self.active_uid, repeat=value)
            return {"repeat": value}

    # -- housekeeping ------------------------------------------------------
    def play_source(self, kind: str, target: str, *, label: str = "",
                    tracks: Optional[list[str]] = None) -> dict:
        """Play a folder, playlist or file straight from the web UI.

        This is the parent's "does the speaker work?" button: it does not touch
        any card's saved position, so a child's card still resumes where it was.
        """
        if tracks is None:
            if kind == "file":
                tracks = [target]
            else:
                record = CardRecord(uid=PREVIEW_UID, kind=kind, target=target,
                                    title=label or target)
                tracks = self.resolve_tracks(record)
        tracks = list(tracks or [])
        if not tracks:
            raise PlayerError(f"nothing to play for {target!r}")
        with self._lock:
            self.active_uid = PREVIEW_UID
            self.preview_label = label or target
            self.session_tracks = tracks
            self._last_saved_position = (-1, -1.0)
            self.player.load(tracks, start_index=0, position=0.0)
            self.apply_volume_cap()
            self.player.play()
            self.progress.set(PREVIEW_UID, 0, 0.0)
        status = self.player.get_status()
        # MPD only knows a title from the file's tags; fall back to the file name.
        title = status.title or tracks[0].rsplit("/", 1)[-1]
        self._emit("play", f"preview: {label or target}", uid=PREVIEW_UID, target=target,
                   track_index=0, position=0.0, source="ui", title=title)
        return {"action": "play", "kind": kind, "target": target, "tracks": len(tracks),
                "title": title, "tracks_list": tracks[:200]}

    def tick(self) -> PlayerStatus:
        """Called once a second by the daemon: save position, cap volume, follow end of source."""
        with self._lock:
            status = self.player.get_status()
            if status.loaded:
                self._save_position(status)
            self.apply_volume_cap()
            if (
                self.active_uid is not None
                and status.state == "stop"
                and status.track_index >= len(self.session_tracks) - 1
                and status.elapsed == 0
                and self.session_tracks
            ):
                # The source finished. Next first swipe starts from the beginning.
                self.progress.mark_completed(self.active_uid)
            return status

    def set_volume(self, volume: int) -> int:
        with self._lock:
            volume = max(0, min(int(volume), self.volume_cap()))
            self.player.set_volume(volume)
            return volume

    def status(self) -> dict:
        with self._lock:
            status = self.player.get_status()
            record = None
            if self.active_uid and self.active_uid != PREVIEW_UID:
                record = self.cards.get(self.active_uid)
            return {
                "player": status.to_dict(),
                "active_uid": self.active_uid,
                # A preview from the web UI has no card behind it: name the source
                # instead, so the UI can say what is playing.
                "active_title": record.title if record else self.preview_label,
                "active_target": record.target if record else self.preview_label,
                "source": "ui" if self.active_uid == PREVIEW_UID else "card",
                "controls": {
                    "can_skip": bool(self.session_tracks),
                    "shuffle": bool(status.shuffle),
                    "repeat": bool(status.repeat),
                },
                "last_scanned_uid": self.last_scanned_uid,
                "last_action": self.last_action,
                "max_volume": self.volume_cap(),
            }

    def shutdown(self) -> None:
        """Persist the position before the daemon exits.

        The player may already be gone (MPD stopped, connection refused on a
        SIGTERM), and that must not crash the shutdown: whatever was last
        written stays, and the store is flushed either way.
        """
        with self._lock:
            try:
                try:
                    status = self.player.get_status()
                except PlayerError as exc:
                    logger.warning("shutdown: player unreachable (%s) - keeping the last saved position", exc)
                else:
                    self._save_position(status, force=True)
            finally:
                self.progress.flush()
