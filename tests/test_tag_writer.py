import unittest

from helpers import text_record, type2_tag

from lanetag import decoders, tag_writer
from lanetag.tag import Tag

from test_plugin import FakeGcmd, make_plugin

SPOOLMAN_SPOOL = {
    "id": 42, "initial_weight": 1000, "used_weight": 120, "spool_weight": 180,
    "filament": {"material": "PLA+", "name": "Olive Green", "color_hex": "6B8E23",
                 "diameter": 1.75, "density": 1.24, "settings_extruder_temp": 215,
                 "settings_bed_temp": 60, "vendor": {"name": "Hatchbox"}},
}


class FakeSession(object):
    """A card that keeps what is written into its memory image."""

    def __init__(self, tag, fail_at=None):
        self.tag = tag
        self.memory = bytearray(tag.memory)
        self.order = []
        self.fail_at = fail_at

    def _put(self, unit, size, data):
        if unit == self.fail_at:
            return False
        self.order.append(unit)
        self.memory[unit * size:unit * size + len(data)] = data
        return True

    def type2_write(self, page, data):
        return self._put(page, 4, data)

    def iso15693_write(self, block, data):
        return self._put(block, self.tag.block_size, data)

    def reselect(self):
        return True

    def written(self):
        return Tag(self.tag.uid, self.tag.tech, self.tag.kind, bytes(self.memory),
                   sak=self.tag.sak, block_size=self.tag.block_size)


def blank_ntag(pages=135):
    return type2_tag(user=b"\x03\x00\xfe", pages=pages)


def elegoo_ntag():
    """An NTAG213 with Elegoo's filament block at 0x40: PLA, red, 190-230 C."""
    tag = blank_ntag(pages=45)
    memory = bytearray(tag.memory)
    block = bytearray(0x29)
    block[1:5] = b"\xee\xee\xee\xee"
    block[0x0C], block[0x0D] = 0, 0
    block[0x10:0x14] = b"\xff\x00\x00\xff"
    block[0x14:0x18] = b"\x00\xbe\x00\xe6"
    memory[0x40:0x69] = block
    tag.memory = bytes(memory)
    return tag


def blank_slix2():
    return Tag(b"\xe0\x04\x01\x08\x11\x22\x33\x44", "iso15693", "type5", bytes(320), block_size=4)


def write(tag, spool, fmt=tag_writer.FORMAT_AUTO):
    plan = tag_writer.plan(tag, spool, fmt)
    session = FakeSession(tag)
    tag_writer.write_tag(session, tag, plan)
    return plan, session


class EncoderTest(unittest.TestCase):
    def test_openspool_round_trip(self):
        spool = tag_writer.SpoolData.from_spoolman(SPOOLMAN_SPOOL)
        plan, session = write(blank_ntag(), spool)
        self.assertEqual(plan.written, "OpenSpool")
        self.assertEqual(plan.note, "")
        filament, _ = decoders.decode(session.written())
        self.assertEqual(filament.fmt, "OpenSpool")
        self.assertEqual(filament.color, "6B8E23")
        self.assertEqual(filament.spool_id, 42)
        self.assertEqual(filament.brand, "Hatchbox")
        self.assertIn("PLA", filament.material)
        # The NDEF TLV's first page goes on last.
        self.assertEqual(session.order[-1], 4)
        self.assertEqual(sorted(session.order), list(range(4, 4 + len(session.order))))

    def test_small_tag_drops_optional_fields(self):
        spool = tag_writer.SpoolData(material="PLA", brand="Elegoo", color="6B8E23",
                                     nozzle_temp=210, bed_temp=60, spool_id=5, weight=1000,
                                     diameter=1.75)
        tag = blank_ntag(pages=45)          # NTAG213: 144 bytes
        tag.memory = tag.memory[:14] + bytes([18]) + tag.memory[15:]
        plan, session = write(tag, spool)
        self.assertTrue(plan.note)
        self.assertLessEqual(len(plan.data), 144)
        filament, _ = decoders.decode(session.written())
        self.assertEqual(filament.fmt, "OpenSpool")
        self.assertEqual(filament.color, "6B8E23")

    def test_too_big_for_ntag213(self):
        spool = tag_writer.SpoolData.from_spoolman(SPOOLMAN_SPOOL)
        tag = blank_ntag(pages=45)
        tag.memory = tag.memory[:14] + bytes([18]) + tag.memory[15:]
        with self.assertRaises(tag_writer.WriteRefused):
            tag_writer.plan(tag, spool)

    def test_json_is_compact_in_order(self):
        spool = tag_writer.SpoolData(material="petg", color="#00ff00", nozzle_temp=240)
        data, skipped = tag_writer.openspool_json(spool, 0)
        self.assertEqual(data, b'{"protocol":"openspool","version":"1.0","type":"PETG",'
                               b'"color_hex":"00FF00","brand":"Generic","min_temp":"240",'
                               b'"max_temp":"240"}')
        self.assertEqual(skipped, [])

    def test_openprinttag_round_trip(self):
        spool = tag_writer.SpoolData.from_spoolman(SPOOLMAN_SPOOL)
        plan, session = write(blank_slix2(), spool)
        self.assertEqual(plan.written, "OpenPrintTag")
        self.assertEqual(plan.first, 0)
        self.assertEqual(bytes(session.memory[:4]), bytes([0xE1, 0x40, 40, 0x01]))
        filament, _ = decoders.decode(session.written())
        self.assertEqual(filament.fmt, "OpenPrintTag")
        self.assertEqual(filament.color, "6B8E23")
        self.assertEqual(filament.spool_id, 42)

    def test_openspool_on_slix2_keeps_cc(self):
        tag = blank_slix2()
        tag.memory = bytes([0xE1, 0x40, 40, 0x01]) + tag.memory[4:]
        spool = tag_writer.SpoolData(material="PLA", color="FF0000", spool_id=7)
        plan, session = write(tag, spool, tag_writer.FORMAT_OPENSPOOL)
        self.assertEqual(plan.first, 1)
        self.assertNotIn(0, session.order)
        filament, _ = decoders.decode(session.written())
        self.assertEqual((filament.fmt, filament.spool_id), ("OpenSpool", 7))


