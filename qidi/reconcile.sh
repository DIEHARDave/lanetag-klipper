#!/bin/bash
# Re-applies everything the qidi install adds: the Klipper module link in
# the tree that runs, the config symlinks, the printer.cfg includes, the
# reconcile unit, the udev rule and the plugdev group. Idempotent; safe to
# run any time. Installed as lanetag-qidi-reconcile.service (boot-time,
# before Klipper, after QIDI firmware updates wiped its work) and called by
# qidi/install.sh.

set -e
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

KLIPPER_DIR="$(klipper_tree)"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR} (set KLIPPER_DIR)"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found (set PRINTER_DATA)"

msg "Linking the Klipper module (${KLIPPER_DIR})"
ln -sfn "${REPO_DIR}/qidi/lanetag_klipper.py" "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py"
exclude="${KLIPPER_DIR}/.git/info/exclude"
if [ -d "$(dirname "$exclude")" ] && ! grep -qx "klippy/extras/lanetag_klipper.py" "$exclude" 2> /dev/null; then
    # Keeps Moonraker from calling Klipper's checkout dirty.
    echo "klippy/extras/lanetag_klipper.py" >> "$exclude"
fi

msg "Linking the config files and including them in printer.cfg"
ln -sfn "${REPO_DIR}/lanetag_klipper.cfg" "${CONFIG_DIR}/lanetag_klipper.cfg"
ln -sfn "${REPO_DIR}/qidi/qidi_user.cfg" "${CONFIG_DIR}/qidi_user.cfg"
# A pre-v0.12 install's old-named links go away with the new ones in place.
rm -f "${CONFIG_DIR}/ff_nfc.cfg" "${KLIPPER_DIR}/klippy/extras/ff_nfc.py"
add_includes

msg "Re-asserting the Moonraker update-manager entry"
render_update_conf
add_moonraker_include

msg "Rendering the reconcile unit (${UNIT})"
render_unit
run_root systemctl daemon-reload
run_root systemctl enable "${UNIT}" > /dev/null 2>&1 || true

msg "Giving Klipper access to USB readers"
run_root install -m 644 "${REPO_DIR}/klipper/99-lanetag-klipper.rules" /etc/udev/rules.d/99-lanetag-klipper.rules
run_root udevadm control --reload-rules
run_root udevadm trigger --subsystem-match=usb --action=add
run_root udevadm settle
user="${KLIPPER_USER:-$(stat -c %U "$PRINTER_DATA" 2> /dev/null || echo "$USER")}"
if ! id -nG "$user" 2> /dev/null | tr ' ' '\n' | grep -qx plugdev; then
    run_root usermod -aG plugdev "$user"
    warn "$user joins plugdev at the next login; until then the reader stays closed to Klipper."
fi
