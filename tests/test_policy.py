"""Tests for the pure playback rules - the core of the product.

Every rule from the spec has its own test, named after the requirement, so a
failure tells you which behaviour broke:

  resume vs restart      TestResumeVsRestart
  hold vs swipe          TestHoldVsSwipe
  second swipe           TestSecondSwipe
  warnings               TestWarnings
"""

from __future__ import annotations

import pytest

from phoniebox import policy
from phoniebox.policy import (
    Card,
    CardConfig,
    Defaults,
    NoOp,
    NextTrack,
    Pause,
    Play,
    Progress,
    ReaderState,
    Restart,
    Resume,
    Stop,
    TogglePause,
    on_card_present,
    on_card_removed,
    resolve_card,
)


def card(**kwargs) -> CardConfig:
    defaults = kwargs.pop("_defaults", Defaults())
    return resolve_card(Card(**kwargs), defaults)


def state(**kwargs) -> ReaderState:
    return ReaderState(**kwargs)


# ---------------------------------------------------------------------------
# resolve_card
# ---------------------------------------------------------------------------
class TestResolve:
    def test_card_inherits_global_defaults(self):
        cfg = card(uid="A1B2C3D4", target="Kids")
        assert cfg.mode == "swipe"
        assert cfg.resume == "restart"
        assert cfg.second_swipe == "toggle_pause"
        assert cfg.shuffle is False
        assert cfg.repeat is False

    def test_card_overrides_defaults(self):
        cfg = card(
            uid="A1B2C3D4", target="Audio/Book", kind="folder",
            mode="hold", resume="resume", second_swipe="next_track", shuffle=True, repeat=True,
            _defaults=Defaults(mode="swipe", resume="restart", second_swipe="ignore"),
        )
        assert (cfg.mode, cfg.resume, cfg.second_swipe, cfg.shuffle, cfg.repeat) == (
            "hold", "resume", "next_track", True, True,
        )

    def test_radio_resume_is_flagged_not_silently_rewritten(self):
        cfg = card(uid="A1B2C3D4", kind="radio", target="https://example.org/stream", resume="resume")
        codes = [w.code for w in policy.card_warnings(cfg)]
        assert "resume_on_live_stream" in codes
        # A live stream never has a saved position, so it always starts fresh.
        action = on_card_present(cfg, state(), Progress(track_index=3, position=40.0))
        assert (action.track_index, action.position) == (0, 0.0)

    def test_invalid_values_are_rejected(self):
        with pytest.raises(ValueError):
            Card(uid="A1", kind="folder", target="x", mode="bogus")
        with pytest.raises(ValueError):
            Card(uid="A1", kind="nope", target="x")


# ---------------------------------------------------------------------------
# 1. Resume vs restart
# ---------------------------------------------------------------------------
class TestResumeVsRestart:
    def test_restart_card_starts_at_track_zero_even_with_saved_position(self):
        cfg = card(uid="A1", target="Music/Album", resume="restart")
        action = on_card_present(cfg, state(), Progress(track_index=4, position=95.0))
        assert isinstance(action, Play)
        assert (action.track_index, action.position) == (0, 0.0)

    def test_resume_card_continues_track_and_time(self):
        cfg = card(uid="A1", target="Audio/Book", resume="resume")
        action = on_card_present(cfg, state(), Progress(track_index=12, position=253.4))
        assert isinstance(action, Play)
        assert (action.track_index, action.position) == (12, 253.4)
        assert "resume" in action.reason

    def test_resume_card_without_saved_position_starts_at_beginning(self):
        cfg = card(uid="A1", target="Audio/Book", resume="resume")
        action = on_card_present(cfg, state(), Progress())
        assert isinstance(action, Play)
        assert (action.track_index, action.position) == (0, 0.0)

    def test_resume_position_is_never_negative(self):
        cfg = card(uid="A1", target="Audio/Book", resume="resume")
        action = on_card_present(cfg, state(), Progress(track_index=1, position=-3.0))
        assert isinstance(action, Play)
        assert action.position == 0.0

    def test_first_track_of_a_fresh_resume_card_starts_at_zero(self):
        cfg = card(uid="A1", target="Audio/Book", resume="resume")
        action = on_card_present(cfg, state(), Progress(track_index=0, position=0.0))
        assert isinstance(action, Play)
        assert (action.track_index, action.position) == (0, 0.0)

    def test_play_action_carries_shuffle_and_repeat(self):
        cfg = card(uid="A1", target="Music", shuffle=True, repeat=True)
        action = on_card_present(cfg, state())
        assert isinstance(action, Play)
        assert action.shuffle is True and action.repeat is True


