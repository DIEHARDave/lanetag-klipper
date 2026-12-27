"""The "klipper" platform (any Klipper printer: one toolhead, or AFC lanes),
against a minimal fake Klipper. Ported from FLSUN_NFC's T1 tests."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))

from lanetag import klipper_plugin  # noqa: E402
from lanetag.tag import Tag  # noqa: E402
from lanetag.platforms import klipper as platform  # noqa: E402


class CommandError(Exception):
    pass


class FakeReactor(object):
    NEVER = 9999999999.

    def monotonic(self):
        return 100.

    def register_timer(self, callback, waketime=None):
        return callback

    def update_timer(self, timer, waketime):
        pass

    def unregister_timer(self, timer):
        pass

    def register_async_callback(self, callback):
        callback(100.)


class FakeGcode(object):
    def __init__(self):
        self.commands, self.raw, self.info, self.scripts = {}, [], [], []
        self.ready_gcode_handlers = self.commands

    def register_command(self, name, fn, desc=None):
        self.commands[name] = fn

    def respond_raw(self, msg):
        self.raw.append(msg)

    def respond_info(self, msg):
        self.info.append(msg)

    def run_script(self, script):
        self.scripts.append(script)

    run_script_from_command = run_script


class FakeWebhooks(object):
    def __init__(self):
        self.calls = []

    def register_endpoint(self, path, callback):
        pass

    def call_remote_method(self, method, **kwargs):
        self.calls.append((method, kwargs))


class FakeSensor(object):
    class runout_helper(object):
        filament_present = True


class FakePrinter(object):
    command_error = CommandError

    def __init__(self, objects):
        self.objects = objects
        self.reactor = FakeReactor()

    def get_reactor(self):
        return self.reactor

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def register_event_handler(self, event, fn):
        pass

    def add_object(self, name, obj):
        self.objects[name] = obj


class FakeConfig(object):
    error = ValueError

    def __init__(self, printer, options):
        self.printer, self.options = printer, options

    def get_printer(self):
        return self.printer

    def get(self, name, default=None):
        return self.options.get(name, default)

    def getint(self, name, default=None, **kw):
        return int(self.options.get(name, default))

    def getfloat(self, name, default=None, **kw):
        return float(self.options.get(name, default))

    def getboolean(self, name, default=None):
        value = self.options.get(name, default)
        return value if isinstance(value, bool) else str(value).lower() in ("1", "true")

    def getchoice(self, name, choices, default=None):
        return choices[self.options.get(name, default)]

    def get_prefix_sections(self, prefix):
        return []


def text_tag(text, uid=b"\x04\x11\x22\x33\x44\x55\x66"):
    """An NTAG215 with one NDEF text record."""
    payload = b"\x02en" + text.encode()
    record = bytes([0xD1, 1, len(payload)]) + b"T" + payload
    memory = bytearray(135 * 4)
    memory[0:7] = uid[:3] + b"\x88" + uid[3:6]
    memory[12:16] = bytes([0xE1, 0x10, 131 * 4 // 8, 0x00])
    data = bytes([0x03, len(record)]) + record + b"\xfe"
    memory[16:16 + len(data)] = data
    return Tag(uid, "iso14443a", "type2", bytes(memory), sak=0x00)


def make_plugin(options=None):
    gcode, webhooks = FakeGcode(), FakeWebhooks()
    objects = {"gcode": gcode, "webhooks": webhooks,
               "filament_switch_sensor filament_sensor": FakeSensor()}
    printer = FakePrinter(objects)
    options = dict({"lane_data": False, "spoolman": False}, **(options or {}))
    plugin = klipper_plugin.load_config(FakeConfig(printer, options), "klipper")
    plugin.platform.ready()
    return plugin, gcode, webhooks


class KlipperPlatformTest(unittest.TestCase):
    def test_scan_assigns_without_prompt(self):
        plugin, gcode, webhooks = make_plugin()
        written = []
        plugin._write_lane_data = lambda slot, info: written.append((slot, info))
        scan = plugin._process(text_tag("PETG:00FF00"))
        self.assertEqual(plugin._handle_scan(scan), "assigned")
        self.assertFalse(any("prompt_begin" in r for r in gcode.raw))
        self.assertEqual(written[0][0], 1)
        self.assertEqual((written[0][1]["material"], written[0][1]["color"]), ("PETG", "00FF00"))
        # Not a Spoolman spool: the active spool is cleared.
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": None})])
        self.assertIn("The toolhead now has PETG #00FF00", gcode.info[-1])
        self.assertTrue(plugin._slots()["slots"][1]["loaded"])

    def test_keep_active_spool(self):
        plugin, gcode, webhooks = make_plugin({"clear_active_spool": False})
        plugin._handle_scan(plugin._process(text_tag("PLA:112233")))
        self.assertEqual(webhooks.calls, [])

    def test_spoolman_spool_becomes_active(self):
        plugin, gcode, webhooks = make_plugin()
        bound = []

        class FakeSpoolman(object):
            def bind_uid(self, spool, uid, fmt=None):
                bound.append((spool["id"], uid))

        plugin.spoolman = FakeSpoolman()
        plugin._in_background = lambda fn, *args: fn(*args)
        scan = plugin._process(text_tag("PLA:112233"))
        scan.spool = {"id": 20, "filament": {"material": "PLA", "color_hex": "112233"},
                      "extra": {}, "tags": []}
        plugin._handle_scan(scan)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 20})])
        self.assertEqual(bound, [(20, scan.uid)])
        self.assertIn("Spoolman spool 20", gcode.info[-1])

    # --- With AFC ------------------------------------------------------------

    def make_afc_plugin(self, current=None, weight_check=True):
        plugin, gcode, webhooks = make_plugin()

        class Lane(object):
            def __init__(self, name, prep, spool_id=None):
                self.name, self.prep_state, self.spool_id = name, prep, spool_id
                self.material, self.color = "PLA", "#ff0000"

        class Function(object):
            def get_current_lane(self):
                return current

        class Afc(object):
            pass
        afc = Afc()
        afc.lanes = {"lane1": Lane("lane1", True), "lane2": Lane("lane2", False, 20),
                     "lane3": Lane("lane3", False)}
        afc.function = Function()
        afc.disable_weight_check = not weight_check
        plugin.printer.objects["AFC"] = afc
        written = []
        plugin._write_lane_data = lambda slot, info: written.append((slot, info))
        return plugin, gcode, webhooks, afc, written

    def spool_scan(self, plugin, spool_id=20, weight=500):
        scan = plugin._process(text_tag("PLA:112233"))
        scan.spool = {"id": spool_id, "remaining_weight": weight, "extra": {}, "tags": [],
                      "filament": {"material": "PLA", "color_hex": "112233"}}
        return scan

    def test_afc_lanes_are_the_slots(self):
        plugin, gcode, _, _, _ = self.make_afc_plugin(current="lane2")
        slots = plugin._slots()
        self.assertEqual(sorted(slots["slots"]), [1, 2, 3])
        self.assertEqual(slots["current"], 2)
        self.assertTrue(slots["presence"])
        self.assertEqual(slots["slots"][1], {"material": "PLA", "color": "FF0000", "loaded": True})
        self.assertEqual(plugin.platform.slot_label(slots, 3), "Lane lane3")
        self.assertEqual([s["lane"] for s in plugin._slots_summary()["slots"]],
                         ["lane1", "lane2", "lane3"])

    def test_afc_scan_asks_for_a_lane(self):
        plugin, gcode, webhooks, _, written = self.make_afc_plugin()
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "prompt")
        self.assertTrue(any("NFC_ASSIGN SLOT=3" in r for r in gcode.raw))
        self.assertEqual((webhooks.calls, written), ([], []))

    def test_afc_spool_goes_to_the_lane(self):
        plugin, gcode, webhooks, _, written = self.make_afc_plugin()
        plugin.pending = self.spool_scan(plugin)
        plugin._assign(plugin.pending, 3, gcode.respond_info, gcode.run_script)
        # Spool 20 was on lane2: AFC refuses it on two lanes, so it leaves there.
        self.assertEqual(gcode.scripts, ["SET_SPOOL_ID LANE=lane2 SPOOL_ID=",
                                         "SET_SPOOL_ID LANE=lane3 SPOOL_ID=20"])
        # AFC sets the active spool and lane_data, not lanetag-nfc.
        self.assertEqual((webhooks.calls, written), ([], []))
        self.assertIn("Lane lane3 is now", gcode.info[-1])

    def test_afc_refused_spool_is_reported(self):
        plugin, gcode, _, afc, _ = self.make_afc_plugin()
        plugin._assign(self.spool_scan(plugin, spool_id=33), 1, gcode.respond_info,
                       gcode.run_script)
        plugin.platform._check_spools(200.)
        self.assertIn("AFC did not take Spoolman spool 33", gcode.info[-1])
        afc.lanes["lane1"].spool_id = 33
        plugin.platform._check_later("lane1", 33, "Lane lane1")
        gcode.info.clear()
        plugin.platform._check_spools(200.)
        self.assertEqual(gcode.info, [])

    def test_afc_empty_spool_is_left_out(self):
        plugin, gcode, _, _, _ = self.make_afc_plugin()
        plugin._assign(self.spool_scan(plugin, weight=0), 1, gcode.respond_info, gcode.run_script)
        self.assertEqual(gcode.scripts, [])
        self.assertIn("no filament left", gcode.info[-1])

    def test_afc_tag_without_spool_sets_material_and_color(self):
        plugin, gcode, webhooks, _, written = self.make_afc_plugin()
        plugin._assign(plugin._process(text_tag("PETG:00FF00")), 2, gcode.respond_info,
                       gcode.run_script)
        self.assertEqual(gcode.scripts, ["SET_SPOOL_ID LANE=lane2 SPOOL_ID=",
                                         "SET_MATERIAL LANE=lane2 MATERIAL=PETG",
                                         "SET_COLOR LANE=lane2 COLOR=00FF00"])
        self.assertEqual((webhooks.calls, written), ([], []))

    def test_afc_material_is_one_word(self):
        self.assertEqual(platform.afc_material("PLA SILK"), "PLA-SILK")
        self.assertIsNone(platform.afc_material("  "))

    def test_afc_lane_names_for_assign(self):
        plugin, gcode, _, _, _ = self.make_afc_plugin()
        plugin.pending = self.spool_scan(plugin, spool_id=40)
        gcode.commands["NFC_ASSIGN"](FakeGcmd(LANE="lane3"))
        self.assertEqual(gcode.scripts, ["SET_SPOOL_ID LANE=lane3 SPOOL_ID=40"])
        self.assertEqual(plugin.platform.lane_slot("nope"), None)

    def test_lane_data_producer(self):
        plugin, _, _ = make_plugin()
        self.assertIsNone(plugin.lane_data_producer())
        plugin, _, _, _, _ = self.make_afc_plugin()
        self.assertEqual(plugin.lane_data_producer(), "AFC")

    def test_lane_tags_registered(self):
        plugin, _, _ = make_plugin()
        status = plugin.printer.lookup_object("lane_tags lanetag_klipper").get_status(0.)
        self.assertEqual(status["tags"]["pending"], None)


class FakeToolhead(object):
    def __init__(self, extruder="extruder"):
        self.extruder = extruder

    def get_status(self, eventtime):
        return {"extruder": self.extruder}


class FakeVariables(object):
    def __init__(self, values=None):
        self.allVariables = dict(values or {})


def make_heads_plugin(heads=4, active="extruder", variables=None, options=None):
    """A toolchanger / IDEX printer: extruder, extruder1 .. extruder<heads-1>, no AFC."""
    gcode, webhooks = FakeGcode(), FakeWebhooks()
    objects = {"gcode": gcode, "webhooks": webhooks, "toolhead": FakeToolhead(active),
               "extruder": object(), "save_variables": FakeVariables(variables)}
    for n in range(1, heads):
        objects["extruder%d" % n] = object()
    printer = FakePrinter(objects)
    options = dict({"lane_data": False, "spoolman": False}, **(options or {}))
    plugin = klipper_plugin.load_config(FakeConfig(printer, options), "klipper")
    plugin.platform.ready()
    written = []
    plugin._write_lane_data = lambda slot, info: written.append((slot, info))
    return plugin, gcode, webhooks, written


class KlipperHeadsTest(unittest.TestCase):
    def spool_scan(self, plugin, spool_id=20):
        scan = plugin._process(text_tag("PLA:112233"))
        scan.spool = {"id": spool_id, "remaining_weight": 500, "extra": {}, "tags": [],
                      "filament": {"material": "PLA", "color_hex": "112233"}}
        return scan

    def test_one_extruder_is_one_toolhead(self):
        plugin, _, _, _ = make_heads_plugin(heads=1)
        self.assertFalse(plugin.platform.multi_head())
        self.assertEqual(sorted(plugin._slots()["slots"]), [1])

    def test_heads_are_the_slots(self):
        plugin, _, _, _ = make_heads_plugin(active="extruder2", variables={"lanetag_slot2_spool": 7})
        slots = plugin._slots()
        self.assertEqual(sorted(slots["slots"]), [1, 2, 3, 4])
        self.assertTrue(slots["toolchanger"])
        self.assertEqual(slots["current"], 3)
        self.assertTrue(slots["slots"][2]["loaded"])
        self.assertFalse(slots["slots"][1]["loaded"])
        self.assertEqual(plugin.platform.slot_label(slots, 4), "Head T3")
        self.assertEqual(plugin._lane_slot("T2"), 3)
        self.assertEqual(plugin.platform.pa_heads(), [0, 1, 2, 3])
        self.assertEqual(plugin.platform.pa_head_spool(1), 7)
        self.assertIn("T1: spool 7", plugin.platform.status_lines()[0])

    def test_heads_get_their_material_back_after_a_restart(self):
        plugin, gcode, _, _ = make_heads_plugin(variables={"lanetag_slot2_spool": 7, "lanetag_slot3_spool": 9})
        plugin.platform._heads_state[3] = {"material": "ABS", "color": ""}      # scanned since the start
        lanes = {"lane1": {"lane": "0", "material": "PLA", "color": "#FF0000"},  # a tag not in Spoolman
                 "lane2": {"lane": "1", "material": "PETG", "color": "#0000FF", "spool_id": 7},
                 "lane3": {"lane": "2", "material": "TPU", "spool_id": 8},       # another spool's
                 "lane4": {"lane": "3", "material": "PLA"},
                 "lane9": {"lane": "8", "material": "PLA"}, "odd": "text"}
        reads = []

        class Lanes(object):
            def entries(self):
                reads.append(1)
                if len(reads) == 1:
                    raise OSError("Moonraker is not up yet")
                return lanes
        plugin.lane_data = Lanes()
        plugin._stop = type("Stop", (), {"wait": staticmethod(lambda seconds: False)})()
        plugin.platform._read_heads()
        self.assertEqual(len(reads), 2)
        slots = plugin._slots()["slots"]
        self.assertEqual([slots[n]["material"] for n in (1, 2, 3, 4)], ["PLA", "PETG", "", "ABS"])
        self.assertEqual(slots[2]["color"], "0000FF")
        plugin._handle_scan(self.spool_scan(plugin))
        self.assertTrue(any("Head T1: PETG" in line for line in gcode.raw))

    def test_status_names_no_reader_after_an_unplug(self):
        plugin, _, _, _ = make_heads_plugin()
        said = []
        gcmd = type("Gcmd", (), {"respond_info": staticmethod(said.append)})()
        plugin._reader_changed("connected", "PN532 v1.6 on /dev/ttyUSB0", "")
        plugin.cmd_NFC_STATUS(gcmd)
        self.assertIn("NFC reader: PN532 v1.6 on /dev/ttyUSB0", said[-1])
        plugin._reader_changed("searching", "", "no NFC reader found")
        plugin.cmd_NFC_STATUS(gcmd)
        self.assertIn("NFC reader: searching\n  no NFC reader found", said[-1])

    def test_scan_asks_for_a_head(self):
        plugin, gcode, webhooks, written = make_heads_plugin()
        webhooks.calls.clear()
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "prompt")
        self.assertTrue(any("NFC_ASSIGN SLOT=4" in r and "Head T3" in r for r in gcode.raw))
        self.assertEqual((webhooks.calls, written), ([], []))

    def test_spool_goes_to_an_idle_head(self):
        plugin, gcode, webhooks, written = make_heads_plugin()
        webhooks.calls.clear()
        plugin._assign(self.spool_scan(plugin), 3, gcode.respond_info, gcode.run_script)
        self.assertEqual(written[0][0], 3)
        self.assertEqual(gcode.scripts, ["SAVE_VARIABLE VARIABLE=lanetag_slot3_spool VALUE=20"])
        self.assertEqual(webhooks.calls, [])  # T0 prints: its spool stays the active one
        self.assertIn("Head T2 now has", gcode.info[-1])
        self.assertEqual(plugin._slots()["slots"][3]["material"], "PLA")

    def test_spool_on_the_active_head_becomes_active(self):
        plugin, gcode, webhooks, _ = make_heads_plugin(active="extruder1")
        webhooks.calls.clear()
        plugin._assign(self.spool_scan(plugin), 2, gcode.respond_info, gcode.run_script)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 20})])
        self.assertIn("now the active spool", gcode.info[-1])

    def test_active_spool_follows_the_head(self):
        plugin, _, webhooks, _ = make_heads_plugin(variables={"lanetag_slot1_spool": 5,
                                                              "lanetag_slot3_spool": 9})
        # ready(): the poll timer runs at once and sets T0's spool
        plugin.platform._poll_head(100.)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 5})])
        plugin.platform._poll_head(102.)  # same head: nothing sent
        self.assertEqual(len(webhooks.calls), 1)
        plugin.printer.objects["toolhead"].extruder = "extruder2"
        plugin.platform._extruder_changed()
        plugin.printer.objects["toolhead"].extruder = "extruder1"
        plugin.platform._extruder_changed()
        self.assertEqual(webhooks.calls[1:], [("spoolman_set_active_spool", {"spool_id": 9}),
                                              ("spoolman_set_active_spool", {"spool_id": None})])

    def test_switches_active_spool(self):
        def switches(plugin):
            st = plugin.printer.lookup_object("lane_tags lanetag_klipper").get_status(0.)
            return st["switches_active_spool"]
        plugin, _, webhooks, _ = make_heads_plugin()
        self.assertIs(switches(plugin), False)  # Moonraker hasn't offered the method yet
        webhooks._remote_methods = {"spoolman_set_active_spool": None}
        self.assertIs(switches(plugin), True)
        plugin, _, webhooks, _ = make_heads_plugin(options={"head_active_spool": False})
        webhooks._remote_methods = {"spoolman_set_active_spool": None}
        self.assertIs(switches(plugin), False)
        plugin, _, webhooks, _ = make_heads_plugin(heads=1)  # one toolhead: a scan, not a switch
        webhooks._remote_methods = {"spoolman_set_active_spool": None}
        self.assertIs(switches(plugin), False)

    def test_head_active_spool_off(self):
        plugin, gcode, webhooks, _ = make_heads_plugin(options={"head_active_spool": False})
        plugin.platform._follow_head(force=False)  # not registered, but harmless when called
        webhooks.calls.clear()
        plugin._assign(self.spool_scan(plugin), 1, gcode.respond_info, gcode.run_script)
        self.assertEqual(webhooks.calls, [])


class FakeStatus(object):
    def __init__(self, **status):
        self.status = status

    def get_status(self, eventtime):
        return self.status


def make_m1d_plugin(tool=0, active="extruder", variables=None, sensors=True, sizes=None, options=None):
    """A Sovol M1D: tool T0 on [extruder], T1-T6 sharing [flexible_extruder]."""
    options = dict({"sovol_screen": False}, **(options or {}))  # test_sovol_screen.py has the screen
    objects = {"toolchanger": FakeStatus(tool_number=tool, tool_numbers=list(range(7)),
                                         tool_names=["tool T%d" % n for n in range(7)]),
               "flexible_extruder": object(), "nozzle_changer": object()}
    for n in range(7):
        objects["tool T%d" % n] = FakeStatus(extruder="flexible_extruder" if n else "extruder")
        if sensors:
            name = "fil_t%d" % n if n else "nozzle_filament_0"
            objects["filament_switch_sensor " + name] = FakeStatus(filament_detected=n in (0, 2))
    if sizes:
        objects["user_config"] = type("UserConfig", (), {"filepath": sizes})()
    original = FakePrinter.__init__

    def init(self, found):
        original(self, dict(found, **objects))
    FakePrinter.__init__ = init
    try:
        return make_heads_plugin(heads=1, active=active, variables=variables, options=options)
    finally:
        FakePrinter.__init__ = original


class SovolM1DTest(unittest.TestCase):
    def test_seven_heads_from_the_toolchanger(self):
        plugin, _, _, _ = make_m1d_plugin()
        self.assertEqual(plugin.platform.heads, list(range(7)))
        slots = plugin._slots()
        self.assertEqual(sorted(slots["slots"]), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(slots["current"], 1)
        self.assertEqual(plugin.platform.slot_label(slots, 7), "Head T6")

    def test_filament_sensors_say_which_heads_are_loaded(self):
        plugin, _, _, _ = make_m1d_plugin(variables={"lanetag_slot7_spool": 4})
        slots = plugin._slots()
        self.assertTrue(slots["presence"])
        self.assertEqual([n for n, s in slots["slots"].items() if s["loaded"]], [1, 3])

    def test_no_sensors_falls_back_to_the_spool(self):
        plugin, _, _, _ = make_m1d_plugin(sensors=False, variables={"lanetag_slot7_spool": 4})
        slots = plugin._slots()
        self.assertFalse(slots["presence"])
        self.assertEqual([n for n, s in slots["slots"].items() if s["loaded"]], [7])

    def test_toolchanger_names_the_active_docked_head(self):
        plugin, _, webhooks, _ = make_m1d_plugin(variables={"lanetag_slot4_spool": 9, "lanetag_slot6_spool": 8})
        head = plugin.platform.active_head
        toolhead, changer = plugin.printer.objects["toolhead"], plugin.printer.objects["toolchanger"]
        self.assertEqual(head(), 0)
        toolhead.extruder = "flexible_extruder"
        self.assertIsNone(head())               # T0 -> T3 under way: the tool is still T0
        changer.status["tool_number"] = 3
        self.assertEqual(head(), 3)
        webhooks.calls.clear()
        plugin.platform._poll_head(100.)
        changer.status["tool_number"] = 5       # same extruder: only the poll sees it
        plugin.platform._poll_head(102.)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 9}),
                                          ("spoolman_set_active_spool", {"spool_id": 8})])
        toolhead.extruder = "extruder"          # END_PRINT activates T0's extruder and leaves the tool
        self.assertEqual(head(), 0)

    def test_pressure_advance_names(self):
        plugin, _, _, _ = make_m1d_plugin(tool=3, active="flexible_extruder")
        platform = plugin.platform
        self.assertEqual(platform.pa_active_head(), 3)
        self.assertEqual(platform.pa_extruder_head("flexible_extruder"), 3)
        self.assertEqual(platform.pa_extruder_head("extruder"), 0)
        self.assertEqual([platform.pa_extruder_name(n) for n in (0, 2, 3)],
                         ["extruder", None, "flexible_extruder"])

    def test_pressure_advance_is_kept_for_the_m1d(self):
        plugin, _, _, _ = make_m1d_plugin()  # not for its host name, SPI-XI on every Sovol
        self.assertEqual(plugin.pressure_advance.field_for(3), "pa_m1d_04")
        self.assertEqual(plugin.pressure_advance.field_name(3), "PA: Sovol M1D 0.4")

    def test_active_spool_is_tried_again_until_moonraker_is_ready(self):
        plugin, _, webhooks, _ = make_m1d_plugin(variables={"lanetag_slot1_spool": 5})
        webhooks.calls.clear()
        call = webhooks.call_remote_method

        def not_registered(method, **kwargs):
            raise CommandError("Remote method '%s' not registered" % method)
        webhooks.call_remote_method = not_registered
        plugin.platform._poll_head(100.)
        webhooks.call_remote_method = call
        plugin.platform._poll_head(102.)
        plugin.platform._poll_head(104.)
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": 5})])

    def test_nozzle_size_from_the_screen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "user_config.ini")
            with open(path, "w") as f:
                f.write("[system_setting]\ntimezone_min = 0\n[printer_head_0]\nsize = 0.4\n"
                        "[printer_head_2]\nsize = 0.6\n[printer_head_3]\nsize = x\n")
            plugin, _, _, _ = make_m1d_plugin(sizes=path)
            self.assertEqual(plugin.platform.pa_nozzle(2), (0.6, False))
            self.assertIsNone(plugin.platform.pa_nozzle(3))
            self.assertIsNone(plugin.platform.pa_nozzle(9))

    def test_a_toolchanger_with_an_extruder_per_tool_is_unchanged(self):
        plugin, _, _, _ = make_heads_plugin(heads=3, active="extruder2")
        plugin.printer.objects["toolchanger"] = FakeStatus(
            tool_number=0, tool_numbers=[0, 1, 2], tool_names=["tool a", "tool b", "tool c"])
        for n, name in enumerate("abc"):
            plugin.printer.objects["tool " + name] = FakeStatus(extruder="extruder%s" % (n or ""))
        plugin.platform.ready()
        self.assertEqual((plugin.platform._tools, plugin.platform.heads), ({}, [0, 1, 2]))
        self.assertEqual(plugin.platform.active_head(), 2)


class FakeGcmd(object):
    def __init__(self, **params):
        self.params = dict((k, str(v)) for k, v in params.items())

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, minval=None):
        return int(self.params.get(name, default))

    def respond_info(self, msg):
        pass

    def error(self, msg):
        return CommandError(msg)


if __name__ == "__main__":
    unittest.main()
