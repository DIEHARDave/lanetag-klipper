"""The printer's own Bluetooth scale (bluetooth_scale.py): the tracker
without a radio (finding the scale, its weights, an AiLink scale's zero,
tare), and how the plugin uses it next to a LaneTag Bridge."""

import binascii
import os
import shutil
import tempfile
import unittest
from unittest import mock

from helpers import text_record, type2_tag

from lanetag import bluetooth_scale, klipper_plugin, scale_frames
from lanetag.bluetooth_scale import BluetoothScale, ScaleTracker

from test_find_reader import FakeStore
from test_plugin import FakeGcmd, make_plugin
from test_scale import FakeScaleReader, FakeSpoolman, status

RENPHO_765 = binascii.unhexlify("55AA10000400" + "0002FD") + bytes(bytearray([(0x55 + 0xAA + 0x10 + 0x04 + 0x02 + 0xFD) & 0xFF]))
RENPHO_765_LIVE = binascii.unhexlify("55AA14000400" + "0002FD") + bytes(bytearray([(0x55 + 0xAA + 0x14 + 0x04 + 0x02 + 0xFD) & 0xFF]))
AILINK_EMPTY = binascii.unhexlify("A7006C09EB560383B76DEA42028E7A")      # 0x83B7, not settled
AILINK_1251 = binascii.unhexlify("A7006C09EB640387546DEA42013C7A")       # settled


class Clock(object):
    def __init__(self, now=100.):
        self.now = now

    def __call__(self):
        return self.now


def connected(tracker, address="CF:EA:05:19:31:76", name="ES-SNG01", tare=True):
    tracker.connecting(address, name)
    tracker.connected(name, can_write_tare=tare)


