#!/usr/bin/env bash
# Shared shell helpers for the phoniebox installer.
#
# Everything here is POSIX-ish bash 5 (Raspberry Pi OS ships bash 5.2) and
# never uses `set -e` implicitly: the installer decides what is fatal.

PB_INSTALLER_VERSION="0.1.0"

# ---------------------------------------------------------------- colours
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RESET=$'\033[0m'; C_RED=$'\033[31m'; C_GREEN=$'\033[32m'
    C_YELLOW=$'\033[33m'; C_BLUE=$'\033[34m'; C_BOLD=$'\033[1m'
else
    C_RESET=''; C_RED=''; C_GREEN=''; C_YELLOW=''; C_BLUE=''; C_BOLD=''
fi

FAILURES=0
WARNINGS=0
LOG_FILE="${LOG_FILE:-}"

_log() {
    # Write to the log file when one is open, and always to stderr for warnings.
    if [ -n "$LOG_FILE" ] && [ -w "$LOG_FILE" ]; then
        printf '%s\n' "$*" >>"$LOG_FILE"
    fi
}

say()  { printf '%s\n' "$*"; _log "$*"; }
step() { printf '\n%s==>%s %s%s%s\n' "$C_BLUE" "$C_RESET" "$C_BOLD" "$*" "$C_RESET"; _log "==> $*"; }
info() { printf '    %s\n' "$*"; _log "    $*"; }
ok()   { printf '    %sOK%s   %s\n' "$C_GREEN" "$C_RESET" "$*"; _log "    OK   $*"; }
warn() { WARNINGS=$((WARNINGS + 1)); printf '    %sWARN%s %s\n' "$C_YELLOW" "$C_RESET" "$*"; _log "    WARN $*"; }
fail() { FAILURES=$((FAILURES + 1)); printf '    %sFAIL%s %s\n' "$C_RED" "$C_RESET" "$*"; _log "    FAIL $*"; }
die()  { printf '\n%sError:%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; _log "ERROR $*"; exit 1; }

# ------------------------------------------------------------------ checks
require_root() {
    if [ "$(id -u)" -ne 0 ]; then
        die "run this with sudo (it installs packages and writes to /boot/firmware)"
    fi
}

# OS codename from /etc/os-release; empty when unknown.
os_codename() {
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        printf '%s' "${VERSION_CODENAME:-}"
    fi
}

os_id() {
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        printf '%s' "${ID:-}"
    fi
}

check_os() {
    local codename id
    codename=$(os_codename)
    id=$(os_id)
    case "$codename" in
        bookworm|trixie)
            ok "OS: $id $codename" ;;
        bullseye)
            fail "Debian bullseye is too old (Python 3.9, no NetworkManager by default). Flash bookworm or trixie." ;;
        "")
            fail "cannot read /etc/os-release - is this Raspberry Pi OS?" ;;
        *)
            warn "untested OS release '$codename' (this fork is tested on bookworm and trixie)" ;;
    esac
}

# The classic Pi 4 mistake: 64-bit kernel with a 32-bit userland (or the
# reverse) gives a Python that cannot load the ARM libraries apt installed.
check_arch() {
    local kernel_arch userland_arch
    kernel_arch=$(uname -m)
    if command -v dpkg >/dev/null 2>&1; then
        userland_arch=$(dpkg --print-architecture 2>/dev/null || true)
    else
        userland_arch=""
    fi

    case "$kernel_arch" in
        aarch64)  local want="arm64" ;;
        armv7l)   local want="armhf" ;;
        armv6l)   local want="armhf" ;;
        *)        local want="" ;;
    esac

    if [ -z "$userland_arch" ]; then
        warn "cannot determine the userland architecture (dpkg missing)"
        return
    fi
    if [ -z "$want" ]; then
        warn "unrecognised kernel architecture '$kernel_arch' - continuing, but this is not a Raspberry Pi"
        return
    fi
    if [ "$want" != "$userland_arch" ]; then
        fail "architecture mismatch: kernel is $kernel_arch (needs $want packages) but the userland is $userland_arch."
        info "This happens when a 64-bit kernel is combined with a 32-bit image (or vice versa)."
        info "Fix: flash the matching image (Raspberry Pi OS Lite $([ "$want" = arm64 ] && echo '64-bit' || echo '32-bit')),"
        info "     or set arm_64bit=0 in config.txt, then run this installer again."
        return
    fi
    ok "architecture: kernel $kernel_arch / userland $userland_arch"
}

