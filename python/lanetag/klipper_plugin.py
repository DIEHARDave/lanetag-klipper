"""Klipper side of LaneTag for Klipper: the [lanetag_klipper] config section
(ff_nfc up to v0.11; names.py).

A worker thread owns the reader: it polls for tags, decodes them and looks
them up in Spoolman, then hands each scan to the reactor. The reactor
shows a prompt (Mainsail, Fluidd and HelixScreen render Klipper's
action:prompt) asking which IFS slot or toolhead the spool goes to, and
the platform (platforms/: Zmod or Kiln OS) writes the choice into the
printer's slots. Inserting the filament into a free slot while the prompt
is open picks that slot, which also works with screens that cannot show
prompts.

NFC_QR_SCAN reads a QR label (Spoolman, OpenSpool JSON, text) through the
printer camera instead. The camera module does that in a child process;
its text then takes the same path as a tag's.

Network readers (LaneTag Station Wi-Fi) send their raw tag reads to webhooks
endpoints that Moonraker publishes (lanetag_klipper/scan, ...; remote.py); those
take the same path too.

After an assignment the slot's Moonraker lane_data entry gets the spool's
details (lane_data.py), for OrcaSlicer and HelixScreen."""

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

from . import decoders, tag_writer
from .beeper import Beeper
from .decoders.crypto import key_matches
from .decoders import vendors
from .lane_tags import (CONTRACT_VERSION, OBJECT_NAME as LANE_TAGS_OBJECT, LaneTags,
                        reader_details, reader_port)
from .names import ENDPOINT_PREFIXES, LEGACY_NAMES, NAME
from .readers.base import ReaderError
from .readers.detect import (READER_TYPES, USBPORT, bridge_without_reader, list_ports,
                              moved_ports, open_reader, open_scale_bridge, port_usb_id,
                              resolve_port, stable_path, unnamed_ports)
from .reader_store import ReaderStore, StoreError, old_checkout, old_install
from .spoolman import (Spoolman, SpoolmanError, is_bound, normalize_uid, orca_filament_id, spool_color,
                       spool_title, tag_format)
from .camera import DECODERS as QR_DECODERS
from .decoders.ndef import text_message, type2_image
from .platforms import device_platform, make_platform, option_default
from .pressure_advance import PressureAdvance
from .lane_data import PA_KEYS as LANE_PA_KEYS, REMOVE as LANE_REMOVE
from .registry import (TRACKER, LocalRegistry, RegistryError, plan_measure, random_uid,
                       view as local_view)
from .runout import BackupLanes
from .bluetooth_scale import BluetoothScale, adapters as bluetooth_adapters
from .scale import SAVE_KINDS, ScaleSync, plan_save
from .scale_frames import DEFAULT_NAME as BLUETOOTH_DEFAULT_NAME
from .remote import API_VERSION, RemoteError, tag_from_json
from .tag import KIND_QR, KIND_TYPE2, TECH_CAMERA, TECH_ISO14443A, Tag, normalize_color

LOGGER = logging.getLogger(NAME)
LANE_DATA_MODES = ("auto", "always", "off")
# The directory holding the lanetag package, for the camera child process.
PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The plugin's clone (python/lanetag/ is two levels down).
PLUGIN_DIR = os.path.dirname(PACKAGE_DIR)
# The last camera scan's frames, to see why a label was not read.
QR_FRAMES_DIR = "/tmp/lanetag_klipper_qr"

SPOOLMAN_REMOTE_METHOD = "spoolman_set_active_spool"
# Seconds after klippy:ready before an install with the old names moves.
MIGRATE_DELAY = 10.
REMOTE_ENDPOINTS = ("scan", "assign", "cancel", "info", "screen", "consumed", "rescan",
                    "prompt", "create_spool", "write", "write_cancel", "scale", "ports",
                    "pressure_advance")
# Bridge settings the scale page may change (lanetag-bridge docs/protocol.md, F8).
BRIDGE_SETTING_KEYS = {"chip": str, "scale": str, "scale_name": str, "sda": int, "scl": int,
                       "rx": int, "tx": int, "sck": int, "miso": int, "mosi": int, "ss": int,
                       "rst": int, "busy": int, "hx_dout": int, "hx_sck": int}
SCALE_ACTIONS = ("tare", "calibrate", "settings", "pick", "bluetooth") + SAVE_KINDS
SCALE_BLUETOOTH_MODES = ("auto", "on", "off")
# Options other sections name a serial port with; their /dev paths are never
# probed for a reader.
CONFIG_PORT_OPTIONS = ("serial", "serial_port", "port", "device", "dev")


class PickedSpool(object):
    """A spool chosen on the scale page or screen (a lane's, the active one,
    or by id) instead of a tag scan: what the save buttons weigh, until a
    newer scan comes. Has what the saves use from a Scan."""

    def __init__(self, spool, label="", local=None):
        self.spool = spool
        self.local = local           # a local spool record instead (registry.py)
        self.local_new = False
        self.label = label
        self.spoolman_note = ""
        self.time = time.time()
        self.uid = None
        self.outcome = None

    @property
    def can_weigh(self):
        return True

    def title(self):
        return spool_title(self.spool or self.local)
# The screen lease of HelixScreen's own LaneTag support (1.2 and later): while it
# holds the lease, HelixScreen writes lane_data and lane_data: auto leaves it alone.
# Other clients (the lanetag-helixscreen plugin) only take over the slot prompt.
NATIVE_SCREEN = "helixscreen-native"
# The Klipper object's second name, for consumers from before the rename.
OLD_OBJECT_NAME = "ff_nfc"
INSERT_POLL = 1.0
# Larger "spool IDs" on tags are not Spoolman's (Spoolman counts from 1).
MAX_SPOOLMAN_ID = 10 ** 7
# Grams for a new spool of unknown weight, only with AFC (_new_spool).
ASSUMED_WEIGHT = 1000
# Moonraker registers its Spoolman remote method some seconds after Klipper
# is ready: a read in that window waits up to this long for it (once Klipper
# has been ready this long, a missing method means Spoolman is not set up).
SPOOLMAN_STARTUP_WAIT = 30.
SPOOLMAN_POLL = 0.5
# The slot temperatures a tag or Spoolman may set.
MIN_TEMP, MAX_TEMP = 150, 350
UNSET_MATERIALS = ("NONE", "N/A", "?", "")


class Scan(object):
    """One tag presented to the reader, decoded and looked up."""

    made_up_uid = False         # NFC_TEST_SCAN without UID=

    def __init__(self, tag, filament, records):
        self.tag = tag
        self.filament = filament
        self.records = records
        self.spool = None            # Spoolman spool dict
        self.spoolman_note = ""      # why there is no spool, for the prompt
        self.lookup_failed = False   # Spoolman was not asked or did not answer
        # Without Spoolman: the tag's local spool (registry.py), or
        # local_new when weighing it would add one from the tag's data.
        self.local = None
        self.local_new = False
        self.time = time.time()
        # What the printer did with the scan (_handle_scan's outcome), None
        # until then. A scale weight goes to Spoolman on its own only for a
        # scan that was taken ("prompt" or "assigned").
        self.outcome = None

    @property
    def uid(self):
        return "" if self.made_up_uid else self.tag.uid_hex

    @property
    def can_weigh(self):
        """A weight on the scale has a spool to go to."""
        return bool(self.spool) or self.local is not None or self.local_new

    @property
    def tag_format(self):
        return tag_format(self.tag.kind, self.filament)

    @property
    def is_qr(self):
        return self.tag.kind == KIND_QR

    def source(self):
        """What was scanned, for messages: "tag 04A1..." or "QR code"."""
        return "QR code" if self.is_qr else "tag " + (self.uid or "(test)")

    def title(self):
        if self.spool is not None:
            return spool_title(self.spool)
        if self.filament is not None:
            return self.filament.title()
        return self.source()[0].upper() + self.source()[1:]

    def material(self):
        if self.spool is not None:
            return (self.spool.get("filament") or {}).get("material")
        return self.filament.material if self.filament else None

    def color(self):
        if self.spool is not None:
            return spool_color(self.spool)
        return self.filament.color if self.filament else None

    def nozzle_temp(self):
        """Nozzle temperature for the slot (Spoolman's, else the tag's)."""
        temps = []
        if self.spool is not None:
            temps.append((self.spool.get("filament") or {}).get("settings_extruder_temp"))
        if self.filament is not None:
            temps.append(self.filament.nozzle_temp)
        for temp in temps:
            try:
                temp = int(round(float(temp)))
            except (TypeError, ValueError):
                continue
            if MIN_TEMP <= temp <= MAX_TEMP:
                return temp
        return None

    def has_filament_data(self):
        return bool(self.material() or self.color())

    def summary(self):
        data = {
            "uid": self.uid,
            "tag": self.tag.kind,
            "format": self.filament.fmt if self.filament else None,
            "title": self.title(),
            "material": self.material(),
            "color": self.color(),
            "spool_id": self.spool["id"] if self.spool else None,
            "time": self.time,
        }
        if self.filament is not None:
            data["filament"] = self.filament.as_dict()
        return data


def serial_port(reader):
    """The reader's serial port (/dev/... or usb:...), None for a CCID
    reader or one on SPI."""
    port = reader_port(reader) or ""
    return port if port.startswith(("/dev/tty", "/dev/serial/", "usb:")) else None


def _kept(port, saved):
    return ", kept as %s" % port if saved else " (not kept: Moonraker did not answer)"


