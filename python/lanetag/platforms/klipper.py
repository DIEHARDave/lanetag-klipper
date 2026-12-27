"""Any Klipper printer with Moonraker (Sovol, Voron, RatRig, ...): one
toolhead, several toolheads (a toolchanger or IDEX printer), or AFC lanes
when the AFC-Klipper-Add-On runs.

One toolhead: a scanned spool is the spool on the printer, so there is no
slot prompt. The tag's Spoolman spool becomes Moonraker's active spool
(Spoolman tracks its usage), the tag's UID is linked to the spool in
Spoolman, and lane_data slot 1 gets its material and color for slicers and
screens that read it. A tag with no Spoolman spool clears the active spool
(option clear_active_spool), so usage isn't booked on the spool that was
loaded before.

With AFC, the slots are AFC's lanes in AFC's order: a scan asks which lane
(or goes to the lane the filament is inserted into), and a Spoolman spool
goes to that lane with SET_SPOOL_ID. AFC then keeps the lane's spool, makes
it the active spool when the lane loads and writes lane_data. A tag without
a spool sets the lane's material and color (SET_MATERIAL, SET_COLOR).

Several toolheads (Klipper objects extruder, extruder1, extruder2..., or a
[toolchanger] whose tools share an extruder; no AFC): each head holds its own
filament, so a scan
asks which head, and slot n is head T(n-1). The head's spool is kept in
save_variables (lanetag_slot<n>_spool, which OrcaSync reads too) and its
material and color go into lane_data lane n-1. Moonraker has one active
spool: it follows the active head (head_active_spool, on by default), set
on each extruder change, so Spoolman books usage on the spool printing.

The Sovol M1D is the second kind: tool T0 has [extruder], tools T1-T6 all
print with [flexible_extruder], so the toolchanger says which of the six is
active. Its filament sensors (fil_t1..fil_t6 at the feeder, nozzle_filament_0
for T0) tell which heads have filament, so a scan can also wait for the
filament to be inserted, and each head's nozzle size comes from the size set
on the printer's screen. A scanned filament goes onto that screen too
(option sovol_screen, sovol_screen.py).

Pressure advance (pa_override, pa_auto_calibrate off): with one toolhead
there is one head, T0. Its spool is AFC's loaded lane's spool with AFC, else Moonraker's
active spool, which is read every ACTIVE_SPOOL_POLL seconds (it may be set
in Mainsail, Fluidd or a screen, not only by a scan). Nothing measures pressure
advance here; values come from Spoolman (OrcaSync or by hand). Several
toolheads: each head's own spool (save_variables).

USB readers: the reader search never probes a Klipper MCU (USB ID
1d50:614e) or a port named by an [mcu] serial: option, and only probes the
USB serial chips readers use (readers/detect.py)."""

import configparser
import glob
import json
import logging
import os
import re
import threading
import urllib.request

from .. import rename, sovol_screen
from ..lane_data import LaneData
from ..names import NAME
from ..spoolman import is_bound
from ..tag import normalize_color

# Crowsnest/ustreamer behind Mainsail's or Fluidd's nginx.
QR_URL = "http://127.0.0.1/webcam/?action=snapshot"
QR_WIDTH = 1024
# Seconds after SET_SPOOL_ID before the AFC lane is checked for the spool
# (AFC fetches it from Spoolman after the command returns).
AFC_CHECK_DELAY = 5.0
# The [lanetag_klipper] options only this platform reads.
OPTIONS = ("filament_sensor", "clear_active_spool", "head_active_spool", "sovol_screen")
# Several toolheads: the extruder numbers looked for (extruder1 .. extruder15).
MAX_HEADS = 16
# save_variables key of a head's spool (slot n = head T(n-1)); zmod.py and OrcaSync use the same.
SPOOL_VARIABLE = "lanetag_slot%d_spool"
# Sovol M1D: the sensor that sees a head's filament.
M1D_SENSOR = "filament_switch_sensor fil_t%d"
M1D_SENSOR_T0 = "filament_switch_sensor nozzle_filament_0"
# Seconds between checks of the active extruder (besides Klipper's
# extruder:activate_extruder event, which a tool change macro may not send).
HEAD_POLL = 2.0
# lane_data read back at the start (Moonraker may start after Klipper): tries, seconds between them
HEADS_READ_TRIES = 20
HEADS_READ_RETRY = 3.0
# Tries (one per HEAD_POLL) to set a head's active spool while Moonraker isn't ready for it.
ACTIVE_SPOOL_TRIES = 15
# Seconds between reads of Moonraker's active spool (pressure advance).
ACTIVE_SPOOL_POLL = 5.0
ACTIVE_SPOOL_TIMEOUT = 5.0

