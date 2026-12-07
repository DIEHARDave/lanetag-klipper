"""The Snapmaker U1's built-in tag readers: two FM175xx chips (FMSH, an
MFRC522-compatible register map) on the host's SPI bus 2, each with two
antenna coils, one per filament slot.

    slot 0: left chip  (/dev/spidev2.1), upper coils
    slot 1: left chip,                   lower coils
    slot 2: right chip (/dev/spidev2.0), upper coils
    slot 3: right chip,                  lower coils

gpiochip1 line 27 powers the upper coils, line 24 the lower ones (one of
the two at a time, for both chips), and lines 28 and 25 reset the left
and right chips. This wiring and the chip set-up values below come from
OpenRFID's U1 configuration (paxx12 SnapmakerU1-Extended-Firmware), which
took them from Snapmaker's fm175xx_reader.py.

The U1 reads a slot when its filament is loaded (filament_detect asks for
it), so this reader is not polled: scan_slot() reads one slot on request.
The card handling (ISO 14443A select, NTAG and MIFARE Classic reads) is
the RC522 driver's."""

import logging
import time

from .base import Reader, ReaderError
from .rc522 import (REG_CONTROL, REG_MOD_WIDTH, REG_RF_CFG, REG_RX_MODE, REG_STATUS2,
                    REG_T_MODE, REG_T_PRESCALER, REG_TX_ASK, REG_TX_MODE, REG_VERSION,
                    REG_COMMAND, REG_MODE, CMD_SOFT_RESET, CARD_TIMEOUT_MS, STATUS2_CRYPTO1_ON,
                    TIMER_PRESCALER, Iso14443Session, Rc522, activate_iso14443a)
from ..transport.spidev_bus import GpioLine, SpiDevice, SpiError

LOGGER = logging.getLogger("lanetag_klipper")

REG_RX_THRESHOLD = 0x18
REG_GSN_ON = 0x27
REG_CW_GSP = 0x28

SPI_BUS = 2
SPI_SPEED_HZ = 500000
GPIO_CHIP = 1
UPPER_COILS, LOWER_COILS = 27, 24
LEFT_RESET, RIGHT_RESET = 28, 25
# slot -> (chip index: 0 left, 1 right; upper coils?)
SLOTS = {0: (0, True), 1: (0, False), 2: (1, True), 3: (1, False)}
# After switching coils, before the field goes on (OpenRFID: 100 ms).
COIL_SETTLE = 0.1


class Fm175xx(Rc522):
    """An FM175xx: the RC522 register protocol, Snapmaker's analog set-up."""

    def __init__(self, transport, reset_line):
        Rc522.__init__(self, transport)
        self.reset_line = reset_line
        self.version = None

    def hard_reset(self):
        self.reset_line.set(0)
        time.sleep(0.1)
        self.reset_line.set(1)
        time.sleep(0.2)

    def init(self):
        """Reset and configure; the version register (hex text), or None when
        nothing answers on the bus."""
        self.hard_reset()
        self.write_register(REG_COMMAND, CMD_SOFT_RESET)
        time.sleep(0.05)
        for _ in range(20):
            if not self.read_register(REG_COMMAND) & 0x10:   # PowerDown
                break
            time.sleep(0.005)
        version = self.read_register(REG_VERSION)
        if version in (0x00, 0xFF):
            return None
        self.write_register(REG_TX_MODE, 0x00)       # 106 kbps, CRC by software
        self.write_register(REG_RX_MODE, 0x08)       # RxNoErr: drop invalid frames
        self.write_register(REG_TX_ASK, 0x40)        # 100 % ASK
        self.write_register(REG_MOD_WIDTH, 0x26)
        self.write_register(REG_CONTROL, 0x10)       # initiator
        self.write_register(REG_GSN_ON, 0xF0)
        self.write_register(REG_CW_GSP, 0x3F)
        self.write_register(REG_RF_CFG, 0x60)
        self.write_register(REG_RX_THRESHOLD, 0x84)
        self.write_register(REG_MODE, 0x3D)          # CRC preset 0x6363
        self.write_register(REG_T_MODE, 0x80)        # timer starts when a frame is sent
        self.write_register(REG_T_PRESCALER, TIMER_PRESCALER)
        self.set_timeout(CARD_TIMEOUT_MS)
        self.clear_bits(REG_STATUS2, STATUS2_CRYPTO1_ON)
        self.version = "0x%02X" % version
        return self.version


class SnapmakerU1Readers(Reader):
    """The U1's four slot readers as one reader object: scan_slot(n)."""

    chip_type = "fm175xx"
    slot_count = len(SLOTS)

    def __init__(self, keysets_for_uid=None, spi_bus=SPI_BUS, gpio_chip=GPIO_CHIP,
                 speed_hz=SPI_SPEED_HZ):
        Reader.__init__(self, keysets_for_uid)
        self.path = "/dev/spidev%d.0+1" % spi_bus
        self.name = "Snapmaker U1 built-in readers"
        # Index 0 is the left chip (chip select 1), 1 the right (chip select 0).
        self.spi = [SpiDevice(spi_bus, 1, speed_hz), SpiDevice(spi_bus, 0, speed_hz)]
        self.upper = GpioLine(gpio_chip, UPPER_COILS, "lanetag_klipper upper coils")
        self.lower = GpioLine(gpio_chip, LOWER_COILS, "lanetag_klipper lower coils")
        self.resets = [GpioLine(gpio_chip, LEFT_RESET, "lanetag_klipper left reset", 1),
                       GpioLine(gpio_chip, RIGHT_RESET, "lanetag_klipper right reset", 1)]
        self.chips = [Fm175xx(self.spi[i], self.resets[i]) for i in (0, 1)]

    def _parts(self):
        return self.spi + [self.upper, self.lower] + self.resets

    def open(self):
        try:
            for part in self._parts():
                part.open()
            versions = []
            for side, chip in zip(("left", "right"), self.chips):
                version = chip.init()
                if version is None:
                    raise ReaderError("no FM175xx answers on the %s side (%s)"
                                      % (side, chip.t.path))
                versions.append(version)
        except Exception:
            self.close()
            raise
        self.name = "Snapmaker U1 built-in readers (FM175xx %s)" % "/".join(versions)

    def close(self):
        for chip in self.chips:
            try:
                chip.antenna(False)
            except Exception:
                pass
        for line in (self.upper, self.lower):
            try:
                line.set(0)
            except Exception:
                pass
        for part in self._parts():
            part.close()

    def poll(self):
        raise NotImplementedError("the U1 readers are read per slot (scan_slot)")

    def scan_slot(self, slot):
        """Read the tag at slot (0-3): a Tag, or None when no tag answers.
        Raises ReaderError when the chip stops answering."""
        side, upper = SLOTS[slot]
        chip = self.chips[side]
        try:
            self.upper.set(upper)
            self.lower.set(not upper)
            time.sleep(COIL_SETTLE)
            chip.antenna(True)
            try:
                found = activate_iso14443a(chip)
                if found is None:
                    return None
                return self.read_card(Iso14443Session(chip, *found))
            finally:
                chip.clear_bits(REG_STATUS2, STATUS2_CRYPTO1_ON)
                chip.antenna(False)
        finally:
            for line in (self.upper, self.lower):
                try:
                    line.set(0)
                except SpiError:
                    pass

    def describe(self):
        return self.name
