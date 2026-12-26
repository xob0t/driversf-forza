# Host-free `vehicleStats` metadata (`Part of #903`)

Updated: 2026-12-26

Exhaustive audit of `LuaScripts/vehiclestats/vehiclestats.lua` (146 vanilla
entries, IDs `62..303`), all Lua and `Driver.exe 1.04` C++ consumers, and the
host-free derivation rules implemented in
`src/dsfforza/build/vehiclestats_meta.py` and consumed by
`tools/game/lua/dsfcars/register.lua`. Evidence tags follow `dngvehicles.md`
(`confirmed-static`, `confirmed-runtime`, `hypothesis`).

## Why this exists

In `--host-free` mode (`research/host-free.md`), `ported.lua` /
`register.lua` copied `vehicleStats[266]` (ASYM Desanne, `Selectable = false`)
before overriding `Year`, `Speed`/`Strength`/`Drift` (`handling_dsf.stat_bars`),
and (`hud.lua` / `packages_hud.lua`) `Manufacturer`/`Model`/`ManufacturerName`/
`ModelName`/`Picture1`/`GarageEmblem`. Every `--host-free` car therefore
inherited template `266` Desanne's:

- `Price = 0` (free in the garage shop, and tied at `0` in intra-maker sorting);
- `Tier = 1`;
- `Cylinders = "V6 Turbo"`, `Drivetrain = "RWD"`;
- `PowerImperial = "232"`, `PowerMetric = "173"`;
- `TorqueImperial = "274"`, `TorqueMetric = "371"`;
- `WeightImperial = "3876"`, `WeightMetric = "1758"`;
- `OnlineGroup = "231203"` (`SALOON`).

## Exhaustive audit of `vehiclestats.lua` (confirmed-static)

`out/lua-src/LuaScripts/vehiclestats/vehiclestats.lua` (byte-identical to
`LuaScripts.copy/vehiclestats/vehiclestats.lua`) defines **146 entries** across
IDs `62..303` (4 of the 150 vanilla `dngvehicles.sp` base models lack an entry:
`123` trailer, `131`, `277` prison van duplicate, `289`). Six entries have
`Selectable = false` (`172`, `266`, `267`, `268`, `302`, `303`), all with
`Price = 0` and `Tier = 1`.

Across all 146 entries there are **28 distinct keys** (plus 3 optional fields
added by `dsfcars.asi`'s `mod_hud.cpp`: `ManufacturerGlyph`, `ModelGlyph`,
`GarageEmblem`).

### Lua readers (`out/lua-src/`, all 2,096 scripts)

Scanning every decompiled `.lua` file outside `vehiclestats.lua` finds exactly
**5 files** referencing `vehicleStats` or `getVehicleStats`:

1. `LuaScripts/vehiclestats/vehiclestatfunctions.lua`:
   - `getVehicleStats(modelID)` -> returns `vehicleStats[modelID]` (entry point
     for all C++ readers).
   - `onlineGetVehicleLargeImage(id)` -> `Picture2`.
   - `onlineGetVehicleSmallImage(id)` -> `Picture3`.
   - Builds `vehicleStatsLookupTable[UnlockByActivity]` storing
     `ManufacturerName` and `ModelName`.
2. `LuaScripts/gamelogic/vehiclemanager/data/vehicledata.lua`:
   - `vehicleManager.updateVehicleUnlocks` walks `vehicleStats` for
     `UnlockedInGarage`, `UnlockByActivity`, `UnlockedInChapter`, and reads
     `ModelName` for the single-car unlock banner.
3. `LuaScripts/gamelogic/progression/system/preloadprogressionfunctions.lua`:
   - `unlockAllVehicles()` iterates keys of `vehicleStats` (IDs only) to call
     `ProfileSettings.SetVehicleUnlocked/Owned`.
4. `LuaScripts/gamelogic/garages/system/garagesystem.lua`:
   - Garage purchase preview reads `ManufacturerName` and `ModelName` for the
     featured `starBuy` vehicle.
5. `LuaScripts/gamelogic/onlineprogression/system/onlineprogressionsystem.lua`:
   - Online reward unlock reads `ManufacturerName` and `ModelName`.

