#!/bin/sh
# Run by Zmod after Moonraker's update manager pulls a new version, when
# the update entry is named like the plugin's folder: [update_manager
# lanetag_klipper] (ff_nfc before v0.12; the Klipper module moves an old
# install to the new name at its next start). install.sh is idempotent.
# (Kiln OS does not run it; it runs root/update.sh when root/ changed.)
[ -d /usr/data/zmod ] || exit 0
cd "$(dirname "$0")" && ./install.sh
