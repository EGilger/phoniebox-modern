"""The RC522's transceive sequence, pinned against the datasheet order.

A chip that answers its version register but never sees a card is almost always
a register-order problem, not a wiring problem. These tests record the writes
the driver makes and check them against the order in the MFRC522 datasheet
(section 10.3, "MFRC522 as PCD"), so the bug cannot come back:

  CommandReg = Idle -> frame into the FIFO -> TTransceive -> StartSend set ->
  timer started -> wait for the interrupt -> StartSend cleared, timer stopped.
"""

from __future__ import annotations

import pytest

from phoniebox.readers import (
    PICC_ANTICOLL,
    PICC_REQIDL,
    Rc522Reader,
    _GpioLine,
)

REG_COMMAND = 0x01
REG_COM_IEN = 0x02
REG_COM_IRQ = 0x04
REG_ERROR = 0x06
REG_FIFO_DATA = 0x09
REG_FIFO_LEVEL = 0x0A
REG_BIT_FRAMING = 0x0D
REG_COLL = 0x0E
REG_T_MODE = 0x2A


class ScriptedSpi:
    """Records every write and answers the transceives the driver makes."""

    def __init__(self, answers=None):
        self.registers: dict[int, int] = {}
        self.fifo: list[int] = []
        self.writes: list[tuple[int, int]] = []
        self.frames: list[list[int]] = []
        #: what the chip puts in the FIFO for a frame, keyed by the first byte
        self.answers = answers or {}

    def _reg(self, first_byte: int) -> int:
        return (first_byte >> 1) & 0x3F

    def xfer2(self, data):
        reg = self._reg(data[0])
        if data[0] & 0x80:  # read
            if reg == REG_FIFO_LEVEL:
                return [data[0], len(self.fifo)]
            if reg == REG_FIFO_DATA:
                return [data[0], self.fifo.pop(0) if self.fifo else 0]
            return [data[0], self.registers.get(reg, 0)]
        value = data[1]
        self.writes.append((reg, value))
        if reg == REG_FIFO_DATA:
            self.fifo.append(value)
        elif reg == REG_FIFO_LEVEL and value & 0x80:
            self.fifo = []
        elif reg == REG_COMMAND and value == 0x0C:  # TTransceive
            self._answer()
        elif reg == REG_COMMAND and value == 0x0F:  # SoftReset
            self.registers[REG_COMMAND] = 0x00
        else:
            self.registers[reg] = value
        return [data[0], value]

    def _answer(self):
        frame = list(self.fifo)
        self.fifo = []
        self.frames.append(frame)
        answer = self.answers.get(frame[0] if frame else None)
        if answer is None:
            self.registers[REG_COM_IRQ] = 0x01  # TimerIRq only: nothing answered
            return
        self.fifo = list(answer)
        self.registers[REG_COM_IRQ] = 0x30  # RxIRq + IdleIRq

    def close(self):
        pass


def make_reader(spi):
    reader = Rc522Reader(pin_rst=None, spidev_path="fake")
    reader._spi = spi
    reader._gpio = _GpioLine(None)
    return reader


def index_of(writes, reg, predicate=lambda value: True):
    for i, (written_reg, value) in enumerate(writes):
        if written_reg == reg and predicate(value):
            return i
    return -1


# ---------------------------------------------------------------------------
# the order
# ---------------------------------------------------------------------------
def test_start_send_is_set_after_the_transceive_command_and_before_the_answer():
    spi = ScriptedSpi({PICC_REQIDL: [0x04, 0x00]})
    reader = make_reader(spi)
    reader._request()

    writes = spi.writes
    transceive = index_of(writes, REG_COMMAND, lambda v: v == 0x0C)
    start_send = index_of(writes, REG_BIT_FRAMING, lambda v: v & 0x80)
    assert transceive >= 0, "TTransceive was never written"
    assert start_send > transceive, "StartSend must be set after TTransceive"

    # the timer is started after StartSend and stopped at the end
    timer_on = index_of(writes, REG_T_MODE, lambda v: v & 0x80)
    timer_off = index_of(writes, REG_T_MODE, lambda v: not v & 0x80)
    assert timer_on > start_send, "the timer must start after StartSend"
    assert timer_off > timer_on, "the timer must be stopped again"

    # the frame itself goes out after Idle and before TTransceive
    idle = index_of(writes, REG_COMMAND, lambda v: v == 0x00)
    fifo_bytes = index_of(writes, REG_FIFO_DATA, lambda v: v == PICC_REQIDL)
    assert idle < fifo_bytes < transceive