No vanilla Lua script reads `Price`, `Tier`, `Cylinders`, `Drivetrain`,
`Power*`, `Torque*`, `Weight*`, `Year`, `OnlineGroup`, `Selectable`, `UPlay`,
`UniqueKey`, `Speed`, `Strength`, or `Drift`.

### `Driver.exe` 1.04 C++ readers (confirmed-static)

`Driver.exe` 1.04 references `"getVehicleStats"` (`0x00E1875C`) at exactly **10
call sites** in `.text`:

| Address | Function / role | `vehicleStats` keys read |
| --- | --- | --- |
| `0x006C4F92` | `FUN_006C4F80` (vtable `+0x138`, garage picture hash) | `Selectable`, `Picture1` |
| `0x006C5897` | `FUN_006C57D0` (garage maker-group list & sort) | `Selectable`, `Manufacturer`, `ManufacturerName`; also calls `FUN_006C63D0` and copies `VehicleInfo+0x98` (**`Price`**) into `g_sortkey[id]` (`[esi+0x3264]`, compared at `0x006C576A`) to sort cars within each maker group |
| `0x006C63E8` | `FUN_006C63D0` (vtable `+0x134`, `VehicleInfo` loader) | `Selectable`, `ModelName`, `Manufacturer`, `Model`, `Year`, `Cylinders`, `PowerImperial`, `PowerMetric`, `TorqueImperial`, `TorqueMetric`, `WeightImperial`, `WeightMetric`, `Drivetrain`, `Price`, `Tier`, `UPlay`, `UniqueKey`, `Strength`, `Speed`, `Drift`, `UnlockedInChapter`, `UnlockByActivity`, `UnlockedInGarage` (plus `mod_hud.cpp` hook at `0x006C6855` reading `ManufacturerGlyph`, `ModelGlyph`, `GarageEmblem`) |
| `0x006DC1D5`, `0x006DC710` | Vehicle label formatters (`"%s %s"`) | `ManufacturerName`, `ModelName` |
| `0x006F08BC` | `FUN_006F07D0` (online vehicle browser) | `Manufacturer`, `Model`, `Year`, `Cylinders`, `PowerImperial`, `PowerMetric`, `TorqueImperial`, `TorqueMetric`, `WeightImperial`, `WeightMetric`, `Drivetrain`, `ManufacturerName`, `ModelName`, `OnlineGroup`, `Picture1`, `Picture2`, `Picture3` |
| `0x006F1814` | Online label formatter (`"%s %s"`) | `ManufacturerName`, `ModelName` |
| `0x006F3CDE` | `FUN_006F3BC0` (online vehicle pack info) | Same 17 keys as `FUN_006F07D0`, plus `Speed`, `Strength`, `Drift`, `UPlay` |
| `0x007DAEF9` | Online telemetry URL formatter (`"%s=%s&"`) | `Picture1` |
| `0x007F6456` | Garage hotspot check (`garageEnterHotspot`) | `Selectable` |

`FUN_006C63D0` formats numeric spec strings with locale format templates
(`0x36081` `"%s bhp"`, `0x360A9` `"%s kW"`, `0x36085` `"%s lb-ft"`, `0x360AB`
`"%s N m"`, `0x36086` `"%s lb"`; note a vanilla bug at `0x006C66C0` passes
`0x360AB` instead of `0x36087` `"%s kg"` for `WeightMetric`) and builds a
`0x100`-byte `VehicleInfo` struct via `FUN_006C40C0`:

- `+0x00..+0x3F` (64 B): `ModelName` (upper-cased via `_strupr`)
- `+0x40..+0x4F` (16 B): formatted `Power`
- `+0x50..+0x5F` (16 B): formatted `Torque`
- `+0x60..+0x6F` (16 B): formatted `Weight`
- `+0x70..+0x7F` (16 B): `Cylinders` (**max 15 ASCII chars + NUL**)
- `+0x80..+0x87` (8 B): `Year` (**max 7 chars + NUL**)
- `+0x88..+0x8F` (8 B): `Drivetrain` (**max 7 chars + NUL**)
- `+0x90..+0x93` (4 B): `Manufacturer` (`"%c"`) and `Model` (`"%c"`)
- `+0x94` (u32): `model_id`
- `+0x98` (u32): `Price` (read by `FUN_006C57D0` as `g_sortkey[id]` for garage
  card order, by `FUN_007113A0` at `0x007117CA` & `0x00711851` for card cost
  display, and at `0x006C9A22` for garage purchase)
