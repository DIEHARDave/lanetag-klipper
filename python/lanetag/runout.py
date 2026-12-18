"""Backup lanes for one print, chosen in LaneTag OrcaSync's export window.

The window writes a line near the top of the G-code:

    ; lanetag_runout = lane1:lane3,lane2:none

AFC lane names: lane1 runs out -> AFC carries on from lane3; lane2 gets no
backup. When the print starts, LaneTag for Klipper sends AFC's

    SET_RUNOUT LANE=lane1 RUNOUT=lane3

for each pair. When that print ends (complete, cancelled or error) every
AFC lane's backup is wiped (RUNOUT=NONE), so a choice made for one print
never carries over to the next. A Klipper restart before the wipe still
wipes: the pending wipe is kept in save_variables.

Only real AFC takes backup lanes (zmod_afc_full, afc-kiln, DeltaKit AFC,
U1_AFC). Zmod's own AFC panel without full AFC has a SET_RUNOUT that only
says the backup is picked by type and color, and Kiln's IFS and the stock
U1 match by type and color themselves: there the status says "available":
false and the line is ignored.
"""

import logging
import os

from .print_options import file_print_options

LOGGER = logging.getLogger(__name__)

WATCH_INTERVAL = 1.0
WIPE_VARIABLE = "lanetag_backup_wipe"
NONE = "none"
ENDED = ("complete", "cancelled", "error")


def parse_runout(text, names):
    """'lane1:lane3,lane2:none' -> {"lane1": "lane3", "lane2": None}. Pairs naming a lane not in
    names, or a lane as its own backup, are dropped."""
    known = {name.lower(): name for name in names}
    result = {}
    for pair in str(text or "").split(","):
        lane, _, backup = pair.partition(":")
        lane = known.get(lane.strip().lower())
        backup = backup.strip().lower()
        if lane is None or not backup:
            continue
        if backup == NONE:
            result[lane] = None
        elif backup in known and known[backup] != lane:
            result[lane] = known[backup]
    return result


class BackupLanes(object):
    """Applies a file's "; lanetag_runout" at print start; wipes every backup at print end."""

    def __init__(self, core):
        self.core = core
        self._timer = None
        self._state = None
        self._set = False       # this print set backups: wipe them when it ends

    # AFC ----------------------------------------------------------------------

    def _afc(self):
        printer = self.core.printer
        afc = printer.lookup_object("AFC", None)
        if afc is None or "SET_RUNOUT" not in self.core.gcode.ready_gcode_handlers:
            return None
        # Zmod's AFC panel registers an AFC object of its own; it is the real AFC only with full AFC.
        zmod_afc = printer.lookup_object("zmod_afc", None)
        if zmod_afc is not None and getattr(zmod_afc, "full", False) is not True:
            return None
        return afc

    def _lanes(self):
        lanes = getattr(self._afc(), "lanes", None)
        return list(lanes.values()) if isinstance(lanes, dict) else []

    def get_status(self):
        """For LaneTag OrcaSync: whether the export window may offer backups, and each AFC lane's
        current backup (None: none)."""
        lanes = self._lanes()
        return {"available": bool(lanes),
                "lanes": [{"name": lane.name, "runout": _runout(lane)} for lane in lanes]}

    # Print start / end --------------------------------------------------------

    def activate(self):
        reactor = self.core.reactor
        if self._timer is None:
            self._timer = reactor.register_timer(self._watch, reactor.monotonic() + WATCH_INTERVAL)

    def deactivate(self):
        if self._timer is not None:
            self.core.reactor.unregister_timer(self._timer)
            self._timer = None

    def _print_state(self, eventtime):
        stats = self.core.printer.lookup_object("print_stats", None)
        try:
            return stats.get_status(eventtime).get("state")
        except Exception:
            return None

    def _watch(self, eventtime):
        try:
            state = self._print_state(eventtime)
            previous, self._state = self._state, state
            if previous is None:
                # First look after a (re)start: a print that set backups never got its wipe.
                if state not in ("printing", "paused") and self._variable(WIPE_VARIABLE) == 1:
                    self._set = True
                    self._wipe("after a restart")
            elif state == "printing" and previous not in ("printing", "paused"):
                self._start()
            elif state not in ("printing", "paused") and previous in ("printing", "paused") \
                    and (state in ENDED or state == "standby") and self._set:
                self._wipe("print %s" % state)
        except Exception:
            LOGGER.exception("lanetag_klipper: backup lanes")
        return eventtime + WATCH_INTERVAL

    def _file(self):
        sdcard = self.core.printer.lookup_object("virtual_sdcard", None)
        if sdcard is None:
            return None
        path = None
        file_path = getattr(sdcard, "file_path", None)
        if callable(file_path):
            path = file_path()
        if not path:
            stats = self.core.printer.lookup_object("print_stats", None)
            name = (stats.get_status(self.core.reactor.monotonic()).get("filename") or "") if stats else ""
            path = os.path.join(sdcard.sdcard_dirname, name) if name else None
        return path

    def _start(self):
        pa = getattr(self.core, "pressure_advance", None)
        if pa is not None and not pa.print_setup:
            return      # print_setup off: the file's "; lanetag_*" lines are ignored
        lanes = self._lanes()
        path = self._file()
        if not lanes or not path:
            return
        text = file_print_options(path, getattr(self.core.platform, "print_plate", 1) or 1).get("runout")
        if text is None:
            return
        wanted = parse_runout(text, [lane.name for lane in lanes])
        chosen = getattr(self.core.platform, "backups_chosen", None)
        if chosen is not None:      # before any G-code: that can wait for PRINT_START to finish
            try:
                chosen([lane for lane in lanes if lane.name in wanted])
            except Exception:   # only a pop-up: the backups still have to be set
                LOGGER.exception("lanetag_klipper: backup choices")
        gcode = self.core.gcode
        self._set = True
        self._save_variable(1)
        for lane in lanes:
            if lane.name not in wanted:
                continue
            backup = wanted[lane.name]
            gcode.run_script("SET_RUNOUT LANE=%s RUNOUT=%s" % (lane.name, backup or "NONE"))
            got = _runout(lane)
            if got != backup:
                gcode.respond_info("Print setup: %s backup not set (AFC kept %s)" % (lane.name, got or "none"))
            elif backup:
                gcode.respond_info("Print setup: %s runs out -> %s takes over" % (lane.name, backup))

    def _wipe(self, why):
        gcode = self.core.gcode
        wiped = []
        for lane in self._lanes():
            if _runout(lane):
                gcode.run_script("SET_RUNOUT LANE=%s RUNOUT=NONE" % lane.name)
                wiped.append(lane.name)
        self._set = False
        self._save_variable(0)
        if wiped:
            gcode.respond_info("Backup lanes cleared (%s): %s" % (why, ", ".join(wiped)))

    # save_variables -------------------------------------------------------------

    def _variable(self, name):
        save_variables = self.core.printer.lookup_object("save_variables", None)
        variables = getattr(save_variables, "allVariables", None) or {}
        try:
            return int(variables.get(name, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _save_variable(self, value):
        if self.core.printer.lookup_object("save_variables", None) is None:
            return
        if self._variable(WIPE_VARIABLE) != value:
            self.core.gcode.run_script("SAVE_VARIABLE VARIABLE=%s VALUE=%d" % (WIPE_VARIABLE, value))


def _runout(lane):
    """An AFC lane's backup lane name, None for none."""
    value = getattr(lane, "runout_lane", None)
    value = getattr(value, "name", value)   # some AFC versions keep the lane object
    value = str(value or "").strip()
    return None if not value or value.upper() == "NONE" else value
