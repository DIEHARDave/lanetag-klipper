#!/bin/bash
# Removes what qidi/install.sh added: the module link, the config
# symlinks, the printer.cfg includes, the udev rule and the reconcile
# unit. The clone stays (your qidi_user.cfg with it); delete it afterwards
# if you like. Run as the user Klipper runs as.

set -e
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root"
KLIPPER_DIR="$(klipper_tree)"

msg "Disabling and removing the reconcile unit"
run_root systemctl disable --now "${UNIT}" 2> /dev/null || true
if [ -n "${LANETAG_SANDBOX:-}" ]; then
    rm -f "${UNIT_DIR}/${UNIT}"
else
    run_root rm -f "${UNIT_DIR}/${UNIT}"
fi
run_root systemctl daemon-reload

msg "Removing the module link and the config includes"
rm -f "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py"
if [ -f "$PRINTER_CFG" ] && grep -q -e '\[include ff_nfc\.cfg\]' -e '\[include lanetag_klipper\.cfg\]' -e '\[include qidi_user\.cfg\]' "$PRINTER_CFG"; then
    cp "$PRINTER_CFG" "${PRINTER_CFG}.lanetag_klipper-uninstall.bak"
    grep -vx -e '\[include ff_nfc\.cfg\]' -e '\[include lanetag_klipper\.cfg\]' -e '\[include qidi_user\.cfg\]' \
        "${PRINTER_CFG}.lanetag_klipper-uninstall.bak" > "$PRINTER_CFG"
fi
# Symlinks into the clone; your own settings elsewhere stay.
rm -f "${CONFIG_DIR}/lanetag_klipper.cfg" "${CONFIG_DIR}/qidi_user.cfg"

msg "Removing the Moonraker update manager entry"
remove_moonraker_include
rm -f "${CONFIG_DIR}/${UPDATE_CONF_NAME}"

msg "Removing the udev rule"
run_root rm -f /etc/udev/rules.d/99-lanetag-klipper.rules
run_root udevadm control --reload-rules

restart_services

msg "Done. LaneTag for Klipper is off this printer."