- `+0x9C` (u32): `Tier` (stored by `FUN_006C40C0` at `0x006C4122`; no other
  offline reader found in `0x006C0000..0x00720000`)
- `+0xA0..+0xEF`: unlock mode (`0` chapter, `1` activity, `2` garage, `3` none)
- `+0xF0/+0xF4/+0xF8` (3×f32): `Strength`, `Speed`, `Drift` (garage panel
  `FUN_007113A0` at `0x007115CD..0x0071163E` and driving/Shift HUDs)
- `+0xFC/+0xFD/+0xFE` (3×u8): `Selectable`, `UPlay`, `UniqueKey`

Note: the separate `Price` / `Tier` / `UnlockedInChapter` strings at
`0x00682832..0x00682881` belong to the abilities/garages `Shop` table, not
`vehicleStats`.

### Complete 28-key classification

| Key | Count / Type | Vanilla values | Reader(s) | Classification & host-free source |
| --- | --- | --- | --- | --- |
| `Year` | 146 str | `"1951".."2011"` (40) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(Data_Car.Year)` |
| `Cylinders` | 146 str | 30 values (`"V8"`, `"L4 Turbo"`, `"H6 BiTurbo"`, `"V8 S/Chgr"`, `"V8 TD"`, `"Electric"`, …) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: Forza `List_EngineConfig` + `List_Cylinders` + `List_Aspiration` + `Data_Engine.Diesel`/`Rotary` (max 15 chars) |
| `Drivetrain` | 146 str | `"RWD"` (106), `"FWD"` (16), `"AWD"` (12), `"4WD"` (12) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: Forza `List_DriveType` (`FWD`/`RWD`/`AWD`) |
| `PowerMetric` | 146 str | kW integer string | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(SimPeakPower / 10))` kW |
| `PowerImperial` | 146 str | bhp integer string (vanilla `PI/PM` median `1.34143` vs exact `1/0.7457 = 1.34102`) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(kw / 0.745699872))` bhp |
| `TorqueMetric` | 146 str | Nm integer string | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(SimPeakTorque * 100))` Nm |
| `TorqueImperial` | 146 str | lb-ft integer string (vanilla `TI/TM` median `0.73758` vs exact `0.73756`) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(nm * 0.737562149))` lb-ft |
| `WeightMetric` | 146 str | kg integer string | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(Mass))` kg (`List_UpgradeCarBodyWeight.Mass`, fallback `CurbWeight * 100`) |
| `WeightImperial` | 146 str | lb integer string (vanilla `WI/WM` median `2.20462` vs exact `2.20462`) | `FUN_006C63D0`, `FUN_006F07D0`, `FUN_006F3BC0` | **Decodable**: `str(round(kg * 2.20462262))` lb |
| `OnlineGroup` | 146 str | 9 oasis IDs from `Locale/English/loc.sp`: `231202` MUSCLE (23), `231203` SALOON (22), `231204` CLASSIC (18), `231205` SPECIALITY (11), `231206` LARGE (32), `231207` SPORT (16), `231208` EXOTIC (14), `231209` TAXI (4), `231210` COP (6) | `FUN_006F07D0`, `FUN_006F3BC0` (online lobby only) | **Authored display-only domain** (see below): Forza category mapping (`FamilyBodyID`, `CarTypeID`, `RegionID`, `EnginePlacementID`, `Cylinders`) + held-out-validated era/mass thresholds (`LARGE_UTILITY_MASS_KG = 2100`, `MUSCLE_MIN_YEAR = 1964`, `CLASSIC_MAX_YEAR = 1980`): nested LOO `38/48` (`79.2%`) vs `8/48` (`16.7%`) for template `266` |
| `Price` | 146 int | 29 round Willpower steps `500..1,000,000` (139 selectable), `1` (Tanner `62`), `0` (6 non-selectable) | `FUN_006C63D0`, `FUN_006C57D0` (`g_sortkey`), `FUN_007113A0`, `0x006C9A22` | **Authored progression domain** (see below): held-out LOO validated log-linear OLS on `(BaseCost, kW/t)` snapped to DSF's 29-step Willpower grid, with vanilla-139 specs fallback when `BaseCost <= 0` |
| `Tier` | 146 int | `1..5` (35, 26, 33, 26, 26; `1` on all 6 non-selectable) | `FUN_006C63D0` -> `VehicleInfo+0x9C` | **Authored progression domain** (see below): held-out LOO validated linear OLS on `(BaseCost, kW/t)` clamped `1..5`, with vanilla-139 specs fallback when `BaseCost <= 0` |
| `Speed`, `Strength`, `Drift` | 146 float | `0.07..1.00` (15ths on Drift and 125/146 Speed) | `FUN_006C63D0`, `FUN_006F3BC0`, `FUN_007113A0`, HUDs | **Authored display domain** (already in `AGENTS.md`): `handling_dsf.stat_bars` |
| `Manufacturer`, `Model`, `ManufacturerName`, `ModelName`, `Picture1` | 146 int/str | Per-car identity & GUI assets | `FUN_006C4F80`, `FUN_006C57D0`, `FUN_006C63D0`, `FUN_006DC*`, `FUN_006F*`, Lua | **Identity / GUI**: supplied by `hud.lua` / `packages_hud.lua` (`gui_assets.py`) + `register.lua` fallback |
| `Picture2`, `Picture3` | 146 str | `*_icon_large`, `*_icon_small` (not in `gui.sp`) | `FUN_006F07D0`, `FUN_006F3BC0`, `vehiclestatfunctions.lua` | **Online-only / unused offline**: optional override in `register.lua`; unused by offline garage/HUD |
| `Selectable` | 146 bool | `true` (140), `false` (6) | `FUN_006C4F80`, `FUN_006C57D0`, `FUN_006C63D0`, `0x007F6456` | **Managed by `register.lua`**: set `true` when garage-listed (`garageGroup`) |
| `UPlay` | 146 bool | `false` (145), `true` (1: `269` Charger SRT8 Cop) | `FUN_006C63D0`, `FUN_006F3BC0` | **Constant invariant**: forced `false` in `register.lua` |
| `UniqueKey` | 146 bool | `false` (137), `true` (9 collector cars) | `FUN_006C63D0` | **Constant invariant**: forced `false` in `register.lua` |
| `UnlockedInChapter`, `UnlockedInGarage`, `UnlockByActivity` | 1 / 89 / 50 | Story progression unlock triggers | `FUN_006C63D0`, `vehicledata.lua`, `vehiclestatfunctions.lua` | **Stripped by `register.lua`** (`UNLOCK_FIELDS`), except `UnlockedInChapter = 1` when `writeProfile = true` |

