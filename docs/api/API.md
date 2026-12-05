# API reference

Generated from the running FastAPI app by `tools/gen_api_docs.py` — do not
edit by hand. The live, interactive version is at `/api/docs` on the box
(OpenAPI JSON at `/openapi.json`).

## Access

* Everything is served on the home LAN. A child must be able to swipe a card
  without logging in, so **playback and reading are open**.
* System-level actions are behind the optional **parent PIN**: audio output,
  Wi-Fi, settings, deleting library content, card administration, restore.
  Without a PIN set they are open too (first run).
* The PIN is checked by `POST /api/session`, which sets a signed HttpOnly
  cookie. Endpoints that need it answer **403** when it is missing or wrong.
* Errors are always `{"detail": "…"}` with a plain-language message.

## Endpoints

### Meta

Health and what the box is

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/health` | Health |
| `GET` | `/api/info` | Info |

#### `GET /api/health`

Health

Responses: 200.

#### `GET /api/info`

Info

Responses: 200.

### Player

Playback control; the child screen uses these

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/player` | Player Status |
| `GET` | `/api/player/audio` | Player Audio |
| `POST` | `/api/player/next` | Player Next |
| `POST` | `/api/player/pause` | Player Pause |
| `POST` | `/api/player/play` | Player Play |
| `POST` | `/api/player/play-source` | Player Play Source |
| `POST` | `/api/player/previous` | Player Previous |
| `POST` | `/api/player/seek` | Player Seek |
| `POST` | `/api/player/toggle` | Player Toggle |
| `GET` | `/api/player/tracks` | Player Tracks |
| `POST` | `/api/player/volume` | Player Volume |

#### `GET /api/player`

Player Status

Responses: 200.

#### `GET /api/player/audio`

What the UI needs to play something without a card: every folder, every
playlist and the audio files directly in the library root.

Responses: 200.

#### `POST /api/player/next`

Player Next

Responses: 200.

#### `POST /api/player/pause`

Player Pause

Responses: 200.

#### `POST /api/player/play`

Player Play

Responses: 200.

#### `POST /api/player/play-source`

Play a folder, playlist or file from the library - the output test.

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/player/previous`

Player Previous

Responses: 200.

#### `POST /api/player/seek`

Player Seek

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/player/toggle`

Player Toggle

Responses: 200.

#### `GET /api/player/tracks`

Player Tracks

Responses: 200.

#### `POST /api/player/volume`

Player Volume

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Library

Folders, files, uploads and the MPD rescan

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/library` | Library List |
| `POST` | `/api/library/delete` | Library Delete |
| `POST` | `/api/library/folder` | Library Folder |
| `POST` | `/api/library/move` | Library Move |
| `GET` | `/api/library/playlists` | Library Playlists |
| `POST` | `/api/library/rename` | Library Rename |
| `GET` | `/api/library/rescan` | Library Rescan Status |
| `POST` | `/api/library/rescan` | Library Rescan |
| `GET` | `/api/library/tree` | Library Tree |
| `POST` | `/api/library/upload` | Library Upload |

#### `GET /api/library`

Library List

Parameters:

* `path` (query, optional)

Responses: 200, 422.

#### `POST /api/library/delete`

Deleting content is always admin-only and needs ``confirm: true``.

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/library/folder`

Library Folder

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/library/move`

Library Move

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `GET /api/library/playlists`

Library Playlists

Responses: 200.

#### `POST /api/library/rename`

Library Rename

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `GET /api/library/rescan`

Library Rescan Status

Responses: 200.

#### `POST /api/library/rescan`

Library Rescan

Responses: 200.

#### `GET /api/library/tree`

Library Tree

Responses: 200.

#### `POST /api/library/upload`

Library Upload

Parameters:

* `path` (query, optional)

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Cards

The card database

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/cards` | Cards List |
| `GET` | `/api/cards/last` | Cards Last |
| `DELETE` | `/api/cards/{uid}` | Cards Delete |
| `GET` | `/api/cards/{uid}` | Cards Get |
| `PUT` | `/api/cards/{uid}` | Cards Put |

#### `GET /api/cards`

Cards List

Responses: 200.

#### `GET /api/cards/last`

Cards Last

Responses: 200.

