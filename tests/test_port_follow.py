"""A reader (or scale bridge) kept by its USB socket (usbport:, on systems
without /dev/serial/by-id such as Zmod) that is moved to another socket is
followed there: when nothing is left in the kept socket and exactly one free
port has the same device (USB vendor, product, product name). Two alike
devices, a port in use or one the config names are never guessed at."""

import unittest
from unittest import mock

import helpers  # noqa: F401  (puts python/ on sys.path)
from lanetag.readers import detect
from lanetag.readers.base import ReaderError

from test_find_reader import FakeReader, FakeStore
from test_plugin import make_plugin

CH340 = {"vid": "1a86", "pid": "7523", "product": "USB Serial"}
KEPT = "usbport:1-1.1.4.4:1.0"          # the old socket, behind a hub now gone
STABLE = {"/dev/ttyUSB0": "usbport:1-1.1:1.0",
          "/dev/ttyUSB1": "usbport:1-1.3:1.0",
          "/dev/ttyACM0": "usbport:1-1.4:1.0"}


def moved(ports, kept=KEPT, usb_id=CH340, excluded=(), in_use=(), plugged=()):
    """moved_ports over fake ports; plugged: usbport: names with a tty."""
    def resolve(device):
        if not device.startswith(detect.USBPORT):
            return device
        return next((p for p, s in STABLE.items() if s == device and s in plugged), "")
    with mock.patch.object(detect, "usb_serial_ports", lambda: list(ports)), \
            mock.patch.object(detect, "usb_ports", lambda: []), \
            mock.patch.object(detect, "stable_path", lambda p: STABLE.get(p, p)), \
            mock.patch.object(detect, "resolve_port", resolve), \
            mock.patch("os.path.realpath", lambda p: p):
        return detect.moved_ports(kept, usb_id, list(excluded), set(in_use))


PN532 = ("/dev/ttyUSB0", "1a86", "7523", "USB Serial")
OTHER_CH340 = ("/dev/ttyUSB1", "1a86", "7523", "USB Serial")
BRIDGE = ("/dev/ttyACM0", "303a", "1001", "USB JTAG/serial debug unit")


class MovedPortsTest(unittest.TestCase):
    def test_the_one_alike_port_on_another_socket(self):
        self.assertEqual(moved([PN532, BRIDGE]), ["usbport:1-1.1:1.0"])

    def test_two_alike_ports_are_both_named(self):
        self.assertEqual(moved([PN532, OTHER_CH340, BRIDGE]),
                         ["usbport:1-1.1:1.0", "usbport:1-1.3:1.0"])

    def test_another_product_name_is_not_it(self):
        self.assertEqual(moved([("/dev/ttyUSB0", "1a86", "7523", "CH340 display")]), [])

    def test_product_name_unknown_matches_on_ids(self):
        self.assertEqual(moved([PN532], usb_id=dict(CH340, product="")), ["usbport:1-1.1:1.0"])

    def test_port_open_elsewhere_or_named_in_config_is_never_named(self):
        self.assertEqual(moved([PN532], in_use={"/dev/ttyUSB0"}), [])
        self.assertEqual(moved([PN532], excluded=["/dev/ttyUSB0"]), [])

    def test_nothing_when_the_kept_socket_still_has_a_tty(self):
        self.assertEqual(moved([PN532, OTHER_CH340], kept="usbport:1-1.3:1.0",
                               plugged={"usbport:1-1.3:1.0"}), [])

    def test_nothing_without_the_kept_device(self):
        self.assertEqual(moved([PN532], usb_id=None), [])

    def test_only_usbport_names_are_followed(self):
        self.assertEqual(moved([PN532], kept="/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"), [])

    def test_port_usb_id(self):
        with mock.patch.object(detect, "usb_serial_ports", lambda: [PN532, BRIDGE]), \
                mock.patch("os.path.realpath", lambda p: p):
            self.assertEqual(detect.port_usb_id("/dev/ttyUSB0"), CH340)
            self.assertIsNone(detect.port_usb_id("/dev/ttyUSB7"))
            self.assertIsNone(detect.port_usb_id(""))


