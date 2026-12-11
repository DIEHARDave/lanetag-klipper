#!/bin/bash
# Updates the clone in place and re-runs the installer. The QIDI Moonraker
# build strips the update-manager API, so this script is the update path.
# Your settings in qidi/qidi_user.cfg stay as they are.

set -e

cd "$(dirname "$0")/.."

git pull
bash qidi/install.sh
