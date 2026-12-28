"""The "snapmaker_u1" platform: answering Snapmaker's filament_detect from
the U1's built-in slot readers, against a fake Klipper."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lanetag import klipper_plugin  # noqa: E402
from lanetag.platforms import kiln, snapmaker_u1 as u1  # noqa: E402
from lanetag.readers import fm175xx  # noqa: E402
from lanetag.tag import Filament, Tag  # noqa: E402
from test_klipper_platform import (CommandError, FakeConfig, FakeGcode, FakePrinter,  # noqa: E402
                                   FakeWebhooks, text_tag)
from helpers import text_record, type2_tag  # noqa: E402
from lanetag import decoders  # noqa: E402
from test_plugin import FakeGcmd as PlainGcmd  # noqa: E402
from test_tag_writer import FakeSession, blank_ntag  # noqa: E402

INFO_STRUCT = {"VENDOR": "NONE", "MAIN_TYPE": "NONE", "SUB_TYPE": "NONE", "HOTEND_MIN_TEMP": 0,
               "HOTEND_MAX_TEMP": 0, "BED_TEMP": 0, "ALPHA": 0xFF, "RGB_1": 0xFFFFFF,
               "RGB_2": 0, "RGB_3": 0, "RGB_4": 0, "RGB_5": 0, "COLOR_NUMS": 1,
               "ARGB_COLOR": 0xFFFFFFFF, "MULTI_MODE": 0, "OFFICIAL": False, "SKU": 0,
               "CARD_UID": [], "CARD_TYPE": "NONE"}


class FakeDetect(object):
    """The parts of Snapmaker's filament_detect.py the platform uses, with
    its set handler's checks (paxx12 Extended Firmware v2.1.2)."""

    def __init__(self):
        self.state = [0, 0, 0, 0]
        self.info = [dict(INFO_STRUCT) for _ in range(4)]
        self.updates = []

    @property
    def _state(self):
        # filament_detect.py keeps its states in _state.
        return self.state

    def get_status(self, eventtime=None):
        return {"info": [dict(i) for i in self.info], "state": list(self.state)}

    def request_update_filament_info(self, channel):
        self.updates.append(channel)
        self.state[channel] = 1

    def _handle_filament_detect_set(self, web_request):
        try:
            channel = web_request.get_int("channel", None)
            if channel is None or not 0 <= channel < 4:
                raise web_request.error("bad channel")
            params = dict(web_request.get_dict("info", {}))
            info = dict(INFO_STRUCT)
            if "CARD_UID" in params:
                info["CARD_UID"] = [int(b) for b in params.pop("CARD_UID")]
            if "CARD_TYPE" in params:
                info["CARD_TYPE"] = str(params.pop("CARD_TYPE"))
            has_params = len(params) > 0
            for key in ("VENDOR", "MAIN_TYPE", "SUB_TYPE"):
                if key in params:
                    info[key] = str(params.pop(key))
            for key in ("HOTEND_MIN_TEMP", "HOTEND_MAX_TEMP", "BED_TEMP", "ALPHA", "RGB_1",
                        "RGB_2", "RGB_3", "RGB_4", "RGB_5", "MULTI_MODE", "SKU"):
                if key in params:
                    info[key] = int(params.pop(key))
            if params:
                raise web_request.error("unsupported fields: %s" % ", ".join(sorted(params)))
            info["OFFICIAL"] = has_params
            self.info[channel] = info
            self.state[channel] = 0
            web_request.send({"state": "success"})
        except Exception as exc:
            web_request.set_error(web_request.error(str(exc)))


class FakePrintTaskConfig(object):
    def __init__(self, types, spools=None):
        self.print_task_config = {"filament_type": list(types)}
        self.spools = list(spools or [0, 0, 0, 0])

    def get_status(self, eventtime=None):
        return {"filament_spool_id": list(self.spools)}


class FakeSensor(object):
    def __init__(self, present):
        self.present = present

    def get_status(self, eventtime):
        return {"filament_detected": self.present, "enabled": True}


def make_plugin(options=None):
    gcode, webhooks, detect = FakeGcode(), FakeWebhooks(), FakeDetect()
    objects = {"gcode": gcode, "webhooks": webhooks, "filament_detect": detect}
    for n in range(4):
        objects["filament_motion_sensor e%d_filament" % n] = FakeSensor(n in (0, 2))
    printer = FakePrinter(objects)
    plugin = klipper_plugin.load_config(FakeConfig(printer, dict(options or {})), "snapmaker_u1")
    plugin.platform.ready()
    return plugin, gcode, detect


def filament_tag(material="PLA", modifiers=(), color="2B3D64", **fields):
    tag = Tag(b"\x04\xDB\x3B\x3A\xD1\x2A\x81", "iso14443a", "type2", b"", sak=0x00)
    fil = Filament("OpenSpool", material=material, modifiers=list(modifiers), color=color, **fields)
    return tag, fil


class DetectInfoTest(unittest.TestCase):
    def test_plain_sticker_sends_uid_only(self):
        tag, _ = filament_tag()
        info = u1.detect_info(tag, None)
        self.assertEqual(info, {"CARD_UID": [0x04, 0xDB, 0x3B, 0x3A, 0xD1, 0x2A, 0x81],
                                "CARD_TYPE": "NTAG"})

    def test_filament_fields(self):
        tag, fil = filament_tag("PLA+", ["Silk"], "FF0000", brand="Sunlu", nozzle_min=200,
                                nozzle_max=230, bed_temp=60, extra_colors=["00FF00"])
        info = u1.detect_info(tag, fil)
        self.assertEqual((info["VENDOR"], info["MAIN_TYPE"], info["SUB_TYPE"]),
                         ("Sunlu", "PLA", "Silk"))
        self.assertEqual((info["HOTEND_MIN_TEMP"], info["HOTEND_MAX_TEMP"], info["BED_TEMP"]),
                         (200, 230, 60))
        self.assertEqual((info["RGB_1"], info["RGB_2"], info["ALPHA"]), (0xFF0000, 0x00FF00, 0xFF))

    def test_one_temperature_and_no_brand(self):
        tag, fil = filament_tag("PETG", nozzle_max=240)
        info = u1.detect_info(tag, fil)
        self.assertEqual(info["VENDOR"], "Generic")
        self.assertEqual((info["HOTEND_MIN_TEMP"], info["HOTEND_MAX_TEMP"]), (240, 240))
        self.assertNotIn("BED_TEMP", info)

    def test_no_subtype_is_basic(self):
        # as PAXX's OpenSpool reader fills it in; PLA+ loses its "+" and is Basic too
        for material in ("PETG", "PLA+"):
            tag, fil = filament_tag(material)
            self.assertEqual(u1.detect_info(tag, fil)["SUB_TYPE"], "Basic")

    def test_mifare_card_type(self):
        tag = Tag(b"\x80\xFD\xF6\x3E", "iso14443a", "mifare_classic", b"", sak=0x08)
        self.assertEqual(u1.detect_info(tag, None)["CARD_TYPE"], "M1")

    def test_incomplete_tag_sends_uid_only(self):
        tag, fil = filament_tag()
        tag.incomplete = True
        self.assertNotIn("MAIN_TYPE", u1.detect_info(tag, fil))


