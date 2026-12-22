"""A Bluetooth kitchen scale the printer reads itself, with its own
Bluetooth (BlueZ, bluez.py), when no LaneTag Bridge brings a scale: the
FLSUN V400's Speeder Pad, a Raspberry Pi host. The same scales and rules as
LaneTag's (src/scale.cpp): it looks for the scale by name (ES-SNG01, a
Renpho, by default) or address, listens to every characteristic it
notifies, and decodes the weight frames of the families it knows
(scale_frames.py).

ScaleTracker is the scale as LaneTag for Klipper sees it, without the
radio: what was found nearby, the link, the weight on the pan, an AiLink
scale's zero. BluetoothScale runs it on BlueZ in a thread of its own and
answers the reader thread like a LaneTag Bridge with a scale does
(scale_status, scale_nearby, scale_command)."""

import glob
import logging
import os
import threading
import time

from . import scale_frames
from .scale_frames import AILINK

LOGGER = logging.getLogger(__name__)

# Scales seen while searching, for the scale page to pick from.
NEARBY = 6
NEARBY_AGE = 60.
# AiLink zero: the scale goes quiet when nothing changes. Quiet after a frame
# it did not call settled is an empty pan (it never calls an empty pan
# settled), so that value is the mask; a resting drift of up to DRIFT grams
# moves it. A link that dropped within FOLLOW_UP of the last frame may have
# lost the frame that followed, so that rest does not count.
RESTING = 4.
FOLLOW_UP = 1.5
DRIFT = 60


def adapters(root="/sys/class/bluetooth"):
    """The host's Bluetooth controllers (hci0, ...): [] when the kernel
    has none (no Bluetooth, or a kernel built without it)."""
    return sorted(os.path.basename(p) for p in glob.glob(os.path.join(root, "hci*"))
                  if ":" not in os.path.basename(p))


def speeder_pad_note(release=None):
    """Why the FLSUN V400's Speeder Pad has no Bluetooth now, or None: its
    radio works under the mainline kernel only (Kiln OS); FLSun's 4.9
    kernel is built without Bluetooth."""
    release = release if release is not None else os.uname()[2]
    if not release.startswith("4."):
        return None
    return ("the Speeder Pad has Bluetooth only under the mainline kernel; the FLSun %s"
            " kernel it runs now has none" % release.split("-")[0])


