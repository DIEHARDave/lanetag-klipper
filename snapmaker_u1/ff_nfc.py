# LaneTag for Klipper under its old name, [ff_nfc] (up to v0.11; see
# python/lanetag/names.py), for installs made before v0.12: their config
# still has [ff_nfc] (extended/klipper/lanetag_nfc.cfg) and links this
# file into klippy/extras. The plugin then runs under the old name once and
# moves the install to [lanetag_klipper] (snapmaker_u1/lanetag_klipper.py),
# and Klipper restarts. A [ff_nfc] section left beside
# [lanetag_klipper] only holds settings, which [lanetag_klipper] uses.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os
import sys

_PACKAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))),
                            "python")
if _PACKAGE_DIR not in sys.path:
    sys.path.insert(0, _PACKAGE_DIR)


class _Settings(object):
    """[ff_nfc] beside [lanetag_klipper]: [lanetag_klipper] takes its settings
    (klipper_plugin.merge_legacy_sections); this only marks them used."""

    def __init__(self, config):
        for option in config.get_prefix_options(""):
            config.get(option)


def load_config(config):
    if config.has_section("lanetag_klipper"):
        return _Settings(config)
    # Klipper keeps imported modules across RESTART. Drop the package each
    # time so a plugin update takes effect on the next RESTART.
    for name in list(sys.modules):
        if name == "lanetag" or name.startswith("lanetag."):
            del sys.modules[name]
    from lanetag import klipper_plugin
    return klipper_plugin.load_config(config, "snapmaker_u1")
