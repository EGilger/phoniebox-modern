"""Reader tests: UID framing, presence/absence semantics, and the RC522
protocol against a fake SPI device.

The RC522 tests speak to :class:`FakeSpi`, which answers the handful of
register reads/writes the driver makes. That proves the driver's own logic
(anticollision frames, BCC check, 7-byte UIDs, presence timing) but it does
**not** prove that a real chip answers - that is what the hardware checklist
in docs/HARDWARE-TEST-CHECKLIST.md is for.
"""

from __future__ import annotations

import pytest

from phoniebox.readers import (
    KNOWN_VERSION_REGS,
    FakeReader,
    Rc522Reader,
    ReaderError,
    _key_to_char,
    detect_spi,
)


# ---------------------------------------------------------------------------
# Fake reader
# ---------------------------------------------------------------------------
def test_fake_reader_reports_a_swipe_once():
    reader = FakeReader()
    reader.swipe("A1B2C3D4")
    assert reader.poll() == "A1B2C3D4"
    assert reader.poll() is None
    assert reader.present() == "A1B2C3D4"
    reader.remove()
    assert reader.present() is None


# ---------------------------------------------------------------------------
# USB HID helpers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("key,char", [("KEY_A", "A"), ("KEY_5", "5"), ("KEY_MINUS", "-"),
                                      ("KEY_LEFTSHIFT", None)])
def test_key_mapping(key, char):
    assert _key_to_char(key) == char


# ---------------------------------------------------------------------------
# RC522 driver against a fake SPI bus
# ---------------------------------------------------------------------------
class FakeSpi:
    """Minimal MFRC522 register file, enough for request + anticollision."""

    def __init__(self, uid=(0xA1, 0xB2, 0xC3, 0xD4), double_uid=False, version=0x92):
        self.registers = {0x37: version}
        self.uid = list(uid)
        self.double_uid = double_uid
        self.fifo: list[int] = []
        self.writes: list[tuple[int, int]] = []
        self.transceives: list[list[int]] = []

    def _reg(self, address: int) -> int:
        return (address >> 1) & 0x3F

    def xfer2(self, data):
        reg = self._reg(data[0])
        if data[0] & 0x80:  # read
            if reg == 0x0A:  # FIFO level
                return [data[0], len(self.fifo)]
            if reg == 0x09:  # FIFO data
                return [data[0], self.fifo.pop(0) if self.fifo else 0]
            return [data[0], self.registers.get(reg, 0)]
        # write
        self.writes.append((reg, data[1]))
        if reg == 0x09:  # FIFO data
            self.fifo.append(data[1])
        elif reg == 0x0A and data[1] & 0x80:  # FlushBuffer
            self.fifo = []
        elif reg == 0x01 and data[1] == 0x0C:  # PCD_TRANSCEIVE
            self._transceive()
        elif reg == 0x0A:  # FIFO level write: bits 0-6 = number of bytes to send
            pass
        else:
            self.registers[reg] = data[1]
        return [data[0], data[1]]

    def _transceive(self) -> None:
        frame = list(self.fifo)
        self.fifo = []
        self.transceives.append(frame)
        if frame and frame[0] == 0x26:  # REQA
            self.fifo = [0x04, 0x00]
        elif frame[:2] == [0x93, 0x20]:  # anticollision cascade 1
            uid = self.uid
            if self.double_uid:  # cascade tag, then the first three real UID bytes
                self.fifo = [0x88, uid[0], uid[1], uid[2],
                             0x88 ^ uid[0] ^ uid[1] ^ uid[2]]
            else:
                self.fifo = [uid[0], uid[1], uid[2], uid[3],
                             uid[0] ^ uid[1] ^ uid[2] ^ uid[3]]
        elif frame[:2] == [0x95, 0x20]:  # cascade 2: uid[3..6] + BCC
            uid = self.uid
            self.fifo = [uid[3], uid[4], uid[5], uid[6],
                         uid[3] ^ uid[4] ^ uid[5] ^ uid[6]]
        else:  # nothing answers: the chip's timer runs out
            self.registers[0x04] = 0x01  # ComIrq: TimerIRq
            self.registers[0x06] = 0x00
            return
        self.registers[0x04] = 0x30  # ComIrq: RxIRq + IdleIRq
        self.registers[0x06] = 0x00  # ErrorReg: no error

    def close(self):
        pass


def make_reader(spi, clock, absent_after=0.6):
    reader = Rc522Reader(spi_bus=0, spi_device=0, pin_rst=None, clock=clock,
                         spidev_path="fake", absent_after=absent_after)
    reader._spi = spi
    from phoniebox.readers import _GpioLine

    reader._gpio = _GpioLine(None)
    reader._init_chip()
    reader.version_reg = reader._read(0x37)
    return reader


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_version_register_is_read_and_reported():
    clock = Clock()
    spi = FakeSpi(version=0x92)
    reader = make_reader(spi, clock)
    status = reader.status()
    assert status["version_reg"] == "0x92"
    assert status["ok"] is True
    assert "FeliCa" in status["frequencies"]


def test_unknown_version_register_is_flagged_not_crashing():
    clock = Clock()
    reader = make_reader(FakeSpi(version=0x00), clock)
    assert reader.status()["ok"] is False
    assert "0x00" in reader.status()["version_reg"]


def test_anticollision_4_byte_uid():
    clock = Clock()
    reader = make_reader(FakeSpi(uid=(0xA1, 0xB2, 0xC3, 0xD4)), clock)
    assert reader.read_uid() == "A1B2C3D4"


def test_anticollision_7_byte_uid():
    clock = Clock()
    reader = make_reader(FakeSpi(uid=(0x04, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66), double_uid=True), clock)
    assert reader.read_uid() == "04112233445566"


def test_bad_bcc_is_rejected():
    clock = Clock()
    spi = FakeSpi()
    spi.uid = [0xA1, 0xB2, 0xC3, 0xD5]  # BCC computed from these, then we corrupt the frame
    reader = make_reader(spi, clock)

    def bad_transceive(data, wait_irq=0x30):
        if data[:2] == [0x93, 0x20]:
            return 5, [0xA1, 0xB2, 0xC3, 0xD4, 0x00]  # wrong checksum
        return reader._transceive(data, wait_irq)

    reader._transceive = bad_transceive
    assert reader.read_uid() is None


def test_no_card_returns_none():
    clock = Clock()
    spi = FakeSpi()
    reader = make_reader(spi, clock)

    def no_card(data, wait_irq=0x30):
        return 0, []

    reader._transceive = no_card
    assert reader.read_uid() is None


def test_presence_is_reported_once_and_cleared_after_absence():
    clock = Clock()
    reader = make_reader(FakeSpi(), clock, absent_after=0.5)
    assert reader.poll() == "A1B2C3D4"       # first sighting -> reported
    assert reader.poll() is None             # still there -> not reported again
    assert reader.present() == "A1B2C3D4"
    clock.now = 1.0                           # card lifted: reads now fail
    reader.read_uid = lambda: None
    assert reader.poll() is None
    assert reader.present() is None
    reader.read_uid = lambda: "A1B2C3D4"     # card put back
    assert reader.poll() == "A1B2C3D4"


def test_missing_spidev_gives_a_clear_error():
    reader = Rc522Reader(spidev_path="/dev/spidev9.9")
    with pytest.raises(ReaderError) as exc:
        reader.open()
    assert "spidev" in str(exc.value).lower()


def test_detect_spi_returns_a_dict():
    info = detect_spi()
    assert "config_file" in info and "devices" in info
