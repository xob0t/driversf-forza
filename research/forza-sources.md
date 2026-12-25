# Forza sources: what is on the user's discs

The three images the tools use are XGD3 discs (partition at 0x2080000).
`default.xex` gives the title and disc number:

| Image | Title | Disc |
|---|---|---|
| `Forza.Horizon.XBOX360.iso` | FH1, 4D5309C9 | 1 of 1 |
| `Forza 4 [NTSCU][DVD1].iso` | FM4, 4D530910 | 1 of 2 |
| `Forza 4 [NTSCU][DVD2].iso` | FM4, 4D530910 | 2 of 2 |

The names are this PC's; the tools never go by them. `forza_roster.identify`
reads each image's `default.xex` (cached by path, size and time), and every
step asks `forza_roster.game_discs` / `discs_of` for "the FH1 disc" or "FM4
disc 1" out of the build's images (`assets/*.iso` or `--iso`). A file that is
no Forza disc is skipped with a note, and a game without its disc just has no
cars (issue #113).

Two more sources sit in `assets/` on this PC (#162):

- `Forza Horizon 2 (USA).iso`, the Xbox 360 version (title 4D530AA4, one
  disc). `forza_roster` doesn't know the title and skips it as another game.
  Its 215 main and cockpit carbins parse with the FH1 parser (#162's survey
  of 2026-10-28, not rechecked here).
- `Forza Motorsport 4 Full DLC Collection/`: 16 LIVE packages, one folder
  per pack. `forza_roster` reads them as a source when asked to (below,
  "FM4 DLC packs"). 176 cars, 148 of them on no disc (`tools/batches/fm4-dlc.txt`).

Together they add 177 cars the roster doesn't have (29 only on FH2).

## FM4 DLC packs

Surveyed 2026-11-01 on the user's 16 packages (`out/scratch` scripts of the
#162 PR, not kept).

**Identification (confirmed-static).** Every package is an STFS `LIVE` file:
title ID 0x4D530910 at header 0x360, content type 0x00000002 (marketplace
content) at 0x344, header size 0xAD0E, the read-only ("female") layout. The
file names are hashes without an extension (`E3470A83...4D`) and the folders
are the collection's own. So `forza_roster.identify_package` goes by the
header only: magic, title and content type. `dlc_packages` finds them under
`assets/` in any folder and under any name (disc images are left to
`identify`). The display name in the header (0x411) names the pack: 15 car
packs, plus the Limited Collector's Edition's second package, "Launch Track
Pack" (tracks only, no `Data_Car`).

**Layout.** It is the same as the disc 2 packs:

- `Media/DLCZips/<N>_pri_65.zip` holds the cars as `media/cars/<NAME>/`
  folders, `media/wheels/<NAME>/` and, new against disc 2:
  - `media/db/patch/<N>_merge.slt`: SQLite, the pack's rows for gamedb.slt.
    `Data_Car` holds one row per car of the pack (the Porsche pack: 30 rows
    for 30 cars). Next to it are `Data_CarBody`, `Combo_Colors`, `Data_Engine`,
    `CarPartPositions`, the upgrade tables and so on, and `List_CarMake` /
    `List_FamilyModel` rows for the pack's makers (Porsche's row 39 is in
    the Porsche pack).
  - The Porsche pack also has a `100001_execute.sql` (UPDATEs to career
    events only).
  - `media/audio/cars/Engines/EngineTuning/<car>_ET.xml` and
    `HarmonicTuning/*_HT.xml` as loose files.
- The engine banks sit outside the zip, as loose files in the package:
  `Media/DLCZips/<N>_pri_65/Media/audio/cars/Engines/Soundbanks/LOD1/*.fsb`.
- `Media/DLCZips/StringTables_pri_<M>.zip` holds one folder per language
  (`EN/`, `DE/`, ...), each with `Data_Car.str`, `List_CarMake.str` and
  `List_FamilyModel.str`, among others. These are whole tables, not only the
  pack's strings: the Porsche pack's EN `Data_Car.str` has 1275 strings and
  its `List_CarMake.str` 173, against 159 in disc 1's.

**What the cars carry (confirmed-static, all 176).** Every car has its main
carbin, `<car>_lod0.carbin` and `<car>_cockpit.carbin`. Every car's `_ET.xml`
is in its own pack and in none of disc 1's `enginetuning.zip`. 3 more
folders are Autovista `_SLOD` models.

**Names and years.** `forza_roster.pack_info` reads them from the pack:
`Data_Car` of its merge database (Year, DisplayName, ModelShort, MakeID,
FamilyModelID), and the text from its EN tables. A maker or family row the
pack doesn't carry is taken from FM4's disc gamedb, and its text from the
disc's tables (`forza_strings.names_from`, pack first).

**Overlaps.** None of the 176 cars is on an FM4 disc. 28 are on the FH1 disc
(Veyron SS, Agera, Huayra, Venom GT, ZL1, ...). See "Cars in several
sources" below.

**In the build.** The roster has the packs' cars whenever packs are found
(`port_batch.load_roster` passes `fm4_dlc.packages()`; `DSFF_FM4_DLC=0`, or
`--no-fm4-dlc` on port_batch, `dsff install` and `-NoFm4Dlc` on install.ps1,
leaves them out). The 148 cars no disc has are `tools/batches/fm4-dlc.txt`,
pack by pack; `dsff install` and install.ps1 add the ones of the packs found
after their list (`port_batch --fm4-dlc-cars`), so they take IDs after the
disc cars'. Their garage and HUD names are the packs' (`fm4_dlc.car_names`,
through `pack_info`). A maker the discs' UI has no logo for takes it from the
packs' `media/UI/Textures/UI4/Logos/Manufacturer_Logos*/` (`fm4_dlc.PackUI`,
`gui_assets.ForzaUI.logo`), under the maker's name or its pack `List_CarMake`
row's `IconPathBase`: Austin-Healey `L_MAN_AUS_Logo`, Smart `L_MAN_SMA_Logo`,
MG `L_MAN_MG_Logo`, Triumph `L_MAN_TRI_Logo` (#498). Engine sound comes from
the car's own pack, then the discs (`port_car` passes the car's package to
`engine_sound.forza_engine`; `research/engine-sound.md`, "FM4 DLC cars").

