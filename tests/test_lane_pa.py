"""Pressure advance in the lane records LaneTag for Klipper writes (lane-status-spec
REFERENCE section 7): pressure_advance, pressure_advance_source and
pressure_advance_nozzle_mm, while pa_override is on."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lanetag import lane_data  # noqa: E402
from test_pa_endpoint import Request, c5_spoolman  # noqa: E402
from test_pressure_advance import FakeExtruder  # noqa: E402

PA = {"pressure_advance": 0.031, "pressure_advance_source": "spoolman", "pressure_advance_nozzle_mm": 0.4,
      "pressure_advance_nozzle_high_flow": False}
CLEARED = dict((k, None) for k in lane_data.PA_KEYS)
REMOVED = dict((k, lane_data.REMOVE) for k in lane_data.PA_KEYS)


class LaneValueTest(unittest.TestCase):
    def test_keys_set_nulled_and_removed(self):
        value = lane_data.lane_value({}, 1, dict({"spool_id": 7, "material": "PLA"}, **PA))
        self.assertEqual(value["pressure_advance"], 0.031)
        self.assertEqual(value["pressure_advance_nozzle_mm"], 0.4)
        self.assertIs(value["pressure_advance_nozzle_high_flow"], False)
        value = lane_data.lane_value(value, 1, dict({"spool_id": 7}, **CLEARED))
        self.assertEqual(dict((k, value[k]) for k in lane_data.PA_KEYS), CLEARED)    # null, not the slicer's
        value = lane_data.lane_value(value, 1, dict({"spool_id": 7}, **REMOVED))
        self.assertFalse(set(lane_data.PA_KEYS) & set(value))

    def test_keys_not_in_info_stay(self):
        value = lane_data.lane_value({"lane": "0", "spool_id": 7, "pressure_advance": 0.02}, 1, {"spool_id": 7})
        self.assertEqual(value["pressure_advance"], 0.02)

    def test_another_spool_drops_the_old_ones(self):
        value = lane_data.lane_value({"lane": "0", "spool_id": 7, "pressure_advance": 0.02}, 1, {"spool_id": 8})
        self.assertNotIn("pressure_advance", value)


class FakeLaneData(lane_data.LaneData):
    def __init__(self, entries):
        lane_data.LaneData.__init__(self, "http://x")
        self.data = entries
        self.posts = []

    def entries(self):
        return dict(self.data)

    def _request(self, method, query=None, body=None):
        self.posts.append(body)
        self.data[body["key"]] = body["value"]
        return {}


class WritePaTest(unittest.TestCase):
    def test_same_spool_gets_the_keys(self):
        db = FakeLaneData({"lane1": {"lane": "0", "spool_id": 7, "color": "#FF0000"}})
        self.assertEqual(db.write_pa(1, 7, PA), "lane1")
        self.assertEqual(db.data["lane1"], dict({"lane": "0", "spool_id": 7, "color": "#FF0000"}, **PA))
        self.assertIsNone(db.write_pa(1, 7, PA))            # unchanged: no write
        self.assertEqual(len(db.posts), 1)

    def test_other_spool_left_alone(self):
        db = FakeLaneData({"lane1": {"lane": "0", "spool_id": 8}})
        self.assertIsNone(db.write_pa(1, 7, PA))
        self.assertIsNone(db.write_pa(2, 7, PA))            # no entry
        self.assertEqual(db.posts, [])


class FakeWriter(object):
    def __init__(self):
        self.writes, self.pa_writes = [], []

    def write_later(self, slot, info, pa=None):
        self.writes.append((slot, info if pa is None else dict(info, **(pa() or {}))))

    def write_pa(self, slot, spool_id, fields):
        pass

    def write_pa_later(self, slot, spool_id, fields):
        self.pa_writes.append((slot, spool_id, fields))


def plugin_writing(owns=True):
    plugin, spoolman = c5_spoolman()
    plugin.lane_data = FakeWriter()
    plugin.lane_data_mode = "always"
    plugin.platform.pa_slot_head = lambda slot: slot - 1
    pa = plugin.pressure_advance
    pa.owns_pressure_advance = lambda: owns
    prefetched = []
    pa.prefetch = prefetched.append
    return plugin, pa, prefetched


class CoreTest(unittest.TestCase):
    def test_known_value_is_published(self):
        plugin, pa, prefetched = plugin_writing()
        pa._cache[7] = {"extra": {"pa_c5_04": "0.0312345"}, "title": "PLA"}
        plugin._write_lane_data(1, {"spool_id": 7, "material": "PLA"})
        self.assertEqual(plugin.lane_data.writes, [(1, {"spool_id": 7, "material": "PLA", "pressure_advance": 0.0312,
                                                        "pressure_advance_source": "spoolman",
                                                        "pressure_advance_nozzle_mm": 0.4,
                                                        "pressure_advance_nozzle_high_flow": False})])
        self.assertEqual(prefetched, [])

    def test_unknown_spool_is_looked_up_and_followed(self):
        plugin, pa, prefetched = plugin_writing()
        plugin._write_lane_data(2, {"spool_id": 9})
        self.assertEqual(plugin.lane_data.writes, [(2, dict({"spool_id": 9}, **CLEARED))])
        self.assertEqual(prefetched, [9])
        pa._cache[9] = {"extra": {"pa_c5_04": "0.02"}, "title": "PETG"}
        plugin.publish_lane_pa(9)
        self.assertEqual(plugin.lane_data.pa_writes, [(2, 9, {"pressure_advance": 0.02, "pressure_advance_source": "spoolman",
                                                              "pressure_advance_nozzle_mm": 0.4,
                                                              "pressure_advance_nozzle_high_flow": False})])
        plugin.publish_lane_pa(7)                            # another spool: nothing
        self.assertEqual(len(plugin.lane_data.pa_writes), 1)

    def test_later_write_takes_a_value_looked_up_since(self):
        plugin, pa, _ = plugin_writing()
        later = []
        plugin.lane_data.write_later = lambda slot, info, pa=None: later.append((info, pa))
        plugin._write_lane_data(1, {"spool_id": 9})
        self.assertIsNone(later[0][1]()["pressure_advance"])          # the write at once
        pa._cache[9] = {"extra": {"pa_c5_04": "0.02"}, "title": "PETG"}
        self.assertEqual(later[0][1]()["pressure_advance"], 0.02)     # the write 5 s later

    def test_heads_own_nozzle(self):
        plugin, pa, _ = plugin_writing()
        plugin.printer.objects["extruder1"] = FakeExtruder(0.6, "high_flow")
        pa._cache[7] = {"extra": {"pa_c5_04": "0.03", "pa_c5_06_hf": "0.018"}, "title": "PLA"}
        plugin._write_lane_data(2, {"spool_id": 7})
        info = plugin.lane_data.writes[0][1]
        self.assertEqual((info["pressure_advance"], info["pressure_advance_nozzle_mm"],
                          info["pressure_advance_nozzle_high_flow"]), (0.018, 0.6, True))

    def test_without_pa_override_nothing_is_added(self):
        plugin, pa, prefetched = plugin_writing(owns=False)
        pa._cache[7] = {"extra": {"pa_c5_04": "0.03"}, "title": "PLA"}
        plugin._write_lane_data(1, {"spool_id": 7})
        self.assertEqual(plugin.lane_data.writes, [(1, {"spool_id": 7})])
        plugin.publish_lane_pa(7)
        self.assertEqual(plugin.lane_data.pa_writes, [])
        plugin.publish_lane_pa()                             # NFC_PA_SETUP turned it off: cleared
        self.assertEqual(plugin.lane_data.pa_writes, [(1, 7, REMOVED)])

    def test_saved_value_reaches_the_lane(self):
        plugin, pa, _ = plugin_writing()
        plugin._write_lane_data(1, {"spool_id": 7})
        plugin._ep_pressure_advance(Request(head=0, k=0.027))
        self.assertEqual(plugin.lane_data.pa_writes[-1], (1, 7, {"pressure_advance": 0.027,
                                                                 "pressure_advance_source": "spoolman",
                                                                 "pressure_advance_nozzle_mm": 0.4,
                                                                 "pressure_advance_nozzle_high_flow": False}))

    def test_producer_writes_nothing(self):
        plugin, pa, _ = plugin_writing()
        plugin.lane_data_mode = "auto"
        plugin.lane_data_producer = lambda: "zmod_color"
        plugin._write_lane_data(1, {"spool_id": 7})
        self.assertEqual(plugin.lane_data.writes, [])
        self.assertEqual(plugin._lane_pa_slots, {})


if __name__ == "__main__":
    unittest.main()