## Decodable spec verification (48 vanilla/Forza pairs)

Comparing Forza `gamedb.slt` (FH1 preferred, then FM4) against vanilla
`vehiclestats.lua` over the 48 pairs in `handling_dsf.PAIRS`:

| Field | Exact / median error | Notes |
| --- | --- | --- |
| `PowerMetric` (kW) | `0.34%` median rel err (IQR `0.00..7.46%`, `33/48` within 5%) | `SimPeakPower / 10`; fallback `ForzaCar.peak_power[0]` |
| `PowerImperial` (bhp) | `0.78%` median rel err (IQR `0.00..7.41%`, `33/48` within 5%) | `kw / 0.745699872` |
| `TorqueMetric` (Nm) | `0.16%` median rel err (IQR `0.00..7.11%`, `34/48` within 5%) | `SimPeakTorque * 100`; fallback `ForzaCar.peak_torque[0]` |
| `TorqueImperial` (lb-ft) | `0.00%` median rel err (IQR `0.00..6.91%`, `35/48` within 5%) | `nm * 0.737562149` |
| `WeightMetric` (kg) | `2.33%` median rel err (IQR `0.06..6.02%`, `32/48` within 5%) | `List_UpgradeCarBodyWeight.Mass`; fallback `CurbWeight * 100` |
| `WeightImperial` (lb) | `2.34%` median rel err (IQR `0.03..5.90%`, `33/48` within 5%) | `kg * 2.20462262` |
| `Drivetrain` | `44/48` exact (`91.7%`) | 4 diffs: 3× DSF `"4WD"` vs Forza `"AWD"` (`F-350`, `Sport Quattro`, `RS200`), 1× trim diff (DSF Diablo VT AWD vs Forza Diablo SV RWD) |
| `Cylinders` | `43/48` exact case-insensitive (`89.6%`) | 5 diffs are actual Forza trim/naming diffs: `AUD_Q7_09` (Forza V12 TDI vs DSF V8), `FOR_F350SUPERDUTY_08` (Forza V8 TD vs DSF V8), `FOR_TAURUSSHO_10` (`V6 BiTurbo` vs `V6 Turbo`), `CHE_VOLT_11` (`L4 Hybrid` vs `Electric`), `DOD_CHALLENGERSRT8_09` (`V8` vs trademark `"V8 Hemi"`). Playable-first DB lookup ensures FH1 `IsSelectable = 0` stubs do not shadow playable FM4 rows (`NIS_Leaf_11` -> `"Electric"`, `TOY_Prius_11` -> `"L4 Hybrid"`). Max length across all 721 cars: **15 chars** (`"2-Rotor BiTurbo"`), within `VehicleInfo+0x70`'s 15-char limit |

