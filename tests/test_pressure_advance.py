"""Auto pressure advance results: recorded from the C5's SET_PA_ADVANCE and
the U1's FLOW_CALIBRATE into the Spoolman filament field pa_<key>, and
applied to a U1 head that gets a spool with a value."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lanetag import klipper_plugin, pressure_advance  # noqa: E402
from test_klipper_platform import (FakeConfig, FakeGcode, FakePrinter,  # noqa: E402
                                   FakeWebhooks)
from test_plugin import FakeZmodColor  # noqa: E402


class WrappingGcode(FakeGcode):
    """register_command(name, None) removes and returns the handler, as Klipper's does."""

    def register_command(self, name, fn, desc=None):
        if fn is None:
            return self.commands.pop(name, None)
        self.commands[name] = fn

    def create_gcode_command(self, command, commandline, params):
        gcmd = Gcmd(self, **params)
        gcmd.commandline = commandline
        return gcmd


class Gcmd(object):
    def __init__(self, gcode, **params):
        self.params = dict((k, str(v)) for k, v in params.items())
        self.respond_info = gcode.respond_info

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, **kw):
        value = self.params.get(name)
        return default if value is None else int(value)

    def get_command_parameters(self):
        return dict(self.params)


class FakeSpoolman(object):
    def __init__(self, spools, fields=()):
        self.spools = spools
        self.fields = list(fields)
        self.requests = []

    def get_spool(self, spool_id):
        return self.spools[spool_id]

    def request(self, method, path, query=None, body=None):
        self.requests.append((method, path, body))
        if method == "GET" and path == "/v1/field/filament":
            return [{"key": k} for k in self.fields]
        if method == "POST" and path.startswith("/v1/field/filament/"):
            self.fields.append(path.rsplit("/", 1)[1])
        return {}


class FakeSaveVariables(object):
    def __init__(self, variables):
        self.allVariables = variables

    def cmd_SAVE_VARIABLE(self, gcmd):
        import ast
        self.allVariables[gcmd.get("VARIABLE")] = ast.literal_eval(gcmd.get("VALUE"))


def spool(spool_id, filament_id, extra=None):
    return {"id": spool_id, "filament": {"id": filament_id, "extra": extra or {}}}


def attach_spoolman(plugin, spoolman):
    plugin.spoolman = spoolman
    plugin._in_background = lambda fn, *args: fn(*args)
    plugin._post = lambda fn, *args: fn(*args)


# --- Creator 5 (Zmod) ---------------------------------------------------------

def make_c5(options=None, variables=None):
    gcode = WrappingGcode()
    stock = []
    gcode.commands["SET_PA_ADVANCE"] = lambda gcmd: stock.append(dict(gcmd.params))
    objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": FakeZmodColor(4, None),
               "save_variables": FakeSaveVariables(dict(variables or {}))}
    printer = FakePrinter(objects)
    options = dict({"lane_data": False, "pa_record": True}, **(options or {}))
    plugin = klipper_plugin.LaneTagKlipper(FakeConfig(printer, options))
    plugin.platform.zmod_color = objects["zmod_color"]
    plugin.platform.pa_hooks(plugin.pressure_advance)
    return plugin, gcode, stock


class CreatorFiveTest(unittest.TestCase):
    def test_measured_heads_go_to_their_spools_filaments(self):
        plugin, gcode, stock = make_c5(variables={"afc_spool_lane1": 7, "ff_nfc_slot3_spool": 9})
        spoolman = FakeSpoolman({7: spool(7, 70), 9: spool(9, 90)})
        attach_spoolman(plugin, spoolman)
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=1, T0=0.035, T1=99, T2=0.04, T3=99))
        self.assertEqual(stock, [{"ENABLE": "1", "T0": "0.035", "T1": "99", "T2": "0.04", "T3": "99"}])
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/70", {"extra": {"pa_c5_04": "0.035"}}),
                                   ("/v1/filament/90", {"extra": {"pa_c5_04": "0.04"}})])
        created = [b for m, p, b in spoolman.requests if m == "POST"]
        self.assertEqual(created, [{"name": "PA: Creator 5 0.4", "field_type": "float", "order": 200}])
        self.assertIn("SAVE_VARIABLE VARIABLE=pa_t0 VALUE=0.035\nSAVE_VARIABLE VARIABLE=pa_t0_spool VALUE=7",
                      gcode.scripts)
        self.assertEqual(plugin.pressure_advance.last["state"], "saved")

    def test_head_without_spool_is_kept_on_the_printer_only(self):
        plugin, gcode, _ = make_c5()
        spoolman = FakeSpoolman({})
        attach_spoolman(plugin, spoolman)
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=1, T0=0.03))
        self.assertEqual(spoolman.requests, [])
        self.assertEqual(plugin.pressure_advance.last["state"], "skipped")
        self.assertTrue(any("pa_t0 VALUE=0.03" in s for s in gcode.scripts))

    def test_disable_is_passed_on_unrecorded(self):
        plugin, gcode, stock = make_c5(variables={"afc_spool_lane1": 7})
        attach_spoolman(plugin, FakeSpoolman({7: spool(7, 70)}))
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=0))
        self.assertEqual(len(stock), 1)
        self.assertIsNone(plugin.pressure_advance.last)

    def test_off_by_default(self):
        plugin, gcode, stock = make_c5(options={"pa_record": False})
        self.assertFalse(plugin.pressure_advance.enabled)
        # The wrapper (installed for NFC_PA_SETUP) passes the command on and records nothing.
        recorded = []
        plugin.pressure_advance._write = recorded.append
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=1, T0="0.03"))
        self.assertEqual(stock, [{"ENABLE": "1", "T0": "0.03"}])
        self.assertEqual(recorded, [])

    def test_key_and_status(self):
        plugin, _, _ = make_c5(options={"pa_key": "c5_left", "pa_name": "Left C5"})
        status = plugin.get_status(0)["pressure_advance"]
        self.assertEqual((status["key"], status["name"], status["field"]),
                         ("c5_left", "Left C5", "pa_c5_left_04"))

    def test_bad_key_refused(self):
        with self.assertRaises(ValueError):
            make_c5(options={"pa_key": "C5-left"})

    def test_ad5x_default_key(self):
        gcode = WrappingGcode()
        objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": FakeZmodColor(1, None)}
        plugin = klipper_plugin.LaneTagKlipper(FakeConfig(FakePrinter(objects), {"lane_data": False}))
        plugin.platform.zmod_color = objects["zmod_color"]
        self.assertEqual(plugin.pressure_advance.key, "ad5x")


# --- Snapmaker U1 -------------------------------------------------------------

class FakeFlowCalibrator(object):
    def __init__(self):
        self._current_k = {"extruder": 0.02, "extruder1": 0.02, "extruder2": 0.02, "extruder3": 0.02}
        self.saved = 0
        self.applied = []

    def _save_config(self):
        self.saved += 1

    def _apply_calibrate_k(self, index):
        self.applied.append(index)


class FakeTaskConfig(object):
    def __init__(self, spools):
        self.spools = list(spools)

    def get_status(self, eventtime=None):
        return {"filament_spool_id": list(self.spools)}


class FakeToolhead(object):
    def __init__(self, index):
        self.index = index

    def get_extruder(self):
        toolhead = self

        class Extruder(object):
            extruder_index = toolhead.index
        return Extruder()


