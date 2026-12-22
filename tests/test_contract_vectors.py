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

from lanetag import lane_data as lane_data_module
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
    """spools: a vector's spoolman_before, {"<id>": {"filament": {"id", "extra"}}}."""

    def __init__(self, spools=None):
        self.bound = []
        self.spools = json.loads(json.dumps(spools or {}))

    def request(self, method, path, query=None, body=None):
        if method == "PATCH" and path.startswith("/v1/filament/"):
            filament_id = int(path.rsplit("/", 1)[1])
            for spool in self.spools.values():
                if spool["filament"]["id"] == filament_id:
                    spool["filament"]["extra"] = dict(body["extra"])
        if method == "GET" and path == "/v1/field/filament":
            return []
        return {}

    def find_spool_by_uid(self, uid):
        return None

    def find_spools_by_filament(self, *args, **kwargs):
        return []

    def bind_uid(self, spool, uid, fmt=None):
        self.bound.append((spool["id"], uid))

    def get_spool(self, spool_id):
        known = self.spools.get(str(spool_id))
        if known is not None:
            return {"id": spool_id, "extra": {}, "tags": [],
                    "filament": dict(json.loads(json.dumps(known["filament"])),
                                     material="PLA", color_hex="FFFFFF")}
        return {"id": spool_id, "extra": {}, "tags": [],
                "filament": {"material": "PLA", "color_hex": "FFFFFF"}}


class FakeLaneData(lane_data_module.LaneData):
    """The lane records, written at once (lane<slot> keys)."""

    def __init__(self):
        self.written = []
        self.records = {}

    def entries(self):
        return dict(self.records)

    def _request(self, method, query=None, body=None):
        self.records[body["key"]] = body["value"]
        return {}

    def write_later(self, slot, info, pa=None):
        self.written.append(slot)
        self.write(slot, info if pa is None else dict(info, **(pa() or {})))

    def write_pa_later(self, slot, spool_id, fields):
        self.write_pa(slot, spool_id, fields)


class FakeRegistry(object):
    def __init__(self, stored):
        self.stored = json.loads(json.dumps(stored))

    def update(self, spool_id, spool_patch=None, filament_patch=None):
        record = self.stored.get("spool_%s" % spool_id)
        if not isinstance(record, dict):
            raise IOError("no local spool %s" % spool_id)
        record.update(spool_patch or {})
        record["filament"] = dict(record.get("filament") or {}, **(filament_patch or {}))
        return record


class FakePaDb(object):
    def __init__(self):
        self.data = {"filaments": {}}

    def filaments(self):
        return json.loads(json.dumps(self.data["filaments"]))

    def set_value(self, preset, nozzle, value, source="measured"):
        self.data["filaments"].setdefault(preset, {})[nozzle] = {"value": value, "source": source}
        return self.filaments()

    def heads(self):
        return {}

    def set_heads(self, heads):
        pass


class ContractVectorTest(unittest.TestCase):
    def test_vectors_are_there(self):
        self.assertGreater(len(VECTORS), 1)

    def test_vectors(self):
        for path in VECTORS:
            with self.subTest(vector=os.path.basename(path)):
                with open(path) as handle:
                    self.replay(json.load(handle))

    def setup_pa(self, plugin, vector):
        """The pressure advance cases: the printer key and store, each head's nozzle,
        spool, preset and lanes, Spoolman's spools, the registry and the PA store."""
        pa = plugin.pressure_advance
        settings = vector["status"]["lanetag_klipper"].get("pressure_advance") or {}
        pa._key = settings.get("key") or pa._key
        pa.store_setting = settings.get("store") or pa.store_setting
        plugin.use_spoolman = pa.store_setting != "moonraker"
        heads = dict((int(h), v) for h, v in (vector.get("heads") or {}).items())
        platform = plugin.platform
        platform.pa_heads = lambda: sorted(heads)
        platform.pa_nozzle = lambda head: ((heads[head]["nozzle_mm"], heads[head]["high_flow"])
                                           if head in heads else None)

        def head_spool(head):
            ref = (heads.get(head) or {}).get("spool_ref")
            return int(ref["id"]) if ref and ref["tracker"] == "spoolman" else None
        platform.pa_head_spool = head_spool

        def slot_head(slot):
            for head, data in heads.items():
                if "lane%d" % slot in data.get("lanes", []):
                    return head
            return None
        platform.pa_slot_head = slot_head
        pa.head_presets = dict((h, d["preset"]) for h, d in heads.items() if d.get("preset"))
        plugin.spoolman = FakeSpoolman(vector.get("spoolman_before"))
        plugin.registry = FakeRegistry(vector.get("registry_before") or {})
        pa.db = FakePaDb()
        plugin._post = lambda fn, *args: fn(*args)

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
        if "heads" in vector:
            self.setup_pa(plugin, vector)
        if status.get("pending"):
            uid = bytes.fromhex(pending_uid(vector))
            scan = plugin._process(type2_tag(text_record("PLA:112233"), uid=uid))
            plugin._handle_scan(scan)
            self.assertIsNotNone(plugin.pending)
            ref = (vector.get("scan") or {}).get("spool_ref") or {"tracker": "spoolman", "id": "12"}
            scan.spool = {"id": int(ref["id"]), "extra": {}, "tags": [],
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
        if "spoolman_after" in vector:
            self.assert_stored(plugin.spoolman.spools, vector["spoolman_after"], "spoolman_after")
        if "registry_after" in vector:
            self.assert_stored(plugin.registry.stored, vector["registry_after"], "registry_after")
        if "pa_db_after" in vector:
            self.assert_stored(plugin.pressure_advance.db.data, vector["pa_db_after"], "pa_db_after")
        if "lane_data_after" in vector:
            self.assert_stored(lane_data.records, vector["lane_data_after"], "lane_data_after",
                               null_present=True)

    def assert_stored(self, actual, expected, where, null_present=False):
        """Every expected key holds its value; null means absent (null_present: null or
        absent, as lane records read both as unset)."""
        for key, value in expected.items():
            if value is None:
                if null_present:
                    self.assertIsNone(actual.get(key), "%s: %s" % (where, key))
                else:
                    self.assertNotIn(key, actual, "%s: %s" % (where, key))
                continue
            self.assertIn(key, actual, "%s: %s" % (where, key))
            if isinstance(value, dict) and isinstance(actual[key], dict):
                self.assert_stored(actual[key], value, "%s.%s" % (where, key), null_present)
            else:
                self.assertEqual(actual[key], value, "%s: %s" % (where, key))

    def assert_holds(self, actual, expected, where):
        """Every expected key is there with its value; other keys are allowed."""
        for key, value in expected.items():
            self.assertIn(key, actual, "%s: %s" % (where, key))
            got = actual[key]
            if key == "spool" and isinstance(value, dict) and not isinstance(got, dict):
                got = {"tracker": "spoolman", "id": str(got)}
            if isinstance(value, dict) and isinstance(got, dict):
                self.assert_holds(got, value, "%s.%s" % (where, key))
            else:
                self.assertEqual(got, value, "%s: %s" % (where, key))


if __name__ == "__main__":
    unittest.main()
