#!/bin/sh
# Run by Zmod after Moonraker's update manager pulls a new version. Zmod
# matches the update entry to this folder by name, so the entry must be
# [update_manager ff_nfc] (v0.9.1 to v0.10.x named it lanetag-klipper, and
# this didn't run then; the Klipper module renames it back at start).
# install.sh is idempotent: it keeps the extras links and the entry name.
# (Kiln OS does not run it; it runs root/update.sh when root/ changed.)
[ -d /usr/data/zmod ] || exit 0
cd "$(dirname "$0")" && ./install.sh