class PlatformTest(unittest.TestCase):
    def test_spoolman_and_auto_create_on_by_default(self):
        plugin, _, _ = make_plugin()
        self.assertTrue(plugin.use_spoolman)
        self.assertTrue(plugin.auto_create)
        self.assertIsNone(plugin.lane_data)
        plugin, _, _ = make_plugin({"spoolman": False, "spoolman_auto_create": False})
        self.assertFalse(plugin.use_spoolman)
        self.assertFalse(plugin.auto_create)

    def test_after_lookup_binds_found_spool(self):
        plugin, _, _ = make_plugin()
        tag, fil = filament_tag(brand="Snapmaker")
        scan = klipper_plugin.Scan(tag, fil, [])
        scan.spool = {"id": 7, "extra": {}}
        calls = []

        class FakeSpoolman(object):
            def bind_uid(self, spool, uid, fmt=None):
                calls.append((spool["id"], uid))
                return {"id": 7, "extra": {"card_uids": '"%s"' % uid}}
        plugin.spoolman = FakeSpoolman()
        plugin.platform.after_lookup(scan)
        self.assertEqual(calls, [(7, "04DB3B3AD12A81")])
        self.assertEqual(scan.spoolman_note, "tag linked")
        # Already bound: nothing more.
        plugin.platform.after_lookup(scan)
        self.assertEqual(len(calls), 1)

    def test_waits_for_moonraker_spoolman_after_start(self):
        plugin, _, _ = make_plugin()
        plugin._ready_since = time.monotonic()
        plugin.webhooks._remote_methods = {}

        def register():
            time.sleep(0.2)
            plugin.webhooks._remote_methods = {klipper_plugin.SPOOLMAN_REMOTE_METHOD: None}
        thread = threading.Thread(target=register)
        thread.start()
        old_poll = klipper_plugin.SPOOLMAN_POLL
        klipper_plugin.SPOOLMAN_POLL = 0.05
        try:
            self.assertTrue(plugin._wait_for_spoolman())
        finally:
            klipper_plugin.SPOOLMAN_POLL = old_poll
            thread.join()

    def test_no_wait_once_start_up_is_over_or_spoolman_off(self):
        plugin, _, _ = make_plugin()
        plugin.webhooks._remote_methods = {}
        plugin._ready_since = time.monotonic() - klipper_plugin.SPOOLMAN_STARTUP_WAIT - 1
        started = time.monotonic()
        self.assertFalse(plugin._wait_for_spoolman())
        plugin, _, _ = make_plugin({"spoolman": False})
        plugin._ready_since = time.monotonic()
        self.assertFalse(plugin._wait_for_spoolman())
        self.assertLess(time.monotonic() - started, 0.5)

    def test_every_lookup_links_before_the_head_gets_it(self):
        # A network (LaneTag Wi-Fi) scan, a QR label and a slot read all
        # go through _process, which runs after_lookup.
        plugin, gcode, detect = make_plugin()
        order = []
        plugin.platform.after_lookup = lambda scan: order.append("linked")
        original = detect._handle_filament_detect_set

        def record(request):
            order.append("sent")
            original(request)
        detect._handle_filament_detect_set = record
        scan = plugin._process(text_tag("PETG:00FF00"))
        self.assertEqual(plugin._handle_scan(scan, slot=2), "assigned")
        self.assertEqual(order, ["linked", "sent"])
        self.assertEqual(detect.info[1]["MAIN_TYPE"], "PETG")

    def _qr_scan(self, plugin, spool_id=107):
        from lanetag.tag import KIND_QR, TECH_CAMERA
        tag = Tag(b"", TECH_CAMERA, KIND_QR, b"web+spoolman:s-%d" % spool_id, reader="camera")
        scan = klipper_plugin.Scan(tag, None, [])
        scan.spool = {"id": spool_id, "extra": {}}
        return scan

    def test_qr_spool_label_clears_card_then_sets_spool_id(self):
        plugin, gcode, detect = make_plugin()
        plugin.printer.objects["gcode_macro SET_SPOOL_ID"] = object()
        # Head 4 holds another spool's tag: it must not move to spool 107.
        detect.info[3]["CARD_UID"] = [0x46, 0xCD, 0x61, 0xEB]
        ran = []

        def run_gcode(script):
            ran.append((script, detect.info[3]["CARD_UID"]))
        plugin._assign(self._qr_scan(plugin), 4, gcode.respond_info, run_gcode)
        self.assertEqual(len(ran), 1)
        script, uid_when_run = ran[0]
        self.assertEqual(script, "SET_SPOOL_ID CHANNEL=3 SPOOL_ID=107")
        self.assertFalse(uid_when_run)
        self.assertIn("Spoolman spool 107", gcode.info[-1])

    def test_qr_spool_label_without_spoollink(self):
        plugin, gcode, _ = make_plugin()
        ran = []
        plugin._assign(self._qr_scan(plugin), 1, gcode.respond_info, ran.append)
        self.assertEqual(ran, [])
        self.assertIn("SpoolLink is not set up", gcode.info[-1])

    def test_after_lookup_without_spool_does_nothing(self):
        plugin, _, _ = make_plugin()
        tag, fil = filament_tag()
        scan = klipper_plugin.Scan(tag, fil, [])
        plugin.spoolman = None   # would raise if used
        plugin.platform.after_lookup(scan)
        self.assertIsNone(scan.spool)

    def test_watcher_requests_detecting_channels_once(self):
        plugin, _, detect = make_plugin()
        asked = []
        plugin.request_slot_scan = asked.append
        detect.state[1] = 1
        plugin.platform._watch(100.)
        plugin.platform._watch(100.25)
        self.assertEqual(asked, [1])
        detect.state[1] = 0
        plugin.platform._watch(100.5)
        detect.state[1] = 1
        plugin.platform._watch(100.75)
        self.assertEqual(asked, [1, 1])

    def test_read_with_filament_marks_official(self):
        plugin, gcode, detect = make_plugin()
        detect.state[2] = 1
        scan = plugin._process(text_tag("PETG:00FF00"))
        plugin.platform.slot_read(2, scan)
        info = detect.info[2]
        self.assertEqual((info["MAIN_TYPE"], info["RGB_1"], info["OFFICIAL"]),
                         ("PETG", 0x00FF00, True))
        self.assertEqual(info["CARD_UID"], list(scan.tag.uid))
        self.assertEqual(detect.state[2], 0)
        self.assertIn("toolhead 3", gcode.info[-1])
        self.assertIs(plugin.last, scan)

    def test_plain_sticker_is_not_official(self):
        plugin, _, detect = make_plugin()
        scan = plugin._process(text_tag(""))
        plugin.platform.slot_read(0, scan)
        self.assertFalse(detect.info[0]["OFFICIAL"])
        self.assertEqual(detect.info[0]["CARD_UID"], list(scan.tag.uid))

    def test_empty_answer(self):
        plugin, _, detect = make_plugin()
        detect.state[3] = 1
        detect.info[3]["MAIN_TYPE"] = "PLA"
        plugin.platform.slot_empty(3)
        self.assertEqual((detect.state[3], detect.info[3]["MAIN_TYPE"]), (0, "NONE"))

    def test_empty_answer_keeps_loaded_head(self):
        # An insert event mid-print asks for a read; no tag in front of the
        # coil must not clear the spool SpoolLink set (U1 paused 2026-12-08).
        plugin, _, detect = make_plugin()
        plugin.printer.objects["print_task_config"] = FakePrintTaskConfig(["PLA", "NONE", "NONE", "NONE"])
        detect.state[0] = detect.state[1] = 1
        detect.info[0]["MAIN_TYPE"] = "PLA"
        plugin.platform.slot_empty(0)
        self.assertEqual((detect.state[0], detect.info[0]["MAIN_TYPE"]), (0, "PLA"))
        self.assertEqual(plugin.platform.last_reads[0], "no tag, kept PLA")
        plugin.platform.slot_empty(1)
        self.assertEqual(detect.state[1], 0)
        self.assertEqual(plugin.platform.last_reads[1], "no tag")

    def test_refused_answer_is_reported(self):
        plugin, gcode, detect = make_plugin()
        original = detect._handle_filament_detect_set

        def refuse(request):
            request.params["info"]["BOGUS"] = 1
            original(request)
        detect._handle_filament_detect_set = refuse
        plugin.platform.slot_read(0, plugin._process(text_tag("PLA:FF0000")))
        self.assertIn("refused", gcode.info[-1])
        self.assertIn("BOGUS", gcode.info[-1])

    def test_slots_and_test_scan_assign(self):
        plugin, gcode, detect = make_plugin()
        slots = plugin._slots()
        self.assertEqual(sorted(slots["slots"]), [1, 2, 3, 4])
        self.assertTrue(slots["slots"][1]["loaded"])
        self.assertFalse(slots["slots"][2]["loaded"])
        self.assertEqual(slots["slots"][1]["material"], "")
        # NFC_TEST_SCAN-style: prompt, then NFC_ASSIGN SLOT=2.
        self.assertEqual(plugin._handle_scan(plugin._process(text_tag("ABS:123456"))), "prompt")
        plugin._assign(plugin.pending, 2, gcode.respond_info)
        self.assertEqual(detect.info[1]["MAIN_TYPE"], "ABS")
        self.assertEqual(plugin._slots()["slots"][2]["color"], "123456")

    def test_rescan_loaded_heads(self):
        plugin, gcode, detect = make_plugin()
        plugin.cmd_NFC_RESCAN(FakeGcmd())
        self.assertEqual(detect.updates, [0, 2])
        plugin.cmd_NFC_RESCAN(FakeGcmd(SLOT=4))
        self.assertEqual(detect.updates, [0, 2, 3])

    def _with_setting(self, value):
        old = u1.read_rfid_setting
        u1.read_rfid_setting = lambda: value
        self.addCleanup(setattr, u1, "read_rfid_setting", old)
        return make_plugin()

    def test_idle_under_another_detection_system(self):
        from lanetag.readers.base import ReaderError
        plugin, gcode, detect = self._with_setting("openrfid")
        platform = plugin.platform
        self.assertFalse(platform.active())
        self.assertIsNone(platform._timer)          # no watcher: never answers
        with self.assertRaises(ReaderError):        # never touches the readers
            platform.open_reader(None)
        with self.assertRaises(CommandError):
            platform.rescan()
        self.assertEqual(detect.updates, [])
        self.assertIn("LaneTag for Klipper", " ".join(platform.status_lines()))

    def test_active_settings(self):
        for value in ("lanetag-klipper", "external", None):
            plugin, _, _ = self._with_setting(value)
            self.assertTrue(plugin.platform.active(), value)
            self.assertIsNotNone(plugin.platform._timer)
            self.assertFalse(any(line.startswith("Idle")
                                 for line in plugin.platform.status_lines()))

    def _on_kiln(self, reader, device="snapmakeru1"):
        """The plugin as Kiln OS's entry file loads it, with Klipper's
        fm175xx_reader object."""
        old = kiln.device_id
        kiln.device_id = lambda *args: device
        self.addCleanup(setattr, kiln, "device_id", old)
        detect = FakeDetect()
        objects = {"gcode": FakeGcode(), "webhooks": FakeWebhooks(), "filament_detect": detect,
                   "fm175xx_reader": reader}
        plugin = klipper_plugin.load_config(FakeConfig(FakePrinter(objects), {}), "kiln")
        if device == "snapmakeru1":
            plugin.platform.ready()
        return plugin

    def test_kiln_picks_this_platform_on_the_u1_only(self):
        off = types.SimpleNamespace(enabled=False)
        platform = self._on_kiln(off).platform
        self.assertEqual(platform.name, "snapmaker_u1")
        self.assertTrue(platform.active())
        self.assertIsNotNone(platform._timer)
        self.assertEqual(platform.qr_url, kiln.QR_URL)
        self.assertIsNone(platform.migrate_name())
        for device in ("ad5x", "creator5", "flsunt1", None):
            self.assertEqual(self._on_kiln(off, device).platform.name, "kiln", device)

    def test_kiln_idle_while_the_printers_reader_is_on(self):
        from lanetag.readers.base import ReaderError
        for reader, text in ((types.SimpleNamespace(enabled=True), "enabled: False"),
                             (object(), "update Kiln OS")):   # a Kiln OS without the switch
            platform = self._on_kiln(reader).platform
            self.assertFalse(platform.active())
            self.assertIsNone(platform._timer)
            with self.assertRaises(ReaderError):
                platform.open_reader(None)
            self.assertIn(text, " ".join(platform.status_lines()))

    def test_firmware_config_option(self):
        import yaml
        path = os.path.join(os.path.dirname(__file__), "..", "snapmaker_u1",
                            "16_settings_lanetag_klipper.yaml")
        with open(path) as handle:
            data = yaml.safe_load(handle)
        option = data["settings"]["snapmaker_components"]["items"]["rfid"]["options"][
            u1.RFID_SETTING]
        self.assertEqual(option["label"], "LaneTag for Klipper")
        script = option["cmd"][-1]
        self.assertIn("components rfid %s" % u1.RFID_SETTING, script)
        self.assertIn("S99openrfid stop", script)
        self.assertIn("S60klipper restart", script)

    def test_read_rfid_setting(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".cfg", delete=False) as handle:
            handle.write("[web]\nrfid: no\n\n[components]\nrfid: external  # x\ngui: helixscreen\n")
        try:
            self.assertEqual(u1.read_rfid_setting(handle.name), "external")
        finally:
            os.unlink(handle.name)
        self.assertIsNone(u1.read_rfid_setting("/nonexistent/extended2.cfg"))


