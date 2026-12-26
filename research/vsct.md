# SSIC `VSCT` vehicle table (`Driver.exe 1.04`)

Static reverse engineering of `Driver.exe` 1.04 (image base `0x00400000`,
no ASLR) and full audit of all 150 vanilla vehicles in
`Install/dngvehicles.sp` (`SSIC/NONR/VSCT`), plus host-free derivation rules
validated against all 48 vanilla/Forza pairs and the 725-car cached FH1+FM4
roster (`Part of #903`).

## Binary layout (`confirmed-static`)

`SSIC/NONR/VSCT` is `0x3140` bytes in the vanilla archive:

- **Header (8 bytes):** `"VSCT"` magic (`+0x00`), `u16 version = 1` (`+0x04`,
  unread in `Driver.exe`), `u16 count = 450` (`+0x06`, read by `FUN_0086C540`
  and `FUN_0086C550`).
- **Records (`count × 0x1C` = 28 bytes each):** `struct.Struct("<HBBH16s6B")`.
  Every vanilla vehicle has 3 **byte-identical** records under its base
  `spool_id` (0 of 150 vehicles differ across their 3 records).

| Offset | Size | Type | Field | Vanilla (150 vehicles) | Readers in `Driver.exe 1.04` |
| --- | ---: | --- | --- | --- | --- |
| `+0x00` | 2 | `u16` | `spool_id` | 150 unique IDs (`62..303`), 3× each | `FUN_0086C550` (`0x0086C57C`, matched against `id & 0xFFF`), `FUN_0048C580` (`0x0048C585`), `VEdit.GetVehicleTypes` (`0x0062719A`) |
| `+0x02` | 1 | `u8` | `vehicle_type` | `0`: 120, `1`: 20, `2`: 3, `5`: 2, `6`: 3, `7`: 1, `12`: 1 | `FUN_008908A0` (`0x0089094F` -> cached at `spec+0x48AC`), `FUN_007EB970` (`0x007EBAEB`), `FUN_007EC880` (`0x007EC915`), uncalled `FUN_007EB5B0` (`0x007EB5D7`) |
| `+0x03` | 1 | `u8` | `occupant_rig` | `0`: 68, `1`: 59, `3`: 18, `4`: 5 | `FUN_00559F50` (`0x00559F8B`), `FUN_008DA140` (`0x008DA1FD`), `FUN_008DDF50` (`0x008DDFD9`) -> `0x00567FB9` |
| `+0x04` | 2 | `u16` | reserved | `0x0000` (150/150) | **Unread** anywhere in `Driver.exe 1.04` |
| `+0x06` | 16 | `char[16]` | `name` | ASCII model name, len 6..16, zero-padded | `FUN_0048AF10` (`0x0048AF53`, `add eax, 6` -> `strncpy_s`), `FUN_0048C580` (`0x0048C5C4`, `add esi, 6` -> `lua_pushstring`) |
| `+0x16` | 1 | `u8` | `name_nul` | `0x00` (150/150) | **Mandatory NUL terminator** for 16-char names (`FUN_0048AF10` and `FUN_0048C580` read `rec+6` as an uncapped C string) |
| `+0x17` | 1 | `u8` | `const_17` | `0x01` (150/150) | **Unread** anywhere in `Driver.exe 1.04` |
| `+0x18` | 1 | `u8` | `shift_up` | `0`: 109, `4`: 6, `5`: 7, `6`: 26, `7`: 2 | `FUN_005743E0` (`0x0057455F` -> `DAT_00F08024[b]` -> `driver+0x4C`) |
| `+0x19` | 1 | `u8` | `shift_down` | `0`: 109, `2`: 6, `3`: 7, `6`: 26, `7`: 2 | `FUN_005743E0` (`0x00574574` -> `DAT_00F08024[b]` -> `driver+0x50`) |
| `+0x1A` | 1 | `u8` | `is_automatic` | `0`: 93, `1`: 57 | `FUN_005743E0` (`0x0057454F` `cmp byte [eax+0x1A], 1` -> `driver+0xCE`) -> `FUN_00575150` (`0x005751CC`) |
| `+0x1B` | 1 | `u8` | `category` | `0x00..0x18` (all 25 values) | `FUN_00809370` (`0x0080942B`), `FUN_0088CF90` (`0x0088CF96`), `FUN_0088CFB0` (`0x0088CFB6`), `FUN_0088CFD0` (`0x0088CFD6`) |

