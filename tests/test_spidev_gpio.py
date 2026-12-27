"""GpioLine with the libgpiod 1 and 2 Python bindings (paxx12's Extended
Firmware has 1, Kiln OS 2), against fake gpiod modules."""
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "python"))

from lanetag.transport.spidev_bus import GpioLine  # noqa: E402


def gpiod_v1(log):
    class Line(object):
        def request(self, consumer, type, default_val):
            log.append(("request", consumer, type, default_val))

        def set_value(self, value):
            log.append(("set", value))

        def release(self):
            log.append(("release",))

    class Chip(object):
        def __init__(self, path):
            log.append(("chip", path))

        def get_line(self, offset):
            log.append(("line", offset))
            return Line()

        def close(self):
            log.append(("close",))
    return types.SimpleNamespace(Chip=Chip, LINE_REQ_DIR_OUT=3), None


def gpiod_v2(log):
    Value = types.SimpleNamespace(INACTIVE="inactive", ACTIVE="active")
    Direction = types.SimpleNamespace(OUTPUT="output")
    line_mod = types.ModuleType("gpiod.line")
    line_mod.Value, line_mod.Direction = Value, Direction

    class Request(object):
        def set_value(self, offset, value):
            log.append(("set", offset, value))

        def release(self):
            log.append(("release",))

    def request_lines(path, consumer, config):
        (offset, settings), = config.items()
        log.append(("request", path, consumer, offset, settings.direction, settings.output_value))
        return Request()

    class LineSettings(object):
        def __init__(self, direction, output_value):
            self.direction, self.output_value = direction, output_value

    mod = types.ModuleType("gpiod")
    mod.request_lines, mod.LineSettings, mod.line = request_lines, LineSettings, line_mod
    return mod, line_mod


class GpioLineTest(unittest.TestCase):
    def use(self, make):
        log = []
        mod, line_mod = make(log)
        old = {k: sys.modules.get(k) for k in ("gpiod", "gpiod.line")}
        sys.modules["gpiod"] = mod
        if line_mod is not None:
            sys.modules["gpiod.line"] = line_mod

        def restore():
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        self.addCleanup(restore)
        return log

    def test_libgpiod_1(self):
        log = self.use(gpiod_v1)
        gpio = GpioLine(1, 11, default=1)
        gpio.open()
        gpio.set(0)
        gpio.close()
        self.assertEqual(log, [("chip", "/dev/gpiochip1"), ("line", 11),
                               ("request", "lanetag_klipper", 3, 1), ("set", 0),
                               ("release",), ("close",)])

    def test_libgpiod_2(self):
        log = self.use(gpiod_v2)
        gpio = GpioLine(1, 11, default=0)
        gpio.open()
        gpio.set(1)
        gpio.set(0)
        gpio.close()
        self.assertEqual(log, [("request", "/dev/gpiochip1", "lanetag_klipper", 11, "output",
                                "inactive"),
                               ("set", 11, "active"), ("set", 11, "inactive"), ("release",)])


if __name__ == "__main__":
    unittest.main()
