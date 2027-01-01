#!/bin/bash
# LaneTag for Klipper (lanetag-klipper) installer for any Klipper printer with Moonraker (Sovol,
# Voron, RatRig, ...). Zmod and Kiln OS have their own install paths; see
# README.md.
#
#   cd ~ && git clone https://github.com/DIEHARDave/lanetag-klipper.git
#   ~/lanetag-klipper/klipper/install.sh
#
# Run it as the user Klipper runs as (not root); sudo is used for the udev
# rule and the service restarts. Running it again is safe.
#
# Environment: PRINTER_DATA (default ~/printer_data), KLIPPER_DIR (default
# ~/klipper), MOONRAKER_DIR (default ~/moonraker), KLIPPY_ENV (default
# ~/klippy-env).

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
KLIPPER_DIR="${KLIPPER_DIR:-${HOME}/klipper}"
MOONRAKER_DIR="${MOONRAKER_DIR:-${HOME}/moonraker}"
KLIPPY_ENV="${KLIPPY_ENV:-${HOME}/klippy-env}"
BLUETOOTH_SYS="${BLUETOOTH_SYS:-/sys/class/bluetooth}"    # for the tests
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
RULE="99-lanetag-klipper.rules"
INCLUDE="[include lanetag_klipper.cfg]"
SAVE_MARK="#*# <---------------------- SAVE_CONFIG ---------------------->"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNOTE:\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the user Klipper runs as, not root (sudo is used where needed)"
[ -d "${KLIPPER_DIR}/klippy/extras" ] || die "no Klipper at ${KLIPPER_DIR} (set KLIPPER_DIR)"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found (set PRINTER_DATA)"
[ -f "$MOONRAKER_CONF" ] || die "$MOONRAKER_CONF not found (set PRINTER_DATA)"
command -v python3 > /dev/null || die "python3 not found"

msg "Linking the Klipper module"
ln -sfn "${REPO_DIR}/klipper/lanetag_klipper.py" "${KLIPPER_DIR}/klippy/extras/lanetag_klipper.py"
exclude="${KLIPPER_DIR}/.git/info/exclude"
if [ -d "$(dirname "$exclude")" ] && ! grep -qx "klippy/extras/lanetag_klipper.py" "$exclude" 2> /dev/null; then
    # Keeps Moonraker from calling Klipper's checkout dirty.
    echo "klippy/extras/lanetag_klipper.py" >> "$exclude"
fi

# Up to v0.11 the module, config and section were ff_nfc: move them over
# (the Klipper module does the same at its start for an install that is
# only updated).
if [ -f "$PRINTER_CFG" ] && grep -q '^\[include ff_nfc\.cfg\]\|^\[ff_nfc\]' "$PRINTER_CFG"; then
    msg "Moving [ff_nfc] to its new name, [lanetag_klipper]"
    [ -f "${PRINTER_CFG}.before-lanetag_klipper" ] || cp "$PRINTER_CFG" "${PRINTER_CFG}.before-lanetag_klipper"
    sed -i -e 's/^\[include ff_nfc\.cfg\]/[include lanetag_klipper.cfg]/' -e 's/^\[ff_nfc\]/[lanetag_klipper]/' "$PRINTER_CFG"
fi
[ -L "${CONFIG_DIR}/ff_nfc.cfg" ] && rm -f "${CONFIG_DIR}/ff_nfc.cfg"
[ -L "${KLIPPER_DIR}/klippy/extras/ff_nfc.py" ] && rm -f "${KLIPPER_DIR}/klippy/extras/ff_nfc.py"
[ -f /etc/udev/rules.d/99-lanetag-nfc.rules ] && sudo rm -f /etc/udev/rules.d/99-lanetag-nfc.rules

msg "Including lanetag_klipper.cfg in printer.cfg"
ln -sfn "${REPO_DIR}/lanetag_klipper.cfg" "${CONFIG_DIR}/lanetag_klipper.cfg"
if ! grep -qF "$INCLUDE" "$PRINTER_CFG"; then
    cp "$PRINTER_CFG" "${PRINTER_CFG}.lanetag_klipper.bak"
    # Above SAVE_CONFIG's block, which must stay last.
    awk -v inc="$INCLUDE" -v mark="$SAVE_MARK" '
        !done && index($0, mark) == 1 { print inc; print ""; done = 1 }
        { print }
        END { if (!done) { print ""; print inc } }' "${PRINTER_CFG}.lanetag_klipper.bak" > "$PRINTER_CFG"
