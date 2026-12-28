<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/logo/lanetag-nfc-logo-dark.svg">
  <img alt="LaneTag for Klipper" src="docs/logo/lanetag-nfc-logo.svg" width="520">
</picture>

# LaneTag for Klipper (lanetag-klipper)

**Formerly lanetag-nfc / LaneTag USB / FF_NFC.** From v0.12.0 the plugin's
own name is `lanetag_klipper` too: the `[lanetag_klipper]` section, Klipper
object and Zmod and Kiln plugin name (up to v0.11 all `ff_nfc`, and
`[flsun_nfc]` on the FLSUN T1). Updated printers move over by themselves; see
[Renamed to lanetag_klipper](#renamed-to-lanetag_klipper-v0120). The `NFC_*`
commands are unchanged. Part of the LaneTag family: this plugin runs on
the printer with a USB reader; [LaneTag Station Wi-Fi](https://github.com/DIEHARDave/LaneTag)
is the ESP32 Wi-Fi reader, which also works with it but isn't needed.

> **Parts:** the printers, boards, readers and other gear that go with this project are listed at [projects.die-hard.net/gear](https://projects.die-hard.net/gear) (Amazon affiliate links).
>
> **New here?** [The LaneTag family: how the pieces work together](https://projects.die-hard.net/guides/lanetag-family) shows what each LaneTag tool does and which ones you need.

NFC/RFID filament tags and **Spoolman QR labels** for Klipper printers,
as one plugin:

* **Zmod** on the **Flashforge AD5X** (four-slot IFS) and the **Flashforge
  Creator 5** (four toolheads).
* **[Kiln OS](https://github.com/djvalic/kiln-os)** on the **Flashforge
  AD5X**, and on the **Snapmaker U1** with the heads' own readers
  (experimental, see [Snapmaker U1 (Kiln OS)](#snapmaker-u1-kiln-os)).
* **FLSUN T1 / T1 Pro** (formerly FLSUN_NFC), through
  [DeltaKit Updater](https://github.com/DIEHARDave/deltakit-updater).
* **[OpenCreator](https://opencreatorcfw.github.io/)** on the **Flashforge
  Creator 5 / 5 Pro**, as an `oc-plugin` plugin (AFC tool lanes). See
  [OpenCreator](#opencreator-creator-5--5-pro). New; not yet run on
  OpenCreator.
* **Any other Klipper printer with Moonraker** (Sovol, Voron, RatRig, ...):
  one toolhead, or the lanes of the
  [AFC-Klipper-Add-On](https://github.com/AFCProject/AFC-Klipper-Add-On).
  See [Other Klipper printers](#other-klipper-printers).
* **Sovol M1D** on its stock firmware: a tag for each of the seven heads,
  shown on Sovol's own screen too. With
  [LaneTag OrcaSync](https://github.com/DIEHARDave/lanetag-orcasync),
  regular OrcaSlicer prints on all seven heads and has the M1D's copy and
  mirror modes. The M1D profiles for it are on Orca Cloud:
  [Sovol M1D (LaneTag)](https://cloud.orcaslicer.com/b/44755deb88ec),
  with a [zip of the M1D's plate](https://drive.google.com/file/d/1bYzhkYMeS00hpLyvKz_7Mftd5ZlMXXLQ/view)
  ([setup steps](https://github.com/DIEHARDave/lanetag-orcasync#sovol-m1d-stock-firmware)).
  See [Other Klipper printers](#other-klipper-printers).

There are two ways to tell the printer which spool you are loading:

* **NFC tag:** hold a tagged spool to a USB reader plugged into the printer,
  or to a [network reader](#network-readers).
* **Spoolman QR label:** hold the spool's printed Spoolman label up to the
  printer's own camera. No extra hardware is needed. See
  [Spoolman QR labels](#spoolman-qr-labels).

Either way, a prompt asks which IFS slot or toolhead the spool goes in. You
pick one, or simply insert the filament into an empty slot, and the slot gets
the spool's material and color (on Kiln OS also its nozzle temperature). If
Spoolman is set up, the slot also gets the Spoolman spool.

```
NFC tag  ──► decode (Bambu, Creality, OpenSpool, OpenPrintTag, ...) ─┐
QR label ──► camera ──► decode (Spoolman label, OpenSpool, text) ────┤
                                                                     ▼
         look up in Spoolman (spool ID from the tag or label, or the tag's UID)
         ──► prompt: [Slot 1] [Slot 2] [Slot 3] [Slot 4]  or insert filament
         ──► Zmod:     slot color + material  (+ Spoolman spool via the AFC panel)
             Kiln OS:  IFS_SET_MATERIAL type, color, temperature
                       (+ SPOOLMAN_SET_SLOT with Kiln's spoolman plugin)
             Kiln OS + KILN_AFC:  Spoolman spool via AFC's SET_SPOOL_ID
```

LaneTag for Klipper was **zmod_nfc** (Zmod) and **KILN_NFC** (Kiln OS) until v0.2.0. To
move from either, see [Moving from zmod_nfc or KILN_NFC](#moving-from-zmod_nfc-or-kiln_nfc).

> **Status: early release.** On **Zmod**, tested end to end on an **AD5X**
> and a **Creator 5**: NFC tags with an **ACR122U** reader (and a **PN532**
> on the Creator 5), and printed Spoolman QR labels with each printer's
> camera (scan, prompt, slot assignment and filament insert). On **Kiln OS**
> (AD5X), the plugin loads, a CH340 "PN532 V2.0" board works through
> LaneTag for Klipper's own USB serial driver, and camera QR scanning reads generated
> codes; a tag read into a slot and a printed label have not been tried
> there yet. The decoders, the QR reader, both platforms' Klipper
> integration and the USB plumbing have unit tests, which pass under
> Python 3.8 (Zmod) and 3.14 (Kiln OS). The ACR1552U, PN5180 and RC522
> drivers have **not yet been run against physical readers**. Reports are
> very welcome (see [Reporting a tag](#reporting-a-tag)).

## Readers

| Reader | Connection | Tags | Notes |
|--------|------------|------|-------|
| **ACR1552U** | USB (CCID) | ISO 14443A + ISO 15693 | Plug in. Driven directly over usbfs; no pcscd needed. |
| **ACR122U** | USB (CCID) | ISO 14443A | Tested. MIFARE Classic is read through its internal PN532. |
| Other PC/SC readers: ACR1252U, ACR1255U, Identiv, ... | USB (CCID) | depends on the reader | Same driver: any reader with the PC/SC Part 3 storage-card commands. |
| **PN532** | USB-serial adapter (CH340, CP210x, PL2303, FTDI) | ISO 14443A | Tested with an all-in-one USB-C "PN532 V2.0" board (CH340E, HSU wired in). On other boards, set **HSU/UART** mode (both switches off on the common red and blue boards). Cannot read ISO 15693 (OpenPrintTag). |
| **[LaneTag Bridge](https://github.com/DIEHARDave/lanetag-bridge)** (lanetag-bridge) | USB: an ESP32 or XIAO SAMD21/RP2350 board with a PN532 (I2C or UART), an RC522 or a PN5180 (both SPI), which LaneTag for Klipper sees as a PN532 | ISO 14443A | One small board for any of the three chips; no setting needed (`reader: auto` or `pn532`). Tested with a PN532 on an ESP32-C3 on an AD5X; RC522 and PN5180 untested on hardware. See [LaneTag Bridge](#usb-bridge-for-pn532-rc522-and-pn5180). |
| **PN5180** | USB through [LaneTag Bridge](#usb-bridge-for-pn532-rc522-and-pn5180) | ISO 14443A (ISO 15693 not yet through the bridge) | The PN5180 has no USB of its own. Through the bridge it reads like a PN532; LaneTag for Klipper does not use the bridge's ISO 15693 commands yet, so OpenPrintTag needs an ACR1552U or LaneTag Station Wi-Fi for now. |
| **RC522** (MFRC522) | USB through [LaneTag Bridge](#usb-bridge-for-pn532-rc522-and-pn5180) | ISO 14443A | SPI only, so it needs the bridge. Power it from 3.3 V. Cannot read ISO 15693 (OpenPrintTag). |
| **[LaneTag Station Wi-Fi](https://github.com/DIEHARDave/LaneTag)** | Wi-Fi: an ESP32 with a PN532 (I2C or HSU), an RC522 (SPI) or a PN5180 (SPI) | ISO 14443A; also ISO 15693 with a PN5180 | A reader anywhere on the network, for one or several printers. No LaneTag Bridge needed: the ESP32 drives the RC522 and PN5180 itself. See [Network readers](#network-readers). |

`reader: auto` (the default) only opens readers that say what they are: CCID
readers (ACR122U, ACR1552U), and a LaneTag Bridge whose USB name is "LaneTag
Bridge" (on boards with native USB that set it). A USB-serial chip (CH340,
CP210x, FTDI, a Pico, an ESP32) says which chip it is, not what is wired to
it: on a printer that could be a probe, a filament unit or a display. So
LaneTag for Klipper never sends reader commands to such a port unless you
tell it to:

- **Pick it once:** run `NFC_FIND_READER`. It lists the USB serial ports;
  `NFC_FIND_READER PORT=2` tries only port 2 and, when a reader answers,
  keeps it by its `/dev/serial/by-id/...` name (in Moonraker's database), so
  boot order and other devices don't matter. Systems without those names
  (Zmod) keep the USB socket instead, as `usbport:1-1.2:1.0`, and which
  device was on it. Move the reader to another socket and it is followed
  there, as long as nothing is left in the old socket and it is the only
  free device of its kind; with two alike readers, pick again. The
  [scale page](#the-scale-page) and LaneTag for HelixScreen have the same
  picker. `FORGET=1` forgets it.
- **Or name it** in the config: `device: /dev/serial/by-id/...`. A `device:`
  wins over a picked port.

**Updating from 0.14 or older:** an install that already ran here (its
saved values or its git clone show it) gets the old search once more after the update (every USB-serial port that no
Klipper MCU uses, that no other section names and that nothing else has
open) and keeps the port it finds, so a PN532 on a CH340 goes on working
without a pick. After that the search is strict as above. If that one
search found nothing (the reader was unplugged), pick the port.

**Kiln OS on the AD5X** runs its own kernel, which has the CH340, CP210x,
FTDI, PL2303 and CDC-ACM drivers: readers show up as `/dev/ttyUSB*` or
`/dev/ttyACM*` and need nothing more. Kiln falls back to Flashforge's
stock 5.10 kernel only when its own kernel failed to start; that kernel
has no USB serial drivers, so USB readers wait until Kiln's own kernel is
back (`NFC_STATUS` says so).

Everything uses the Python standard library: no pyserial, libusb, pcscd or
pyscard. Neither firmware's Python ships them, and building them for the
AD5X's MIPS CPU is impractical.

## Tag formats

| Format | Tag | Readers | Notes |
|--------|-----|---------|-------|
| [OpenPrintTag](https://specs.openprinttag.org) (Prusa) | ICODE SLIX2 (ISO 15693) | ACR1552U, PN5180 (USB or LaneTag Station Wi-Fi) | CBOR. Remaining weight from the aux region. |
| [OpenSpool](https://openspool.io) | NTAG21x | all | JSON NDEF record. |
| [OpenTag3D](https://opentag3d.info) | NTAG21x / ISO 15693 | all | Spec 2.x, and the older 0.012 layout. |
| [TigerTag](https://tigertag.io) | NTAG21x | all | Offline ID database. |
| Bambu Lab | MIFARE Classic 1K | ACR1552U, PN532, PN5180, RC522 | Works out of the box. Tested with real Bambu Lab spool tags on a LaneTag Station Wi-Fi reader, whose decoder and keys match. |
| Creality (CFS) | MIFARE Classic 1K | ACR1552U, PN532, PN5180, RC522 | Works out of the box, encrypted tags included. Tested with a PN532 on an AD5X (Kiln OS + AFC): a Creality Hyper PLA tag read, matched its Spoolman spool and was linked to it. |
| Snapmaker (U1) | MIFARE Classic 1K | ACR1552U, PN532, PN5180, RC522 | Works out of the box: the key derivation is [published](https://github.com/DnG-Crafts/U1-RFID/blob/main/docs/U1%20Tag%20Protocol.md). The tag's RSA signature is not checked, so re-written tags read too. |
| Anycubic (ACE) | NTAG21x | all | |
| Elegoo | NTAG21x | all | Tested with a PN532 on a Creator 5 (Zmod). |
| Qidi | MIFARE Classic 1K | ACR1552U, PN532, PN5180, RC522 | |
| [SpoolEase](https://spoolease.io) | NTAG21x | all | URL record. |
| Spoolman references | any NDEF tag | all | `web+spoolman:s-<id>` / `.../spool/show/<id>` links, and [nfc2klipper](https://github.com/bofh69/nfc2klipper) `SPOOL:<id>` text. The same links work as [QR labels](#spoolman-qr-labels). |
| Plain text | any NDEF tag | all | `PLA:FF0000`, `PETG #00FF00`, `PLA Silk;123456;Brand`. Also as QR codes. |
| NDEF on MIFARE Classic, Type 4 (DESFire) | | ACR1552U, PN532 | All of the NDEF formats above. |
| Any other tag | | all | Its UID is still matched against Spoolman spools. |

**Vendor keys:** the Bambu, Creality and Snapmaker keys are built in, from
their public write-ups (the
[Bambu Research Group RFID guide](https://github.com/Bambu-Research-Group/RFID-Tag-Guide),
the Creality CFS RFID research and the
[DnG-Crafts U1 Tag Protocol](https://github.com/DnG-Crafts/U1-RFID/blob/main/docs/U1%20Tag%20Protocol.md)),
so these tags read without any setup. The `bambu_key`, `creality_key`,
`creality_encryption_key` and `snapmaker_key` options can override them; an
override is checked against the key's known SHA-256 at startup.

## Install

Every installer below except Kiln OS's and OpenCreator's `oc-plugin`
(which download nothing) also installs the screen plugin,
[LaneTag for HelixScreen](https://github.com/DIEHARDave/lanetag-helixscreen),
when the printer has HelixScreen and the plugin isn't there yet. It does
that once: an update doesn't bring it back if you remove it. It gets no
update entry: [Printer Plugins](https://github.com/DIEHARDave/helix-plugin-manager)
updates it, or run its `manual-install.sh` again. To skip it on a manual
install, set `LANETAG_SCREEN=no` (Zmod: delete the screen plugin
afterwards). On Kiln OS and OpenCreator, install it from HelixScreen's
Printer Plugins. Then turn it on in HelixScreen: Settings > Plugins >
LaneTag.

### Zmod

1. Add the section in
   [`lanetag-klipper.moonraker.conf.example`](lanetag-klipper.moonraker.conf.example) to
   `mod_data/user.moonraker.conf`, then restart Moonraker. Moonraker's update
   manager now keeps the plugin up to date (release tags only). Keep the
   section's name `[update_manager lanetag_klipper]`: Zmod finds the plugin
   by it.
2. Run:

   ```gcode
   ENABLE_PLUGIN name=lanetag_klipper
   ```

Zmod clones the repository into `mod_data/plugins/lanetag_klipper` and runs
`install.sh`, which links `lanetag_klipper.py` into Klipper's extras
directory (native Klipper and Klipper 13). Zmod then restarts Klipper. The
plugin works with its defaults.

To remove it, run `DISABLE_PLUGIN name=lanetag_klipper`.

### Kiln OS

Needs Kiln OS 1.0 or later (plugin API 1.6). On Kiln v0.0.x, use the
`kiln-v0` branch (FF_NFC 0.2, the `screen.conf` hook).
From Kiln OS v1.0.1 it is in Kiln's plugin catalog: Settings > Plugins >
Community on the touch screen. On older Kiln OS, clone it over SSH (Kiln's
default password is `root`):

```sh
cd /data/ad5x/plugins
su klipper -s /bin/sh -c 'git clone https://github.com/DIEHARDave/lanetag-klipper.git lanetag_klipper'
```

Then in the console (Fluidd, Mainsail or HelixScreen):

```
ENABLE_PLUGIN NAME=lanetag_klipper
```

Kiln enables the plugin and restarts Klipper. Plug the reader in and run
`NFC_STATUS`: it names the reader once it is found, and says what is
missing if it isn't. Fluidd > Settings > Software Updates then lists
`lanetag-klipper`. After an update, `RESTART` Klipper.

**No root part.** Kiln OS's own kernel has the USB serial drivers, gives
group `dialout` (which `klipper` is in) the `/dev/ttyUSB*` and
`/dev/ttyACM*` nodes and group `klipper` the CCID readers, so the plugin
runs entirely as user `klipper`. v0.11 to v0.12.1 shipped a root part
(`root/`, `ENABLE_PLUGIN ... ROOT=1`) with a USB watcher for Flashforge's
stock kernel, which Kiln only falls back to when its own kernel failed to
start. If you enabled it, `NFC_STATUS` says how to remove root's copy:
`DISABLE_PLUGIN NAME=lanetag_klipper`, then
`ENABLE_PLUGIN NAME=lanetag_klipper` (Kiln runs the old copy's
`uninstall.sh`). Leaving it does no harm.

**From FF_NFC 0.2 or KILN_NFC (the `screen.conf` hook):** `NFC_STATUS`
reports the old hook. Remove it over SSH as root: delete
`/data/ad5x/ff-nfc-hook.sh` (KILN_NFC: `/data/ad5x/nfc-hook.sh`), its line
in `/data/ad5x/screen.conf`, and reboot.

To remove the plugin: `REMOVE_PLUGIN NAME=lanetag_klipper`, or
`DISABLE_PLUGIN NAME=lanetag_klipper` to keep the clone.

### FLSUN T1 / T1 Pro

Turn on `lanetag-klipper` in DeltaKit Updater's PLUGINS window (or set
`lanetag-klipper: yes` in `deltakit_plugins.cfg`). It was FLSUN_NFC, then
`lanetag-nfc`: where either is on, DeltaKit Updater's next run swaps it for
lanetag-klipper by itself. Your own settings go in a `[lanetag_klipper]`
section in `lanetag_klipper_user.cfg` next to `printer.cfg` (up to v0.11
`[flsun_nfc]` in `flsun_nfc_user.cfg`, which the plugin renames). By hand,
as the pi user: clone
this repository to `~/lanetag-klipper` and run
`~/lanetag-klipper/flsun/install.sh`.

### OpenCreator (Creator 5 / 5 Pro)

[OpenCreator](https://opencreatorcfw.github.io/) installs it as a plugin
([`opencreator-plugin.json`](opencreator-plugin.json)). Over SSH on the
printer:

```sh
oc-plugin install https://github.com/DIEHARDave/lanetag-klipper.git
```

`oc-plugin` links the Klipper module and `lanetag_klipper.cfg`, restarts Klipper, and
adds the plugin to Fluidd/Mainsail's Software Updates as
**oc-plugin-lanetag-klipper** (`oc-plugin update lanetag-klipper` works too). It runs
the generic Klipper platform, so everything under
[Other Klipper printers](#other-klipper-printers) applies: a scan asks which
tool (or goes to the tool you insert filament into), and the tool's AFC lane
gets the Spoolman spool with `SET_SPOOL_ID`, or a plain tag's material and
color. Then plug a reader into the printer's USB port and run `NFC_STATUS`.

* Klipper runs as root on the printer, so no udev rule or group is needed.
* Your own settings go in a `[lanetag_klipper]` section in `printer.cfg`.
  OpenCreator includes plugin configs after `printer.cfg`, but the plugin's
  own `[lanetag_klipper]` sets no options, so yours still apply.
* With Klipper on a Raspberry Pi (tunneled printer), plug the reader into
  the Pi and run `oc-plugin install` there, or use
  [`klipper/install.sh`](#other-klipper-printers).
* Camera QR labels use `http://127.0.0.1/webcam/?action=snapshot`; set
  `qr_snapshot_url` if your camera is elsewhere.

`oc-plugin remove lanetag-klipper` removes it again (`oc-plugin disable
lanetag-klipper` keeps it installed). Installed before v0.9.1, it is
`lanetag-nfc` there: `oc-plugin remove lanetag-nfc`, then install it again
with the command above.

### Other Klipper printers

For a printer running mainline Klipper and Moonraker, such as a Sovol, a
Voron or a RatRig (KIAUH-style install: `~/klipper`, `~/printer_data`). As
the user Klipper runs as, over SSH:

```sh
cd ~
git clone https://github.com/DIEHARDave/lanetag-klipper.git
~/lanetag-klipper/klipper/install.sh
```

The installer links the Klipper module, adds `[include lanetag_klipper.cfg]` to
`printer.cfg` (above the `SAVE_CONFIG` block; a backup is kept as
`printer.cfg.lanetag_klipper.bak`), installs a udev rule so Klipper can open the
reader, adds the update entry to Fluidd/Mainsail's Software Updates, and
restarts Moonraker and Klipper. Other paths: `PRINTER_DATA=...` and
`KLIPPER_DIR=...` before the command. Then plug in a reader and run
`NFC_STATUS`.

* **One toolhead:** a scan needs no prompt. The tag's Spoolman spool
  becomes the active spool, so Spoolman tracks its usage; a tag that isn't
  in Spoolman clears the active spool (`clear_active_spool: False` keeps
  it). `lane_data` slot 1 gets the spool for OrcaSlicer and HelixScreen.
* **Several toolheads** (a toolchanger or IDEX printer: `[extruder]`,
  `[extruder1]`…, or a `[toolchanger]` whose tools share an extruder, such
  as the Sovol M1D; no AFC): a scan asks which head (Head
  T0, Head T1…). The head's spool is kept in `save_variables`
  (`lanetag_slot<n>_spool`, slot n = head T(n-1)) and `lane_data` lane n-1
  gets it for OrcaSlicer and HelixScreen. Moonraker's active spool follows
  the active head on every extruder change, so Spoolman books usage on the
  spool that prints (`head_active_spool: False` turns that off). Needs
  `[save_variables]` to keep the spools over a restart. *Experimental.*
* **Sovol M1D (stock firmware):** the seven heads come from Sovol's `[toolchanger]`. A scan
  asks which head, or goes to the head whose filament you insert next (its
  own filament sensors), and pressure advance values follow each head's
  nozzle size as set on the screen. SSH login is `sovol` / `sovol`.
  The head's filament goes onto Sovol's own screen too: material, color,
  brand and nozzle temperatures, which SovolSlicer's sync reads as well
  (`sovol_screen: False` leaves the screen alone). It only goes that way: a
  filament picked on the screen doesn't reach LaneTag. The brand is `Sovol`
  or `Generic`, the two the screen has, and silk PLA shows as `PLA`, its
  name in SovolSlicer's files, so the screen doesn't warn about a mismatch.
  A tag that doesn't say its material leaves the screen as it was. The
  stock firmware has no `[spoolman]` section: add yours to
  `moonraker.conf`. *Scans and the screen are tested on a real M1D.*
* **With AFC:** a scan asks which lane, or goes to the lane you insert the
  filament into. A Spoolman spool goes to the lane with `SET_SPOOL_ID`, a
  plain tag sets the lane's material and color.
* **Readers:** USB PN532 boards (CH340, CP2102), RC522/PN5180 through the
  [LaneTag Bridge](#usb-bridge-for-pn532-rc522-and-pn5180), and PC/SC readers
  such as the ACR122U. Only CCID readers and LaneTag Bridges that name
  themselves are found by themselves; pick a reader on a USB-serial chip
  once with `NFC_FIND_READER` (or name it with `device:`). If
  `pcscd` runs on the printer, it takes the ACR122U first: the installer
  says how to stop it. A new `dialout`/`plugdev` group membership needs a
  reboot.
* **Camera QR labels** use `http://127.0.0.1/webcam/?action=snapshot`
  (crowsnest behind Mainsail or Fluidd); set `qr_snapshot_url` otherwise.

`~/lanetag-klipper/klipper/uninstall.sh` removes it again (in a clone made
before v0.9.1: `~/lanetag-nfc/klipper/uninstall.sh`).

### Snapmaker U1 (Extended Firmware)

**Experimental.** On a Snapmaker U1 running paxx12's
[Extended Firmware](https://github.com/paxx12-snapmaker-u1/SnapmakerU1-Extended-Firmware),
LaneTag for Klipper can replace OpenRFID: it reads the U1's own four slot
readers (two FM175xx chips) with no extra hardware.

* A slot is read when the U1 asks for it: when filament is loaded, at
  start-up for loaded heads, or on `FILAMENT_DT_UPDATE` /
  `NFC_RESCAN [SLOT=<1-4>]`. The coils are not polled otherwise.
* The result goes to Snapmaker's `filament_detect`, as OpenRFID sends it:
  the tag's filament data (vendor, material, subtype, temperatures,
  colors) and its UID, or only the UID for a plain sticker. The screen,
  the slicer sync and PAXX SpoolLink take it from there.
* **SpoolLink puts the spool on the head**: it finds the spool that holds
  the tag's UID in `card_uids` and puts the spool's details on the head.
  Before the U1 sees a read, LaneTag for Klipper makes sure that spool
  exists. It looks the UID up, or takes the one spool with the tag's vendor,
  material and color. If no spool matches, it adds one
  (`spoolman_auto_create: True`, the default here). Then it adds the UID to
  the spool's `card_uids`. So a Snapmaker spool loaded for the first time
  shows up in Spoolman, and SpoolLink no longer reports
  `no spool found for card`. A tag without filament data (a plain sticker)
  is not added. `spoolman: False` leaves Spoolman to SpoolLink alone.
* `NFC_TEST_SCAN` and `NFC_QR_SCAN` ask which toolhead and send it the
  same data. `NFC_QR_SCAN` uses the U1's internal camera at
  `http://127.0.0.1/webcam/snapshot.jpg` (about one frame a second).

Install: copy the repository to `/oem/printer_data/lanetag-klipper` (the
U1 has no git), then as root:

```sh
bash /oem/printer_data/lanetag-klipper/snapmaker_u1/install.sh
```

It links the Klipper module, adds `extended/klipper/lanetag_klipper.cfg`, adds
a **LaneTag for Klipper** choice to Firmware Config's **Filament
Detection** setting and picks it (OpenRFID and the stock reader stop), and
restarts Klipper.

**Filament Detection** is then the switch. LaneTag for Klipper reads the
heads only while it is **LaneTag for Klipper** (or **External**). Pick
**Snapmaker** or **OpenRFID** there and it goes idle and leaves the readers
alone; `NFC_STATUS` says so. Pick **LaneTag for Klipper** again to switch
back. The choice comes from a file the installer copies into the
firmware's `firmware-config/functions` folder, so a firmware update
removes it, together with the module link.

Extended Firmware resets the root file system on every reboot, which would
remove the module link, and Klipper would then stop on the unknown
`[lanetag_klipper]` section. So the installer creates `/oem/.debug`, the firmware's
own flag that keeps those changes across reboots. Other changes you make
outside `/oem` are kept as well. **Reset Extended** in Firmware Config
removes the flag again. A firmware update still removes the module link, so
run the installer again afterwards.

**Updating.** The U1's Moonraker has no update manager, so Fluidd and
Mainsail show no update for it. Instead, as root:

```sh
bash /oem/printer_data/lanetag-klipper/snapmaker_u1/update.sh
```

It downloads the newest release (the newest `vX.Y.Z` tag), puts it in place
of the folder and runs `install.sh` again; your settings in
`extended/klipper/lanetag_klipper.cfg` stay as they are (up to v0.11 the
file was `lanetag_nfc.cfg` with `[ff_nfc]`; `install.sh` moves it over). If that version is
already installed it stops (`FORCE=1` installs it again). To try work on
`main` that is not released yet, run it as
`CHANNEL=main bash .../update.sh` (or `bash .../update.sh main`); the next
plain run goes back to the newest release. If `install.sh` fails, the
previous copy is put back. A copy installed before `update.sh` existed
does not have it: copy the new release over the folder by hand once.

`snapmaker_u1/uninstall.sh` removes the Firmware Config choice and puts the
previous detection system (OpenRFID) back. It removes `/oem/.debug` only if
the installer created it.

### Snapmaker U1 (Kiln OS)

**Experimental: run in the simulator only, not yet on a printer.** On a
Snapmaker U1 with Kiln OS the plugin reads the heads' own four slot readers,
as on Extended Firmware. Install it as on any [Kiln OS](#kiln-os) printer,
then turn Snapmaker's reader off in `printer.cfg` and `RESTART`:

```ini
[fm175xx_reader]
enabled: False
```

That section is the switch: while Snapmaker's reader is on, LaneTag for
Klipper stays idle and leaves the readers alone, and `NFC_STATUS` says so.
Remove it before you disable the plugin, or nothing reads the tags.

Slots are read when the U1 asks (filament loaded, start-up,
`FILAMENT_DT_UPDATE`, `NFC_RESCAN`). A head gets the tag's vendor, material,
subtype, temperatures and colors. A Kiln OS version that can't hand the
readers over is reported by `NFC_STATUS`.

Kiln OS has no SpoolLink, so the plugin keeps each head's Spoolman spool
itself: the spool the tag (or a QR label) found, in `save_variables`
(`lanetag_slot1_spool` to `lanetag_slot4_spool`) when the config has a
`[save_variables]` section, else in `lanetag_head_spools.json` next to
`printer.cfg` (Kiln's U1 config has no `[save_variables]`), so a restart
keeps them even when a tag doesn't face its reader at start-up. A tag with no Spoolman spool, an unload or
`FILAMENT_DT_CLEAR` leaves the head without one. Moonraker's active spool
then follows the head that prints, so Spoolman charges each head's
filament to its own spool. It needs a `[spoolman]` section in Moonraker's
config; `head_active_spool: False` turns it off. A head without a spool
clears the active spool while it prints. `SET_SPOOL_ID LANE=lane2
SPOOL_ID=12` sets a head's spool by hand (`SPOOL_ID=` empty clears it).
The heads' spools are in the `lanetag_klipper` object's `head_spools`, which
LaneTag OrcaSync reads. Don't also link spools to the heads in HelixScreen: until HelixScreen
reads `switches_active_spool`, both would switch it.

**With AFC** ([afc-kiln](https://github.com/DIEHARDave/afc-kiln) v0.5.0 or later, experimental on the U1) every head is
an AFC lane, `e0` to `e3`, and AFC keeps the spools: a spool found on a tag goes
to the head's lane with AFC's `SET_SPOOL_ID`, once AFC has finished its `PREP`.
LaneTag then keeps no spool itself, and AFC switches the active spool. Spools
kept from before AFC was installed move to its lanes. A tag without a Spoolman
spool clears the lane's spool; no tag at all leaves it. AFC refuses a spool
without a remaining weight in Spoolman; LaneTag then names the toolhead and the
reason. Set the weight in Spoolman and scan it again. A new spool that LaneTag
adds always has a weight ([1000 g](#assumed-weight) when it isn't known).

## Renamed to lanetag_klipper (v0.12.0)

Up to v0.11 the plugin's own name was `ff_nfc`: the Klipper section and
object, the Zmod and Kiln OS plugin and folder, the Zmod update entry
(`[update_manager ff_nfc]`) and `ff_nfc.cfg`. On the FLSUN T1 it was
`[flsun_nfc]`. From v0.12.0 all of these are `lanetag_klipper`. The
`NFC_*` commands, your settings and the slots' spools stay as they are.

An updated printer moves over by itself. The update keeps the old entry
files, so Klipper first starts under the old name. About 10 seconds after
Klipper is ready (not while printing) the plugin renames what the old name
was in, keeps a copy of each file it changes as
`<file>.before-lanetag_klipper`, and restarts Klipper (and Moonraker where
its config changed):

* **Zmod:** the folder `mod_data/plugins/ff_nfc` becomes
  `mod_data/plugins/lanetag_klipper`; `plugins.cfg` includes
  `plugins/lanetag_klipper/lanetag_klipper.cfg`; the update entry in
  `user.moonraker.conf` becomes `[update_manager lanetag_klipper]` with the
  new path; `[ff_nfc]` in `user.cfg` becomes `[lanetag_klipper]`; the
  extras links follow. Software Updates then shows `lanetag_klipper`, and
  `ENABLE_PLUGIN`/`DISABLE_PLUGIN` take `name=lanetag_klipper`.
* **Kiln OS:** the folder `/data/ad5x/plugins/ff_nfc` becomes
  `/data/ad5x/plugins/lanetag_klipper`, with its `plugins.cfg` include and
  `[ff_nfc]` in `local.cfg`. Kiln keeps root's copy of the old root part
  under the old name. From v0.12.2 the plugin has no root part, so
  nothing needs moving: if you had it on (`ROOT=1`),
  `DISABLE_PLUGIN NAME=ff_nfc` removes the old copy and its boot script
  (`NFC_STATUS` reminds you). On v0.12.1 the move needed three commands
  (`DISABLE_PLUGIN NAME=lanetag_klipper`,
  `ENABLE_PLUGIN NAME=lanetag_klipper ROOT=1`,
  `DISABLE_PLUGIN NAME=ff_nfc`); if you ran them, see
  [No root part](#kiln-os) for removing the copy they made. Until
  Kiln's plugin list drops its `ff_nfc` entry, the plugin screen offers
  both names: install only `lanetag_klipper`. If you end up with both,
  the plugin leaves them alone and asks you to `REMOVE_PLUGIN` the one not
  in use.
* **FLSUN T1:** `[include flsun_nfc.cfg]` becomes
  `[include lanetag_klipper.cfg]`, `flsun_nfc_user*.cfg` becomes
  `lanetag_klipper_user*.cfg` with `[lanetag_klipper]`, and both Klippers'
  module links follow. `flsun/install.sh` (DeltaKit Updater runs it) does the
  same and renames the udev rules.
* **Other Klipper printers:** `[include ff_nfc.cfg]` and `[ff_nfc]` in the
  config folder's `.cfg` files, the config link and the module link.
  Running `klipper/install.sh` again does the same.
* **Snapmaker U1:** `update.sh` runs `install.sh`, which moves
  `extended/klipper/lanetag_nfc.cfg` to `lanetag_klipper.cfg` with
  `[lanetag_klipper]` and relinks the module.
* **OpenCreator:** `oc-plugin` links what `opencreator-plugin.json` names,
  now `klipper/lanetag_klipper.py` and `lanetag_klipper.cfg`. Rename a
  `[ff_nfc]` section in `printer.cfg` to `[lanetag_klipper]` (it still
  works until you do).

A `[ff_nfc]` (or `[flsun_nfc]`) section the move missed still works: its
settings apply to `[lanetag_klipper]`, and the plugin's log says so.
`NFC_STATUS` says when the move couldn't finish. Network readers and
screens: the endpoints answer under `/printer/ff_nfc/...` as well, and
LaneTag Station Wi-Fi, LaneTag for HelixScreen and LaneTag OrcaSync find
either name from their releases after this one. The tag keys in
`lane_data` are `lanetag_uid` and `lanetag_name` (`ff_nfc_uid` and
`ff_nfc_name` before are read and replaced), and the slot spools in
`save_variables` are `lanetag_slot<n>_spool` (`ff_nfc_slot<n>_spool` is
still read).

## Update entry renamed (v0.9.1)

Up to v0.9.0 the update entry had older names: `ff_nfc` on Zmod and Kiln,
`lanetag-nfc` on the FLSUN T1, other Klipper printers and OpenCreator. From
v0.9.1 it is `lanetag-klipper` everywhere. What changes by itself:

* **Kiln OS:** with the update. Software Updates shows the new name once
  Moonraker restarts.
* **Zmod:** Zmod finds a plugin by its update entry's name, which must be
  the plugin's folder name, so v0.9.1 to v0.10.x, which renamed it
  `lanetag-klipper`, broke `ENABLE_PLUGIN name=ff_nfc` ("not found") and
  the install step after updates. v0.11 named it back `ff_nfc`; from
  v0.12.0 entry and folder are both `lanetag_klipper` (see above).
* **FLSUN T1:** DeltaKit Updater swaps the `lanetag-nfc` plugin for
  `lanetag-klipper` at its next run, with your settings.
* **Other Klipper printers:** run `klipper/install.sh` again after the
  update. It renames `lanetag-nfc.conf` to `lanetag-klipper.conf` and the
  include in `moonraker.conf`, keeping your settings.
* **OpenCreator:** the plugin id changed, so `oc-plugin remove lanetag-nfc`
  and install it again (see [OpenCreator](#opencreator-creator-5--5-pro)).

## Moving from zmod_nfc or KILN_NFC

The Klipper section is now `[lanetag_klipper]` and the plugin is
`lanetag_klipper` on both firmwares; the `NFC_*` commands are unchanged, so macros keep working.
Slots set before keep their Spoolman spools and lane data.

**From zmod_nfc (Zmod):** the two can't be loaded together (they have the
same commands), and Klipper stops on a `[zmod_nfc]` section in `user.cfg`
once zmod_nfc is gone, after which the plugin commands can't run. So, in
this order:

1. If `mod_data/user.cfg` has a `[zmod_nfc]` section, comment it out
   (`#` in front of each line) for now.
2. `DISABLE_PLUGIN name=zmod_nfc`
3. In `mod_data/user.moonraker.conf`, replace the
   `[update_manager zmod_nfc]` section with the one in
   [`lanetag-klipper.moonraker.conf.example`](lanetag-klipper.moonraker.conf.example), and
   restart Moonraker.
4. `ENABLE_PLUGIN name=lanetag_klipper`
5. If you commented a section out in step 1, put it back as `[lanetag_klipper]`
   and `RESTART`.
6. Delete `mod_data/plugins/zmod_nfc`.

**From KILN_NFC (Kiln OS):**

1. `DISABLE_PLUGIN NAME=nfc`
2. If `local.cfg` has a `[kiln_nfc]` section, rename it to `[lanetag_klipper]`.
3. [Install LaneTag for Klipper](#kiln-os), then remove KILN_NFC's hook
   over SSH as root: `/data/ad5x/nfc-hook.sh` and its line in
   `/data/ad5x/screen.conf` (`NFC_STATUS` reports it while it is there).
4. Delete `/data/ad5x/plugins/nfc`.

LaneTag Station Wi-Fi finds LaneTag for Klipper by itself from its next release on; until a printer is
moved over, it keeps talking to zmod_nfc there.

## Configuration

[`lanetag_klipper.cfg`](lanetag_klipper.cfg) lists every option (Kiln OS includes it through
`plugin.cfg`). Plugin updates replace that file, so put your settings in a
section of your own, in `mod_data/user.cfg` on Zmod or `local.cfg` on Kiln
OS:

```ini
[lanetag_klipper]
prompt_timeout: 90
spoolman_auto_create: True
```

Klipper merges both `[lanetag_klipper]` sections, and yours wins. Options for the
other firmware are accepted and ignored, so the same section works on every
printer. The QR label options start with `qr_`; see
[Spoolman QR labels](#spoolman-qr-labels).

## Using it

A Snapmaker spool scanned for the first time, shown on HelixScreen. It is not
in Spoolman yet, so the prompt offers **Add to Spoolman**:

![NFC prompt for a Snapmaker PLA SnapSpeed tag, with slot buttons and an Add to Spoolman button](docs/images/prompt-new-spool.png)

The same spool after adding it, now matched to Spoolman spool 15:

![NFC prompt for the same tag showing Spoolman spool 15 and the slot buttons](docs/images/prompt-spoolman-spool.png)

1. Hold a tag to the reader (or scan a [QR label](#spoolman-qr-labels)). A
   prompt appears in Mainsail, Fluidd and HelixScreen, showing the filament
   and one button per IFS slot (or `T0`-`T3` on the Creator 5). Empty slots
   are highlighted.
2. Tap a slot, **or insert the filament into an empty slot** within the
   prompt timeout. Inserting also works on screens that cannot show prompts,
   such as the stock Flashforge screen.
3. The slot gets the spool:
   * **Zmod:** material and color. On the Creator 5, the color is snapped to
     the closest color in its palette for Zmod's screen; lane_data
     (OrcaSlicer, HelixScreen) keeps the tag's exact color.
   * **Kiln OS:** material, exact color and nozzle temperature through
     Kiln's `IFS_SET_MATERIAL`, so HelixScreen, auto-refill and OrcaSlicer
     (through Kiln's lane data) see it. Kiln takes any material name, so
     the tag's material is kept as it is (ASA stays ASA, `PLA Silk` becomes
     `PLA-SILK`). `set_temperature: False` leaves the temperature alone.

Zmod normally asks for the color and material after you insert filament
(after the AD5X IFS loads it, or when a Creator 5 head sensor sees it). For a
slot set from a tag, LaneTag for Klipper skips that popup. If the tag's prompt is still
open when the popup would appear, LaneTag for Klipper assigns the spool to that slot
instead. Set `skip_zmod_color_prompt: False` to keep Zmod's popup.

Tags are ignored, and QR scanning is off, while printing unless
`scan_while_printing: True`.

### Beeps

The printer's speaker beeps after each scan: a short high beep when the tag
was read, a longer low one when it left the reader too soon or has no
filament data (or was ignored while printing). `beep: False` turns it off;
`scan_gcode` / `scan_error_gcode` run a macro instead. `NFC_STATUS` shows
whether the speaker was found.

Zmod's `M300` does not reach the AD5X speaker, so the plugin drives it with
Flashforge's `cmd_pwm` directly. On Kiln's own kernel the beep goes through
Kiln's `ad5x-sound`. On the stock Flashforge kernel Kiln finds no speaker
and its `M300` is silent; LaneTag for Klipper then uses `cmd_pwm` too, with the
printer's vendor libraries. Kiln doesn't ship `cmd_pwm`, so this works on
printers that ran Zmod before (its copy is still in `/data/config/mod_data`),
and only when something gives Klipper access to `/dev/jz_pwm` (the root
part up to v0.12.1 did). Kiln uses the stock kernel only as a fallback.

### With Spoolman

When Moonraker has a `[spoolman]` section:

* A tag or QR label that names a spool (a Spoolman label or link,
  nfc2klipper `SPOOL:`, OpenSpool `spool_id`) selects that spool.
* Otherwise the tag's UID is looked up in the spools' `card_uids` field (the
  same field [zmod_afclite](https://github.com/DIEHARDave/zmod_afclite) uses),
  in Spoolman's own tag list (Spoolman 0.27 and later) or in nfc2klipper's
  `nfc_id` field.
* Then, with `spoolman_match_filament: True` (the default), a tag with
  filament data matches the spool whose filament has the tag's vendor,
  material and exact color - if there is only one. This finds a Snapmaker
  spool by its second tag, or a spool added by hand; the tag's UID is then
  recorded on it (see `bind_card_uid`).
* An unknown tag that carries filament data can be added with the prompt's
  **Add to Spoolman** button, or automatically with
  `spoolman_auto_create: True`.
* <a id="assumed-weight"></a>**With AFC, a new spool of unknown weight is added
  as a full 1000 g spool**, on every printer, because AFC refuses a spool without
  a weight. That happens when the tag has no weight (OpenSpool, for example) and
  the same filament in Spoolman has none either. LaneTag then says
  `1000 g assumed`. For a smaller or partly used spool, correct the weight in
  Spoolman. Without AFC, or with `[AFC] disable_weight_check: True`, the weight
  stays empty. Spools already in Spoolman are never changed.
* With `bind_card_uid: True` (the default), assigning a spool records the
  tag's UID on it, so the same tag is recognized next time even if it has no
  data of its own.

On **Zmod** with an AFC panel, assigning a Spoolman spool goes through its
`SET_SPOOL_ID`: Zmod's own panel (Zmod 1.7.5 and later, turned on with
`SAVE_ZMOD_DATA AFC=1`) or, on older Zmod, the
[zmod_afclite](https://github.com/DIEHARDave/zmod_afclite) plugin. Each IFS
lane then tracks its own spool, and Moonraker's active spool follows
whichever lane is loaded. Zmod's panel does not record tag UIDs, so LaneTag for Klipper
binds the tag to the spool itself. Without an AFC panel, LaneTag for Klipper writes the color and material itself, saves the spool
ID per slot in `save_variables`, and sets the active spool when the slot is
the one loaded.

On **Kiln OS** with **Kiln's spoolman plugin** on (`INSTALL_PLUGIN
NAME=spoolman ENABLE=1`), the assignment runs `SPOOLMAN_SET_SLOT`: each
slot keeps its spool, and the spool becomes Moonraker's active spool
whenever that slot loads. Without it, the spool is made active only when
its slot is the one loaded at the time.

On **Kiln OS** with **[KILN_AFC](https://github.com/DIEHARDave/afc-kiln)**
(the full AFC on the IFS), a Spoolman spool goes to the slot's AFC lane with
`SET_SPOOL_ID`, as on Zmod: AFC keeps the lane's spool, takes its material,
color and weight from Spoolman, sets Moonraker's active spool when the lane
loads and writes the lane data; KILN_AFC passes material and color on to
Kiln. A spool still on another lane is taken off that lane first. A tag
without a Spoolman spool clears the lane's old spool and sets the slot with
`IFS_SET_MATERIAL`, which KILN_AFC copies into the lane. Kiln's spoolman
plugin can stay on: KILN_AFC keeps its slot spools the same as AFC's lanes
(`sync_spools`), so both set the same active spool. With an older KILN_AFC,
LaneTag for Klipper says to update it or turn the plugin off. Either way Spoolman
tracking itself runs through Moonraker's `[spoolman]`.

Two Snapmaker spools assigned from their tags to IFS lanes E2 and E3, in
zmod_afclite's AFC panel (Zmod's own panel names them lane3 and lane4) in Mainsail. Hovering over a lane's spool shows its
Spoolman details:

![AFC panel with four IFS lanes; lanes E2 and E3 hold Snapmaker PLA SnapSpeed spools, with a tooltip showing Spoolman spool 14](docs/images/afclite-lanes.png)

Without Spoolman, only the tag's material and color are used.

### Lane data for OrcaSlicer and HelixScreen

Moonraker's `lane_data` (which OrcaSlicer and HelixScreen read) has one
writer per printer, as the
[lane-status-spec](https://github.com/prestonbrown/lane-status-spec) sets
out: the module that owns the slots. LaneTag for Klipper is a tag reader, so by default
(`lane_data: auto`) it hands the spool to that writer and leaves the entry
alone:

| Printer | Writes `lane_data` | LaneTag for Klipper hands the spool over with |
|---|---|---|
| AFC (zmod_afc_full, afc-kiln) | AFC | `SET_SPOOL_ID` |
| Zmod, no HelixScreen | Zmod's slot mirror | `SET_SPOOL_ID` (AFC panel) or `CHANGE_ZCOLOR` |
| Zmod + HelixScreen + zmod_afcplus | zmod_afcplus | `SET_SPOOL_ID` (AFC panel) |
| Kiln OS without AFC | Kiln's `kiln_lanes` | `IFS_SET_MATERIAL` (with the spool's details from Kiln OS v1.0.1), `SPOOLMAN_SET_SLOT` |
| Zmod + HelixScreen without zmod_afcplus, FLSUN T1 | nobody: LaneTag for Klipper | |

`NFC_STATUS` names the writer. Zmod stores only palette colors, so for a
tag whose spool is not in Spoolman OrcaSlicer sees the nearest palette
color there. `lane_data: always` writes the entry after every assignment
anyway, as FF_NFC 0.3 and older did; `lane_data: off` never does.

Where LaneTag for Klipper writes the entry, it adds the spool's details to it:
material, color, Spoolman `spool_id`, name, vendor and nozzle and bed
temperatures. A Spoolman spool whose filament has an `orca_filament_id`
extra field (OrcaSlicer's `OF...` id, as spoolman-lane-sync uses it) also
gives `filament_id`, so OrcaSlicer picks that exact filament preset instead
of a generic one. Numbers and Bambu `GF` codes there are skipped. The entry
is found by its `lane` field, so this works with
the AD5X's `lane1`..`lane4` and the Creator 5's `T0`..`T3` keys alike.

* **Zmod:** other keys in the entry, such as zmod_afcplus's, are kept.
* **Kiln OS v1.0.1 and newer** (plugin API 1.12): LaneTag for Klipper sends the
  spool's details with `IFS_SET_MATERIAL` (`SPOOL_ID=`, `VENDOR=`, `NAME=`,
  `FILAMENT_ID=`, `BED_TEMP=`), Kiln keeps them with the slot and
  `kiln_lanes` writes them into `lane_data`, so Kiln stays the only writer
  ([kiln-os#101](https://github.com/djvalic/kiln-os/issues/101)). Every scan
  sends all five; an empty one clears what the slot's previous spool left.
  Kiln refuses the whole command when a vendor or name holds `"`, `'`,
  `\`, `;` or `%`, so LaneTag for Klipper leaves those characters out (a tag's
  `PLA-CF 15%` arrives as `PLA-CF 15`) and cuts the text at 64 characters.
  `FILAMENT_ID=` is only sent when it is an OrcaSlicer id Kiln can keep
  exactly; otherwise it goes empty and Kiln names its own `PKLN*` profile.
* **Older Kiln OS:** only type, color and temperature reach the slot.
  Kiln's own record for the slot uses a key that HelixScreen
  mistakes for one of its own, so HelixScreen would ignore the change and
  keep showing a color once picked on its screen. With `lane_data: always`,
  LaneTag for Klipper rewrites the record right after Kiln does, so HelixScreen shows
  the scanned spool.
* With KILN_AFC, AFC writes the record and LaneTag for Klipper leaves it alone.

### Auto pressure advance per filament

Setup guide for every printer, step by step: [docs/pressure-advance.md](docs/pressure-advance.md).

The Creator 5 (Auto PA) and the Snapmaker U1 (flow calibration) measure
each head's pressure advance before a print and keep the value to
themselves. With `pa_record: True` LaneTag for Klipper keeps every measured
value in Spoolman, on the filament of the spool in that head, in the field
`pa_<key>_<nozzle>` ("PA: <name> <nozzle>"), for example `pa_c5_04` or
`pa_u1_06_hf` (0.6 mm high flow):

```ini
[lanetag_klipper]
pa_record: True
# pa_key: c5          # default: c5, ad5x, u1, t1 (FLSUN T1), else the host name
# pa_name: Creator 5  # shown in Spoolman and LaneTag OrcaSync
# pa_nozzle: 0.6 hf   # default: each head's extruder, else 0.4
```

Values are kept per nozzle: a 0.4 value is never used for a 0.6 nozzle, so
a head with a nozzle that has no value yet counts as missing. The U1
reports each head's nozzle diameter and high-flow type itself; on other
printers the value is `nozzle_diameter` from `[extruder]` (usually 0.4),
so set `pa_nozzle` when you fit another nozzle.

LaneTag OrcaSync reads the key from the printer
(`printer.lanetag_klipper.pressure_advance`) and puts the value into the slot's
filament preset, so the printer's own calibration can stay off. Two
printers of one model each get their own `pa_key`, or share one to share
values. A head without a known spool keeps its value on the printer only
(`pa_t<n>` / `pa_t<n>_spool` in save_variables, where there is one).

* **Creator 5:** the firmware's `SET_PA_ADVANCE ENABLE=1 T0= ... T3=` is
  passed on unchanged; each measured head is recorded (99 = not measured).
  The spool comes from Zmod's AFC panel or from the last tag assigned to
  that head.
* **Snapmaker U1:** `FLOW_CALIBRATE` results ("Got pressure advance") are
  recorded, out-of-range defaults are not. With `pa_apply_on_load: True` a
  head that gets a spool with a stored value uses it: it replaces the
  filament default Snapmaker sets on every load, and `PRINT_START` applies
  it. Turn flow calibration off in the print settings to keep it.

#### Using the stored values: `pa_override`

With `pa_override: True` the printer uses the stored values itself, so the
slicer's filament presets don't matter: a plate keeps its own slots and
colors, and each head still prints with the value of the spool really
loaded. Every `SET_PRESSURE_ADVANCE` the slicer sends gets, in this order:

1. **Auto PA / flow calibration** measured that head in this print: that value.
2. **Spoolman `pa_<key>_<nozzle>`** on the loaded spool's filament: a value the
   printer measured earlier, or one LaneTag OrcaSync pushed from a filament
   preset (a pressure advance you change in an Orca preset goes into the
   selected printer's field when the preset is pushed to Spoolman).
3. Otherwise **the slicer's value**, unchanged.

The console shows each head's choice once per change:

```
PA T1: 0.0333 from Spoolman pa_c5_04 (spool 38 SUNLU PLA+ 2.0 Black); slicer 0.04
PA T2: 0.031 from Auto PA (measured this print)
PA T3: 0.04 from slicer value (spool 12 Elegoo PLA Red has no pa_c5_04)
```

and `NFC_STATUS` lists the last one per head. On an AD5X (one head, IFS)
the head's spool is the slot loaded now, so each filament change gets its
own value.

**FLSUN T1 and other Klipper printers** (one head, nothing that measures
pressure advance): the head's spool is Moonraker's active spool (read every
5 seconds, so a spool picked in Mainsail, Fluidd or HelixScreen counts too),
or with AFC the loaded lane's spool. Values come from Spoolman only: print a
pressure advance test, enter the result in the filament preset and push it
with LaneTag OrcaSync, or type it into the field in Spoolman. On the T1 the
field is `pa_t1_<nozzle>` (`pa_t1_04`) and the settings go in a
`[lanetag_klipper]` section in `lanetag_klipper_user.cfg`:

```ini
[lanetag_klipper]
pa_override: True
```

**Filament swaps.** A head whose spool changes while the print is paused (a
swap to print more filaments than the printer has slots) gets the new
spool's value straight away, before the print resumes. The new spool has to
be known: scan its tag (or assign it in Spoolman / the AFC panel) during
the pause. A spool swapped in without that keeps the old spool's value, and
the console line shows which spool it used.

Values are read from Spoolman in the background, when a head's spool
changes and when a print starts; a value not read yet leaves the slicer's.

#### Without Spoolman: values in the printer's Moonraker database (`pa_store`)

With no Spoolman, the values go into Moonraker's own database on the
printer (namespace `lanetag_pa`). There is no spool to hang a value on, so
a value belongs to the **OrcaSlicer filament preset** the head printed
with, read from the print file's config block (`filament_settings_id`), and
is still kept per nozzle. A preset kept inside a project (`<preset>(<project>.3mf)` in the file) counts as
the plain `<preset>`. Recording, `pa_override`, `pa_auto_calibrate:
missing` and `NFC_PA_CALIBRATE` work the same way on it; `pa_apply_on_load`
needs Spoolman.

```ini
[lanetag_klipper]
pa_store: auto    # auto (default): Spoolman when Moonraker has it, else the printer DB
                  # spoolman / moonraker: always that one
```

`NFC_PA_DB` lists the values in the printer DB from the console;
`NFC_PA_DB WIPE=1` deletes them all (a fresh start, or before you remove
LaneTag for Klipper, so no entries are left behind), and `WIPE=1 SETTINGS=1`
also forgets NFC_PA_SETUP's choices. LaneTag OrcaSync can show, export,
import and wipe the same values.

`NFC_PA_SETUP STORE=auto|spoolman|moonraker` changes it while Klipper runs
(LaneTag OrcaSync's migrate does). Which preset each head has:

* **Creator 5:** the tool map of the print (LaneTag OrcaSync's export window,
  or the slots a sender passed). When Zmod picks the slots itself, only a
  file whose tools all use one preset names it.
* **Snapmaker U1:** the U1's own tool-to-head table.
* **Other printers:** tool n is head n; a one-head printer only when the
  file has one preset.

A head whose preset isn't known prints with the slicer's value. A filament
swap mid-print keeps the file's preset value. LaneTag OrcaSync reads and
writes the same database, so a value measured on the printer reaches the
preset, and a preset's value reaches the printer.

```
PA T0: 0.031 from printer DB 0.4 (preset "Sunlu PLA+ @C5"); slicer 0.04
```

#### Measure only what's missing: `pa_auto_calibrate` (Snapmaker U1, Creator 5)

```ini
[lanetag_klipper]
pa_record: True
pa_override: True
pa_auto_calibrate: missing
```

When a print starts, flow calibration measures only the heads whose spool's
filament has no value for that head's nozzle yet (or whose spool isn't
known); the others print
with their stored value. `always` measures every used head, `off` (default)
leaves it to the printer. The console says what each head gets:

```
PA T0: no auto PA, spool 29 SUNLU White has pa_u1_04 = 0.03
PA T2: auto PA runs (spool 91 Snapmaker SnapSpeed PLA Cocoa Brown has no pa_u1_04)
```

A print the U1's app or screen starts passes the filament use per tool, and
the U1 marks the heads the print uses. A print started with plain
`SDCARD_PRINT_FILE` (OrcaSlicer, Fluidd, Mainsail) doesn't, so the U1
marks none and its start steps (heating, feeding, flow calibration) skip
every head. With `pa_auto_calibrate` on, LaneTag for Klipper reads the
file's `; filament used [g]` line first and marks the used heads, through
the U1's tool map. Leave `FLOW_CALIBRATE` out of the printer preset's start
G-code: this setting turns it on or off per print.

On the Creator 5, Zmod's own Auto PA does the measuring when it is on
(`print_autopa`, the Auto PA choice in Zmod's color window or OrcaSlicer's
Flashforge send dialog). With `missing`, a head whose spool already has a
value gets that value instead of the test, and Zmod skips it.

`NFC_STATUS` shows the field and the last result.

#### Print options in the file (Snapmaker U1, Creator 5, AD5X with Zmod)

[LaneTag OrcaSync](https://github.com/DIEHARDave/lanetag-orcasync)'s export
window writes the tool map and print options it asked for near the top of
the G-code:

```
; lanetag_map = 0:2,1:0
; lanetag_bed_level = 1
; lanetag_timelapse = 0
; lanetag_auto_pa = missing
```

When `SDCARD_PRINT_FILE` starts that file and the printer is idle, LaneTag
for Klipper applies them in this order: the tool map (`lanetag_map`, slicer
tool `:` toolhead, both from 0) with `SET_PRINT_EXTRUDER_MAP`, then bed
leveling and timelapse with `SET_PRINT_PREFERENCES`, then marks the used
heads through the new map. `lanetag_auto_pa` (`missing`, `always` or `off`)
replaces `pa_auto_calibrate` for that print. A file without these lines
starts as before. This needs no setting; `printer.lanetag_klipper.pressure_advance.print_setup`
is `true` when the printer applies them.

On Zmod (Creator 5, AD5X) every print start reaches Klipper as
`_ZSDCARD_PRINT_FILE`: from Moonraker (OrcaSlicer's Moonraker host type,
Fluidd, Mainsail) and from Zmod's `orca_ff` service (OrcaSlicer's Flashforge
host type). LaneTag for Klipper reads the options there, also from a `.3mf`
("Use 3MF instead of G-code": the plate's G-code inside it):

- `lanetag_map`: the print starts with those slots (`T<tool>=<lane + 1>`),
  without Zmod's color window. A lane is a head on the Creator 5 and an IFS
  slot on the AD5X.
- `lanetag_bed_level`: Zmod's `print_leveling`.
- `lanetag_auto_pa` (Creator 5): `off` turns Zmod's `print_autopa` off;
  `missing` and `always` turn it on, and `missing` skips heads with a stored
  value (see `pa_auto_calibrate`).
- `lanetag_timelapse`: the timelapse plugin's setting in Moonraker, when the
  plugin is installed.

Zmod keeps `print_leveling`, `print_autopa` and the timelapse setting until
something changes them again, as its own color window does.

#### Backup lanes for one print (full AFC)

On a printer with full AFC (zmod_afc_full, KILN_AFC, DeltaKit AFC, U1_AFC), the
export window can also pick a backup lane for each lane the print uses. It
writes AFC lane names:

```
; lanetag_runout = lane1:lane3,lane2:none
```

When that print starts, LaneTag for Klipper sends AFC's
`SET_RUNOUT LANE=lane1 RUNOUT=lane3` for each pair (`none` clears a lane's
backup), and AFC carries on from the backup when a lane runs out. **When the
print ends (complete, cancelled or error), every AFC lane's backup is wiped**,
also those set by hand, so a choice never carries over to the next print. A
Klipper restart before the end still wipes them once Klipper is back
(`lanetag_backup_wipe` in `save_variables`). A file without the line leaves
the backups alone. This works on any platform, not only the U1 and Zmod, and
needs `print_setup` on.

On Kiln OS the choice also keeps Kiln's **No backup spool** pop-up away for
the lanes in the line, `none` included: you already answered it at export. The
print still pauses if such a lane runs out with nothing to take over.

`printer.lanetag_klipper.backup_lanes` reports `available` (full AFC with
`SET_RUNOUT`) and each AFC lane's `runout`. Zmod without full AFC, Kiln's
IFS and the stock U1 pick a backup themselves (a loaded slot with the same
type and color): `available` is `false` there and the line is ignored.

A sender that passes its own slots (`T<n>=`, as OrcaSlicer's Flashforge send
dialog does through `orca_ff`, also with "Use 3MF instead of G-code") made
its choices in its own window: its slots, bed leveling and Auto PA on/off
stand, and the file only adds timelapse and Auto PA `missing`.

#### Measuring between prints: `NFC_PA_CALIBRATE` (Snapmaker U1, Creator 5)

Measures the loaded spools now, without a print, and saves each value in
Spoolman like a print's Auto PA does:

```
NFC_PA_CALIBRATE HEAD=ALL MISSING=1
```

- `HEAD=ALL` (default), one head (`HEAD=2`) or a list (`HEAD=0,2`), counted from 0.
- `MISSING=1` (default) skips spools that already have a value for the head's
  nozzle; `MISSING=0` measures them again.
- A head without a Spoolman spool is skipped.
- `BACKGROUND=1` returns at once and runs the measurement next, for screens:
  `printer.lanetag_klipper.pressure_advance.calibration` gives `running` and the last
  console line (`message`), and `calibrate` is `true` where the command exists.

The printer's own test does the measuring, at the purge position, with
nothing on the bed. On the U1 that is `T<n>` and Snapmaker's
`FLOW_CALIBRATE`; on the Creator 5 it is Zmod's `_T_TEST_PA` (the test a
print's Auto PA runs), and the head goes back to its dock at the end. The
printer homes first when it needs to. Each head's heater is turned off after
its test. Only between prints, and only with one of the `pa_` options set.
The macro `PA_CALIBRATE` (same `HEAD` and `MISSING`) shows it as a button in
Fluidd and Mainsail; on the U1 it comes from `lanetag_macros.cfg`, which
`install.sh` links into `extended/klipper/`.

### Tag reader status for UIs (`lane_tags lanetag_klipper`)

LaneTag for Klipper publishes the Klipper object `lane_tags lanetag_klipper`, the tag reader part
of the [lane-status-spec](https://github.com/prestonbrown/lane-status-spec)
(section 2.4) for a reader that isn't the lane module itself. A UI can show
whether the reader answers and offer the lanes for a scanned tag:

```json
{"spec_version": "0.1", "contract": "1.0", "version": "0.14.0",
 "tags": {"readers": {"lanetag_klipper": {"type": "pn532", "alive": true, "lanes": [],
                                 "port": "/dev/ttyUSB0"}},
          "lanes": {},
          "pending": {"uid": "04A1B2C3D4E5F6",
                      "spool": {"tracker": "spoolman", "id": "12"}}},
 "assign": "NFC_ASSIGN", "cancel": "NFC_CANCEL"}
```

* `type` is the reader chip: `pn532`, `rc522`, `pn5180`, or `ccid` for a
  PC/SC reader such as the ACR122U; `null` until a reader was found.
* LaneTag for Klipper's reader is one shared reader that tags are held up to, so it
  serves no lane and `tags.lanes` stays empty.
* `pending` is the scan waiting for a lane: its tag UID (`null` for a QR
  label) and Spoolman spool (`null` without one), or `null`.
* `assign` with `LANE=` settles it, `cancel` dismisses it.
* `contract` is the version of what a printer screen that drives LaneTag for
  Klipper itself can rely on (HelixScreen 1.2 does). It's described in
  [docs/contract.md](docs/contract.md).

## Network readers

[LaneTag Station Wi-Fi](https://github.com/DIEHARDave/LaneTag) is an ESP32
with a PN532 (I2C or HSU), an RC522 or a PN5180 (both SPI) that reads tags
over Wi-Fi, so one reader can serve several
printers and does not need a USB port on the printer. It sends the **whole
tag read** (UID, memory dump, which MIFARE keys opened which sector) to
LaneTag for Klipper, which treats it exactly like a tag on a USB reader: every format
is decoded here, the spool is looked up in Spoolman, the slot prompt appears
on the printer's screen, inserting filament picks the slot, and lane data is
filled in. The ESP32's web page can also pick the slot, or a reader can be
fixed to one slot (one reader per IFS slot or toolhead): its scans then go
straight into that slot, without the prompt. This works the same on Zmod
and Kiln OS.

Readers talk to LaneTag for Klipper **through Moonraker** (port 7125): LaneTag for Klipper
registers Klipper endpoints (`lanetag_klipper/scan`, ...) that Moonraker publishes
on its HTTP API. There is no extra port or server on the printer, and
Moonraker's authorization applies (a reader outside `trusted_clients` needs
an API key). The protocol is in [docs/remote-api.md](docs/remote-api.md).

<a id="usb-bridge-for-pn532-rc522-and-pn5180"></a>

## LaneTag Bridge for PN532, RC522 and PN5180

LaneTag Bridge ([lanetag-usb-bridge](https://github.com/DIEHARDave/lanetag-bridge))
is an RFID/NFC to USB bridge: firmware for an ESP32 or Seeed XIAO (SAMD21,
RP2350) board that puts a PN532, an RC522 or a PN5180 on the printer's
USB port. The printer sees **a PN532 on a USB serial port** whichever chip is
fitted, so LaneTag for Klipper uses its PN532 driver for all three. A bridge
whose USB name is "LaneTag Bridge" (ESP32-S2/S3, XIAO SAMD21/RP2350, firmware
that sets it) is found by itself; on other boards pick its port once with
`NFC_FIND_READER` or name it with `device:`.

- **PN532**: the bridge passes commands through to the chip.
- **RC522 / PN5180**: the bridge emulates a PN532 for ISO 14443A tags: NTAG,
  MIFARE Classic (so Bambu, Creality, Snapmaker and Qidi tags read as usual)
  and Type 4.
- **Boards**: ESP32-C3, S2, S3 and C6 show up as a USB CDC-ACM port
  (`/dev/ttyACM0` on Zmod; driven over usbfs on Kiln OS). The C3 and C6
  use the chip's built-in USB, whose name can't be changed, and classic
  ESP32 boards use their CP210x or CH340 chip: pick their port once. The
  bridge also runs on the Seeed XIAO SAMD21 and XIAO RP2350.

The bridge also reads ISO 15693 tags (OpenPrintTag) on a PN5180 through
commands of its own, but LaneTag for Klipper does not use them yet. Wiring, pins and
flashing are in the bridge's README.

**Status:** a PN532 on I2C through an ESP32-C3 bridge was found and read on
an AD5X with Zmod, and on a PC this driver decoded an OpenSpool NTAG216
through it. The RC522 and PN5180 through the bridge have not been run on
hardware yet.

### Scale on the USB bridge

A LaneTag Bridge (firmware 0.2.0 or later) adds a scale to the printer: a
load cell through an HX711 wired to the bridge, plugged into the printer's
USB, no Wi-Fi needed. A Bluetooth kitchen scale works too on ESP32 boards
with Bluetooth, but if the printer is on Wi-Fi anyway, a [LaneTag Station
Wi-Fi](https://github.com/DIEHARDave/LaneTag) with the same scale is the
simpler choice. Set the scale up on the [scale
page](#the-scale-page) or with the bridge's `bridgectl.py` (see the bridge's
README); LaneTag for Klipper finds it through the reader, with nothing to
configure.

Already have a USB reader (a PN532 board, an ACR122U, any other)? Keep it,
and plug a LaneTag Bridge in next to it just for the scale: the bridge
needs no reader chip. LaneTag for Klipper keeps reading tags on your reader
and finds the bridge on the other port by itself (it looks every 30 s, and
the console says `NFC: scale on LaneTag Bridge ...`). A bridge with no
reader chip is only taken as the tag reader when no other reader is
plugged in. The search finds a bridge whose USB name says LaneTag Bridge;
for any other bridge pick its port once with `NFC_FIND_READER PORT=<n>
SCALE=1` (or the scale page), or name it with `scale_device:`.

Scan a spool's tag, then set the spool on the scale. The first settled
weight within two minutes of the scan goes to Spoolman as that spool's
weight with its empty spool (`PUT /spool/{id}/measure`); Spoolman takes
the empty spool's weight off and keeps the rest as the filament left. The
console says so (`NFC: weighed 765 g: 544 g left of SUNLU PLA Grass Green
(#50)`) and the printer beeps. Rules, as on LaneTag Station Wi-Fi:

- Only a scan the printer took (a slot prompt or an assignment), with a
  Spoolman spool. Under 50 g is a hand, not a spool.
- The weight is sent again when it changes by 2 g or more (the spool set
  down again).
- A spool left on the scale from the last weighing isn't taken for the
  next scanned one: lift it off first.
- Nothing goes to Spoolman on its own while printing, unless
  `scan_while_printing` is on.

The reader needs no Wi-Fi; the printer reaches Spoolman through Moonraker
as for every other Spoolman call.

| Option | Default | |
|---|---|---|
| `scale` | `True` | Use the bridge's scale. |
| `scale_device` | `auto` | A LaneTag Bridge next to the tag reader, used for its scale: `auto` (the port picked with `NFC_FIND_READER SCALE=1`, else a bridge whose USB name says LaneTag Bridge, looked for when the reader has no scale), its port (`/dev/serial/by-id/...`), or `none`. |
| `scale_auto_send` | `True` | Send the weight on its own; `False`: only with `NFC_WEIGH`. |
| `scale_min_weight` | `50` | Grams; less is not a spool. |
| `scale_send_window` | `120` | Seconds after a scan in which a weight is sent on its own. |
| `local_spools` | `True` | Without Spoolman, keep weights in local spools (above). |

Commands: `NFC_WEIGH` (send the weight now), `NFC_SCALE_TARE` (empty pan),
`NFC_SCALE_CALIBRATE GRAMS=<weight>` (HX711, with that weight on the pan),
`NFC_SCALE_SAVE WHAT=empty|full|current` (as the page's buttons below).
`NFC_STATUS` shows the scale and the last weight sent; the status object
has it under `scale`.

#### Without Spoolman: local spools

With no `[spoolman]` in Moonraker, the weights stay on the printer instead,
in Moonraker's database (namespace `local_spools`), as the lane status
spec's local spool records (SPEC.md 6.1, tracker `local`). A tag's spool
is added there the first time you save a weight for it, from what the tag
says (material, color, brand, name, temperatures, the full spool's filament
weight); scanning the tag again finds it. The scale page and LaneTag for
HelixScreen show it as `local spool <n>`.

- **Empty**, **Full** and **Save current weight** work as with Spoolman.
  A weight sent on its own after a scan needs the spool's empty weight and
  its full weight first (the page's Empty and Full, or a tag that carries
  the full weight).
- **Or pick** on the page takes a local spool's number.
- `registry_revision` in the status changes whenever a local spool does,
  for screens that show them.
- Not yet: filament used by prints is not taken off local spools, slots
  don't point at them, and there is no way to list, edit or move them to
  Spoolman. Those come with the rest of the spec's registry (contract 1.1).
- `local_spools: False` turns this off.

#### The scale page

![The scale page in a desktop browser](docs/images/scale-page.png)

`http://<printer>/server/lanetag/scale`, also **LaneTag scale** in
Mainsail's sidebar. Moonraker serves it (`moonraker/components/lanetag_web.py`);
the installers add it, and on Kiln OS the plugin's `moonraker.conf` does.
Moonraker loads it at its next restart (Zmod: the next reboot). The page
shows the live weight, the weights in Spoolman of the spool to weigh, and
the buttons below.

The spool to weigh is the last tag scanned, or one picked under **Or
pick**: a lane's spool (from Moonraker's `lane_data`, which AFC, Happy
Hare, Z-Mod and LaneTag for Klipper write), the active spool, or a spool
number. So the scale also works on printers whose AFC or MMU reads the tags
itself. A tag scanned after the pick takes over again.

| Button | What goes to Spoolman, for the spool to weigh |
|---|---|
| **Zero** | Nothing: zeroes the scale (pan empty). |
| **Calibrate** (load cell) | Nothing: a known weight on the pan sets the scale's factor. |
| **Save as empty spool** | The weight as the spool's empty spool weight, and its filament's if that has none. |
| **Save as full spool** | The weight less the empty spool as the spool's starting filament weight, none used; also the filament's weight if it has none. Needs the empty spool weight first (the spool's or its filament's). |
| **Save current weight** | The weight with its empty spool (`measure`): Spoolman works out what is left. |

While the page is open no weight goes to Spoolman on its own: only the
buttons send (so an empty spool set down for **Save as empty spool** isn't
taken as the spool's weight). **Scale setup** sets the bridge's scale (load
cell pins, Bluetooth scale by name or from the list of scales the bridge
hears) and its reader chip; the bridge restarts with it, not while printing.
`[lanetag_web] sidebar_link: False` in Moonraker's config takes the sidebar
entry away.

[LaneTag for HelixScreen](https://github.com/DIEHARDave/lanetag-helixscreen)
has the same on the printer's screen (LaneTag page, **Weigh...**), and
**Weigh on scale** in each lane's menu. Calibrating and setting up the
scale are on this page only.

![LaneTag for HelixScreen's scale screen](docs/images/helix-scale-screen.png)
The page talks to the `lanetag_klipper/scale` endpoint
([docs/remote-api.md](docs/remote-api.md)).

**Status:** tested on an AD5X (Z-Mod) with a Renpho ES-SNG01 Bluetooth
scale on an ESP32-C3 bridge, alone and next to a USB PN532 (zero, empty,
full, current, from the page and from LaneTag for HelixScreen). Picking a
lane, a load cell (HX711) and the automatic send after a real tag scan are
not yet tried on hardware.

### Bluetooth scale on the printer

A printer with Bluetooth of its own (the FLSUN V400's Speeder Pad, a
Raspberry Pi) reads a Bluetooth kitchen scale itself, with no LaneTag Bridge:
LaneTag for Klipper talks to BlueZ (`bluetoothd`) on the system D-Bus. It reads
the same scales as LaneTag and the Bridge: the Renpho ES-SNG01, Etekcity
ESN00, "CA" scales (AccuWeight CK780BLE and others) and AiLink scales. The
weights work as on the Bridge: a scanned spool's settled weight goes to
Spoolman (or a local spool), and the scale page and NFC_WEIGH work the same.
No tag reader has to be plugged in for it: with a LaneTag Station on Wi-Fi as
the reader, the printer's Bluetooth still weighs the spools it scans.

- It is on by itself when the printer has a Bluetooth adapter
  (`scale_bluetooth: auto`) and no LaneTag Bridge brings a scale; a Bridge's
  scale comes first. `scale_bluetooth: off` turns it off, `on` also says in
  NFC_STATUS why it can't run.
- It looks for ES-SNG01 (a Renpho) unless you pick another scale on the
  scale page (its "Bluetooth scale" card lists the scales it hears; the name's
  start or the address is enough) or set `scale_name:` in `[lanetag_klipper]`.
  Once connected it finds that scale again by its address, also after a
  Klipper restart.
- Zero: a Renpho is told to tare; an AiLink scale can't be told, so the empty
  pan resting is taken as its zero (kept over restarts); other scales use
  their own Tare button.
- Nothing in it is made for one printer: it works on any printer whose system
  has these, with the printer's own Bluetooth or a USB Bluetooth adapter:
  - a Bluetooth adapter the kernel drives (`/sys/class/bluetooth/hci0`
    shows up): for a USB adapter, the kernel's btusb driver
    (`CONFIG_BT_HCIBTUSB`) and the adapter's firmware;
  - BlueZ (`bluetoothd`) running on the system D-Bus, with its default D-Bus
    policy, which lets Klipper's user talk to it;
  - the Python package dbus-fast in Klipper's Python (Kiln OS's V400 image
    has it).

  If one is missing, the scale stays off and NFC_STATUS and the scale page
  say why.
- **FLSUN T1 (Kiln OS):** no Bluetooth of its own; Kiln OS builds from
  v1.3.1-rc1+58 have btusb, BlueZ and Realtek adapter firmware, so a USB
  Bluetooth adapter is all it needs. Tested with a CSR8510-type adapter and an
  ES-SNG01. Some cheap CSR clones fail their setup the first time they are
  plugged in while the printer runs (`hci0: command 0x1001 tx timeout` in
  `dmesg`): plug it in again, or leave it in and restart.
- **FLSUN V400 (Speeder Pad):** Bluetooth works under the mainline kernel only.
  On FLSun's 4.9 kernel the pad has none, and NFC_STATUS and the scale page say
  so ("the Speeder Pad has Bluetooth only under the mainline kernel").
- **Snapmaker U1:** no Bluetooth of its own (its Wi-Fi chip's Bluetooth isn't
  wired up, there's no `hci0`), but its kernel has btusb and `bluetoothd`
  runs: a USB adapter, with dbus-fast added to Klipper's Python, should do.

**Status:** tested against BlueZ 5.79 and dbus-fast 3.1.2 (the V400 Kiln OS
image's versions) with two virtual Bluetooth controllers (`btvirt`) and a fake
Renpho ES-SNG01: found, connected, 765 g read, tare sent, the link dropped and
found again, found again after a restart. Not yet run on a real pad with a real
scale.

(The thin SPI bridge protocol in [docs/pn5180-bridge.md](docs/pn5180-bridge.md),
where LaneTag for Klipper's own PN5180 and RC522 drivers do the chip work, has no
firmware. LaneTag Bridge covers the same chips.)

## Spoolman QR labels

[Spoolman](https://github.com/Donkie/Spoolman) prints a QR code label for
each spool. LaneTag for Klipper reads those labels with the printer's camera, so a
spool with a Spoolman label can be loaded without an NFC reader or tag.

### Printing labels

Print the labels from Spoolman's web UI: select spools and choose to print
QR code labels. Either QR content works:

| Spoolman QR content | Example | |
|---------------------|---------|--|
| Compact code (the default) | `WEB+SPOOLMAN:S-15` | Smallest code, easiest to read at a distance. |
| HTTP link | `http://spoolman.local:7912/spool/show/15` | Also opens the spool in a phone's browser. Makes a denser code. |

These are **spool** labels. Spoolman can also print **filament** labels
(`WEB+SPOOLMAN:F-<id>`, `.../filament/show/<id>`); those name a filament, not
a spool, so LaneTag for Klipper does not use them to set a slot.

Print the code large enough for the camera. Each of its small squares needs
about 2 to 3 camera pixels, so a bigger code reads from further away, and
the compact code beats the link at the same size.

### Scanning a label

1. Run `NFC_QR_SCAN`, or tap the **SCAN_QR_LABEL** macro in Mainsail, Fluidd
   or HelixScreen.
2. A prompt asks you to hold the label up to the camera. Hold it still,
   facing the camera and well lit, until the slot prompt appears. Laying it
   flat on the bed also works, but a label seen at a steep angle needs to be
   larger.
3. The slot prompt shows the Spoolman spool. Pick a slot or toolhead, or
   insert the filament into an empty one, exactly as with an NFC tag.

The scan keeps looking for up to 20 seconds (`qr_scan_time`, or
`NFC_QR_SCAN TIME=<s>`). If it finds nothing, the prompt says so and offers
**Try again**. `NFC_QR_CANCEL` stops it.

| Printer | Camera | Time per frame |
|---------|--------|----------------|
| AD5X, Zmod | 2048x1536, **3rd-party camera**, above and in front of the bed | about 2 s |
| Creator 5, Zmod | 1280x720, low, looking across the bed | about 2.3 s |
| AD5X, Kiln OS | 1280x720, decoded at half size | about 1 s |

In testing on Zmod, a printed Spoolman label was read within about 5
seconds on both printers, then assigned through zmod_afclite. Reports from
other setups and camera models are welcome.

A label points at a spool, but unlike an NFC tag it has no UID of its own, so
`bind_card_uid` does not apply to it. The spool must exist in Spoolman; a
label for a spool that has since been deleted gets "not in Spoolman".

### Other QR codes

The camera also reads QR codes made with any QR generator, using the same
formats as NFC tags: [OpenSpool](https://openspool.io) JSON
(`{"protocol":"openspool","type":"PLA","color_hex":"FF0000",...}`) and the
plain-text forms (`PLA:FF0000`, `PETG #00FF00`, `PLA Silk;123456;Brand`).
These work without Spoolman. Codes up to version 10 (271 bytes) are read.

### Settings

| Option | Default | |
|--------|---------|--|
| `qr_scan_time` | `20` | Seconds to keep looking. |
| `qr_snapshot_url` | Zmod: `http://127.0.0.1:8080/?action=snapshot`, Kiln OS: `http://127.0.0.1:8090/?action=snapshot` | Camera snapshot URL. The defaults are each firmware's first camera. |
| `qr_width` | Zmod: `1024`, Kiln OS: `640` | Large frames are scaled down towards this width; small codes are read again from a full-resolution crop. |
| `qr_decoder` | `auto` | JPEG decoder: `turbojpeg` (libturbojpeg in Zmod's chroot), `pillow` (Kiln OS ships it), `ffmpeg`, or `auto` (the first of these that is available). |
| `qr_chroot` | `/usr/data/.mod/.zmod` | Zmod: the chroot holding python3 and libturbojpeg. |
| `qr_ffmpeg` | | Path to ffmpeg; empty finds one on PATH or under `/usr/prog`. |

### If a label is not read

* Each scan keeps its camera frames in `/tmp/lanetag_klipper_qr/` on the printer.
  Look at them to see what the camera saw: often the label is too small, out
  of the picture, blurred by movement, or washed out by glare.
* The Klipper log has the time each frame took (`lanetag_klipper: camera frame ...`).
* After a scan, `NFC_DUMP` shows the QR code's text.
* A saved frame can be tried again by hand, over SSH. On Zmod (AD5X and
  Creator 5):

  ```sh
  cd /opt/config/mod_data/plugins/lanetag_klipper/python
  LD_LIBRARY_PATH=/usr/prog/Python-3.8.2/lib:/usr/prog/openssl-1.0.2d/lib \
    /usr/prog/Python-3.8.2/bin/python3 -m lanetag.camera \
    --image /tmp/lanetag_klipper_qr/frame01.jpg --verbose
  ```

  On Kiln OS:

  ```sh
  cd /data/ad5x/plugins/lanetag_klipper/python
  python3 -m lanetag.camera --image /tmp/lanetag_klipper_qr/frame01.jpg --verbose
  ```

  It prints the code's text, e.g. `{"frames": 1, "text": "WEB+SPOOLMAN:S-5"}`,
  or `"no QR code found"`.

### How it works

`NFC_QR_SCAN` starts a low-priority child process (`python/lanetag/camera.py`),
so Klipper itself does none of the image work. It fetches snapshots from the
camera streamer and turns each into a grayscale frame: with Pillow on Kiln
OS, with libturbojpeg in Zmod's chroot on Zmod (or with the firmware's
ffmpeg where its build can; the Creator 5's cannot). A QR reader written in
pure Python (`python/lanetag/qr.py`) then decodes it. The reader copes with
labels that are turned, tilted, or foreshortened to a third of their
height, as a label lying on the bed looks to the Creator 5's low camera.
The text it finds then takes the same path as an NFC tag's: the decoders,
the Spoolman lookup and the slot prompt.

## Commands

| Command | |
|---------|--|
| `NFC_STATUS` | Reader state, the last tag, enabled formats and keys, and on Kiln OS the fallback kernel or an old root part or hook still installed. |
| `NFC_ASSIGN SLOT=<n>` or `LANE=<lane>` | Assign the scanned spool to a slot (the prompt's buttons run this). `LANE=` takes the lane name the printer's lane module uses (`lane2`, `T1`, an AFC lane), as `lane_tags lanetag_klipper` asks. |
| `NFC_CANCEL` | Close the prompt. |
| `NFC_PROMPT` | Show the prompt for the last tag again. |
| `NFC_CREATE_SPOOL` | Add the scanned filament to Spoolman. |
| `NFC_DUMP [RAW=1]` | Everything read from the last tag; `RAW=1` adds a memory dump. |
| `NFC_RESCAN` | Read the tag on the reader again. |
| `NFC_FIND_READER [PORT=<n or path>] [SCALE=1] [FORGET=1]` | No options: list the USB serial ports, which one holds the reader and the scale bridge, and which other programs or config sections use. `PORT=`: try only that port for the reader (`SCALE=1`: for the scale bridge) and keep it by its `/dev/serial/by-id` name. `FORGET=1`: forget the kept port. Not while printing; a `device:` (or `scale_device:`) in the config wins. |
| `NFC_TEST_SCAN TEXT=PLA:FF0000` / `SPOOL=<id>` / `UID=<hex>` | Simulate a scan, to try the prompt and Spoolman flow without a reader. |
| `NFC_QR_SCAN [TIME=<s>]` | Read a Spoolman QR label with the printer camera (the `SCAN_QR_LABEL` macro runs this). |
| `NFC_QR_CANCEL` | Stop looking for a QR label. |
| `NFC_ENABLE` / `NFC_DISABLE` | Resume or ignore scans. |
| `NFC_WEIGH` | Send the weight on the reader's scale to Spoolman for the last scanned spool ([Scale on the USB bridge](#scale-on-the-usb-bridge)). |
| `NFC_SCALE_TARE` / `NFC_SCALE_CALIBRATE GRAMS=<weight>` | Zero the reader's scale (pan empty); calibrate a load cell with a known weight on it. |
| `NFC_SCALE_SAVE WHAT=empty\|full\|current` | The weight on the scale for the last scanned spool, as its empty spool, as a full spool, or as it is now ([The scale page](#the-scale-page)). |
| `NFC_SCREEN CLIENT=<name> LEASE=<s>` | For a printer screen that draws its own slot picker, such as [LaneTag for HelixScreen](https://github.com/DIEHARDave/lanetag-helixscreen). While the lease lasts, no slot prompt goes to Mainsail or Fluidd. The screen renews it; when it runs out, the prompt goes to the web UI again, also for a tag already waiting. `LEASE=0` ends it. Screens renew through the `lanetag_klipper/screen` endpoint instead ([docs/remote-api.md](docs/remote-api.md)), so the renewals stay out of the console. |
| `NFC_WRITE SPOOL=<id>` / `MATERIAL= COLOR= BRAND= NAME= [NOZZLE_TEMP= BED_TEMP= WEIGHT=]` `[FORMAT=auto\|openspool\|openprinttag] [TIMEOUT=60] [FORCE=1]` | Write a Spoolman spool, or the given filament, to the next tag on the reader. NTAG gets OpenSpool; an ISO 15693 tag (ICODE SLIX2) gets OpenPrintTag unless `FORMAT=openspool`. The same images LaneTag Station Wi-Fi writes. Only blank, OpenSpool, OpenPrintTag and Spoolman tags are overwritten; vendor (Bambu, Creality, ...), locked and unformatted tags are refused, and the write waits for another tag. `FORCE=1` also overwrites vendor data on an NTAG or ISO 15693 tag (Elegoo, Anycubic, TigerTag, plain text, data LaneTag for Klipper does not recognize, ...) and clears the rest of the tag, so the vendor's printer no longer reads its old data; that data is lost. MIFARE Classic tags (Bambu, Creality, Snapmaker, Qidi) are never written. On the Snapmaker U1, add `SLOT=1..4`: it writes the tag on that toolhead's spool, trying again until `TIMEOUT` while you turn the spool so its tag faces the reader; a loaded toolhead then reads the new tag. Not while printing. |
| `NFC_WRITE_CANCEL` | Stop waiting for a tag to write. |
| `NFC_PA_SETUP [OVERRIDE=0\|1] [RECORD=0\|1] [AUTO=off\|missing\|always] [STORE=auto\|spoolman\|moonraker] [FIELDS=1\|0] [RESET=1]` | Pressure advance per spool, without editing the config: turns `pa_override`, `pa_record` and `pa_auto_calibrate` on or off at once, keeps the choice in `lanetag_pa_settings.json` next to `printer.cfg` (it wins over the config file; `RESET=1` deletes it) and creates the printer's Spoolman fields. `RECORD` and `AUTO` only on printers that measure (Creator 5, U1); `STORE` picks Spoolman or the printer's Moonraker database for the values. No options: shows the current state. LaneTag OrcaSync's **Set up this printer** sends it. See [docs/pressure-advance.md](docs/pressure-advance.md). |
| `NFC_PA_DB [WIPE=1] [SETTINGS=1]` | Pressure advance values in the printer's Moonraker database (namespace `lanetag_pa`). No options: lists them per filament preset and nozzle. `WIPE=1` deletes them all; `SETTINGS=1` with it also forgets NFC_PA_SETUP's choices (as `RESET=1`). See [Without Spoolman](#without-spoolman-values-in-the-printers-moonraker-database-pa_store). |
| `NFC_PA_CALIBRATE [HEAD=ALL\|<n>[,<n>]] [MISSING=1\|0]` | Snapmaker U1 and Creator 5, between prints: measure pressure advance for the loaded spools and save it in Spoolman (the `PA_CALIBRATE` macro runs this). See [Measuring between prints](#measuring-between-prints-nfc_pa_calibrate-snapmaker-u1-creator-5). |

`printer.lanetag_klipper` reports `state`, `reader`, `error`, `pending`,
`qr_scanning`, `remote` (the outcome of the last network reader scan) and
the `last` scan (UID, format, material, color, spool ID) for macros and
other clients. A QR scan has an empty UID. `screen` names the screen holding
the slot prompt (empty when none does), and while a tag waits, `choices`
holds what the prompt offers: `hint`, `create_spool`, and `slots` (each with
`slot`, `label`, `material`, `color`, `loaded`).
`write` follows the last `NFC_WRITE`: `state` (`waiting`, `done`,
`failed`), `title`, `format`, `spool`, `timeout`, `slot`, `message`, and once
done, `written` (`OpenSpool` or `OpenPrintTag`).
`slot_reader` is true on a printer with a reader in each slot (Snapmaker
U1): it reads a spool as it loads, and `NFC_WRITE` needs `SLOT=` there (the
write endpoint takes `"slot"`). `slot_write` is true where it does (0.15 and
later; older versions refused writes on slot readers).

OpenPrintTag needs an ISO 15693 reader (PN5180, ACR1552U). The PN532 and
ACR122U only see NTAGs, so they write OpenSpool.

## Testing a reader without Klipper

[`tools/nfc_scan.py`](tools/nfc_scan.py) lists USB devices, reads tags and
prints what it finds. Stop the plugin from holding the reader first, for
example with `DISABLE_PLUGIN`, or run it before enabling the plugin:

```sh
# Zmod (AD5X, Creator 5), over SSH
chroot /usr/data/.mod/.zmod python3 /opt/config/mod_data/plugins/lanetag_klipper/tools/nfc_scan.py --list
chroot /usr/data/.mod/.zmod python3 /opt/config/mod_data/plugins/lanetag_klipper/tools/nfc_scan.py --raw

# Kiln OS, over SSH as root
python3 /data/ad5x/plugins/lanetag_klipper/tools/nfc_scan.py --list
python3 /data/ad5x/plugins/lanetag_klipper/tools/nfc_scan.py --raw
```

## Reporting a tag

If a tag isn't recognized, scan it and run `NFC_DUMP RAW=1` (or
`tools/nfc_scan.py --raw --json`). Then open an issue with the output and
what the spool is. Remove anything private first.

## Development

```sh
python3 -m unittest discover -s tests
```

The reader tests need a POSIX system (`fcntl`, `termios`): Linux or macOS,
or WSL on Windows. Keep the code compatible with Python 3.8, which is what
Klipper runs under on Zmod; Kiln OS runs 3.14. The Pillow camera tests run
when Pillow is installed.

Firmware specifics live in `python/lanetag/platforms/`: `zmod.py` and
`kiln.py` read and set the slots, pick the lane_data writer and the camera
defaults. Everything else is shared. `lanetag_klipper.py` is the Zmod entry
point (linked into Klipper's extras by `install.sh`), `extras/lanetag_klipper.py`
the Kiln OS one (Kiln loads `plugin.json`, `plugin.cfg`, `extras/` and
`python/`); `klipper/`, `flsun/` and `snapmaker_u1/` hold the others. The
`ff_nfc.py`, `ff_nfc.cfg`, `flsun/flsun_nfc.py` and `flsun/flsun_nfc.cfg`
beside them load installs from before v0.12 under the old name, so they can
move to the new one ([Renamed to lanetag_klipper](#renamed-to-lanetag_klipper-v0120)).
`python/lanetag/names.py` has the names.

The QR tests decode reference codes in `tests/vectors/qr/codes.json`. To
regenerate them, run `tests/vectors/qr/make_codes.py`, which needs
[segno](https://github.com/heuer/segno) (`pip install segno`); the plugin and
the tests themselves do not.

## Credits

* [OpenRFID](https://github.com/suchmememanyskill/OpenRFID) (GPL-3.0). The
  Bambu, Creality, Snapmaker, Qidi, Anycubic, Elegoo, TigerTag, OpenSpool,
  OpenTag3D and SpoolEase decoders are adapted from it, as is the bundled
  TigerTag ID database. OpenRFID builds on the
  [Bambu Research Group RFID guide](https://github.com/Bambu-Research-Group/RFID-Tag-Guide)
  and [DnG-Crafts ACE-RFID](https://github.com/DnG-Crafts/ACE-RFID).
* Snapmaker U1 tag research by
  [DnG-Crafts](https://github.com/DnG-Crafts/U1-RFID),
  [SnapmakerResearchGroup](https://github.com/SnapmakerResearchGroup/RFID) and the
  [Proxmark3](https://github.com/RfidResearchGroup/proxmark3) key generator.
* [OpenPrintTag](https://github.com/prusa3d/OpenPrintTag) by Prusa Research.
  The test vectors in `tests/vectors/openprinttag` are MIT licensed; see the
  LICENSE file there.
* [Spoolman](https://github.com/Donkie/Spoolman) by Donkie, whose QR labels
  LaneTag for Klipper reads. The QR reader in `python/lanetag/qr.py` is written from the QR
  code standard (ISO/IEC 18004) and follows the detector design ZXing made
  common. Its reference codes were made with [segno](https://github.com/heuer/segno).
* [nfc2klipper](https://github.com/bofh69/nfc2klipper) and
  [klipper-nfc-daemon](https://github.com/DIEHARDave/klipper-nfc-daemon) for
  the Spoolman conventions and the scan-then-pick-a-slot flow.
* [Kiln OS](https://github.com/djvalic/kiln-os) by djvalic. The USB serial
  chip setup follows the Linux kernel's `ch341`, `cp210x` and `cdc-acm`
  drivers.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
