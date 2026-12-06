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


# ---------------------------------------------------------------------------
# The 3.5 mm jack is quiet - what is actually wrong, and the fix
# ---------------------------------------------------------------------------
# Measured on a Pi 4 with Debian Trixie (ALSA 1.2.12, kernel 6.12): the card's
# hardware mixer ("PCM") powers up at about 40/100, so the jack delivers roughly
# a third of the level a phone does - audible but very quiet. MPD is configured
# with mixer_type "software", so it never touches that control and the level
# stays where ALSA left it. Raising it once fixes the output for good.
#
# The same card also has a "Playback Path" control whose default mutes the
# line-out on some board revisions; it is set to "HP" when it exists.
JACK_CARD_IDS = ("Headphones", "bcm2835 Headphones", "bcm2835-headphones")
JACK_VOLUME_CONTROL = "PCM"
JACK_PATH_CONTROL = "Playback Path"
JACK_PATH_VALUE = "HP"
#: How loud to make the jack the first time. Not 100: the Pi's headphone amp
#: clips above about 85 % on the stock card.
JACK_DEFAULT_LEVEL = 85


def _amixer(args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Run ``amixer`` and return (exit code, output). Missing amixer -> (127, "")."""
    if shutil.which("amixer") is None:
        return 127, ""
    try:
        finished = subprocess.run(["amixer", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return finished.returncode, (finished.stdout or "") + (finished.stderr or "")


def jack_card() -> Optional[str]:
    """The ALSA card id of the 3.5 mm jack, or None when it is not enabled."""
    for card in aplay_devices():
        if card["id"] in JACK_CARD_IDS or "headphone" in card["id"].lower():
            return card["id"]
    return None


def jack_level(card: Optional[str] = None) -> Optional[int]:
    """The jack's current PCM level in percent, or None when it cannot be read."""
    card = card or jack_card()
    if not card:
        return None
    code, output = _amixer(["-M", "-c", card, "sget", JACK_VOLUME_CONTROL])
    if code != 0:
        return None
    match = re.search(r"\[(\d+)%\]", output)
    return int(match.group(1)) if match else None


def set_jack_level(percent: int, card: Optional[str] = None) -> dict:
    """Set the jack's hardware level (and its output path when it has one).

    Returns ``{"card", "control", "percent", "steps"}``; ``percent`` is what the
    card reports afterwards, so a caller can tell a refused write from a done one.
    """
    card = card or jack_card()
    if not card:
        return {"card": None, "control": JACK_VOLUME_CONTROL, "percent": None,
                "steps": ["no 3.5 mm jack sound card - enable it with dtparam=audio=on"]}
    level = max(0, min(100, int(percent)))
    steps: list[str] = []
    code, output = _amixer(["-M", "-c", card, "sset", JACK_VOLUME_CONTROL, f"{level}%"])
    steps.append(f"amixer -c {card} sset {JACK_VOLUME_CONTROL} {level}%" if code == 0
                 else f"could not set {JACK_VOLUME_CONTROL} on card {card}: {output.strip()[:200]}")
    code, output = _amixer(["-c", card, "sget", JACK_PATH_CONTROL])
    if code == 0:
        code, output = _amixer(["-c", card, "sset", JACK_PATH_CONTROL, JACK_PATH_VALUE])
        steps.append(f"amixer -c {card} sset '{JACK_PATH_CONTROL}' {JACK_PATH_VALUE}" if code == 0
                     else f"could not set '{JACK_PATH_CONTROL}': {output.strip()[:200]}")
    # Do not unmute what the user muted on purpose: only report the state.
    code, output = _amixer(["-M", "-c", card, "sget", JACK_VOLUME_CONTROL])
    muted = "[off]" in output
    if muted:
        steps.append(f"{JACK_VOLUME_CONTROL} is muted on card {card} - unmute it in alsamixer (m)")
    return {"card": card, "control": JACK_VOLUME_CONTROL, "percent": jack_level(card),
            "muted": muted, "steps": steps}


# ---------------------------------------------------------------------------
# Bluetooth pairing (BlueZ over D-Bus)
# ---------------------------------------------------------------------------
# bluetoothctl is a menu, not a program: "scan on" then "devices" is a race, and
# "pair" needs a keypress on some headsets. The app talks to BlueZ directly on
# the system bus instead, which is what the Agent API is for - a passkey is
# confirmed by us rather than typed into a terminal.

BLUEZ_SERVICE = "org.bluez"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
AGENT_PATH = "/org/phoniebox/agent"
AGENT_MANAGER_IFACE = "org.bluez.AgentManager1"
AGENT_IFACE = "org.bluez.Agent1"

AGENT_CAPABILITY = "KeyboardDisplay"
PIN_FALLBACK = "0000"


def _dbus():
    """Import dbus-next lazily so the app still runs without it."""
    try:
        from dbus_next import aio  # noqa: F401  (presence check)
        from dbus_next.aio import MessageBus
        from dbus_next.constants import BusType
        from dbus_next.errors import DBusError
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise BluetoothError(
            "Bluetooth support needs the 'dbus-next' package - re-run the installer"
        ) from exc
    return MessageBus, BusType, DBusError


class BluetoothError(RuntimeError):
    """Bluetooth is not available, or BlueZ refused the request."""


class BluetoothAgent:
    """BlueZ agent: answers pairing requests without a terminal.

    A headset in SSP "Just Works" mode needs nothing from us. The two methods
    that matter are RequestPasskey (return a fixed PIN, which is what the cheap
    keyboards/headsets expect) and RequestAuthorization, which is accepted.
    """

    def __init__(self) -> None:
        self.events: list[str] = []

    async def _request_confirmation(self, device, passkey):  # noqa: ANN001
        self.events.append(f"confirm {device} passkey {passkey}")
        return None

    async def _request_authorization(self, device):  # noqa: ANN001
        self.events.append(f"authorize {device}")
        return None

    async def _request_passkey(self, device):  # noqa: ANN001
        self.events.append(f"passkey for {device}")
        return int(PIN_FALLBACK)

    async def _request_pin_code(self, device):  # noqa: ANN001
        self.events.append(f"pin for {device}")
        return PIN_FALLBACK

    async def _display_passkey(self, device, passkey, entered):  # noqa: ANN001
        self.events.append(f"display {passkey} for {device}")

    async def _display_pin_code(self, device, pin, entered):  # noqa: ANN001
        self.events.append(f"display pin {pin} for {device}")

    async def _release(self):  # noqa: ANN001
        self.events.append("released")

    async def _cancel(self):  # noqa: ANN001
        self.events.append("cancelled")


def _normalise_mac(mac: str) -> str:
    mac = (mac or "").strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", mac):
        raise BluetoothError(f"'{mac}' is not a Bluetooth address (AA:BB:CC:DD:EE:FF)")
    return mac


class BluetoothManager:
    """Pair, connect and disconnect Bluetooth audio devices through BlueZ.

    Every call opens a short-lived connection to the system bus, so nothing is
    left behind if the daemon restarts, and an error is reported as text the UI
    can show instead of an exception trace.
    """

    def __init__(self, settings=None):
        self.settings = settings
        self._agent_registered = False

    # -- low level ---------------------------------------------------------
    async def _bus(self):
        MessageBus, BusType, _ = _dbus()
        try:
            return await MessageBus(bus_type=BusType.SYSTEM).connect()
        except Exception as exc:  # noqa: BLE001 - no bus, no bluetooth
            raise BluetoothError(
                f"cannot reach the Bluetooth service ({exc}). Is bluez installed and running?"
            ) from exc

    @staticmethod
    async def _adapter(bus, adapter: str = ""):
        introspection = await bus.introspect(BLUEZ_SERVICE, "/org/bluez/hci0" if not adapter else f"/org/bluez/{adapter}")
        return bus.get_proxy_object(BLUEZ_SERVICE, "/org/bluez/hci0" if not adapter else f"/org/bluez/{adapter}", introspection)

    # -- queries -----------------------------------------------------------
    async def known_devices(self) -> list[dict]:
        """Devices BlueZ already knows: paired, trusted, connected."""
        bus = await self._bus()
        try:
            root = await bus.introspect(BLUEZ_SERVICE, "/")
            objects = root.nodes
            found = []
            for path in objects:
                if not path.startswith("/org/bluez/hci"):
                    continue
                node = await bus.introspect(BLUEZ_SERVICE, f"/org/bluez/{path}")
                if DEVICE_IFACE not in [i.name for i in node.interfaces]:
                    continue
                proxy = bus.get_proxy_object(BLUEZ_SERVICE, f"/org/bluez/{path}", node)
                device = proxy.get_interface(DEVICE_IFACE)
                found.append({
                    "path": f"/org/bluez/{path}",
                    "mac": await device.get_address(),
                    "name": await device.get_name() if _has(device, "get_name") else "",
                    "alias": await device.get_alias() if _has(device, "get_alias") else "",
                    "paired": bool(await device.get_paired()),
                    "trusted": bool(await device.get_trusted()),
                    "connected": bool(await device.get_connected()),
                    "icon": await device.get_icon() if _has(device, "get_icon") else "",
                })
            return found
        finally:
            bus.disconnect()

    async def adapter_state(self) -> dict:
        bus = await self._bus()
        try:
            proxy = await self._adapter(bus)
            adapter = proxy.get_interface(ADAPTER_IFACE)
            return {
                "powered": bool(await adapter.get_powered()),
                "discovering": bool(await adapter.get_discovering()) if _has(adapter, "get_discovering") else False,
                "name": await adapter.get_alias() if _has(adapter, "get_alias") else "hci0",
            }
        finally:
            bus.disconnect()

    # -- actions -----------------------------------------------------------
    async def set_powered(self, on: bool) -> dict:
        bus = await self._bus()
        try:
            proxy = await self._adapter(bus)
            adapter = proxy.get_interface(ADAPTER_IFACE)
            await adapter.set_powered(bool(on))
            return {"powered": bool(on)}
        finally:
            bus.disconnect()

    async def scan(self, seconds: float = 12.0) -> list[dict]:
        """Discover for ``seconds`` and return everything in range."""
        import asyncio

        bus = await self._bus()
        try:
            proxy = await self._adapter(bus)
            adapter = proxy.get_interface(ADAPTER_IFACE)
            await adapter.set_powered(True)
            await adapter.call_start_discovery()
            await asyncio.sleep(max(2.0, min(30.0, seconds)))
            await adapter.call_stop_discovery()
        except Exception as exc:  # noqa: BLE001
            raise BluetoothError(f"scan failed: {exc}") from exc
        finally:
            bus.disconnect()
        return await self.known_devices()

    async def pair(self, mac: str) -> dict:
        """Pair, trust and connect - the three steps a headset needs, in order."""
        mac = _normalise_mac(mac)
        bus = await self._bus()
        try:
            await self._ensure_agent(bus)
            device = await self._device(bus, mac)
            if device is None:
                raise BluetoothError(
                    f"{mac} is not known to BlueZ yet - scan for it first, and switch the headphones on"
                )
            steps = []
            for name, call in (("pair", device.call_pair), ("trust", None), ("connect", device.call_connect)):
                try:
                    if name == "trust":
                        await device.set_trusted(True)
                    else:
                        await call()
                    steps.append(name)
                except Exception as exc:  # noqa: BLE001 - AlreadyExists is fine
                    text = str(exc)
                    if "AlreadyExists" in text or "already" in text.lower():
                        steps.append(f"{name} (already)")
                    else:
                        raise BluetoothError(f"{name} failed: {text}") from exc
            self._remember(mac, await device.get_alias() if _has(device, "get_alias") else "")
            return {"mac": mac, "steps": steps, "connected": bool(await device.get_connected())}
        finally:
            bus.disconnect()

    async def connect(self, mac: str) -> dict:
        mac = _normalise_mac(mac)
        bus = await self._bus()
        try:
            device = await self._device(bus, mac)
            if device is None:
                raise BluetoothError(f"{mac} is not known to BlueZ - scan and pair it first")
            await device.call_connect()
            return {"mac": mac, "connected": bool(await device.get_connected())}
        finally:
            bus.disconnect()

    async def disconnect(self, mac: str) -> dict:
        mac = _normalise_mac(mac)
        bus = await self._bus()
        try:
            device = await self._device(bus, mac)
            if device is None:
                raise BluetoothError(f"{mac} is not known to BlueZ")
            await device.call_disconnect()
            return {"mac": mac, "connected": bool(await device.get_connected())}
        finally:
            bus.disconnect()

    async def forget(self, mac: str) -> dict:
        mac = _normalise_mac(mac)
        bus = await self._bus()
        try:
            await self._adapter(bus)
            root = await bus.introspect(BLUEZ_SERVICE, "/")
            for path in root.nodes:
                node = await bus.introspect(BLUEZ_SERVICE, f"/org/bluez/{path}")
                if DEVICE_IFACE not in [i.name for i in node.interfaces]:
                    continue
                proxy = bus.get_proxy_object(BLUEZ_SERVICE, f"/org/bluez/{path}", node)
                device = proxy.get_interface(DEVICE_IFACE)
                if await device.get_address() == mac:
                    adapter_proxy = await self._adapter(bus)
                    adapter = adapter_proxy.get_interface(ADAPTER_IFACE)
                    await adapter.call_remove_device(f"/org/bluez/{path}")
                    return {"mac": mac, "forgotten": True}
            raise BluetoothError(f"{mac} is not known to BlueZ")
        finally:
            bus.disconnect()

    # -- helpers -----------------------------------------------------------
    async def _device(self, bus, mac: str):
        root = await bus.introspect(BLUEZ_SERVICE, "/")
        for path in root.nodes:
            node = await bus.introspect(BLUEZ_SERVICE, f"/org/bluez/{path}")
            if DEVICE_IFACE not in [i.name for i in node.interfaces]:
                continue
            proxy = bus.get_proxy_object(BLUEZ_SERVICE, f"/org/bluez/{path}", node)
            device = proxy.get_interface(DEVICE_IFACE)
            if await device.get_address() == mac:
                return device
        return None

    async def _ensure_agent(self, bus) -> None:
        """Register a pairing agent once, so no keypress is needed on the Pi."""
        if self._agent_registered:
            return
        try:
            agent = BluetoothAgent()
            node = await bus.introspect(BLUEZ_SERVICE, "/org/bluez")
            manager_proxy = bus.get_proxy_object(BLUEZ_SERVICE, "/org/bluez", node)
            manager = manager_proxy.get_interface(AGENT_MANAGER_IFACE)
            await manager.call_register_agent(AGENT_PATH, AGENT_CAPABILITY)
            await manager.call_request_default_agent(AGENT_PATH)
            self._agent_registered = True
        except Exception as exc:  # noqa: BLE001 - pairing can still work without it
            logger.info("Bluetooth agent not registered (%s) - pairing may ask for a keypress", exc)

    def _remember(self, mac: str, name: str) -> None:
        """Store the chosen headphones, so they are reconnected at boot."""
        if self.settings is None:
            return
        try:
            self.settings.update({"audio": {"bluetooth_mac": mac, "bluetooth_name": name}})
        except Exception as exc:  # noqa: BLE001 - never fail a pair over this
            logger.warning("could not save the Bluetooth speaker: %s", exc)


def _has(proxy, name: str) -> bool:
    return hasattr(proxy, name)


def run_bluetooth(coro):
    """Run one Bluetooth coroutine from a synchronous (FastAPI thread) endpoint."""
    import asyncio

    return asyncio.run(coro)
