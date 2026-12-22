# Network reader API

Readers on the network, such as
[LaneTag Station Wi-Fi](https://github.com/DIEHARDave/LaneTag), send tag
reads to LaneTag for Klipper **through Moonraker**. LaneTag for Klipper registers Klipper webhooks
endpoints, and Moonraker publishes every Klipper endpoint on its own HTTP
API and websocket, so there is no extra port or server on the printer:

| Endpoint | Moonraker URL |
|----------|---------------|
| `lanetag_klipper/scan` | `POST http://<printer>:7125/printer/lanetag_klipper/scan` |
| `lanetag_klipper/assign` | `POST http://<printer>:7125/printer/lanetag_klipper/assign` |
| `lanetag_klipper/cancel` | `POST http://<printer>:7125/printer/lanetag_klipper/cancel` |
| `lanetag_klipper/info` | `GET http://<printer>:7125/printer/lanetag_klipper/info` |
| `lanetag_klipper/screen` | `POST http://<printer>:7125/printer/lanetag_klipper/screen` |
| `lanetag_klipper/consumed` | `POST http://<printer>:7125/printer/lanetag_klipper/consumed` |
| `lanetag_klipper/rescan` | `POST http://<printer>:7125/printer/lanetag_klipper/rescan` |
| `lanetag_klipper/prompt` | `POST http://<printer>:7125/printer/lanetag_klipper/prompt` |
| `lanetag_klipper/create_spool` | `POST http://<printer>:7125/printer/lanetag_klipper/create_spool` |
| `lanetag_klipper/write` | `POST http://<printer>:7125/printer/lanetag_klipper/write` |
| `lanetag_klipper/write_cancel` | `POST http://<printer>:7125/printer/lanetag_klipper/write_cancel` |
| `lanetag_klipper/pressure_advance` | `POST http://<printer>:7125/printer/lanetag_klipper/pressure_advance` |

The last six are for a printer screen. They do what the `NFC_*` commands do,
take JSON parameters and print nothing in the console. They are part of the
screen contract ([contract.md](contract.md)).

Over the websocket the same endpoints are JSON-RPC methods `printer.lanetag_klipper.scan`
and so on. Up to v0.11 the plugin's name was `ff_nfc` (on the FLSUN T1
`flsun_nfc`); the endpoints still answer under `/printer/ff_nfc/...` too, for
readers from before the rename, but the printer object is `lanetag_klipper`
once a printer has moved (`ff_nfc` or `flsun_nfc` until its first start
after the update). `info` says which: `"object"`. Bodies are JSON objects; Moonraker wraps replies as
`{"result": ...}` and errors as HTTP 400 with
`{"error": {"message": "..."}}`. Moonraker's authorization applies: a reader
whose address is not in `[authorization] trusted_clients` sends an API key
(`X-Api-Key` header).

A reader sends the raw read, not decoded filament data, so the printer
decodes every format it knows and handles the scan like one from a USB
reader: Spoolman lookup, the slot prompt on the printer's screen, filament
insert picking the slot, the slot's material and color, and lane data.

## POST /printer/lanetag_klipper/scan

One tag read:

```json
{
  "reader": "LaneTag lanetag-a1b2",
  "uid": "04A1B2C3D4E5F6",
  "kind": "type2",
  "sak": 0,
  "atqa": "0044",
  "memory": "<base64>",
  "sector_keys": {"0": "default", "1": "Bambu"},
  "ndef": "<base64>",
  "incomplete": false
}
```