def test_the_fifo_is_flushed_and_the_interrupts_cleared_first():
    spi = ScriptedSpi({PICC_REQIDL: [0x04, 0x00]})
    reader = make_reader(spi)
    reader._request()

    flush = index_of(spi.writes, REG_FIFO_LEVEL, lambda v: v & 0x80)
    clear_irq = index_of(spi.writes, REG_COM_IRQ, lambda v: v == 0x7F)
    assert 0 <= flush < index_of(spi.writes, REG_COMMAND, lambda v: v == 0x0C)
    assert 0 <= clear_irq < index_of(spi.writes, REG_COMMAND, lambda v: v == 0x0C)


def test_request_sends_a_short_frame_and_leaves_bit_framing_clean():
    spi = ScriptedSpi({PICC_REQIDL: [0x04, 0x00]})
    reader = make_reader(spi)
    assert reader._request() is True
    assert spi.frames[-1] == [PICC_REQIDL]
    assert spi.registers[REG_BIT_FRAMING] & 0x07 == 0, "bit framing must be reset"
    assert not spi.registers[REG_BIT_FRAMING] & 0x80


def test_the_antenna_is_not_toggled_per_poll():
    """TX1/TX2 are switched on once; _request must not touch TX_CONTROL."""
    spi = ScriptedSpi({PICC_REQIDL: [0x04, 0x00]})
    reader = make_reader(spi)
    reader._request()
    assert index_of(spi.writes, 0x14) == -1


def test_a_full_scan_needs_no_extra_tx_control_writes():
    """REQA then anticollision, in one read_uid, with the antenna left on."""
    uid = (0xA1, 0xB2, 0xC3, 0xD4)
    spi = ScriptedSpi({
        PICC_REQIDL: [0x04, 0x00],
        PICC_ANTICOLL: [uid[0], uid[1], uid[2], uid[3], uid[0] ^ uid[1] ^ uid[2] ^ uid[3]],
    })
    reader = make_reader(spi)
    assert reader.read_uid() == "A1B2C3D4"
    assert index_of(spi.writes, 0x14) == -1


# ---------------------------------------------------------------------------
# what the driver reports when nothing answers
# ---------------------------------------------------------------------------
def test_no_answer_is_recorded_for_the_diagnostics():
    spi = ScriptedSpi({})  # nothing ever answers
    reader = make_reader(spi)
    assert reader.read_uid() is None
    assert "timeout" in (reader.last_frame_error or "")
    assert reader.status()["last_frame_error"]


def test_a_frame_error_is_reported():
    spi = ScriptedSpi({PICC_REQIDL: [0x04, 0x00]})
    reader = make_reader(spi)
    reader._spi.registers[REG_ERROR] = 0x08  # ParityErr
    reader._request()
    assert "ParityErr" in (reader.last_frame_error or "") or "frame error" in (reader.last_frame_error or "")


def test_a_scan_is_counted_and_clears_the_error():
    uid = (0xA1, 0xB2, 0xC3, 0xD4)
    spi = ScriptedSpi({
        PICC_REQIDL: [0x04, 0x00],
        PICC_ANTICOLL: [uid[0], uid[1], uid[2], uid[3], uid[0] ^ uid[1] ^ uid[2] ^ uid[3]],
    })
    reader = make_reader(spi)
    reader._init_chip()  # switches the antenna on, as open() does
    reader.read_uid()
    assert reader.scans_seen == 1
    assert reader.last_frame_error is None
    status = reader.status()
    assert status["scans_seen"] == 1
    assert status["antenna_on"] is True


def test_a_bad_bcc_keeps_the_scan_count_down():
    spi = ScriptedSpi({
        PICC_REQIDL: [0x04, 0x00],
        PICC_ANTICOLL: [0xA1, 0xB2, 0xC3, 0xD4, 0x00],  # wrong BCC
    })
    reader = make_reader(spi)
    assert reader.read_uid() is None
    assert reader.scans_seen == 0


@pytest.mark.parametrize("gain", [0, 4, 7])
def test_the_gain_is_set_without_touching_other_rf_bits(gain):
    spi = ScriptedSpi()
    reader = make_reader(spi)
    spi.registers[0x26] = 0x08  # some other bits set
    reader._set_gain(gain)
    assert spi.registers[0x26] == (0x08 & 0x8F) | (gain << 4)
