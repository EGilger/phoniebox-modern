"""Paths and process wiring for the Phoniebox Modern daemon.

Layout installed by ``installer/install.sh`` (``$PB_HOME`` defaults to
``~/phoniebox``)::

    ~/phoniebox/
        app/                  this source tree (git checkout)
        venv/                 Python virtualenv - the only place pip installs
        config/
            settings.yaml     global settings (YAML, editable by hand)
            cards.yaml        card database (YAML, editable by hand)
            progress.json     resume positions (written atomically)
            backups/          backups made from the web UI
        shared/
            audio/            the audio library (MPD music_directory, Samba share)
            playlists/        MPD playlists (.m3u)
        logs/                 daemon.log
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Paths:
    home: Path
    app_dir: Path
    config_dir: Path
    shared_dir: Path
    logs_dir: Path
    web_dir: Path

    @property
    def audio_dir(self) -> Path:
        return self.shared_dir / "audio"

    @property
    def playlists_dir(self) -> Path:
        return self.shared_dir / "playlists"

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.yaml"

    @property
    def cards_file(self) -> Path:
        return self.config_dir / "cards.yaml"

    @property
    def progress_file(self) -> Path:
        return self.config_dir / "progress.json"

    @property
    def log_file(self) -> Path:
        return self.logs_dir / "daemon.log"

    @classmethod
    def resolve(cls, home: Optional[Path] = None) -> "Paths":
        """Find the paths from ``$PB_HOME``, then the current checkout, then ``~/phoniebox``."""
        if home is None:
            env = os.environ.get("PB_HOME")
            if env:
                home = Path(env)
            else:
                candidate = Path(__file__).resolve().parents[2]
                if (candidate / "pyproject.toml").exists() and (candidate / "installer").is_dir():
                    home = candidate
                else:
                    home = Path.home() / "phoniebox"
        home = Path(home).expanduser()
        app_dir = home / "app"
        if not app_dir.is_dir():
            app_dir = Path(__file__).resolve().parents[2]
        return cls(
            home=home,
            app_dir=app_dir,
            config_dir=home / "config",
            shared_dir=home / "shared",
            logs_dir=home / "logs",
            web_dir=app_dir / "web",
        )

    def ensure(self) -> None:
        for path in (self.config_dir, self.shared_dir, self.audio_dir, self.playlists_dir, self.logs_dir):
            path.mkdir(parents=True, exist_ok=True)
