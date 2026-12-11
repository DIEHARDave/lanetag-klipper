#!/bin/bash
# LaneTag for Klipper (lanetag-klipper) installer for Qidi printers on
# Valve Oil (Max 3, Max 4, Plus4, ...): the external spool, slot 16 of the
# QIDI Box, via the "qidi" platform. Zmod, Kiln OS, the generic klipper
# path and the Snapmaker U1 have their own installers; see README.md.
#
#   cd ~ && git clone https://github.com/DIEHARDave/lanetag-klipper.git
#   ~/lanetag-klipper/qidi/install.sh
#
# Run it as the user Klipper runs as (not root); sudo is used for the udev
# rule, the group and the services. Running it again is safe: every step is
# idempotent, and qidi/reconcile.sh (installed as a boot-time oneshot)
# re-applies symlinks, config includes, the unit and the udev rule after
# QIDI firmware updates wipe them. Your settings go in qidi/qidi_user.cfg
# (survives updates; linked into printer_data/config).
#
# Environment: PRINTER_DATA (default ~/printer_data), KLIPPER_DIR (default:
# what vo_klipper_launch.py --check says will run, else ~/klipper),
# REPO_DIR (default: the clone this script lives in), UNIT_DIR (default
# /etc/systemd/system).

set -e
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root (sudo is used where needed)"
command -v python3 > /dev/null || die "python3 not found"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found (set PRINTER_DATA)"

msg "Finding the Klipper tree that runs"
KLIPPER_DIR="$(klipper_tree)"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR} (set KLIPPER_DIR)"
msg "Using ${KLIPPER_DIR}"

msg "Applying the module link, config includes, unit and udev rule"
bash "${REPO_DIR}/qidi/reconcile.sh"

if systemctl is-active --quiet pcscd.socket pcscd.service 2> /dev/null; then
    warn "pcscd is running and claims PC/SC readers (ACR122U, ACR1552U) before LaneTag for Klipper can."
    warn "If you use one of those, stop it: sudo systemctl disable --now pcscd.socket pcscd.service"
fi

restart_services

msg "Done. Plug in the reader on the front USB port and run NFC_STATUS in the console."
echo "    A new group membership (plugdev) needs a reboot before Klipper has it."
echo "    Undo: bash ${REPO_DIR}/qidi/uninstall.sh"
