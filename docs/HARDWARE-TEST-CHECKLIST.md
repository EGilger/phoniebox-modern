# Hardware test checklist — Raspberry Pi 4

Run this once on the real box after installing. Nothing in this repository has
been run on a Pi yet, so **every line here is untested until you tick it**. The
scripts in this folder automate the parts that can be automated; the items
marked *(by hand)* need your ears and eyes.

Write the date and the Pi's OS version at the top, and keep the filled-in copy
next to the box.

```
Date:              __________
Pi model:          __________   RAM: ______
OS:                Raspberry Pi OS Lite ______ (32-bit / 64-bit)
Kernel:            uname -r  __________
Reader:            RC522 (SPI)  /  USB HID  /  none
Audio output:      3.5 mm jack  /  USB  /  I2S (MAX98357A)  /  Bluetooth
```

---

## 0. Before you start

| # | Check | How | Pass? |
|---|---|---|---|
| 0.1 | The image matches the board: 64-bit kernel with 64-bit userland | `uname -m` and `dpkg --print-architecture` agree (`aarch64`+`arm64` or `armv7l`+`armhf`) | ☐ |
| 0.2 | The installer's pre-flight checks pass | `sudo installer/install.sh --check` — no FAIL lines | ☐ |
| 0.3 | The install completed | `sudo installer/install.sh` ends with "Done" and a URL | ☐ |
| 0.4 | A reboot was done after the boot config changed | `sudo reboot`, then wait 60 s | ☐ |

## 1. RC522 wiring

**3.3 V only on pin 1. Never 5 V on VCC or on any signal pin** — it destroys the
module and can damage the Pi.

| RC522 | Pi pin | BCM |
|---|---|---|
| SDA / SS / CS | 24 | 8 |
| SCK | 23 | 11 |
| MOSI | 19 | 10 |
| MISO | 21 | 9 |
| IRQ | 18 (optional) | 24 |
| GND | 6 | — |
| RST | 22 | 25 |
| 3.3V | 1 or 17 | — |

| # | Check | How | Pass? |
|---|---|---|---|
| 1.1 | SPI is enabled and usable | `bash hardware-tests/spi-check.sh` | ☐ |
| 1.2 | The chip answers | `sudo bash hardware-tests/rc522-version.sh` → PASS with 0x91 or 0x92 | ☐ |
| 1.3 | *(by hand)* A MIFARE/NTAG card is read | Web UI → gear → Diagnostics → *Card reader* → put the card on the reader; *Cards seen since start* goes up and *Last frame* says `answered` | ☐ |
| 1.4 | The UID matches the card | Compare with the number printed on the card or read by a phone app | ☐ |
| 1.5 | A FeliCa card (Suica) is **not** read | Put a Suica on the reader — nothing appears. This is expected and documented | ☐ |
| 1.6 | *(by hand)* Reading range | The card works at 1–2 cm, not only when touching | ☐ |

If 1.2 fails: check 3.3 V (pin 1), GND (pin 6), then the four SPI wires, then
press the module onto the header. A loose 3.3 V pin is the most common cause.

## 2. Audio output

Test the output you actually chose; the others can stay unticked.

| # | Check | How | Pass? |
|---|---|---|---|
| 2.1 | The card is present | `aplay -l` lists it | ☐ |
| 2.2 | *(by hand)* A tone is audible | `bash hardware-tests/audio-test.sh` — you hear a 1 s beep | ☐ |
| 2.3 | *(by hand)* MPD plays through the chosen output | `bash hardware-tests/audio-test.sh --mpd` | ☐ |
| 2.4 | *(by hand)* Volume control works | Web UI → the volume slider changes the loudness | ☐ |
| 2.5 | *(by hand)* The maximum volume cap holds | Set "Maximum volume" to 40 in Settings, then try the slider at 100 — it stops at 40 | ☐ |
| 2.6 | *(I2S only)* No hiss at silence | The MAX98357A amp is silent between tracks | ☐ |
| 2.7 | *(USB only)* The output survives a reboot | Reboot; the same speaker is used without touching the UI | ☐ |
| 2.8 | *(Bluetooth only)* Pairing | `bluetoothctl` → `pair`, `trust`, `connect`; the speaker appears on the Audio page | ☐ |

## 3. Cards and playback rules

