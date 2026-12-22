"""Find and open the attached reader."""

import glob
import logging
import os
import time

from ..transport.serial_port import usb_serial_ports
from ..transport.usb_serial import usb_ports
from .base import ReaderError
from . import ccid, pn532, pn5180, rc522
from .bridge import NoBridgeError, SerialBridge

LOGGER = logging.getLogger("lanetag_klipper")

READER_TYPES = ("auto", "pn532", "ccid", "acr1552u", "acr122u", "pn5180", "rc522")

# USB-serial bridge chips that PN532 boards use, and MCU boards that can
# run the PN5180/RC522 bridge. A USB ID names the chip, not what is wired to
# it (a probe, a filament unit, a display...), so the search only probes
# these in the one-time search of an install that found its reader this way
# before (generic=True); otherwise such a port is opened only when named
# (device:, or picked with NFC_FIND_READER / the ports endpoint).
PROBE_VIDS = {
    "1a86",   # WCH CH340/CH341/CH9102
    "10c4",   # Silicon Labs CP210x
    "067b",   # Prolific PL2303
    "0403",   # FTDI
    "2e8a",   # Raspberry Pi RP2040/RP2350
    "303a",   # Espressif ESP32-S2/S3/C3
}
KLIPPER_USB_ID = ("1d50", "614e")

# USB product name of a LaneTag Bridge on a board with native USB that sets
# it (ESP32-S2/S3, SAMD21, RP2350): such a port identifies itself, so the
# search opens it without being told. Boards whose USB name is fixed (the
# ESP32-C3/C6's USB-Serial-JTAG) or that sit behind a USB-serial chip are
# named like any other serial reader.
BRIDGE_PRODUCT = "lanetag bridge"
SERIAL_BY_ID = "/dev/serial/by-id"
# A tty by where it is plugged in, for systems without udev's by-id links
# (Zmod's mdev): usbport:<USB interface>, such as usbport:1-1.2:1.0. It
# survives other devices being plugged in first. A kept port also keeps
# what device was on it (port_usb_id), so a reader moved to another USB
# socket is followed there (moved_ports); two alike devices need a pick.
USBPORT = "usbport:"
SYS_TTY = "/sys/class/tty"


def usb_interface(path, sys_tty=SYS_TTY):
    """The USB interface a /dev tty sits on ("1-1.2:1.0"), or None."""
    device = os.path.realpath(os.path.join(sys_tty, os.path.basename(path), "device"))
    for _ in range(4):
        name = os.path.basename(device)
        if ":" in name and "-" in name:
            return name
        device = os.path.dirname(device)
    return None


def resolve_port(device, sys_tty=SYS_TTY):
    """A configured or kept port as a path to open: usbport:<interface>
    becomes the tty on that interface now ("" when nothing is plugged in
    there); anything else is returned as is."""
    if not device.startswith(USBPORT):
        return device
    want = device[len(USBPORT):]
    for path in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")):
        if usb_interface(path, sys_tty) == want:
            return path
    return ""


def named_bridge(product):
    """A USB product name that says LaneTag Bridge."""
    return (product or "").strip().lower().startswith(BRIDGE_PRODUCT)


# A LaneTag Hub (lanetag-hub firmware) names its port too: an IFS
# multiplexer, never a tag reader, so no search probes it.
# Keep in step with HUB_PRODUCT in lanetag-hub-klipper tools/find_hub.py.
HUB_PRODUCT = "lanetag hub"


def named_hub(product):
    return (product or "").strip().lower().startswith(HUB_PRODUCT)

# USB serial devices seen open by someone else (another Klipper module such
# as AFC's ACE driver, or another program): {(real path, vid, pid, product):
# when last seen open}. They stay skipped for HELD_GRACE seconds after that,
# so a device that drops and reconnects is not probed in the gap; a port
# left open by a stopped owner (an old instance's reader after RESTART) is
# probed again once the grace is over.
_HELD = {}
HELD_GRACE = 60.


def ports_in_use(proc="/proc"):
    """Real paths of the /dev ttys open in any process whose file
    descriptors we can read (Klipper's own always: its modules' ports)."""
    used = set()
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return used
    for pid in pids:
        fd_dir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target.startswith("/dev/tty"):
                used.add(target)
    return used


