#!/usr/bin/env bash
#
# phoniebox-modern installer
#
#   sudo installer/install.sh                    interactive
#   sudo installer/install.sh --check            checks only, changes nothing
#   sudo installer/install.sh --config box.yaml  unattended, from a config file
#   sudo installer/install.sh --yes              accept all defaults, no prompts
#
# Safe to run again: it repairs what is missing and never touches
# config/, shared/audio/ or shared/playlists/ unless you ask it to.

set -u

HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd -- "$HERE/.." && pwd)

# shellcheck source=lib/common.sh
. "$HERE/lib/common.sh"
# shellcheck source=lib/config-keys.sh
. "$HERE/lib/config-keys.sh"

ASSUME_YES=0
CHECK_ONLY=0
OFFLINE=0
CONFIG_FILE=""
RESET_CONFIG=0
SKIP_SAMBA=0
SKIP_MDNS=0
WIPE=0
WIPE_MUSIC=0

usage() {
    cat <<'EOF'
Usage: sudo installer/install.sh [options]

  --check             run the pre-flight checks and exit (no changes)
  --config FILE       read answers from a YAML file (see installer/templates/install.example.yaml)
  --yes               non-interactive: take the defaults for anything not answered
  --offline           do not install apt packages (assume they are present)
  --reset-config      copy the settings templates over config/ (a backup is written first)
  --wipe              delete config/, logs/ and the venv first: a clean install.
                      shared/audio and shared/playlists are kept unless --wipe-music
  --no-samba          do not configure the Samba music share
  --no-mdns           do not set the hostname / enable avahi
  --wipe-music        with --wipe: delete the music library too (asks first)
  --home DIR          install to DIR (default /home/phoniebox/phoniebox)
  -h, --help          this text

Exit codes: 0 ok, 1 pre-flight checks failed, 2 installation error.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --check)        CHECK_ONLY=1 ;;
        --yes|-y)       ASSUME_YES=1 ;;
        --offline)      OFFLINE=1 ;;
        --reset-config) RESET_CONFIG=1 ;;
        --no-samba)     SKIP_SAMBA=1 ;;
        --no-mdns)      SKIP_MDNS=1 ;;
        --wipe)         WIPE=1 ;;
        --wipe-music)   WIPE=1; WIPE_MUSIC=1 ;;
        --config)       shift; CONFIG_FILE="${1:-}" ;;
        --config=*)     CONFIG_FILE="${1#*=}" ;;
        --home)         shift; PB_HOME="${1:-}" ;;
        --home=*)       PB_HOME="${1#*=}" ;;
        -h|--help)      usage; exit 0 ;;
        *)              die "unknown option '$1' (try --help)" ;;
    esac
    shift
done

# --------------------------------------------------------------------------
# Answers: defaults, then the config file, then the terminal.
# --------------------------------------------------------------------------
PB_HOME="${PB_HOME:-/home/phoniebox/phoniebox}"
SERVICE_USER="${SERVICE_USER:-phoniebox}"
SERVICE_GROUP="${SERVICE_GROUP:-phoniebox}"
BOX_NAME="Phoniebox"
MDNS_HOSTNAME="phoniebox"
TIMEZONE=""
LANGUAGE="en"
AUDIO_OUTPUT="jack"
USB_DEVICE_NAME=""
I2S_OVERLAY="max98357a"
BLUETOOTH_MAC=""
STARTUP_VOLUME="40"
MAX_VOLUME="85"
READER_TYPE="rc522"
SPI_BUS="0"
SPI_DEVICE="0"
PIN_RST="25"
PIN_IRQ=""
# 8080, not 80: the service runs as a normal user with NoNewPrivileges, so it
# cannot bind a privileged port without an extra capability. Port 80 is still
# possible - it then needs AmbientCapabilities=CAP_NET_BIND_SERVICE in the unit.
WEB_PORT="8080"
PARENT_PIN=""
SAMBA_ENABLED="true"
SAMBA_USER="phoniebox"
SAMBA_PASSWORD="ChangeMe123"

# Read one key from the YAML config without requiring a YAML parser in bash:
# flat "key: value" pairs only, which is all install.example.yaml uses.
yaml_get() {
    local file="$1" key="$2" line value
    line=$(grep -E "^[[:space:]]*${key}[[:space:]]*:" "$file" | head -n1) || return 1
    value="${line#*:}"
    # strip inline comments and whitespace
    value=$(printf '%s' "$value" | sed -e 's/[[:space:]]#.*$//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
    case "$value" in
        '""'|"''") value="" ;;
        \"*\") value="${value#\"}"; value="${value%\"}" ;;
        \'*\') value="${value#\'}"; value="${value%\'}" ;;
        null) value="" ;;
    esac
    printf '%s' "$value"
}