## Positive evidence: `Price`, `Tier`, and `OnlineGroup` are authored domains

Per `AGENTS.md` ("Authored domains"), `Price`, `Tier`, and `OnlineGroup`
qualify as authored display/progression domains with positive evidence:

1. **No game code computes them:** static RE of `Driver.exe 1.04` and all 2,096
   decompiled Lua scripts shows `Price`, `Tier`, and `OnlineGroup` are only
   read as static table entries (`FUN_006C63D0` for `Price`/`Tier`,
   `FUN_006F07D0`/`FUN_006F3BC0` for `OnlineGroup`).
2. **Hand-authored round steps and rating/category buckets:**
   - All 139 selectable priced vanilla cars (excluding Tanner's story car `[62]`
     at `Price = 1` and the 6 non-selectable cars at `Price = 0`) sit on **29
     round Willpower steps**:
     `500, 1000, 2000, 2500, 3000, 4000, 5000, 7500, 8000, 10000, 15000, 20000,
     30000, 35000, 40000, 50000, 70000, 75000, 80000, 90000, 100000, 115000,
     130000, 150000, 200000, 250000, 500000, 750000, 1000000`.
   - `Tier` divides the 140 selectable vanilla cars into 5 roughly equal hand
     quintiles (`29, 26, 33, 26, 26`), with clear manual outliers such as `[240]`
     RUF CTR3 (`Price = 500000`, `Speed = 1.0`, `Tier = 1`).
   - `OnlineGroup` is a display-only online browser category (9 hand-tagged
     buckets in `vehiclestats.lua`, unused offline).
3. **Pair study: raw Forza `BaseCost` diverges systematically from DSF
   Willpower:** over the 47 priced vanilla/Forza pairs, raw Forza `BaseCost`
   misses DSF's `Price` by a median factor of **2.25×** (`med |log10| = 0.352`,
   `mean |log10| = 0.466`), overpricing everyday/muscle cars by `5×–72×` (e.g.
   `FOR_TAURUSSHO_10`: `36,000 Cr` vs `500 WP`; `PON_SOLSTICEGXP_09`: `18,000 Cr`
   vs `1,000 WP`; `CAD_CTSV_09`: `58,000 Cr` vs `5,000 WP`), and is `0` on
   traffic cars (`FOR_F350SUPERDUTY_08` and 6 other FH1 traffic cars).

### `OnlineGroup` authored-domain classification (held-out LOO)