class RefusalTest(unittest.TestCase):
    def spool(self):
        return tag_writer.SpoolData(material="PLA", color="FF0000")

    def test_unformatted_ntag(self):
        tag = blank_ntag()
        tag.memory = tag.memory[:12] + b"\x00\x00\x00\x00" + tag.memory[16:]
        with self.assertRaises(tag_writer.WriteRefused):
            tag_writer.plan(tag, self.spool())

    def test_locked_ntag(self):
        tag = blank_ntag()
        tag.memory = tag.memory[:10] + b"\x0f\x00" + tag.memory[12:]
        with self.assertRaises(tag_writer.WriteRefused):
            tag_writer.plan(tag, self.spool())

    def test_openprinttag_on_ntag(self):
        with self.assertRaises(tag_writer.WriteRefused):
            tag_writer.plan(blank_ntag(), self.spool(), tag_writer.FORMAT_OPENPRINTTAG)

    def test_vendor_data(self):
        self.assertIsNotNone(tag_writer.refusal(blank_ntag(), "Bambu"))
        self.assertIsNotNone(tag_writer.refusal(
            Tag(b"\x01\x02\x03\x04", "iso14443a", "mifare_classic"), None))
        self.assertIsNone(tag_writer.refusal(blank_ntag(), "OpenSpool"))
        self.assertIsNone(tag_writer.refusal(blank_ntag(), None))

    def test_unknown_data_needs_force(self):
        tag = blank_ntag()
        self.assertTrue(tag_writer.blank(tag))
        memory = bytearray(tag.memory)
        memory[16:24] = b"\x03\x04\xd1\x01\x00\x55\xfe\x00"   # an NDEF record we don't decode
        unknown = Tag(tag.uid, tag.tech, tag.kind, bytes(memory))
        self.assertFalse(tag_writer.blank(unknown))
        self.assertIn("FORCE=1", tag_writer.refusal(unknown, None))
        self.assertIsNone(tag_writer.refusal(unknown, None, force=True))
        # Data left after the terminator (an Elegoo block) is not blank either.
        memory = bytearray(tag.memory)
        memory[16:19] = b"\x03\x00\xfe"
        memory[64:68] = b"\xee\xee\xee\xee"
        self.assertFalse(tag_writer.blank(Tag(tag.uid, tag.tech, tag.kind, bytes(memory))))
        # An empty NDEF message is blank; an all-zero ISO 15693 tag too.
        memory = bytearray(tag.memory)
        memory[16:19] = b"\x03\x00\xfe"
        self.assertTrue(tag_writer.blank(Tag(tag.uid, tag.tech, tag.kind, bytes(memory))))
        self.assertIsNone(tag_writer.refusal(blank_slix2(), None))

    def test_force_vendor_data(self):
        tag = elegoo_ntag()
        self.assertEqual(decoders.decode(tag)[0].fmt, "Elegoo")
        self.assertIn("FORCE=1", tag_writer.refusal(tag, "Elegoo"))
        self.assertIsNone(tag_writer.refusal(tag, "Elegoo", force=True))
        # Force does not open MIFARE Classic or Type 4 tags.
        self.assertIsNotNone(tag_writer.refusal(
            Tag(b"\x01\x02\x03\x04", "iso14443a", "mifare_classic"), "Bambu", force=True))
        self.assertIsNotNone(tag_writer.refusal(
            Tag(b"\x01\x02\x03\x04", "iso14443a", "type4"), None, force=True))

    def test_wipe_clears_vendor_data(self):
        tag = elegoo_ntag()
        plan = tag_writer.plan(tag, self.spool(), wipe=True)
        session = FakeSession(tag)
        tag_writer.write_tag(session, tag, plan)
        written = session.written()
        end = 16 + plan.data.index(b"\xfe") + 1      # after the NDEF terminator TLV
        self.assertEqual(written.memory[end:], bytes(len(tag.memory) - end))
        self.assertNotIn(b"\xee\xee\xee\xee", written.memory)
        self.assertEqual(written.memory[:16], tag.memory[:16])   # UID, lock bytes, CC kept
        self.assertEqual(len(written.memory), len(tag.memory))
        filament, _ = decoders.decode(written)
        self.assertEqual((filament.fmt, filament.color), ("OpenSpool", "FF0000"))
        self.assertFalse(decoders.decode(written, disabled=("OpenSpool",))[0])

    def test_failed_write(self):
        tag = blank_ntag()
        plan = tag_writer.plan(tag, self.spool())
        with self.assertRaises(tag_writer.WriteFailed):
            tag_writer.write_tag(FakeSession(tag, fail_at=5), tag, plan)