def make_u1(options=None, spools=(0, 0, 0, 0), head=0, result="Got pressure advance: 0.0315"):
    gcode = WrappingGcode()
    calls = []

    def flow_calibrate(gcmd):
        calls.append("calibrate")
        gcmd.respond_info(result)

    def flow_reset_k(gcmd):
        calls.append("reset %s" % gcmd.get_int("EXTRUDER"))
    gcode.commands["FLOW_CALIBRATE"] = flow_calibrate
    gcode.commands["FLOW_RESET_K"] = flow_reset_k
    flow = FakeFlowCalibrator()
    objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "flow_calibrator": flow,
               "print_task_config": FakeTaskConfig(spools), "toolhead": FakeToolhead(head)}
    printer = FakePrinter(objects)
    options = dict({"pa_record": True, "pa_apply_on_load": True}, **(options or {}))
    plugin = klipper_plugin.load_config(FakeConfig(printer, options), "snapmaker_u1")
    plugin.platform.pa_hooks(plugin.pressure_advance)
    return plugin, gcode, flow, calls


class SnapmakerU1Test(unittest.TestCase):
    def test_calibration_result_recorded(self):
        plugin, gcode, _, calls = make_u1(spools=(0, 0, 12, 0), head=2)
        spoolman = FakeSpoolman({12: spool(12, 120)}, fields=["pa_u1_04"])
        attach_spoolman(plugin, spoolman)
        gcmd = Gcmd(gcode)
        gcode.commands["FLOW_CALIBRATE"](gcmd)
        self.assertEqual(calls, ["calibrate"])
        self.assertIn("Got pressure advance: 0.0315", gcode.info)   # still shown
        self.assertEqual(gcmd.respond_info, gcode.respond_info)     # restored
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/120", {"extra": {"pa_u1_04": "0.0315"}})])
        self.assertEqual(plugin.pressure_advance.last["head"], 2)

    def test_out_of_range_default_not_recorded(self):
        plugin, gcode, _, _ = make_u1(spools=(5, 0, 0, 0),
                                      result="flow k is out of range, use default value:0.02")
        spoolman = FakeSpoolman({5: spool(5, 50)})
        attach_spoolman(plugin, spoolman)
        gcode.commands["FLOW_CALIBRATE"](Gcmd(gcode))
        self.assertEqual(spoolman.requests, [])
        self.assertIsNone(plugin.pressure_advance.last)

    def test_reset_applies_spools_value(self):
        plugin, gcode, flow, calls = make_u1(spools=(0, 8, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({8: spool(8, 80, {"pa_u1_04": "0.041"})}))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=1))
        self.assertEqual(calls, ["reset 1"])
        self.assertEqual(flow._current_k["extruder1"], 0.041)
        self.assertEqual((flow.saved, flow.applied), (1, [1]))

    def test_reset_keeps_default_without_value(self):
        plugin, gcode, flow, _ = make_u1(spools=(3, 0, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({3: spool(3, 30, {"pa_c5_04": "0.05"})}))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=0))
        self.assertEqual(flow._current_k["extruder"], 0.02)
        self.assertEqual(flow.saved, 0)

    def test_apply_skipped_when_spool_changed(self):
        plugin, gcode, flow, _ = make_u1(spools=(4, 0, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({4: spool(4, 40, {"pa_u1_04": "0.03"})}))
        plugin.pressure_advance.lookup = lambda spool_id, done, head=0: (
            plugin.printer.lookup_object("print_task_config").spools.__setitem__(0, 6), done(0.03))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=0))
        self.assertEqual(flow._current_k["extruder"], 0.02)

    def test_apply_off_leaves_reset_alone(self):
        _, gcode, _, _ = make_u1(options={"pa_apply_on_load": False})
        self.assertEqual(gcode.commands["FLOW_RESET_K"].__name__, "flow_reset_k")
        self.assertNotEqual(gcode.commands["FLOW_CALIBRATE"].__name__, "flow_calibrate")

    def test_default_key(self):
        plugin, _, _, _ = make_u1()
        self.assertEqual(plugin.pressure_advance.field, "pa_u1_04")


class FakeMapConfig(FakeTaskConfig):
    def __init__(self, spools, table=None):
        FakeTaskConfig.__init__(self, spools)
        self.table = list(table or [0, 1, 2, 3]) + [0] * 28

    def get_status(self, eventtime=None):
        return {"filament_spool_id": list(self.spools), "extruder_map_table": list(self.table)}


class FakeU1Sdcard(object):
    def __init__(self, dirname):
        self.sdcard_dirname = dirname


def write_gcode(dirname, grams, header=""):
    path = os.path.join(dirname, "plate.gcode")
    with open(path, "w") as handle:
        handle.write(header)
        handle.write("; HEADER_BLOCK_START\nG1 X1\n" * 50)
        handle.write("; filament used [mm] = %s\n" % ", ".join("%.2f" % (g * 300) for g in grams))
        handle.write("; filament used [g] = %s\n" % ", ".join("%.2f" % g for g in grams))
        handle.write("; total filament used [g] = %.2f\n" % sum(grams))
    return path


def make_u1_print(tmp, grams, spools, mode="missing", table=None, state="standby", header=""):
    options = {"pa_auto_calibrate": mode} if mode is not None else {}
    plugin, gcode, _, _ = make_u1(options=options, spools=spools)
    started = []
    gcode.commands["SDCARD_PRINT_FILE"] = lambda gcmd: started.append(gcmd.get("FILENAME"))
    stats = FakePrintStats()
    stats.state = state
    plugin.printer.objects.update({"print_task_config": FakeMapConfig(spools, table),
                                   "virtual_sdcard": FakeU1Sdcard(tmp), "print_stats": stats})
    plugin.platform.pa_hooks(plugin.pressure_advance)
    plugin.platform.print_hooks(plugin.pressure_advance)
    write_gcode(tmp, grams, header)
    return plugin, gcode, started


HEADER = ("; HEADER_BLOCK_START\n; HEADER_BLOCK_END\n"
          "; lanetag_map = 0:2,1:0,7:9,x\n; lanetag_bed_level = 0\n"
          "; lanetag_timelapse = 1\n; lanetag_auto_pa = %s\n")


class PrintOptionsTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse(self):
        from lanetag.platforms.snapmaker_u1 import file_print_options, parse_tool_map
        path = write_gcode(self.tmp, [1, 1], HEADER % "Always")
        self.assertEqual(file_print_options(path), {"map": "0:2,1:0,7:9,x", "bed_level": "0",
                                                    "timelapse": "1", "auto_pa": "always"})
        self.assertEqual(parse_tool_map("0:2,1:0,7:9,x"), {0: 2, 1: 0})
        self.assertEqual(file_print_options(os.path.join(self.tmp, "none.gcode")), {})

    def test_header_applied_before_used_heads(self):
        plugin, gcode, started = make_u1_print(self.tmp, [5, 3, 0, 0], spools=(29, 102, 91, 0),
                                               table=[2, 0, 2, 3], header=HEADER % "off")
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(gcode.scripts, [
            "SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=0 MAP_EXTRUDER=2",
            "SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=1 MAP_EXTRUDER=0",
            "SET_PRINT_PREFERENCES BED_LEVEL=0 TIME_LAPSE_CAMERA=1",
            "SET_PRINT_USED_EXTRUDERS EXTRUDERS=0,2",
            "SET_PRINT_PREFERENCES FLOW_CALIBRATE=0"])
        self.assertEqual(started, ["plate.gcode"])
        self.assertIn("PA: no auto PA in this print", gcode.info)

    def test_header_auto_pa_overrides_config(self):
        plugin, gcode, _ = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(29, 0, 0, 0), mode="off",
                                         header="; lanetag_auto_pa = always\n")
        plugin.pressure_advance._cache = {29: {"extra": {"pa_u1_04": "0.03"}, "title": "White"}}
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(gcode.scripts, ["SET_PRINT_USED_EXTRUDERS EXTRUDERS=0",
                                         "SET_PRINT_PREFERENCES FLOW_CALIBRATE=1 FLOW_CALIBRATE_EXTRUDERS=0"])

    def test_no_header_and_off_changes_nothing(self):
        plugin, gcode, started = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(29, 0, 0, 0), mode=None)
        self.assertTrue(plugin.pressure_advance.get_status()["print_setup"])
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(gcode.scripts, [])
        self.assertEqual(started, ["plate.gcode"])


class AutoCalibrateTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_file_filament_used(self):
        from lanetag.platforms.snapmaker_u1 import file_filament_used
        path = write_gcode(self.tmp, [0.67, 0, 7.48, 22.31, 0, 0, 0, 0])
        self.assertEqual(file_filament_used(path), [0.67, 0.0, 7.48, 22.31, 0.0, 0.0, 0.0, 0.0])
        self.assertIsNone(file_filament_used(os.path.join(self.tmp, "missing.gcode")))

    def test_only_heads_without_a_value_are_measured(self):
        plugin, gcode, started = make_u1_print(self.tmp, [5, 0, 3, 0], spools=(29, 102, 91, 0))
        pa = plugin.pressure_advance
        pa._cache = {29: {"extra": {"pa_u1_04": "0.03"}, "title": "SUNLU White"}, 91: {"extra": {}, "title": "Cocoa"}}
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME='"plate.gcode"'))
        self.assertEqual(gcode.scripts, ["SET_PRINT_USED_EXTRUDERS EXTRUDERS=0,2",
                                         "SET_PRINT_PREFERENCES FLOW_CALIBRATE=1 FLOW_CALIBRATE_EXTRUDERS=2"])
        self.assertEqual(started, ['"plate.gcode"'])
        self.assertIn("PA T0: no auto PA, spool 29 SUNLU White has pa_u1_04 = 0.03", gcode.info)
        self.assertIn("PA T2: auto PA runs (spool 91 Cocoa has no pa_u1_04)", gcode.info)

    def test_all_known_turns_calibration_off(self):
        plugin, gcode, _ = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(29, 0, 0, 0))
        plugin.pressure_advance._cache = {29: {"extra": {"pa_u1_04": "0.03"}, "title": "SUNLU White"}}
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(gcode.scripts[-1], "SET_PRINT_PREFERENCES FLOW_CALIBRATE=0")

    def test_unknown_spool_is_measured_and_looked_up(self):
        plugin, gcode, _ = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(7, 0, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({7: spool(7, 70, {"pa_u1_04": "0.04"})}))
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertIn("FLOW_CALIBRATE_EXTRUDERS=0", gcode.scripts[-1])
        self.assertEqual(plugin.pressure_advance._cache[7]["extra"], {"pa_u1_04": "0.04"})   # next print skips it

    def test_tool_map_moves_the_heads(self):
        _, gcode, _ = make_u1_print(self.tmp, [5, 2, 0, 0], spools=(0, 0, 0, 0), table=[3, 1, 2, 0])
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(gcode.scripts[0], "SET_PRINT_USED_EXTRUDERS EXTRUDERS=1,3")

    def test_always(self):
        plugin, gcode, _ = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(29, 0, 0, 0), mode="always")
        plugin.pressure_advance._cache = {29: {"extra": {"pa_u1_04": "0.03"}, "title": "SUNLU White"}}
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertIn("FLOW_CALIBRATE_EXTRUDERS=0", gcode.scripts[-1])

    def test_no_stats_or_printing_starts_unchanged(self):
        _, gcode, started = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(0, 0, 0, 0))
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="other.gcode"))
        self.assertEqual((gcode.scripts, started), ([], ["other.gcode"]))
        _, gcode, started = make_u1_print(self.tmp, [5, 0, 0, 0], spools=(0, 0, 0, 0), state="printing")
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual((gcode.scripts, started), ([], ["plate.gcode"]))

    def test_off_leaves_print_start_alone(self):
        plugin, gcode, _, _ = make_u1()
        gcode.commands["SDCARD_PRINT_FILE"] = started = (lambda gcmd: None)
        plugin.platform.pa_hooks(plugin.pressure_advance)
        self.assertIs(gcode.commands["SDCARD_PRINT_FILE"], started)

    def test_bad_mode_refused(self):
        with self.assertRaises(Exception):
            make_u1(options={"pa_auto_calibrate": "sometimes"})

    def test_print_setup_off_ignores_the_header(self):
        plugin, gcode, started = make_u1_print(self.tmp, [5, 3, 0, 0], spools=(29, 102, 91, 0),
                                               mode=None, header=HEADER % "always")
        plugin.pressure_advance.print_setup = False
        self.assertFalse(plugin.pressure_advance.get_status()["print_setup"])
        gcode.commands["SDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual((gcode.scripts, started), ([], ["plate.gcode"]))


class FakeParamsTaskConfig(FakeMapConfig):
    def __init__(self, spools, used):
        FakeMapConfig.__init__(self, spools)
        self.used = list(used)

    def get_status(self, eventtime=None):
        status = FakeMapConfig.get_status(self)
        status["extruders_used"] = list(self.used)
        return status


def make_u1_params(tmp, spools, used=(True, True, True, True), mode="missing", header=""):
    """Snapmaker Orca / the Snapmaker app: SDCARD_PRINT_FILE_WITH_PARAMETERS."""
    options = {"pa_auto_calibrate": mode} if mode is not None else {}
    plugin, gcode, _, _ = make_u1(options=options, spools=spools)
    started = []
    gcode.commands["SDCARD_PRINT_FILE"] = lambda gcmd: None
    gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"] = lambda gcmd: started.append(dict(gcmd.params))
    stats = FakePrintStats()
    stats.state = "standby"
    plugin.printer.objects.update({"print_task_config": FakeParamsTaskConfig(spools, used),
                                   "virtual_sdcard": FakeU1Sdcard(tmp), "print_stats": stats})
    plugin.platform.print_hooks(plugin.pressure_advance)
    plugin.pressure_advance.refresh = lambda spool_ids, timeout=8.: None   # the test fills the cache
    write_gcode(tmp, [1, 1, 1, 1], header)
    return plugin, gcode, started


class SnapmakerParamsTest(unittest.TestCase):
    """Snapmaker Orca's flow calibration: stored heads are left out of FLOW_CALIBRATE_EXTRUDERS."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def known(self, plugin):
        plugin.pressure_advance._cache = {29: {"extra": {"pa_u1_04": "0.03"}, "title": "White"},
                                          91: {"extra": {}, "title": "Cocoa"}}

    def test_stored_heads_left_out(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 91, 0),
                                                used=(True, False, True, False))
        self.known(plugin)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](
            Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1, MAP_TABLE="[[0, 0], [1, 2]]"))
        self.assertEqual(started, [{"FILENAME": "plate.gcode", "FLOW_CALIBRATE": "1",
                                    "MAP_TABLE": "[[0, 0], [1, 2]]",
                                    "FLOW_CALIBRATE_EXTRUDERS": "[1, 2, 3]"}])
        self.assertEqual(gcode.info, ["PA T0: no auto PA, spool 29 White has pa_u1_04 = 0.03",
                                      "PA T2: auto PA runs (spool 91 Cocoa has no pa_u1_04)"])

    def test_all_stored_turns_calibration_off(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 0, 0))
        self.known(plugin)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](
            Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1, FLOW_CALIBRATE_EXTRUDERS="[0]"))
        self.assertEqual(started[0]["FLOW_CALIBRATE"], "0")

    def test_sender_list_kept_to_its_heads(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 91, 0))
        self.known(plugin)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](
            Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1, FLOW_CALIBRATE_EXTRUDERS="[0, 2]"))
        self.assertEqual(started[0]["FLOW_CALIBRATE_EXTRUDERS"], "[2]")

    def test_unchanged_when_not_missing(self):
        for mode, header in ((None, ""), ("always", ""), (None, "; lanetag_auto_pa = always\n")):
            plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 0, 0), mode=mode, header=header)
            self.known(plugin)
            gcmd = Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1)
            gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](gcmd)
            self.assertEqual(started, [dict(gcmd.params)])

    def test_file_missing_line_counts(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 0, 0), mode=None,
                                                header="; lanetag_auto_pa = missing\n")
        self.known(plugin)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](
            Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1))
        self.assertEqual(started[0]["FLOW_CALIBRATE_EXTRUDERS"], "[1, 2, 3]")
        plugin.pressure_advance.print_setup = False     # the file's line no longer counts
        started[:] = []
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](
            Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1))
        self.assertNotIn("FLOW_CALIBRATE_EXTRUDERS", started[0])

    def test_no_flow_calibration_asked(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 0, 0))
        self.known(plugin)
        gcmd = Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=0)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](gcmd)
        self.assertEqual(started, [dict(gcmd.params)])

    def test_failure_starts_unchanged(self):
        plugin, gcode, started = make_u1_params(self.tmp, spools=(29, 0, 0, 0))
        plugin.pressure_advance.calibration_plan = None     # breaks the setup
        gcmd = Gcmd(gcode, FILENAME="plate.gcode", FLOW_CALIBRATE=1)
        gcode.commands["SDCARD_PRINT_FILE_WITH_PARAMETERS"](gcmd)
        self.assertEqual(started, [dict(gcmd.params)])


class FakeExtruder(object):
    def __init__(self, diameter, volume_type="standard"):
        self.nozzle_diameter, self.nozzle_volume_type = diameter, volume_type


class NozzleTest(unittest.TestCase):
    def test_parse_and_names(self):
        parse = pressure_advance.parse_nozzle
        self.assertEqual(parse("0.6 hf"), (0.6, True))
        self.assertEqual(parse("0.4 standard"), (0.4, False))
        self.assertEqual(parse(".25mm"), (0.25, False))
        self.assertIsNone(parse(""))
        for bad in ("big", "0.4 fast", "9"):
            with self.assertRaises(ValueError):
                parse(bad)
        self.assertEqual(pressure_advance.nozzle_suffix(0.4), "04")
        self.assertEqual(pressure_advance.nozzle_suffix(0.25), "025")
        self.assertEqual(pressure_advance.nozzle_suffix(0.6, True), "06_hf")
        self.assertEqual(pressure_advance.nozzle_label(0.6, True), "0.6 HF")

    def test_u1_heads_follow_their_own_nozzles(self):
        plugin, _, _, _ = make_u1()
        plugin.printer.objects.update({"extruder": FakeExtruder(0.4), "extruder1": FakeExtruder(0.6, "high_flow"),
                                       "extruder2": FakeExtruder(0.2)})
        pa = plugin.pressure_advance
        self.assertEqual([pa.field_for(h) for h in range(4)], ["pa_u1_04", "pa_u1_06_hf", "pa_u1_02", "pa_u1_04"])
        self.assertEqual(pa.field_name(1), "PA: Snapmaker U1 0.6 HF")
        status = pa.get_status()
        self.assertEqual(status["fields"]["1"], "pa_u1_06_hf")
        self.assertEqual(status["nozzles"]["2"], "0.2")

    def test_option_overrides_the_extruder(self):
        plugin, _, _, _ = make_u1(options={"pa_nozzle": "0.6"})
        plugin.printer.objects["extruder"] = FakeExtruder(0.4)
        self.assertEqual(plugin.pressure_advance.field_for(0), "pa_u1_06")

    def test_bad_option_refused(self):
        with self.assertRaises(Exception):
            make_u1(options={"pa_nozzle": "huge"})

    def test_another_nozzles_value_is_not_used(self):
        plugin, _, _, _ = make_u1(spools=(0, 9, 0, 0))
        plugin.printer.objects["extruder1"] = FakeExtruder(0.6)
        pa = plugin.pressure_advance
        pa._cache = {9: {"extra": {"pa_u1_04": "0.03"}, "title": "PLA"}}
        measure, skip = pa.calibration_plan([1])
        self.assertEqual(measure, {1: "spool 9 PLA has no pa_u1_06"})
        pa._cache[9]["extra"]["pa_u1_06"] = "0.02"
        self.assertEqual(pa.calibration_plan([1])[1], {1: "spool 9 PLA has pa_u1_06 = 0.02"})

    def test_result_goes_to_the_heads_nozzle_field(self):
        plugin, gcode, _, _ = make_u1(spools=(0, 0, 12, 0), head=2)
        plugin.printer.objects["extruder2"] = FakeExtruder(0.6, "high_flow")
        spoolman = FakeSpoolman({12: spool(12, 120)})
        attach_spoolman(plugin, spoolman)
        gcode.commands["FLOW_CALIBRATE"](Gcmd(gcode))
        self.assertIn(("POST", "/v1/field/filament/pa_u1_06_hf",
                       {"name": "PA: Snapmaker U1 0.6 HF", "field_type": "float", "order": 200}), spoolman.requests)
        self.assertIn(("PATCH", "/v1/filament/120", {"extra": {"pa_u1_06_hf": "0.0315"}}), spoolman.requests)


# --- pa_override ----------------------------------------------------------------

class PaGcode(WrappingGcode):
    def create_gcode_command(self, command, commandline, params):
        gcmd = Gcmd(self, **params)
        gcmd.commandline = commandline
        return gcmd


class PaGcmd(Gcmd):
    def get_command_parameters(self):
        return dict(self.params)


class FakeSdcard(object):
    pa_enable = 0
    pa_value_t0 = pa_value_t1 = pa_value_t2 = pa_value_t3 = 99.


class FakePrintStats(object):
    state = "standby"

    def get_status(self, eventtime):
        return {"state": self.state}


class FakeToolheadName(object):
    def __init__(self, name):
        self.name = name

    def get_extruder(self):
        toolhead = self

        class Extruder(object):
            def get_name(self):
                return toolhead.name
        return Extruder()


def make_override(variables, spools):
    gcode = PaGcode()
    sent = []
    gcode.commands["SET_PRESSURE_ADVANCE"] = lambda gcmd: sent.append(dict(gcmd.params))
    gcode.run_script = lambda script: gcode.scripts.append(script)
    objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": FakeZmodColor(4, None),
               "save_variables": FakeSaveVariables(dict(variables)), "virtual_sdcard": FakeSdcard(),
               "print_stats": FakePrintStats(), "toolhead": FakeToolheadName("extruder")}
    # The Creator 5's toolhead keeps [extruder] for every head; Zmod knows the picked one.
    objects["zmod_color"].status["active_tool_id"] = 1
    printer = FakePrinter(objects)
    plugin = klipper_plugin.LaneTagKlipper(FakeConfig(printer, {"lane_data": False, "pa_override": True}))
    plugin.platform.zmod_color = objects["zmod_color"]
    attach_spoolman(plugin, FakeSpoolman(spools))
    pa = plugin.pressure_advance
    pa.start_override()
    return plugin, pa, gcode, sent, objects


def c5_spool(spool_id, filament_id, pa=None, name="PLA+ 2.0 Black", field="pa_c5_04"):
    s = spool(spool_id, filament_id, {field: json.dumps(pa)} if pa is not None else {})
    s["filament"].update(name=name, material="PLA+", vendor={"name": "SUNLU"})
    return s


class OverrideTest(unittest.TestCase):
    def test_spoolman_value_replaces_the_slicers(self):
        plugin, pa, gcode, sent, _ = make_override({"afc_spool_lane2": 38}, {38: c5_spool(38, 36, 0.0333)})
        pa._watch(0.)                                   # caches the heads' spools
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04, SMOOTH_TIME=0.04))
        self.assertEqual(sent, [{"ADVANCE": "0.0333", "SMOOTH_TIME": "0.04"}])
        self.assertEqual(gcode.info[-1], "PA T1: 0.0333 from Spoolman pa_c5_04 (spool 38 SUNLU PLA+ 2.0 Black)"
                                         "; slicer 0.04")
        # The same choice again says nothing new on the console.
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04))
        self.assertEqual(len([i for i in gcode.info if i.startswith("PA T1")]), 1)

    def test_auto_pa_test_sweep_goes_through(self):
        """Zmod's _T_TEST_PA sweeps test values with SET_PRESSURE_ADVANCE EXTRUDER=extruder before
        the head is picked: they go through unchanged, with no "PA T0" line and no slicer value kept."""
        plugin, pa, gcode, sent, _ = make_override({"afc_spool_lane2": 38}, {38: c5_spool(38, 36, 0.0333)})
        pa._watch(0.)
        plugin.platform._testing = True
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, EXTRUDER="extruder", ADVANCE=0.015))
        self.assertEqual(sent, [{"EXTRUDER": "extruder", "ADVANCE": "0.015"}])
        self.assertFalse([i for i in gcode.info if i.startswith("PA T")])
        self.assertEqual(pa._slicer, {})
        plugin.platform._testing = False
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04))
        self.assertEqual(sent[-1]["ADVANCE"], "0.0333")

    def test_extruder_parameter_picks_the_head(self):
        plugin, pa, gcode, sent, _ = make_override({"afc_spool_lane4": 5}, {5: c5_spool(5, 50, 0.05)})
        pa._watch(0.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, EXTRUDER="extruder3", ADVANCE=0.02))
        self.assertEqual(sent[-1]["ADVANCE"], "0.05")

    def test_slicer_value_when_nothing_is_stored(self):
        plugin, pa, gcode, sent, _ = make_override({"afc_spool_lane2": 38}, {38: c5_spool(38, 36)})
        pa._watch(0.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04))
        self.assertEqual(sent[-1]["ADVANCE"], "0.04")
        self.assertIn("slicer value (spool 38 SUNLU PLA+ 2.0 Black has no pa_c5_04)", gcode.info[-1])
        plugin2, pa2, gcode2, sent2, _ = make_override({}, {})
        gcode2.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode2, ADVANCE=0.04))
        self.assertIn("slicer value (no spool known for T1)", gcode2.info[-1])

    def test_auto_pa_wins(self):
        plugin, pa, gcode, sent, objects = make_override({"afc_spool_lane2": 38},
                                                         {38: c5_spool(38, 36, 0.0333)})
        objects["virtual_sdcard"].pa_enable = 1
        objects["virtual_sdcard"].pa_value_t1 = 0.031
        pa._watch(0.)
        # The C5 firmware has already rewritten the line to the measured value.
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.031))
        self.assertEqual(sent[-1]["ADVANCE"], "0.031")
        self.assertEqual(gcode.info[-1], "PA T1: 0.031 from Auto PA (measured this print)")

    def test_swap_while_paused_applies_the_new_spool(self):
        variables = {"afc_spool_lane1": 7}
        plugin, pa, gcode, sent, objects = make_override(
            variables, {7: c5_spool(7, 70, 0.03), 9: c5_spool(9, 90, 0.045, "PLA+ 2.0 Red")})
        objects["zmod_color"].status["active_tool_id"] = 0
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        objects["print_stats"].state = "paused"
        objects["save_variables"].allVariables["afc_spool_lane1"] = 9   # spool swapped in lane 1
        pa._watch(2.)
        self.assertEqual(gcode.scripts[-1], "SET_PRESSURE_ADVANCE EXTRUDER=extruder ADVANCE=0.045 LANETAG_SWAP=1")
        self.assertIn("PA T0: 0.045 from Spoolman pa_c5_04 (spool 9 SUNLU PLA+ 2.0 Red), after the swap",
                      gcode.info)
        # The line goes on to Klipper as chosen, without the marker.
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, EXTRUDER="extruder", ADVANCE="0.045",
                                                      LANETAG_SWAP="1"))
        self.assertEqual(sent[-1], {"EXTRUDER": "extruder", "ADVANCE": "0.045"})

    def test_swap_applied_after_resume_when_the_lookup_was_late(self):
        plugin, pa, gcode, sent, objects = make_override(
            {"afc_spool_lane1": 7}, {7: c5_spool(7, 70, 0.03), 9: c5_spool(9, 90, 0.045)})
        objects["zmod_color"].status["active_tool_id"] = 0
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        objects["print_stats"].state = "paused"
        objects["save_variables"].allVariables["afc_spool_lane1"] = 9
        fetched = pa._cache.pop(9, None)               # the lookup has not come back yet
        pa.prefetch = lambda spool_id: None
        pa._watch(2.)
        self.assertEqual([s for s in gcode.scripts if s.startswith("SET_PRESSURE_ADVANCE")], [])
        objects["print_stats"].state = "printing"      # resumed
        pa._cache[9] = fetched or {"extra": {"pa_c5_04": "0.045"}, "title": "PLA"}
        pa._watch(4.)
        self.assertEqual(gcode.scripts[-1], "SET_PRESSURE_ADVANCE EXTRUDER=extruder ADVANCE=0.045 LANETAG_SWAP=1")
        pa._watch(6.)                                   # applied once
        self.assertEqual(len([s for s in gcode.scripts if s.startswith("SET_PRESSURE_ADVANCE")]), 1)

    def test_swap_to_a_spool_without_a_value_goes_back_to_the_slicers(self):
        plugin, pa, gcode, sent, objects = make_override(
            {"afc_spool_lane2": 7}, {7: c5_spool(7, 70, 0.03), 9: c5_spool(9, 90)})
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04))
        self.assertEqual(sent[-1]["ADVANCE"], "0.03")
        objects["print_stats"].state = "paused"
        objects["save_variables"].allVariables["afc_spool_lane2"] = 9
        pa._watch(2.)
        self.assertEqual(gcode.scripts[-1], "SET_PRESSURE_ADVANCE EXTRUDER=extruder ADVANCE=0.04 LANETAG_SWAP=1")
        self.assertIn("slicer value (spool 9 SUNLU PLA+ 2.0 Black has no pa_c5_04)", gcode.info[-1])

    def test_auto_pa_is_not_used_after_a_swap(self):
        plugin, pa, gcode, sent, objects = make_override(
            {"afc_spool_lane2": 7}, {7: c5_spool(7, 70, 0.03), 9: c5_spool(9, 90, 0.045)})
        objects["virtual_sdcard"].pa_enable = 1
        objects["virtual_sdcard"].pa_value_t1 = 0.031
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        objects["print_stats"].state = "paused"
        objects["save_variables"].allVariables["afc_spool_lane2"] = 9
        pa._watch(2.)
        objects["print_stats"].state = "printing"
        # The firmware rewrote the file's line to the old spool's measured value.
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.031))
        self.assertEqual(sent[-1]["ADVANCE"], "0.045")
        # A new print measures again: Auto PA counts once more.
        objects["print_stats"].state = "standby"
        pa._watch(4.)
        objects["print_stats"].state = "printing"
        pa._watch(6.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.031))
        self.assertEqual(sent[-1]["ADVANCE"], "0.031")

    def test_creator5_head_comes_from_zmod_not_the_toolhead(self):
        """The C5 reported "PA T0 ... spool 102" while head 4 printed: the toolhead says
        [extruder] for every head. Zmod's active_tool_id names the head."""
        plugin, pa, gcode, sent, objects = make_override(
            {"afc_spool_lane1": 102, "afc_spool_lane4": 29},
            {102: c5_spool(102, 1020), 29: c5_spool(29, 290, 0.0317, "PLA White")})
        objects["zmod_color"].status["active_tool_id"] = 3
        pa._watch(0.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.0317))
        self.assertEqual(gcode.info[-1], "PA T3: 0.0317 from Spoolman pa_c5_04 (spool 29 SUNLU PLA+ PLA White)")
        # No head picked (between prints): the toolhead's extruder, as before
        objects["zmod_color"].status["active_tool_id"] = -1
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.02))
        self.assertTrue(gcode.info[-1].startswith("PA T0: 0.02 from slicer value (spool 102"))

    def test_creator5_swap_on_a_head_not_picked_waits(self):
        plugin, pa, gcode, sent, objects = make_override(
            {"afc_spool_lane3": 7}, {7: c5_spool(7, 70, 0.03), 9: c5_spool(9, 90, 0.045)})
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        objects["print_stats"].state = "paused"
        objects["save_variables"].allVariables["afc_spool_lane3"] = 9   # head 3, head 2 is picked
        pa._watch(2.)
        self.assertEqual([x for x in gcode.scripts if x.startswith("SET_PRESSURE_ADVANCE")], [])
        objects["print_stats"].state = "printing"
        objects["zmod_color"].status["active_tool_id"] = 2      # picked: its line gets the new value
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.04))
        self.assertEqual(sent[-1]["ADVANCE"], "0.045")

    def test_no_apply_when_printing_or_value_missing(self):
        plugin, pa, gcode, sent, objects = make_override({"afc_spool_lane1": 7},
                                                         {7: c5_spool(7, 70), 9: c5_spool(9, 90)})
        objects["print_stats"].state = "printing"
        pa._watch(0.)
        objects["save_variables"].allVariables["afc_spool_lane1"] = 9
        pa._watch(2.)                                   # printing: the next slicer line handles it
        objects["print_stats"].state = "paused"
        pa._watch(4.)
        self.assertEqual([s for s in gcode.scripts if s.startswith("SET_PRESSURE_ADVANCE")], [])

    def test_override_off_leaves_the_command(self):
        plugin, gcode, _ = make_c5()
        self.assertNotIn("SET_PRESSURE_ADVANCE", gcode.commands)

    def test_ad5x_uses_the_loaded_slot(self):
        gcode = PaGcode()
        sent = []
        gcode.commands["SET_PRESSURE_ADVANCE"] = lambda gcmd: sent.append(dict(gcmd.params))
        color = FakeZmodColor(1, None)
        color.status["channel"] = 3
        objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": color,
                   "save_variables": FakeSaveVariables({"ff_nfc_slot3_spool": 12}),
                   "toolhead": FakeToolheadName("extruder")}
        plugin = klipper_plugin.LaneTagKlipper(FakeConfig(FakePrinter(objects),
                                                 {"lane_data": False, "pa_override": True}))
        plugin.platform.zmod_color = color
        attach_spoolman(plugin, FakeSpoolman({12: c5_spool(12, 120, 0.06, field="pa_ad5x_04")}))
        plugin.pressure_advance.start_override()
        plugin.pressure_advance._watch(0.)
        gcode.commands["SET_PRESSURE_ADVANCE"](PaGcmd(gcode, ADVANCE=0.02))
        self.assertEqual(sent[-1]["ADVANCE"], "0.06")
        self.assertIn("Spoolman pa_ad5x_04 (spool 12", gcode.info[-1])