`classify_online_group` maps Forza's `FamilyBodyID`, `CarTypeID`, `RegionID`,
`EnginePlacementID`, and cylinder count together with three roster-wide
thresholds:

- `LARGE_UTILITY_MASS_KG = 2100.0`: Forza `FamilyBodyID = 1` is an
  uncategorized/traffic bucket mixing light passenger cars (`VW_Beetle_66` 798
  kg, `TOY_CorollaDX_95` 1,045 kg, `FOR_FocusZX4_05` 1,223 kg,
  `TOY_RAV4Sport_04` 1,385 kg, `TOY_Camry_07` 1,479 kg, `AUD_A4Avant_04`
  1,595 kg) with heavy commercial vans/trucks/buses
  (`CHE_Express2500Cargo_05` 2,666 kg, `FOR_F350SuperDuty_08` 2,976 kg,
  `KEN_T440_12` 5,000 kg, and `BUS_TOUR_12` 5,000 kg which also carries
  `CarTypeID = 3`), and `FamilyBodyID = 5` mixes station wagons (`<= 1,837 kg`)
  with `GMC_Vandura_83` (`2,532 kg`). Checking `FamilyBodyID == 6` (SUV/pickup/
  van) or `(FamilyBodyID in (1, 5) and mass_kg >= 2100.0)` before
  `CarTypeID in (2, 3)` sits inside the `1,837..2,532 kg` (`695 kg`) natural
  gap: heavy buses/trucks/vans land in `LARGE`, while light `FamilyBodyID = 1`
  traffic sedans/compacts fall through to `SALOON` (and `1963` `VW_Beetle_66`
  to `CLASSIC`).
- `MUSCLE_MIN_YEAR = 1964` / `CLASSIC_MAX_YEAR = 1980`: strictly nested
  leave-one-model-out grid selection across the 48 pairs over
  `{1961, 1962, 1964, 1966, 1968} × {1975, 1978, 1980, 1982, 1985}` chooses
  `(1964, 1980)` in **48/48 folds**, achieving held-out accuracy **`38/48`
  (`79.2%`)** vs `8/48` (`16.7%`) for template `266` (`SALOON`).

## Held-out LOO validation (`Price` and `Tier`, 48 pairs)

Two-feature OLS (`lam = 0`, zero tuned hyperparameters) on
`[1, ln(BaseCost), ln(kW/t)]` where `kW/t = power_kw / (mass_kg / 1000)`,
snapping `Price` in log-space to DSF's 29-step Willpower grid and clamping
`Tier` to `1..5`. When `BaseCost <= 0` or absent (7 of 721 FH1/FM4 cars), a
6-feature ridge (`lam = 1.0`) fallback fitted on the 139 selectable priced
vanilla cars using `[1, ln(kW), ln(kg), (Year - 2000) / 10, is_FWD, is_AWD]`
takes over.

