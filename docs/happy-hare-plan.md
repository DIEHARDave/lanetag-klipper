# Happy Hare support: plan

Status: plan only, nothing built. No Happy Hare printer to test on.

Checked against Happy Hare v4 (`main` at c096ee2, 2026-12-05): the docs at
<https://moggieuk.github.io/Happy-Hare-Doc/> and the code. v3 lives on Happy
Hare's `v3` branch and is not covered.

## What Happy Hare already does

Happy Hare v4 does much of what LaneTag for Klipper does for AFC. Facts that
shape the plan:

- **Gates** are numbered from 0, across all units (`printer.mmu.num_gates`
  is the total). Per-unit details are in `printer.mmu_machine.unit_N`
  (`name`, `first_gate`, `num_gates`, ...).
- **Per-gate status keys** in `printer.mmu`: `gate_status` (0 empty,
  1 available, 2 from buffer, -1 unknown), `gate_filament_name`,
  `gate_material`, `gate_vendor`, `gate_color`, `gate_color_rgb`,
  `gate_temperature`, `gate_spool_id`, `gate_spool_rfid`,
  `gate_remaining_weight`, `gate_initial_weight`, `gate_speed_override`,
  `gate_td`, `gate_td1_color`. Per tool: `ttg_map`, `endless_spool_groups`.
  Current: `gate`, `tool`.
- **Gate map command:** `MMU_GATE_MAP GATE=n SPOOLID= MATERIAL= COLOR= NAME=
  TEMP= WEIGHT= RFID=`. `SPOOLID=-1` clears the spool; `RFID=` with no
  value clears the tag UID.
- **Pending spool:** `MMU_GATE_MAP NEXT_SPOOLID=<id>` gives the spool to the
  next gate that is preloaded (pre-gate sensor or `MMU_PRELOAD`), within
  `spoolman_pending_id_timeout` (default 20 s). `NEXT_SPOOLID=0` cancels.
  Refused with `spoolman_support: pull`.
- **`spoolman_support` modes:**
  - `off`: the spool ID is stored but not used; no active spool.
  - `readonly`: `SPOOLID=` works and the spool is made active; nothing is
    written to Spoolman.
  - `push`: like `readonly`, and the gate map is written to Spoolman.
  - `pull`: Spoolman is the source of truth; local `MMU_GATE_MAP` edits are
    overwritten. Use `MMU_SPOOLMAN GATE=n SPOOLID=<id>`.
- **Spool on two gates:** setting a spool on a gate clears it from any other
  gate (`assign_spool_id` in `mmu_gate_maps.py`).
- **Empty spools are not refused.** `gate_remaining_weight` is only shown in
  the gate map.
- **Active spool:** Happy Hare sets Moonraker's active spool when a gate load
  finishes and clears it before tip forming or cutting
  (`mmu_filament_movement.py`).
- **lane_data:** Happy Hare writes Moonraker `lane_data` itself
  (`components/mmu_server.py`, `persist_gate_map` in `mmu_gate_maps.py`).
- **EndlessSpool groups** (`MMU_ENDLESS_SPOOL GROUPS=a,b,c,...`, one entry
  per gate) are saved in `mmu_vars.cfg` and survive restarts.
  `MMU_ENDLESS_SPOOL RESET=1` goes back to `default_endless_spool_groups`
  in `mmu.cfg`. There is no per-gate backup command like AFC's `SET_RUNOUT`.
- **Pressure advance:** nothing per gate. Happy Hare sets pressure advance to
  0 for tip forming and purging and then restores the value it found
  (`_wrap_pressure_advance`).
- **Its own NFC readers:** `[mmu_nfc_reader]` sections for PN532, PN5180,
  PN7160 and RC522 over I2C on a Klipper MCU, or a PN532 on a host serial port.
  Either one shared reader (tag → Spoolman lookup → pending spool) or one
  reader per gate (read during a gate load, optionally as an endstop).
  Its tag parser covers Bambu, Creality, TigerTag, OpenTag3D, OpenSpool,
  OpenPrintTag, SimplyPrint/QIDI URL tags and generic NDEF JSON, and can
  create Spoolman spools from tag data.
