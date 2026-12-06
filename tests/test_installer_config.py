"""The installer's --config file parser.

The installer is bash, but its answer parsing is the part that quietly breaks a
clean install: a key that is not in the known list stops the install with
"unknown key", and a key that is silently dropped leaves the box on a default
nobody chose. These tests run the real functions from installer/install.sh.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "installer" / "install.sh"
# Git's bash on Windows reads a POSIX path; the Windows one cannot take
# "C:/..." as a script argument.
BASH = "C:/Program Files/Git/bin/bash.exe"
if not Path(BASH).exists():
    BASH = shutil.which("bash")


pytestmark = pytest.mark.skipif(
    BASH is None or not INSTALLER.exists(), reason="bash and the installer are needed"
)


def extract(function: str) -> str:
    """Pull one bash function out of install.sh by name."""
    text = INSTALLER.read_text(encoding="utf-8")
    start = text.index(f"\n{function}() {{") + 1
    end = text.index("\n}\n", start) + 2
    return text[start:end]


HARNESS = r"""
set -u
die() {{ echo "DIE: $*"; exit 1; }}
info() {{ :; }}
. "$REPO/installer/lib/config-keys.sh"
eval "$(cat "$REPO/.test-yaml_get.sh")"
eval "$(cat "$REPO/.test-load.sh")"
PB_HOME=""
BOX_NAME=Phoniebox; MDNS_HOSTNAME=phoniebox; TIMEZONE=""; LANGUAGE=en
AUDIO_OUTPUT=jack; USB_DEVICE_NAME=""; I2S_OVERLAY=max98357a; BLUETOOTH_MAC=""
STARTUP_VOLUME=40; MAX_VOLUME=85; READER_TYPE=rc522; SPI_BUS=0; SPI_DEVICE=0
PIN_RST=25; PIN_IRQ=""; WEB_PORT=8080; PARENT_PIN=""
SAMBA_ENABLED=true; SAMBA_USER=phoniebox; SAMBA_PASSWORD=ChangeMe123
load_config_file "$1"
echo "AUDIO=$AUDIO_OUTPUT BT=$BLUETOOTH_MAC PORT=$WEB_PORT RST=$PIN_RST HOST=$MDNS_HOSTNAME"
"""


def posix(path: Path) -> str:
    """A path bash can open: /c/... style on Windows, unchanged on Linux."""
    text = str(path)
    if len(text) > 2 and text[1] == ":":
        drive = text[0].lower()
        return f"/{drive}{text[2:]}".replace("\\", "/")
    return text


def run_bash(script: Path, *args: str) -> subprocess.CompletedProcess:
    import os

    env = dict(os.environ)
    env["REPO"] = posix(REPO)
    return subprocess.run([BASH, posix(script), *[posix(Path(a)) for a in args]],
                          capture_output=True, text=True, timeout=60, env=env)


@pytest.fixture()
def parse(tmp_path):
    """Write the extracted functions out and return a runner for a config file."""
    (REPO / ".test-yaml_get.sh").write_text(extract("yaml_get"), encoding="utf-8")
    (REPO / ".test-load.sh").write_text(extract("load_config_file"), encoding="utf-8")
    (tmp_path / "run.sh").write_text(HARNESS.format(), encoding="utf-8")
    try:
        yield lambda config: run_bash(tmp_path / "run.sh", config)
    finally:
        (REPO / ".test-yaml_get.sh").unlink(missing_ok=True)
        (REPO / ".test-load.sh").unlink(missing_ok=True)


def write(tmp_path: Path, **values) -> Path:
    path = tmp_path / "box.yaml"
    path.write_text("\n".join(f"{key}: {value}" for key, value in values.items()) + "\n",
                    encoding="utf-8")
    return path


def test_every_key_in_the_example_config_is_accepted(parse):
    """The template and the known-key list must not drift apart."""
    result = parse(REPO / "installer" / "templates" / "install.example.yaml")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "unknown key" not in result.stdout


def test_values_from_the_file_are_used(parse, tmp_path):
    config = write(tmp_path, audio_output="bluetooth", bluetooth_mac="AA:BB:CC:DD:EE:FF",
                   web_port=8090, pin_rst=25, mdns_hostname="kidsbox")
    result = parse(config)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AUDIO=bluetooth" in result.stdout
    assert "BT=AA:BB:CC:DD:EE:FF" in result.stdout
    assert "PORT=8090" in result.stdout
    assert "HOST=kidsbox" in result.stdout


def test_a_typo_is_refused_instead_of_ignored(parse, tmp_path):
    config = write(tmp_path, web_prot=8090)
    result = parse(config)
    assert result.returncode != 0
    assert "unknown key 'web_prot'" in result.stdout


def test_comments_and_quotes_are_handled(parse, tmp_path):
    path = tmp_path / "box.yaml"
    path.write_text(
        "# a comment\n"
        "box_name: 'Kids Box'   # quoted\n"
        "timezone: \"Europe/Berlin\"\n"
        "bluetooth_mac: \"\"\n",
        encoding="utf-8",
    )
    result = parse(path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "BT=" in result.stdout


# ---------------------------------------------------------------------------
# --wipe
# ---------------------------------------------------------------------------
def test_wipe_deletes_generated_folders_and_keeps_the_music(tmp_path):
    home = tmp_path / "home"
    for folder in ("config", "venv", "logs", "backups"):
        (home / folder).mkdir(parents=True)
    (home / "config" / "cards.yaml").write_text("cards: {}\n", encoding="utf-8")
    music = home / "shared" / "audio" / "Kids"
    music.mkdir(parents=True)
    (music / "a.mp3").write_bytes(b"x")

    script = tmp_path / "wipe.sh"
    script.write_text(
        "step() { :; }; ok() { :; }; info() { :; }; confirm() { return 0; }\n"
        f"PB_HOME='{posix(home)}'\n"
        + extract("wipe_install")
        + "\nWIPE=1; WIPE_MUSIC=0\nwipe_install\n",
        encoding="utf-8",
    )
    result = run_bash(script)
    assert result.returncode == 0, result.stderr
    assert not (home / "config").exists()
    assert not (home / "venv").exists()
    assert not (home / "logs").exists()
    assert (music / "a.mp3").exists(), "the music library must survive --wipe"


def test_wipe_declined_deletes_nothing(tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "settings.yaml").write_text("x: 1\n", encoding="utf-8")

    script = tmp_path / "wipe.sh"
    script.write_text(
        "step() { :; }; ok() { :; }; info() { :; }; confirm() { return 1; }\n"
        f"PB_HOME='{posix(home)}'\n"
        + extract("wipe_install")
        + "\nWIPE=1; WIPE_MUSIC=0\nwipe_install\necho \"WIPE=$WIPE\"\n",
        encoding="utf-8",
    )
    result = run_bash(script)
    assert result.returncode == 0, result.stderr
    assert (home / "config" / "settings.yaml").exists()
    assert "WIPE=0" in result.stdout, "a declined wipe must not leave WIPE=1 behind"
