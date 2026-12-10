"""The "qidi" platform: the klipper platform driving the QIDI Box's
external spool (slot 16). The one-toolhead behavior is
test_klipper_platform's."""
import json
import os
import shutil
import tempfile
import unittest

import test_klipper_platform as base
from lanetag import klipper_plugin
from lanetag.platforms import qidi as platform


class FakeSaveVariables(object):
    def __init__(self, values):
        self.allVariables = dict(values)


class QidiPlatformTest(unittest.TestCase):
    def catalog(self):
        """A QIDI filament-0.4.json stand-in; its path for filament_db."""
        catalog = {
            "QIDI PLA": {"type": "PLA", "filament_id": "QFA00",
                         "filament_vendor": "QIDI", "filament_is_support": False},
            "QIDI PETG": {"type": "PETG", "filament_id": "QFD03",
                          "filament_vendor": "QIDI", "filament_is_support": False},
            "Generic PLA": {"type": "PLA", "filament_id": "QFA90",
                            "filament_vendor": "Generic", "filament_is_support": False},
            "Generic PETG": {"type": "PETG", "filament_id": "QFG90",
                             "filament_vendor": "Generic", "filament_is_support": False},
            "Generic PCTG-CF": {"type": "PCTG-CF", "filament_id": "QTG90",
                                "filament_vendor": "Generic", "filament_is_support": False},
        }
        path = os.path.join(tempfile.mkdtemp(prefix="ff_nfc_qidi_"), "filament-0.4.json")
        with open(path, "w") as handle:
            json.dump(catalog, handle)
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        return path

    def make_plugin(self, options=None, vo=False, save_values=None):
        gcode, webhooks = base.FakeGcode(), base.FakeWebhooks()
        objects = {"gcode": gcode, "webhooks": webhooks,
                   "filament_switch_sensor filament_switch_sensor": base.FakeSensor(),
                   "save_variables": FakeSaveVariables(save_values or {})}
        if vo:
            objects["vo_spoolman"] = object()
        printer = base.FakePrinter(objects)
        options = dict({"lane_data": False, "spoolman": False,
                        "filament_db": self.catalog()}, **(options or {}))
        plugin = klipper_plugin.load_config(base.FakeConfig(printer, options), "qidi")
        plugin.platform.ready()
        return plugin, gcode, webhooks

    def spool_scan(self, plugin, spool_id=20, vendor="Snapmaker", material="PLA",
                   extra=None):
        scan = plugin._process(base.text_tag("PLA:112233"))
        filament = {"material": material, "color_hex": "112233"}
        if vendor:
            filament["vendor"] = {"name": vendor}
        scan.spool = {"id": spool_id, "remaining_weight": 500, "extra": extra or {},
                      "tags": [], "filament": filament}
        return scan

    def slot_id_script(self, gcode):
        return [s for s in gcode.scripts if "SAVE_VARIABLE" in s]

    def test_sensor_default_is_qidis_sensor(self):
        plugin, _, _ = self.make_plugin()
        self.assertEqual(plugin.platform.sensor_name, "filament_switch_sensor")
        self.assertIsNotNone(plugin.platform.sensor)

    def test_scan_assigns_without_prompt(self):
        plugin, gcode, webhooks = self.make_plugin()
        written = []
        plugin._write_lane_data = lambda slot, info: written.append((slot, info))
        scan = plugin._process(base.text_tag("PETG:00FF00"))
        self.assertEqual(plugin._handle_scan(scan), "assigned")
        self.assertFalse(any("prompt_begin" in r for r in gcode.raw))
        self.assertEqual(self.slot_id_script(gcode), [
            'SAVE_VARIABLE VARIABLE=filament_slot16 VALUE=\'"QFG90"\'',
            'SAVE_VARIABLE VARIABLE=color_slot16 VALUE="[\'00FF00\']"'])
        self.assertEqual((written[0][0], written[0][1]["material"]), (1, "PETG"))
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": None})])
        self.assertIn("external spool", gcode.info[-1])

    def test_spool_extra_field_wins(self):
        plugin, gcode, _ = self.make_plugin()
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(
            self.spool_scan(plugin, extra={"qidi_filament_id": "QFB91"})), "assigned")
        self.assertEqual(self.slot_id_script(gcode), [
            'SAVE_VARIABLE VARIABLE=filament_slot16 VALUE=\'"QFB91"\'',
            'SAVE_VARIABLE VARIABLE=color_slot16 VALUE="[\'112233\']"'])

    def test_exact_vendor_and_material(self):
        plugin, gcode, _ = self.make_plugin()
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin, vendor="QIDI")),
                         "assigned")
        self.assertIn('VALUE=\'"QFA00"\'', self.slot_id_script(gcode)[0])

    def test_generic_fallback_for_a_foreign_vendor(self):
        plugin, gcode, _ = self.make_plugin()
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "assigned")
        self.assertIn('VALUE=\'"QFA90"\'', self.slot_id_script(gcode)[0])

    def test_decorated_materials_reach_the_generic_entry(self):
        for material, expected in (("PLA SILK", "QFA90"), ("PLA+", "QFA90"),
                                   ("PCTG-CF", "QTG90")):
            plugin, gcode, _ = self.make_plugin()
            plugin.bind_card_uid = False
            scan = self.spool_scan(plugin, material=material)
            self.assertEqual(plugin._handle_scan(scan), "assigned", material)
            self.assertIn('VALUE=\'"%s"\'' % expected, self.slot_id_script(gcode)[0],
                          material)

    def test_unknown_material_warns_and_keeps_slot_16(self):
        plugin, gcode, webhooks = self.make_plugin()
        plugin.bind_card_uid = False
        scan = self.spool_scan(plugin, material="ABS-X69")
        self.assertEqual(plugin._handle_scan(scan), "assigned")
        self.assertEqual(self.slot_id_script(gcode), [])
        self.assertTrue(any("no QIDI filament ID" in m for m in gcode.info))
        self.assertEqual(webhooks.calls,
                         [("spoolman_set_active_spool", {"spool_id": 20})])

    def test_missing_catalog_keeps_slot_16(self):
        plugin, gcode, _ = self.make_plugin(
            {"filament_db": "/nonexistent/filament-0.4.json"})
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "assigned")
        self.assertEqual(self.slot_id_script(gcode), [])

    def test_extra_field_needs_no_catalog(self):
        plugin, gcode, _ = self.make_plugin(
            {"filament_db": "/nonexistent/filament-0.4.json"})
        plugin.bind_card_uid = False
        scan = self.spool_scan(plugin, extra={"qidi_filament_id": "QFB91"})
        self.assertEqual(plugin._handle_scan(scan), "assigned")
        self.assertIn('SAVE_VARIABLE VARIABLE=filament_slot16 VALUE=\'"QFB91"\'',
                      self.slot_id_script(gcode))

    def test_vo_spoolman_takes_the_binding(self):
        plugin, gcode, webhooks = self.make_plugin(vo=True)
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "assigned")
        self.assertIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=20", gcode.scripts)
        self.assertEqual(webhooks.calls, [])

    def test_a_tag_without_a_spool_clears(self):
        plugin, gcode, webhooks = self.make_plugin(vo=True)
        self.assertEqual(plugin._handle_scan(plugin._process(base.text_tag("PLA:112233"))),
                         "assigned")
        self.assertIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=0", gcode.scripts)
        plugin, _, webhooks = self.make_plugin()
        self.assertEqual(plugin._handle_scan(plugin._process(base.text_tag("PLA:112233"))),
                         "assigned")
        self.assertEqual(webhooks.calls,
                         [("spoolman_set_active_spool", {"spool_id": None})])

    def test_slot_word_and_label(self):
        plugin, _, _ = self.make_plugin()
        slots = plugin._slots()
        self.assertEqual(plugin._slot_label(slots, 1), "The external spool")
        self.assertEqual(plugin.platform.slot_word(slots), "external spool")

    def test_status_lines_name_the_qidi_id(self):
        plugin, _, _ = self.make_plugin()
        plugin.bind_card_uid = False
        plugin._handle_scan(self.spool_scan(plugin, vendor="QIDI"))
        self.assertIn("External spool (slot 16): QIDI QFA00",
                      plugin.platform.status_lines())

    def test_nfc_clear_deregisters_through_vo(self):
        plugin, gcode, webhooks = self.make_plugin(vo=True)
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin)), "assigned")
        self.assertIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=20", gcode.scripts)
        self.assertTrue(plugin.assigned)
        gcode.commands["NFC_CLEAR"](base.FakeGcmd())
        self.assertIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=0", gcode.scripts)
        self.assertEqual(webhooks.calls,
                         [("spoolman_set_active_spool", {"spool_id": None})])
        self.assertFalse(plugin.assigned)

    def test_out_of_band_preset_edit_is_flagged(self):
        plugin, _, _ = self.make_plugin(vo=True,
                                        save_values={"filament_slot16": "'QFA90'"})
        plugin.bind_card_uid = False
        plugin._handle_scan(self.spool_scan(plugin))
        self.assertIsNone(plugin.platform.state_event(True))
        variables = plugin.printer.objects["save_variables"].allVariables
        variables["filament_slot16"] = "'QFG91'"      # edited outside LaneTag
        self.assertEqual(plugin.platform.state_event(True), "edited")
        self.assertIsNone(plugin.platform.state_event(False))   # unassigned: silent

    def test_lifecycle_check_clears_on_the_edit(self):
        plugin, gcode, webhooks = self.make_plugin(vo=True,
                                                   save_values={"filament_slot16": "'QFA90'"})
        plugin.bind_card_uid = False
        plugin._handle_scan(self.spool_scan(plugin))
        variables = plugin.printer.objects["save_variables"].allVariables
        variables["filament_slot16"] = "'QFG91'"
        plugin._lifecycle_check()
        self.assertIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=0", gcode.scripts)
        self.assertFalse(plugin.assigned)

    def test_no_id_scan_does_not_flag_a_saved_preset(self):
        # The scan wrote no slot 16 ID, so a stale saved ID is not LaneTag's
        # preset to judge.
        plugin, _, _ = self.make_plugin(vo=True,
                                        save_values={"filament_slot16": "'QFA90'"})
        plugin.bind_card_uid = False
        self.assertEqual(plugin._handle_scan(self.spool_scan(plugin,
                                                             material="ABS-X69")),
                         "assigned")
        self.assertIsNone(plugin.platform.filament_id)
        self.assertIsNone(plugin.platform.state_event(True))

    def test_lifecycle_check_ignores_a_stale_preset_without_an_id(self):
        plugin, gcode, _ = self.make_plugin(vo=True,
                                            save_values={"filament_slot16": "'QFA90'"})
        plugin.bind_card_uid = False
        plugin._handle_scan(self.spool_scan(plugin, material="ABS-X69"))
        self.assertTrue(plugin.assigned)
        plugin._lifecycle_check()
        self.assertTrue(plugin.assigned)
        self.assertNotIn("VO_SPOOLMAN_SLOT SLOT=16 SPOOL=0", gcode.scripts)


if __name__ == "__main__":
    unittest.main()