def candidate_ports(device, excluded, in_use=None, now=None, generic=False):
    """Serial ports to probe: the named device, or USB serial ports that say
    they are a LaneTag Bridge (generic: also those from a known USB-serial
    vendor that no Klipper MCU uses): kernel ttys, and chips without a
    kernel driver through usbfs (usb:<port>). Ports in excluded (our own,
    and those the config names) and ports someone else has open are
    skipped: probing one would upset what is on it."""
    excluded = set(os.path.realpath(resolve_port(p)) for p in excluded if resolve_port(p))
    if device:
        device = resolve_port(device)
        return [device] if device else []
    if in_use is None:
        in_use = ports_in_use()
    now = time.monotonic() if now is None else now
    ports = []
    for path, vid, pid, product in usb_serial_ports() + usb_ports():
        real = os.path.realpath(path)
        if real in excluded:
            continue
        if (vid, pid) == KLIPPER_USB_ID or named_hub(product):
            continue
        if not named_bridge(product) and not (generic and vid in PROBE_VIDS):
            continue
        key = (real, vid, pid, product)
        if real in in_use:
            if key not in _HELD:
                LOGGER.info("lanetag_klipper: not probing %s (%s): already open elsewhere",
                            path, product or "%s:%s" % (vid, pid))
            _HELD[key] = now
            continue
        if key in _HELD and now - _HELD[key] < HELD_GRACE:
            continue
        _HELD.pop(key, None)
        ports.append(path)
    return ports


def stable_path(path, sys_tty=SYS_TTY):
    """A name for a serial port that survives other devices being plugged
    in first: its /dev/serial/by-id link, else (no udev, as on Zmod)
    usbport:<USB interface>, else the path as given."""
    if not path.startswith("/dev/"):
        return path
    real = os.path.realpath(path)
    try:
        names = sorted(os.listdir(SERIAL_BY_ID))
    except OSError:
        names = []
    for name in names:
        link = os.path.join(SERIAL_BY_ID, name)
        if os.path.realpath(link) == real:
            return link
    interface = usb_interface(real, sys_tty)
    return USBPORT + interface if interface else path


def list_ports(excluded=(), in_use=None):
    """Every USB serial port, for a user to pick their reader from:
    [{path, stable, vid, pid, product, auto, in_use, excluded}]. auto: the
    search opens it by itself (a LaneTag Bridge that names itself);
    in_use: another program has it open; excluded: a Klipper MCU or
    another config section uses it."""
    excluded = set(os.path.realpath(resolve_port(p)) for p in excluded if resolve_port(p))
    if in_use is None:
        in_use = ports_in_use()
    ports = []
    for path, vid, pid, product in usb_serial_ports() + usb_ports():
        real = os.path.realpath(path)
        ports.append({
            "path": path,
            "stable": stable_path(path),
            "vid": vid,
            "pid": pid,
            "product": product,
            "auto": named_bridge(product),
            "in_use": real in in_use,
            "excluded": real in excluded or (vid, pid) == KLIPPER_USB_ID or named_hub(product),
        })
    return ports


def port_usb_id(path):
    """The device on a USB serial tty, to know it again on another socket:
    {"vid", "pid", "product"}, or None (nothing there, or not USB)."""
    if not path:
        return None
    real = os.path.realpath(path)
    for tty, vid, pid, product in usb_serial_ports():
        if os.path.realpath(tty) == real:
            return {"vid": vid, "pid": pid, "product": product or ""}
    return None


