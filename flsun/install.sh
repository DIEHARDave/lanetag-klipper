#!/bin/bash
# LaneTag for Klipper (lanetag-klipper) installer for the FLSun T1 / T1 Pro (formerly FLSUN_NFC).
# DeltaKit Updater runs it (plugin lanetag-klipper); by hand, as the pi user:
#
#   cd ~ && git clone https://github.com/DIEHARDave/lanetag-klipper.git
#   ~/lanetag-klipper/flsun/install.sh
#
# It replaces an FLSUN_NFC install, or one from before v0.12, in place: the
# Klipper module flsun_nfc.py, section [flsun_nfc], config flsun_nfc.cfg and
# flsun_nfc_user*.cfg, and udev rules become lanetag_klipper.py,
# [lanetag_klipper], lanetag_klipper.cfg and lanetag_klipper_user*.cfg, with
# your settings. (An install that is only updated gets the same from the
# Klipper module at its next start.)

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${HOME}/printer_data/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
# Where plugins' [include] lines go with DeltaKit Klipper; the DeltaKit Updater
# makes this file. Without it, they go in printer.cfg.
PLUGIN_INCLUDES="${CONFIG_DIR}/deltakit_plugin_includes.cfg"
INCLUDE_CFG="$PRINTER_CFG"
[ ! -f "$PLUGIN_INCLUDES" ] || INCLUDE_CFG="$PLUGIN_INCLUDES"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
MOONRAKER_DIR="${HOME}/moonraker"
UDEV_RULES="99-lanetag-klipper.rules 61-lanetag-klipper-mcu.rules"
OLD_UDEV_RULES="99-flsun-nfc.rules 61-flsun-nfc-mcu.rules"
INCLUDE="[include lanetag_klipper.cfg]"
SAVE_MARK="#*# <---------------------- SAVE_CONFIG ---------------------->"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNOTE:\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run as the pi user, not root (sudo is used where needed)"
[ -f "$PRINTER_CFG" ] || die "$PRINTER_CFG not found"
[ -f "$MOONRAKER_CONF" ] || die "$MOONRAKER_CONF not found"

msg "Linking the Klipper module"
linked=0
for klipper in "${HOME}/klipper-upstream" "${HOME}/klipper"; do
    extras="${klipper}/klippy/extras"
    [ -d "$extras" ] || continue
    ln -sfn "${REPO_DIR}/flsun/lanetag_klipper.py" "${extras}/lanetag_klipper.py"
    rm -f "${extras}/flsun_nfc.py"
    linked=1
    exclude="${klipper}/.git/info/exclude"
    if [ -d "$(dirname "$exclude")" ] && ! grep -qx "klippy/extras/lanetag_klipper.py" "$exclude" 2> /dev/null; then
        echo "klippy/extras/lanetag_klipper.py" >> "$exclude"
    fi
done
[ "$linked" = 1 ] || die "no Klipper found in ${HOME}/klipper-upstream or ${HOME}/klipper"

# Before v0.12: [include flsun_nfc.cfg] and your [flsun_nfc] settings in
# flsun_nfc_user*.cfg.
if grep -q '^\[include flsun_nfc\.cfg\]' "$PRINTER_CFG"; then
    msg "Moving [flsun_nfc] to its new name, [lanetag_klipper]"
    [ -f "${PRINTER_CFG}.before-lanetag_klipper" ] || cp "$PRINTER_CFG" "${PRINTER_CFG}.before-lanetag_klipper"
    sed -i 's/^\[include flsun_nfc\.cfg\]/[include lanetag_klipper.cfg]/' "$PRINTER_CFG"
fi
for old in "${CONFIG_DIR}"/flsun_nfc_user*.cfg; do
    [ -f "$old" ] && [ ! -L "$old" ] || continue
    new="${CONFIG_DIR}/lanetag_klipper_user${old##*/flsun_nfc_user}"
    [ -e "$new" ] && continue
    sed 's/^\[flsun_nfc\]/[lanetag_klipper]/' "$old" > "$new"
    mv "$old" "${old}.before-lanetag_klipper"
done
[ -L "${CONFIG_DIR}/flsun_nfc.cfg" ] && rm -f "${CONFIG_DIR}/flsun_nfc.cfg"

msg "Including lanetag_klipper.cfg in $(basename "$INCLUDE_CFG")"
ln -sfn "${REPO_DIR}/flsun/lanetag_klipper.cfg" "${CONFIG_DIR}/lanetag_klipper.cfg"
if ! grep -qsF "$INCLUDE" "$PRINTER_CFG" "$PLUGIN_INCLUDES"; then
    cp "$INCLUDE_CFG" "${INCLUDE_CFG}.lanetag_klipper.bak"
    awk -v inc="$INCLUDE" -v mark="$SAVE_MARK" '
        !done && index($0, mark) == 1 { print inc; print ""; done = 1 }
        { print }
        END { if (!done) { print ""; print inc } }' "${INCLUDE_CFG}.lanetag_klipper.bak" > "$INCLUDE_CFG"
