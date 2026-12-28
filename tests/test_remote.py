"""Network readers: request parsing, the Moonraker-published endpoints,
lane_data merging."""

import base64
import json
import time
import unittest

from helpers import mime_record, text_record, type2_tag
from test_plugin import CommandError, FakeGcmd, make_plugin

from lanetag import lane_data
from lanetag.spoolman import orca_filament_id
from lanetag.remote import RemoteError, tag_from_json


def scan_request(tag, **extra):
    body = {
        "reader": "ESP32 PN532",
        "uid": tag.uid_hex,
        "kind": tag.kind,
        "sak": tag.sak,
        "atqa": tag.atqa.hex(),
        "memory": base64.b64encode(tag.memory).decode(),
    }
    body.update(extra)
    return body


class FakeWebRequest(object):
    """Klipper's WebRequest as the endpoint handlers use it."""

    def __init__(self, method, params):
        self.method = method
        self.params = params
        self.response = None

    def get_method(self):
        return self.method

    def get_int(self, item, default=None):
        value = self.params.get(item, default)
        if not isinstance(value, int):
            raise CommandError("Invalid Argument Type [%s]" % item)
        return value

    def get_float(self, item, default=None):
        value = self.params.get(item, default)
        if not isinstance(value, (int, float)):
            raise CommandError("Invalid Argument Type [%s]" % item)
        return float(value)

    def get_str(self, item, default=None):
        value = self.params.get(item, default)
        if not isinstance(value, str):
            raise CommandError("Invalid Argument Type [%s]" % item)
        return value

    def send(self, data):
        self.response = data