| Field | |
|-------|--|
| `uid` | Tag UID, hex, 4 to 10 bytes. |
| `kind` | `type2` (NTAG / Ultralight), `mifare_classic`, `type4` (ISO-DEP) or `type5` (ISO 15693). |
| `memory` | The tag's memory from its first page or block, as on the datasheet. Type 2: pages 0..n. MIFARE Classic: every block (1024 or 4096 bytes); sectors that were not read and sector trailers are zero. Type 5: blocks 0..n. Type 4: empty. At most 8 KiB. |
| `sector_keys` | MIFARE Classic: which key family opened each sector that was read: `Bambu`, `Creality`, `Snapmaker` or `default`. The vendor decoders only accept data from sectors opened with their family's keys, derived from the UID as in `python/lanetag/decoders/vendors.py`. |
| `ndef` | Type 4: the NDEF file. |
| `block_size` | Type 5 block size (default 4). |
| `sak`, `atqa` | Optional, from anticollision. |
| `incomplete` | The tag left the reader before it was fully read; nothing is done. |
| `slot` | Optional. A reader fixed to one slot (one reader per IFS slot or toolhead) names it here: the spool is assigned to that slot straight away, without the prompt. `0` or missing: prompt as usual. |

Klipper endpoints must answer at once, and decoding plus the Spoolman
lookup take longer, so the scan is accepted and processed in the
background:

```json
{"result": {"accepted": true, "id": "9f3a61c2"}}
```

The outcome then appears in the `lanetag_klipper` printer object. Poll
`GET /printer/objects/query?lanetag_klipper=remote` (or subscribe) until
`remote.id` is the scan's id:

```json
{"result": {"status": {"lanetag_klipper": {"remote": {
  "id": "9f3a61c2",
  "outcome": "prompt",
  "scan": {"uid": "...", "format": "Bambu", "title": "Bambu Lab PLA Matte",
           "material": "PLA", "color": "000000", "spool_id": 12, "filament": {}},
  "spoolman": "",
  "slot": null,
  "message": ""
}}}}}
```

`outcome` is `prompt` (the slot prompt is open), `assigned` (the request
named a `slot`, or the printer has a single slot; `message` says what was
set), `no_slot` (the printer has no such slot), `disabled` (`NFC_DISABLE`), `printing` (scans are ignored while
printing unless `scan_while_printing`), `no_data`, or `error` (with
`error`). `spoolman` explains a missing spool ("not in Spoolman", ...). An
`incomplete` read is answered at once with
`{"accepted": false, "outcome": "incomplete"}`.

## GET /printer/lanetag_klipper/info

The printer's slots, the scan waiting for a slot and the last network
scan's outcome:

```json
{"result": {
  "plugin": "lanetag_klipper", "object": "lanetag_klipper", "api": 1, "contract": "1.0",
  "enabled": true, "printing": false,
  "pending": null, "remote": null,
  "toolchanger": false, "current": 1,
  "slots": [
    {"slot": 1, "label": "Slot 1", "lane": "lane1", "material": "PLA", "color": "FFFFFF", "loaded": true}
  ]
}}
```

`lane` is the producer's name for the slot, the one `NFC_ASSIGN LANE=` takes:
AFC's lane name (`lane1`, or the name in the AFC config), `E0`.. with
zmod_afclite, otherwise `lane<n>`. It does not change when the label does.

A 404 from Moonraker means LaneTag for Klipper is not installed, is older than this
API, or Klipper is not running. Before LaneTag for Klipper (ff_nfc, then
lanetag_klipper) the plugin was zmod_nfc on Zmod and KILN_NFC on Kiln OS; the same API is at
`/printer/zmod_nfc/...` (object `zmod_nfc`) and `/printer/kiln_nfc/...`
(object `kiln_nfc`) on printers that still run those.

## POST /printer/lanetag_klipper/assign

Answer the open prompt from the reader: `{"slot": 2}`. Fails with
`NFC: no scanned tag is waiting for a slot` when the prompt was closed or
timed out; send the scan again first.

```json
{"result": {"message": "NFC: Slot 2 is now Spoolman spool 12 (Bambu Lab PLA Matte)", "scan": {}}}
```

## POST /printer/lanetag_klipper/cancel

Close the prompt. Body `{}`.

## POST /printer/lanetag_klipper/screen

The same as `NFC_SCREEN`, for a printer screen that draws its own slot
picker: `{"client": "helixscreen", "lease": 300}`. While the lease lasts, no
slot prompt goes to Mainsail or Fluidd. `lease` is 0 to 3600 seconds (default
90); 0 ends the lease. A screen renews its lease here rather than with the
G-code, so the renewals do not fill the Mainsail and Fluidd consoles.

