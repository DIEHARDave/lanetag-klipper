"""Bluetooth kitchen scales' weight frames (scale_frames.py): the frames
LaneTag's own decoder test checks (tools/scale/test_scale_frames.cpp),
from ha-renpho-food-scale's and SpoolKid's captures, with the grams the
scales' displays showed."""

import binascii
import os
import sys
import unittest

# Run as a file too (Kiln's tools/check_plugin.py does): the package is in
# python/
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "python"))

from lanetag import scale_frames as sf  # noqa: E402


def frame(hex_text):
    return sf.decode(binascii.unhexlify(hex_text))


class DecodeTest(unittest.TestCase):
    def weight(self, hex_text, family, grams, settled, mask=0):
        f = frame(hex_text)
        self.assertIsNotNone(f, hex_text)
        self.assertEqual(f.family, family, hex_text)
        self.assertEqual(f.value ^ mask if f.masked else f.value, grams, hex_text)
        self.assertEqual(f.settled, settled, hex_text)

    def nothing(self, hex_text):
        self.assertIsNone(frame(hex_text), hex_text)

    def test_renpho(self):
        self.weight("55AA100004000000AABD", sf.RENPHO, 170, True)
        self.weight("55AA1000040000004457", sf.RENPHO, 68, True)
        self.weight("55AA140004000000AAC1", sf.RENPHO, 170, False)
        self.weight("55AA1000040000000013", sf.RENPHO, 0, True)
        self.weight("55AA100004FFFFFFBBCB", sf.RENPHO, -69, True)
        self.nothing("55AA100004000000AABE")      # checksum
        self.nothing("55AA1300010215")            # unit changed
        self.nothing("55AA1700010118")            # tare pressed
        self.nothing("55AA1C00040003010023")      # info on connect
        self.nothing("55AA100004000000AA")        # truncated

    def test_etekcity(self):
        self.weight("FEEFC0A2D00500410A000121", sf.ETEKCITY, 1665, True)
        self.weight("FEEFC0A2D005004100000117", sf.ETEKCITY, 1664, True)
        self.weight("FEEFC0A2D0050040F600000B", sf.ETEKCITY, 1663, False)
        self.weight("FEEFC0A2D005000BEA0000CA", sf.ETEKCITY, 305, False)
        self.nothing("FEEFC0A2D00500410A000120")  # checksum
        self.nothing("FEEFC0A2D2012D00")          # another command
        self.nothing("FEEFC0A2D00500410A00")      # truncated

    def test_ca(self):
        self.weight("CA00002C000000000400E2", sf.CA, 44, True)
        self.weight("CA0000810000000004004F", sf.CA, 129, True)
        self.weight("CA0000B00000000004007E", sf.CA, 176, True)
        self.weight("CA00000C020000000400C0", sf.CA, 524, True)
        self.weight("CA00008F00000000040140", sf.CA, 143, False)
        self.weight("CA000067040000000501AD", sf.CA, 1127, False)   # other display unit, same grams
        self.nothing("CA0001420000000004018C")    # flag set
        self.nothing("CA00002C000000000400E3")    # xor
        self.nothing("CA00002C0000000004")        # truncated
        # 16 bytes (AccuWeight CK780BLE): grams BE, settled.
        self.weight("CA000001016500000000000000000000", sf.CA, 357, True)
        self.weight("CA00000101E000000000000000000000", sf.CA, 480, True)
        self.weight("CA000001007C00000000000000000000", sf.CA, 124, True)
        self.nothing("CA000002016500000000000000000000")  # not the grams marker
        self.nothing("CA000001016500000000000000000001")  # tail not empty

    def test_ailink(self):
        mask = 0x83B7     # the owner's scale with an empty pan
        self.weight("A7006C09EB560383B76DEA42028E7A", sf.AILINK, 0, False, mask)
        self.weight("A7006C09EB640387546DEA42013C7A", sf.AILINK, 1251, True, mask)
        self.weight("A7006C09EB6C038AF86DEA4201EB7A", sf.AILINK, 2383, True, mask)
        self.weight("A7006C09EB740389896DEA4201837A", sf.AILINK, 2622, True, mask)
        self.weight("A7006C09EB510383B56DEA4202877A", sf.AILINK, 2, False, mask)
        self.nothing("A7006C09EB640387556DEA42013C7A")    # checksum
        self.nothing("A7006C02E842987A")                  # not a weight frame
        self.nothing("A7006C09EB64")                      # truncated

    def test_other_bytes(self):
        self.nothing("")
        self.nothing("00")
        self.assertIsNone(sf.decode(None))

    def test_renpho_power_off(self):
        self.assertTrue(sf.renpho_power_off(binascii.unhexlify("55AA1B000100")))
        self.assertFalse(sf.renpho_power_off(binascii.unhexlify("55AA100004000000AABD")))
        self.assertFalse(sf.renpho_power_off(b"\x55"))


class RankTest(unittest.TestCase):
    def test_reasons(self):
        uuid = lambda n: "0000%04x-0000-1000-8000-00805f9b34fb" % n
        self.assertEqual(sf.rank("", [uuid(0x181D)], []), sf.WHY_WEIGHING)
        self.assertEqual(sf.rank("", [uuid(0xFFE0), uuid(0xF0A0)], []), sf.WHY_AILINK)
        self.assertEqual(sf.rank("", [], [0x1A10]), sf.WHY_RENPHO)
        self.assertEqual(sf.rank("Kitchen Scale", [], []), sf.WHY_NAME)
        self.assertEqual(sf.rank("ES-SNG01", [], []), sf.WHY_NAME)
        self.assertEqual(sf.rank("Thing", [uuid(0xFFF0)], []), sf.WHY_SERIAL)
        self.assertEqual(sf.rank("Headphones", [uuid(0x110B)], [0x004C]), 0)
        self.assertTrue(sf.likely(sf.WHY_NAME))
        self.assertFalse(sf.likely(sf.WHY_SERIAL))
        self.assertFalse(sf.likely(0))

    def test_short_uuid(self):
        self.assertEqual(sf.short_uuid("00001a10-0000-1000-8000-00805F9B34FB"), 0x1A10)
        self.assertIsNone(sf.short_uuid(sf.TI_OAD))
        self.assertIsNone(sf.short_uuid("1a10"))

    def test_matches(self):
        self.assertTrue(sf.matches("ES-SNG01", "ES-SNG01", "CF:EA:05:19:31:76", []))
        self.assertTrue(sf.matches("es-sng", "ES-SNG01", "", []))                 # a name's start
        self.assertTrue(sf.matches("cf:ea:05:19:31:76", "", "CF:EA:05:19:31:76", []))
        self.assertFalse(sf.matches("ES-SNG01", "Other", "CF:EA:05:19:31:76", []))
        # A Renpho before its name came in (scan response): only for the default.
        self.assertTrue(sf.matches("ES-SNG01", "", "CF:EA:05:19:31:76", [0x1A10]))
        self.assertFalse(sf.matches("My scale", "", "CF:EA:05:19:31:76", [0x1A10]))
        self.assertFalse(sf.matches("", "ES-SNG01", "", []))


if __name__ == "__main__":
    unittest.main()