class TagFromJsonTest(unittest.TestCase):
    def test_type2_round_trip(self):
        tag = type2_tag(text_record("PLA:FF0000"))
        parsed = tag_from_json(scan_request(tag))
        self.assertEqual(parsed.uid, tag.uid)
        self.assertEqual(parsed.memory, tag.memory)
        self.assertEqual(parsed.kind, "type2")
        self.assertEqual(parsed.reader, "ESP32 PN532")
        self.assertFalse(parsed.incomplete)

    def test_mifare_sector_keys(self):
        body = {"uid": "A1B2C3D4", "kind": "mifare_classic", "sak": 8,
                "memory": base64.b64encode(bytes(1024)).decode(),
                "sector_keys": {"1": "Bambu", "2": "default"}}
        tag = tag_from_json(body)
        self.assertEqual(tag.sector_keys, {1: "Bambu", 2: "default"})
        self.assertEqual(tag.sectors_read, {1, 2})

    def test_rejects_bad_requests(self):
        good = {"uid": "04112233445566", "kind": "type2", "memory": ""}
        for change in ({"kind": "floppy"}, {"uid": "zz"}, {"uid": "0102"},
                       {"memory": "not base64!"}, {"sak": 300},
                       {"kind": "mifare_classic", "memory": base64.b64encode(b"x" * 15).decode()},
                       {"kind": "mifare_classic", "sector_keys": {"50": "x"}}):
            with self.assertRaises(RemoteError, msg=change):
                tag_from_json(dict(good, **change))
        with self.assertRaises(RemoteError):
            tag_from_json([1, 2])


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.plugin, self.gcode, objects = make_plugin()
        self.objects = objects
        self.endpoints = objects["webhooks"].endpoints

    def call(self, name, **params):
        request = FakeWebRequest("lanetag_klipper/" + name, params)
        self.endpoints["lanetag_klipper/" + name](request)
        return request.response

    def scan(self, tag, **extra):
        reply = self.call("scan", **scan_request(tag, **extra))
        if not reply["accepted"]:
            return reply
        deadline = time.time() + 5
        while (self.plugin.remote_result or {}).get("id") != reply["id"]:
            self.assertLess(time.time(), deadline, "the scan never finished")
            time.sleep(0.01)
        return self.plugin.remote_result

    def test_endpoints_are_registered(self):
        # The old prefix stays for LaneTag Station firmware from before the rename.
        names = ["assign", "cancel", "consumed", "create_spool", "info", "ports", "pressure_advance", "prompt", "rescan",
                 "scale", "scan", "screen", "write", "write_cancel"]
        self.assertEqual(sorted(self.endpoints),
                         ["ff_nfc/" + n for n in names] + ["lanetag_klipper/" + n for n in names])
        self.assertIs(self.endpoints["ff_nfc/scan"].__code__,
                      self.endpoints["lanetag_klipper/scan"].__code__)

    def test_screen_lease_without_gcode(self):
        reply = self.call("screen", client="helixscreen", lease=300)
        self.assertEqual(reply, {"screen": "helixscreen"})
        self.assertEqual(self.plugin.get_status(0)["screen"], "helixscreen")
        result = self.scan(type2_tag(text_record("PLA:112233")))
        self.assertEqual(result["outcome"], "prompt")
        self.assertFalse([r for r in self.gcode.raw if "prompt_" in r])
        self.assertEqual(self.call("screen", client="helixscreen", lease=0), {"screen": ""})
        with self.assertRaises(CommandError):
            self.call("screen", client="helixscreen", lease=5000)

    def test_scan_prompts_like_a_local_reader(self):
        result = self.scan(type2_tag(text_record("PETG:00FF00")))
        self.assertEqual(result["outcome"], "prompt")
        self.assertEqual(result["scan"]["material"], "PETG")
        self.assertEqual(self.plugin.get_status(0)["remote"], result)
        self.assertTrue(self.gcode.raw[0].startswith("// action:prompt_begin NFC: PETG"))
        reply = self.call("assign", slot=3)
        self.assertIn("Slot 3", reply["message"])
        self.assertEqual(self.gcode.scripts, ["CHANGE_ZCOLOR SLOT=3 HEX=00FF00 TYPE=PETG SILENT=1"])
        self.assertIn("// action:prompt_end", self.gcode.raw)
        with self.assertRaises(CommandError):
            self.call("assign", slot=3)

    def test_reader_fixed_to_a_slot_skips_the_prompt(self):
        result = self.scan(type2_tag(text_record("PETG:00FF00")), slot=2)
        self.assertEqual(result["outcome"], "assigned")
        self.assertEqual(result["slot"], 2)
        self.assertIn("Slot 2 is now PETG", result["message"])
        self.assertEqual(self.gcode.scripts, ["CHANGE_ZCOLOR SLOT=2 HEX=00FF00 TYPE=PETG SILENT=1"])
        self.assertFalse([r for r in self.gcode.raw if "prompt_begin" in r])
        self.assertIsNone(self.plugin.pending)
        # Zmod's color popup after inserting into that slot is skipped.
        self.assertIn(2, self.plugin.platform._assigned)

    def test_fixed_slot_errors(self):
        tag = type2_tag(text_record("PLA:FF0000"))
        self.assertEqual(self.scan(tag, slot=9)["outcome"], "no_slot")
        self.assertEqual(self.gcode.scripts, [])
        with self.assertRaises(CommandError):
            self.call("scan", **scan_request(tag, slot="two"))
        # slot 0 means "ask", as when the field is missing.
        self.assertEqual(self.scan(tag, slot=0)["outcome"], "prompt")

    def test_openspool_json_is_decoded_on_the_printer(self):
        payload = json.dumps({"protocol": "openspool", "version": "1.0", "type": "PLA",
                              "color_hex": "FFAA00", "brand": "Sunlu",
                              "min_temp": 200, "max_temp": 220}).encode()
        result = self.scan(type2_tag(mime_record("application/json", payload)))
        self.assertEqual(result["scan"]["format"], "OpenSpool")
        self.assertEqual(result["scan"]["filament"]["brand"], "Sunlu")

    def test_incomplete_disabled_and_bad_requests(self):
        tag = type2_tag(text_record("PLA:FF0000"))
        self.assertEqual(self.scan(tag, incomplete=True)["outcome"], "incomplete")
        self.gcode.commands["NFC_DISABLE"](FakeGcmd(self.gcode))
        self.assertEqual(self.scan(tag)["outcome"], "disabled")
        # Errors must reach Klipper as command errors; anything else shuts it down.
        with self.assertRaises(CommandError):
            self.call("scan", kind="type2", uid="xx")
        with self.assertRaises(CommandError):
            self.call("assign", slot="two")

    def test_info_and_cancel(self):
        info = self.call("info")
        self.assertEqual(info["plugin"], "lanetag_klipper")
        self.assertEqual([s["label"] for s in info["slots"]], ["Slot 1", "Slot 2", "Slot 3", "Slot 4"])
        self.scan(type2_tag(text_record("ABS:112233")))
        self.assertIsNotNone(self.call("info")["pending"])
        self.call("cancel")
        self.assertIsNone(self.plugin.pending)

    # A printer screen's endpoints (contract 1.0) ------------------------------

    def spoolman(self, bound=None):
        """A fake Spoolman; bound collects (spool id, uid) bindings."""
        bound = [] if bound is None else bound
        self.objects["webhooks"]._remote_methods["spoolman_set_active_spool"] = True

        class FakeSpoolman(object):
            def find_spool_by_uid(self, uid):
                return None

            def find_spools_by_filament(self, *args, **kwargs):
                return []

            def bind_uid(self, spool, uid, fmt=None):
                bound.append((spool["id"], uid))

            def get_spool(self, spool_id):
                return {"id": spool_id, "extra": {}, "tags": [],
                        "filament": {"material": "PLA", "color_hex": "FFFFFF"}}

            def create_spool(self, filament, uid, fmt, default_weight=None):
                return {"id": 77, "extra": {}, "tags": [],
                        "filament": {"material": filament.material}}

        self.plugin.spoolman = FakeSpoolman()
        self.plugin._in_background = lambda fn, *args: fn(*args)
        self.plugin._wait_background = lambda fn, *args: fn(*args)
        return bound

    def pending_spool(self, spool_id=12):
        result = self.scan(type2_tag(text_record("PLA:112233")))
        self.assertEqual(result["outcome"], "prompt")
        scan = self.plugin.pending
        scan.spool = {"id": spool_id, "extra": {}, "tags": [],
                      "filament": {"material": "PLA", "color_hex": "112233"}}
        return scan

    def test_contract_and_lane_names(self):
        info = self.call("info")
        self.assertEqual(info["contract"], "1.0")
        self.assertEqual([s["lane"] for s in info["slots"]], ["lane1", "lane2", "lane3", "lane4"])
        self.assertEqual(self.plugin.get_status(0)["contract"], "1.0")
        self.assertFalse(self.plugin.get_status(0)["pa_override"])

    def test_consumed_binds_the_uid_and_leaves_the_lane(self):
        bound = self.spoolman()
        scan = self.pending_spool()
        self.gcode.raw[:] = []
        reply = self.call("consumed", uid=scan.uid.lower(), lane="Gate 3")
        self.assertEqual(reply, {"uid": scan.uid, "spool": 12, "bind": True})
        self.assertEqual(bound, [(12, scan.uid)])
        self.assertIsNone(self.plugin.pending)
        self.assertEqual(self.gcode.scripts, [])        # no slot was touched
        self.assertEqual(self.gcode.info, [])           # nothing in the console
        with self.assertRaises(CommandError):
            self.call("consumed")                       # nothing waits any more

    def test_consumed_to_another_spool(self):
        bound = self.spoolman()
        scan = self.pending_spool()
        reply = self.call("consumed", spool=30)
        self.assertEqual((reply["spool"], bound), (30, [(30, scan.uid)]))

    def test_consumed_takes_a_spool_ref(self):
        bound = self.spoolman()
        scan = self.pending_spool()
        reply = self.call("consumed", spool={"tracker": "spoolman", "id": "31"})
        self.assertEqual((reply["spool"], bound), (31, [(31, scan.uid)]))
        self.pending_spool()
        with self.assertRaises(CommandError):
            self.call("consumed", spool={"tracker": "local", "id": "4"})
        self.assertIsNotNone(self.plugin.pending)

    def test_leases_per_client_and_native_wins(self):
        self.assertEqual(self.call("screen", client="helixscreen-native", lease=300),
                         {"screen": "helixscreen-native"})
        # An old plugin without the native check keeps a lease of its own, but the
        # status names the native one, so the plugin draws no picker...
        self.assertEqual(self.call("screen", client="helixscreen", lease=300),
                         {"screen": "helixscreen-native"})
        # ...and ending its lease does not end the native one.
        self.assertEqual(self.call("screen", client="helixscreen", lease=0),
                         {"screen": "helixscreen-native"})
        self.call("screen", client="helixscreen", lease=300)
        # When the native lease ends, the plugin's still-live lease takes over at once.
        self.assertEqual(self.call("screen", client="helixscreen-native", lease=0),
                         {"screen": "helixscreen"})
        # Other clients: the last claim is named.
        self.call("screen", client="otherscreen", lease=300)
        self.assertEqual(self.plugin.get_status(self.plugin.reactor.monotonic())["screen"],
                         "otherscreen")
        # A lease that ran out is gone.
        later = self.plugin.reactor.monotonic() + 400
        self.assertEqual(self.plugin.get_status(later)["screen"], "")

    def test_consumed_refuses_a_stale_uid(self):
        self.spoolman()
        self.pending_spool()
        with self.assertRaises(CommandError):
            self.call("consumed", uid="04AABBCCDDEEFF")
        self.assertIsNotNone(self.plugin.pending)
        with self.assertRaises(CommandError):
            self.call("consumed", spool="12")

    def test_consumed_without_spoolman_binds_nothing(self):
        self.scan(type2_tag(text_record("PLA:112233")))
        reply = self.call("consumed")
        self.assertEqual((reply["spool"], reply["bind"]), (None, False))
        self.assertIsNone(self.plugin.pending)

    def test_rescan_and_prompt(self):
        self.assertIn("reading the tag", self.call("rescan")["message"])
        self.assertTrue(self.plugin._rescan.is_set())
        with self.assertRaises(CommandError):
            self.call("prompt")                         # nothing scanned yet
        self.scan(type2_tag(text_record("ABS:112233")))
        self.call("cancel")
        self.assertEqual(self.call("prompt")["pending"]["material"], "ABS")
        self.assertIsNotNone(self.plugin.pending)
        with self.assertRaises(CommandError):
            self.call("rescan", slot=0)

    def test_create_spool(self):
        self.spoolman()
        self.scan(type2_tag(text_record("PETG:00FF00")))
        reply = self.call("create_spool")
        self.assertEqual(reply["spool"], 77)
        self.assertEqual(self.plugin.pending.spool["id"], 77)
        self.assertEqual(self.gcode.info, [])
        with self.assertRaises(CommandError):
            self.call("create_spool")                   # it is a spool now

    def test_write_and_cancel(self):
        with self.assertRaises(CommandError):
            self.call("write", material="PLA")          # no reader
        self.plugin.reader_state = "connected"
        reply = self.call("write", material="PETG", color="00FF00", nozzle_temp=230,
                          timeout=30, format="openspool")
        self.assertEqual(reply["write"]["state"], "waiting")
        self.assertEqual((reply["write"]["format"], reply["write"]["timeout"]), ("openspool", 30.))
        self.assertEqual(self.plugin._write_job["data"].nozzle_temp, 230)
        self.assertEqual(self.call("write_cancel"), {"cancelled": True})
        self.assertEqual(self.plugin.get_status(0)["write"]["state"], "failed")
        self.assertEqual(self.call("write_cancel"), {"cancelled": False})
        for bad in ({"material": "PLA", "nozzle_temp": "230"}, {"material": "PLA", "timeout": 1},
                    {"material": "PLA", "format": "nfc"}, {}, {"material": 5},
                    {"material": "PLA", "color": "ZZZ"}):
            with self.assertRaises(CommandError, msg=bad):
                self.call("write", **bad)
        self.assertEqual(self.gcode.info, [])

    def test_native_screen_writes_lane_data(self):
        written = []

        class FakeLaneData(object):
            def write_later(self, slot, info):
                written.append(slot)

        self.plugin.lane_data = FakeLaneData()
        self.plugin.lane_data_mode = "auto"
        self.plugin.lane_data_producer = lambda: None
        self.plugin._write_lane_data(1, {})
        # The lanetag-helixscreen plugin's lease leaves lane_data to LaneTag for Klipper...
        self.call("screen", client="helixscreen", lease=300)
        self.plugin._write_lane_data(2, {})
        # ...HelixScreen's own LaneTag support writes it itself.
        self.call("screen", client="helixscreen-native", lease=300)
        self.plugin._write_lane_data(3, {})
        self.assertEqual(written, [1, 2])
        self.gcode.commands["NFC_STATUS"](FakeGcmd(self.gcode))
        self.assertIn("lane_data: written by HelixScreen", self.gcode.info[-1])
        self.call("screen", client="helixscreen-native", lease=0)
        self.plugin._write_lane_data(4, {})
        self.assertEqual(written, [1, 2, 4])


