"""NFC_PA_SETUP: pressure advance options turned on and off while Klipper runs,
kept in lanetag_pa_settings.json next to printer.cfg."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ffnfc import klipper_plugin, pressure_advance  # noqa: E402
from test_klipper_platform import FakeConfig, FakePrinter, FakeSensor, FakeWebhooks  # noqa: E402
from test_plugin import FakeZmodColor  # noqa: E402
from test_pressure_advance import FakeSaveVariables, FakeSpoolman, Gcmd, WrappingGcode  # noqa: E402


class SetupGcmd(Gcmd):
    def error(self, msg):
        return ValueError(msg)


def make(platform, folder, options=None, objects=None, stock=None):
    gcode = WrappingGcode()
    gcode.commands["SET_PRESSURE_ADVANCE"] = lambda gcmd: stock.append(dict(gcmd.params)) \
        if stock is not None else None
    all_objects = {"gcode": gcode, "webhooks": FakeWebhooks(),
                   "filament_switch_sensor filament_sensor": FakeSensor()}
    all_objects.update(objects or {})
    printer = FakePrinter(all_objects)
    printer.get_start_args = lambda: {"config_file": os.path.join(folder, "printer.cfg")}
    options = dict({"lane_data": False}, **(options or {}))
    plugin = klipper_plugin.load_config(FakeConfig(printer, options), platform)
    plugin.use_spoolman = True
    plugin.spoolman = FakeSpoolman({})
    plugin._wait_background = lambda fn, *args: fn(*args)
    plugin._in_background = lambda fn, *args: None
    plugin._post = lambda fn, *args: fn(*args)
    plugin.platform.ready()
    plugin.pressure_advance.activate()
    return plugin, gcode


def setup(plugin, gcode, **params):
    gcode.info = []
    plugin.pressure_advance.cmd_NFC_PA_SETUP(SetupGcmd(gcode, **params))
    return gcode.info


class T1SetupTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.path = os.path.join(self.folder, pressure_advance.SETTINGS_FILE)

    def test_override_on_live_and_saved(self):
        stock = []
        plugin, gcode = make("flsun", self.folder, stock=stock)
        pa = plugin.pressure_advance
        self.assertFalse(pa.override)
        self.assertIsNone(plugin.platform._spool_timer)
        info = setup(plugin, gcode, OVERRIDE=1)
        self.assertTrue(pa.override)
        self.assertEqual(gcode.commands["SET_PRESSURE_ADVANCE"], pa.cmd_SET_PRESSURE_ADVANCE)
        self.assertIsNotNone(plugin.platform._spool_timer)
        with open(self.path) as handle:
            self.assertEqual(json.load(handle), {"pa_override": True})
        self.assertIn("pa_t1_04", plugin.spoolman.fields)
        self.assertIn("NFC: pressure advance override on (saved in %s)" % self.path, info)
        self.assertIn("NFC: Spoolman field pa_t1_04 created", info)
        status = pa.get_status()
        self.assertEqual((status["setup"], status["measures"], status["saved"]),
                         (True, False, {"pa_override": True}))

        # Klipper restarts: the saved choice wins over the config file.
        again, _ = make("flsun", self.folder, options={"pa_override": False})
        self.assertTrue(again.pressure_advance.override)

    def test_override_off_passes_the_slicer_value(self):
        stock = []
        plugin, gcode = make("flsun", self.folder, options={"pa_override": True}, stock=stock)
        pa = plugin.pressure_advance
        plugin.platform._active_spool_read(True, 38)
        pa._cache[38] = {"extra": {"pa_t1_04": "0.031"}, "title": "PLA"}
        setup(plugin, gcode, OVERRIDE=0)
        self.assertFalse(pa.override)
        pa.cmd_SET_PRESSURE_ADVANCE(SetupGcmd(gcode, ADVANCE="0.04"))
        self.assertEqual(stock, [{"ADVANCE": "0.04"}])

    def test_record_and_auto_refused(self):
        plugin, gcode = make("flsun", self.folder)
        with self.assertRaises(ValueError):
            setup(plugin, gcode, RECORD=1)
        with self.assertRaises(ValueError):
            setup(plugin, gcode, AUTO="missing")
        with self.assertRaises(ValueError):
            setup(plugin, gcode, OVERRIDE=1, AUTO="sometimes")
        self.assertFalse(os.path.exists(self.path))

    def test_reset_goes_back_to_the_config(self):
        plugin, gcode = make("flsun", self.folder)
        setup(plugin, gcode, OVERRIDE=1)
        info = setup(plugin, gcode, RESET=1)
        self.assertFalse(plugin.pressure_advance.override)
        self.assertFalse(os.path.exists(self.path))
        self.assertIn("NFC: pressure advance override off (back to the config file's values)", info)

    def test_no_params_reports(self):
        plugin, gcode = make("flsun", self.folder, options={"pa_override": True})
        info = setup(plugin, gcode, FIELDS=0)
        self.assertEqual(info, ["NFC: pressure advance override on"])
        self.assertFalse(os.path.exists(self.path))

    def test_bad_file_ignored(self):
        with open(self.path, "w") as handle:
            handle.write('{"pa_override": "yes", "pa_auto_calibrate": "never"')
        plugin, _ = make("flsun", self.folder)
        self.assertEqual(plugin.pressure_advance.saved, {})


class CreatorFiveSetupTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)

    def test_record_turned_on_later_records(self):
        stock = []
        gcode_objects = {"zmod_color": FakeZmodColor(4, None),
                         "save_variables": FakeSaveVariables({"afc_spool_lane1": 7})}
        plugin, gcode = make("zmod", self.folder, objects=gcode_objects)
        plugin.platform.zmod_color = gcode_objects["zmod_color"]
        gcode.commands["SET_PA_ADVANCE"] = lambda gcmd: stock.append(dict(gcmd.params))
        pa = plugin.pressure_advance
        self.assertFalse(pa.enabled)
        self.assertTrue(pa.measures())
        recorded = []
        pa.record = lambda head, value, spool, force=False: recorded.append((head, value, spool))
        setup(plugin, gcode, OVERRIDE=1, RECORD=1, AUTO="missing")
        self.assertEqual((pa.override, pa.record_enabled, pa.auto_calibrate), (True, True, "missing"))
        gcode.commands["SET_PA_ADVANCE"](SetupGcmd(gcode, ENABLE=1, T0="0.03", T1="99"))
        self.assertEqual(stock, [{"ENABLE": "1", "T0": "0.03", "T1": "99"}])
        self.assertEqual(recorded, [(0, 0.03, 7)])
        self.assertIn("pa_c5_04", plugin.spoolman.fields)

    def test_ad5x_measures_nothing(self):
        objects = {"zmod_color": FakeZmodColor(1, None)}
        plugin, gcode = make("zmod", self.folder, objects=objects)
        plugin.platform.zmod_color = objects["zmod_color"]
        self.assertFalse(plugin.pressure_advance.measures())
        with self.assertRaises(ValueError):
            setup(plugin, gcode, RECORD=1)


class KilnTest(unittest.TestCase):
    def test_not_offered(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        plugin, _ = make("kiln", folder)
        self.assertFalse(plugin.pressure_advance.setup_available())


if __name__ == "__main__":
    unittest.main()
