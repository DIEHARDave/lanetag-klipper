"""lanetag-klipper's BluetoothScale (the code the Speeder Pad runs) against
real BlueZ 5.79 + dbus-fast 3.1.2, with fake_renpho.py on the other
virtual controller (README.md). Steps: find + connect + 765 g settled,
nearby list, tare (Renpho write) -> 0 g, the scale drops the link ->
searching -> reconnected, close(); then a new scale object with only the
kept link finds it again (a Klipper restart).
  PYTHONPATH=<lanetag-klipper>/python venv/bin/python ble_client_test.py hci0"""

import logging
import sys
import time

from lanetag.bluetooth_scale import BluetoothScale

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
adapter = sys.argv[1] if len(sys.argv) > 1 else "hci0"
t0 = time.monotonic()
results = []


def show(status):
    keys = ("state", "device", "address", "family", "grams", "settled", "moves", "can_tare", "error")
    return " ".join("%s=%s" % (k, status[k]) for k in keys if k in status)


def wait(scale, what, test, timeout):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        status = scale.scale_status()
        text = show(status)
        if text != last:
            print("  %5.1fs %s" % (time.monotonic() - t0, text), flush=True)
            last = text
        if test(status):
            results.append((what, True))
            return status
        time.sleep(0.2)
    results.append((what, False))
    return None


linked = []
scale = BluetoothScale("ES-SNG01", adapter=adapter, on_linked=linked.append)
scale.start()
try:
    wait(scale, "searching first", lambda s: s["state"] in ("searching", "connecting", "connected"), 10)
    wait(scale, "connected, 765 g settled",
         lambda s: s["state"] == "connected" and s.get("grams") == 765 and s.get("settled"), 60)
    print("  nearby while connected:", scale.scale_nearby(), flush=True)
    answer = scale.scale_command({"tare": True})
    print("  tare ->", repr(answer), flush=True)
    results.append(("tare written", answer == ""))
    wait(scale, "0 g after tare", lambda s: s.get("grams") == 0, 10)
    wait(scale, "link dropped -> searching", lambda s: s["state"] != "connected", 15)
    print("  nearby while searching:", scale.scale_nearby(), flush=True)
    wait(scale, "reconnected, 765 g again",
         lambda s: s["state"] == "connected" and s.get("grams") == 765 and s.get("settled"), 60)
    print("  calibrate ->", scale.scale_command({"calibrate": 100}), flush=True)
finally:
    scale.close()
    print("  closed after %.1fs" % (time.monotonic() - t0), flush=True)
# Klipper restarts: a new scale object with only the kept link; BlueZ
# still caches the scale under the name it gave over the link.
print("  kept link:", linked, flush=True)
results.append(("link kept for a restart", bool(linked)))
time.sleep(3)
scale = BluetoothScale("ES-SNG01", adapter=adapter, linked=linked[-1] if linked else None)
scale.start()
try:
    wait(scale, "after a restart: connected, 765 g",
         lambda s: s["state"] == "connected" and s.get("grams") == 765 and s.get("settled"), 60)
finally:
    scale.close()
print("RESULTS:")
for what, ok in results:
    print("  %s %s" % ("PASS" if ok else "FAIL", what))
sys.exit(0 if all(ok for _, ok in results) else 1)
