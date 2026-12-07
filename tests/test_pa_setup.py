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

from lanetag import klipper_plugin, pressure_advance  # noqa: E402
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
    plugin.pressure_advance.load_saved()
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


class VariablesTest(unittest.TestCase):
    """A printer with [save_variables] keeps the choices there (lanetag_pa_*)."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.path = os.path.join(self.folder, pressure_advance.SETTINGS_FILE)
        self.variables = {"print_autopa": 1}

    def make(self, options=None):
        objects = {"zmod_color": FakeZmodColor(4, None),
                   "save_variables": FakeSaveVariables(self.variables)}
        plugin, gcode = make("zmod", self.folder, options=options, objects=objects)
        plugin.platform.zmod_color = objects["zmod_color"]
        return plugin, gcode

    def test_setup_writes_variables(self):
        plugin, gcode = self.make()
        info = setup(plugin, gcode, OVERRIDE=1, AUTO="missing", PRINT_SETUP=0, FIELDS=0)
        self.assertEqual((self.variables["lanetag_pa_override"], self.variables["lanetag_pa_auto"],
                          self.variables["lanetag_print_setup"]), (1, "missing", 0))
        self.assertNotIn("lanetag_pa_record", self.variables)
        self.assertFalse(os.path.exists(self.path))
        pa = plugin.pressure_advance
        self.assertEqual((pa.override, pa.auto_calibrate, pa.print_setup), (True, "missing", False))
        self.assertIn("NFC: pressure advance override on, record off, auto calibrate missing,"
                      " print setup off (saved in save_variables)", info)
        status = pa.get_status()
        self.assertEqual((status["saved_in"], status["print_setup"], status["print_setup_enabled"]),
                         ("variables", False, False))

        again, _ = self.make(options={"pa_override": False})
        self.assertTrue(again.pressure_advance.override)
        self.assertFalse(again.pressure_advance.print_setup)

    def test_save_variable_from_anywhere(self):
        plugin, gcode = self.make()
        pa = plugin.pressure_advance
        self.variables["lanetag_pa_override"] = 1
        self.variables["lanetag_pa_auto"] = "Missing"
        pa._watch_variables(100.)
        self.assertEqual((pa.override, pa.auto_calibrate), (True, "missing"))
        self.assertEqual(gcode.commands["SET_PRESSURE_ADVANCE"], pa.cmd_SET_PRESSURE_ADVANCE)
        self.variables["lanetag_pa_override"] = None        # back to the config file
        pa._watch_variables(100.)
        self.assertFalse(pa.override)
        self.variables["lanetag_pa_override"] = "yes"       # not a choice: ignored
        pa._watch_variables(100.)
        self.assertFalse(pa.override)

    def test_reset_unsets_variables(self):
        plugin, gcode = self.make(options={"pa_record": True})
        setup(plugin, gcode, RECORD=0, FIELDS=0)
        self.assertEqual(self.variables["lanetag_pa_record"], 0)
        self.assertFalse(plugin.pressure_advance.record_enabled)
        setup(plugin, gcode, RESET=1, FIELDS=0)
        self.assertIsNone(self.variables["lanetag_pa_record"])
        self.assertTrue(plugin.pressure_advance.record_enabled)
        self.assertEqual(plugin.pressure_advance.saved, {})

    def test_old_file_moves_into_variables(self):
        with open(self.path, "w") as handle:
            json.dump({"pa_override": True, "pa_auto_calibrate": "always"}, handle)
        self.variables["lanetag_pa_auto"] = "missing"       # already there: wins
        plugin, _ = self.make()
        pa = plugin.pressure_advance
        self.assertEqual((pa.override, pa.auto_calibrate), (True, "missing"))
        # Not in klippy:ready (upstream Klipper's SAVE_VARIABLE pauses the reactor): first tick.
        self.assertNotIn("lanetag_pa_override", self.variables)
        self.assertTrue(os.path.exists(self.path))
        pa._watch_variables(100.)
        self.assertTrue(pa.override)
        self.assertEqual(self.variables["lanetag_pa_override"], 1)
        self.assertEqual(self.variables["lanetag_pa_auto"], "missing")
        self.assertFalse(os.path.exists(self.path))

    def test_file_already_in_variables_removed(self):
        with open(self.path, "w") as handle:
            json.dump({"pa_override": True}, handle)
        self.variables["lanetag_pa_override"] = 1
        plugin, _ = self.make()
        self.assertTrue(plugin.pressure_advance.override)
        self.assertFalse(os.path.exists(self.path))

    def test_setup_before_the_move_wins(self):
        with open(self.path, "w") as handle:
            json.dump({"pa_override": True}, handle)
        plugin, gcode = self.make()
        setup(plugin, gcode, OVERRIDE=0, FIELDS=0)
        plugin.pressure_advance._watch_variables(100.)
        self.assertEqual(self.variables["lanetag_pa_override"], 0)
        self.assertFalse(plugin.pressure_advance.override)
        self.assertFalse(os.path.exists(self.path))

    def test_print_setup_refused_without_hooks(self):
        plugin, gcode = make("flsun", self.folder)
        with self.assertRaises(ValueError):
            setup(plugin, gcode, PRINT_SETUP=0)


class KilnTest(unittest.TestCase):
    def test_not_offered(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        plugin, _ = make("kiln", folder)
        self.assertFalse(plugin.pressure_advance.setup_available())

    def test_pa_calibrate_registered_and_refused(self):
        # The shared PA_CALIBRATE macro calls NFC_PA_CALIBRATE: it exists here too.
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        plugin, gcode = make("kiln", folder)
        self.assertIn("NFC_PA_CALIBRATE", gcode.commands)
        with self.assertRaises(ValueError) as err:
            gcode.commands["NFC_PA_CALIBRATE"](SetupGcmd(gcode))
        self.assertIn("Creator 5", str(err.exception))


if __name__ == "__main__":
    unittest.main()
