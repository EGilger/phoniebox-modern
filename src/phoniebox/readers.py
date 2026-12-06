"""RFID readers: RC522 over SPI, USB HID keyboard-style, and a fake reader.

All readers implement the same tiny interface, which is all the daemon
needs:

    poll() -> Optional[str]        UID that just appeared, or None
    wait_present(timeout) -> Optional[str]
    present() -> Optional[str]     UID currently on the reader, or None
    status() -> dict               for the diagnostics page

Two design notes that matter on a real jukebox:

* **Presence, not edges.** The daemon polls :meth:`present` about every
  50 ms. A card is "present" if it has been read in the last few polls; it is
  "removed" after a short absence. This makes hold-mode ("only play while the
  card is on the reader") reliable even if a single SPI read fails.
* **FeliCa is not supported.** The RC522 is an ISO 14443A reader. FeliCa
  (ISO 18092, e.g. Japanese Suica/ICOCA, some HK Octopus cards) and ISO 14443B
  cards are not read at all. This is documented in the README and shown on the
  diagnostics page, because it is a common and confusing failure.

The RC522 driver talks to the chip over ``spidev`` and uses ``lgpio`` or
``gpiozero`` for the RST/IRQ lines - both work on kernel 6.x, unlike the
deprecated ``RPi.GPIO``. If neither GPIO library is importable (for example on
a PC, or in a venv that cannot see the system ``python3-lgpio`` package), the
driver falls back to *soft reset* (RST tied high on the board) and works
without any GPIO library at all.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# MFRC522 register map (only what we need)
# ---------------------------------------------------------------------------
REG_COMMAND = 0x01
REG_COM_IEN = 0x02
REG_COM_IRQ = 0x04
REG_ERROR = 0x06
REG_FIFO_DATA = 0x09
REG_FIFO_LEVEL = 0x0A
REG_CONTROL = 0x0C
REG_BIT_FRAMING = 0x0D
REG_COLL = 0x0E
REG_MODE = 0x11
REG_TX_CONTROL = 0x14
REG_TX_ASK = 0x15
REG_RX_SEL = 0x17
REG_RX_THRESHOLD = 0x18
REG_TIMER = 0x1A
REG_TIMER_RELOAD = 0x1B
REG_TX_CRC = 0x21
REG_T_MODE = 0x2A
REG_T_PRESCALER = 0x2B
REG_T_RELOAD = 0x2C
REG_T_COUNTER_VALUE = 0x2E
REG_VERSION = 0x37
REG_RF_CFG = 0x26
REG_CRC_RESULT_H = 0x21

PCD_IDLE = 0x00
PCD_TRANSCEIVE = 0x0C
PCD_SOFTRESET = 0x0F

PICC_REQIDL = 0x26
PICC_ANTICOLL = 0x93

#: VersionReg values seen on genuine MFRC522 boards (0x92) and clones (0x91/0x88).
KNOWN_VERSION_REGS = {0x91: "MFRC522 clone (0x91)", 0x92: "MFRC522 (0x92)", 0x88: "MFRC522 clone (0x88)"}


class ReaderError(RuntimeError):
    """The reader cannot be opened. The message is shown on the diagnostics page."""


# ---------------------------------------------------------------------------
# GPIO helper: lgpio -> gpiozero -> none
# ---------------------------------------------------------------------------
class _GpioLine:
    """One output line (RST), with soft-reset fallback when no GPIO library exists."""

    def __init__(self, pin: Optional[int]):
        self.pin = pin
        self.backend = "none"
        self._handle = None
        self._device = None
        if pin is None:
            return
        try:  # preferred: lgpio directly (Raspberry Pi OS ships python3-lgpio)
            import lgpio  # type: ignore

            self._handle = lgpio.gpiochip_open(0)
            lgpio.gpio_claim_output(self._handle, pin, 1)
            self.backend = "lgpio"
            return
        except Exception as exc:  # noqa: BLE001 - any failure means "try the next backend"
            logger.debug("lgpio unavailable for RST pin: %s", exc)
        try:  # fallback: gpiozero (works with any pin factory, incl. lgpio shim)
            from gpiozero import DigitalOutputDevice  # type: ignore

            self._device = DigitalOutputDevice(pin, initial_value=True)
            self.backend = "gpiozero"
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "No usable GPIO library for the RC522 RST pin (%s). The board's RST line must be "
                "tied to 3V3, otherwise the reader will not answer. Install python3-lgpio or "
                "python3-gpiozero and re-run the installer.", exc,
            )

    @property
    def available(self) -> bool:
        return self.backend != "none"

    def set(self, value: int) -> None:
        if self._handle is not None:
            import lgpio  # type: ignore

            lgpio.gpio_write(self._handle, self.pin, 1 if value else 0)
        elif self._device is not None:
            self._device.value = 1 if value else 0

    def close(self) -> None:
        try:
            if self._handle is not None:
                import lgpio  # type: ignore

                lgpio.gpiochip_close(self._handle)
                self._handle = None
            if self._device is not None:
                self._device.close()
                self._device = None
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# RC522 over SPI
# ---------------------------------------------------------------------------
class Rc522Reader:
    """MFRC522 (RC522) reader on SPI0, CS0 or CS1.

    Wiring used by the installer and documented in the README::

        RC522    Raspberry Pi 4        Physical pin   BCM
        SDA/CS   SPI0 CE0              24             8
        SCK      SPI0 SCLK             23             11
        MOSI     SPI0 MOSI             19             10
        MISO     SPI0 MISO             21             9
        3.3V     3V3                   1 or 17        -
        GND      GND                   6, 9, 14, 20, 25
        RST      RST (GPIO25)          22             25   (or tie to 3V3)
        IRQ      not used              18             24   (optional, polled by default)
    """

    name = "RC522 (SPI)"

    def __init__(
        self,
        *,
        spi_bus: int = 0,
        spi_device: int = 0,
        pin_rst: Optional[int] = 25,
        antenna_gain: int = 4,
        poll_interval: float = 0.05,
        absent_after: float = 0.6,
        clock=time.monotonic,
        spidev_path: Optional[str] = None,
        gpio=None,
    ):
        self.spi_bus = spi_bus
        self.spi_device = spi_device
        self.pin_rst = pin_rst
        self.antenna_gain = antenna_gain
        self.poll_interval = poll_interval
        self.absent_after = absent_after
        self._clock = clock
        self._spidev_path = spidev_path
        self._spi = None
        self._gpio = gpio
        self.version_reg: Optional[int] = None
        self.last_error: Optional[str] = None
        self._present_uid: Optional[str] = None
        self._last_seen_at: float = 0.0
        self._reported: Optional[str] = None
        #: Why the last frame did not come back ("no answer: timeout", ...).
        self.last_frame_error: Optional[str] = None
        self._last_frame_error_logged: Optional[str] = None
        #: How many times a card has answered since the reader opened.
        self.scans_seen = 0

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        if self._gpio is None:
            self._gpio = _GpioLine(self.pin_rst)
        path = self._spidev_path or f"/dev/spidev{self.spi_bus}.{self.spi_device}"
        try:
            import spidev  # type: ignore

            spi = spidev.SpiDev()
            spi.open(self.spi_bus, self.spi_device)
            spi.max_speed_hz = 1_000_000
            spi.mode = 0
            self._spi = spi
        except FileNotFoundError as exc:
            raise ReaderError(
                f"{path} does not exist. Enable SPI (dtparam=spi=on in "
                "/boot/firmware/config.txt) and reboot."
            ) from exc
        except ImportError as exc:
            raise ReaderError("the 'spidev' Python package is missing from the virtualenv") from exc
        except Exception as exc:  # noqa: BLE001
            raise ReaderError(f"cannot open {path}: {exc}") from exc

        self._hard_reset()
        self._init_chip()
        version = self._read(REG_VERSION)
        self.version_reg = version
        if version not in KNOWN_VERSION_REGS:
            self.last_error = (
                f"VersionReg 0x{version:02X} is not a known MFRC522 value (0x91/0x92). "
                "Check wiring, 3.3 V power and that the SPI device is enabled."
            )
            logger.warning(self.last_error)
        else:
            logger.info("RC522 detected: %s", KNOWN_VERSION_REGS[version])

    def close(self) -> None:
        try:
            if self._spi is not None:
                self._spi.close()
        finally:
            self._spi = None
            if self._gpio is not None:
                self._gpio.close()
                self._gpio = None

    # -- low level ---------------------------------------------------------
    def _write(self, register: int, value: int) -> None:
        self._spi.xfer2([(register << 1) & 0x7E, value & 0xFF])

    def _read(self, register: int) -> int:
        return self._spi.xfer2([((register << 1) & 0x7E) | 0x80, 0])[1]

    def _set_bits(self, register: int, mask: int) -> None:
        self._write(register, self._read(register) | mask)

    def _clear_bits(self, register: int, mask: int) -> None:
        self._write(register, self._read(register) & (~mask & 0xFF))

    def _hard_reset(self) -> None:
        if self._gpio is not None and self._gpio.available:
            self._gpio.set(1)
            time.sleep(0.01)
            self._gpio.set(0)
            time.sleep(0.01)
            self._gpio.set(1)
            time.sleep(0.05)

    def _soft_reset(self) -> None:
        self._write(REG_COMMAND, PCD_SOFTRESET)
        for _ in range(50):
            time.sleep(0.002)
            if self._read(REG_COMMAND) & 0x10 == 0:
                return
        raise ReaderError("MFRC522 did not come out of soft reset - check 3.3 V and SPI wiring")

    def _init_chip(self) -> None:
        self._soft_reset()
        self._write(REG_T_MODE, 0x8D)          # timer auto-start, stop at end of frame
        self._write(REG_T_PRESCALER, 0x3E)
        self._write(REG_T_RELOAD, 30)
        self._write(REG_TX_ASK, 0x40)
        self._write(REG_MODE, 0x3D)            # CRC preset 0x6363
        self._set_gain(self.antenna_gain)      # RF receiver gain, as configured
        self._antenna_on()

    def _antenna_on(self) -> None:
        if not self._read(REG_TX_CONTROL) & 0x03:
            self._set_bits(REG_TX_CONTROL, 0x03)

    def antenna_off(self) -> None:
        self._clear_bits(REG_TX_CONTROL, 0x03)

    def _antenna_is_on(self) -> bool:
        if self._spi is None:
            return False
        try:
            return bool(self._read(REG_TX_CONTROL) & 0x03)
        except Exception:  # noqa: BLE001 - status must never raise
            return False

    def _set_gain(self, gain: int) -> None:
        gain = max(0, min(7, int(gain)))
        self._write(REG_RF_CFG, (self._read(REG_RF_CFG) & 0x8F) | (gain << 4))

    def _transceive(self, data: list[int], wait_irq: int = 0x30) -> tuple[int, list[int]]:
        """Send a frame and collect the answer.

        The order is the one the MFRC522 datasheet prescribes (section 10.3,
        "MFRC522 as PCD"); getting it wrong is why a chip that answers the
        version register can still never see a card:

        * StartSend (BitFramingReg 0x80) must be set *before* the TTransceive
          command, not after. Set afterwards, the transceiver runs with the
          bit already back at 0 and the command is over before it started.
        * CommandReg = Idle, the frame into the FIFO, then TTransceive.
        * The 32-bit timer is started with TModeReg (TaAuto) and stopped with
          TModeReg (TaAutoRestart cleared) - that is what ends the receive,
          because ComIrq has no timer interrupt bit.
        """
        self._write(REG_COM_IEN, wait_irq | 0x01)
        self._write(REG_COM_IRQ, 0x7F)              # clear all interrupt flags
        self._set_bits(REG_FIFO_LEVEL, 0x80)        # FlushBuffer
        self._write(REG_COMMAND, PCD_IDLE)
        for byte in data:
            self._write(REG_FIFO_DATA, byte)
        self._write(REG_COMMAND, PCD_TRANSCEIVE)
        self._set_bits(REG_BIT_FRAMING, 0x80)       # StartSend: start the transmission
        # Start the timer: 3390 * 2 * (1/13.56 MHz) ~= 0.5 ms per tick, 30 ticks
        # ~= 15 ms per frame. A card answers within 5 ms.
        self._write(REG_T_MODE, 0x80 | (self._read(REG_T_MODE) & 0x7F))
        deadline = time.monotonic() + 0.2
        irq = 0
        timed_out = False
        while time.monotonic() < deadline:
            irq = self._read(REG_COM_IRQ)
            if irq & 0x01:                          # TimerIRq: the frame is over
                timed_out = True
                break
            if irq & wait_irq:                      # RxIRq + IdleIRq
                break
        self._clear_bits(REG_BIT_FRAMING, 0x80)     # StartSend back to 0
        self._write(REG_T_MODE, self._read(REG_T_MODE) & 0x7F)   # stop the timer

        if not (irq & wait_irq):
            self._note_frame("no answer", "timeout" if timed_out else "no interrupt")
            return 0, []
        error = self._read(REG_ERROR)
        if error & 0x1B:                            # BufferOvfl, ParityErr, ProtocolErr
            self._note_frame("frame error", f"ErrorReg 0x{error:02X}")
            return 0, []
        length = self._read(REG_FIFO_LEVEL) & 0x7F
        return length, [self._read(REG_FIFO_DATA) for _ in range(length)]

    def _note_frame(self, what: str, detail: str) -> None:
        """Remember (and log at debug level) why a frame did not come back."""
        self.last_frame_error = f"{what}: {detail}"
        if self.last_frame_error != self._last_frame_error_logged:
            self._last_frame_error_logged = self.last_frame_error
            logger.debug("RC522 %s", self.last_frame_error)

    # -- card detection ----------------------------------------------------
    def _request(self) -> bool:
        """REQA (short frame, 7 bits). The antenna is left alone here: it is
        switched on once in _init_chip, and toggling TX1/TX2 per poll only adds
        a chance for the field to be off at the moment the frame goes out."""
        self._write(REG_BIT_FRAMING, 0x07)          # short frame: 7 bits
        length, _ = self._transceive([PICC_REQIDL])
        self._write(REG_BIT_FRAMING, 0x00)          # back to a normal frame
        return length == 2

    def _anticoll(self) -> Optional[list[int]]:
        """Full ISO 14443A anticollision - returns 4, 7 or 10 byte UIDs.

        Cascade level 1 answers ``[CT, uid0..uid2, BCC]`` where CT=0x88 means
        "the UID continues in the next cascade level". Level 2 then answers
        ``[uid3..uid6, BCC]``. The BCC is the XOR of the four bytes before it.
        """
        self._write(REG_COLL, 0x00)
        self._set_bits(REG_COLL, 0x80)
        length, data = self._transceive([PICC_ANTICOLL, 0x20], wait_irq=0x30)
        self._clear_bits(REG_COLL, 0x80)
        if length != 5:
            self._note_frame("anticollision", f"{length} bytes instead of 5")
            return None
        if data[0] ^ data[1] ^ data[2] ^ data[3] != data[4]:
            return None
        uid = data[:4]
        if uid[0] != 0x88:  # 4-byte UID: done
            return uid
        # Cascade tag: the first three real UID bytes are already known.
        self._write(REG_COLL, 0x00)
        self._set_bits(REG_COLL, 0x80)
        length, data = self._transceive([0x95, 0x20], wait_irq=0x30)
        self._clear_bits(REG_COLL, 0x80)
        if length != 5:
            return None
        if data[0] ^ data[1] ^ data[2] ^ data[3] != data[4]:
            return None
        return uid[1:4] + data[:4]

    def read_uid(self) -> Optional[str]:
        """One read attempt. Returns a normalised UID string or None."""
        try:
            if not self._request():
                return None
            uid = self._anticoll()
            if uid is None:
                return None
            self.scans_seen += 1
            self.last_frame_error = None
            return "".join(f"{byte:02X}" for byte in uid)
        except ReaderError:
            raise
        except Exception as exc:  # noqa: BLE001 - a bad SPI read must not kill the daemon
            self.last_error = f"SPI read failed: {exc}"
            logger.debug(self.last_error)
            return None

    # -- reader interface --------------------------------------------------
    def poll(self) -> Optional[str]:
        """Return the UID once when a card appears, None while it stays or is absent."""
        uid = self.read_uid()
        now = self._clock()
        if uid is not None:
            self._present_uid = uid
            self._last_seen_at = now
            if self._reported != uid:
                self._reported = uid
                return uid
            return None
        if self._present_uid is not None and (now - self._last_seen_at) > self.absent_after:
            self._present_uid = None
            self._reported = None
        return None

    def present(self) -> Optional[str]:
        return self._present_uid

    def status(self) -> dict:
        ok = self.version_reg in KNOWN_VERSION_REGS
        return {
            "type": "rc522",
            "name": self.name,
            "ok": ok,
            "version_reg": None if self.version_reg is None else f"0x{self.version_reg:02X}",
            "version_text": KNOWN_VERSION_REGS.get(self.version_reg or -1, "unknown"),
            "spi": f"/dev/spidev{self.spi_bus}.{self.spi_device}",
            "pin_rst": self.pin_rst,
            "gpio_backend": getattr(self._gpio, "backend", "none"),
            "last_error": self.last_error,
            "last_frame_error": self.last_frame_error,
            "scans_seen": self.scans_seen,
            "antenna_on": self._antenna_is_on(),
            "frequencies": "13.56 MHz ISO 14443A only - MIFARE Classic/Ultralight, NTAG. "
                           "FeliCa (Suica) and ISO 14443B are NOT supported.",
        }


# ---------------------------------------------------------------------------
# USB HID reader (keyboard emulation)
# ---------------------------------------------------------------------------
class UsbHidReader:
    """USB reader that types the card ID and presses Enter.

    Reads ``/dev/input/event*`` via ``evdev``. Accepts the raw keystrokes and
    turns them into a UID with :func:`normalise_uid`. Readers of this kind are
    typically configured by their own companion app to send hex or decimal.
    """

    name = "USB HID reader"

    def __init__(self, device_path: str = "", uid_regex: str = r"^[0-9A-Fa-f]{6,}$",
                 poll_interval: float = 0.05, absent_after: float = 1.0, clock=time.monotonic):
        self.device_path = device_path
        self.uid_regex = re.compile(uid_regex)
        self.poll_interval = poll_interval
        self.absent_after = absent_after
        self._clock = clock
        self._device = None
        self._buffer = ""
        self._present_uid: Optional[str] = None
        self._last_seen_at = 0.0
        self._reported: Optional[str] = None
        self.last_error: Optional[str] = None

    def _candidates(self) -> list[str]:
        import evdev  # type: ignore

        if self.device_path:
            return [self.device_path]
        found = []
        for path in evdev.list_devices():
            try:
                device = evdev.InputDevice(path)
            except Exception:  # noqa: BLE001
                continue
            if evdev.ecodes.EV_KEY in device.capabilities(absinfo=False):
                found.append(path)
            device.close()
        return found

    def open(self) -> None:
        try:
            import evdev  # type: ignore
        except ImportError as exc:
            raise ReaderError("the 'evdev' Python package is missing from the virtualenv") from exc
        for path in self._candidates():
            try:
                self._device = evdev.InputDevice(path)
                self.device_path = path
                logger.info("USB reader listening on %s", path)
                return
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{path}: {exc}"
        raise ReaderError(
            "no readable USB HID input device found. Add your user to the 'input' group "
            "(sudo usermod -aG input $USER) and log in again, or set reader.usb_device."
        )

    def close(self) -> None:
        if self._device is not None:
            try:
                self._device.close()
            except Exception:  # noqa: BLE001
                pass
            self._device = None

    def _read_keys(self) -> None:
        import evdev  # type: ignore
        from evdev import ecodes  # type: ignore

        try:
            for event in self._device.read():
                if event.type != ecodes.EV_KEY or event.value != 1:
                    continue
                key = ecodes.KEY[event.code] if hasattr(ecodes, "KEY") else ""
                if isinstance(key, list):
                    key = key[0]
                if key == "KEY_ENTER":
                    self._finish()
                elif key.startswith("KEY_"):
                    char = _key_to_char(key)
                    if char:
                        self._buffer += char
        except BlockingIOError:
            return
        except OSError as exc:
            self.last_error = f"USB reader disconnected: {exc}"
            self.close()

    def _finish(self) -> None:
        value = self._buffer.strip()
        self._buffer = ""
        if value and self.uid_regex.match(value):
            uid = re.sub(r"[\s:_-]", "", value).upper()
            self._present_uid = uid
            self._last_seen_at = self._clock()

    def poll(self) -> Optional[str]:
        if self._device is None:
            return None
        self._read_keys()
        now = self._clock()
        if self._present_uid is not None:
            if (now - self._last_seen_at) > self.absent_after:
                self._present_uid = None
                self._reported = None
                return None
            if self._reported != self._present_uid:
                self._reported = self._present_uid
                return self._present_uid
        return None

    def present(self) -> Optional[str]:
        return self._present_uid

    def status(self) -> dict:
        return {
            "type": "usb",
            "name": self.name,
            "ok": self._device is not None,
            "device": self.device_path,
            "last_error": self.last_error,
        }


def _key_to_char(key: str) -> Optional[str]:
    """Map evdev key names to the characters a numeric RFID reader types."""
    if len(key) == 5 and key.startswith("KEY_"):
        tail = key[4:]
        if len(tail) == 1 and tail.isalnum():
            return tail
    mapping = {"KEY_MINUS": "-", "KEY_SPACE": " "}
    return mapping.get(key)


# ---------------------------------------------------------------------------
# Fake reader (test mode / no hardware)
# ---------------------------------------------------------------------------
class FakeReader:
    """A reader with no hardware: cards are "swiped" through the API."""

    name = "Test mode (no hardware)"

    def __init__(self):
        self._queue: list[str] = []
        self._present: Optional[str] = None

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def swipe(self, uid: str) -> None:
        """Simulate a card being placed and kept on the reader."""
        self._present = uid
        self._queue.append(uid)

    def remove(self) -> None:
        self._present = None

    def poll(self) -> Optional[str]:
        return self._queue.pop(0) if self._queue else None

    def present(self) -> Optional[str]:
        return self._present

    def status(self) -> dict:
        return {
            "type": "fake",
            "name": self.name,
            "ok": True,
            "note": "Test mode: cards are simulated through the Test page.",
        }


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def create_reader(settings: dict):
    """Build the reader described by the ``reader`` settings section."""
    kind = settings.get("type", "rc522")
    if kind == "rc522":
        return Rc522Reader(
            spi_bus=int(settings.get("spi_bus", 0)),
            spi_device=int(settings.get("spi_device", 0)),
            pin_rst=settings.get("pin_rst", 25),
            antenna_gain=int(settings.get("antenna_gain", 4)),
            poll_interval=float(settings.get("poll_interval", 0.05)),
        )
    if kind == "usb":
        return UsbHidReader(
            device_path=settings.get("usb_device", "") or "",
            uid_regex=settings.get("usb_regex", r"^[0-9A-Fa-f]{6,}$"),
            poll_interval=float(settings.get("poll_interval", 0.05)),
        )
    if kind == "fake":
        return FakeReader()
    raise ReaderError(f"unknown reader type {kind!r}")


def detect_spi() -> dict:
    """Report whether SPI is enabled and which devices exist (diagnostics page)."""
    import glob
    import os

    devices = sorted(glob.glob("/dev/spidev*"))
    config = "/boot/firmware/config.txt"
    if not os.path.exists(config):
        config = "/boot/config.txt"
    enabled = False
    if os.path.exists(config):
        try:
            for line in Path(config).read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.split("#", 1)[0].strip()
                if stripped in ("dtparam=spi=on", "dtparam=spi=true"):
                    enabled = True
        except OSError:
            pass
    return {"config_file": config, "enabled_in_config": enabled, "devices": devices}