```json
{"result": {"screen": "helixscreen"}}
```

The client `helixscreen-native` is HelixScreen's own LaneTag support
(HelixScreen 1.2 and later). While it holds the lease, `lane_data: auto` leaves
lane_data to HelixScreen. Any other client, like the lanetag-helixscreen
plugin, only takes over the slot prompt. Leases are kept per client:
`lease: 0` ends only the caller's own, and `screen` names `helixscreen-native`
while its lease lasts, otherwise the client that claimed last.

## POST /printer/lanetag_klipper/consumed

The screen put the waiting scan into a lane itself, on a filament system
LaneTag for Klipper does not drive (Happy Hare, CFS, ACE). The scan is closed
and the tag's UID is bound to its Spoolman spool (`card_uids` and Spoolman's
tag list), as `bind_card_uid` does on an assignment. The lane and lane_data
are not touched.

| Field | |
|-------|--|
| `uid` | Optional. The pending tag's UID (from `lane_tags lanetag_klipper` `pending.uid`). Refused when another tag is waiting by then. |
| `spool` | Optional. Bind the UID to this Spoolman spool instead of the tag's own: an id (`12`) or a spool ref (`{"tracker": "spoolman", "id": "12"}`). |
| `lane` | Optional. The screen's lane name, for the log. |

```json
{"result": {"uid": "04A1B2C3D4E5F6", "spool": 12, "bind": true}}
```

`bind` is false when there is nothing to bind: a QR label, no spool, Spoolman
not set up, or `bind_card_uid: False`.

## POST /printer/lanetag_klipper/rescan

The same as `NFC_RESCAN`: read the tag on the reader again. `{"slot": 2}`
reads one slot's reader on printers with a reader per slot (Snapmaker U1);
without it, all of them.

```json
{"result": {"message": "NFC: reading the tag on the reader again"}}
```

## POST /printer/lanetag_klipper/prompt

The same as `NFC_PROMPT`: the last scan waits for a slot again. Fails when
nothing was scanned yet.

```json
{"result": {"pending": {"uid": "...", "material": "PLA", "spool_id": null}}}
```

## POST /printer/lanetag_klipper/create_spool

The same as `NFC_CREATE_SPOOL`: add the waiting (or last) scan's filament to
Spoolman as a new spool, then offer the slots again with it. Waits for
Spoolman.

```json
{"result": {"spool": 77, "scan": {}}}
```

## POST /printer/lanetag_klipper/write

The same as `NFC_WRITE`: write a spool onto the next tag held to the reader.
Either `{"spool": 12}` (a Spoolman spool) or the filament's fields:

| Field | |
|-------|--|
| `spool` | A Spoolman spool id. |
| `material`, `color`, `brand`, `name` | Strings; `material` is needed without `spool`. `color` is hex. |
| `nozzle_temp`, `bed_temp`, `weight` | Whole numbers. |
| `format` | `auto` (default), `openspool` or `openprinttag`. |
| `timeout` | Seconds to wait for a tag, 5 to 600 (default 60). |
| `force` | `true` overwrites vendor data on an NTAG or ISO 15693 tag (Elegoo, Anycubic, ...), like `FORCE=1`. Default `false`. |

The progress shows in the `lanetag_klipper` object's `write` field.

```json
{"result": {"message": "NFC: hold a tag to the reader to write PETG (60s)",
            "write": {"state": "waiting", "title": "PETG", "format": "auto", "spool": null,
                      "timeout": 60.0, "message": "Hold a tag to the reader"}}}
```

## POST /printer/lanetag_klipper/write_cancel

Stop waiting for a tag to write. `{"cancelled": false}` when nothing was
waiting.

## POST /printer/lanetag_klipper/ports

The reader picker of the scale page and LaneTag for HelixScreen: the USB
serial ports, and where the tag reader and the scale bridge are. The search
only opens readers that identify themselves (CCID, a LaneTag Bridge with its
own USB name); a reader on a USB-serial chip is picked here once and kept in
Moonraker's database (namespace `lanetag_klipper`, key `reader`).

