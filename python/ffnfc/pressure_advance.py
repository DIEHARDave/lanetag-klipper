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
the next print with it (only where the platform can set it: the U1)."""

import json
import logging
import re
import socket
import threading
import time

from .spoolman import SpoolmanError

LOGGER = logging.getLogger("ff_nfc")

FIELD_PREFIX = "pa_"
# Spoolman extra field keys: ^[a-z0-9_]+$, at most 64 characters with the prefix.
KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
FIELD_ORDER = 200
# Values outside this are not pressure advance (the C5 sends 99 for a head it did not measure).
MIN_VALUE, MAX_VALUE = 0., 2.
OPTIONS = ("pa_record", "pa_apply_on_load", "pa_key", "pa_name")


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
        self._key = config.get("pa_key", "").strip().lower()
        if self._key and not valid_key(self._key):
            raise config.error("pa_key may only hold a-z, 0-9 and _ (at most 40)")
        self._name = config.get("pa_name", "").strip()
        self.last = None            # {"head", "value", "spool", "filament", "state", "message", "time"}
        self._lock = threading.Lock()

    @property
    def enabled(self):
        return self.record_enabled or self.apply_on_load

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

    # Status ---------------------------------------------------------------

    def status_line(self):
        if not self.enabled:
            return None
        parts = ["Pressure advance: %s (%s)" % (self.field, self.name)]
        parts.append("record " + ("on" if self.record_enabled else "off"))
        parts.append("apply on load " + ("on" if self.apply_on_load else "off"))
        line = ", ".join(parts)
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
            "last": dict(last) if last is not None else None,
        }
