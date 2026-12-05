# Installer — user guide (Bookworm / Trixie, 32- and 64-bit, Pi 4)

`installer/install.sh` installs or **upgrades** this fork on a running
Raspberry Pi OS. It is idempotent: running it a second time repairs what is
missing and keeps your music, cards and settings.

```bash
git clone https://github.com/<you>/phoniebox-modern.git
cd phoniebox-modern
sudo installer/install.sh            # interactive, asks 3 questions
sudo installer/install.sh --check    # checks only, changes nothing
sudo installer/install.sh --config my-box.yaml --yes   # unattended
```

## What it checks before changing anything

| Check | Refuses when |
|---|---|
| OS release | not Raspberry Pi OS / Debian **12 (bookworm)** or **13 (trixie)** |
| Architecture | 64-bit kernel (`uname -m` = `aarch64`) with a 32-bit userland (`dpkg --print-architecture` = `armhf`), or the reverse |
| SPI | `/dev/spidev0.0` missing and not enabled in `config.txt` |
| Disk | less than 1 GB free on `/` |
| Network | no route to the package mirror (skipped with `--offline`) |
| Root | not running as root |

Every check prints `OK`, `WARN` or `FAIL`. `FAIL` stops before a single file is
touched. `--check` runs the same checks and exits with the number of failures,
so it is safe on a production box.

## What it does

1. `apt-get install` of MPD, Samba, avahi-daemon, NetworkManager helpers, build
   deps for the GPIO libraries.
2. Creates the system user `phoniebox` (if missing), the app folder
   `/home/phoniebox/phoniebox` (or `--home`), and the Samba share for
   `shared/audio`.
3. Creates a **virtualenv** in `venv/` and installs the app there. The system
   Python is never touched (`pip` is only ever called as `venv/bin/pip`).
4. Writes `config/settings.yaml`, `config/cards.yaml` from the templates, keeps
   existing files.
5. Installs and enables the systemd units (`phoniebox-web.service`,
   `mpd.service` drop-in for the audio output).
6. Enables SPI via `/boot/firmware/config.txt` (fallback `/boot/config.txt`),
   and adds the I2S overlay only when you ask for an I2S amp.
7. Sets the hostname and enables mDNS, so the box answers at
   `http://phoniebox.local:8080`.
8. Starts the services and prints the URL plus the Samba credentials.

## Files it writes

```
/home/phoniebox/phoniebox/
  app/            this repository (read-only for the service)
  venv/           Python virtualenv
  config/         settings.yaml, cards.yaml, progress.json, secrets
  shared/audio/   your music (Samba share "phoniebox")
  shared/playlists/
  logs/           web.log, daemon.log, install-<timestamp>.log
```

## Non-interactive install

```yaml
# my-box.yaml
box_name: Kinderzimmer
mdns_hostname: phoniebox
audio_output: jack          # jack | usb | i2s | bluetooth
reader_type: rc522          # rc522 | usb | fake
samba_user: phoniebox
samba_password: "change-me-please"
timezone: Europe/Berlin
```

```bash
sudo installer/install.sh --config my-box.yaml --yes
```

Unknown keys are rejected, so a typo cannot silently disable a feature.

## Re-running / upgrading

```bash
cd phoniebox-modern && git pull
sudo installer/install.sh --yes
```

`--yes` keeps `config/` untouched, reinstalls the venv packages, restarts the
services and re-applies the checks. Use `--reset-config` only when you really
want the templates copied over your settings (a backup is written first).

## Uninstall

```bash
sudo installer/uninstall.sh            # stops and removes services, keeps data
sudo installer/uninstall.sh --purge    # also removes venv and config
```

## tmux

The installer restarts services, which can drop an SSH session. Run it inside
`tmux` (`sudo apt install tmux`, then `tmux new -s install`) — it detects tmux
and tells you so at the end.
