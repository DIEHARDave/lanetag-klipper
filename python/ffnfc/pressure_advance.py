"""Auto pressure advance results, kept per filament in Spoolman.

Printers with their own pressure advance calibration (the Creator 5's Auto
PA, the Snapmaker U1's flow calibration) measure each head before a print
and keep the value to themselves. The platform wraps the command that
carries the result (platforms/zmod.py: SET_PA_ADVANCE, platforms/
snapmaker_u1.py: FLOW_CALIBRATE) and hands each measured head to
PressureAdvance.record(). That writes the value into the Spoolman field
pa_<key> of the head's spool's filament, the field LaneTag OrcaSync reads to
put the value into the slicer's filament preset. Then the printer's own
calibration can stay off.

The key names the printer, not the slicer's printer preset: the printer
reports it (printer.ff_nfc.pressure_advance.key), so OrcaSync links each
printer to its own field. The default is the printer model (c5, ad5x, u1);
two printers of one model set pa_key to tell their values apart, or share
one key to share them.

Every result is also saved as pa_t<head> and pa_t<head>_spool in
save_variables where the printer has [save_variables] (what OrcaSync
before v0.6 read with "Read printer PA").

pa_apply_on_load: a head that gets a spool whose filament has a value starts
the next print with it (only where the platform can set it: the U1).

pa_auto_calibrate (Snapmaker U1): which heads the printer's own calibration
measures when a print starts. "missing" measures only the heads whose spool's
filament has no pa_<key> yet (or whose spool is unknown), "always" every
used head, "off" (default) leaves it to the printer. The decision comes from
the same cache as pa_override, so a spool looked up for the first time is
measured once.

pa_override: every SET_PRESSURE_ADVANCE the slicer sends is checked against
the spool really feeding that head, whatever preset the slicer's slot had:

  1. the printer's own calibration measured the head in this print: that
     value (Auto PA, flow calibration);
  2. the spool's filament has pa_<key> in Spoolman (measured earlier, or a
     preset value LaneTag OrcaSync pushed): that value;
  3. else the slicer's value runs unchanged.

The console says which one each head got, once per change. Values come
from a cache filled in the background when a head's spool changes and when
a print starts: a G-code command cannot wait for Spoolman. A head whose
spool changes while the print is paused (a filament swap) gets the new
spool's value straight away, as no SET_PRESSURE_ADVANCE may follow before
it prints again."""

import json
import logging
import re
import socket
import threading
import time

from .spoolman import SpoolmanError, spool_title

LOGGER = logging.getLogger("ff_nfc")

FIELD_PREFIX = "pa_"
# Spoolman extra field keys: ^[a-z0-9_]+$, at most 64 characters with the prefix.
KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
FIELD_ORDER = 200
# Values outside this are not pressure advance (the C5 sends 99 for a head it did not measure).
MIN_VALUE, MAX_VALUE = 0., 2.
OPTIONS = ("pa_record", "pa_apply_on_load", "pa_override", "pa_auto_calibrate", "pa_key", "pa_name")
AUTO_CALIBRATE = ("off", "missing", "always")
WATCH_INTERVAL = 2.


def valid_key(key):
    return bool(KEY_RE.match(key or ""))


