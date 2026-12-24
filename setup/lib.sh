#!/bin/bash
# Shared primitives for the PhotoBooth provisioning scripts.
#
# Everything that writes to the host goes through this file, for two reasons.
#
# Idempotence: the installer must be safe to re-run. The old script appended its
# lines to /boot/firmware/config.txt on every pass, so a second run silently
# duplicated every overlay. managed_block() rewrites a delimited region instead
# of appending, which makes running the installer twice a no-op.
#
# Capability detection: the old script gated half its steps on "is this a
# Raspberry Pi", which meant a mini PC got no autostart even though it works
# there. The has_* helpers below test for the thing actually needed - a boot
# config file, systemd, an SPI device - so each step is skipped only when the
# host genuinely cannot do it.

# Colors, kept identical to the ones install.sh used.
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
GRAY='\033[0;90m'
NC='\033[0m'

DRY_RUN="${DRY_RUN:-false}"

print_info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
print_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
print_warning() { echo -e "${YELLOW}[WARNING]${NC} $1"; }
print_error()   { echo -e "${RED}[ERROR]${NC} $1" >&2; }
print_skip()    { echo -e "${GRAY}[SKIP]${NC} $1"; }
print_dry()     { echo -e "${GRAY}[DRY-RUN]${NC} $1"; }

is_dry_run() { [ "$DRY_RUN" = "true" ]; }

# ---------------------------------------------------------------------------
# Command execution
# ---------------------------------------------------------------------------

# run <command...> - execute, or print it under --dry-run.
run() {
    if is_dry_run; then
        print_dry "$*"
        return 0
    fi
    "$@"
}

# ---------------------------------------------------------------------------
# Package installation
# ---------------------------------------------------------------------------

APT_UPDATED=false

apt_refresh() {
    [ "$APT_UPDATED" = "true" ] && return 0
    run sudo apt-get update
    APT_UPDATED=true
}

# apt_ensure <packages...> - install only what is missing, so a re-run costs
# nothing instead of walking the whole dependency tree again.
apt_ensure() {
    local missing=()
    local pkg
    for pkg in "$@"; do
        if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q '^install ok installed$'; then
            missing+=("$pkg")
        fi
    done
    if [ ${#missing[@]} -eq 0 ]; then
        print_skip "already installed: $*"
        return 0
    fi
    apt_refresh
    print_info "Installing: ${missing[*]}"
    run sudo apt-get install -y "${missing[@]}"
}

# ---------------------------------------------------------------------------
# File writing
# ---------------------------------------------------------------------------

# write_root_file <destination> [mode] - content on stdin, written with sudo.
# Creates parent directories. Under --dry-run it prints the content instead.
# Sets ROOT_FILE_CHANGED to true or false, for a caller whose follow-up is
# expensive enough to skip when nothing changed (rebuilding an initramfs).
ROOT_FILE_CHANGED=false
write_root_file() {
    local dest="$1"
    local mode="${2:-0644}"
    local tmp
    tmp="$(mktemp)"
    cat > "$tmp"
    ROOT_FILE_CHANGED=false

    if is_dry_run; then
        print_dry "write $dest (mode $mode):"
        sed 's/^/          | /' "$tmp"
        rm -f "$tmp"
        return 0
    fi

    # Unchanged content must not count as a change: it keeps re-runs quiet and
    # avoids restarting services that did not need it.
    if [ -f "$dest" ] && sudo cmp -s "$tmp" "$dest"; then
        print_skip "$dest already up to date"
        rm -f "$tmp"
        return 0
    fi

    sudo install -D -m "$mode" "$tmp" "$dest"
    rm -f "$tmp"
    ROOT_FILE_CHANGED=true
    print_success "Wrote $dest"
}

# managed_block <destination> <block-name> - content on stdin, wrapped in
# markers and written into an existing file, replacing any previous version of
# the same block. This is what makes editing /boot/firmware/config.txt safe to
# repeat: the region is rewritten, never appended to.
managed_block() {
    local dest="$1"
    local name="$2"
    local begin="# >>> photobooth:${name} >>>"
    local end="# <<< photobooth:${name} <<<"
    local body tmp mode
    body="$(cat)"
    tmp="$(mktemp)"

    if [ -f "$dest" ]; then
        mode="$(stat -c '%a' "$dest" 2>/dev/null || echo 644)"
        # Drop any earlier copy of this block, keep everything else verbatim.
        sudo cat "$dest" | awk -v b="$begin" -v e="$end" 'BEGIN { skip = 0 } $0 == b { skip = 1 } skip != 1 { print } $0 == e { skip = 0 }' > "$tmp"
    else
        mode=644
        : > "$tmp"
    fi

    {
        printf '%s\n' "$begin"
        printf '%s\n' "$body"
        printf '%s\n' "$end"
    } >> "$tmp"

    write_root_file "$dest" "$mode" < "$tmp"
    rm -f "$tmp"
}

# boot_config_block <block-name> - managed_block into the firmware config, under
# an [all] filter. Raspberry Pi OS ends config.txt with [all], but a file that
# ends inside [pi4] or [cm5] would otherwise apply the block to that board only,
# and on any other one the overlay would quietly never load.
boot_config_block() {
    local name="$1"
    { printf '[all]\n'; cat; } | managed_block "$(boot_config_path)" "$name"
}

# kernel_cmdline_set <cmdline.txt> <argument...> - make the Pi's kernel command
# line carry each argument, replacing an earlier one with the same name
# (loglevel=7 gives way to loglevel=3). managed_block cannot do this job: the
# kernel reads the first line of the file only, so everything has to stay on
# it. Arguments the booth does not name are kept as they are, in their order,
# which is also why a second run writes the same line.
kernel_cmdline_set() {
    local dest="$1"
    shift
    local current wanted
    current="$(sudo head -n 1 "$dest")"
    wanted="$(printf '%s\n' "$current" | awk -v add="$*" '
        function name_of(argument) { sub(/=.*/, "", argument); return argument }
        BEGIN {
            count = split(add, arguments, " ")
            for (i = 1; i <= count; i++) replaced[name_of(arguments[i])] = 1
        }
        {
            line = ""
            for (i = 1; i <= NF; i++) {
                if (!(name_of($i) in replaced)) line = line (line == "" ? "" : " ") $i
            }
            for (i = 1; i <= count; i++) line = line (line == "" ? "" : " ") arguments[i]
            print line
        }')"

    # A command line without its root= does not boot. Whatever went wrong to
    # produce one, it must not be what the Pi finds next time it starts.
    case " $wanted " in
        *" root="*) ;;
        *)
            print_error "Refusing to write $dest without a root= argument: $wanted"
            return 1
            ;;
    esac

    # Redirected rather than piped: a pipe would run write_root_file in a
    # subshell, and ROOT_FILE_CHANGED would never reach the caller.
    write_root_file "$dest" "$(stat -c '%a' "$dest" 2>/dev/null || echo 755)" <<< "$wanted"
}