class TrackerTest(unittest.TestCase):
    def test_frames_check(self):
        self.assertEqual(scale_frames.decode(RENPHO_765).value, 765)
        self.assertFalse(scale_frames.decode(RENPHO_765_LIVE).settled)

    def test_finds_the_scale_asked_for(self):
        tracker = ScaleTracker("ES-SNG01", clock=Clock())
        self.assertFalse(tracker.advert("11:22:33:44:55:66", "Phone", -50))
        self.assertTrue(tracker.advert("CF:EA:05:19:31:76", "ES-SNG01", -70))
        self.assertEqual([s["name"] for s in tracker.nearby()], ["ES-SNG01"])
        tracker.set_wanted("cf:ea:05:19:31:76")
        self.assertTrue(tracker.advert("CF:EA:05:19:31:76", "", -70, companies=[0x1A10]))

    def test_nearby_likely_first_and_aged(self):
        clock = Clock()
        tracker = ScaleTracker(clock=clock)
        serial = "0000fff0-0000-1000-8000-00805f9b34fb"
        tracker.advert("AA:00:00:00:00:01", "Thing", -40, uuids=[serial])
        tracker.advert("AA:00:00:00:00:02", "Kitchen Scale", -80)
        tracker.advert("AA:00:00:00:00:03", "Other Scale", -60)
        self.assertEqual([s["address"][-2:] for s in tracker.nearby()], ["03", "02", "01"])
        self.assertEqual(tracker.nearby()[0]["why"], "its name looks like a scale")
        clock.now += bluetooth_scale.NEARBY_AGE + 1
        tracker.advert("AA:00:00:00:00:02", "Kitchen Scale", -75)
        self.assertEqual([s["address"][-2:] for s in tracker.nearby()], ["02"])
        for i in range(10):
            tracker.advert("BB:00:00:00:00:%02d" % i, "Scale %d" % i, -50)
        self.assertEqual(len(tracker.nearby()), bluetooth_scale.NEARBY)

    def test_weights_and_moves(self):
        tracker = ScaleTracker(clock=Clock())
        self.assertNotIn("grams", tracker.status())
        connected(tracker)
        tracker.data(RENPHO_765_LIVE)
        tracker.data(RENPHO_765)
        out = tracker.status()
        self.assertEqual((out["state"], out["grams"], out["settled"], out["moves"]), ("connected", 765, True, 1))
        self.assertEqual((out["source"], out["device"], out["family"]), ("bluetooth", "ES-SNG01", "Renpho"))
        self.assertTrue(out["can_tare"])
        tracker.data(binascii.unhexlify("55AA1B000100"))      # the scale turns off
        self.assertNotIn("grams", tracker.status())
        tracker.data(RENPHO_765)
        tracker.link_down()
        self.assertEqual(tracker.status()["state"], "searching")
        self.assertNotIn("grams", tracker.status())

    def test_another_scale_starts_with_an_empty_pan(self):
        tracker = ScaleTracker(clock=Clock())
        connected(tracker)
        tracker.data(RENPHO_765)
        tracker.link_down()
        connected(tracker)                              # the same one back
        self.assertEqual(tracker.status()["grams"], 765)
        tracker.link_down()
        connected(tracker, address="AA:BB:CC:DD:EE:FF", name="Other")
        self.assertNotIn("grams", tracker.status())

    def test_ailink_zero_learned_from_the_resting_pan(self):
        clock = Clock()
        tracker = ScaleTracker(clock=clock)
        connected(tracker, address="AA:11:22:33:44:55", name="AiLink", tare=False)
        tracker.data(AILINK_EMPTY)
        self.assertTrue(tracker.status()["needs_zero"])
        tracker.tick()
        self.assertIsNone(tracker.take_zero())              # not resting long enough
        clock.now += bluetooth_scale.RESTING + 0.1
        tracker.tick()
        self.assertEqual(tracker.take_zero(), {"address": "AA:11:22:33:44:55", "mask": 0x83B7})
        self.assertIsNone(tracker.take_zero())              # once
        tracker.data(AILINK_1251)
        out = tracker.status()
        self.assertEqual((out["grams"], out["settled"]), (1251, True))
        self.assertTrue(out["can_tare"])

    def test_ailink_zero_kept_and_drift(self):
        clock = Clock()
        tracker = ScaleTracker(zero={"address": "AA:11:22:33:44:55", "mask": 0x83B7}, clock=clock)
        connected(tracker, address="AA:11:22:33:44:55", tare=False)
        tracker.data(AILINK_1251)
        self.assertEqual(tracker.status()["grams"], 1251)
        # The empty pan resting 2 g off: the zero moves.
        drifted = binascii.unhexlify("A7006C09EB510383B56DEA4202877A")
        tracker.data(drifted)
        clock.now += bluetooth_scale.RESTING + 0.1
        tracker.tick()
        self.assertEqual(tracker.take_zero()["mask"], 0x83B5)

    def test_cut_off_frame_is_not_a_zero(self):
        clock = Clock()
        tracker = ScaleTracker(clock=clock)
        connected(tracker, address="AA:11:22:33:44:55", tare=False)
        tracker.data(AILINK_EMPTY)
        clock.now += 0.5
        tracker.link_down()                                 # right after the frame
        connected(tracker, address="AA:11:22:33:44:55", tare=False)
        clock.now += bluetooth_scale.RESTING + 1
        tracker.tick()
        self.assertIsNone(tracker.take_zero())
        self.assertEqual(tracker.tare_plan()[0], None)

    def test_tare_plans(self):
        clock = Clock()
        tracker = ScaleTracker(clock=clock)
        self.assertEqual(tracker.tare_plan(), (None, "the scale is not connected"))
        connected(tracker, tare=True)
        self.assertEqual(tracker.tare_plan(), ("write", ""))
        connected(tracker, address="AA:11:22:33:44:55", tare=False)
        tracker.data(binascii.unhexlify("CA00002C000000000400E2"))
        self.assertEqual(tracker.tare_plan(), (None, "use the scale's own Tare button"))
        connected(tracker, address="AA:11:22:33:44:56", tare=False)
        tracker.data(AILINK_EMPTY)
        self.assertEqual(tracker.tare_plan()[0], None)      # too soon
        clock.now += bluetooth_scale.FOLLOW_UP + 0.1
        self.assertEqual(tracker.tare_plan(), ("zero", ""))
        self.assertEqual(tracker.take_zero()["mask"], 0x83B7)

    def test_linked_scale_found_by_its_address(self):
        # Once linked, BlueZ may show the name the scale gives over the link.
        tracker = ScaleTracker("ES-SNG01", clock=Clock())
        self.assertFalse(tracker.is_wanted("ai-apps2", "00:AA:01:01:00:01"))
        connected(tracker, address="00:AA:01:01:00:01")
        self.assertEqual(tracker.take_linked(), {"name": "ES-SNG01", "address": "00:AA:01:01:00:01"})
        self.assertIsNone(tracker.take_linked())                # once
        self.assertTrue(tracker.is_wanted("ai-apps2", "00:aa:01:01:00:01"))
        self.assertTrue(tracker.advert("00:AA:01:01:00:01", "ai-apps2", None))
        tracker.set_wanted("AiLink")                            # another scale asked for
        self.assertFalse(tracker.is_wanted("ai-apps2", "00:AA:01:01:00:01"))
        # Kept over a restart.
        tracker = ScaleTracker("ES-SNG01", linked={"name": "ES-SNG01", "address": "00:AA:01:01:00:01"})
        self.assertTrue(tracker.is_wanted("ai-apps2", "00:AA:01:01:00:01"))
        connected(tracker, address="00:AA:01:01:00:01")
        self.assertIsNone(tracker.take_linked())                # nothing new to keep

    def test_unavailable(self):
        tracker = ScaleTracker()
        tracker.unavailable("BlueZ (bluetoothd) is not running")
        out = tracker.status()
        self.assertEqual((out["state"], out["error"]), ("unavailable", "BlueZ (bluetoothd) is not running"))