def valid_value(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and MIN_VALUE < value < MAX_VALUE


def hostname_key():
    key = re.sub(r"[^a-z0-9]+", "_", socket.gethostname().lower()).strip("_")[:40].rstrip("_")
    return key or "printer"


def extra_float(entity, field):
    """A float from a Spoolman extra value (JSON text), or None."""
    raw = (entity.get("extra") or {}).get(field)
    if raw is None:
        return None
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if valid_value(value) else None


class PressureAdvance(object):
    def __init__(self, core, config):
        self.core = core
        self.record_enabled = config.getboolean("pa_record", False)
        self.apply_on_load = config.getboolean("pa_apply_on_load", False)
        self.override = config.getboolean("pa_override", False)
        self.auto_calibrate = config.get("pa_auto_calibrate", "off").strip().lower()
        if self.auto_calibrate not in AUTO_CALIBRATE:
            raise config.error("pa_auto_calibrate must be one of: %s" % ", ".join(AUTO_CALIBRATE))
        self._key = config.get("pa_key", "").strip().lower()
        if self._key and not valid_key(self._key):
            raise config.error("pa_key may only hold a-z, 0-9 and _ (at most 40)")
        self._name = config.get("pa_name", "").strip()
        self.last = None            # {"head", "value", "spool", "filament", "state", "message", "time"}
        self._lock = threading.Lock()
        # pa_override
        self._cache = {}            # spool id -> {"value": float or None, "title": str}
        self._fetching = set()
        self._spools = {}           # head -> spool id seen by the watcher
        self._pending = set()       # heads whose spool changed while paused
        self._print_state = None
        self._said = {}             # head -> (value, source) last shown on the console
        self.used = {}              # head -> {"value", "source", "slicer"}: the last line's choice
        self._set_pa = None         # the wrapped SET_PRESSURE_ADVANCE
        self._timer = None

    @property
    def enabled(self):
        return self.record_enabled or self.apply_on_load or self.override or self.auto_calibrate != "off"

    @property
    def key(self):
        if self._key:
            return self._key
        default = getattr(self.core.platform, "pa_default_key", None)
        return (default() if default else None) or hostname_key()

    @property
    def name(self):
        if self._name:
            return self._name
        default = getattr(self.core.platform, "pa_default_name", None)
        return (default() if default else None) or socket.gethostname()

    @property
    def field(self):
        return FIELD_PREFIX + self.key

    # Recording ------------------------------------------------------------

    def record(self, head, value, spool_id):
        """A head measured value with spool_id loaded (None: unknown). Runs
        on the reactor; Spoolman is written on a thread."""
        if not self.record_enabled or not valid_value(value):
            return
        value = round(float(value), 6)
        self._save_variables(head, value, spool_id)
        entry = {"head": head, "value": value, "spool": spool_id, "filament": None,
                 "state": "pending", "message": "", "time": time.time()}
        self.last = entry
        if not spool_id:
            self._finish(entry, "skipped", "no spool known for this head")
            return
        if self.core.spoolman is None or not self.core.use_spoolman:
            self._finish(entry, "skipped", "Spoolman is off ([ff_nfc] spoolman)")
            return
        self.core._in_background(self._write, entry)

    def _save_variables(self, head, value, spool_id):
        if self.core.printer.lookup_object("save_variables", None) is None:
            return
        try:
            self.core.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=pa_t%d VALUE=%s\nSAVE_VARIABLE VARIABLE=pa_t%d_spool VALUE=%d"
                % (head, repr(value), head, int(spool_id or 0)))
        except Exception as exc:
            LOGGER.info("ff_nfc: pa_t%d not saved: %s", head, exc)

    def _write(self, entry):
        """Thread: pa_<key> on the spool's filament."""
        try:
            spool = self.core.spoolman.get_spool(entry["spool"])
            filament = spool.get("filament") or {}
            if "id" not in filament:
                raise SpoolmanError("spool %s has no filament" % entry["spool"])
            entry["filament"] = filament["id"]
            self.ensure_field()
            self.core.spoolman.request("PATCH", "/v1/filament/%d" % filament["id"], body={
                "extra": {self.field: json.dumps(entry["value"])}})
        except SpoolmanError as exc:
            self._finish(entry, "failed", str(exc))
            return
        cached = self._cache.get(entry["spool"])
        if cached is not None:
            cached["value"] = entry["value"]
        self._finish(entry, "saved", "%s = %s on filament %s (spool %s)"
                     % (self.field, entry["value"], entry["filament"], entry["spool"]))

    def ensure_field(self):
        spoolman = self.core.spoolman
        fields = spoolman.request("GET", "/v1/field/filament") or []
        if not any(f.get("key") == self.field for f in fields):
            spoolman.request("POST", "/v1/field/filament/" + self.field, body={
                "name": "PA: %s" % self.name, "field_type": "float", "order": FIELD_ORDER})

    def _finish(self, entry, state, message):
        with self._lock:
            entry["state"], entry["message"] = state, message
        log = LOGGER.warning if state == "failed" else LOGGER.info
        log("ff_nfc: pressure advance T%d %s: %s", entry["head"], state, message)

    # Applying -------------------------------------------------------------

    def lookup(self, spool_id, done):
        """Thread: done(value or None) on the reactor with the stored value for
        spool_id's filament."""
        if not self.apply_on_load or not spool_id or self.core.spoolman is None \
                or not self.core.use_spoolman:
            return

        def run():
            spool = self.core.spoolman.get_spool(spool_id)
            self.core._post(done, extra_float(spool.get("filament") or {}, self.field))

        self.core._in_background(run)

    # Auto calibration ---------------------------------------------------------

    def calibration_plan(self, heads):
        """({head: why it is measured}, {head: why it is not}) for the used heads,
        by pa_auto_calibrate. A spool not in the cache yet is measured (and looked up)."""
        measure, skip = {}, {}
        platform = self.core.platform
        for head in heads:
            spool = platform.pa_head_spool(head)
            entry = self._cache.get(spool) if spool else None
            if self.auto_calibrate == "always":
                measure[head] = "pa_auto_calibrate: always"
            elif not spool:
                measure[head] = "no spool known for this head"
            elif entry is None:
                self.prefetch(spool)
                measure[head] = "spool %d not looked up yet" % spool
            elif entry["value"] is None:
                measure[head] = "spool %d %s has no %s" % (spool, entry["title"], self.field)
            else:
                skip[head] = "spool %d %s has %s = %s" % (spool, entry["title"], self.field, entry["value"])
        return measure, skip

    # Override -------------------------------------------------------------

    def start_override(self):
        """klippy:ready: wrap SET_PRESSURE_ADVANCE (pa_override) and watch the heads'
        spools (pa_override, pa_auto_calibrate: both read the cache it fills)."""
        platform = self.core.platform
        if getattr(platform, "pa_head_spool", None) is None:
            return
        if not self.override and self.auto_calibrate == "off":
            return
        gcode = self.core.gcode
        if self.override and "SET_PRESSURE_ADVANCE" not in gcode.ready_gcode_handlers:
            LOGGER.warning("ff_nfc: no SET_PRESSURE_ADVANCE command; pa_override is off")
            self.override = False
        elif self.override:
            self._set_pa = gcode.register_command("SET_PRESSURE_ADVANCE", None)
            gcode.register_command("SET_PRESSURE_ADVANCE", self.cmd_SET_PRESSURE_ADVANCE,
                                   desc="Set pressure advance; LaneTag for Klipper uses the loaded"
                                        " spool's value (pa_override)")
        reactor = self.core.reactor
        self._timer = reactor.register_timer(self._watch, reactor.monotonic() + WATCH_INTERVAL)

    def stop(self):
        if self._timer is not None:
            self.core.reactor.unregister_timer(self._timer)
            self._timer = None

    def _spoolman_on(self):
        return self.core.spoolman is not None and self.core.use_spoolman

    def prefetch(self, spool_id):
        """Look spool_id's value up in the background (cache)."""
        if not spool_id or spool_id in self._fetching or not self._spoolman_on():
            return
        self._fetching.add(spool_id)

        def run():
            try:
                spool = self.core.spoolman.get_spool(spool_id)
                self._cache[spool_id] = {
                    "value": extra_float(spool.get("filament") or {}, self.field),
                    "title": spool_title(spool)}
            finally:
                self._fetching.discard(spool_id)

        self.core._in_background(run)

    def _print_state_now(self, eventtime):
        stats = self.core.printer.lookup_object("print_stats", None)
        try:
            return stats.get_status(eventtime).get("state")
        except Exception:
            return None

    def _watch(self, eventtime):
        platform = self.core.platform
        state = self._print_state_now(eventtime)
        if state == "printing" and self._print_state not in ("printing", "paused"):
            # A new print: values may have changed in Spoolman since they were cached.
            for spool_id in set(self._spools.values()):
                self.prefetch(spool_id)
            self._said = {}
        self._print_state = state
        try:
            heads = platform.pa_heads()
        except Exception:
            heads = []
        for head in heads:
            spool = platform.pa_head_spool(head)
            if spool != self._spools.get(head):
                known = head in self._spools
                self._spools[head] = spool
                self.prefetch(spool)
                if known and state == "paused" and self.override:
                    self._pending.add(head)
        if state == "paused":
            for head in list(self._pending):
                self._apply_now(head)
        elif state != "printing":
            self._pending.clear()
        return eventtime + WATCH_INTERVAL

    def _apply_now(self, head):
        """Paused after a swap: give head its new spool's value now."""
        spool = self.core.platform.pa_head_spool(head)
        entry = self._cache.get(spool) if spool else None
        if spool and entry is None:
            return              # still looking it up: the next watch tries again
        self._pending.discard(head)
        if entry is None or entry["value"] is None:
            return
        name = "extruder" if head == 0 else "extruder%d" % head
        try:
            self.core.gcode.run_script("SET_PRESSURE_ADVANCE EXTRUDER=%s ADVANCE=%s"
                                       % (name, repr(entry["value"])))
        except Exception as exc:
            LOGGER.warning("ff_nfc: pressure advance for T%d after the swap: %s", head, exc)

    def choose(self, head, slicer):
        """(value, source text) for head when the slicer asks for slicer."""
        auto = self.core.platform.pa_auto_value(head)
        if auto is not None:
            return auto, "Auto PA (measured this print)"
        spool = self.core.platform.pa_head_spool(head)
        if not spool:
            return slicer, "slicer value (no spool known for T%d)" % head
        entry = self._cache.get(spool)
        if entry is None:
            self.prefetch(spool)
            return slicer, "slicer value (spool %d not looked up yet)" % spool
        if entry["value"] is None:
            return slicer, "slicer value (spool %d %s has no %s)" % (spool, entry["title"], self.field)
        return entry["value"], "Spoolman %s (spool %d %s)" % (self.field, spool, entry["title"])

    @staticmethod
    def _extruder_head(name):
        if name == "extruder":
            return 0
        if name.startswith("extruder"):
            try:
                return int(name[len("extruder"):])
            except ValueError:
                return None
        return None

    def cmd_SET_PRESSURE_ADVANCE(self, gcmd):
        params = gcmd.get_command_parameters()
        try:
            slicer = float(params["ADVANCE"])
        except (KeyError, ValueError):
            return self._set_pa(gcmd)       # smooth time only, or a bad value: as sent
        name = params.get("EXTRUDER")
        if not name:
            toolhead = self.core.printer.lookup_object("toolhead", None)
            try:
                name = toolhead.get_extruder().get_name()
            except Exception:
                name = "extruder"
        head = self._extruder_head(name)
        if head is None:
            return self._set_pa(gcmd)
        self._pending.discard(head)
        value, source = self.choose(head, slicer)
        self.used[head] = {"value": value, "source": source, "slicer": slicer}
        LOGGER.info("ff_nfc: PA T%d: %s from %s (slicer %s)", head, value, source, slicer)
        if self._said.get(head) != (value, source):
            self._said[head] = (value, source)
            note = "" if value == slicer else "; slicer %s" % slicer
            gcmd.respond_info("PA T%d: %s from %s%s" % (head, value, source, note))
        if value == slicer:
            return self._set_pa(gcmd)
        params = dict(params, ADVANCE=repr(value))
        line = "SET_PRESSURE_ADVANCE " + " ".join("%s=%s" % kv for kv in params.items())
        return self._set_pa(self.core.gcode.create_gcode_command("SET_PRESSURE_ADVANCE", line, params))

    # Status ---------------------------------------------------------------

    def status_line(self):
        if not self.enabled:
            return None
        parts = ["Pressure advance: %s (%s)" % (self.field, self.name)]
        parts.append("record " + ("on" if self.record_enabled else "off"))
        parts.append("apply on load " + ("on" if self.apply_on_load else "off"))
        parts.append("override " + ("on" if self.override else "off"))
        parts.append("auto calibrate " + self.auto_calibrate)
        line = ", ".join(parts)
        for head in sorted(self.used):
            used = self.used[head]
            line += "\n  T%d: %s from %s" % (head, used["value"], used["source"])
        last = self.last
        if last is not None:
            line += "\n  Last: T%d %s, %s%s" % (last["head"], last["value"], last["state"],
                                                ": " + last["message"] if last["message"] else "")
        return line

    def get_status(self):
        last = self.last
        return {
            "key": self.key,
            "name": self.name,
            "field": self.field,
            "record": self.record_enabled,
            "apply_on_load": self.apply_on_load,
            "override": self.override,
            "auto_calibrate": self.auto_calibrate,
            # head -> {"value", "source", "slicer"} of its last SET_PRESSURE_ADVANCE
            "used": {str(h): dict(u) for h, u in self.used.items()},
            "last": dict(last) if last is not None else None,
        }