# ---------------------------------------------------------------------------
# 2. Hold vs swipe
# ---------------------------------------------------------------------------
class TestHoldVsSwipe:
    def test_swipe_card_removal_does_nothing(self):
        cfg = card(uid="A1", target="Music", mode="swipe")
        action = on_card_removed(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, NoOp)

    def test_hold_card_removal_pauses(self):
        cfg = card(uid="A1", target="Audio/Book", mode="hold", resume="resume")
        action = on_card_removed(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, Pause)
        assert action.save_position is True

    def test_hold_restart_card_removal_rewinds_the_track(self):
        cfg = card(uid="A1", target="Audio/Book", mode="hold_restart")
        action = on_card_removed(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, Stop)
        assert action.save_position is False

    def test_removing_a_different_card_does_not_touch_the_session(self):
        cfg = card(uid="B2", target="Other", mode="hold")
        action = on_card_removed(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, NoOp)

    def test_hold_card_coming_back_resumes(self):
        cfg = card(uid="A1", target="Audio/Book", mode="hold", resume="resume")
        action = on_card_present(
            cfg,
            state(active_uid="A1", playing=False, loaded=True, card_on_reader="A1"),
            Progress(track_index=3, position=40.0),
        )
        assert isinstance(action, Resume)

    def test_hold_card_reported_again_while_playing_is_ignored(self):
        """A reader that keeps reporting a held card must not restart the story."""
        cfg = card(uid="A1", target="Audio/Book", mode="hold", resume="resume")
        action = on_card_present(
            cfg,
            state(active_uid="A1", playing=True, loaded=True, card_on_reader="A1",
                  active_card_still_present=True),
            Progress(track_index=3, position=40.0),
        )
        assert isinstance(action, NoOp)

    def test_swipe_card_presented_again_while_playing_is_a_second_swipe(self):
        cfg = card(uid="A1", target="Music", mode="swipe", second_swipe="toggle_pause")
        action = on_card_present(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, TogglePause)


# ---------------------------------------------------------------------------
# 3. Second swipe
# ---------------------------------------------------------------------------
class TestSecondSwipe:
    @pytest.mark.parametrize(
        "action_name,expected",
        [
            ("toggle_pause", TogglePause),
            ("restart", Restart),
            ("next_track", NextTrack),
            ("ignore", NoOp),
        ],
    )
    def test_second_swipe_actions(self, action_name, expected):
        cfg = card(uid="A1", target="Music", second_swipe=action_name)
        action = on_card_present(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, expected)

    def test_second_swipe_on_a_paused_session_still_toggles(self):
        cfg = card(uid="A1", target="Music", second_swipe="toggle_pause")
        action = on_card_present(cfg, state(active_uid="A1", playing=False, loaded=True))
        assert isinstance(action, TogglePause)

    def test_second_swipe_requires_the_same_card(self):
        cfg = card(uid="A1", target="Music", second_swipe="next_track")
        action = on_card_present(cfg, state(active_uid="B2", playing=True, loaded=True))
        assert isinstance(action, Play)

    def test_second_swipe_after_the_source_stopped_is_a_first_swipe(self):
        cfg = card(uid="A1", target="Music", second_swipe="restart", resume="resume")
        action = on_card_present(
            cfg,
            state(active_uid="A1", playing=False, loaded=False),
            Progress(track_index=2, position=10.0),
        )
        assert isinstance(action, Play)
        assert action.track_index == 2

    def test_ignore_really_ignores(self):
        cfg = card(uid="A1", target="Music", second_swipe="ignore")
        action = on_card_present(cfg, state(active_uid="A1", playing=True, loaded=True))
        assert isinstance(action, NoOp)
        assert "ignore" in action.reason


# ---------------------------------------------------------------------------
# 5. Warnings when settings combine badly
# ---------------------------------------------------------------------------
class TestWarnings:
    def test_restart_second_swipe_with_resume_warns(self):
        cfg = card(uid="A1", target="Book", resume="resume", second_swipe="restart")
        codes = [w.code for w in policy.card_warnings(cfg)]
        assert "resume_vs_second_swipe_restart" in codes

    def test_restart_second_swipe_with_restart_does_not_warn(self):
        cfg = card(uid="A1", target="Music", resume="restart", second_swipe="restart")
        codes = [w.code for w in policy.card_warnings(cfg)]
        assert "resume_vs_second_swipe_restart" not in codes

    def test_hold_restart_with_resume_warns(self):
        cfg = card(uid="A1", target="Book", mode="hold_restart", resume="resume")
        codes = [w.code for w in policy.card_warnings(cfg)]
        assert "hold_restart_with_resume" in codes

    def test_radio_with_resume_is_flagged(self):
        cfg = card(uid="A1", kind="radio", target="https://example.org/s", resume="resume")
        codes = [w.code for w in policy.card_warnings(cfg)]
        assert "resume_on_live_stream" in codes

    def test_global_settings_warning_for_resume_plus_restart(self):
        warnings = policy.settings_warnings(Defaults(resume="resume", second_swipe="restart"))
        assert any(w.code == "resume_vs_second_swipe_restart" for w in warnings)

    def test_sane_combination_has_no_warnings(self):
        cfg = card(uid="A1", target="Music", resume="restart", second_swipe="toggle_pause")
        assert policy.card_warnings(cfg) == []
