"""Backup and restore of everything you would miss after a re-flash.

What is backed up: ``settings.yaml``, ``cards.yaml``, ``progress.json`` and
``playlists/``. What is not: the audio library itself (it is usually far too
big - use the Samba share or ``rsync``), and never the parent PIN hash (it is
stripped from the backup, so a backup can be handed to somebody else).

The archive is a plain ``.tar.gz`` with a ``manifest.json`` at the top, so it
can be inspected with standard tools.
"""

from __future__ import annotations

import io
import json
import tarfile
import time
from pathlib import Path
from typing import Optional

BACKUP_FILES = ("settings.yaml", "cards.yaml", "progress.json")
MAX_RESTORE_BYTES = 50 * 1024 * 1024


class BackupError(ValueError):
    pass


def create_backup(config_dir: Path, output: Optional[Path] = None) -> Path:
    config_dir = Path(config_dir)
    if not config_dir.is_dir():
        raise BackupError(f"config folder {config_dir} does not exist")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    output = Path(output) if output else config_dir / "backups" / f"phoniebox-backup-{stamp}.tar.gz"
    output.parent.mkdir(parents=True, exist_ok=True)

    included = []
    with tarfile.open(output, "w:gz") as archive:
        for name in BACKUP_FILES:
            source = config_dir / name
            if not source.exists():
                continue
            if name == "settings.yaml":
                # Strip the parent PIN from the backup.
                import yaml

                data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
                data.setdefault("web", {})["parent_pin_hash"] = ""
                payload = yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf-8")
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                info.mtime = int(time.time())
                archive.addfile(info, io.BytesIO(payload))
            else:
                archive.add(source, arcname=name)
            included.append(name)

        playlists = config_dir.parent / "shared" / "playlists"
        if playlists.is_dir():
            archive.add(playlists, arcname="playlists")
            included.append("playlists/")

        manifest = {
            "format": 1,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "included": included,
            "note": "Phoniebox Modern backup. Restore through Settings > Backup or "
                    "'phoniebox restore <file>'.",
        }
        payload = json.dumps(manifest, indent=2).encode("utf-8")
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        info.mtime = int(time.time())
        archive.addfile(info, io.BytesIO(payload))
    return output


def restore_backup(archive_path: Path, config_dir: Path, *, dry_run: bool = False) -> dict:
    """Restore a backup, keeping a copy of the files it replaces.

    Returns a summary. With ``dry_run`` nothing is written and the summary
    lists what *would* be replaced - that is what the UI shows before asking
    "yes, restore".
    """
    archive_path = Path(archive_path)
    config_dir = Path(config_dir)
    if not archive_path.is_file():
        raise BackupError(f"{archive_path} does not exist")
    if archive_path.stat().st_size > MAX_RESTORE_BYTES:
        raise BackupError("backup file is larger than 50 MB - refusing")

    replaced = []
    kept = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            if member.name.startswith(("/", "..")) or ".." in Path(member.name).parts:
                raise BackupError(f"unsafe path in backup: {member.name}")
        names = {m.name for m in archive.getmembers()}
        for name in BACKUP_FILES:
            if name not in names:
                kept.append(name)
                continue
            replaced.append(name)
            if dry_run:
                continue
            source = archive.extractfile(name)
            if source is None:
                continue
            target = config_dir / name
            if target.exists():
                target.replace(config_dir / f"{name}.before-restore-{stamp}")
            target.write_bytes(source.read())
        if "playlists" in names:
            playlists_dir = config_dir.parent / "shared" / "playlists"
            replaced.append("playlists/")
            if not dry_run:
                playlists_dir.mkdir(parents=True, exist_ok=True)
                for member in archive.getmembers():
                    if member.name.startswith("playlists/") and member.isfile():
                        rel = Path(member.name).relative_to("playlists")
                        target = playlists_dir / rel
                        target.parent.mkdir(parents=True, exist_ok=True)
                        source = archive.extractfile(member)
                        if source is not None:
                            target.write_bytes(source.read())
    return {
        "dry_run": dry_run,
        "replaced": replaced,
        "missing_in_backup": kept,
        "note": "The parent PIN is not part of a backup: set it again after restoring."
                if not dry_run else "Nothing was written.",
    }
