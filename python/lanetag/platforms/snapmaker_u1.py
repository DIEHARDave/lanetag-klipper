"""Snapmaker U1 with paxx12's Extended Firmware or Kiln OS: LaneTag for
Klipper reads the U1's own four slot readers in place of OpenRFID or
Snapmaker's reader.

The U1 asks for a tag read itself: when filament is loaded into a head (or
at start-up, or on FILAMENT_DT_UPDATE), Snapmaker's filament_detect sets
that channel's state to 1 ("detecting") and waits for a reader to answer.
With the stock reader turned off (Extended Firmware "Filament Detection:
External") nothing answers until a tag reader posts filament_detect/set.
This platform watches those states, reads the slot's tag with the built-in
FM175xx readers (readers/fm175xx.py) and answers the way OpenRFID does:

  * a tag with filament data: vendor, material, subtype, temperatures,
    colors, plus the tag's UID and card type;
  * a tag without filament data (a plain NTAG sticker): only the UID and
    card type;
  * no tag after the retries: an empty answer (channel only).

Spoolman: PAXX SpoolLink sees the UID arrive in filament_detect, finds the
spool whose card_uids holds it, and writes the spool's details onto the
head (as an "official" filament). A tag no spool holds gets "SpoolLink: E1
no spool found for card ...". So before answering, LaneTag for Klipper
finds the spool itself (by UID, or the one spool with the tag's vendor,
material and color), creates it when there is none (spoolman_auto_create,
on by default here) and adds the UID to its card_uids. SpoolLink then finds
it. [lanetag_klipper] spoolman: False leaves Spoolman to SpoolLink alone.

No slot prompt: a slot reader names its slot. NFC_TEST_SCAN and
NFC_QR_SCAN still ask which toolhead, and send that head the same answer.

The readers are used only while Extended Firmware's "Filament Detection"
is "LaneTag for Klipper" (rfid: lanetag-klipper, a choice install.sh adds
to Firmware Config) or "External". Any other choice (Snapmaker's reader,
OpenRFID) uses the same readers, so LaneTag for Klipper stays idle then:
the setting is a real switch. Firmware Config restarts Klipper on a
change, and the setting is read when Klipper is ready.

On Kiln OS the switch is Klipper's own config: [fm175xx_reader] enabled:
False. While Snapmaker's reader is on, LaneTag for Klipper stays idle.
There is no SpoolLink there, so LaneTag for Klipper keeps each head's
Spoolman spool itself: the spool a tag read (or a QR label) found, kept in
save_variables (lanetag_slot<n>_spool, as on other printers with several
heads) when the config has [save_variables], else until Klipper restarts
(the U1 reads every loaded head again at start-up). A tag with no spool,
or a head emptied (an unload, FILAMENT_DT_CLEAR), has none. Moonraker's
active spool follows the active head (head_active_spool, on by default),
so Spoolman books each head's filament to its own spool; a head without a
spool clears it. Switching is then this module's job on the printer
(lane-status-spec section 6.3: switches_active_spool true, also while no
head has a spool). SET_SPOOL_ID LANE= SPOOL_ID= (the spec's command, which
a screen sends to change a head's spool; registered only when nothing else
has it) sets or clears a head's spool, and the active spool follows at once
when that head prints.

With AFC on Kiln OS (afc-kiln), all of that is AFC's: u1_afc.py hands the
spool to the head's AFC lane, and nothing is kept, switched or registered
here."""

import ast
import json
import logging
import os
import re

from ..print_options import AUTO_PA, FILE_HEAD, PRINT_OPTION_RE, file_print_options  # noqa: F401
from ..print_options import parse_tool_map as _parse_tool_map
from ..decoders.materials import normalize
from ..readers.base import ReaderError
from ..readers.fm175xx import SnapmakerU1Readers
from ..spoolman import SpoolmanError, is_bound
from ..tag import KIND_MIFARE_CLASSIC, KIND_TYPE2
from . import kiln
from .u1_afc import AfcHeads

LOGGER = logging.getLogger("lanetag_klipper")

KILN_DEVICE = "snapmakeru1"      # Kiln OS's name for this printer (kiln.device_id)
CHANNELS = 4
STATE_DETECTING = 1
WATCH_INTERVAL = 0.25
# OpenRFID's U1 settings: 20 tries, 0.2 s apart.
SCAN_TRIES = 20
SCAN_INTERVAL = 0.2
MIN_TEMP, MAX_TEMP = 150, 350
EXTENDED2_CFG = "/oem/printer_data/config/extended/extended2.cfg"
# Filament Detection values under which LaneTag for Klipper reads the heads.
RFID_SETTING = "lanetag-klipper"
ACTIVE_SETTINGS = (RFID_SETTING, "external")
QR_URL = "http://127.0.0.1/webcam/snapshot.jpg"   # paxx12 camera (stream-http.py)
QR_WIDTH = 1024
# The [lanetag_klipper] options only this platform reads.
OPTIONS = ("slot_scan_tries", "slot_scan_interval", "head_active_spool")
# Kiln OS: each head's Spoolman spool (the name the klipper platform and
# OrcaSync use), how often the active head is checked, and how many times a
# refused active-spool call is tried again.
SPOOL_VARIABLE = "lanetag_slot%d_spool"
# Kiln OS without [save_variables] (the U1's config has none): the heads'
# spools in this file next to printer.cfg, so a restart keeps them
HEAD_SPOOLS_FILE = "lanetag_head_spools.json"
HEAD_POLL = 2.0
ACTIVE_SPOOL_TRIES = 15
# Option defaults that differ from the other platforms.
DEFAULTS = {"spoolman_auto_create": True}
# flow_calibrator.py's line for a measured head (an out-of-range result
# prints "flow k is out of range, use default value:..." instead).
# Orca/PrusaSlicer stats at the end of a G-code file: grams (or mm) per tool.
FILAMENT_USED_RE = re.compile(rb"^; filament used \[(g|mm)\] = (.*)$")
FILE_TAIL = 512 * 1024


