#!/bin/sh
# Run by Zmod after Moonraker's update manager pulls a new version, but only
# while the update entry has the plugin's folder name: Zmod matches
# [update_manager ff_nfc] to plugins/ff_nfc. From v0.9.1 the entry is
# lanetag-klipper, so this runs once (for the update that renames it) and
# not after later ones. Nothing depends on it: the extras link points into
# this repository, so an update only needs the link to exist; install.sh
# is idempotent. (Kiln OS does not run it; it runs
# root/update.sh when root/ changed.)
[ -d /usr/data/zmod ] || exit 0
cd "$(dirname "$0")" && ./install.sh
