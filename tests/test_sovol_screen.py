"""The Sovol M1D's own screen: the filament put on a head goes onto it (sovol_screen.py)."""

import base64
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "python"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from lanetag import sovol_screen
from test_klipper_platform import make_heads_plugin, make_m1d_plugin, text_tag


class ScreenService(object):
    """sovol_app's websocket: a greeting, a ping, then answers one request."""

    def __init__(self, result=None, answer=True, status=b"101 Switching Protocols"):
        self.result = {"message": "", "result": "ok"} if result is None else result
        self.answer, self.status = answer, status
        self.requests, self.pongs = [], []
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(4)
        self.port = self.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.run)
        self.thread.daemon = True
        self.thread.start()

    def close(self):
        self.socket.close()

    def run(self):
        while True:
            try:
                link, _ = self.socket.accept()
            except OSError:
                return
            try:
                self.serve(link)
            except (OSError, EOFError):
                pass
            link.close()

    def serve(self, link):
        stream = link.makefile("rb")

        def read(size):
            data = stream.read(size)
            if len(data) < size:
                raise EOFError
            return data

        def frame(kind, payload, last=True):
            size = struct.pack("B", len(payload)) if len(payload) < 126 else struct.pack(">BH", 126, len(payload))
            link.sendall(struct.pack("B", (0x80 if last else 0) | kind) + size + payload)

        key = b""
        while True:
            line = stream.readline().strip()
            if not line:
                break
            if line.lower().startswith(b"sec-websocket-key:"):
                key = line.split(b":", 1)[1].strip()
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        link.sendall(b"HTTP/1.1 " + self.status + b"\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        frame(1, b'{"message":"Welcome to the WebSocket server!"}')
        frame(9, b"ping")
        while True:
            first, size = bytearray(read(2))
            assert size & 0x80, "a client masks what it sends"
            size &= 0x7f
            if size == 126:
                size = struct.unpack(">H", read(2))[0]
            mask = bytearray(read(4))
            payload = bytes(bytearray(b ^ mask[i % 4] for i, b in enumerate(bytearray(read(size)))))
            if first & 0x0f == 10:
                self.pongs.append(payload)
                continue
            if first & 0x0f != 1:
                return
            request = json.loads(payload.decode())
            self.requests.append(request)
            if self.answer:
                frame(1, b'{"id":9,"method":27,"result":{}}')
                text = json.dumps({"id": 1, "method": request["method"], "result": self.result}).encode()
                frame(1, text[:10], last=False)
                frame(0, text[10:])


class RequestTest(unittest.TestCase):
    def params(self, *args, **kwargs):
        return sovol_screen.head_request(*args, **kwargs)["params"]

    def test_the_request(self):
        request = sovol_screen.head_request(1, "PETG", "00FF80", "eSUN")
        self.assertEqual({k: request[k] for k in ("version", "origin", "type", "method", "ack_enable", "params_type")},
                         {"version": "1.0", "origin": 1, "type": 1, "method": 31, "ack_enable": True,
                          "params_type": 2})
        self.assertEqual(request["params"], {
            "head_num": "1", "filament_type": "PETG", "filament_supplier": "Generic", "filament_color": "#00ff80",
            "temperature_min": "210", "temperature_max": "250"})

    def test_never_the_nozzle_size(self):
        # "size_change" alone makes the service rewrite the extruders' config files
        for material in ("PLA", "size_change", "0.4", "PLA size_change"):
            self.assertEqual(sorted(self.params(0, material)), [
                "filament_color", "filament_supplier", "filament_type", "head_num", "temperature_max",
                "temperature_min"])

    def test_materials_are_the_slicers(self):
        for material, name, low, high in (
                ("PLA", "PLA", 190, 220), ("PLA+", "PLA", 190, 220), ("PLA Matte", "PLA", 190, 220),
                ("PLA Silk", "PLA", 210, 240), ("Silk PLA", "PLA", 210, 240), ("PLA-Silk", "PLA", 210, 240),
                ("silk", "PLA", 210, 240), ("PLA-CF", "PLA-CF", 210, 230), ("petg cf", "PETG-CF", 210, 250),
                ("TPU 95A", "TPU", 230, 250), ("TPU-85A", "TPU", 230, 250), ("PA6-CF", "PA6-CF", 240, 270),
                ("Nylon", "PA", 240, 270), ("ABS-GF", "ABS-GF", 250, 280), ("ASA", "ASA", 240, 260),
                ("PC", "PC", 250, 300), ("PVA", "PVA", 190, 220)):
            params = self.params(0, material)
            self.assertEqual((params["filament_type"], params["temperature_min"], params["temperature_max"]),
                             (name, str(low), str(high)), material)

    def test_other_materials_take_the_tags_temperatures(self):
        def temps(**kwargs):
            params = self.params(0, "PCTG", **kwargs)
            self.assertEqual(params["filament_type"], "PCTG")
            return params["temperature_min"], params["temperature_max"]
        self.assertEqual(temps(low=240, high=260, nozzle=250), ("240", "260"))
        self.assertEqual(temps(nozzle=250), ("240", "260"))
        self.assertEqual(temps(low=245), ("235", "255"))
        self.assertEqual(temps(low=0, high=9999, nozzle="x"), ("190", "220"))
        self.assertEqual(temps(), ("190", "220"))

    def test_long_and_odd_names_fit(self):
        self.assertEqual(self.params(0, "SUPERLONGMATERIALNAME")["filament_type"], "SUPERLONGMATER")
        self.assertEqual(self.params(0, 'P"P;\n')["filament_type"], "PP")

    def test_color_and_brand(self):
        self.assertEqual(self.params(6, "PLA")["filament_color"], "#ffffff")
        self.assertEqual(self.params(6, "PLA", "#AABBCCDD")["filament_color"], "#aabbcc")
        self.assertEqual(self.params(6, "PLA", "red")["filament_color"], "#ffffff")
        self.assertEqual(self.params(6, "PLA", None, " SOVOL ")["filament_supplier"], "Sovol")

    def test_nothing_without_a_material_or_a_head(self):
        for head, material in ((0, None), (0, ""), (0, "??"), (7, "PLA"), (-1, "PLA")):
            self.assertIsNone(sovol_screen.head_request(head, material))


class SaveTest(unittest.TestCase):
    def service(self, **kwargs):
        service = ScreenService(**kwargs)
        self.addCleanup(service.close)
        return service

    def test_saved(self):
        service = self.service()
        request = sovol_screen.head_request(2, "PLA", "112233")
        sovol_screen.save(request, port=service.port)
        self.assertEqual((service.requests, service.pongs), ([request], [b"ping"]))

    def test_refused(self):
        service = self.service(result={"message": "head_num not find!", "result": "error"})
        with self.assertRaisesRegex(sovol_screen.ScreenError, "head_num not find!"):
            sovol_screen.save(sovol_screen.head_request(2, "PLA"), port=service.port)

    def test_silent_gone_and_not_a_websocket(self):
        request = sovol_screen.head_request(2, "PLA")
        silent = self.service(answer=False)
        started = time.time()
        with self.assertRaises(sovol_screen.ScreenError):
            sovol_screen.save(request, port=silent.port, timeout=0.3)
        self.assertLess(time.time() - started, 2.)
        with self.assertRaises(sovol_screen.ScreenError):
            sovol_screen.save(request, port=self.service(status=b"404 Not Found").port)
        gone = socket.socket()
        gone.bind(("127.0.0.1", 0))
        port = gone.getsockname()[1]
        gone.close()
        with self.assertRaises(sovol_screen.ScreenError):
            sovol_screen.save(request, port=port, timeout=2.)


class PlatformTest(unittest.TestCase):
    def setUp(self):
        self.sent, self.error, real = [], None, sovol_screen.save

        def save(request):
            self.sent.append(request["params"])
            if self.error:
                raise self.error
        sovol_screen.save = save
        self.addCleanup(setattr, sovol_screen, "save", real)
        folder = tempfile.mkdtemp()
        self.ini = os.path.join(folder, "user_config.ini")
        self.addCleanup(os.rmdir, folder)

    def assign(self, plugin, gcode, slot, tag="PLA:112233", spool=None):
        scan = plugin._process(text_tag(tag))
        scan.spool = spool
        plugin._assign(scan, slot, gcode.respond_info, gcode.run_script)
        for thread in threading.enumerate():
            if thread.name == "lanetag_klipper sovol screen":
                thread.join(5)
        return scan

    def m1d(self, **options):
        plugin, gcode, _, _ = make_m1d_plugin(sizes=self.ini, options=dict({"sovol_screen": True}, **options))
        return plugin, gcode

    def test_a_scan_reaches_the_screen(self):
        plugin, gcode = self.m1d()
        spool = {"id": 20, "remaining_weight": 500, "extra": {}, "tags": [], "filament": {
            "material": "PETG", "color_hex": "445566", "vendor": {"name": "Sovol"}}}
        self.assign(plugin, gcode, 4, spool=spool)
        self.assertEqual(self.sent, [{
            "head_num": "3", "filament_type": "PETG", "filament_supplier": "Sovol", "filament_color": "#445566",
            "temperature_min": "210", "temperature_max": "250"}])
        self.assertIn("Head T3 now has", gcode.info[-1])

    def test_a_tag_that_is_not_in_spoolman(self):
        plugin, gcode = self.m1d()
        self.assign(plugin, gcode, 1, "ABS:112233")
        self.assertEqual([(p["head_num"], p["filament_type"], p["filament_color"]) for p in self.sent],
                         [("0", "ABS", "#112233")])

    def test_a_silk_tag(self):
        plugin, gcode = self.m1d()
        scan = plugin._process(text_tag("PLA:112233"))
        scan.filament.modifiers = ["Silk"]
        plugin.platform._show_on_screen(scan, 1, "Head T1")
        for thread in threading.enumerate():
            if thread.name == "lanetag_klipper sovol screen":
                thread.join(5)
        self.assertEqual([(p["filament_type"], p["temperature_min"]) for p in self.sent], [("PLA", "210")])

    def test_a_failure_is_told_and_the_scan_stands(self):
        plugin, gcode = self.m1d()
        self.error = sovol_screen.ScreenError("no answer from its service")
        self.assign(plugin, gcode, 2)
        self.assertTrue(any("Sovol's screen doesn't show Head T1's new filament: no answer from its service" in line
                            for line in gcode.info))
        self.assertEqual(plugin._slots()["slots"][2]["material"], "PLA")

    def test_off_and_other_printers(self):
        plugin, gcode, _, _ = make_m1d_plugin(sizes=self.ini, options={"sovol_screen": False})
        self.assign(plugin, gcode, 1)
        plugin, gcode, _, _ = make_m1d_plugin(options={"sovol_screen": True})   # no [user_config]
        self.assign(plugin, gcode, 1)
        plugin, gcode, _, _ = make_heads_plugin()                               # another toolchanger
        self.assign(plugin, gcode, 1)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