class HelpersTest(unittest.TestCase):
    def test_extra_float(self):
        self.assertEqual(pressure_advance.extra_float({"extra": {"pa_x": "0.04"}}, "pa_x"), 0.04)
        self.assertIsNone(pressure_advance.extra_float({"extra": {"pa_x": "\"\""}}, "pa_x"))
        self.assertIsNone(pressure_advance.extra_float({"extra": {"pa_x": "99"}}, "pa_x"))
        self.assertIsNone(pressure_advance.extra_float({}, "pa_x"))

    def test_json_value(self):
        self.assertEqual(json.dumps(0.0315), "0.0315")


# --- NFC_PA_CALIBRATE -----------------------------------------------------------

class DispatchGcode(WrappingGcode):
    """run_script_from_command runs registered commands (one per line), records the rest."""

    def run_script(self, script):
        for line in script.split("\n"):
            self.scripts.append(line)
            name = line.split(" ", 1)[0]
            if name in self.commands:
                params = dict(p.split("=", 1) for p in line.split(" ")[1:] if "=" in p)
                gcmd = Gcmd(self, **params)
                self.commands[name](gcmd)

    run_script_from_command = run_script


class FakeHomedToolhead(FakeToolhead):
    def __init__(self, index, homed="xyz"):
        FakeToolhead.__init__(self, index)
        self.homed = homed

    def get_status(self, eventtime):
        return {"homed_axes": self.homed}


