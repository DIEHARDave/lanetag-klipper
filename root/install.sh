#!/bin/sh
# LaneTag for Klipper on Kiln OS: root's part, plugin API 1.6. Kiln runs it as root
# from /data/ad5x/plugins-root/<plugin> (root's copy of root/) at
#   ENABLE_PLUGIN NAME=lanetag_klipper ROOT=1
# and, as update.sh, after each update that changes root/. (Zmod uses the
# install.sh at the top of the repository instead.) <plugin> is
# lanetag_klipper, or ff_nfc for an install from before v0.12 whose folder
# the plugin has not moved yet.
#  1. removes the hooks installed by hand before: FF_NFC 0.2's line in
#     /data/ad5x/screen.conf and /data/ad5x/ff-nfc-hook.sh, and KILN_NFC's
#     /data/ad5x/nfc-hook.sh, with their watchers
#  2. puts the boot script S50<plugin> in place and runs it: the USB
#     watcher that lets Klipper open USB readers and the speaker
# It leaves the other folder name's root copy and boot script to Kiln: the
# ff_nfc copy goes with DISABLE_PLUGIN of that name. Both boot scripts
# share one pid file, so only one watcher runs. It downloads nothing: the
# screen plugin (LaneTag for HelixScreen) comes from its own entry or from
# HelixScreen's Printer Plugins.
set -e
ROOTDIR=/data/ad5x/plugins-root
SCREEN=/data/ad5x/screen.conf
HERE=$(cd "$(dirname "$0")" && pwd -P)

# hook file, pid file, comment marker of the hand-installed hooks
for OLD in "/data/ad5x/ff-nfc-hook.sh /run/ff-nfc-usb.pid FF_NFC" \
	"/data/ad5x/nfc-hook.sh /run/kiln-nfc-usb.pid KILN_NFC"; do
	set -- $OLD
	start-stop-daemon -K -q -p $2 2>/dev/null || true
	rm -f $2
	for CONF in $SCREEN /data/ad5x/camera.conf; do
		grep -qxF ". $1" $CONF 2>/dev/null || continue
		sed -i -e "/^# $3 plugin/d" -e "\|^\. $1\$|d" $CONF
		echo "removed the old hook line ($1) from $CONF"
		# nothing left but comments and blank lines: it was ours
		grep -qv '^[[:space:]]*\(#.*\)\{0,1\}$' $CONF || rm -f $CONF
	done
	rm -f $1
done

# The boot script carries the name of this copy's plugin (Kiln boots the
# scripts of the plugins enabled with ROOT=1, by name).
BOOT=$ROOTDIR/init.d/S50$(basename "$HERE")
mkdir -p $ROOTDIR/init.d
sed "s#@ROOT_COPY@#$HERE#" S50lanetag_klipper > $BOOT.new
chmod 755 $BOOT.new
mv $BOOT.new $BOOT
# A watcher started from another copy (the other folder name) stops first.
$BOOT stop
$BOOT start
echo "LaneTag for Klipper: USB watcher started; plug the reader in (or replug it) and run NFC_STATUS"