class FakeDriver(object):
    def __init__(self, answer=""):
        self.answer = answer
        self.tares = 0
        self.retargets = 0

    def tare(self):
        self.tares += 1
        return self.answer

    def retarget(self):
        self.retargets += 1


class BluetoothScaleTest(unittest.TestCase):
    def test_commands(self):
        scale = BluetoothScale()
        self.assertIn("load cell", scale.scale_command({"calibrate": 100}))
        self.assertEqual(scale.scale_command({"tare": True}), "the scale is not connected")
        connected(scale.tracker)
        scale._driver = FakeDriver()
        self.assertEqual(scale.scale_command({"tare": True}), "")
        self.assertEqual(scale._driver.tares, 1)
        scale.set_wanted("Other")
        self.assertEqual((scale.tracker.wanted, scale._driver.retargets), ("Other", 1))

    def test_link_kept_from_the_reader_thread(self):
        kept = []
        scale = BluetoothScale(on_linked=kept.append)
        connected(scale.tracker, address="CF:EA:05:19:31:76")
        scale.scale_status()
        scale.scale_status()
        self.assertEqual(kept, [{"name": "ES-SNG01", "address": "CF:EA:05:19:31:76"}])

    def test_zero_kept_from_the_reader_thread(self):
        kept = []
        scale = BluetoothScale(on_zero=kept.append)
        connected(scale.tracker, address="AA:11:22:33:44:55", tare=False)
        scale.tracker.data(AILINK_EMPTY)
        scale.tracker.clock = lambda: 1e9
        scale.tracker.tick()
        self.assertEqual(kept, [])
        scale.scale_status()
        self.assertEqual(kept, [{"address": "AA:11:22:33:44:55", "mask": 0x83B7}])

    def test_without_dbus_fast(self):
        scale = BluetoothScale()
        with mock.patch.dict("sys.modules", {"lanetag.bluez": None}):
            scale.start()
        self.assertEqual(scale.scale_status()["state"], "unavailable")
        self.assertIn("dbus-fast", scale.scale_status()["error"])
        scale.close()

    def test_adapters_and_the_speeder_pad(self):
        root = tempfile.mkdtemp()
        try:
            self.assertEqual(bluetooth_scale.adapters(root), [])
            for name in ("hci0", "hci0:256"):
                os.mkdir(os.path.join(root, name))
            self.assertEqual(bluetooth_scale.adapters(root), ["hci0"])
        finally:
            shutil.rmtree(root)
        note = bluetooth_scale.speeder_pad_note("4.9.191")
        self.assertIn("mainline kernel", note)
        self.assertIn("FLSun 4.9.191 kernel", note)
        self.assertIsNone(bluetooth_scale.speeder_pad_note("7.3.0-kiln-v400"))