class KilnHeadSpoolTest(unittest.TestCase):
    """Kiln OS: each head's Spoolman spool, and Moonraker's active spool following the head."""

    def make(self, variables=None, types=("PLA", "PLA", "PLA", "PLA"), save=True, options=None,
             offered=True, folder=None):
        from test_klipper_platform import FakeToolhead, FakeVariables
        old = kiln.device_id
        kiln.device_id = lambda *args: "snapmakeru1"
        self.addCleanup(setattr, kiln, "device_id", old)
        gcode, webhooks = FakeGcode(), FakeWebhooks()
        webhooks._remote_methods = {klipper_plugin.SPOOLMAN_REMOTE_METHOD: None} if offered else {}
        objects = {"gcode": gcode, "webhooks": webhooks, "filament_detect": FakeDetect(),
                   "fm175xx_reader": types_ns(enabled=False), "toolhead": FakeToolhead(),
                   "print_task_config": FakePrintTaskConfig(types)}
        if save:
            objects["save_variables"] = FakeVariables(variables)
        printer = FakePrinter(objects)
        if folder:
            printer.get_start_args = lambda: {"config_file": os.path.join(folder, "printer.cfg")}
        plugin = klipper_plugin.load_config(FakeConfig(printer, dict(options or {})), "kiln")
        plugin.platform.ready()
        return plugin, gcode, webhooks

    def read(self, plugin, channel, spool_id):
        tag, fil = filament_tag()
        scan = klipper_plugin.Scan(tag, fil, [])
        scan.spool = {"id": spool_id, "remaining_weight": 500, "extra": {}} if spool_id else None
        plugin.platform.slot_read(channel, scan)

    def switches(self, plugin):
        return plugin.printer.lookup_object("lane_tags lanetag_klipper").get_status(0.)[
            "switches_active_spool"]

    def test_read_on_the_active_head_makes_its_spool_active(self):
        plugin, gcode, webhooks = self.make()
        self.assertIs(self.switches(plugin), True)       # its job, also with no spool yet
        self.read(plugin, 0, 20)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 20})])
        self.assertIn("SAVE_VARIABLE VARIABLE=lanetag_slot1_spool VALUE=20", gcode.scripts)
        self.assertEqual(plugin.platform.head_spool(0), 20)
        self.assertIs(self.switches(plugin), True)

    def test_head_spools_in_the_status(self):
        plugin, gcode, webhooks = self.make()
        self.read(plugin, 2, 31)
        self.assertEqual(plugin.get_status(0.)["head_spools"], {"0": None, "1": None, "2": 31, "3": None})

    def test_pressure_advance_uses_the_kept_spools(self):
        # print_task_config still has the Extended Firmware's SpoolLink spools
        plugin, gcode, webhooks = self.make()
        plugin.printer.objects["print_task_config"].spools = [110, 109, 3, 118]
        self.read(plugin, 2, 31)
        self.assertEqual(plugin.platform.pa_head_spool(2), 31)
        self.assertIsNone(plugin.platform.pa_head_spool(0))
        self.assertIsNone(plugin.platform.pa_head_spool(None))

    def test_active_spool_follows_the_head(self):
        plugin, _, webhooks = self.make()
        self.read(plugin, 2, 30)
        # T0 prints and has no spool: the active spool is cleared
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": None})])
        plugin.platform._poll_head(102.)                 # same head: nothing sent
        self.assertEqual(len(webhooks.calls), 1)
        plugin.printer.objects["toolhead"].extruder = "extruder2"
        plugin.platform._extruder_changed()
        self.assertEqual(webhooks.calls[-1], ("spoolman_set_active_spool", {"spool_id": 30}))

    def test_tag_without_a_spool_and_emptied_head_have_none(self):
        plugin, gcode, webhooks = self.make()
        self.read(plugin, 0, 20)
        self.read(plugin, 0, None)                       # another spool, not in Spoolman
        self.assertIsNone(plugin.platform.head_spool(0))
        self.assertIn("SAVE_VARIABLE VARIABLE=lanetag_slot1_spool VALUE=0", gcode.scripts)
        self.assertEqual(webhooks.calls[-1], ("spoolman_set_active_spool", {"spool_id": None}))
        self.assertIs(self.switches(plugin), True)
        self.read(plugin, 1, 21)
        plugin.printer.objects["toolhead"].extruder = "extruder1"
        plugin.platform._poll_head(102.)
        self.assertEqual(webhooks.calls[-1], ("spoolman_set_active_spool", {"spool_id": 21}))
        # An unload empties the head without asking LaneTag
        plugin.printer.objects["print_task_config"].print_task_config["filament_type"][1] = "NONE"
        self.assertIsNone(plugin.platform.head_spool(1))
        plugin.platform._poll_head(104.)                 # the printing head has none: cleared
        self.assertEqual(webhooks.calls[-1], ("spoolman_set_active_spool", {"spool_id": None}))

    def test_no_tag_keeps_the_heads_spool_and_an_empty_head_loses_it(self):
        plugin, _, _ = self.make()
        self.read(plugin, 0, 20)
        plugin.platform.slot_empty(0)                    # head has PLA: kept
        self.assertEqual(plugin.platform.head_spool(0), 20)
        plugin.printer.objects["print_task_config"].print_task_config["filament_type"][0] = ""
        plugin.platform.slot_empty(0)
        self.assertEqual(plugin.platform._head_spools, {})

    def test_spools_kept_over_a_restart(self):
        plugin, _, webhooks = self.make(variables={"lanetag_slot1_spool": 5,
                                                   "lanetag_slot3_spool": 9})
        self.assertEqual((plugin.platform.head_spool(0), plugin.platform.head_spool(2)), (5, 9))
        plugin.platform._poll_head(102.)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 5})])

    def test_without_save_variables_kept_in_memory(self):
        plugin, gcode, webhooks = self.make(save=False)
        self.read(plugin, 0, 20)
        self.assertEqual(plugin.platform.head_spool(0), 20)
        self.assertFalse(any(s.startswith("SAVE_VARIABLE") for s in gcode.scripts))
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 20})])

    def test_without_save_variables_kept_in_a_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "lanetag_head_spools.json")
        plugin, gcode, _ = self.make(save=False, folder=folder)
        self.read(plugin, 1, 109)
        self.read(plugin, 3, 118)
        with open(path) as handle:
            self.assertEqual(json.load(handle), {"2": 109, "4": 118})
        self.assertFalse(any(s.startswith("SAVE_VARIABLE") for s in gcode.scripts))
        # a restart: a new module reads them back
        plugin, _, _ = self.make(save=False, folder=folder)
        self.assertEqual(plugin.get_status(0.)["head_spools"], {"0": None, "1": 109, "2": None, "3": 118})
        self.read(plugin, 1, None)                     # cleared: gone from the file
        with open(path) as handle:
            self.assertEqual(json.load(handle), {"4": 118})

    def test_damaged_head_spools_file_is_ignored(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        with open(os.path.join(folder, "lanetag_head_spools.json"), "w") as handle:
            handle.write("{not json")
        plugin, _, _ = self.make(save=False, folder=folder)
        self.assertEqual(plugin.platform._head_spools, {})

    def test_save_variables_wins_over_the_file(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        with open(os.path.join(folder, "lanetag_head_spools.json"), "w") as handle:
            json.dump({"1": 7}, handle)
        plugin, _, _ = self.make(variables={"lanetag_slot1_spool": 20}, folder=folder)
        self.assertEqual(plugin.platform._head_spools, {0: 20})

    def test_waits_until_moonraker_offers_the_call(self):
        plugin, _, webhooks = self.make(offered=False)
        self.read(plugin, 0, 20)
        self.assertEqual(webhooks.calls, [])
        self.assertIs(self.switches(plugin), True)
        webhooks._remote_methods = {klipper_plugin.SPOOLMAN_REMOTE_METHOD: None}
        plugin.platform._poll_head(102.)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 20})])
        self.assertIs(self.switches(plugin), True)

    def test_head_active_spool_off(self):
        plugin, gcode, webhooks = self.make(options={"head_active_spool": False})
        self.read(plugin, 0, 20)
        self.assertEqual(plugin.platform.head_spool(0), 20)  # still kept
        self.assertEqual(webhooks.calls, [])
        self.assertIs(self.switches(plugin), False)

    def test_qr_label_spool_goes_on_a_head_with_filament(self):
        plugin, gcode, webhooks = self.make()
        scan = klipper_plugin.Scan(Tag(b"", "qr", "qr", b""), None, [])
        scan.spool = {"id": 44, "extra": {}}
        slots = plugin.platform.slots()
        plugin.platform.assign(scan, 1, slots, "Toolhead 1", gcode.respond_info, gcode.run_script)
        self.assertEqual(plugin.platform.head_spool(0), 44)
        self.assertIn("now has Spoolman spool 44", gcode.info[-1])
        plugin.printer.objects["print_task_config"].print_task_config["filament_type"][1] = ""
        plugin.platform.assign(scan, 2, slots, "Toolhead 2", gcode.respond_info, gcode.run_script)
        self.assertIsNone(plugin.platform.head_spool(1))
        self.assertIn("no filament to put it on", gcode.info[-1])

    def test_set_spool_id(self):
        from test_klipper_platform import CommandError
        plugin, gcode, webhooks = self.make()
        cmd = gcode.commands["SET_SPOOL_ID"]
        cmd(SpoolGcmd(gcode, LANE="lane1", SPOOL_ID="12"))  # T0 prints: active at once
        self.assertEqual(plugin.platform.head_spool(0), 12)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 12})])
        cmd(SpoolGcmd(gcode, LANE="T2", SPOOL_ID="30"))
        self.assertEqual(plugin.platform.head_spool(2), 30)
        self.assertEqual(len(webhooks.calls), 1)            # T2 doesn't print
        cmd(SpoolGcmd(gcode, LANE="lane1", SPOOL_ID=""))    # cleared
        self.assertIsNone(plugin.platform.head_spool(0))
        self.assertEqual(webhooks.calls[-1], ("spoolman_set_active_spool", {"spool_id": None}))
        for bad in ({"LANE": "lane9", "SPOOL_ID": "1"}, {"SPOOL_ID": "1"},
                    {"LANE": "lane1", "SPOOL_ID": "x"}):
            with self.assertRaises(CommandError):
                cmd(SpoolGcmd(gcode, **bad))
        plugin.printer.objects["print_task_config"].print_task_config["filament_type"][3] = ""
        with self.assertRaises(CommandError):
            cmd(SpoolGcmd(gcode, LANE="lane4", SPOOL_ID="5"))  # no filament to put it on

    def test_set_spool_id_never_shadows(self):
        old = kiln.device_id
        kiln.device_id = lambda *args: "snapmakeru1"
        self.addCleanup(setattr, kiln, "device_id", old)
        gcode = FakeGcode()
        theirs = object()
        gcode.commands["SET_SPOOL_ID"] = theirs
        objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "filament_detect": FakeDetect(),
                   "fm175xx_reader": types_ns(enabled=False)}
        plugin = klipper_plugin.load_config(FakeConfig(FakePrinter(objects), {}), "kiln")
        plugin.platform.ready()
        self.assertIs(gcode.commands["SET_SPOOL_ID"], theirs)

    def test_extended_firmware_leaves_it_to_spoollink(self):
        plugin, gcode, _ = make_plugin()
        plugin.webhooks._remote_methods = {klipper_plugin.SPOOLMAN_REMOTE_METHOD: None}
        self.read(plugin, 0, 20)
        self.assertEqual(plugin.platform._head_spools, {})
        self.assertFalse(any(s.startswith("SAVE_VARIABLE") for s in gcode.scripts))
        self.assertIs(self.switches(plugin), False)

    def test_extended_firmware_pressure_advance_uses_spoollink(self):
        plugin, _, _ = make_plugin()
        plugin.printer.objects["print_task_config"] = FakePrintTaskConfig(
            ["PLA"] * 4, [110, 0, 3, 118])
        self.assertEqual(plugin.platform.pa_head_spool(0), 110)
        self.assertIsNone(plugin.platform.pa_head_spool(1))


