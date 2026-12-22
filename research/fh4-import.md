# FH4 Steam importer

The optional `dsff fh4` command reads local stock FH4 models. It uses the
[pinned reader and transforms](fh4-native.md) of the RX-7 experiment.
Use a prepared worktree with the original DSF 1.04 archive and the reader
at commit d126767b in `_ref/ForzaTech-extraction-tools`. Supply the full
Steam media tree including shared car libraries, UI and audio. The FH1/FM4 disc planner does not discover
FH4 automatically. Use build for one standalone archive, fleet for several packages and
stage for a combined install-only build.

## Desktop installer

From a prepared source checkout, pass the Steam root containing `media`
and a full readable SQLite export. The pinned reader above must be present.
The installer accepts a single car, repeated `--car` arguments, a `--list`
file or the discovered player roster when neither selection is given.
For selections containing FH4 cars the installer checks the pinned reader,
the two English string tables and the vertical FH4 logo in Anthem.zip
before it scans stock scenes. Either the high-resolution or standard UI
archive can supply the emblem.

```powershell
$root = $env:FH4_GAME_DIR
$db = 'out/db/fh4_gamedb.slt'
uv run dsff install --fh4 $root --fh4-db $db --car MAZ_RX7_97 --build-only --out out/pc
uv run dsff install --fh4 $root --fh4-db $db --iso $env:FH1_ISO --car MAZ_RX7_97 --car MAZ_Miata_94@fh1 --build-only --out out/combined
```

`--fh4` alone with the database selects PC sources only. Add `--iso` for
each disc to include. Unqualified names prefer the FH4 archive, ignoring
case. Pin a source with `@fh4`, `@fh1` or `@fm4`. Conflicting requests for
one car fail before conversion. Explicit traffic or placeholder requests
fail instead of silently installing a partial selection. A full mixed run
excludes discovered FH4 players from the default disc and DLC selection.

Both examples stop before installation. Use `uv run dsff install --install-only
--build out/combined --dry-run` to check the combined build. A real install
replaces the installed package set and backs up saves by default. PC cars
are rebuilt each time, even when disc reuse is available. The desktop
builder uses the same lossless DSFZ compression option for both sources.
Diagnostics and stock specifications stay under the build's `fh4` directory.
The two-car test in `out/fh4-next/joined` built the FH4 RX-7 and FH1 Miata.
`out/fh4-next/solo` used only the FH4 RX-7. Neither wrote to the game.

In `out/fh4-next/mixed-review` the display counts both converted cars at
the end of the build stage. Disc conversion rates still count only disc
work. The combined manifest retains the disc batch options and creation
time for the install report. Both compressed vehicle payloads and all
eight images matched `mixed-final` byte for byte. The install-only dry run
accepted the two packages. Removing the UI archive from a partial input
fixture stopped preflight before staging (`out/fh4-next/no-emblem.txt`).

## Commands

Use a fresh output directory for each run. The example variable names the
game root containing media. Supply a readable FH4 SQLite export to
`--db`. The importer opens it read-only. It checks the archive name against
the scene and matches both that name and the scene ordinal in Data_Car.
It reads the year and both axle triples, selects the unique IsStock row
in List_UpgradeTireCompound, and checks that the local tyre ZIP contains
the left model used by the converter. The make and model come from
`media/stripped/stringtables/EN.zip`. A full export also supplies stock data
for handling and sound. The importer reads [analogue gauge scales](fh4-gauges.md)
from the animation graph when the equation, declared limit, clip and
needle geometry agree. Explicit printed endpoints override the graph for
that dial. Otherwise unsupported dials remain static. Check
`fh4.dial_calibrations` for the inputs and `cockpit.hierarchy.gauges`
for what reached DSF. See [primary paint and wheel colours](fh4-paint.md)
for the material flags and shader inputs used in the garage and in play.

```powershell
$cars = Join-Path $env:FH4_GAME_DIR 'media\cars'
$db = 'out/db/fh4_gamedb.slt'
uv run dsff fh4 list $cars
uv run dsff fh4 build $cars --car MAZ_RX7_97 --db $db --speed-kmh 180 --tach-rpm 9000 --out out/rx7-stock
uv run dsff fh4 stock $cars --db $db --all --out out/stock
uv run dsff fh4 fleet $cars --db $db --car MAZ_RX7_97 --car MER_24_RaceTruck_15 --out out/pair --jobs 2
uv run dsff fh4 stage --base out/build --out out/mixed out/pair/packages
```

Use `stock --all` to inspect the player roster without converting it.
Both `stock` and `fleet` accept `--all`, repeated `--car` or a JSON
`--manifest`. Only `--all` filters non-player scenes. Automatic selection
requires the full export. For a full build, use the inspected specifications
with `fleet $cars --db $db --manifest out/stock/specifications.json` and
a fresh `--out`. Successful fleets write packages and an installer manifest
with the original archive digest. The package check must pass. Staging uses
a separate folder and prefers FH4 on overlapping archive names. None of
these steps writes to the installed game.

A stock manifest can be a list of media names in objects, for example
`[{"media":"MAZ_RX7_97","host":278,"ordinal":424,"speed_kmh":180,"tach_rpm":9000}]`.
Refresh checks the optional ordinal and retains explicit hosts and dial
endpoints. A fleet manifest requires complete specifications. Use `--host`
with manual builds and supply host IDs when refreshing a metadata-only
export. Both single and [paired tyre models](fh4-tyres.md) are supported.
The optional `stock --skip-split-tyres` reproduces the earlier subset. A
broken pair still fails.

