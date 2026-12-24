#!/bin/bash
# Is this booth actually ready?
#
# The installer finishing without an error is not the same as a booth that
# works: the printer can be registered and paused, the camera library missing,
# the web server not answering. This reports on each of those, so a booth built
# an hour before an event can be trusted rather than hoped for.
#
#     ./setup/doctor.sh [--quiet]
#
# Exit code is 1 if anything required is wrong.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PHOTOBOOTH_DIR="$(dirname "$SCRIPT_DIR")"
export PHOTOBOOTH_DIR

# shellcheck source=setup/lib.sh
source "$SCRIPT_DIR/lib.sh"

QUIET=false
[ "${1:-}" = "--quiet" ] && QUIET=true

FAILURES=0

ok()   { [ "$QUIET" = "true" ] || echo -e "  [${GREEN}OK${NC}] $1${2:+ - $2}"; }
warn() { echo -e "  [${YELLOW}WARN${NC}] $1${2:+ - $2}"; }
bad()  { echo -e "  [${RED}FAIL${NC}] $1${2:+ - $2}"; FAILURES=$((FAILURES + 1)); }
skip() { [ "$QUIET" = "true" ] || echo -e "  [${GRAY}SKIP${NC}] $1${2:+ - $2}"; }

if [ -f "$SCRIPT_DIR/booth.conf" ]; then
    # shellcheck source=/dev/null
    source "$SCRIPT_DIR/booth.conf"
fi

VENV_PYTHON="$PHOTOBOOTH_DIR/.venv/bin/python"
if [ -n "${PHOTOBOOTH_PYTHON:-}" ]; then
    :
elif [ -x "$VENV_PYTHON" ]; then
    PHOTOBOOTH_PYTHON="$VENV_PYTHON"
else
    PHOTOBOOTH_PYTHON="python3"
fi
export PHOTOBOOTH_PYTHON

echo ""
echo "PhotoBooth health check"
echo ""

# ---------------------------------------------------------------------------
echo "Host"
# ---------------------------------------------------------------------------

if has_boot_config; then
    ok "Firmware config" "$(boot_config_path)"
else
    skip "Firmware config" "not a Raspberry Pi; device-tree settings do not apply"
fi

if has_systemd; then
    ok "systemd" "present"
else
    warn "systemd" "absent; nothing starts on boot"
fi

# What the service screen needs to set the clock, switch the machine off and
# reboot it (install.sh writes the polkit rule). Asked of polkit itself rather
# than by looking for the file, which this user may not be allowed to see. A
# warning at worst: the booth takes photos without it.
if command -v pkcheck > /dev/null 2>&1; then
    if pkcheck --action-id org.freedesktop.timedate1.set-time --process $$ > /dev/null 2>&1 \
            && pkcheck --action-id org.freedesktop.login1.power-off --process $$ > /dev/null 2>&1; then
        ok "Service screen rights" "may set the clock, switch off and reboot"
    else
        warn "Service screen rights" "this user may not set the clock or switch the machine off; run ./install.sh"
    fi
else
    skip "Service screen rights" "polkit not installed; the service screen only reports"
fi

# ---------------------------------------------------------------------------
echo ""
echo "Application"
# ---------------------------------------------------------------------------

if [ -x "$VENV_PYTHON" ]; then
    ok "Virtual environment" ".venv"
else
    bad "Virtual environment" "missing; run ./install.sh"
fi

DOCTOR_ARGS=()
[ "$QUIET" = "true" ] && DOCTOR_ARGS+=(--quiet)
if ! "$PHOTOBOOTH_PYTHON" "$PHOTOBOOTH_DIR/tools/doctor.py" "${DOCTOR_ARGS[@]+"${DOCTOR_ARGS[@]}"}"; then
    FAILURES=$((FAILURES + 1))
fi

# ---------------------------------------------------------------------------
echo ""
echo "Services"
# ---------------------------------------------------------------------------

