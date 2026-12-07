#!/bin/bash
# LaneTag for Klipper (lanetag-klipper) on the Snapmaker U1 with paxx12's
# Extended Firmware: reads the U1's built-in slot readers in place of
# OpenRFID. PAXX SpoolLink keeps doing the Spoolman lookup.
#
# Copy or clone the repository onto the printer, then as root:
#
#   bash /home/lava/printer_data/lanetag-klipper/snapmaker_u1/install.sh
#
# What it does: links the Klipper module into klippy/extras; makes the
# root overlay survive reboots by creating /oem/.debug (paxx12's flag:
# without it every reboot drops the link and Klipper stops on the unknown
# [lanetag_klipper] section; Extended Firmware's "Reset Extended" removes the flag);
# a firmware update still removes the link: run this again afterwards; puts
# lanetag_klipper.cfg into extended/klipper/ (lanetag_nfc.cfg with
# [ff_nfc] before v0.12: moved over with your settings); adds "LaneTag for Klipper" to
# Firmware Config's "Filament Detection" and picks it (stops OpenRFID and
# keeps the stock reader off; another choice there makes LaneTag for
# Klipper idle) and restarts Klipper. snapmaker_u1/uninstall.sh undoes it.
# Running it again is safe.

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KLIPPER_DIR="${KLIPPER_DIR:-/home/lava/klipper}"
EXTENDED="${EXTENDED:-/home/lava/printer_data/config/extended}"
EXTENDED2_CFG="/oem/printer_data/config/extended/extended2.cfg"
CFG="${EXTENDED}/klipper/lanetag_klipper.cfg"
OLD_CFG="${EXTENDED}/klipper/lanetag_nfc.cfg"
CONFIG_TOOL=/usr/local/bin/extended-config.py
FUNCTIONS_DIR=/usr/local/share/firmware-config/functions
FUNCTIONS_FILE=16_settings_lanetag_klipper.yaml
RFID_SETTING=lanetag-klipper

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR}"
[ -f "${KLIPPER_DIR}/klippy/extras/filament_detect.py" ] || die "no filament_detect: this is not a Snapmaker U1"
[ -x "$CONFIG_TOOL" ] || die "$CONFIG_TOOL missing: this needs paxx12's Extended Firmware"
[ -d "${EXTENDED}/klipper" ] || die "${EXTENDED}/klipper missing"
python3 -c "import spidev, gpiod" 2> /dev/null || die "python3 lacks spidev or gpiod"

state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) die "a print is $state; run this when the printer is idle" ;;
esac

msg "Linking the Klipper module"
ln -sfn "${REPO_DIR}/snapmaker_u1/lanetag_klipper.py" "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py"
chown -h lava:lava "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py" 2> /dev/null || true
# ff_nfc.py: the module's name up to v0.11.
rm -f "${KLIPPER_DIR}/klippy/extras/ff_nfc.py"

if [ ! -f /oem/.debug ]; then
    msg "Keeping the root overlay across reboots (/oem/.debug)"
    touch /oem/.debug
    touch "${REPO_DIR}/.debug_set_by_install"
    sync
fi

msg "Linking the macros (lanetag_macros.cfg)"
ln -sfn "${REPO_DIR}/snapmaker_u1/lanetag_macros.cfg" "${EXTENDED}/klipper/lanetag_macros.cfg"
chown -h lava:lava "${EXTENDED}/klipper/lanetag_macros.cfg" 2> /dev/null || true

if [ -f "$OLD_CFG" ] && [ ! -f "$CFG" ]; then
    msg "Moving ${OLD_CFG} ([ff_nfc]) to ${CFG} ([lanetag_klipper])"
    sed 's/^\[ff_nfc\]/[lanetag_klipper]/' "$OLD_CFG" > "$CFG"
    chown lava:lava "$CFG" 2> /dev/null || true
fi
# Not a .cfg any more, so Klipper doesn't load it next to the new one.
[ -f "$OLD_CFG" ] && mv "$OLD_CFG" "${OLD_CFG}.before-lanetag_klipper"

msg "Adding ${CFG}"
if [ ! -f "$CFG" ]; then
    cp "${REPO_DIR}/snapmaker_u1/lanetag_klipper.cfg" "$CFG"
    chown lava:lava "$CFG" 2> /dev/null || true
fi

if [ -d "$FUNCTIONS_DIR" ]; then
    msg "Adding 'LaneTag for Klipper' to Firmware Config's Filament Detection"
    install -m 644 "${REPO_DIR}/snapmaker_u1/${FUNCTIONS_FILE}" "${FUNCTIONS_DIR}/${FUNCTIONS_FILE}"
    /etc/init.d/S99firmware-config restart > /dev/null 2>&1 || true
else
    msg "No Firmware Config on this firmware: Filament Detection stays a file setting"
fi

msg "Filament Detection: LaneTag for Klipper (OpenRFID off, stock reader off)"
previous=$("$CONFIG_TOOL" get "$EXTENDED2_CFG" components rfid snapmaker 2> /dev/null || true)
case "$previous" in
    "$RFID_SETTING"|external) ;;
    *) echo "$previous" > "${REPO_DIR}/.rfid_before_install" ;;
esac
"$CONFIG_TOOL" add "$EXTENDED2_CFG" components rfid "$RFID_SETTING"
/etc/init.d/S99openrfid stop || true
/etc/init.d/S59rfid-support restart

# The screen plugin, once, if HelixScreen is here (see install-screen.sh).
sh "${REPO_DIR}/install-screen.sh" /home/lava/printer_data/config || true

msg "Restarting Klipper"
/etc/init.d/S60klipper restart

msg "Done. Run NFC_STATUS in the console; load a spool to read its tag."
echo "    Undo: bash ${REPO_DIR}/snapmaker_u1/uninstall.sh"
