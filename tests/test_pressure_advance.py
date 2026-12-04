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

from ffnfc import klipper_plugin, pressure_advance  # noqa: E402
from test_klipper_platform import (FakeConfig, FakeGcode, FakePrinter,  # noqa: E402
                                   FakeWebhooks)
from test_plugin import FakeZmodColor  # noqa: E402


class WrappingGcode(FakeGcode):
    """register_command(name, None) removes and returns the handler, as Klipper's does."""

    def register_command(self, name, fn, desc=None):
        if fn is None:
            return self.commands.pop(name, None)
        self.commands[name] = fn


class Gcmd(object):
    def __init__(self, gcode, **params):
        self.params = dict((k, str(v)) for k, v in params.items())
        self.respond_info = gcode.respond_info

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, **kw):
        value = self.params.get(name)
        return default if value is None else int(value)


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
    plugin = klipper_plugin.FfNfc(FakeConfig(printer, options))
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
        self.assertEqual(patches, [("/v1/filament/70", {"extra": {"pa_c5": "0.035"}}),
                                   ("/v1/filament/90", {"extra": {"pa_c5": "0.04"}})])
        created = [b for m, p, b in spoolman.requests if m == "POST"]
        self.assertEqual(created, [{"name": "PA: Creator 5", "field_type": "float", "order": 200}])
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
        self.assertEqual(gcode.commands["SET_PA_ADVANCE"].__name__, "<lambda>")

    def test_key_and_status(self):
        plugin, _, _ = make_c5(options={"pa_key": "c5_left", "pa_name": "Left C5"})
        status = plugin.get_status(0)["pressure_advance"]
        self.assertEqual((status["key"], status["name"], status["field"]),
                         ("c5_left", "Left C5", "pa_c5_left"))

    def test_bad_key_refused(self):
        with self.assertRaises(ValueError):
            make_c5(options={"pa_key": "C5-left"})

    def test_ad5x_default_key(self):
        gcode = WrappingGcode()
        objects = {"gcode": gcode, "webhooks": FakeWebhooks(), "zmod_color": FakeZmodColor(1, None)}
        plugin = klipper_plugin.FfNfc(FakeConfig(FakePrinter(objects), {"lane_data": False}))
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
        spoolman = FakeSpoolman({12: spool(12, 120)}, fields=["pa_u1"])
        attach_spoolman(plugin, spoolman)
        gcmd = Gcmd(gcode)
        gcode.commands["FLOW_CALIBRATE"](gcmd)
        self.assertEqual(calls, ["calibrate"])
        self.assertIn("Got pressure advance: 0.0315", gcode.info)   # still shown
        self.assertEqual(gcmd.respond_info, gcode.respond_info)     # restored
        patches = [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]
        self.assertEqual(patches, [("/v1/filament/120", {"extra": {"pa_u1": "0.0315"}})])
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
        attach_spoolman(plugin, FakeSpoolman({8: spool(8, 80, {"pa_u1": "0.041"})}))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=1))
        self.assertEqual(calls, ["reset 1"])
        self.assertEqual(flow._current_k["extruder1"], 0.041)
        self.assertEqual((flow.saved, flow.applied), (1, [1]))

    def test_reset_keeps_default_without_value(self):
        plugin, gcode, flow, _ = make_u1(spools=(3, 0, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({3: spool(3, 30, {"pa_c5": "0.05"})}))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=0))
        self.assertEqual(flow._current_k["extruder"], 0.02)
        self.assertEqual(flow.saved, 0)

    def test_apply_skipped_when_spool_changed(self):
        plugin, gcode, flow, _ = make_u1(spools=(4, 0, 0, 0))
        attach_spoolman(plugin, FakeSpoolman({4: spool(4, 40, {"pa_u1": "0.03"})}))
        plugin.pressure_advance.lookup = lambda spool_id, done: (
            plugin.printer.lookup_object("print_task_config").spools.__setitem__(0, 6), done(0.03))
        gcode.commands["FLOW_RESET_K"](Gcmd(gcode, EXTRUDER=0))
        self.assertEqual(flow._current_k["extruder"], 0.02)

    def test_apply_off_leaves_reset_alone(self):
        _, gcode, _, _ = make_u1(options={"pa_apply_on_load": False})
        self.assertEqual(gcode.commands["FLOW_RESET_K"].__name__, "flow_reset_k")
        self.assertNotEqual(gcode.commands["FLOW_CALIBRATE"].__name__, "flow_calibrate")

    def test_default_key(self):
        plugin, _, _, _ = make_u1()
        self.assertEqual(plugin.pressure_advance.field, "pa_u1")


class HelpersTest(unittest.TestCase):
    def test_extra_float(self):
        self.assertEqual(pressure_advance.extra_float({"extra": {"pa_x": "0.04"}}, "pa_x"), 0.04)
        self.assertIsNone(pressure_advance.extra_float({"extra": {"pa_x": "\"\""}}, "pa_x"))
        self.assertIsNone(pressure_advance.extra_float({"extra": {"pa_x": "99"}}, "pa_x"))
        self.assertIsNone(pressure_advance.extra_float({}, "pa_x"))

    def test_json_value(self):
        self.assertEqual(json.dumps(0.0315), "0.0315")


if __name__ == "__main__":
    unittest.main()
