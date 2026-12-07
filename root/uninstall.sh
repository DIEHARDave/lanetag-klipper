#!/bin/sh
# LaneTag for Klipper on Kiln OS: undo install.sh. Kiln runs it (root's copy) at
# DISABLE_PLUGIN / REMOVE_PLUGIN, then deletes root's copy. Reader nodes go
# back to root-only at their next replug or reboot.
/bin/sh ./lanetag-hook.sh stop
# The boot script, if it is this copy's (not one from the other folder name)
if grep -qF "$(pwd -P)/lanetag-hook.sh" /data/ad5x/plugins-root/init.d/S50lanetag_klipper 2>/dev/null; then
	rm -f /data/ad5x/plugins-root/init.d/S50lanetag_klipper
fi
echo "LaneTag for Klipper: USB watcher stopped"
exit 0
