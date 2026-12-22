# Bluetooth scale test against real BlueZ, without Bluetooth hardware

Checks LaneTag for Klipper's Bluetooth scale (`python/lanetag/bluetooth_scale.py`,
`bluez.py`) against a real `bluetoothd`, with two virtual controllers that hear
each other: `hci0` plays the printer, `hci1` a fake Renpho ES-SNG01
(`fake_renpho.py`). Any Linux machine with the `hci_vhci` kernel module will do
(a VM is fine); nothing is paired and no real radio is used.

## Setup (as root where it says sudo)

1. BlueZ built from source, for `btvirt` (distributions don't package it).
   Use the version the printer runs; Kiln OS's V400 image has 5.79:

   ```sh
   tar -xf bluez-5.79.tar.xz && cd bluez-5.79
   ./configure --enable-testing --enable-experimental --enable-deprecated \
       --disable-systemd --disable-manpages --disable-cups --disable-obex \
       --disable-udev --disable-mesh --disable-midi
   make -j8        # a full build: it makes the lib/bluetooth/*.h headers first
   ```

2. BlueZ's D-Bus policy (only if no `bluez` package installed one), then the
   controllers and the daemon:

   ```sh
   sudo install -m 644 src/bluetooth.conf /etc/dbus-1/system.d/bluetooth.conf
   sudo systemctl reload dbus
   sudo modprobe hci_vhci
   sudo setsid -f emulator/btvirt -L -l2 > btvirt.log 2>&1
   sudo setsid -f src/bluetoothd -n -E -d -f src/main.conf > bluetoothd.log 2>&1
   sudo tools/btmgmt info          # hci0 and hci1, both powered
   ```

3. dbus-fast in a venv, the version the printer has (3.1.2 on the V400 image):

   ```sh
   python3 -m venv venv && venv/bin/pip install "dbus-fast==3.1.2"
   ```

## Run

```sh
sudo setsid -f venv/bin/python fake_renpho.py hci1 > fake.log 2>&1
PYTHONPATH=<lanetag-klipper>/python venv/bin/python ble_client_test.py hci0
```

`ble_client_test.py` finds and connects to the scale, reads 765 g (live, then
settled), sends Renpho's tare (the fake then reads 0 g and drops the link 5 s
later), searches and connects again, and then, as after a Klipper restart, a
new scale object finds it by the address it kept. It prints PASS or FAIL for
each step and exits 1 on any failure.

## What the virtual controllers do differently

- `btvirt` reports no signal strength (RSSI 127), so BlueZ shows no `RSSI` on
  the devices it finds: the plugin must not need one.
- `btvirt` doesn't advertise again after a link ends; `fake_renpho.py`
  registers its advertisement anew each time (a real scale advertises again
  by itself).
- Over the link BlueZ shows the name the fake gives over GATT (the machine's
  hostname), not the advertised ES-SNG01; the plugin keeps the name it found
  the scale by and finds it again by its address.

Stop the fake, `bluetoothd` and `btvirt` by their process IDs afterwards. Don't
use `pkill -f` with a pattern that also matches your own shell's command line
(over ssh it kills the ssh session).
