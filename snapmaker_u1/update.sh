#!/bin/bash
# Update LaneTag for Klipper on the Snapmaker U1 (paxx12's Extended
# Firmware). The U1 has no git and its Moonraker has no update manager, so
# this downloads the code from GitHub, puts it in place of this copy and
# runs snapmaker_u1/install.sh again. As root:
#
#   bash /oem/printer_data/lanetag-klipper/snapmaker_u1/update.sh
#
# First install (nothing on the printer yet), as root:
#
#   curl -fsSL https://raw.githubusercontent.com/DIEHARDave/lanetag-klipper/main/snapmaker_u1/update.sh \
#     | REPO_DIR=/oem/printer_data/lanetag-klipper bash -s release
#
# Channels:
#   release (default)  the newest release (vX.Y.Z tag; GitHub's "latest",
#                      which leaves drafts and pre-releases out)
#   main               the newest commit on main: work not released yet,
#                      for trying a fix before it is tagged
#
#   CHANNEL=main bash .../update.sh      or      bash .../update.sh main
#
# FORCE=1 installs again even when that version is already installed.
# Your settings are not touched: they live in
# extended/klipper/lanetag_klipper.cfg, outside this folder. If install.sh
# fails, the previous copy is put back.

set -e

REPO=DIEHARDave/lanetag-klipper
# Piped into bash (first install) there is no script folder: REPO_DIR says where.
if [ -z "${REPO_DIR:-}" ]; then
    REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fi
STAMP=.installed_version
# Files in the folder that install.sh writes and uninstall.sh reads.
KEEP=".rfid_before_install .debug_set_by_install $STAMP"

msg() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

fetch() { curl -fsSL -m 60 "$@"; }

main() {
    local channel="${1:-${CHANNEL:-release}}"
    [ "$(id -u)" -eq 0 ] || die "run as root"
    command -v curl > /dev/null || die "curl missing"
    # Leave the folder this ran from: the swap deletes it, and a service
    # restarted from a deleted folder fails os.getcwd() (pushraker's Apprise
    # did, 2026-12-06).
    cd / || die "cannot cd /"

    local state
    state=$(curl -s -m 5 "http://127.0.0.1:7125/printer/objects/query?print_stats=state" 2> /dev/null \
        | sed -n 's/.*"state": *"\([a-z]*\)".*/\1/p')
    case "$state" in
        printing|paused) die "a print is $state; run this when the printer is idle" ;;
    esac

    local version url
    case "$channel" in
        release)
            version=$(fetch "https://api.github.com/repos/${REPO}/releases/latest" \
                | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)
            [ -n "$version" ] || die "could not read the latest release from GitHub"
            url="https://github.com/${REPO}/archive/refs/tags/${version}.tar.gz"
            ;;
        main)
            local sha
            sha=$(fetch -H "Accept: application/vnd.github.sha" \
                "https://api.github.com/repos/${REPO}/commits/main")
            case "$sha" in
                [0-9a-f]*) ;;
                *) die "could not read main's newest commit from GitHub" ;;
            esac
            version="main@${sha:0:7}"
            url="https://github.com/${REPO}/archive/${sha}.tar.gz"
            ;;
        *) die "unknown channel '$channel' (use release or main)" ;;
    esac

    local installed=""
    [ -f "${REPO_DIR}/${STAMP}" ] && installed=$(cat "${REPO_DIR}/${STAMP}")
    if [ "$installed" = "$version" ] && [ "${FORCE:-0}" != 1 ]; then
        msg "Already on ${version}. FORCE=1 installs it again."
        exit 0
    fi
    msg "Updating ${installed:-this copy} to ${version}"

    # Unpack next to the folder (same file system) so the swap is two renames.
    local new old
    new="${REPO_DIR}.new"
    old="${REPO_DIR}.old"
    rm -rf "$new" "$old"
    mkdir -p "$new"
    trap 'rm -rf "'"$new"'"' EXIT

    msg "Downloading ${url}"
    fetch "$url" | tar -xz -C "$new" || die "download or unpack failed"
    local top
    top=$(find "$new" -mindepth 1 -maxdepth 1 -type d | head -n 1)
    [ -f "${top}/snapmaker_u1/install.sh" ] || die "the download has no snapmaker_u1/install.sh"

    local f
    for f in $KEEP; do
        [ -f "${REPO_DIR}/${f}" ] && cp -p "${REPO_DIR}/${f}" "${top}/${f}"
    done
    echo "$version" > "${top}/${STAMP}"
    chown -R lava:lava "$top" 2> /dev/null || true

    msg "Swapping in the new copy"
    if [ -d "$REPO_DIR" ]; then
        mv "$REPO_DIR" "$old"
    fi
    mv "$top" "$REPO_DIR"
    sync

    if bash "${REPO_DIR}/snapmaker_u1/install.sh"; then
        rm -rf "$old"
        msg "LaneTag for Klipper ${version} installed."
    else
        if [ ! -d "$old" ]; then
            die "install.sh failed; the download is left in ${REPO_DIR}"
        fi
        printf '\033[1;31mERROR:\033[0m %s\n' "install.sh failed; putting ${installed:-the previous copy} back" >&2
        rm -rf "$REPO_DIR"
        mv "$old" "$REPO_DIR"
        sync
        bash "${REPO_DIR}/snapmaker_u1/install.sh" || true
        exit 1
    fi
}

# Everything runs from main(): bash has read the whole script before the
# folder that holds it is moved.
main "$@"
exit $?