### The DLC gamedb

Surveyed 2026-11-04 on the user's 16 packs (`dsff fm4_dlc`; the survey
scripts are not kept).

**How FM4 merges a patch (confirmed-static).** FM4's default.xex
(`tools/re/xex.py image`) has the merge's SQL next to each other:
`ATTACH '%s' AS filedb` (0x820D2170), `SELECT tbl_name,sql FROM
filedb.sqlite_master WHERE type='table';` (0x820D2850), `INSERT INTO [%s%s]
SELECT * FROM filedb.[%s]` (0x820D281C) and `DETACH DATABASE filedb`
(0x820D20A8). No `OR REPLACE`/`OR IGNORE`, and none of the disc's
`CREATE TABLE`s has an `ON CONFLICT` clause: rows are appended. The
`<N>_execute.sql` file (Porsche's `100001_execute.sql`) is a separate step;
it only UPDATEs `Events` (88) and `CareerEventTypes` (5).

**The patches.** 16 files, one per pack, `21000` (Launch Track Pack),
`23000` (LCE), `23552000` (November), `26000` to `39000`: 26,747 rows in 83
tables, every one a table of the disc gamedb with the same columns. The
patches' tables declare no keys; most of the disc's have an `INTEGER PRIMARY
KEY` (`Data_Car.Id`, `Data_CarBody.Id`, `Combo_Colors.ID`, ...).

**Keys that meet (by each table's primary key, else the shortest column
prefix unique on the disc).** None in `Data_Car`, `Data_CarBody`,
`Combo_Colors`, `Data_Engine`, `CarPartPositions`, `CameraOverrides` or the
other tables the converter reads, except `List_FamilyModel` (21 rows of 9
patches, each the same as the disc's row) and, pack against pack,
`List_CarMake` (3) and `List_FamilyModel` (11), again the same rows. With
other values: only `List_UpgradeCarBodyTireWidthRear` Ids 1353001-1353006 of
the LCE patch, the rear tyre-width upgrades of the DLC SHE_GT500428CJ_69 (car
body 1353000; the disc carries them with the front widths, 215-265, the
patch with 255-305). The converter doesn't read that table. The other meeting
rows (career, track, livery and upgrade rows besides those above) are each the
same as the row they meet.

**What `fm4_dlc.merge` does.** The disc gamedb, then each patch in N order,
appended by column name (`INSERT OR IGNORE`): where a disc table's primary
key already holds the Id, the first row stays. With the plain `INSERT` FM4
runs, such a row is a constraint error; whether FM4 then drops the row, the
patch's whole table or something else isn't decoded. On these 16 packs it
changes no value the converter reads (above). The result:
`out/cache/fm4/dlc-<key>/gamedb.slt`, 26,278 rows added (469 not, their key
being held), 679 `Data_Car` rows (503 + 176), every disc row unchanged, and
every patch row in it as itself or as the same row already there but those 6. The key hashes the disc gamedb's size
and each pack's name and size; the disc's own files stay as they are.

**Who reads which.** A disc car is built from the disc gamedb, a DLC car
from the merged one (`fm4_dlc.for_source`, in `port_car.prepare_car`).
Lookups by media name (port_batch's plan, `host_select`, `handling_dsf`,
`wheel_clearance`, `render_compare`, `driver_survey`, `cockpit_survey`, the
gamedb next to a car folder in `car_dims`, `paint` and `damage`) take the
merged one when it is written for the packs found, which gives a disc car
the same rows.

## Where the cars are

FH1 keeps 179 zips in `media/cars`. 175 are cars. The other four are
`Shared`, `Driver`, `AppearancePresets` and the `nul_car_00` placeholder.

FM4 disc 1 keeps 319 zips in `Media/cars`: 312 cars, 4 Autovista models
(`FOR_GT_05_SLOD`, `MER_SLSAMG_11_SLOD`, `LEX_LFA_10_slod`,
`fer_f142_10_slod`), plus `Shared`, `Driver` and `nul_car_00`. The folder
`Media/cars/HOL_11_CommodoreVE_11/` holds only a `carAttribs.xml`, which
overrides a car that ships on disc 2.

FM4 disc 2 has no loose cars. Its cars sit in four PIRS packages under
`content/0000000000000000/4d530910/00000002/`:

| Package | Display name | Blocks | Cars | Inner zip | Loose audio |
|---|---|---:|---:|---:|---:|
| `...01` | 1950-2000 Model Year Car Pack | 177,214 | 63 | 719 MB | 25 files, 6 MB |
| `...02` | 2001-2005 Model Year Car Pack | 204,051 | 69 | 830 MB | 21 files, 5 MB |
| `...03` | 2006-Current Model Year Car Pack | 140,705 | 56 | 574 MB | 8 files, 2 MB |
| `...04` | Autovista Car Pack | 207,293 | 21 Autovista | 397 MB | 434 files, 451 MB |

Every package has the same layout:

```
Media/N.puboffer, Media/LicenseMasks
Media/DLCZips/000N_pri_65.zip          one big zip, cars + wheels
Media/DLCZips/StringTables_pri_15N.zip
Media/DLCZips/zipmount.xml             mounts the string tables zip
Media/DLCZips/000N_pri_65/Media/audio/...   loose .fsb/.fev engine and Autovista audio
```

Inside `000N_pri_65.zip` each car is a folder, `media/cars/<NAME>/...`, not
a nested zip. Its files use method 21 (XMemCompress LZX) like the disc car
zips, so `ForzaZip` reads them. Each car also has a matching
`media/wheels/<NAME>/` folder. There are no tracks in the packages.

The Autovista pack holds `_SLOD` cars only. Each one has
`<car>_s_lod0.carbin` (the F50's is 13 MB and 414k triangles, with the
engine bay modelled), `<car>_cockpit_s.carbin`, `.gr2` skeleton and
animation files, `camanim_*.xml` and the narration audio. None of them has
an LOD1-4 main carbin.

## Cars in several sources

Since #162, a car in a DLC pack and on a disc is built from the version that holds
more of the 10 files the conversion reads (`port_car.WANTED`: the main and
cockpit carbins, `nodamage.xds` and `lights.xds` with their `_lod0`,
`interior_lod0.xds`, MAXData.xml, CarAttribs.xml, ShaderSettings.xml). On a tie the game order decides
(`GAME_PREFERENCE`, FH1 first), and a disc comes before a pack
(`forza_roster.choose_source`, used by `port_car.pick_source`).

**The 28 cars in FH1 and the FM4 DLC (confirmed-static, 2026-11-01).** For each
car, both versions were opened and compared:

- **Inputs.** Both versions hold all 10 files the conversion reads, on 28 of
  28 cars, so the rule gives a tie and FH1 everywhere. The default roster
  doesn't change.
- **Same model.** The two versions are the same model, packed to each game's
  convention:
  - The main carbins have the same sections and LOD 1-5 index counts within
    a few percent. Larger differences: Veyron SS LOD 1, 58,259 (FH1) against
    45,985 (DLC); SVT Raptor 96,792 / 88,139; Camaro ZL1 53,080 / 57,479.
  - FH1 keeps the `headlightL`/`headlightR` sections in the cockpit carbin and
    FM4 in `<car>_lod0.carbin`. The section names were listed on 5 cars (M5 12,
    Agera, FR-S, Veyron SS, 205 T16). FH1's cockpit carbin has more vertices on
    28 of 28.
- **Other files.**
  - FH1 adds `interior_emissive_lod0.xds` on 27 cars, which the conversion
    doesn't read.
  - Engine sound: FH1's `_ET.xml` is in its disc's `EngineTuning.zip`.
    The DLC's is only in the pack, which the engine-sound lookup doesn't read
    yet.

The data picks neither version on these cars, so they keep the version they
are built from today.

**Disc overlaps keep the game order among player-selectable cars.** Among the 97
playable cars on both FH1 and the FM4 discs, 9 FM4 versions lack `ShaderSettings.xml`
(and none lacks `physics/maxdata.xml`), so `pick_source` uses the file-count vote only
where a DLC version is one of the candidates, and playable disc overlaps keep FH1-first.

### FH1 AI-traffic stubs

Surveyed 2026-12-24 across all 175 FH1 cars, 500 FM4 disc cars, and 176 FM4 DLC cars
(130 overlaps total: 102 FH1/FM4 disc, 28 FH1/FM4 DLC; #1017).

**Engine rule (confirmed-static).** Both games' `Media/db/gamedb.slt` `Data_Car` tables
contain a row for every `kind="car"` archive (175/175 FH1, 676/676 FM4). Disassembly/string
inspection of the unpacked `default.xex` images shows how each engine defines a
player-selectable car:

- **FH1 `default.xex` (`0x8202796d`, `0x82043ee8`, `0x82046eae`, `0x8205aaf5`):**
  SQL queries for the garage, autoshow, and maker counts filter `Data_Car` with
  `IsDrivable=1 AND IsSelectable=1` (`Drivable_Data_Car` view at `0x82004f77`:
  `IsDrivable = 1 OR IsDrivableCar(Id)`).
- **FM4 `default.xex` (`0x82066787`):** `Data_Car` has `IsDrivable` only (no
  `IsSelectable` column); `Drivable_Data_Car` filters `IsDrivable = 1`.

**Roster check (all 851 car archives).**

- **FH1 (175 cars + `NUL_Car_00`):** `IsDrivable=1` on all 176 `Data_Car` rows;
  `IsSelectable=0` on 23 rows: `NUL_Car_00` (placeholder), 4 FH1-only event/showcase
  variants (`AUS_ShowCaseMiniCooperS_65`, `FIA_ShowCase500AbarthSS_10`,
  `PEU_ShowCase205T16_84`, `VW_IECorrado_95`; full cockpits, no FM4 overlap), and all
  **18** FH1 AI-traffic stub cars (3 without `_cockpit.carbin`: `FOR_Explorer_10`,
  `FOR_F350SuperDuty_08`, `FOR_FocusZX4_05`; 15 with 6.8–17.5 KB placeholder
  `_cockpit.carbin`s of 24–136 triangles where `cockpit.fit.is_stub` is true, and
  11.7k–16.5k LOD-1 exteriors). Every one of the 153 `IsSelectable=1` FH1 cars is a full
  player model (`_cockpit.carbin` >= 1.68 MB, `is_stub == False`).
- **FM4 (500 disc + 176 DLC):** `IsDrivable=1` on all 676 `kind="car"` archives (the
  only two `IsDrivable=0` rows are Autovista-only `BEN_8Litre_31` and `BUN_Warthog_10`).
  Every FM4 car has a full cockpit (`_cockpit.carbin` >= 1.19 MB, `MAZ_Furai_08`,
  `is_stub == False`).

**Effect on source selection.** `forza_roster.roster` populates `Source.playable` from
each game's `Data_Car` (`IsDrivable` and, when present, `IsSelectable`). Both
`port_car.pick_source` and `forza_roster.choose_source` prefer `Source.playable == True`
before file count or `GAME_PREFERENCE` (explicit `@fh1`/`@fm4` overrides and
single-source FH1 traffic cars still keep their FH1 source). Across all 130 overlaps,
exactly **5 cars** change from FH1 AI-traffic stubs to full FM4 player models (all 125
other overlaps stay on FH1):

| Car | FH1 traffic stub (`IsSelectable=0`) | FM4 player car (`IsDrivable=1`) |
|---|---|---|
| `CHR_PTCruiser_04` | main 894 KB (13,935 LOD1 tris), cockpit 7.9 KB (30 tris, stub) | FM4 disc 2: main 3.31 MB (47,041 tris), cockpit 2.42 MB (76,173 tris) |
| `FOR_TaurusSHO_10` | main 1.05 MB (16,490 LOD1 tris), cockpit 17.5 KB (136 tris, stub) | FM4 disc 1: main 2.55 MB (38,461 tris), cockpit 2.23 MB (68,555 tris) |
| `NIS_Leaf_11` | main 1.41 MB (12,570 LOD1 tris), cockpit 17.5 KB (136 tris, stub), no `MAXData.xml` | FM4 disc 1: main 2.21 MB (33,859 tris), cockpit 1.95 MB (65,800 tris) |
| `TOY_Prius_11` | main 1.36 MB (12,676 LOD1 tris), cockpit 6.8 KB (24 tris, stub) | FM4 disc 1: main 3.83 MB (57,404 tris), cockpit 1.95 MB (59,384 tris) |
| `VW_Beetle_04` | main 1.02 MB (12,053 LOD1 tris), cockpit 6.9 KB (26 tris, stub) | FM4 disc 2: main 3.60 MB (55,660 tris), cockpit 2.35 MB (72,391 tris) |

Note that `FOR_TaurusSHO_10` and `TOY_Prius_11` lack `ShaderSettings.xml` on FM4 disc 1
while FH1 ships one; ranking `playable` ahead of missing optional inputs ensures neither
stays on its FH1 stub.

## Stock wheel archives

Surveyed 2026-12-25 across all 851 car sources (175 FH1, 500 FM4 disc 1 + disc 2 packs,
176 FM4 DLC = 721 unique built cars; #1033).

**Engine rule (confirmed-static).** Neither game looks up a car's stock wheel archive by
`Data_Car.MediaName`. Both engines resolve `Data_Car.StockWheelID -> List_Wheels.MediaName`
and open `game:\media\wheels\<WheelMediaName>\` (`wheel.xds`, `<WheelMediaName>.carbin`,
`wheel2.xds`, `ShaderSettings.xml`):

- **FH1 `default.xex`:**
  - `0x82009a10` (xref `0x824c4f84`): `SELECT List_Wheels.MediaName AS WheelMediaName FROM Data_Car JOIN List_Wheels ON List_Wheels.Id = ` + `StockWheelID` (`0x82009a00`) + ` WHERE Data_Car.Id = ` (`0x820099e8`).
  - `0x8200b110` (xref `0x824d21b4`): `SELECT * FROM List_Wheels JOIN Data_Car ON List_Wheels.Id = Data_Car.StockWheelID WHERE Data_Car.Id = `.
  - `0x8200b61c` / `0x8200b668` (xref `0x824d1524`): `SELECT *,List_UpgradeBrakes.Level AS BrakeLevel, List_Wheels.MediaName AS WheelMediaName ... JOIN List_Wheels ON List_Wheels.Id = StockWheelID `.
  - `0x82005b14`: `game:\media\wheels\`, `0x8205eb30`: `%swheel.xds`.
- **FM4 `default.xex`:**
  - `0x8200afb0` (xref `0x823c5384`): `SELECT List_Wheels.MediaName AS WheelMediaName FROM Data_Car JOIN List_Wheels ON List_Wheels.Id = ` + `StockWheelID` (`0x8200afa0`) + ` WHERE Data_Car.Id = ` (`0x8200af88`).
  - `0x8200c598` (xref `0x823d4d8c`): `SELECT * FROM List_Wheels JOIN Data_Car ON List_Wheels.Id = Data_Car.StockWheelID WHERE Data_Car.Id = `.
  - `0x8200caa4` / `0x8200caf0` (xref `0x823d407c`): `SELECT *,List_UpgradeBrakes.Level AS BrakeLevel, List_Wheels.MediaName AS WheelMediaName ... JOIN List_Wheels ON List_Wheels.Id = StockWheelID `.
  - `0x82049f0c`: `game:\media\wheels\`, `0x82047d14`: `%swheel.xds`.

**Roster survey (all 851 car sources / 721 unique built cars).**

- **Before (`Media/wheels/<CarMediaName>` only):** 52 built cars (49 FM4 race/livery
  variants: 29 on disc 1, 20 in disc 2 packs; plus 3 FH1 Showcase variants:
  `AUS_ShowCaseMiniCooperS_65`, `FIA_ShowCase500AbarthSS_10`, `PEU_ShowCase205T16_84`)
  had no archive under their own media name and cached empty `wheel_source.json`
  (`"files": []`), falling back to generic `GLOBAL_Wheel_Blur_LOD1`.
- **After (`Data_Car.StockWheelID -> List_Wheels.MediaName`):** **851/851** car sources
  (and **52/52** previously empty cars) resolve inside their **own** disc or STFS car
  pack (0 missing, 0 cross-disc lookups), and every resolved archive holds `wheel.xds`,
  `<WheelMediaName>.carbin`, and `wheel2.xds` (plus `ShaderSettings.xml` on 11 of the
  52: all 9 V8 Supercars and both `CHE_89/99_FLM09_10`).
- **Notable cases confirmed on disc/pack:**
  - Every FM4 disc 2 pack is self-contained for its cars' stock wheels (12 shared wheel
    archives such as `HOL_88_CommodoreVE_11`, `FER_62_F430GT_06`, `AUD_A4Touring_08`,
    and `AUD_8_R10_06` are duplicated byte-for-byte between FM4 disc 1 and the disc 2
    packs that reference them).
  - `BMW_6_M3GTR_01` -> `BMW_2_M3GTR_05` (both in FM4 disc 2 / `0002_pri_65.zip`).
  - `MCL_41_McLarenF1GTR_98` -> `MCL_43_McLarenF1GTR_97` (in FM4 disc 2 /
    `0001_pri_65.zip`), while `MCL_43_McLarenF1GTR_97` (FM4 disc 1) has `StockWheelID =
    241` -> `CHE_4_CorvetteC6R_06` (on FM4 disc 1). No chaining is needed.
  - `TOY_25_SC430_08` -> `TOY_36_SC430_08` and `DOD_11_ViperCC_08` ->
    `POR_3_911GT3Cup_05`: both targets live inside FM4 disc 2 / `0003_pri_65.zip` (the
    same pack as both cars), each with valid 256x256 `wheel.xds`, `wheel2.xds`, and
    `<WheelMediaName>.carbin`.
  - `LOT_ElanSprint_72` (FH1): `List_Wheels.MediaName` is `LOT_ElanElanSprint_72`, and
    both `media/wheels/LOT_ElanSprint_72.zip` and `media/wheels/LOT_ElanElanSprint_72.zip`
    exist on the FH1 disc with byte-identical `wheel.xds`, `wheel_LOD0.xds`,
    `wheel0..3.xds`, and `.carbin`.
  - On 16 cars whose `List_Wheels.MediaName` differs from `Data_Car.MediaName` only in
    letter case (e.g. `CHE_Volt_11` vs `CHE_VOLT_11`), `port_car.extract_wheel` keeps
    `media` so existing `wheel_source.json` stamps remain valid without re-extraction.

## Roster

`src/dsfforza/build/forza_roster.py` reads only zip central directories, so a full run
over all three images takes under a second. The result is in
`research/forza-roster.tsv`. It has 598 rows: 573 unique cars and 25
Autovista models.

| | Cars |
|---|---:|
| FM4 only | 398 |
| FH1 only | 73 |
| In both, by media name | 102 (76 on FM4 disc 1, 26 in the disc 2 packs) |
| FM4 total (disc 1 + packs) | 500 |
| FH1 total | 175 |

FM4 disc 1 and the disc 2 packs share no car names. As stored, the car data
is 3.1 GB on FM4 disc 1, 2.0 GB in the disc 2 packs and 1.5 GB on FH1.
Both games' `Media/db/gamedb.slt` are plain SQLite. `Data_Car` maps
`MediaName` to the model year and IDs. Make and model names are string IDs
(`_&3444160236`) that resolve through `Media/StringTables/<lang>.zip`
(`LSB2` files, decoded by `src/dsfforza/formats/forza_strings.py`); the roster still lists
the year only.

## STFS (src/dsfforza/formats/stfs.py)

The three discs hold 47 STFS files, all PIRS. Besides the car packs they
are system updates, `Database.xmplr`, `HeadPosition.xmplr`, `nxeart`,
`AvatarAwards`, `NuiIdentity.bin.be` and the NUI speech packs. Every one
uses the read-only ("female") layout. The car packs have header size 0xAD0E
and data from 0xB000. The tool checks the hash tree: the top table against
the volume descriptor hash, and each lower table against its parent entry.
All 47 pass. The car packs have 834 to 1229 tables over three levels. Pack 3
also passes a full SHA-1 check of all 140,705 data blocks, and ten of the
small packages pass full data checks too.
Pack 4's file table spans 8 blocks, which exercises the block-chain
walking.

The read-write ("male") layout, with paired tables picked by status bit
0x40 or flag bit 1, is implemented but untested. None of the discs has such
a package.

## Carbin: FM4 vs FH1 (src/dsfforza/formats/carbin.py)

The parser follows carbin-garage's docs (`FM4_CARBIN_CONDENSED.md`,
`CARBIN_TRANSCODE.md`). These points were confirmed on the files:

- TypeId 2 is FM4 main/lod0/cockpit and 5 is FH1's. Caliper and rotor
  carbins are TypeId 1 in both games, so the parser tells the games apart
  by section version (2 = FM4, 3 = FH1). TypeId 0 (`stripped_*`) files are
  headers only.
- FM4 vertices are 32 bytes: the same first 24 bytes as FH1 (position,
  uv0, uv1, quaternion), then 8 opaque bytes. FH1 keeps 4. `Vertex.extra`
  holds them.
- FM4 has no bone-weight words before either pool. Its subsections have a
  single u32 3 before the index count. Its tail is 9 bytes, a*b, 4, c*d.
  Sections run back to back and the file ends with a 24-byte footer.
- The section list starts at a variable offset: 0x1020 in the FM4 370Z
  main carbin, 0x12A8 in the Golf R, 0x36C or 0x370 in calipers. The parser
  tries each candidate offset.
- lod0 and cockpit index strips restart at 0x00FFFFFF, the 24-bit index
  limit, as well as 0xFFFF and 0xFFFFFFFF. Before this fix, every lod0
  export failed with an out-of-range index.
- FH1 lod0 tails have a lod0_count*4 stream after the c*d table. The old
  probe stopped at a false "section" match before it and parsed 4 of the 33
  sections. The probe now walks the header to a sane name and version, and
  all 33 parse.

Validation. 73 carbins were checked: the FH1 370Z set, every carbin of five
FM4 disc 1 cars (NIS_370Z_10, FER_F40_87, LAM_Countach_88, VW_GolfR_10,
MCL_F1_93), and the main, lod0 and cockpit carbins of four disc 2 cars
(NIS_SkylineGTR_93, LAM_Murcielago_05, AUD_TT_07, FER_F50_95_SLOD). All 73
parse to their declared section count and end at the footer. FH1 370Z main
still gives 46 sections. The FM4 and FH1 370Z LOD1 exports both have
41,118 triangles, and their preview PNGs are byte-identical. Renders of all
the cars above look right (`out/fm4/render/*.png`).

## Wheel placement data (src/dsfforza/convert/forza2dsf/ car_dims)

FM4 cars carry the same `physics/maxdata.xml` as FH1 (lower-case path; the
370Z's values are identical in both games): `<Misc Wheelbase
FrontTrackOuter ...>` and `<BottomCenterWheelbasePos z>`. A scan of every
car zip and pack folder found it in every FM4 car (disc 1 and the 188 disc 2
pack cars) and every FH1 car except `NIS_Leaf_11`. Both
games' `gamedb.slt` also have `Data_CarBody` (`ModelWheelbase`,
`ModelFrontTrackOuter`, `BottomCenterWheelbasePosZ`, pristine bounding box),
keyed by `Data_Car.Id * 1000`: 503 rows in FM4's, 176 in FH1's. Both have
the 370Z (row 1103000, wheelbase 2.5516) and the Leaf (2.690).
Since #406 `car_dims` takes the wheelbase and its midpoint from the gamedb's
`Data_CarBody` (the body's arches centre there on the 35 cars where the two
differ; research/wheels.md, "Body height and wheelbase"), track and ride height
from `maxdata.xml` (the gamedb's tracks are off some bodies by up to 0.32 m), and
everything from the gamedb for the Leaf. `CarPartPositions`
rows 5 to 8 sit near the hubs (the 370Z's are 2.5516 apart, its wheelbase),
but what the part IDs mean isn't known. Tyre radius and width are measured
on the car's own `wheel` section.

**Forza y = 0 is not the ground (confirmed-static, 2026-10-22).** It is the
bottom of the body at the wheelbase centre (`BottomCenterWheelbasePos` y = 0);
the ground is `StockRideHeight` below it (`<Misc FrontStockRideHeight
RearStockRideHeight>`, gamedb `ModelFront/RearStockRideHeight`). On 15 cars
`BottomCenterWheelbasePos` y is negative and the body's bottom is that far below
0 (VW_BEETLE_68 -0.158, its ground 0.316 m down); see research/wheels.md,
"Body height and wheelbase". Evidence on
the 370Z / Skyline R32 / M5: body vertices reach y = -0.055 / -0.091 / -0.049
(below a ground at 0 is impossible); MAXData's collision box reaches MinY
-0.14 / -0.2355 / -0.14 against ride heights 0.144 / 0.231 / 0.164; MaxY +
ride height gives 1.34 / 1.35 / 1.46 m, the real roof heights (1.315, 1.34,
1.47 m), while MaxY alone is 12 to 23 cm short; with ground at 0 the tyre
top (y = 2 x radius) sits 3 cm (370Z) to 15 cm (Skyline) above the lowest
wheel-arch edge at the axle; with ground at -ride height it sits 4 to 16 cm
below it.
`forza2dsf.Placement` used ground = 0 until 2026-10-22, so every converted
body sat 0.14 to 0.23 m too low on its wheels (eye and roof with it);
`CarDims.ride_height` now lifts it.

**`BottomCenterWheelbasePos` z counts towards the front (confirmed-static,
2026-10-22).** The model's front is at -z, so the wheelbase midpoint sits at
model z = -BottomCenterWheelbasePos.z (gamedb `BottomCenterWheelbasePosZ`
is that model z itself: MAXData's value negated, on 558 of the 573 roster cars). Evidence: the body's wheel-arch cut-outs
(lowest outer body vertices per 10 cm of z) centre on -z within a few cm on
the Cuda (-0.23 against z = +0.203), Mustang Boss 429 (-0.20 / +0.213),
Veyron (-0.12 / +0.122), Charger 69, 300SL, Range Rover, 250 GTO, Fiat 500
(+0.10 / -0.107); 25 of 29 cached cars with |z| > 0.06 fit -z, the other
four are arch-detection misses (side intakes, mid-engine cars;
`out/fixes/cache_check.py`). Overhangs agree: the Cuda comes out 0.92 m
front, 1.00 m rear, against 1.33 / 0.60 with +z. `forza2dsf.car_dims` used +z
until 2026-10-22, which put every car's wheels 2|z| off its arches (Cuda
0.41 m, Mustang 0.43, Veyron 0.24; cars with z near 0, like the 370Z and M5
tested in game, were unaffected); `CarDims.mid_z` is now the model-space
midpoint. Render with the wheels at the hubs: `damage.py render ... --wheels`
(`img/fix-cuda-veyron-wheels.png`, before and after).

## Commands

```sh
uv run dsff stfs info    "assets/Forza 4 [NTSCU][DVD2].iso::content/0000000000000000/4d530910/00000002/4d53091000000001"
uv run dsff stfs list    <package> [pattern]
uv run dsff stfs extract <package> out/dir [pattern] [--verify]
uv run dsff stfs verify  <package> [--data]
uv run dsff forza_roster [--tsv research/forza-roster.tsv] [--all]
uv run dsff forza_roster --dlc [DIR]   # also the FM4 DLC packages under DIR (default assets/)
uv run dsff carbin out/fm4/NIS_370Z_10/nis_370z_10.carbin --lod 1 --obj out/370z.obj
```

In Python, `Stfs.open(entry)` returns a seekable file. Pass it to
`ForzaZip` to read one car out of a pack without extracting the 700 MB
inner zip:

```python
pkg = stfs.open_package(iso + "::content/.../4d53091000000001")
z = ForzaZip(pkg.open("Media/DLCZips/0001_pri_65.zip"))
data = z.read("media/cars/NIS_SkylineGTR_93/nis_skylinegtr_93.carbin")
```

`XIso.open(entry)` does the same for files on a disc.