class LaneTagKlipper(object):
    def __init__(self, config, platform="zmod"):
        # The section's name: lanetag_klipper, or an old name (ff_nfc,
        # flsun_nfc) on an install not moved yet (migrate_name).
        self.name = config.get_name() if hasattr(config, "get_name") else NAME
        merge_legacy_sections(config)
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self.webhooks = self.printer.lookup_object("webhooks")

        self.reader_type = config.getchoice(
            "reader", {t: t for t in READER_TYPES}, "auto")
        self.device = config.get("device", "")
        # A LaneTag Bridge used only for its scale, next to another reader:
        # auto (look for one), none, or its port.
        self.scale_device = config.get("scale_device", "auto").strip()
        if self.scale_device.lower() in ("auto", "none", "off"):
            self.scale_device = self.scale_device.lower()
        if self.scale_device == "off":
            self.scale_device = "none"
        self.baud = config.getint("baud", 115200)
        self.ccid_match = config.get("ccid_reader", "")
        self.poll_interval = config.getfloat("poll_interval", 0.3, minval=0.05)
        self.retry_interval = config.getfloat("retry_interval", 10., minval=1.)
        self.prompt_timeout = config.getfloat("prompt_timeout", 60., minval=0.)
        self.assign_on_insert = config.getboolean("assign_on_insert", True)
        self.scan_while_printing = config.getboolean("scan_while_printing", False)
        self.use_spoolman = config.getboolean("spoolman", option_default(platform, "spoolman", True))
        self.auto_create = config.getboolean(
            "spoolman_auto_create", option_default(platform, "spoolman_auto_create", False))
        self.bind_card_uid = config.getboolean("bind_card_uid", True)
        self.match_filament = config.getboolean("spoolman_match_filament", True)
        self.platform = make_platform(platform, self, config)
        self.pressure_advance = PressureAdvance(self, config)
        self.backup_lanes = BackupLanes(self)
        self.disabled_formats = [f.strip() for f in config.get("disabled_formats", "").split(",")
                                 if f.strip()]
        self.qr_url = config.get("qr_snapshot_url", self.platform.qr_url)
        self.qr_decoder = config.getchoice("qr_decoder", {d: d for d in QR_DECODERS}, "auto")
        self.qr_ffmpeg = config.get("qr_ffmpeg", "")
        self.qr_scan_time = config.getfloat("qr_scan_time", 20., minval=1., maxval=120.)
        self.qr_width = config.getint("qr_width", self.platform.qr_width,
                                      minval=320, maxval=4096)
        self.beeper = Beeper(config.getboolean("beep", True))
        self.beep_frequency = config.getint("beep_frequency", 1500, minval=100, maxval=10000)
        self.beep_duration = config.getfloat("beep_duration", 0.2, minval=0.05, maxval=2.)
        self.beep_error_frequency = config.getint("beep_error_frequency", 600,
                                                  minval=100, maxval=10000)
        self.beep_error_duration = config.getfloat("beep_error_duration", 0.6,
                                                   minval=0.05, maxval=2.)
        # A LaneTag Bridge with a scale (lanetag-bridge): a scanned spool's
        # weight goes to Spoolman (scale.py).
        self.use_scale = config.getboolean("scale", True)
        self.scale = ScaleSync(
            auto_send=config.getboolean("scale_auto_send", True),
            min_weight=config.getint("scale_min_weight", 50, minval=1),
            window=config.getfloat("scale_send_window", 120., minval=5.))
        # The printer's own Bluetooth reads a kitchen scale when no LaneTag
        # Bridge brings one (bluetooth_scale.py): auto (when the host has a
        # Bluetooth adapter), on (and NFC_STATUS says why not), or off.
        self.scale_bluetooth = config.getchoice(
            "scale_bluetooth", dict((m, m) for m in SCALE_BLUETOOTH_MODES), "auto")
        # The Bluetooth scale to look for: its name's start or its address.
        # Unset: the one picked on the scale page, else ES-SNG01 (Renpho).
        self.scale_name = config.get("scale_name", "").strip()
        self.ble_scale = None         # BluetoothScale, once the reader thread started it
        # NFC_SCALE_TARE / _CALIBRATE / NFC_WEIGH for the reader thread,
        # which owns the serial port: [(kind, arg, completion)].
        self._scale_jobs = []
        self._scale_lock = threading.Lock()
        # For the scale page and screen: the bridge, its settings, the
        # Bluetooth scales it sees, and the last command from the page.
        self.bridge_info = None
        self.bridge_settings = None
        self.scale_nearby = []
        self._nearby_at = 0.
        self._reopen = False
        self.scale_action = None
        self.scale_pick = None        # PickedSpool, or None
        self._action_count = 0
        self.scan_gcode = config.get("scan_gcode", "").strip()
        self.scan_error_gcode = config.get("scan_error_gcode", "").strip()
        moonraker_url = config.get("moonraker_url", "http://127.0.0.1:7125")
        self.moonraker_url = moonraker_url
        self.spoolman = Spoolman(moonraker_url)
        # Printers without Spoolman keep spools in Moonraker's database
        # (registry.py); for now the scale's weights go there.
        self.use_local = config.getboolean("local_spools", True)
        self.registry = LocalRegistry(moonraker_url)
        # The ports a user picked for the reader and the scale bridge, and
        # whether the one-time search of an old install has run
        # (reader_store.py). None until Moonraker answered.
        self.reader_store = ReaderStore(moonraker_url)
        self._reader_record = None
        self._old_install = False
        # (kept port, port) pairs a moved reader or scale bridge was looked
        # for on and not found: not probed again for the same kept port.
        self._moved_tried = set()
        # NFC_FIND_READER / the ports endpoint: a port to try, done by the
        # reader thread, which owns the ports.
        self.find_job = None
        self._find_seq = 0
        self._find_lock = threading.Lock()
        self._wake = threading.Event()
        self.registry_revision = 0
        self.lane_data_mode = self._lane_data_mode(config)
        lane_data_class = self.platform.lane_data_class
        self.lane_data = (lane_data_class(moonraker_url)
                          if self.lane_data_mode != "off" and lane_data_class is not None
                          else None)
        self._yielded_to = None      # the producer last left lane_data to
        self._lane_pa_slots = {}     # slot -> spool id of the lane records carrying pressure advance
        self.remote_result = None     # outcome of the last network scan
        self.settings = self._vendor_settings(config)
        self.excluded_ports = []
        for mcu in config.get_prefix_sections("mcu"):
            serial = mcu.get("serial", None)
            if serial:
                self.excluded_ports.append(serial)
        self.excluded_ports += self._config_ports(config)

        self.enabled = True
        self.reader_name = ""
        self.reader_state = "starting"
        self.reader_error = ""
        self.reader_details = {}     # {"type", "port"} of the open reader
        self.last = None             # last Scan
        self.pending = None          # Scan waiting for a slot
        self.prompt_open = False
        self._prompt_deadline = None
        self._choices = None         # the slots offered for the pending scan
        # A printer screen (the HelixScreen plugin) that shows its own slot
        # picker holds a lease; while it lasts, no web prompt is sent.
        # One lease per client id: {client: (until, claim order)}. The holder named in
        # the status is helixscreen-native while its lease lasts, else the client
        # that claimed last.
        self._leases = {}
        self._lease_count = 0
        self._slots_before = {}
        self._timer = None
        self._thread = None
        self._stop = threading.Event()
        self._ready_since = None     # time.monotonic() at klippy:ready
        self._rescan = threading.Event()
        # Slot readers (platform.slot_reader): slots waiting for a read.
        self._slot_requests = []
        self._slot_busy = None
        self._slot_cond = threading.Condition()
        self._qr_process = None      # camera child process while scanning
        self._qr_prompt = False      # the "hold the label up" prompt is shown
        self._qr_error = ""          # why the last camera scan found nothing
        # NFC_WRITE: the job the reader thread writes onto the next tag, and
        # what the status shows about it.
        self._write_job = None
        self._write = None
        self._write_timer = None
        # Slot readers: when the slot thread next tries the waiting write
        # (time.monotonic(); None = no slot write waiting).
        self._slot_write_at = None

        for cmd, desc in (
                ("NFC_STATUS", "Show the NFC reader state and the last scanned tag"),
                ("NFC_ASSIGN", "Assign the scanned spool to a slot: NFC_ASSIGN SLOT=<n>"
                               " or LANE=<lane>"),
                ("NFC_CANCEL", "Dismiss the NFC slot prompt"),
                ("NFC_PROMPT", "Show the slot prompt for the last scanned tag again"),
                ("NFC_SCREEN", "A printer screen shows the slot picker instead of the web"
                               " prompt: NFC_SCREEN CLIENT=<name> LEASE=<s> (0 ends it)"),
                ("NFC_CREATE_SPOOL", "Add the scanned tag's filament to Spoolman"),
                ("NFC_DUMP", "Print everything read from the last tag (RAW=1 adds memory)"),
                ("NFC_RESCAN", "Read the tag on the reader again"),
                ("NFC_TEST_SCAN", "Simulate a scan without a reader: TEXT=PLA:FF0000, "
                                  "SPOOL=<id> or UID=<hex>"),
                ("NFC_QR_SCAN", "Read a spool's QR label with the printer camera [TIME=<s>]"),
                ("NFC_QR_CANCEL", "Stop looking for a QR label"),
                ("NFC_WRITE", "Write a spool to the next tag on the reader: NFC_WRITE"
                              " SPOOL=<id> or MATERIAL= COLOR= BRAND= NAME="
                              " [FORMAT=auto|openspool|openprinttag] [TIMEOUT=<s>]"
                              " (Snapmaker U1: SLOT=<n>)"),
                ("NFC_WRITE_CANCEL", "Stop waiting for a tag to write"),
                ("NFC_WEIGH", "Send the weight on the reader's scale to Spoolman for the"
                              " last scanned spool"),
                ("NFC_SCALE_TARE", "Zero the reader's scale (empty pan)"),
                ("NFC_SCALE_SAVE", "The weight on the reader's scale as the last scanned"
                                   " spool's WHAT=empty (empty spool), full (full spool)"
                                   " or current (what is left) weight in Spoolman"),
                ("NFC_SCALE_CALIBRATE", "Calibrate the reader's load cell: put a known weight"
                                        " on it, then NFC_SCALE_CALIBRATE GRAMS=<weight>"),
                ("NFC_FIND_READER", "List the USB serial ports; NFC_FIND_READER PORT=<n or path>"
                                    " tries that port for the reader (SCALE=1: for the scale"
                                    " bridge) and keeps it; FORGET=1 forgets the kept port"),
                ("NFC_ENABLE", "Resume handling scanned tags"),
                ("NFC_DISABLE", "Ignore scanned tags until NFC_ENABLE")):
            self.gcode.register_command(cmd, getattr(self, "cmd_" + cmd), desc=desc)
        # lane-status-spec section 2.4: registered with the config, before
        # klippy:ready, as UIs read the object list once.
        self.printer.add_object(LANE_TAGS_OBJECT, LaneTags(self))
        for prefix in ENDPOINT_PREFIXES:
            for name in REMOTE_ENDPOINTS:
                self.webhooks.register_endpoint(prefix + "/" + name, self._endpoint(name))
        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.register_event_handler("klippy:disconnect", self._handle_disconnect)

    # Configuration --------------------------------------------------------

    def _vendor_settings(self, config):
        settings = {}
        for option, name, digest, length in (
                ("bambu_key", "bambu_key", vendors.BAMBU_KEY_SHA256, None),
                ("creality_key", "creality_key", vendors.CREALITY_KEY_SHA256, 16),
                ("creality_encryption_key", "creality_aes_key", vendors.CREALITY_AES_KEY_SHA256, 16),
                ("snapmaker_key", "snapmaker_key", vendors.SNAPMAKER_KEY_SHA256, None)):
            text = config.get(option, "").strip().replace(" ", "")
            if not text:
                continue
            try:
                key = bytes.fromhex(text)
            except ValueError:
                raise config.error("%s must be hex" % option)
            if not key_matches(key, digest):
                raise config.error("%s is not the expected key (SHA-256 mismatch)" % option)
            settings[name] = key
        keys = []
        for text in config.get("mifare_keys", "").split(","):
            text = text.strip().replace(" ", "")
            if not text:
                continue
            try:
                key = bytes.fromhex(text)
            except ValueError:
                key = b""
            if len(key) != 6:
                raise config.error("mifare_keys entries must be 12 hex digits")
            keys.append(key)
        settings["extra_mifare_keys"] = keys
        return settings

    # Lifecycle ------------------------------------------------------------

    def _handle_connect(self):
        self._add_old_object_name()
        self.platform.connect()

    def _add_old_object_name(self):
        """The object is also printer.ff_nfc, its name up to v0.11: releases
        of LaneTag Station Wi-Fi, LaneTag-Helix and LaneTag OrcaSync from
        before the rename look the plugin up by it. Added at klippy:connect,
        once every config section is loaded, and only while no other object
        has the name (an [ff_nfc] section left beside [lanetag_klipper]
        holds settings under it)."""
        old = OLD_OBJECT_NAME
        if self.name != old and self.printer.lookup_object(old, None) is None:
            self.printer.add_object(old, self)

    def _handle_ready(self):
        self._ready_since = time.monotonic()
        save_variables = self.printer.lookup_object("save_variables", None)
        self._old_install = old_install(getattr(save_variables, "allVariables", None) or {}, ())
        self.platform.ready()
        self.pressure_advance.load_saved()
        print_hooks = getattr(self.platform, "print_hooks", None)
        if print_hooks is not None:
            print_hooks(self.pressure_advance)
        self.pressure_advance.activate()
        self.backup_lanes.activate()
        if self.pressure_advance.setup_available() \
                and "NFC_PA_SETUP" not in self.gcode.ready_gcode_handlers:
            self.gcode.register_command(
                "NFC_PA_SETUP", self.pressure_advance.cmd_NFC_PA_SETUP,
                desc="Pressure advance per spool: NFC_PA_SETUP OVERRIDE=0|1 RECORD=0|1"
                     " AUTO=off|missing|always PRINT_SETUP=0|1 (kept over Klipper restarts), RESET=1")
        if "NFC_PA_DB" not in self.gcode.ready_gcode_handlers:
            self.gcode.register_command(
                "NFC_PA_DB", self.pressure_advance.cmd_NFC_PA_DB,
                desc="Pressure advance values in the printer's Moonraker database: NFC_PA_DB lists"
                     " them, WIPE=1 deletes them (SETTINGS=1: also NFC_PA_SETUP's choices)")
        self._stop.clear()
        run = self._run_slots if getattr(self.platform, "slot_reader", False) else self._run
        self._thread = threading.Thread(target=run, name="lanetag_klipper reader")
        self._thread.daemon = True
        self._thread.start()
        self._timer = self.reactor.register_timer(self._tick, self.reactor.NEVER)
        self.migration = []
        self.reactor.register_timer(self._migrate_name, self.reactor.monotonic() + MIGRATE_DELAY)

    # The move to the new names ---------------------------------------------

    def _migrate_name(self, eventtime):
        """Moves an install from the old names (names.py) once: the platform
        renames folders, links and config sections (migrate_name), then
        Klipper restarts under the new name, and Moonraker too when its
        config changed, or the printer reboots where the platform asks for
        that (migration_reboot). Not while printing: tried again later."""
        migrate = getattr(self.platform, "migrate_name", None)
        if migrate is None:
            return self.reactor.NEVER
        if self._printing():
            return eventtime + 60.
        try:
            result = migrate()
        except Exception as exc:
            LOGGER.exception("lanetag_klipper: moving to the new name failed")
            self.migration = ["Moving to the new name lanetag_klipper failed: %s" % exc]
            return self.reactor.NEVER
        if result is None:
            return self.reactor.NEVER
        if result.get("retry"):
            return eventtime + result["retry"]
        self.migration = list(result.get("notes", []))
        for note in self.migration:
            self.gcode.respond_info("NFC: " + note)
        # A platform whose Klipper restart can hang names a reboot command
        # instead; the reboot restarts Moonraker too.
        reboot = getattr(self.platform, "migration_reboot", None)
        reboot = reboot() if reboot is not None and result.get("restart") else None
        if reboot:
            self.gcode.respond_info(
                "NFC: LaneTag for Klipper moved to its new name (lanetag_klipper);"
                " rebooting the printer")
            self.reactor.register_callback(
                lambda e: self.gcode.run_script(reboot), self.reactor.monotonic() + 2.)
            return self.reactor.NEVER
        if result.get("moonraker"):
            self._restart_moonraker()
        if result.get("restart"):
            self.gcode.respond_info(
                "NFC: LaneTag for Klipper moved to its new name (lanetag_klipper);"
                " restarting Klipper")
            self.reactor.register_callback(
                lambda e: self.printer.request_exit("restart"), self.reactor.monotonic() + 2.)
        return self.reactor.NEVER

    def _restart_moonraker(self):
        """Moonraker restarts itself (POST /server/restart), on a thread,
        a few seconds from now."""
        url = self.moonraker_url.rstrip("/") + "/server/restart"

        def run():
            time.sleep(5.)
            try:
                from urllib.request import Request, urlopen
                urlopen(Request(url, data=b"", method="POST"), timeout=10).read()
            except Exception as exc:
                LOGGER.info("lanetag_klipper: Moonraker restart: %s", exc)
        thread = threading.Thread(target=run, name="lanetag_klipper moonraker restart")
        thread.daemon = True
        thread.start()

    def _handle_disconnect(self):
        # RESTART builds a new instance in the same process; this one's
        # thread must release the reader first.
        self._stop.set()
        self._rescan.set()
        self._wake.set()
        with self._slot_cond:
            self._slot_requests = []
            self._slot_cond.notify_all()
        self._kill_qr()
        self.backup_lanes.deactivate()
        if self._thread is not None:
            self._thread.join(3.)
            self._thread = None
        if self._timer is not None:
            self.reactor.unregister_timer(self._timer)
            self._timer = None
        self.pressure_advance.stop()
        disconnect = getattr(self.platform, "disconnect", None)
        if disconnect is not None:
            disconnect()

    # Reader thread --------------------------------------------------------

    def _post(self, callback, *args):
        self.reactor.register_async_callback(lambda eventtime: callback(*args))

    def _run(self):
        reader = None
        last_error = None
        while not self._stop.is_set():
            self._load_reader_record()
            self._keep_bluetooth_scale()
            reader = self._run_find_job(reader)
            if reader is None:
                # A kept reader moved to another USB socket is followed there.
                reader = self._open_moved_reader()
                generic = reader is None and self._first_search("search")
                if reader is None:
                    try:
                        reader = open_reader(
                            self.reader_type, self._reader_device(), self.baud, self.ccid_match,
                            lambda uid: decoders.mifare_keysets(uid, self.settings),
                            self._reader_excluded(), generic=generic)
                    except ReaderError as exc:
                        if generic:
                            self._save_reader_record(search="done")
                        error = str(exc) + self._unnamed_hint() + self._moved_hint()
                        if error != last_error:
                            last_error = error
                            self._post(self._reader_changed, "searching", "", last_error)
                        self._idle(self.retry_interval)
                        self._wake.clear()
                        continue
                    except Exception as exc:
                        LOGGER.exception("lanetag_klipper: unexpected error opening the reader")
                        self._post(self._reader_changed, "error", "", str(exc))
                        self._idle(self.retry_interval)
                        self._wake.clear()
                        continue
                    if generic:
                        # An install that found its reader by probing every
                        # USB-serial port: keep that port, so it is found
                        # again without the old search.
                        path = serial_port(reader)
                        self._save_reader_record(search="done",
                                                 device=stable_path(path) if path else None)
                    else:
                        self._restate_kept("device", serial_port(reader))
                last_error = None
                self._scale_search_at = 0.
                if self._scale_bridge is None:
                    self._bridge_opened(reader)
                self._post(self._reader_changed, "connected", reader.describe(), "",
                           reader_details(reader))
            try:
                if self._rescan.is_set():
                    self._rescan.clear()
                    reader.forget()
                reader.writer = self._tag_writer if self._write_job is not None else None
                tag = reader.poll()
            except ReaderError as exc:
                LOGGER.warning("lanetag_klipper: reader lost: %s", exc)
                reader.close()
                reader = None
                self._drop_scale_bridge()
                self._bridge_closed()
                self._post(self._reader_changed, "searching", "", str(exc))
                continue
            except Exception as exc:
                LOGGER.exception("lanetag_klipper: reader poll failed")
                reader.close()
                reader = None
                self._drop_scale_bridge()
                self._bridge_closed()
                self._post(self._reader_changed, "error", "", str(exc))
                self._stop.wait(self.retry_interval)
                continue
            if tag is not None and tag.incomplete:
                # Partial data would set a slot without weight or temperatures.
                self._post(self.gcode.respond_info,
                           "NFC: the tag left the reader too soon (%s). Hold the spool"
                           " on the reader until it beeps." % tag.describe())
                self._post(self._signal, False)
            elif tag is not None and tag.write_result is not None:
                # Written (or refused) for NFC_WRITE: not a scan.
                self._post(self._write_done, tag.write_result)
            elif tag is not None:
                scan = self._process(tag)
                self._post(self._handle_scan, scan)
            reader = self._arrange_scale(reader)
            source = self._scale_source(reader)
            try:
                self._scale_tick(source)
            except ReaderError as exc:
                if source is self._scale_bridge:
                    # Only the scale's bridge is gone (or restarts with new
                    # settings): the tag reader carries on.
                    LOGGER.warning("lanetag_klipper: scale bridge lost: %s", exc)
                    self._drop_scale_bridge()
                    self._bridge_closed()
                    self._scale_search_at = time.monotonic() + self.SCALE_REOPEN_DELAY
                else:
                    LOGGER.warning("lanetag_klipper: reader lost: %s", exc)
                    reader.close()
                    reader = None
                    self._drop_scale_bridge()
                    self._bridge_closed()
                    self._post(self._reader_changed, "searching", "", str(exc))
                continue
            self._rescan.wait(self.poll_interval)
        self._bridge_closed()
        self._fail_scale_jobs("the reader is gone")
        self._drop_scale_bridge()
        if reader is not None:
            reader.close()
        self._close_bluetooth_scale()

    # The printer's own Bluetooth scale (reader thread) ------------------------

    # How often the reader thread looks after the Bluetooth scale while no
    # tag reader is open (a LaneTag Station on Wi-Fi may be the reader).
    IDLE_SCALE_EVERY = 0.5

    def _bluetooth_name(self):
        """The Bluetooth scale to look for, and where that comes from:
        printer.cfg (scale_name), the scale page (kept), or the default."""
        if self.scale_name:
            return self.scale_name, "config"
        kept = (self._reader_record or {}).get("bluetooth_scale")
        if kept:
            return kept, "saved"
        return BLUETOOTH_DEFAULT_NAME, "default"

    def _keep_bluetooth_scale(self):
        """Reader thread: start the printer's Bluetooth scale when it is
        used, and keep it looking for the scale asked for (the kept pick
        comes in once Moonraker answers)."""
        if not self.use_scale or self.scale_bluetooth == "off":
            return
        wanted = self._bluetooth_name()[0]
        if self.ble_scale is not None:
            if self.ble_scale.tracker.wanted != wanted:
                self.ble_scale.set_wanted(wanted)
            return
        adapters = bluetooth_adapters()
        if not adapters and self.scale_bluetooth == "auto":
            return
        record = self._reader_record or {}
        scale = BluetoothScale(wanted, zero=record.get("bluetooth_zero"), on_zero=self._keep_bluetooth_zero,
                               linked=record.get("bluetooth_linked"), on_linked=self._keep_bluetooth_linked)
        if adapters:
            scale.start()
        else:
            scale.tracker.unavailable(self._no_bluetooth())
        self.ble_scale = scale

    def _keep_bluetooth_zero(self, zero):
        """An AiLink scale's zero (the empty pan), kept with the reader's
        record so a restart needs no new one."""
        self._save_reader_record(bluetooth_zero=zero)

    def _keep_bluetooth_linked(self, linked):
        """The scale linked for the name asked for: its address still finds
        it after a restart, whatever name BlueZ shows for it by then."""
        self._save_reader_record(bluetooth_linked=linked)

    def _close_bluetooth_scale(self):
        if self.ble_scale is not None:
            self.ble_scale.close()
            self.ble_scale = None

    def _no_bluetooth(self):
        """Why this printer has no Bluetooth to read a scale with."""
        return self._bluetooth_hint() or "this printer has no Bluetooth adapter (no /sys/class/bluetooth/hci*)"

    def _scale_source(self, reader):
        """What the reader thread reads the weight from: a LaneTag Bridge
        with a scale (the scale bridge, or the reader itself), else the
        printer's own Bluetooth scale, else the reader (no scale)."""
        if self._scale_bridge is not None:
            return self._scale_bridge
        if self.ble_scale is not None and not getattr(reader, "has_scale", lambda: False)():
            return self.ble_scale
        return reader

    def _idle(self, seconds):
        """Reader thread, no reader open: waits seconds (less when woken);
        the Bluetooth scale is looked after meanwhile."""
        if self.ble_scale is None:
            self._wake.wait(seconds)
            return
        end = time.monotonic() + seconds
        while not self._stop.is_set() and not self._wake.is_set():
            try:
                self._scale_tick(self.ble_scale)
            except Exception:
                LOGGER.exception("lanetag_klipper: Bluetooth scale")
            left = end - time.monotonic()
            if left <= 0:
                return
            self._wake.wait(min(left, self.IDLE_SCALE_EVERY))

    # A second LaneTag Bridge, for its scale only (reader thread) -------------

    # How often the reader thread looks for a scale bridge next to the tag
    # reader while there is none, and how long it waits after one went away
    # (a bridge restarting with new settings needs about 10 s).
    SCALE_SEARCH_EVERY = 30.
    SCALE_REOPEN_DELAY = 12.
    _scale_bridge = None
    _scale_search_at = 0.

    @staticmethod
    def _config_ports(config):
        """/dev paths other sections name as their port (AFC units, an ACE,
        Happy Hare, a second MCU...): never probed for a reader."""
        fileconfig = getattr(config, "fileconfig", None)
        if fileconfig is None:
            return []
        own = config.get_name()
        ports = []
        for section in fileconfig.sections():
            if section == own:
                continue
            for option in fileconfig.options(section):
                if option not in CONFIG_PORT_OPTIONS:
                    continue
                value = str(fileconfig.get(section, option)).strip()
                if value.startswith("/dev/"):
                    ports.append(value)
        return ports

    # Where the reader is (reader thread) -----------------------------------

    def _load_reader_record(self):
        """Reads the kept ports once Moonraker answers; until then only the
        configured ports and self-naming readers are used."""
        if self._reader_record is not None:
            return
        try:
            record = self.reader_store.load()
            if not self._old_install and not record:
                self._old_install = old_install((), self.reader_store.namespaces()) \
                    or old_checkout(PLUGIN_DIR)
        except StoreError as exc:
            LOGGER.debug("lanetag_klipper: reader record: %s", exc)
            return
        self._reader_record = record

    # A kept usbport: port also keeps the device on it ("<key>_usb": vid,
    # pid, product), so the device is found again on another socket.
    KEPT_PORT_KEYS = ("device", "scale_device")

    def _save_reader_record(self, **changes):
        """Updates the kept record (None values remove a key)."""
        old = self._reader_record or {}
        record = dict(old)
        for key, value in changes.items():
            if value is None or value == "":
                record.pop(key, None)
            else:
                record[key] = value
        for key in self.KEPT_PORT_KEYS:
            if key in changes:
                usb = self._kept_usb_id(record.get(key, ""), old.get(key, ""), old.get(key + "_usb"))
                if usb:
                    record[key + "_usb"] = usb
                else:
                    record.pop(key + "_usb", None)
        self._reader_record = record
        try:
            self.reader_store.save(record)
        except StoreError as exc:
            LOGGER.warning("lanetag_klipper: could not keep the reader's port: %s", exc)
            return False
        return True

    @staticmethod
    def _kept_usb_id(port, old_port, old_usb):
        """The device to keep with a kept port: what is on a usbport: port
        now, else (unplugged) what was kept with it before; None for other
        names (by-id links survive a move already)."""
        if not port.startswith(USBPORT):
            return None
        try:
            usb = port_usb_id(resolve_port(port))
        except Exception as exc:
            LOGGER.debug("lanetag_klipper: device on %s: %s", port, exc)
            usb = None
        return usb or (old_usb if port == old_port else None)

    def _restate_kept(self, key, path):
        """A port kept as a plain /dev/tty path (before usbport: names)
        is kept again by a name that survives the boot order; a usbport:
        port kept before its device was (0.15) gets its device added."""
        record = self._reader_record or {}
        kept = record.get(key, "")
        if not path:
            return
        if kept.startswith(USBPORT):
            now = resolve_port(kept)
            if not record.get(key + "_usb") and now and \
                    os.path.realpath(now) == os.path.realpath(path):
                self._save_reader_record(**{key: kept})
            return
        if not kept.startswith("/dev/tty"):
            return
        stable = stable_path(path)
        if stable != kept and os.path.realpath(kept) == os.path.realpath(path):
            self._save_reader_record(**{key: stable})

    def _first_search(self, key):
        """True while an install from before 0.15 has its one-time search
        (on every USB-serial port) for the reader or the scale to do."""
        record = self._reader_record
        if record is None or not self._old_install or record.get(key) == "done":
            return False
        if key == "search":
            return not self._reader_device()
        return not self._scale_device()

    # A kept port with nothing plugged in it: the device moved? -------------

    def _moved_candidates(self, key):
        """For a kept usbport: port (not one the config names) that is
        empty now: the free ports on other sockets with the same device."""
        record = self._reader_record or {}
        if (key == "device" and self.device) or (key == "scale_device" and self.scale_device != "auto"):
            return []
        kept = record.get(key, "")
        if not kept.startswith(USBPORT):
            return []
        excluded = self._reader_excluded() if key == "device" else list(self.excluded_ports)
        other = record.get("scale_device" if key == "device" else "device", "")
        if other and other != "none":
            excluded.append(other)
        try:
            return moved_ports(kept, record.get(key + "_usb"), excluded)
        except Exception as exc:
            LOGGER.debug("lanetag_klipper: looking for a moved %s: %s", key, exc)
            return []

    def _moved_port(self, key):
        """The one port the kept device was moved to, "" when there isn't
        exactly one (two alike devices need a pick) or it was tried."""
        ports = self._moved_candidates(key)
        if len(ports) != 1:
            return ""
        kept = (self._reader_record or {}).get(key, "")
        return "" if (kept, ports[0]) in self._moved_tried else ports[0]

    def _keep_moved(self, key, kept, port, description):
        saved = self._save_reader_record(**{key: port})
        LOGGER.info("lanetag_klipper: %s moved from %s to %s", description, kept, port)
        self._post(self.gcode.respond_info, "NFC: %s moved to another USB socket%s"
                   % (description, _kept(port, saved)))

    def _open_moved_reader(self):
        """The reader on the socket it was moved to, else None."""
        port = self._moved_port("device")
        if not port:
            return None
        kept = self._reader_record["device"]
        try:
            reader = open_reader(
                self.reader_type, port, self.baud, self.ccid_match,
                lambda uid: decoders.mifare_keysets(uid, self.settings),
                self._reader_excluded())
        except Exception as exc:
            # Not the reader after all (another device of the same kind):
            # left alone from now on.
            self._moved_tried.add((kept, port))
            LOGGER.info("lanetag_klipper: the reader kept on %s is not on %s: %s", kept, port, exc)
            return None
        self._keep_moved("device", kept, port, reader.describe())
        return reader

    def _moved_hint(self):
        """For a kept port with nothing plugged in it: what to do."""
        if self.device:
            return ""
        kept = (self._reader_record or {}).get("device", "")
        if not kept.startswith(USBPORT) or resolve_port(kept):
            return ""
        alike = self._moved_candidates("device")
        if len(alike) > 1:
            return ("; nothing is plugged in at its kept port %s, and %d ports have the same kind"
                    " of device (%s): pick the reader with NFC_FIND_READER"
                    % (kept, len(alike), ", ".join(alike)))
        return ("; nothing is plugged in at its kept port %s (moved to another USB socket?"
                " pick it with NFC_FIND_READER)" % kept)

    def _reader_device(self):
        """The reader's port: device: in the config, else the kept one."""
        return self.device or (self._reader_record or {}).get("device", "")

    def _scale_device(self):
        """The scale bridge's port, "" to search, or "none"."""
        if self.scale_device != "auto":
            return self.scale_device
        return (self._reader_record or {}).get("scale_device", "")

    def _device_source(self, role):
        if role == "scale":
            if self.scale_device != "auto":
                return "config"
            return "saved" if (self._reader_record or {}).get("scale_device") else ""
        if self.device:
            return "config"
        return "saved" if (self._reader_record or {}).get("device") else ""

    def _unnamed_hint(self):
        """For a search that found nothing: ports it left alone."""
        if self._reader_device():
            return ""
        excluded = self._reader_excluded()
        scale = self._scale_device()
        if scale and scale != "none":
            excluded.append(scale)      # the scale bridge, closed while no reader is open
        try:
            ports = unnamed_ports(excluded)
        except Exception:
            return ""
        if not ports:
            return ""
        return ("; not probed: %s (a USB serial chip could be anything: pick the reader's"
                " port with NFC_FIND_READER)" % ", ".join(ports))

    def _run_find_job(self, reader):
        """Tries the port NFC_FIND_READER or the ports endpoint asked for.
        Returns the tag reader (a new one when the port had it)."""
        with self._find_lock:
            job = self.find_job
            if job is None or job["state"] != "queued":
                return reader
            job["state"] = "running"
        port, role = job["port"], job["role"]
        message, ok = "", False
        try:
            if job["forget"]:
                if role == "scale":
                    self._save_reader_record(scale_device=None, scale_search="done")
                    self._drop_scale_bridge()
                    self._bridge_closed()
                    message, ok = "forgot the scale bridge's port", True
                else:
                    self._save_reader_record(device=None, search="done")
                    if reader is not None and not self.device:
                        reader.close()
                        reader = None
                        self._drop_scale_bridge()
                        self._bridge_closed()
                        self._post(self._reader_changed, "searching", "", "looking for the reader")
                    message, ok = "forgot the reader's port", True
            elif role == "scale":
                bridge = self._scale_bridge
                if bridge is not None and os.path.realpath(bridge.path) == os.path.realpath(port):
                    found = bridge
                else:
                    if reader is not None and os.path.realpath(reader_port(reader) or "") == os.path.realpath(port):
                        raise ReaderError("%s is the tag reader" % port)
                    found = open_scale_bridge(port, self.baud)
                    if found is None:
                        raise ReaderError("no LaneTag Bridge with a scale on %s" % port)
                    self._drop_scale_bridge()
                    self._bridge_closed()
                    self._scale_bridge = found
                    self._bridge_opened(found)
                kept = stable_path(port)
                saved = self._save_reader_record(scale_device=kept, scale_search="done")
                message, ok = "scale on %s%s" % (found.describe(), _kept(kept, saved)), True
            else:
                if reader is not None and os.path.realpath(reader_port(reader) or "") == os.path.realpath(port):
                    found = reader
                else:
                    bridge = self._scale_bridge
                    if bridge is not None and os.path.realpath(bridge.path) == os.path.realpath(port):
                        raise ReaderError("%s is the scale bridge" % port)
                    found = open_reader(
                        self.reader_type, port, self.baud, self.ccid_match,
                        lambda uid: decoders.mifare_keysets(uid, self.settings))
                    if reader is not None:
                        reader.close()
                        self._drop_scale_bridge()
                        self._bridge_closed()
                    reader = found
                    self._scale_search_at = 0.
                    if self._scale_bridge is None:
                        self._bridge_opened(reader)
                    self._post(self._reader_changed, "connected", reader.describe(), "",
                               reader_details(reader))
                kept = stable_path(port)
                saved = self._save_reader_record(device=kept, search="done")
                message, ok = "%s%s" % (found.describe(), _kept(kept, saved)), True
        except ReaderError as exc:
            message = str(exc)
        except Exception as exc:
            LOGGER.exception("lanetag_klipper: trying %s failed", port)
            message = str(exc)
        with self._find_lock:
            job.update(state="done" if ok else "failed", message=message)
        self._post(self._find_done, job)
        return reader

    def _find_done(self, job):
        self.gcode.respond_info("NFC: %s%s" % ("" if job["state"] == "done" else "nothing found: ",
                                               job["message"]))

    def _reader_excluded(self):
        """Ports the tag reader search skips: the configured ones, and the
        scale's bridge while it is open."""
        ports = list(self.excluded_ports)
        if self._scale_bridge is not None:
            ports.append(self._scale_bridge.path)
        return ports

    def _drop_scale_bridge(self):
        if self._scale_bridge is not None:
            self._scale_bridge.close()
            self._scale_bridge = None

    def _arrange_scale(self, reader):
        """Reader thread: find the scale when the tag reader has none. A
        bridge without a reader chip that is the tag reader makes way for a
        real reader found next to it, and stays on as the scale; a reader
        that is not a bridge gets a scale bridge from another port.
        Returns the tag reader."""
        if (not self.use_scale or self.scale_device == "none" or self._scale_bridge is not None
                or time.monotonic() < self._scale_search_at):
            return reader
        chipless = bridge_without_reader(reader)
        if not chipless and getattr(reader, "scale_capable", lambda: False)():
            return reader        # the reader's own bridge has the scale
        self._scale_search_at = time.monotonic() + self.SCALE_SEARCH_EVERY
        device = self._scale_device()
        generic = not device and self._first_search("scale_search")
        if chipless:
            if self._reader_device() or self.reader_type != "auto" or (device and resolve_port(device) != reader.path):
                return reader
            try:
                other = open_reader(
                    self.reader_type, "", self.baud, self.ccid_match,
                    lambda uid: decoders.mifare_keysets(uid, self.settings),
                    list(self.excluded_ports) + [reader.path], generic=generic)
            except ReaderError:
                if generic:
                    self._save_reader_record(scale_search="done")
                return reader
            if generic:
                self._save_reader_record(scale_search="done", device=stable_path(serial_port(other) or "") or None,
                                         scale_device=stable_path(reader.path))
            if bridge_without_reader(other):
                other.close()
                return reader
            LOGGER.info("lanetag_klipper: tag reader %s; scale on %s",
                        other.describe(), reader.describe())
            self._scale_bridge = reader
            self._bridge_opened(reader)
            self._post(self._reader_changed, "connected", other.describe(), "",
                       reader_details(other))
            self._post(self.gcode.respond_info, "NFC: scale on %s" % reader.describe())
            return other
        excluded = list(self.excluded_ports)
        path = getattr(reader, "path", None)
        if path:
            excluded.append(path)
        # A kept scale bridge moved to another USB socket is followed there.
        moved = "" if generic else self._moved_port("scale_device")
        bridge = open_scale_bridge(moved or device, self.baud, excluded, generic=generic)
        if moved:
            kept = self._reader_record["scale_device"]
            if bridge is not None:
                self._keep_moved("scale_device", kept, moved,
                                 "the scale bridge (%s)" % bridge.describe())
            else:
                self._moved_tried.add((kept, moved))
        elif bridge is not None and not generic:
            self._restate_kept("scale_device", bridge.path)
        if generic:
            self._save_reader_record(scale_search="done",
                                     scale_device=stable_path(bridge.path) if bridge is not None else None)
        if bridge is None:
            return reader
        LOGGER.info("lanetag_klipper: scale on %s", bridge.describe())
        self._scale_bridge = bridge
        self._bridge_opened(bridge)
        self._post(self.gcode.respond_info, "NFC: scale on %s" % bridge.describe())
        return reader

    # Scale (reader thread) --------------------------------------------------

    # How often the reader thread asks a Bluetooth bridge for the scales it
    # sees while none is connected (the scale page lists them).
    NEARBY_EVERY = 5.
    # Scale status reads the bridge may miss in a row before the scale counts
    # as gone.
    SCALE_MISSES = 3
    _scale_misses = 0

    def _bridge_opened(self, reader):
        """Reader thread, reader just opened: what the bridge is and its
        settings, for the scale page (None for other readers)."""
        bridge = getattr(reader, "bridge", None)
        if not bridge:
            self.bridge_info = None
            self.bridge_settings = None
            return
        flags = bridge.get("flags", 0)
        self.bridge_info = {
            "firmware": bridge.get("firmware"), "board": bridge.get("board"),
            "reader": bridge.get("reader"), "protocol": bridge.get("protocol"),
            "scale": bridge.get("scale", "off"),
            # The bridge's port, and whether it is there for its scale only
            # (a second device next to the tag reader).
            "port": getattr(reader, "path", None),
            "scale_only": reader is self._scale_bridge,
            # Firmware with the scale (0.2.0+), and with Bluetooth scales.
            "scale_capable": reader.scale_capable(),
            "bluetooth": bool(flags & 0x04),
        }
        self.bridge_settings = reader.bridge_settings()

    def _bridge_closed(self):
        self.scale.update(None)
        self._scale_misses = 0
        self.bridge_info = None
        self.bridge_settings = None
        self.scale_nearby = []

    # The scale source _scale_tick read last (a bridge, the Bluetooth scale).
    _scale_used = None

    def _scale_tick(self, reader):
        """Reader thread, after each poll: read the bridge's scale, run the
        scale commands waiting, and send a scanned spool's weight."""
        self._scale_used = reader
        status = None
        if self.use_scale and getattr(reader, "scale_status", None) is not None:
            status = reader.scale_status()
            # A bridge busy with its Bluetooth scale sometimes misses one
            # answer: keep the last status through a few misses, so the
            # scale page doesn't blink "no scale".
            if status is None and self.scale.status is not None and self._scale_misses < self.SCALE_MISSES:
                self._scale_misses += 1
                status = self.scale.status
            elif status is not None:
                self._scale_misses = 0
        self.scale.update(status)
        now = time.monotonic()
        if (status is not None and status.get("source") == "bluetooth"
                and status.get("state") != "connected" and now >= self._nearby_at):
            self._nearby_at = now + self.NEARBY_EVERY
            self.scale_nearby = reader.scale_nearby()
        elif status is not None and status.get("state") == "connected":
            self.scale_nearby = []
        with self._scale_lock:
            jobs, self._scale_jobs = self._scale_jobs, []
        for kind, arg, done in jobs:
            try:
                result = self._run_scale_job(reader, kind, arg)
            except (SpoolmanError, RegistryError) as exc:
                result = str(exc)
            self._note_revision()
            done(result)
        if self._reopen:
            self._reopen = False
            raise ReaderError("the bridge restarts with its new settings")
        if jobs:
            return
        scan = self.last
        if scan is not None and scan.outcome in ("prompt", "assigned") and self.scale.due(scan) is not None:
            self._weigh(scan)

    def _run_scale_job(self, reader, kind, arg):
        """Reader thread: one scale command. Returns "" or why it failed."""
        if kind == "settings":
            if getattr(reader, "set_bridge_settings", None) is None:
                return "the reader is not a LaneTag Bridge"
            error = reader.set_bridge_settings(arg)
            # The bridge restarts with them: the reader is opened again
            # once the jobs are answered.
            self._reopen = not error
            return error
        if kind == "pick":
            return self._pick_spool(arg)
        if kind == "bluetooth":
            return self._choose_bluetooth_scale(arg)
        if kind == "weigh":
            return self._weigh(self.last, manual=True)
        if kind == "current":
            return self._weigh(self._scale_target(), manual=True)
        if self.scale.status is None:
            return "the reader has no scale"
        if kind == "tare":
            return reader.scale_command({"tare": True})
        if kind == "calibrate":
            return reader.scale_command({"calibrate": arg})
        if kind in ("empty", "full"):
            return self._save_weight(self._scale_target(), kind)
        return "unknown scale command %s" % kind

    def _choose_bluetooth_scale(self, name):
        """Reader thread: the scale page picked the printer's Bluetooth
        scale (its name's start or its address; "" for the default). Kept
        with the reader's record."""
        if self.ble_scale is None:
            return "this printer's Bluetooth is not in use (%s)" % (
                "scale_bluetooth: off" if self.scale_bluetooth == "off" else self._no_bluetooth())
        if self.scale_name:
            return ("scale_name is set in [%s] (%s): change it there, or remove it to pick the scale here"
                    % (self.name, self.scale_name))
        self._save_reader_record(bluetooth_scale=name or None)
        self.ble_scale.set_wanted(name or BLUETOOTH_DEFAULT_NAME)
        return ""

    def _scale_target(self):
        """What the scale page's saves weigh: the spool picked there, unless
        a tag was scanned since."""
        pick, scan = self.scale_pick, self.last
        if pick is not None and (scan is None or pick.time >= scan.time):
            return pick
        return scan

    def _pick_spool(self, arg):
        """Reader thread: the spool to weigh, from Spoolman. arg: (spool id,
        label); id 0 forgets the pick."""
        spool_id, label = arg
        if not spool_id:
            self.scale_pick = None
            return ""
        if self.use_local and not self._spoolman_available():
            # Without Spoolman the number is a local spool's.
            try:
                record = self.registry.get(spool_id)
            except RegistryError as exc:
                return str(exc)
            self.scale_pick = PickedSpool(None, label, local=record)
            return ""
        if not self.use_spoolman:
            return "Spoolman is off"
        try:
            spool = self.spoolman.get_spool(spool_id)
        except SpoolmanError as exc:
            return str(exc)
        self.scale_pick = PickedSpool(spool, label)
        return ""

    def _save_weight(self, scan, what):
        """Reader thread: the settled weight on the pan as scan's empty or
        full spool weight in Spoolman (scale.plan_save)."""
        grams, why = self.scale.manual(scan)
        if grams is None:
            return why
        if not scan.spool:
            return self._save_local_weight(scan, what, grams)
        try:
            spool_patch, filament_patch, message = plan_save(what, grams, scan.spool)
        except ValueError as exc:
            return str(exc)
        spool = self.spoolman.patch_spool(scan.spool["id"], spool_patch)
        filament_id = (scan.spool.get("filament") or {}).get("id")
        if filament_patch and filament_id:
            spool["filament"] = self.spoolman.patch_filament(filament_id, filament_patch)
        scan.spool = spool
        message = "%s: %s (#%d)" % (spool_title(spool), message, spool["id"])
        self.scale.record(scan, grams, True, message, spool["id"])
        self._post(self._weighed, message, True)
        return ""

    def _save_local_weight(self, scan, what, grams):
        """Reader thread: _save_weight for a local spool."""
        record = scan.local
        try:
            spool_patch, filament_patch, message = plan_save(
                what, grams, record if record is not None else {"filament": {}})
        except ValueError as exc:
            return str(exc)
        record = self._local_record(scan)
        if filament_patch:
            # Another spool's save may have set the filament's value since.
            filament = record.get("filament") or {}
            filament_patch = dict((k, v) for k, v in filament_patch.items() if not filament.get(k))
        record = self.registry.update(record["id"], spool_patch, filament_patch)
        scan.local = record
        message = "%s: %s (local spool %s)" % (spool_title(record), message, record["id"])
        self.scale.record(scan, grams, True, message, record["id"])
        self._post(self._weighed, message, True)
        return ""

    def _weigh_local(self, scan, grams, manual):
        """Reader thread: _weigh for a local spool."""
        record = scan.local
        spool_id = record["id"] if record is not None else None
        try:
            patch = plan_measure(grams, record if record is not None else {"filament": {}})
            record = self._local_record(scan)
            record = self.registry.update(record["id"], patch)
        except (ValueError, RegistryError) as exc:
            message = "weight not kept: %s" % exc
            self.scale.record(scan, grams, False, message, spool_id)
            if manual:
                return message
            self._post(self._weighed, message, False)
            return ""
        scan.local = record
        left = local_view(record)["remaining_weight"]
        message = "weighed %d g: %s left of %s (local spool %s)" % (
            grams, "%d g" % round(left) if left is not None else "?", spool_title(record), record["id"])
        self.scale.record(scan, grams, True, message, record["id"])
        self._post(self._weighed, message, True)
        return ""

    def _weigh(self, scan, manual=False):
        """Reader thread: send the settled weight on the pan to Spoolman as
        scan's spool. Returns "" or why not (NFC_WEIGH)."""
        if manual:
            grams, why = self.scale.manual(scan)
            if grams is None:
                return why
        else:
            grams = self.scale.due(scan)
            if grams is None:
                return ""
        if not scan.spool:
            return self._weigh_local(scan, grams, manual)
        spool_id = scan.spool["id"]
        try:
            spool = self.spoolman.measure_spool(spool_id, grams)
        except SpoolmanError as exc:
            message = "weight not sent: %s" % exc
            self.scale.record(scan, grams, False, message, spool_id)
            if manual:
                return message      # NFC_WEIGH reports it
            self._post(self._weighed, message, False)
            return ""
        scan.spool = spool
        left = spool.get("remaining_weight")
        message = "weighed %d g: %s left of %s (#%d)" % (
            grams, "%d g" % round(left) if isinstance(left, (int, float)) else "?",
            spool_title(spool), spool_id)
        self.scale.record(scan, grams, True, message, spool_id)
        self._post(self._weighed, message, True)
        return ""

    def _weighed(self, message, ok):
        self.gcode.respond_info("NFC: %s" % message)
        self._signal(ok)

    def _fail_scale_jobs(self, why):
        with self._scale_lock:
            jobs, self._scale_jobs = self._scale_jobs, []
        for kind, arg, done in jobs:
            done(why)

    def _queue_scale_job(self, kind, arg, done):
        # The printer's Bluetooth scale works without a tag reader (a
        # LaneTag Station on Wi-Fi may be the reader).
        if self._thread is None or (self.reader_state != "connected" and self.ble_scale is None):
            raise self.printer.command_error("NFC: no reader connected")
        with self._scale_lock:
            self._scale_jobs.append((kind, arg, done))

    def _scale_job(self, kind, arg=None):
        """G-code: have the reader thread run a scale command and wait for
        it while the reactor keeps running."""
        completion = self.reactor.completion()
        self._queue_scale_job(kind, arg, lambda result: self.reactor.async_complete(completion, result))
        error = completion.wait(self.reactor.monotonic() + 15., "the reader did not answer")
        if error:
            raise self.printer.command_error("NFC: %s" % error)

    def _scale_action(self, kind, arg=None):
        """The scale endpoint: queue a command; its outcome shows in the
        endpoint's "action" (the page asks again)."""
        self._action_count += 1
        action = {"id": self._action_count, "action": kind, "state": "running", "message": ""}
        self.scale_action = action

        def done(result):
            def finish():
                action["state"] = "failed" if result else "done"
                action["message"] = result or ""
                if not result and kind in SAVE_KINDS:
                    # What went to Spoolman, for the page to show.
                    sent = (self.scale.summary() or {}).get("sent") or {}
                    action["message"] = sent.get("message", "")
            self._post(finish)
        self._queue_scale_job(kind, arg, done)
        return action

    def _tag_writer(self, session, tag):
        """Reader thread, card selected: write the waiting job onto it."""
        job = self._write_job
        if job is None:
            return None
        filament, _records = decoders.decode(tag, self.settings)
        result = {"job": job, "ok": False, "uid": tag.uid_hex}
        old_format = filament.fmt if filament is not None else None
        force = job.get("force", False)
        reason = tag_writer.refusal(tag, old_format, force)
        if reason:
            result["refused"] = reason
            return result
        replaced = old_format if force and tag_writer.replaces_vendor_data(old_format) else None
        try:
            plan = tag_writer.plan(tag, job["data"], job["format"], wipe=replaced is not None)
        except tag_writer.WriteRefused as exc:
            result["refused"] = str(exc)
            return result
        try:
            size = tag_writer.write_tag(session, tag, plan)
        except tag_writer.WriteFailed as exc:
            result["error"] = str(exc)
            return result
        LOGGER.info("lanetag_klipper: wrote %s (%s, %d bytes) to %s", job["data"].title(), plan.written,
                    size, tag.describe())
        result.update(ok=True, written=plan.written, note=plan.note, bytes=size, replaced=replaced)
        return result

    # Slot readers ---------------------------------------------------------
    # A platform with slot_reader (the Snapmaker U1) has a reader per slot
    # that is read on request (the printer asks when filament loads), not
    # polled: platform.open_reader(keysets) gives an object with
    # scan_slot(n); the results go to platform.slot_read(n, scan) and
    # platform.slot_empty(n, reason) on the reactor.

    def request_slot_scan(self, slot):
        with self._slot_cond:
            if slot not in self._slot_requests and slot != self._slot_busy:
                self._slot_requests.append(slot)
                self._slot_cond.notify()

    def slot_scan_pending(self, slot):
        with self._slot_cond:
            return slot in self._slot_requests or slot == self._slot_busy

    def _next_slot(self, timeout):
        """The slot thread's next job: ("read", slot) for a read the printer
        asked for, ("write", slot) for a waiting NFC_WRITE SLOT= that is due,
        or None after timeout. Reads go first."""
        with self._slot_cond:
            if not self._slot_requests and not self._stop.is_set():
                wait = timeout
                if self._slot_write_at is not None:
                    wait = max(0., min(wait, self._slot_write_at - time.monotonic()))
                if wait > 0:
                    self._slot_cond.wait(wait)
            if self._stop.is_set():
                return None
            if self._slot_requests:
                self._slot_busy = self._slot_requests.pop(0)
                return "read", self._slot_busy
            job = self._write_job
            if (job is not None and job.get("slot") is not None
                    and self._slot_write_at is not None
                    and time.monotonic() >= self._slot_write_at):
                self._slot_write_at = None
                return "write", job["slot"]
            return None

    def _slot_done(self):
        with self._slot_cond:
            self._slot_busy = None

    def _run_slots(self):
        platform = self.platform
        reader = None
        last_error = None
        keysets = lambda uid: decoders.mifare_keysets(uid, self.settings)
        while not self._stop.is_set():
            if reader is None:
                try:
                    reader = platform.open_reader(keysets)
                except Exception as exc:
                    if not isinstance(exc, ReaderError):
                        LOGGER.exception("lanetag_klipper: unexpected error opening the reader")
                    if str(exc) != last_error:
                        last_error = str(exc)
                        self._post(self._reader_changed, "searching", "", last_error)
                    # Requests can't be read; answer them so the printer
                    # does not wait forever.
                    with self._slot_cond:
                        waiting, self._slot_requests = self._slot_requests, []
                    for slot in waiting:
                        self._post(platform.slot_empty, slot, "reader not working")
                    self._stop.wait(self.retry_interval)
                    continue
                last_error = None
                self._post(self._reader_changed, "connected", reader.describe(), "",
                           reader_details(reader))
            work = self._next_slot(1.0)
            if work is None:
                continue
            kind, slot = work
            if kind == "write":
                try:
                    self._write_slot(reader, slot)
                except ReaderError as exc:
                    LOGGER.warning("lanetag_klipper: reader lost: %s", exc)
                    reader.close()
                    reader = None
                    self._post(self._reader_changed, "searching", "", str(exc))
                    self._retry_slot_write()
                except Exception:
                    LOGGER.exception("lanetag_klipper: slot write failed")
                    reader.close()
                    reader = None
                    self._retry_slot_write()
                continue
            try:
                if not self.enabled:
                    self._post(platform.slot_empty, slot, "NFC_DISABLE")
                    continue
                tag = None
                try:
                    for attempt in range(platform.scan_tries):
                        if self._stop.is_set():
                            break
                        tag = reader.scan_slot(slot)
                        if tag is not None and not tag.incomplete:
                            break
                        self._stop.wait(platform.scan_interval)
                except ReaderError as exc:
                    LOGGER.warning("lanetag_klipper: reader lost: %s", exc)
                    reader.close()
                    reader = None
                    self._post(self._reader_changed, "searching", "", str(exc))
                    self._post(platform.slot_empty, slot, "reader error")
                    continue
                except Exception:
                    LOGGER.exception("lanetag_klipper: slot read failed")
                    reader.close()
                    reader = None
                    self._post(platform.slot_empty, slot, "reader error")
                    continue
                if tag is None:
                    self._post(platform.slot_empty, slot, "")
                    continue
                scan = self._process(tag)
                self._post(platform.slot_read, slot, scan)
            finally:
                self._slot_done()
        if reader is not None:
            reader.close()

    def _write_slot(self, reader, slot):
        """Slot thread: one try at the waiting NFC_WRITE SLOT= job. The tag
        answers only while it faces the slot's coil, so a miss waits for the
        next try (the spool may be turned meanwhile) until the job times out."""
        job = self._write_job
        if job is None or job.get("slot") != slot:
            return
        reader.writer = self._tag_writer
        try:
            tag = reader.scan_slot(slot)
        finally:
            reader.writer = None
        if tag is not None and tag.write_result is not None:
            self._post(self._write_done, tag.write_result)
            if not tag.write_result.get("ok") and not tag.write_result.get("refused"):
                self._retry_slot_write()
            return
        if not job.get("missed"):
            job["missed"] = True
            self._post(self._slot_write_missed, job,
                       "the tag left the reader too soon" if tag is not None else "no tag answers")
        self._retry_slot_write()

    def _retry_slot_write(self):
        with self._slot_cond:
            if self._write_job is not None and self._write_job.get("slot") is not None:
                self._slot_write_at = time.monotonic() + max(self.platform.scan_interval, 0.5)
                self._slot_cond.notify()

    def _slot_write_missed(self, job, why):
        if job is not self._write_job or self._write is None:
            return
        message = ("%s at %s yet: turn the spool so its tag faces the reader"
                   % (why.capitalize(), self._slot_name(job["slot"])))
        self._write = dict(self._write, message=message)
        self.gcode.respond_info("NFC: %s" % message)

    def _slot_name(self, slot):
        label = getattr(self.platform, "slot_label", None)
        return (label(None, slot + 1) if label is not None else "slot %d" % (slot + 1)).lower()

    def _active_spool_method(self):
        """Moonraker offers spoolman_set_active_spool (it has a [spoolman] section and has
        registered the method), whether or not this module reads Spoolman itself."""
        methods = getattr(self.webhooks, "_remote_methods", None) or {}
        return SPOOLMAN_REMOTE_METHOD in methods

    def _spoolman_available(self):
        methods = getattr(self.webhooks, "_remote_methods", None) or {}
        return self.use_spoolman and SPOOLMAN_REMOTE_METHOD in methods

    def _wait_for_spoolman(self):
        """Worker thread: shortly after start-up, give Moonraker time to
        register its Spoolman method before a read skips Spoolman."""
        if not self.use_spoolman or self._ready_since is None:
            return self._spoolman_available()
        deadline = self._ready_since + SPOOLMAN_STARTUP_WAIT
        while not self._spoolman_available():
            if self._stop.is_set() or time.monotonic() >= deadline:
                return False
            self._stop.wait(SPOOLMAN_POLL)
        return True

    def _process(self, tag):
        """Decode a tag and find its spool (worker thread: a slot read, a
        network reader's scan or a QR label). A platform's after_lookup
        then runs before the printer sees the scan (the U1 links the tag
        to the spool in Spoolman so SpoolLink finds it)."""
        scan = self._lookup(tag)
        after = getattr(self.platform, "after_lookup", None)
        if after is not None:
            try:
                after(scan)
            except Exception:
                LOGGER.exception("lanetag_klipper: after_lookup failed")
        return scan

    def _lookup(self, tag):
        filament, records = decoders.decode(tag, self.settings, self.disabled_formats)
        scan = Scan(tag, filament, records)
        LOGGER.info("lanetag_klipper: read %s -> %s", tag.describe(),
                    filament.as_dict() if filament else "no filament data")
        if not self._wait_for_spoolman():
            scan.spoolman_note = "" if not self.use_spoolman else "Spoolman not configured"
            scan.lookup_failed = True
            self._lookup_local(scan)
            return scan
        try:
            # A spool ID on the tag may come from another app (OpenSpool
            # phone apps write timestamps there), so a miss falls back to
            # the tag's UID.
            spool_id = filament.spool_id if filament is not None else None
            if spool_id and 0 < spool_id < MAX_SPOOLMAN_ID:
                try:
                    scan.spool = self.spoolman.get_spool(spool_id)
                except SpoolmanError as exc:
                    LOGGER.info("lanetag_klipper: tag spool ID %s: %s", spool_id, exc)
            # QR codes have no UID to look up.
            if scan.spool is None and tag.uid:
                scan.spool = self.spoolman.find_spool_by_uid(tag.uid_hex)
            if scan.spool is None and self.match_filament and filament is not None:
                # Only a single match is taken; bind_card_uid then records
                # this tag on it, so the next scan finds it by UID.
                matches = self.spoolman.find_spools_by_filament(filament)
                if len(matches) == 1:
                    scan.spool = matches[0]
                elif matches:
                    scan.spoolman_note = "%d spools match (%s); pick it in Spoolman" % (
                        len(matches), ", ".join(str(s["id"]) for s in matches))
                    return scan
            if scan.spool is None and self.auto_create and filament is not None \
                    and filament.material:
                scan.spool, assumed = self._new_spool(
                    filament, tag.uid_hex, tag_format(tag.kind, filament))
                scan.spoolman_note = ", ".join(filter(None, ("added to Spoolman", assumed)))
            elif scan.spool is None:
                scan.spoolman_note = "not in Spoolman"
        except SpoolmanError as exc:
            scan.spoolman_note = str(exc)
            scan.lookup_failed = True
            LOGGER.warning("lanetag_klipper: %s", exc)
        return scan

    def _new_spool(self, filament, uid, fmt):
        """Worker thread: add filament to Spoolman as a new spool. Returns
        the spool and a note when its weight is a guess: AFC refuses a spool
        without a weight, so with AFC an unknown one is a full 1 kg."""
        default = None
        # Not every AFC object is AFC (Zmod's own panel has one): the platform knows.
        if self.lane_data_producer() == "AFC" and not getattr(
                self.printer.lookup_object("AFC", None), "disable_weight_check", False):
            default = ASSUMED_WEIGHT
        spool = self.spoolman.create_spool(filament, uid, fmt, default)
        guessed = default and not filament.weight \
            and not (spool.get("filament") or {}).get("weight")
        return spool, "%d g assumed" % default if guessed else ""

    def _lookup_local(self, scan):
        """Worker thread, no Spoolman: the tag's local spool. A tag with a
        material and none yet gets one when it is weighed. A random UID (new
        on every read) names no spool and gets none."""
        if not self.use_local or scan.is_qr or not scan.uid or random_uid(scan.uid):
            return
        try:
            scan.local = self.registry.find_by_uid(scan.uid)
        except RegistryError as exc:
            LOGGER.warning("lanetag_klipper: local spools: %s", exc)
            return
        finally:
            self._note_revision()
        scan.local_new = scan.local is None and scan.filament is not None \
            and bool(scan.filament.material)

    def _note_revision(self):
        if self.registry.revision is not None:
            self.registry_revision = self.registry.revision

    def _local_record(self, scan):
        """Reader thread: scan's local spool, added from the tag's data if
        it has none yet."""
        if scan.local is None:
            scan.local = self.registry.create(scan.filament, scan.uid, scan.tag_format)
            scan.local_new = False
        return scan.local

    # Reactor side ---------------------------------------------------------

    def _reader_changed(self, state, name, error, details=None):
        previous = self.reader_state
        self.reader_state = state
        self.reader_name = name or self.reader_name
        if details is not None:
            self.reader_details = details
        self.reader_error = error
        if state == "connected":
            self.gcode.respond_info("NFC: %s connected" % name)
        elif previous == "connected":
            self.gcode.respond_info("NFC: reader disconnected (%s)" % error)
        else:
            LOGGER.info("lanetag_klipper: %s", error)

    def _printing(self):
        stats = self.printer.lookup_object("print_stats", None)
        if stats is None:
            return False
        state = stats.get_status(self.reactor.monotonic()).get("state")
        return state in ("printing", "paused")

    def _handle_scan(self, scan, run_gcode=None, slot=None, messages=None):
        """Show the prompt for a scan, or assign it to slot straight away
        when the reader names one (a reader fixed to a slot). run_gcode is
        given when called from a G-code command (NFC_TEST_SCAN), where
        run_script would deadlock. Returns what happened: "prompt",
        "assigned", "disabled", "printing", "no_data", "no_slot" or
        "error"; messages collects what a direct assignment reported.
        Beeps (or runs scan_gcode / scan_error_gcode) on the outcome."""
        outcome = self._route_scan(scan, run_gcode, slot, messages)
        scan.outcome = outcome
        if outcome != "disabled":
            self._signal(outcome in ("prompt", "assigned"), run_gcode)
        return outcome

    def _signal(self, good, run_gcode=None):
        """A beep for a read (good) or a failed one, or the configured
        G-code instead."""
        script = self.scan_gcode if good else self.scan_error_gcode
        if script:
            try:
                (run_gcode or self.gcode.run_script)(script)
            except Exception as exc:
                self.gcode.respond_info("NFC: %s failed: %s"
                                        % ("scan_gcode" if good else "scan_error_gcode", exc))
            return
        if good:
            self.beeper.beep(self.beep_frequency, self.beep_duration)
        else:
            self.beeper.beep(self.beep_error_frequency, self.beep_error_duration)

    def _route_scan(self, scan, run_gcode, slot, messages):
        self.last = scan
        if not self.enabled:
            return "disabled"
        if self._printing() and not self.scan_while_printing:
            self.gcode.respond_info("NFC: read %s (ignored while printing)" % scan.title())
            return "printing"
        if not scan.has_filament_data() and scan.spool is None:
            self.gcode.respond_info(
                "NFC: %s has no filament data%s. NFC_DUMP shows what was read."
                % (scan.source(), (" (Spoolman: %s)" % scan.spoolman_note) if scan.spoolman_note else ""))
            return "no_data"
        slots = self._slots()
        if slot is not None:
            return self._assign_direct(scan, slot, slots, run_gcode, messages)
        if len(slots["slots"]) <= 1:
            self._assign_outside_command(scan, 1, run_gcode)
            return "assigned"
        self.pending = scan
        self._slots_before = {n: s["loaded"] for n, s in slots["slots"].items()}
        self._show_prompt(scan, slots)
        return "prompt"

    # Slots ----------------------------------------------------------------

    def _slots(self):
        """{"toolchanger", "current", "presence",
        "slots": {n: {"material", "color", "loaded"}}, ...} from the platform."""
        return self.platform.slots()

    def _lane_slot(self, lane):
        """The slot a producer's lane name stands for, or None. The platform
        knows its producer's names first (AFC lanes on Kiln); otherwise
        lane<n> is slot n, and T<n> or E<n> (Creator 5, zmod_afclite) slot
        n + 1."""
        lane = str(lane or "").strip()
        find = getattr(self.platform, "lane_slot", None)
        slot = find(lane) if find is not None else None
        if slot is None:
            match = re.match(r"^(?:lane(\d+)|[TtEe](\d+))$", lane)
            if match:
                slot = int(match.group(1)) if match.group(1) else int(match.group(2)) + 1
        if slot is None or slot not in self._slots()["slots"]:
            return None
        return slot

    def _slot_label(self, slots, n):
        return self.platform.slot_label(slots, n)

    def _lane_name(self, slots, n):
        """The producer's name for slot n (what NFC_ASSIGN LANE= takes): AFC's lane
        name, zmod_afclite's E<n-1>, else lane<n>."""
        find = getattr(self.platform, "lane_name", None)
        return find(slots, n) if find is not None else "lane%d" % n

    # Prompt ---------------------------------------------------------------

    def _prompt(self, line):
        self.gcode.respond_raw("// action:" + line.replace("\n", " "))

    def _screen_active(self, eventtime=None):
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        return bool(self._screen_holder(eventtime))

    def _screen_holder(self, eventtime=None):
        """The client whose lease is live and that the status names, or ""."""
        if eventtime is None:
            eventtime = self.reactor.monotonic()
        live = dict((c, order) for c, (until, order) in self._leases.items() if eventtime < until)
        if not live:
            return ""
        if NATIVE_SCREEN in live:
            return NATIVE_SCREEN
        return max(live, key=live.get)

    def _show_prompt(self, scan, slots=None, keep_deadline=False, eventtime=None):
        slots = slots or self._slots()
        self._qr_prompt = False      # this prompt replaces the camera one
        self._choices = {
            "hint": self._slot_hint(slots),
            "create_spool": bool(scan.spool is None and scan.filament is not None
                                 and scan.filament.material and self._spoolman_available()),
            "slots": [{"slot": n, "label": self._slot_label(slots, n),
                       "lane": self._lane_name(slots, n),
                       "material": slots["slots"][n]["material"]
                       if str(slots["slots"][n]["material"]).upper() not in UNSET_MATERIALS else "",
                       "color": slots["slots"][n]["color"],
                       "loaded": bool(slots["slots"][n]["loaded"])}
                      for n in sorted(slots["slots"])],
        }
        if self._screen_active(eventtime):
            # The screen draws its own picker from get_status()["choices"].
            if self.prompt_open:
                self._prompt("prompt_end")
            self.prompt_open = False
        else:
            self._show_web_prompt(scan, slots)
        if not keep_deadline:
            self._prompt_deadline = (self.reactor.monotonic() + self.prompt_timeout
                                     if self.prompt_timeout else None)
        if self._timer is not None:
            self.reactor.update_timer(self._timer, self.reactor.monotonic() + INSERT_POLL)

    def _slot_hint(self, slots):
        hint = "Choose the %s" % self.platform.slot_word(slots)
        if self.assign_on_insert and slots["presence"]:
            hint += ", or insert the filament into an empty one"
        return hint

    def _show_web_prompt(self, scan, slots):
        clean = lambda text: str(text).replace("|", "/")
        self._prompt("prompt_begin NFC: %s" % clean(scan.title()))
        details = []
        color = scan.color()
        if color:
            details.append("#" + color)
        if scan.filament is not None and scan.filament.nozzle_temp:
            details.append("%d C" % scan.filament.nozzle_temp)
        if scan.spool is not None:
            details.append("Spoolman spool %d" % scan.spool["id"])
        elif scan.spoolman_note:
            details.append(scan.spoolman_note)
        if scan.filament is not None:
            details.append(scan.filament.fmt + (" QR code" if scan.is_qr else " tag"))
        self._prompt("prompt_text %s" % clean(" - ".join(details)))
        self._prompt("prompt_text %s" % self._slot_hint(slots))
        numbers = sorted(slots["slots"])
        for index, n in enumerate(numbers):
            if index % 4 == 0:
                self._prompt("prompt_button_group_start")
            slot = slots["slots"][n]
            label = self._slot_label(slots, n)
            if slot["material"] and slot["material"].upper() not in UNSET_MATERIALS:
                label += ": " + slot["material"]
            style = "primary" if not slot["loaded"] else "secondary"
            self._prompt("prompt_button %s|NFC_ASSIGN SLOT=%d|%s" % (clean(label), n, style))
            if index % 4 == 3 or index == len(numbers) - 1:
                self._prompt("prompt_button_group_end")
        if self._choices["create_spool"]:
            self._prompt("prompt_footer_button Add to Spoolman|NFC_CREATE_SPOOL|info")
        self._prompt("prompt_footer_button Cancel|NFC_CANCEL|error")
        self._prompt("prompt_show")
        self.prompt_open = True

    def _close_prompt(self):
        if self.prompt_open:
            self._prompt("prompt_end")
        self.prompt_open = False
        self.pending = None
        self._choices = None
        self._prompt_deadline = None
        if self._timer is not None:
            self.reactor.update_timer(self._timer, self.reactor.NEVER)

    def _tick(self, eventtime):
        """While a prompt is open: time it out, and assign the spool to a
        slot that filament was just inserted into."""
        if self.pending is None:
            return self.reactor.NEVER
        if self._prompt_deadline is not None and eventtime > self._prompt_deadline:
            self.gcode.respond_info("NFC: no slot chosen for %s" % self.pending.title())
            self._close_prompt()
            return self.reactor.NEVER
        if not self.prompt_open and not self._screen_active(eventtime):
            # The screen that drew the picker went away: fall back to the web
            # prompt, keeping the time left.
            self._show_prompt(self.pending, keep_deadline=True, eventtime=eventtime)
        if self.assign_on_insert:
            slots = self._slots()
            if slots["presence"]:
                for n, slot in sorted(slots["slots"].items()):
                    if slot["loaded"] and not self._slots_before.get(n, True):
                        scan = self.pending
                        self._close_prompt()
                        self._assign_outside_command(scan, n)
                        return self.reactor.NEVER
                self._slots_before = {n: s["loaded"] for n, s in slots["slots"].items()}
        return eventtime + INSERT_POLL

    # Assignment -----------------------------------------------------------

    def _assign_direct(self, scan, slot_number, slots, run_gcode=None, messages=None):
        """Assign without a prompt, for a reader fixed to one slot."""
        messages = messages if messages is not None else []

        def respond(message):
            messages.append(message)
            self.gcode.respond_info(message)

        if slot_number not in slots["slots"]:
            respond("NFC: %s is for %s %d, which this printer does not have"
                    % (scan.source(), "toolhead" if slots["toolchanger"] else "slot",
                       slot_number))
            return "no_slot"
        try:
            self._assign(scan, slot_number, respond, run_gcode or self.gcode.run_script)
        except Exception as exc:
            respond("NFC: %s" % exc)
            return "error"
        return "assigned"

    def _assign_outside_command(self, scan, slot_number, run_gcode=None):
        """Assign from a reactor callback rather than a G-code command."""
        try:
            self._assign(scan, slot_number, self.gcode.respond_info,
                         run_gcode or self.gcode.run_script)
        except Exception as exc:
            self.gcode.respond_info("NFC: %s" % exc)

    def _assign(self, scan, slot_number, respond, run_gcode=None):
        """Write a scanned spool into a slot. run_gcode is
        run_script_from_command inside G-code commands and run_script from
        reactor callbacks."""
        run_gcode = run_gcode or self.gcode.run_script_from_command
        slots = self._slots()
        if slot_number not in slots["slots"]:
            raise self.printer.command_error("NFC: there is no slot %d" % slot_number)
        label = self._slot_label(slots, slot_number)
        self.platform.assign(scan, slot_number, slots, label, respond, run_gcode)

    def _lane_info(self, scan, material, color):
        """What lane_data gets about a scanned spool in a slot."""
        info = {"material": material, "color": color, "name": scan.title(),
                "uid": scan.uid if scan.tag.uid else ""}
        if scan.spool is not None:
            filament = scan.spool.get("filament") or {}
            info["spool_id"] = scan.spool["id"]
            info["vendor"] = (filament.get("vendor") or {}).get("name")
            info["nozzle_temp"] = filament.get("settings_extruder_temp")
            info["bed_temp"] = filament.get("settings_bed_temp")
            info["filament_id"] = orca_filament_id(scan.spool)
        if scan.filament is not None:
            info["vendor"] = info.get("vendor") or scan.filament.brand
            info["nozzle_temp"] = info.get("nozzle_temp") or scan.filament.nozzle_temp
            info["bed_temp"] = info.get("bed_temp") or scan.filament.bed_temp
        return info

    @staticmethod
    def _lane_data_mode(config):
        """auto: write lane_data only where no producer does (lane-status-spec:
        a tag reader hands its data to the producer); always: write it anyway;
        off: never. True and False are auto and off."""
        value = str(config.get("lane_data", "auto")).strip().lower()
        value = {"true": "auto", "yes": "auto", "on": "auto", "1": "auto",
                 "false": "off", "no": "off", "0": "off"}.get(value, value)
        if value not in LANE_DATA_MODES:
            raise config.error("[lanetag_klipper] lane_data must be one of %s, not %r"
                               % (", ".join(LANE_DATA_MODES), value))
        return value

    def lane_data_producer(self):
        """What writes this printer's lane_data from its own slots (AFC, Zmod,
        zmod_afcplus, Kiln's kiln_lanes), or None where nothing does."""
        producer = getattr(self.platform, "lane_data_producer", None)
        return producer() if producer is not None else None

    def _native_writer(self):
        """HelixScreen while its native LaneTag support holds the screen lease: it
        writes the lanes' records itself."""
        return "HelixScreen" if self._screen_holder() == NATIVE_SCREEN else None

    def _write_lane_data(self, slot_number, info):
        if self.lane_data is None:
            return
        if self.lane_data_mode == "auto":
            producer = self.lane_data_producer() or self._native_writer()
            if producer is not None:
                # The spool went to the producer (SET_SPOOL_ID, the slot's
                # color and material), which writes the record.
                if producer != self._yielded_to:
                    self._yielded_to = producer
                    LOGGER.info("lanetag_klipper: %s writes lane_data; LaneTag for Klipper leaves it alone"
                                " (lane_data: always writes it anyway)", producer)
                return
        pa = self._lane_pa(slot_number, info.get("spool_id"))
        if pa is None:
            self.lane_data.write_later(slot_number, info)
        else:
            self.lane_data.write_later(slot_number, info, pa=pa)

    def _slot_head(self, slot_number):
        """The head a slot feeds (pa_slot_head), or None where the platform does not say."""
        slot_head = getattr(self.platform, "pa_slot_head", None)
        try:
            return slot_head(slot_number) if slot_head is not None else None
        except Exception:
            return None

    def _lane_pa(self, slot_number, spool_id):
        """While pa_override is on: a function giving the pressure advance keys of the
        slot's lane record (lane-status-spec REFERENCE section 7), called at each write
        so a value looked up meanwhile is the one written; a spool not looked up yet is
        looked up, and its record follows (publish_lane_pa). Else None."""
        pa = getattr(self, "pressure_advance", None)
        if pa is None or not hasattr(self.lane_data, "write_pa"):
            return None
        self._lane_pa_slots[slot_number] = spool_id
        head = self._slot_head(slot_number)
        if pa.lane_fields(spool_id, head) is None:
            return None
        if spool_id and not pa.known(spool_id):
            pa.prefetch(spool_id)
        return lambda: pa.lane_fields(spool_id, head)

    def publish_lane_pa(self, spool_id=None):
        """On the reactor: spool_id's stored pressure advance changed (None: every
        slot's, after NFC_PA_SETUP); the lane records LaneTag for Klipper wrote for
        it get the new keys."""
        pa = getattr(self, "pressure_advance", None)
        if self.lane_data is None or pa is None or not hasattr(self.lane_data, "write_pa"):
            return
        if spool_id is not None and not pa.owns_pressure_advance():
            return
        for slot_number, held in sorted(self._lane_pa_slots.items()):
            if not held or (spool_id is not None and held != spool_id):
                continue
            fields = pa.lane_fields(held, self._slot_head(slot_number))
            if fields is None:      # pa_override is off now: the keys go
                fields = dict((key, LANE_REMOVE) for key in LANE_PA_KEYS)
            self.lane_data.write_pa_later(slot_number, held, fields)

    def _set_active_spool(self, spool_id):
        """Returns False when Moonraker could not be told (it registers the method a moment after
        Klipper starts, and only with [spoolman])."""
        try:
            self.webhooks.call_remote_method(SPOOLMAN_REMOTE_METHOD, spool_id=spool_id)
        except Exception as exc:
            LOGGER.info("lanetag_klipper: could not set the active spool: %s", exc)
            return False
        return True

    def _in_background(self, fn, *args):
        def run():
            try:
                fn(*args)
            except SpoolmanError as exc:
                LOGGER.warning("lanetag_klipper: %s", exc)
        thread = threading.Thread(target=run, name="lanetag_klipper spoolman")
        thread.daemon = True
        thread.start()

    def _wait_background(self, fn, *args):
        """Run a blocking Spoolman call on a thread while the reactor keeps
        running, and return its result (inside a G-code command)."""
        completion = self.reactor.completion()

        def run():
            try:
                result = (fn(*args), None)
            except Exception as exc:
                result = (None, exc)
            self.reactor.async_complete(completion, result)

        thread = threading.Thread(target=run, name="lanetag_klipper spoolman")
        thread.daemon = True
        thread.start()
        result, error = completion.wait(self.reactor.monotonic() + 40.,
                                        (None, SpoolmanError("Spoolman did not answer")))
        if error is not None:
            raise self.printer.command_error("NFC: %s" % error)
        return result

    # G-code commands ------------------------------------------------------

    def cmd_NFC_ASSIGN(self, gcmd):
        scan = self.pending
        if scan is None:
            raise gcmd.error("NFC: no scanned tag is waiting for a slot; scan it again")
        lane = gcmd.get("LANE", None)
        if lane is not None:
            # lane_tags' assign (lane-status-spec section 2.4): the
            # producer's lane name.
            slot = self._lane_slot(lane)
            if slot is None:
                raise gcmd.error("NFC: there is no lane %r here" % lane)
        else:
            slot = gcmd.get_int("SLOT", minval=1)
        self._close_prompt()
        self._assign(scan, slot, gcmd.respond_info)

    def cmd_NFC_CANCEL(self, gcmd):
        self._close_prompt()

    def cmd_NFC_PROMPT(self, gcmd):
        self._prompt_last()

    def _prompt_last(self):
        """NFC_PROMPT and the prompt endpoint: the last scan waits for a slot again."""
        if self.last is None:
            raise self.printer.command_error("NFC: no tag has been scanned yet")
        self.pending = self.last
        slots = self._slots()
        self._slots_before = {n: s["loaded"] for n, s in slots["slots"].items()}
        self._show_prompt(self.last, slots)

    def cmd_NFC_SCREEN(self, gcmd):
        """A printer screen takes over the slot prompt for LEASE seconds and
        renews it while it runs; when the lease ends, the web prompt is back."""
        self._set_screen(gcmd.get("CLIENT", "screen"),
                         gcmd.get_float("LEASE", 90., minval=0., maxval=3600.))

    def _set_screen(self, client, lease):
        """Shared by NFC_SCREEN and the lanetag_klipper/screen endpoint. A screen that
        renews its lease every few minutes calls the endpoint, so the renewal
        does not show up in the Mainsail or Fluidd console."""
        client = str(client).strip()[:40] or "screen"
        now = self.reactor.monotonic()
        # Leases are kept per client, so one client never ends or takes another's.
        # helixscreen-native wins while it lasts: an old lanetag-helixscreen
        # without the native check keeps its lease but is not named, so it draws
        # no second picker.
        self._leases = dict((c, v) for c, v in self._leases.items() if now < v[0])
        if lease <= 0.:
            self._leases.pop(client, None)
        else:
            self._lease_count += 1
            self._leases[client] = (now + lease, self._lease_count)
            if self.prompt_open and self.pending is not None:
                # A web prompt already up moves to the screen.
                self._prompt("prompt_end")
                self.prompt_open = False
        if self.pending is not None and self._timer is not None:
            self.reactor.update_timer(self._timer, now)

    def cmd_NFC_CREATE_SPOOL(self, gcmd):
        scan = self._create_spool()
        gcmd.respond_info("NFC: added Spoolman spool %d (%s)%s" % (
            scan.spool["id"], scan.title(),
            ", " + scan.spoolman_note if scan.spoolman_note else ""))

    def _create_spool(self):
        """NFC_CREATE_SPOOL and the create_spool endpoint: add the waiting (or last)
        scan's filament to Spoolman as a new spool. Returns the scan."""
        error = self.printer.command_error
        scan = self.pending or self.last
        if scan is None or scan.filament is None or not scan.filament.material:
            raise error("NFC: the last tag has no filament data to add")
        if scan.spool is not None:
            raise error("NFC: the tag is already Spoolman spool %d" % scan.spool["id"])
        if not self._spoolman_available():
            raise error("NFC: Spoolman is not configured in Moonraker")
        scan.spool, scan.spoolman_note = self._wait_background(
            self._new_spool, scan.filament, scan.uid, scan.tag_format)
        if self.pending is scan:
            self._show_prompt(scan)
        return scan

    def cmd_NFC_STATUS(self, gcmd):
        # reader_name keeps the last reader's name while none is connected
        reader = self.reader_name if self.reader_state == "connected" else ""
        lines = ["NFC reader: %s%s" % (reader or self.reader_state,
                                       "" if self.enabled else " (disabled)")]
        if self.reader_state != "connected" and self.reader_error:
            lines.append("  %s" % self.reader_error)
        self.beeper.find()
        lines.append("Beep: %s" % self.beeper.describe())
        for problem in list(getattr(self, "migration", [])) + self.platform.status_lines():
            lines.append("  %s" % problem)
        if self.lane_data_mode == "off":
            lines.append("lane_data: off")
        elif self.lane_data_mode == "always":
            lines.append("lane_data: always written by LaneTag for Klipper")
        else:
            producer = self.lane_data_producer() or self._native_writer()
            lines.append("lane_data: %s" % ("written by %s; LaneTag for Klipper hands the spool to it" % producer
                                             if producer else "written by LaneTag for Klipper (no producer here)"))
        pa_line = self.pressure_advance.status_line()
        if pa_line:
            if getattr(self.platform, "pa_hooks", None) is None:
                pa_line += ("\n  This printer has no pressure advance calibration"
                            " LaneTag for Klipper can read")
            lines.append(pa_line)
        scale_line = self.scale.describe()
        if scale_line:
            lines.append(scale_line)
        bridge = self._scale_bridge
        if bridge is not None:
            lines.append("  on %s" % bridge.describe())
        bluetooth_line = self._bluetooth_line()
        if bluetooth_line:
            lines.append(bluetooth_line)
        if self.last is not None:
            age = time.time() - self.last.time
            lines.append("Last scan (%s), %ds ago: %s" % (self.last.source(), age, self.last.title()))
        if self._qr_process is not None:
            lines.append("Looking for a QR label with the camera")
        if self.pending is not None:
            lines.append("Waiting for a slot for %s" % self.pending.title())
        lines.append("Formats: " + ", ".join(
            name for name in decoders.FORMAT_NAMES if name not in self.disabled_formats))
        keys = ["%s (%s)" % (k.split("_")[0].title(), "config" if k in self.settings else "built in")
                for k in ("bambu_key", "creality_key", "snapmaker_key")]
        lines.append("Vendor keys: " + ", ".join(keys))
        gcmd.respond_info("\n".join(lines))

    def cmd_NFC_DUMP(self, gcmd):
        scan = self.last
        if scan is None:
            raise gcmd.error("NFC: no tag has been scanned yet")
        lines = ["Tag: %s (%s)" % (scan.tag.describe(), scan.tag.reader)]
        if scan.tag.sector_keys:
            lines.append("Sectors opened: " + ", ".join(
                "%d=%s" % item for item in sorted(scan.tag.sector_keys.items())))
        if scan.is_qr:
            lines.append("QR text: %s" % scan.tag.memory.decode("utf-8", "replace")[:300])
        for record in [] if scan.is_qr else scan.records:
            if record.is_uri():
                lines.append("NDEF URI: %s" % record.uri())
            elif record.is_text() or record.mime in ("application/json", "text/plain"):
                lines.append("NDEF %s: %s" % (record.mime or "text", record.text()[:200]))
            else:
                lines.append("NDEF %r: %d bytes" % (record.mime or record.type, len(record.payload)))
        if scan.filament is not None:
            for key, value in sorted(scan.filament.as_dict().items()):
                lines.append("  %s: %s" % (key, value))
        else:
            lines.append("No known filament format")
        if scan.spool is not None:
            lines.append("Spoolman spool %d: %s" % (scan.spool["id"], spool_title(scan.spool)))
        elif scan.spoolman_note:
            lines.append("Spoolman: %s" % scan.spoolman_note)
        if gcmd.get_int("RAW", 0):
            memory = scan.tag.memory or scan.tag.ndef or b""
            for offset in range(0, len(memory), 16):
                lines.append("%04X: %s" % (offset, memory[offset:offset + 16].hex(" ")))
        gcmd.respond_info("\n".join(lines))

    def cmd_NFC_RESCAN(self, gcmd):
        slot = gcmd.get_int("SLOT", None, minval=1)
        gcmd.respond_info(self._read_again(slot))

    def _read_again(self, slot=None):
        """NFC_RESCAN and the rescan endpoint. slot: one slot reader (U1), else all."""
        if getattr(self.platform, "slot_reader", False):
            done = self.platform.rescan(None if slot is None else [slot - 1])
            return "NFC: reading %s again" % (
                ", ".join("toolhead %d" % (c + 1) for c in done) or "nothing (no toolhead loaded)")
        self._rescan.set()
        return "NFC: reading the tag on the reader again"

    def cmd_NFC_TEST_SCAN(self, gcmd):
        """Run a made-up tag through decoding, Spoolman lookup and the prompt,
        to try the plugin before a reader is attached."""
        uid_text = gcmd.get("UID", "04A1B2C3D4E5F6")
        uid = bytes.fromhex(normalize_uid(uid_text) or "04A1B2C3D4E5F6")
        text = gcmd.get("TEXT", "")
        spool = gcmd.get_int("SPOOL", 0)
        if spool:
            text = "SPOOL:%d" % spool
        message = text_message(text) if text else b""
        tag = Tag(uid, TECH_ISO14443A, KIND_TYPE2, type2_image(message, uid),
                  sak=0x00, reader="NFC_TEST_SCAN")
        scan = self._wait_background(self._process, tag)
        if not gcmd.get("UID", ""):
            scan.made_up_uid = True     # never linked to the spool in Spoolman
        self._handle_scan(scan, self.gcode.run_script_from_command)

    # Camera QR labels ----------------------------------------------------

    def cmd_NFC_QR_SCAN(self, gcmd):
        if self._qr_process is not None:
            raise gcmd.error("NFC: already looking for a QR label")
        if self._printing() and not self.scan_while_printing:
            raise gcmd.error("NFC: QR scanning is off while printing (scan_while_printing)")
        seconds = gcmd.get_float("TIME", self.qr_scan_time, minval=1., maxval=120.)
        command = [sys.executable, "-m", "lanetag.camera", "--url", self.qr_url,
                   "--time", "%g" % seconds, "--width", str(self.qr_width), "--nice", "19",
                   "--verbose", "--save-dir", QR_FRAMES_DIR,
                   "--decoder", self.qr_decoder] + self.platform.qr_args()
        if self.qr_ffmpeg:
            command += ["--ffmpeg", self.qr_ffmpeg]
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (PACKAGE_DIR, env.get("PYTHONPATH")) if p)
        try:
            process = subprocess.Popen(command, cwd=PACKAGE_DIR, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE)
        except OSError as exc:
            raise gcmd.error("NFC: could not start the camera scan: %s" % exc)
        self._qr_process = process
        self._qr_error = ""
        # A printer screen holding the lease shows the scan itself (its QR
        # button turns into Stop QR): no second dialog on top of it.
        if not self._screen_active():
            self._prompt("prompt_begin NFC: QR label")
            self._prompt("prompt_text Hold the spool's QR label up to the camera (%d s)" % seconds)
            self._prompt("prompt_footer_button Cancel|NFC_QR_CANCEL|error")
            self._prompt("prompt_show")
            self._qr_prompt = True
        gcmd.respond_info("NFC: looking for a QR label for %d s" % seconds)
        thread = threading.Thread(target=self._qr_wait, args=(process, seconds),
                                  name="lanetag_klipper camera")
        thread.daemon = True
        thread.start()

    def _qr_wait(self, process, seconds):
        """Wait for the camera process, then decode and look up its text
        like a tag (worker thread)."""
        try:
            out, err = process.communicate(timeout=seconds + 60.)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = process.communicate()
        result = {}
        for line in reversed(out.decode("utf-8", "replace").splitlines()):
            try:
                result = json.loads(line)
                break
            except ValueError:
                continue
        for line in err.decode("utf-8", "replace").splitlines():
            if line.startswith(("frame ", "decoder: ")):
                LOGGER.info("lanetag_klipper: camera %s", line)
        if not result:
            message = err.decode("utf-8", "replace").strip().splitlines()
            LOGGER.warning("lanetag_klipper: camera scan failed: %s", err.decode("utf-8", "replace"))
            result = {"error": "camera scan failed%s" % (": " + message[-1] if message else "")}
        scan = None
        if "text" in result:
            tag = Tag(b"", TECH_CAMERA, KIND_QR, result["text"].encode("utf-8"), reader="camera")
            scan = self._process(tag)
        self._post(self._qr_done, process, scan, result.get("error"))

    def _qr_done(self, process, scan, error):
        if process is not self._qr_process:
            return                   # cancelled
        self._qr_process = None
        if self._qr_prompt:
            self._prompt("prompt_end")
            self._qr_prompt = False
        if scan is not None:
            self._handle_scan(scan)
            return
        self.gcode.respond_info("NFC: %s" % error)
        self._qr_error = error[:1].upper() + error[1:]
        if self._screen_active():
            return                   # the screen shows qr_error itself
        # Say so on the screen too, where the scan was started.
        self._prompt("prompt_begin NFC: QR label")
        self._prompt("prompt_text %s" % (error[:1].upper() + error[1:]).replace("|", "/"))
        self._prompt("prompt_text Hold the label still, close to the camera and well lit")
        self._prompt("prompt_footer_button Try again|NFC_QR_SCAN|primary")
        self._prompt("prompt_footer_button Close|NFC_QR_CANCEL|secondary")
        self._prompt("prompt_show")
        self._qr_prompt = True

    def _kill_qr(self):
        process, self._qr_process = self._qr_process, None
        if process is not None:
            try:
                process.kill()
            except OSError:
                pass

    def cmd_NFC_QR_CANCEL(self, gcmd):
        if self._qr_process is None:
            if self._qr_prompt:          # the "nothing found" prompt
                self._prompt("prompt_end")
                self._qr_prompt = False
            else:
                gcmd.respond_info("NFC: not looking for a QR label")
            return
        self._kill_qr()
        if self._qr_prompt:
            self._prompt("prompt_end")
            self._qr_prompt = False
        gcmd.respond_info("NFC: stopped looking for a QR label")

    def cmd_NFC_WRITE(self, gcmd):
        message = self._start_write(
            gcmd.get_int("SPOOL", 0, minval=0),
            {"material": gcmd.get("MATERIAL", ""), "color": gcmd.get("COLOR", None),
             "brand": gcmd.get("BRAND", ""), "name": gcmd.get("NAME", ""),
             "nozzle_temp": gcmd.get_int("NOZZLE_TEMP", 0, minval=0),
             "bed_temp": gcmd.get_int("BED_TEMP", 0, minval=0),
             "weight": gcmd.get_int("WEIGHT", 0, minval=0)},
            gcmd.get("FORMAT", tag_writer.FORMAT_AUTO),
            gcmd.get_float("TIMEOUT", 60., minval=5., maxval=600.),
            bool(gcmd.get_int("FORCE", 0, minval=0, maxval=1)),
            gcmd.get_int("SLOT", 0, minval=0))
        gcmd.respond_info(message)

    def _start_write(self, spool_id, fields, fmt, timeout, force=False, slot=0):
        """NFC_WRITE and the write endpoint: write a Spoolman spool (spool_id) or the
        given fields (material, color, brand, name, nozzle_temp, bed_temp, weight)
        onto the next tag held to the reader. force overwrites vendor data on an
        NTAG or ISO 15693 tag (Elegoo, Anycubic, ...). With slot readers (U1)
        slot (1-based) names the reader whose spool's tag is written. Returns
        the message to show."""
        error = self.printer.command_error
        slot_reader = getattr(self.platform, "slot_reader", False)
        if slot_reader:
            count = getattr(self.platform, "slot_count", 4)
            if not slot or slot > count:
                word = getattr(self.platform, "slot_word", None)
                raise error("NFC: give SLOT=1..%d, the %s whose spool's tag to write"
                            % (count, word(None) if word is not None else "slot"))
            if self._printing():
                raise error("NFC: not while printing")
            if not self.enabled:
                raise error("NFC: scanning is disabled (NFC_ENABLE)")
        elif slot:
            raise error("NFC: SLOT= is only for printers with a reader in each slot")
        if self.reader_state != "connected":
            raise error("NFC: no reader is connected")
        fmt = str(fmt or tag_writer.FORMAT_AUTO).strip().lower()
        if fmt not in tag_writer.FORMATS:
            raise error("NFC: FORMAT must be one of %s" % ", ".join(tag_writer.FORMATS))
        spool = None
        if spool_id:
            if not self._spoolman_available():
                raise error("NFC: Spoolman is not configured in Moonraker")
            spool = self._wait_background(self.spoolman.get_spool, spool_id)
            data = tag_writer.SpoolData.from_spoolman(spool)
        else:
            material = str(fields.get("material") or "").strip()
            if not material:
                raise error("NFC: give SPOOL=<id> or MATERIAL=")
            if fields.get("color") and normalize_color(fields["color"]) is None:
                # Written without it, the tag would say less than asked.
                raise error("NFC: color must be RRGGBB (or #RGB), not %r" % fields["color"])
            data = tag_writer.SpoolData(
                material=material, color=fields.get("color"),
                brand=fields.get("brand") or "", name=fields.get("name") or "",
                nozzle_temp=fields.get("nozzle_temp") or 0,
                bed_temp=fields.get("bed_temp") or 0,
                weight=fields.get("weight") or 0)
        self._end_write(None)
        self._write_job = {"data": data, "format": fmt, "spool": spool, "force": force,
                           "slot": slot - 1 if slot_reader else None}
        self._write = {"state": "waiting", "title": data.title(), "format": fmt,
                       "spool": spool_id or None, "timeout": timeout, "force": force,
                       "slot": slot if slot_reader else None,
                       "message": "Hold a tag to the reader"}
        self._write_timer = self.reactor.register_timer(
            self._write_timeout, self.reactor.monotonic() + timeout)
        if slot_reader:
            where = self._slot_name(slot - 1)
            self._write["message"] = "Writing the tag at %s" % where
            with self._slot_cond:
                self._slot_write_at = time.monotonic()
                self._slot_cond.notify()
            return "NFC: writing %s to the tag at %s (%ds)" % (data.title(), where, timeout)
        self._rescan.set()           # a tag already on the reader is written too
        return "NFC: hold a tag to the reader to write %s (%ds)" % (data.title(), timeout)

    def cmd_NFC_WRITE_CANCEL(self, gcmd):
        if self._cancel_write():
            gcmd.respond_info("NFC: tag write cancelled")

    def _cancel_write(self):
        if self._write_job is None:
            return False
        self._end_write("failed", "Cancelled")
        return True

    def _end_write(self, state, message=""):
        self._write_job = None
        self._slot_write_at = None
        if self._write_timer is not None:
            self.reactor.unregister_timer(self._write_timer)
            self._write_timer = None
        if state is not None and self._write is not None:
            self._write = dict(self._write, state=state, message=message)

    def _write_timeout(self, eventtime):
        self._write_timer = None
        if self._write_job is not None:
            self._end_write("failed", "No tag was written in time")
            self.gcode.respond_info("NFC: no tag was written in time")
        return self.reactor.NEVER

    def _write_done(self, result):
        job = result.get("job")
        if job is None or job is not self._write_job:
            return
        if result.get("ok"):
            message = "Wrote %s" % result["written"]
            if result.get("replaced"):
                message += " over the tag's %s data" % result["replaced"]
            if result.get("note"):
                message += " (left out: %s)" % result["note"]
            self._end_write("done", message)
            self._write["written"] = result["written"]
            self.gcode.respond_info("NFC: %s to tag %s" % (message, result.get("uid", "")))
            self._signal(True)
            if job.get("slot") is not None:
                self._after_slot_write(job["slot"])
            return
        if job.get("slot") is not None:
            # A slot holds one spool: a refused tag stays refused.
            if result.get("refused"):
                message = "%s." % result["refused"]
                self._end_write("failed", message)
            else:
                message = ("Writing failed: %s. Trying again; keep the spool still"
                           % result.get("error", "unknown error"))
                self._write = dict(self._write, message=message)
            self.gcode.respond_info("NFC: %s" % message)
            self._signal(False)
            return
        if result.get("refused"):
            message = "%s. Hold another tag to the reader." % result["refused"]
        else:
            message = ("Writing failed: %s. Take the tag away and hold it to the reader"
                       " again." % result.get("error", "unknown error"))
        self._write = dict(self._write, message=message)
        self.gcode.respond_info("NFC: %s" % message)
        self._signal(False)

    def _after_slot_write(self, slot):
        """A slot's tag was written: let a loaded head read it again so it
        shows the new filament."""
        after = getattr(self.platform, "after_write", None)
        if after is None:
            return
        try:
            after(slot)
        except Exception as exc:
            self.gcode.respond_info("NFC: reading the new tag failed: %s" % exc)

    def cmd_NFC_WEIGH(self, gcmd):
        self._scale_job("weigh")

    def cmd_NFC_SCALE_SAVE(self, gcmd):
        what = gcmd.get("WHAT", "current").lower()
        if what not in SAVE_KINDS:
            raise gcmd.error("NFC: WHAT must be empty, full or current")
        self._scale_job(what)

    def cmd_NFC_SCALE_TARE(self, gcmd):
        self._scale_job("tare")
        gcmd.respond_info("NFC: scale zeroed")

    def cmd_NFC_SCALE_CALIBRATE(self, gcmd):
        grams = gcmd.get_float("GRAMS", above=0.)
        self._scale_job("calibrate", grams)
        gcmd.respond_info("NFC: scale calibrated with %g g" % grams)

    def cmd_NFC_ENABLE(self, gcmd):
        self.enabled = True
        gcmd.respond_info("NFC: scanning enabled")

    def cmd_NFC_DISABLE(self, gcmd):
        self.enabled = False
        self._close_prompt()
        gcmd.respond_info("NFC: scanning disabled")

    # Network readers ----------------------------------------------------
    #
    # Klipper webhooks endpoints, which Moonraker publishes as
    # http://<printer>:7125/printer/lanetag_klipper/<name> (and, for network
    # readers from before the rename, /printer/ff_nfc/<name>). Handlers run on the reactor and
    # must answer at once, except that create_spool and write SPOOL= wait for Spoolman
    # with the reactor running (_wait_background), as gcode/script waits for G-code;
    # an exception other than command_error would shut Klipper down.

    def _endpoint(self, name):
        handler = getattr(self, "_ep_" + name)

        def run(web_request):
            try:
                result = handler(web_request)
            except self.printer.command_error:
                raise
            except Exception as exc:
                LOGGER.exception("lanetag_klipper: %s failed", name)
                raise self.printer.command_error("NFC: %s" % exc)
            web_request.send(result)
        return run

    def _slots_summary(self):
        slots = self._slots()
        return {
            "toolchanger": slots["toolchanger"],
            "current": slots["current"],
            "slots": [dict(slots["slots"][n], slot=n, label=self._slot_label(slots, n),
                           lane=self._lane_name(slots, n))
                      for n in sorted(slots["slots"])],
        }

    def _ep_info(self, web_request):
        data = {"plugin": NAME, "object": self.name, "api": API_VERSION,
                "contract": CONTRACT_VERSION, "enabled": self.enabled,
                "printing": self._printing(), "remote": self.remote_result,
                "pending": self.pending.summary() if self.pending is not None else None}
        data.update(self._slots_summary())
        return data

    def _ep_scan(self, web_request):
        """A tag read by a network reader. Decoding and the Spoolman lookup
        run on a thread, like a USB reader's; the outcome appears as
        printer.lanetag_klipper.remote under the returned id."""
        try:
            tag = tag_from_json(web_request.params)
        except RemoteError as exc:
            raise self.printer.command_error("NFC: %s" % exc)
        # A reader fixed to a slot names it; the scan then skips the prompt.
        slot = web_request.params.get("slot") or None
        if slot is not None and (not isinstance(slot, int) or slot < 1):
            raise self.printer.command_error("NFC: slot must be a slot number")
        if tag.incomplete:
            return {"accepted": False, "outcome": "incomplete"}
        scan_id = os.urandom(4).hex()
        LOGGER.info("lanetag_klipper: tag %s from %s (%s)", tag.uid_hex, tag.reader, scan_id)

        def run():
            try:
                scan = self._process(tag)
            except Exception as exc:
                LOGGER.exception("lanetag_klipper: network scan failed")
                self._post(self._remote_failed, scan_id, str(exc))
                return
            self._post(self._remote_done, scan_id, scan, slot)
        thread = threading.Thread(target=run, name="lanetag_klipper network scan")
        thread.daemon = True
        thread.start()
        return {"accepted": True, "id": scan_id}

    def _remote_done(self, scan_id, scan, slot=None):
        messages = []
        outcome = self._handle_scan(scan, slot=slot, messages=messages)
        self.remote_result = {"id": scan_id, "outcome": outcome, "scan": scan.summary(),
                              "spoolman": scan.spoolman_note, "slot": slot,
                              "message": " ".join(messages)}

    def _remote_failed(self, scan_id, error):
        self.remote_result = {"id": scan_id, "outcome": "error", "error": error}

    def _ep_assign(self, web_request):
        slot = web_request.get_int("slot")
        scan = self.pending
        if scan is None:
            raise self.printer.command_error("NFC: no scanned tag is waiting for a slot")
        messages = []
        self._close_prompt()
        self._assign(scan, slot, messages.append, self.gcode.run_script)
        for message in messages:
            self.gcode.respond_info(message)
        return {"message": " ".join(messages), "scan": scan.summary()}

    def _ep_cancel(self, web_request):
        self._close_prompt()
        return {}

    def _ep_screen(self, web_request):
        lease = web_request.get_float("lease", 90.)
        if not 0. <= lease <= 3600.:
            raise self.printer.command_error("NFC: lease must be 0 to 3600 seconds")
        self._set_screen(web_request.get_str("client", "screen"), lease)
        return {"screen": self._screen_holder()}

    # Endpoints for a printer screen (contract 1.0): what the NFC_* commands do, with
    # JSON parameters and nothing in the console.

    def _param(self, web_request, key, kind, minval=None, maxval=None):
        """An optional parameter of type kind (int, float or str), or None."""
        value = web_request.params.get(key)
        if value is None:
            return None
        if kind is float and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        if isinstance(value, bool) or not isinstance(value, kind):
            raise self.printer.command_error("NFC: %s must be a%s" % (
                key, {int: " whole number", float: " number", str: " string"}[kind]))
        if (minval is not None and value < minval) or (maxval is not None and value > maxval):
            raise self.printer.command_error("NFC: %s is out of range" % key)
        return value.strip() if kind is str else value

    def _spool_ref(self, value):
        """A Spoolman spool id from 12 or {"tracker": "spoolman", "id": "12"}
        (lane-status-spec section 6), or None."""
        if value is None:
            return None
        if isinstance(value, dict):
            if value.get("tracker") != "spoolman":
                raise self.printer.command_error("NFC: spool tracker %r is not supported"
                                                 % value.get("tracker"))
            value = value.get("id")
            if isinstance(value, str) and value.strip().isdigit():
                value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise self.printer.command_error("NFC: spool must be a Spoolman spool id")
        return value

    def _ep_consumed(self, web_request):
        """The screen put the waiting scan into a lane itself (a filament system
        LaneTag for Klipper does not drive): close the scan and bind the tag's UID
        to its spool, without touching the lane or lane_data. uid: the pending
        tag the screen means (refused when another tag is waiting by then);
        spool: bind to this Spoolman spool instead of the tag's own (an id or a
        spool ref); lane: the screen's lane name, for the log."""
        scan = self.pending
        if scan is None:
            raise self.printer.command_error("NFC: no scanned tag is waiting for a slot")
        uid = self._param(web_request, "uid", str)
        spool_id = self._spool_ref(web_request.params.get("spool"))
        lane = self._param(web_request, "lane", str)
        scan_uid = None if scan.is_qr else normalize_uid(scan.uid)
        if uid and normalize_uid(uid) != scan_uid:
            raise self.printer.command_error("NFC: tag %s is no longer the one waiting" % uid)
        self._close_prompt()
        spool = scan.spool
        bind = bool(scan_uid and self.bind_card_uid and self._spoolman_available()
                    and (spool_id or spool is not None))
        if bind:
            if spool_id and (spool is None or spool.get("id") != spool_id):
                def bind_other():
                    self.spoolman.bind_uid(self.spoolman.get_spool(spool_id), scan_uid,
                                           scan.tag_format)
                self._in_background(bind_other)
            elif not is_bound(spool, scan_uid):
                self._in_background(self.spoolman.bind_uid, spool, scan_uid, scan.tag_format)
        bound_spool = spool_id or (spool.get("id") if spool is not None else None)
        LOGGER.info("lanetag_klipper: %s went to %s on the screen (spool %s)",
                    scan.source(), lane or "a lane", bound_spool)
        return {"uid": scan_uid, "spool": bound_spool, "bind": bind}

    def _ep_rescan(self, web_request):
        return {"message": self._read_again(self._param(web_request, "slot", int, minval=1))}

    def _ep_prompt(self, web_request):
        self._prompt_last()
        return {"pending": self.pending.summary()}

    def _ep_create_spool(self, web_request):
        scan = self._create_spool()
        return {"spool": scan.spool["id"], "scan": scan.summary()}

    def _ep_pressure_advance(self, web_request):
        """lane-status-spec REFERENCE Part D 1.1 pressure_advance: a K a screen found for
        the spool on a head (its calibration or a tuner), kept where LaneTag for Klipper
        keeps measured values, so pa_override uses it. head, k (above 0, below 2);
        nozzle_mm and high_flow: the nozzle it was found on, refused when the head has
        another (unset: unknown, fits); source: "calibration", "tuned" or "user"
        (default); spool_ref: the spool it was found on, {"tracker": "spoolman"|"local",
        "id"}, refused when it is no longer the head's. Replies {"spool_ref"}: the spool
        that got it, null when the value went to the head's filament preset (no
        Spoolman, no local spool named)."""
        params = web_request.params
        head = self._param(web_request, "head", int, minval=0)
        k = self._param(web_request, "k", float)
        if head is None or k is None:
            raise self.printer.command_error("NFC: head and k are required")
        high_flow = params.get("high_flow")
        if high_flow is not None and not isinstance(high_flow, bool):
            raise self.printer.command_error("NFC: high_flow must be true or false")
        source = self._param(web_request, "source", str)
        if source is not None and source not in ("calibration", "tuned", "user"):
            raise self.printer.command_error("NFC: source must be calibration, tuned or user")
        pa = self.pressure_advance
        spool_id, local_id = self._pa_spool(head, params.get("spool_ref"))
        why = pa.nozzle_mismatch(head, self._param(web_request, "nozzle_mm", float, minval=0.05, maxval=3.),
                                 high_flow)
        if why:
            raise self.printer.command_error("NFC: %s" % why)
        try:
            entry = pa.plan_save(head, k, spool_id, local_id, source)
        except ValueError as exc:
            raise self.printer.command_error("NFC: %s" % exc)
        entry = self._wait_background(pa.save, entry)
        if entry["state"] != "saved":
            raise self.printer.command_error("NFC: pressure advance not saved: %s" % entry["message"])
        if entry.get("local"):
            return {"spool_ref": {"tracker": TRACKER, "id": entry["local"]}}
        if entry.get("spool"):
            return {"spool_ref": {"tracker": "spoolman", "id": str(entry["spool"])}}
        return {"spool_ref": None}

    def _pa_spool(self, head, ref):
        """(Spoolman spool id, local spool id) a pressure_advance K goes to: the head's
        Spoolman spool, which a spoolman ref must name. A local ref is taken while the
        head has no Spoolman spool: which local spool feeds a head is not known until
        the registry keeps lanes (spool_lane)."""
        held = self.platform.pa_head_spool(head) if self.pressure_advance.store == "spoolman" else None
        if ref is None:
            return held, None
        if not isinstance(ref, dict) or ref.get("tracker") not in ("spoolman", TRACKER) \
                or ref.get("id") in (None, ""):
            raise self.printer.command_error('NFC: spool_ref must be {"tracker": "spoolman" or "local", "id"}')
        spool_id = str(ref["id"]).strip()
        if ref["tracker"] == TRACKER:
            if held:
                raise self.printer.command_error("NFC: local spool %s is no longer on T%d (Spoolman spool %s is)"
                                                 % (spool_id, head, held))
            return None, spool_id
        if not spool_id.isdigit() or int(spool_id) < 1:
            raise self.printer.command_error("NFC: a Spoolman spool_ref id is a spool number")
        if held != int(spool_id):
            raise self.printer.command_error("NFC: spool %s is no longer on T%d (%s)" % (
                spool_id, head, "spool %s is" % held if held else "no spool is known there"))
        return held, None

    def _ep_write(self, web_request):
        param = lambda key, kind, **kw: self._param(web_request, key, kind, **kw)
        fields = {"material": param("material", str), "color": param("color", str),
                  "brand": param("brand", str), "name": param("name", str),
                  "nozzle_temp": param("nozzle_temp", int, minval=0),
                  "bed_temp": param("bed_temp", int, minval=0),
                  "weight": param("weight", int, minval=0)}
        timeout = param("timeout", float, minval=5., maxval=600.)
        force = web_request.params.get("force", False)
        if force not in (True, False, 0, 1):
            raise self.printer.command_error("NFC: force must be true or false")
        message = self._start_write(param("spool", int, minval=0), fields, param("format", str),
                                    60. if timeout is None else timeout, bool(force),
                                    param("slot", int, minval=0) or 0)
        return {"message": message, "write": self._write}

    def _ep_scale(self, web_request):
        """The scale page and screen: everything they show, and their
        commands (action: tare, calibrate + grams, empty, full, current,
        settings + settings). hold: seconds in which weights go only when
        asked (the page is open). A command's outcome comes back as
        "action" in later answers."""
        hold = self._param(web_request, "hold", float, minval=0., maxval=300.)
        if hold:
            self.scale.hold(hold)
        action = self._param(web_request, "action", str)
        if action:
            if action not in SCALE_ACTIONS:
                raise self.printer.command_error("NFC: action must be one of %s" % ", ".join(SCALE_ACTIONS))
            arg = None
            if action == "calibrate":
                arg = self._param(web_request, "grams", float, minval=1.)
                if arg is None:
                    raise self.printer.command_error("NFC: calibrate needs grams")
            elif action == "settings":
                arg = self._bridge_changes(web_request.params.get("settings"))
            elif action == "pick":
                spool_id = self._param(web_request, "spool", int, minval=0)
                if spool_id is None:
                    raise self.printer.command_error("NFC: pick needs spool (0 to forget the pick)")
                label = (self._param(web_request, "label", str) or "")[:40]
                arg = (spool_id, label)
            elif action == "bluetooth":
                # The printer's own Bluetooth scale: its name's start or its
                # address ("" for the default, ES-SNG01).
                arg = (self._param(web_request, "name", str) or "").strip()
                if len(arg) > 48:
                    raise self.printer.command_error("NFC: a scale name has 48 characters at most")
            self._scale_action(action, arg)
        return self._scale_view()

    def _ep_ports(self, web_request):
        """The USB serial ports and where the reader and the scale bridge
        are. port (with role reader or scale): try that port and keep it;
        forget (with role): forget the kept port. The outcome comes back as
        "find" in later answers."""
        port = self._param(web_request, "port", str)
        role = self._param(web_request, "role", str) or "reader"
        forget = web_request.params.get("forget") is True
        if port or forget:
            self._queue_find(port or "", role, forget)
        return self._ports_view()

    def _queue_find(self, port, role, forget):
        error = self.printer.command_error
        if role not in ("reader", "scale"):
            raise error("NFC: role must be reader or scale")
        if self._printing():
            raise error("NFC: not while printing")
        if self._device_source(role) == "config":
            raise error("NFC: %s in the [%s] section names the %s's port; remove it to pick one here"
                        % ("scale_device:" if role == "scale" else "device:", self.name,
                           "scale bridge" if role == "scale" else "reader"))
        if not forget and not port.startswith(("/dev/", "usb:")):
            raise error("NFC: port must be a /dev path or usb:<port>")
        with self._find_lock:
            if self.find_job is not None and self.find_job["state"] in ("queued", "running"):
                raise error("NFC: still trying %s" % self.find_job["port"])
            self._find_seq += 1
            self.find_job = {"id": self._find_seq, "port": port, "role": role, "forget": forget,
                             "state": "queued", "message": ""}
            job = dict(self.find_job)
        self._wake.set()
        return job

    # The ports as last listed, and how long a listing may take.
    _ports_listed = None
    PORTS_TIMEOUT = 10.

    def _list_ports(self):
        """list_ports() in a thread of its own: it goes through every
        process's open files, too slow for Klipper's main loop. While
        printing, the last listing is used again (no port can be picked
        then, and the scale page asks every few seconds)."""
        if self._ports_listed is None or not self._printing():
            completion = self.reactor.completion()
            excluded = self._reader_excluded()

            def run():
                try:
                    result = list_ports(excluded)
                except Exception:
                    LOGGER.exception("lanetag_klipper: listing the ports failed")
                    result = None
                self.reactor.async_complete(completion, result)

            thread = threading.Thread(target=run, name="lanetag_klipper ports")
            thread.daemon = True
            thread.start()
            ports = completion.wait(self.reactor.monotonic() + self.PORTS_TIMEOUT, None)
            if ports is not None:
                self._ports_listed = ports
        return [dict(entry) for entry in self._ports_listed or ()]

    def _ports_view(self):
        reader_path = self._reader_path()
        bridge = self._scale_bridge
        scale_path = bridge.path if bridge is not None else None
        ports = self._list_ports()
        for entry in ports:
            real = os.path.realpath(entry["path"])
            entry["role"] = ("reader" if reader_path and os.path.realpath(reader_path) == real
                             else "scale" if scale_path and os.path.realpath(scale_path) == real
                             else None)
            if entry["role"] == "scale":
                entry["excluded"] = False
        with self._find_lock:
            job = dict(self.find_job) if self.find_job is not None else None
        return {
            "ports": ports,
            "reader": {"device": self._reader_device(), "source": self._device_source("reader"),
                       "path": reader_path, "state": self.reader_state, "name": self.reader_name},
            "scale": {"device": "" if self._scale_device() == "none" else self._scale_device(),
                      "source": self._device_source("scale"), "path": scale_path},
            "find": job,
            "printing": self._printing(),
        }

    def _reader_path(self):
        details = getattr(self, "reader_details", None) or {}
        if self.reader_state != "connected":
            return None
        port = details.get("port") or ""
        return port if port.startswith(("/dev/", "usb:")) else None

    def cmd_NFC_FIND_READER(self, gcmd):
        role = "scale" if gcmd.get_int("SCALE", 0) else "reader"
        if gcmd.get_int("FORGET", 0):
            self._queue_find("", role, True)
            gcmd.respond_info("NFC: forgetting the %s's port" % role)
            return
        port = gcmd.get("PORT", "").strip()
        view = self._ports_view()
        if port:
            if port.isdigit():
                index = int(port)
                if not 1 <= index <= len(view["ports"]):
                    raise gcmd.error("NFC: no port %d (NFC_FIND_READER lists them)" % index)
                port = view["ports"][index - 1]["path"]
            job = self._queue_find(port, role, False)
            gcmd.respond_info("NFC: trying %s for the %s..." % (job["port"], role))
            return
        lines = ["NFC: USB serial ports:" if view["ports"] else "NFC: no USB serial ports"]
        for n, entry in enumerate(view["ports"], 1):
            notes = []
            if entry["role"]:
                notes.append("the %s" % entry["role"])
            elif entry["in_use"]:
                notes.append("open in another program")
            elif entry["excluded"]:
                notes.append("used by Klipper or named in the config")
            if entry["auto"]:
                notes.append("found by itself")
            name = entry["path"] if entry["stable"] == entry["path"] else "%s = %s" % (entry["path"], entry["stable"])
            lines.append("  %d: %s (%s)%s%s" % (
                n, name, entry["product"] or "%s:%s" % (entry["vid"], entry["pid"]),
                " - " if notes else "", ", ".join(notes)))
        for role_name in ("reader", "scale"):
            info = view[role_name]
            if info["device"]:
                lines.append("%s port: %s (%s)" % (role_name.capitalize(), info["device"],
                                                    "config" if info["source"] == "config" else "kept"))
        lines.append("NFC_FIND_READER PORT=<n> tries a port for the reader and keeps it"
                     " (SCALE=1: for the scale bridge); FORGET=1 forgets it")
        gcmd.respond_info("\n".join(lines))

    def _bridge_changes(self, changes):
        error = self.printer.command_error
        if not isinstance(changes, dict) or not changes:
            raise error("NFC: settings must be an object of bridge settings")
        if self._printing():
            raise error("NFC: not while printing (the bridge restarts with new settings)")
        for key, value in changes.items():
            kind = BRIDGE_SETTING_KEYS.get(key)
            if kind is None:
                raise error("NFC: %s is not a bridge setting the page changes" % key)
            if isinstance(value, bool) or not isinstance(value, kind):
                raise error("NFC: %s must be a %s" % (key, "GPIO number" if kind is int else "text"))
        return dict(changes)

    def _scale_view(self):
        scan = self._scale_target()
        last = None
        if scan is not None:
            spool = scan.spool or local_view(getattr(scan, "local", None)) or {}
            filament = spool.get("filament") or {}
            last = {
                "title": scan.title(), "uid": scan.uid, "time": scan.time,
                # Picked on the page or screen (its label: "T1", "Active
                # spool", ...), not scanned.
                "picked": scan.label if isinstance(scan, PickedSpool) else None,
                "spool_id": spool.get("id"),
                # "spoolman", or "local" for a local spool (registry.py);
                # None when the scan has neither yet.
                "tracker": "spoolman" if scan.spool else (TRACKER if spool else None),
                "local_new": bool(getattr(scan, "local_new", False)),
                "spoolman_note": scan.spoolman_note,
                "spool": dict((k, spool.get(k)) for k in (
                    "spool_weight", "initial_weight", "used_weight", "remaining_weight")) if spool else None,
                "filament": {"id": filament.get("id"), "name": filament.get("name"),
                             "weight": filament.get("weight"),
                             "spool_weight": filament.get("spool_weight")} if filament else None,
            }
        return {
            "reader": {"state": self.reader_state, "name": self.reader_name},
            "bridge": self.bridge_info,
            "settings": self.bridge_settings,
            "nearby": self.scale_nearby,
            "scale": self.scale.summary(),
            "bluetooth": self._bluetooth_view(),
            "options": {"enabled": self.use_scale, "auto_send": self.scale.auto_send,
                        "min_weight": self.scale.min_weight, "window": self.scale.window},
            "last": last,
            "action": self.scale_action,
            "printing": self._printing(),
        }

    def _bluetooth_hint(self):
        hint = getattr(self.platform, "bluetooth_hint", None)
        return hint() if hint is not None else None

    def _bluetooth_line(self):
        """NFC_STATUS: the printer's own Bluetooth scale, when the Scale:
        line doesn't already say it (not used, or no Bluetooth on a printer
        that could have it); None otherwise."""
        if not self.use_scale or self.scale_bluetooth == "off":
            return None
        ble = self.ble_scale
        if ble is None:
            hint = self._bluetooth_hint()
            return "Bluetooth scale: %s" % hint if hint else None
        if self._scale_used is ble and self.scale.status is not None:
            return None
        status = ble.tracker.status()
        text = "Bluetooth scale (this printer's): %s %s" % (status["device"], status["state"])
        if status.get("error"):
            text += " (%s)" % status["error"]
        if self._scale_used is not None and self._scale_used is not ble:
            text += "; not used while a LaneTag Bridge brings a scale"
        return text

    def _bluetooth_view(self):
        """For the scale page: the printer's own Bluetooth (None when it is
        off, or the printer has none and could not have)."""
        if not self.use_scale or self.scale_bluetooth == "off":
            return None
        name, name_from = self._bluetooth_name()
        ble = self.ble_scale
        if ble is None:
            hint = self._bluetooth_hint()
            if not hint:
                return None
            return {"available": False, "note": hint, "name": name, "name_from": name_from,
                    "state": "unavailable", "used": False}
        status = ble.tracker.status()
        unavailable = status["state"] == "unavailable"
        return {
            "available": not unavailable,
            "note": status.get("error", "") if unavailable else "",
            "state": status["state"], "device": status.get("device"), "address": status.get("address"),
            "family": status.get("family"), "error": status.get("error", ""),
            "can_tare": bool(status.get("can_tare")),
            # What it looks for, and where that comes from: config
            # (scale_name), saved (picked on this page) or default.
            "name": name, "name_from": name_from,
            # It is the scale shown (no LaneTag Bridge brings one).
            "used": self._scale_used is ble,
        }

    def _ep_write_cancel(self, web_request):
        return {"cancelled": self._cancel_write()}

    def get_status(self, eventtime):
        return {
            "contract": CONTRACT_VERSION,
            # LaneTag for Klipper sets pressure advance itself (pa_override on and
            # SET_PRESSURE_ADVANCE wrapped): a printer screen leaves PA alone.
            "pa_override": self.pressure_advance.owns_pressure_advance(),
            # Changes whenever a local spool changes (registry.py).
            "registry_revision": self.registry_revision,
            "enabled": self.enabled,
            "remote": self.remote_result,
            "reader": self.reader_name,
            "state": self.reader_state,
            "error": self.reader_error,
            "pending": self.pending is not None,
            "qr_scanning": self._qr_process is not None,
            # Why the last camera scan found nothing ("" once one starts),
            # for a printer screen that shows the scan without the prompt.
            "qr_error": self._qr_error,
            "last": self.last.summary() if self.last is not None else None,
            # The printer screen holding the slot prompt, and what it offers.
            "screen": self._screen_holder(eventtime),
            "choices": self._choices if self.pending is not None else None,
            # NFC_WRITE: state waiting|done|failed, title, format, message,
            # slot (slot readers: the slot being written, 1-based).
            "write": self._write,
            # Readers in the slots (Snapmaker U1): a spool is read as it
            # loads, and NFC_WRITE needs SLOT=.
            "slot_reader": bool(getattr(self.platform, "slot_reader", False)),
            # NFC_WRITE SLOT= writes a slot reader's tag (older versions
            # refused writes on slot readers).
            "slot_write": bool(getattr(self.platform, "slot_reader", False)),
            # Auto pressure advance results: the Spoolman field this printer
            # writes (pressure_advance.py), for LaneTag OrcaSync.
            "pressure_advance": self.pressure_advance.get_status(),
            # AFC backup lanes (runout.py): whether the export window may
            # offer them, and each lane's current backup.
            "backup_lanes": self.backup_lanes.get_status(),
            # The reader's scale (a LaneTag Bridge with one), None without:
            # source, state, device, grams, settled, sent (the last weight
            # sent to Spoolman: grams, ok, message, spool_id, time).
            "scale": self.scale.summary(),
            # Each head's spool where LaneTag keeps them (Snapmaker U1 on
            # Kiln OS: {"0".."3": id or None}), None elsewhere: for LaneTag
            # OrcaSync, whose lane records may lack them.
            "head_spools": self._head_spools(),
        }

    def _head_spools(self):
        head_spools = getattr(self.platform, "head_spools", None)
        return head_spools() if head_spools is not None else None


def merge_legacy_sections(config):
    """Settings left in a section with an old name ([ff_nfc] in user.cfg or
    local.cfg, [flsun_nfc] on the T1) still apply: each option this
    section doesn't set itself is copied in (and the old section's options
    count as used, so Klipper takes the section)."""
    fileconfig = getattr(config, "fileconfig", None)
    section = config.get_name() if hasattr(config, "get_name") else None
    if fileconfig is None or section is None:
        return []
    merged = []
    for legacy in LEGACY_NAMES:
        if legacy == section or not config.has_section(legacy):
            continue
        old = config.getsection(legacy)
        for option in old.get_prefix_options(""):
            value = old.get(option)
            if not fileconfig.has_option(section, option):
                fileconfig.set(section, option, value)
                merged.append(option)
        LOGGER.info("lanetag_klipper: settings from [%s] used: %s", legacy,
                    ", ".join(merged) or "none")
    return merged


def load_config(config, platform="zmod"):
    return LaneTagKlipper(config, device_platform(platform))