Leave-one-model-out across the 48 pairs in `handling_dsf.PAIRS` (refitting both
models without the held-out pair's vanilla model in every fold):

### `Price` (held-out LOO)

| Model | n | Median `\|log10\|` (factor) | Mean `\|log10\|` | Spearman `rho` |
| --- | ---: | ---: | ---: | ---: |
| Template `266` Desanne (`Price = 0`, floor `500`) | 47 | `2.146` (`140.00×`) | `1.916` | `0.000` |
| Vanilla median (`Price = 10,000`) | 47 | `0.903` (`8.00×`) | `0.862` | `0.000` |
| Raw Forza `BaseCost` | 47 | `0.352` (`2.25×`) | `0.466` | `0.856` |
| Vanilla-139 specs-only fallback (snapped) | 48 | `0.404` (`2.54×`) | `0.483` | `0.712` |
| `ln(BaseCost)` alone (snapped) | 47 | `0.284` (`1.92×`) | `0.350` | `0.842` |
| `ln(BaseCost) + Speed_bar` OLS (snapped) | 47 | `0.240` (`1.74×`) | `0.334` | `0.848` |
| **`ln(BaseCost) + ln(kW/t)` OLS (snapped, 47 priced)** | **47** | **`0.176` (`1.50×`)** | **`0.302`** | **`0.859`** |
| **Shipped combined (47 OLS + 1 fallback = 48/48)** | **48** | **`0.176` (`1.50×`)** | **`0.307`** | **`0.854`** |

### `Tier` (`1..5`, held-out LOO)

| Model | n | MAE | Exact | Within 1 tier | Spearman `rho` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Template `266` Desanne (`Tier = 1`) | 48 | `2.917` | `4.2%` | `12.5%` | `0.000` |
| Vanilla median (`Tier = 3`) | 48 | `1.250` | `20.8%` | `54.2%` | `0.000` |
| Vanilla-139 specs-only fallback | 48 | `0.729` | `35.4%` | `91.7%` | `0.636` |
| `ln(BaseCost)` alone | 47 | `0.447` | `61.7%` | `93.6%` | `0.765` |
| `ln(BaseCost) + Speed_bar` OLS | 47 | `0.468` | `59.6%` | `93.6%` | `0.748` |
| **`ln(BaseCost) + ln(kW/t)` OLS (47 priced)** | **47** | **`0.383`** | **`68.1%`** | **`93.6%`** | **`0.759`** |
| **Shipped combined (47 OLS + 1 fallback = 48/48)** | **48** | **`0.396`** | **`66.7%`** | **`93.8%`** | **`0.770`** |

### Shipped coefficients

Fitted on all 47 priced pairs (`BaseCost > 0`):

```text
ln(Price) = -7.132589 + 0.839236 * ln(BaseCost) + 1.514393 * ln(kW/t)
Tier      = -7.486633 + 0.370498 * ln(BaseCost) + 1.351253 * ln(kW/t)
```

Fallback (`BaseCost <= 0`, ridge `lam = 1.0` on 139 selectable priced vanilla
cars through `_specs_vector`, `x = [1, ln(kW), ln(max(200, kg)), (Year - 2000) / 10, is_FWD, is_AWD]`;
note `[148]` Cadillac DTS has a vanilla Lua typo `WeightMetric = "181"`, clamped
to `200 kg` by `_specs_vector` identically during fitting and inference):

```text
ln(Price) = 4.818346 + 1.962429*ln(kW) - 0.795356*ln(kg) - 0.123287*yr - 0.869609*FWD + 0.407404*AWD
Tier      = -0.817279 + 1.605600*ln(kW) - 0.664962*ln(kg) - 0.272030*yr - 0.005082*FWD + 0.263516*AWD
```

## 721-car FH1 + FM4 roster survey

Running `vehiclestats_meta.derive` across all **721 cached FH1 (170) + FM4
(551) cars** using each car's cached source game (`0` missing DB rows, `0`
missing power/torque/weight/year, `0` buffer overflows; playable-first DB lookup
prevents FH1 `IsSelectable = 0` stubs from shadowing FM4-playable cars like
`NIS_Leaf_11` -> `"Electric"` and `TOY_Prius_11` -> `"L4 Hybrid"`):

- **Overall Tier distribution:** `T1: 18`, `T2: 126`, `T3: 213`, `T4: 138`,
  `T5: 226` (FM4 includes 149 race/track cars and 96 exotics).
- **Overall Price distribution:** min `500`, p10 `2,000`, median `20,000`,
  p90 `1,000,000`, max `1,000,000`.
- **Overall `OnlineGroup` distribution:** `SPORT` 168, `SALOON` 162,
  `SPECIALITY` 148, `EXOTIC` 83, `MUSCLE` 68, `CLASSIC` 64, `LARGE` 28.
- **Overall `Cylinders`:** 41 distinct strings, max length `15`
  (`"2-Rotor BiTurbo"`), within `VehicleInfo+0x70`'s 15-char limit.

