#!/usr/bin/env bash
#
# audio-test.sh - does the selected output actually make a sound?
#
# Plays a spoken test tone through ALSA and then through MPD, so you hear the
# difference between "the card exists" and "the app can play".
#
#   bash hardware-tests/audio-test.sh            # ALSA only
#   bash hardware-tests/audio-test.sh --mpd      # also play through MPD

set -u
WITH_MPD=0
[ "${1:-}" = "--mpd" ] && WITH_MPD=1

[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; N=''; }
pass() { printf '%sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '%sFAIL%s %s\n' "$R" "$N" "$*"; }
hint() { printf '     %s->%s %s\n' "$Y" "$N" "$*"; }

echo "Audio output test"
echo

if ! command -v aplay >/dev/null 2>&1; then
    fail "aplay is missing"
    hint "sudo apt install alsa-utils"
    exit 1
fi

echo "Sound cards:"
aplay -l 2>/dev/null | grep '^card' | sed 's/^/  /' || true
echo

CARDS=$(aplay -l 2>/dev/null | grep -c '^card')
if [ "${CARDS:-0}" -eq 0 ]; then
    fail "no ALSA sound card at all"
    hint "3.5 mm jack: dtparam=audio=on in config.txt, then reboot"
    hint "USB: plug the speaker in, then: aplay -l should list it"
    hint "I2S: dtoverlay=max98357a and dtoverlay=i2s-mmap in config.txt, then reboot"
    hint "Bluetooth: pair first (bluetoothctl), then the card 'bluealsa' appears"
    exit 1
fi
pass "$CARDS card(s) found"

# A 1 second 440 Hz tone, generated with no extra packages.
TONE=$(mktemp /tmp/pb-tone-XXXXXX.wav)
python3 - "$TONE" <<'PY' 2>/dev/null || true
import math, struct, sys, wave
path = sys.argv[1]
rate = 44100
with wave.open(path, "w") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    frames = bytearray()
    for i in range(rate):
        value = int(12000 * math.sin(2 * math.pi * 440 * i / rate))
        frames += struct.pack("<h", value)
    handle.writeframes(bytes(frames))
PY

if [ -s "$TONE" ]; then
    echo "Playing a 1 s tone on the default device…"
    if aplay -q "$TONE" 2>/dev/null; then
        pass "ALSA played on the default device (did you hear it?)"
    else
        fail "ALSA could not play on 'default'"
        hint "try: aplay -D plughw:0,0 $TONE"
    fi
    rm -f "$TONE"
else
    fail "could not generate the test tone"
    hint "python3 is missing; install python3 or play any mp3 with: aplay somefile.wav"
fi

echo
echo "Selected output in the app:"
if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 5 http://127.0.0.1:8080/api/audio 2>/dev/null | head -c 400
    echo
fi

if [ "$WITH_MPD" = "1" ]; then
    echo
    echo "Playing through MPD…"
    if ! command -v mpc >/dev/null 2>&1; then
        fail "mpc is missing"
        hint "sudo apt install mpc"
        exit 1
    fi
    if ! mpc -h 127.0.0.1 -p 6600 status >/dev/null 2>&1; then
        fail "MPD does not answer on 127.0.0.1:6600"
        hint "sudo systemctl status mpd ; tail -50 /home/phoniebox/phoniebox/logs/mpd.log"
        exit 1
    fi
    mpc -h 127.0.0.1 -p 6600 update >/dev/null 2>&1
    sleep 2
    if mpc -h 127.0.0.1 -p 6600 listall 2>/dev/null | head -1 | grep -q .; then
        mpc -h 127.0.0.1 -p 6600 clear >/dev/null 2>&1
        mpc -h 127.0.0.1 -p 6600 add "$(mpc -h 127.0.0.1 -p 6600 listall | head -1)" >/dev/null 2>&1
        mpc -h 127.0.0.1 -p 6600 play >/dev/null 2>&1
        sleep 2
        pass "MPD is playing - check that you hear it on the chosen output"
        mpc -h 127.0.0.1 -p 6600 status | sed 's/^/  /'
        mpc -h 127.0.0.1 -p 6600 stop >/dev/null 2>&1
    else
        fail "MPD has no tracks - the music folder is empty or not indexed"
        hint "put an mp3 into /home/phoniebox/phoniebox/shared/audio and run: mpc update"
    fi
fi

echo
echo "If the tone was silent but ALSA said PASS, the card is there but the"
echo "amplifier or the speaker is not: check the wiring table in the README."
