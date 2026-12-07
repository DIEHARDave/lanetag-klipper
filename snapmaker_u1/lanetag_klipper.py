# Klipper extras entry point for LaneTag for Klipper ([lanetag_klipper]) on the
# Snapmaker U1 with paxx12's Extended Firmware: the "snapmaker_u1" platform,
# which reads the U1's built-in slot readers in place of OpenRFID.
#
# snapmaker_u1/install.sh links this file into Klipper's klippy/extras
# directory. The code lives in the plugin's own directory (the lanetag
# package under python/), found through this file's real path.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os
import sys

_PACKAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
                            "python")
if _PACKAGE_DIR not in sys.path:
    sys.path.insert(0, _PACKAGE_DIR)


def load_config(config):
    # Klipper keeps imported modules across RESTART. Drop the package each
    # time so a plugin update takes effect on the next RESTART. (Changes to
    # this file itself need a Klipper service restart.)
    for name in list(sys.modules):
        if name == "lanetag" or name.startswith("lanetag."):
            del sys.modules[name]
    from lanetag import klipper_plugin
    return klipper_plugin.load_config(config, "snapmaker_u1")