load_config_file() {
    local file="$1" key value
    [ -r "$file" ] || die "cannot read config file '$file'"

    local known_keys=" $PB_CONFIG_KEYS "

    # Reject unknown keys: a typo must not silently disable a feature.
    while IFS= read -r line; do
        case "$line" in
            ''|\#*) continue ;;
            *:*) ;;
            *) continue ;;
        esac
        key=$(printf '%s' "$line" | sed -e 's/:.*//' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
        case "$known_keys" in
            *" $key "*) ;;
            *) die "unknown key '$key' in $file (see installer/templates/install.example.yaml)" ;;
        esac
    done <"$file"

    for key in $known_keys; do
        value=$(yaml_get "$file" "$key") || continue
        case "$key" in
            box_name)        [ -n "$value" ] && BOX_NAME="$value" ;;
            mdns_hostname)   [ -n "$value" ] && MDNS_HOSTNAME="$value" ;;
            timezone)        TIMEZONE="$value" ;;
            language)        [ -n "$value" ] && LANGUAGE="$value" ;;
            home)            [ -n "$value" ] && PB_HOME="$value" ;;
            service_user)    [ -n "$value" ] && SERVICE_USER="$value" && SERVICE_GROUP="$value" ;;
            audio_output)    [ -n "$value" ] && AUDIO_OUTPUT="$value" ;;
            usb_device_name) USB_DEVICE_NAME="$value" ;;
            i2s_overlay)     [ -n "$value" ] && I2S_OVERLAY="$value" ;;
            bluetooth_mac)   BLUETOOTH_MAC="$value" ;;
            startup_volume)  [ -n "$value" ] && STARTUP_VOLUME="$value" ;;
            max_volume)      [ -n "$value" ] && MAX_VOLUME="$value" ;;
            reader_type)     [ -n "$value" ] && READER_TYPE="$value" ;;
            spi_bus)         [ -n "$value" ] && SPI_BUS="$value" ;;
            spi_device)      [ -n "$value" ] && SPI_DEVICE="$value" ;;
            pin_rst)         PIN_RST="$value" ;;
            pin_irq)         PIN_IRQ="$value" ;;
            web_port)        [ -n "$value" ] && WEB_PORT="$value" ;;
            parent_pin)      PARENT_PIN="$value" ;;
            samba_enabled)   SAMBA_ENABLED="$value" ;;
            samba_user)      [ -n "$value" ] && SAMBA_USER="$value" ;;
            samba_password)  [ -n "$value" ] && SAMBA_PASSWORD="$value" ;;
        esac
    done
    info "read answers from $file"
}

ask() {
    # ask <variable> <question> <default>
    local var="$1" question="$2" default="$3" answer
    if [ "$ASSUME_YES" = "1" ] || [ ! -t 0 ]; then
        eval "$var=\"\$default\""
        return
    fi
    printf '    %s [%s]: ' "$question" "$default"
    read -r answer
    answer="${answer:-$default}"
    eval "$var=\"\$answer\""
}

interactive_questions() {
    step "A few questions (Enter keeps the default)"
    ask BOX_NAME "Name of this box" "$BOX_NAME"
    ask MDNS_HOSTNAME "Hostname (answers at <name>.local)" "$MDNS_HOSTNAME"

    if [ -z "${AUDIO_OUTPUT_SET:-}" ]; then
        say "    Audio output: 1) 3.5 mm jack  2) USB sound card  3) I2S amp (MAX98357A)  4) Bluetooth"
        ask AUDIO_OUTPUT_CHOICE "Choose 1-4" "1"
        case "$AUDIO_OUTPUT_CHOICE" in
            1) AUDIO_OUTPUT="jack" ;;
            2) AUDIO_OUTPUT="usb" ;;
            3) AUDIO_OUTPUT="i2s" ;;
            4) AUDIO_OUTPUT="bluetooth" ;;
            *) warn "unknown choice '$AUDIO_OUTPUT_CHOICE', using the 3.5 mm jack"; AUDIO_OUTPUT="jack" ;;
        esac
    fi

    if [ "$SAMBA_ENABLED" = "true" ]; then
        ask SAMBA_PASSWORD "Samba password for user '$SAMBA_USER'" "$SAMBA_PASSWORD"
        if [ "$SAMBA_PASSWORD" = "ChangeMe123" ]; then
            warn "the Samba password is still the documented default - change it in the web UI"
        fi
    fi
}

