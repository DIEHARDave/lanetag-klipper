"""The reader search only opens ports that identify themselves (CCID readers,
LaneTag Bridges that name themselves); a reader behind a USB-serial chip is
named in the config or picked once (NFC_FIND_READER / the ports endpoint)
and kept in Moonraker's database. An install from before 0.15 gets the old
search once and keeps what it finds."""

import unittest
from unittest import mock

import helpers  # noqa: F401  (puts python/ on sys.path)
from lanetag import reader_store
from lanetag.readers import detect

from test_plugin import make_plugin

PORTS = [("/dev/ttyUSB0", "1a86", "7523", "USB Serial"),
         ("/dev/ttyACM0", "303a", "4001", "LaneTag Bridge"),
         ("/dev/ttyACM1", "303a", "1001", "USB JTAG/serial debug unit"),
         ("/dev/ttyACM2", "1d50", "614e", "rp2040"),
         ("/dev/ttyACM3", "2e8a", "000a", "LaneTag Hub")]


def candidates(generic=False, excluded=()):
    with mock.patch.object(detect, "usb_serial_ports", lambda: list(PORTS)), \
            mock.patch.object(detect, "usb_ports", lambda: []), \
            mock.patch("os.path.realpath", lambda p: p):
        detect._HELD.clear()
        return detect.candidate_ports("", list(excluded), set(), 1000., generic=generic)


class SearchTest(unittest.TestCase):
    def test_only_named_bridges_without_generic(self):
        self.assertEqual(candidates(), ["/dev/ttyACM0"])

    def test_generic_adds_known_usb_serial_chips(self):
        self.assertEqual(candidates(generic=True),
                         ["/dev/ttyUSB0", "/dev/ttyACM0", "/dev/ttyACM1"])

    def test_klipper_mcu_never(self):
        self.assertNotIn("/dev/ttyACM2", candidates(generic=True))

    def test_lanetag_hub_never(self):
        self.assertNotIn("/dev/ttyACM3", candidates(generic=True))

    def test_named_bridge(self):
        self.assertTrue(detect.named_bridge("LaneTag Bridge 0.3.0"))
        self.assertFalse(detect.named_bridge("USB JTAG/serial debug unit"))
        self.assertFalse(detect.named_bridge(None))

    def test_list_ports_marks_each_port(self):
        with mock.patch.object(detect, "usb_serial_ports", lambda: list(PORTS)), \
                mock.patch.object(detect, "usb_ports", lambda: []), \
                mock.patch.object(detect, "stable_path", lambda p: p), \
                mock.patch("os.path.realpath", lambda p: p):
            ports = detect.list_ports(["/dev/ttyACM1"], in_use={"/dev/ttyUSB0"})
            unnamed = detect.unnamed_ports(["/dev/ttyACM1"])
        by_path = dict((p["path"], p) for p in ports)
        self.assertTrue(by_path["/dev/ttyACM0"]["auto"])
        self.assertTrue(by_path["/dev/ttyUSB0"]["in_use"])
        self.assertTrue(by_path["/dev/ttyACM1"]["excluded"])
        self.assertTrue(by_path["/dev/ttyACM2"]["excluded"])
        self.assertTrue(by_path["/dev/ttyACM3"]["excluded"])
        self.assertEqual(unnamed, ["/dev/ttyUSB0"])

    def test_stable_path_prefers_by_id(self):
        links = {"/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0": "/dev/ttyUSB0"}
        with mock.patch("os.listdir", lambda d: [n.rsplit("/", 1)[1] for n in links]), \
                mock.patch("os.path.realpath", lambda p: links.get(p, p)):
            self.assertEqual(detect.stable_path("/dev/ttyUSB0"),
                             "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0")
            self.assertEqual(detect.stable_path("/dev/ttyUSB1"), "/dev/ttyUSB1")
        self.assertEqual(detect.stable_path("usb:1-1.2"), "usb:1-1.2")


