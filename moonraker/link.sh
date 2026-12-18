#!/bin/sh
# Links LaneTag for Klipper's Moonraker part (the scale page,
# components/lanetag_web.py) into Moonraker, or removes it. The installers
# run it; POSIX sh, so it also runs in Zmod's chroot.
#
#   link.sh install MOONRAKER_DIR CONF_FILE INCLUDE
#   link.sh remove  MOONRAKER_DIR CONF_FILE INCLUDE CONFIG_DIR
#
# MOONRAKER_DIR: Moonraker's checkout (components/ or moonraker/components/
# inside). CONF_FILE: the Moonraker config file that gets the line
# "[include INCLUDE]". CONFIG_DIR (remove): Klipper's config folder, for the
# Mainsail sidebar entry the component added.
# Moonraker loads the part at its next start.

set -eu

ACTION=$1
MOON_DIR=$2
CONF_FILE=$3
INCLUDE="[include $4]"
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
SOURCE="$HERE/components/lanetag_web.py"

COMPONENTS=
for dir in "$MOON_DIR/moonraker/components" "$MOON_DIR/components"; do
    if [ -d "$dir" ]; then
        COMPONENTS=$dir
        break
    fi
done
if [ -z "$COMPONENTS" ]; then
    echo "lanetag_klipper: no Moonraker components folder in $MOON_DIR; scale page not linked" >&2
    exit 1
fi
TARGET="$COMPONENTS/lanetag_web.py"
# Moonraker's update manager calls a checkout with untracked files dirty.
EXCLUDE="$MOON_DIR/.git/info/exclude"
REL=${TARGET#"$MOON_DIR"}

case "$ACTION" in
install)
    if [ -e "$TARGET" ] && [ ! -L "$TARGET" ]; then
        echo "lanetag_klipper: refusing to replace $TARGET" >&2
        exit 1
    fi
    ln -sfn "$SOURCE" "$TARGET"
    if [ -d "$MOON_DIR/.git" ]; then
        mkdir -p "$MOON_DIR/.git/info"
        touch "$EXCLUDE"
        grep -qxF "$REL" "$EXCLUDE" || echo "$REL" >>"$EXCLUDE"
    fi
    touch "$CONF_FILE"
    if ! grep -qxF "$INCLUDE" "$CONF_FILE"; then
        # On a line of its own, even when the file doesn't end in one.
        [ -s "$CONF_FILE" ] && [ "$(tail -c 1 "$CONF_FILE")" != "" ] && echo >>"$CONF_FILE"
        echo "$INCLUDE" >>"$CONF_FILE"
    fi
    echo "lanetag_klipper: scale page linked into Moonraker ($TARGET)"
    ;;
remove)
    CONFIG_DIR=$5
    if [ -L "$TARGET" ] && [ "$(readlink "$TARGET")" = "$SOURCE" ]; then
        rm "$TARGET"
    fi
    if [ -f "$EXCLUDE" ]; then
        grep -vxF "$REL" "$EXCLUDE" >"$EXCLUDE.tmp" || true
        mv "$EXCLUDE.tmp" "$EXCLUDE"
    fi
    if [ -f "$CONF_FILE" ] && grep -qxF "$INCLUDE" "$CONF_FILE"; then
        grep -vxF "$INCLUDE" "$CONF_FILE" >"$CONF_FILE.tmp" || true
        cat "$CONF_FILE.tmp" >"$CONF_FILE"
        rm -f "$CONF_FILE.tmp"
    fi
    python3 "$SOURCE" remove-sidebar "$CONFIG_DIR" || true
    echo "lanetag_klipper: scale page removed from Moonraker"
    ;;
*)
    echo "usage: link.sh install|remove MOONRAKER_DIR CONF_FILE INCLUDE [CONFIG_DIR]" >&2
    exit 2
    ;;
esac
