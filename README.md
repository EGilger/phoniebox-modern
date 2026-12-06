# phoniebox-modern

An RFID jukebox for a Raspberry Pi 4, built for **modern Raspberry Pi OS**.
Swipe a card on a reader, music plays; swipe an audiobook card and it continues
where it stopped. Everything is managed from a phone.

This is a fork of [MiczFlor/RPi-Jukebox-RFID](https://github.com/MiczFlor/RPi-Jukebox-RFID)
(Phoniebox v2 / future3). It keeps the idea and drops the parts that no longer
install on Bookworm or Trixie: a Python package in a virtualenv, MPD over its
own protocol, a FastAPI service, and a phone-first web UI.

> **Status: not yet tested on real hardware.** The backend, the playback rules,
> the installer logic and the RC522 driver are covered by 115 automated tests on
> a development PC (simulated SPI chip, fake player). SPI wiring, every audio
> output, Bluetooth, Samba, systemd and resume-after-power-cut are **untested on
> a Pi** until you run [the hardware checklist](docs/HARDWARE-TEST-CHECKLIST.md).

## What it does

- **Cards** play a folder, a playlist, a web radio stream or a podcast feed.
- **Action cards** that play nothing and act on the box instead: **volume up**,
  **volume down** (5–25 % per swipe) and **start / pause**. A child can change
  the volume or pause a story without a phone, and the card that owns the music
  keeps owning it.
- **Per card, editable in the UI**: resume vs restart, hold vs swipe, what the
  second swipe does, shuffle, repeat.
- **Play from the phone**: a play button on every folder, track and playlist in
  the Library, to check the speaker without a card.
- **Resume** keeps track *and* second, survives reboots and power loss.
- **Audio output** selectable in the UI: 3.5 mm jack, USB sound card, I2S amp
  (MAX98357A) or a Bluetooth speaker.
- **Library** with upload from a phone or PC (several files, drag and drop),
  folders, rename, move, delete, and an automatic MPD rescan.
- **Kid mode**: the music page is the child's page - big buttons, the volume
  slider and nothing else. A discreet gear in the corner opens the parent
  screens (with the parent PIN, if one is set); the bar at the bottom leads
  back to the music.
- **Diagnostics**: OS, architecture mismatch, SPI, reader, audio, services, logs.
- **Backup and restore** of settings, cards and resume positions.

## Supported

| | |
|---|---|
| Hardware | Raspberry Pi 4 (Pi 5 and Zero 2 W untested) |
| OS | Raspberry Pi OS Lite **Bookworm (12)** and **Trixie (13)**, 32-bit and 64-bit |
| Reader | **RC522** over SPI (13.56 MHz, ISO 14443A: MIFARE Classic, NTAG) |
| Reader (alt.) | USB HID readers that type a card ID |
| Playback | MPD, on top of ALSA |
| Audio out | 3.5 mm jack, USB sound card, I2S amp (MAX98357A), Bluetooth speaker |
| Web UI | any modern phone browser at `http://phoniebox.local:8080` |

### Not supported

- **FeliCa cards (e.g. a Suica card) do not work with the RC522.** The RC522 is
  an ISO 14443A reader; FeliCa is a different standard at 13.56 MHz. No setting
  can change that — use an NFC reader that speaks FeliCa (e.g. PN532 in FeliCa
  mode) if you need those cards.
- ISO 14443B cards (e.g. some ID cards) — also out of reach of the RC522.
- Raspberry Pi OS **Bullseye** and older: the installer refuses them.

## Install

```bash
git clone https://github.com/<you>/phoniebox-modern.git
cd phoniebox-modern
sudo installer/install.sh --check     # pre-flight checks, changes nothing
sudo installer/install.sh             # interactive install
```

The installer checks the OS, the kernel/userland architecture, SPI, disk space
and network **before changing anything**, then installs into a virtualenv, sets
up MPD, Samba, mDNS and systemd, and prints the URL. It is safe to run again:
`sudo installer/install.sh --yes` repairs or upgrades and keeps your music,
cards and settings.

Full options (non-interactive `--config file.yaml`, `--offline`, tmux, uninstall)
are in [installer/README.md](installer/README.md).

After a reboot, open `http://phoniebox.local:8080`, set a parent PIN, then go to
**Cards** and assign a folder to a card.

## RC522 wiring (Pi 4, 40-pin header)

**Use 3.3 V only.** The RC522 is a 3.3 V module; 5 V on VCC or on a signal pin
damages it and can damage the Pi.

| RC522 pin | Pi physical pin | BCM | Note |
|---|---|---|---|
| SDA / SS / CS | 24 | 8 | SPI0 CE0 (use pin 26 / CE1 with `spi_device: 1`) |
| SCK | 23 | 11 | SPI0 SCLK |
| MOSI | 19 | 10 | SPI0 MOSI |
| MISO | 21 | 9 | SPI0 MISO |
| IRQ | 18 | 24 | optional, polling is used when unset |
| GND | 6 | — | ground |
| RST | 22 | 25 | reset |
| 3.3V | 1 (or 17) | — | **3.3 V, never 5 V** |

Enable SPI once: `sudo raspi-config` → Interface Options → SPI, or let the
installer add `dtparam=spi=on` to `/boot/firmware/config.txt` and reboot.

I2S amplifier (MAX98357A), for reference: DIN → GPIO21 (pin 40), BCLK → GPIO18
(pin 12), LRC → GPIO19 (pin 35), Vin → 5 V, GND → GND.

## Reinstalling from scratch

A normal re-run repairs what is missing and keeps your cards, settings and
music. For a clean start - the one to use after an OS reflash, or when the
config has got tangled:

```bash
# on the Pi, with the repo in ~/phoniebox-modern
sudo bash installer/uninstall.sh              # stops the services, keeps the files
sudo bash installer/install.sh --wipe         # deletes venv, config and logs, then installs
sudo reboot                                   # SPI, audio and the hostname are read at boot
```

`--wipe` asks before deleting anything, and never touches `shared/audio` (your
music) or `shared/playlists`. Add `--wipe-music` if you want those gone too - it
asks a second time.

Unattended, from a config file (`installer/templates/install.example.yaml`):

```bash
sudo bash installer/install.sh --config box.yaml --wipe --yes
```

**After a reflash**, the things that do not live in the install folder and must
be re-checked:

| | |
|---|---|
| SPI | `dtparam=spi=on` in `/boot/firmware/config.txt` - the installer adds it, a reboot applies it |
| RC522 wiring | SDA 24, SCK 23, MOSI 19, MISO 21, 3.3V 1, GND 6, RST 22 (BCM 25) - see the wiring table above |
| Hostname | `<name>.local` needs avahi running; the installer sets it |
| Music | copy `shared/audio` back from your backup, or from the Samba share |
| Cards | `config/cards.yaml` - restore it from a backup, or re-add the cards in the UI |
| Parent PIN | not in a backup by design: set a new one on first run |
| Jack volume | back to ~40 % after a fresh install - raise it on Settings > Audio |
| Bluetooth | pair the headphones again on Settings > Audio |

Verify with `sudo bash hardware-tests/run.sh` before trusting the box with a
child: it checks SPI, the RC522, audio and the web server one by one.

## Sound: the jack is quiet, and Bluetooth headphones

**The 3.5 mm jack sounds quiet.** The player (MPD) runs with `mixer_type
"software"`, so its volume never reaches the sound card's own mixer - and that
mixer powers up at about **40 %**. Settings > Audio > *3.5 mm jack volume*
reads the card's real level and sets it (`amixer -c Headphones sset PCM`), and
sets the card's `Playback Path` to `HP` when the card has that control. 85 % is
the default because the Pi's headphone amp clips above that. If the level is
muted, the page says so rather than unmuting behind your back.

**One volume ceiling.** The box stops at the lower of *Maximum volume*
(`playback.max_volume`) and *Volume limit for the child screen*
(`kid_mode.volume_limit`) - both default to 60 so a new box is quiet. Editing
either number on Settings > Volume moves both, so raising the maximum to 85
does reach 85. Lowering one pulls a playing box down at once. A patch that
sets both numbers keeps both, and the lower one still wins.

**Bluetooth headphones.** Settings > Audio lists what the box knows, with a
*Find headphones* button (a 12 s scan), *Pair*, *Connect*, *Disconnect* and
*Forget*. Pairing talks to BlueZ over D-Bus with a pairing agent, so a headset
that asks for a confirmation is accepted on the box - no terminal, no
`bluetoothctl` prompt. Needs `bluez`, `dbus` and the `dbus-next` package (the
installer adds all three); without them the panel says Bluetooth is
unavailable and nothing else is affected.

## Run the tests

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q          # 115 passed
```

Try the rules without a Pi:

```bash
.venv/bin/phoniebox serve --fake            # http://127.0.0.1:8080
node tools/simulate.js A1B2C3D4 --hold --remove
```

## Project layout

```
src/phoniebox/   backend: policy (pure rules), engine, MPD player, readers,
                 library, cards, progress, settings, audio, timers, backup,
                 diagnostics, FastAPI app, daemon and CLI
web/             the phone UI: index.html, style.css, app.js (no build step)
installer/       install.sh, uninstall.sh, systemd units, templates
tests/           115 tests
docs/            API reference, architecture, hardware checklist
hardware-tests/  scripts to run on the Pi
tools/           card simulator for a running box
```

## Documentation

- [installer/README.md](installer/README.md) — install, upgrade, uninstall
- [docs/architecture/](docs/architecture/) — modules, and the path from a card
  scan to sound
- [docs/api/API.md](docs/api/API.md) — every endpoint (live docs at `/api/docs`)
- [docs/HARDWARE-TEST-CHECKLIST.md](docs/HARDWARE-TEST-CHECKLIST.md) — what to
  test on a real Pi
- [hardware-tests/](hardware-tests/) — the same checks as runnable scripts

## Migrating from Phoniebox v2

Phoniebox v2 keeps its data in `/home/pi/RPi-Jukebox-RFID/settings` (a
`cards.yaml`-style `rfid.yaml`, plus `Audio_Folders`). This fork does not read
those files. Migrating is a copy job:

1. Copy the music: `shared/audio` in this fork replaces `shared/audiofolders`
   in v2. Folder names become the card targets.
2. Recreate the cards in the web UI (**Cards → Assign to a folder**), or write
   `config/cards.yaml` by hand — the format is documented at the top of that
   file.
3. v2's per-card *playback* switches (`playback`, `repeat`, `shuffle`) map to
   `mode`, `resume`, `repeat` and `shuffle` in this fork.
4. Stop and disable v2 before installing: `sudo systemctl disable --now
   phoniebox-rfid-reader phoniebox-gpio-buttons` (names vary by version), and
   remove its autostart entry. Two readers on the same SPI bus cannot work.

There is no automatic importer; a script that reads v2's `rfid.yaml` and writes
`cards.yaml` is on the wish list, not in this tree.

## License

MIT — see [LICENSE](LICENSE). The fork keeps the upstream attribution.
