"""Timers: sleep timer and idle shutdown.

Both are deliberately simple and testable: they are given a clock, they keep
no threads, and :meth:`tick` is called once a second by the daemon.

Sleep timer   stop playback after N minutes (0 = off). Set from the UI.
Idle shutdown power off after N minutes without playback (0 = off). The
              counter resets whenever playback is running or a card is scanned,
              so the box never powers off while somebody is using it.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class Timers:
    def __init__(self, clock: Callable[[], float] = time.monotonic, on_sleep: Optional[Callable[[], None]] = None,
                 on_shutdown: Optional[Callable[[], None]] = None, power_off: Optional[Callable[[], None]] = None):
        self._clock = clock
        self._on_sleep = on_sleep
        self._on_shutdown = on_shutdown
        self._power_off = power_off or system_power_off
        self.sleep_deadline: Optional[float] = None
        self.idle_minutes: int = 0
        self.idle_since: float = clock()
        self.last_activity: float = clock()

    # -- sleep timer -------------------------------------------------------
    def set_sleep_timer(self, minutes: int) -> None:
        if minutes <= 0:
            self.sleep_deadline = None
        else:
            self.sleep_deadline = self._clock() + minutes * 60
        logger.info("sleep timer: %s", "off" if self.sleep_deadline is None else f"{minutes} min")

    def sleep_remaining(self) -> Optional[int]:
        if self.sleep_deadline is None:
            return None
        return max(0, int(round(self.sleep_deadline - self._clock())))

    # -- idle shutdown -----------------------------------------------------
    def set_idle_shutdown(self, minutes: int) -> None:
        self.idle_minutes = max(0, int(minutes))
        self.idle_since = self._clock()

    def activity(self) -> None:
        """Any user action (card scan, UI button) resets the idle counter."""
        self.idle_since = self._clock()

    def idle_remaining(self) -> Optional[int]:
        if self.idle_minutes <= 0:
            return None
        elapsed = self._clock() - self.idle_since
        return max(0, int(round(self.idle_minutes * 60 - elapsed)))

    def tick(self, *, playing: bool) -> None:
        now = self._clock()
        if playing:
            self.idle_since = now
        if self.sleep_deadline is not None and now >= self.sleep_deadline:
            self.sleep_deadline = None
            logger.info("sleep timer fired")
            if self._on_sleep:
                self._on_sleep()
        if self.idle_minutes > 0 and not playing and (now - self.idle_since) >= self.idle_minutes * 60:
            self.idle_minutes = 0  # fire once
            logger.info("idle shutdown fired")
            if self._on_shutdown:
                self._on_shutdown()
            self._power_off()

    def state(self) -> dict:
        return {
            "sleep_timer_remaining_sec": self.sleep_remaining(),
            "idle_shutdown_minutes": self.idle_minutes,
            "idle_remaining_sec": self.idle_remaining(),
        }


def system_power_off() -> None:
    """Power the Pi off. Needs the sudoers rule installed by the installer."""
    if shutil.which("sudo") is None:
        logger.warning("sudo not found - not powering off")
        return
    try:
        subprocess.run(["sudo", "-n", "shutdown", "-h", "now"], timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("power off failed: %s", exc)
