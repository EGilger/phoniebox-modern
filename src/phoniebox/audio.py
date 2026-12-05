"""Audio output selection and volume cap.

Four outputs are supported, chosen in the web UI under Settings > Audio:

``jack``        the 3.5 mm headphone jack (``dtparam=audio=on``, card "Headphones")
``usb``         a USB speaker or USB sound card (ALSA card name from the UI)
``i2s``         an I2S amplifier, e.g. MAX98357A (device-tree overlay)
``bluetooth``   a Bluetooth speaker (A2DP over BlueZ/bluealsa)

What this module does and does not do
-------------------------------------
It writes *configuration*: the ``audio.output`` setting, the ALSA ``asoundrc``
that maps ``default`` to the chosen device, the ``config.txt`` overlay lines,
and (for Bluetooth) the ``bluetoothctl pair/trust/connect`` commands.

Applying the I2S overlay needs a reboot, so it is only done when
``audio.apply_now`` is true; otherwise the change is queued and the UI says
"reboot to apply". Nothing here is claimed to work on hardware that has not
been tested - see docs/HARDWARE-TEST-CHECKLIST.md for the tests that must be
run on a real Pi.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

OUTPUTS = ("jack", "usb", "i2s", "bluetooth")

ASOUNDRC_TEMPLATE = """# Written by Phoniebox Modern - regenerate through the web UI (Settings > Audio).
# It maps ALSA's 'default' device to the output chosen in the UI, which is what
# MPD and every other player use.
pcm.!default {{
    type {type}
    {extra}
}}
ctl.!default {{
    type hw
    card {card}
}}
"""

I2S_OVERLAYS = {
    "max98357a": {
        "lines": ["dtoverlay=max98357a", "dtoverlay=i2s-mmap"],
        "disable": ["dtparam=audio=on"],
        "pins": {"bclk": 18, "lrclk": 19, "din": 21},
        "note": "Adafruit MAX98357A: Vin 5V, GND, DIN GPIO21 (pin 40), BCLK GPIO18 (pin 12), "
                "LRC GPIO19 (pin 35), speaker on the screw terminal.",
    },
    "hifiberry-dac": {
        "lines": ["dtoverlay=hifiberry-dac"],
        "disable": ["dtparam=audio=on"],
        "pins": {"bclk": 18, "lrclk": 19, "din": 21},
        "note": "Generic I2S DAC (PCM5102, UDA1334, HiFiBerry DAC clones).",
    },
    "googlevoicehat-soundcard": {
        "lines": ["dtoverlay=googlevoicehat-soundcard"],
        "disable": ["dtparam=audio=on"],
        "pins": {"bclk": 18, "lrclk": 19, "din": 21},
        "note": "Alternative overlay that works on many MAX98357A boards.",
    },
}


def boot_config_path() -> Path:
    """``/boot/firmware/config.txt`` on Bookworm and newer, ``/boot/config.txt`` before."""
    firmware = Path("/boot/firmware/config.txt")
    if firmware.exists():
        return firmware
    return Path("/boot/config.txt")


def aplay_devices() -> list[dict]:
    """Parse ``aplay -l`` into a list of cards (diagnostics page + USB picker)."""
    if shutil.which("aplay") is None:
        return []
    try:
        output = subprocess.run(["aplay", "-l"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("aplay -l failed: %s", exc)
        return []
    cards = []
    pattern = re.compile(r"^card (\d+): (\S+) \[([^\]]*)\], device (\d+): ([^\[]*) \[([^\]]*)\]")
    for line in output.splitlines():
        match = pattern.match(line)
        if match:
            cards.append({
                "card": int(match.group(1)),
                "id": match.group(2),
                "name": match.group(3).strip(),
                "device": int(match.group(4)),
                "device_name": match.group(5).strip(),
            })
    return cards


def bluetooth_devices() -> list[dict]:
    """Known Bluetooth devices from ``bluetoothctl devices``."""
    if shutil.which("bluetoothctl") is None:
        return []
    try:
        output = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    devices = []
    for line in output.splitlines():
        match = re.match(r"Device ([0-9A-F:]{17}) (.+)", line.strip())
        if match:
            devices.append({"mac": match.group(1), "name": match.group(2)})
    return devices


class AudioManager:
    def __init__(self, settings, asoundrc: Path = Path.home() / ".asoundrc", config_path: Optional[Path] = None):
        self.settings = settings
        self.asoundrc = Path(asoundrc)
        self.config_path = Path(config_path) if config_path else boot_config_path()

    # -- state -------------------------------------------------------------
    def current(self) -> dict:
        section = self.settings.section("audio")
        return {
            "output": section.get("output", "jack"),
            "device_name": section.get("device_name", ""),
            "bluetooth_mac": section.get("bluetooth_mac", ""),
            "i2s_overlay": section.get("i2s_overlay", "max98357a"),
            "mixer": section.get("mixer", "Software"),
            "available": {
                "alsa_cards": aplay_devices(),
                "bluetooth": bluetooth_devices(),
                "i2s_overlays": sorted(I2S_OVERLAYS),
            },
            "config_file": str(self.config_path),
        }

    # -- applying ----------------------------------------------------------
    def apply(self, output: str, *, device_name: str = "", bluetooth_mac: str = "",
              i2s_overlay: str = "max98357a", apply_now: bool = False) -> dict:
        """Validate + store the choice and write the files needed to honour it."""
        if output not in OUTPUTS:
            raise ValueError(f"output must be one of {', '.join(OUTPUTS)}")
        if output == "i2s" and i2s_overlay not in I2S_OVERLAYS:
            raise ValueError(f"i2s_overlay must be one of {', '.join(sorted(I2S_OVERLAYS))}")
        self.settings.update({
            "audio": {
                "output": output,
                "device_name": device_name,
                "bluetooth_mac": bluetooth_mac,
                "i2s_overlay": i2s_overlay,
                "apply_now": apply_now,
            }
        })
        steps = []
        if output == "jack":
            self._write_asoundrc_for_jack()
            steps.append("ALSA default -> 3.5 mm jack")
        elif output == "usb":
            self._write_asoundrc_for_usb(device_name)
            steps.append(f"ALSA default -> USB device {device_name or '(first USB card)'}")
        elif output == "i2s":
            steps.append(self._write_asoundrc_for_i2s())
            steps.extend(self._write_i2s_overlay(i2s_overlay, apply_now=apply_now))
        elif output == "bluetooth":
            steps.extend(self._connect_bluetooth(bluetooth_mac))
            self._write_asoundrc_for_bluetooth()
        return {"output": output, "steps": steps, "reboot_required": any("reboot" in s for s in steps)}

    def _write(self, text: str) -> None:
        self.asoundrc.write_text(text, encoding="utf-8")

    def _write_asoundrc_for_jack(self) -> None:
        self._write(ASOUNDRC_TEMPLATE.format(type="hw", card=0, extra="card 0"))

    def _write_asoundrc_for_usb(self, device_name: str) -> None:
        cards = [c for c in aplay_devices() if c["id"] != "Headphones"]
        if not cards:
            logger.warning("no USB sound card found; keeping jack as default")
            return self._write_asoundrc_for_jack()
        chosen = next((c for c in cards if device_name and device_name in (c["id"], c["name"])), cards[0])
        self._write(ASOUNDRC_TEMPLATE.format(type="hw", card=chosen["card"], extra=f"card {chosen['card']}"))

    def _write_asoundrc_for_i2s(self) -> str:
        cards = [c for c in aplay_devices() if c["id"] not in ("Headphones", "vc4hdmi")]
        if not cards:
            return "I2S card not present yet - reboot after the overlay is added"
        self._write(ASOUNDRC_TEMPLATE.format(type="hw", card=cards[0]["card"], extra=f"card {cards[0]['card']}"))
        return f"ALSA default -> I2S card {cards[0]['id']}"

    def _write_asoundrc_for_bluetooth(self) -> None:
        self._write(
            "# Bluetooth via bluealsa (A2DP)\n"
            "pcm.!default {\n    type bluealsa\n    device \"\"\n    profile \"a2dp\"\n}\n"
        )

    def _write_i2s_overlay(self, overlay: str, *, apply_now: bool) -> list[str]:
        spec = I2S_OVERLAYS[overlay]
        steps = [spec["note"]]
        if not apply_now:
            steps.append("Overlay not written yet: tick 'apply now' or run the installer with --audio i2s")
            return steps
        if not self.config_path.exists():
            steps.append(f"{self.config_path} not found - not a Raspberry Pi?")
            return steps
        lines = self.config_path.read_text(encoding="utf-8").splitlines()
        changed = False
        for disable in spec["disable"]:
            for index, line in enumerate(lines):
                if line.strip() == disable:
                    lines[index] = f"# disabled by Phoniebox for I2S: {line}"
                    changed = True
        for overlay_line in spec["lines"]:
            if overlay_line not in [l.strip() for l in lines]:
                lines.append(overlay_line)
                changed = True
        if changed:
            self.config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            steps.append(f"{self.config_path} updated - reboot required")
        else:
            steps.append(f"{self.config_path} already correct")
        return steps

    def _connect_bluetooth(self, mac: str) -> list[str]:
        if not mac:
            return ["No Bluetooth speaker selected yet - choose one in Settings > Audio"]
        if shutil.which("bluetoothctl") is None:
            return ["bluetoothctl not installed (sudo apt install bluez)"]
        steps = []
        for command in (["pair", mac], ["trust", mac], ["connect", mac]):
            try:
                subprocess.run(["bluetoothctl", *command], capture_output=True, text=True, timeout=25)
                steps.append(f"bluetoothctl {' '.join(command)}")
            except (OSError, subprocess.SubprocessError) as exc:
                steps.append(f"bluetoothctl {' '.join(command)} failed: {exc}")
        return steps