- **Tag UIDs in Spoolman:** Happy Hare keeps them in `extra.rfid_tag`
  (comma-separated, JSON-encoded). LaneTag uses `extra.card_uids` plus
  Spoolman's native tags, so neither sees the other's bindings today.
  `MMU_SPOOLMAN_TAG SPOOLID=<id> RFID=<uid> [APPEND=1]` writes the field.

So on a Happy Hare printer LaneTag for Klipper is a **feeder**: it hands
spools to Happy Hare's gate map and leaves gate state, lane_data and the
active spool to Happy Hare. What it adds: USB readers (ACR122U/CCID, the
LaneTag Bridge), LaneTag Station Wi-Fi scans, QR codes, pressure advance per
spool, OrcaSync, and backup gates set from the slicer.

## Changes

### 1. Detection

- `platforms/klipper.py`: look up the `mmu` object next to `afc()`. AFC wins
  if both exist.
- New `platforms/happy_hare.py` with a mixin used by `KlipperPlatform`, so
  `flsun` (a subclass) gets it too.
- Read `spoolman_support` from `printer.mmu` status.

### 2. Slots

- Slot n = gate n-1.
- `slots()`: `num_gates`, `gate_material`, `gate_color`, `gate_status`
  (1 or 2 = loaded), `gate` for the current slot.
- `slot_label` / `slot_word`: "Gate 3" / "MMU gate"; with more than one unit,
  "Unit 2 gate 1" from `mmu_machine.unit_N.first_gate` and the unit name.
- `lane_slot()` (`NFC_ASSIGN LANE=`): accept `gate3`, `3` and `T3`
  (T3 through `ttg_map`).
- `lane_tags` object: gate names as lane names.

### 3. Assign (new `_mmu_assign`, like `_afc_assign`)

By `spoolman_support`:

| Mode | Tag with a Spoolman spool | Tag without one |
| --- | --- | --- |
| `readonly`, `push` | `MMU_GATE_MAP GATE=n SPOOLID=<id> RFID=<uid>` | `MMU_GATE_MAP GATE=n SPOOLID=-1 MATERIAL= COLOR= NAME= TEMP= RFID=<uid>` |
| `pull` | `MMU_SPOOLMAN GATE=n SPOOLID=<id>` | refuse: Spoolman owns the map |
| `off` | `MATERIAL= COLOR= NAME= TEMP=` only, plus a warning | same |

- No "clear the spool off other lanes" step: Happy Hare does that itself.
- Empty spool (remaining weight 0 or none): warn, but assign anyway, since
  Happy Hare does not refuse it.
- Re-check `gate_spool_id[n]` a few seconds later, like `_check_later`.
- **No slot chosen** (auto mode): `MMU_GATE_MAP NEXT_SPOOLID=<id>`, and say
  "load it into a gate within 20 s". Not in `pull` mode: fall back to the
  slot prompt.
- Do not set Moonraker's active spool: Happy Hare does it on gate load.

### 4. Tag binding in Spoolman

- When LaneTag binds a UID to a spool, also add it to `extra.rfid_tag`
  (comma-separated, keep existing UIDs), so Happy Hare's own readers find
  the spool.
- When LaneTag looks up a UID, also match `extra.rfid_tag`, so tags bound by
  Happy Hare work with LaneTag.
- Both only when Happy Hare is detected, or always (cheap, one more field).
  Decide before building.

### 5. lane_data

- `lane_data_producer()` returns `"Happy Hare"`; LaneTag writes no
  lane_data.

### 6. Backup gates ([runout.py](../python/lanetag/runout.py))

- `; lanetag_runout = lane1:lane3,lane2:none` → EndlessSpool groups:
  gates in a chain share a group, a gate set to `none` gets a group of its
  own.
- Groups are symmetric (A backs up B and B backs up A). Our map is one-way,
  so some choices can't be expressed exactly; `backup_lanes` status says
  `symmetric: true` so OrcaSync can warn.
- Print start: save the current `endless_spool_groups` in a save_variable
  (like `lanetag_backup_wipe`), then `MMU_ENDLESS_SPOOL ENABLE=1 GROUPS=...`.
