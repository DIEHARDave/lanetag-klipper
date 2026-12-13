"""Pressure advance without Spoolman: values per OrcaSlicer filament preset and nozzle
in Moonraker's database (pa_store.py, namespace lanetag_pa)."""
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lanetag import print_options  # noqa: E402
from test_pa_setup import SetupGcmd, make, setup  # noqa: E402
from test_pressure_advance import Gcmd, make_c5  # noqa: E402

CONFIG_BLOCK = (b"G1 X1\n; CONFIG_BLOCK_START\n; filament_diameter = 1.75,1.75\n"
                b'; filament_settings_id = "Sunlu PLA+ @C5";"Generic PETG 0.4"\n'
                b"; CONFIG_BLOCK_END\n")


class FakeDb(object):
    def __init__(self, filaments=None):
        self.data = {"filaments": dict(filaments or {})}
        self.saved_heads = None

    def filaments(self):
        return json.loads(json.dumps(self.data["filaments"]))

    def set_value(self, preset, nozzle, value, source="measured"):
        self.data["filaments"].setdefault(preset, {})[nozzle] = {"value": value, "source": source}
        return self.filaments()

    def set_heads(self, heads):
        self.saved_heads = dict((str(h), p) for h, p in heads.items())

    def heads(self):
        return dict((int(h), p) for h, p in (self.saved_heads or {}).items())

    def wipe(self):
        keys = sorted(k for k, v in self.data.items() if v) + (["heads"] if self.saved_heads else [])
        self.data, self.saved_heads = {"filaments": {}}, None
        return keys


class Folder(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)

    def gcode(self, body=CONFIG_BLOCK, name="plate.gcode"):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as handle:
            handle.write(b"; HEADER\n" + b"G1 X0\n" * 1000 + body)
        return path


class PresetFileTest(Folder):
    def test_gcode_config_block(self):
        self.assertEqual(print_options.file_filament_presets(self.gcode()),
                         ["Sunlu PLA+ @C5", "Generic PETG 0.4"])

    def test_project_suffix_stripped(self):
        path = self.gcode(b'; filament_settings_id = "Bambu PLA Basic @BBL A1(articulatedbasketball.3mf)";'
                          b'"Soleyin Ultra PLA";"My (old) PLA (Copy.3MF)"\n')
        self.assertEqual(print_options.file_filament_presets(path),
                         ["Bambu PLA Basic @BBL A1", "Soleyin Ultra PLA", "My (old) PLA"])

    def test_unquoted_and_missing(self):
        path = self.gcode(b"; filament_settings_id = A;B\n")
        self.assertEqual(print_options.file_filament_presets(path), ["A", "B"])
        self.assertEqual(print_options.file_filament_presets(self.gcode(b"G1\n", "x.gcode")), [])
        self.assertEqual(print_options.file_filament_presets(os.path.join(self.folder, "none")), [])

    def test_3mf_project_settings(self):
        path = os.path.join(self.folder, "p.3mf")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Metadata/project_settings.config",
                             json.dumps({"filament_settings_id": ["One", "Two.5"]}))
        self.assertEqual(print_options.file_filament_presets(path), ["One", "Two.5"])


def c5_on_db(variables=None, filaments=None):
    plugin, gcode, stock = make_c5(options={"spoolman": False, "pa_override": True},
                                   variables=variables)
    pa = plugin.pressure_advance
    pa.db = FakeDb(filaments)
    plugin._in_background = lambda fn, *args: fn(*args)
    plugin._post = lambda fn, *args: fn(*args)
    plugin._wait_background = lambda fn, *args: fn(*args)
    return plugin, gcode, stock, pa