class FakeLane(object):
    def __init__(self, channel, spool_id=None, standalone=True):
        self.name, self.lane_extruder_index, self.spool_id = "e%d" % channel, channel, spool_id
        self.extruder_obj = types_ns(is_standalone=lambda: standalone)


class KilnAfcTest(KilnHeadSpoolTest):
    """Kiln OS with AFC: the heads' spools are AFC's lanes'."""

    def make(self, spools=(None, None, None, None), prep=True, takes=True, kept=None,
             types=("PLA", "PLA", "PLA", "PLA")):
        lanes = [FakeLane(n, spool) for n, spool in enumerate(spools)]
        self.afc = types_ns(lanes=dict((lane.name, lane) for lane in lanes), prep_done=prep)
        old = FakePrinter.lookup_object
        afc = self.afc
        FakePrinter.lookup_object = lambda self, name, *default: (
            afc if name == "AFC" else old(self, name, *default))
        self.addCleanup(setattr, FakePrinter, "lookup_object", old)
        plugin, gcode, webhooks = super().make(kept, types)
        run = gcode.run_script

        def run_script(script):
            run(script)
            words = script.split()
            if words[0] == "SET_SPOOL_ID" and takes:
                values = dict(word.split("=") for word in words[1:])
                spool = values["SPOOL_ID"]
                afc.lanes[values["LANE"]].spool_id = int(spool) if spool else None
        gcode.run_script = run_script
        self.clock = [100.]
        plugin.reactor.monotonic = lambda: self.clock[0]
        return plugin, gcode, webhooks

    def run_queue(self, plugin):
        heads = plugin.platform._afc
        for _ in range(100):
            wake = heads._next(self.clock[0])
            if wake == plugin.reactor.NEVER:
                return
            self.clock[0] = wake
        self.fail("the queue never ends")

    def sent(self, gcode):
        return [s for s in gcode.scripts if s.startswith("SET_SPOOL_ID")]

    def test_read_gives_the_spool_to_the_lane(self):
        plugin, gcode, webhooks = self.make()
        self.read(plugin, 1, 20)
        self.assertEqual(plugin.platform.head_spool(1), 20)         # on its way
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e1 SPOOL_ID=20"])
        self.assertEqual(plugin.get_status(0.)["head_spools"],
                         {"0": None, "1": 20, "2": None, "3": None})
        self.assertEqual(webhooks.calls, [])                        # the active spool is AFC's
        self.assertIs(self.switches(plugin), False)
        self.assertFalse([s for s in gcode.scripts if "SAVE_VARIABLE" in s])
        self.assertNotIn("SET_SPOOL_ID", gcode.commands)
        self.assertEqual(plugin.platform.lane_data_producer(), "AFC")
        self.assertEqual(plugin.platform.pa_head_spool(1), 20)

    def test_waits_for_prep(self):
        plugin, gcode, _ = self.make(prep=False)
        self.read(plugin, 0, 20)
        self.assertEqual(plugin.platform._afc._next(100.), 101.)
        self.assertEqual(self.sent(gcode), [])
        self.afc.prep_done = True
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e0 SPOOL_ID=20"])

    def test_the_same_spool_is_not_sent_again(self):
        plugin, gcode, _ = self.make(spools=("20", None, None, None))
        self.read(plugin, 0, 20)
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), [])

    def test_two_spools_changed_places(self):
        plugin, gcode, _ = self.make(spools=(20, 21, None, None))
        self.read(plugin, 0, 21)
        self.read(plugin, 1, 20)
        self.run_queue(plugin)
        self.assertEqual([self.afc.lanes[n].spool_id for n in ("e0", "e1")], [21, 20])

    def test_spool_moved_from_a_head_that_was_not_read(self):
        plugin, gcode, _ = self.make(spools=(None, 21, None, None))
        self.read(plugin, 0, 21)
        self.run_queue(plugin)
        self.assertEqual([self.afc.lanes[n].spool_id for n in ("e0", "e1")], [21, None])
        self.assertIn("NFC: toolhead 1: spool 21 left e1", gcode.info)

    def test_an_old_spool_goes_before_another_heads_has_come(self):
        plugin, gcode, _ = self.make(spools=(None, 30, None, None), takes=False)
        self.read(plugin, 0, 20)
        self.read(plugin, 1, 21)
        plugin.platform._afc._next(100.)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e1 SPOOL_ID=",
                                            "SET_SPOOL_ID LANE=e0 SPOOL_ID=20"])

    def test_one_at_a_time(self):
        plugin, gcode, _ = self.make(takes=False)
        self.read(plugin, 0, 20)
        self.read(plugin, 1, 21)
        heads = plugin.platform._afc
        heads._next(100.)
        heads._next(100.)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e0 SPOOL_ID=20"])
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode)[1:], ["SET_SPOOL_ID LANE=e1 SPOOL_ID=21"])
        self.assertIn("NFC: toolhead 1: AFC did not take Spoolman spool 20; klippy.log has AFC's"
                      " reason", gcode.info)

    def test_tag_without_a_spool(self):
        plugin, gcode, _ = self.make(spools=(20, None, None, None))
        self.read(plugin, 0, None)
        self.read(plugin, 1, None)
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e0 SPOOL_ID="])

    def test_spoolman_down_keeps_the_lanes_spool(self):
        plugin, gcode, _ = self.make(spools=(20, None, None, None))
        tag, fil = filament_tag()
        scan = klipper_plugin.Scan(tag, fil, [])
        scan.lookup_failed = True
        plugin.platform.slot_read(0, scan)
        self.assertEqual(plugin.platform.head_spool(0), 20)

    def test_no_tag_keeps_the_lanes_spool(self):
        plugin, gcode, _ = self.make(spools=(20, None, None, None), types=("NONE",) * 4)
        plugin.platform.slot_empty(0)
        self.assertEqual(plugin.platform.head_spool(0), 20)
        self.assertIsNone(plugin.platform._afc._timer)

    def test_empty_spool_is_refused(self):
        plugin, gcode, _ = self.make(spools=(20, None, None, None))
        for spool, why in (({"id": 5, "remaining_weight": 0}, "no filament left"),
                           ({"id": 6}, "no weight")):
            plugin.platform._afc.give(0, spool, "Sunlu PLA")
            self.run_queue(plugin)
            self.assertIn(why, gcode.info[-1])
        # The old spool isn't in the feeder anymore
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e0 SPOOL_ID="])

    def test_a_refused_command_does_not_stop_klipper(self):
        plugin, gcode, _ = self.make()

        def refuse(script):
            raise CommandError("busy")
        gcode.run_script = refuse
        self.read(plugin, 0, 20)
        self.run_queue(plugin)
        self.assertIn("NFC: toolhead 1: AFC did not take the spool: busy", gcode.info)

    def test_head_with_an_afc_unit_is_left_alone(self):
        plugin, gcode, _ = self.make()
        self.afc.lanes["e0"].extruder_obj = types_ns(is_standalone=lambda: False)
        self.read(plugin, 0, 20)
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), [])

    def test_lane_names(self):
        plugin, _, _ = self.make()
        self.assertEqual(plugin._lane_slot("e2"), 3)
        self.assertIsNone(plugin._lane_slot("e7"))
        self.assertEqual(plugin._lane_name(plugin.platform.slots(), 3), "e2")

    def test_spools_kept_before_afc_move_to_it(self):
        plugin, gcode, _ = self.make(spools=(None, 9, None, None), prep=False,
                                     kept={"lanetag_slot1_spool": 20, "lanetag_slot2_spool": 21})
        for slot in (1, 2):
            self.assertIn("SAVE_VARIABLE VARIABLE=lanetag_slot%d_spool VALUE=0" % slot, gcode.scripts)
        self.afc.prep_done = True
        self.run_queue(plugin)
        self.assertEqual(self.sent(gcode), ["SET_SPOOL_ID LANE=e0 SPOOL_ID=20"])