def make_u1_calibrate(spools, results, options=None):
    gcode = DispatchGcode()
    toolhead = FakeHomedToolhead(0)
    answers = list(results)

    def flow_calibrate(gcmd):
        gcmd.respond_info(answers.pop(0))

    def switch(head):
        def run(gcmd):
            toolhead.index = head
        return run
    gcode.commands["FLOW_CALIBRATE"] = flow_calibrate
    for head in range(4):
        gcode.commands["T%d" % head] = switch(head)
    objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "flow_calibrator": FakeFlowCalibrator(),
               "print_task_config": FakeTaskConfig(spools), "toolhead": toolhead}
    printer = FakePrinter(objects)
    printer.is_shutdown = lambda: False
    plugin = klipper_plugin.load_config(FakeConfig(printer, dict({"pa_override": True}, **(options or {}))),
                                        "snapmaker_u1")
    plugin.platform.pa_hooks(plugin.pressure_advance)
    return plugin, gcode


class PaCalibrateTest(unittest.TestCase):
    def test_u1_measures_only_missing(self):
        plugin, gcode = make_u1_calibrate((5, 0, 7, 9), ["Got pressure advance: 0.0271",
                                                         "flow k is out of range, use default value:0.02"])
        spoolman = FakeSpoolman({5: spool(5, 50), 7: spool(7, 70, {"pa_u1_04": "0.03"}), 9: spool(9, 90)},
                                fields=["pa_u1_04"])
        attach_spoolman(plugin, spoolman)
        pa = plugin.pressure_advance
        self.assertTrue(pa.can_calibrate())
        pa.cmd_NFC_PA_CALIBRATE(Gcmd(gcode, HEAD="ALL"))
        self.assertEqual([s for s in gcode.scripts if not s.startswith("SAVE_VARIABLE")],
                         ["T0", "FLOW_CALIBRATE", "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0",
                          "T3", "FLOW_CALIBRATE", "SET_HEATER_TEMPERATURE HEATER=extruder3 TARGET=0"])
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/50", {"extra": {"pa_u1_04": "0.0271"}})])
        self.assertIn("PA T1: skipped, no Spoolman spool on this head", gcode.info)
        self.assertIn("PA T2: skipped, spool 7 has pa_u1_04 = 0.03", gcode.info)
        self.assertIn("PA T3: no value measured", gcode.info)
        self.assertIn("PA calibration: 1 of 4 head(s) measured", gcode.info)

    def test_u1_one_head_measured_again(self):
        plugin, gcode = make_u1_calibrate((0, 0, 7, 0), ["Got pressure advance: 0.025"])
        spoolman = FakeSpoolman({7: spool(7, 70, {"pa_u1_04": "0.03"})}, fields=["pa_u1_04"])
        attach_spoolman(plugin, spoolman)
        plugin.pressure_advance.cmd_NFC_PA_CALIBRATE(Gcmd(gcode, HEAD="2", MISSING=0))
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/70", {"extra": {"pa_u1_04": "0.025"}})])

    def test_refused_while_printing_and_bad_head(self):
        plugin, gcode = make_u1_calibrate((5, 0, 0, 0), [])
        attach_spoolman(plugin, FakeSpoolman({}))
        pa = plugin.pressure_advance
        with self.assertRaises(Exception):
            pa.cmd_NFC_PA_CALIBRATE(Gcmd(gcode, HEAD="7"))
        stats = FakePrintStats()
        stats.state = "printing"
        plugin.printer.objects["print_stats"] = stats
        with self.assertRaises(Exception):
            pa.cmd_NFC_PA_CALIBRATE(Gcmd(gcode))
        self.assertEqual(gcode.scripts, [])

    def test_c5_runs_zmod_test_and_restores_its_value(self):
        gcode = DispatchGcode()
        zmod_color = FakeZmodColor(4, None)
        zmod_color.physical_pa = [99.0, 0.04, 99.0, 99.0]

        def test_pa(gcmd):
            zmod_color.physical_pa[int(gcmd.get("T_FIZ"))] = 0.0333
        gcode.commands["_T_TEST_PA"] = test_pa
        objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": zmod_color,
                   "save_variables": FakeSaveVariables({"afc_spool_lane2": 7}),
                   "toolhead": FakeHomedToolhead(0, homed="xy")}
        printer = FakePrinter(objects)
        printer.is_shutdown = lambda: False
        plugin = klipper_plugin.LaneTagKlipper(FakeConfig(printer, {"lane_data": False, "pa_override": True}))
        plugin.platform.zmod_color = zmod_color
        spoolman = FakeSpoolman({7: spool(7, 70)}, fields=["pa_c5_04"])
        attach_spoolman(plugin, spoolman)
        plugin.pressure_advance.cmd_NFC_PA_CALIBRATE(Gcmd(gcode, HEAD="1"))
        self.assertEqual([s for s in gcode.scripts if not s.startswith("SAVE_VARIABLE")],
                         ["G28", "_T_TEST_PA T_FIZ=1 SAVE=1", "M104 T1 S0", "_T_OUT"])
        self.assertEqual(zmod_color.physical_pa, [99.0, 0.04, 99.0, 99.0])
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/70", {"extra": {"pa_c5_04": "0.0333"}})])

    def test_background_returns_then_runs(self):
        plugin, gcode = make_u1_calibrate((5, 0, 0, 0), ["Got pressure advance: 0.0271"])
        attach_spoolman(plugin, FakeSpoolman({5: spool(5, 50)}, fields=["pa_u1_04"]))
        pa = plugin.pressure_advance
        gcode.commands["NFC_PA_CALIBRATE"] = pa.cmd_NFC_PA_CALIBRATE
        queued = []
        plugin.reactor.register_callback = queued.append
        pa.cmd_NFC_PA_CALIBRATE(Gcmd(gcode, HEAD="0", BACKGROUND=1))
        self.assertEqual(gcode.scripts, [])
        self.assertTrue(pa.get_status()["calibration"]["running"])
        self.assertTrue(pa.get_status()["calibrate"])
        queued[0](100.)
        self.assertEqual(gcode.scripts[0], "NFC_PA_CALIBRATE HEAD=0 MISSING=1")
        self.assertIn("FLOW_CALIBRATE", gcode.scripts)
        self.assertEqual(pa.get_status()["calibration"],
                         {"running": False, "message": "PA calibration: 1 of 1 head(s) measured"})