## Exhaustive `Driver.exe 1.04` reader audit (`confirmed-static`)

### Resource loader & manager (`vtable 0x00E3967C` / `0x00E39694`)

- `FUN_0086C500`: returns 4cc `0x54435356` (`"VSCT"`).
- `FUN_0086C630` (`vt[0]`): loads VSCT chunk and stores payload pointer at
  `[Engine+0x780]+0x2C` (`dsfcars.asi` hooks this at `0x0086C630` via
  `h_vsct_load` to append car packages' 3×28-byte VSCT records).
- `FUN_0086C670` (`vt[2]`): clears `[Engine+0x780]+0x2C` on unload.
- `FUN_0086C540`: returns `*(u16 *)(vsct + 6)` (3 callers, all in stripped
  `VEdit`: `0x00627136`, `0x00627189`, `0x006271B8`).
- `FUN_0086C600`: returns `vsct + 8 + idx * 0x1C` (1 caller, `VEdit.GetVehicleTypes`
  at `0x00627195`, reads `u16 [eax]` only).
- `FUN_0086C550`: linear scan comparing `*(u16 *)(vsct + 8 + i * 0x1C) == id`
  (1 caller, `FUN_0086C5B0` at `0x0086C5D8`).
- `FUN_0086C5B0`: masks `id & 0xFFF`, calls `FUN_0086C550`, returns pointer to
  the 28-byte record or `NULL`. Exhaustive `.text` scan of all `[+0x780]`
  references confirms **all** non-VEdit access to VSCT goes through
  `FUN_0086C5B0` (**11 call sites total**).

### All 11 callers of `FUN_0086C5B0`

1. **`0x0048AF2E` (`FUN_0048AF10`, VSCT name copy):**
   - If `FUN_0086C5B0(id)` returns `NULL`, copies `"unknown"` (`0x00DD9C8C`)
     via `FUN_00903B70` (`strncpy_s`); otherwise copies `rec + 6`.
   - Callers of `FUN_0048AF10`:
     - `0x0088D08A` (`FUN_0088D020`), `0x0088D0CC`, `0x0088D71C`: builds loose
       config path `"Vehicles\\Configs\\" + name + ".VO3"` (`0x00E39CAC`,
       `0x00E39CA4`) used only when a vehicle has no `VO3D` chunk.
     - `0x0086B960`: diagnostic loop copying loaded vehicle names into a stack
       buffer.
     - `0x005604B5`: compares `name` against `"unknown"` (`0x00DD9C8C`) and a
       2-entry legacy table at `0x01214C0C` containing `"antillivo3"`
       (`0x00DE3B70`) and `"landroamer"` (`0x00DE3B64`) — neither exists in
       retail DSF, so every retail car takes the default branch (`0x01214C98`).
   - **Never hashed.**
2. **`0x0048C66A` (`FUN_0048C630`, Lua `vehiclesAvailable` builder):**
   - Loops `id = 0..0x12F` (`0..303`), calls `FUN_0086C5B0(id)`, and passes the
     record to `FUN_0048C580`, which pushes `{ name = rec + 6, paradigm = "racer" }`
     into Lua table `vehiclesAvailable[id]`.
3. **`0x00559F82` (`FUN_00559F50`, 1st-person cockpit arms selector):**
   - Reads `byte [rec + 3]` (`occupant_rig`, no NULL check) across 4 switch
     tables (`0x0055A0CC`, `0x0055A0E0`, `0x0055A0F4`, `0x0055A108`) for cases
     `0..4`: **case `3` (`DriverTruck`)** selects truck arms descriptors
     (`0x00F07768`, `0x00F07798`, `0x00F077C8`, `0x00F07810`/`0x00F07828`, tag
     `0x637572BF`); **cases `0, 1, 2, 4`** all select standard car arms
     (`0x00F07750`, `0x00F07780`, `0x00F077B0`, `0x00F077E0`/`0x00F077F8`, tag
     `0x41315233`).
4. **`0x0057454A` (`FUN_005743E0`, driver gear-shift animation setup):**
   - Reads `byte [rec + 0x1A] == 1` -> `byte [driver + 0xCE]` (`is_automatic`).
   - Reads `byte [rec + 0x18]` -> `DAT_00F08024[b]` -> `driver + 0x4C` (`shift_up`).
   - Reads `byte [rec + 0x19]` -> `DAT_00F08024[b]` -> `driver + 0x50` (`shift_down`).
   - `DAT_00F08024[0..7]` = `[0x2614F404, 0x2614F404, 0x3715F405, 0x2225FB4E,
     0x3109045A, 0x41104D45, 0x8AC4BCAD, 0x00000000]`.
   - In `FUN_00575150` (`0x005751CC..0x00575238`): on gear change
     (`curr_gear != prev_gear`), if `driver + 0xCE == 0` (manual), queues
     `shift_up` when `curr > prev` else `shift_down`; if `driver + 0xCE == 1`
     (automatic), computes `curr_gear * prev_gear` and skips the shift animation
     when non-zero (suppressing forward shifts `1<->2<->3...` and animating only
     when entering/leaving neutral `0`).
5. **`0x007EB5CE` (`FUN_007EB5B0`, uncalled helper):**
   - Returns `byte [rec + 2]` (or `1` if `NULL`). Zero callers or data refs in
     the retail binary.
6. **`0x007EBAE2` (`FUN_007EB970`, traffic candidate filter):**
   - Rejects a vehicle (`return -1`) if `byte [rec + 2] == 6` (trailer).
7. **`0x007EC90C` (`FUN_007EC880`, vehicle list trailer filter):**
   - Strips entries with `byte [rec + 2] == 6` (trailer) from a candidate list.
8. **`0x00809426` (`FUN_00809370`, traffic category bucketer — NO NULL CHECK):**
   - Reads `byte [rec + 0x1B]` directly (`0x0080942B`) and multiplies by `0xCC`
     to index into **25 (`0x19`) fixed stack buckets `[0..24]`** (copied to
     `[edi + 0x2408]` / `[edi + 0x24D4]`). **Any `category >= 25` corrupts the
     stack.**
9. **`0x00890944` (`FUN_008908A0`, `CVehicleSpecification` init — NO NULL CHECK):**
   - Caches the raw VSCT pointer at `[spec + 0x4858]` (`0x00890949`) and
     `movzx eax, byte [eax + 2]` at `[spec + 0x48AC]` (`0x0089094F`, `0x00890960`).
   - Exhaustive `.text` scan of `+0x4858` and `+0x48AC`:
     - **`+0x48AC` (`vehicle_type`, byte `+2`):**
       - `FUN_0088C900` (getter, 20 call sites) and `FUN_0088D220` (`!= 6`,
         non-trailer check) and `0x0088F429`/`0x0088F46E` (coupling point setup):
         **ONLY values `5` (semi tractor cab: `Old_Rig`, `Modern_Rig`), `6`
         (detached trailer: `Trailer_Flatbed`, `Trailer_Tanker`,
         `Trailer_Transporter`), and `12`/`0x0C` (tow truck: `287 Chevrolet_C10_19`
         tow, adds `+1.8 m` coupling Z from `0x00DE3B2C`) are EVER compared.**
         Values `0` (120 cars), `1` (20 cars, incl. `266` Desanne), `2` (3 cars),
         and `7` (1 car) are never compared and execute the exact same ordinary
         vehicle code path.
     - **`+0x4858` (cached VSCT ptr, ONLY 3 readers — all read byte `+0x1B`):**
       - `FUN_0088CF90` (`getEmergencyType`, called via `0x008CEE5C` and
         `0x008D2F7D`): `cat == 8 -> 4` (tow), `cat <= 3 -> cat` (0=security,
         1=fire, 2=cop, 3=ambulance), else `0` (civilian).
       - `FUN_0088CFB0` (Lua `getAIEvadeType` via `0x008CEE70` -> `0x00652990`):
         reads `DAT_00F3EDD0[cat]` (25-entry u32 table):
         - `0` (civilian): `0x00, 0x04, 0x09, 0x0E, 0x0F, 0x10, 0x11`
         - `1` (heavy/classic/pickup/muscle): `0x05, 0x06, 0x07, 0x08, 0x0A, 0x0B, 0x0C, 0x16, 0x17`
         - `2` (fast/performance/emergency): `0x01, 0x02, 0x03, 0x0D, 0x12, 0x13, 0x14, 0x15, 0x18`
       - `FUN_0088CFD0` (raw `cat` getter, 6 call sites):
         - `0x0048074E` (dead helper) and `0x00482761` (jump table `0x0048285C`/`0x00482864`):
           heavy/utility set `{1, 3, 5, 6, 7, 9, 10, 14}` (`truck=0x07`, `bus=0x0A`,
           `van=0x0E` among civilian categories) vs light cars (`10.0f` weight at `0x00DD6588`).
         - `0x00486E41` and `0x007F5876`: check `cat == 2` (Cop Car).
         - `0x0077A55D`: indexes 25-entry float-pair table `[ebx + cat*8 + 0x5D45C/+0x5D460]`.
         - `0x0086B903`: filters loaded specs by category.
10. **`0x008DA1F8` (`FUN_008DA140`, occupant spawn):** reads `byte [rec + 3]`
    (`occupant_rig`, no NULL check) and passes it to `FUN_0055A250` ->
    `0x00567FB9` switch (jump table `0x00568164`):
    - `0` -> `DriverSport` (`0x01215458`, `0xE6305618`)
    - `1, 2` -> `DriverSaloon` (`0x01215460`, `0x452B5315`)
    - `3` -> `DriverTruck` (`0x01215464`, `0xE828471E`)
    - `4` -> `DriverSport_t` (`0x0121545C`, `0x4530568C`)
11. **`0x008DDFD4` (`FUN_008DDF50`, passenger/occupant spawn):** identical
    `byte [rec + 3]` read -> `FUN_0055A250` -> `0x00567FB9`.

## 150-vehicle vanilla audit (`confirmed-static`)

- **`+0x02` (`vehicle_type`):** `0` (120), `1` (20, incl. `266` Desanne),
  `2` (3: Prison Vans + Fire Truck), `5` (2: `285 Old_Rig`, `286 Modern_Rig`),
  `6` (3: `123/131/289` trailers), `7` (1: `298 Ramp_Truck`), `12` (1: `287` tow).
- **`+0x03` (`occupant_rig`):**
  - `0` (`DriverSport`, 68): coupes (19), muscle (17), supercars (15),
    convertibles (8), hatches (4), low sedans (2: `Ast_Rapide`, `Mustang_Conv`),
    baja buggy (1), El Camino (1), Tanker trailer (1). Height median `1.22 m`,
    `seat_y - hub_y` median `+0.014 m`.
  - `1` (`DriverSaloon`, 59): sedans (20), pickups (8: `F-150`, `F-350`, `Ram 3500`,
    `Ram SRT-10`, `Sierra`, `C10`), SUVs (7), vans (5: `Savana`, `Vandura`,
    `Box Van`, `Grand Caravan`), wagons (2), hatches (5), coupes (7), muscle (3),
    pickup-cab `GMC C5500` (1), trailer (1). Height median `1.50 m`,
    `seat_y - hub_y` median `+0.121 m`.
  - `3` (`DriverTruck`, 18): buses (3/3), heavy trucks/rigs/fire trucks (10),
    cab-over/heavy vans (5: `VW_Camper_1965`, `Courier_2009`, `Security_Van`,
    `Prison_Van`, `Prison_Van_Fast`). Height median `2.98 m`, `seat_y - hub_y`
    median `+0.793 m`.
  - `4` (`DriverSport_t`, 5): ultra-low roofs (`126 Giulia TZ2` `0.97 m`,
    `215 Miura` `0.96 m`, `217 Stratos` `1.06 m`, `224 McLaren F1` `1.11 m`)
    plus `293 Buggy_Boxy`.
- **`+0x04..+0x05`:** `0x0000` on 150/150 vehicles.
- **`+0x06..+0x15` (`name`) & `+0x16` (`name_nul`):** all 150 names are ASCII
  (len 6..16), zero-padded after NUL, with `+0x16 == 0x00` on 150/150.
- **`+0x17`:** `0x01` on 150/150 vehicles.
- **`+0x18/+0x19/+0x1A` (shifter / automatic):**
  - `(0, 0, 0)` manual floor stick: 80
  - `(0, 0, 1)` automatic floor stick: 29 (incl. `266` Desanne)
  - `(4, 2, 0)` / `(5, 3, 0)` paddle shifters: 6 / 7
  - `(6, 6, 1)` column automatic: 26; `(7, 7, 1)` dash automatic: 2 (`Grand Caravan`)
- **`+0x1B` (`category`, era cutoffs):**
  - `0x0C` (`70s muscle`, 21): years `1966..1986` (`< 1990`)
  - `0x0D` (`modern muscle`, 4): years `2009..2010` (`>= 1990`)
  - `0x16` (`classic`, 12): years `1951..1980` (`<= 1980`)
  - `0x11` (`mini car`, 5): years `2008..2011` (`> 1980`)
  - `0x13` (`sports car`, 21): 20/21 are `> 1980` (1972 Miura is the sole exception)

## Host-free derivation rules (`clone_vehicle.derive_vsct_spec`)

The record splits cleanly into **decodable engine/physical fields** and
**authored Reflections per-car labels** (`AGENTS.md`):

### Decodable fields (from `Driver.exe 1.04` static RE & Forza data/geometry)

- `+0x00..+0x01` (`spool_id`): base model ID (`id & 0xFFF` in `FUN_0086C5B0`).
- `+0x02` (`vehicle_type`): **`0`** (`VSCT_VEHICLE_TYPE_NORMAL`). Exhaustive
  RE confirms ordinary cars never trigger the `5` (semi cab), `6` (trailer),
  or `12` (tow truck) branches.
- `+0x04..+0x05`: **`0x0000`** (unread, 150/150 vanilla).
- `+0x06..+0x15` & `+0x16`: sanitized printable ASCII Forza `media` name
  truncated to 16 bytes, zero-padded, avoiding the 3 reserved literals
  (`unknown`, `antillivo3`, `landroamer`), with mandatory **`0x00`** at `+0x16`.
- `+0x17`: **`0x01`** (unread, 150/150 vanilla).
- `+0x18/+0x19/+0x1A`: **`(0, 0, is_auto)`** where `is_auto = 1` iff Forza's
  stock transmission is a CVT (`CVTShiftTime > 0`) or single-speed
  (`NumGears <= 1`), else `0`. (`List_ShiftSystem` in Forza's `gamedb.slt` is
  unreferenced by `Data_Car`/`Data_Drivetrain`, so multi-gear cars use DSF's
  standard floor-shift default `(0, 0, 0)`.)
- `+0x03` physical low-roof upgrade (`DriverSport_t`, `4`): on sport-family
  cars, when `sport_roof_clearance < 0.0` (exact physical intersection of
  `OCCUPANT_RIGS["DriverSport"].crown_hull` with Forza's outer roof at
  `seat_for_marker`, zero margin), promotes `0` -> **`4`** (`DriverSport_t`),
  eliminating roof drops on `LAM_DiabloSV_97`, `BEN_7_Speed8_03`,
  `AUD_3_R18TDI_11`, and `KOE_CC8_02`.

### Authored per-car labels (`+0x03` rig family and `+0x1B` category)

Positive evidence that Reflections assigned `+0x03` (Sport vs Saloon) and
`+0x1B` (25-value category enum) per car by hand rather than from a formula:

- **Same-dimension vehicles assigned opposite `+0x03` rigs in vanilla:**
  `135 Aston_Martin_V12` (`height 1.13 m`, `seat_y - hub_y = -0.047 m`) is
  `DriverSaloon` (`1`) while `139 Audi_R8_V10` (`height 1.19 m`,
  `seat_y - hub_y = -0.047 m`) and 4-door `134 Aston_Martin_Rapide` (`1.29 m`)
  are `DriverSport` (`0`); `241 RUF_CTR_YellowBird` (`1.20 m`) is `DriverSaloon`
  (`1`) while `243 RUF_RT12` (`1.26 m`) is `DriverSport` (`0`).
- **Overlapping `+0x1B` category labels on peers:** `139 Audi_R8_V10` (`0x13`
  sports car) vs `189 Ford_GT` (`0x12` super car); `210 Lamborghini_Countach`
  (`0x12` super car) vs `215 Lamborghini_Miura` (`0x13` sports car);
  `248 Shelby_Cobra` (`0x0C` 70s muscle) vs `161 Corvette_60` (`0x16` classic).

Roster-wide authored mappings (no per-car exceptions; held-out LOO validated below):

- `+0x03` (`occupant_rig` family):
  - `bus`, `truck` -> **`3`** (`DriverTruck`, matches 3/3 vanilla buses and heavy trucks)
  - `coupe`, `convertible`, `muscle`, `supercar`, `race` -> **`0`** (`DriverSport`,
    or **`4`** `DriverSport_t` on physical roof intersection above)
  - `sedan`, `wagon`, `hatch`, `suv`, `pickup`, `van`, and unknown body classes
    -> **`1`** (`DriverSaloon`, matching `derive_vsct_category`'s `0x10` saloon default)
- `+0x1B` (`category`): civilian-only map from Forza `body` + `year` (`bus -> 0x0A`,
  `truck -> 0x07`, `van -> 0x0E`, `pickup -> 0x0B`, `suv -> 0x0F`,
  `sedan/wagon/unknown -> 0x10`, `supercar/race -> 0x12`,
  `hatch -> 0x16 if year <= 1980 else 0x11`,
  `muscle -> 0x0C if year < 1998 else 0x0D`,
  `coupe/convertible -> 0x16 if year <= 1980 else 0x13`). Guaranteed in `0..24`
  and never in `SPECIAL_CATEGORIES`.
  - Classic upper bound `1980` is the exact observed `max(year)` of all 12
    vanilla `0x16` classic vehicles (`1951..1980`).
  - Muscle boundary `1998` (`TODO(fit, #903)`): vanilla `0x0C` (`1966..1986`,
    including `1986 Camaro Z28`) and `0x0D` (`2009..2010`) have no cars in
    `1987..2008`. The midpoint `ceil((1986 + 2009) / 2) = 1998` keeps 3rd-gen
    F-bodies (`1987 PON_TransAmGTA_87`, `1990 CHE_CamaroIROCZ_90`) together in
    `0x0C` alongside vanilla's `1986 Camaro Z28` while placing 2000s+ modern
    muscle cars in `0x0D`.

## Validation (`offline-checked`)

### Held-out LOO validation on all 48 vanilla/Forza pairs (`handling_dsf.PAIRS`)

Per-body majority rig, per-body majority category, and era cutoffs (`classic_cut`,
`muscle_cut = (max(0x0C) + min(0x0D)) / 2`) were learned strictly on the training
split in each of the 48 leave-one-out folds (both on the ~112 non-special vanilla
vehicles excluding the held-out `sid` — learning `classic_cut = 1980` and
`muscle_cut = 1997.5` in 48/48 folds — and strictly on the 47 other pairs alone):

| Metric | LOO (112 vanilla excl. `sid`) | LOO (47 other pairs) | Template `266` Desanne |
| --- | ---: | ---: | ---: |
| `occupant_rig` (`+0x03`) exact | **40 / 48 (83.3%)** | **40 / 48 (83.3%)** | 13 / 48 (27.1%) |
| `occupant_rig` Sport-family `{0,4}` vs Saloon `1` | **43 / 48 (89.6%)** | **43 / 48 (89.6%)** | 13 / 48 (27.1%) |
| `vehicle_category` (`+0x1B`) exact | **37 / 48 (77.1%)** | **34 / 48 (70.8%)** | 5 / 48 (10.4%) |
| `getAIEvadeType` (`DAT_00F3EDD0[+0x1B]`) exact | **44 / 48 (91.7%)** | **43 / 48 (89.6%)** | 7 / 48 (14.6%) |
| Heavy/light switch (`0x0048074E`/`0x00482761`) exact | **48 / 48 (100.0%)** | **48 / 48 (100.0%)** | 48 / 48 (100.0%) |
| `getEmergencyType` (`0x0088CF90`) exact | **48 / 48 (100.0%)** | **48 / 48 (100.0%)** | 48 / 48 (100.0%) |
| `vehicle_type` (`+0x02`) branch equivalence | **48 / 48 (100.0%)** | **48 / 48 (100.0%)** | 48 / 48 (100.0%) |
| `is_automatic` (`+0x1A`) exact | **39 / 48 (81.2%)** | **39 / 48 (81.2%)** | 10 / 48 (20.8%) |

The 5 Sport-vs-Saloon rig misses are borderline GT/coupe/hot-hatch models
(`AUD_S5_DLC`, `AST_V12VANTAGE_10`, `RUF_YELLOWBIRD_87`, `AST_RAPIDE_10`,
`VW_SCIROCCOR_11`), where `DriverSport` and `DriverSaloon` differ by `7.3 mm`
crown height and `1.1 mm` fist position; the other 3 exact rig misses are
vanilla `DriverSport_t` (`4`) cars (`LAM_MIURAP400_67`, `LAN_STRATOS_74`,
`MCL_F1_93`), which clear `DriverSport` by `+0.5..+4.6 cm` in Forza's cabin.

### Full cached roster survey (725 FH1+FM4 cars)

- `occupant_rig`: **513** `DriverSport` (`0`), **210** `DriverSaloon` (`1`),
  **2** `DriverTruck` (`3`: `BUS_TOUR_12`, `KEN_T440_12`). (When
  `sport_roof_clearance` from cabin geometry is supplied, closed cars whose
  `DriverSport` head hull penetrates Forza's outer roof — e.g. `LAM_DiabloSV_97`
  `-1.3 cm`, `BEN_7_Speed8_03` `-1.8 cm`, `AUD_3_R18TDI_11` `-2.9 cm`,
  `KOE_CC8_02` `-4.3 cm` — automatically promote to `DriverSport_t` (`4`) and
  gain `+0.4..+3.6 cm` clearance with zero seat drop.)
- `category`: `0x12` super car (210), `0x13` sports car (197), `0x11` mini car
  (102), `0x16` classic (77), `0x10` saloon (70), `0x0C` 70s muscle (28),
  `0x0F` SUV (18), `0x0D` modern muscle (11), `0x0B` pickup (7), `0x0E` van (3),
  `0x0A` bus (1), `0x07` truck (1). **0** special/emergency/out-of-range values.
- `getAIEvadeType`: `0` civilian (193), `1` heavy/classic (114), `2` fast (418).
- `is_automatic`: `0` (720), `1` (5: `TES_RoadsterS_11`, `TOY_Prius_11`,
  `NIS_Leaf_11`, `LEX_CT200h_11`, `CHE_Volt_11`).
- `name`: 201 / 725 media names truncate cleanly to 16 ASCII bytes with `+0x16 = 0x00`.

## Confirmed-runtime validation (`confirmed-runtime`, 2026-12-26)

Four diverse `--host-free` vehicles were built on template `266` Desanne and
packaged both before (template `266` `VSCT`: `ASYM_Desanne_200`, `type=1`,
`rig=1` `DriverSaloon`, `auto=1`, `cat=0x10`) and after (host-free derived
`VSCT` via `clone_vehicle.derive_vsct_spec` + `car_package.make(..., vsct_override=spec)`
+ `cockpit.patch_seats(..., rig=cockpit.vsct_rig(..., rig=spec.occupant_rig))`),
then verified in game via `.\tools\wsb\run-series.ps1 -Remote ocean -Packages ... -Views 'left,front'`:

- **Runs:**
  - `MCL_MP412C_11` (ID 1) & `BMW_M5_12` (ID 2): `ocean-20261226-030109` (before) vs
    `ocean-20261226-030109-r0` (after) — `stage=finished`, `crashed=False`, 0 errors.
  - `FOR_F350SuperDuty_08` (ID 3) & `LAM_DiabloSV_97` (ID 4): `ocean-20261226-031128` (before) vs
    `ocean-20261226-031147` (after) — `stage=finished`, `crashed=False`, 0 errors.
- **Per-car results:**
  - `MCL_MP412C_11` (`supercar 2011`): `VSCT(name='MCL_MP412C_11', type=0, rig=0 DriverSport, auto=0, cat=0x12 super car)` — clean sport posture, `+6.66 cm` head clearance, both hands on rim in left, front, and `DriverEye` cockpit views (`observe-17`/`22`/`28`).
  - `BMW_M5_12` (`sedan 2012`): `VSCT(name='BMW_M5_12', type=0, rig=1 DriverSaloon, auto=0, cat=0x10 saloon)` — clean upright saloon posture, `+14.58 cm` head clearance, hands on rim in left, front, and cockpit views (`observe-64`/`69`/`76`).
  - `FOR_F350SuperDuty_08` (`pickup 2008`): `VSCT(name='FOR_F350SuperDut', type=0, rig=1 DriverSaloon, auto=0, cat=0x0B pickup)` — exact 16-byte ASCII name with `+0x16 = 0x00`, clean left and cockpit views (`observe-25`/`33`).
  - `LAM_DiabloSV_97` (`supercar 1997`, `DriverSport` roof clearance `-1.3 cm < 0`): `VSCT(name='LAM_DiabloSV_97', type=0, rig=4 DriverSport_t, auto=0, cat=0x12 super car)` — reclines cleanly into the Diablo's angled bucket seat with `+3.61 cm` crown clearance and `0.00 cm` seat drop (vs upright `DriverSaloon` + roof drop in `ocean-20261226-031128` `observe-57`), clean hands on rim in left, front, and cockpit views (`observe-66`/`71`/`79`).