# require_vars <NAME...> - fail loudly when a value a template depends on is
# empty. Without this an undefined variable renders as an empty string and the
# broken result lands in /etc, where it is much harder to notice.
require_vars() {
    local name
    local missing=()
    for name in "$@"; do
        [ -n "${!name:-}" ] || missing+=("$name")
    done
    if [ ${#missing[@]} -gt 0 ]; then
        print_error "Missing required value(s): ${missing[*]}"
        return 1
    fi
}

# render <template> <destination> [mode] - substitute ${VAR} from the current
# environment. envsubst comes from gettext-base, which the installer ensures.
render() {
    local template="$1"
    local dest="$2"
    local mode="${3:-0644}"
    local rendered

    if [ ! -f "$template" ]; then
        print_error "Missing template: $template"
        return 1
    fi

    # envsubst turns an undefined variable into an empty string without
    # complaining, which is how an empty User= reaches /etc/systemd. So the
    # template states its own requirements: every ${NAME} it mentions must be
    # set and non-empty before anything is written.
    # `|| true` is load-bearing: a template with no placeholders at all makes
    # grep exit 1, which under `set -e` would abort the caller mid-way through
    # writing its configuration.
    local names
    names="$(grep -o '[$][{][A-Za-z_][A-Za-z0-9_]*[}]' "$template" \
        | tr -d '${}' | sort -u | tr '\n' ' ' || true)"
    # Deliberate word splitting: require_vars takes one name per argument.
    # shellcheck disable=SC2086
    if [ -n "$names" ] && ! require_vars $names; then
        print_error "Cannot render $template"
        return 1
    fi

    rendered="$(envsubst < "$template")"

    # Redirected rather than piped, as in kernel_cmdline_set: piped, the
    # ROOT_FILE_CHANGED the callers test never left the subshell, and the udev
    # rules written for the autostart were never reloaded.
    write_root_file "$dest" "$mode" <<< "$rendered"
}

# ---------------------------------------------------------------------------
# Capability detection - what this host can do, not what board it is
# ---------------------------------------------------------------------------

# Firmware config path: Bookworm and later use /boot/firmware, older images
# /boot. A mini PC has neither, and every device-tree step is skipped there.
boot_config_path() {
    local candidate
    for candidate in /boot/firmware/config.txt /boot/config.txt; do
        if [ -f "$candidate" ]; then
            printf '%s' "$candidate"
            return 0
        fi
    done
    return 1
}

has_boot_config() { boot_config_path > /dev/null; }

has_wayfire() { [ -f /etc/wayfire/defaults.ini ]; }

# labwc replaced Wayfire on Raspberry Pi OS at the end of 2024, and is the only
# desktop Trixie ships: a kiosk step that knew only Wayfire left the taskbar up.
has_labwc() { [ -f /etc/xdg/labwc/autostart ] || [ -f "$HOME/.config/labwc/autostart" ]; }

# GRUB as Debian and Ubuntu package it: /etc/default/grub.d/*.cfg is read after
# /etc/default/grub, which is what lets the booth add to it without editing it.
has_grub() { [ -f /etc/default/grub ] && command -v update-grub > /dev/null 2>&1; }

has_systemd() { command -v systemctl > /dev/null 2>&1; }

has_unit() {
    has_systemd || return 1
    systemctl list-unit-files 2>/dev/null | grep -q "^$1"
}

has_spi_device() { ls /dev/spidev* > /dev/null 2>&1; }

# Running, not merely installed: a Bullseye image can carry NetworkManager
# while dhcpcd owns the interfaces.
has_networkmanager() { has_systemd && systemctl is-active --quiet NetworkManager.service; }

# wireless_interface - the first wireless interface: wlan0 on a Pi, whatever
# name the adapter has on a mini PC.
wireless_interface() {
    local candidate
    for candidate in /sys/class/net/*; do
        if [ -d "$candidate/wireless" ]; then
            basename "$candidate"
            return 0
        fi
    done
    return 1
}

# The debug hotspot install.sh creates (DEBUG_HOTSPOT), as NetworkManager names
# it, and the booth's address on it. doctor.sh reports on the same one.
DEBUG_HOTSPOT_CONNECTION=photobooth-debug
DEBUG_HOTSPOT_ADDRESS=10.42.0.1

# ---------------------------------------------------------------------------
# Interaction
# ---------------------------------------------------------------------------

ask_yes_no() {
    local prompt="$1"
    local answer
    while true; do
        read -r -p "$prompt (y/n): " answer
        case "$answer" in
            [Yy]*) return 0 ;;
            [Nn]*) return 1 ;;
            *) echo "Please answer yes (y) or no (n)." ;;
        esac
    done
}

# ask_yes_no_var <VAR> <prompt> - fill VAR with yes/no unless the profile
# already answered it. This is what lets --profile and the interactive run
# share a single code path.
ask_yes_no_var() {
    local var="$1"
    local prompt="$2"
    if [ "${!var:-ask}" != "ask" ]; then
        return 0
    fi
    if ask_yes_no "$prompt"; then
        printf -v "$var" 'yes'
    else
        printf -v "$var" 'no'
    fi
}

enabled() { [ "${1:-no}" = "yes" ]; }

# random_password [length] - letters and digits only, less the ones read for one
# another (0 and O, 1, l and I): people copy it by hand. No punctuation, so the value goes into
# sed, config.ini and a NetworkManager keyfile without quoting. Not
# `tr -dc < /dev/urandom | head`: head closing the pipe kills tr, and under
# pipefail that stopped the installer on the very line meant to print it.
random_password() {
    python3 -c 'import secrets, string, sys
alphabet = [c for c in string.ascii_letters + string.digits if c not in "0O1lI"]
print("".join(secrets.choice(alphabet) for _ in range(int(sys.argv[1]))))' "${1:-16}"
}

# ---------------------------------------------------------------------------
# Config reading
# ---------------------------------------------------------------------------

# booth_config <KEY> - read one resolved value out of config.ini through the
# application's own libs/config.py, so the shell never re-implements the
# parsing, the fallbacks or the "None means disabled" convention.
booth_config() {
    local key="$1"
    "${PHOTOBOOTH_PYTHON:-python3}" "${PHOTOBOOTH_DIR:?}/tools/booth_config.py" "$key"
}

# config_ini_set <KEY> <value> - rewrite one existing `KEY = value` line of
# config.ini, leaving its comments and every other line alone. Says nothing when
# the value is already the one asked for, so a re-run stays quiet.
config_ini_set() {
    local key="$1"
    local value="$2"
    local file="${PHOTOBOOTH_DIR:?}/config.ini"
    if [ ! -f "$file" ] || ! grep -q "^${key} *=" "$file"; then
        return 0
    fi
    if grep -q "^${key} *= *${value} *\$" "$file"; then
        return 0
    fi
    run sed -i "s/^${key} *=.*/${key} = ${value}/" "$file"
    is_dry_run || print_success "config.ini: ${key} = ${value}"
}