The local `stock.json` report includes the short name, reader warnings,
Data_Car and matching source rows for tyre friction, body, engine or
motor, torque curve and drivetrain. The report keeps multiple matches
and omits binary fields. Build and fleet open the export directly.
The JSON report is for inspection.

### Automatic selection on Steam 1.478.564.0 (confirmed static)

The survey in `out/fh4-stock/scan.json` compares all 783 stock CarScenes
with Data_Car and TrafficCars. A visible stock Dash and Floor (draw group
bit 0) occur together on all 759 player cars and on none of the 22 traffic
cars, the null placeholder or the story flatbed. Data_Car.IsDrivable
alone includes those 24 and drops BEN_8Litre_31. The importer checks
scene name and ordinal before discarding anything. See the skip reasons
in `all/stock.json`.

Automatic host selection runs the existing host ranking with the FH4 row
and matching spindle count. Both six-wheel scenes have LM and RM, which
the six-wheel DSF hierarchy can place. Only that hierarchy's wheel-count
exclusion is lifted. The 759 specifications in `all/specifications.json`
use 95 hosts. In `handling.json` all 759 produced finite parameters,
redline above idle, positive p160, one to six gears and garage bars in
[0, 1]. This checks conversion inputs and outputs, not driving behaviour.

The automatic `auto` fleet built MAZ_RX7_97, HEN_Velociraptor6x6_18,
MER_G63AMG6x6_14, FOR_DuallyHotRod_49, MER_24_RaceTruck_15 and
REL_SupervanIII_72. All six passed package checks with engine recordings.
The two dual-rear trucks use PG_FOR_MustangBoss302_69.bank and
PG_MER_4_E63AMG_15_Alt.bank respectively. Staging over the five disc
controls in `out/fh4-systems/disc-final` kept six FH4 and four disc cars
in `out/fh4-stock/mixed`. The RX-7 appeared once. All five freshly built
disc controls matched `out/controls` in `out/rc/fh4-stock`.

### Handling, lenses and sound

With the full export, both commands apply the existing DSF handling rules
to [FH4 stock specifications](fh4-handling.md). The DSF host still supplies
the base vehicle. The package and standalone Lua include garage bars.
A mismatched year, ordinal or tyre size stops a fleet build. Refresh the
specifications with `stock` before building. Without `--db` or with
a metadata-only export, the converter keeps the host handling and audio.

