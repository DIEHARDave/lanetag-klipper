#!/bin/sh
# Install LaneTag for HelixScreen (the screen plugin) alongside LaneTag for
# Klipper. Every installer of this repository runs it at its end:
#
#   sh install-screen.sh <Moonraker config folder>
#
# It runs lanetag-helixscreen's manual-install.sh, once:
#   - only when HelixScreen is on the printer (<config>/helixscreen exists);
#   - not when the screen plugin is already there (any install);
#   - not again after that: it leaves <config>/helixscreen/
#     lanetag-klipper.screen-offered, so an update that reruns the installer
#     doesn't bring back a screen plugin you removed. Printer Plugins writes
#     the same file when its Community tab installs LaneTag for Klipper (it
#     asks about the screen plugin itself).
#   - not with LANETAG_SCREEN=no in the environment.
# The screen plugin gets no update entry: Printer Plugins' HelixScreen tab
# updates it, or run lanetag-helixscreen's manual-install.sh again.
# It never fails the install it runs in.

CONFIG_DIR=${1:-}
SCRIPT=https://raw.githubusercontent.com/DIEHARDave/lanetag-helixscreen/main/manual-install.sh
ZMOD_ROOT=/usr/data/.mod/.zmod

msg() { printf 'LaneTag for HelixScreen: %s\n' "$*"; }

[ "${LANETAG_SCREEN:-yes}" != no ] || exit 0
[ -n "$CONFIG_DIR" ] && [ -d "$CONFIG_DIR/helixscreen" ] || exit 0
MARK="$CONFIG_DIR/helixscreen/lanetag-klipper.screen-offered"
[ -e "$MARK" ] && exit 0

if [ -e "$CONFIG_DIR/helixscreen/plugins/lanetag" ]; then
    : > "$MARK" 2> /dev/null
    exit 0
fi

msg "installing the screen plugin (LANETAG_SCREEN=no skips it)"
# Each way to download, in turn, until one works: some printers have one
# that can't do HTTPS to GitHub (the Creator 5's system curl has no CA
# certificates, Zmod's busybox wget fails, Kiln OS's wget has no HTTPS).
get() {   # get FILE
    if command -v curl > /dev/null 2>&1 && curl -fsSL "$SCRIPT" > "$1" 2> /dev/null; then
        return 0
    fi
    # Zmod: the curl in Zmod's own root can.
    if [ -x "$ZMOD_ROOT/usr/bin/curl" ] && chroot "$ZMOD_ROOT" curl -fsSL "$SCRIPT" > "$1" 2> /dev/null; then
        return 0
    fi
    if command -v python3 > /dev/null 2>&1 && python3 -c 'import sys, urllib.request; sys.stdout.buffer.write(urllib.request.urlopen(sys.argv[1], timeout=60).read())' "$SCRIPT" > "$1" 2> /dev/null; then
        return 0
    fi
    command -v wget > /dev/null 2>&1 && wget -q -O "$1" "$SCRIPT" 2> /dev/null
}

TMP=$(mktemp "${TMPDIR:-/tmp}/lanetag-screen.XXXXXX") || exit 0
if get "$TMP" &&[ -s "$TMP" ] && CONFIG_DIR="$CONFIG_DIR" sh "$TMP"; then
    : > "$MARK" 2> /dev/null
else
    msg "not installed (no network?). It is tried again at the next install or update."
fi
rm -f "$TMP"
exit 0
