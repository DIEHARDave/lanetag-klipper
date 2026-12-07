#!/bin/bash
# Removes LaneTag for Klipper from the Snapmaker U1 and gives the readers
# back to the detection system used before (OpenRFID unless install.sh
# recorded something else). Leaves the repository directory in place.

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-/home/lava/klipper}"
EXTENDED="${EXTENDED:-/home/lava/printer_data/config/extended}"
EXTENDED2_CFG="/oem/printer_data/config/extended/extended2.cfg"
CONFIG_TOOL=/usr/local/bin/extended-config.py
FUNCTIONS_FILE=/usr/local/share/firmware-config/functions/16_settings_lanetag_klipper.yaml

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }

rm -f "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py" "${KLIPPER_DIR}/klippy/extras/ff_nfc.py"
rm -f "${EXTENDED}/klipper/lanetag_macros.cfg"
if [ -f "$FUNCTIONS_FILE" ]; then
    rm -f "$FUNCTIONS_FILE"
    /etc/init.d/S99firmware-config restart > /dev/null 2>&1 || true
fi
# lanetag_nfc.cfg: its name up to v0.11.
for cfg in lanetag_klipper.cfg lanetag_nfc.cfg; do
    if [ -f "${EXTENDED}/klipper/${cfg}" ]; then
        mv "${EXTENDED}/klipper/${cfg}" "${EXTENDED}/${cfg}.removed"
    fi
done

before=openrfid
[ -s "${REPO_DIR}/.rfid_before_install" ] && before=$(cat "${REPO_DIR}/.rfid_before_install")
case "$before" in
    openrfid|openrfid-generic|snapmaker|external) ;;
    *) before=openrfid ;;
esac
echo "Filament Detection: $before"
"$CONFIG_TOOL" add "$EXTENDED2_CFG" components rfid "$before"
rm -f "${REPO_DIR}/.rfid_before_install"
# The overlay flag only goes if install.sh set it (other changes may need it).
if [ -f "${REPO_DIR}/.debug_set_by_install" ]; then
    rm -f /oem/.debug "${REPO_DIR}/.debug_set_by_install"
    sync
    echo "Removed /oem/.debug: the root overlay resets again on the next reboot"
fi
/etc/init.d/S59rfid-support restart
/etc/init.d/S60klipper restart
/etc/init.d/S99openrfid start || true
echo "Done. Your settings were kept in ${EXTENDED}/lanetag_klipper.cfg.removed"