| Field | |
|-------|--|
| `port` | Try only this port (a path from `ports`) and keep it, by its `/dev/serial/by-id` name (`usbport:<USB interface>` where there is none, as on Zmod), when the reader (or scale bridge) answers. |
| `role` | `reader` (default) or `scale`. |
| `forget` | `true`: forget the kept port for `role`. |

Refused while printing, while another try runs, and when `device:` (or
`scale_device:`) in the config names the port. A try runs in the reader's
thread: the answer's `find` has its `id` and `state` (`queued`, `running`,
`done`, `failed`, with `message`). Poll without fields until it is done.

```json
{"result": {
  "ports": [{"path": "/dev/ttyUSB0", "stable": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0",
             "vid": "1a86", "pid": "7523", "product": "USB Serial", "auto": false,
             "in_use": true, "excluded": false, "role": "reader"},
            {"path": "/dev/ttyACM0", "stable": "/dev/serial/by-id/usb-Espressif_USB_JTAG_serial_debug_unit-if00",
             "vid": "303a", "pid": "1001", "product": "USB JTAG/serial debug unit", "auto": false,
             "in_use": false, "excluded": false, "role": null}],
  "reader": {"device": "/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0", "source": "saved",
             "path": "/dev/ttyUSB0", "state": "connected", "name": "PN532 v1.6 on /dev/ttyUSB0"},
  "scale": {"device": "", "source": "", "path": null},
  "find": {"id": 1, "port": "/dev/ttyUSB0", "role": "reader", "forget": false,
           "state": "done", "message": "PN532 v1.6 on /dev/ttyUSB0, kept as /dev/serial/by-id/usb-1a86_USB_Serial-if00-port0"},
  "printing": false}}
```