def moved_ports(kept, usb_id, excluded=(), in_use=None):
    """Where the device of a port kept as usbport:<interface> may have gone
    when nothing is plugged in there now: the usbport: names of the free
    ports on other sockets with the same device (USB vendor, product and
    product name). One means it was moved there; several (two alike
    readers) can't be told apart. [] when the kept port is not a usbport:
    name, still has a tty, or its device is not known (usb_id None). Ports
    that are excluded or that another program has open are never named."""
    if not kept.startswith(USBPORT) or not usb_id or resolve_port(kept):
        return []
    found = []
    for port in list_ports(excluded, in_use):
        if port["excluded"] or port["in_use"] or not port["stable"].startswith(USBPORT):
            continue
        if (port["vid"], port["pid"]) != (usb_id.get("vid"), usb_id.get("pid")):
            continue
        if usb_id.get("product") and (port["product"] or "") != usb_id["product"]:
            continue
        if port["stable"] != kept:
            found.append(port["stable"])
    return found


def unnamed_ports(excluded=()):
    """USB serial ports on a known USB-serial chip that the search leaves
    alone because nothing names them (for the "no reader" hint)."""
    return [p["path"] for p in list_ports(excluded, in_use=set())
            if not p["auto"] and not p["excluded"] and p["vid"] in PROBE_VIDS]


def open_reader(kind="auto", device="", baud=115200, ccid_match="",
                keysets_for_uid=None, excluded_ports=(), generic=False):
    """An opened Reader, or raise ReaderError explaining what was tried.
    generic: also probe unnamed ports on known USB-serial chips (the
    one-time search, candidate_ports)."""
    kind = kind.lower()
    if kind not in READER_TYPES:
        raise ReaderError("unknown reader type %r" % kind)
    tried = []

    if kind in ("auto", "ccid", "acr1552u", "acr122u"):
        match = ccid_match
        if not match and kind in ("acr1552u", "acr122u"):
            match = kind
        for dev in ccid.find_devices(match):
            reader = ccid.CcidReader(dev, keysets_for_uid)
            try:
                reader.open()
                return reader
            except ReaderError as exc:
                tried.append(str(exc))
        if kind != "auto":
            raise ReaderError("no CCID reader found" + _detail(tried))

    # A LaneTag Bridge without a reader chip (one only there for its scale)
    # is the tag reader only when no other reader turns up: then the scale
    # sits on a second port next to the user's reader.
    chipless = None
    for path in candidate_ports(device, excluded_ports, generic=generic):
        if kind in ("auto", "pn532"):
            reader = pn532.Pn532Reader(path, baud, keysets_for_uid)
            try:
                reader.open()
            except ReaderError as exc:
                tried.append(str(exc))
            else:
                if device or not bridge_without_reader(reader):
                    if chipless is not None:
                        chipless.close()
                    return reader
                if chipless is None:
                    chipless = reader
                else:
                    reader.close()
                continue
        # The PN5180 and the RC522 share the bridge; a PN5180 is tried first
        # because the RC522 probe would send it register writes it does not
        # understand.
        for name, cls in (("pn5180", pn5180.Pn5180Reader), ("rc522", rc522.Rc522Reader)):
            if kind not in ("auto", name):
                continue
            reader = cls(SerialBridge(path, baud), keysets_for_uid)
            try:
                reader.open()
                return reader
            except NoBridgeError as exc:
                tried.append(str(exc))
                break             # no bridge on this port: skip the other chip
            except ReaderError as exc:
                tried.append(str(exc))
    if chipless is not None:
        return chipless
    raise ReaderError("no NFC reader found" + _detail(tried))


def bridge_without_reader(reader):
    """A LaneTag Bridge with no reader chip answering (it says "no reader
    found" or "no <chip> answering")."""
    bridge = getattr(reader, "bridge", None)
    if not bridge:
        return False
    return (bridge.get("reader") or "").strip().lower().startswith("no ")


def open_scale_bridge(device="", baud=115200, excluded_ports=(), generic=False):
    """A LaneTag Bridge with scale firmware on another port than the tag
    reader (device: its port, else the first one found), opened for its
    scale only; None when there is none."""
    for path in candidate_ports(device, excluded_ports, generic=generic):
        reader = pn532.Pn532Reader(path, baud)
        try:
            reader.open()
        except ReaderError as exc:
            LOGGER.debug("lanetag_klipper: scale bridge on %s: %s", path, exc)
            continue
        if reader.scale_capable():
            return reader
        reader.close()
    return None


def _detail(tried):
    return (" (" + "; ".join(tried) + ")") if tried else ""
