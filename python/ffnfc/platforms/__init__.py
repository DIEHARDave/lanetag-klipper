"""What differs between the firmwares LaneTag for Klipper runs on: how slots are read and
set, lane_data, camera defaults and status checks. Each entry file names
its platform (ff_nfc.py: zmod, extras/ff_nfc.py: kiln, klipper/ff_nfc.py: any
other Klipper printer, flsun/flsun_nfc.py: the FLSUN T1, snapmaker_u1/ff_nfc.py: the Snapmaker U1)."""

from . import flsun, kiln, klipper, snapmaker_u1, zmod

MODULES = {"zmod": zmod, "kiln": kiln, "klipper": klipper, "flsun": flsun,
           "snapmaker_u1": snapmaker_u1}
CLASSES = {"zmod": zmod.ZmodPlatform, "kiln": kiln.KilnPlatform,
           "klipper": klipper.KlipperPlatform, "flsun": flsun.FlsunPlatform,
           "snapmaker_u1": snapmaker_u1.SnapmakerU1Platform}


def make_platform(name, core, config):
    """The platform object. The other platforms' [ff_nfc] options are read
    too (and ignored), so one config works on every printer."""
    platform = CLASSES[name](core, config)
    for other, module in MODULES.items():
        if other != name:
            for option in module.OPTIONS:
                config.get(option, None)
    return platform


def option_default(name, option, fallback):
    """A platform's own default for a core [ff_nfc] option."""
    return getattr(MODULES[name], "DEFAULTS", {}).get(option, fallback)