# KilnHeadSpoolTest's own cases are for a printer without AFC
for _name in [n for n in dir(KilnHeadSpoolTest) if n.startswith("test_")]:
    if _name not in vars(KilnAfcTest):
        setattr(KilnAfcTest, _name, None)


class SpoolGcmd(object):
    def __init__(self, gcode, **params):
        self.gcode, self.params = gcode, params

    def get(self, name, default=None):
        return self.params.get(name, default)

    def error(self, msg):
        from test_klipper_platform import CommandError
        return CommandError(msg)

    def respond_info(self, msg):
        self.gcode.info.append(msg)


def types_ns(**fields):
    return types.SimpleNamespace(**fields)


class FakeGcmd(object):
    def __init__(self, **params):
        self.params = params

    def get_int(self, name, default=None, **kw):
        return int(self.params[name]) if name in self.params else default

    def respond_info(self, msg):
        pass


class FakeSlotReader(object):
    chip_type = "fm175xx"
    path = "/dev/spidev2.0+1"

    def __init__(self, tags):
        self.tags = tags          # slot -> list of results, one per scan_slot
        self.scans = []
        self.closed = False

    def describe(self):
        return "fake U1 readers"

    def scan_slot(self, slot):
        self.scans.append(slot)
        results = self.tags.get(slot, [])
        return results.pop(0) if results else None

    def close(self):
        self.closed = True


