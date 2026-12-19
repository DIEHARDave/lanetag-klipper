"""The scale on a LaneTag Bridge: when a scanned spool's weight goes to
Spoolman (scale.py), the bridge's scale commands (readers/pn532.py), and the
plugin's reader-thread side."""

import json
import unittest

from helpers import text_record, type2_tag

from lanetag.readers import pn532
from lanetag.scale import ScaleSync, plan_save
from lanetag.spoolman import SpoolmanError

from test_plugin import make_plugin
from test_readers import FakePort, pn532_frame


class FakeScan(object):
    def __init__(self, spool_id=50, at=1000.):
        self.spool = {"id": spool_id} if spool_id else None
        self.spoolman_note = "not in Spoolman"
        self.time = at


def status(grams, settled=True, moves=0, state="connected"):
    return {"source": "hx711", "state": state, "device": "HX711", "grams": grams,
            "settled": settled, "moves": moves}


class ScaleSyncTest(unittest.TestCase):
    def test_first_settled_weight_after_a_scan(self):
        sync = ScaleSync()
        scan = FakeScan()
        sync.update(status(765, settled=False))
        self.assertIsNone(sync.due(scan, 1001.))
        sync.update(status(30))                               # a hand, not a spool
        self.assertIsNone(sync.due(scan, 1001.))
        sync.update(status(765))
        self.assertEqual(sync.due(scan, 1001.), 765)
        self.assertIsNone(sync.due(scan, 1200.))              # after the window

    def test_sent_once_then_again_on_change(self):
        sync = ScaleSync()
        scan = FakeScan()
        sync.update(status(765, moves=4))
        sync.record(scan, 765, True, "ok", 50)
        sync.update(status(766, moves=4))
        self.assertIsNone(sync.due(scan, 1001.))
        sync.update(status(740, moves=6))
        self.assertEqual(sync.due(scan, 1001.), 740)

    def test_spool_left_on_the_pan_is_not_the_next_scan(self):
        sync = ScaleSync()
        first, second = FakeScan(50), FakeScan(51, at=1010.)
        sync.update(status(765, moves=4))
        sync.record(first, 765, True, "ok", 50)
        self.assertIsNone(sync.due(second, 1011.))
        sync.update(status(812, moves=7))                     # lifted and swapped
        self.assertEqual(sync.due(second, 1011.), 812)

    def test_no_spool_or_auto_send_off(self):
        sync = ScaleSync()
        sync.update(status(765))
        self.assertIsNone(sync.due(FakeScan(None), 1001.))
        self.assertIsNone(ScaleSync(auto_send=False).due(FakeScan(), 1001.))

    def test_manual_reasons(self):
        sync = ScaleSync()
        self.assertEqual(sync.manual(None)[1], "scan a spool's tag first")
        self.assertIn("no Spoolman spool", sync.manual(FakeScan(None))[1])
        self.assertEqual(sync.manual(FakeScan())[1], "the reader has no scale")
        sync.update({"source": "bluetooth", "state": "searching", "moves": 0})
        self.assertEqual(sync.manual(FakeScan())[1], "the scale is searching")
        sync.update({"source": "bluetooth", "state": "connected", "needs_zero": True, "moves": 0})
        self.assertIn("NFC_SCALE_TARE", sync.manual(FakeScan())[1])
        sync.update(status(765, settled=False))
        self.assertEqual(sync.manual(FakeScan())[1], "the weight has not settled yet")
        sync.update(status(765))
        self.assertEqual(sync.manual(FakeScan()), (765, ""))

    def test_summary(self):
        sync = ScaleSync()
        self.assertIsNone(sync.summary())
        sync.update({"source": "off", "state": "off"})
        self.assertIsNone(sync.summary())
        sync.update(status(765, moves=3))
        sync.record(FakeScan(), 765, True, "weighed 765 g", 50, now=5.)
        self.assertEqual(sync.summary(), {
            "source": "hx711", "state": "connected", "device": "HX711", "grams": 765, "settled": True,
            "sent": {"grams": 765, "ok": True, "message": "weighed 765 g", "spool_id": 50, "time": 5.},
            "held": False})
        self.assertIn("765 g", sync.describe())