# --- Creator 5 print start: the file's "; lanetag_*" options -------------------

def make_c5_print(tmp, header, variables=None, spools=None, options=None, plate_3mf=False, tools=4):
    gcode = DispatchGcode()
    started, tested = [], []
    variables = dict({"print_autopa": 1, "print_leveling": 0}, **(variables or {}))
    zmod_color = FakeZmodColor(tools, None)
    zmod_color.physical_pa = [99.0, 99.0, 99.0, 99.0]

    def save_variable(gcmd):
        variables[gcmd.get("VARIABLE")] = int(gcmd.get("VALUE"))

    def test_pa(gcmd):
        tested.append(int(gcmd.get("T_FIZ")))
        zmod_color.physical_pa[int(gcmd.get("T_FIZ"))] = 0.04
    gcode.commands["_ZSDCARD_PRINT_FILE"] = lambda gcmd: started.append(dict(gcmd.params))
    gcode.commands["_T_TEST_PA"] = test_pa
    gcode.commands["_T_PREPARE"] = lambda gcmd: gcode.prepared.append(dict(gcmd.params))
    gcode.prepared = []
    gcode.commands["SAVE_VARIABLE"] = save_variable
    objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": zmod_color,
               "save_variables": FakeSaveVariables(variables), "virtual_sdcard": FakeU1Sdcard(tmp)}
    printer = FakePrinter(objects)
    printer.is_shutdown = lambda: False
    plugin = klipper_plugin.LaneTagKlipper(FakeConfig(printer, dict({"lane_data": False}, **(options or {}))))
    plugin.platform.zmod_color = zmod_color
    attach_spoolman(plugin, FakeSpoolman(spools or {}, fields=["pa_c5_04"]))
    plugin.platform.print_hooks(plugin.pressure_advance)
    if plate_3mf:
        import zipfile
        with zipfile.ZipFile(os.path.join(tmp, "plate.3mf"), "w") as archive:
            archive.writestr("Metadata/plate_2.gcode", header + "G1 X1\n")
    else:
        with open(os.path.join(tmp, "plate.gcode"), "w") as handle:
            handle.write(header + "G1 X1\n")
    return plugin, gcode, started, tested, variables


