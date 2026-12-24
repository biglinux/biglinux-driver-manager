#!/bin/bash
# udev-notify.sh — Check if a newly connected device has an available driver
# in the Big Driver Manager database and show a dialog to the user.
#
# Called by the udev rule via systemd-run (runs as root). Finds the active
# graphical session and launches the GTK dialog as that user.
# Uses a pre-built cache file for fast lookups (~1ms).

set -euo pipefail

readonly CACHE_FILE="${BDM_CACHE_FILE:-/var/cache/big-driver-manager/ids_cache.txt}"
readonly DIALOG_SCRIPT="${BDM_DIALOG_SCRIPT:-/usr/share/big-driver-manager/udev-driver-dialog.py}"
readonly RUNTIME_BASE="${RUNTIME_DIRECTORY:-${BDM_RUNTIME_DIR:-/run/big-driver-manager}}"
readonly STATE_DIR="${RUNTIME_BASE}/notify-state"
readonly GLOBAL_LOCK_FILE="${RUNTIME_BASE}/notify.lock"
readonly COOLDOWN="${BDM_COOLDOWN:-30}" # seconds between notifications for the same device
# At most this many notifications in 5 minutes, whatever the device, as
# login-check-drivers.sh MAX_DIALOGS: a hub plugged in must not flood the user.
readonly MAX_CONCURRENT="${BDM_MAX_CONCURRENT:-3}"
readonly PACMAN_BIN="${BDM_PACMAN_BIN:-pacman}"
readonly LOGINCTL_BIN="${BDM_LOGINCTL_BIN:-loginctl}"
readonly SYSTEMD_RUN_BIN="${BDM_SYSTEMD_RUN_BIN:-systemd-run}"
readonly PYTHON_BIN="${BDM_PYTHON_BIN:-python3}"
readonly SYSFS_ROOT="${BDM_SYSFS_ROOT:-/sys}"
# Seconds to wait for a kernel driver to bind before notifying
readonly DRIVER_WAIT="${BDM_DRIVER_WAIT:-5}"

# Arguments from udev rule
BUS="${1:-}"     # "usb" or "pci"
VENDOR="${2:-}"  # vendor ID (hex)
DEVICE="${3:-}"  # device/product ID (hex)
DEVPATH="${4:-}" # sysfs devpath (e.g. /devices/pci0000:00/.../2-2.3)

[[ -z "$BUS" || -z "$VENDOR" || -z "$DEVICE" ]] && exit 0

# Normalize to uppercase, remove 0x prefix
VENDOR="${VENDOR^^}"
DEVICE="${DEVICE^^}"
VENDOR="${VENDOR#0X}"
DEVICE="${DEVICE#0X}"

SEARCH_ID="${VENDOR}:${DEVICE}"

# Ensure cache and dialog script exist
[[ -f "$CACHE_FILE" ]] || exit 0
[[ -f "$DIALOG_SCRIPT" ]] || exit 0

# Fast lookup in the pre-built cache (~1ms for ~1400 lines)
# Cache format: VID:DID<TAB>category<TAB>driver_name<TAB>package<TAB>description
# Exact match on the ID column (a plain grep could hit a description).
mapfile -t MATCHES < <(awk -F'\t' -v id="$SEARCH_ID" '$1 == id' "$CACHE_FILE" 2>/dev/null)

# One installed package serves its whole category; an all-in-one still needs
# the scanner's once it has the printer's.
declare -A SERVED=()
for match in "${MATCHES[@]}"; do
    IFS=$'\t' read -r _ category _ package _ <<<"$match"
    "$PACMAN_BIN" -Qq "$package" &>/dev/null && SERVED["$category"]=1
done
CATEGORY=""
for match in "${MATCHES[@]}"; do
    IFS=$'\t' read -r _ category DRIVER_NAME PACKAGE DESCRIPTION <<<"$match"
    [[ -n "${SERVED[$category]:-}" ]] && continue
    CATEGORY="$category"
    break