class SlotWorkerTest(unittest.TestCase):
    def run_worker(self, plugin, reader, slots, wait=2.0):
        plugin.platform.open_reader = lambda keysets: reader
        plugin.platform.scan_interval = 0.
        thread = threading.Thread(target=plugin._run_slots)
        thread.start()
        try:
            for slot in slots:
                plugin.request_slot_scan(slot)
            deadline = time.time() + wait
            while time.time() < deadline:
                if not any(plugin.slot_scan_pending(s) for s in slots) and \
                        all(s in plugin.platform.last_reads for s in slots):
                    break
                time.sleep(0.01)
        finally:
            plugin._stop.set()
            with plugin._slot_cond:
                plugin._slot_cond.notify_all()
            thread.join(2.)

    def test_reads_and_answers(self):
        plugin, gcode, detect = make_plugin()
        tag = text_tag("PLA:FF0000")
        reader = FakeSlotReader({0: [None, None, tag]})
        detect.state[0] = detect.state[1] = 1
        self.run_worker(plugin, reader, [0, 1])
        self.assertEqual(detect.info[0]["MAIN_TYPE"], "PLA")
        self.assertEqual(detect.state, [0, 0, 0, 0])
        self.assertEqual(reader.scans.count(0), 3)
        self.assertEqual(reader.scans.count(1), plugin.platform.scan_tries)
        self.assertEqual(plugin.platform.last_reads[1], "no tag")
        self.assertEqual(plugin.reader_state, "connected")
        self.assertTrue(reader.closed)

    def test_disabled_answers_empty(self):
        plugin, gcode, detect = make_plugin()
        plugin.enabled = False
        reader = FakeSlotReader({2: [text_tag("PLA:FF0000")]})
        detect.state[2] = 1
        self.run_worker(plugin, reader, [2])
        self.assertEqual(reader.scans, [])
        self.assertEqual(detect.info[2]["MAIN_TYPE"], "NONE")

    def test_reader_that_will_not_open_answers_requests(self):
        plugin, gcode, detect = make_plugin({"retry_interval": 1.})
        from lanetag.readers.base import ReaderError

        def fail(keysets):
            raise ReaderError("no FM175xx answers on the left side")
        detect.state[0] = 1
        plugin.request_slot_scan(0)
        plugin.platform.open_reader = fail
        thread = threading.Thread(target=plugin._run_slots)
        thread.start()
        time.sleep(0.2)
        plugin._stop.set()
        thread.join(3.)
        self.assertEqual(detect.state[0], 0)
        self.assertIn("reader not working", plugin.platform.last_reads[0])
        self.assertEqual(plugin.reader_state, "searching")