class UsbPortTest(unittest.TestCase):
    """Without udev's by-id links (Zmod), a port is kept by its USB
    interface and found again on whatever tty it gets."""

    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.sys_tty = os.path.join(self.tmp.name, "tty")
        base = os.path.join(self.tmp.name, "devices", "usb1", "1-1", "1-1.2", "1-1.2:1.0")
        os.makedirs(os.path.join(base, "ttyUSB3"))
        os.makedirs(os.path.join(self.tmp.name, "devices", "usb1", "1-1", "1-1.4", "1-1.4:1.0"))
        os.makedirs(os.path.join(self.sys_tty, "ttyUSB3"))
        os.makedirs(os.path.join(self.sys_tty, "ttyACM0"))
        os.symlink(os.path.join(base, "ttyUSB3"), os.path.join(self.sys_tty, "ttyUSB3", "device"))
        os.symlink(os.path.join(self.tmp.name, "devices", "usb1", "1-1", "1-1.4", "1-1.4:1.0"),
                   os.path.join(self.sys_tty, "ttyACM0", "device"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_interface_of_usb_serial_and_acm(self):
        self.assertEqual(detect.usb_interface("/dev/ttyUSB3", self.sys_tty), "1-1.2:1.0")
        self.assertEqual(detect.usb_interface("/dev/ttyACM0", self.sys_tty), "1-1.4:1.0")
        self.assertIsNone(detect.usb_interface("/dev/ttyS4", self.sys_tty))

    def test_stable_path_without_by_id(self):
        with mock.patch("os.listdir", side_effect=OSError):
            self.assertEqual(detect.stable_path("/dev/ttyUSB3", self.sys_tty), "usbport:1-1.2:1.0")
            self.assertEqual(detect.stable_path("/dev/ttyS4", self.sys_tty), "/dev/ttyS4")

    def test_resolve(self):
        with mock.patch("glob.glob", lambda pat: {"/dev/ttyUSB*": ["/dev/ttyUSB3"],
                                                  "/dev/ttyACM*": ["/dev/ttyACM0"]}[pat]):
            self.assertEqual(detect.resolve_port("usbport:1-1.4:1.0", self.sys_tty), "/dev/ttyACM0")
            self.assertEqual(detect.resolve_port("usbport:1-1.9:1.0", self.sys_tty), "")
        self.assertEqual(detect.resolve_port("/dev/ttyUSB0"), "/dev/ttyUSB0")

    def test_unplugged_kept_port_gives_no_candidate(self):
        with mock.patch.object(detect, "resolve_port", lambda d: ""):
            self.assertEqual(detect.candidate_ports("usbport:1-1.9:1.0", []), [])


class OldInstallTest(unittest.TestCase):
    def test_signs(self):
        self.assertTrue(reader_store.old_install({"lanetag_slot1_spool": 3}, ()))
        self.assertTrue(reader_store.old_install({"ff_nfc_slot1_spool": 3}, ()))
        self.assertTrue(reader_store.old_install({}, ["lanetag_pa"]))
        self.assertFalse(reader_store.old_install({"print_autopa": 1}, ["moonraker", "lanetag_klipper"]))


class FakeStore(object):
    def __init__(self, record=None, namespaces=(), fail=False):
        self.record = dict(record or {})
        self.saved = []
        self._namespaces = list(namespaces)
        self.fail = fail

    def load(self):
        if self.fail:
            raise reader_store.StoreError("down")
        return dict(self.record)

    def save(self, record):
        if self.fail:
            raise reader_store.StoreError("down")
        self.record = dict(record)
        self.saved.append(dict(record))

    def namespaces(self):
        return self._namespaces


class FakeReader(object):
    def __init__(self, path):
        self.path = path
        self.closed = False

    def describe(self):
        return "PN532 v1.6 on %s" % self.path

    def close(self):
        self.closed = True


class PluginTest(unittest.TestCase):
    def setUp(self):
        self.plugin, self.gcode, _ = make_plugin()
        self.plugin._post = lambda callback, *args: callback(*args)
        self.plugin._printing = lambda: False

    def load(self, store, old=False):
        self.plugin.reader_store = store
        self.plugin._old_install = old
        self.plugin._reader_record = None
        self.plugin._load_reader_record()

    def test_old_install_gets_one_search(self):
        self.load(FakeStore(), old=True)
        self.assertTrue(self.plugin._first_search("search"))
        self.assertTrue(self.plugin._first_search("scale_search"))
        self.plugin._save_reader_record(search="done", device="/dev/serial/by-id/x")
        self.assertFalse(self.plugin._first_search("search"))
        self.assertEqual(self.plugin._reader_device(), "/dev/serial/by-id/x")

    def test_old_install_found_through_moonraker_namespaces(self):
        self.load(FakeStore(namespaces=["lanetag_pa"]))
        self.assertTrue(self.plugin._first_search("search"))

    def test_new_install_is_strict(self):
        self.load(FakeStore(namespaces=["moonraker"]))
        self.assertFalse(self.plugin._first_search("search"))

    def test_no_search_before_moonraker_answers(self):
        self.load(FakeStore(fail=True), old=True)
        self.assertIsNone(self.plugin._reader_record)
        self.assertFalse(self.plugin._first_search("search"))

    def test_config_device_wins(self):
        self.load(FakeStore({"device": "/dev/ttyUSB9"}))
        self.assertEqual(self.plugin._reader_device(), "/dev/ttyUSB9")
        self.plugin.device = "/dev/ttyUSB0"
        self.assertEqual(self.plugin._reader_device(), "/dev/ttyUSB0")
        with self.assertRaises(Exception):
            self.plugin._queue_find("/dev/ttyUSB1", "reader", False)

    def test_find_job_opens_and_keeps_the_port(self):
        store = FakeStore()
        self.load(store)
        old = FakeReader("/dev/ttyACM0")
        new = FakeReader("/dev/ttyUSB0")
        self.plugin._queue_find("/dev/ttyUSB0", "reader", False)
        with mock.patch("lanetag.klipper_plugin.open_reader", lambda *a, **kw: new), \
                mock.patch("lanetag.klipper_plugin.stable_path", lambda p: "/dev/serial/by-id/pn532"):
            reader = self.plugin._run_find_job(old)
        self.assertIs(reader, new)
        self.assertTrue(old.closed)
        self.assertEqual(store.record, {"device": "/dev/serial/by-id/pn532", "search": "done"})
        self.assertEqual(self.plugin.find_job["state"], "done")

    def test_find_job_failure_keeps_the_reader(self):
        store = FakeStore()
        self.load(store)
        old = FakeReader("/dev/ttyACM0")

        def nothing(*a, **kw):
            from lanetag.readers.base import ReaderError
            raise ReaderError("no NFC reader found")
        self.plugin._queue_find("/dev/ttyUSB0", "reader", False)
        with mock.patch("lanetag.klipper_plugin.open_reader", nothing):
            reader = self.plugin._run_find_job(old)
        self.assertIs(reader, old)
        self.assertFalse(old.closed)
        self.assertEqual(store.saved, [])
        self.assertEqual(self.plugin.find_job["state"], "failed")

    def test_forget_closes_the_reader(self):
        store = FakeStore({"device": "/dev/ttyUSB0", "search": "done"})
        self.load(store)
        old = FakeReader("/dev/ttyUSB0")
        self.plugin._queue_find("", "reader", True)
        self.assertIsNone(self.plugin._run_find_job(old))
        self.assertTrue(old.closed)
        self.assertEqual(store.record, {"search": "done"})

    def test_plain_tty_kept_port_is_restated(self):
        store = FakeStore({"device": "/dev/ttyUSB0", "search": "done"})
        self.load(store)
        with mock.patch("lanetag.klipper_plugin.stable_path", lambda p: "usbport:1-1.2:1.0"):
            self.plugin._restate_kept("device", "/dev/ttyUSB0")
            self.assertEqual(store.record["device"], "usbport:1-1.2:1.0")
            n = len(store.saved)
            self.plugin._restate_kept("device", "/dev/ttyUSB0")
        self.assertEqual(len(store.saved), n)

    def test_hint_leaves_out_the_kept_scale_bridge(self):
        self.load(FakeStore({"scale_device": "/dev/ttyACM0"}))
        with mock.patch("lanetag.klipper_plugin.unnamed_ports",
                        lambda ex: [p for p in ("/dev/ttyACM0", "/dev/ttyUSB0") if p not in ex]):
            hint = self.plugin._unnamed_hint()
        self.assertIn("/dev/ttyUSB0", hint)
        self.assertNotIn("/dev/ttyACM0", hint)

    def test_one_job_at_a_time_and_not_while_printing(self):
        self.load(FakeStore())
        self.plugin._queue_find("/dev/ttyUSB0", "reader", False)
        with self.assertRaises(Exception):
            self.plugin._queue_find("/dev/ttyUSB1", "reader", False)
        self.plugin.find_job = None
        self.plugin._printing = lambda: True
        with self.assertRaises(Exception):
            self.plugin._queue_find("/dev/ttyUSB1", "reader", False)


if __name__ == "__main__":
    unittest.main()
