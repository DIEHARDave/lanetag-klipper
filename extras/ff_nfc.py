# LaneTag for Klipper under its old name, [ff_nfc] (up to v0.11; see
# python/lanetag/names.py), on Kiln OS: plugin.cfg includes
# lanetag_klipper.cfg now, so this only loads a [ff_nfc] section left in
# local.cfg, whose settings [lanetag_klipper] uses (until the plugin renames
# it). Without [lanetag_klipper] the plugin runs under the old name.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import sys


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
    return klipper_plugin.load_config(config, "kiln")