class CommandTest(unittest.TestCase):
    def plugin(self):
        plugin, gcode, objects = make_plugin()
        plugin.reader_state = "connected"
        return plugin, gcode

    def test_write_by_material(self):
        plugin, gcode = self.plugin()
        gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PETG", COLOR="00FF00"))
        status = plugin.get_status(0)["write"]
        self.assertEqual(status["state"], "waiting")
        tag = blank_ntag()
        session = FakeSession(tag)
        result = plugin._tag_writer(session, tag)
        self.assertTrue(result["ok"])
        plugin._write_done(result)
        status = plugin.get_status(0)["write"]
        self.assertEqual((status["state"], status["written"]), ("done", "OpenSpool"))
        self.assertIsNone(plugin._tag_writer(session, tag))
        filament, _ = decoders.decode(session.written())
        self.assertEqual((filament.material, filament.color), ("PETG", "00FF00"))

    def test_refused_tag_keeps_waiting(self):
        plugin, gcode = self.plugin()
        gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PLA"))
        tag = type2_tag(text_record("PLA:FF0000"))
        result = plugin._tag_writer(FakeSession(tag), tag)
        self.assertIn("refused", result)
        plugin._write_done(result)
        status = plugin.get_status(0)["write"]
        self.assertEqual(status["state"], "waiting")
        self.assertIn("Hold another tag", status["message"])

    def test_vendor_tag_needs_force(self):
        plugin, gcode = self.plugin()
        gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PLA"))
        tag = elegoo_ntag()
        result = plugin._tag_writer(FakeSession(tag), tag)
        self.assertIn("FORCE=1", result["refused"])

    def test_forced_write_over_elegoo(self):
        plugin, gcode = self.plugin()
        gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PETG", COLOR="00FF00", FORCE="1"))
        self.assertTrue(plugin.get_status(0)["write"]["force"])
        tag = elegoo_ntag()
        session = FakeSession(tag)
        result = plugin._tag_writer(session, tag)
        self.assertTrue(result["ok"])
        self.assertEqual(result["replaced"], "Elegoo")
        plugin._write_done(result)
        status = plugin.get_status(0)["write"]
        self.assertEqual(status["state"], "done")
        self.assertIn("over the tag's Elegoo data", status["message"])
        self.assertNotIn(b"\xee\xee\xee\xee", session.written().memory)

    def test_cancel_and_needs_reader(self):
        plugin, gcode = self.plugin()
        gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PLA"))
        gcode.commands["NFC_WRITE_CANCEL"](FakeGcmd(gcode))
        self.assertEqual(plugin.get_status(0)["write"]["state"], "failed")
        self.assertIsNone(plugin._write_job)
        plugin.reader_state = "searching"
        with self.assertRaises(Exception):
            gcode.commands["NFC_WRITE"](FakeGcmd(gcode, MATERIAL="PLA"))


if __name__ == "__main__":
    unittest.main()
