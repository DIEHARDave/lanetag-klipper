"""Auto pressure advance results, kept per filament in Spoolman.

Printers with their own pressure advance calibration (the Creator 5's Auto
PA, the Snapmaker U1's flow calibration) measure each head before a print
and keep the value to themselves. The platform wraps the command that
carries the result (platforms/zmod.py: SET_PA_ADVANCE, platforms/
snapmaker_u1.py: FLOW_CALIBRATE) and hands each measured head to
PressureAdvance.record(). That writes the value into the Spoolman field
pa_<key>_<nozzle> (pa_u1_04, pa_c5_06_hf) of the head's spool's filament,
the field LaneTag OrcaSync reads to put the value into the slicer's
filament preset. Then the printer's own calibration can stay off. Values
are kept per nozzle (pa_nozzle, else what the head's extruder reports, else
0.4) and never used for another nozzle.

The key names the printer, not the slicer's printer preset: the printer
reports it (printer.lanetag_klipper.pressure_advance.key), so OrcaSync links each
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
filament has no value for its nozzle yet (or whose spool is unknown), "always" every
used head, "off" (default) leaves it to the printer. The decision comes from
the same cache as pa_override, so a spool looked up for the first time is
measured once.

pa_override: every SET_PRESSURE_ADVANCE the slicer sends is checked against
the spool really feeding that head, whatever preset the slicer's slot had:

  1. the printer's own calibration measured the head in this print: that
     value (Auto PA, flow calibration);
  2. the spool's filament has pa_<key>_<nozzle> in Spoolman (measured earlier, or a
     preset value LaneTag OrcaSync pushed): that value;
  3. else the slicer's value runs unchanged.

The console says which one each head got, once per change. Values come
from a cache filled in the background when a head's spool changes and when
a print starts: a G-code command cannot wait for Spoolman. A head whose
spool changes while the print is paused (a filament swap) gets the new
spool's value straight away, as no SET_PRESSURE_ADVANCE may follow before
it prints again.

print_setup (default True): the printer applies the "; lanetag_*" print
options a file carries (LaneTag OrcaSync's export window: tool map, bed
leveling, timelapse, auto PA). False ignores them: prints start as the
printer's own software chose.

NFC_PA_SETUP turns pa_override, pa_record, pa_auto_calibrate and
print_setup on or off while Klipper runs (LaneTag OrcaSync's "Set up this
printer" sends it). The choice wins over the config file until
NFC_PA_SETUP RESET=1. A printer with [save_variables] (Zmod, the T1) keeps
it there as lanetag_pa_override, lanetag_pa_record, lanetag_pa_auto and
lanetag_print_setup, so SAVE_VARIABLE changes it too (a value of None:
back to the config file); others keep it in lanetag_pa_settings.json next
to printer.cfg (the U1). It also creates the printer's Spoolman fields.

pa_store (auto, spoolman or moonraker): where values live. "auto" uses
Spoolman when Moonraker has it, else Moonraker's own database (pa_store.py,
namespace lanetag_pa). There a value belongs to the OrcaSlicer filament
preset each head prints with, read from the print file's config block (the
tool map from the platform, else tool n = head n; a one-head printer only
when the file has one preset), and is kept per nozzle like in Spoolman.
Recording, pa_override and pa_auto_calibrate "missing" work the same way on
it; pa_apply_on_load needs Spoolman (a spool, not a print, names the
filament). NFC_PA_SETUP STORE= changes it (LaneTag OrcaSync's migrate does)."""

import json
import logging
import os
import re
import socket
import threading
import time

from .pa_store import MoonrakerPaStore, entry_value
from .print_options import file_filament_presets
from .spoolman import SpoolmanError, merged_extra, spool_title

LOGGER = logging.getLogger("lanetag_klipper")

FIELD_PREFIX = "pa_"
# Spoolman extra field keys: ^[a-z0-9_]+$, at most 64 characters with the prefix.
KEY_RE = re.compile(r"^[a-z0-9_]{1,40}$")
FIELD_ORDER = 200
# Values outside this are not pressure advance (the C5 sends 99 for a head it did not measure).
MIN_VALUE, MAX_VALUE = 0., 2.
OPTIONS = ("pa_record", "pa_apply_on_load", "pa_override", "pa_auto_calibrate", "pa_key", "pa_name",
           "pa_nozzle", "print_setup", "pa_store")
AUTO_CALIBRATE = ("off", "missing", "always")
STORES = ("auto", "spoolman", "moonraker")
PRESET_PREFIX = "preset:"
SPOOLMAN_METHOD = "spoolman_set_active_spool"   # Moonraker registers it when it has [spoolman]   # cache keys of Moonraker DB entries (Spoolman's are spool ids)
WATCH_INTERVAL = 2.
SWAP_PARAM = "LANETAG_SWAP"     # marks the SET_PRESSURE_ADVANCE line a swap sends itself
DEFAULT_NOZZLE = 0.4
HIGH_FLOW_WORDS = ("hf", "high_flow", "highflow", "high-flow")
# NFC_PA_SETUP's choices win over the config file: in save_variables where the printer
# has it, else in this file next to printer.cfg.
SETTINGS_FILE = "lanetag_pa_settings.json"
SETUP_OPTIONS = ("pa_override", "pa_record", "pa_auto_calibrate", "print_setup", "pa_store")
BOOL_OPTIONS = ("pa_override", "pa_record", "print_setup")
VARIABLES = {"pa_override": "lanetag_pa_override", "pa_record": "lanetag_pa_record",
             "pa_auto_calibrate": "lanetag_pa_auto", "print_setup": "lanetag_print_setup",
             "pa_store": "lanetag_pa_store"}
VARIABLES_INTERVAL = 5.
NOZZLE_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*(?:mm)?\s*([a-z_-]*)\s*$")


def parse_nozzle(text):
    """'0.6', '0.6 hf', '0.4 standard' -> (0.6, True/False); None for ''. Raises ValueError."""
    text = (text or "").strip().lower()
    if not text:
        return None
    match = NOZZLE_RE.match(text)
    if not match or not 0.05 < float(match.group(1)) < 3:
        raise ValueError(text)
    kind = match.group(2)
    if kind and kind not in HIGH_FLOW_WORDS and kind != "standard":
        raise ValueError(text)
    return float(match.group(1)), kind in HIGH_FLOW_WORDS


def nozzle_suffix(diameter, high_flow=False):
    """(0.4, False) -> '04', (0.25, False) -> '025', (0.6, True) -> '06_hf': the field's nozzle part."""
    text = ("%g" % round(float(diameter), 2)).replace(".", "")
    return text + ("_hf" if high_flow else "")


def nozzle_label(diameter, high_flow=False):
    return "%g" % round(float(diameter), 2) + (" HF" if high_flow else "")


def nozzle_label_key(suffix):
    """'04' -> '0.4', '025' -> '0.25', '06_hf' -> '0.6 HF' (a DB entry's nozzle key); else as is."""
    digits, _, kind = str(suffix).partition("_")
    if not digits.isdigit() or kind not in ("", "hf"):
        return str(suffix)
    return nozzle_label(float(digits[0] + "." + digits[1:]) if len(digits) > 1 else float(digits),
                        kind == "hf")


def valid_key(key):
    return bool(KEY_RE.match(key or ""))