validate_answers() {
    case "$AUDIO_OUTPUT" in
        jack|usb|i2s|bluetooth) ;;
        *) die "audio_output must be jack, usb, i2s or bluetooth (got '$AUDIO_OUTPUT')" ;;
    esac
    case "$READER_TYPE" in
        rc522|usb|fake) ;;
        *) die "reader_type must be rc522, usb or fake (got '$READER_TYPE')" ;;
    esac
    case "$WEB_PORT" in
        ''|*[!0-9]*) die "web_port must be a number (got '$WEB_PORT')" ;;
    esac
    if [ "$WEB_PORT" -lt 1 ] || [ "$WEB_PORT" -gt 65535 ]; then
        die "web_port must be between 1 and 65535"
    fi
    case "$MDNS_HOSTNAME" in
        *[!a-zA-Z0-9-]*) die "mdns_hostname may only contain letters, digits and dashes" ;;
    esac
    if [ "$READER_TYPE" = "rc522" ]; then
        case "$SPI_DEVICE" in 0|1) ;; *) die "spi_device must be 0 or 1" ;; esac
    fi
    case "$PB_HOME" in
        /*) ;;
        *) die "home must be an absolute path (got '$PB_HOME')" ;;
    esac
}

# --------------------------------------------------------------------------
# Pre-flight
# --------------------------------------------------------------------------
run_checks() {
    step "Pre-flight checks (nothing has been changed yet)"
    check_os
    check_arch
    check_disk
    if [ "$OFFLINE" = "1" ]; then
        info "network check skipped (--offline)"
    else
        check_network
    fi
    if [ "$READER_TYPE" = "rc522" ]; then
        check_spi
    else
        info "reader type '$READER_TYPE' - SPI not required"
    fi
    check_networkmanager
    check_python
    check_samba_password
}

# --------------------------------------------------------------------------
# Installation steps
# --------------------------------------------------------------------------
# Packages whose *name* changed between bookworm and trixie are resolved at
# run time by apt_gpio_packages() instead of being listed here.
APT_PACKAGES="mpd mpc alsa-utils avahi-daemon libnss-mdns samba samba-common-bin
    python3-venv python3-dev build-essential libffi-dev git curl rfkill gpiod
    python3-spidev python3-gpiozero python3-evdev"

# Packages that may not exist on every release: try them, do not fail on them.
# bluez + the D-Bus system daemon are what the Bluetooth panel talks to; without
# them the app still runs and the panel says Bluetooth is unavailable.
APT_OPTIONAL="bluez bluez-tools dbus pulseaudio-utils python3-lgpio"

# libgpiod: the shared library is libgpiod2 on bookworm and libgpiod3 on trixie
# (Debian 13). liblgpio is what the RC522 driver actually uses for the reset
# pin, so it is preferred, but it is not in the Debian archive on trixie - the
# app then builds lgpio from source and falls back to gpiozero.
apt_gpio_packages() {
    local picked="" candidate
    for candidate in libgpiod3 libgpiod2; do
        if apt-cache show "$candidate" >/dev/null 2>&1; then
            picked="$candidate"
            break
        fi
    done
    if [ -z "$picked" ]; then
        warn "neither libgpiod3 nor libgpiod2 exists in this release's archive"
    fi
    for candidate in liblgpio-dev liblgpio1; do
        if apt-cache show "$candidate" >/dev/null 2>&1; then
            picked="$picked $candidate"
        else
            info "$candidate is not in the archive (trixie) - the venv builds lgpio from source"
        fi
    done
    printf '%s' "$picked"
}

install_packages() {
    step "Packages"
    if [ "$OFFLINE" = "1" ]; then
        info "skipped (--offline)"
        return 0
    fi
    export DEBIAN_FRONTEND=noninteractive
    info "apt-get update"
    if ! apt-get update -qq; then
        warn "apt-get update failed - continuing with the existing package lists"
    fi
    # Names that differ between bookworm and trixie are resolved here.
    local extra
    extra=$(apt_gpio_packages)
    # shellcheck disable=SC2086
    if ! apt_install_missing $APT_PACKAGES $extra; then
        fail "installing the required packages failed - see the output above"
        return 1
    fi
    ok "required packages present"
    local pkg missing=()
    for pkg in $APT_OPTIONAL; do
        pkg_installed "$pkg" || missing+=("$pkg")
    done
    if [ ${#missing[@]} -gt 0 ]; then
        # Optional: install one by one so a package missing from the release
        # does not stop the whole installer.
        for pkg in "${missing[@]}"; do
            apt-get install -y --no-install-recommends "$pkg" >/dev/null 2>&1 \
                && info "installed optional $pkg" \
                || warn "optional package $pkg is not available on this release"
        done
    fi
    return 0
}

# A clean install: remove what the installer generates, keep what the user made.
# The music library and the playlists are never touched unless --wipe-music is
# given, and even then only after a yes.
wipe_install() {
    [ "$WIPE" = "1" ] || return 0
    step "Clean install (--wipe)"
    if ! confirm "Delete $PB_HOME/venv, $PB_HOME/config and $PB_HOME/logs? Cards, settings and the PIN go with them." n; then
        info "nothing deleted - carrying on as a repair install"
        WIPE=0
        return 0
    fi
    local target
    for target in venv config logs backups; do
        [ -e "$PB_HOME/$target" ] || continue
        rm -rf "${PB_HOME:?}/$target" && ok "removed $PB_HOME/$target"
    done
    if [ "$WIPE_MUSIC" = "1" ]; then
        if confirm "Also delete the music library $PB_HOME/shared/audio and the playlists?" n; then
            rm -rf "${PB_HOME:?}/shared/audio" "${PB_HOME:?}/shared/playlists" && ok "removed the music library"
        else
            info "kept the music library"
        fi
    else
        info "music library kept ($PB_HOME/shared/audio)"
    fi
    return 0
}

create_user_and_dirs() {
    step "User and folders"
    if ! ensure_user "$SERVICE_USER" "$PB_HOME"; then
        fail "could not create the user '$SERVICE_USER'"
        return 1
    fi
    ok "user $SERVICE_USER"

    local dir
    for dir in "$PB_HOME" "$PB_HOME/app" "$PB_HOME/config" "$PB_HOME/config/mpd" \
               "$PB_HOME/shared/audio" "$PB_HOME/shared/playlists" "$PB_HOME/logs" "$PB_HOME/backups"; do
        mkdir -p "$dir" || { fail "cannot create $dir"; return 1; }
    done
    ok "folders under $PB_HOME"

    # The repository is the app folder. Copy it when installing from somewhere else.
    if [ "$REPO" != "$PB_HOME/app" ]; then
        info "copying the application to $PB_HOME/app"
        tar -C "$REPO" -cf - \
            --exclude=.git --exclude=.venv --exclude=__pycache__ --exclude=node_modules \
            . | tar -C "$PB_HOME/app" -xf - || { fail "copying the app failed"; return 1; }
    fi
    chown -R "$SERVICE_USER:$SERVICE_GROUP" "$PB_HOME"
    chmod 755 "$PB_HOME"
    # Config holds the parent PIN hash and the Samba password.
    chmod 700 "$PB_HOME/config"
    ok "ownership set to $SERVICE_USER:$SERVICE_GROUP"
}

create_venv() {
    step "Python virtualenv (the system Python is never modified)"
    local venv="$PB_HOME/venv"
    # --system-site-packages: Debian ships spidev, lgpio, gpiozero and evdev as
    # system packages. Letting the venv *see* them means nothing has to be
    # compiled on the Pi, and it is the one documented exception to
    # "virtualenv only" - the system Python is never written to.
    if [ ! -x "$venv/bin/python" ]; then
        info "creating $venv (with access to the system Python packages)"
        python3 -m venv --system-site-packages "$venv" \
            || { fail "python3 -m venv failed (is python3-venv installed?)"; return 1; }
    else
        info "reusing the existing venv"
        if ! "$venv/bin/python" -c 'import sys; sys.exit(0 if sys.base_prefix in sys.path or any("dist-packages" in p for p in sys.path) else 1)' 2>/dev/null; then
            warn "the existing venv was built without --system-site-packages;"
            info "  hardware modules from apt (spidev, lgpio) will not be visible to it"
            info "  remove $venv and re-run the installer to rebuild it"
        fi
    fi
    "$venv/bin/python" -m pip install --quiet --upgrade pip setuptools wheel \
        || warn "could not upgrade pip - continuing"
    # Extras: the hardware packages are optional at runtime (the app degrades
    # gracefully), so a failure here is a warning, not a stop.
    if ! "$venv/bin/python" -m pip install --quiet -e "$PB_HOME/app[hardware]"; then
        warn "installing with the hardware extras failed - trying without them"
        "$venv/bin/python" -m pip install --quiet -e "$PB_HOME/app" \
            || { fail "pip install of the app failed"; return 1; }
    fi
    chown -R "$SERVICE_USER:$SERVICE_GROUP" "$venv"
    ok "venv ready: $("$venv/bin/phoniebox" --version 2>/dev/null || echo 'installed')"
}

write_configs() {
    step "Configuration"
    local config="$PB_HOME/config"
    mkdir -p "$config"

    # --- settings.yaml -----------------------------------------------------
    if [ -f "$config/settings.yaml" ] && [ "$RESET_CONFIG" = "1" ]; then
        cp "$config/settings.yaml" "$config/settings.yaml.bak-$(date +%Y%m%d-%H%M%S)"
        info "existing settings.yaml backed up"
        rm -f "$config/settings.yaml"
    fi
    if [ ! -f "$config/settings.yaml" ]; then
        render_template "$HERE/templates/settings.yaml" "$config/settings.yaml" \
            "BOX_NAME=$BOX_NAME" \
            "MDNS_HOSTNAME=$MDNS_HOSTNAME" \
            "LANGUAGE=$LANGUAGE" \
            "HOME_DIR=$PB_HOME" \
            "AUDIO_OUTPUT=$AUDIO_OUTPUT" \
            "USB_DEVICE_NAME=$USB_DEVICE_NAME" \
            "I2S_OVERLAY=$I2S_OVERLAY" \
            "BLUETOOTH_MAC=$BLUETOOTH_MAC" \
            "STARTUP_VOLUME=$STARTUP_VOLUME" \
            "MAX_VOLUME=$MAX_VOLUME" \
            "READER_TYPE=$READER_TYPE" \
            "SPI_BUS=$SPI_BUS" \
            "SPI_DEVICE=$SPI_DEVICE" \
            "PIN_RST=$PIN_RST" \
            "PIN_IRQ=$PIN_IRQ" \
            "WEB_PORT=$WEB_PORT" \
            "SAMBA_USER=$SAMBA_USER" \
            "SAMBA_PASSWORD=$SAMBA_PASSWORD" \
            || { fail "cannot write settings.yaml"; return 1; }
        ok "wrote settings.yaml"
    else
        info "settings.yaml exists - kept (use --reset-config to replace it)"
    fi

    # --- cards.yaml --------------------------------------------------------
    if [ ! -f "$config/cards.yaml" ]; then
        printf '# Card database - edited by the web UI.\n#\n# cards:\n#   A1B2C3D4:\n#     kind: folder          # folder | playlist | radio | podcast\n#     target: Kids/Peppa\n#     title: Peppa\n#     mode: hold            # swipe | hold | hold_restart\n#     resume: resume        # resume | restart\n#     second_swipe: toggle_pause  # toggle_pause | restart | next_track | previous_track | ignore
#     volume_step: 10       # action cards only: volume_up | volume_down
#   A card with no target is an action card: volume_up, volume_down, play_pause,
#   next_track, previous_track, shuffle, repeat.\n#     shuffle: false\n#     repeat: false\ncards: {}\n' >"$config/cards.yaml"
        ok "wrote cards.yaml"
    else
        info "cards.yaml exists - kept"
    fi

    # --- mpd.conf ----------------------------------------------------------
    # Software mixing is deliberate: MPD's volume is the one the app controls,
    # and it never touches the card's hardware mixer. The 3.5 mm jack therefore
    # keeps its own level, which the Audio page reads and sets (it powers up at
    # about 40 % - that is why a fresh box sounds quiet).
    if [ ! -f "$config/mpd.conf" ]; then
        render_template "$HERE/templates/mpd.conf" "$config/mpd.conf" "HOME_DIR=$PB_HOME" \
            || { fail "cannot write mpd.conf"; return 1; }
        ok "wrote mpd.conf"
    else
        info "mpd.conf exists - kept"
    fi
    # ALSA default must exist before MPD starts, or MPD plays to nothing. The
    # app keeps this file up to date afterwards (Settings > Audio); here it only
    # gets a first version. MPD runs with $HOME=$PB_HOME, so ALSA reads this one.
    if [ ! -f "$PB_HOME/.asoundrc" ]; then
        case "$AUDIO_OUTPUT" in
            usb|i2s)
                info "asoundrc is written by the app once the sound card is visible - open Settings > Audio" ;;
            *)
                printf '# Written by the phoniebox installer: ALSA default = the onboard 3.5 mm jack.\npcm.!default {\n    type hw\n    card 0\n}\nctl.!default {\n    type hw\n    card 0\n}\n' >"$PB_HOME/.asoundrc" \
                    && ok "wrote .asoundrc (ALSA default -> card 0)" ;;
        esac
    else
        info ".asoundrc exists - kept"
    fi
    # ~/.asoundrc is read by ALSA through $HOME, and systemd's HOME for the
    # service is $PB_HOME, so no copy in /root is needed or wanted.

    # --- parent PIN --------------------------------------------------------
    if [ -n "$PARENT_PIN" ] && [ ! -f "$config/.pin-set" ]; then
        "$PB_HOME/venv/bin/python" - "$config/settings.yaml" "$PARENT_PIN" <<'PY' \
            && touch "$config/.pin-set" && ok "parent PIN stored as a hash"
import sys, yaml
from phoniebox.settings import password_hash
path, pin = sys.argv[1], sys.argv[2]
data = yaml.safe_load(open(path)) or {}
data.setdefault("web", {})["parent_pin_hash"] = password_hash(pin)
yaml.safe_dump(data, open(path, "w"), sort_keys=False, allow_unicode=True)
PY
    fi

    chown -R "$SERVICE_USER:$SERVICE_GROUP" "$config"
    chmod 600 "$config"/*.yaml
    return 0
}

configure_audio() {
    step "Audio output: $AUDIO_OUTPUT"
    local config
    config=$(boot_config_path)
    case "$AUDIO_OUTPUT" in
        jack)
            if [ -n "$config" ]; then
                ensure_boot_line "$config" "dtparam=audio=on" "# Audio: 3.5 mm jack"
                ok "onboard audio enabled in $config"
            fi
            ;;
        usb)
            ok "USB sound card - selected by the app at runtime (settings.yaml)"
            info "plug the card in, then pick it on the Audio page"
            ;;
        i2s)
            if [ -z "$config" ]; then
                warn "no config.txt found - add the I2S overlay by hand"
                return 0
            fi
            if ! confirm "Add the I2S overlay '$I2S_OVERLAY' and disable the onboard audio in $config? A reboot is needed." y; then
                info "skipped - the I2S amp will not work until the overlay is added"
                return 0
            fi
            ensure_boot_line "$config" "dtparam=i2s=on" "# Audio: I2S amp (phoniebox)"
            ensure_boot_line "$config" "dtoverlay=i2s-mmap"
            ensure_boot_line "$config" "dtoverlay=$I2S_OVERLAY"
            disable_boot_line "$config" "dtparam=audio=on"
            ok "I2S overlay configured - reboot required"
            ;;
        bluetooth)
            if [ -n "$config" ]; then
                ensure_boot_line "$config" "dtparam=audio=on" "# Audio: Bluetooth (onboard audio stays on)"
            fi
            ok "Bluetooth - pair the speaker on the Audio page"
            ;;
    esac
}

configure_spi() {
    [ "$READER_TYPE" = "rc522" ] || { info "SPI not needed for reader type '$READER_TYPE'"; return 0; }
    step "SPI for the RC522 reader"
    local config
    config=$(boot_config_path)
    if [ -z "$config" ]; then
        warn "no config.txt found - enable SPI by hand"
        return 0
    fi
    if grep -Eq '^[[:space:]]*dtparam=spi=on' "$config"; then
        ok "SPI already enabled"
    else
        ensure_boot_line "$config" "dtparam=spi=on" "# SPI for the RC522 RFID reader (phoniebox)"
        ok "added dtparam=spi=on to $config (reboot required)"
    fi
    # Make the device node usable by the service user without root.
    if [ -d /etc/udev/rules.d ]; then
        cat >/etc/udev/rules.d/99-phoniebox-spi.rules <<'EOF'
# phoniebox: let the service user talk to SPI without root
SUBSYSTEM=="spi", GROUP="spi", MODE="0660"
EOF
        udevadm control --reload-rules 2>/dev/null || true
        ok "udev rule for /dev/spidev* installed"
    fi
}

configure_hostname() {
    [ "$SKIP_MDNS" = "1" ] && { info "mDNS skipped (--no-mdns)"; return 0; }
    step "Hostname and mDNS"
    local current
    current=$(hostname)
    if [ "$current" = "$MDNS_HOSTNAME" ]; then
        ok "hostname already $MDNS_HOSTNAME"
    else
        if [ -w /etc/hostname ]; then
            printf '%s\n' "$MDNS_HOSTNAME" >/etc/hostname
            if grep -q '^127\.0\.1\.1' /etc/hosts; then
                sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$MDNS_HOSTNAME/" /etc/hosts
            else
                printf '127.0.1.1\t%s\n' "$MDNS_HOSTNAME" >>/etc/hosts
            fi
            hostname "$MDNS_HOSTNAME" 2>/dev/null || true
            ok "hostname set to $MDNS_HOSTNAME"
        else
            warn "cannot write /etc/hostname"
        fi
    fi
    if command -v systemctl >/dev/null 2>&1; then
        systemctl enable --now avahi-daemon >/dev/null 2>&1 \
            && ok "avahi (mDNS) enabled - the box answers at http://$MDNS_HOSTNAME.local" \
            || warn "could not enable avahi-daemon"
    fi
}

configure_timezone() {
    [ -n "$TIMEZONE" ] || return 0
    if [ -e "/usr/share/zoneinfo/$TIMEZONE" ]; then
        ln -sf "/usr/share/zoneinfo/$TIMEZONE" /etc/localtime
        printf '%s\n' "$TIMEZONE" >/etc/timezone
        ok "timezone set to $TIMEZONE"
    else
        warn "unknown timezone '$TIMEZONE' - kept the current one"
    fi
}

configure_samba() {
    [ "$SKIP_SAMBA" = "1" ] && { info "Samba skipped (--no-samba)"; return 0; }
    [ "$SAMBA_ENABLED" = "true" ] || { info "Samba disabled in the config"; return 0; }
    step "Samba share for the music folder"

    local share_name="phoniebox"
    if ! id "$SAMBA_USER" >/dev/null 2>&1; then
        # Samba needs a real Unix account. Reuse the service user when possible.
        SAMBA_USER="$SERVICE_USER"
        info "using the existing user $SAMBA_USER for Samba"
    fi
    # Idempotent: -a updates the password when the user exists.
    if printf '%s\n%s\n' "$SAMBA_PASSWORD" "$SAMBA_PASSWORD" | smbpasswd -s -a "$SAMBA_USER" >/dev/null 2>&1; then
        ok "Samba user $SAMBA_USER ready"
    else
        warn "could not set the Samba password - set it by hand: sudo smbpasswd -a $SAMBA_USER"
    fi
    smbpasswd -e "$SAMBA_USER" >/dev/null 2>&1 || true

    local target="/etc/samba/smb.conf.d/phoniebox.conf"
    mkdir -p "$(dirname "$target")"
    render_template "$HERE/templates/smb.conf" "$target" \
        "SHARE_NAME=$share_name" "HOME_DIR=$PB_HOME" \
        "SAMBA_USER=$SAMBA_USER" "SERVICE_USER=$SERVICE_USER" "SERVICE_GROUP=$SERVICE_GROUP" \
        || { warn "could not write $target"; return 0; }
    # Bookworm's smb.conf includes smb.conf.d/*.conf; add the include when missing.
    if ! grep -qE '^[[:space:]]*include[[:space:]]*=[[:space:]]*/etc/samba/smb\.conf\.d/\*\.conf' /etc/samba/smb.conf 2>/dev/null; then
        printf '\n# phoniebox-modern shares\ninclude = /etc/samba/smb.conf.d/*.conf\n' >>/etc/samba/smb.conf
    fi
    if command -v testparm >/dev/null 2>&1; then
        if testparm -s >/dev/null 2>&1; then
            ok "smb.conf is valid"
        else
            warn "testparm reports a problem in the Samba configuration"
        fi
    fi
    systemctl enable --now smbd >/dev/null 2>&1 && ok "smbd running" || warn "could not start smbd"
    ok "share: \\\\$MDNS_HOSTNAME.local\\$share_name (user $SAMBA_USER)"
}