#### `DELETE /api/cards/{uid}`

Cards Delete

Parameters:

* `uid` (path, required)

Responses: 200, 422.

#### `GET /api/cards/{uid}`

Cards Get

Parameters:

* `uid` (path, required)

Responses: 200, 422.

#### `PUT /api/cards/{uid}`

Cards Put

Parameters:

* `uid` (path, required)

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Settings

Playback defaults, the parent PIN, sessions

| Method | Path | Summary |
|---|---|---|
| `DELETE` | `/api/session` | Session Logout |
| `POST` | `/api/session` | Session Login |
| `GET` | `/api/settings` | Settings Get |
| `PATCH` | `/api/settings` | Settings Patch |
| `POST` | `/api/settings/pin` | Settings Pin |

#### `DELETE /api/session`

Session Logout

Responses: 200.

#### `POST /api/session`

Session Login

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `GET /api/settings`

Settings Get

Responses: 200.

#### `PATCH /api/settings`

Settings Patch

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/settings/pin`

Settings Pin

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Kid mode

What a child may change

| Method | Path | Summary |
|---|---|---|
| `PATCH` | `/api/kid/playback` | Kid Playback |
| `GET` | `/api/kid/state` | Kid State |

#### `PATCH /api/kid/playback`

The only settings a child may change - and only the allowed ones.

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `GET /api/kid/state`

Kid State

Responses: 200.

### Test mode

Simulate a card scan without hardware

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/test/card` | Test Card |
| `POST` | `/api/test/remove` | Test Remove |

#### `POST /api/test/card`

Simulate a card scan exactly as the reader would report it.

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `POST /api/test/remove`

Test Remove

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Audio

Which output the box plays on

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/audio` | Audio Get |
| `POST` | `/api/audio` | Audio Post |

#### `GET /api/audio`

Audio Get

Responses: 200.

#### `POST /api/audio`

Audio Post

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Timers

Sleep timer

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/timers` | Timers Get |
| `POST` | `/api/timers/sleep` | Timers Sleep |

#### `GET /api/timers`

Timers Get

Responses: 200.

#### `POST /api/timers/sleep`

Timers Sleep

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

### Wi-Fi

Network status and joining a network

| Method | Path | Summary |
|---|---|---|
| `POST` | `/api/wifi/connect` | Wifi Connect |
| `GET` | `/api/wifi/networks` | Wifi Networks |
| `GET` | `/api/wifi/status` | Wifi Status |

#### `POST /api/wifi/connect`

Wifi Connect

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

#### `GET /api/wifi/networks`

Wifi Networks

Responses: 200.

#### `GET /api/wifi/status`

Wifi Status

Responses: 200.

### Diagnostics

Everything needed to debug a box

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/diagnostics` | Diagnostics Get |

#### `GET /api/diagnostics`

Diagnostics Get

Parameters:

* `lines` (query, optional)

Responses: 200, 422.

### Backup

Backup and restore of settings, cards and positions

| Method | Path | Summary |
|---|---|---|
| `GET` | `/api/backup` | Backup Download |
| `POST` | `/api/restore` | Restore Upload |

#### `GET /api/backup`

Backup Download

Responses: 200.

#### `POST /api/restore`

Restore Upload

Parameters:

* `dry_run` (query, optional)

Request body: JSON (see `/openapi.json` for the schema).

Responses: 200, 422.

## Shapes the web UI relies on

```text
GET /api/player
{
  "player": {"state": "play|pause|stop", "track_index": 0, "elapsed": 12.3,
             "duration": 214.0, "title": "", "artist": "", "album": "",
             "uri": "", "volume": 40, "playlist_length": 12},
  "active_uid": "A1B2C3D4", "active_title": "Peppa", "active_target": "Kids/Peppa",
  "last_scanned_uid": "A1B2C3D4", "last_action": "first swipe", "max_volume": 60
}

GET /api/cards  ->  {"cards": [{uid, kind, target, title, mode, resume,
                        second_swipe, shuffle, repeat, warnings[], progress{}}]}

GET /api/library/tree  ->  {"folders": [{"path": "", "name": "/", "depth": 0}, …]}
GET /api/kid/state     ->  {"allowed": {…}, "playback": {…}, "player": {…}}
```
