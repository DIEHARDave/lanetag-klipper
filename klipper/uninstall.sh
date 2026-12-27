#!/bin/bash
# Removes what klipper/install.sh added. The clone itself stays; delete it
# afterwards if you like. Run as the user Klipper runs as.

set -e

PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIR="${KLIPPER_DIR:-${HOME}/klipper}"
MOONRAKER_DIR="${MOONRAKER_DIR:-${HOME}/moonraker}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }

# drop_include FILE REGEX: FILE without the lines matching REGEX, and without
# the blank line the installer put next to each (after it, above SAVE_CONFIG's
# block; before it, at the end of a file).
drop_include() {
    awk -v re="$2" '
        function flush() { if (have) print held; have = 0 }
        pending && $0 == "" { pending = 0; next }
        pending { if (have && held == "") have = 0; pending = 0 }
        $0 ~ re { pending = 1; next }
        { flush(); held = $0; have = 1 }
        END { if (pending && have && held == "") have = 0; flush() }' "$1"
}

[ "$(id -u)" -ne 0 ] || { echo "run as the user Klipper runs as, not root" >&2; exit 1; }

msg "Removing the Klipper module and config include"
# ff_nfc: the names up to v0.11.
rm -f "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py" "${KLIPPER_DIR}/klippy/extras/ff_nfc.py"
INCLUDES='^[[]include (lanetag_klipper|ff_nfc)[.]cfg[]]$'
if [ -f "$PRINTER_CFG" ] && grep -qE "$INCLUDES" "$PRINTER_CFG"; then
    cp "$PRINTER_CFG" "${PRINTER_CFG}.lanetag_klipper-uninstall.bak"
    drop_include "${PRINTER_CFG}.lanetag_klipper-uninstall.bak" "$INCLUDES" > "$PRINTER_CFG"
fi
# Symlinks into the clone; your own [lanetag_klipper] settings elsewhere stay.
for cfg in lanetag_klipper.cfg ff_nfc.cfg; do
    [ -L "${CONFIG_DIR}/${cfg}" ] && rm -f "${CONFIG_DIR}/${cfg}"
done

msg "Removing the Moonraker update manager entry"
# lanetag-nfc.conf: the name up to v0.9.0.
INCLUDES='^[[]include lanetag-(klipper|nfc)[.]conf[]]$'
if [ -f "$MOONRAKER_CONF" ] && grep -qE "$INCLUDES" "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper-uninstall.bak"
    drop_include "${MOONRAKER_CONF}.lanetag_klipper-uninstall.bak" "$INCLUDES" > "$MOONRAKER_CONF"
fi
rm -f "${CONFIG_DIR}/lanetag-klipper.conf" "${CONFIG_DIR}/lanetag-nfc.conf"

msg "Removing the scale page from Moonraker"
sh "${REPO_DIR}/moonraker/link.sh" remove "$MOONRAKER_DIR" "$MOONRAKER_CONF" lanetag-web.conf "$CONFIG_DIR" || true
rm -f "${CONFIG_DIR}/lanetag-web.conf"

msg "Removing the udev rule"
sudo rm -f /etc/udev/rules.d/99-lanetag-klipper.rules /etc/udev/rules.d/99-lanetag-nfc.rules
sudo udevadm control --reload-rules

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
sudo systemctl restart klipper
msg "Done. Remove any [lanetag_klipper] (or old [ff_nfc]) section you added yourself."