check_unit() {
    local unit="$1"
    local label="$2"
    if ! has_unit "$unit"; then
        skip "$label" "not installed"
        return
    fi
    if systemctl is-active --quiet "$unit"; then
        ok "$label" "active"
    elif systemctl is-enabled --quiet "$unit" 2>/dev/null; then
        bad "$label" "enabled but not running (systemctl status $unit)"
    else
        skip "$label" "installed but not enabled"
    fi
}

if has_systemd; then
    check_unit photobooth.service "photobooth.service"

    # Earlier versions ran their own access point, and the booth no longer
    # answers the portal those services send every phone to. Left running, they
    # hand guests a network that leads nowhere.
    for legacy_unit in hostapd.service dnsmasq.service photobooth-http-redirect.service photobooth-ap-network.service; do
        if has_unit "$legacy_unit" && systemctl is-active --quiet "$legacy_unit"; then
            warn "$legacy_unit" "left from the old access point; see INSTALLATION.md to remove it"
        fi
    done
fi

# ---------------------------------------------------------------------------
echo ""
echo "Network"
# ---------------------------------------------------------------------------

WEB_PORT="$(booth_config WEB_PORT 2>/dev/null || echo 80)"
if command -v curl > /dev/null 2>&1; then
    if curl -fs -m 3 -o /dev/null "http://127.0.0.1:${WEB_PORT}/" 2>/dev/null; then
        ok "Web server" "answering on port $WEB_PORT"
    else
        warn "Web server" "no answer on port $WEB_PORT (normal if the booth is not running)"
    fi
else
    skip "Web server" "curl not installed"
fi

# The address the QR codes carry when REMOTE_URL is left empty: the one the
# booth uses to reach its network. No address at all means no QR code works,
# which only matters to a booth with SHARE or REMOTE_CAPTURE on.
if command -v ip > /dev/null 2>&1; then
    ROUTE_ADDRESS="$(ip -4 route get 192.168.255.255 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)"
    if [ -n "$ROUTE_ADDRESS" ]; then
        ok "Booth address" "$ROUTE_ADDRESS, phones must be on that network"
    else
        warn "Booth address" "no network; QR codes would carry 127.0.0.1"
    fi
fi

# The operator's way in (DEBUG_HOTSPOT). A warning at worst: the booth works
# without it, it is the laptop that cannot reach the booth.
if command -v nmcli > /dev/null 2>&1 \
        && nmcli -t -f NAME connection show 2>/dev/null | grep -qx "$DEBUG_HOTSPOT_CONNECTION"; then
    HOTSPOT_SSID="$(nmcli -g 802-11-wireless.ssid connection show "$DEBUG_HOTSPOT_CONNECTION" 2>/dev/null)"
    if [ "$(nmcli -g GENERAL.STATE connection show "$DEBUG_HOTSPOT_CONNECTION" 2>/dev/null)" = activated ]; then
        ok "Debug hotspot" "'$HOTSPOT_SSID', the booth is $DEBUG_HOTSPOT_ADDRESS on it"
        # The very command libs/system_control.py runs; its answer is not shown.
        if ! sudo -n /usr/bin/nmcli -e no -s -g 802-11-wireless-security.psk \
                connection show "$DEBUG_HOTSPOT_CONNECTION" > /dev/null 2>&1; then
            warn "Debug hotspot password" "the service screen may not read it; run ./install.sh"
        fi
    else
        warn "Debug hotspot" "'$HOTSPOT_SSID' not running (sudo nmcli connection up $DEBUG_HOTSPOT_CONNECTION)"
    fi
elif enabled "${DEBUG_HOTSPOT:-no}"; then
    warn "Debug hotspot" "requested in setup/booth.conf but not set up; run ./install.sh"
else
    skip "Debug hotspot" "not requested"
fi

# ---------------------------------------------------------------------------
echo ""
# ---------------------------------------------------------------------------

if [ "$FAILURES" -eq 0 ]; then
    echo -e "${GREEN}Booth looks ready.${NC}"
    exit 0
fi

echo -e "${RED}${FAILURES} check(s) failed.${NC}"
exit 1
