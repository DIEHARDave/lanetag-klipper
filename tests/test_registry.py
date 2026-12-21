"""Local spools for printers without Spoolman (registry.py): the records in
Moonraker's database (lane status spec SPEC.md 6.1, REFERENCE.md Part D
1.5) and the scale's weights going there."""

import json
import unittest

from helpers import text_record, type2_tag

from lanetag.registry import (META, NAMESPACE, LocalRegistry, RegistryError, new_record, plan_measure,
                              random_uid, remaining_weight, view)
from lanetag.tag import Filament

from test_plugin import make_plugin
from test_scale import FakeScaleReader, status


class FakeDb(LocalRegistry):
    """LocalRegistry over a dict instead of Moonraker."""

    def __init__(self):
        LocalRegistry.__init__(self, "http://moonraker")
        self.db = {}
        self.writes = []

    def _request(self, method, query=None, body=None):
        if method == "GET":
            self.assertNamespace(query["namespace"])
            if not self.db:
                return {}
            return {"result": {"namespace": NAMESPACE, "value": json.loads(json.dumps(self.db))}}
        self.assertNamespace(body["namespace"])
        self.writes.append(body["key"])
        self.db[body["key"]] = json.loads(json.dumps(body["value"]))
        return {"result": {}}

    @staticmethod
    def assertNamespace(namespace):
        assert namespace == NAMESPACE, namespace


def filament(**fields):
    f = Filament("OpenSpool")
    f.material = "PLA"
    f.brand = "SUNLU"
    f.name = "Grass Green"
    f.color = "00FF00"
    for key, value in fields.items():
        setattr(f, key, value)
    return f


