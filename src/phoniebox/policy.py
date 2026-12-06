"""Pure playback-behaviour rules for Phoniebox Modern.

Everything in this module is a pure function: no file system, no clock, no
network, no MPD. That is deliberate - these are the rules that decide what a
card swipe does, and they are the part that is unit tested hardest.

Vocabulary
----------
Card            One RFID UID mapped to a *source* (folder, playlist, radio
                stream or podcast feed) plus per-card behaviour overrides.
Source          What a card plays. ``kind`` is one of ``folder``,
                ``playlist``, ``radio``, ``podcast``.
TrackIndex      Index of the track inside the source's flattened track list.
Mode            How the card reacts to being swiped / placed:
                ``swipe``  - a swipe starts playback; removal does nothing
                ``hold``   - playback runs only while the card is on the reader;
                             removal pauses (and keeps the position)
                ``hold_restart`` - like ``hold`` but removal rewinds the
                             audiobook-style position to the track start
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

#: Behaviour values accepted by the web UI / API.
SOURCE_KINDS = ("folder", "playlist", "radio", "podcast")
#: Cards that do something to the player instead of playing a source: a
#: volume card and a play/pause card. They are what makes a box usable with
#: no phone in your hand.
ACTION_KINDS = ("volume_up", "volume_down", "play_pause",
                "next_track", "previous_track", "shuffle", "repeat")
ALL_KINDS = SOURCE_KINDS + ACTION_KINDS
#: How much one placement of a volume card changes the volume.
VOLUME_STEPS = (5, 10, 15, 20, 25)
PLAY_MODES = ("swipe", "hold", "hold_restart")
SECOND_SWIPE_ACTIONS = ("toggle_pause", "restart", "next_track", "previous_track", "ignore")
RESUME_POLICIES = ("resume", "restart")
#: Sources where "resume" is meaningless (there is no position to keep).
LIVE_KINDS = ("radio",)


class PlayMode(str, Enum):
    SWIPE = "swipe"
    HOLD = "hold"
    HOLD_RESTART = "hold_restart"


class SecondSwipe(str, Enum):
    TOGGLE_PAUSE = "toggle_pause"
    RESTART = "restart"
    NEXT_TRACK = "next_track"
    PREVIOUS_TRACK = "previous_track"
    IGNORE = "ignore"


class ResumePolicy(str, Enum):
    RESUME = "resume"
    RESTART = "restart"


@dataclass(frozen=True)
class Card:
    """A card as far as the behaviour rules are concerned.

    ``uid`` is a normalised upper-case hex string without separators.
    ``mode``, ``resume``, ``shuffle`` and ``repeat`` are ``None`` when the
    card inherits the global default.
    """

    uid: str
    kind: str = "folder"
    target: str = ""
    title: str = ""
    mode: Optional[str] = None
    resume: Optional[str] = None
    second_swipe: Optional[str] = None
    shuffle: Optional[bool] = None
    repeat: Optional[bool] = None
    #: Only for volume cards: how much one placement changes the volume.
    volume_step: Optional[int] = None

    def __post_init__(self):
        if self.kind not in ALL_KINDS:
            raise ValueError(f"unknown source kind {self.kind!r}")
        for name in ("mode", "resume", "second_swipe"):
            value = getattr(self, name)
            if value is not None:
                allowed = {
                    "mode": PLAY_MODES,
                    "resume": RESUME_POLICIES,
                    "second_swipe": SECOND_SWIPE_ACTIONS,
                }[name]
                if value not in allowed:
                    raise ValueError(f"invalid {name} {value!r} for card {self.uid}")
        if self.volume_step is not None and int(self.volume_step) not in VOLUME_STEPS:
            raise ValueError(
                f"invalid volume_step {self.volume_step!r} for card {self.uid}; "
                f"expected one of {', '.join(str(step) for step in VOLUME_STEPS)}"
            )


@dataclass(frozen=True)
class Defaults:
    """Global defaults a card falls back to."""

    mode: str = "swipe"
    resume: str = "restart"
    second_swipe: str = "toggle_pause"
    shuffle: bool = False
    repeat: bool = False

    def __post_init__(self):
        if self.mode not in PLAY_MODES:
            raise ValueError(f"invalid default mode {self.mode!r}")
        if self.resume not in RESUME_POLICIES:
            raise ValueError(f"invalid default resume {self.resume!r}")
        if self.second_swipe not in SECOND_SWIPE_ACTIONS:
            raise ValueError(f"invalid default second_swipe {self.second_swipe!r}")


@dataclass(frozen=True)
class Progress:
    """Last saved position of a source.

    ``track_index`` is None when nothing has been played yet.
    ``position`` is seconds into that track.
    """

    track_index: Optional[int] = None
    position: float = 0.0

    @property
    def is_empty(self) -> bool:
        return self.track_index is None


EMPTY_PROGRESS = Progress()


@dataclass(frozen=True)
class CardConfig:
    """A card merged with the global defaults - what the engine actually uses."""

    card: Card
    mode: str
    resume: str
    second_swipe: str
    shuffle: bool
    repeat: bool

    @property
    def is_hold(self) -> bool:
        return self.mode in (PlayMode.HOLD.value, PlayMode.HOLD_RESTART.value)

    @property
    def restarts_on_removal(self) -> bool:
        return self.mode == PlayMode.HOLD_RESTART.value


def resolve_card(card: Card, defaults: Defaults) -> CardConfig:
    """Apply the global defaults to a card's unset fields.

    Note: a radio card keeps whatever ``resume`` it was given - the engine
    simply never finds a saved position for a live stream, and
    :func:`card_warnings` tells the user that the setting has no effect.
    Silently rewriting it would hide the mistake instead of showing it.
    """
    resume = card.resume or defaults.resume
    return CardConfig(
        card=card,
        mode=card.mode or defaults.mode,
        resume=resume,
        second_swipe=card.second_swipe or defaults.second_swipe,
        shuffle=defaults.shuffle if card.shuffle is None else card.shuffle,
        repeat=defaults.repeat if card.repeat is None else card.repeat,
    )


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Play:
    """Start (or continue) playing a source.

    ``track_index`` and ``position`` are where to start. ``reason`` is for
    logs and the UI ("first swipe", "resume", "hold re-attach", ...).
    """

    uid: str
    target: str
    kind: str
    track_index: int
    position: float
    reason: str
    shuffle: bool = False
    repeat: bool = False


@dataclass(frozen=True)
class Pause:
    reason: str
    save_position: bool = True


@dataclass(frozen=True)
class Resume:
    reason: str


@dataclass(frozen=True)
class TogglePause:
    reason: str


@dataclass(frozen=True)
class Restart:
    """Restart the current source from its first track."""

    reason: str
    track_index: int = 0
    position: float = 0.0


@dataclass(frozen=True)
class NextTrack:
    reason: str


@dataclass(frozen=True)
class Stop:
    reason: str
    save_position: bool = True


@dataclass(frozen=True)
class Skip:
    """Skip forward (``direction=1``) or back (``direction=-1``) one track."""

    reason: str
    direction: int = 1


@dataclass(frozen=True)
class ShuffleToggle:
    reason: str


@dataclass(frozen=True)
class RepeatToggle:
    reason: str


@dataclass(frozen=True)
class VolumeChange:
    """A volume card: turn the volume up or down by ``delta``."""

    delta: int
    reason: str


@dataclass(frozen=True)
class NoOp:
    """Nothing happens on purpose - ``reason`` says why, for the UI and logs."""

    reason: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _first_track_position(progress: Progress, cfg: CardConfig) -> tuple[int, float]:
    """Where a *new* playback of this card starts."""
    if cfg.card.kind in LIVE_KINDS:
        # A radio stream has no position: always start it live.
        return 0, 0.0
    if cfg.resume == ResumePolicy.RESUME.value and not progress.is_empty:
        return progress.track_index or 0, max(0.0, progress.position)
    return 0, 0.0


def _near_end(progress: Progress, track_count: Optional[int]) -> bool:
    """A resume point that is the last track is still a real resume point.

    Kept as a separate function so the rule is easy to change and easy to
    read: we do *not* guess how long the last track is here (the engine
    knows that), we only need to know whether a position exists.
    """
    if progress.is_empty:
        return False
    if track_count is None:
        return False
    return (progress.track_index or 0) >= track_count - 1 and progress.position > 0


# ---------------------------------------------------------------------------
# Card placed on the reader
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReaderState:
    """What the engine knows when a card appears on the reader."""

    #: UID of the card currently held on the reader, if any.
    card_on_reader: Optional[str] = None
    #: UID of the card that owns the current playback session, if any.
    active_uid: Optional[str] = None
    #: Whether the player is playing right now.
    playing: bool = False
    #: Whether the player has a loaded source (paused or playing).
    loaded: bool = False
    #: Whether the active card is still physically on the reader.
    active_card_still_present: bool = False
    #: Number of tracks in the source, when known.
    track_count: Optional[int] = None


def _on_action_card(cfg: CardConfig, state: ReaderState) -> object:
    """An action card (volume, play/pause, skip, shuffle, repeat) was placed.

    These cards act on the *player*, not on a source, so they never take over
    the session: a child can turn the music down and the story keeps playing
    under the same card. They also act on every placement, not only the first
    one, which is what a "volume up" card has to do; the same card placed again
    within the engine's debounce window is still ignored there.
    """
    kind = cfg.card.kind
    if kind in ("volume_up", "volume_down"):
        step = cfg.card.volume_step or 10
        return VolumeChange(
            delta=step if kind == "volume_up" else -step,
            reason=f"{kind.replace('_', ' ')} card: {step:+d}",
        )
    if kind == "play_pause":
        if not state.loaded:
            return NoOp(reason="play/pause card: nothing is loaded to pause")
        return TogglePause(reason="play/pause card")
    if kind in ("next_track", "previous_track"):
        if not state.loaded:
            return NoOp(reason=f"{kind.replace('_', ' ')} card: nothing is loaded to skip")
        return Skip(reason=f"{kind.replace('_', ' ')} card",
                    direction=1 if kind == "next_track" else -1)
    if kind == "shuffle":
        return ShuffleToggle(reason="shuffle card")
    if kind == "repeat":
        return RepeatToggle(reason="repeat card")
    raise ValueError(f"not an action card: {kind!r}")


def on_card_present(
    cfg: CardConfig,
    state: ReaderState,
    progress: Progress = EMPTY_PROGRESS,
) -> object:
    """Decide what to do when a card is seen on the reader.

    Rules, in order:

    1. Hold mode, the active card is on the reader and is playing: this is
       the reader reporting the card again while it never left - no-op.
       (The reader must not re-trigger a card it has already reported; this
       branch exists so a buggy reader cannot restart a held story.)
    2. Hold mode, this card owns the session but the player is paused: the
       card came back (or was re-presented) - resume where it was paused.
    3. Second swipe - the same card is presented again while it owns a
       *loaded* session: run the card's second-swipe action. ``toggle_pause``
       is special: if the session is playing it pauses, if paused it plays.
       ``ignore`` deliberately does nothing.
    4. Otherwise: first presentation - start the source, resuming from the
       saved position if the card says "resume" and a position exists,
       from the beginning if it says "restart".
    """
    uid = cfg.card.uid
    if cfg.card.kind in ACTION_KINDS:
        return _on_action_card(cfg, state)
    is_active = state.active_uid == uid and state.loaded

    # 1. held card re-reported while playing
    if (
        cfg.is_hold
        and is_active
        and state.playing
        and state.active_card_still_present
    ):
        return NoOp(reason="card already on reader and playing")

    # 2. held card comes back after being removed (paused by removal)
    if cfg.is_hold and is_active and not state.playing:
        return Resume(reason="held card returned - continuing")

    # 3. second swipe on a card that owns a loaded session
    if is_active and cfg.second_swipe == SecondSwipe.IGNORE.value:
        return NoOp(reason="second swipe action is 'ignore'")
    if is_active and cfg.second_swipe == SecondSwipe.TOGGLE_PAUSE.value:
        return TogglePause(reason="second swipe: toggle pause")
    if is_active and cfg.second_swipe == SecondSwipe.RESTART.value:
        return Restart(reason="second swipe: restart")
    if is_active and cfg.second_swipe == SecondSwipe.NEXT_TRACK.value:
        return NextTrack(reason="second swipe: next track")
    if is_active and cfg.second_swipe == SecondSwipe.PREVIOUS_TRACK.value:
        return Skip(reason="second swipe: previous track", direction=-1)

    # 4. first presentation
    track_index, position = _first_track_position(progress, cfg)
    reason = "first swipe: resume" if (track_index, position) != (0, 0.0) else "first swipe"
    if cfg.resume == ResumePolicy.RESUME.value and progress.is_empty:
        reason = "first swipe: nothing to resume yet"
    return Play(
        uid=uid,
        target=cfg.card.target,
        kind=cfg.card.kind,
        track_index=track_index,
        position=position,
        reason=reason,
        shuffle=cfg.shuffle,
        repeat=cfg.repeat,
    )


# ---------------------------------------------------------------------------
# Card removed from the reader
# ---------------------------------------------------------------------------


def on_card_removed(cfg: CardConfig, state: ReaderState) -> object:
    """Decide what to do when the card that owns the session is removed.

    * swipe mode: nothing - the music keeps playing.
    * hold mode: pause and keep the position.
    * hold_restart mode: pause and rewind the saved position to the start of
      the current track.
    * A card that does not own the current session is ignored.
    """
    if cfg.card.kind in ACTION_KINDS:
        return NoOp(reason="action card: removing it does nothing")
    if state.active_uid != cfg.card.uid:
        return NoOp(reason="card removed is not the active card")
    if not cfg.is_hold:
        return NoOp(reason="swipe mode: removal does not stop playback")
    if cfg.restarts_on_removal:
        return Stop(reason="hold_restart: removed, rewinding current track", save_position=False)
    return Pause(reason="hold: card removed")


# ---------------------------------------------------------------------------
# Settings combination warnings (surfaced in the web UI)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Warning:
    code: str
    message: str
    field: str = ""


def card_warnings(cfg: CardConfig) -> list[Warning]:
    """Return human-readable warnings for a *card-level* configuration.

    These are shown in the web UI next to the card's settings; they never
    block saving, because every combination is technically well defined.
    """
    warnings: list[Warning] = []

    if cfg.resume == ResumePolicy.RESUME.value and cfg.second_swipe == SecondSwipe.RESTART.value:
        warnings.append(
            Warning(
                code="resume_vs_second_swipe_restart",
                field="second_swipe",
                message=(
                    "This card resumes from the saved position, but the second swipe "
                    "restarts from the beginning. The second swipe will look like it "
                    "does nothing, because it drops you back where you already were. "
                    "Use 'toggle pause' or 'next track' instead, or set resume to 'restart'."
                ),
            )
        )

    if cfg.resume == ResumePolicy.RESUME.value and cfg.mode == PlayMode.HOLD.value:
        warnings.append(
            Warning(
                code="resume_with_hold",
                field="mode",
                message=(
                    "Resume and 'hold' work well together: lifting the card pauses and "
                    "putting it back continues. Just make sure you do not also expect the "
                    "card to start from the beginning."
                ),
            )
        )

    if cfg.mode == PlayMode.HOLD_RESTART.value and cfg.resume == ResumePolicy.RESUME.value:
        warnings.append(
            Warning(
                code="hold_restart_with_resume",
                field="mode",
                message=(
                    "'hold_restart' rewinds the current track when the card is lifted, "
                    "which undoes 'resume'. Pick one: 'hold' if you want to continue "
                    "where you stopped, 'hold_restart' if every placement should start "
                    "the track again."
                ),
            )
        )

    if cfg.card.kind in LIVE_KINDS and cfg.resume == ResumePolicy.RESUME.value:
        warnings.append(
            Warning(
                code="resume_on_live_stream",
                field="resume",
                message="A live radio stream has no position to resume - 'resume' is ignored.",
            )
        )

    if cfg.card.kind in ACTION_KINDS:
        warnings.append(
            Warning(
                code="settings_on_action_card",
                field="kind",
                message=(
                    "This card changes the player instead of playing something, so "
                    "resume, play mode, shuffle and repeat have no effect on it."
                ),
            )
        )
    if cfg.card.kind in LIVE_KINDS and cfg.shuffle:
        warnings.append(
            Warning(
                code="shuffle_on_live_stream",
                field="shuffle",
                message="A live radio stream has nothing to shuffle - 'shuffle' is ignored.",
            )
        )

    return warnings


def settings_warnings(defaults: Defaults) -> list[Warning]:
    """Warnings for the *global* defaults (same rules as for cards)."""
    cfg = CardConfig(
        card=Card(uid="(global)", kind="folder", target=""),
        mode=defaults.mode,
        resume=defaults.resume,
        second_swipe=defaults.second_swipe,
        shuffle=defaults.shuffle,
        repeat=defaults.repeat,
    )
    return [w for w in card_warnings(cfg) if w.code != "resume_with_hold"]