class PluginFollowTest(unittest.TestCase):
    def setUp(self):
        self.plugin, self.gcode, _ = make_plugin()
        self.plugin._post = lambda callback, *args: callback(*args)
        self.patches = [
            mock.patch("lanetag.klipper_plugin.port_usb_id",
                       lambda path: dict(CH340) if path == "/dev/ttyUSB0" else None),
            mock.patch("lanetag.klipper_plugin.resolve_port",
                       lambda d: "/dev/ttyUSB0" if d == "usbport:1-1.1:1.0" else
                       ("" if d.startswith("usbport:") else d)),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def load(self, record):
        self.store = FakeStore(record)
        self.plugin.reader_store = self.store
        self.plugin._reader_record = None
        self.plugin._load_reader_record()

    # What is kept with a usbport: port --------------------------------------

    def test_a_kept_usbport_port_keeps_its_device(self):
        self.load({})
        self.plugin._save_reader_record(device="usbport:1-1.1:1.0", search="done")
        self.assertEqual(self.store.record["device_usb"], CH340)

    def test_unplugged_port_kept_again_keeps_its_device(self):
        self.load({"device": KEPT, "device_usb": CH340})
        self.plugin._save_reader_record(device=KEPT)
        self.assertEqual(self.store.record["device_usb"], CH340)

    def test_forget_drops_the_device_and_by_id_keeps_none(self):
        self.load({"device": "usbport:1-1.1:1.0", "device_usb": CH340})
        self.plugin._save_reader_record(device=None)
        self.assertNotIn("device_usb", self.store.record)
        self.plugin._save_reader_record(device="/dev/serial/by-id/usb-x")
        self.assertNotIn("device_usb", self.store.record)

    def test_port_kept_before_0_16_gets_its_device_when_opened(self):
        self.load({"device": "usbport:1-1.1:1.0", "search": "done"})
        self.plugin._restate_kept("device", "/dev/ttyUSB0")
        self.assertEqual(self.store.record["device_usb"], CH340)
        n = len(self.store.saved)
        self.plugin._restate_kept("device", "/dev/ttyUSB0")
        self.assertEqual(len(self.store.saved), n)

    # Following the reader ---------------------------------------------------

    def follow(self, ports, opened):
        calls = []

        def open_reader(kind, device, *a, **kw):
            calls.append(device)
            if isinstance(opened, Exception):
                raise opened
            return opened
        with mock.patch("lanetag.klipper_plugin.moved_ports", lambda kept, usb, ex: list(ports)), \
                mock.patch("lanetag.klipper_plugin.open_reader", open_reader):
            return self.plugin._open_moved_reader(), calls

    def test_moved_reader_is_followed_and_kept(self):
        self.load({"device": KEPT, "device_usb": CH340, "search": "done"})
        reader, calls = self.follow(["usbport:1-1.1:1.0"], FakeReader("/dev/ttyUSB0"))
        self.assertIsNotNone(reader)
        self.assertEqual(calls, ["usbport:1-1.1:1.0"])
        self.assertEqual(self.store.record["device"], "usbport:1-1.1:1.0")
        self.assertEqual(self.store.record["device_usb"], CH340)
        self.assertIn("NFC: PN532 v1.6 on /dev/ttyUSB0 moved to another USB socket,"
                      " kept as usbport:1-1.1:1.0", self.gcode.info)

    def test_not_the_reader_is_left_alone_after_one_try(self):
        self.load({"device": KEPT, "device_usb": CH340, "search": "done"})
        reader, calls = self.follow(["usbport:1-1.1:1.0"], ReaderError("no NFC reader found"))
        self.assertIsNone(reader)
        self.assertEqual(self.store.record["device"], KEPT)
        reader, calls = self.follow(["usbport:1-1.1:1.0"], FakeReader("/dev/ttyUSB0"))
        self.assertIsNone(reader)
        self.assertEqual(calls, [])

    def test_two_alike_readers_are_not_guessed(self):
        self.load({"device": KEPT, "device_usb": CH340, "search": "done"})
        both = ["usbport:1-1.1:1.0", "usbport:1-1.3:1.0"]
        reader, calls = self.follow(both, FakeReader("/dev/ttyUSB0"))
        self.assertIsNone(reader)
        self.assertEqual(calls, [])
        with mock.patch("lanetag.klipper_plugin.moved_ports", lambda kept, usb, ex: list(both)):
            hint = self.plugin._moved_hint()
        self.assertIn("nothing is plugged in at its kept port %s" % KEPT, hint)
        self.assertIn("usbport:1-1.1:1.0, usbport:1-1.3:1.0", hint)
        self.assertIn("NFC_FIND_READER", hint)

    def test_hint_for_an_empty_kept_port(self):
        self.load({"device": KEPT, "search": "done"})
        with mock.patch("lanetag.klipper_plugin.moved_ports", lambda kept, usb, ex: []):
            hint = self.plugin._moved_hint()
        self.assertIn("nothing is plugged in at its kept port %s (moved to another USB socket?" % KEPT, hint)
        self.load({"device": "usbport:1-1.1:1.0", "search": "done"})
        self.assertEqual(self.plugin._moved_hint(), "")

    def test_a_port_the_config_names_is_never_followed(self):
        self.load({"device": KEPT, "device_usb": CH340})
        self.plugin.device = KEPT
        reader, calls = self.follow(["usbport:1-1.1:1.0"], FakeReader("/dev/ttyUSB0"))
        self.assertIsNone(reader)
        self.assertEqual(calls, [])
        self.assertEqual(self.plugin._moved_hint(), "")

    def test_the_kept_scale_bridge_is_not_taken_for_the_reader(self):
        self.load({"device": KEPT, "device_usb": CH340, "scale_device": "usbport:1-1.3:1.0"})
        seen = []
        with mock.patch("lanetag.klipper_plugin.moved_ports",
                        lambda kept, usb, ex: seen.append(list(ex)) or []):
            self.plugin._moved_candidates("device")
        self.assertIn("usbport:1-1.3:1.0", seen[0])

    # Following the scale bridge ---------------------------------------------

    def arrange(self, bridge):
        reader = FakeReader("/dev/ttyUSB0")
        opened = []

        def open_scale_bridge(device, *a, **kw):
            opened.append(device)
            return bridge
        with mock.patch("lanetag.klipper_plugin.moved_ports",
                        lambda kept, usb, ex: ["usbport:1-1.3:1.0"] if kept.endswith("4.1:1.0") else []), \
                mock.patch("lanetag.klipper_plugin.open_scale_bridge", open_scale_bridge):
            self.plugin._scale_search_at = 0.
            self.plugin._arrange_scale(reader)
        return opened

    def test_moved_scale_bridge_is_followed(self):
        self.load({"device": "usbport:1-1.1:1.0", "scale_device": "usbport:1-1.1.4.1:1.0",
                   "scale_device_usb": {"vid": "303a", "pid": "1001", "product": "x"}})
        opened = self.arrange(FakeReader("/dev/ttyACM0"))
        self.assertEqual(opened, ["usbport:1-1.3:1.0"])
        self.assertEqual(self.store.record["scale_device"], "usbport:1-1.3:1.0")
        self.assertTrue(any("the scale bridge (PN532 v1.6 on /dev/ttyACM0) moved" in m
                            for m in self.gcode.info))

    def test_not_the_scale_bridge_is_left_alone_after_one_try(self):
        self.load({"device": "usbport:1-1.1:1.0", "scale_device": "usbport:1-1.1.4.1:1.0",
                   "scale_device_usb": {"vid": "303a", "pid": "1001", "product": "x"}})
        self.assertEqual(self.arrange(None), ["usbport:1-1.3:1.0"])
        self.assertEqual(self.store.record["scale_device"], "usbport:1-1.1.4.1:1.0")
        # Next time the kept port is tried as before, not the other socket.
        self.assertEqual(self.arrange(None), ["usbport:1-1.1.4.1:1.0"])


if __name__ == "__main__":
    unittest.main()