class FakeBridgeWithScale(FakeScaleReader):
    def has_scale(self):
        return True


class PluginBluetoothTest(unittest.TestCase):
    def plugin(self, options=None, record=None):
        plugin, gcode, objects = make_plugin(options)
        plugin.reader_store = FakeStore(record)
        plugin._reader_record = dict(record or {})
        plugin.spoolman = FakeSpoolman()
        return plugin, gcode

    def scale(self, plugin):
        plugin.ble_scale = BluetoothScale()
        return plugin.ble_scale

    def scan(self, plugin, spool_id=50):
        scan = plugin._process(type2_tag(text_record("PLA:00FF00")))
        scan.spool = {"id": spool_id}
        plugin._handle_scan(scan)
        return scan

    def test_scanned_spool_weighed_on_the_bluetooth_scale(self):
        plugin, gcode = self.plugin()
        ble = self.scale(plugin)
        connected(ble.tracker)
        source = plugin._scale_source(object())          # a tag reader with no scale
        self.assertIs(source, ble)
        self.scan(plugin)
        ble.tracker.data(RENPHO_765)
        plugin._scale_tick(source)
        plugin._scale_tick(source)
        self.assertEqual(plugin.spoolman.measured, [(50, 765)])
        self.assertIn("NFC: weighed 765 g: 544 g left of SUNLU PLA Grass Green (#50)", gcode.info)
        self.assertEqual(plugin.get_status(0)["scale"]["source"], "bluetooth")

    def test_a_bridge_scale_comes_first(self):
        plugin, _ = self.plugin()
        self.scale(plugin)
        bridge = FakeBridgeWithScale(status(700))
        self.assertIs(plugin._scale_source(bridge), bridge)
        plugin._scale_bridge = FakeScaleReader(status(800))
        self.assertIs(plugin._scale_source(object()), plugin._scale_bridge)
        plugin._scale_bridge = None

    def test_started_only_with_an_adapter(self):
        plugin, _ = self.plugin()
        with mock.patch.object(klipper_plugin, "bluetooth_adapters", lambda: []):
            plugin._keep_bluetooth_scale()
        self.assertIsNone(plugin.ble_scale)
        with mock.patch.object(klipper_plugin, "bluetooth_adapters", lambda: ["hci0"]), \
                mock.patch.object(BluetoothScale, "start") as start:
            plugin._keep_bluetooth_scale()
        self.assertIsNotNone(plugin.ble_scale)
        self.assertEqual(start.call_count, 1)
        self.assertEqual(plugin.ble_scale.tracker.wanted, "ES-SNG01")

    def test_off_and_on(self):
        plugin, _ = self.plugin({"scale_bluetooth": "off"})
        with mock.patch.object(klipper_plugin, "bluetooth_adapters", lambda: ["hci0"]):
            plugin._keep_bluetooth_scale()
        self.assertIsNone(plugin.ble_scale)
        plugin, _ = self.plugin({"scale_bluetooth": "on"})
        with mock.patch.object(klipper_plugin, "bluetooth_adapters", lambda: []):
            plugin._keep_bluetooth_scale()
        out = plugin.ble_scale.scale_status()
        self.assertEqual(out["state"], "unavailable")
        self.assertIn("no Bluetooth adapter", out["error"])

    def test_name_from_config_saved_or_default(self):
        plugin, _ = self.plugin(record={"bluetooth_scale": "AiLink"})
        self.assertEqual(plugin._bluetooth_name(), ("AiLink", "saved"))
        plugin, _ = self.plugin({"scale_name": "My Scale"}, record={"bluetooth_scale": "AiLink"})
        self.assertEqual(plugin._bluetooth_name(), ("My Scale", "config"))
        plugin, _ = self.plugin()
        self.assertEqual(plugin._bluetooth_name(), ("ES-SNG01", "default"))
        # The kept pick comes in once Moonraker answers: the scale follows.
        ble = self.scale(plugin)
        ble._driver = FakeDriver()
        plugin._reader_record = {"bluetooth_scale": "AiLink"}
        plugin._keep_bluetooth_scale()
        self.assertEqual((ble.tracker.wanted, ble._driver.retargets), ("AiLink", 1))

    def test_page_picks_the_scale(self):
        plugin, _ = self.plugin()
        self.assertIn("not in use", plugin._choose_bluetooth_scale("AiLink"))
        ble = self.scale(plugin)
        self.assertEqual(plugin._run_scale_job(ble, "bluetooth", "AiLink"), "")
        self.assertEqual(plugin.reader_store.record, {"bluetooth_scale": "AiLink"})
        self.assertEqual(ble.tracker.wanted, "AiLink")
        self.assertEqual(plugin._run_scale_job(ble, "bluetooth", ""), "")
        self.assertEqual(plugin.reader_store.record, {})
        self.assertEqual(ble.tracker.wanted, "ES-SNG01")
        plugin.scale_name = "Fixed"
        self.assertIn("scale_name is set", plugin._run_scale_job(ble, "bluetooth", "AiLink"))

    def test_tare_goes_to_the_scale(self):
        plugin, _ = self.plugin()
        ble = self.scale(plugin)
        ble._driver = FakeDriver()
        connected(ble.tracker)
        plugin._scale_tick(ble)
        self.assertEqual(plugin._run_scale_job(ble, "tare", None), "")
        self.assertEqual(ble._driver.tares, 1)

    def test_jobs_without_a_tag_reader(self):
        plugin, _ = self.plugin()
        plugin._thread = object()
        plugin.reader_state = "searching"
        with self.assertRaises(Exception):
            plugin._queue_scale_job("tare", None, lambda r: None)
        self.scale(plugin)
        plugin._queue_scale_job("tare", None, lambda r: None)
        self.assertEqual(len(plugin._scale_jobs), 1)

    def test_idle_keeps_the_scale(self):
        plugin, _ = self.plugin()
        ble = self.scale(plugin)
        connected(ble.tracker)
        ble.tracker.data(RENPHO_765)
        plugin.IDLE_SCALE_EVERY = 0.01
        plugin._idle(0.05)
        self.assertEqual(plugin.scale.weight()[0], 765)

    def test_view_and_status(self):
        plugin, gcode = self.plugin()
        self.assertIsNone(plugin._bluetooth_view())
        plugin.platform.bluetooth_hint = lambda: "the Speeder Pad has Bluetooth only under the mainline kernel"
        view = plugin._bluetooth_view()
        self.assertEqual((view["available"], view["state"]), (False, "unavailable"))
        plugin.cmd_NFC_STATUS(FakeGcmd(gcode))
        self.assertIn("Bluetooth scale: the Speeder Pad has Bluetooth only under the mainline kernel",
                      gcode.info[-1])
        ble = self.scale(plugin)
        connected(ble.tracker)
        ble.tracker.data(RENPHO_765)
        plugin._scale_tick(ble)
        view = plugin._bluetooth_view()
        self.assertEqual((view["available"], view["used"], view["device"], view["name_from"]),
                         (True, True, "ES-SNG01", "default"))
        self.assertTrue(view["can_tare"])
        self.assertEqual(plugin._scale_view()["bluetooth"]["state"], "connected")
        plugin.cmd_NFC_STATUS(FakeGcmd(gcode))
        self.assertIn("Scale: ES-SNG01 connected, 765 g", gcode.info[-1])
        self.assertNotIn("Bluetooth scale", gcode.info[-1])
        # A bridge brings a scale: the Bluetooth one is shown as not used.
        plugin._scale_tick(FakeBridgeWithScale(status(700)))
        plugin.cmd_NFC_STATUS(FakeGcmd(gcode))
        self.assertIn("not used while a LaneTag Bridge brings a scale", gcode.info[-1])


if __name__ == "__main__":
    unittest.main()
