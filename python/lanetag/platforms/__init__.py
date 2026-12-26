"""What differs between the firmwares LaneTag for Klipper runs on: how slots are read and
set, lane_data, camera defaults and status checks. Each entry file names
its platform (lanetag_klipper.py: zmod, extras/lanetag_klipper.py: kiln,
klipper/lanetag_klipper.py: any other Klipper printer, flsun/lanetag_klipper.py:
the FLSUN T1, snapmaker_u1/lanetag_klipper.py: the Snapmaker U1; the ff_nfc.py
and flsun_nfc.py beside them load installs from before v0.12)."""

from . import flsun, kiln, klipper, snapmaker_u1, zmod

MODULES = {"zmod": zmod, "kiln": kiln, "klipper": klipper, "flsun": flsun,
           "snapmaker_u1": snapmaker_u1}
CLASSES = {"zmod": zmod.ZmodPlatform, "kiln": kiln.KilnPlatform,
           "klipper": klipper.KlipperPlatform, "flsun": flsun.FlsunPlatform,
           "snapmaker_u1": snapmaker_u1.SnapmakerU1Platform}


def device_platform(name):
    """The platform for the printer: Kiln OS loads the same entry file on
    every printer, and the Snapmaker U1's slots are not Kiln's IFS."""
    if name == "kiln" and kiln.device_id() == snapmaker_u1.KILN_DEVICE:
        return "snapmaker_u1"
    return name


def make_platform(name, core, config):
    """The platform object. The other platforms' [lanetag_klipper] options are read
    too (and ignored), so one config works on every printer."""
    platform = CLASSES[name](core, config)
    for other, module in MODULES.items():
        if other != name:
            for option in module.OPTIONS:
                config.get(option, None)
    return platform


def option_default(name, option, fallback):
    """A platform's own default for a core [lanetag_klipper] option."""
    return getattr(MODULES[name], "DEFAULTS", {}).get(option, fallback)