def valid_value(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and MIN_VALUE < value < MAX_VALUE


def hostname_key():
    key = re.sub(r"[^a-z0-9]+", "_", socket.gethostname().lower()).strip("_")[:40].rstrip("_")
    return key or "printer"


def settings_path(printer):
    """lanetag_pa_settings.json in printer.cfg's folder, or None (no config file known)."""
    start_args = getattr(printer, "get_start_args", None)
    try:
        config_file = (start_args() if start_args else {}).get("config_file")
    except Exception:
        config_file = None
    return os.path.join(os.path.dirname(os.path.abspath(config_file)), SETTINGS_FILE) \
        if config_file else None


def valid_settings(raw):
    """The usable NFC_PA_SETUP choices in raw (a dict read from the settings file, or
    save_variables' values by option name: 0/1 count as False/True there)."""
    if not isinstance(raw, dict):
        return {}
    found = {}
    for name in BOOL_OPTIONS:
        value = raw.get(name)
        if isinstance(value, bool):
            found[name] = value
        elif isinstance(value, int) and value in (0, 1):
            found[name] = bool(value)
    auto = raw.get("pa_auto_calibrate")
    if isinstance(auto, str) and auto.strip().lower() in AUTO_CALIBRATE:
        found["pa_auto_calibrate"] = auto.strip().lower()
    store = raw.get("pa_store")
    if isinstance(store, str) and store.strip().lower() in STORES:
        found["pa_store"] = store.strip().lower()
    return found


def variables_settings(variables):
    """The NFC_PA_SETUP choices kept in save_variables (lanetag_pa_*)."""
    variables = variables or {}
    return valid_settings(dict((option, variables.get(name)) for option, name in VARIABLES.items()))


def load_settings(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path) as handle:
            return valid_settings(json.load(handle))
    except (OSError, ValueError) as exc:
        LOGGER.warning("lanetag_klipper: %s ignored: %s", path, exc)
        return {}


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


class _Responder(object):
    """gcmd with respond_info sent elsewhere (NFC_PA_CALIBRATE keeps its last line for screens)."""

    def __init__(self, gcmd, respond_info):
        self._gcmd = gcmd
        self.respond_info = respond_info

    def __getattr__(self, name):
        return getattr(self._gcmd, name)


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
        self.print_setup = config.getboolean("print_setup", True)
        self.store_setting = config.get("pa_store", "auto").strip().lower()
        if self.store_setting not in STORES:
            raise config.error("pa_store must be one of: %s" % ", ".join(STORES))
        self.db = MoonrakerPaStore(config.get("moonraker_url", "http://127.0.0.1:7125"))
        self.head_presets = {}      # head -> OrcaSlicer filament preset of the print (Moonraker DB)
        self._preset_file = None    # the file head_presets came from
        # NFC_PA_SETUP: the config file's values, and the saved choices that win over them
        self._config_values = {"pa_override": self.override, "pa_record": self.record_enabled,
                               "pa_auto_calibrate": self.auto_calibrate,
                               "print_setup": self.print_setup,
                               "pa_store": self.store_setting}
        self.settings_path = settings_path(core.printer)
        self.saved = load_settings(self.settings_path)
        self.saved_in = "file" if self.saved else None   # "variables" once load_saved() found them
        self._variables = None      # save_variables, when the printer has it (load_saved)
        self._variables_timer = None
        self._migrate = {}          # lanetag_pa_settings.json choices still to move into it
        self._apply_values(dict(self._config_values, **self.saved))
        self._hooked = False        # the platform's pa_hooks ran
        try:
            self._nozzle = parse_nozzle(config.get("pa_nozzle", ""))
        except ValueError:
            raise config.error("pa_nozzle is a diameter, optionally followed by hf (high flow),"
                               " e.g. 0.4 or 0.6 hf")
        self.last = None            # {"head", "value", "spool", "filament", "state", "message", "time"}
        self._lock = threading.Lock()
        # pa_override
        self._cache = {}            # spool id -> {"extra": filament extra, "title": str}
        self._fetching = set()
        self._spools = {}           # head -> spool id seen by the watcher
        self._pending = set()       # heads whose spool changed while paused, value not set yet
        self._swapped = set()       # heads whose spool changed while paused in this print
        self._slicer = {}           # head -> the slicer's last value in this print (not Auto PA's)
        self._print_state = None
        self._said = {}             # head -> (value, source) last shown on the console
        self.used = {}              # head -> {"value", "source", "slicer"}: the last line's choice
        self._set_pa = None         # the wrapped SET_PRESSURE_ADVANCE
        # NFC_PA_CALIBRATE: {"running", "message"} for screens (status "calibration")
        self.calibration = {"running": False, "message": ""}
        self._timer = None

    def _apply_values(self, values):
        self.override = bool(values["pa_override"])
        self.record_enabled = bool(values["pa_record"])
        self.auto_calibrate = values["pa_auto_calibrate"]
        self.print_setup = bool(values["print_setup"])
        self.store_setting = values.get("pa_store", "auto")

    # Where NFC_PA_SETUP's choices live ---------------------------------------

    def load_saved(self):
        """klippy:ready, before the platform's hooks: a printer with [save_variables] keeps the
        choices there (lanetag_pa_*). A lanetag_pa_settings.json from before moves into them."""
        variables = self.core.printer.lookup_object("save_variables", None)
        if variables is None or not isinstance(getattr(variables, "allVariables", None), dict):
            return
        self._variables = variables
        saved = variables_settings(variables.allVariables)
        # Moved by the first watch tick: SAVE_VARIABLE may not run in klippy:ready (upstream
        # Klipper writes the file through an executor that pauses the reactor).
        self._migrate = dict((k, v) for k, v in self.saved.items() if k not in saved)
        if not self._migrate and self.settings_path and os.path.exists(self.settings_path):
            try:
                os.remove(self.settings_path)   # all in save_variables already
            except OSError as exc:
                LOGGER.warning("lanetag_klipper: %s not removed: %s", self.settings_path, exc)
        self.saved = dict(self._migrate, **saved)
        self.saved_in = "variables" if self.saved else None
        self._apply_values(dict(self._config_values, **self.saved))
        reactor = self.core.reactor
        if self._variables_timer is None:
            self._variables_timer = reactor.register_timer(
                self._watch_variables, reactor.monotonic() + VARIABLES_INTERVAL)

    def _migrate_file(self):
        """lanetag_pa_settings.json's choices into save_variables (once, from a timer)."""
        moved, self._migrate = self._migrate, {}
        try:
            self._write_variables(moved)
            if self.settings_path and os.path.exists(self.settings_path):
                os.remove(self.settings_path)
            LOGGER.info("lanetag_klipper: %s moved into save_variables", SETTINGS_FILE)
        except Exception as exc:
            LOGGER.warning("lanetag_klipper: %s not moved into save_variables: %s", SETTINGS_FILE, exc)

    def _write_variables(self, values):
        """values by option name -> SAVE_VARIABLE lanetag_pa_* (None: unset)."""
        gcode = self.core.gcode
        for option in SETUP_OPTIONS:
            if option not in values:
                continue
            value = values[option]
            if isinstance(value, bool):
                value = int(value)
            params = {"VARIABLE": VARIABLES[option], "VALUE": repr(value)}
            line = "SAVE_VARIABLE VARIABLE=%s VALUE=%s" % (params["VARIABLE"], params["VALUE"])
            self._variables.cmd_SAVE_VARIABLE(gcode.create_gcode_command("SAVE_VARIABLE", line, params))

    def _watch_variables(self, eventtime):
        """A SAVE_VARIABLE lanetag_pa_* from anywhere (a macro, Fluidd's console) takes effect."""
        try:
            if self._migrate:
                self._migrate_file()
            saved = variables_settings(self._variables.allVariables)
            if saved != self.saved:
                self.saved = saved
                self.saved_in = "variables" if saved else None
                self._apply_values(dict(self._config_values, **saved))
                self.activate()
                LOGGER.info("lanetag_klipper: pressure advance from save_variables: %s", self.setup_summary())
        except Exception:
            LOGGER.exception("lanetag_klipper: lanetag_pa_* variables not read")
        return eventtime + VARIABLES_INTERVAL

    def _store(self, changes, reset):
        """Keep NFC_PA_SETUP's choices; returns where they went (text). Raises OSError."""
        if self._variables is not None:
            # an old file's choice not moved yet must not come back over this one
            for option in (SETUP_OPTIONS if reset else changes):
                self._migrate.pop(option, None)
            if not self._migrate and self.settings_path and os.path.exists(self.settings_path):
                os.remove(self.settings_path)
            if reset:
                self._write_variables(dict((option, None) for option in SETUP_OPTIONS
                                           if VARIABLES[option] in self._variables.allVariables))
            else:
                self._write_variables(changes)
            self.saved_in = "variables" if self.saved else None
            return "saved in save_variables"
        saved = self._write_settings()
        self.saved_in = "file" if self.saved and saved else None
        return ("saved in %s" % self.settings_path) if saved else "until Klipper restarts"

    @property
    def enabled(self):
        return self.record_enabled or self.apply_on_load or self.override or self.auto_calibrate != "off"

    @property
    def store(self):
        """Where values live now: "spoolman" or "moonraker" (pa_store auto: Spoolman when
        Moonraker has it)."""
        if self.store_setting in ("spoolman", "moonraker"):
            return self.store_setting
        if not self._spoolman_on():
            return "moonraker"
        # Moonraker registers its remote methods when it connects; none yet: not known, Spoolman
        methods = getattr(getattr(self.core, "webhooks", None), "_remote_methods", None) or {}
        return "spoolman" if not methods or SPOOLMAN_METHOD in methods else "moonraker"

    def _source(self, head):
        """(cache key, None) of head's values, or (None, why there is none): its spool's id
        (Spoolman), or PRESET_PREFIX + its print's filament preset (Moonraker DB)."""
        if self.store == "moonraker":
            preset = self.head_presets.get(head)
            if preset:
                return PRESET_PREFIX + preset, None
            return None, "no OrcaSlicer filament preset known for T%d" % head
        spool = self.core.platform.pa_head_spool(head)
        if spool:
            return spool, None
        return None, "no spool known for T%d" % head

    @staticmethod
    def describe(key, entry=None):
        """'spool 7 Sunlu PLA+' or 'preset "Sunlu PLA+ @C5"'."""
        if isinstance(key, str) and key.startswith(PRESET_PREFIX):
            return 'preset "%s"' % key[len(PRESET_PREFIX):]
        title = (entry or {}).get("title") or ""
        return ("spool %d %s" % (key, title)) if title else "spool %d" % key

    def head_value(self, head):
        """head's stored value for its nozzle (from the cache), else None."""
        key = self._source(head)[0]
        return self.value_for(self._cache.get(key), head) if key else None

    def where(self, head, key, entry):
        """Console text for a stored value's origin."""
        if self.store == "moonraker":
            return "printer DB %s (%s)" % (nozzle_label(*self.nozzle(head)), self.describe(key))
        return "Spoolman %s (%s)" % (self.field_for(head), self.describe(key, entry))

    # Print presets (Moonraker DB) --------------------------------------------

    def set_print(self, path, plate=1, tool_heads=None, guess=True):
        """A print starts from path: each head's filament preset from its config block.
        tool_heads: {slicer tool: head}. Without it, tool n prints on head n when guess is
        set and the printer has several heads; otherwise only a file whose tools all use
        one preset names it (for every head). Platforms call it from their print start
        hook; the watcher calls it otherwise."""
        self._preset_file = path
        presets = file_filament_presets(path, plate) if path else []
        heads = self._heads()
        found = {}
        named = set(p for p in presets if p)
        if tool_heads:
            pairs = [(head, presets[tool]) for tool, head in tool_heads.items() if tool < len(presets)]
        elif guess and len(heads) > 1:
            pairs = [(tool, name) for tool, name in enumerate(presets)]
        elif len(named) == 1:
            pairs = [(head, list(named)[0]) for head in heads]
        else:
            pairs = []
        taken = {}
        for head, name in pairs:
            if head in heads and name:
                taken.setdefault(head, set()).add(name)
        for head, names in taken.items():
            if len(names) == 1:     # two presets on one head: neither is the head's
                found[head] = names.pop()
        self.head_presets = found
        if self.store == "moonraker" and self.enabled:
            self.core._in_background(self._save_heads, dict(found))
            self.prefetch_db()
        return found

    def _load_heads(self):
        """Thread: the last print's preset per head from the DB, so values work between prints
        (NFC_PA_CALIBRATE) and after a restart. A print started since wins."""
        try:
            heads = self.db.heads()
        except Exception as exc:
            LOGGER.info("lanetag_klipper: pressure advance heads not read from Moonraker: %s", exc)
            return
        if not self.head_presets and self._preset_file is None:
            self.head_presets = heads
            if heads:
                self._load_db()

    def _save_heads(self, heads):
        try:
            self.db.set_heads(heads)
        except Exception as exc:
            LOGGER.info("lanetag_klipper: pressure advance heads not saved in Moonraker: %s", exc)

    def _db_cache(self, filaments):
        """Moonraker DB filaments -> cache entries shaped like Spoolman's (extra fields)."""
        for name, values in (filaments or {}).items():
            if not isinstance(values, dict):
                continue
            extra = {}
            for nozzle, entry in values.items():
                value = entry_value(entry)
                if value is not None and valid_value(value):
                    extra["%s%s_%s" % (FIELD_PREFIX, self.key, nozzle)] = json.dumps(value)
            self._cache[PRESET_PREFIX + name] = {"extra": extra, "title": name}

    def _load_db(self):
        try:
            filaments = self.db.filaments()
            # a preset whose values were removed from the DB must not keep them here
            for key in [k for k in self._cache if isinstance(k, str) and k.startswith(PRESET_PREFIX)]:
                if key[len(PRESET_PREFIX):] not in filaments:
                    self._cache[key] = {"extra": {}, "title": key[len(PRESET_PREFIX):]}
            self._db_cache(filaments)
        except Exception as exc:
            LOGGER.info("lanetag_klipper: pressure advance not read from Moonraker: %s", exc)
            # a preset with no answer counts as looked up: the slicer's value runs
            for head, name in self.head_presets.items():
                self._cache.setdefault(PRESET_PREFIX + name, {"extra": {}, "title": name})

    def prefetch_db(self):
        if "db" in self._fetching:
            return
        self._fetching.add("db")

        def run():
            try:
                self._load_db()
            finally:
                self._fetching.discard("db")

        self.core._in_background(run)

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

    def nozzle(self, head):
        """(diameter, high flow) of head's nozzle: pa_nozzle, else what the platform or
        the extruder reports (the U1: nozzle_diameter, nozzle_volume_type), else 0.4."""
        if self._nozzle is not None:
            return self._nozzle
        reported = getattr(self.core.platform, "pa_nozzle", None)
        if reported is not None:
            found = reported(head)
            if found:
                return found
        name = "extruder" if not head else "extruder%d" % head
        extruder = self.core.printer.lookup_object(name, None)
        diameter = getattr(extruder, "nozzle_diameter", None)
        if not isinstance(diameter, (int, float)) or isinstance(diameter, bool) or not diameter > 0:
            diameter = DEFAULT_NOZZLE
        kind = str(getattr(extruder, "nozzle_volume_type", "") or "").lower()
        return float(diameter), kind in HIGH_FLOW_WORDS

    def field_for(self, head):
        """The Spoolman field of head's values: pa_<key>_<nozzle>, e.g. pa_u1_04, pa_c5_06_hf."""
        return "%s%s_%s" % (FIELD_PREFIX, self.key, nozzle_suffix(*self.nozzle(head)))

    def field_name(self, head):
        return "PA: %s %s" % (self.name, nozzle_label(*self.nozzle(head)))

    @property
    def field(self):
        """Head 0's field (one-head printers; the status's "field")."""
        return self.field_for(0)

    def _heads(self):
        heads = getattr(self.core.platform, "pa_heads", None)
        try:
            return list(heads()) if heads else [0]
        except Exception:
            return [0]

    def value_for(self, entry, head):
        """head's stored value in a cache entry (None: none for that nozzle)."""
        return extra_float(entry, self.field_for(head)) if entry else None

    # Recording ------------------------------------------------------------

    def record(self, head, value, spool_id, force=False):
        """A head measured value with spool_id loaded (None: unknown). Runs
        on the reactor; Spoolman is written on a thread. force: also with
        pa_record off (NFC_PA_CALIBRATE asked for it)."""
        if not (self.record_enabled or force) or not valid_value(value):
            return
        value = round(float(value), 6)
        self._save_variables(head, value, spool_id)
        entry = {"head": head, "value": value, "spool": spool_id, "filament": None,
                 "field": self.field_for(head), "field_name": self.field_name(head),
                 "state": "pending", "message": "", "time": time.time()}
        self.last = entry
        if self.store == "moonraker":
            preset = self.head_presets.get(head)
            if not preset:
                self._finish(entry, "skipped", "no OrcaSlicer filament preset known for this head")
                return
            entry["preset"] = preset
            self.core._in_background(self._write_db, entry)
            return
        if not spool_id:
            self._finish(entry, "skipped", "no spool known for this head")
            return
        if self.core.spoolman is None or not self.core.use_spoolman:
            self._finish(entry, "skipped", "Spoolman is off ([lanetag_klipper] spoolman)")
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
            LOGGER.info("lanetag_klipper: pa_t%d not saved: %s", head, exc)

    def _write(self, entry):
        """Thread: the head's pa_<key>_<nozzle> on the spool's filament."""
        try:
            spool = self.core.spoolman.get_spool(entry["spool"])
            filament = spool.get("filament") or {}
            if "id" not in filament:
                raise SpoolmanError("spool %s has no filament" % entry["spool"])
            entry["filament"] = filament["id"]
            self.ensure_field(entry["field"], entry["field_name"])
            self.core.spoolman.request("PATCH", "/v1/filament/%d" % filament["id"], body={
                "extra": merged_extra(filament, **{entry["field"]: json.dumps(entry["value"])})})
        except SpoolmanError as exc:
            self._finish(entry, "failed", str(exc))
            return
        # the filament as just read, with the new value
        self._cache[entry["spool"]] = {
            "extra": dict(filament.get("extra") or {}, **{entry["field"]: json.dumps(entry["value"])}),
            "title": spool_title(spool)}
        self._changed(entry["spool"])
        self._finish(entry, "saved", "%s = %s on filament %s (spool %s)"
                     % (entry["field"], entry["value"], entry["filament"], entry["spool"]))

    def _write_db(self, entry):
        """Thread: the head's value for its nozzle on its preset, in Moonraker's database."""
        nozzle = nozzle_suffix(*self.nozzle(entry["head"]))
        try:
            filaments = self.db.set_value(entry["preset"], nozzle, entry["value"],
                                          entry.get("db_source") or "measured")
        except Exception as exc:
            self._finish(entry, "failed", "Moonraker database: %s" % exc)
            return
        self._db_cache({entry["preset"]: filaments.get(entry["preset"])})
        self._finish(entry, "saved", '%s = %s for preset "%s" in the printer DB'
                     % (nozzle_label(*self.nozzle(entry["head"])), entry["value"], entry["preset"]))

    def ensure_field(self, field, name):
        spoolman = self.core.spoolman
        fields = spoolman.request("GET", "/v1/field/filament") or []
        if not any(f.get("key") == field for f in fields):
            spoolman.request("POST", "/v1/field/filament/" + field, body={
                "name": name, "field_type": "float", "order": FIELD_ORDER})

    # A value from a screen (lanetag_klipper/pressure_advance) ---------------------

    def nozzle_mismatch(self, head, nozzle_mm=None, high_flow=None):
        """Why a value found on nozzle_mm (high_flow) is not head's, or None when it fits.
        Unset means unknown and fits, as lane-status-spec's pressure_advance_nozzle_mm."""
        diameter, head_hf = self.nozzle(head)
        found_hf = head_hf if high_flow is None else bool(high_flow)
        if (nozzle_mm is not None and round(float(nozzle_mm), 2) != round(diameter, 2)) \
                or found_hf != head_hf:
            found = nozzle_label(diameter if nozzle_mm is None else nozzle_mm, found_hf)
            return "the value was found on a %s nozzle, T%d has %s" % (
                found, head, nozzle_label(diameter, head_hf))
        return None

    def plan_save(self, head, value, spool_id=None, local_id=None, source=None):
        """On the reactor: the entry a screen's value for head goes in, before save()
        writes it on a thread. Raises ValueError when there is nowhere to keep it.

        local_id (a local spool, registry.py): its record's filament gets
        pressure_advance, pressure_advance_nozzle_mm and pressure_advance_nozzle_high_flow
        (lane-status-spec SPEC 6.1).
        Otherwise where measured values go: the Spoolman field pa_<key>_<nozzle> of
        spool_id's filament (else the head's spool's), or the head's print preset in
        the printer DB. A local spool's value also goes to the printer DB when the
        head has a preset, as that is what pa_override reads without Spoolman."""
        if head not in self._heads():
            raise ValueError("this printer has no T%d" % head)
        if not valid_value(value):
            # 0 (pressure advance off) is never stored: a stored 0 reads as no value
            raise ValueError("k must be above 0 and below %g" % MAX_VALUE)
        entry = {"head": head, "value": round(float(value), 6), "spool": None, "filament": None,
                 "field": self.field_for(head), "field_name": self.field_name(head),
                 "source": source or "user", "db_source": "measured" if source == "calibration" else
                 (source or "user"), "state": "pending", "message": "", "time": time.time()}
        if local_id is not None:
            entry["local"] = str(local_id)
            preset = self.head_presets.get(head) if self.store == "moonraker" else None
            if preset:
                entry["preset"] = preset
            return entry
        if self.store == "moonraker":
            preset = self.head_presets.get(head)
            if not preset:
                raise ValueError("no OrcaSlicer filament preset known for T%d (pressure advance is"
                                 " kept per preset without Spoolman)" % head)
            entry["preset"] = preset
            return entry
        if self.core.spoolman is None or not self.core.use_spoolman:
            raise ValueError("Spoolman is off ([lanetag_klipper] spoolman)")
        entry["spool"] = spool_id or self.core.platform.pa_head_spool(head)
        if not entry["spool"]:
            raise ValueError("no spool known for T%d" % head)
        return entry

    def save(self, entry):
        """Thread: write plan_save's entry; returns it with state saved or failed."""
        self.last = entry
        if "local" in entry:
            diameter, high_flow = self.nozzle(entry["head"])
            try:
                self.core.registry.update(entry["local"], filament_patch={
                    "pressure_advance": round(entry["value"], 4),
                    "pressure_advance_nozzle_mm": round(diameter, 2),
                    "pressure_advance_nozzle_high_flow": high_flow})
            except Exception as exc:
                self._finish(entry, "failed", "local spool %s: %s" % (entry["local"], exc))
                return entry
            done = "pressure_advance = %s on local spool %s" % (round(entry["value"], 4), entry["local"])
            if entry.get("preset"):
                self._write_db(entry)
                if entry["state"] == "failed":
                    return entry
                done += "; " + entry["message"]
            self._finish(entry, "saved", done)
        elif entry.get("preset"):
            self._write_db(entry)
        else:
            self._write(entry)
        return entry

    # lane_data (lane-status-spec REFERENCE section 7) ------------------------------

    def lane_fields(self, spool_id, head):
        """The pressure advance keys of a lane record whose spool_id feeds head: the
        spool's stored value for head's nozzle, the K pa_override gives it. None while
        LaneTag for Klipper does not set pressure advance (the keys stay as they are);
        every key null while the spool has no stored value: the slicer's K a print then
        runs with is not the spool's. Spoolman only: a
        printer DB value belongs to a print's preset, not to a lane's spool."""
        if head is None or head not in self._heads() or not self.owns_pressure_advance() \
                or self.store != "spoolman":
            return None
        cleared = dict((key, None) for key in ("pressure_advance", "pressure_advance_source",
                                               "pressure_advance_nozzle_mm",
                                               "pressure_advance_nozzle_high_flow"))
        if not spool_id or isinstance(spool_id, str):
            return cleared
        value = self.value_for(self._cache.get(spool_id), head)
        if value is None:
            return cleared
        diameter, high_flow = self.nozzle(head)
        return {"pressure_advance": round(value, 4), "pressure_advance_source": "spoolman",
                "pressure_advance_nozzle_mm": round(diameter, 2),
                "pressure_advance_nozzle_high_flow": high_flow}

    def known(self, spool_id):
        """spool_id's values are in the cache (looked up)."""
        return spool_id in self._cache

    def _changed(self, spool_id):
        """Thread: spool_id's cached values changed; lane records holding it follow."""
        publish = getattr(self.core, "publish_lane_pa", None)
        if publish is not None and spool_id and not isinstance(spool_id, str):
            self.core._post(publish, spool_id)

    def _finish(self, entry, state, message):
        with self._lock:
            entry["state"], entry["message"] = state, message
        log = LOGGER.warning if state == "failed" else LOGGER.info
        log("lanetag_klipper: pressure advance T%d %s: %s", entry["head"], state, message)

    # Applying -------------------------------------------------------------

    def lookup(self, spool_id, done, head=0):
        """Thread: done(value or None) on the reactor with spool_id's filament's
        stored value for head's nozzle."""
        if not self.apply_on_load or not spool_id or self.core.spoolman is None \
                or not self.core.use_spoolman or self.store != "spoolman":
            return

        def run():
            spool = self.core.spoolman.get_spool(spool_id)
            self.core._post(done, extra_float(spool.get("filament") or {}, self.field_for(head)))

        self.core._in_background(run)

    # Auto calibration ---------------------------------------------------------

    def calibration_plan(self, heads, mode=None):
        """({head: why it is measured}, {head: why it is not}) for the used heads, by mode
        ("missing" or "always"; default pa_auto_calibrate). A spool not in the cache yet is
        measured (and looked up)."""
        measure, skip = {}, {}
        mode = mode or self.auto_calibrate
        for head in heads:
            key, why = self._source(head)
            entry = self._cache.get(key) if key else None
            if mode == "always":
                measure[head] = "auto PA: always"
            elif not key:
                measure[head] = why.replace(" for T%d" % head, " for this head")
            elif entry is None:
                self.prefetch(key)
                measure[head] = "%s not looked up yet" % self.describe(key)
            elif self.value_for(entry, head) is None:
                measure[head] = "%s has no %s" % (self.describe(key, entry), self._value_name(head))
            else:
                skip[head] = "%s has %s = %s" % (self.describe(key, entry), self._value_name(head),
                                                 self.value_for(entry, head))
        return measure, skip

    def _value_name(self, head):
        """What a stored value is called: its Spoolman field, or its nozzle in the printer DB."""
        if self.store == "moonraker":
            return "nozzle %s value" % nozzle_label(*self.nozzle(head))
        return self.field_for(head)

    # On-demand calibration (NFC_PA_CALIBRATE) ---------------------------------

    def can_calibrate(self):
        """The platform measures a head while idle (U1: FLOW_CALIBRATE, Creator 5: _T_TEST_PA)."""
        return getattr(self.core.platform, "pa_calibrate_head", None) is not None

    def refresh(self, spool_ids, timeout=8.):
        """Read spool_ids' filament values from Spoolman now, into the cache (an older entry may
        miss a value written or moved since). Waits on the reactor, at most timeout seconds."""
        if self.store == "moonraker":
            done = []

            def load():
                try:
                    self._load_db()
                finally:
                    done.append(True)
            self.core._in_background(load)
            reactor = self.core.reactor
            end = reactor.monotonic() + timeout
            while not done and reactor.monotonic() < end:
                reactor.pause(reactor.monotonic() + .1)
            return
        left = set(s for s in spool_ids if s and not isinstance(s, str))
        if not left or not self._spoolman_on():
            return

        def run(spool_id):
            try:
                spool = self.core.spoolman.get_spool(spool_id)
                self._cache[spool_id] = {
                    "extra": dict((spool.get("filament") or {}).get("extra") or {}),
                    "title": spool_title(spool)}
                self._changed(spool_id)
            finally:
                left.discard(spool_id)

        for spool_id in list(left):
            self.core._in_background(run, spool_id)
        reactor = self.core.reactor
        end = reactor.monotonic() + timeout
        while left and reactor.monotonic() < end:
            reactor.pause(reactor.monotonic() + .1)

    def refresh_heads(self, heads, timeout=8.):
        """refresh() for the values of heads (their spools, or the printer DB)."""
        self.refresh([self._source(head)[0] for head in heads], timeout)

    def calibrate_heads(self, text):
        """HEAD=ALL, 2 or 0,2 -> the heads; ValueError for any other."""
        heads = self._heads()
        text = str(text or "ALL").strip().upper()
        if text == "ALL":
            return heads
        try:
            chosen = sorted(set(int(part) for part in text.split(",") if part.strip()))
        except ValueError:
            raise ValueError("HEAD is ALL or head numbers from 0, e.g. HEAD=1 or HEAD=0,2")
        if not chosen or any(head not in heads for head in chosen):
            raise ValueError("HEAD must be ALL or among %s" % ", ".join(map(str, heads)))
        return chosen

    def cmd_NFC_PA_CALIBRATE(self, gcmd):
        if not self.can_calibrate():
            raise gcmd.error("NFC: PA calibration needs a printer that measures pressure"
                             " advance itself (Snapmaker U1, Creator 5)")
        if not self.enabled:
            raise gcmd.error("NFC: pressure advance options are off: turn one on with"
                             " NFC_PA_SETUP or a pa_ option in [lanetag_klipper]")
        platform = self.core.platform
        state = self._print_state_now(self.core.reactor.monotonic())
        if state in ("printing", "paused"):
            raise gcmd.error("NFC: PA calibration runs between prints (the printer is %s)" % state)
        try:
            heads = self.calibrate_heads(gcmd.get("HEAD", "ALL"))
        except ValueError as exc:
            raise gcmd.error("NFC: %s" % exc)
        missing = gcmd.get_int("MISSING", 1, minval=0, maxval=1)
        moonraker = self.store == "moonraker"
        if self.calibration["running"]:
            raise gcmd.error("NFC: a PA calibration is already running")
        script = "NFC_PA_CALIBRATE HEAD=%s MISSING=%d" % (",".join(map(str, heads)), missing)
        if gcmd.get_int("BACKGROUND", 0, minval=0, maxval=1):
            # For screens: the G-code call returns now; the run follows as its own command
            # (status "calibration" shows how far it is).
            self.calibration = {"running": True, "message": "PA calibration starts"}

            def start(eventtime):
                self.calibration["running"] = False
                try:
                    self.core.gcode.run_script(script)
                except Exception as exc:
                    self.calibration["message"] = "PA calibration failed: %s" % exc
            self.core.reactor.register_callback(start)
            gcmd.respond_info("PA calibration starts: %s" % script)
            return
        respond = gcmd.respond_info

        def say(msg):
            self.calibration["message"] = msg
            respond(msg)
        gcmd = _Responder(gcmd, say)
        self.calibration = {"running": True, "message": "PA calibration: reading %s"
                            % ("the printer DB" if moonraker else "Spoolman")}
        sources = dict((head, self._source(head)) for head in heads)
        self.refresh([key for key, _ in sources.values()])
        tried, saved = [], []
        try:
            for head in heads:
                key, why = sources[head]
                if not key:
                    gcmd.respond_info("PA T%d: skipped, %s" % (
                        head, why + " (print once to set it)" if moonraker
                        else "no Spoolman spool on this head"))
                    continue
                entry = self._cache.get(key)
                if moonraker:
                    label = self.describe(key)
                else:
                    title = (entry or {}).get("title") or ""
                    label = "spool %d" % key
                    if title and title.lower() != label:
                        label += " " + title
                stored = self.value_for(entry, head)
                if missing and stored is not None:
                    gcmd.respond_info("PA T%d: skipped, %s has %s = %s" % (head, label, self._value_name(head), stored))
                    continue
                gcmd.respond_info("PA T%d: measuring %s" % (head, label))
                tried.append(head)
                try:
                    value = platform.pa_calibrate_head(gcmd, head)
                except Exception as exc:  # the head failed (runout, no filament info): next head
                    if self.core.printer.is_shutdown():
                        raise
                    gcmd.respond_info("PA T%d: failed: %s" % (head, exc))
                    continue
                if not valid_value(value):
                    gcmd.respond_info("PA T%d: no value measured" % head)
                    continue
                self.record(head, value, platform.pa_head_spool(head), force=True)
                saved.append(head)
                gcmd.respond_info("PA T%d: %s, saving %s on %s" % (
                    head, round(float(value), 6),
                    "nozzle %s in the printer DB" % nozzle_label(*self.nozzle(head)) if moonraker
                    else self.field_for(head), label))
        finally:
            self.calibration["running"] = False
            done = getattr(platform, "pa_calibrate_done", None)
            if tried and done is not None and not self.core.printer.is_shutdown():
                done(tried)
        gcmd.respond_info("PA calibration: %d of %d head(s) measured" % (len(saved), len(heads)))

    # Override -------------------------------------------------------------

    def owns_pressure_advance(self):
        """pa_override is on and SET_PRESSURE_ADVANCE goes through LaneTag for Klipper."""
        return bool(self.enabled and self.override and self._set_pa is not None)

    def start_override(self):
        """klippy:ready: wrap SET_PRESSURE_ADVANCE (pa_override) and watch the heads'
        spools (pa_override, pa_auto_calibrate: both read the cache it fills)."""
        platform = self.core.platform
        if getattr(platform, "pa_head_spool", None) is None:
            return
        gcode = self.core.gcode
        if self.override and self._set_pa is None:
            if "SET_PRESSURE_ADVANCE" not in gcode.ready_gcode_handlers:
                LOGGER.warning("lanetag_klipper: no SET_PRESSURE_ADVANCE command; pa_override is off")
                self.override = False
            else:
                self._set_pa = gcode.register_command("SET_PRESSURE_ADVANCE", None)
                gcode.register_command("SET_PRESSURE_ADVANCE", self.cmd_SET_PRESSURE_ADVANCE,
                                       desc="Set pressure advance; LaneTag for Klipper uses the loaded"
                                            " spool's value (pa_override)")
        if self._timer is None and (self.override or self.auto_calibrate != "off"):
            reactor = self.core.reactor
            self._timer = reactor.register_timer(self._watch, reactor.monotonic() + WATCH_INTERVAL)

    def activate(self):
        """klippy:ready, and after NFC_PA_SETUP: install what the options now on need. Wrappers
        stay installed once there and pass commands on unchanged when their option is off."""
        core = self.core
        platform = core.platform
        if self.store == "moonraker" and self.enabled and not self.head_presets:
            core._in_background(self._load_heads)
        pa_hooks = getattr(platform, "pa_hooks", None)
        if self.enabled and pa_hooks is not None and not self._hooked:
            self._hooked = True
            pa_hooks(self)
        gcode = core.gcode
        # Registered on every printer, so the PA_CALIBRATE macro always resolves; it says
        # why where it can't run.
        if "NFC_PA_CALIBRATE" not in gcode.ready_gcode_handlers:
            gcode.register_command(
                "NFC_PA_CALIBRATE", self.cmd_NFC_PA_CALIBRATE,
                desc="Measure pressure advance now and save it in Spoolman: NFC_PA_CALIBRATE"
                     " HEAD=ALL|<n>[,<n>] MISSING=1 (only spools with no value) or 0")
        self.start_override()
        pa_activate = getattr(platform, "pa_activate", None)
        if pa_activate is not None:
            pa_activate(self)
        # pa_override may have changed: the lane records LaneTag for Klipper wrote follow
        publish = getattr(core, "publish_lane_pa", None)
        if publish is not None:
            publish()

    # Setup (NFC_PA_SETUP) -------------------------------------------------

    def setup_available(self):
        """The platform knows each head's spool, so the options do something here."""
        return getattr(self.core.platform, "pa_head_spool", None) is not None

    def measures(self):
        """The printer measures pressure advance itself (Creator 5, Snapmaker U1)."""
        measures = getattr(self.core.platform, "pa_measures", None)
        try:
            return bool(measures and measures())
        except Exception:
            return False

    def _write_settings(self):
        path = self.settings_path
        if not path:
            return False
        if not self.saved:
            if os.path.exists(path):
                os.remove(path)
            return True
        tmp = path + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(self.saved, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return True

    def ensure_fields(self):
        """Thread: create this printer's Spoolman fields; returns the ones created."""
        created = []
        known = set(f.get("key") for f in self.core.spoolman.request("GET", "/v1/field/filament") or [])
        for head in self._heads():
            field = self.field_for(head)
            if field in known:
                continue
            self.core.spoolman.request("POST", "/v1/field/filament/" + field, body={
                "name": self.field_name(head), "field_type": "float", "order": FIELD_ORDER})
            known.add(field)
            created.append(field)
        return created

    def has_print_setup(self):
        """The platform applies a file's "; lanetag_*" print options (Zmod, Snapmaker U1)."""
        return getattr(self.core.platform, "print_hooks", None) is not None

    def setup_summary(self):
        text = "override %s" % ("on" if self.override else "off")
        if self.measures():
            text += ", record %s, auto calibrate %s" % ("on" if self.record_enabled else "off",
                                                        self.auto_calibrate)
        if self.has_print_setup():
            text += ", print setup %s" % ("on" if self.print_setup else "off")
        if self.store_setting != "auto" or self.store == "moonraker":
            text += ", values in %s" % ("the printer DB" if self.store == "moonraker" else "Spoolman")
        return text

    def cmd_NFC_PA_DB(self, gcmd):
        """NFC_PA_DB lists the pressure advance values in the printer's Moonraker database
        (namespace lanetag_pa). NFC_PA_DB WIPE=1 deletes them all, for a fresh start or before
        removing LaneTag for Klipper; SETTINGS=1 also forgets NFC_PA_SETUP's choices (as
        NFC_PA_SETUP RESET=1)."""
        wipe = gcmd.get_int("WIPE", 0, minval=0, maxval=1) == 1
        settings = gcmd.get_int("SETTINGS", 0, minval=0, maxval=1) == 1
        if settings and not wipe:
            raise gcmd.error("NFC: SETTINGS=1 goes with WIPE=1")
        if not wipe:
            filaments = self.core._wait_background(self.db.filaments)
            if not filaments:
                gcmd.respond_info("Printer DB (lanetag_pa): no pressure advance values")
                return
            lines = []
            for name in sorted(filaments, key=lambda n: n.lower()):
                values = filaments[name] if isinstance(filaments[name], dict) else {}
                parts = []
                for nozzle in sorted(values):
                    value = entry_value(values[nozzle])
                    if value is not None:
                        source = values[nozzle].get("source") if isinstance(values[nozzle], dict) else None
                        parts.append("%s %s%s" % (nozzle_label_key(nozzle), value,
                                                  " (%s)" % source if source else ""))
                lines.append('"%s": %s' % (name, ", ".join(parts) or "no value"))
            gcmd.respond_info("Printer DB (lanetag_pa): %d filament preset(s)\n%s\n"
                              "NFC_PA_DB WIPE=1 deletes them all" % (len(filaments), "\n".join(lines)))
            return
        keys = self.core._wait_background(self.db.wipe)
        for key in [k for k in self._cache if isinstance(k, str) and k.startswith(PRESET_PREFIX)]:
            del self._cache[key]
        self.head_presets = {}
        gcmd.respond_info("Printer DB (lanetag_pa): wiped (%s)" % (", ".join(keys) or "it was empty"))
        if settings:
            if "NFC_PA_SETUP" in self.core.gcode.ready_gcode_handlers:
                self.core.gcode.run_script_from_command("NFC_PA_SETUP RESET=1")
            else:
                gcmd.respond_info("NFC: no NFC_PA_SETUP choices on this printer")

    def cmd_NFC_PA_SETUP(self, gcmd):
        """NFC_PA_SETUP [OVERRIDE=0|1] [RECORD=0|1] [AUTO=off|missing|always] [PRINT_SETUP=0|1]
        [STORE=auto|spoolman|moonraker] [FIELDS=1|0] [RESET=1]"""
        changes = {}
        reset = gcmd.get_int("RESET", 0, minval=0, maxval=1) == 1
        if reset:
            values = dict(self._config_values)
        else:
            override = gcmd.get_int("OVERRIDE", None, minval=0, maxval=1)
            record = gcmd.get_int("RECORD", None, minval=0, maxval=1)
            print_setup = gcmd.get_int("PRINT_SETUP", None, minval=0, maxval=1)
            auto = gcmd.get("AUTO", None)
            if auto is not None:
                auto = auto.strip().lower()
                if auto not in AUTO_CALIBRATE:
                    raise gcmd.error("NFC: AUTO must be one of: %s" % ", ".join(AUTO_CALIBRATE))
            store = gcmd.get("STORE", None)
            if store is not None:
                store = store.strip().lower()
                if store not in STORES:
                    raise gcmd.error("NFC: STORE must be one of: %s" % ", ".join(STORES))
            if (record or auto not in (None, "off")) and not self.measures():
                raise gcmd.error("NFC: this printer measures no pressure advance itself, so RECORD"
                                 " and AUTO do nothing here (Creator 5 and Snapmaker U1 only)")
            if print_setup is not None and not self.has_print_setup():
                raise gcmd.error("NFC: this printer applies no print options from files, so"
                                 " PRINT_SETUP does nothing here (Zmod and Snapmaker U1 only)")
            if override is not None:
                changes["pa_override"] = bool(override)
            if record is not None:
                changes["pa_record"] = bool(record)
            if auto is not None:
                changes["pa_auto_calibrate"] = auto
            if print_setup is not None:
                changes["print_setup"] = bool(print_setup)
            if store is not None:
                changes["pa_store"] = store
            values = dict(self._config_values, **dict(self.saved, **changes))
        if changes or reset:
            before = self.saved
            self.saved = {} if reset else dict(self.saved, **changes)
            try:
                where = self._store(changes, reset)
            except Exception as exc:
                self.saved = before
                raise gcmd.error("NFC: could not save the choice (%s): %s"
                                 % (self.settings_path if self._variables is None
                                    else "save_variables", exc))
            self._apply_values(values)
            self.activate()
            if reset:
                where = "back to the config file's values"
            gcmd.respond_info("NFC: pressure advance %s (%s)" % (self.setup_summary(), where))
        else:
            gcmd.respond_info("NFC: pressure advance %s%s" % (
                self.setup_summary(), " (set by NFC_PA_SETUP)" if self.saved else ""))
        if gcmd.get_int("FIELDS", 1, minval=0, maxval=1) and (self.override or self.record_enabled) \
                and self.store == "spoolman" and self.core.spoolman is not None and self.core.use_spoolman:
            created = self.core._wait_background(self.ensure_fields)
            fields = sorted(set(self.field_for(h) for h in self._heads()))
            gcmd.respond_info("NFC: Spoolman field%s %s %s" % (
                "s" if len(fields) > 1 else "", ", ".join(fields),
                "created" if created else "ready"))

    def stop(self):
        if self._timer is not None:
            self.core.reactor.unregister_timer(self._timer)
            self._timer = None
        if self._variables_timer is not None:
            self.core.reactor.unregister_timer(self._variables_timer)
            self._variables_timer = None

    def _spoolman_on(self):
        return self.core.spoolman is not None and self.core.use_spoolman

    def prefetch(self, spool_id):
        """Look spool_id's value up in the background (cache); a preset key reads the printer DB."""
        if isinstance(spool_id, str):
            self.prefetch_db()
            return
        if not spool_id or spool_id in self._fetching or not self._spoolman_on():
            return
        self._fetching.add(spool_id)

        def run():
            try:
                spool = self.core.spoolman.get_spool(spool_id)
                self._cache[spool_id] = {
                    "extra": dict((spool.get("filament") or {}).get("extra") or {}),
                    "title": spool_title(spool)}
                self._changed(spool_id)
            finally:
                self._fetching.discard(spool_id)

        self.core._in_background(run)

    def _print_file(self):
        sdcard = self.core.printer.lookup_object("virtual_sdcard", None)
        file_path = getattr(sdcard, "file_path", None)
        try:
            return file_path() if callable(file_path) else None
        except Exception:
            return None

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
            if self.store == "moonraker":
                path = self._print_file()
                done = self._preset_file
                if path and (not done or os.path.realpath(path) != os.path.realpath(done)):
                    # no platform hook named the presets
                    self.set_print(path, guess=getattr(platform, "pa_guess_tools", True))
                self.prefetch_db()
            for spool_id in set(self._spools.values()):
                self.prefetch(spool_id)
            self._said = {}
            self._swapped.clear()
            self._slicer = {}
        self._print_state = state
        try:
            heads = platform.pa_heads()
        except Exception:
            heads = []
        for head in heads:
            spool = self._source(head)[0]
            if spool != self._spools.get(head):
                known = head in self._spools
                self._spools[head] = spool
                self.prefetch(spool)
                if known and state == "paused" and self.override:
                    self._pending.add(head)
                    self._swapped.add(head)
        if state in ("paused", "printing"):
            # Resumed before the lookup finished: still apply it, mid-print.
            for head in list(self._pending):
                self._apply_now(head)
        else:
            self._pending.clear()
        return eventtime + WATCH_INTERVAL

    def _apply_now(self, head):
        """After a swap in a pause: give head its new spool's value, else the slicer's."""
        spool, why = self._source(head)
        entry = self._cache.get(spool) if spool else None
        if spool and entry is None:
            return              # still looking it up: the next watch tries again
        self._pending.discard(head)
        value = self.value_for(entry, head)
        gcode = self.core.gcode
        if value is not None:
            source = self.where(head, spool, entry)
        elif head in self._slicer:
            value = self._slicer[head]
            source = "slicer value (%s)" % (
                "%s has no %s" % (self.describe(spool, entry), self._value_name(head)) if spool
                else why)
        else:
            gcode.respond_info("PA T%d: swapped spool has no %s and the slicer sent no value yet;"
                               " keeping the current value" % (head, self.field_for(head)))
            return
        name = self._extruder_name(head)
        if name is None:
            # Creator 5: another head is picked; the line at its next pick gets this spool's value.
            LOGGER.info("lanetag_klipper: PA T%d after the swap waits for the head to be picked", head)
            return
        self.used[head] = {"value": value, "source": source + ", after the swap",
                           "slicer": self._slicer.get(head)}
        self._said[head] = (value, source)
        try:
            gcode.respond_info("PA T%d: %s from %s, after the swap" % (head, value, source))
            gcode.run_script("SET_PRESSURE_ADVANCE EXTRUDER=%s ADVANCE=%s %s=1"
                             % (name, repr(value), SWAP_PARAM))
        except Exception as exc:
            LOGGER.warning("lanetag_klipper: pressure advance for T%d after the swap: %s", head, exc)

    def choose(self, head, slicer):
        """(value, source text) for head when the slicer asks for slicer."""
        # Auto PA measured the spool loaded at the start: not the one swapped in since.
        auto = None if head in self._swapped else self.core.platform.pa_auto_value(head)
        if auto is not None:
            return auto, "Auto PA (measured this print)"
        spool, why = self._source(head)
        if not spool:
            return slicer, "slicer value (%s)" % why
        entry = self._cache.get(spool)
        if entry is None:
            self.prefetch(spool)
            return slicer, "slicer value (%s not looked up yet)" % self.describe(spool)
        value, field = self.value_for(entry, head), self._value_name(head)
        if value is None:
            if head in self._swapped and self.core.platform.pa_auto_value(head) is not None:
                return slicer, ("file value, Auto PA's for the spool before the swap"
                                " (%s has no %s)" % (self.describe(spool, entry), field))
            return slicer, "slicer value (%s has no %s)" % (self.describe(spool, entry), field)
        return value, self.where(head, spool, entry)

    def _active_head(self):
        """The head the platform says is printing now (Creator 5), else None."""
        active = getattr(self.core.platform, "pa_active_head", None)
        try:
            return active() if active is not None else None
        except Exception:
            return None

    def _extruder_name(self, head):
        """The Klipper extruder that sets head's pressure advance now (None: not now)."""
        name = getattr(self.core.platform, "pa_extruder_name", None)
        if name is not None:
            return name(head)
        return "extruder" if head == 0 else "extruder%d" % head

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
        if SWAP_PARAM in params:            # _apply_now's own line: already chosen
            params = dict(params)
            del params[SWAP_PARAM]
            line = "SET_PRESSURE_ADVANCE " + " ".join("%s=%s" % kv for kv in params.items())
            return self._set_pa(self.core.gcode.create_gcode_command("SET_PRESSURE_ADVANCE", line, params))
        if not self.override:            # turned off with NFC_PA_SETUP: as sent
            return self._set_pa(gcmd)
        testing = getattr(self.core.platform, "pa_testing", None)
        if testing is not None and testing():
            return self._set_pa(gcmd)       # the printer's own Auto PA test sweep: as sent
        try:
            slicer = float(params["ADVANCE"])
        except (KeyError, ValueError):
            return self._set_pa(gcmd)       # smooth time only, or a bad value: as sent
        name = params.get("EXTRUDER")
        head = None
        if not name:
            # The Creator 5's toolhead keeps [extruder] for every head: Zmod knows the picked one.
            head = self._active_head()
            if head is None:
                toolhead = self.core.printer.lookup_object("toolhead", None)
                try:
                    name = toolhead.get_extruder().get_name()
                except Exception:
                    name = "extruder"
        if head is None:
            find = getattr(self.core.platform, "pa_extruder_head", None)
            head = find(name) if find is not None else None
        if head is None:
            head = self._extruder_head(name)
        if head is None:
            return self._set_pa(gcmd)
        self._pending.discard(head)
        if self.core.platform.pa_auto_value(head) is None:
            self._slicer[head] = slicer     # with Auto PA on, the firmware rewrote the line
        value, source = self.choose(head, slicer)
        self.used[head] = {"value": value, "source": source, "slicer": slicer}
        LOGGER.info("lanetag_klipper: PA T%d: %s from %s (slicer %s)", head, value, source, slicer)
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
        fields = []
        for head in self._heads():
            if self.field_for(head) not in fields:
                fields.append(self.field_for(head))
        if self.store == "moonraker":
            parts = ["Pressure advance: printer DB %s per OrcaSlicer preset (%s)" % (
                ", ".join(sorted(set(nozzle_label(*self.nozzle(h)) for h in self._heads()))), self.name)]
        else:
            parts = ["Pressure advance: %s (%s)" % (", ".join(fields), self.name)]
        parts.append("record " + ("on" if self.record_enabled else "off"))
        parts.append("apply on load " + ("on" if self.apply_on_load else "off"))
        parts.append("override " + ("on" if self.override else "off"))
        parts.append("auto calibrate " + self.auto_calibrate)
        if self.has_print_setup():
            parts.append("print setup " + ("on" if self.print_setup else "off"))
        line = ", ".join(parts)
        if self.saved:
            line += " (NFC_PA_SETUP: %s)" % (
                "save_variables" if self.saved_in == "variables" else self.settings_path or "not saved")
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
            # head -> its field and nozzle ("0.4", "0.6 HF"): values are kept per nozzle
            "fields": {str(h): self.field_for(h) for h in self._heads()},
            "nozzles": {str(h): nozzle_label(*self.nozzle(h)) for h in self._heads()},
            "record": self.record_enabled,
            "apply_on_load": self.apply_on_load,
            "override": self.override,
            "auto_calibrate": self.auto_calibrate,
            # NFC_PA_CALIBRATE: available here, and how far a run is
            "calibrate": self.enabled and self.can_calibrate(),
            "calibration": dict(self.calibration),
            # NFC_PA_SETUP: available here, the printer measures PA itself, choices it saved
            "setup": self.setup_available(),
            "measures": self.measures(),
            "saved": dict(self.saved),
            "saved_in": self.saved_in,      # "variables" (save_variables), "file" or None
            # the printer applies "; lanetag_*" print options (LaneTag OrcaSync's export window):
            # print_setup = it can and it is on; print_setup_enabled = the switch alone
            "print_setup": bool(getattr(self.core.platform, "print_setup", False)) and self.print_setup,
            "print_setup_enabled": self.print_setup,
            # head -> {"value", "source", "slicer"} of its last SET_PRESSURE_ADVANCE
            "used": {str(h): dict(u) for h, u in self.used.items()},
            # where values live: "spoolman" or "moonraker" (namespace lanetag_pa), the setting
            # (auto/spoolman/moonraker) and, for the DB, each head's preset in the last print
            "store": self.store,
            "store_setting": self.store_setting,
            "namespace": "lanetag_pa",
            "nozzle_keys": {str(h): nozzle_suffix(*self.nozzle(h)) for h in self._heads()},
            "presets": {str(h): p for h, p in self.head_presets.items()},
            "last": dict(last) if last is not None else None,
        }