C5_HEADER = ("; HEADER_BLOCK_START\n; HEADER_BLOCK_END\n"
             "; lanetag_map = 0:2,1:0\n; lanetag_bed_level = 1\n; lanetag_auto_pa = %s\n")


class CreatorFivePrintTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_map_and_options_applied(self):
        plugin, gcode, started, _, variables = make_c5_print(self.tmp, C5_HEADER % "off")
        self.assertTrue(plugin.platform.print_setup)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(variables["print_leveling"], 1)
        self.assertEqual(variables["print_autopa"], 0)
        self.assertEqual(started, [{"FILENAME": '"plate.gcode"', "SILENT": "1", "AUTO_ASSIGN": "0",
                                    "T0": "3", "T1": "1"}])
        self.assertIn("Print setup: T0 prints from head 3", gcode.info)

    def test_sender_slots_and_choices_win(self):
        """OrcaSlicer's Flashforge send dialog (Zmod orca_ff) passes its own slots, leveling and
        Auto PA: the file's map and choices don't override them; "missing" still applies."""
        spools = {7: c5_spool(7, 70, pa="0.031")}
        plugin, gcode, started, tested, variables = make_c5_print(
            self.tmp, C5_HEADER % "missing", variables={"afc_spool_lane1": 7, "print_leveling": 0}, spools=spools)
        gcmd = Gcmd(gcode, FILENAME="plate.gcode", SILENT=1, AUTO_ASSIGN=0, T0=1, T1=2)
        gcode.commands["_ZSDCARD_PRINT_FILE"](gcmd)
        self.assertEqual(started, [dict(gcmd.params)])
        self.assertEqual(variables["print_leveling"], 0)
        self.assertIn("Print setup: slots, bed leveling and Auto PA as the sender chose", gcode.info)
        gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=0))
        self.assertEqual(tested, [])

    def test_3mf_plate(self):
        plugin, gcode, started, _, _ = make_c5_print(self.tmp, C5_HEADER % "off", plate_3mf=True)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.3mf", PLATE=2))
        self.assertEqual(started, [{"FILENAME": '"plate.3mf"', "PLATE": "2", "SILENT": "1",
                                    "AUTO_ASSIGN": "0", "T0": "3", "T1": "1"}])

    def test_no_options_starts_unchanged(self):
        plugin, gcode, started, _, _ = make_c5_print(self.tmp, "; HEADER_BLOCK_START\n")
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(started, [{"FILENAME": "plate.gcode"}])
        self.assertEqual(gcode.scripts, [])

    def test_auto_pa_missing_skips_stored_heads(self):
        spools = {7: c5_spool(7, 70, pa="0.031"), 8: c5_spool(8, 80)}
        plugin, gcode, started, tested, variables = make_c5_print(
            self.tmp, C5_HEADER % "missing", variables={"afc_spool_lane1": 7, "afc_spool_lane3": 8},
            spools=spools)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(variables["print_autopa"], 1)
        # PRINT_ZCOLOR then tests the used heads
        for head in (0, 2):
            gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=head))
        self.assertEqual(tested, [2])
        self.assertEqual(plugin.platform.zmod_color.physical_pa[:3], [0.031, 99.0, 0.04])
        self.assertTrue(any(line.startswith("PA T0: no auto PA, spool 7") for line in gcode.info))

    def run_missing_start(self, purge_all):
        """Heads 0 and 1 have stored values, head 2 doesn't; head 1 is the start head."""
        spools = {7: c5_spool(7, 70, pa="0.031"), 8: c5_spool(8, 80, pa="0.029"), 9: c5_spool(9, 90)}
        plugin, gcode, started, tested, _ = make_c5_print(
            self.tmp, C5_HEADER % "missing", spools=spools,
            variables={"afc_spool_lane1": 7, "afc_spool_lane2": 8, "afc_spool_lane3": 9,
                       "purge_all_extruders": purge_all})
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        for head in (0, 1, 2):  # PRINT_ZCOLOR: Auto PA for the used heads, then the start head
            gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=head))
        gcode.run_script("_T_PREPARE T=1 BED_TEMP=60.0 FULL=0")
        return tested, gcode.prepared

    def test_skipped_heads_purged_like_zmod(self):
        tested, prepared = self.run_missing_start(1)
        self.assertEqual(tested, [2])
        self.assertEqual(prepared, [{"T": "0", "BED_TEMP": "60.0", "FULL": "1"},
                                    {"T": "1", "BED_TEMP": "60.0", "FULL": "0"}])

    def test_skipped_heads_not_purged_without_purge_all(self):
        tested, prepared = self.run_missing_start(0)
        self.assertEqual(prepared, [{"T": "1", "BED_TEMP": "60.0", "FULL": "0"}])

    def test_auto_pa_always_measures_all(self):
        spools = {7: c5_spool(7, 70, pa="0.031")}
        plugin, gcode, started, tested, _ = make_c5_print(
            self.tmp, C5_HEADER % "always", variables={"afc_spool_lane1": 7}, spools=spools)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=0))
        self.assertEqual(tested, [0])

    def test_pa_auto_calibrate_option_without_header(self):
        spools = {7: c5_spool(7, 70, pa="0.031")}
        plugin, gcode, started, tested, _ = make_c5_print(
            self.tmp, "", variables={"afc_spool_lane1": 7}, spools=spools,
            options={"pa_auto_calibrate": "missing"})
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=0))
        self.assertEqual(tested, [])
        self.assertEqual(started, [{"FILENAME": "plate.gcode"}])


