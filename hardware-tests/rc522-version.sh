#!/usr/bin/env bash
#
# rc522-version.sh - is the RC522 wired and answering over SPI?
#
# Prints PASS when VersionReg reads 0x91 or 0x92. Anything else is a wiring,
# power or SPI problem; the hints below say which.
#
#   sudo bash hardware-tests/rc522-version.sh
#   sudo bash hardware-tests/rc522-version.sh --bus 0 --device 0

set -u
BUS=0
DEVICE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --bus) shift; BUS="${1:-0}" ;;
        --device) shift; DEVICE="${1:-0}" ;;
        -h|--help) sed -n '3,9p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 2 ;;
    esac
    shift
done

[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; N=''; }
pass() { printf '%sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '%sFAIL%s %s\n' "$R" "$N" "$*"; }
hint() { printf '     %s->%s %s\n' "$Y" "$N" "$*"; }

echo "RC522 check on /dev/spidev$BUS.$DEVICE"

if [ ! -e "/dev/spidev$BUS.$DEVICE" ]; then
    fail "/dev/spidev$BUS.$DEVICE does not exist - SPI is not enabled"
    hint "add dtparam=spi=on to /boot/firmware/config.txt (or /boot/config.txt) and reboot"
    exit 1
fi
pass "SPI device node exists"

PY=""
for candidate in /home/phoniebox/phoniebox/venv/bin/python python3; do
    if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
done
if [ -z "$PY" ]; then
    fail "no python found"
    exit 1
fi
if ! "$PY" -c 'import spidev' >/dev/null 2>&1; then
    fail "the python-spidev module is missing"
    hint "install the app first (installer/install.sh) or: sudo apt install python3-spidev"
    exit 1
fi

RESULT=$("$PY" - "$BUS" "$DEVICE" <<'PY' 2>&1
import sys
import spidev

bus, device = int(sys.argv[1]), int(sys.argv[2])
spi = spidev.SpiDev()
try:
    spi.open(bus, device)
except Exception as exc:  # noqa: BLE001
    print(f"OPEN_ERROR:{exc}")
    raise SystemExit(0)
spi.max_speed_hz = 1_000_000
spi.mode = 0
try:
    # VersionReg (0x37): a read frame is (reg << 1) | 0x80.
    values = [spi.xfer2([(0x37 << 1) | 0x80, 0x00])[1] for _ in range(5)]
finally:
    spi.close()
print("VALUES:" + ",".join(f"0x{v:02X}" for v in values))
PY
)

case "$RESULT" in
    OPEN_ERROR:*)
        fail "SPI could not be opened: ${RESULT#OPEN_ERROR:}"
        hint "run as root, or add the user to the spi group: sudo usermod -aG spi \$USER"
        exit 1
        ;;
    VALUES:*)
        values="${RESULT#VALUES:}"
        echo "     five reads: $values"
        first="${values%%,*}"
        if [ "$first" = "0x91" ] || [ "$first" = "0x92" ]; then
            pass "VersionReg $first - the RC522 answers"
            case "$values" in
                *0x00*|*0xFF*) hint "some reads were unstable - check the wire lengths and solder joints" ;;
            esac
            echo
            echo "Next: open the web UI, Test mode, and scan a card. A MIFARE or NTAG card"
            echo "      shows its UID there. A FeliCa card (Suica) will show nothing - the"
            echo "      RC522 does not speak FeliCa."
            exit 0
        fi
        fail "VersionReg $first is not 0x91/0x92"
        case "$first" in
            0x00|0xFF)
                hint "the chip does not answer: check 3.3V on pin 1 (never 5V), GND on pin 6"
                hint "check SDA->pin 24, SCK->pin 23, MOSI->pin 19, MISO->pin 21, RST->pin 22"
                hint "press the module gently onto the header - a loose 3.3V pin is the usual cause"
                ;;
            *)
                hint "an MFRC522 clone still answers 0x91 or 0x92; another value suggests a different chip"
                hint "or a mis-wired MISO line"
                ;;
        esac
        exit 1
        ;;
    *)
        fail "unexpected answer from the SPI test: $RESULT"
        exit 1
        ;;
esac