install_services() {
    step "systemd services"
    local unit_dir="/etc/systemd/system"
    render_template "$HERE/systemd/phoniebox-web.service" "$unit_dir/phoniebox-web.service" \
        "HOME_DIR=$PB_HOME" "SERVICE_USER=$SERVICE_USER" "SERVICE_GROUP=$SERVICE_GROUP" \
        || { fail "cannot write the phoniebox-web unit"; return 1; }
    render_template "$HERE/systemd/mpd.service" "$unit_dir/mpd.service" \
        "HOME_DIR=$PB_HOME" "SERVICE_USER=$SERVICE_USER" "SERVICE_GROUP=$SERVICE_GROUP" \
        || { fail "cannot write the mpd unit"; return 1; }

    # The distribution unit would fight ours over the socket.
    systemctl disable --now mpd.socket >/dev/null 2>&1 || true
    systemctl disable --now mpd >/dev/null 2>&1 || true

    systemctl daemon-reload || { fail "systemctl daemon-reload failed"; return 1; }
    systemctl enable phoniebox-web.service >/dev/null 2>&1 || warn "could not enable phoniebox-web"
    systemctl enable mpd.service >/dev/null 2>&1 || warn "could not enable mpd"
    systemctl restart mpd.service >/dev/null 2>&1 || warn "mpd did not restart cleanly"
    systemctl restart phoniebox-web.service >/dev/null 2>&1 || warn "phoniebox-web did not restart cleanly"
    sleep 2
    if systemctl is-active --quiet phoniebox-web.service; then
        ok "phoniebox-web.service is running"
    else
        fail "phoniebox-web.service is not running - see $PB_HOME/logs/web.log"
    fi
    return 0
}