LOGGER = logging.getLogger(__name__)


def migrate_files(plugin_dir, entry, extras_dirs, config_dir, old, cfg_old=None,
                  cfg_new=None, cfg_source=None, user_old=None, user_new=None):
    """Moves an install made by klipper/install.sh (or flsun/, snapmaker_u1/)
    from the old names: the module link in each extras folder
    (<entry>/lanetag_klipper.py in place of <old>.py), the config link
    cfg_old -> cfg_new (to cfg_source in the clone), [include cfg_old] and
    [old] in the config folder's .cfg files, and user files named
    user_old* -> user_new*. The new links come first: a failure there
    leaves the config alone. Returns rename.result."""
    changed = []
    module = os.path.join(plugin_dir, entry, NAME + ".py")
    extras_dirs = [d for d in dict.fromkeys(os.path.realpath(d) for d in extras_dirs if d)
                   if os.path.isdir(d)]
    for extras in extras_dirs:
        if rename.link(module, os.path.join(extras, NAME + ".py")):
            changed.append(os.path.join(extras, NAME + ".py"))
        klipper = os.path.dirname(os.path.dirname(extras))
        if os.path.isdir(os.path.join(klipper, ".git", "info")):
            # Keeps Moonraker from calling Klipper's checkout dirty.
            rename.add_line(os.path.join(klipper, ".git", "info", "exclude"),
                            "klippy/extras/%s.py" % NAME)
    old_link = os.path.join(config_dir, cfg_old) if cfg_old else None
    if old_link and os.path.islink(old_link) and cfg_source:
        if rename.link(os.path.join(plugin_dir, cfg_source), os.path.join(config_dir, cfg_new),
                       (plugin_dir,)):
            changed.append(cfg_new)

    def change(text):
        count = 0
        if cfg_old:
            text, n = rename.replace_include(text, cfg_old, cfg_new)
            count += n
        text, n = rename.rename_sections(text, old)
        return text, count + n
    for path in sorted(glob.glob(os.path.join(config_dir, "*.cfg"))):
        if not os.path.islink(path) and rename.rewrite_file(path, change):
            changed.append(path)
    if user_old:
        for path in sorted(glob.glob(os.path.join(config_dir, user_old + "*.cfg"))):
            if os.path.islink(path):
                continue
            target = os.path.join(config_dir, user_new + os.path.basename(path)[len(user_old):])
            if not os.path.exists(target):
                os.rename(path, target)
                changed.append(target)
    if old_link and rename.unlink_into(old_link, (plugin_dir,)):
        changed.append(old_link)
    for extras in extras_dirs:
        if rename.unlink_into(os.path.join(extras, old + ".py"), (plugin_dir,)):
            changed.append(os.path.join(extras, old + ".py"))
    return rename.result(changed)


def read_active_spool(moonraker_url):
    """Moonraker's active Spoolman spool ID, or None (none set)."""
    url = moonraker_url.rstrip("/") + "/server/spoolman/spool_id"
    with urllib.request.urlopen(url, timeout=ACTIVE_SPOOL_TIMEOUT) as response:
        spool = (json.load(response).get("result") or {}).get("spool_id")
    try:
        spool = int(spool or 0)
    except (TypeError, ValueError):
        return None
    return spool if spool > 0 else None


def afc_material(material):
    """MATERIAL= for AFC's SET_MATERIAL: one word (PLA SILK -> PLA-SILK)."""
    text = re.sub(r"[^A-Za-z0-9+_.-]+", "-", str(material or "").strip()).strip("-")
    return text[:32] or None


