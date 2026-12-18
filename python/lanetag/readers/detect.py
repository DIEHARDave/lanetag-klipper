"""Find and open the attached reader."""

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
# run the PN5180/RC522 bridge. Other serial ports are only probed when named.
PROBE_VIDS = {
    "1a86",   # WCH CH340/CH341/CH9102
    "10c4",   # Silicon Labs CP210x
    "067b",   # Prolific PL2303
    "0403",   # FTDI
    "2e8a",   # Raspberry Pi RP2040/RP2350
    "303a",   # Espressif ESP32-S2/S3/C3
}
KLIPPER_USB_ID = ("1d50", "614e")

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


def candidate_ports(device, excluded, in_use=None, now=None):
    """Serial ports to probe: the named device, or USB serial ports from a
    known bridge vendor that no Klipper MCU uses: kernel ttys, and chips
    without a kernel driver through usbfs (usb:<port>). Ports in excluded
    (our own, and those the config names) and ports someone else has open
    are skipped: probing one would upset what is on it."""
    excluded = set(os.path.realpath(p) for p in excluded)
    if device:
        return [device]
    if in_use is None:
        in_use = ports_in_use()
    now = time.monotonic() if now is None else now
    ports = []
    for path, vid, pid, product in usb_serial_ports() + usb_ports():
        real = os.path.realpath(path)
        if real in excluded:
            continue
        if (vid, pid) == KLIPPER_USB_ID or vid not in PROBE_VIDS:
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


def open_reader(kind="auto", device="", baud=115200, ccid_match="",
                keysets_for_uid=None, excluded_ports=()):
    """An opened Reader, or raise ReaderError explaining what was tried."""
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
    for path in candidate_ports(device, excluded_ports):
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


def open_scale_bridge(device="", baud=115200, excluded_ports=()):
    """A LaneTag Bridge with scale firmware on another port than the tag
    reader (device: its port, else the first one found), opened for its
    scale only; None when there is none."""
    for path in candidate_ports(device, excluded_ports):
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