class RegistryTest(unittest.TestCase):
    def test_create_record(self):
        db = FakeDb()
        record = db.create(filament(weight=1000, nozzle_min=200, nozzle_max=220), "04a1b2c3", "openspool")
        self.assertEqual(record["id"], "1")
        self.assertEqual(db.db["spool_1"], record)
        self.assertEqual(db.db[META], {"format": "1.0", "owner": "lanetag-klipper",
                                       "next_id": 2, "revision": 1})
        self.assertEqual(db.revision, 1)
        self.assertEqual(record["tags"], [{"uid": "04A1B2C3", "format": "openspool"}])
        self.assertEqual(record["used_weight"], 0)
        self.assertEqual(record["initial_weight"], 1000)
        self.assertIs(record["archived"], False)
        self.assertTrue(record["registered"].endswith("Z"))
        f = record["filament"]
        self.assertEqual((f["name"], f["material"], f["color_hex"]), ("Grass Green", "PLA", "00FF00"))
        self.assertEqual(f["vendor"], {"name": "SUNLU", "empty_spool_weight": None})
        self.assertEqual(f["settings_extruder_temp"], 210)
        self.assertEqual((f["density"], f["diameter"]), (1.24, 1.75))
        self.assertNotIn("remaining_weight", record)
        self.assertEqual(db.find_by_uid("04:A1:B2:C3")["id"], "1")
        self.assertIsNone(db.find_by_uid("0499"))

    def test_ids_never_reused(self):
        db = FakeDb()
        db.create(filament(), "04A1", "openspool")
        self.assertEqual(db.create(filament(name="Ocean Blue"), "04B2")["id"], "2")
        del db.db["spool_2"]
        self.assertEqual(db.create(filament(), "04C3")["id"], "3")
        self.assertEqual(db.db[META]["revision"], 3)   # one per write call

    def test_create_writes_next_id_before_the_record(self):
        # SPEC.md 6.2: a crash between the two writes must not reuse the id
        db = FakeDb()
        db.create(filament(), "04A1", "openspool")
        self.assertEqual(db.writes, [META, "spool_1", META])

        class Crash(FakeDb):
            def _put(self, key, value):
                if key.startswith("spool_"):
                    raise RegistryError("crash")
                FakeDb._put(self, key, value)
        crashed = Crash()
        with self.assertRaises(RegistryError):
            crashed.create(filament(), "04A1", "openspool")
        self.assertEqual(crashed.db[META]["next_id"], 2)
        crashed.__class__ = FakeDb
        self.assertEqual(crashed.create(filament(), "04A1", "openspool")["id"], "2")

    def test_random_uid_is_never_stored(self):
        self.assertTrue(random_uid("08A1B2C3"))
        self.assertTrue(random_uid("08:a1:b2:c3"))
        self.assertFalse(random_uid("04A1B2C3"))
        self.assertFalse(random_uid("08A1B2C3D4E5F6"))     # 7-byte UIDs are fixed
        self.assertEqual(new_record(1, filament(), "08A1B2C3", "openspool", "x")["tags"], [])
        db = FakeDb()
        with self.assertRaises(RegistryError):
            db.create(filament(), "08A1B2C3", "openspool")
        self.assertEqual(db.writes, [])
        self.assertIsNone(db.find_by_uid("08A1B2C3"))

    def test_unknown_format_major_is_left_alone(self):
        db = FakeDb()
        meta = {"format": "2.0", "owner": "lanetag-klipper", "next_id": 4, "revision": 7}
        db.db = {META: dict(meta),
                 "spool_3": dict(new_record(3, filament(), "04A1", "openspool", "2026-12-18T20:00:00Z"))}
        with self.assertRaises(RegistryError):
            db.update("3", {"comment": "x"})
        with self.assertRaises(RegistryError):
            db.create(filament(), "04B2")
        self.assertEqual(db.writes, [])
        self.assertEqual(db.db[META], meta)
        # A newer minor of the same major is written back as this one's format
        db.db[META] = dict(meta, format="1.3")
        db.update("3", {"comment": "x"})
        self.assertEqual(db.db["spool_3"]["comment"], "x")

    def test_live_spool_keeps_its_tag(self):
        # SPEC.md 6.2: a tag belongs to one spool; create is refused while a
        # live spool holds it, and writes nothing
        db = FakeDb()
        db.create(filament(), "04A1", "openspool")
        writes = list(db.writes)
        with self.assertRaises(RegistryError):
            db.create(filament(name="Ocean Blue"), "04:a1", "openspool")
        self.assertEqual(db.writes, writes)
        self.assertNotIn("spool_2", db.db)
        self.assertEqual(db.find_by_uid("04A1")["id"], "1")

    def test_archived_spool_gives_up_its_tag(self):
        db = FakeDb()
        db.create(filament(), "04A1", "openspool")
        db.update("1", {"archived": True, "used_weight": 1000})
        second = db.create(filament(name="Ocean Blue"), "04A1", "openspool")
        self.assertEqual(second["id"], "2")
        self.assertEqual(db.db["spool_1"]["tags"], [])
        self.assertIs(db.db["spool_1"]["archived"], True)
        self.assertEqual(db.db["spool_1"]["used_weight"], 1000)
        self.assertEqual(second["used_weight"], 0)
        self.assertEqual(db.find_by_uid("04A1")["id"], "2")

    def test_ownerless_registry_is_adopted(self):
        # lanetag-klipper 0.15.0 wrote meta without format and owner
        db = FakeDb()
        db.db = {META: {"next_id": 4, "revision": 7},
                 "spool_3": dict(new_record(3, filament(), "04A1", "openspool", "2026-12-18T20:00:00Z"))}
        db.read()
        self.assertFalse(db.other_owner)
        record = db.update("3", {"comment": "x"})
        self.assertEqual(record["comment"], "x")
        self.assertEqual(db.db[META], {"format": "1.0", "owner": "lanetag-klipper",
                                       "next_id": 4, "revision": 8})

    def test_other_owner_is_left_alone(self):
        db = FakeDb()
        meta = {"format": "1.0", "owner": "another-program", "next_id": 4, "revision": 7}
        db.db = {META: dict(meta),
                 "spool_3": dict(new_record(3, filament(), "04A1", "openspool", "2026-12-18T20:00:00Z"))}
        db.read()
        self.assertTrue(db.other_owner)
        with self.assertRaises(RegistryError):
            db.update("3", {"comment": "x"})
        with self.assertRaises(RegistryError):
            db.create(filament(), "04B2")
        self.assertEqual(db.writes, [])
        self.assertEqual(db.db[META], meta)
        self.assertIsNone(db.db["spool_3"]["comment"])

    def test_archived_not_found(self):
        db = FakeDb()
        db.create(filament(), "04A1")
        db.update("1", {"archived": True})
        self.assertIsNone(db.find_by_uid("04A1"))
        with self.assertRaises(RegistryError):
            db.update("9", {"used_weight": 1})

    def test_update_and_remaining(self):
        db = FakeDb()
        db.create(filament(weight=1000), "04A1")
        record = db.update("1", {"used_weight": 250}, {"spool_weight": 200})
        self.assertEqual(record["filament"]["spool_weight"], 200)
        self.assertEqual(record["filament"]["name"], "Grass Green")
        self.assertEqual(remaining_weight(record), 750)
        self.assertEqual(view(record)["remaining_weight"], 750)
        self.assertEqual(remaining_weight({"used_weight": 10}), None)
        self.assertEqual(remaining_weight({"initial_weight": 100, "used_weight": 300}), 0)

    def test_plan_measure(self):
        record = {"initial_weight": 1000, "spool_weight": 200, "used_weight": 0, "filament": {}}
        self.assertEqual(plan_measure(900, record), {"used_weight": 300})
        self.assertEqual(plan_measure(1200, record), {"used_weight": 0})       # exactly full
        # More on the spool than its full weight (a refill): that is the new full weight
        self.assertEqual(plan_measure(1300, record), {"initial_weight": 1100, "used_weight": 0})
        self.assertEqual(plan_measure(150, record), {"used_weight": 1000})
        with self.assertRaises(ValueError):       # no empty spool weight
            plan_measure(900, {"initial_weight": 1000, "filament": {}})
        # No full weight known: what is on the spool becomes the full weight, none used
        self.assertEqual(plan_measure(900, {"spool_weight": 200, "filament": {}}),
                         {"initial_weight": 700, "used_weight": 0})
        with self.assertRaises(ValueError):       # neither weight known
            plan_measure(900, {"filament": {}})
        # The filament's and the vendor's weights stand in.
        self.assertEqual(plan_measure(900, {"filament": {"weight": 1000, "vendor": {"empty_spool_weight": 200}}}),
                         {"used_weight": 300})


