#!/usr/bin/env bash
#
# spi-check.sh - is SPI enabled, and can the service user use it?
#
#   bash hardware-tests/spi-check.sh

set -u
[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; N=''; }
pass() { printf '%sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '%sFAIL%s %s\n' "$R" "$N" "$*"; }
info() { printf '     %s\n' "$*"; }

echo "SPI check"

CONFIG=""
for candidate in /boot/firmware/config.txt /boot/config.txt; do
    [ -f "$candidate" ] && CONFIG="$candidate" && break
done
if [ -z "$CONFIG" ]; then
    fail "no config.txt found (looked in /boot/firmware and /boot)"
    exit 1
fi
info "boot config: $CONFIG"

if grep -Eq '^[[:space:]]*dtparam=spi=on' "$CONFIG"; then
    pass "dtparam=spi=on is in the boot config"
else
    fail "dtparam=spi=on is missing"
    info "add it to $CONFIG and reboot, or use: sudo raspi-config -> Interface Options -> SPI"
fi

for node in /dev/spidev0.0 /dev/spidev0.1; do
    if [ -e "$node" ]; then
        owner=$(stat -c '%U:%G %a' "$node" 2>/dev/null || echo '?')
        pass "$node exists ($owner)"
    else
        fail "$node does not exist - a reboot is usually needed after enabling SPI"
    fi
done

if id phoniebox >/dev/null 2>&1; then
    groups=$(id -nG phoniebox)
    case " $groups " in
        *" spi "*) pass "the user phoniebox is in the spi group" ;;
        *) fail "the user phoniebox is not in the spi group"
           info "sudo usermod -aG spi phoniebox && sudo systemctl restart phoniebox-web" ;;
    esac
else
    info "SKIP: there is no user phoniebox on this box"
fi

if [ -e /etc/udev/rules.d/99-phoniebox-spi.rules ]; then
    pass "udev rule for /dev/spidev* is installed"
else
    info "note: no udev rule; SPI is then only usable by root and the spi group"
fi

echo
echo "If every line is PASS, run: sudo bash hardware-tests/rc522-version.sh"