class StoreChoiceTest(unittest.TestCase):
    def test_auto(self):
        plugin, _, _, pa = c5_on_db()
        self.assertEqual(pa.store, "moonraker")         # Spoolman off
        plugin.use_spoolman = True
        self.assertEqual(pa.store, "spoolman")          # Moonraker not connected yet
        plugin.webhooks._remote_methods = {"other": None}
        self.assertEqual(pa.store, "moonraker")         # Moonraker has no [spoolman]
        plugin.webhooks._remote_methods["spoolman_set_active_spool"] = None
        self.assertEqual(pa.store, "spoolman")

    def test_fixed_setting(self):
        plugin, _, _, pa = c5_on_db()
        pa.store_setting = "spoolman"
        self.assertEqual(pa.store, "spoolman")


class SetPrintTest(Folder):
    def test_c5_identity_is_not_guessed(self):
        _, _, _, pa = c5_on_db()
        self.assertEqual(pa.set_print(self.gcode(), guess=False), {})
        self.assertEqual(pa.set_print(self.gcode(), tool_heads={0: 2, 1: 0}),
                         {2: "Sunlu PLA+ @C5", 0: "Generic PETG 0.4"})
        self.assertEqual(pa.db.saved_heads, {"2": "Sunlu PLA+ @C5", "0": "Generic PETG 0.4"})

    def test_one_preset_names_every_head(self):
        _, _, _, pa = c5_on_db()
        path = self.gcode(b'; filament_settings_id = "PLA";"PLA";""\n')
        self.assertEqual(pa.set_print(path, guess=False), {0: "PLA", 1: "PLA", 2: "PLA", 3: "PLA"})

    def test_two_presets_on_one_head_name_none(self):
        _, _, _, pa = c5_on_db()
        self.assertEqual(pa.set_print(self.gcode(), tool_heads={0: 1, 1: 1}), {})

    def test_guess_tool_is_head(self):
        _, _, _, pa = c5_on_db()
        self.assertEqual(pa.set_print(self.gcode()), {0: "Sunlu PLA+ @C5", 1: "Generic PETG 0.4"})


class DbCommandTest(Folder):
    def test_list_and_wipe(self):
        _, gcode, _, pa = c5_on_db(filaments={"Sunlu PLA+ @C5": {"04": {"value": 0.031, "source": "measured"},
                                                                 "06_hf": {"value": 0.02}}})
        pa.set_print(self.gcode(), tool_heads={0: 0})
        pa.refresh_heads([0])
        self.assertEqual(pa.head_value(0), 0.031)
        pa.cmd_NFC_PA_DB(SetupGcmd(gcode))
        self.assertIn('"Sunlu PLA+ @C5": 0.4 0.031 (measured), 0.6 HF 0.02', gcode.info[-1])
        pa.cmd_NFC_PA_DB(SetupGcmd(gcode, WIPE=1))
        self.assertIn("wiped (filaments, heads)", gcode.info[-1])
        self.assertEqual(pa.db.data["filaments"], {})
        self.assertEqual(pa.head_presets, {})
        self.assertIsNone(pa.head_value(0))
        pa.cmd_NFC_PA_DB(SetupGcmd(gcode))
        self.assertIn("no pressure advance values", gcode.info[-1])

    def test_settings_needs_wipe(self):
        _, gcode, _, pa = c5_on_db()
        with self.assertRaises(Exception):
            pa.cmd_NFC_PA_DB(SetupGcmd(gcode, SETTINGS=1))