class ScaleTracker(object):
    """The scale's side of things, fed by the radio's thread and read by
    the reader thread (a lock around every change). Times: time.monotonic."""

    def __init__(self, wanted=scale_frames.DEFAULT_NAME, zero=None, clock=None, linked=None):
        self._lock = threading.Lock()
        # Looked up when used: a host that swaps the module's clock (the
        # simulator) gets its own.
        self.clock = clock or (lambda: time.monotonic())
        self.wanted = (wanted or scale_frames.DEFAULT_NAME).strip()
        self.state = "starting"      # searching, connecting, connected, unavailable
        self.error = ""
        self.device = ""             # the scale's name (its address until known)
        self.address = ""
        self.family = None           # scale_frames.RENPHO, ... once a frame came
        self.can_write_tare = False  # Renpho's command characteristic was found
        self.adapter = ""
        self._frame = None
        self._frame_at = 0.
        self.moves = 0
        self._cut_off = None         # the frame held when the link dropped too soon after it
        self._nearby = {}            # address -> {name, address, rssi, why, at}
        # AiLink: {"address", "mask"}, kept by the plugin (on_zero).
        self.zero = dict(zero) if isinstance(zero, dict) else None
        self.zero_changed = False
        # The scale connected for the name asked for: its address matches
        # from then on (once linked, BlueZ may show the name the scale gives
        # over the link, not the one it advertises). Kept by the plugin
        # (on_linked), so it still holds after a restart.
        self._linked = None          # (wanted, address)
        if isinstance(linked, dict) and linked.get("name") and linked.get("address"):
            self._linked = (str(linked["name"]), str(linked["address"]))
        self.linked_changed = False

    # The radio's side ------------------------------------------------------

    def unavailable(self, why):
        with self._lock:
            self.state = "unavailable"
            self.error = why

    def searching(self, adapter=""):
        with self._lock:
            self.state = "searching"
            self.adapter = adapter or self.adapter

    def advert(self, address, name, rssi, uuids=(), companies=()):
        """A device seen while searching. True when it is the scale asked
        for."""
        why = scale_frames.rank(name, uuids, companies)
        now = self.clock()
        with self._lock:
            if why:
                self._nearby[address] = {"name": name or "", "address": address, "rssi": rssi,
                                         "why": why, "at": now}
                if len(self._nearby) > NEARBY:
                    oldest = min(self._nearby.values(), key=lambda s: s["at"])
                    del self._nearby[oldest["address"]]
            return self._is_wanted(name, address, companies)

    def is_wanted(self, name, address, companies=()):
        """The device is the scale asked for (by its name or address, or
        the one connected for that name before)."""
        with self._lock:
            return self._is_wanted(name, address, companies)

    def _is_wanted(self, name, address, companies):
        if scale_frames.matches(self.wanted, name, address, companies):
            return True
        linked = self._linked
        return bool(linked and linked[0] == self.wanted and address
                    and linked[1].lower() == address.lower())

    def connecting(self, address, name):
        with self._lock:
            if address != self.address:
                # Another scale: nothing of the last one's pan is true for it.
                self._frame = None
                self.family = None
                self.moves = 0
            self.state = "connecting"
            self.address = address
            self.device = name or address
            self.error = ""
            self.can_write_tare = False

    def connected(self, name=None, can_write_tare=False):
        with self._lock:
            self.state = "connected"
            if self._linked != (self.wanted, self.address):
                self._linked = (self.wanted, self.address)
                self.linked_changed = True
            if name:
                self.device = name
            self.can_write_tare = can_write_tare
            self.error = ""

    def failed(self, why):
        """A try to connect (or to listen) failed: searching again."""
        with self._lock:
            self.state = "searching"
            self.error = why
            self.can_write_tare = False

    def link_down(self):
        now = self.clock()
        with self._lock:
            if self.state in ("connected", "connecting"):
                self._cut_off = self._frame_at if (self._frame is not None
                                                   and now - self._frame_at < FOLLOW_UP) else None
                LOGGER.info("lanetag_klipper: Bluetooth scale %s gone", self.device)
            self.state = "searching"
            self.can_write_tare = False

    def data(self, value):
        """A notification from the scale."""
        frame = scale_frames.decode(value)
        now = self.clock()
        with self._lock:
            if frame is not None:
                if not frame.settled:
                    self.moves += 1
                self._frame = frame
                self._frame_at = now
                self.family = frame.family
            elif scale_frames.renpho_power_off(value):
                self._frame = None
        return frame

    def tick(self):
        """Every half second or so: an AiLink scale's zero, learned from
        the pan resting."""
        now = self.clock()
        with self._lock:
            frame = self._frame
            if frame is None or not frame.masked or frame.settled:
                return
            if self._cut_off == self._frame_at or now - self._frame_at < RESTING:
                return
            zero = self.zero
            if zero and zero.get("address") == self.address:
                drift = frame.value ^ zero.get("mask", -1)
                if drift <= 0 or drift > DRIFT:
                    return
            self.zero = {"address": self.address, "mask": frame.value}
            self.zero_changed = True
        LOGGER.info("lanetag_klipper: zero of Bluetooth scale %s learned", self.device)

    # The reader thread's side ----------------------------------------------

    def set_wanted(self, wanted):
        with self._lock:
            self.wanted = (wanted or scale_frames.DEFAULT_NAME).strip()

    def _grams(self):
        """(grams, settled), None while unknown (no frame, or an AiLink
        scale's zero not known yet)."""
        frame = self._frame
        if frame is None:
            return None
        if not frame.masked:
            return frame.value, frame.settled
        zero = self.zero
        if not zero or zero.get("address") != self.address or zero.get("mask", -1) < 0:
            return None
        return frame.value ^ zero["mask"], frame.settled

    def status(self):
        """Like a LaneTag Bridge's scale status (scale.py reads it)."""
        with self._lock:
            out = {"source": "bluetooth", "state": self.state, "name": self.wanted,
                   "device": self.device or self.wanted, "moves": self.moves}
            if self.address:
                out["address"] = self.address
            if self.family:
                out["family"] = self.family
            if self.error:
                out["error"] = self.error
            if self.state == "connected":
                out["can_tare"] = self.can_write_tare or self.family == AILINK
                if self._frame is not None:
                    grams = self._grams()
                    if grams is None:
                        out["needs_zero"] = True
                    else:
                        out["grams"], out["settled"] = grams
            return out

    def nearby(self):
        """The scales seen lately: likely scales first, then the strongest
        signal ([{name, address, rssi, why}])."""
        now = self.clock()
        with self._lock:
            seen = [s for s in self._nearby.values() if now - s["at"] <= NEARBY_AGE]
        seen.sort(key=lambda s: (not scale_frames.likely(s["why"]), -(s["rssi"] or -999)))
        return [{"name": s["name"], "address": s["address"], "rssi": s["rssi"],
                 "why": scale_frames.WHY_TEXT.get(s["why"], "")} for s in seen]

    def tare_plan(self):
        """What a tare does now: ("write", "") to send Renpho's tare,
        ("zero", "") when the empty pan was taken as an AiLink scale's
        zero, or (None, why not)."""
        now = self.clock()
        with self._lock:
            if self.state != "connected":
                return None, "the scale is not connected"
            if self.family == AILINK:
                # The scale cannot be told; what it shows is taken as zero.
                frame = self._frame
                if (frame is None or frame.settled or self._cut_off == self._frame_at
                        or now - self._frame_at < FOLLOW_UP):
                    return None, "wait until the empty pan has rested for a moment"
                self.zero = {"address": self.address, "mask": frame.value}
                self.zero_changed = True
                return "zero", ""
            if self.can_write_tare:
                return "write", ""
            return None, "use the scale's own Tare button"

    def take_linked(self):
        """The scale linked for the name asked for ({"name", "address"}),
        once after each change (else None)."""
        with self._lock:
            if not self.linked_changed:
                return None
            self.linked_changed = False
            return {"name": self._linked[0], "address": self._linked[1]}

    def take_zero(self):
        """The AiLink zero to keep, once after each change (else None)."""
        with self._lock:
            if not self.zero_changed:
                return None
            self.zero_changed = False
            return dict(self.zero)


