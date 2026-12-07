# Shared plumbing for the qidi install scripts: environment defaults,
# messaging, root actions and the printer.cfg includes. Root actions run
# through sudo as the Klipper user, directly as root (the reconcile unit),
# or land in $LANETAG_ACTION_LOG when LANETAG_SANDBOX is set, which is how
# tests/test_qidi_install.py exercises these scripts.

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PRINTER_DATA="${PRINTER_DATA:-${HOME}/printer_data}"
CONFIG_DIR="${PRINTER_DATA}/config"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
UNIT_DIR="${UNIT_DIR:-/etc/systemd/system}"
UNIT="lanetag-qidi-reconcile.service"
UPDATE_CONF_NAME="lanetag-klipper.conf"
LAUNCHER="${VO_LAUNCHER:-/usr/local/lib/vo_klipper_launch.py}"
SAVE_MARK="#*# <---------------------- SAVE_CONFIG ---------------------->"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNOTE:\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

run_root() {
    if [ -n "${LANETAG_SANDBOX:-}" ]; then
        printf '%s\n' "$*" >> "${LANETAG_ACTION_LOG:?set LANETAG_ACTION_LOG with LANETAG_SANDBOX}"
    elif [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        sudo "$@"
    fi
}

klipper_tree() {
    # The tree the scripts touch: KLIPPER_DIR wins; else what Valve Oil's
    # launcher says will run at the next start; else QIDI's stock tree.
    if [ -n "${KLIPPER_DIR:-}" ]; then
        printf '%s\n' "$KLIPPER_DIR"
        return
    fi
    if [ -f "$LAUNCHER" ]; then
        choice=$(python3 "$LAUNCHER" --check 2> /dev/null |
                 python3 -c 'import json, sys
print(json.load(sys.stdin).get("would_run", ""))' 2> /dev/null) || choice=""
        if [ "$choice" = "valve_oil" ]; then
            printf '%s\n' "${VO_KLIPPER_DIR:-${HOME}/vo-klipper}"
            return
        fi
    fi
    printf '%s\n' "${HOME}/klipper"
}

add_includes() {
    # A pre-v0.12 install's [include ff_nfc.cfg] line becomes the renamed
    # include; missing [include] lines are appended above SAVE_CONFIG's
    # block, which must stay last.
    if grep -qxF "[include ff_nfc.cfg]" "$PRINTER_CFG"; then
        cp "$PRINTER_CFG" "${PRINTER_CFG}.lanetag_klipper.bak"
        sed "s#^\[include ff_nfc\.cfg\]#[include lanetag_klipper.cfg]#" \
            "${PRINTER_CFG}.lanetag_klipper.bak" > "$PRINTER_CFG"
    fi
    local include
    for include in "[include lanetag_klipper.cfg]" "[include qidi_user.cfg]"; do
        grep -qxF "$include" "$PRINTER_CFG" && continue
        cp "$PRINTER_CFG" "${PRINTER_CFG}.lanetag_klipper.bak"
        awk -v inc="$include" -v mark="$SAVE_MARK" '
            !done && index($0, mark) == 1 { print inc; print ""; done = 1 }
            { print }
            END { if (!done) { print ""; print inc } }' "${PRINTER_CFG}.lanetag_klipper.bak" > "$PRINTER_CFG"
    done
}

render_update_conf() {
    # The Moonraker update-manager entry, rendered once with the clone's
    # path baked in and never overwritten afterwards (an owner-enabled
    # entry survives updates). is_enabled stays false until upstream
    # carries the qidi platform: an enabled git_repo pointing at upstream
    # would pull a qidi-less tree and halt klippy on the unknown platform.
    local target="${CONFIG_DIR}/${UPDATE_CONF_NAME}"
    [ -f "$target" ] && return
    { sed "s#@REPO_DIR@#${REPO_DIR}#g" "${REPO_DIR}/klipper/${UPDATE_CONF_NAME}"
      printf "is_enabled: false\n"; } > "$target"
}

add_moonraker_include() {
    local include="[include lanetag-klipper.conf]"
    [ -f "$MOONRAKER_CONF" ] || return
    grep -qxF "$include" "$MOONRAKER_CONF" && return
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper.bak"
    printf '\n%s\n' "$include" >> "$MOONRAKER_CONF"
}

remove_moonraker_include() {
    [ -f "$MOONRAKER_CONF" ] || return
    grep -qxF "[include lanetag-klipper.conf]" "$MOONRAKER_CONF" || return
    cp "$MOONRAKER_CONF" "${MOONRAKER_CONF}.lanetag_klipper-uninstall.bak"
    grep -vxF "[include lanetag-klipper.conf]" "${MOONRAKER_CONF}.lanetag_klipper-uninstall.bak" > "$MOONRAKER_CONF"
}

render_unit() {
    # The boot-time reconcile unit with the paths baked in. UNIT_DIR is
    # root-owned on the printer: render beside the clone (writable), then
    # mv into place over sudo. The sandbox's UNIT_DIR is qidi-owned, so
    # the mv is plain there.
    tmp="${REPO_DIR}/qidi/.${UNIT}.new"
    sed -e "s#@REPO_DIR@#${REPO_DIR}#g" -e "s#@PRINTER_DATA@#${PRINTER_DATA}#g" \
        -e "s#@KLIPPER_DIR@#${KLIPPER_DIR:-}#g" \
        "${REPO_DIR}/qidi/${UNIT}" > "$tmp"
    if [ -n "${LANETAG_SANDBOX:-}" ]; then
        mv "$tmp" "${UNIT_DIR}/${UNIT}"
    else
        run_root mv "$tmp" "${UNIT_DIR}/${UNIT}"
        run_root chown root:root "${UNIT_DIR}/${UNIT}"
        run_root chmod 644 "${UNIT_DIR}/${UNIT}"
    fi
}

restart_services() {
    msg "Restarting Moonraker and Klipper"
    if [ -n "${LANETAG_SANDBOX:-}" ]; then
        printf '%s\n' "systemctl restart moonraker" "systemctl restart klipper" \
            >> "${LANETAG_ACTION_LOG:?set LANETAG_ACTION_LOG with LANETAG_SANDBOX}"
        return
    fi
    sudo systemctl restart moonraker
    state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
        | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
    case "$state" in
        printing|paused) echo "A print is $state; LaneTag for Klipper starts at Klipper's next restart." ;;
        *) sudo systemctl restart klipper ;;
    esac
}
