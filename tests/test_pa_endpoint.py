"""lanetag_klipper/pressure_advance: a K a screen found for a head (HelixScreen's PA
calibration or tuner) is kept where LaneTag for Klipper keeps measured values, so
pa_override uses it (lane-status-spec PR #18)."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_pa_store import FakeDb, c5_on_db  # noqa: E402
from test_pressure_advance import FakeExtruder, FakeSpoolman, attach_spoolman, make_c5, spool  # noqa: E402


class Request(object):
    def __init__(self, **params):
        self.params = params


class FakeRegistry(object):
    def __init__(self, fail=False):
        self.updates = []
        self.fail = fail

    def update(self, spool_id, spool_patch=None, filament_patch=None):
        if self.fail:
            raise IOError("no local spool %s" % spool_id)
        self.updates.append((spool_id, filament_patch))
        return {"id": spool_id}


def c5_spoolman(variables=None):
    plugin, gcode, _ = make_c5(options={"pa_override": True},
                               variables=dict({"afc_spool_lane1": 7}, **(variables or {})))
    spoolman = FakeSpoolman({7: spool(7, 70), 9: spool(9, 90)})
    attach_spoolman(plugin, spoolman)
    plugin._wait_background = lambda fn, *args: fn(*args)
    return plugin, spoolman


def patches(spoolman):
    return [(p, b) for m, p, b in spoolman.requests if m == "PATCH"]


class SpoolmanTest(unittest.TestCase):
    def test_heads_spool_gets_the_value(self):
        plugin, spoolman = c5_spoolman()
        plugin.pressure_advance._cache[7] = {"extra": {}, "title": "PLA"}    # looked up at load
        reply = plugin._ep_pressure_advance(Request(head=0, k=0.031, nozzle_mm=0.4, source="calibration"))
        self.assertEqual(patches(spoolman), [("/v1/filament/70", {"extra": {"pa_c5_04": "0.031"}})])
        self.assertEqual(reply, {"spool_ref": {"tracker": "spoolman", "id": "7"}})
        entry = plugin.pressure_advance.last
        self.assertEqual((entry["state"], entry["spool"], entry["field"], entry["source"]),
                         ("saved", 7, "pa_c5_04", "calibration"))
        # pa_override reads it from the cache straight away
        self.assertEqual(plugin.pressure_advance.head_value(0), 0.031)

    def test_spool_ref_must_still_be_the_heads(self):
        plugin, spoolman = c5_spoolman()
        reply = plugin._ep_pressure_advance(Request(head=0, k=0.025, spool_ref={"tracker": "spoolman", "id": "7"}))
        self.assertEqual(reply, {"spool_ref": {"tracker": "spoolman", "id": "7"}})
        for ref, why in (({"tracker": "spoolman", "id": "9"}, "spool 9 is no longer on T0 (spool 7 is)"),
                         ({"tracker": "local", "id": "3"}, "local spool 3 is no longer on T0 (Spoolman spool 7 is)")):
            with self.assertRaises(plugin.printer.command_error) as caught:
                plugin._ep_pressure_advance(Request(head=0, k=0.02, spool_ref=ref))
            self.assertIn(why, str(caught.exception))
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=1, k=0.02, spool_ref={"tracker": "spoolman", "id": 9}))
        self.assertIn("spool 9 is no longer on T1 (no spool is known there)", str(caught.exception))
        self.assertEqual(patches(spoolman), [("/v1/filament/70", {"extra": {"pa_c5_04": "0.025"}})])

    def test_integer_k_is_taken(self):
        plugin, spoolman = c5_spoolman()
        plugin._ep_pressure_advance(Request(head=0, k=1))
        self.assertEqual(patches(spoolman), [("/v1/filament/70", {"extra": {"pa_c5_04": "1.0"}})])

    def test_head_without_spool_refused(self):
        plugin, spoolman = c5_spoolman()
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=1, k=0.03))
        self.assertIn("no spool known for T1", str(caught.exception))
        self.assertEqual(patches(spoolman), [])

    def test_bad_requests_refused(self):
        plugin, spoolman = c5_spoolman()
        for params in ({"k": 0.03}, {"head": 0}, {"head": 9, "k": 0.03}, {"head": 0, "k": 2.5}, {"head": 0, "k": 0},
                       {"head": 0, "k": -0.1}, {"head": 0, "k": "0.03"}, {"head": 0, "k": 0.03, "high_flow": 1},
                       {"head": 0, "k": 0.03, "source": "guess"},
                       {"head": 0, "k": 0.03, "spool_ref": {"tracker": "other", "id": "1"}},
                       {"head": 0, "k": 0.03, "spool_ref": {"tracker": "local"}},
                       {"head": 0, "k": 0.03, "spool_ref": 7},
                       {"head": 0, "k": 0.03, "spool_ref": {"tracker": "spoolman", "id": "x"}}):
            with self.assertRaises(plugin.printer.command_error, msg=params):
                plugin._ep_pressure_advance(Request(**params))
        self.assertEqual(patches(spoolman), [])

    def test_spoolman_off_refused(self):
        plugin, spoolman = c5_spoolman()
        plugin.pressure_advance.store_setting = "spoolman"
        plugin.use_spoolman = False
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=0, k=0.03))
        self.assertIn("Spoolman is off", str(caught.exception))

    def test_spoolman_failure_reported(self):
        plugin, spoolman = c5_spoolman()
        plugin.spoolman.spools = {}

        def missing(spool_id):
            from lanetag.spoolman import SpoolmanError
            raise SpoolmanError("spool %s not found" % spool_id)
        plugin.spoolman.get_spool = missing
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=0, k=0.03))
        self.assertIn("not saved: spool 7 not found", str(caught.exception))
        self.assertEqual(plugin.pressure_advance.last["state"], "failed")


class NozzleTest(unittest.TestCase):
    def test_another_nozzle_refused(self):
        plugin, spoolman = c5_spoolman()
        plugin.printer.objects["extruder"] = FakeExtruder(0.4)
        for params, why in (({"nozzle_mm": 0.6}, "found on a 0.6 nozzle, T0 has 0.4"),
                            ({"high_flow": True}, "found on a 0.4 HF nozzle, T0 has 0.4"),
                            ({"nozzle_mm": 0.6, "high_flow": True}, "found on a 0.6 HF nozzle, T0 has 0.4")):
            with self.assertRaises(plugin.printer.command_error) as caught:
                plugin._ep_pressure_advance(Request(head=0, k=0.03, **params))
            self.assertIn(why, str(caught.exception))
        self.assertEqual(patches(spoolman), [])

    def test_high_flow_head(self):
        plugin, spoolman = c5_spoolman()
        plugin.printer.objects["extruder"] = FakeExtruder(0.6, "high_flow")
        plugin._ep_pressure_advance(Request(head=0, k=0.018, nozzle_mm=0.6, high_flow=True))
        self.assertEqual(patches(spoolman), [("/v1/filament/70", {"extra": {"pa_c5_06_hf": "0.018"}})])


class PrinterDbTest(unittest.TestCase):
    def test_value_goes_to_the_heads_preset(self):
        plugin, _, _, pa = c5_on_db()
        pa.head_presets = {0: "Sunlu PLA+ @C5"}
        plugin._ep_pressure_advance(Request(head=0, k=0.031, source="calibration"))
        reply = plugin._ep_pressure_advance(Request(head=0, k=0.032, source="tuned"))
        self.assertEqual(reply, {"spool_ref": None})
        self.assertEqual(pa.db.data["filaments"], {"Sunlu PLA+ @C5": {"04": {"value": 0.032, "source": "tuned"}}})
        self.assertEqual(pa.head_value(0), 0.032)

    def test_calibration_is_measured(self):
        plugin, _, _, pa = c5_on_db()
        pa.head_presets = {0: "Sunlu PLA+ @C5"}
        plugin._ep_pressure_advance(Request(head=0, k=0.031, source="calibration"))
        self.assertEqual(pa.db.data["filaments"]["Sunlu PLA+ @C5"]["04"]["source"], "measured")

    def test_head_without_preset_refused(self):
        plugin, _, _, pa = c5_on_db()
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=0, k=0.03))
        self.assertIn("no OrcaSlicer filament preset known for T0", str(caught.exception))


class LocalSpoolTest(unittest.TestCase):
    def test_local_spool_record_and_preset(self):
        plugin, _, _, pa = c5_on_db()
        plugin.registry = FakeRegistry()
        pa.head_presets = {0: "Sunlu PLA+ @C5"}
        reply = plugin._ep_pressure_advance(Request(head=0, k=0.031234, spool_ref={"tracker": "local", "id": "3"}))
        self.assertEqual(plugin.registry.updates, [("3", {"pressure_advance": 0.0312,
                                                          "pressure_advance_nozzle_mm": 0.4,
                                                          "pressure_advance_nozzle_high_flow": False})])
        self.assertEqual(pa.db.data["filaments"]["Sunlu PLA+ @C5"]["04"]["value"], 0.031234)
        self.assertEqual(reply, {"spool_ref": {"tracker": "local", "id": "3"}})
        self.assertIn("local spool 3", pa.last["message"])

    def test_local_spool_without_preset(self):
        plugin, _, _, pa = c5_on_db()
        plugin.registry = FakeRegistry()
        plugin._ep_pressure_advance(Request(head=0, k=0.03, spool_ref={"tracker": "local", "id": 3}))
        self.assertEqual(plugin.registry.updates, [("3", {"pressure_advance": 0.03,
                                                          "pressure_advance_nozzle_mm": 0.4,
                                                          "pressure_advance_nozzle_high_flow": False})])
        self.assertEqual(pa.db.data["filaments"], {})

    def test_unknown_local_spool_refused(self):
        plugin, _, _, pa = c5_on_db()
        plugin.registry = FakeRegistry(fail=True)
        with self.assertRaises(plugin.printer.command_error) as caught:
            plugin._ep_pressure_advance(Request(head=0, k=0.03, spool_ref={"tracker": "local", "id": "8"}))
        self.assertIn("local spool 8: no local spool 8", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