| Archetype | Cars | Tiers | Price (min / median / max) | Representative examples |
| --- | ---: | --- | --- | --- |
| Economy / compact | 58 | `T1:6 T2:35 T3:16 T4:1` | `500 / 2,500 / 20,000` | `suz_liana_02` T1 `500`, `ren_twingo_09` T2 `2,500`, `fia_showcase500abarthss_10` T4 `20,000` |
| Sedan / saloon | 59 | `T2:11 T3:34 T4:14` | `2,000 / 8,000 / 50,000` | `alf_155_92` T2 `2,000`, `dod_chargersrt8_06` T3 `8,000`, `aud_rs6_09` T4 `50,000` |
| Truck / SUV / van / bus | 41 | `T1:3 T2:12 T3:15 T4:10 T5:1` | `500 / 8,000 / 200,000` | `gmc_vandura_83` T1 `500`, `vol_xc70_12` T3 `8,000`, `ben_pmcontinental_11` T5 `200,000` |
| Classic (`<= 1980`) | 102 | `T1:6 T2:15 T3:44 T4:23 T5:14` | `500 / 15,000 / 1,000,000` | `amc_pacer_77` T1 `500`, `lan_stratos_74` T3 `15,000`, `she_cobradaytona_65` T5 `1,000,000` |
| Sports / muscle / coupe | 216 | `T1:4 T2:50 T3:97 T4:60 T5:5` | `500 / 8,000 / 130,000` | `alf_spider_86` T1 `500`, `cit_ds3racing_11` T3 `8,000`, `ult_gtr_12` T5 `130,000` |
| Supercar / exotic | 96 | `T4:26 T5:70` | `40,000 / 150,000 / 1,000,000` | `bmw_m1_81` T4 `40,000`, `ruf_yellowbird_87` T5 `150,000`, `tvr_cerbera_98` T5 `1,000,000` |
| Race / track | 149 | `T2:2 T3:7 T4:4 T5:136` | `1,000 / 750,000 / 1,000,000` | `maz_familiamazdaspeed_01` T2 `1,000`, `aud_5_a4_11` T5 `750,000`, `toy_3_gt1_99` T5 `1,000,000` |

All 7 zero-`BaseCost` FH1 traffic cars cleanly use the specs-only fallback:
`for_focuszx4_05` T2 `2,000`, `toy_camry_07` T2 `2,000`, `aud_a4avant_04` T2
`7,500`, `for_explorer_10` T2 `7,500`, `toy_rav4sport_04` T2 `7,500`,
`bus_tour_12` T3 `15,000`, `for_f350superduty_08` T3 `15,000`.

## `register.lua` override contract

`tools/game/lua/dsfcars/register.lua` (`portedCar` and `buildStats`) reads the
optional per-car camelCase metadata keys from `ported.lua` / `packages.lua` and
maps them onto `vehicleStats[id]`'s PascalCase fields:

| `ported.lua` / `packages.lua` key | `vehicleStats[id]` field | Type |
| --- | --- | --- |
| `year` | `Year` | string |
| `cylinders` | `Cylinders` | string (<= 15 chars) |
| `drivetrain` | `Drivetrain` | string (`FWD`/`RWD`/`AWD`/`4WD`) |
| `powerImperial` / `powerMetric` | `PowerImperial` / `PowerMetric` | string |
| `torqueImperial` / `torqueMetric` | `TorqueImperial` / `TorqueMetric` | string |
| `weightImperial` / `weightMetric` | `WeightImperial` / `WeightMetric` | string |
| `onlineGroup` | `OnlineGroup` | string (`"231202".."231208"`) |
| `tier` | `Tier` | int (`1..5`) |
| `price` | `Price` | int (`500..1000000`) |
| `speed` / `strength` / `drift` | `Speed` / `Strength` / `Drift` | float (`0.05..1.00`) |
| `picture1` / `picture2` / `picture3` | `Picture1` / `Picture2` / `Picture3` | string (optional; `hud.lua` still wins) |

All new fields are optional: older `ported.lua` / `packages.lua` files that
omit them keep 100% identical behavior, and `hud.lua` / `packages_hud.lua`
continues to override visual identity fields (`Picture1`, `Manufacturer`,
`Model`, `ManufacturerName`, `ModelName`, `ManufacturerGlyph`, `ModelGlyph`,
`GarageEmblem`). When `car.host` is omitted (`source == nil`) on a fully
host-free entry, `buildStats` constructs a complete `vehicleStats[id]` table
from neutral defaults without requiring any donor `vehicleStats[host]` row.