fi

msg "Giving Klipper access to USB readers"
sudo install -m 644 "${REPO_DIR}/klipper/${RULE}" "/etc/udev/rules.d/${RULE}"
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --action=add
sudo udevadm settle || true
for group in dialout plugdev; do
    getent group "$group" > /dev/null || continue
    id -nG | tr ' ' '\n' | grep -qx "$group" || sudo usermod -aG "$group" "$USER"
done
if systemctl is-active --quiet pcscd.socket pcscd.service 2> /dev/null; then
    warn "pcscd is running and claims PC/SC readers (ACR122U, ACR1552U) before LaneTag for Klipper can."
    warn "If you use one of those, stop it: sudo systemctl disable --now pcscd.socket pcscd.service"
fi

# A Bluetooth scale read with the printer's own Bluetooth needs dbus-fast in
# Klipper's Python. Tags work without it, so a failure here stops nothing.
if ls -d "${BLUETOOTH_SYS}"/hci* > /dev/null 2>&1 && [ -x "${KLIPPY_ENV}/bin/python" ] \
    && ! "${KLIPPY_ENV}/bin/python" -c "import dbus_fast.aio" 2> /dev/null; then
    msg "Adding dbus-fast to Klipper's Python (Bluetooth scales)"
    # Ready-made packages only: building it takes long on a printer.
    "${KLIPPY_ENV}/bin/python" -m pip install --quiet --disable-pip-version-check \
        --only-binary=:all: dbus-fast \
        || warn "dbus-fast was not installed; a Bluetooth scale stays off until it is (run install.sh again)."
fi

msg "Adding the Moonraker update manager entry"
# Up to v0.9.0 the entry was [update_manager lanetag-nfc] in lanetag-nfc.conf:
# keep that file's settings under the new name.
if [ -f "${CONFIG_DIR}/lanetag-nfc.conf" ]; then
    if [ ! -f "${CONFIG_DIR}/lanetag-klipper.conf" ]; then
        sed 's/^\(#*\)\[update_manager lanetag-nfc\]/\1[update_manager lanetag-klipper]/' \
            "${CONFIG_DIR}/lanetag-nfc.conf" > "${CONFIG_DIR}/lanetag-klipper.conf"
    fi
    rm -f "${CONFIG_DIR}/lanetag-nfc.conf"
fi
if grep -q '^\[include lanetag-nfc\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper.bak"
    sed -i 's/^\[include lanetag-nfc\.conf\]/[include lanetag-klipper.conf]/' "$MOONRAKER_CONF"
fi
if [ ! -f "${CONFIG_DIR}/lanetag-klipper.conf" ]; then
    sed "s#@REPO_DIR@#${REPO_DIR}#" "${REPO_DIR}/klipper/lanetag-klipper.conf" > "${CONFIG_DIR}/lanetag-klipper.conf"
fi
if ! grep -q '^\[include lanetag-klipper\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper.bak"
    printf '\n[include lanetag-klipper.conf]\n' >> "$MOONRAKER_CONF"
fi

msg "Adding the scale page to Moonraker (/server/lanetag/scale)"
ln -sfn "${REPO_DIR}/moonraker/lanetag-web.conf" "${CONFIG_DIR}/lanetag-web.conf"
[ -f "${MOONRAKER_CONF}.lanetag_klipper.bak" ] || cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper.bak"
sh "${REPO_DIR}/moonraker/link.sh" install "$MOONRAKER_DIR" "$MOONRAKER_CONF" lanetag-web.conf \
    || warn "the scale page was not added (tags work without it); set MOONRAKER_DIR and run install.sh again"

# The screen plugin, once, if HelixScreen is here (see install-screen.sh).
sh "${REPO_DIR}/install-screen.sh" "$CONFIG_DIR" || true

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "A print is $state; LaneTag for Klipper starts at Klipper's next restart." ;;
    *) sudo systemctl restart klipper ;;
esac

msg "Done. Plug in a reader and run NFC_STATUS in the console."
echo "    The scale page (LaneTag Bridge with a scale): http://<printer>/server/lanetag/scale"
echo "    A new group membership (dialout, plugdev) needs a reboot before Klipper has it."