| # | Check | How | Pass? |
|---|---|---|---|
| 3.1 | A folder is assignable | Library → create a folder, upload two files, then Cards → Assign to a folder (the picker is not empty) | ☐ |
| 3.2 | Swipe card starts playing | Swipe the card; music starts within 2 s | ☐ |
| 3.3 | Swipe card keeps playing after removal | Lift the card; playback continues | ☐ |
| 3.4 | Second swipe toggles pause | Swipe again; it pauses. Swipe again; it continues | ☐ |
| 3.5 | *(by hand)* Hold card pauses on removal | Set the card to "Hold on the box", play, lift the card — it pauses | ☐ |
| 3.6 | *(by hand)* Hold card continues on return | Put the same card back — it continues at the same second | ☐ |
| 3.7 | Restart card starts at the top | Set a card to "Start from the beginning", play to 30 s, lift, swipe again — it starts at 0:00 | ☐ |
| 3.8 | The UI warns about a bad combination | Set resume + "restart on second swipe" on one card — a warning appears on the card | ☐ |
| 3.9 | Unknown card is reported | Swipe a card that has no folder — the UI says so, nothing plays | ☐ |

## 4. Resume after a reboot (the important one)

| # | Check | How | Pass? |
|---|---|---|---|
| 4.1 | The position is saved while playing | `bash hardware-tests/resume-reboot-test.sh start <UID>` | ☐ |
| 4.2 | **Pull the power** (not a clean shutdown) | Unplug the Pi for 10 s, plug it back in | ☐ |
| 4.3 | The position survived | `bash hardware-tests/resume-reboot-test.sh after-reboot <UID>` shows the same track and second | ☐ |
| 4.4 | Playback continues there | `bash hardware-tests/resume-reboot-test.sh check <UID>` → PASS | ☐ |
| 4.5 | The card file was not corrupted | `cat config/progress.json` is valid JSON | ☐ |

## 5. Library and upload

| # | Check | How | Pass? |
|---|---|---|---|
| 5.1 | *(by hand)* Upload from a phone | Phone browser → Library → Upload music → pick 2 files | ☐ |
| 5.2 | The rescan finishes | The progress bar reaches "Music index updated" | ☐ |
| 5.3 | The new files are listed | They appear in the folder | ☐ |
| 5.4 | The new files play | Assign the folder to a card and swipe it | ☐ |
| 5.5 | Scripted upload test | `bash hardware-tests/upload-rescan-test.sh` | ☐ |
| 5.6 | *(by hand)* Samba share | From a PC: `\\phoniebox.local\phoniebox`, user `phoniebox`, the password from the installer | ☐ |
| 5.7 | A file copied over Samba is picked up | Copy an mp3 there, wait for the rescan (or press Rescan) | ☐ |

## 6. Web UI on a phone

| # | Check | How | Pass? |
|---|---|---|---|
| 6.1 | `http://phoniebox.local:8080` resolves | Open it on the phone | ☐ |
| 6.2 | *(by hand)* Kid screen is usable with one hand | Big buttons, nothing cut off, no horizontal scrolling | ☐ |
| 6.3 | *(by hand)* Dark mode | Switch the phone to dark mode — the page follows | ☐ |
| 6.4 | The parent PIN protects the parent screens | Set a PIN, tap the gear in a private window — it asks for the PIN | ☐ |
| 6.5 | A wrong PIN is refused in plain language | Enter 0000 — "wrong PIN" (or "The parent PIN is needed for this") | ☐ |
| 6.6 | The live updates work | Open the UI twice; swipe a card — both screens update | ☐ |
| 6.7 | An unreachable box shows the banner | Stop the service: `sudo systemctl stop phoniebox-web` — the banner appears | ☐ |

## 7. Reliability

| # | Check | How | Pass? |
|---|---|---|---|
| 7.1 | Services restart themselves | `sudo systemctl restart phoniebox-web`; the UI comes back within 10 s | ☐ |
| 7.2 | The app does not run as root | `ps -o user= -C python3 \| sort -u` shows `phoniebox` | ☐ |
| 7.3 | A clean reboot returns to a working box | `sudo reboot`; after 60 s the UI answers and a swipe plays | ☐ |
| 7.4 | Diagnostics tell the truth | Web UI → Diagnostics: SPI "enabled", reader "responding", VersionReg 0x92 | ☐ |
| 7.5 | Backup and restore | Download a backup, change a setting, restore it, check the setting came back | ☐ |
| 7.6 | Re-running the installer is harmless | `sudo installer/install.sh --yes` twice; music, cards and settings survive | ☐ |

---

## What to send back

If something fails, these four things make it fixable:

```bash
sudo bash hardware-tests/run.sh 2>&1 | tee /tmp/hw.txt
tail -100 /home/phoniebox/phoniebox/logs/web.log
journalctl -u phoniebox-web -u mpd -n 100 --no-pager
curl -s http://127.0.0.1/api/diagnostics | head -c 4000
```

## Known-untested list

Everything in this repository is untested on a Pi. In particular:

- the RC522 driver against a real chip (the tests use a simulated SPI device);
- every audio output, including the I2S overlay lines and Bluetooth pairing;
- the systemd units, the Samba share and the mDNS hostname;
- the installer's package list on Trixie (some optional packages may be absent);
- the resume-after-power-cut guarantee (the atomic write is tested on a PC, not
  against a real power cut on a Pi's SD card).