def file_filament_used(path):
    """Grams (else mm) per slicer tool from the stats at the end of a G-code file; None when absent."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - FILE_TAIL))
            tail = handle.read()
    except OSError:
        return None
    found = {}
    for line in tail.splitlines():
        match = FILAMENT_USED_RE.match(line.strip())
        if match:
            try:
                found[match.group(1)] = [float(v) for v in match.group(2).replace(b";", b",").split(b",")
                                         if v.strip()]
            except ValueError:
                continue
    return found.get(b"g") or found.get(b"mm")


# "; lanetag_<option> = <value>" lines LaneTag OrcaSync's export window writes near the top.
AUTO_CALIBRATE = AUTO_PA


def parse_tool_map(text):
    """'0:2,1:0' -> {0: 2, 1: 0} (slicer tool -> toolhead, 0-based); bad pairs are dropped."""
    return _parse_tool_map(text, CHANNELS)


FLOW_RESULT_RE = re.compile(r"Got pressure advance:\s*([-+0-9.eE]+)")


def _rgb(hex_color):
    try:
        return int(str(hex_color)[:6], 16) & 0xFFFFFF
    except (TypeError, ValueError):
        return None


def _temp(value):
    try:
        value = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return value if MIN_TEMP <= value <= MAX_TEMP else None


def detect_info(tag, filament):
    """filament_detect/set's "info" for a read tag (the fields OpenRFID's
    U1 vendor template sends). Only UID and card type without filament
    data, so the head is not marked as official filament."""
    if tag.kind == KIND_MIFARE_CLASSIC:
        card_type = "M1"
    elif tag.kind == KIND_TYPE2:
        card_type = "NTAG"
    else:
        card_type = tag.kind
    info = {"CARD_UID": list(bytearray(tag.uid or b"")), "CARD_TYPE": card_type}
    if filament is None or not filament.material or tag.incomplete:
        return info
    material, modifiers = normalize(filament.material, filament.modifiers)
    # Snapmaker's filament list has no PLA+ ("+" goes, PLA stays).
    modifiers = [m for m in modifiers if m not in ("+", "PLUS")]
    info["VENDOR"] = filament.brand or "Generic"
    info["MAIN_TYPE"] = material or filament.material
    # No subtype on the tag (most OpenSpool tags): "Basic", as PAXX's own
    # OpenSpool reader (13-patch-rfid) and Snapmaker's filament list have it.
    info["SUB_TYPE"] = " ".join(modifiers) or "Basic"
    low = _temp(filament.nozzle_min) or _temp(filament.nozzle_max)
    high = _temp(filament.nozzle_max) or _temp(filament.nozzle_min)
    if low and high:
        info["HOTEND_MIN_TEMP"] = min(low, high)
        info["HOTEND_MAX_TEMP"] = max(low, high)
    try:
        bed = int(round(float(filament.bed_temp)))
        if 0 < bed <= 130:
            info["BED_TEMP"] = bed
    except (TypeError, ValueError):
        pass
    info["ALPHA"] = int(filament.alpha if filament.alpha is not None else 0xFF) & 0xFF
    rgb = _rgb(filament.color)
    if rgb is not None:
        info["RGB_1"] = rgb
        for n, color in enumerate(filament.extra_colors[:4]):
            extra = _rgb(color)
            if extra is not None:
                info["RGB_%d" % (n + 2)] = extra
    return info


class _SetRequest(object):
    """Enough of a Klipper WebRequest for filament_detect's set handler."""

    def __init__(self, error_class, channel, info=None):
        self.error = error_class
        self.params = {"channel": channel}
        if info is not None:
            self.params["info"] = dict(info)
        self.result = None
        self.failure = None

    def get_int(self, name, default=None):
        value = self.params.get(name, default)
        return int(value) if value is not None else None

    def get_dict(self, name, default=None):
        return self.params.get(name, default)

    def send(self, data):
        self.result = data

    def set_error(self, error):
        self.failure = error


def read_rfid_setting(path=EXTENDED2_CFG):
    """Extended Firmware's [components] rfid value, or None."""
    try:
        with open(path) as handle:
            section = None
            for line in handle:
                line = line.split("#", 1)[0].strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1].strip()
                elif section == "components" and ":" in line:
                    key, value = line.split(":", 1)
                    if key.strip() == "rfid":
                        return value.strip()
    except (IOError, OSError):
        return None
    return None


