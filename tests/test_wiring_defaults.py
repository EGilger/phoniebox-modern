"""The RC522 wiring defaults, pinned so they cannot drift.

The values here are the wiring that was confirmed on a Raspberry Pi 4 with a
multimeter and a Python script: SPI0 CE0, reset on BCM 25 (physical pin 22),
IRQ not connected (polled). A change to any of them is a change to what users
must plug in, so it has to be a deliberate edit of this file too.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from phoniebox.daemon import Context
from phoniebox.paths import Paths
from phoniebox.readers import KNOWN_VERSION_REGS, Rc522Reader, _GpioLine
from phoniebox.settings import SettingsStore

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture()
def context(tmp_path):
    paths = Paths.resolve(tmp_path)
    paths.ensure()
    return Context(paths, fake=True)


# ---------------------------------------------------------------------------
# 1. the shipped defaults
# ---------------------------------------------------------------------------
def test_settings_defaults_match_the_confirmed_wiring(context):
    reader = context.settings.section("reader")
    assert reader["type"] == "rc522"
    assert reader["spi_bus"] == 0
    assert reader["spi_device"] == 0, "CE0 is /dev/spidev0.0 (physical pin 24)"
    assert reader["pin_rst"] == 25, "reset is BCM 25, physical pin 22"
    assert reader["pin_irq"] is None, "IRQ is optional and unset by default (polling)"


def test_driver_constructor_defaults_match(context):
    """The dataclass defaults, not just what settings.py passes."""
    import inspect

    signature = inspect.signature(Rc522Reader.__init__)
    assert signature.parameters["spi_bus"].default == 0
    assert signature.parameters["spi_device"].default == 0
    assert signature.parameters["pin_rst"].default == 25


def test_installer_template_defaults_match():
    text = (ROOT / "installer" / "templates" / "settings.yaml").read_text(encoding="utf-8")
    assert "spi_bus: @@SPI_BUS@@" in text
    assert "spi_device: @@SPI_DEVICE@@" in text
    assert "pin_rst: @@PIN_RST@@" in text
    assert "pin_irq: @@PIN_IRQ@@" in text

    script = (ROOT / "installer" / "install.sh").read_text(encoding="utf-8")
    for line in ('SPI_BUS="0"', 'SPI_DEVICE="0"', 'PIN_RST="25"', 'PIN_IRQ=""'):
        assert line in script, f"installer default {line} changed"


def test_rendered_template_is_valid_yaml_with_no_irq():
    """An empty PIN_IRQ must still produce a file the app can read."""
    import yaml

    template = (ROOT / "installer" / "templates" / "settings.yaml").read_text(encoding="utf-8")
    values = {
        "READER_TYPE": "rc522", "SPI_BUS": "0", "SPI_DEVICE": "0", "PIN_RST": "25",
        "PIN_IRQ": "", "BOX_NAME": "Phoniebox", "MDNS_HOSTNAME": "phoniebox",
        "LANGUAGE": "en", "HOME_DIR": "/home/phoniebox/phoniebox", "AUDIO_OUTPUT": "jack",
        "USB_DEVICE_NAME": "", "I2S_OVERLAY": "max98357a", "BLUETOOTH_MAC": "",
        "STARTUP_VOLUME": "40", "MAX_VOLUME": "85", "WEB_PORT": "8080",
        "SAMBA_USER": "phoniebox", "SAMBA_PASSWORD": "pi",
    }
    for key, value in values.items():
        template = template.replace(f"@@{key}@@", value)
    data = yaml.safe_load(template)
    assert data["reader"]["pin_irq"] is None
    assert data["reader"]["pin_rst"] == 25


def test_example_config_matches():
    text = (ROOT / "installer" / "templates" / "install.example.yaml").read_text(encoding="utf-8")
    assert re.search(r"^spi_bus: 0$", text, re.M)
    assert re.search(r"^spi_device: 0$", text, re.M)
    assert re.search(r"^pin_rst: 25$", text, re.M)
    assert re.search(r"^pin_irq: null$", text, re.M)


# ---------------------------------------------------------------------------
# 2. the protocol details that were confirmed on the chip
# ---------------------------------------------------------------------------
def test_version_register_is_0x37_and_reads_as_0xee():
    """Reading VersionReg sends 0xEE then a dummy byte."""
    from phoniebox.readers import REG_VERSION

    assert REG_VERSION == 0x37
    assert ((REG_VERSION << 1) & 0x7E) | 0x80 == 0xEE


def test_accepted_version_values_are_0x91_and_0x92():
    assert 0x92 in KNOWN_VERSION_REGS, "0x92 is what the confirmed board answers"
    assert 0x91 in KNOWN_VERSION_REGS, "0x91 is the common clone answer"
    assert KNOWN_VERSION_REGS[0x92].startswith("MFRC522")


def test_version_register_read_goes_through_spi_as_0xee():
    class RecordingSpi:
        def __init__(self):
            self.frames = []

        def xfer2(self, frame):
            self.frames.append(list(frame))
            return [0, 0x92]

    reader = Rc522Reader(pin_rst=None)
    reader._spi = RecordingSpi()
    assert reader._read(0x37) == 0x92
    assert reader._spi.frames[-1] == [0xEE, 0x00]


# ---------------------------------------------------------------------------
# 3. the reset sequence
# ---------------------------------------------------------------------------
class RecordingGpio:
    """Records the order and timing of the reset line."""

    backend = "test"
    available = True

    def __init__(self, sleep):
        self.values = []
        self.sleeps = []
        self._sleep = sleep

    def set(self, value):
        self.values.append(value)

    def close(self):
        pass


def test_the_configured_gain_is_applied_at_startup():
    """antenna_gain in settings.yaml used to be ignored: the receiver stayed
    at its power-on gain, which is too weak for a card 2 mm from the coil."""
    import inspect

    from phoniebox import readers

    source = inspect.getsource(readers.Rc522Reader._init_chip)
    assert "_set_gain(self.antenna_gain)" in source


def test_hard_reset_pulls_the_line_low_then_high(monkeypatch):
    from phoniebox import readers

    slept = []
    monkeypatch.setattr(readers.time, "sleep", lambda seconds: slept.append(seconds))

    gpio = RecordingGpio(slept.append)
    reader = Rc522Reader(pin_rst=25, gpio=gpio)
    reader._hard_reset()

    # high, low, high - the line is released again at the end
    assert gpio.values == [1, 0, 1]
    assert len(slept) == 3
    assert all(delay >= 0.01 for delay in slept), "each level must be held for a moment"


def test_no_reset_line_means_no_gpio_calls():
    reader = Rc522Reader(pin_rst=None, gpio=_GpioLine(None))
    reader._hard_reset()  # must not raise


def test_gpio_line_degrades_to_none_without_a_backend(monkeypatch):
    line = _GpioLine(25)
    assert line.backend in ("lgpio", "gpiozero", "none")
    if line.backend == "none":
        assert line.available is False
        line.set(1)  # must not raise


# ---------------------------------------------------------------------------
# 4. documentation: physical pins in the table, BCM in the code
# ---------------------------------------------------------------------------
REFERENCE = {
    "SDA": (24, 8),
    "SCK": (23, 11),
    "MOSI": (19, 10),
    "MISO": (21, 9),
    "IRQ": (18, 24),
    "RST": (22, 25),
}


def test_readme_wiring_table_matches_the_confirmed_wiring():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    start = text.index("## RC522 wiring")
    table = text[start:text.index("Enable SPI once", start)]

    assert "3.3 V only" in table or "3.3V only" in table
    assert "physical pin" in table.lower() and "BCM" in table

    for signal, (physical, bcm) in REFERENCE.items():
        row = next((line for line in table.splitlines() if line.startswith(f"| {signal}")), None)
        assert row, f"no row for {signal} in the README table"
        cells = [cell.strip() for cell in row.split("|")]
        assert cells[2] == str(physical), f"{signal}: physical pin {cells[2]} != {physical}"
        assert cells[3] == str(bcm), f"{signal}: BCM {cells[3]} != {bcm}"


def test_docstring_uses_bcm_for_pins_and_marks_irq_optional():
    text = (ROOT / "src" / "phoniebox" / "readers.py").read_text(encoding="utf-8")
    doc = text[text.index("RC522    Raspberry Pi 4"):text.index('"""', text.index("RC522    Raspberry Pi 4"))]
    assert "Physical pin" in doc and "BCM" in doc
    assert "IRQ" in doc and "optional" in doc.lower()
    assert "GPIO25" in doc


def test_felica_is_documented_as_unsupported():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "FeliCa" in readme and "Suica" in readme
    assert "not supported" in readme.lower() or "do not work" in readme.lower()
    status = Rc522Reader(pin_rst=None).status()
    assert "FeliCa" in status["frequencies"]
