#!/usr/bin/env bash
#
# upload-rescan-test.sh - can a phone upload music and does MPD index it?
#
# Uploads one small valid WAV through the same endpoint the web UI uses,
# triggers the rescan, waits for it, and checks that MPD knows the file.
# It deletes its test file again (the real UI keeps uploads).
#
#   bash hardware-tests/upload-rescan-test.sh
#   BASE=http://phoniebox.local bash hardware-tests/upload-rescan-test.sh

set -u
BASE="${BASE:-http://127.0.0.1:8080}"

[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; N=''; }
pass() { printf '%sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '%sFAIL%s %s\n' "$R" "$N" "$*"; }
info() { printf '     %s\n' "$*"; }

command -v curl >/dev/null 2>&1 || { fail "curl is missing"; exit 1; }

NAME="pb-upload-test-$$.wav"
TONE=$(mktemp /tmp/pb-upload-XXXXXX.wav)
python3 - "$TONE" <<'PY' 2>/dev/null || true
import math, struct, sys, wave
rate = 22050
with wave.open(sys.argv[1], "w") as handle:
    handle.setnchannels(1)
    handle.setsampwidth(2)
    handle.setframerate(rate)
    frames = bytearray()
    for i in range(rate // 2):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / rate)))
    handle.writeframes(bytes(frames))
PY
if [ ! -s "$TONE" ]; then
    fail "could not create a test file (python3 missing?)"
    exit 1
fi

echo "1. Upload"
answer=$(curl -fsS --max-time 60 -X POST "$BASE/api/library/upload?path=" -F "files=@$TONE;filename=$NAME" 2>/dev/null)
case "$answer" in
    *"$NAME"*) pass "the box accepted the upload" ;;
    "") fail "the upload failed (no answer)"
        info "is the API up? curl $BASE/api/health"; rm -f "$TONE"; exit 1 ;;
    *) fail "unexpected answer: $answer"; rm -f "$TONE"; exit 1 ;;
esac
rm -f "$TONE"

echo "2. Rescan"
curl -fsS --max-time 10 -X POST "$BASE/api/library/rescan" >/dev/null 2>&1 || true
ok=0
for _ in $(seq 1 20); do
    sleep 1
    state=$(curl -fsS --max-time 5 "$BASE/api/library/rescan" 2>/dev/null)
    case "$state" in
        *'"state": "idle"'*|*'"state":"idle"'*|*'"state": "finished"'*|*'"state":"finished"'*)
            ok=1; break ;;
    esac
done
if [ "$ok" = "1" ]; then pass "the rescan finished"; else fail "the rescan did not finish within 20 s"; fi

echo "3. Does the library list the file?"
if curl -fsS --max-time 10 "$BASE/api/library?path=" 2>/dev/null | grep -q "$NAME"; then
    pass "the file is in the library listing"
else
    fail "the file is not listed"
    info "check the log: tail -30 /home/phoniebox/phoniebox/logs/web.log"
fi

echo "4. Does MPD know the file?"
if command -v mpc >/dev/null 2>&1; then
    if mpc -h 127.0.0.1 -p 6600 listall 2>/dev/null | grep -q "$NAME"; then
        pass "MPD indexed it"
    else
        fail "MPD does not know the file"
        info "tail -30 /home/phoniebox/phoniebox/logs/mpd.log"
    fi
else
    info "SKIP: mpc is not installed"
fi

echo "5. Cleaning up"
curl -fsS --max-time 10 -X POST -H 'content-type: application/json' \
    -d "{\"path\": \"$NAME\", \"confirm\": true}" "$BASE/api/library/delete" >/dev/null 2>&1 \
    && pass "test file removed" \
    || { fail "could not remove the test file"; info "delete it by hand: /home/phoniebox/phoniebox/shared/audio/$NAME"; }
