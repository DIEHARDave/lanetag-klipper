"""Linux spidev and GPIO character-device access, for readers wired to the
host SoC (the Snapmaker U1's built-in FM175xx chips).

SpiDevice.transfer() matches the bridge's transfer() (readers/bridge.py):
bytes out, the same number of bytes back, full duplex, so the RC522 chip
code runs on either. The `spidev` and `gpiod` (libgpiod 1.x or 2.x
bindings: paxx12's Extended Firmware has 1, Kiln OS 2) Python modules are imported only when a device is opened: printers without
them never load this path."""

from ..readers.base import ReaderError


class SpiError(ReaderError):
    pass


class SpiDevice(object):
    def __init__(self, bus, device, speed_hz=500000, mode=0):
        self.bus = bus
        self.device = device
        self.speed_hz = speed_hz
        self.mode = mode
        self.path = "/dev/spidev%d.%d" % (bus, device)
        self._spi = None

    def open(self):
        if self._spi is not None:
            return
        try:
            import spidev
        except ImportError:
            raise SpiError("the Python spidev module is missing")
        spi = spidev.SpiDev()
        try:
            spi.open(self.bus, self.device)
            spi.max_speed_hz = self.speed_hz
            spi.mode = self.mode
        except (IOError, OSError) as exc:
            try:
                spi.close()
            except Exception:
                pass
            raise SpiError("%s: %s" % (self.path, exc))
        self._spi = spi

    def close(self):
        if self._spi is not None:
            try:
                self._spi.close()
            except Exception:
                pass
            self._spi = None

    def transfer(self, tx, timeout=None):
        if self._spi is None:
            raise SpiError("%s is not open" % self.path)
        try:
            return bytes(self._spi.xfer(list(bytearray(tx))))
        except (IOError, OSError) as exc:
            raise SpiError("%s: %s" % (self.path, exc))


class GpioLine(object):
    """One output line of /dev/gpiochip<chip>."""

    def __init__(self, chip, line, consumer="lanetag_klipper", default=0):
        self.chip_number = chip
        self.line_number = line
        self.consumer = consumer
        self.default = default
        self._chip = None
        self._line = None
        self._values = None          # libgpiod 2: (inactive, active) values

    def open(self):
        if self._line is not None:
            return
        try:
            import gpiod
        except ImportError:
            raise SpiError("the Python gpiod module is missing")
        path = "/dev/gpiochip%d" % self.chip_number
        try:
            if hasattr(gpiod, "LINE_REQ_DIR_OUT"):      # libgpiod 1
                self._chip = gpiod.Chip(path)
                line = self._chip.get_line(self.line_number)
                line.request(consumer=self.consumer, type=gpiod.LINE_REQ_DIR_OUT,
                             default_val=self.default)
            else:                                       # libgpiod 2
                from gpiod.line import Direction, Value
                values = (Value.INACTIVE, Value.ACTIVE)
                line = gpiod.request_lines(path, consumer=self.consumer, config={
                    self.line_number: gpiod.LineSettings(
                        direction=Direction.OUTPUT,
                        output_value=values[1 if self.default else 0])})
                self._values = values
        except (IOError, OSError) as exc:
            self.close()
            raise SpiError("%s line %d: %s (is another program, such as OpenRFID,"
                           " still using it?)" % (path, self.line_number, exc))
        self._line = line

    def close(self):
        if self._line is not None:
            try:
                self._line.release()
            except Exception:
                pass
            self._line = None
            self._values = None
        if self._chip is not None:
            try:
                self._chip.close()
            except Exception:
                pass
            self._chip = None

    def set(self, value):
        if self._line is None:
            raise SpiError("GPIO %d/%d is not open" % (self.chip_number, self.line_number))
        try:
            if self._values is None:
                self._line.set_value(1 if value else 0)
            else:
                self._line.set_value(self.line_number, self._values[1 if value else 0])
        except (IOError, OSError) as exc:
            raise SpiError("GPIO %d/%d: %s" % (self.chip_number, self.line_number, exc))