class SnapmakerU1Platform(object):
    name = "snapmaker_u1"
    lane_data_class = None
    qr_url = QR_URL
    qr_width = QR_WIDTH
    # The core then runs its per-slot worker (LaneTagKlipper._run_slots) instead of
    # polling one reader.
    slot_reader = True
    slot_count = CHANNELS

    def __init__(self, core, config):
        self.core = core
        self.printer = core.printer
        self.on_kiln = kiln.device_id() == KILN_DEVICE
        if self.on_kiln:
            # Kiln's camera server, as on its other printers
            self.qr_url, self.qr_width = kiln.QR_URL, kiln.QR_WIDTH
        self.scan_tries = config.getint("slot_scan_tries", SCAN_TRIES, minval=1, maxval=100)
        self.scan_interval = config.getfloat("slot_scan_interval", SCAN_INTERVAL,
                                             minval=0., maxval=5.)
        self.detect = None
        self._timer = None
        self._asked = set()          # channels whose read is queued or running
        self.last_reads = {}         # channel -> short text of the last answer
        self.rfid = None             # Filament Detection when Klipper got ready
        # Kiln OS: each head's Spoolman spool, kept here (no SpoolLink there)
        self.head_active_spool = config.getboolean("head_active_spool", True)
        self._head_spools = {}       # channel -> spool id
        self._sent = None            # (channel, spool id) last made the active spool
        self._spool_tries = 0
        self._head_timer = None
        self._afc = None             # AfcHeads while AFC runs on Kiln OS
        # Pressure advance (pa_hooks): the recorder, Snapmaker's
        # flow_calibrator and its commands this platform wraps.
        self._pa = None
        self._flow = None
        self._flow_calibrate = None
        self._pa_capture = None      # NFC_PA_CALIBRATE: FLOW_CALIBRATE results land here
        self._flow_reset_k = None

    def active(self):
        """Whether Filament Detection hands the readers to LaneTag for
        Klipper (no extended2.cfg: not the Extended Firmware, so yes). On
        Kiln OS: whether Snapmaker's reader is off."""
        if self.on_kiln:
            reader = self.printer.lookup_object("fm175xx_reader", None)
            return reader is None or not getattr(reader, "enabled", True)
        return self.rfid is None or self.rfid in ACTIVE_SETTINGS

    def _inactive_text(self):
        if self.on_kiln:
            reader = self.printer.lookup_object("fm175xx_reader", None)
            if not hasattr(reader, "enabled"):
                return ("this Kiln OS can't hand the heads' readers to LaneTag for Klipper;"
                        " update Kiln OS")
            return ("the printer's own tag reader is on; put [fm175xx_reader] with"
                    " enabled: False in printer.cfg to use LaneTag for Klipper")
        return ("Filament Detection is %r in Firmware Config; pick 'LaneTag for Klipper'"
                " there to use LaneTag for Klipper" % self.rfid)

    # Reader -----------------------------------------------------------------

    def open_reader(self, keysets_for_uid):
        if not self.active():
            # Another detection system has the readers: do not touch them.
            raise ReaderError(self._inactive_text())
        reader = SnapmakerU1Readers(keysets_for_uid)
        reader.open()
        return reader

    # Lifecycle --------------------------------------------------------------

    def connect(self):
        pass

    def ready(self):
        self.rfid = read_rfid_setting()
        self.detect = self.printer.lookup_object("filament_detect", None)
        if self.detect is None:
            LOGGER.warning("lanetag_klipper: no filament_detect object; this is not a Snapmaker U1")
            return
        if not self.active():
            LOGGER.info("lanetag_klipper: idle: %s", self._inactive_text())
            return
        reactor = self.core.reactor
        self._timer = reactor.register_timer(self._watch, reactor.monotonic() + WATCH_INTERVAL)
        if self.on_kiln:
            self._load_head_spools()
            if self.printer.lookup_object("AFC", None) is not None:
                self._afc = AfcHeads(self.core)
                self._hand_over_head_spools()
                return
            self._register_set_spool_id()
            if self.head_active_spool:
                self.printer.register_event_handler("extruder:activate_extruder",
                                                    self._extruder_changed)
                self._head_timer = reactor.register_timer(self._poll_head,
                                                          reactor.monotonic() + HEAD_POLL)

    def disconnect(self):
        if self._timer is not None:
            self.core.reactor.unregister_timer(self._timer)
            self._timer = None
        if self._head_timer is not None:
            self.core.reactor.unregister_timer(self._head_timer)
            self._head_timer = None
        if self._afc is not None:
            self._afc.stop()
        self._asked.clear()

    def _states(self, eventtime=None):
        try:
            return list(self.detect.get_status(eventtime).get("state") or [])
        except Exception:
            return []

    def _watch(self, eventtime):
        for channel, state in enumerate(self._states(eventtime)[:CHANNELS]):
            if state == STATE_DETECTING:
                if channel not in self._asked:
                    self._asked.add(channel)
                    LOGGER.info("lanetag_klipper: filament_detect asks for channel %d", channel)
                    self.core.request_slot_scan(channel)
            else:
                # Answered (or cleared by the printer): the next "detecting"
                # is a new request. A refused answer leaves the state at
                # detecting; NFC_RESCAN asks again.
                self._asked.discard(channel)
        return eventtime + WATCH_INTERVAL

    # Answers to filament_detect ---------------------------------------------

    def _send(self, channel, info=None):
        if self.detect is None:
            return "no filament_detect object"
        handler = getattr(self.detect, "_handle_filament_detect_set", None)
        if handler is None:
            return "this filament_detect has no set handler (firmware changed?)"
        request = _SetRequest(self.printer.command_error, channel, info)
        handler(request)
        if request.failure is not None:
            return str(request.failure)
        return None

    def after_lookup(self, scan):
        """Worker thread, before any read goes to filament_detect (a slot
        read, a LaneTag Wi-Fi scan, a QR label): put the tag's UID on the
        spool found (a spool created for it has it already), so SpoolLink
        finds the spool by UID."""
        core = self.core
        spool = scan.spool
        if spool is None or not core.bind_card_uid or not scan.uid \
                or is_bound(spool, scan.uid):
            return
        try:
            scan.spool = core.spoolman.bind_uid(spool, scan.uid, scan.tag_format) or spool
            scan.spoolman_note = scan.spoolman_note or "tag linked"
        except SpoolmanError as exc:
            LOGGER.warning("lanetag_klipper: tag %s not linked to spool %s: %s",
                           scan.uid, spool.get("id"), exc)
            scan.spoolman_note = str(exc)

    def slot_read(self, channel, scan):
        """A tag was read at channel (worker result, on the reactor)."""
        self.core.last = scan
        info = detect_info(scan.tag, scan.filament)
        error = self._send(channel, info)
        uid = scan.tag.uid_hex if scan.tag.uid else "no UID"
        spool = ""
        if scan.spool is not None:
            spool = ", Spoolman spool %s" % scan.spool.get("id")
            if scan.spoolman_note:
                spool += " (%s)" % scan.spoolman_note
        elif scan.spoolman_note:
            spool = ", Spoolman: %s" % scan.spoolman_note
        if "MAIN_TYPE" in info:
            text = "%s %s%s #%06X" % (info["VENDOR"], info["MAIN_TYPE"],
                                      (" " + info["SUB_TYPE"]) if info["SUB_TYPE"] else "",
                                      info.get("RGB_1", 0))
        else:
            text = "tag without filament data"
        self.last_reads[channel] = "%s (%s)" % (text, uid)
        if error:
            self.core.gcode.respond_info("NFC: toolhead %d: filament_detect refused the read: %s"
                                         % (channel + 1, error))
            return
        if self.on_kiln:
            self._set_scanned_spool(channel, scan)
        self.core.gcode.respond_info("NFC: toolhead %d: %s, tag %s%s"
                                     % (channel + 1, text, uid, spool))

    def _head_material(self, channel):
        """The material print_task_config holds for the head (set by a
        tag read, SpoolLink or SET_SPOOL_ID), or "" when the head has none."""
        ptc = self.printer.lookup_object("print_task_config", None)
        try:
            types = ptc.print_task_config["filament_type"]
        except Exception:
            try:
                types = ptc.get_status(None)["filament_type"]
            except Exception:
                return ""
        try:
            material = str(types[channel] or "")
        except (IndexError, TypeError):
            return ""
        return "" if material.upper() in ("", "NONE", "N/A", "?") else material

    def _end_detecting(self, channel):
        """Take the channel out of "detecting" without an answer, so the head
        keeps its filament. filament_detect has no call for that; its own
        reader sets the same _state list. Returns False on a firmware
        without it."""
        states = getattr(self.detect, "_state", None)
        if not isinstance(states, list) or not 0 <= channel < len(states):
            return False
        states[channel] = 0
        return True

    def slot_empty(self, channel, reason=""):
        """No tag answered at channel.

        A head that already has filament keeps it: the U1 asks for a read on
        every filament sensor insert event, also mid-print, and the tag only
        answers when the spool stops with it in front of the coil. An empty
        answer would clear a spool SpoolLink marked official, and the print
        then pauses at flow calibration ("not edit filament info!"). An
        unload, FILAMENT_DT_CLEAR and Snapmaker's own clear empty the head
        without asking LaneTag, so a swapped spool still starts empty."""
        material = self._head_material(channel)
        if material and self._end_detecting(channel):
            self.last_reads[channel] = "no tag, kept %s" % material \
                + (" (%s)" % reason if reason else "")
            LOGGER.info("lanetag_klipper: channel %d: no tag%s; head keeps its %s",
                        channel, (" (%s)" % reason) if reason else "", material)
            return
        error = self._send(channel)
        self.last_reads[channel] = "no tag" + (" (%s)" % reason if reason else "")
        if self.on_kiln and not error and self._afc is None:
            # (An AFC lane keeps its spool until the filament leaves the
            # feeder: after an unload the same spool is still in it.)
            self._set_head_spool(channel, None)
        if error:
            self.core.gcode.respond_info("NFC: toolhead %d: filament_detect refused the clear: %s"
                                         % (channel + 1, error))
        else:
            LOGGER.info("lanetag_klipper: channel %d: no tag%s", channel,
                        (" (%s)" % reason) if reason else "")

    def rescan(self, channels=None):
        """Ask filament_detect to read channels again (all loaded heads by
        default); the watcher then reads them."""
        if self.detect is None:
            return []
        if not self.active():
            # Nothing would answer while LaneTag for Klipper is idle.
            raise self.printer.command_error("NFC: " + self._inactive_text())
        if channels is None:
            slots = self.slots()["slots"]
            channels = [n - 1 for n, s in sorted(slots.items()) if s["loaded"]]
        for channel in channels:
            self._asked.discard(channel)
            self.detect.request_update_filament_info(channel)
        return channels

    def after_write(self, channel):
        """NFC_WRITE SLOT= wrote the tag at channel: a loaded head reads it
        again, so the screen and SpoolLink get the new filament."""
        if self.detect is not None and self.active() and self._loaded(channel):
            self.rescan([channel])

    # Each head's spool on Kiln OS ---------------------------------------------

    def _head_spools_path(self):
        """HEAD_SPOOLS_FILE in printer.cfg's folder, or None (no config file known)."""
        start_args = getattr(self.printer, "get_start_args", None)
        try:
            config_file = (start_args() if start_args else {}).get("config_file")
        except Exception:
            config_file = None
        if not config_file:
            return None
        return os.path.join(os.path.dirname(os.path.abspath(config_file)), HEAD_SPOOLS_FILE)

    def _read_head_spools_file(self):
        """{"1".."4": spool} from HEAD_SPOOLS_FILE, {} when there is none or it is damaged."""
        path = self._head_spools_path()
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path) as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            LOGGER.warning("lanetag_klipper: %s not read: %s", path, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def _write_head_spools_file(self):
        """The kept spools to HEAD_SPOOLS_FILE (a new file put in place, so a power cut
        leaves the old one or the new one)."""
        path = self._head_spools_path()
        if not path:
            return
        data = {str(channel + 1): spool for channel, spool in sorted(self._head_spools.items()) if spool}
        tmp = path + ".tmp"
        try:
            with open(tmp, "w") as handle:
                json.dump(data, handle, indent=1, sort_keys=True)
                handle.write("\n")
            os.replace(tmp, path)
        except OSError as exc:
            LOGGER.warning("lanetag_klipper: %s not written: %s", path, exc)

    def _load_head_spools(self):
        """The heads' spools kept over a restart: save_variables', else HEAD_SPOOLS_FILE's."""
        save_variables = self.printer.lookup_object("save_variables", None)
        if save_variables is None:
            stored = self._read_head_spools_file()
            variables = dict((SPOOL_VARIABLE % int(k), v) for k, v in stored.items()
                             if str(k).isdigit() and 1 <= int(k) <= CHANNELS)
        else:
            variables = getattr(save_variables, "allVariables", None) or {}
        for channel in range(CHANNELS):
            try:
                spool = int(variables.get(SPOOL_VARIABLE % (channel + 1)) or 0)
            except (TypeError, ValueError):
                spool = 0
            if spool > 0:
                self._head_spools[channel] = spool

    def _hand_over_head_spools(self):
        """AFC is new on this printer: its empty lanes get the spools kept
        here, which would be out of date should AFC go again."""
        kept = dict(self._head_spools)
        for channel, spool in kept.items():
            if self._head_material(channel):
                self._afc.give(channel, {"id": spool}, only_empty=True)
            self._keep_head_spool(channel, None)

    def _set_scanned_spool(self, channel, scan):
        spool = scan.spool
        if self._afc is None:
            self._set_head_spool(channel, spool.get("id") if spool is not None else None)
        elif spool is not None or not scan.lookup_failed:
            # Spoolman didn't answer: the lane keeps the spool it has
            self._afc.give(channel, spool, scan.title())

    def head_spool(self, channel):
        """The head's Spoolman spool, or None: none kept, or the head was
        emptied since (an unload or a clear doesn't ask LaneTag)."""
        if self._afc is not None:
            return self._afc.spool(channel)
        spool = self._head_spools.get(channel)
        return spool if spool and self._head_material(channel) else None

    def _set_head_spool(self, channel, spool):
        self._keep_head_spool(channel, spool)
        self._follow_head()

    def _keep_head_spool(self, channel, spool):
        try:
            spool = int(spool) if spool else None
        except (TypeError, ValueError):
            spool = None
        if self._head_spools.get(channel) != spool:
            if spool:
                self._head_spools[channel] = spool
            else:
                self._head_spools.pop(channel, None)
            if self.printer.lookup_object("save_variables", None) is not None:
                script = "SAVE_VARIABLE VARIABLE=%s VALUE=%d" % (SPOOL_VARIABLE % (channel + 1),
                                                                 spool or 0)
                gcode = self.core.gcode
                self.core.reactor.register_async_callback(lambda e: gcode.run_script(script))
            elif self.on_kiln:
                self._write_head_spools_file()

    def head_spools(self):
        """Each head's Spoolman spool on Kiln OS ({"0".."3": id or None}),
        where LaneTag keeps them; None on the Extended Firmware, where
        SpoolLink keeps them in print_task_config."""
        if not self.on_kiln:
            return None
        return {str(channel): self.head_spool(channel) for channel in range(CHANNELS)}

    def switches_active_spool(self):
        """lane-status-spec section 6.3: on Kiln OS, switching Moonraker's
        active spool is this module's job (head_active_spool on, the readers
        handed over), also while no head has a spool. With AFC it is AFC's, on
        the Extended Firmware SpoolLink's."""
        return bool(self.on_kiln and self.head_active_spool and self._head_timer is not None)

    def _register_set_spool_id(self):
        """SET_SPOOL_ID LANE= SPOOL_ID= (lane-status-spec section 3), unless
        another module has it (never shadow)."""
        gcode = self.core.gcode
        handlers = getattr(gcode, "ready_gcode_handlers", None) or {}
        if "SET_SPOOL_ID" in handlers:
            LOGGER.info("lanetag_klipper: SET_SPOOL_ID belongs to another module; not registered")
            return
        gcode.register_command("SET_SPOOL_ID", self.cmd_SET_SPOOL_ID,
                               desc="Set or clear a toolhead's Spoolman spool:"
                                    " LANE=lane1-4 (or T0-T3) SPOOL_ID= (empty or 0 clears)")

    def cmd_SET_SPOOL_ID(self, gcmd):
        lane = gcmd.get("LANE", None)
        slot = self.core._lane_slot(lane) if lane is not None else None
        if slot is None:
            raise gcmd.error("SET_SPOOL_ID: LANE= is lane1-lane4 or T0-T3, not %r" % (lane,))
        raw = gcmd.get("SPOOL_ID", "").strip()
        try:
            spool = int(raw) if raw else 0
        except ValueError:
            raise gcmd.error("SET_SPOOL_ID: bad SPOOL_ID %r" % (raw,))
        if spool < 0:
            raise gcmd.error("SET_SPOOL_ID: bad SPOOL_ID %r" % (raw,))
        channel = slot - 1
        if spool and not self._head_material(channel):
            raise gcmd.error("SET_SPOOL_ID: toolhead %d has no filament" % (slot,))
        self._set_head_spool(channel, spool or None)
        gcmd.respond_info("NFC: toolhead %d: %s" % (
            slot, "Spoolman spool %d" % spool if spool else "no spool"))

    def _extruder_changed(self):
        self._follow_head()

    def _poll_head(self, eventtime):
        self._follow_head()
        return eventtime + HEAD_POLL

    def _follow_head(self):
        """Moonraker's active spool = the active head's spool (none when that
        head has none)."""
        if not (self.on_kiln and self.head_active_spool and self._head_timer is not None):
            return
        current = self._current()
        if current is None or not self.core._active_spool_method():
            return
        key = (current - 1, self.head_spool(current - 1))
        if key == self._sent:
            return
        if self.core._set_active_spool(key[1]) is False and self._spool_tries < ACTIVE_SPOOL_TRIES:
            self._spool_tries += 1      # the next poll tries again
            return
        self._spool_tries = 0
        self._sent = key

    # Slots (for the prompt of NFC_TEST_SCAN / NFC_QR_SCAN) ------------------

    def _loaded(self, channel):
        sensor = self.printer.lookup_object("filament_motion_sensor e%d_filament" % channel, None)
        if sensor is None:
            return False
        try:
            return bool(sensor.get_status(0).get("filament_detected"))
        except Exception:
            return False

    def _current(self):
        toolhead = self.printer.lookup_object("toolhead", None)
        try:
            extruder = toolhead.get_status(self.core.reactor.monotonic()).get("extruder", "")
        except Exception:
            return None
        if extruder == "extruder":
            return 1
        try:
            return int(extruder.replace("extruder", "")) + 1
        except ValueError:
            return None

    def slots(self):
        infos = []
        if self.detect is not None:
            try:
                infos = list(self.detect.get_status(None).get("info") or [])
            except Exception:
                infos = []
        slots = {}
        for channel in range(CHANNELS):
            info = infos[channel] if channel < len(infos) and isinstance(infos[channel], dict) else {}
            material = str(info.get("MAIN_TYPE") or "")
            if material.upper() in ("NONE", "N/A", "?"):
                material = ""
            rgb = info.get("RGB_1")
            color = "%06X" % (int(rgb) & 0xFFFFFF) if material and isinstance(rgb, int) else ""
            slots[channel + 1] = {"material": material, "color": color,
                                  "loaded": self._loaded(channel)}
        return {"toolchanger": True, "current": self._current(), "valid_types": [],
                "palette": [], "presence": True, "slots": slots}

    def slot_label(self, slots, n):
        return "Toolhead %d" % n

    def slot_word(self, slots):
        return "toolhead"

    def assign(self, scan, slot_number, slots, label, respond, run_gcode):
        channel = slot_number - 1
        info = detect_info(scan.tag, scan.filament)
        if not scan.tag.uid and "MAIN_TYPE" not in info and scan.spool is None:
            respond("NFC: %s has nothing the U1 can use" % scan.source())
            return
        if self.on_kiln and not scan.tag.uid and "MAIN_TYPE" not in info:
            # A QR label naming only a spool: the head keeps its filament
            # and gets the spool, if it has filament to keep (with AFC the
            # U1 gets the spool's material from its lane).
            if self._afc is None and not self._head_material(channel):
                respond("NFC: %s names a Spoolman spool without a material, and %s has no"
                        " filament to put it on" % (scan.source(), label))
                return
            self._set_scanned_spool(channel, scan)
            respond("NFC: %s now has Spoolman spool %s (%s)"
                    % (label, scan.spool.get("id"), scan.title()))
            return
        if scan.tag.uid or "MAIN_TYPE" in info:
            error = self._send(channel, info)
        else:
            # A QR label naming only a spool: clear the head's card first.
            error = self._send(channel)
        if error:
            raise self.printer.command_error("NFC: filament_detect refused it: %s" % error)
        if scan.spool is not None and not scan.tag.uid and not self.on_kiln:
            # No UID for SpoolLink to look up (a QR label): load the spool by
            # ID. SET_SPOOL_ID binds the head's current card UID to the
            # spool, which is why the head's card was replaced (with none)
            # just above: another spool's tag must not move to this one.
            if self.printer.lookup_object("gcode_macro SET_SPOOL_ID", None) is None:
                respond("NFC: %s now has %s; SpoolLink is not set up, so Spoolman spool %s"
                        " was not loaded" % (label, scan.title(), scan.spool.get("id")))
                return
            run_gcode("SET_SPOOL_ID CHANNEL=%d SPOOL_ID=%d" % (channel, int(scan.spool["id"])))
            respond("NFC: %s now has Spoolman spool %s (%s)"
                    % (label, scan.spool.get("id"), scan.title()))
            return
        if self.on_kiln:
            self._set_scanned_spool(channel, scan)
            note = "; Spoolman spool %s" % scan.spool.get("id") if scan.spool is not None else ""
        elif scan.spool is not None and scan.tag.uid:
            note = "; SpoolLink applies Spoolman spool %s" % scan.spool.get("id")
        elif scan.tag.uid:
            note = "; SpoolLink looks up tag %s in Spoolman" % scan.tag.uid_hex
        else:
            note = ""
        respond("NFC: %s now has %s%s" % (label, scan.title(), note))

    def lane_data_producer(self):
        """filament_detect / print_task_config hold the U1's slot data; with
        AFC on Kiln OS, AFC writes its lanes."""
        return "AFC" if self._afc is not None else "filament_detect"

    def lane_slot(self, lane):
        """The slot of an AFC lane name (e0-e3), or None."""
        if self._afc is not None:
            for channel, found in self._afc.lanes().items():
                if found.name == lane:
                    return channel + 1
        return None

    def lane_name(self, slots, n):
        lane = self._afc.lanes().get(n - 1) if self._afc is not None else None
        return lane.name if lane is not None else "lane%d" % n

    def migrate_name(self):
        """snapmaker_u1/install.sh before v0.12 linked ff_nfc.py and wrote
        [ff_nfc] into extended/klipper/lanetag_nfc.cfg."""
        if self.on_kiln:
            return None         # Kiln OS came to the U1 after the rename
        from ..klipper_plugin import PLUGIN_DIR
        from .klipper import migrate_files
        from .. import rename
        config_file = self.printer.get_start_args().get("config_file")
        if not config_file:
            return None
        extended = os.path.join(os.path.dirname(os.path.abspath(config_file)),
                                "extended", "klipper")
        return migrate_files(PLUGIN_DIR, "snapmaker_u1", [rename.running_extras_dir()],
                             extended, "ff_nfc")

    def status_lines(self):
        lines = []
        if not self.active():
            lines.append("Idle: " + self._inactive_text())
        if self.detect is None:
            lines.append("No filament_detect object (not a Snapmaker U1?)")
        if self._afc is not None:
            lines.append("AFC keeps the toolheads' spools")
        for channel in range(CHANNELS):
            if channel in self.last_reads:
                lines.append("Toolhead %d: %s" % (channel + 1, self.last_reads[channel]))
        return lines

    def qr_args(self):
        return []

    # Pressure advance -------------------------------------------------------
    #
    # Snapmaker's flow calibration (FLOW_CALIBRATE, run per head at print
    # start when "flow calibration" is on) prints "Got pressure advance: <k>"
    # and keeps k in flow_calibrator's _current_k, saved to
    # snapmaker/flow_calibrator.json. FLOW_RESET_K EXTRUDER=<n> (run on every
    # tag read and filament edit) resets the head to the filament's default,
    # and PRINT_START's FLOW_APPLY_CALIBRATE_K applies _current_k.

    def pa_default_key(self):
        return "u1"

    def pa_default_name(self):
        return "Snapmaker U1"

    def pa_hooks(self, recorder):
        self._pa = recorder
        self._flow = self.printer.lookup_object("flow_calibrator", None)
        if self._flow is None:
            LOGGER.info("lanetag_klipper: no flow_calibrator; pressure advance not recorded")
            return
        gcode = self.core.gcode
        if "FLOW_CALIBRATE" in gcode.ready_gcode_handlers:
            self._flow_calibrate = gcode.register_command("FLOW_CALIBRATE", None)
            gcode.register_command("FLOW_CALIBRATE", self.cmd_FLOW_CALIBRATE,
                                   desc="Snapmaker flow calibration; LaneTag for Klipper keeps"
                                        " the result in Spoolman")
        if recorder.apply_on_load and "FLOW_RESET_K" in gcode.ready_gcode_handlers:
            self._flow_reset_k = gcode.register_command("FLOW_RESET_K", None)
            gcode.register_command("FLOW_RESET_K", self.cmd_FLOW_RESET_K,
                                   desc="Snapmaker's default flow k for a head; LaneTag for"
                                        " Klipper then sets the spool's own value")

    def print_hooks(self, recorder):
        """klippy:ready, always: wrap SDCARD_PRINT_FILE for the print setup (used heads, the
        file's "; lanetag_*" choices, pa_auto_calibrate)."""
        self._pa = recorder
        gcode = self.core.gcode
        if self.printer.lookup_object("print_task_config", None) is None \
                or "SDCARD_PRINT_FILE" not in gcode.ready_gcode_handlers:
            return
        self._sdcard_print_file = gcode.register_command("SDCARD_PRINT_FILE", None)
        gcode.register_command("SDCARD_PRINT_FILE", self.cmd_SDCARD_PRINT_FILE,
                               desc="Start a print; LaneTag for Klipper first applies the file's"
                                    " tool map and print options and marks the used heads")
        if "SDCARD_PRINT_FILE_WITH_PARAMETERS" in gcode.ready_gcode_handlers:
            self._sdcard_print_file_params = gcode.register_command("SDCARD_PRINT_FILE_WITH_PARAMETERS", None)
            gcode.register_command("SDCARD_PRINT_FILE_WITH_PARAMETERS", self.cmd_SDCARD_PRINT_FILE_WITH_PARAMETERS,
                                   desc="Start a print with Snapmaker's parameters; LaneTag for Klipper"
                                        " leaves heads with a stored PA out of flow calibration")
        self.print_setup = True

    def pa_heads(self):
        return list(range(CHANNELS))

    def pa_measures(self):
        return True             # flow calibration

    def pa_auto_value(self, head):
        """The value flow calibration measured for head in this print."""
        name = "extruder" if head == 0 else "extruder%d" % head
        done = getattr(self._flow, "_calibrated_in_printing", None) or {}
        current = getattr(self._flow, "_current_k", None) or {}
        if done.get(name) and isinstance(current.get(name), (int, float)):
            return float(current[name])
        return None

    def pa_head_spool(self, head):
        """head's spool for pressure advance: on Kiln OS the one kept here
        (print_task_config's filament_spool_id there is whatever SpoolLink
        last wrote on the Extended Firmware), else SpoolLink's."""
        if head is None:
            return None
        if self.on_kiln:
            return self.head_spool(head)
        config = self.printer.lookup_object("print_task_config", None)
        if config is None:
            return None
        try:
            spool = int(config.get_status()["filament_spool_id"][head] or 0)
        except (KeyError, IndexError, TypeError, ValueError):
            return None
        return spool if spool > 0 else None

    def _active_head(self):
        toolhead = self.printer.lookup_object("toolhead", None)
        try:
            return int(toolhead.get_extruder().extruder_index)
        except Exception:
            return None

    def cmd_FLOW_CALIBRATE(self, gcmd):
        head = self._active_head()
        results = []
        respond = gcmd.respond_info

        def capture(msg, *args, **kwargs):
            match = FLOW_RESULT_RE.search(str(msg))
            if match:
                try:
                    results.append(float(match.group(1)))
                except ValueError:
                    pass
            return respond(msg, *args, **kwargs)

        gcmd.respond_info = capture
        try:
            self._flow_calibrate(gcmd)
        finally:
            gcmd.respond_info = respond
        if results and head is not None:
            if self._pa_capture is not None:   # NFC_PA_CALIBRATE records it
                self._pa_capture.append(results[-1])
            else:
                self._pa.record(head, results[-1], self.pa_head_spool(head))

    def pa_calibrate_head(self, gcmd, head):
        """NFC_PA_CALIBRATE: switch to head (T<n> homes X/Y itself) and run Snapmaker's
        flow calibration at the purge position, nothing on the bed. Returns the measured
        value (None: out of range, the U1 then keeps its default)."""
        if self._flow_calibrate is None:
            raise gcmd.error("NFC: no FLOW_CALIBRATE on this printer")
        gcode = self.core.gcode
        self._pa_capture = []
        try:
            gcode.run_script_from_command("T%d" % head)
            gcode.run_script_from_command("FLOW_CALIBRATE")
            captured = list(self._pa_capture)
        finally:
            self._pa_capture = None
            heater = "extruder" if head == 0 else "extruder%d" % head
            try:
                gcode.run_script_from_command("SET_HEATER_TEMPERATURE HEATER=%s TARGET=0" % heater)
            except Exception as exc:
                LOGGER.info("lanetag_klipper: %s not turned off: %s", heater, exc)
        return captured[-1] if captured else None

    def cmd_SDCARD_PRINT_FILE(self, gcmd):
        """A print started without Snapmaker's parameters (OrcaSlicer, Fluidd, Mainsail:
        SDCARD_PRINT_FILE): the U1 then marks no head as used, so its start steps
        (heat, feed, flow calibration) skip every head. Before the print starts,
        while the U1 still takes them: SET_PRINT_USED_EXTRUDERS from the file's
        filament use, and SET_PRINT_PREFERENCES for flow calibration by
        pa_auto_calibrate. Nothing here may stop the print."""
        try:
            self._print_setup(gcmd.get("FILENAME", ""))
        except Exception:
            LOGGER.exception("lanetag_klipper: print setup skipped")
        self._sdcard_print_file(gcmd)

    def cmd_SDCARD_PRINT_FILE_WITH_PARAMETERS(self, gcmd):
        """A print started with Snapmaker's parameters (Snapmaker Orca, the Snapmaker app,
        Moonraker's start_print_advanced): the sender chose the tool map, bed leveling and flow
        calibration. With pa_auto_calibrate "missing" (or the file's "; lanetag_auto_pa =
        missing") and flow calibration asked for, heads whose spool has a stored value are left
        out of FLOW_CALIBRATE_EXTRUDERS. Nothing here may stop the print."""
        plan = None
        try:
            plan = self._params_setup(gcmd)
        except Exception:
            LOGGER.exception("lanetag_klipper: print setup skipped")
        if plan is None:
            self._sdcard_print_file_params(gcmd)
            return
        new_gcmd, measure, skip = plan
        self._sdcard_print_file_params(new_gcmd)
        try:
            config = self.printer.lookup_object("print_task_config", None)
            used = list(config.get_status().get("extruders_used") or []) if config is not None else []
        except Exception:
            used = []
        for head in sorted(set(measure) | set(skip)):
            if used and (head >= len(used) or not used[head]):
                continue
            if head in measure:
                gcmd.respond_info("PA T%d: auto PA runs (%s)" % (head, measure[head]))
            else:
                gcmd.respond_info("PA T%d: no auto PA, %s" % (head, skip[head]))

    def _params_setup(self, gcmd):
        """(the print start to run, measure, skip), or None to run gcmd unchanged."""
        stats = self.printer.lookup_object("print_stats", None)
        if stats is not None and stats.get_status(self.core.reactor.monotonic()).get("state") in (
                "printing", "paused"):
            return None
        params = dict(gcmd.get_command_parameters())
        if str(params.get("FLOW_CALIBRATE", "")).strip().strip('"') != "1":
            return None         # the sender asked for no flow calibration
        mode = self._pa.auto_calibrate
        sdcard = self.printer.lookup_object("virtual_sdcard", None)
        name = str(params.get("FILENAME", "")).strip().strip('"').lstrip("/")
        if self._pa.print_setup and sdcard is not None and name:
            if file_print_options(os.path.join(sdcard.sdcard_dirname, name)).get("auto_pa") == "missing":
                mode = "missing"
        if mode != "missing":
            return None         # off: as the printer does it; always: the sender's heads
        heads = list(range(CHANNELS))
        chosen = params.get("FLOW_CALIBRATE_EXTRUDERS")
        if chosen:
            try:
                heads = sorted(set(int(h) for h in ast.literal_eval(str(chosen))) & set(heads))
            except (ValueError, SyntaxError, TypeError):
                return None     # the U1 refuses it itself
        if sdcard is not None and name:
            self._pa_presets(os.path.join(sdcard.sdcard_dirname, name))
        self._pa.refresh_heads(heads)
        measure, skip = self._pa.calibration_plan(heads, "missing")
        if not skip:
            return None
        if measure:
            params["FLOW_CALIBRATE_EXTRUDERS"] = "[%s]" % ", ".join(map(str, sorted(measure)))
        else:
            params["FLOW_CALIBRATE"] = "0"
        line = "SDCARD_PRINT_FILE_WITH_PARAMETERS " + " ".join(
            '%s="%s"' % (key, str(value).replace('"', '\\"')) for key, value in params.items())
        return (self.core.gcode.create_gcode_command("SDCARD_PRINT_FILE_WITH_PARAMETERS", line, params),
                measure, skip)

    def _print_setup(self, filename):
        stats = self.printer.lookup_object("print_stats", None)
        config = self.printer.lookup_object("print_task_config", None)
        sdcard = self.printer.lookup_object("virtual_sdcard", None)
        if config is None or sdcard is None:
            return
        if stats is not None and stats.get_status(self.core.reactor.monotonic()).get("state") in (
                "printing", "paused"):
            return
        name = str(filename).strip().strip('"').lstrip("/")
        if not name:
            return
        path = os.path.join(sdcard.sdcard_dirname, name)
        # print_setup off: the file's "; lanetag_*" lines are ignored (pa_auto_calibrate still counts)
        options = file_print_options(path) if self._pa.print_setup else {}
        gcode = self.core.gcode
        # 1. The tool map and print options LaneTag OrcaSync's export window wrote.
        for tool, head in sorted(parse_tool_map(options.get("map")).items()):
            gcode.run_script_from_command("SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=%d MAP_EXTRUDER=%d"
                                          % (tool, head))
            gcode.respond_info("Print setup: T%d prints from toolhead %d" % (tool, head + 1))
        self._pa_presets(path)
        prefs = []
        for option, param in (("bed_level", "BED_LEVEL"), ("timelapse", "TIME_LAPSE_CAMERA")):
            if options.get(option) in ("0", "1"):
                prefs.append("%s=%s" % (param, options[option]))
        if prefs:
            gcode.run_script_from_command("SET_PRINT_PREFERENCES " + " ".join(prefs))
            gcode.respond_info("Print setup: " + ", ".join(prefs))
        mode = options.get("auto_pa")
        mode = mode if mode in AUTO_CALIBRATE else self._pa.auto_calibrate
        if mode == "off" and not options:
            return              # nothing asked: the print starts as the U1 would start it
        # 2. The heads the print uses, which the U1 only learns from its own app's start.
        used = file_filament_used(path)
        if not used:
            LOGGER.info("lanetag_klipper: %s has no filament use stats; used heads left to the U1", name)
            return
        table = list(config.get_status().get("extruder_map_table") or range(CHANNELS))
        heads = sorted({table[tool] if tool < len(table) else tool
                        for tool, amount in enumerate(used) if amount > 0})
        heads = [h for h in heads if 0 <= h < CHANNELS]
        if not heads:
            return
        gcode.run_script_from_command("SET_PRINT_USED_EXTRUDERS EXTRUDERS=%s" % ",".join(map(str, heads)))
        # 3. Flow calibration (auto PA): the file's choice, else pa_auto_calibrate.
        if mode == "off":
            gcode.run_script_from_command("SET_PRINT_PREFERENCES FLOW_CALIBRATE=0")
            gcode.respond_info("PA: no auto PA in this print")
            return
        measure, skip = self._pa.calibration_plan(heads, mode)
        if measure:
            gcode.run_script_from_command("SET_PRINT_PREFERENCES FLOW_CALIBRATE=1 FLOW_CALIBRATE_EXTRUDERS=%s"
                                          % ",".join(map(str, sorted(measure))))
        else:
            gcode.run_script_from_command("SET_PRINT_PREFERENCES FLOW_CALIBRATE=0")
        for head in heads:
            if head in measure:
                gcode.respond_info("PA T%d: auto PA runs (%s)" % (head, measure[head]))
            else:
                gcode.respond_info("PA T%d: no auto PA, %s" % (head, skip[head]))

    def _pa_presets(self, path):
        """The print's filament preset per head (Moonraker DB store), by the U1's own
        slicer tool -> head table."""
        config = self.printer.lookup_object("print_task_config", None)
        try:
            table = list(config.get_status().get("extruder_map_table") or range(CHANNELS))
        except Exception:
            table = list(range(CHANNELS))
        self._pa.set_print(path, 1, dict((tool, head) for tool, head in enumerate(table)
                                         if isinstance(head, int) and 0 <= head < CHANNELS))

    def cmd_FLOW_RESET_K(self, gcmd):
        self._flow_reset_k(gcmd)
        head = gcmd.get_int("EXTRUDER", None)
        spool = self.pa_head_spool(head)
        if spool is not None:
            self._pa.lookup(spool, lambda value: self._apply_pa(head, spool, value), head=head)

    def _apply_pa(self, head, spool, value):
        """Reactor: the spool's stored value becomes the head's calibrated k,
        unless the head has another spool by now."""
        if value is None or self.pa_head_spool(head) != spool:
            return
        current = getattr(self._flow, "_current_k", None)
        save = getattr(self._flow, "_save_config", None)
        apply_k = getattr(self._flow, "_apply_calibrate_k", None)
        if not isinstance(current, dict) or save is None or apply_k is None:
            LOGGER.warning("lanetag_klipper: flow_calibrator changed; pressure advance not applied")
            return
        current["extruder" if head == 0 else "extruder%d" % head] = value
        save()
        apply_k(head)
        LOGGER.info("lanetag_klipper: toolhead %d uses spool %s's pressure advance %s", head + 1, spool, value)