class OrcaFilamentIdTest(unittest.TestCase):
    def spool(self, value):
        return {"id": 1, "filament": {"extra": {"orca_filament_id": value}}}

    def test_json_encoded_string(self):
        self.assertEqual(orca_filament_id(self.spool('"OGFL99"')), "OGFL99")
        self.assertEqual(orca_filament_id(self.spool("OFabc123")), "OFabc123")

    def test_unusable_values(self):
        for value in ('""', '"12"', "12", '"GFA00"', '"gfl99"', None):
            self.assertIsNone(orca_filament_id(self.spool(value)), value)
        self.assertIsNone(orca_filament_id({"id": 1, "filament": {}}))
        self.assertIsNone(orca_filament_id(None))


class LaneDataTest(unittest.TestCase):
    def test_entry_key_follows_lane_field(self):
        entries = {"T0": {"lane": "0"}, "T1": {"lane": "1"}}
        self.assertEqual(lane_data.entry_key(entries, 2), "T1")
        self.assertEqual(lane_data.entry_key(entries, 4), "lane4")
        self.assertEqual(lane_data.entry_key({}, 1), "lane1")

    def test_value_keeps_other_writers_keys(self):
        existing = {"lane": "1", "color": "#FFFFFF", "zmod_afclite": True,
                    "spool_id": 9, "nozzle_temp": 250}
        value = lane_data.lane_value(existing, 2, {
            "material": "PLA", "color": "ff0000", "vendor": "Bambu Lab", "name": "Bambu PLA",
            "nozzle_temp": 220, "uid": "04AA"})
        self.assertTrue(value["zmod_afclite"])
        self.assertEqual(value["color"], "#FF0000")
        self.assertEqual(value["nozzle_temp"], 220)
        self.assertNotIn("spool_id", value)          # the old spool's
        self.assertEqual(value["vendor_name"], "Bambu Lab")
        self.assertEqual(existing["spool_id"], 9)    # input untouched

    def test_new_spool_drops_old_spool_details(self):
        existing = {"lane": "1", "color": "#48358C", "spool_name": "Gold", "name": "Gold",
                    "color_name": "Medium Soft Green", "helix_material": "PLA",
                    "helix_spoolman_filament_id": 39, "spoolman_vendor_id": 2,
                    "zmod_afclite": True, "ff_nfc_uid": "80FDF63E"}
        value = lane_data.lane_value(existing, 2, {
            "material": "PLA", "color": "6600CC", "spool_id": 19, "uid": "9065F63E",
            "name": "Snapmaker PLA Matte Violet Purple", "vendor": "Snapmaker"})
        for key in ("spool_name", "color_name", "helix_material", "helix_spoolman_filament_id",
                    "spoolman_vendor_id"):
            self.assertNotIn(key, value)
        self.assertEqual(value["name"], "Snapmaker PLA Matte Violet Purple")
        # HelixScreen's own spellings would make it ignore this entry.
        for key in ("vendor", "spool_name"):
            self.assertNotIn(key, value)
        self.assertEqual(value["vendor_name"], "Snapmaker")
        self.assertEqual(value["color"], "#6600CC")
        self.assertTrue(value["zmod_afclite"])

    def test_value_notes_zmod_color_and_time(self):
        value = lane_data.lane_value({"lane": "0", "zmod_afclite_color": "#24E4A0"}, 1, {
            "material": "PLA", "color": "6600CC", "zmod_color": "48358c", "uid": "04AA",
            "scan_time": "2026-10-20T23:00:00Z"})
        self.assertEqual(value["color"], "#6600CC")
        self.assertEqual(value["zmod_afclite_color"], "#48358C")
        self.assertEqual(value["scan_time"], "2026-10-20T23:00:00Z")
        self.assertNotIn("zmod_color", value)

    def test_same_spool_drops_vendor_written_here(self):
        existing = {"lane": "1", "spool_id": 21, "vendor": "Sunlu", "ff_nfc_uid": "53"}
        value = lane_data.lane_value(existing, 2, {
            "material": "PLA", "color": "E364CD", "spool_id": 21, "uid": "53", "vendor": "Sunlu"})
        self.assertNotIn("vendor", value)
        self.assertEqual(value["vendor_name"], "Sunlu")

    def test_same_spool_keeps_other_writers_details(self):
        existing = {"lane": "0", "spool_id": 19, "spool_name": "Violet", "helix_material": "PLA"}
        value = lane_data.lane_value(existing, 1, {
            "material": "PLA", "color": "6600CC", "spool_id": 19, "uid": "9065F63E", "name": "x"})
        self.assertEqual(value["spool_name"], "Violet")
        self.assertEqual(value["helix_material"], "PLA")

    def test_filament_id_set_and_dropped_with_the_spool(self):
        value = lane_data.lane_value({"lane": "0"}, 1, {
            "material": "PLA", "spool_id": 19, "uid": "53", "filament_id": "OGFL99"})
        self.assertEqual(value["filament_id"], "OGFL99")
        value = lane_data.lane_value(value, 1, {"material": "PETG", "spool_id": 20, "uid": "54"})
        self.assertNotIn("filament_id", value)

    def test_same_spool_keeps_other_writers_filament_id(self):
        existing = {"lane": "0", "spool_id": 19, "filament_id": "OFabc123"}
        value = lane_data.lane_value(existing, 1, {"material": "PLA", "spool_id": 19, "uid": "53"})
        self.assertEqual(value["filament_id"], "OFabc123")
        value = lane_data.lane_value(existing, 1, {
            "material": "PLA", "spool_id": 19, "uid": "53", "filament_id": "OGFL99"})
        self.assertEqual(value["filament_id"], "OGFL99")    # the tracker wins

    def test_ff_nfc_entry_is_taken_over(self):
        # Written before v0.12: same tag, same spool; the keys get the new names.
        existing = {"lane": "0", "spool_name": "Violet", "ff_nfc_uid": "53", "ff_nfc_name": "Violet"}
        self.assertTrue(lane_data.same_spool(existing, {"uid": "53"}))
        value = lane_data.lane_value(existing, 1, {"material": "PLA", "uid": "53", "name": "x"})
        self.assertEqual((value["lanetag_uid"], value["lanetag_name"]), ("53", "x"))
        self.assertNotIn("ff_nfc_uid", value)
        self.assertNotIn("ff_nfc_name", value)

    def test_zmod_nfc_entry_is_taken_over(self):
        # Written by zmod_nfc before the rename: the same tag is the same
        # spool, and the old keys give way to the lanetag_ ones.
        existing = {"lane": "0", "spool_name": "Violet", "zmod_nfc_uid": "53",
                    "zmod_nfc_name": "Violet"}
        value = lane_data.lane_value(existing, 1, {"material": "PLA", "uid": "53", "name": "x"})
        self.assertEqual(value["spool_name"], "Violet")
        self.assertEqual(value["lanetag_uid"], "53")
        self.assertNotIn("zmod_nfc_uid", value)
        self.assertNotIn("zmod_nfc_name", value)


if __name__ == "__main__":
    unittest.main()
