#!/usr/bin/env bash
#
# hardware-tests/run.sh - the hardware checklist as a script.
#
# Run this ON THE PI. Every check prints PASS, FAIL or SKIP and says what to
# do next. It changes nothing except (with --upload) writing one test file
# into the music folder, which it deletes again.
#
#   sudo bash hardware-tests/run.sh                 # all read-only checks
#   bash hardware-tests/run.sh --upload             # + upload and rescan test
#   bash hardware-tests/run.sh --base http://127.0.0.1:8080
#
# Exit code: number of failed checks.

set -u

PB_HOME="${PB_HOME:-/home/phoniebox/phoniebox}"
BASE="${BASE:-http://127.0.0.1:8080}"
DO_UPLOAD=0
PASS=0
FAIL=0
SKIP=0

while [ $# -gt 0 ]; do
    case "$1" in
        --upload) DO_UPLOAD=1 ;;
        --base)   shift; BASE="${1:-$BASE}" ;;
        --base=*) BASE="${1#*=}" ;;
        --home)   shift; PB_HOME="${1:-$PB_HOME}" ;;
        --home=*) PB_HOME="${1#*=}" ;;
        -h|--help) sed -n '3,14p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 2 ;;
    esac
    shift
done

if [ -t 1 ]; then
    G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[34m'; N=$'\033[0m'
else
    G=''; R=''; Y=''; B=''; N=''
fi

pass() { PASS=$((PASS + 1)); printf '  %sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { FAIL=$((FAIL + 1)); printf '  %sFAIL%s %s\n' "$R" "$N" "$*"; }
skip() { SKIP=$((SKIP + 1)); printf '  %sSKIP%s %s\n' "$Y" "$N" "$*"; }
next() { printf '       -> %s\n' "$*"; }
head_() { printf '\n%s%s%s\n' "$B" "$*" "$N"; }

api() {
    # api <path> [curl args]
    local path="$1"
    shift
    curl -fsS --max-time 10 "$@" "$BASE$path" 2>/dev/null
}

have() { command -v "$1" >/dev/null 2>&1; }

head_ "0. What is this machine"
if [ -r /proc/device-tree/model ]; then
    pass "model: $(tr -d '\0' </proc/device-tree/model)"
else
    skip "not a Raspberry Pi (no /proc/device-tree/model) - most checks below will fail"
fi
if have dpkg; then
    karch=$(uname -m)
    uarch=$(dpkg --print-architecture)
    case "$karch" in
        aarch64) want=arm64 ;;
        armv7l)  want=armhf ;;
        *)       want="" ;;
    esac
    if [ -n "$want" ] && [ "$want" != "$uarch" ]; then
        fail "architecture mismatch: kernel $karch needs $want packages, userland is $uarch"
        next "flash the matching image; audio and GPIO will not work like this"
    else
        pass "architecture: kernel $karch / userland $uarch"
    fi
fi
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case "${VERSION_CODENAME:-}" in
        bookworm|trixie) pass "OS: ${PRETTY_NAME:-$VERSION_CODENAME}" ;;
        *) skip "OS ${PRETTY_NAME:-unknown} - this fork is tested on bookworm and trixie" ;;
    esac
fi

head_ "1. Services"
if have systemctl; then
    for unit in phoniebox-web.service mpd.service; do
        if systemctl is-active --quiet "$unit"; then
            pass "$unit is running"
        else
            fail "$unit is not running"
            next "sudo systemctl status $unit ; journalctl -u $unit -n 50"
        fi
    done
else
    skip "systemd not available"
fi

head_ "2. API"
if api /api/health >/dev/null; then
    pass "API answers at $BASE"
    api /api/info | head -c 400; echo
else
    fail "API does not answer at $BASE"
    next "check: sudo systemctl status phoniebox-web; tail -50 $PB_HOME/logs/web.log"
fi

head_ "3. SPI device"
if [ -e /dev/spidev0.0 ] && [ -e /dev/spidev0.1 ]; then
    pass "/dev/spidev0.0 and /dev/spidev0.1 exist"
else
    fail "SPI device nodes missing"
    config=/boot/firmware/config.txt
    [ -f "$config" ] || config=/boot/config.txt
    next "add dtparam=spi=on to $config and reboot (or sudo raspi-config)"
fi