post_install_checks() {
    step "Post-install checks"
    local port="$WEB_PORT"
    if command -v curl >/dev/null 2>&1; then
        if curl -fsS --max-time 5 "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
            ok "web UI answers on port $port"
        else
            warn "the web UI does not answer yet on port $port (a reboot may be needed for SPI/audio)"
        fi
    fi
    if [ -e /dev/spidev0.0 ]; then
        ok "/dev/spidev0.0 present"
    elif [ "$READER_TYPE" = "rc522" ]; then
        warn "/dev/spidev0.0 missing - reboot to enable SPI"
    fi
    if command -v mpc >/dev/null 2>&1; then
        if mpc -h 127.0.0.1 -p 6600 status >/dev/null 2>&1; then
            ok "MPD answers on 127.0.0.1:6600"
        else
            warn "MPD does not answer yet - check $PB_HOME/logs/mpd.log"
        fi
    fi
    # A reboot is the honest answer whenever the boot config changed.
    if [ -n "$BOOT_CONFIG_CHANGED" ]; then
        warn "the boot config was changed - reboot before testing the reader or the I2S amp: sudo reboot"
    fi
}

print_summary() {
    step "Done"
    local url="http://$MDNS_HOSTNAME.local"
    [ "$WEB_PORT" = "80" ] || url="$url:$WEB_PORT"
    say ""
    say "  ${C_BOLD}Open the web UI:${C_RESET}  $url"
    say "  (or http://$(hostname -I 2>/dev/null | awk '{print $1}'):$WEB_PORT from this network)"
    say ""
    say "  Settings, cards and positions:  $PB_HOME/config"
    say "  Music (also the Samba share):   $PB_HOME/shared/audio"
    say "  Logs:                           $PB_HOME/logs"
    if [ "$SAMBA_ENABLED" = "true" ] && [ "$SKIP_SAMBA" != "1" ]; then
        say "  Samba:                          \\\\$MDNS_HOSTNAME.local\\phoniebox  (user $SAMBA_USER)"
    fi
    say ""
    say "  Next: open the web UI, set the parent PIN, then scan a card on the Test page."
    if [ "$AUDIO_OUTPUT" = "jack" ]; then
        say "  The 3.5 mm jack starts at about 40 % - raise it on Settings > Audio if it sounds quiet."
    fi
    say "  Hardware checklist: docs/HARDWARE-TEST-CHECKLIST.md"
    if in_tmux; then
        say ""
        say "  ${C_YELLOW}You are inside tmux - you can detach with Ctrl-b d and the install continues.${C_RESET}"
    fi
    say ""
    say "  Re-run any time to repair or upgrade:  sudo installer/install.sh --yes"
}

