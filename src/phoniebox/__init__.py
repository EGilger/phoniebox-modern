"""Phoniebox Modern - an RFID jukebox for current Raspberry Pi OS.

This package is the backend daemon. It is deliberately split into small
modules that can be imported and tested without a Raspberry Pi:

    cards      card database (YAML, human editable)
    policy     the pure playback-behaviour rules (resume vs restart,
               hold vs swipe, second swipe) - no I/O, no clock, no MPD
    settings   global settings (YAML) incl. derived warnings
    progress   resume positions (JSON, written atomically)
    engine     the state machine that turns card events into actions
    players    MPD client wrapper, fake player for tests
    library    audio library browsing / MPD rescan
    readers    RC522 (SPI) and USB HID readers, plus a fake reader
    audio      audio output selection (ALSA / Bluetooth) and volume cap
    web        HTTP + websocket API and the static mobile web app
"""

__version__ = "0.1.0"