class BluetoothScale(object):
    """The reader thread's scale (like a LaneTag Bridge with one): the
    tracker, kept up to date by BlueZ in a thread of its own. on_zero
    ({"address", "mask"}) keeps an AiLink scale's zero, on_linked ({"name",
    "address"}) the scale linked for the name asked for; both are called
    from the reader thread (scale_status)."""

    path = None
    bridge = None

    def __init__(self, wanted=scale_frames.DEFAULT_NAME, zero=None, on_zero=None,
                 adapter=None, bus_address=None, linked=None, on_linked=None):
        self.tracker = ScaleTracker(wanted, zero, linked=linked)
        self.on_zero = on_zero
        self.on_linked = on_linked
        self.adapter = adapter
        self.bus_address = bus_address
        self._driver = None
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        try:
            from . import bluez
        except ImportError as exc:      # dbus-fast missing, or a Python without asyncio
            self.tracker.unavailable("dbus-fast (Python) is not installed: %s" % exc)
            return
        self._driver = bluez.ScaleDriver(self.tracker, self.adapter, self.bus_address)
        self._thread = threading.Thread(target=self._driver.run, name="lanetag_klipper bluetooth scale")
        self._thread.daemon = True
        self._thread.start()

    def close(self):
        if self._driver is not None:
            self._driver.stop()
        if self._thread is not None:
            self._thread.join(5.)
            self._thread = None

    # As the reader thread asks a LaneTag Bridge ---------------------------

    def describe(self):
        return "Bluetooth scale %s (this printer's Bluetooth)" % (self.tracker.device or self.tracker.wanted)

    def scale_capable(self):
        return True

    def has_scale(self):
        return True

    def scale_status(self):
        zero = self.tracker.take_zero()
        if zero is not None and self.on_zero is not None:
            self.on_zero(zero)
        linked = self.tracker.take_linked()
        if linked is not None and self.on_linked is not None:
            self.on_linked(linked)
        return self.tracker.status()

    def scale_nearby(self):
        return self.tracker.nearby()

    def scale_command(self, command):
        if command.get("calibrate") is not None:
            return "only a load cell (HX711) is calibrated; a Bluetooth scale knows its grams"
        if not command.get("tare"):
            return "unknown scale command"
        plan, why = self.tracker.tare_plan()
        if plan == "write":
            if self._driver is None:
                return "the scale is not connected"
            return self._driver.tare()
        return why

    def set_wanted(self, wanted):
        """Look for another scale (its name's start, or its address)."""
        self.tracker.set_wanted(wanted)
        if self._driver is not None:
            self._driver.retarget()
