"""Diagnostics: everything the "it does not work" page needs.

Each function returns plain JSON-able data and never raises: a diagnostics
page that crashes when the thing it diagnoses is broken is useless, so every
probe is wrapped.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

LOG_CANDIDATES = ("/var/log/phoniebox/daemon.log", "/var/log/phoniebox/install.log")


def _run(command: list[str], timeout: int = 10) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def os_info() -> dict:
    codename = ""
    pretty = ""
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if line.startswith("VERSION_CODENAME="):
                codename = line.split("=", 1)[1].strip().strip('"')
            if line.startswith("PRETTY_NAME="):
                pretty = line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return {
        "os": pretty or platform.platform(),
        "codename": codename,
        "kernel": platform.release(),
        "kernel_arch": platform.machine(),
        "userland_arch": _run(["dpkg", "--print-architecture"]),
        "python": platform.python_version(),
        "model": _model(),
        "boot_config": str(_boot_config()),
    }


def _model() -> str:
    try:
        for line in Path("/proc/device-tree/model").read_text(encoding="utf-8").split("\x00"):
            if line.strip():
                return line.strip()
    except OSError:
        pass
    return platform.node()


def _boot_config() -> Path:
    firmware = Path("/boot/firmware/config.txt")
    return firmware if firmware.exists() else Path("/boot/config.txt")


def arch_mismatch() -> dict:
    """A 64-bit kernel with a 32-bit userland (or the reverse) breaks Python packages."""
    info = os_info()
    kernel_64 = info["kernel_arch"] in ("aarch64", "arm64")
    userland_64 = info["userland_arch"] == "arm64"
    return {
        "kernel_64bit": kernel_64,
        "userland_64bit": userland_64,
        "mismatch": kernel_64 != userland_64,
        "kernel_arch": info["kernel_arch"],
        "userland_arch": info["userland_arch"],
    }


def disk() -> dict:
    result = {}
    for label, path in (("root", "/"), ("home", str(Path.home()))):
        try:
            if not hasattr(os, "statvfs"):  # Windows (tests / dev PC)
                result[label] = {"free_mb": None, "total_mb": None, "note": "statvfs not available"}
                continue
            stats = os.statvfs(path)
            free_mb = stats.f_bavail * stats.f_frsize / (1024 * 1024)
            total_mb = stats.f_blocks * stats.f_frsize / (1024 * 1024)
            result[label] = {"free_mb": round(free_mb), "total_mb": round(total_mb)}
        except OSError:
            result[label] = {"free_mb": None, "total_mb": None}
    return result


def services(names=("phoniebox", "mpd")) -> dict:
    result = {}
    for name in names:
        enabled = _run(["systemctl", "is-enabled", f"{name}.service"])
        active = _run(["systemctl", "is-active", f"{name}.service"])
        result[name] = {"enabled": enabled or "unknown", "active": active or "unknown"}
    return result


def recent_logs(lines: int = 200) -> dict:
    logs = {}
    for path in LOG_CANDIDATES:
        if Path(path).exists():
            try:
                content = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
                logs[path] = content[-lines:]
            except OSError as exc:
                logs[path] = [f"cannot read: {exc}"]
    journal = _run(["journalctl", "-u", "phoniebox", "-n", str(lines), "--no-pager", "-o", "short-iso"])
    if journal:
        logs["journalctl -u phoniebox"] = journal.splitlines()[-lines:]
    return logs


def network() -> dict:
    addresses = _run(["hostname", "-I"]).split()
    wifi = _run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "device", "wifi"])
    return {
        "hostname": platform.node(),
        "addresses": addresses,
        "networkmanager": shutil.which("nmcli") is not None,
        "wifi": [line for line in wifi.splitlines() if line.startswith("yes")],
        "mdns_hostname": f"{platform.node().split('.')[0]}.local",
    }


def collect(reader_status: Optional[dict], audio_status: Optional[dict], app_version: str) -> dict:
    """The whole diagnostics payload for the page."""
    from .readers import detect_spi

    data = {
        "app_version": app_version,
        "os": os_info(),
        "architecture": arch_mismatch(),
        "disk": disk(),
        "spi": detect_spi(),
        "reader": reader_status or {"ok": False, "note": "reader not started"},
        "audio": audio_status or {},
        "services": services(),
        "network": network(),
    }
    return data
