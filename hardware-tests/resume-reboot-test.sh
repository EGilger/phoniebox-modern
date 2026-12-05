#!/usr/bin/env bash
#
# resume-reboot-test.sh - does a resume card really continue after a power cut?
#
# The one behaviour that cannot be tested on a laptop. It drives the running
# box through the API in three stages, so a reboot in between is safe.
#
#   bash hardware-tests/resume-reboot-test.sh start A1B2C3D4
#       -> swipes the card, plays ~20 s, shows the saved position
#   sudo reboot
#   bash hardware-tests/resume-reboot-test.sh after-reboot A1B2C3D4
#       -> shows the position that survived, then swipes the card again
#   bash hardware-tests/resume-reboot-test.sh check A1B2C3D4
#       -> compares the two positions and prints PASS or FAIL
#
# The card must be an audiobook-style card: resume = "Continue where it stopped".

set -u
BASE="${BASE:-http://127.0.0.1:8080}"
STAGE="${1:-}"
UID_="${2:-}"

[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; N=''; }
pass() { printf '%sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '%sFAIL%s %s\n' "$R" "$N" "$*"; }
info() { printf '     %s\n' "$*"; }

usage() {
    sed -n '3,17p' "$0"
    exit 2
}

[ -n "$STAGE" ] && [ -n "$UID_" ] || usage
command -v curl >/dev/null 2>&1 || { fail "curl is missing"; exit 1; }

STATE_FILE="${TMPDIR:-/tmp}/phoniebox-resume-test.json"

api_get() { curl -fsS --max-time 10 "$BASE$1" 2>/dev/null; }
api_post() {
    curl -fsS --max-time 15 -X POST -H 'content-type: application/json' \
        -d "${2:-{\}}" "$BASE$1" 2>/dev/null
}

position_of() {
    # Extract track_index and position from /api/cards/{uid}.
    api_get "/api/cards/$UID_" | tr -d '\n' | sed -n 's/.*"progress": *{[^}]*"track_index": *\([0-9]*\).*"position": *\([0-9.]*\).*/\1 \2/p'
}

case "$STAGE" in
    start)
        if ! api_get /api/health >/dev/null; then
            fail "the API does not answer at $BASE"
            info "is phoniebox-web running? sudo systemctl status phoniebox-web"
            exit 1
        fi
        card=$(api_get "/api/cards/$UID_")
        if [ -z "$card" ]; then
            fail "card $UID_ is not registered"
            info "assign it to a folder in the web UI first (Cards page)"
            exit 1
        fi
        case "$card" in
            *'"resume": "resume"'*|*'"resume":"resume"'*) : ;;
            *)
                fail "card $UID_ is set to restart, not resume"
                info "set 'Where to start' to 'Continue where it stopped' on the card"
                exit 1
                ;;
        esac
        info "swiping $UID_…"
        api_post /api/test/card "{\"uid\": \"$UID_\"}" >/dev/null
        info "playing for 20 seconds - leave the card on the reader if it is a hold card"
        sleep 20
        pos=$(position_of)
        if [ -z "$pos" ]; then
            fail "no saved position yet"
            exit 1
        fi
        printf '{"uid": "%s", "track_index": %s, "position": %s}\n' "$UID_" $pos >"$STATE_FILE"
        pass "position before reboot: track ${pos% *}, $(printf '%.1f' "${pos#* }") s"
        echo
        echo "Now pull the power, or run: sudo reboot"
        echo "Then: bash hardware-tests/resume-reboot-test.sh after-reboot $UID_"
        ;;
    after-reboot)
        pos=$(position_of)
        if [ -z "$pos" ]; then
            fail "no saved position after the reboot"
            info "the file config/progress.json should hold an entry for $UID_"
            exit 1
        fi
        pass "position survived the reboot: track ${pos% *}, $(printf '%.1f' "${pos#* }") s"
        saved=$(sed -n 's/.*"position": *\([0-9.]*\).*/\1/p' "$STATE_FILE" 2>/dev/null)
        now=$(echo "$pos" | cut -d' ' -f2)
        if [ -n "$saved" ]; then
            info "before the reboot it was $(printf '%.1f' "$saved") s"
        fi
        echo
        info "swiping the card again - playback should continue, not start over"
        api_post /api/test/card "{\"uid\": \"$UID_\"}" >/dev/null
        sleep 3
        status=$(api_get /api/player)
        echo "$status" | head -c 400; echo
        echo
        echo "Then: bash hardware-tests/resume-reboot-test.sh check $UID_"
        ;;
    check)
        [ -f "$STATE_FILE" ] || { fail "run 'start' first"; exit 1; }
        saved=$(sed -n 's/.*"position": *\([0-9.]*\).*/\1/p' "$STATE_FILE")
        saved_track=$(sed -n 's/.*"track_index": *\([0-9]*\).*/\1/p' "$STATE_FILE")
        status=$(api_get /api/player)
        elapsed=$(echo "$status" | tr -d '\n' | sed -n 's/.*"elapsed": *\([0-9.]*\).*/\1/p')
        track=$(echo "$status" | tr -d '\n' | sed -n 's/.*"track_index": *\([0-9]*\).*/\1/p')
        if [ -z "$elapsed" ]; then
            fail "could not read the player status"
            exit 1
        fi
        info "before: track $saved_track at ${saved} s"
        info "now:    track $track at ${elapsed} s"
        if [ "${track:-0}" -ne "${saved_track:-0}" ]; then
            fail "a different track is playing - the resume position was not used"
            exit 1
        fi
        # Allow a few seconds of playback since the swipe.
        if awk "BEGIN { exit !($elapsed >= $saved - 1 && $elapsed <= $saved + 30) }"; then
            pass "playback continued from the saved position"
        else
            fail "playback did not continue from ${saved} s (it is at ${elapsed} s)"
            info "check that the card's resume setting is 'Continue where it stopped'"
        fi
        rm -f "$STATE_FILE"
        ;;
    *)
        usage
        ;;
esac