class Request(object):
    def __init__(self, **params):
        self.params = params


class PluginLocalSpoolTest(unittest.TestCase):
    def make(self):
        plugin, gcode, _ = make_plugin({"local_spools": True})
        plugin.registry = FakeDb()
        plugin._thread = object()
        plugin.reader_state = "connected"
        return plugin, gcode

    def scan(self, plugin, uid=b"\x04\xa1\xb2\xc3\xd4\xe5\xf6"):
        scan = plugin._process(type2_tag(text_record("PLA:00FF00"), uid=uid))
        plugin._handle_scan(scan)
        return scan

    def test_weights_go_to_a_local_spool(self):
        plugin, gcode = self.make()
        reader = FakeScaleReader(status(221))
        scan = self.scan(plugin)
        self.assertIsNone(scan.spool)
        self.assertIsNone(scan.local)
        self.assertTrue(scan.local_new)
        view = plugin._ep_scale(Request(hold=10.))
        self.assertIsNone(view["last"]["tracker"])
        self.assertTrue(view["last"]["local_new"])
        # Full before Empty: the empty spool isn't known, nothing is added.
        reader.scale = status(1221)
        plugin._ep_scale(Request(action="full"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "failed")
        self.assertEqual(plugin.registry.db, {})
        reader.scale = status(221)
        plugin._ep_scale(Request(action="empty"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "done")
        self.assertIn("empty spool 221 g saved (also for the filament) (local spool 1)",
                      plugin.scale_action["message"])
        record = plugin.registry.db["spool_1"]
        self.assertEqual(record["spool_weight"], 221)
        self.assertEqual(record["filament"]["spool_weight"], 221)
        self.assertEqual(record["tags"][0]["uid"], scan.uid)
        reader.scale = status(1221)
        plugin._ep_scale(Request(action="full"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.registry.db["spool_1"]["initial_weight"], 1000)
        self.assertEqual(plugin.registry.db["spool_1"]["filament"]["weight"], 1000)
        reader.scale = status(721)
        plugin._ep_scale(Request(action="current"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "done", plugin.scale_action["message"])
        self.assertEqual(plugin.registry.db["spool_1"]["used_weight"], 500)
        view = plugin._ep_scale(Request(hold=10.))
        self.assertEqual(view["last"]["tracker"], "local")
        self.assertEqual(view["last"]["spool_id"], "1")
        self.assertEqual(view["last"]["spool"]["remaining_weight"], 500)
        self.assertEqual(plugin.get_status(0)["registry_revision"], 4)
        self.assertIn("NFC: weighed 721 g: 500 g left of PLA (local spool 1)", gcode.info)

    def test_next_scan_finds_it_and_sends_the_weight(self):
        plugin, gcode = self.make()
        plugin.registry.create(Filament("Text"), "04A1B2C3D4E5F6")
        plugin.registry.update("1", {"spool_weight": 200, "initial_weight": 1000})
        reader = FakeScaleReader(status(700, settled=False))
        plugin._scale_tick(reader)
        scan = self.scan(plugin)
        self.assertEqual(scan.local["id"], "1")
        self.assertFalse(scan.local_new)
        reader.scale = status(700)
        plugin._scale_tick(reader)
        self.assertEqual(plugin.registry.db["spool_1"]["used_weight"], 500)
        self.assertIn("NFC: weighed 700 g: 500 g left of spool 1 (local spool 1)", gcode.info)

    def test_pick_by_number(self):
        plugin, _ = self.make()
        plugin.registry.create(Filament("Text"), "04A1")
        reader = FakeScaleReader(status(700))
        plugin._ep_scale(Request(action="pick", spool=1, label="Spool 1"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "done")
        self.assertEqual(plugin._scale_target().local["id"], "1")
        plugin._ep_scale(Request(action="pick", spool=7))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["message"], "no local spool 7")

    def test_off(self):
        plugin, _, _ = make_plugin()
        scan = self.scan(plugin)
        self.assertIsNone(scan.local)
        self.assertFalse(scan.local_new)
        self.assertFalse(scan.can_weigh)


if __name__ == "__main__":
    unittest.main()