# Path of the boot config, handling bookworm's move to /boot/firmware.
boot_config_path() {
    if [ -f /boot/firmware/config.txt ]; then
        printf '/boot/firmware/config.txt'
    elif [ -f /boot/config.txt ]; then
        printf '/boot/config.txt'
    else
        printf ''
    fi
}

check_spi() {
    local config device
    config=$(boot_config_path)
    if [ -z "$config" ]; then
        fail "no config.txt found at /boot/firmware/config.txt or /boot/config.txt"
        return
    fi
    if [ -e /dev/spidev0.0 ] && [ -e /dev/spidev0.1 ]; then
        ok "SPI already enabled (/dev/spidev0.0 present)"
    elif grep -Eq '^[[:space:]]*dtparam=spi=on' "$config" 2>/dev/null; then
        warn "SPI is enabled in $config but /dev/spidev0.0 does not exist yet - a reboot is needed"
    else
        warn "SPI is not enabled; the installer will add dtparam=spi=on to $config (reboot required)"
    fi
    info "boot config: $config"
}

check_disk() {
    local avail_kb
    avail_kb=$(df -Pk / | awk 'NR==2 {print $4}')
    if [ -z "$avail_kb" ]; then
        warn "cannot read free space on /"
        return
    fi
    if [ "$avail_kb" -lt 1048576 ]; then
        fail "only $((avail_kb / 1024)) MB free on / - at least 1 GB is needed"
    else
        ok "free space on /: $((avail_kb / 1024)) MB"
    fi
}

check_network() {
    local host
    host="${PB_NET_CHECK_HOST:-deb.debian.org}"
    if getent hosts "$host" >/dev/null 2>&1 || ping -c1 -W3 "$host" >/dev/null 2>&1; then
        ok "network: $host reachable"
    else
        fail "cannot reach $host - connect the Pi to the network, or pass --offline to skip package installs"
    fi
}

# Which Python the venv will be built from - the user asked to see this.
check_python() {
    local version major minor
    if ! command -v python3 >/dev/null 2>&1; then
        fail "python3 is not installed"
        return
    fi
    version=$(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:3])))' 2>/dev/null)
    if [ -z "$version" ]; then
        fail "python3 is present but cannot report its version"
        return
    fi
    major=${version%%.*}
    minor=$(printf '%s' "$version" | cut -d. -f2)
    if [ "$major" -lt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -lt 9 ]; }; then
        fail "Python $version is too old - this app needs 3.9 or newer (bookworm has 3.11, trixie 3.13)"
    elif [ "$major" -eq 3 ] && [ "$minor" -ge 13 ]; then
        ok "venv Python: $version (the system python3, used only to create the virtualenv)"
        info "  trixie ships 3.13 - spidev and lgpio are built inside the venv, not system-wide"
    else
        ok "venv Python: $version (the system python3, used only to create the virtualenv)"
    fi
    if ! python3 -c 'import venv' >/dev/null 2>&1; then
        warn "python3-venv is missing - the installer will add it"
    fi
}

# Warn only: a default password is a bad idea, not a broken install.
check_samba_password() {
    if [ "${SAMBA_ENABLED:-true}" = "true" ] && [ "${SAMBA_PASSWORD:-}" = "ChangeMe123" ]; then
        warn "the Samba password is still the documented default 'ChangeMe123'"
        info "  change it in the web UI (Settings) or in installer/templates/install.example.yaml"
    else
        ok "Samba password is not the default"
    fi
}

