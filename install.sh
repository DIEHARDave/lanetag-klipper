#!/bin/sh
# LaneTag for Klipper install, as root.
#
# Zmod: ENABLE_PLUGIN name=lanetag_klipper runs this (and update.sh after
# each update). It links lanetag_klipper.py into Klipper's extras
# directories.
#
# Up to v0.11 the plugin was ff_nfc (folder plugins/ff_nfc, ff_nfc.py,
# [ff_nfc]). An install still in that folder keeps its ff_nfc.py links: the
# Klipper module moves it to plugins/lanetag_klipper at its next start
# (platforms/zmod.py migrate_zmod) and restarts Klipper.
#
# The scale page (moonraker/components/lanetag_web.py) goes into Moonraker,
# in Zmod's chroot: moonraker/zmod.sh.
#
# Kiln OS doesn't run this file: ENABLE_PLUGIN NAME=lanetag_klipper turns
# the plugin on, and it needs no root part there.

# Zmod's environment provides KLIPPER_DIR for the Klipper build that is running.
[ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh

set -eu

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PLUGINS=$(dirname "$PLUGIN_DIR")

# link_module MODULE: link PLUGIN_DIR/MODULE into every extras directory
link_module() {
    MODULE=$1
    SOURCE="$PLUGIN_DIR/$MODULE"
    linked=0
    # The AD5X can have both the native Klipper and Zmod's Klipper 13 installed, so
    # link into every extras directory rather than guessing which one is running.
    for EXTRAS_DIR in \
        /usr/prog/klipper/klippy/extras \
        /usr/data/zmod/klipper/klippy/extras \
        ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
    do
        [ -d "$EXTRAS_DIR" ] || continue
        TARGET="$EXTRAS_DIR/$MODULE"

        # A dangling link (e.g. to a path that only exists inside Moonraker's
        # chroot, or to the folder before it moved) cannot be a working
        # module, so it is safe to replace.
        if [ -L "$TARGET" ] && [ ! -e "$TARGET" ]; then
            rm "$TARGET"
        fi

        if [ -L "$TARGET" ]; then
            if [ "$(readlink -f "$TARGET")" != "$SOURCE" ]; then
                echo "Refusing to replace another symlink: $TARGET -> $(readlink "$TARGET")" >&2
                exit 1
            fi
        elif [ -e "$TARGET" ]; then
            echo "Refusing to replace an existing Klipper module: $TARGET" >&2
            exit 1
        else
            ln -s "$SOURCE" "$TARGET"
        fi
        linked=$((linked + 1))
        echo "$MODULE linked in $EXTRAS_DIR"
    done
    if [ "$linked" -eq 0 ]; then
        echo "Could not find a supported Zmod Klipper extras directory" >&2
        exit 1
    fi
}

zmod_install() {
    if [ "$(basename "$PLUGIN_DIR")" = ff_nfc ]; then
        # Not moved yet: plugins.cfg still includes plugins/ff_nfc/ff_nfc.cfg,
        # which needs ff_nfc.py. Klipper moves the rest at its next start.
        link_module ff_nfc.py
        echo "LaneTag for Klipper moves from ff_nfc to lanetag_klipper when Klipper restarts"
        return
    fi
    if [ -d "$PLUGINS/ff_nfc" ] && grep -q 'plugins/ff_nfc/' /opt/config/mod_data/plugins.cfg 2> /dev/null; then
        echo "The old ff_nfc is still enabled: DISABLE_PLUGIN name=ff_nfc first (both can't run)" >&2
        exit 1
    fi
    link_module lanetag_klipper.py

    for EXTRAS_DIR in \
        /usr/prog/klipper/klippy/extras \
        /usr/data/zmod/klipper/klippy/extras \
        ${KLIPPER_DIR:+"$KLIPPER_DIR/klippy/extras"}
    do
        [ -d "$EXTRAS_DIR" ] || continue
        # ff_nfc (before v0.12) and zmod_nfc (before that): a link left after
        # their folder went goes; a working zmod_nfc one means both would
        # open the reader.
        for OLD in ff_nfc zmod_nfc; do
            LINK="$EXTRAS_DIR/$OLD.py"
            if [ -L "$LINK" ] && [ ! -e "$LINK" ]; then
                rm "$LINK"
                echo "removed the dead $OLD link in $EXTRAS_DIR"
            elif [ "$OLD" = zmod_nfc ] && [ -e "$LINK" ]; then
                echo "zmod_nfc is still installed: DISABLE_PLUGIN name=zmod_nfc (see README)" >&2
            fi
        done
    done

    # The scale page; tags work without it.
    sh "$PLUGIN_DIR/moonraker/zmod.sh" install || true
    echo "lanetag_klipper installed (the scale page, /server/lanetag/scale, after the next reboot)"

    # The screen plugin, once, if HelixScreen is here (see install-screen.sh).
    sh "$PLUGIN_DIR/install-screen.sh" /opt/config || true
}

kiln_install() {
    echo "install.sh: on Kiln OS, enable LaneTag for Klipper with ENABLE_PLUGIN NAME=lanetag_klipper" >&2
    exit 1
}

if [ -d /usr/data/zmod ]; then
    zmod_install
elif [ -d /data/ad5x ]; then
    kiln_install
else
    echo "install.sh: neither Zmod nor Kiln OS found" >&2
    exit 1
fi