class FakeWriteReader(FakeSlotReader):
    """Slot readers that hand a selected tag to a waiting writer, as
    Reader.read_card does; sessions keeps each write's card."""

    writer = None

    def __init__(self, tags):
        FakeSlotReader.__init__(self, tags)
        self.sessions = []

    def scan_slot(self, slot):
        tag = FakeSlotReader.scan_slot(self, slot)
        if tag is not None and self.writer is not None and not tag.incomplete:
            session = FakeSession(tag)
            self.sessions.append(session)
            tag.write_result = self.writer(session, tag)
        return tag


class SlotWriteTest(unittest.TestCase):
    def setUp(self):
        self.plugin, self.gcode, self.detect = make_plugin()
        self.plugin.reader_state = "connected"
        self.plugin.platform.scan_interval = 0.
        self.thread = None

    def tearDown(self):
        self.plugin._stop.set()
        with self.plugin._slot_cond:
            self.plugin._slot_cond.notify_all()
        if self.thread is not None:
            self.thread.join(3.)

    def write(self, **params):
        self.gcode.commands["NFC_WRITE"](PlainGcmd(self.gcode, **params))

    def run_until(self, reader, done, wait=3.0):
        self.plugin.platform.open_reader = lambda keysets: reader
        self.thread = threading.Thread(target=self.plugin._run_slots)
        self.thread.start()
        deadline = time.time() + wait
        while time.time() < deadline and not done():
            time.sleep(0.01)

    def test_status_says_slot_write(self):
        status = self.plugin.get_status(0)
        self.assertTrue(status["slot_reader"] and status["slot_write"])

    def test_needs_a_slot(self):
        for params in ({}, {"SLOT": 5}):
            with self.assertRaises(CommandError) as ctx:
                self.write(MATERIAL="PLA", **params)
            self.assertIn("SLOT=1..4", str(ctx.exception))
            self.assertIn("toolhead", str(ctx.exception))

    def test_writes_slot_tag_after_misses(self):
        # Slot 1 (toolhead 2) answers on the third try, as when the spool is turned.
        reader = FakeWriteReader({1: [None, None, blank_ntag()]})
        self.write(MATERIAL="PETG", COLOR="00FF00", SLOT=2)
        status = self.plugin.get_status(0)["write"]
        self.assertEqual((status["state"], status["slot"]), ("waiting", 2))
        self.run_until(reader, lambda: self.plugin._write_job is None)
        status = self.plugin.get_status(0)["write"]
        self.assertEqual((status["state"], status["written"]), ("done", "OpenSpool"))
        self.assertEqual(reader.scans, [1, 1, 1])
        self.assertTrue(any("turn the spool" in m for m in self.gcode.info))
        filament, _ = decoders.decode(reader.sessions[0].written())
        self.assertEqual((filament.material, filament.color), ("PETG", "00FF00"))
        # Toolhead 2 is not loaded: nothing asks for a read.
        self.assertEqual(self.detect.updates, [])

    def test_loaded_head_reads_the_new_tag(self):
        reader = FakeWriteReader({0: [blank_ntag()]})
        self.write(MATERIAL="PLA", SLOT=1)
        # The write ends before the re-read is asked for: wait for both.
        self.run_until(reader, lambda: self.plugin._write_job is None and self.detect.updates)
        self.assertEqual(self.plugin.get_status(0)["write"]["state"], "done")
        self.assertEqual(self.detect.updates, [0])

    def test_refused_tag_ends_the_write(self):
        reader = FakeWriteReader({2: [type2_tag(text_record("PLA:FF0000"))]})
        self.write(MATERIAL="PLA", SLOT=3)
        self.run_until(reader, lambda: self.plugin._write_job is None)
        status = self.plugin.get_status(0)["write"]
        self.assertEqual(status["state"], "failed")
        self.assertNotIn("Hold another tag", status["message"])
        self.assertEqual(reader.scans, [2])

    def test_reads_go_before_the_write(self):
        reader = FakeWriteReader({0: [text_tag("PLA:FF0000")], 2: [blank_ntag()]})
        self.detect.state[0] = 1
        self.plugin.request_slot_scan(0)
        self.write(MATERIAL="PLA", SLOT=3)
        self.run_until(reader, lambda: self.plugin._write_job is None)
        self.assertEqual(reader.scans[:2], [0, 2])
        self.assertEqual(self.detect.info[0]["MAIN_TYPE"], "PLA")
        self.assertEqual(self.plugin.get_status(0)["write"]["state"], "done")

    def test_cancel_stops_trying(self):
        reader = FakeWriteReader({})
        self.write(MATERIAL="PLA", SLOT=1)
        self.run_until(reader, lambda: len(reader.scans) >= 2)
        self.gcode.commands["NFC_WRITE_CANCEL"](PlainGcmd(self.gcode))
        time.sleep(0.6)
        count = len(reader.scans)
        time.sleep(0.6)
        self.assertEqual(len(reader.scans), count)
        self.assertEqual(self.plugin.get_status(0)["write"]["state"], "failed")


