"""FLSUN T1 / T1 Pro: the "klipper" platform (one toolhead, or AFC lanes
with DeltaKit AFC) plus a guard for the T1's mainboard. Formerly FLSUN_NFC,
whose section name [flsun_nfc] stayed up to v0.11; migrate_name moves an
install to [lanetag_klipper] (flsun/lanetag_klipper.py).

The T1's mainboard is a CH340 USB serial chip (1a86:7523, no serial
number) on an internal USB port. Its port is never probed: the one at
MAINBOARD_PATHS, and the by-id name when it points to the mainboard. If this
printer has no port at MAINBOARD_PATHS, no CH340 port is probed unless
[lanetag_klipper] names one with device:. A CH340 reader gets the same by-id
name as the mainboard; flsun/install.sh's udev rule (61-lanetag-klipper-mcu.rules)
keeps that name on the mainboard."""

import os

from ..names import NAME
from ..transport.serial_port import usb_serial_ports
from .klipper import OPTIONS, KlipperPlatform  # noqa: F401 (OPTIONS: same options)

CH340_VID = "1a86"
# The mainboard sits at a fixed USB bus path, which differs per printer:
# the T1 / T1 Pro mainboard is on an xhci controller, the V400 (Speeder Pad)
# mainboard is on the Allwinner ehci controller. FLSun's own printer.cfg uses
# these same by-path names for its [mcu] serial.
MAINBOARD_PATHS = (
    "/dev/serial/by-path/platform-xhci-hcd.0.auto-usb-0:1:1.0-port0",       # T1 / T1 Pro
    "/dev/serial/by-path/platform-5200000.ehci1-controller-usb-0:1.4:1.0-port0",  # V400 (Speeder Pad)
)
# The V400's mainboard may be in another of the pad's USB ports: DeltaKit
# Klipper finds it and names it in [mcu], so that port counts first.
PAD_PORTS = "/dev/serial/by-path/platform-5200000.ehci1-controller-"
MAINBOARD_ID = "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"


class Ch340Excluded(list):
    """The configured excluded ports, plus the mainboard's port, worked out
    each time the reader search iterates it (readers are looked for again
    every retry_interval, after USB devices came and went)."""

    def __iter__(self):
        ports = list(list.__iter__(self))
        present = ([p for p in ports if p.startswith(PAD_PORTS) and os.path.exists(p)]
                   or [p for p in MAINBOARD_PATHS if os.path.exists(p)])
        if present:
            ports.extend(p for p in present if p not in ports)
            # The shared by-id name is excluded only when it resolves to the
            # mainboard itself. On the T1 a udev rule pins that name to the
            # mainboard, so the reader never claims it. The V400 has no such
            # rule: a CH340 reader can take the by-id name, and excluding it
            # then would wrongly hide the reader. Compare resolved devices so
            # the by-id is dropped only when it is genuinely the mainboard.
            if os.path.exists(MAINBOARD_ID):
                mainboards = set(os.path.realpath(p) for p in present)
                if os.path.realpath(MAINBOARD_ID) in mainboards:
                    ports.append(MAINBOARD_ID)
        else:
            # Unknown USB layout: no CH340 is safe to probe.
            for path, vid, _pid, _product in usb_serial_ports():
                if vid == CH340_VID:
                    ports.append(path)
        return iter(ports)


class FlsunPlatform(KlipperPlatform):
    name = "flsun"
    migrate_entry = "flsun"
    migrate_old = "flsun_nfc"
    migrate_cfg = ("flsun_nfc.cfg", NAME + ".cfg", "flsun/" + NAME + ".cfg")
    migrate_user = ("flsun_nfc_user", NAME + "_user")

    def migrate_extras(self):
        # FLSun's own Klipper and upstream Klipper both load the module.
        home = os.path.expanduser("~")
        return KlipperPlatform.migrate_extras(self) + [
            os.path.join(home, k, "klippy", "extras") for k in ("klipper-upstream", "klipper")]

    def bluetooth_hint(self):
        """The V400's Speeder Pad (its mainboard on PAD_PORTS) on FLSun's 4.9
        kernel has no Bluetooth: say so for a Bluetooth scale."""
        if any(p.startswith(PAD_PORTS) and os.path.exists(p)
               for p in list(self.core.excluded_ports) + [MAINBOARD_PATHS[1]]):
            from ..bluetooth_scale import speeder_pad_note
            return speeder_pad_note()
        return None

    def pa_default_key(self):
        return "t1"             # Spoolman field pa_t1_<nozzle>, e.g. pa_t1_04

    def pa_default_name(self):
        return "T1"

    def ready(self):
        KlipperPlatform.ready(self)
        if not self.core.device and not isinstance(self.core.excluded_ports, Ch340Excluded):
            self.core.excluded_ports = Ch340Excluded(self.core.excluded_ports)
