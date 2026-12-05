#!/usr/bin/env bash
#
# web-server-check.sh - why is the box "active" but nothing answers?
#
#   sudo bash hardware-tests/web-server-check.sh
#
# Reads the unit, the logs and the listening sockets, and says which of the
# usual causes applies.
#
# Note: this script only reports. It changes nothing.

set -u
UNIT=phoniebox-web
LOG=/home/phoniebox/phoniebox/logs/web.log

[ -t 1 ] && { G=$'\033[32m'; R=$'\033[31m'; Y=$'\033[33m'; B=$'\033[34m'; N=$'\033[0m'; } || { G=''; R=''; Y=''; B=''; N=''; }
pass() { printf '  %sPASS%s %s\n' "$G" "$N" "$*"; }
fail() { printf '  %sFAIL%s %s\n' "$R" "$N" "$*"; }
info() { printf '     %s\n' "$*"; }
head_() { printf '\n%s%s%s\n' "$B" "$*" "$N"; }

head_ "1. The unit"
if systemctl cat "$UNIT" >/dev/null 2>&1; then
    pass "unit exists"
    exec_line=$(systemctl show -p ExecStart --value "$UNIT")
    info "ExecStart: $exec_line"
    printf '%s' "$exec_line" | grep -q -- '--port' \
        && info "note: --port is on the command line, so settings.yaml's web.port is ignored" \
        || info "no --port given: the port comes from config/settings.yaml (web.port)"
    systemctl show -p User -p Group --value "$UNIT" | sed 's/^/     /'
else
    fail "no unit called $UNIT"
    exit 1
fi

head_ "2. Is it running, and for how long"
state=$(systemctl is-active "$UNIT" 2>/dev/null)
info "is-active: $state"
systemctl show -p NRestarts -p ExecMainStartTimestamp --value "$UNIT" | sed 's/^/     /'
case "$state" in
    active) pass "systemd says active" ;;
    *) fail "systemd says '$state'" ;;
esac

head_ "3. Listening sockets"
if command -v ss >/dev/null 2>&1; then
    found=$(ss -tlpn 2>/dev/null | grep -E "python|:80 |:8080 " || true)
    if [ -n "$found" ]; then
        pass "a python process has a listening socket"
        printf '%s\n' "$found" | sed 's/^/     /'
    else
        fail "no python process is listening on any port"
        info "a unit can be 'active' with no socket: the server thread died at start-up"
    fi
    # Who owns 80 and 8080, if anyone?
    for port in 80 8080; do
        owner=$(ss -tlpn 2>/dev/null | grep ":$port " || true)
        [ -n "$owner" ] && info "port $port: $owner"
    done
else
    info "SKIP: ss is not installed (iproute2)"
fi

head_ "4. Does the box answer on the port it claims"
port=$(printf '%s' "$(systemctl show -p ExecStart --value "$UNIT")" | sed -n 's/.*--port[= ]\([0-9]*\).*/\1/p')
[ -z "$port" ] && port=$(sed -n 's/^ *port: *\([0-9]*\).*/\1/p' /home/phoniebox/phoniebox/config/settings.yaml 2>/dev/null | head -1)
[ -z "$port" ] && port=80
info "checking port $port"
code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$port/api/health" 2>/dev/null)
if [ "$code" = "200" ]; then
    pass "the API answers on 127.0.0.1:$port"
else
    fail "no answer on 127.0.0.1:$port (curl said $code)"
fi

head_ "5. What the log says"
if [ -r "$LOG" ]; then
    if grep -q "Event loop is closed" "$LOG"; then
        fail "'Event loop is closed' in the log"
        info "this was a bug fixed in 0.1.x; update the app: cd app && git pull && sudo installer/install.sh --yes"
    else
        pass "no 'Event loop is closed' in the log"
    fi
    if grep -q "web server failed" "$LOG"; then
        fail "the web server reported a failure:"
        grep -A5 "web server failed" "$LOG" | tail -8 | sed 's/^/     /'
        info "the usual causes: port 80 without CAP_NET_BIND_SERVICE, or 8080 already in use"
    fi
    grep -E "web UI on http|started \(fake=" "$LOG" | tail -4 | sed 's/^/     /'
else
    info "SKIP: $LOG is not readable"
fi

head_ "6. Port 80 without root"
info "the service runs as $(systemctl show -p User --value "$UNIT"), so binding :80 needs"
info "either AmbientCapabilities=CAP_NET_BIND_SERVICE in the unit, or a port above 1024."
if printf '%s' "$(systemctl show -p ExecStart --value "$UNIT")" | grep -q -- '--port 80\|--port=80'; then
    if systemctl show -p AmbientCapabilities --value "$UNIT" | grep -q CAP_NET_BIND_SERVICE; then
        pass "port 80 is requested and CAP_NET_BIND_SERVICE is granted"
    else
        fail "port 80 is requested but the capability is not granted"
        info "add AmbientCapabilities=CAP_NET_BIND_SERVICE to the [Service] section,"
        info "or use a port above 1024 in config/settings.yaml (web.port)"
    fi
else
    info "port 80 is not requested on the command line - nothing to do"
fi

head_ "7. Binding a privileged port directly, as the service user does"
if [ "$(id -u)" = "0" ]; then
    if timeout 3 python3 -c '
import socket, sys
s = socket.socket()
try:
    s.bind(("127.0.0.1", 80))
except Exception as exc:
    print(f"cannot bind :80 - {exc}")
    sys.exit(1)
print("binding :80 works")
' 2>&1 | sed 's/^/     /'; then
        pass "root can bind :80 (the capability question is about the service user, see 6)"
    fi
else
    info "SKIP: run as root to test binding :80"
fi

printf '\n%sSummary%s\n' "$B" "$N"
info "Send this whole output if the answer is not obvious."
