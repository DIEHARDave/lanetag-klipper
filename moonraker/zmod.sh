#!/bin/sh
# The scale page on Zmod: install.sh and uninstall.sh run it on the host
# (zmod.sh install|remove). Moonraker runs in Zmod's chroot, so the script
# reruns itself there and links components/lanetag_web.py into Moonraker
# (moonraker/link.sh), with [include plugins/lanetag_klipper/moonraker/
# lanetag-web.conf] in mod_data/plugins.moonraker.conf. Moonraker loads it
# at the next reboot.

set -eu

ACTION=$1
# /opt/config is the config folder both on the host and in the chroot.
CHROOT_PLUGIN=/opt/config/mod_data/plugins/lanetag_klipper

if [ -z "${LANETAG_CHROOT:-}" ]; then
    # Zmod's environment: MOD, the chroot's root (none: Moonraker runs here).
    [ -f /opt/config/mod/.shell/0.sh ] && . /opt/config/mod/.shell/0.sh
    [ -f /usr/data/zmod/zmod/.shell/0.sh ] && . /usr/data/zmod/zmod/.shell/0.sh
    if [ -n "${MOD:-}" ] && [ -d "$MOD" ]; then
        unset LD_LIBRARY_PATH LD_PRELOAD
        exec chroot "$MOD" /bin/sh -c "LANETAG_CHROOT=1 /bin/sh $CHROOT_PLUGIN/moonraker/zmod.sh $ACTION"
    fi
fi

# Zmod 1.7+ keeps Moonraker in $DATA/zmod/moonraker, older ones in
# config/base/moonraker.
for dir in ${DATA:+"$DATA/zmod/moonraker"} /usr/data/zmod/moonraker /data/zmod/moonraker \
    /root/printer_data/config/base/moonraker /opt/config/base/moonraker; do
    if [ -d "$dir/components" ] || [ -d "$dir/moonraker/components" ]; then
        exec /bin/sh "$CHROOT_PLUGIN/moonraker/link.sh" "$ACTION" "$dir" \
            /opt/config/mod_data/plugins.moonraker.conf \
            plugins/lanetag_klipper/moonraker/lanetag-web.conf /opt/config
    fi
done
echo "lanetag_klipper: Zmod's Moonraker not found; no scale page" >&2
exit 1
