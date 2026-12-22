# Pressure advance per spool

Each spool's filament in Spoolman keeps one pressure advance value per
printer and nozzle. When a print starts, the printer uses the value of the
spool that's really loaded, whatever the slicer preset says.

This guide sets that up on any printer LaneTag for Klipper runs on. You need
LaneTag for Klipper 0.9.0 or later (Creator 5, AD5X, U1) or the version after
0.9.1 (FLSUN T1, other Klipper printers), and Spoolman connected to
Moonraker. LaneTag OrcaSync is optional: it fills in values from OrcaSlicer
presets. The T1 needs the OrcaSync version after 0.6.1.

## How it works

1. **Where values live.** Spoolman filament field `pa_<key>_<nozzle>`. For
   example `pa_c5_04` for a Creator 5 with 0.4 mm nozzles, `pa_u1_06_hf` for
   a U1 with a 0.6 high-flow nozzle, `pa_t1_04` for a FLSUN T1. A 0.4 value
   is never used for a 0.6 nozzle.
2. **How the printer finds the spool.** Each head's spool comes from:

   | Printer | Head's spool |
   |---|---|
   | Creator 5 (Zmod) | The spool in that head's lane (Zmod AFC panel, else the last tag assigned) |
   | AD5X (Zmod) | The IFS slot loaded now |
   | Snapmaker U1 | The spool the U1 has on that head |
   | FLSUN T1, other Klipper printers | Moonraker's active spool, or AFC's loaded lane |

3. **What gets used.** With `pa_override: True` every
   `SET_PRESSURE_ADVANCE` the slicer sends is replaced, in this order, by:
   1. the value Auto PA / flow calibration measured in this print (C5, U1),
   2. the spool's `pa_<key>_<nozzle>` in Spoolman,
   3. otherwise the slicer's value, unchanged.

Kiln OS has no pressure advance support in LaneTag for Klipper yet.

## Step 1: turn it on on the printer

**The quick way:** in LaneTag OrcaSync, open the **LaneTag** tab, go to
**Pressure advance per printer** and click **Set up this printer**. Or run
this in the printer's console:

```
NFC_PA_SETUP OVERRIDE=1                          ; FLSUN T1, AD5X, other Klipper printers
NFC_PA_SETUP OVERRIDE=1 RECORD=1 AUTO=missing    ; Creator 5, Snapmaker U1
```

It takes effect at once, with no restart. It also creates the Spoolman
field, so you can skip step 3. The choice beats the config file.
`NFC_PA_SETUP` with no options shows what's on. `NFC_PA_SETUP RESET=1`
goes back to the config file's values.

Where the choice is kept:

- **Printers with `[save_variables]`** (Zmod, the FLSUN T1): in the
  variables file, as `lanetag_pa_override`, `lanetag_pa_record` (0 or 1),
  `lanetag_pa_auto` (`"off"`, `"missing"`, `"always"`) and
  `lanetag_print_setup` (0 or 1). `SAVE_VARIABLE` changes them too, from a
  macro or the console, within 5 seconds:
  `SAVE_VARIABLE VARIABLE=lanetag_pa_override VALUE=0`. A value of `None`
  goes back to the config file. An older `lanetag_pa_settings.json` moves
  into the variables file by itself.
- **Others** (the Snapmaker U1, which has no variables file): in
  `lanetag_pa_settings.json` next to `printer.cfg`.

### Only the NFC part, no pressure advance

All the options are off by default. A printer you never set up prints
exactly as its own software says. To turn everything off again:

```
NFC_PA_SETUP OVERRIDE=0 RECORD=0 AUTO=off PRINT_SETUP=0
```

`PRINT_SETUP=0` (Zmod, Snapmaker U1) also ignores the `; lanetag_*` lines
LaneTag OrcaSync's export window writes into a file: tool map, bed
leveling, timelapse and auto PA. Prints then start with the slicer's or
the printer's own choices. In the config file the option is
`print_setup: False`.

**By hand:** add the options to your own LaneTag for Klipper section, then restart
Klipper (`RESTART`). Updates never overwrite these files.

| Printer | File | Section |
|---|---|---|
| Zmod (Creator 5, AD5X) | `mod_data/user.cfg` | `[lanetag_klipper]` |
| Kiln OS (AD5X) | `local.cfg` | `[lanetag_klipper]` |
| Snapmaker U1 | `extended/klipper/lanetag_klipper.cfg` | `[lanetag_klipper]` |
| FLSUN T1 / T1 Pro | `lanetag_klipper_user.cfg` next to `printer.cfg` (create it) | `[lanetag_klipper]` |
| OpenCreator, other Klipper printers | `printer.cfg` | `[lanetag_klipper]` |

Up to v0.11 the section was `[ff_nfc]` (`[flsun_nfc]` on the T1, in
`flsun_nfc_user.cfg`; `lanetag_nfc.cfg` on the U1). The plugin renames
them at its first start after the update.

Printers that measure pressure advance themselves (Creator 5, U1):

```ini
[lanetag_klipper]
pa_record: True          # keep every measured value in Spoolman
pa_override: True        # print with the spool's stored value
pa_auto_calibrate: missing   # measure only spools with no value yet
```

Printers that measure nothing (AD5X, FLSUN T1, other Klipper printers):

```ini
[lanetag_klipper]
pa_override: True
```

Optional, on any printer:

```ini
# pa_key: t1             # default: c5, ad5x, u1, t1, else the host name
# pa_name: T1            # label in Spoolman and OrcaSync
# pa_nozzle: 0.6 hf      # default: [extruder] nozzle_diameter, else 0.4
```

