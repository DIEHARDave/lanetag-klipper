"""An unplugged USB-serial reader, played by a pseudo terminal that closes."""

import os
import pty
import unittest

import helpers  # noqa: F401  (sets sys.path)

from lanetag.readers import pn532
from lanetag.transport.serial_port import SerialError, SerialPort


class UnpluggedTest(unittest.TestCase):
    def setUp(self):
        master, slave = pty.openpty()
        self.port = SerialPort(os.ttyname(slave), 115200)
        self.port.open()
        self.addCleanup(self.port.close)
        self.port.flush_input()
        os.close(slave)
        os.close(master)

    def test_flush_says_the_port_is_gone(self):
        self.assertRaises(SerialError, self.port.flush_input)

    def test_pn532_command_is_a_lost_link(self):
        chip = pn532.Pn532(self.port)
        self.assertRaises(pn532.Pn532LinkError, chip.command, 0x02)


if __name__ == "__main__":
    unittest.main()
