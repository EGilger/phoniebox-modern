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
import time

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
    # The reset pulse confirmed on the Pi 4: RST (BCM 25, physical pin 22) low
    # for 100 ms, then high for 100 ms. Done first, exactly as the app does it.
    gpio_note = "skipped (no GPIO library)"
    try:
        import lgpio

        handle = lgpio.gpiochip_open(0)
        lgpio.gpio_claim_output(handle, 25, 1)
        lgpio.gpio_write(handle, 25, 0)
        time.sleep(0.1)
        lgpio.gpio_write(handle, 25, 1)
        time.sleep(0.1)
        lgpio.gpio_free(handle, 25)
        lgpio.gpiochip_close(handle)
        gpio_note = "RST (BCM 25) pulsed low 100 ms, high 100 ms"
    except Exception as exc:  # noqa: BLE001
        gpio_note = f"not pulsed: {exc} - the chip may still answer after a soft reset"
    print(f"RESET:{gpio_note}")
    # VersionReg (0x37): a read frame is (reg << 1) | 0x80 = 0xEE, then 0x00.
    values = [spi.xfer2([0xEE, 0x00])[1] for _ in range(5)]

    def write(reg, value):
        spi.xfer2([(reg << 1) & 0x7E, value & 0xFF])

    def read(reg):
        return spi.xfer2([((reg << 1) & 0x7E) | 0x80, 0])[1]

    def set_bits(reg, mask):
        write(reg, read(reg) | mask)

    def clear_bits(reg, mask):
        write(reg, read(reg) & (~mask & 0xFF))

    # Minimal bring-up, in the datasheet order, so a card can be tried right
    # here without the app: soft reset, timer, mode, antenna on.
    write(0x01, 0x0F)                      # CommandReg = SoftReset
    for _ in range(50):
        time.sleep(0.002)
        if not read(0x01) & 0x10:
            break
    write(0x2A, 0x8D)                      # TModeReg: auto-start, stop at frame end
    write(0x2B, 0x3E)                      # TPrescalerReg
    write(0x2C, 30)                        # TReloadReg low
    write(0x15, 0x40)                      # TxASKReg: 100 % ASK
    write(0x11, 0x3D)                      # ModeReg: CRC preset 0x6363
    set_bits(0x14, 0x03)                   # TxControlReg: antenna on
    time.sleep(0.05)
    antenna = "on" if read(0x14) & 0x03 else "OFF (the coil is dead: check 3.3 V and the RST line)"

    # Hold a card on the reader and wait up to 8 s for REQA to be answered.
    found = ""
    for _ in range(160):
        write(0x02, 0x31)                  # ComIEnReg: RxIRq + IdleIRq + TimerIRq
        write(0x04, 0x7F)                  # clear the interrupt flags
        set_bits(0x0A, 0x80)               # FlushBuffer
        write(0x01, 0x00)                  # Idle
        write(0x0D, 0x07)                  # BitFramingReg: 7-bit short frame
        write(0x09, 0x26)                  # FIFO: REQA
        write(0x01, 0x0C)                  # TTransceive
        set_bits(0x0D, 0x80)               # StartSend
        set_bits(0x2A, 0x80)               # timer start
        irq = 0
        for _ in range(200):
            irq = read(0x04)
            if irq & 0x31:
                break
            time.sleep(0.001)
        clear_bits(0x0D, 0x80)
        clear_bits(0x2A, 0x80)
        if irq & 0x20 and not read(0x06) & 0x1B:
            found = "yes"
            break
        time.sleep(0.05)
    if found:
        # Anticollision: ask for the UID and print it.
        write(0x0E, 0x80)                  # CollReg: values after collision
        write(0x0D, 0x00)
        set_bits(0x0A, 0x80)
        write(0x01, 0x00)
        write(0x09, 0x93)
        write(0x09, 0x20)
        write(0x01, 0x0C)
        set_bits(0x0D, 0x80)
        set_bits(0x2A, 0x80)
        for _ in range(200):
            irq = read(0x04)
            if irq & 0x31:
                break
            time.sleep(0.001)
        clear_bits(0x0D, 0x80)
        clear_bits(0x2A, 0x80)
        length = read(0x0A) & 0x7F
        data = [read(0x09) for _ in range(length)]
        if len(data) == 5 and data[0] ^ data[1] ^ data[2] ^ data[3] == data[4]:
            found = "uid:" + "".join(f"{b:02X}" for b in data[:4])
        else:
            found = "uid:unreadable"
finally:
    spi.close()
print("ANTENNA:" + antenna)
print("CARD:" + found)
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
        printf '%s\n' "$RESULT" | sed -n 's/^RESET:/     reset: /p'
        printf '%s\n' "$RESULT" | sed -n 's/^ANTENNA:/     antenna: /p'
        card=$(printf '%s\n' "$RESULT" | sed -n 's/^CARD://p')
        values=$(printf '%s\n' "$RESULT" | sed -n 's/^VALUES://p')
        echo "     five reads: $values"
        first="${values%%,*}"
        if [ "$first" = "0x91" ] || [ "$first" = "0x92" ]; then
            pass "VersionReg $first - the RC522 answers"
            case "$values" in
                *0x00*|*0xFF*) hint "some reads were unstable - check the wire lengths and solder joints" ;;
            esac
            case "$card" in
                uid:*)
                    pass "a card answered: UID ${card#uid:}"
                    echo
                    echo "Next: open the web UI, Test mode, and scan that card. If the app still"
                    echo "      sees nothing while this script does, the app is not running this"
                    echo "      version: restart it (sudo systemctl restart phoniebox-web)."
                    ;;
                *)
                    hint "no card answered within 8 s: hold a MIFARE/NTAG card flat on the"
                    hint "coil (1-2 mm, not through a wallet), and check the antenna line above"
                    hint "a Suica/FeliCa card is never read by an RC522 - use a MIFARE card"
                    ;;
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
                hint "check SDA->pin 24, SCK->pin 23, MOSI->pin 19, MISO->pin 21, RST->pin 22 (BCM 25)"
                hint "next check: sudo bash hardware-tests/spi-check.sh, then re-run this script"
                hint "press the module gently onto the header - a loose 3.3V pin is the usual cause"
                hint "next check: a multimeter between pin 1 (3.3V) and pin 6 (GND) on the module"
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
