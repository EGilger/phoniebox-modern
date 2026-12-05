#!/usr/bin/env bash
#
# Remove phoniebox-modern. Your music and settings are kept unless --purge.
#
#   sudo installer/uninstall.sh           stop and remove services + share
#   sudo installer/uninstall.sh --purge   also delete venv and config
#   sudo installer/uninstall.sh --purge-all   delete the whole install folder

set -u
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/common.sh
. "$HERE/lib/common.sh"

PB_HOME="${PB_HOME:-/home/phoniebox/phoniebox}"
PURGE=0
PURGE_ALL=0

while [ $# -gt 0 ]; do
    case "$1" in
        --purge)     PURGE=1 ;;
        --purge-all) PURGE=1; PURGE_ALL=1 ;;
        --home)      shift; PB_HOME="${1:-}" ;;
        --home=*)    PB_HOME="${1#*=}" ;;
        -h|--help)   sed -n '3,9p' "$0"; exit 0 ;;
        *)           die "unknown option '$1'" ;;
    esac
    shift
done

require_root

step "Stopping services"
for unit in phoniebox-web.service mpd.service; do
    if systemctl list-unit-files | grep -q "^$unit"; then
        systemctl disable --now "$unit" >/dev/null 2>&1 && ok "stopped $unit"
        rm -f "/etc/systemd/system/$unit"
    fi
done
systemctl daemon-reload
ok "systemd reloaded"

step "Removing the Samba share"
rm -f /etc/samba/smb.conf.d/phoniebox.conf
if grep -q 'phoniebox-modern shares' /etc/samba/smb.conf 2>/dev/null; then
    sed -i '/# phoniebox-modern shares/d; /include = \/etc\/samba\/smb\.conf\.d\/\*\.conf/d' /etc/samba/smb.conf
fi
systemctl restart smbd >/dev/null 2>&1 || true
ok "share removed (the Samba user is kept - remove it with: sudo smbpasswd -x <user>)"

step "Removing the SPI udev rule"
rm -f /etc/udev/rules.d/99-phoniebox-spi.rules
udevadm control --reload-rules 2>/dev/null || true
ok "udev rule removed (the boot config keeps dtparam=spi=on; remove it by hand if you want)"

if [ "$PURGE" = "1" ]; then
    step "Deleting generated files (your music is kept)"
    rm -rf "$PB_HOME/venv" "$PB_HOME/config"
    ok "removed venv and config"
fi

if [ "$PURGE_ALL" = "1" ]; then
    if [ -d "$PB_HOME/shared/audio" ] && [ -n "$(ls -A "$PB_HOME/shared/audio" 2>/dev/null)" ]; then
        if confirm "$PB_HOME/shared/audio still contains music. Delete it as well?" n; then
            rm -rf "$PB_HOME"
            ok "removed $PB_HOME"
        else
            info "kept $PB_HOME/shared"
        fi
    else
        rm -rf "$PB_HOME"
        ok "removed $PB_HOME"
    fi
fi

say ""
say "Uninstalled. Reinstall any time with: sudo installer/install.sh"
