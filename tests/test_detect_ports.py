"""Reader autodetect leaves other devices' ports alone: a port another
Klipper module or program has open (AFC's ACE with serial_port: auto), and
ports the config names, are never probed."""

import os
import tempfile
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts python/ on sys.path)
from lanetag import klipper_plugin
from lanetag.readers import detect

PORTS = [("/dev/ttyACM0", "1a86", "55d4", "ACE"), ("/dev/ttyUSB0", "1a86", "7523", "USB Serial")]


class InUseTest(unittest.TestCase):
    def setUp(self):
        detect._HELD.clear()

    def candidates(self, in_use, excluded=(), now=1000.):
        with mock.patch.object(detect, "usb_serial_ports", lambda: list(PORTS)), \
                mock.patch.object(detect, "usb_ports", lambda: []), \
                mock.patch("os.path.realpath", lambda p: p):
            return detect.candidate_ports("", list(excluded), in_use, now, generic=True)

    def test_port_open_elsewhere_skipped(self):
        self.assertEqual(self.candidates({"/dev/ttyACM0"}), ["/dev/ttyUSB0"])

    def test_held_port_stays_skipped_through_a_reconnect(self):
        self.candidates({"/dev/ttyACM0"}, now=1000.)
        # The ACE dropped: its port is closed for a moment.
        self.assertEqual(self.candidates(set(), now=1030.), ["/dev/ttyUSB0"])
        # Closed for longer than the grace: probed again (a stale owner).
        self.assertEqual(self.candidates(set(), now=1000. + detect.HELD_GRACE),
                         ["/dev/ttyACM0", "/dev/ttyUSB0"])

    def test_another_device_on_that_port_is_probed(self):
        self.candidates({"/dev/ttyACM0"})
        global PORTS
        saved = PORTS[:]
        PORTS[0] = ("/dev/ttyACM0", "303a", "1001", "LaneTag Bridge")
        try:
            self.assertEqual(self.candidates(set()), ["/dev/ttyACM0", "/dev/ttyUSB0"])
        finally:
            PORTS[:] = saved

    def test_our_own_ports_are_not_marked_held(self):
        # The open scale bridge is ours (excluded), not someone else's.
        self.assertEqual(self.candidates({"/dev/ttyACM0"}, ["/dev/ttyACM0"]), ["/dev/ttyUSB0"])
        self.assertEqual(self.candidates(set()), ["/dev/ttyACM0", "/dev/ttyUSB0"])

    def test_named_device_is_used_as_is(self):
        with mock.patch.object(detect, "usb_serial_ports", lambda: list(PORTS)):
            self.assertEqual(detect.candidate_ports("/dev/ttyACM0", [], {"/dev/ttyACM0"}),
                             ["/dev/ttyACM0"])

    def test_ports_in_use_reads_proc(self):
        with tempfile.TemporaryDirectory() as proc:
            for pid, links in (("12", {"3": "/dev/ttyACM0", "4": "/tmp/x"}), ("13", {"0": "/dev/null"})):
                os.makedirs(os.path.join(proc, pid, "fd"))
                for fd, target in links.items():
                    os.symlink(target, os.path.join(proc, pid, "fd", fd))
            os.makedirs(os.path.join(proc, "self_not_a_pid"))
            self.assertEqual(detect.ports_in_use(proc), {"/dev/ttyACM0"})


class FakeFileConfig(object):
    def __init__(self, sections):
        self._sections = sections

    def sections(self):
        return list(self._sections)

    def options(self, section):
        return list(self._sections[section])

    def get(self, section, option):
        return self._sections[section][option]


class ConfigPortsTest(unittest.TestCase):
    def test_other_sections_ports(self):
        class Config(object):
            fileconfig = FakeFileConfig({
                "AFC_ACE ace": {"serial_port": "/dev/serial/by-id/usb-ACE-if00"},
                "AFC_ACE other": {"serial_port": "auto"},
                "mmu": {"serial": "/dev/ttyACM1"},
                "lanetag_klipper": {"device": "/dev/ttyUSB0"},
                "printer": {"kinematics": "corexy"},
            })

            def get_name(self):
                return "lanetag_klipper"

        self.assertEqual(sorted(klipper_plugin.LaneTagKlipper._config_ports(Config())),
                         ["/dev/serial/by-id/usb-ACE-if00", "/dev/ttyACM1"])

    def test_no_fileconfig(self):
        self.assertEqual(klipper_plugin.LaneTagKlipper._config_ports(object()), [])


if __name__ == "__main__":
    unittest.main()