class FakeLine(object):
    def __init__(self, log, name):
        self.log, self.name = log, name

    def open(self):
        pass

    def close(self):
        pass

    def set(self, value):
        self.log.append((self.name, int(bool(value))))


class CoilTest(unittest.TestCase):
    def test_wiring_matches_openrfid(self):
        # OpenRFID openrfid_u1_base.cfg: left = spidev2.1 + reset line 28,
        # right = spidev2.0 + reset line 25.
        reader = fm175xx.SnapmakerU1Readers()
        left, right = reader.chips
        self.assertEqual((left.t.path, left.reset_line.line_number), ("/dev/spidev2.1", 28))
        self.assertEqual((right.t.path, right.reset_line.line_number), ("/dev/spidev2.0", 25))

    def test_slot_selects_chip_and_coils(self):
        reader = fm175xx.SnapmakerU1Readers()
        log = []
        reader.upper, reader.lower = FakeLine(log, "upper"), FakeLine(log, "lower")
        used = []

        class Chip(object):
            def __init__(self, side):
                self.side = side

            def antenna(self, on):
                log.append(("antenna%d" % self.side, int(on)))

            def clear_bits(self, reg, mask):
                pass
        reader.chips = [Chip(0), Chip(1)]
        old_activate, old_sleep = fm175xx.activate_iso14443a, fm175xx.time.sleep
        fm175xx.activate_iso14443a = lambda chip: used.append(chip.side)
        fm175xx.time.sleep = lambda s: None
        try:
            for slot in range(4):
                del log[:]
                self.assertIsNone(reader.scan_slot(slot))
                upper = slot in (0, 2)
                self.assertEqual(log[:2], [("upper", int(upper)), ("lower", int(not upper))])
                self.assertEqual(log[-2:], [("upper", 0), ("lower", 0)])
        finally:
            fm175xx.activate_iso14443a, fm175xx.time.sleep = old_activate, old_sleep
        self.assertEqual(used, [0, 0, 1, 1])


if __name__ == "__main__":
    unittest.main()
