"""The Sovol M1D's own screen: puts a head's filament on it.

Sovol keeps each head's filament (material, color, brand, temperatures) in its
screen service's user_config.ini, which belongs to root. The service (sovol_app)
listens on a websocket and saves a head's filament there when its screen asks
for it (method 31). This sends the same request, so the screen shows the change
at once, and Klipper's [user_config] reads the file again by itself.

DANGER: the service's other methods restore the factory settings, restart
services or start an update, and "size_change" among the parameters rewrites
the extruders' config files. Send only what head_request makes.
"""

import base64
import json
import os
import re
import socket
import struct
import threading
import time

from .decoders.materials import normalize

HOST, PORT = "127.0.0.1", 8888
TIMEOUT = 5.0            # seconds for one save, all of it
MESSAGE_LIMIT = 1 << 20
SAVE_HEAD = 31           # the one method sent here
HEADS = range(7)
# What the service has room for; it doesn't check.
MATERIAL_LENGTH = 14
# The nozzle temperatures Sovol's screen gives a material. The lower one matters:
# the nozzle cleaning macro heats to it.
TEMPERATURES = {
    "PLA": (190, 220), "PLA-CF": (210, 230), "PETG": (210, 250), "ABS": (250, 280),
    "ASA": (240, 260), "TPU": (230, 250), "PA": (240, 270), "PC": (250, 300), "PVA": (190, 220),
}
SILK = (210, 240)
OTHER = (190, 220)
MIN_TEMP, MAX_TEMP = 150, 350
NO_COLOR = "ffffff"      # Sovol's own default

_lock = threading.Lock()


class ScreenError(IOError):
    """The screen's service can't be reached or didn't save."""


def material_name(material):
    """(the material as a slicer's filament_type names it, silk or not). The screen compares it with
    the print's and warns when they differ, and SovolSlicer's silk presets are PLA, its TPU-95A TPU."""
    words = re.split(r"[\s_-]+", str(material or "").strip().upper())
    silk = "SILK" in words
    base, _ = normalize("-".join(w for w in words if w != "SILK") if silk else material)
    if not base and silk:
        base = "PLA"
    base = re.sub(r"[^A-Z0-9+-]", "", base or "")
    if re.match(r"TPU-?\d+[AD]$", base):
        base = "TPU"
    return base[:MATERIAL_LENGTH], silk


def _temp(value):
    try:
        value = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if MIN_TEMP <= value <= MAX_TEMP else None


def temperatures(name, silk=False, low=None, high=None, nozzle=None):
    """(lowest, highest) nozzle temperature for the screen: Sovol's own for the materials it knows and
    their relatives (PETG-CF, PA6-CF), else the tag's range, else around the spool's temperature."""
    if silk:
        return SILK
    family = re.match(r"[A-Z]*", name).group(0)
    known = TEMPERATURES.get(name) or TEMPERATURES.get(family)
    if known:
        return known
    low, high, nozzle = _temp(low), _temp(high), _temp(nozzle)
    if low and high and low <= high:
        return low, high
    nozzle = nozzle or low or high
    return (nozzle - 10, nozzle + 10) if nozzle else OTHER


def head_request(head, material, color=None, vendor=None, low=None, high=None, nozzle=None):
    """The request that puts a filament on head's place on the screen, None without a material.
    What it leaves out (nozzle size, sensor) stays as it is."""
    name, silk = material_name(material)
    if not name or head not in HEADS:
        return None
    low, high = temperatures(name, silk, low, high, nozzle)
    color = str(color or "").lstrip("#")[:6].lower()
    if not re.match(r"[0-9a-f]{6}$", color):
        color = NO_COLOR
    params = {
        "head_num": "%d" % head,
        "filament_type": name,
        # The screen offers these two brands.
        "filament_supplier": "Sovol" if str(vendor or "").strip().lower() == "sovol" else "Generic",
        # With the "#": the service cuts the first character off when it saves.
        "filament_color": "#" + color,
        "temperature_min": "%d" % low,
        "temperature_max": "%d" % high,
    }
    return {"version": "1.0", "origin": 1, "type": 1, "id": 1, "timestamp": int(time.time() * 1000),
            "method": SAVE_HEAD, "ack_enable": True, "params_type": 2, "params": params}


def save(request, host=HOST, port=PORT, timeout=TIMEOUT):
    """Send a head_request, one at a time. ScreenError when the screen didn't save it. Blocks."""
    with _lock:
        try:
            answer = _ask(host, port, request, timeout)
        except OSError as exc:
            raise ScreenError("no answer from its service (%s)" % (exc.strerror or exc))
    if answer is None:
        raise ScreenError("no answer from its service")
    result = answer.get("result")
    if not isinstance(result, dict) or result.get("result") != "ok":
        message = result.get("message") if isinstance(result, dict) else result
        raise ScreenError("it said: %s" % (message or "not saved"))


def _ask(host, port, request, timeout):
    """Send request to ws://host:port/ and return the service's answer to its method, None when none
    comes in time. (Klipper's Python has no websocket client.)"""
    end = time.monotonic() + timeout
    link = socket.create_connection((host, port), timeout=timeout)
    data = [b""]

    def read(size):
        while len(data[0]) < size:
            left = end - time.monotonic()
            if left <= 0 or size > MESSAGE_LIMIT:
                raise EOFError
            link.settimeout(left)
            chunk = link.recv(65536)
            if not chunk:
                raise EOFError
            data[0] += chunk
        out, data[0] = data[0][:size], data[0][size:]
        return out

    def send(kind, payload):
        mask = os.urandom(4)     # a client has to mask what it sends
        size = struct.pack("BB", 0x80 | kind, 0x80 | len(payload)) if len(payload) < 126 else \
            struct.pack(">BBH", 0x80 | kind, 0x80 | 126, len(payload))
        link.sendall(size + mask + bytes(bytearray(b ^ mask[i % 4] for i, b in enumerate(payload))))

    try:
        link.sendall(("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
                      % (host, port, base64.b64encode(os.urandom(16)).decode())).encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += read(1)
            if len(head) > 8192:
                return None
        if head.split(b" ", 2)[1:2] != [b"101"]:
            return None
        send(1, json.dumps(request).encode())
        message = b""
        while True:
            first, size = bytearray(read(2))
            size &= 0x7f
            if size == 126:
                size = struct.unpack(">H", read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", read(8))[0]
            payload, kind = read(size), first & 0x0f
            if kind == 8:
                return None
            if kind == 9:
                send(10, payload)
            if kind >= 8:
                continue
            message = payload if kind else message + payload
            if len(message) > MESSAGE_LIMIT:
                return None
            if not first & 0x80:
                continue
            try:
                answer = json.loads(message.decode("utf-8"))
            except ValueError:
                continue         # its greeting, or not for us
            if isinstance(answer, dict) and answer.get("method") == request["method"]:
                return answer
    except (EOFError, socket.timeout):
        return None
    finally:
        link.close()
