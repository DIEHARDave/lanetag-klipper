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
  "plugin": "lanetag_klipper", "object": "lanetag_klipper", "api": 1,
  "enabled": true, "printing": false,
  "pending": null, "remote": null,
  "toolchanger": false, "current": 1,
  "slots": [
    {"slot": 1, "label": "Slot 1", "material": "PLA", "color": "FFFFFF", "loaded": true}
  ]
}}
```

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