fi

msg "Giving Klipper (user pi) access to USB readers"
for rule in $OLD_UDEV_RULES; do
    sudo rm -f "/etc/udev/rules.d/${rule}"
done
for rule in $UDEV_RULES; do
    sudo install -m 644 "${REPO_DIR}/flsun/${rule}" "/etc/udev/rules.d/${rule}"
done
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --action=add
sudo udevadm trigger --subsystem-match=tty --action=add
sudo udevadm settle
# -e: nothing where the port does not exist (the V400, whose Klipper config names
# the mainboard by its port, so by-id does not matter there).
mainboard=$(readlink -e /dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0 2> /dev/null || true)
byid=$(readlink -f /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0 2> /dev/null || true)
if [ -n "$mainboard" ] && [ "$mainboard" != "$byid" ]; then
    die "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0 points to $byid, not the mainboard ($mainboard). Unplug CH340 USB devices other than the mainboard and run install.sh again; don't restart Klipper until then."
fi
for group in dialout plugdev; do
    id -nG | tr ' ' '\n' | grep -qx "$group" || sudo usermod -aG "$group" "$USER"
done

msg "Adding the Moonraker update manager entry"
# Up to v0.9.0 the entry was [update_manager lanetag-nfc] in lanetag-nfc.conf
# (DeltaKit Updater: plugin lanetag-nfc, now lanetag-klipper). A hand install
# keeps that file's settings under the new name.
if [ -f "${CONFIG_DIR}/lanetag-nfc.conf" ]; then
    if [ ! -f "${CONFIG_DIR}/lanetag-klipper.conf" ]; then
        sed 's/^\(#*\)\[update_manager lanetag-nfc\]/\1[update_manager lanetag-klipper]/' \
            "${CONFIG_DIR}/lanetag-nfc.conf" > "${CONFIG_DIR}/lanetag-klipper.conf"
    fi
    rm -f "${CONFIG_DIR}/lanetag-nfc.conf"
fi
if grep -q '^\[include lanetag-nfc\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag-klipper.bak"
    sed -i 's/^\[include lanetag-nfc\.conf\]/[include lanetag-klipper.conf]/' "$MOONRAKER_CONF"
fi
if [ ! -f "${CONFIG_DIR}/lanetag-klipper.conf" ]; then
    sed "s#@REPO_DIR@#${REPO_DIR}#" "${REPO_DIR}/flsun/lanetag-klipper.conf" > "${CONFIG_DIR}/lanetag-klipper.conf"
fi
if ! grep -q '^\[include lanetag-klipper\.conf\]' "$MOONRAKER_CONF"; then
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag-klipper.bak"
    printf '\n[include lanetag-klipper.conf]\n' >> "$MOONRAKER_CONF"
fi
# FLSUN_NFC's own update entry (the repo it pointed at is retired).
if grep -q '^\[include flsun_nfc\.conf\]' "$MOONRAKER_CONF"; then
    sed -i '/^\[include flsun_nfc\.conf\]/d' "$MOONRAKER_CONF"
fi
rm -f "${CONFIG_DIR}/flsun_nfc.conf"

msg "Adding the scale page to Moonraker (/server/lanetag/scale)"
ln -sfn "${REPO_DIR}/moonraker/lanetag-web.conf" "${CONFIG_DIR}/lanetag-web.conf"
[ -f "${MOONRAKER_CONF}.lanetag-klipper.bak" ] || cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag-klipper.bak"
sh "${REPO_DIR}/moonraker/link.sh" install "$MOONRAKER_DIR" "$MOONRAKER_CONF" lanetag-web.conf \
    || warn "the scale page was not added (tags work without it)"

# The screen plugin, once, if HelixScreen is here (see install-screen.sh).
sh "${REPO_DIR}/install-screen.sh" "$CONFIG_DIR" || true

msg "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker
state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" \
    | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
case "$state" in
    printing|paused) echo "A print is $state; LaneTag for Klipper starts at Klipper's next restart." ;;
    *) sudo systemctl restart klipper ;;
esac

if [ -d "${HOME}/FLSUN_NFC" ] && [ "${HOME}/FLSUN_NFC" != "$REPO_DIR" ]; then
    msg "LaneTag for Klipper replaced FLSUN_NFC; ~/FLSUN_NFC is no longer used and can be deleted."
fi
msg "Done. Plug in a reader and run NFC_STATUS in the console."
