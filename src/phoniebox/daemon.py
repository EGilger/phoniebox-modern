"""The daemon: wires reader, engine, player, timers and web API together.

Run it with ``phoniebox serve`` (see :mod:`phoniebox.cli`). It is designed to
be started by systemd as a normal user service; it never needs root.

The main loop is single-threaded and boring on purpose:

    every ~50 ms   ask the reader for a card, feed the engine
    every 1 s      save the resume position, enforce the volume cap, run timers,
                   push a status frame to the web UI

Nothing in the loop can raise: a broken reader or a dead MPD is logged, the
web UI keeps working, and the reader is reopened with a back-off.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
import time
from pathlib import Path
from typing import Optional

from . import __version__, readers
from .audio import AudioManager
from .cards import CardRecord, CardStore
from .engine import EngineEvent, PlaybackEngine
from .library import Library, LibraryError
from .paths import Paths
from .players import FakePlayer, MpdPlayer, PlayerError
from .progress import ProgressStore
from .settings import SettingsStore
from .timers import Timers

logger = logging.getLogger(__name__)


DEFAULT_AUDIO_DIR = "/home/USER/phoniebox/shared/audio"
DEFAULT_PLAYLISTS_DIR = "/home/USER/phoniebox/shared/playlists"


class Context:
    """Everything the web API and the main loop share."""

    def __init__(self, paths: Paths, *, fake: bool = False):
        self.paths = paths
        self.fake_mode = fake
        paths.ensure()
        self.settings = SettingsStore(paths.settings_file)
        # The shipped defaults name /home/USER/... so a first run before the
        # installer has written settings.yaml still points at real folders.
        # A value the user set is never overwritten.
        if self.settings.get("library.audio_dir") in (None, "", DEFAULT_AUDIO_DIR):
            self.settings.update({"library": {"audio_dir": str(paths.audio_dir)}})
        if self.settings.get("library.playlists_dir") in (None, "", DEFAULT_PLAYLISTS_DIR):
            self.settings.update({"library": {"playlists_dir": str(paths.playlists_dir)}})
        if self.settings.get("library.mpd_music_dir") in (None, "", DEFAULT_AUDIO_DIR):
            self.settings.update({"library": {"mpd_music_dir": str(paths.audio_dir)}})
        self.cards = CardStore(paths.cards_file)
        self.progress = ProgressStore(
            paths.progress_file,
            flush_interval=float(self.settings.get("playback.resume_save_interval", 5)),
        )
        if fake:
            self.player = FakePlayer(track_durations=[60.0] * 200)
        else:
            self.player = MpdPlayer(
                host=self.settings.get("system.mpd_host", "127.0.0.1"),
                port=int(self.settings.get("system.mpd_port", 6600)),
                music_dir=str(self.library.audio_dir),
            )
        self.engine = PlaybackEngine(
            cards=self.cards,
            settings=self.settings,
            progress=self.progress,
            player=self.player,
            resolve_tracks=self.resolve_tracks,
            on_event=self._on_engine_event,
        )
        self.timers = Timers(
            on_sleep=self._on_sleep_timer,
            on_shutdown=self._on_idle_shutdown,
        )
        self.timers.set_idle_shutdown(int(self.settings.get("timers.idle_shutdown_minutes", 0)))
        self.reader = None
        self.reader_error: Optional[str] = None
        self.simulated_present: Optional[str] = None
        self.hub = None  # set by create_app
        self._rescan_requested = False
        self._rescan_state = {"state": "idle", "started": None, "finished": None}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop = threading.Event()

    # -- track resolution --------------------------------------------------
    @property
    def library(self) -> Library:
        """The library, rebuilt from the current settings (audio_dir may change)."""
        section = self.settings.section("library")
        return Library(
            audio_dir=Path(section.get("audio_dir") or self.paths.audio_dir),
            playlists_dir=Path(section.get("playlists_dir") or self.paths.playlists_dir),
            allowed_extensions=section.get("allowed_extensions") or [".mp3"],
        )

    def resolve_tracks(self, record: CardRecord) -> list[str]:
        """Turn a card's target into an ordered list of MPD URIs."""
        library = self.library
        if record.kind in ("volume_up", "volume_down", "play_pause"):
            # An action card plays nothing of its own.
            return []
        if record.kind == "folder":
            return library.tracks(record.target, recursive=True)
        if record.kind == "playlist":
            return library.playlist_tracks(record.target)
        if record.kind == "radio":
            return [record.target]
        if record.kind == "podcast":
            from .podcasts import feed_tracks

            return feed_tracks(record.target)
        raise LibraryError(f"unknown card kind {record.kind!r}")

    # -- events ------------------------------------------------------------
    def _schedule_broadcast(self, payload: dict) -> None:
        """Send a websocket message from this (non-async) thread, if the loop lives.

        The server thread can end before this loop does - uvicorn shutting down,
        a port that could not be bound, a reload. ``run_coroutine_threadsafe`` on
        a closed loop raises ``RuntimeError`` (and with uvloop, a bare one), so
        every caller goes through here and a dead loop only costs the message.
        """
        loop = self._loop
        if self.hub is None or loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self.hub.broadcast(payload), loop)
        except RuntimeError:  # loop closed between the check and the call
            self._loop = None
        except Exception:  # noqa: BLE001 - never let a websocket kill playback
            logger.debug("broadcast failed", exc_info=True)

    def _on_engine_event(self, event: EngineEvent) -> None:
        if self.hub is None:
            return
        # The UI needs the card's UID to offer "add this card". It is taken from
        # the event first, because a card can be saved while no hub is running.
        uid = (event.data or {}).get("uid") or self.engine.last_scanned_uid
        payload = {"type": event.kind, "message": event.message, "data": event.data,
                   "status": self.engine.status(),
                   "uid": uid}
        self._schedule_broadcast(payload)

    def _on_sleep_timer(self) -> None:
        self.player.pause()
        self.engine._save_position(self.player.get_status(), force=True)  # noqa: SLF001

    def _on_idle_shutdown(self) -> None:
        logger.info("idle shutdown: powering off")
        self.progress.flush()

    def on_settings_changed(self, patch: dict) -> None:
        if "playback" in patch:
            self.progress.flush_interval = float(self.settings.get("playback.resume_save_interval", 5))
        if "playback" in patch or "kid_mode" in patch:
            # A limit that was lowered must bite now, not at the next card.
            self.engine.apply_volume_cap()
        if "timers" in patch:
            self.timers.set_idle_shutdown(int(self.settings.get("timers.idle_shutdown_minutes", 0)))
        if "reader" in patch:
            logger.info("reader settings changed - reopening reader")
            self.restart_reader()

    def reload_from_disk(self) -> None:
        self.settings.load()
        self.cards.reload()
        self.progress._load()  # noqa: SLF001 - restore replaced the file

    # -- reader ------------------------------------------------------------
    def restart_reader(self) -> None:
        if self.reader is not None:
            try:
                self.reader.close()
            except Exception:  # noqa: BLE001
                pass
        self.reader = None
        self.open_reader()

    def open_reader(self) -> None:
        if self.fake_mode:
            self.reader = readers.FakeReader()
            self.reader_error = None
            return
        try:
            self.reader = readers.create_reader(self.settings.section("reader"))
            self.reader.open()
            self.reader_error = None
            logger.info("reader ready: %s", self.reader.status())
        except readers.ReaderError as exc:
            self.reader = None
            self.reader_error = str(exc)
            logger.error("reader not available: %s", exc)

    # -- MPD rescan --------------------------------------------------------
    def request_rescan(self) -> dict:
        self._rescan_requested = True
        return {"requested": True}

    def rescan_status(self) -> dict:
        state = dict(self._rescan_state)
        try:
            if not self.fake_mode:
                stats = self.player.stats()  # type: ignore[attr-defined]
                state["db_playtime"] = stats.get("db_playtime")
                state["songs"] = stats.get("songs")
                state["updating_db"] = stats.get("updating_db")
        except (AttributeError, PlayerError):
            pass
        return state

    def _do_rescan(self) -> None:
        self._rescan_requested = False
        self._rescan_state = {"state": "running", "started": time.time(), "finished": None}
        try:
            self.player.update_database()
            self._rescan_state.update(state="finished", finished=time.time())
        except (PlayerError, Exception) as exc:  # noqa: BLE001
            logger.error("MPD rescan failed: %s", exc)
            self._rescan_state.update(state="failed", finished=time.time(), error=str(exc))

    # -- main loop ---------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()

    def run(self, host: str = "0.0.0.0", port: int = 8080, loop_seconds: float = 0.05) -> None:
        """Start the web server in a thread and run the polling loop here."""
        import uvicorn

        from .web import create_app

        app = create_app(self)
        self.hub = app.state.hub

        config = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False)
        server = uvicorn.Server(config)

        # uvicorn creates its own event loop in the thread it runs in. Remember
        # it from the startup hook, and forget it again when the server stops,
        # so a broadcast never targets a loop that is already gone.
        @app.on_event("startup")
        async def _on_startup():
            self._loop = asyncio.get_running_loop()
            logger.info("web UI on http://%s:%s", host, port)

        @app.on_event("shutdown")
        async def _on_shutdown():
            logger.info("web server stopped")
            self._loop = None

        def _serve():
            try:
                server.run()
            except Exception:  # noqa: BLE001
                # A port that cannot be bound (80 without root, 8080 taken) used
                # to leave the box "active" with no listener at all.
                logger.exception("the web server failed - cards still work, the UI does not")
            finally:
                self._loop = None

        server_thread = threading.Thread(target=_serve, name="web", daemon=True)
        server_thread.start()

        def _handle_signal(signum, _frame):
            logger.info("signal %s received - stopping", signum)
            self.stop()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

        self.open_reader()
        logger.info("phoniebox %s started (fake=%s)", __version__, self.fake_mode)

        last_tick = 0.0
        reader_retry_at = 0.0
        last_present: Optional[str] = None
        #: How many polls since a card last answered - so "nothing is being
        #: seen" can be said once in the log instead of never.
        polls_since_scan = 0
        idle_note_at = 0.0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if self.reader is None and now >= reader_retry_at:
                    self.open_reader()
                    reader_retry_at = now + 30
                if self.reader is not None:
                    try:
                        uid = self.reader.poll()
                        if uid:
                            self.timers.activity()
                            self.engine.card_present(uid)
                            polls_since_scan = 0
                            logger.info("card seen: %s", uid)
                        else:
                            polls_since_scan += 1
                            # Every 60 s without a single card, say so once with
                            # what the driver last saw - that is the line to look
                            # at when a card is held on the reader and nothing
                            # happens.
                            if polls_since_scan > 60 / max(0.05, loop_seconds) \
                                    and now - idle_note_at > 60:
                                idle_note_at = now
                                logger.info("no card seen for 60 s (reader ok=%s, %s)",
                                            self.reader.status().get("ok"),
                                            getattr(self.reader, "last_frame_error", None)
                                            or "no frame error recorded")
                        present = self.reader.present()
                        if last_present is not None and present is None:
                            self.engine.card_removed(last_present)
                        last_present = present
                    except Exception as exc:  # noqa: BLE001
                        self.reader_error = str(exc)
                        logger.exception("reader failed - reopening in 30 s")
                        try:
                            self.reader.close()
                        except Exception:  # noqa: BLE001
                            pass
                        self.reader = None
                        reader_retry_at = now + 30

                if now - last_tick >= 1.0:
                    last_tick = now
                    try:
                        status = self.engine.tick()
                        self.timers.tick(playing=status.playing)
                        if self._rescan_requested:
                            self._do_rescan()
                        self._broadcast_status()
                    except Exception:  # noqa: BLE001
                        logger.exception("tick failed")

                time.sleep(loop_seconds)
        finally:
            logger.info("shutting down")
            self.engine.shutdown()
            if self.reader is not None:
                try:
                    self.reader.close()
                except Exception:  # noqa: BLE001
                    pass
            server.should_exit = True
            server_thread.join(timeout=5)
            self._loop = None

    def _broadcast_status(self) -> None:
        if self.hub is None:
            return
        payload = {
            "type": "status",
            "data": self.engine.status(),
            "timers": self.timers.state(),
            "reader": self.reader.status() if self.reader else {"ok": False, "error": self.reader_error},
        }
        self._schedule_broadcast(payload)


def setup_logging(paths: Paths, level: str = "INFO") -> None:
    paths.ensure()
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_handler = logging.FileHandler(paths.log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console = logging.StreamHandler()
    console.setFormatter(formatter)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.handlers = [file_handler, console]