check_networkmanager() {
    if command -v nmcli >/dev/null 2>&1; then
        ok "NetworkManager: nmcli present"
    else
        warn "NetworkManager (nmcli) not installed - the Wi-Fi page of the web UI will be disabled"
    fi
}

# -------------------------------------------------------------------- misc
# Idempotently ensure a line is present in the boot config.
ensure_boot_line() {
    local config="$1" line="$2" comment="${3:-}"
    [ -f "$config" ] || return 1
    if grep -qxF "$line" "$config"; then
        return 0
    fi
    if [ -n "$comment" ] && ! grep -qF "$comment" "$config"; then
        printf '\n%s\n' "$comment" >>"$config"
    fi
    printf '%s\n' "$line" >>"$config"
}

# Comment out a boot config line (e.g. dtparam=audio=on when using I2S).
disable_boot_line() {
    local config="$1" pattern="$2"
    [ -f "$config" ] || return 1
    grep -Eq "^[[:space:]]*${pattern}" "$config" || return 0
    sed -i -E "s|^[[:space:]]*(${pattern}.*)$|# disabled by phoniebox: \1|" "$config"
}

# Is a package installed?
pkg_installed() {
    dpkg -s "$1" >/dev/null 2>&1
}

# Install only the missing packages - keeps re-runs fast.
apt_install_missing() {
    local missing=()
    local pkg
    for pkg in "$@"; do
        pkg_installed "$pkg" || missing+=("$pkg")
    done
    if [ ${#missing[@]} -eq 0 ]; then
        info "all packages already installed"
        return 0
    fi
    info "installing: ${missing[*]}"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}" \
        || return 1
}

# Put the service user in the groups it needs to reach the hardware.
# Run on every install, not only when the user is created: a re-run is how a
# box that was installed before a package existed (spi, gpio, audio) gets fixed.
add_user_groups() {
    local user="$1"
    # Audio playback needs the audio group; the reader needs spi/gpio.
    for group in audio spi gpio i2c plugdev; do
        getent group "$group" >/dev/null 2>&1 || continue
        if id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qx "$group"; then
            continue
        fi
        usermod -aG "$group" "$user" && info "added $user to the $group group"
    done
    return 0
}

# Create a system user with a home directory, if it does not exist yet.
ensure_user() {
    local user="$1" home="$2"
    if ! id "$user" >/dev/null 2>&1; then
        useradd --system --create-home --home-dir "$home" --shell /usr/sbin/nologin "$user" \
            || return 1
    fi
    add_user_groups "$user"
    return 0
}

# Render a template: replaces @@KEY@@ placeholders from the environment.
render_template() {
    local source="$1" target="$2"
    shift 2
    local content
    content=$(cat "$source") || return 1
    local pair key value
    for pair in "$@"; do
        key="${pair%%=*}"
        value="${pair#*=}"
        content="${content//@@${key}@@/$value}"
    done
    printf '%s\n' "$content" >"$target"
}

confirm() {
    local question="$1" default="${2:-n}" answer
    if [ "${ASSUME_YES:-0}" = "1" ]; then
        return 0
    fi
    if [ ! -t 0 ]; then
        # Not a terminal (cron, CI): take the default.
        [ "$default" = "y" ]
        return
    fi
    printf '%s [%s] ' "$question" "$([ "$default" = y ] && echo 'Y/n' || echo 'y/N')"
    read -r answer
    answer="${answer:-$default}"
    case "$answer" in
        y|Y|yes|YES) return 0 ;;
        *) return 1 ;;
    esac
}

in_tmux() {
    [ -n "${TMUX:-}" ]
}

summary() {
    say ""
    if [ "$FAILURES" -gt 0 ]; then
        say "${C_RED}${FAILURES} check(s) failed${C_RESET}, ${WARNINGS} warning(s)."
        return 1
    fi
    if [ "$WARNINGS" -gt 0 ]; then
        say "${C_GREEN}All checks passed${C_RESET} with ${WARNINGS} warning(s)."
    else
        say "${C_GREEN}All checks passed.${C_RESET}"
    fi
    return 0
}
