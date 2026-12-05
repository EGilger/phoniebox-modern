"""Audio library: browse, upload, rename, move, delete; build MPD playlists.

All paths coming from the web UI are *relative* to the audio library and are
resolved here, with a hard check that the result stays inside the library.
That check is the only thing standing between an upload form and ``../..``,
so it lives in one place (:func:`safe_join`).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

UNSAFE_NAME_RE = re.compile(r"[\x00-\x1f/\\]")


class LibraryError(ValueError):
    pass


def safe_join(root: Path, relative: str) -> Path:
    """Join ``relative`` onto ``root`` and refuse anything that escapes it."""
    root = Path(root).resolve()
    relative = (relative or "").strip().replace("\\", "/").lstrip("/")
    if relative in (".", ""):
        return root
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise LibraryError(f"path {relative!r} points outside the audio library")
    return candidate


def validate_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", ".."):
        raise LibraryError("name is empty")
    if UNSAFE_NAME_RE.search(name):
        raise LibraryError("name may not contain slashes or control characters")
    if len(name) > 255:
        raise LibraryError("name is too long")
    return name


def relative_to(root: Path, path: Path) -> str:
    return Path(os.path.relpath(Path(path).resolve(), Path(root).resolve())).as_posix()


class Library:
    def __init__(self, audio_dir: Path, playlists_dir: Path, allowed_extensions: Iterable[str]):
        self.audio_dir = Path(audio_dir)
        self.playlists_dir = Path(playlists_dir)
        self.allowed_extensions = {e.lower() if e.startswith(".") else "." + e.lower() for e in allowed_extensions}

    # -- browsing ----------------------------------------------------------
    def list_dir(self, relative: str = "") -> dict:
        """Return the folders and audio files of one directory."""
        path = safe_join(self.audio_dir, relative)
        if not path.is_dir():
            raise LibraryError(f"folder {relative!r} does not exist")
        folders, files = [], []
        for entry in sorted(path.iterdir(), key=lambda p: p.name.casefold()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                folders.append({
                    "name": entry.name,
                    "path": relative_to(self.audio_dir, entry),
                    "type": "folder",
                })
            elif entry.suffix.lower() in self.allowed_extensions:
                stat = entry.stat()
                files.append({
                    "name": entry.name,
                    "path": relative_to(self.audio_dir, entry),
                    "type": "file",
                    "size": stat.st_size,
                    "mtime": int(stat.st_mtime),
                })
        return {"path": relative_to(self.audio_dir, path), "folders": folders, "files": files}

    def tree(self, max_depth: int = 6) -> list[dict]:
        """All folders, flattened - what the folder picker in the UI uses.

        A plain ``<select>`` is never empty: it always contains at least the
        library root, so a card can always be assigned.
        """
        root = self.audio_dir
        result = [{"path": "", "name": "/", "depth": 0}]
        if not root.exists():
            return result
        for current, dirnames, _filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            rel = relative_to(root, Path(current))
            depth = 0 if rel == "." else rel.count("/") + 1
            if rel == ".":
                continue
            if depth > max_depth:
                dirnames[:] = []
                continue
            result.append({"path": rel, "name": Path(rel).name, "depth": depth})
        return result

    def tracks(self, relative: str, recursive: bool = True) -> list[str]:
        """Flatten a folder into a track list, MPD style (relative URIs)."""
        path = safe_join(self.audio_dir, relative)
        if path.is_file():
            return [relative_to(self.audio_dir, path)]
        if not path.is_dir():
            raise LibraryError(f"folder {relative!r} does not exist")
        tracks: list[str] = []
        if recursive:
            for current, dirnames, filenames in os.walk(path):
                dirnames[:] = sorted((d for d in dirnames if not d.startswith(".")), key=str.casefold)
                for name in sorted(filenames, key=str.casefold):
                    if name.startswith("."):
                        continue
                    if Path(name).suffix.lower() in self.allowed_extensions:
                        tracks.append(relative_to(self.audio_dir, Path(current) / name))
        else:
            for name in sorted(os.listdir(path), key=str.casefold):
                candidate = path / name
                if candidate.is_file() and not name.startswith(".") \
                        and candidate.suffix.lower() in self.allowed_extensions:
                    tracks.append(relative_to(self.audio_dir, candidate))
        return tracks

    def playlist_tracks(self, relative: str) -> list[str]:
        """Read an ``.m3u``/``.m3u8`` playlist; URLs are kept verbatim."""
        path = safe_join(self.playlists_dir, relative)
        if not path.is_file():
            raise LibraryError(f"playlist {relative!r} does not exist")
        tracks: list[str] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if re.match(r"^[a-z]+://", line, re.IGNORECASE):
                tracks.append(line)
            else:
                tracks.append(relative_to(self.audio_dir, safe_join(self.audio_dir, line)))
        return tracks

    def playlists(self) -> list[dict]:
        if not self.playlists_dir.is_dir():
            return []
        return [
            {"name": p.name, "path": p.name, "tracks": sum(
                1 for line in p.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip() and not line.startswith("#"))}
            for p in sorted(self.playlists_dir.iterdir(), key=lambda x: x.name.casefold())
            if p.is_file() and p.suffix.lower() in (".m3u", ".m3u8")
        ]

    # -- mutations ---------------------------------------------------------
    def create_folder(self, parent: str, name: str) -> str:
        target = safe_join(self.audio_dir, parent) / validate_name(name)
        target.mkdir(parents=False, exist_ok=True)
        return relative_to(self.audio_dir, target)

    def rename(self, relative: str, new_name: str) -> str:
        source = safe_join(self.audio_dir, relative)
        if source == self.audio_dir.resolve():
            raise LibraryError("the library root cannot be renamed")
        target = source.parent / validate_name(new_name)
        if target.exists():
            raise LibraryError(f"{new_name!r} already exists here")
        source.rename(target)
        return relative_to(self.audio_dir, target)

    def move(self, relative: str, destination_folder: str) -> str:
        source = safe_join(self.audio_dir, relative)
        if source == self.audio_dir.resolve():
            raise LibraryError("the library root cannot be moved")
        destination = safe_join(self.audio_dir, destination_folder)
        if not destination.is_dir():
            raise LibraryError(f"destination {destination_folder!r} is not a folder")
        target = destination / source.name
        if target.exists():
            raise LibraryError(f"{source.name!r} already exists in the destination")
        shutil.move(str(source), str(target))
        return relative_to(self.audio_dir, target)

    def delete(self, relative: str) -> None:
        """Delete a file or folder *inside* the library.

        The API requires an explicit confirmation flag from the client, and
        the library root itself can never be deleted.
        """
        target = safe_join(self.audio_dir, relative)
        if target == self.audio_dir.resolve():
            raise LibraryError("the library root cannot be deleted")
        if not target.exists():
            raise LibraryError(f"{relative!r} does not exist")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()

    def save_upload(self, folder: str, filename: str, stream) -> str:
        """Store an uploaded file, never overwriting an existing one."""
        folder_path = safe_join(self.audio_dir, folder)
        folder_path.mkdir(parents=True, exist_ok=True)
        name = validate_name(Path(filename).name)
        if Path(name).suffix.lower() not in self.allowed_extensions:
            raise LibraryError(
                f"{name}: only {', '.join(sorted(self.allowed_extensions))} are accepted"
            )
        target = folder_path / name
        stem, suffix = target.stem, target.suffix
        counter = 1
        while target.exists():
            target = folder_path / f"{stem} ({counter}){suffix}"
            counter += 1
        with open(target, "wb") as handle:
            shutil.copyfileobj(stream, handle, length=1024 * 1024)
        return relative_to(self.audio_dir, target)

    def free_space_mb(self) -> float:
        stats = os.statvfs(self.audio_dir) if self.audio_dir.exists() else None
        if stats is None:
            return 0.0
        return stats.f_bavail * stats.f_frsize / (1024 * 1024)
