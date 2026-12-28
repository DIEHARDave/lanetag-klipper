"""Kiln OS on the Snapmaker U1 with AFC (afc-kiln): every head is an AFC
lane (e0-e3), and AFC keeps the lane's Spoolman spool, makes it the active
spool, writes lane_data and tells the U1. So a spool found on a head's tag
goes to that lane with SET_SPOOL_ID, and LaneTag for Klipper keeps nothing.

SET_SPOOL_ID clears the lane when it runs before AFC's PREP, returns before
AFC has the spool from Spoolman, and refuses a spool that another lane
still has. After spools changed places all heads are read at once, so every
lane first loses a spool that is no longer in it, and the new ones then go
to AFC one at a time, each after the last one has arrived."""

import logging

LOGGER = logging.getLogger("lanetag_klipper")

POLL = 0.25
PREP_POLL = 1.0
# Seconds AFC may take to fetch a spool from Spoolman.
TAKE_TIMEOUT = 10.0


def spool_number(value):
    """AFC's lane.spool_id (int, text, "" or None) as a number or None."""
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


class AfcHeads(object):
    def __init__(self, core):
        self.core = core
        self._queue = {}        # channel -> (spool or None, title, only an empty lane)
        self._waiting = None    # (channel, spool id, deadline)
        self._timer = None

    def afc(self):
        return self.core.printer.lookup_object("AFC", None)

    def lanes(self):
        """{channel: AFC lane} of the heads fed by their own side feeder (a
        head with an AFC unit has that unit's lanes, not the tag's spool)."""
        found = {}
        for lane in dict(getattr(self.afc(), "lanes", None) or {}).values():
            extruder = getattr(lane, "extruder_obj", None)
            if extruder is not None and extruder.is_standalone():
                found[lane.lane_extruder_index] = lane
        return found

    def spool(self, channel):
        """The head's spool: the one on its way to AFC, else the lane's."""
        if channel in self._queue and not self._queue[channel][2]:
            return spool_number((self._queue[channel][0] or {}).get("id"))
        if self._waiting is not None and self._waiting[0] == channel:
            return self._waiting[1]
        return spool_number(getattr(self.lanes().get(channel), "spool_id", None))

    def give(self, channel, spool, title="", only_empty=False):
        """Reactor: the head's spool (Spoolman's record, None for none) for
        its lane. only_empty: not when the lane has one."""
        self._queue[channel] = (spool, title, only_empty)
        reactor = self.core.reactor
        if self._timer is None:
            self._timer = reactor.register_timer(self._next)
        reactor.update_timer(self._timer, reactor.monotonic())

    def stop(self):
        if self._timer is not None:
            self.core.reactor.unregister_timer(self._timer)
            self._timer = None
        self._queue.clear()
        self._waiting = None

    def _next(self, eventtime):
        reactor = self.core.reactor
        if not getattr(self.afc(), "prep_done", False):
            return reactor.monotonic() + PREP_POLL
        for channel in sorted(self._queue):
            self._guarded(channel, self._clear_old)
        if self._waiting is not None:
            channel, spool_id, deadline = self._waiting
            if spool_number(getattr(self.lanes().get(channel), "spool_id", None)) != spool_id:
                if reactor.monotonic() < deadline:
                    return reactor.monotonic() + POLL
                self._say(channel, "AFC did not take Spoolman spool %d; klippy.log has AFC's"
                                   " reason" % spool_id)
            self._waiting = None
        if not self._queue:
            return reactor.NEVER
        channel = min(self._queue)
        self._guarded(channel, self._set)
        self._queue.pop(channel, None)
        return reactor.monotonic() + POLL

    def _guarded(self, channel, step):
        try:
            step(channel, *self._queue[channel])
        except Exception as exc:
            # An error out of a timer would stop Klipper
            LOGGER.exception("lanetag_klipper: spool for AFC")
            self._queue.pop(channel, None)
            self._say(channel, "AFC did not take the spool: %s" % exc)

    def _clear_old(self, channel, spool, _title, only_empty):
        lane = self.lanes().get(channel)
        held = spool_number(getattr(lane, "spool_id", None))
        if held is not None and not only_empty and held != spool_number((spool or {}).get("id")):
            self.core.gcode.run_script("SET_SPOOL_ID LANE=%s SPOOL_ID=" % lane.name)

    def _set(self, channel, spool, title, only_empty):
        lanes = self.lanes()
        lane = lanes.get(channel)
        if lane is None:
            LOGGER.info("lanetag_klipper: toolhead %d has no AFC lane of its own", channel + 1)
            return
        run = self.core.gcode.run_script
        if spool is None or spool_number(lane.spool_id) is not None:
            return      # none, the same one, or (only_empty) AFC's own
        spool_id = int(spool["id"])
        weight = spool.get("remaining_weight")
        if (weight is None or weight <= 0) and not only_empty \
                and not getattr(self.afc(), "disable_weight_check", False):
            # AFC would refuse it, with a message that names neither head nor reason.
            # (Spoolman has no remaining weight for a spool added without a weight.)
            self._say(channel, "AFC refuses Spoolman spool %d (%s): it has %s. Set its remaining"
                               " weight in Spoolman and scan it again" % (
                                   spool_id, title, "no weight" if weight is None
                                   else "no filament left"))
            return
        for other in lanes.values():
            if other is not lane and spool_number(other.spool_id) == spool_id:
                run("SET_SPOOL_ID LANE=%s SPOOL_ID=" % other.name)
                self._say(channel, "spool %d left %s" % (spool_id, other.name))
        self._waiting = (channel, spool_id, self.core.reactor.monotonic() + TAKE_TIMEOUT)
        run("SET_SPOOL_ID LANE=%s SPOOL_ID=%d" % (lane.name, spool_id))

    def _say(self, channel, text):
        self.core.gcode.respond_info("NFC: toolhead %d: %s" % (channel + 1, text))
