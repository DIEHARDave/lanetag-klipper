# Klipper extras entry point for LaneTag for Klipper on Kiln OS ([lanetag_klipper]).
#
# Kiln OS loads a plugin's extras/*.py while the plugin is enabled, and
# puts its python/ directory (the lanetag package) on sys.path. Zmod loads
# the lanetag_klipper.py at the top of the repository instead.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import sys


def load_config(config):
    # Klipper keeps imported modules across RESTART. Drop the package each
    # time so a plugin update takes effect on the next RESTART.
    for name in list(sys.modules):
        if name == "lanetag" or name.startswith("lanetag."):
            del sys.modules[name]
    from lanetag import klipper_plugin
    return klipper_plugin.load_config(config, "kiln")