class PlanSaveTest(unittest.TestCase):
    def test_empty(self):
        spool = {"id": 50, "spool_weight": None, "filament": {"id": 7, "spool_weight": None}}
        self.assertEqual(plan_save("empty", 221, spool)[:2], ({"spool_weight": 221}, {"spool_weight": 221}))
        spool["filament"]["spool_weight"] = 200
        self.assertEqual(plan_save("empty", 221, spool)[:2], ({"spool_weight": 221}, None))

    def test_full(self):
        spool = {"id": 50, "spool_weight": 221, "filament": {"id": 7, "weight": None}}
        self.assertEqual(plan_save("full", 1221, spool)[:2],
                         ({"initial_weight": 1000, "used_weight": 0}, {"weight": 1000}))
        # The filament's empty spool weight when the spool has none.
        spool = {"id": 50, "spool_weight": 0, "filament": {"id": 7, "weight": 1000, "spool_weight": 180}}
        self.assertEqual(plan_save("full", 1180, spool)[:2], ({"initial_weight": 1000, "used_weight": 0}, None))

    def test_full_needs_the_empty_weight(self):
        with self.assertRaises(ValueError):
            plan_save("full", 1000, {"id": 50, "filament": {}})
        with self.assertRaises(ValueError):
            plan_save("full", 100, {"id": 50, "spool_weight": 221, "filament": {}})


def bridge_info(protocol=2, flags=0x02, text="firmware=0.2.0;board=esp32c3;reader=PN532 v1.6 (I2C);scale=hx711"):
    return pn532_frame(b"\xf1RFIDNFC2USB" + bytes([protocol, 1, flags]) + text.encode())


class BridgeReaderTest(unittest.TestCase):
    def reader(self, replies):
        reader = pn532.Pn532Reader("/dev/ttyACM0")
        reader.chip = pn532.Pn532(FakePort([pn532._ACK + r for r in replies]))
        return reader

    def test_bridge_with_scale(self):
        weight = json.dumps(status(765)).encode()
        reader = self.reader([bridge_info(), pn532_frame(b"\xfd" + weight), pn532_frame(b"\xff\x00"),
                              pn532_frame(b"\xff\x01wait a second for the readings")])
        reader.bridge = reader._bridge_info()
        self.assertEqual(reader.bridge["protocol"], 2)
        self.assertEqual(reader.bridge["scale"], "hx711")
        self.assertTrue(reader.has_scale())
        self.assertEqual(reader.scale_status()["grams"], 765)
        self.assertEqual(reader.scale_command({"tare": True}), "")
        self.assertEqual(reader.scale_command({"calibrate": 500}), "wait a second for the readings")
        self.assertEqual(reader.chip.port.written[-1][7:-2], b'{"calibrate": 500}')

    def test_bridge_without_scale_or_old_firmware(self):
        reader = self.reader([bridge_info(flags=0)])
        reader.bridge = reader._bridge_info()
        self.assertFalse(reader.has_scale())
        self.assertIsNone(reader.scale_status())
        reader = self.reader([bridge_info(protocol=1, flags=0x02)])
        reader.bridge = reader._bridge_info()
        self.assertFalse(reader.has_scale())

    def test_plain_pn532(self):
        reader = self.reader([b"\x00\x00\xff\x01\xff\x7f\x81\x00"])   # syntax error
        self.assertIsNone(reader._bridge_info())
        self.assertIsNone(reader.scale_status())


class FakeScaleReader(object):
    def __init__(self, scale):
        self.scale = scale
        self.commands = []

    def scale_status(self):
        return self.scale

    def scale_command(self, command):
        self.commands.append(command)
        return ""


class FakeSpoolman(object):
    def __init__(self, fail=False):
        self.spools = {}
        self.measured = []
        self.patched = []
        self.fail = fail

    def patch_spool(self, spool_id, fields):
        self.patched.append(("spool", spool_id, fields))
        return dict({"id": spool_id, "filament": {"id": 7, "name": "Grass Green"}}, **fields)

    def patch_filament(self, filament_id, fields):
        self.patched.append(("filament", filament_id, fields))
        return dict({"id": filament_id, "name": "Grass Green"}, **fields)

    def get_spool(self, spool_id):
        if spool_id not in self.spools:
            raise SpoolmanError("Spoolman: Spool not found")
        return dict(self.spools[spool_id])

    def measure_spool(self, spool_id, grams):
        if self.fail:
            raise SpoolmanError("Spoolman: HTTP 404")
        self.measured.append((spool_id, grams))
        return {"id": spool_id, "remaining_weight": grams - 221.,
                "filament": {"name": "Grass Green", "material": "PLA", "vendor": {"name": "SUNLU"}}}