- Print end (complete or cancel): send the saved groups back. Not
  `RESET=1`: the groups persist, and `RESET=1` would wipe the user's own.
- After a restart mid-print, the save_variable restores the groups.

### 7. Pressure advance

- `pa_head_spool(0)` = `gate_spool_id[gate]`.
- Set the value after the gate load; Happy Hare's tip-forming and purge
  wrapper restores it afterwards.

### 8. Status and warnings

- `status_lines`: "MMU gates: 0-7, spoolman_support=readonly".
- `NFC_STATUS` warns when:
  - `spoolman_support` is `off` (spool IDs aren't used);
  - an `[mmu_nfc_reader]` section uses the same reader or serial port as
    LaneTag (two drivers on one reader fight).

### 9. Tests, docs, consumers

- Tests: fake `mmu` object; slots, assign per mode, `NEXT_SPOOLID`,
  lane_slot, runout groups, `rfid_tag` binding.
- README: a Happy Hare section (modes, feeder role, readers).
- `klipper/install.sh` needs no change.
- LaneTag OrcaSync: see section 10.
- LaneTag-Helix reads `lane_tags`, so no change is expected.

### 10. LaneTag OrcaSync

Happy Hare has no OrcaSlicer plugin. It relies on two things:

- **lane_data for Orca's own filament sync.** `push_lane_data` in
  `components/mmu_server.py` writes one entry per gate with the same keys as
  AFC: `lane` (gate number as a string), `material`, `color`, `name`,
  `vendor_name`, `nozzle_temp`, `bed_temp`, `spool_id`, `filament_id`, `td`,
  `scan_time` (always null). Empty gates get all-null values.
- **Tool-to-gate automap on the printer.** At print start the
  `MMU_START_SETUP` macro sends `MMU_SLICER_TOOL_MAP ... AUTOMAP=<strategy>`
  for each slicer tool; `variable_automap_strategy` in `mmu_macro_vars.cfg`
  is `none`, `filament_name`, `material`, `color` or `closest_color`.
  `spool_id` is listed but marked "[FUTURE]". Automap rewrites the
  tool-to-gate map (`ttg_map`).

So Happy Hare matches tools to gates by name, material or color, never by
spool. OrcaSync knows each tool's Spoolman spool, so it fills that gap.

Changes in OrcaSync:

- **Gate list:** read `lane_data` as for AFC; the format already matches.
  Tell Happy Hare apart from AFC by the `mmu` object in
  `/printer/objects/list`. Gate names "Gate 0".. (or "Unit 2 gate 1" from
  `printer.mmu_machine`).
- **Tool map at export:** write the slicer tools' gates as one line,
  `; lanetag_ttg_map = g0,g1,...`, which LaneTag for Klipper turns into
  `MMU_TTG_MAP MAP=g0,g1,...` at print start (like `lanetag_runout`), after
  Happy Hare's `MMU_START_SETUP`. Writing `MMU_TTG_MAP` straight into the
  G-code would also work, but then it runs before or after Happy Hare's own
  setup depending on the user's start G-code.
- **Automap clash:** Happy Hare's automap rewrites the map again unless
  `automap_strategy` is `none`. OrcaSync's export window and `NFC_STATUS`
  say so when the strategy is anything else.
- **Backup gates:** the export window offers backup gates for Happy Hare
  too, sent as `; lanetag_runout` and turned into EndlessSpool groups
  (section 6). The window says groups are symmetric, using `backup_lanes`
  `symmetric: true`.
- **Presets and pressure advance:** no change; they come from Spoolman.

Before building: ask moggieuk whether `spool_id` automap is planned. If
Happy Hare matches by spool itself, OrcaSync only needs the presets and
backup gates, and the `lanetag_ttg_map` line can go.

## Size

About 300-400 lines plus tests, most of it in `platforms/happy_hare.py`,
plus the `lanetag_ttg_map` handling. The runout group conversion is the only
tricky part. OrcaSync: the Happy Hare detection, the tool-map line and the
window texts.

## Not yet known

- How Happy Hare behaves on real hardware with the commands above: no
  Happy Hare printer to test on.
