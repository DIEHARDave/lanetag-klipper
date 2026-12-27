# Screen contract

What a printer screen can rely on when it drives LaneTag for Klipper itself.
HelixScreen 1.2 and later does this natively. The contract has a version,
`"contract": "1.0"`, in the `lane_tags lanetag_klipper` object, the
`lanetag_klipper` object and the `info` endpoint.

- A change that breaks a client bumps the major number (2.0). A screen only
  uses the native path on the major version it knows, and leaves older or
  newer ones to the lanetag-helixscreen plugin.
- Additions (a new field, a new endpoint) bump the minor number (1.1).
- 1.0 is the first version. LaneTag for Klipper releases before it have no
  `contract` field.

The lane-status spec carries the same contract, so it is documented outside
this repo too.

## Objects

**`lane_tags lanetag_klipper`** (lane-status-spec section 2.4): `contract`,
`spec_version`, `version`, `tags.readers`, `tags.pending` (`{"uid", "spool"}`
or null), `assign` and `cancel`. Also `switches_active_spool` (lane-status-spec
section 6.3, contract 1.1 key published ahead of the rest of 1.1): true when
switching Moonraker's active spool at every feed change is LaneTag for
Klipper's job on this printer, also while no lane has a spool, so a screen
leaves the switching to it. Today that is a printer with several heads on
the plain Klipper platform, and the Snapmaker U1 on Kiln OS, each with
`head_active_spool` on. A single toolhead, Kiln OS on other printers, Z-Mod,
FLSUN and the U1 on Extended Firmware (SpoolLink switches it there) report
false: there a scan sets the active spool once at most, or something else
switches it.

A screen changes a lane's spool with the spec's `SET_SPOOL_ID LANE=
SPOOL_ID=` (empty or 0 clears), sent to whatever keeps the links. On the
Snapmaker U1 with Kiln OS that is LaneTag for Klipper, which registers the
command when nothing else has it (`LANE=` lane1-lane4 or T0-T3); the
active spool follows at once when that head prints.

**`lanetag_klipper`**, these fields:

| Field | |
|-------|--|
| `contract` | `"1.0"`. |
| `pending` | A scan is waiting for a slot. |
| `last` | The last scan's summary, or null. |
| `screen` | The client holding the screen lease, or `""`. |
| `choices` | While a scan waits: `{"hint", "create_spool", "slots"}`. Each slot is `{"slot", "label", "lane", "material", "color", "loaded"}`. |
| `write` | The tag write in progress: `state` `waiting`, `done` or `failed`, plus `title`, `format`, `spool`, `timeout`, `message`. |
| `slot_reader` | The printer has a reader per slot (Snapmaker U1): no picker, no writing. |
| `qr_scanning`, `qr_error` | A camera QR scan is running; why the last one found nothing. |
| `registry_revision` | Changes whenever a local spool (no Spoolman, namespace `local_spools`) changes. Contract 1.1 key, published ahead of the rest of 1.1. |
| `head_spools` | Each head's Spoolman spool where LaneTag for Klipper keeps them (the Snapmaker U1 on Kiln OS): `{"0": id or null, ...}`, by head from 0. `null` elsewhere. Contract 1.1 key, published ahead of the rest of 1.1. |
| `pa_override` | LaneTag for Klipper sets pressure advance itself (the `pa_override` setting on and `SET_PRESSURE_ADVANCE` wrapped). A screen leaves pressure advance alone while it is true. |

Lane records LaneTag for Klipper writes itself (where no producer does)
carry `pressure_advance`, `pressure_advance_source`,
`pressure_advance_nozzle_mm` and `pressure_advance_nozzle_high_flow` while
`pa_override` is true, all null for a spool with no stored value (contract
1.1, proposed).

`lane` is the producer's name for a slot, the one `NFC_ASSIGN LANE=` takes:
AFC's lane name, `E0`.. with zmod_afclite, otherwise `lane<n>`. It stays the
same when the label changes.

## Endpoints

All under `printer.lanetag_klipper.*` (JSON-RPC) or `/printer/lanetag_klipper/*`.
See [remote-api.md](remote-api.md) for parameters and replies.

| Endpoint | |
|----------|--|
| `info` | Slots (with `lane`), pending scan, `contract`. |
| `screen` | Take, renew or end the screen lease. |
| `assign` | Put the waiting scan into a slot. |
| `cancel` | Dismiss the waiting scan. |
| `consumed` | The screen put the scan into a lane itself: close it and bind the UID, no lane change, no lane_data. |
| `rescan` | Read the tag on the reader again (`slot` on slot readers). |
| `prompt` | The last scan waits for a slot again. |
| `create_spool` | Add the scan's filament to Spoolman. |
| `write`, `write_cancel` | Write a spool onto the next tag; stop waiting. |
| `scale` | Contract 1.1 (proposed): the scale's weight, the spool to weigh, and the scale commands. |
| `ports` | Contract 1.1 (proposed): the USB serial ports, and a picked port tried for the reader or the scale bridge and kept. |
| `pressure_advance` | Contract 1.1 (proposed): save a K a screen found for a head where LaneTag for Klipper keeps measured values, so `pa_override` uses it. |

## Screen lease

A screen that draws its own slot picker holds a lease through the `screen`
endpoint and renews it before it runs out. While a lease lasts, no slot
prompt goes to Mainsail or Fluidd. When the last one ends, the web prompt
comes back.

Leases are kept per client id, so one client never ends or takes another's.
`lease: 0` ends only the caller's own. `screen` in the status (and in the
endpoint's reply) names one holder: `helixscreen-native` while its lease lasts,
otherwise the client that claimed last.

The client id `helixscreen-native` is HelixScreen's own LaneTag support.
While that client holds the lease, `lane_data: auto` treats HelixScreen as the
lane_data writer and LaneTag for Klipper writes no lane_data. Any other client
(the lanetag-helixscreen plugin) only takes over the prompt.

An old lanetag-helixscreen without the native check still gets a lease of its
own, but `screen` names `helixscreen-native`, so the plugin draws no second
picker. If the native lease ends while the plugin's is still live, the plugin
takes over at once.