class PluginScaleTest(unittest.TestCase):
    def scan(self, plugin, spool_id=50):
        scan = plugin._process(type2_tag(text_record("PLA:00FF00")))
        scan.spool = {"id": spool_id}
        plugin._handle_scan(scan)
        return scan

    def test_scanned_spool_weighed(self):
        plugin, gcode, _ = make_plugin()
        plugin.spoolman = FakeSpoolman()
        reader = FakeScaleReader(status(765, settled=False))
        plugin._scale_tick(reader)
        scan = self.scan(plugin)
        self.assertIn(scan.outcome, ("prompt", "assigned"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.spoolman.measured, [])
        reader.scale = status(765)
        plugin._scale_tick(reader)
        plugin._scale_tick(reader)
        self.assertEqual(plugin.spoolman.measured, [(50, 765)])
        self.assertIn("NFC: weighed 765 g: 544 g left of SUNLU PLA Grass Green (#50)", gcode.info)
        self.assertEqual(plugin.get_status(0)["scale"]["sent"]["spool_id"], 50)

    def test_missed_status_reads_keep_the_scale(self):
        plugin, _, _ = make_plugin()
        reader = FakeScaleReader(status(765))
        plugin._scale_tick(reader)
        reader.scale = None
        for _ in range(plugin.SCALE_MISSES):
            plugin._scale_tick(reader)
            self.assertEqual(plugin.scale.weight()[0], 765)
        plugin._scale_tick(reader)
        self.assertIsNone(plugin.scale.status)
        reader.scale = status(700)
        plugin._scale_tick(reader)
        reader.scale = None
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale.weight()[0], 700)

    def test_spoolman_error_is_not_retried(self):
        plugin, gcode, _ = make_plugin()
        plugin.spoolman = FakeSpoolman(fail=True)
        reader = FakeScaleReader(status(765))
        self.scan(plugin)
        plugin._scale_tick(reader)
        plugin._scale_tick(reader)
        self.assertEqual([m for m in gcode.info if "weight not sent" in m],
                         ["NFC: weight not sent: Spoolman: HTTP 404"])

    def test_page_hold_and_saves(self):
        plugin, gcode, _ = make_plugin()
        plugin.spoolman = FakeSpoolman()
        plugin._thread = object()
        plugin.reader_state = "connected"
        reader = FakeScaleReader(status(221))
        scan = self.scan(plugin)
        scan.spool = {"id": 50, "spool_weight": None, "filament": {"id": 7, "spool_weight": None}}

        class Request(object):
            def __init__(self, **params):
                self.params = params

        # The page is open: the empty spool on the pan is not sent as the
        # spool's weight, only saved when asked.
        view = plugin._ep_scale(Request(hold=10.))
        self.assertEqual(view["last"]["spool_id"], 50)
        plugin._scale_tick(reader)
        self.assertEqual(plugin.spoolman.measured, [])
        view = plugin._ep_scale(Request(hold=10., action="empty"))
        self.assertEqual(view["action"]["state"], "running")
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "done")
        self.assertIn("empty spool 221 g saved", plugin.scale_action["message"])
        self.assertEqual(plugin.spoolman.patched, [("spool", 50, {"spool_weight": 221}),
                                                   ("filament", 7, {"spool_weight": 221})])
        reader.scale = status(1221)
        plugin._ep_scale(Request(action="full"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.spoolman.patched[-1], ("filament", 7, {"weight": 1000}))
        self.assertEqual(plugin.last.spool["initial_weight"], 1000)
        reader.scale = status(800, settled=False)
        plugin._ep_scale(Request(action="current"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "failed")
        self.assertEqual(plugin.scale_action["message"], "the weight has not settled yet")

    def test_picked_spool_is_weighed_until_a_new_scan(self):
        plugin, _, _ = make_plugin()
        plugin.spoolman = FakeSpoolman()
        plugin.spoolman.spools[91] = {"id": 91, "spool_weight": 200, "filament": {"id": 9, "name": "Cocoa Brown"}}
        plugin._thread = object()
        plugin.reader_state = "connected"
        reader = FakeScaleReader(status(900))
        old = self.scan(plugin)

        class Request(object):
            def __init__(self, **params):
                self.params = params

        with self.assertRaises(Exception):
            plugin._ep_scale(Request(action="pick"))
        plugin._ep_scale(Request(action="pick", spool=91, label="T1"))
        plugin._scale_tick(reader)
        view = plugin._ep_scale(Request(hold=10.))
        self.assertEqual(view["last"]["spool_id"], 91)
        self.assertEqual(view["last"]["picked"], "T1")
        plugin._ep_scale(Request(action="current"))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.spoolman.measured, [(91, 900)])
        # Not in Spoolman: refused, the pick stays.
        plugin._ep_scale(Request(action="pick", spool=5))
        plugin._scale_tick(reader)
        self.assertEqual(plugin.scale_action["state"], "failed")
        self.assertIn("Spool not found", plugin.scale_action["message"])
        self.assertEqual(plugin._scale_target().spool["id"], 91)
        # A newer scan takes over; an older one does not.
        self.assertIsNot(plugin._scale_target(), old)
        new = self.scan(plugin, spool_id=60)
        new.time = plugin.scale_pick.time + 1
        view = plugin._ep_scale(Request())
        self.assertEqual(view["last"]["spool_id"], 60)
        self.assertIsNone(view["last"]["picked"])
        # pick 0 forgets it.
        plugin.last = old
        plugin._ep_scale(Request(action="pick", spool=0))
        plugin._scale_tick(reader)
        self.assertIsNone(plugin.scale_pick)
        self.assertIs(plugin._scale_target(), old)

    def test_settings_checked(self):
        plugin, _, _ = make_plugin()
        plugin._thread = object()
        plugin.reader_state = "connected"
        with self.assertRaises(Exception):
            plugin._bridge_changes({"led": 3})
        with self.assertRaises(Exception):
            plugin._bridge_changes({"hx_dout": "3"})
        self.assertEqual(plugin._bridge_changes({"scale": "hx711", "hx_dout": 3}),
                         {"scale": "hx711", "hx_dout": 3})

    def test_no_scale(self):
        plugin, _, _ = make_plugin()
        plugin._scale_tick(object())
        self.assertIsNone(plugin.get_status(0)["scale"])



class FakeBridge(object):
    """A LaneTag Bridge as the reader thread sees it."""

    def __init__(self, path, reader="pn532_i2c", protocol=2):
        self.path = path
        self.bridge = {"firmware": "0.2.0", "board": "esp32c3", "reader": reader,
                       "protocol": protocol, "flags": 0x06, "scale": "bluetooth"}
        self.closed = False

    def scale_capable(self):
        return self.bridge["protocol"] >= 2

    def bridge_settings(self):
        return {"chip": "auto"}

    def describe(self):
        return "LaneTag Bridge 0.2.0 (%s) on %s" % (self.bridge["reader"], self.path)

    def close(self):
        self.closed = True


class FakeTagReader(object):
    def __init__(self, path):
        self.path = path
        self.closed = False

    def describe(self):
        return "PN532 v1.6 on %s" % self.path

    def close(self):
        self.closed = True


class DetectChiplessTest(unittest.TestCase):
    """open_reader: a bridge without a reader chip is the tag reader only
    when nothing else answers."""

    def run_detect(self, devices, device=""):
        from unittest import mock
        from lanetag.readers import detect

        class Reader(object):
            def __init__(self, path, baud=115200, keysets=None):
                self.path = path
                self.bridge = devices[path]
                self.closed = False

            def open(self):
                pass

            def scale_capable(self):
                return bool(self.bridge and self.bridge.get("protocol", 0) >= 2)

            def close(self):
                self.closed = True

        with mock.patch.object(detect, "candidate_ports", lambda dev, ex, **kw: [dev] if dev else list(devices)), \
                mock.patch.object(detect.ccid, "find_devices", lambda match: []), \
                mock.patch.object(detect.pn532, "Pn532Reader", Reader):
            return detect, detect.open_reader("auto", device)

    def test_real_reader_wins_over_chipless_bridge(self):
        devices = {"/dev/ttyACM0": {"reader": "no reader found", "protocol": 2},
                   "/dev/ttyUSB0": None}
        _, reader = self.run_detect(devices)
        self.assertEqual(reader.path, "/dev/ttyUSB0")

    def test_chipless_bridge_alone_is_the_reader(self):
        _, reader = self.run_detect({"/dev/ttyACM0": {"reader": "no reader found", "protocol": 2}})
        self.assertEqual(reader.path, "/dev/ttyACM0")

    def test_named_device_is_taken_as_is(self):
        devices = {"/dev/ttyACM0": {"reader": "no pn532_i2c answering", "protocol": 2},
                   "/dev/ttyUSB0": None}
        _, reader = self.run_detect(devices, device="/dev/ttyACM0")
        self.assertEqual(reader.path, "/dev/ttyACM0")

    def test_bridge_without_reader(self):
        from lanetag.readers.detect import bridge_without_reader
        self.assertTrue(bridge_without_reader(FakeBridge("a", reader="no reader found")))
        self.assertTrue(bridge_without_reader(FakeBridge("a", reader="no rc522 answering")))
        self.assertFalse(bridge_without_reader(FakeBridge("a", reader="PN532 v1.6 (I2C)")))
        self.assertFalse(bridge_without_reader(FakeTagReader("b")))


class ScaleBridgeTest(unittest.TestCase):
    """A second LaneTag Bridge next to the tag reader, for its scale."""

    def setUp(self):
        from unittest import mock
        self.mock = mock
        self.plugin, self.gcode, _ = make_plugin()
        self.plugin._post = lambda callback, *args: callback(*args)

    def test_scale_bridge_found_next_to_reader(self):
        reader = FakeTagReader("/dev/ttyUSB0")
        bridge = FakeBridge("/dev/ttyACM0", reader="no reader found")
        calls = []

        def found(device, baud, excluded, generic=False):
            calls.append((device, list(excluded)))
            return bridge
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge", found):
            self.assertIs(self.plugin._arrange_scale(reader), reader)
        self.assertIs(self.plugin._scale_bridge, bridge)
        self.assertEqual(calls, [("", ["/dev/ttyUSB0"])])
        self.assertTrue(self.plugin.bridge_info["scale_only"])
        self.assertEqual(self.plugin.bridge_info["port"], "/dev/ttyACM0")
        self.assertIn("NFC: scale on LaneTag Bridge 0.2.0 (no reader found) on /dev/ttyACM0", self.gcode.info)
        self.assertIn("/dev/ttyACM0", self.plugin._reader_excluded())
        # Found: no more searching.
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge", lambda *a, **kw: self.fail("searched")):
            self.plugin._arrange_scale(reader)

    def test_search_waits_between_tries(self):
        reader = FakeTagReader("/dev/ttyUSB0")
        calls = []
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge",
                             lambda *a, **kw: calls.append(a)):
            self.plugin._arrange_scale(reader)
            self.plugin._arrange_scale(reader)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.plugin._scale_bridge)

    def test_named_scale_device_and_none(self):
        reader = FakeTagReader("/dev/ttyUSB0")
        calls = []
        self.plugin.scale_device = "/dev/serial/by-id/usb-Espressif"
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge",
                             lambda device, baud, excluded, **kw: calls.append(device)):
            self.plugin._arrange_scale(reader)
        self.assertEqual(calls, ["/dev/serial/by-id/usb-Espressif"])
        self.plugin.scale_device = "none"
        self.plugin._scale_search_at = 0.
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge", lambda *a, **kw: self.fail("searched")):
            self.plugin._arrange_scale(reader)

    def test_reader_with_own_scale_needs_no_second_bridge(self):
        reader = FakeBridge("/dev/ttyACM0", reader="PN532 v1.6 (I2C)")
        with self.mock.patch("lanetag.klipper_plugin.open_scale_bridge", lambda *a, **kw: self.fail("searched")):
            self.assertIs(self.plugin._arrange_scale(reader), reader)

    def test_chipless_bridge_makes_way_for_a_real_reader(self):
        bridge = FakeBridge("/dev/ttyACM0", reader="no reader found")
        other = FakeTagReader("/dev/ttyUSB0")
        excluded = []

        def found(kind, device, baud, ccid, keysets, ports, generic=False):
            excluded.extend(ports)
            return other
        with self.mock.patch("lanetag.klipper_plugin.open_reader", found):
            self.assertIs(self.plugin._arrange_scale(bridge), other)
        self.assertIn("/dev/ttyACM0", excluded)
        self.assertIs(self.plugin._scale_bridge, bridge)
        self.assertFalse(bridge.closed)
        self.assertTrue(self.plugin.bridge_info["scale_only"])
        self.assertEqual(self.plugin.reader_name, "PN532 v1.6 on /dev/ttyUSB0")

    def test_chipless_bridge_stays_reader_alone(self):
        bridge = FakeBridge("/dev/ttyACM0", reader="no reader found")

        def none_found(*args, **kw):
            from lanetag.readers.base import ReaderError
            raise ReaderError("no NFC reader found")
        with self.mock.patch("lanetag.klipper_plugin.open_reader", none_found):
            self.assertIs(self.plugin._arrange_scale(bridge), bridge)
        self.assertIsNone(self.plugin._scale_bridge)

    def test_scale_reads_go_to_the_scale_bridge(self):
        reader = FakeTagReader("/dev/ttyUSB0")
        bridge = FakeBridge("/dev/ttyACM0", reader="no reader found")
        bridge.scale_status = lambda: status(500)
        self.plugin._scale_bridge = bridge
        self.plugin._scale_tick(bridge)
        self.assertEqual(self.plugin.scale.weight()[0], 500)
        lines = []
        self.plugin.cmd_NFC_STATUS(type("G", (), {"respond_info": lambda s, t: lines.append(t)})())
        self.assertIn("  on LaneTag Bridge 0.2.0 (no reader found) on /dev/ttyACM0", lines[0].split("\n"))


if __name__ == "__main__":
    unittest.main()