# --------------------------------------------------------------------------
main() {
    PB_LOG_DIR="${PB_HOME}/logs"
    mkdir -p "$PB_LOG_DIR" 2>/dev/null || PB_LOG_DIR="${TMPDIR:-/tmp}"
    LOG_FILE="$PB_LOG_DIR/install-$(date +%Y%m%d-%H%M%S).log"
    : >"$LOG_FILE" 2>/dev/null || LOG_FILE=""
    [ -n "$LOG_FILE" ] && say "Installer log: $LOG_FILE"

    say "${C_BOLD}phoniebox-modern installer $PB_INSTALLER_VERSION${C_RESET}"

    if [ -n "$CONFIG_FILE" ]; then
        load_config_file "$CONFIG_FILE"
        # Answers from a file are final: do not ask again.
        AUDIO_OUTPUT_SET=1
    fi

    if [ "$CHECK_ONLY" = "1" ]; then
        run_checks
        summary
        exit $?
    fi

    require_root
    run_checks
    if ! summary; then
        die "pre-flight checks failed - nothing was changed. Fix the FAIL lines above and run again."
    fi

    validate_answers
    if [ -z "$CONFIG_FILE" ]; then
        interactive_questions
    fi
    validate_answers

    local boot_before=""
    BOOT_CONFIG_CHANGED=""
    [ -n "$(boot_config_path)" ] && boot_before=$(md5sum "$(boot_config_path)" 2>/dev/null | awk '{print $1}')

    install_packages || exit 2
    wipe_install || exit 2
    create_user_and_dirs || exit 2
    create_venv || exit 2
    write_configs || exit 2
    configure_timezone
    configure_audio
    configure_spi
    configure_hostname
    configure_samba
    install_services || exit 2

    local boot_after=""
    [ -n "$(boot_config_path)" ] && boot_after=$(md5sum "$(boot_config_path)" 2>/dev/null | awk '{print $1}')
    if [ -n "$boot_before" ] && [ "$boot_before" != "$boot_after" ]; then
        BOOT_CONFIG_CHANGED=1
    fi

    post_install_checks
    print_summary
    [ "$FAILURES" -gt 0 ] && exit 2
    exit 0
}

main "$@"
