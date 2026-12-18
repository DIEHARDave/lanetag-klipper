"""Replays lane-status-spec's screen-contract test vectors (REFERENCE.md Part D §1.6)
against the module. contract_vectors/ is a copy of the spec repo's vectors/ folder:
copy it again when the spec adds or changes a vector."""

import glob
import json
import os
import unittest

from helpers import text_record, type2_tag
from test_plugin import CommandError, FakeGcmd, make_plugin
from test_remote import FakeWebRequest

from lanetag.lane_tags import CONTRACT_VERSION

HERE = os.path.dirname(os.path.abspath(__file__))
MAJOR = CONTRACT_VERSION.split(".")[0]
VECTORS = sorted(glob.glob(os.path.join(HERE, "contract_vectors", "lanetag", MAJOR + ".x", "*.json")))
PREFIX = "printer.lanetag_klipper."


def pending_uid(vector):
    """The pending tag's UID: the one a call names, else any."""
    for call in vector["calls"]:
        uid = call.get("params", {}).get("uid")
        if uid:
            return uid
    return "04112233445566"


class FakeSpoolman(object):
    def __init__(self):
        self.bound = []

    def find_spool_by_uid(self, uid):
        return None

    def find_spools_by_filament(self, *args, **kwargs):
        return []

    def bind_uid(self, spool, uid, fmt=None):
        self.bound.append((spool["id"], uid))

    def get_spool(self, spool_id):
        return {"id": spool_id, "extra": {}, "tags": [],
                "filament": {"material": "PLA", "color_hex": "FFFFFF"}}


class FakeLaneData(object):
    def __init__(self):
        self.written = []

    def write_later(self, slot, info):
        self.written.append(slot)


class ContractVectorTest(unittest.TestCase):
    def test_vectors_are_there(self):
        self.assertGreater(len(VECTORS), 1)

    def test_vectors(self):
        for path in VECTORS:
            with self.subTest(vector=os.path.basename(path)):
                with open(path) as handle:
                    self.replay(json.load(handle))

    def setup(self, status):
        """A module in the state the vector's status frame describes."""
        options = {"pa_override": True} if status.get("pa_override") else {}
        plugin, gcode, objects = make_plugin(options)
        if status.get("pa_override"):
            gcode.commands["SET_PRESSURE_ADVANCE"] = lambda gcmd: None
            plugin.pressure_advance.start_override()
        objects["webhooks"]._remote_methods["spoolman_set_active_spool"] = True
        plugin.spoolman = FakeSpoolman()
        plugin._in_background = lambda fn, *args: fn(*args)
        plugin._wait_background = lambda fn, *args: fn(*args)
        lane_data = FakeLaneData()
        plugin.lane_data = lane_data
        plugin.lane_data_mode = "auto"
        plugin.lane_data_producer = lambda: None
        if status.get("screen"):
            plugin._set_screen(status["screen"], 90)
        if status.get("state"):
            # The reader's state ("connected" for the write cases).
            plugin.reader_state = status["state"]
        return plugin, gcode, objects, lane_data

    def replay(self, vector):
        self.assertEqual(vector["contract"].split(".")[0], MAJOR)
        status = vector["status"]["lanetag_klipper"]
        plugin, gcode, objects, lane_data = self.setup(status)
        if status.get("pending"):
            uid = bytes.fromhex(pending_uid(vector))
            scan = plugin._process(type2_tag(text_record("PLA:112233"), uid=uid))
            plugin._handle_scan(scan)
            self.assertIsNotNone(plugin.pending)
            scan.spool = {"id": 12, "extra": {}, "tags": [],
                          "filament": {"material": "PLA", "color_hex": "112233"}}
        endpoints = objects["webhooks"].endpoints
        for call in vector["calls"]:
            if "advance" in call:
                # A clock step, not a request: no real wait.
                plugin.reactor.time += call["advance"]
                if "status" in call:
                    now = plugin.get_status(plugin.reactor.monotonic())
                    self.assert_holds(now, call["status"]["lanetag_klipper"],
                                      "advance %s" % call["advance"])
                continue
            self.assertTrue(call["method"].startswith(PREFIX), call["method"])
            name = "lanetag_klipper/" + call["method"][len(PREFIX):]
            request = FakeWebRequest(name, dict(call.get("params", {})))
            if call.get("error"):
                with self.assertRaises(CommandError, msg=call):
                    endpoints[name](request)
                continue
            endpoints[name](request)
            self.assert_holds(request.response, call["result"], call["method"])
        after = plugin.get_status(plugin.reactor.monotonic())
        self.assert_holds(after, vector["after"]["lanetag_klipper"], "after")
        self.assertEqual(bool(lane_data.written), vector["lane_data_written"], "lane_data_written")

    def assert_holds(self, actual, expected, where):
        """Every expected key is there with its value; other keys are allowed."""
        for key, value in expected.items():
            self.assertIn(key, actual, "%s: %s" % (where, key))
            got = actual[key]
            if key == "spool" and isinstance(value, dict):
                got = {"tracker": "spoolman", "id": str(got)}
            if isinstance(value, dict) and isinstance(got, dict):
                self.assert_holds(got, value, "%s.%s" % (where, key))
            else:
                self.assertEqual(got, value, "%s: %s" % (where, key))


if __name__ == "__main__":
    unittest.main()