class C5DbTest(Folder):
    def test_auto_pa_result_saved_per_preset_and_nozzle(self):
        _, gcode, stock, pa = c5_on_db()
        pa.set_print(self.gcode(), tool_heads={0: 0, 1: 2})
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=1, T0=0.035, T1=99, T2=0.04, T3=99))
        self.assertEqual(len(stock), 1)
        filaments = pa.db.data["filaments"]
        self.assertEqual(filaments["Sunlu PLA+ @C5"]["04"]["value"], 0.035)
        self.assertEqual(filaments["Generic PETG 0.4"]["04"]["value"], 0.04)
        self.assertEqual(pa.last["state"], "saved")
        # also kept in save_variables, as before
        self.assertTrue(any("pa_t0 VALUE=0.035" in s for s in gcode.scripts))

    def test_head_without_preset_is_skipped(self):
        _, gcode, _, pa = c5_on_db()
        gcode.commands["SET_PA_ADVANCE"](Gcmd(gcode, ENABLE=1, T0=0.03))
        self.assertEqual(pa.db.data["filaments"], {})
        self.assertEqual(pa.last["state"], "skipped")

    def test_override_uses_the_presets_value(self):
        _, _, _, pa = c5_on_db(filaments={"Sunlu PLA+ @C5": {"04": {"value": 0.031}}})
        pa.set_print(self.gcode(), tool_heads={0: 0})
        pa.refresh_heads([0])
        value, source = pa.choose(0, 0.05)
        self.assertEqual(value, 0.031)
        self.assertEqual(source, 'printer DB 0.4 (preset "Sunlu PLA+ @C5")')
        self.assertEqual(pa.head_value(0), 0.031)
        self.assertEqual(pa.choose(1, 0.05), (0.05, "slicer value (no OrcaSlicer filament preset known for T1)"))

    def test_value_removed_from_db_is_dropped(self):
        _, _, _, pa = c5_on_db(filaments={"Sunlu PLA+ @C5": {"04": {"value": 0.031}}})
        pa.set_print(self.gcode(), tool_heads={0: 0})
        pa.refresh_heads([0])
        pa.db.data["filaments"] = {}
        pa.refresh_heads([0])
        self.assertIsNone(pa.head_value(0))

    def test_other_nozzle_value_is_not_used(self):
        _, _, _, pa = c5_on_db(filaments={"Sunlu PLA+ @C5": {"06_hf": {"value": 0.02}}})
        pa.set_print(self.gcode(), tool_heads={0: 0})
        pa.refresh_heads([0])
        value, source = pa.choose(0, 0.05)
        self.assertEqual(value, 0.05)
        self.assertEqual(source, 'slicer value (preset "Sunlu PLA+ @C5" has no nozzle 0.4 value)')

    def test_missing_plan(self):
        _, _, _, pa = c5_on_db(filaments={"Sunlu PLA+ @C5": {"04": {"value": 0.031}}})
        pa.set_print(self.gcode(), tool_heads={0: 0, 1: 1})
        pa.refresh_heads([0, 1, 2])
        measure, skip = pa.calibration_plan([0, 1, 2], "missing")
        self.assertEqual(sorted(skip), [0])
        self.assertEqual(sorted(measure), [1, 2])

    def test_status(self):
        _, _, _, pa = c5_on_db()
        pa.set_print(self.gcode(), tool_heads={0: 0})
        status = pa.get_status()
        self.assertEqual(status["store"], "moonraker")
        self.assertEqual(status["namespace"], "lanetag_pa")
        self.assertEqual(status["presets"], {"0": "Sunlu PLA+ @C5"})
        self.assertEqual(status["nozzle_keys"]["0"], "04")


class HeadsAtStartTest(unittest.TestCase):
    def test_last_print_presets_come_back(self):
        _, _, _, pa = c5_on_db(filaments={"PLA": {"04": {"value": 0.03}}})
        pa.db.saved_heads = {"1": "PLA"}
        pa.activate()
        self.assertEqual(pa.head_presets, {1: "PLA"})
        self.assertEqual(pa.head_value(1), 0.03)


class SetupStoreTest(Folder):
    def test_store_saved_and_refused_when_bad(self):
        plugin, gcode = make("flsun", self.folder, {"pa_override": True})
        info = setup(plugin, gcode, STORE="moonraker")
        self.assertEqual(plugin.pressure_advance.store, "moonraker")
        self.assertIn("values in the printer DB", info[-1])
        with open(os.path.join(self.folder, "lanetag_pa_settings.json")) as handle:
            self.assertEqual(json.load(handle)["pa_store"], "moonraker")
        with self.assertRaises(ValueError):
            plugin.pressure_advance.cmd_NFC_PA_SETUP(SetupGcmd(gcode, STORE="nas"))
        setup(plugin, gcode, STORE="auto")
        self.assertEqual(plugin.pressure_advance.store, "spoolman")


if __name__ == "__main__":
    unittest.main()