done
[[ -n "$CATEGORY" ]] || exit 0

# For hardware drivers, stay quiet when the kernel already drives the device
# (e.g. RTL8153 adapters work with the built-in r8152 module). Interface
# drivers bind a moment after the "add" event, so wait a few seconds.
if [[ "$CATEGORY" == "device-ids" && -n "$DEVPATH" ]]; then
    for ((i = 0; i < DRIVER_WAIT; i++)); do
        sleep 1
        [[ -d "${SYSFS_ROOT}${DEVPATH}" ]] || exit 0 # unplugged meanwhile
        for drv in "${SYSFS_ROOT}${DEVPATH}"/*:*/driver; do
            [[ -e "$drv" ]] || continue
            driver=$(readlink -f "$drv") || continue # unplugged meanwhile
            [[ "${driver##*/}" =~ ^(usbfs|usbhid)$ ]] && continue
            exit 0
        done
    done
fi

# Create a root-owned runtime directory in /run, never in a world-writable path.
# Taken only now: the driver wait above must not serialize hotplug events.
install -d -m 0755 "$RUNTIME_BASE" "$STATE_DIR"
exec 9>"$GLOBAL_LOCK_FILE"
flock 9

# Rate-limit: avoid duplicate dialogs for the same device; an all-in-one's
# printer and scanner are told about apart.
STATE_FILE="${STATE_DIR}/${SEARCH_ID//:/_}_${CATEGORY}"
if [[ -f "$STATE_FILE" ]]; then
    LOCK_AGE=$(($(date +%s) - $(stat -c %Y "$STATE_FILE" 2>/dev/null || echo 0)))
    [[ $LOCK_AGE -lt $COOLDOWN ]] && exit 0
fi

recent_count=$(find "$STATE_DIR" -maxdepth 1 -type f -mmin -5 2>/dev/null | wc -l)
if [[ "$recent_count" -ge "$MAX_CONCURRENT" ]]; then
    exit 0
fi

# Find active graphical session and launch dialog as that user
while IFS= read -r session_id; do
    [[ -z "$session_id" ]] && continue

    SESSION_USER=$("$LOGINCTL_BIN" show-session "$session_id" -p Name --value 2>/dev/null || true)
    SESSION_TYPE=$("$LOGINCTL_BIN" show-session "$session_id" -p Type --value 2>/dev/null || true)
    SESSION_STATE=$("$LOGINCTL_BIN" show-session "$session_id" -p State --value 2>/dev/null || true)
    SESSION_CLASS=$("$LOGINCTL_BIN" show-session "$session_id" -p Class --value 2>/dev/null || true)

    # The active graphical session of a person: never the login screen's
    # account, whose dialog would open the Driver Manager on the login screen.
    [[ "$SESSION_TYPE" == "x11" || "$SESSION_TYPE" == "wayland" ]] || continue
    [[ "$SESSION_STATE" == "active" ]] || continue
    [[ "$SESSION_CLASS" == "user" ]] || continue
    [[ -n "$SESSION_USER" ]] || continue

    # The user's own manager knows the session's display, authority and
    # language; logind does not say which Wayland socket the session uses.
    # The cooldown starts with a dialog shown, not with a device seen at the
    # login screen.
    if "$SYSTEMD_RUN_BIN" --user --machine="${SESSION_USER}@.host" --no-block --collect \
        "$PYTHON_BIN" "$DIALOG_SCRIPT" \
        "$BUS" "$VENDOR" "$DEVICE" "$CATEGORY" "$DRIVER_NAME" "$PACKAGE" "$DESCRIPTION"; then
        printf '%s\n' "$SESSION_USER" >"$STATE_FILE"
    fi
    break # Only show on the first active graphical session

done < <("$LOGINCTL_BIN" list-sessions --no-legend 2>/dev/null | awk '{print $1}')

# Clean old state files (>5 min) from the protected runtime directory.
find "$STATE_DIR" -mindepth 1 -maxdepth 1 -type f -mmin +5 -delete 2>/dev/null || true