class Ad5xPrintTest(unittest.TestCase):
    """The AD5X (one head, an IFS): the file's map picks IFS slots; no Auto PA per head."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_map_picks_slots(self):
        plugin, gcode, started, _, variables = make_c5_print(self.tmp, C5_HEADER % "off", tools=1)
        self.assertTrue(plugin.platform.print_setup)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertEqual(variables["print_leveling"], 1)
        self.assertEqual(started, [{"FILENAME": '"plate.gcode"', "SILENT": "1", "AUTO_ASSIGN": "0",
                                    "T0": "3", "T1": "1"}])
        self.assertIn("Print setup: T0 prints from slot 3", gcode.info)

    def test_no_auto_pa_hook(self):
        spools = {7: c5_spool(7, 70, pa="0.031")}
        plugin, gcode, started, tested, _ = make_c5_print(
            self.tmp, C5_HEADER % "missing", variables={"afc_spool_lane1": 7}, spools=spools, tools=1)
        gcode.commands["_ZSDCARD_PRINT_FILE"](Gcmd(gcode, FILENAME="plate.gcode"))
        self.assertIsNone(plugin.platform._t_test_pa)
        self.assertIsNone(plugin.platform._auto_pa)
        gcode.commands["_T_TEST_PA"](Gcmd(gcode, T_FIZ=0))
        self.assertEqual(tested, [0])


if __name__ == "__main__":
    unittest.main()
