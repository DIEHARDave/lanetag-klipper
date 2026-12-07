#!/bin/sh
# LaneTag for Klipper on Kiln OS: undo install.sh. Kiln runs it (root's copy) at
# DISABLE_PLUGIN / REMOVE_PLUGIN, then deletes root's copy. Reader nodes go
# back to root-only at their next replug or reboot.
# Both folder names' copies (lanetag_klipper, ff_nfc from before v0.12)
# share one pid file: this one stops the watcher only when it is its own,
# and removes only its own boot script (S50<plugin>).
HERE=$(pwd -P)
PID=/run/lanetag-usb.pid
if [ -f $PID ] && tr '\0' ' ' < /proc/$(cat $PID)/cmdline 2>/dev/null | grep -qF "$HERE/lanetag-hook.sh"; then
	/bin/sh ./lanetag-hook.sh stop
	echo "LaneTag for Klipper: USB watcher stopped"
fi
BOOT=/data/ad5x/plugins-root/init.d/S50$(basename "$HERE")
if grep -qF "$HERE/lanetag-hook.sh" $BOOT 2>/dev/null; then
	rm -f $BOOT
fi
exit 0
