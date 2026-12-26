"""The "flsun" platform (FLSUN T1): the klipper platform plus the T1's
mainboard guard. Ported from FLSUN_NFC's tests."""
import unittest

import test_klipper_platform as base
from lanetag import klipper_plugin
from lanetag.platforms import flsun as platform


def make_plugin(options=None):
    gcode, webhooks = base.FakeGcode(), base.FakeWebhooks()
    objects = {"gcode": gcode, "webhooks": webhooks,
               "filament_switch_sensor filament_sensor": base.FakeSensor()}
    printer = base.FakePrinter(objects)
    options = dict({"lane_data": False, "spoolman": False}, **(options or {}))
    plugin = klipper_plugin.load_config(base.FakeConfig(printer, options), "flsun")
    plugin.platform.ready()
    return plugin, gcode, webhooks


class FlsunPlatformTest(unittest.TestCase):
    def fake_ports(self, links):
        """links: the /dev/serial names that exist, each to the device it
        resolves to."""
        originals = (platform.usb_serial_ports, platform.os.path.exists, platform.os.path.realpath)
        platform.usb_serial_ports = lambda: [("/dev/ttyUSB0", "1a86", "7523", "USB Serial"),
                                             ("/dev/ttyUSB1", "1a86", "7523", "USB Serial"),
                                             ("/dev/ttyUSB2", "10c4", "ea60", "CP2102")]
        platform.os.path.exists = lambda path: path in links
        platform.os.path.realpath = lambda path: links.get(path, path)

        def restore():
            platform.usb_serial_ports, platform.os.path.exists, platform.os.path.realpath = originals
        self.addCleanup(restore)

    def test_only_the_mainboard_port_is_excluded(self):
        # T1: the udev rule keeps the shared by-id name on the mainboard.
        t1 = platform.MAINBOARD_PATHS[0]
        plugin, _, _ = make_plugin()
        self.fake_ports({t1: "/dev/ttyUSB0", platform.MAINBOARD_ID: "/dev/ttyUSB0"})
        self.assertEqual(list(plugin.excluded_ports), [t1, platform.MAINBOARD_ID])

    def test_reader_holding_the_by_id_name_stays(self):
        # V400: no udev rule, so a CH340 reader can take the by-id name.
        v400 = platform.MAINBOARD_PATHS[1]
        plugin, _, _ = make_plugin()
        self.fake_ports({v400: "/dev/ttyUSB0", platform.MAINBOARD_ID: "/dev/ttyUSB1"})
        self.assertEqual(list(plugin.excluded_ports), [v400])

    def test_v400_mainboard_in_another_port(self):
        # Klipper's [mcu] names 1.3; a reader sits in 1.4, the usual port.
        usual = platform.MAINBOARD_PATHS[1]
        used = usual.replace(":1.4:", ":1.3:")
        plugin, _, _ = make_plugin()
        list.append(plugin.excluded_ports, used)
        self.fake_ports({used: "/dev/ttyUSB0", usual: "/dev/ttyUSB1",
                         platform.MAINBOARD_ID: "/dev/ttyUSB1"})
        self.assertEqual(list(plugin.excluded_ports), [used])

    def test_unknown_layout_excludes_every_ch340(self):
        plugin, _, _ = make_plugin()
        self.fake_ports({})
        self.assertEqual(list(plugin.excluded_ports), ["/dev/ttyUSB0", "/dev/ttyUSB1"])

    def test_named_device_is_not_excluded(self):
        plugin, _, _ = make_plugin({"device": "/dev/ttyUSB1"})
        self.assertEqual(list(plugin.excluded_ports), [])

    def test_one_toolhead_like_the_klipper_platform(self):
        plugin, gcode, webhooks = make_plugin()
        plugin._write_lane_data = lambda slot, info: None
        scan = plugin._process(base.text_tag("PETG:00FF00"))
        self.assertEqual(plugin._handle_scan(scan), "assigned")
        self.assertEqual(webhooks.calls, [("spoolman_set_active_spool", {"spool_id": None})])
        self.assertEqual(plugin.platform.name, "flsun")

    # --- pressure advance ------------------------------------------------------

    def test_pa_key_is_t1(self):
        plugin, _, _ = make_plugin({"pa_override": True})
        pa = plugin.pressure_advance
        self.assertEqual(pa.key, "t1")
        self.assertEqual(pa.field, "pa_t1_04")
        self.assertEqual(pa.field_name(0), "PA: T1 0.4")

    def test_head_spool_is_the_active_spool(self):
        plugin, _, _ = make_plugin({"pa_override": True})
        p = plugin.platform
        self.assertEqual(p.pa_heads(), [0])
        self.assertIsNone(p.pa_auto_value(0))
        self.assertIsNone(p.pa_head_spool(0))
        p._active_spool_read(True, 38)
        self.assertEqual(p.pa_head_spool(0), 38)
        self.assertIsNone(p.pa_head_spool(1))
        p._active_spool_read(False, None)       # Moonraker unreachable: keep the last one
        self.assertEqual(p.pa_head_spool(0), 38)

    def test_scan_sets_the_head_spool_at_once(self):
        plugin, _, _ = make_plugin({"pa_override": True})
        plugin._write_lane_data = lambda slot, info: None
        scan = plugin._process(base.text_tag("PLA:112233"))
        scan.spool = {"id": 20, "remaining_weight": 500, "extra": {}, "tags": [],
                      "filament": {"material": "PLA", "color_hex": "112233"}}
        plugin.bind_card_uid = False
        plugin._handle_scan(scan)
        self.assertEqual(plugin.platform.pa_head_spool(0), 20)

    def test_poll_reads_moonraker(self):
        plugin, gcode, _ = make_plugin({"pa_override": True, "pa_store": "spoolman"})
        p = plugin.platform
        self.assertIsNone(p._spool_timer)          # started by pa_activate
        p.pa_activate(plugin.pressure_advance)
        self.assertIsNotNone(p._spool_timer)
        original = base.platform.read_active_spool
        base.platform.read_active_spool = lambda url: 55
        self.addCleanup(setattr, base.platform, "read_active_spool", original)
        threads = []
        original_thread = base.platform.threading.Thread

        class Inline(object):
            def __init__(self, target, name=None):
                self.target, self.daemon = target, False

            def start(self):
                threads.append(self)
                self.target()
        base.platform.threading.Thread = Inline
        self.addCleanup(setattr, base.platform.threading, "Thread", original_thread)
        self.assertEqual(p._poll_active_spool(100.), 100. + base.platform.ACTIVE_SPOOL_POLL)
        self.assertEqual(len(threads), 1)
        self.assertEqual(p.pa_head_spool(0), 55)

    def test_no_poll_without_pa(self):
        plugin, _, _ = make_plugin()
        self.assertIsNone(plugin.platform._spool_timer)

    def test_override_uses_the_active_spools_value(self):
        plugin, gcode, _ = make_plugin({"pa_override": True, "pa_store": "spoolman"})
        pa = plugin.pressure_advance
        sent = []
        gcode.commands["SET_PRESSURE_ADVANCE"] = lambda gcmd: sent.append(gcmd)
        pa.start_override()
        plugin.platform._active_spool_read(True, 38)
        pa._cache[38] = {"extra": {"pa_t1_04": "0.031"}, "title": "PLA Black"}
        value, source = pa.choose(0, 0.04)
        self.assertEqual(value, 0.031)
        self.assertIn("pa_t1_04", source)


if __name__ == "__main__":
    unittest.main()