head_ "4. RC522 version register (expects 0x91 or 0x92)"
if have python3 && [ -x "$PB_HOME/venv/bin/python" ]; then
    VERSION=$("$PB_HOME/venv/bin/python" - <<'PY' 2>&1
import sys
try:
    import spidev
except Exception as exc:  # noqa: BLE001
    print(f"NOSPI:{exc}")
    sys.exit(0)
spi = spidev.SpiDev()
try:
    spi.open(0, 0)
except Exception as exc:  # noqa: BLE001
    print(f"NOOPEN:{exc}")
    sys.exit(0)
spi.max_speed_hz = 1_000_000
# VersionReg = 0x37; a read is (0x37 << 1) | 0x80
answer = spi.xfer2([(0x37 << 1) | 0x80, 0x00])
spi.close()
print(f"0x{answer[1]:02X}")
PY
)
    case "$VERSION" in
        0x91|0x92)
            pass "VersionReg $VERSION - the RC522 answers over SPI"
            ;;
        NOOPEN:*|NOSPI:*)
            fail "SPI could not be opened: ${VERSION#*:}"
            next "the service user needs the spi group: groups phoniebox"
            ;;
        0x00|0xFF)
            fail "VersionReg $VERSION - the chip does not answer"
            next "check 3.3V (pin 1), GND (pin 6), and the SPI wires; 5V on VCC destroys the module"
            next "re-seat SDA->pin 24, SCK->pin 23, MOSI->pin 19, MISO->pin 21, RST->pin 22"
            ;;
        *)
            fail "unexpected VersionReg '$VERSION' (expected 0x91 or 0x92)"
            next "wrong chip or bad wiring - an MFRC522 clone should still answer 0x91/0x92"
            ;;
    esac
else
    skip "the venv python or python3 is missing"
fi

head_ "5. Reader as the app sees it"
READER=$(api /api/diagnostics | tr ',' '\n' | grep -A2 '"reader"' | tr '\n' ' ')
if [ -n "${READER:-}" ]; then
    printf '       %s\n' "$READER"
    pass "diagnostics returned reader status (see above)"
else
    skip "no reader block in diagnostics (is the API up?)"
fi

head_ "6. Audio output"
if have aplay; then
    cards=$(aplay -l 2>/dev/null | grep -c '^card')
    if [ "${cards:-0}" -gt 0 ]; then
        pass "$cards ALSA card(s) present"
        aplay -l 2>/dev/null | grep '^card' | sed 's/^/       /'
    else
        fail "no ALSA sound card"
        next "jack: dtparam=audio=on in config.txt; USB: is the speaker plugged in?;"
        next "I2S: dtoverlay=max98357a + dtoverlay=i2s-mmap, and reboot"
    fi
else
    skip "aplay is missing (install alsa-utils)"
fi
if have mpc; then
    if mpc -h 127.0.0.1 -p 6600 status >/dev/null 2>&1; then
        pass "MPD answers"
    else
        fail "MPD does not answer on 127.0.0.1:6600"
        next "tail -50 $PB_HOME/logs/mpd.log"
    fi
fi

if [ "$DO_UPLOAD" = "1" ]; then
    head_ "7. Upload and rescan (writes one test file)"
    if [ -d "$PB_HOME/shared/audio" ]; then
        tmpfile=$(mktemp)
        # A tiny but valid WAV so MPD can index it.
        printf 'RIFF' >"$tmpfile"
        if api "/api/library/upload?path=" -X POST -F "files=@$tmpfile;filename=pb-test.wav" >/dev/null; then
            pass "upload accepted"
            api /api/library/rescan -X POST >/dev/null || true
            sleep 3
            if api /api/library/rescan | grep -q 'idle\|finished'; then
                pass "rescan finished"
            else
                fail "rescan did not finish in 3 s"
                next "check $PB_HOME/logs/mpd.log"
            fi
            if api "/api/library?path=" | grep -q 'pb-test.wav'; then
                pass "the uploaded file is in the library"
            else
                fail "the uploaded file is not listed"
            fi
            api /api/library/delete -X POST -H 'content-type: application/json' \
                -d '{"path": "pb-test.wav", "confirm": true}' >/dev/null \
                && pass "test file removed again" \
                || { fail "could not remove the test file"; next "delete $PB_HOME/shared/audio/pb-test.wav by hand"; }
        else
            fail "upload rejected"
            next "check the API answer above; is the parent PIN set?"
        fi
        rm -f "$tmpfile"
    else
        fail "$PB_HOME/shared/audio does not exist"
    fi
fi

head_ "Summary"
printf '  %sPASS %d%s   %sFAIL %d%s   %sSKIP %d%s\n' "$G" "$PASS" "$N" "$R" "$FAIL" "$N" "$Y" "$SKIP" "$N"
if [ "$FAIL" -gt 0 ]; then
    printf '  Fix the FAIL lines above first; docs/HARDWARE-TEST-CHECKLIST.md has the wiring table.\n'
else
    printf '  Everything checked here passed. Still to do by hand: play a card, lift it in hold mode,\n'
    printf '  and the resume-after-reboot test in docs/HARDWARE-TEST-CHECKLIST.md.\n'
fi
exit "$FAIL"
