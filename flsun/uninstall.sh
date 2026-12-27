#!/bin/bash
# Removes LaneTag for Klipper from the FLSun T1. Spoolman spools and their linked
# tags are kept, and so is lanetag_klipper_user.cfg. Run as the pi user.

set -e

CONFIG_DIR="${HOME}/printer_data/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
PLUGIN_INCLUDES="${CONFIG_DIR}/deltakit_plugin_includes.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
MOONRAKER_DIR="${HOME}/moonraker"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }

# drop_include FILE REGEX: takes the lines matching REGEX out of FILE, and
# the blank line the installer put next to each (after it, above
# SAVE_CONFIG's block; before it, at the end of a file).
drop_include() {
    grep -qE "$2" "$1" || return 0
    awk -v re="$2" '
        function flush() { if (have) print held; have = 0 }
        pending && $0 == "" { pending = 0; next }
        pending { if (have && held == "") have = 0; pending = 0 }
        $0 ~ re { pending = 1; next }
        { flush(); held = $0; have = 1 }
        END { if (pending && have && held == "") have = 0; flush() }' "$1" > "$1.lanetag_klipper.tmp"
    cat "$1.lanetag_klipper.tmp" > "$1"
    rm -f "$1.lanetag_klipper.tmp"
}

[ "$(id -u)" -ne 0 ] || { echo "run as the pi user, not root" >&2; exit 1; }

msg "Removing the Klipper module and config"
for klipper in "${HOME}/klipper-upstream" "${HOME}/klipper"; do
    # flsun_nfc: the name up to v0.11.
    rm -f "${klipper}/klippy/extras/lanetag_klipper.py" "${klipper}/klippy/extras/flsun_nfc.py"
    exclude="${klipper}/.git/info/exclude"
    [ -f "$exclude" ] && sed -i -e '\|^klippy/extras/lanetag_klipper\.py$|d' \
        -e '\|^klippy/extras/flsun_nfc\.py$|d' "$exclude"
done
for cfg in "$PRINTER_CFG" "$PLUGIN_INCLUDES"; do
    [ ! -f "$cfg" ] || drop_include "$cfg" '^[[]include (lanetag_klipper|flsun_nfc)[.]cfg[]]'
done
rm -f "${CONFIG_DIR}/lanetag_klipper.cfg" "${CONFIG_DIR}/flsun_nfc.cfg"

msg "Removing the USB reader rules"
sudo rm -f /etc/udev/rules.d/99-lanetag-klipper.rules /etc/udev/rules.d/61-lanetag-klipper-mcu.rules \
    /etc/udev/rules.d/99-flsun-nfc.rules /etc/udev/rules.d/61-flsun-nfc-mcu.rules
sudo udevadm control --reload-rules

msg "Removing the Moonraker settings"
# lanetag-nfc.conf: the name up to v0.9.0.
drop_include "$MOONRAKER_CONF" '^[[]include lanetag-(klipper|nfc)[.]conf[]]'
rm -f "${CONFIG_DIR}/lanetag-klipper.conf" "${CONFIG_DIR}/lanetag-nfc.conf"

msg "Removing the scale page from Moonraker"
sh "${REPO_DIR}/moonraker/link.sh" remove "$MOONRAKER_DIR" "$MOONRAKER_CONF" lanetag-web.conf "$CONFIG_DIR" || true
rm -f "${CONFIG_DIR}/lanetag-web.conf"

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "A print is $state; Klipper drops LaneTag for Klipper at its next restart." ;;
    *) sudo systemctl restart klipper ;;
esac
msg "Done. Delete lanetag_klipper_user.cfg if you made one, then this clone."
