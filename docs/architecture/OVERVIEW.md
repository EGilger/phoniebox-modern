# Architecture

One page on how the box works: which module does what, and what happens between
a card landing on the reader and sound coming out.

## Modules

```
src/phoniebox/
  policy.py       PURE RULES, no I/O: given a card config + reader state,
                  return "play / pause / resume / restart / next / ignore".
                  This is where every playback rule lives, and what the tests test.
  engine.py       State machine: turns policy decisions into player commands,
                  saves resume positions, applies the volume caps, debounces
                  double reports of the same card.
  players.py      Player interface; MpdPlayer (python-mpd2) and FakePlayer (tests).
  readers.py      RC522 over spidev (+ lgpio, falling back to gpiozero), USB HID,
                  FakeReader. Always reports *presence*, not edges.
  library.py      The music folder: listing, folders, uploads, playlists,
                  every path checked with safe_join.
  cards.py        Card database (config/cards.yaml), atomic writes, UID validation.
  progress.py     Resume positions (config/progress.json), throttled, atomic,
                  survives a corrupt file.
  settings.py     config/settings.yaml + validation + the PBKDF2 parent PIN.
  audio.py        Switching output: jack / USB / I2S / Bluetooth, boot config.
  timers.py       Sleep timer and idle shutdown.
  backup.py       Backup and restore of the config folder (PIN stripped).
  diagnostics.py  OS, architecture mismatch, SPI, disk, services, logs.
  web.py          FastAPI app: REST + websocket, PIN auth, static web/.
  daemon.py       Wiring: builds the objects, runs the reader loop.
  cli.py          `phoniebox serve|check|simulate|backup|restore|diag`.
```

Dependencies point one way: `web` → `daemon` → `engine` → `policy`. `policy`
imports nothing from the rest, which is why the rules can be tested without a
Pi, a player or a reader.

## From a card scan to sound

```
 RC522 (SPI)                readers.Rc522Reader.poll()      ~20x/second
   │                        reads UID, reports it once per presence
   ▼
 daemon loop ──► engine.card_present(uid)
   │                 │
   │                 ├─ cards.get(uid)             unknown? → reported, nothing plays
   │                 ├─ policy.resolve_card(...)   card + global defaults
   │                 ├─ policy.on_card_present(...)  the decision
   │                 │      Play / Resume / TogglePause / Restart / NextTrack / NoOp
   │                 ├─ library.tracks(target)     folder → file list (for MPD)
   │                 └─ player.play(tracks, index, position)
   ▼
 MPD (127.0.0.1:6600) ──► ALSA ──► jack / USB / I2S / Bluetooth
   │
   └─ engine.tick() every loop: reads MPD status, saves the position,
      applies max_volume and kid_mode.volume_limit, detects the end of a source
```

Removing a card takes the same path: `engine.card_removed(uid)` →
`policy.on_card_removed(...)` → `NoOp` (swipe), `Pause` (hold) or `Stop` +
rewind (hold_restart).

The web UI never talks to MPD. It calls the API, which calls the engine; a
websocket pushes the new state to every open phone.

## Where state lives

| What | File | Written how |
|---|---|---|
| Card database | `config/cards.yaml` | atomic (temp + fsync + rename), human-readable |
| Settings, PIN hash | `config/settings.yaml` | atomic; unknown keys are kept |
| Resume positions | `config/progress.json` | throttled (default every 5 s), atomic, corrupt file moved aside |
| Music | `shared/audio/` | uploads and Samba |
| Logs | `logs/web.log`, `logs/mpd.log` | systemd appends |

"Atomic" here means a power cut leaves either the old file or the new one,
never half of one. That is the requirement for a jukebox a child unplugs.

### The resume position

```json
{"version": 1, "entries": {"A1B2C3D4": {"track_index": 12, "position": 253.4, "updated": 1767225600}}}
```

`track_index` is 0-based within the card's flattened track list, `position` is
seconds into that track. The engine saves on every tick when the position
changed, on pause, on card removal and on shutdown. A finished source is marked
empty, so the next swipe starts from the top.

Because the position is on disk, a reboot (or a pulled plug) is invisible to a
child: the same card continues at the same second.

## Threads and processes

* One process (`phoniebox-web.service`), one reader thread, uvicorn serving the
  API and the static UI.
* MPD is its own service; the app is a client of it.
* The app runs as the user `phoniebox`, never root. The only privileged actions
  (power off) go through a `sudo` rule the installer writes.

## Deliberate non-goals

No static IP, no automatic hotspot, no GPIO buttons unless asked for. Each of
those changes the network or the boot config in a way that is hard to undo on a
box a child uses, so they stay opt-in and outside the default install.