Two printers of the same model share values when they share a `pa_key`.
Give each its own key to keep them apart. Set `pa_nozzle` when you fit a
nozzle that `[extruder] nozzle_diameter` doesn't report (a 0.6, or any
high-flow nozzle).

## Step 2: check the printer

Run `NFC_STATUS` in the console:

```
Pressure advance: pa_t1_04 (T1), record off, apply on load off, override on, auto calibrate off
T0: 0.025 from slicer value (spool 17 SUNLU PLA Gold has no pa_t1_04)
```

Or ask Moonraker:

```sh
curl -s 'http://PRINTER:7125/printer/objects/query?lanetag_klipper=pressure_advance'
```

`key` and `fields` give the Spoolman field this printer reads; `override`
must be `true`.

## Step 3: create the Spoolman field

You only need this step if you enter values by hand. LaneTag for Klipper
creates the field the first time it records a measured value, and LaneTag
OrcaSync creates it the first time it pushes a value.

To create it yourself, open Spoolman's Settings, Extra Fields, Filament,
and add the field: key `pa_t1_04`, type Float. Or with curl:

```sh
curl -X POST 'http://SPOOLMAN:7912/api/v1/field/filament/pa_t1_04' \
  -H 'Content-Type: application/json' \
  -d '{"name": "PA: T1 0.4", "field_type": "float", "order": 200}'
```

## Step 4: get values into Spoolman

Use any of these. They all write the same field.

- **Let the printer measure (Creator 5, U1).** With `pa_record: True`, every
  Auto PA / flow calibration result goes onto the loaded spool's filament.
  `pa_auto_calibrate: missing` then measures only spools that still have no
  value, also when the print comes from Snapmaker Orca or the Snapmaker app
  with flow calibration ticked, or from Flash Studio or OrcaSlicer's
  Flashforge send with Auto PA ticked. `NFC_PA_CALIBRATE MISSING=1`
  measures them while idle.
- **Print a test (any printer).** In OrcaSlicer, run Calibration, then
  Pressure Advance, and read the best line. Or run Klipper's `TUNING_TOWER`.
  Then enter the value with one of the two ways below.
- **From an OrcaSlicer preset (LaneTag OrcaSync).** Select the printer, then
  on the **LaneTag** tab, under **Pressure advance per printer**, leave the
  field on **Auto (from the printer)**. Enter the value in the filament
  preset's pressure advance and push the preset to Spoolman. A value that
  differs from the preset's `orca_pressure_advance` goes into this printer's
  field.
- **By hand.** Type the value into the filament's field in Spoolman, or
  use curl (Spoolman merges `extra`, so other fields stay):

  ```sh
  curl -X PATCH 'http://SPOOLMAN:7912/api/v1/filament/55' \
    -H 'Content-Type: application/json' \
    -d '{"extra": {"pa_t1_04": "0.031"}}'
  ```

## Step 5: print

Load the spool: scan its tag, or pick it in Mainsail, Fluidd, HelixScreen
or the AFC panel. Start the print. The console shows each head's choice
once:

```
PA T0: 0.031 from Spoolman pa_t1_04 (spool 17 SUNLU PLA Gold); slicer 0.025
```

On the FLSUN T1 and other single-head printers, the active spool is read
every 5 seconds, so pick the spool a few seconds before you start the
print.

### Swapping a spool mid-print

Pause, swap the spool, and assign the new spool to that lane, slot or
head before you resume. The printer then sets the new spool's value at
once:

```
PA T0: 0.045 from Spoolman pa_c5_04 (spool 9 SUNLU PLA+ 2.0 Red), after the swap
```

- If the Spoolman lookup is still running when you resume, the value is set
  mid-print as soon as the lookup finishes.
- If the new spool has no value for this printer and nozzle, the head goes
  back to the slicer's last value in this print. If the slicer sent none
  yet, the current value stays and the console says so.
- On the Creator 5 and U1, the value Auto PA or flow calibration measured
  at the start of the print belongs to the old spool. After a swap that
  head no longer uses it. The next print measures again as usual.

## Screens and lane_data

While `pa_override` is on, a printer screen leaves pressure advance to
LaneTag for Klipper (`pa_override` in the `lanetag_klipper` object).

- A screen that measures or tunes a K saves it through the
  `pressure_advance` endpoint ([remote-api.md](remote-api.md)). It goes
  where the printer's own measured values go.
- In the lane records LaneTag for Klipper writes itself, each lane shows
  the K its spool gets: `pressure_advance`, `pressure_advance_source`
  (`spoolman`), `pressure_advance_nozzle_mm` and
  `pressure_advance_nozzle_high_flow`. These are the lane-status-spec keys.
  A spool with no stored value has them all null: the slicer's value a
  print then runs with is not the spool's. LaneTag for Klipper writes lane records only
  where nothing else writes them (no AFC, no Zmod slot mirror, not the U1,
  not Kiln with an IFS). Spoolman only: without it, a value belongs to a
  print's filament preset, not to a lane's spool.

## Troubleshooting

| Console says | Fix |
|---|---|
| `has no pa_<key>_<nozzle>` | The filament has no value for this printer and nozzle: add one (step 4). |
| `no spool known for T0` | No active spool: scan the tag or pick the spool. |
| `not looked up yet` | The spool was just set; the next `SET_PRESSURE_ADVANCE` uses it. |
| Wrong field (`pa_ad5x_04` on a C5, a host name key) | Set `pa_key`. |
| Wrong nozzle in the field name | Set `pa_nozzle` or `[extruder] nozzle_diameter`. |
