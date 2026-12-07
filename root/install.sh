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
#     /data/ad5x/nfc-hook.sh, with their watchers; and v0.11's boot script
#     S50ff_nfc and watcher (and its root copy, once this runs from the
#     new one)
#  2. puts the boot script S50lanetag_klipper in place and runs it: the USB
#     watcher that lets Klipper open USB readers and the speaker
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

# v0.11 (ff_nfc): its boot script goes (its watcher was stopped above,
# same pid file); its root copy too, when this isn't it.
rm -f $ROOTDIR/init.d/S50ff_nfc
if [ "$HERE" != "$ROOTDIR/ff_nfc" ] && [ -d $ROOTDIR/ff_nfc ]; then
	rm -rf $ROOTDIR/ff_nfc
	echo "removed root's copy of the old ff_nfc plugin"
fi

mkdir -p $ROOTDIR/init.d
sed "s#@ROOT_COPY@#$HERE#" S50lanetag_klipper > $ROOTDIR/init.d/S50lanetag_klipper.new
chmod 755 $ROOTDIR/init.d/S50lanetag_klipper.new
mv $ROOTDIR/init.d/S50lanetag_klipper.new $ROOTDIR/init.d/S50lanetag_klipper
# A watcher started from another copy (the old folder) stops first.
$ROOTDIR/init.d/S50lanetag_klipper stop
$ROOTDIR/init.d/S50lanetag_klipper start
# The screen plugin, once, if HelixScreen is here (see install-screen.sh in
# the plugin's own folder).
for SCREEN_SH in /data/ad5x/plugins/lanetag_klipper/install-screen.sh \
	/data/ad5x/plugins/ff_nfc/install-screen.sh; do
	[ -f $SCREEN_SH ] || continue
	sh $SCREEN_SH /home/klipper/printer_data/config || true
	break
done
echo "LaneTag for Klipper: USB watcher started; plug the reader in (or replug it) and run NFC_STATUS"