[Engine recordings](fh4-audio.md#dsf-conversion-offline) require the
installed media/audio directory and vgmstream-cli at
`out/tools-dl/vgmstream/vgmstream-cli.exe`. DSF plays its own two Wwise
loop sets. Missing or unusable recordings keep the donor sound. Inspect
`handling`, `fh4.powertrain_db` and `forza_sound` in each report.json for
the source and any fallback reason. Standalone conversions also write
sound previews under `sound/<media>/`. Fleet builds omit the WAV files.

[Lamp lenses](fh4-lenses.md) use the local model and shader parameters,
independently of the database. A passive lens can cover a working bulb
without adding any new lamp function. Check `fh4.missing_lamp_functions`
for missing head, tail, reverse or indicator roles. See the separate
[emitter survey](fh4-emitters.md) for controller indices and active masks.

### Combined verification (Steam 1.478.564.0)

In `out/fh4-systems`, compare the five builds from 3ce290e8 in `before`
with `checked` and the standalone `rx-verified`. The latter two used the
full database. The integration passes the PC database only to post-conversion
handling and sound. Passing it to the disc geometry readers also changed
cockpit placement on the controls, including the RX-7, without verifying
the meaning of the PC camera offsets.

| Car | Changed handling values | DSF sound bank bytes | Changed lens meshes | Garage image |
| --- | ---: | ---: | ---: | --- |
| HON_CivicR_04 | 53 | 352395 | 40 | Headlamp covers |
| JAG_IPACE_18 | 51 | 330309 | 101 | Headlamp covers |
| MAZ_MX5_16 | 50 | 304788 | 78 | Front lamps |
| MAZ_RX7_97 | 43 | 290303 | 35 | Identical |
| VW_94_IDR_18 | 47 | 328970 | 0 | Identical |

All five passed lint and package checks with the same emblem, matching
garage bars, changed VO3D and VSRT, and changed UPVH after wheel settling.
The VW had identical mesh and material records. `compare.json` records
the per-entry and aggregate render digests. Five FH1/FM4 builds in
`disc-final` compared with `out/controls` drew identically in
`out/rc/fh4-systems-final`.

The MX-5 in vm2-20261222-193416 and vm1-20261222-194046 kept the same
powertrain and changed the covers. The circular rear elements became
visible behind the lenses. These runs predate camera isolation and the
separate PC lens atlas family. The masked RX-7 in vm1-20261222-195007
shows the rear panel with the lamp elements visible in day and night
captures. The stationary idle and brake shots can look alike. These checks
do not validate every emitter or its switching behaviour.

### Reproducing the earlier pilot builds

Single builds still accept explicit `--make`, `--model` and `--tyre-model`
overrides, recorded in the specification. With manual `--tyre`, provide
names and year and use `--rear-tyre` for staggered sizes. The following
commands reproduce the earlier test inputs. They use compound c even
though the six FH4 stock rows all specify a.

```powershell
uv run dsff fh4 build $cars --car MAZ_RX7_97 --db out/db/fh1_gamedb.slt --make Mazda --model RX-7 --speed-kmh 180 --tach-rpm 9000 --tyre-model c --host 278 --out out/crx
uv run dsff fh4 build $cars --car MAZ_Miata_94 --db out/db/fh1_gamedb.slt --make Mazda --model Miata --tyre-model c --host 278 --out out/cmi
uv run dsff fh4 build $cars --car MAZ_RX7_90 --db out/db/fm4_gamedb.slt --make Mazda --model RX-7 --tyre-model c --host 278 --out out/cfc
uv run dsff fh4 build $cars --car MAZ_MX5_16 --tyre 205 45 17 --year 2016 --make Mazda --model MX-5 --tyre-model c --host 278 --out out/cnd
uv run dsff fh4 build $cars --car HON_CivicR_04 --db out/db/fh1_gamedb.slt --make Honda --model Civic --tyre-model c --host 278 --out out/cho
uv run dsff fh4 build $cars --car SUB_Impreza22b_98 --db out/db/fh1_gamedb.slt --make Subaru --model Impreza --tyre-model c --host 278 --out out/csub
$packages = Get-ChildItem out/c*/packages/forza.fh4.*.dsfcar | ForEach-Object FullName
uv run dsff fh4 stage --base out/build --out out/mixed @packages
```

Stage takes a complete earlier package build and produces a separate
packages directory and install manifest. For each supplied FH4 media name
it drops older matches, case-insensitively. All unrelated packages remain.
It does not assign installed IDs or transfer progress across package keys.
The manager retains the old keys' reservations. On the 721-car installation
the six new keys took six free IDs, leaving 120. There were 727 reservations
for 722 active cars. Check available IDs and back up the save before a
replacement. tools/install.ps1 needs -Force over an existing installation
and does not back up saves. Use -DryRun first. Preserve -WriteProfile if
already enabled. Neither list, build nor stage writes to the game.

## Steam game database and car names (confirmed-static)

In the local 1.478.564.0 installation, `media/DB/gamedb_temp.slt` is an
empty file. The populated file is `media/stripped/gamedbRC.slt`
(21,105,204 bytes). These are the only loose .slt files. The latter
lacks the [SQLite 3 file header](https://sqlite.org/fileformat2.html#the_database_header).
Opening it read-only with immutable=1 and querying sqlite_master returned
"file is not a database". An empty file can appear to be a new SQLite
database. See the [verified SQLite schema and sample rows](fh4-gamedb.md#car-and-stock-upgrade-coverage)
in #931. The importer accepts the readable SQLite export as a separate input.

The [reference reader's SQL](https://github.com/Doliman100/ForzaTech-extraction-tools/blob/d126767b4a63f4fdaa2143c4983f08a8c9974802/scripts/carbin_importer.py#L1884-L1911)
joins Data_Car.Id to List_UpgradeTireCompound.Ordinal for IsStock=1.
Data_Car supplies MediaName and both triples of tyre width in mm,
aspect ratio and rim diameter in inches. TireModelName selects the
compound artwork. List_UpgradeCarBody links the same ordinal to
Data_CarBody.Id through CarBodyID for track, wheelbase and ride height.
The local converter checks identity by ordinal and media name. It gets
spindle positions from the scene. The 225/50R16 dimensions for ordinal
424 on both axles also match the verified FH4 row with stock compound a.

Scanning fixed and upgradable part types before the reference reader
adds any library assets gave Wheels on all 783 scenes, Brakes on 763
and zero TireCompound, TireWidthFront or TireWidthRear parts. The
shared media/cars/_library/scene/tires directory contains 58 tire_*.zip
archives. The scene part lists do not assign those archives to the
stock cars. The reader adds a tyre part separately after its SQL query.

The local name survey used the inventory from `dsff fh4 list` and
`Data_Car.str` inside each `media/stripped/stringtables/<locale>.zip`.
The [CarScene reader](https://github.com/Doliman100/ForzaTech-extraction-tools/blob/d126767b4a63f4fdaa2143c4983f08a8c9974802/scripts/carbin_importer.py#L1848-L1854)
reads a u32 ordinal before the media name. In these .str files the u16
at 0x82 counts two tables, with u32 offsets starting at 0x84. Each table
has three u32 fields for payload bytes, string bytes and entry count.
Each eight-byte entry pairs an identifier with a byte offset from the
UTF-16LE string area following the entries. Join the two tables on the
identifier to associate text with its key. The key suffix is the car
ordinal. See the [Forza string table layout](https://github.com/Nenkai/010GameTemplates/blob/main/Forza/STR_StringTable.bt).

In EN the tables start at 140 and 57260. Each has 1,566 entries.
All 17 locales had exactly one IDS_DisplayName and one IDS_ModelShort
per scene ordinal, with zero missing or extra ordinals among 783 scenes.
For example, MAZ_RX7_97 is 424 and the English strings are “RX-7” and
“Mazda RX-7 ’97”. This includes traffic and placeholders, so presence
alone cannot identify player cars. The name tables contain no tyre sizes
or compound fields. The local out/fh4-database/scene-names.sqlite index
joins Scene to CarName by Ordinal (13,311 localized rows). It is a name
index only. No importer output or installed package was changed by this
survey.

A text survey of 386 loose media XML files and 8,830 readable XML,
AV pins, HTML, XAML and text members of the car archives found 16
TireWidthRear and four RimSizeRear mentions. All were visibility rules
in the Stratos, 914 and 550A Spyder AV pins. For example, the Stratos
references upgrade ID 458006. Neither older List_UpgradeCarBodyTireWidthRear
table has that ID. These are upgrade references without stock dimensions.
The RX-7 digital XAML config lists 120 mph and 10000 RPM, unlike the
printed analogue endpoints of 180 km/h and 9000 RPM. Keep these inputs
separate. See [the audio survey](fh4-audio.md) for the independent
engine mapping and stock audio RPM fields.

### Stock reader checks (Steam 1.478.564.0)

The PC reader verified the symbolic ID of every entry in the installed
English Data_Car and List_CarMake tables (1,566 and 252). Each of the
783 installed scene ordinals has both car labels. Of 58 tire_*.zip files,
52 contain the expected tireL model. Five DUALLY variants and
tire_Spare_offRoad.zip lack that member. The full export below identifies which
of those six the stock rows actually use.

The local out/fh4-database/stock-samples run used a small SQLite fixture
transcribed from the [ten published rows](fh4-gamedb.md#sample-verified-stock-rows).
It reconstructed string references using the installed label IDs.
It did not query the original 783-row export. Both the CLI and the Python
reader produced byte-identical manifests and reports. Compared with the
earlier 759-car selection, the ten matched years were unchanged, two
make strings and six model strings changed, and all ten changed compound.
Four changed sizes on both axles. The Track-Tor changed from 245/40R18
and 295/35R19 to 285/45R17 and 495/85R20. The RX-7 kept 225/50R16.

The before and after fleets paired those four with the 1997 RX-7. All
ten standalone packages passed lint and validation. These individual
packages have no port_batch merge plan or disc reference. Applying
render_diff.vehc_digest to the three VEHC entries in each car.sp found
changed drawn data in all five pairs. The garage sheet shows larger
Track-Tor rear wheels, changed tyres and a new Hot Wheels badge on the
Nash. All packages carry the same FH4 title emblem. Track signs remain
wrong for the Isetta and Nash (rear half-track -0.4013 and -0.8823 m)
and the Supervan (front track -0.1506 m). The scene placement code
is unchanged. No driving or installation check was made for these pairs.

### Full export (Steam 1.478.564.0, confirmed-static)

The local out/fh4-database/stock-full run checked the 21,094,400-byte
SQLite export read-only. Integrity check returned ok. Reading every
scene again matched all 783 distinct Data_Car IDs and media names.
All resolved make, model and short names. Each car links to one stock
tyre upgrade, List_TireCompound via TireCompoundID, Data_CarBody,
Data_Drivetrain, stock transmission, differential and torque curve.
FER_250GT_60 has two stock weight rows for CarBodyID 1271000 with
the same values apart from Id. The report retains both.

The 759 selected player rows are in player/stock.json. IsDrivable alone
would include all 24 previously excluded archives and omit BEN_8Litre_31.
Compared with out/fleet-evidence/specifications.json, 755 rows differ
in at least one of the following fields. Counts overlap.

| Field | Changed |
| --- | ---: |
| Make string | 285 |
| Model string | 337 |
| Year | 20 |
| Front tyre size | 471 |
| Rear tyre size | 472 |
| Either axle | 479 |
| Tyre model, ignoring case | 734 |

Of the 479 test-donor cars, 457 changed sizes. Another 22 changes
come from the 280 other cars. The new selection has 365 staggered cars.
All ten earlier sample inputs agree with the real rows except provenance.
The installed library has separate tireLF and tireLR members for three
stock rows. FOR_DuallyHotRod_49 (3252) uses WET_DUALLY_HotRod_c and
MER_24_RaceTruck_15 (2424) uses DUALLY_c. The excluded story flatbed
(3279) uses WET_DUALLY_c. The converter scales a shared wheel mesh per
axle and cannot represent those pairs yet. The explicit skip produced
757 player specifications identical to selecting those 757 directly.
No tyre donors were substituted.

For 779 cars, List_UpgradeEngine links by Ordinal to the stock EngineID,
then to Data_Engine and the stock List_UpgradeEngineCamshaft row.
The other four use List_UpgradeMotor.Ordinal and its stock MotorID to
join Data_Motor and stock List_UpgradeMotorParts. The camshaft or motor
supplies TorqueCurveFullThrottleID for List_TorqueCurve.TorqueCurveID.
Every NumRPMEntriesArray equals NumTorqueValues and every declared
v0 through vN-1 is populated. The 759 player rows include 64,532
torque samples. The following checks concern source units only.

- Multiplying Data_Car.CurbWeight by 100 gives both Mass and InitialMass
  exactly in decimal on all 784 joined stock weight rows. The RX-7
  gives 12.8412 and 1284.12.
- SimRedlineAngVel times 30/pi agrees with RedlineRPM within 0.008 RPM
  on the 759 player rows. The RX-7's camshaft gives 7500 RPM and curve
  178000 has 101 values. Its printed tachometer limit is 9000 RPM.
- GearRatio0 is negative on all 783 stock transmissions. Transmission
  NumGears is Data_Car.NumGears plus one on 780. Check POR_992_19,
  PG_Tractor_Traffic_18 and the story flatbed separately. MER_AMGGT4_18
  and MER_ProjectEAT_17 both declare ten slots with GearRatio9 zero.
  Preserve source values pending a check of gearbox behaviour.

Nine fresh packages under nine/ passed lint and validation with the
same title emblem. All five earlier comparison cars reproduced their
sample VEHC visual digests and garage PNGs byte for byte. The other
four were the I-PACE, Rimac Concept Two, RAESR Tachyon and VW ID.R.
This was an offline build check. DSF still supplies handling and sound.

### Local data coverage (Steam 1.478.564.0)

A read-only inventory of media and both DLC directories checked the
first 16 bytes of 4,862 loose files. Of 454,992 directory entries in
2,337 readable archive directories, it checked 19,437 stored or deflated
members with text, table, .dat or .bin extensions up to 32 MiB.
No checked file starts with the SQLite 3 signature. The scan skipped
5,703 encrypted-flag or unsupported-method members, 16 unreadable ZIP
directories and 31 .minizip files. These results apply only to what
was checked. The EN CarDetails.str help keys include 28 and 29 for
front and rear tyre dimensions. They describe the width/aspect/rim
format. The label text alone supplies no values for an ordinal.
The first 20 bytes of physicsdefinition.bin as little-endian QIIf
are (1, 27, 1, 0.0) on 558 player cars and (1, 29, 1, 0.0) on 201.
Do not treat that last field as usable vehicle mass.

For the local out/fh4-database/installed-only/fh4-local.sqlite index,
the 759 player entries were re-read from the car archives. Spindle
contains 3,040 scene translations in metres. Player reports the
absolute difference in LF and LR Z, and in left and right X per axle.
The original coordinates are retained. The X spans measure the outer
faces. They do not establish tyre width or the centre track.

Three bindings need more work. LR is positive X on bmw_isetta_62
(2412) and NSH_MetropolitanHW_57 (3407), with RR negative X. Their
old trial reports in out/borrowed give negative rear half tracks
(-0.415 and -0.8705 m). REL_SupervanIII_72 (2563) puts both front
bindings at X -0.43055 m. Its trial reports zero outer span and
-0.145 m track. This is a three-wheeler. Preserve the evidence and
review the wheel geometry before changing conversion (#924).

The index joins the local scene ordinals, names and [FMOD records](fh4-audio.md).
PlayerWaves distinguishes explicit XML and same-name references. It
has 757 player ordinals. The index includes no older-title values or
online car specifications. Labels and audio RPM are separate from
powertrain data. This survey changes no car or installed file.

## Fleet and replacement IDs

The fleet manifest is a local JSON array. Each element is the
`fh4.specification` object from a successful standalone report. It includes
media, ordinal, make, model, year, DSF host, front tyre, optional rear tyre,
tyre model, provenance and both dial limits (null without evidence). The
converter verifies the scene ordinal. Review dimensions and donors before
running it. Supply only trusted local specs. No model names, dimensions or
handling hosts are inferred by the batch command.

```powershell
$rows = @(Get-ChildItem out/crx/report.json,out/cmi/report.json | ForEach-Object {
    (Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json).fh4.specification
})
ConvertTo-Json -InputObject $rows -Depth 8 | Set-Content out/cars.json -Encoding utf8
uv run dsff fh4 fleet $cars --manifest out/cars.json --jobs 2 --out out/fleet
```

Each worker runs in a fresh process. It lints the merged archive, renders
the garage card and validates the package before publishing it to packages/.
Only the temporary merged archive is discarded on success. Inspect
results.json, individual logs and work/<media>/report.json. Failures make
the command exit nonzero. Rerun failed rows in a fresh output directory.

By default staging retains all unrelated packages and the installer
preserves its ID reservations. To replace a full roster, copy the current
`dsfcars/cars/manager.json`, keep the exact installed package build, plugin
and config, and back up the entire save directory including the garage
side file before switching. Keep a separate JSON copy of the original
manager's ids object, including inactive reservations. The installer's
rollback of a failed new install cannot recreate the previous mod roster.

```powershell
uv run dsff fh4 stage --base out/previous --out out/mixed --roster-state out/backup/manager.json out/fleet/packages
.\tools\install.ps1 -GamePath $env:DSF_GAME_DIR -Build out/mixed -RosterIds out/mixed/roster-ids.json -Force -WriteProfile -DryRun
```

Review omitted.json and roster-ids.json. Remove -DryRun to apply. Use
-WriteProfile only if wanted. To switch back, supply the previous build,
its plugin with -AsiPath, and the original ids object with -RosterIds.
Save flags follow numeric IDs. Reusing a slot for a different car can
transfer ownership or progress. Restore saved profile files separately
only when intentionally reverting gameplay since the switch.

With --roster-state, the available IDs come from the manager's order
minus reserved and vanilla IDs. Keep every FH4 car, then take older
packages in base manifest order. Match existing keys first, then old
editions of the same media, then unused slots before recycling the rest.
The installer reads a replacement map only with an explicit option and
-Force. It checks coverage, uniqueness and availability before uninstall.

## More stock variants (confirmed-static)

* The 2003 Fairlady Z binds its four wheel models to hubLF/RF/LR/RR.
  The 1954 XK120 names its steering mesh steering_wheel_a_LODS0 and binds
  it to boneSteeringWheelSpindle. The Alfa P3 and Auto Union Type D use
  Primary_lights and Secondary_lights. Use the same bindings after spelling
  normalization. The Atom and Mono have only panes without a donor damage
  window. Use the existing batch plain_glass decision for the lint option.
* Rear wheel scale follows both Data_Car tyre triples or explicit sizes
  through the existing wheel-part split. Wheelbase and outer tracks still
  come from the FH4 scene. Only the Hennessey and the Mercedes 6x6 have
  spindleLM/RM. UPVH wheel tables for 284 and 286 each have three pairs,
  in different order. Rank by longitudinal coordinate and put the middle
  pair at LM's longitudinal position and the LM to RM outer width less
  tyre width. Require a six-wheel host. Both checks used host 284. Leave
  these three axles at scene positions because the static compression
  calculation covers two axles. Truck suspension, audio and handling
  remain those of the DSF host.
* DDS_HEADER_DXT10 at byte 128 records DXGI_FORMAT. BC1, BC2 and BC3
  sRGB codes 72, 75 and 78 have the same blocks as 71, 74 and 77.
  Retag a decoder copy to read the encoded bytes. For BC4_SNORM (81)
  unpack signed endpoints and 16 three-bit selectors per block, decode
  the D3D palette and clamp opacity to [0,1]. The Supra has multiple
  rear heater maps. Preserve two-dimensional opacity in its own alpha
  cell. The Corrado needs the coarsest LOD bit 64 counted in the atlas
  plan. Divide each artwork rectangle across distinct active source
  textures. This reduces resolution when several images share a family.
* CarScene's car_window and car_windsheild shader names distinguish clear
  window glass from ordinary gls_clear trim. Lighting roles come from
  primary and secondary part bindings and named emissive materials. Examples
  include the Vulcan's _custom_headhigh and _custom_tail, _tailbr on the
  488 Pista, the exterior projector or glass on the brick cars and the Rip
  Rod's front and tail light bars. These are partial functions. Channel
  masks, coloured swatches, brake combinations and indicators remain
  incomplete (#919, #926).
* Preserve the full GR2 bone suffix. The Bond DB5 has numbered headlight
  tracks and the fog-lamp cover follows boneHeadlightL_001 while its main
  lamp is fixed. For a moving origin transform the sampled displacement
  from the first key by the clip basis, alongside the existing relative
  rotation. A fixed bezel does not acquire an unrelated panel hinge.

## Source evidence (confirmed-static)

* All 783 scene streams consumed to EOF with distinct ordinals. The references
  include placeholders and traffic. Inventory success says nothing about
  whether an archive will build. In the Steam set the 1997 RX-7 platform
  is in upgradable_parts. On the 2016 MX-5 it lives in the fixed parts table
  (type 2, 70 models). Include both tables, handling brakes and wheels
  separately. Omitting fixed parts yielded a bumper and wheels even though
  the archive passed lint. Reject missing body, wheel, steering and cabin.
* Match archive names case-insensitively and use the actual ZIP stem for
  the package key. The stock reader returns inconsistent part spelling.
  Scanning both source tables plus the wheels found aliases in 381 scenes,
  including 247 with plate, 91 with Plates and 11 with plates. Filter these
  consistently. In bmw_m2_16 the active meshes with lowercase bumperf,
  seats and gauges resolve to 59 bumper meshes and 26 + 3 cabin meshes.
  Brakes are optional in CarScene. Select the front-left rotor by its path
  without relying on case.
* In ManufacturerColors v1.1 the u32s at 32, 36 and 40 are payload offset,
  size and raw size. The first byte counts finishes. Each finish starts with a
  layer count and repeats the group, RGB and length-prefixed path. The file
  is zero padded to four bytes. Each of 5,014 finishes has exactly one group
  29. It occurs first 5,000 times. Fourteen other finishes across six cars
  put another group first. Only NUL_Car_00 has no finishes. Ignore secondary
  layers, including liveries. The metallic filename flag is incomplete.
* Lamp semantics come from scene groups, material names and shader families.
  Examples include lighting_ instances named (headlight), (reverse),
  (daytbra) and CHMSL meshes. Split a merged left/right indicator by its
  triangles in the signed X frame. Headlight covers and bulbs bound to the
  same boneHeadlightL/R move together. When the input has no lens twins,
  order glass first for the scene path too. DSF 0x006C2663 sorts on the low
  four index bits. Without this, lint found transparent index 3 on masks
  4/8/16 of Miata and 1990 RX-7 part 0. Existing disc paths retain their
  original ordering. A missing function is reported, zero lamps fails.
* Driver view shares the source geometry. In this initial run, only the
  manually calibrated RX-7 had moving needles. Take the
  rotation from the last normalized quaternion times the conjugate of
  the first in the parent frame. The axis transforms as det(B) B axis
  under the file's reflected basis. Preserve the signed dot for the long
  arc and clamp roundoff before acos. A fixed root bezel cannot supply
  a moving lamp pivot. Check agreement across named bone attachments.
* Wheel caps are unreliable maker identifiers (Eunos on the Miata, no
  usable mask on three cars). Use the DSF normalized maker group and its
  text badge fallback on every package. Use the stock nissan_370z picture
  header for both DDS files. The separate garage emblem uses
  Icons/Anthem-Logo-Vert.swatchbin from the game's
  UI textures (696 by 536 in hires, 348 by 268 otherwise). The stock
  DSF card box is 103 by 73. Use the same aspect-preserving fit and
  DXT5 encoding as the other title emblems. Require hud.multi_emblem in
  every FH4 package. An older plugin retains just the most common mark.
  Staging rejects inconsistent FH4 marks.
* The scene supplies decoded cockpit, colour and panel data to the shared
  converter. The RGBA atlas is scoped by context and source folder. Every
  writable cache gets a fresh copy. Resolved paths identify the source.
  Scaled variants apply the shared linear-light RGB transform with alpha
  intact. Plan one cell per active source texture, including separate gauge
  images, and limit bilinear samples to each image's texel centres.
* The rivet_003 opacity mask is a disc. The 2016 MX-5 doorSill label has
  corners at exactly 0 and 1. Fractional coordinates per vertex would collapse
  those eight triangles onto one texel. On the 1997 RX-7 gaugePod label two
  triangles span U -1.987 to 2.039 and V -1.018 to 2.988. Cut repeated UVs
  at integer boundaries, interpolate position and normal barycentrically,
  then translate each piece by its whole tile offset. The unit test checks
  area and UV gradient across a four-repeat triangle.
* On the Miata and 1990 RX-7 the rear glass ch1_alphablend layer references
  defrostlines_001_opac. Its 64 by 32 mask has two opaque rows, 12 and 13.
  A solid swatch filled the window with an orange band. Clip to the opaque
  intervals of each tile in texture V, preserving the winding. The before
  and after renders are in out/defrost.jpg. The source mask is binary.
  Filtering at a distance still differs from sampling the original texture.

## Panel draws (confirmed-runtime)

With all clean exterior paint merged, the Miata's single 65,921-triangle
draw was missing in vm1-20261222-045137, despite a complete garage render.
Preserving the damage plan's existing paint panel boundaries raised the
exterior submodel count from 16 to 28. All body panels appeared in the
same view in vm1-20261222-045955 and vm1-20261222-050716. This establishes
the effect of the split without assuming a particular engine count limit.
Apply it to scene-based PAINT_LOD1 draws only. The cost is additional draws.

## Verification

| Archive | Paints | Generated lamps | Close triangles with wheels |
| --- | ---: | ---: | ---: |
| MAZ_RX7_97 | 5 | 19 | 165302 |
| MAZ_Miata_94 | 4 | 9 | 191237 |
| MAZ_RX7_90 | 6 | 7 | 179398 |
| MAZ_MX5_16 | 5 | 8 | 201555 |
| HON_CivicR_04 | 3 | 10 | 179798 |
| SUB_Impreza22b_98 | 1 | 7 | 180793 |

All six passed archive lint and package validation. DSF host 278 supplies
sound and handling for this experiment (#924). Lamp functions are partial
(#926), with missing indicators on the 1990 RX-7, MX-5 and Impreza. The
material fallback report lists 17 to 28 unresolved swatch names per car.
The wheel finish, masks and trim need more work (#919). See the fleet trial below for wider coverage.

The run folders are out/tilerx, out/finalmi, out/finalfc, out/tilend,
out/finalho and out/finalsub in table order. The triangle counts come
from car_render.load_scene on the resulting close exterior with wheels.
In the 1990 RX-7 the plate filter removes the source plate overlay. The
seven remaining generated lights include the centre brake and left/right
head, tail and reverse functions.

The mixed install passed car_manager verify. Of 722 enabled entries, 545
were FM4, 171 FH1 and six FH4. Five older entries were replaced and the
MX-5 was new. All 716 unaffected IDs stayed the same. In this install
glyphs.txt selected the third slot for the FH4 DDS and packages_hud.lua
selected that slot for IDs 874 through 879. The slot is assigned at install
time. The live garage was not opened on the host.

The five conventional FH1/FM4 builds in out/controls and out/review-controls
used identical port_batch selections and --gui --packages --jobs 2.
render_compare diff in out/rc/review reported five unchanged and zero
drawn differently (MAZ_RX7_97, MAZ_Miata_94, MAZ_RX7_90, NIS_370Z_10
and MAZ_RX7SpiritR_02).

## Fleet trial

### Draw count (confirmed-runtime)

In vm1-20261222-061158 the Chiron lost its rear body and the VelociRaptor
its bed. The close exterior SBBH index counts at offset 0x3C were 234639
and 197535. A single draw thus held 78213 and 65845 triangles respectively.
Tested the 16-bit primitive-count boundary directly in vm1-20261222-062410.
IDs 1 and 2 use the same Chiron vertex and index bytes. Each has two draws
for that material. ID 1 splits after 65535 triangles, ID 2 after 65536.
The first shows the whole body (observe-03,04). The second drops the first
draw and shows the remainder (observe-10,12). The same split at 65535
restores the Hennessey's bed (observe-19). Split scene draws at 3 times
0xFFFF indices before writing DRSP and MODL. Keep the original vertex
base, all indices in order, the material and flags. Each extra range
costs one draw. No assumption about vertex count is needed.

The local out/split-cars pass applied the same ranges to already converted
chunks. It compared vertex and index buffers, material, base, first index
and length against the original ranges before repackaging. The batch
lint plan is out/split-plan.json. Clean builds of the Chiron, BMW i8 and
Acura NSX in out/draw-controls have matching draw ranges and index bytes.
The six pilot cars already fit. The largest of their draws has 55181
triangles. The five FH1/FM4 controls from the earlier comparison also
drew identically in out/rc/fleet and out/rc/fleet-final.

### Dashboard geometry and references (confirmed-static)

A survey of all 783 scenes in out/dash-survey found one Dash mesh
entirely outside both the outer wheel track and longitudinal wheel span.
On PON_Firebird_68 the fplusinterior_LODS0 mesh with material f lies at
x 6.914..6.921 and z -5.049..-5.004 metres. The car's own outer track is
1.758 m and wheelbase 2.745 m. Exclude a dashboard component only if
its indexed positions miss both spans. In out/fleet-recheck the garage
picture then frames the car fully, without changing its camera.

The Bone Shaker references a material in the Twin Mill archive. The
Megane R26.R references ZeroBlack from the separate materialspg and
shaderspg characters archives. The 650S Spider's alternate shared path
has a different GUID from the installed library variant. Its full
swatch filename, including GUID 3421df16-8859-4e0d-9f80-4ad4070918fb,
has a unique match inside the base 650S archive. Require an exact
filename in a sibling archive identified by the name prefix.

### Source coverage

Of 783 scene archives, 22 identify traffic by name and one is NUL_Car_00.
The story flatbed also uses traffic_vehicle_opaque_emissive_consantf0g.
Its InteriorCabin draw is civiliandriver and there is no player cabin.
Exclude it from the player build. Story, promotional and special editions
with different archive names count separately, even when they look alike.

The original installation trial predated the FH4 export. Beyond the six
pilot cars, 268 source identities matched an older readable Data_Car by
ordinal and media, six used the same media under a different ordinal,
and the rest used explicit test donors in the local specifications.
The older data include 128 front/rear size differences on the 274
matched media. Use the base edition where its HE/PO name identifies
one. Otherwise the local experiment ranks available donors by the
sum of squared displacements of the four outer spindle faces after
aligning axle midpoints. In metres this is the squared wheelbase
difference plus half the sum of the two squared outer track differences.
This selects a real donor for a test, with no claim of stock dimensions.
The CLI requires explicit inputs. No donor table is distributed. The
test compound is c, and DSF donors supply handling and audio (#924).
Names come from existing packages, the [community ordinal list](https://github.com/addidotlol/FH4-Car-ID-List)
or media labels. Archive suffixes and displayed years can differ.

### Installation check

The trial reached 759 FH4 packages. All 753 new cards were reviewed on
out/sheets, plus the six original pilot pictures. The Firebird framing
miss was corrected. Remaining examples include red wheel or trim areas
on the 2009 DBS and 1990 190E, opaque-looking windscreens on the brick
911 and F40, and undersized donor tyres on the Track-Tor. These need
original shader and wheel inputs. Of the 759, 364 specify different
front and rear tyre sizes. There are 92 DSF hosts. The VM drive in
vm1-20261222-060501 checked the Chiron, i8, 2016 NSX and both 6x6 trucks.
Only the pilot cars and these five had driving checks.

Of 759 reports, 149 include all four checked lamp functions. 492 lack
indicators, 407 reverse, 197 tail and 27 head. Counts overlap. Each report
lists 11 to 57 unresolved swatch names. See out/fleet-evidence and #919,
#924 and #926. The 1997 RX-7 still needs its manual calibration. The later
[graph survey](fh4-gauges.md) covers automatic endpoints.

The previous build contained 722 cars. The combined selection in
out/fleet-install contains 759 FH4, 68 FM4 and 20 FH1. The intersection
kept 94 package IDs, 274 FH4 replacements inherited the previous media
ID, 354 IDs moved to unrelated cars and 125 slots were previously vacant
or inactive. There were 847 distinct media names and no conflicting UIDs.
Restoring out/restore-722/build with its original ID file in an isolated
game directory reproduced all 722 active keys and 727 reservations.

PowerShell redirected installer output through a code page that could
not encode CITROГ‹N. Escape unrepresentable characters only on the CLI
output stream. The name stored in the package and HUD remains intact.
The 847-car test generated 847 pictures, 865 glyphs and three emblems.
The register.lua harness with the installed Lua tables reported all 847
selectable, 24 in ADDED CARS and all 759 FH4 entries on emblem 1.

On Windows the optional -CompressCars switch to tools/install.ps1 checks
for compact.exe, WofUtil.dll and volume file compression support before
uninstalling. It runs compact.exe /C /EXE:XPRESS8K on each newly staged
car.sp and checks WofIsExternalFile. Default installs leave compression
alone. Compression adds staging time and decompression work during reads.

Classic NTFS compression passed the isolated test, but on the game volume
free space fell to 20 KB during verification and readback failed with
errno 28. The cause of that allocation is unknown. After uninstalling
that attempt, the XPRESS8K install used 4,425,652,932 bytes for
13,126,105,551 logical bytes under dsfcars/cars, measured with
GetCompressedFileSizeW. The volume had 9,038,106,624 bytes free before
and after reading all 847 packages. The live files matched every staged
archive, picture, emblem, badge, plate and car.json. The original save
files, plugin and configuration matched the backup. The installed Lua
tables passed the registration test and car_manager verify returned ok.
This checks the data offline.
The host game was not launched.