class KlipperPlatform(object):
    name = "klipper"
    lane_data_class = LaneData
    qr_url = QR_URL
    qr_width = QR_WIDTH

    def __init__(self, core, config):
        self.core = core
        self.printer = core.printer
        self.sensor_name = config.get("filament_sensor", "filament_sensor")
        self.clear_active_spool = config.getboolean("clear_active_spool", True)
        self.head_active_spool = config.getboolean("head_active_spool", True)
        self.sovol_screen = config.getboolean("sovol_screen", True)
        self.heads = []              # several toolheads: their extruder numbers
        self._tools = {}             # a toolchanger whose tools share an extruder: head -> extruder name
        self._head_sensors = {}      # head -> its filament sensor (only when every head has one)
        self._head_sizes = (None, {})  # (user_config.ini's mtime, head -> nozzle size)
        self._heads_state = {}       # head -> {"material", "color"}: scanned, or lane_data's at the start
        self._spool_tries = 0        # failed tries to set the active head's spool
        self._last_head = None       # the head Moonraker's active spool was set for
        self._head_timer = None
        self.sensor = None
        self.current = {"material": "", "color": ""}
        self._checks = []            # (lane name, spool ID, label) given to AFC
        self._check_timer = None
        self._active_spool = None    # Moonraker's active spool, as last read
        self._spool_timer = None
        self._spool_reading = False

    def connect(self):
        pass

    def disconnect(self):
        if self._check_timer is not None:
            self.core.reactor.unregister_timer(self._check_timer)
            self._check_timer = None
        self._checks = []
        if self._spool_timer is not None:
            self.core.reactor.unregister_timer(self._spool_timer)
            self._spool_timer = None
        if self._head_timer is not None:
            self.core.reactor.unregister_timer(self._head_timer)
            self._head_timer = None

    def ready(self):
        self.sensor = self.printer.lookup_object(
            "filament_switch_sensor %s" % self.sensor_name, None)
        heads = [0] if self.printer.lookup_object("extruder", None) is not None else []
        heads += [n for n in range(1, MAX_HEADS)
                  if self.printer.lookup_object("extruder%d" % n, None) is not None]
        self._tools = self._shared_tools(len(heads))
        if self._tools:
            heads = sorted(self._tools)
            self._head_sensors = self._find_head_sensors(heads)
        self.heads = heads if len(heads) > 1 else []
        if self.multi_head() and self.core.lane_data is not None:
            thread = threading.Thread(target=self._read_heads, name="lanetag_klipper heads")
            thread.daemon = True
            thread.start()
        if self.multi_head() and self.head_active_spool:
            self.printer.register_event_handler("extruder:activate_extruder",
                                                self._extruder_changed)
            reactor = self.core.reactor
            self._head_timer = reactor.register_timer(self._poll_head, reactor.monotonic())

    # --- several toolheads -------------------------------------------------

    def switches_active_spool(self):
        """lane-status-spec section 6.3: this module switches Moonraker's active spool at every
        head change (several heads, head_active_spool on) once Moonraker offers the method. A
        single toolhead only sets it for a scan, which is the user's own edit, not a switch."""
        return self.multi_head() and self.head_active_spool and self.core._active_spool_method()

    def multi_head(self):
        """Several toolheads and no AFC: a slot per head."""
        return len(self.heads) > 1 and self.afc() is None

    def _read_heads(self):
        """Thread: what the heads held before the restart, from lane_data."""
        for _ in range(HEADS_READ_TRIES):
            try:
                entries = self.core.lane_data.entries()
            except Exception as exc:
                LOGGER.debug("lanetag_klipper: lane_data not read yet: %s", exc)
                if self.core._stop.wait(HEADS_READ_RETRY):
                    return
                continue
            self.core.reactor.register_async_callback(
                lambda eventtime: self._restore_heads(entries))
            return
        LOGGER.info("lanetag_klipper: could not read lane_data; the heads' materials show after a scan")

    def _restore_heads(self, entries):
        """The heads' material and color from lane_data's entries. An entry about another spool than
        the head's (another program wrote it) is left out, and a scan since the start wins."""
        for entry in entries.values():
            try:
                head = int(entry["lane"])
                spool = int(entry.get("spool_id") or 0) or None
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if head not in self.heads or head in self._heads_state or not entry.get("material") \
                    or spool != self.head_spool(head):
                continue
            self._heads_state[head] = {"material": str(entry["material"]),
                                       "color": normalize_color(entry.get("color")) or ""}

    def _shared_tools(self, extruders):
        """{tool number: its extruder's name} of a [toolchanger] with more tools than the printer
        has extruder<n> objects (the Sovol M1D: T1-T6 share flexible_extruder), else {}."""
        changer = self.printer.lookup_object("toolchanger", None)
        tools = {}
        try:
            now = self.core.reactor.monotonic()
            status = changer.get_status(now)
            for number, name in zip(status["tool_numbers"], status["tool_names"]):
                tool = self.printer.lookup_object(name).get_status(now)
                if 0 <= number < MAX_HEADS and tool.get("extruder"):
                    tools[number] = str(tool["extruder"])
        except Exception:
            return {}
        return tools if len(tools) > max(extruders, 1) else {}

    def _find_head_sensors(self, heads):
        sensors = {}
        for head in heads:
            sensor = self.printer.lookup_object(M1D_SENSOR % head if head else M1D_SENSOR_T0, None)
            if sensor is None:
                return {}
            sensors[head] = sensor
        return sensors

    def _head_loaded(self, head):
        """True/False from the head's filament sensor, None without one."""
        sensor = self._head_sensors.get(head)
        if sensor is None:
            return None
        try:
            return bool(sensor.get_status(self.core.reactor.monotonic()).get("filament_detected"))
        except Exception:
            return None

    def _shared_extruder_head(self, name):
        """The head printing with extruder name on a toolchanger whose tools share extruders: the only
        tool with it, else the toolchanger's tool. None while a change is under way (the extruder is
        active before the tool is)."""
        heads = [head for head, extruder in self._tools.items() if extruder == name]
        if len(heads) == 1:
            return heads[0]
        try:
            number = self.printer.lookup_object("toolchanger").get_status(
                self.core.reactor.monotonic()).get("tool_number")
        except Exception:
            return None
        return number if number in heads else None

    def active_head(self):
        """The head printing now (the toolhead's extruder), or None."""
        toolhead = self.printer.lookup_object("toolhead", None)
        try:
            name = toolhead.get_status(self.core.reactor.monotonic()).get("extruder", "")
        except Exception:
            return None
        if self._tools:
            return self._shared_extruder_head(name)
        if name == "extruder":
            return 0
        try:
            return int(str(name).replace("extruder", ""))
        except ValueError:
            return None

    def head_spool(self, head):
        """The spool LaneTag for Klipper put in head (save_variables), or None."""
        save_variables = self.printer.lookup_object("save_variables", None)
        variables = getattr(save_variables, "allVariables", None) or {}
        try:
            spool = int(variables.get(SPOOL_VARIABLE % (head + 1)) or 0)
        except (TypeError, ValueError):
            spool = 0
        return spool if spool > 0 else None

    def _extruder_changed(self):
        self._follow_head(force=False)

    def _poll_head(self, eventtime):
        self._follow_head(force=False)
        return eventtime + HEAD_POLL

    def _follow_head(self, force):
        """Moonraker's active spool = the active head's spool (none when the head has none known)."""
        head = self.active_head()
        if head is None or (head == self._last_head and not force):
            return
        spool = self.head_spool(head)
        if self.core._set_active_spool(spool) is False and self._spool_tries < ACTIVE_SPOOL_TRIES:
            self._spool_tries += 1      # the next poll tries again
            return
        self._spool_tries = 0
        self._last_head = head
        self._active_spool = spool

    def _head_slots(self):
        current = self.active_head()
        slots = {}
        for head in self.heads:
            state = self._heads_state.get(head) or {}
            loaded = self._head_loaded(head)
            if loaded is None:
                loaded = bool(state.get("material") or self.head_spool(head))
            slots[head + 1] = {"material": state.get("material", ""), "color": state.get("color", ""),
                               "loaded": loaded}
        return {"toolchanger": True, "current": current + 1 if current is not None else 0,
                "valid_types": [], "palette": [], "presence": bool(self._head_sensors), "slots": slots}

    def _head_assign(self, scan, slot_number, label, respond, run_gcode):
        core = self.core
        head = slot_number - 1
        spool = scan.spool
        material = scan.material() or ""
        color = normalize_color(scan.color()) or ""
        self._heads_state[head] = {"material": material, "color": color}
        core._write_lane_data(slot_number, core._lane_info(scan, material or None, color or None))
        if self.printer.lookup_object("save_variables", None) is not None:
            run_gcode("SAVE_VARIABLE VARIABLE=%s VALUE=%d"
                      % (SPOOL_VARIABLE % slot_number, spool["id"] if spool is not None else 0))
        self._show_on_screen(scan, head, label)
        active = self.active_head() == head
        if spool is not None:
            if active and self.head_active_spool:
                core._set_active_spool(spool["id"])
                self._active_spool = spool["id"]
            if core.bind_card_uid and scan.uid and core.spoolman is not None \
                    and not is_bound(spool, scan.uid):
                core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s now has %s (Spoolman spool %d%s)"
                    % (label, scan.title(), spool["id"],
                       ", now the active spool" if active and self.head_active_spool else ""))
            return
        text = " ".join(p for p in (material, "#" + color if color else "") if p) or scan.title()
        if active and self.head_active_spool and self.clear_active_spool:
            core._set_active_spool(None)
            self._active_spool = None
        respond("NFC: %s now has %s (not in Spoolman)" % (label, text))

    def _show_on_screen(self, scan, head, label):
        """The Sovol M1D: head's filament on the printer's own screen (sovol_screen), from a thread."""
        if not self.sovol_screen or not self._is_m1d() \
                or self.printer.lookup_object("user_config", None) is None:
            return
        details = (scan.spool or {}).get("filament") or {}
        tag = scan.filament
        vendor = (details.get("vendor") or {}).get("name") if scan.spool is not None \
            else getattr(tag, "brand", None)
        material = scan.material()
        if material and "Silk" in (getattr(tag, "modifiers", None) or ()):
            material += " Silk"
        request = sovol_screen.head_request(
            head, material, normalize_color(scan.color()), vendor,
            getattr(tag, "nozzle_min", None), getattr(tag, "nozzle_max", None), scan.nozzle_temp())
        if request is None:
            return

        def save():
            try:
                sovol_screen.save(request)
            except Exception as exc:
                LOGGER.warning("lanetag_klipper: Sovol's screen: %s", exc)
                self.core._post(self.core.gcode.respond_info,
                                "NFC: Sovol's screen doesn't show %s's new filament: %s" % (label, exc))
        thread = threading.Thread(target=save, name="lanetag_klipper sovol screen")
        thread.daemon = True
        thread.start()

    # --- pressure advance --------------------------------------------------

    def pa_activate(self, recorder):
        """klippy:ready and NFC_PA_SETUP: read Moonraker's active spool while pa_override is on."""
        if recorder.override and self._spool_timer is None:
            reactor = self.core.reactor
            self._spool_timer = reactor.register_timer(self._poll_active_spool,
                                                       reactor.monotonic())

    def pa_heads(self):
        return list(self.heads) if self.multi_head() else [0]

    def pa_auto_value(self, head):
        return None             # nothing measures pressure advance here

    def _is_m1d(self):
        return bool(self._tools) and self.printer.lookup_object("nozzle_changer", None) is not None

    def pa_default_key(self):
        """The Sovol M1D's; None: the host name (every Sovol's is SPI-XI)."""
        return "m1d" if self._is_m1d() else None

    def pa_default_name(self):
        return "Sovol M1D" if self._is_m1d() else None

    def pa_active_head(self):
        """The head a SET_PRESSURE_ADVANCE without EXTRUDER= is for; None: go by the extruder's name."""
        return self.active_head() if self._tools and self.multi_head() else None

    def pa_extruder_head(self, name):
        """The head SET_PRESSURE_ADVANCE EXTRUDER=name is for, where names don't say (None: they do)."""
        return self._shared_extruder_head(name) if self._tools and self.multi_head() else None

    def pa_extruder_name(self, head):
        """The extruder that sets head's pressure advance; None while another head uses it."""
        if not self._tools:
            return "extruder" if head == 0 else "extruder%d" % head
        name = self._tools.get(head)
        return name if name and self._shared_extruder_head(name) == head else None

    def pa_nozzle(self, head):
        """(diameter, high flow) of a toolchanger's head: the Sovol M1D's screen setting, else its
        extruder's nozzle_diameter. None: the caller looks at extruder<n>."""
        if head not in self._tools:
            return None
        size = self._screen_sizes().get(head)
        if size is None:
            extruder = self.printer.lookup_object(self._tools[head], None)
            size = getattr(extruder, "nozzle_diameter", None)
        if not isinstance(size, (int, float)) or isinstance(size, bool) or not size > 0:
            return None
        return float(size), False

    def _screen_sizes(self):
        """{head: nozzle size} from the M1D's user_config.ini ([printer_head_<n>] size), read again when
        the screen changes it."""
        path = getattr(self.printer.lookup_object("user_config", None), "filepath", None)
        if not path:
            return {}
        try:
            changed = os.stat(path).st_mtime
            if changed != self._head_sizes[0]:
                parser = configparser.RawConfigParser(strict=False)
                parser.read(path, encoding="utf-8-sig")
                sizes = {}
                for head in self._tools:
                    try:
                        sizes[head] = float(parser.get("printer_head_%d" % head, "size"))
                    except (configparser.Error, ValueError):
                        pass
                self._head_sizes = (changed, sizes)
        except (OSError, UnicodeError, configparser.Error):
            return {}
        return self._head_sizes[1]

    def pa_head_spool(self, head):
        """T0's spool: AFC's loaded lane's spool, else Moonraker's active spool. Several toolheads:
        the head's spool."""
        if self.multi_head():
            return self.head_spool(head) if head in self.heads else None
        if head:
            return None
        afc = self.afc()
        if afc is not None:
            lane = None
            try:
                lane = self.afc_lane_named(afc.function.get_current_lane())
            except Exception:
                pass
            try:
                spool = int(getattr(lane, "spool_id", None) or 0)
            except (TypeError, ValueError):
                spool = 0
            return spool if spool > 0 else None
        return self._active_spool

    def _poll_active_spool(self, eventtime):
        if not self._spool_reading:
            self._spool_reading = True
            url = self.core.moonraker_url

            def run():
                try:
                    spool = read_active_spool(url)
                except Exception as exc:
                    LOGGER.debug("lanetag_klipper: active spool: %s", exc)
                    self.core._post(self._active_spool_read, False, None)
                else:
                    self.core._post(self._active_spool_read, True, spool)
            thread = threading.Thread(target=run, name="lanetag_klipper active spool")
            thread.daemon = True
            thread.start()
        return eventtime + ACTIVE_SPOOL_POLL

    def _active_spool_read(self, ok, spool):
        self._spool_reading = False
        if ok:
            self._active_spool = spool

    # --- AFC ---------------------------------------------------------------

    def afc(self):
        return self.printer.lookup_object("AFC", None)

    def afc_lanes(self):
        """AFC's lanes in AFC's order, or [] without AFC."""
        lanes = getattr(self.afc(), "lanes", None)
        return list(lanes.values()) if isinstance(lanes, dict) else []

    def afc_lane_named(self, name):
        for lane in self.afc_lanes():
            if lane.name == name:
                return lane
        return None

    def afc_lane(self, slot_number):
        lanes = self.afc_lanes()
        return lanes[slot_number - 1] if 0 < slot_number <= len(lanes) else None

    def lane_slot(self, lane):
        """The slot of an AFC lane name (NFC_ASSIGN LANE=), or None."""
        for n, found in enumerate(self.afc_lanes(), 1):
            if getattr(found, "name", None) == lane:
                return n
        return None

    def _afc_slots(self, lanes):
        current = None
        function = getattr(self.afc(), "function", None)
        try:
            current = function.get_current_lane() if function is not None else None
        except Exception:
            current = None
        info = {"toolchanger": False, "current": 0, "valid_types": [], "palette": [],
                "presence": True, "slots": {}}
        for n, lane in enumerate(lanes, 1):
            if lane.name == current:
                info["current"] = n
            info["slots"][n] = {
                "material": str(getattr(lane, "material", "") or ""),
                "color": str(getattr(lane, "color", "") or "").replace("#", "").upper()[:6],
                # A spool is in the lane (AFC's prep sensor).
                "loaded": bool(getattr(lane, "prep_state", False)),
            }
        return info

    def _check_later(self, lane_name, spool_id, label):
        """AFC fetches a spool from Spoolman after SET_SPOOL_ID returns and
        may refuse it then; say so if the lane does not have it
        AFC_CHECK_DELAY seconds later."""
        reactor = self.core.reactor
        self._checks.append((lane_name, spool_id, label))
        if self._check_timer is None:
            self._check_timer = reactor.register_timer(self._check_spools)
        reactor.update_timer(self._check_timer, reactor.monotonic() + AFC_CHECK_DELAY)

    def _check_spools(self, eventtime):
        checks, self._checks = self._checks, []
        lanes = dict((l.name, l) for l in self.afc_lanes())
        for lane_name, spool_id, label in checks:
            lane = lanes.get(lane_name)
            if lane is not None and getattr(lane, "spool_id", None) != spool_id:
                self.core.gcode.respond_info(
                    "NFC: AFC did not take Spoolman spool %d for %s; klippy.log has"
                    " AFC's reason" % (spool_id, label))
        return self.core.reactor.NEVER

    def _afc_assign(self, scan, lane, label, respond, run_gcode):
        core = self.core
        spool = scan.spool
        if spool is not None:
            weight = spool.get("remaining_weight", 1)
            if (not getattr(self.afc(), "disable_weight_check", False)
                    and (weight is None or weight <= 0)):
                # AFC refuses it and clears the lane: leave the lane alone.
                respond("NFC: Spoolman spool %d (%s) has no filament left, which AFC refuses;"
                        " %s is left as it was. Set the spool's remaining weight in Spoolman"
                        " and scan it again." % (spool["id"], scan.title(), label))
                return
            for other in self.afc_lanes():
                if other is not lane and getattr(other, "spool_id", None) == spool["id"]:
                    # AFC refuses a spool that is still on another lane: it
                    # was moved, so that lane loses it.
                    run_gcode("SET_SPOOL_ID LANE=%s SPOOL_ID=" % other.name)
                    respond("NFC: spool %d left %s" % (spool["id"], other.name))
            run_gcode("SET_SPOOL_ID LANE=%s SPOOL_ID=%d" % (lane.name, spool["id"]))
            self._check_later(lane.name, spool["id"], label)
            if core.bind_card_uid and scan.uid and core.spoolman is not None \
                    and not is_bound(spool, scan.uid):
                core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s is now %s (Spoolman spool %d)" % (label, scan.title(), spool["id"]))
            return
        if getattr(lane, "spool_id", None) is not None:
            # A tag without a Spoolman spool: the lane's old spool goes.
            run_gcode("SET_SPOOL_ID LANE=%s SPOOL_ID=" % lane.name)
        material = afc_material(scan.material())
        color = normalize_color(scan.color())
        if material:
            run_gcode("SET_MATERIAL LANE=%s MATERIAL=%s" % (lane.name, material))
        if color:
            run_gcode("SET_COLOR LANE=%s COLOR=%s" % (lane.name, color))
        what = " ".join(p for p in (material, "#" + color if color else "") if p) or scan.title()
        respond("NFC: %s is now %s (not in Spoolman)" % (label, what))

    # --- one toolhead ------------------------------------------------------

    def _loaded(self):
        helper = getattr(self.sensor, "runout_helper", None)
        return bool(getattr(helper, "filament_present", False))

    def slots(self):
        lanes = self.afc_lanes()
        if lanes:
            return self._afc_slots(lanes)
        if self.multi_head():
            return self._head_slots()
        return {"toolchanger": False, "current": 1, "valid_types": [], "palette": [],
                "presence": False,
                "slots": {1: {"material": self.current["material"],
                              "color": self.current["color"],
                              "loaded": self._loaded()}}}

    def slot_label(self, slots, n):
        lane = self.afc_lane(n)
        if lane is not None:
            return "Lane %s" % lane.name
        if self.multi_head():
            return "Head T%d" % (n - 1)
        return "The toolhead"

    def slot_word(self, slots):
        return "AFC lane" if self.afc_lanes() else "toolhead"  # one or several

    def lane_name(self, slots, n):
        """AFC's lane name; without AFC the lane_data key LaneTag for Klipper writes."""
        lane = self.afc_lane(n)
        return lane.name if lane is not None else "lane%d" % n

    def assign(self, scan, slot_number, slots, label, respond, run_gcode):
        lane = self.afc_lane(slot_number)
        if lane is not None:
            self._afc_assign(scan, lane, label, respond, run_gcode)
            return
        if self.multi_head():
            self._head_assign(scan, slot_number, label, respond, run_gcode)
            return
        core = self.core
        spool = scan.spool
        material = scan.material() or ""
        color = normalize_color(scan.color()) or ""
        self.current = {"material": material, "color": color}
        core._write_lane_data(1, core._lane_info(scan, material or None, color or None))
        if spool is not None:
            core._set_active_spool(spool["id"])
            self._active_spool = spool["id"]
            if core.bind_card_uid and scan.uid and core.spoolman is not None \
                    and not is_bound(spool, scan.uid):
                core._in_background(core.spoolman.bind_uid, spool, scan.uid, scan.tag_format)
            respond("NFC: %s now has %s (Spoolman spool %d, now the active spool)"
                    % (label, scan.title(), spool["id"]))
            return
        text = " ".join(p for p in (material, "#" + color if color else "") if p) or scan.title()
        if self.clear_active_spool:
            core._set_active_spool(None)
            self._active_spool = None
            respond("NFC: %s now has %s; not in Spoolman, so no spool is active"
                    % (label, text))
        else:
            respond("NFC: %s now has %s (not in Spoolman)" % (label, text))

    def pa_slot_head(self, slot_number):
        """The head a lane_data slot feeds: a slot per head with several toolheads, else T0."""
        return slot_number - 1 if self.multi_head() else 0

    def lane_data_producer(self):
        """AFC writes lane_data for its lanes; with one toolhead nothing
        does, and LaneTag for Klipper writes slot 1 (several toolheads: a
        slot per head)."""
        return "AFC" if self.afc() is not None else None

    # The move from [ff_nfc] (klipper/install.sh before v0.12).
    migrate_entry = "klipper"
    migrate_old = "ff_nfc"
    migrate_cfg = ("ff_nfc.cfg", NAME + ".cfg", NAME + ".cfg")
    migrate_user = (None, None)

    def migrate_extras(self):
        return [rename.running_extras_dir()]

    def migrate_name(self):
        from ..klipper_plugin import PLUGIN_DIR
        config_file = self.printer.get_start_args().get("config_file")
        if not config_file:
            return None
        cfg_old, cfg_new, cfg_source = self.migrate_cfg
        return migrate_files(PLUGIN_DIR, self.migrate_entry, self.migrate_extras(),
                             os.path.dirname(os.path.abspath(config_file)), self.migrate_old,
                             cfg_old, cfg_new, cfg_source, *self.migrate_user)

    def status_lines(self):
        lanes = self.afc_lanes()
        if lanes:
            return ["AFC lanes: %s" % ", ".join(l.name for l in lanes)]
        if self.multi_head():
            active = self.active_head()
            return ["Toolheads: %s" % ", ".join(
                "T%d%s: %s" % (head, " (active)" if head == active else "",
                               "spool %d" % self.head_spool(head) if self.head_spool(head) else "no spool")
                for head in self.heads)]
        if self.sensor is None:
            return []
        return ["Filament sensor: %s" % ("filament present" if self._loaded() else "empty")]

    def qr_args(self):
        return []