`auto`: the search opens it by itself. `in_use`: another program has it
open (Klipper's own ports included: `role` says which are ours).
`excluded`: a Klipper MCU or another config section uses it; don't offer
it. `source`: `config` (`device:` / `scale_device:`), `saved` (picked
here), or `""`.

## POST /printer/lanetag_klipper/scale

The scale page (`/server/lanetag/scale`) and LaneTag for HelixScreen's scale
screen: everything they show, and their commands. The scale is a LaneTag
Bridge's (firmware 0.2.0 or later), or one the printer reads with its own
Bluetooth (README: Bluetooth scale on the printer). All fields are optional:

| Field | |
|-------|--|
| `hold` | Seconds, up to 300, in which no weight goes to Spoolman on its own (the page is open). Send it with every poll. |
| `action` | `tare`, `calibrate` (with `grams`), `empty`, `full`, `current` (save the weight for the spool to weigh, as `NFC_SCALE_SAVE`), `pick` (with `spool`, a Spoolman spool id, and an optional `label`: weigh that spool instead of the last scan until a newer scan; `spool: 0` forgets it), `settings` (with `settings`), or `bluetooth` (with `name`). |
| `grams` | `calibrate`: the known weight on the pan. |
| `settings` | Bridge settings to change: `chip`, `scale` (`off`, `hx711`, `bluetooth`), `scale_name`, `hx_dout`, `hx_sck` and the reader's pins. The bridge restarts with them. Refused while printing. |
| `name` | `bluetooth`: the scale the printer's own Bluetooth looks for, its name's start or its address (48 characters at most); `""` for the default, ES-SNG01. Kept in Moonraker's database; refused while `scale_name:` is set in `[lanetag_klipper]`. |

An action runs in the reader's thread; the answer's `action` has its `id`
and `state` (`running`, `done`, `failed`, with `message`). Poll until the
same `id` is done.

```json
{"result": {
  "reader": {"state": "connected", "name": "LaneTag Bridge 0.2.0 (PN532 I2C) on /dev/ttyACM0"},
  "bridge": {"firmware": "0.2.0", "board": "esp32-c3", "reader": "PN532 I2C", "protocol": 2,
             "scale": "hx711", "scale_capable": true, "bluetooth": true},
  "settings": {"chip": "pn532_i2c", "scale": "hx711", "hx_dout": 4, "hx_sck": 5},
  "nearby": [],
  "scale": {"source": "hx711", "state": "connected", "device": "HX711", "grams": 765,
            "settled": true, "held": true},
  "options": {"enabled": true, "auto_send": true, "min_weight": 50, "window": 120},
  "last": {"title": "SUNLU PLA Grass Green", "uid": "04A1B2C3D4E5F6", "time": 1766000000, "picked": null,
           "spool_id": 50, "tracker": "spoolman", "local_new": false, "spoolman_note": "",
           "spool": {"spool_weight": 221, "initial_weight": 1000, "used_weight": 456,
                     "remaining_weight": 544},
           "filament": {"id": 12, "name": "PLA Grass Green", "weight": 1000, "spool_weight": 221}},
  "action": {"id": 3, "action": "current", "state": "done", "message": ""},
  "printing": false}}
```

`bluetooth` is the printer's own Bluetooth scale, null when it is off or the
printer has no Bluetooth (and could not have it):

```json
"bluetooth": {"available": true, "note": "", "state": "connected", "device": "ES-SNG01",
              "address": "CF:EA:05:19:31:76", "family": "Renpho", "error": "", "can_tare": true,
              "name": "ES-SNG01", "name_from": "default", "used": true}
```

`state` is `searching`, `connecting`, `connected` or `unavailable` (then
`note` says why, e.g. "the Speeder Pad has Bluetooth only under the mainline
kernel; ..."); `name_from` is `config` (`scale_name:`), `saved` (picked here)
or `default`; `used` is true while it is the scale shown in `scale` (no
LaneTag Bridge brings one). While it searches, `nearby` lists the scales it
hears (`name`, `address`, `rssi` or null, `why`).

`last.tracker` is `"spoolman"`, `"local"` for a local spool (no Spoolman;
`spool_id` is then a string), or null when the scan has no spool.
`local_new` is true for a scan without Spoolman whose first saved weight
adds a local spool.

## POST /printer/lanetag_klipper/pressure_advance

A pressure advance K a screen found for a head, from its own calibration
or a tuner. LaneTag for Klipper keeps it where it keeps the values the
printer measures, so `pa_override` uses it from the next
`SET_PRESSURE_ADVANCE`. A screen saves through here instead of its own
store while `pa_override` is true. Contract 1.1 (proposed): lane-status-spec
REFERENCE Part D, `pressure_advance`.

| Field | |
|-------|--|
| `head` | Required. The head, 0-based (`T0` = 0). |
| `k` | Required. The linear K, above 0 and below 2. |
| `nozzle_mm` | The nozzle diameter the K was found on. Refused when the head has another size. Unset: unknown, accepted. |
| `high_flow` | `true` or `false`: found on a high-flow nozzle. Refused when the head's nozzle differs. Unset: taken as the head's. |
| `spool_ref` | The spool the K was found on, `{"tracker": "spoolman" or "local", "id"}`. Refused when it is no longer the head's spool, so a K measured on one spool never lands on another loaded since. Unset: the head's spool. A `local` ref is taken while the head has no Spoolman spool (which local spool feeds a head is not tracked yet). |
| `source` | `calibration`, `tuned` or `user` (default). |

Where it goes:

- With Spoolman: the filament field `pa_<key>_<nozzle>` of the spool's
  filament (`pa_u1_04`, `pa_c5_06_hf`), the same field the printer's own
  calibration fills and LaneTag OrcaSync reads.
- Without Spoolman: the printer database (namespace `lanetag_pa`), under
  the OrcaSlicer filament preset the head printed with last. `calibration`
  is kept as source `measured`.
- A local spool (`"tracker": "local"`): its record's
  `filament.pressure_advance` (4 decimals),
  `filament.pressure_advance_nozzle_mm` and
  `filament.pressure_advance_nozzle_high_flow`, and the printer database
  too when the head has a preset.

The answer comes once the value is written: `spool_ref`, the spool that got
it, or null when it went to the head's filament preset in the printer
database. A failure is an error and changes nothing. The status's
`pressure_advance.last` holds the details.

```json
{"result": {"spool_ref": {"tracker": "spoolman", "id": "7"}}}
```
