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

### Manual overrides and staging

Single builds accept explicit `--make`, `--model` and `--tyre-model`.
With manual `--tyre`, provide names and year and use `--rear-tyre` for
staggered sizes. The six pilot builds forced compound c. Their stock
rows specify a, so leave compound selection automatic for stock builds.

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

## Skinned lid accessories (#1218, confirmed-static)

The [rigid accessory rule](fh4-views.md#rigid-bonnet-and-boot-accessories-1161-confirmed-static)
uses the mesh bone. On POR_911GT3RS_16 Trunk attachment 75,
`wing_a.modelbin`, that field changes from 50 (`boneTrunk`) at
LOD3/4/5 to 0 (`<root>`) at LODS0 and LOD2. Those two levels have
two skinning elements per vertex. The pinned importer (d126767b,
`carbin_importer.py` lines 535 and 568) reads the count and buffer ID
but does not retain the corresponding bundle entry.

Match `skinning_data_buffer_id` to signed metadata `Id` on `Skin`
(0x536B696E) v1.0. The Porsche stores buffer 1 before buffer 0.
The header follows the reader's ModelBuffer layout. Little-endian
u32s at +0 and +4 give vertex count and payload bytes, u16 at +8
gives byte stride and u32 at +12 is DXGI 34 (R16G16_FLOAT).
At +16 each row holds binary16 (weight, Skel index) pairs. Address
rows with the draw's IndB indices plus signed `base_vertex_location`.
For the Porsche, buffer 0 has 1,213 rows and base -5,175, buffer 1
has 4,617 rows and base 0. Both have stride 8.

Read only referenced rows of non-light, generic exterior wing draws
on Hood or Trunk attachments. Every row needs finite nonnegative
weights with at least one positive value. Binary16 rounds 0.1 and
0.9 to 0.0999755859375 and 0.89990234375, so exact unit sum would
reject valid rows. Ignore the index of zero-weight padding.
Every positive weight needs an integral, in-range index. Follow Skel
`parent_index` to the first canonical lid. Require the same bone
index for the entire draw, matching the attachment kind, with no
active-aero motion on the path. A missing parent, cycle, root-only
path or second lid rejects the draw.

The Porsche influences 54, 55 and 56 (`boneWingLF_001`,
`boneWingRF_001`, `boneWing_002`) all descend directly from 50.
Use that ancestor's accumulated transform (reader lines 1086–1111)
for the same exact emitted skin or liner match and host role check
as #1161. This predicts 6,890 mask-2 triangles moving from chassis
(0,0) to boot (19,22) on template 266. The 594 LOD2 triangles also
resolve to the boot in the source, before DSF selects its masks.

Across 759 stock player scenes, 428 skinned wing-family draws reach
generic body sections on Hood or Trunk attachments. Of those, 219
have no lid ancestor and nine have no matching emitted owner
(AST_VantageGT12_16 and LAM_Countach_88). No draw has mixed ancestry.
The remaining 200 draws on 31 Trunk cars match the boot. None of
those cars has an independent wing clip. The parts are `wing`,
`wingcustom` and `winglivery`.

| Driving LOD | Draws | Source triangles |
| --- | ---: | ---: |
| 1 | 112 | 154,035 |
| 2 | 87 | 15,317 |
| 3 | 1 | 106 |

The usual mask selection skips LOD2. BMW_M3GTS_10,
FOR_MustangGT500_20 and SUB_BRZ_13 only change at that source level,
leaving 28 cars with a change at LOD1. In paired host-free builds
both Porsche 2016 variants match all 6,890 predicted triangles by
quantised position at mask 2. Hiding UPVH model 22 removes the whole
wing after the change. ITA_Zerouno_18 moves 4,730 at mask 2 and
106 at mask 4 to (19,21), including the separate boot part 20.
Both control packages (aud_r8v10plus_16 and LAM_Countach_88) match
byte for byte. All five pairs keep the full UPVH and the mask-1
hull's positions and panel assignments. The five intact exterior
views and cockpit match pixel for pixel.

## Exhaust identity (#1179, confirmed-static)

The CarScene attachment, mesh and DSF panel answer different questions.
Across 759 stock players, 767 exterior attachments on 741 cars have
exhaust in the path or kind. The Alfa GTA's Chassis attachment
`exhaustL_a.modelbin` has `ALF_exhaustL_001_LODS0` and numbered coarser
draws. The first token gives the make. On the Corvette Z06 the relevant
token is `exhaustC`. Both render as body. Preserve that assignment and
carry pipe identity on the exterior subsection through rake and panel
splits. Both the tip search and damage band lookup use the original
section, subsection and triangle IDs.

Audit the full mesh name on each selected exterior draw. Strip only
the archive's own make prefix. Every component joined by `|` must
identify a pipe. The stock part tokens are `exhaust`, L/R/C, A/LA/RA,
Trim, Custom/LCustom/RCustom and CLivery/LLivery/RLivery. The Chassis
`exhaust_a.modelbin` also carries `exaustL`, `exaustC` and `exhausR`.
Take one finest exterior LOD across these draws. Nine cars have finer
L/R than the body-owned pipes and two have the reverse. On FUN_F9_18
the fine draw joins C, L and R, while L/R alone survive at LOD 3.

* HON_CivicGRC_H4_16 has `bumperFrameR` in the exhaust model.
  PON_Firebird_68 joins ExhaustPipe with the differential, engine and
  axles. Neither draw identifies just an outlet. Exclude labels, the
  shroud, trunk cover, muffler and the forward LF/RF runs. On MER_W154_47
  the latter end at z = -0.45 m while both stock locators and L/R tips
  are behind z = -1.85 m.
* For mixed sections, prefer the named tailpipe wall and exhaustHole
  bore when both occur on the same exterior mesh at the same detail.
  Among 21 cars with both materials, isolating them changes the count
  only on KTM_Xbow_13. Its 128 wall and 64 bore triangles give two
  openings at x = ±163 mm. The housing joins both tubes into one
  oversized end band and leaves four unrelated fittings as candidates.
  A wall slot alone misses a MINI JCW outlet. Do not infer a pipe from
  materials outside an identified mesh.
* All 759 Locators.xml files were checked separately. Keep unbound
  PartId -1 and IDs selected by stock parent and upgrade. This gives
  1,685 carLocator_Exhaust positions on 747 cars, excluding Audio_Exhaust.
  For the rear-view check negate X and apply the stock pitch in body
  space. ALF_155_92 has four rows across three bumper variants, only
  one stock. Locator positions check the geometry and do not set DSF
  marker count, centre or direction.

Replay against `5898dc41` with `read_car`, stock axle layout and
`Placement(0, 0)` before final translation. The only additional inputs
are on 158 cars (126 C, 23 bare, nine others). Direct detections go
from 601 to 715 cars. Empty results fall from 109 to 40, including
66 to five on C. Tips go from 1,459 to 1,596 and first-four targets
from 1,426 to 1,560. Packed float32 centres and rotations change on
108 cars, counts on 80. The 20 named-bore cars in #1179 go from zero
to 41 candidates. Review of all changed rear projections finds 93
openings on 48 previously empty cars with a distinct nearest stock
locator for every opening and no unused locator. The other 21 newly
detected cars have count discrepancies. See #1257 for merged openings
and extra candidates on the correct assemblies, including the LFA's
overlapping projected boxes. No opening cut changed.

The host-free Alfa package replaces the two chrome bumper points with
one at (+0.2464, -0.3775, -1.9482) m. The Corvette Z06 gains four
markers. Five FH4 exterior views across five packages and two Xbox
controls show no drawn changes. All 1,440 tips on 170 FH1 and 551 FM4
cached main carbins agree at full precision.

## Panel draws (confirmed-runtime)

With all clean exterior paint merged, the Miata's single 65,921-triangle
draw was missing in vm1-20261222-045137, despite a complete garage render.
Preserving the damage plan's existing paint panel boundaries raised the
exterior submodel count from 16 to 28. All body panels appeared in the
same view in vm1-20261222-045955 and vm1-20261222-050716. This establishes
the effect of the split without assuming a particular engine count limit.
Apply it to scene-based PAINT_LOD1 draws only. The cost is additional draws.

## Verification

The six pilot cars passed lint and package checks with host 278
supplying handling and sound. The mixed install kept all 716 other IDs
and assigned 874–879 to the pilots. The five FH1/FM4 controls in
`out/controls` and `out/review-controls` drew identically in
`out/rc/review`. For database-backed builds see Combined verification.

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

### Installation check

The first trial predated the FH4 database export. Its 759 FH4 packages
used test donors for missing dimensions, handling and audio. The
759 garage pictures in `out/sheets` exposed the Firebird framing issue,
red trim on the DBS and 190E, opaque brick-car windscreens and
undersized Track-Tor tyres. The original lamp and material coverage
report is in `out/fleet-evidence` (#919, #924, #926). Only the six
pilots and five more cars (Chiron, i8, 2016 NSX and both 6x6 trucks,
`vm1-20261222-060501`) had driving checks in this trial.

The mixed install in `out/fleet-install` had 759 FH4, 68 FM4 and 20 FH1
cars with distinct media names and unique UIDs. The Lua harness exposed
all 847 cars, 24 in ADDED CARS and all 759 FH4 entries on emblem 1.
Restoring `out/restore-722/build` with its ID file reproduced all 722
active keys and 727 reservations. If redirected PowerShell output
cannot encode a name, escape it only on the CLI output stream to
preserve the package and HUD text.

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

## Pipe-joined exterior panel meshes (#1318, confirmed-static)

When FH4's asset compiler merges DCC sub-objects sharing a material, LOD
mask and bone inside one `.modelbin`, it joins their names with `|` in
ASCII order. Because uppercase ASCII (`A`–`Z`, 0x41–0x5A) sorts before
`_` (0x5F), any camelCase accessory or housing prefix (`hoodVent_a`,
`hoodCustom_a`, `hoodBadge_a`, `trunkCustom_a`, `trunkVent_a`,
`mirrorBaseL_a`, `headlightLBulbs_a`, ...) precedes the canonical bare
panel (`hood_a`, `trunk_a`, `wingMirrorL_a`, `headlightL_a`).
`selected_meshes` takes `part` from the first token before `_`, so
`section_name(kind, part)` missed `PANELS` and fell through to `body`
outside `BumperF`/`BumperR`/`SecondaryLights` (which already had `kind`
fallbacks). On `BMW_2002Turbo_73`, `hood_a.modelbin`'s
`hoodVent_a_LODS0|hood_a_LODS0` (7,891 painted tris at LODS0) leaked into
`body`, leaving `hooda` (role 4) with 0 painted triangles.

Auditing all 759 stock player scenes (against `2156d031` on `ocean`)
found 19 `(kind, modelbin stem, trailing PANELS token)` classes where
the first token missed `PANELS` outside `BumperF`/`BumperR`:

- **Matched by modelbin stem (`PIPE_PANEL_PARTS`):** `hood` (50 cars,
  149 emitted draws, 24 LOD1 painted cars / 25 painted across all LODs —
  22 previously with 0 painted bonnet tris at LOD1, including
  `BMW_2002Turbo_73`, `MER_C63AMG_12`, `FOR_RS500_87`,
  `TOY_CelicaST205_94`, `SUB_Impreza22b_98`), `trunk` (92 cars, 190
  draws, 13 LOD1 painted cars — 11 previously with 0 painted boot tris
  at LOD1, including `LOT_Esprit_02`, `HEN_VenomGT_12`,
  `LOT_EliseGT1_97`, `MAZ_MX5_16`), `wingmirrorl` / `wingmirrorr`
  (17 / 11 cars, 58 / 40 draws — e.g. `INF_Q60_16`, `LOT_Elise_99`,
  `MCL_MP412C_11`, `MAS_8CTF_39`, `ALF_33Stradale_68`), and
  `headlightl` / `headlightr` (5 cars before `section_for_mesh`'s
  `articulated` check, 4 after: `AST_DB5Vantage_64`, `LAM_LP6704SV_10`,
  `MER_AMGGT_15`, `VAU_CorsaVXR_09`; `AST_DB5Bond_64`'s fixed bezels
  stay on `body` because `articulated=True`).
- **Excluded by articulated-strut / multi-bone collapse guards (#1148):**
  - `hoodliner` (0 pipe-joined cars) and `trunkliner` (2 cars, 9 draws)
    are omitted from `PIPE_PANEL_PARTS` because FH4 places articulated
    gas struts (#1148) in liner `.modelbin`s and collapses chassis-anchored
    lower strut mounts or split-tailgate bones onto `root` in pipe-joined
    draws (`TAL_SunbeamLotus_79` `trunkliner_a.modelbin`, 6 draws across
    LOD0–3 merging `strutLowerL/R` on stationary `root_boneTrunk` with
    `trunkLiner_a`; `HOL_SandmanHQ_74` `trunkliner_b.modelbin`, 3 draws
    across LOD2–4 merging lower tailgate `boneTrunk_b` + `Bone_StrutLower*`
    with upper liftgate `boneTrunk_a`). Standalone unmerged liners still
    route through `PANELS`.
  - `_collapsed_lid_pipe` in `mesh.section_for_mesh` rejects a pipe-joined
    `hooda`/`trunk` draw whose `mesh.bone_index` collapsed to `root`/`<root>`
    inside a `.modelbin` that binds sibling non-shadow draws to a
    `boneHood*`/`boneTrunk*` bone: when Forza's LOD baker merges parts
    from different bones into one unskinned draw it drops `bone_index` to
    `root` (`AST_DBR1_58` `bodyGascap_a_LOD2..4|trunk_a_LOD2..4`, 3 draws
    merging 171°-hinged `boneTrunk_latch` with `boneTrunk`; `for_f100_56`
    `trunkArm_a_LOD4|trunk_a_LOD4`, 1 draw merging translating tailgate
    support arms `boneTrunkArm1/2` with `boneTrunk`), whereas unrigged
    lid `.modelbin`s (`BMW_2002Turbo_73`, `NIS_SilviaSpecR_00`) have no
    lid bone in `model.meshes` and single-bone rigged merges keep
    `boneHood`/`boneTrunk` (240/240 pure lid draws across all 759 cars).
- **Excluded by stem agreement and dedicated routes:**
  `trunkBay_a|trunkLiner_a` inside `trunkbay_a.modelbin` (3 cars:
  `CHE_NovaSS_69`, `CHE_NovaSS_HE_69`, `MAZ_Miata_94`, stationary trunk
  bay); `glassL_label|glassR_label` inside `glasslhl_a.modelbin` on
  `LEG_F40_19` (`glassr` collides with rear windscreen `PANELS["glassr"]`);
  `Windows`/`InteriorWindows` `glassLFSmall|glassLF` / `glassRFSmall|glassRF`
  (97 / 95 cars, kept on `body` for `fh4_glass`/`fh4_doors`);
  `Chassis` `exhaustC|exhaustL|exhaustR` on `FUN_F9_18` (kept on `body`
  for `ExhaustDraw`); and `Dash` `paddleShifter*|steeringWheel` /
  `nav|steeringWheel` (8 cars on `boneSteeringWheelSpindle`, tracked in
  #1332).

Rule (`materials.section_name` via `mesh.section_for_mesh`): when `part`
misses `PANELS` on a pipe-joined mesh (`"|" in mesh_name`), resolve
`PANELS[stem_part]` only when the attachment `.modelbin`'s leading stem
token `stem_part` is in `PIPE_PANEL_PARTS`, appears verbatim among the
pipe-joined mesh tokens, and (for `hooda`/`trunk`) has not collapsed to
`root`/`<root>` inside a lid-rigged `.modelbin`. Keep `part` itself
unchanged so `role()`, `sidemarker_cover()`, `fh4_glass` and `fh4_doors`
retain their exact token semantics, and keep `"light_cover"` in
`selection.driver_binding` for `detail_glass_fh4` / emitting lenses on
`mirrorL`/`mirrorR` so cockpit `glass_link` never links mirror
side-marker lenses to the windscreen (`FOR_RangerRaptor_19`,
`MAS_LevanteS_17`, `REN_MeganeRS_18`).

Across all 759 stock player scenes, 143 cars (457 draws) change emitted
panel sections (616 unchanged): `hooda` +199,993 LOD1 tris (+123,149
painted, 50 cars), `trunk` +278,182 (+76,832 painted, 92 cars),
`mirrorL` +12,177 (17 cars), `mirrorR` +9,954 (11 cars), `headlightL`
+3,054 (4 cars), `headlightR` +1,591 (4 cars), with 0 cockpit glass
section changes.

Paired host-free builds (all passing `dsfcar.validate` with 0 errors and
byte-identical garage cards; `TAL_SunbeamLotus_79`, `HOL_SandmanHQ_74`,
`for_f100_56` verified against `2156d031`, others against `37afadd6` +
`BMW_2002Turbo_73` re-verified against `2156d031`):

| FH4 car | Target role | Clean mask 2 (paint) | Full mask 4 (paint) | Detached part (m4) | Intact max RGB diff |
| --- | --- | ---: | ---: | ---: | ---: |
| `BMW_2002Turbo_73` | 4 (bonnet) | 2,659 → 10,902 (0 → 7,891) | 199 → 852 (0 → 651) | 199 → 852 | 1 |
| `MER_C63AMG_12` | 4 (bonnet, +role 4) | 0 → 6,358 (0 → 5,284) | 0 → 5,143 (0 → 150) | 0 → 5,143 | 1 |
| `LOT_Esprit_02` | 5 (boot) | 0 → 10,264 (0 → 10,034) | 40 → 165 (0 → 125) | 40 → 165 | 1 |
| `INF_Q60_16` | 40 / 41 (mirrors) | 51 → 2,949 each | 3 → 103 each | 3 → 103 each | 1 |
| `FOR_RangerRaptor_19` | 40 / 41 (mirrors) | 2,088/2,000 → 2,710/2,622 | 63 → 63 (`k1` SAME) | 63 → 63 | 1 |
| `TAL_SunbeamLotus_79` (control) | — (`trunkliner_a`, #1148) | byte-identical (`role 5 = 6,568`, struts `s9=(0,0)`) | byte-identical | — | 0 |
| `HOL_SandmanHQ_74` (control) | — (`trunkliner_b`, #1148) | byte-identical | byte-identical | — | 0 |
| `for_f100_56` (control) | — (`trunkArm_a\|trunk_a`) | byte-identical | byte-identical | — | 0 |
| `MAZ_RX7_97` (control) | — | byte-identical | byte-identical | — | 0 |
| `CHE_NovaSS_69` (control) | — (`trunkbay_a`) | byte-identical | byte-identical | — | 0 |
| `LEG_F40_19` (control) | — (`glasslhl_a`) | byte-identical | byte-identical | — | 0 |

## Steering-wheel bone routing (#1332, confirmed-static)

Auditing all 759 stock player scenes on `ocean` found `7,205` selected
draws bound rigidly (`skinning_elements_count == 0`,
`morph_weights_count == 0`) to `boneSteeringWheelSpindle` (and `0`
selected pipe-joined `steeringWheel`/`steering` draws on any other bone).
`7,159` already routed to `steering_wheel` via `PANELS["steeringwheel"]`
or `part == "steering"` (`JAG_XK120_54`). The remaining `46` selected
draws across `22` cars fell through to stationary `interior`:

- **Pipe-joined `*|steeringWheel*` merges (`8` cars, `12` draws,
  `15,717` LOD1/DriverEye tris):**
  - `CHE_Camaro1LE_18`, `CHE_CamaroZL1_RETAIL_17`, `che_camarozl1_17`:
    `steeringwheel_a.modelbin`, `paddleShifterL|...|steeringWheel`
    (`1,607` tris each).
  - `BAC_Mono_14`: `steeringwheel_a.modelbin`,
    `paddleShifterL|steeringWheel` + label (`1,990` tris across 3 draws,
    including the carbon outer rim).
  - `QUA_Regalia_23`, `QUA_RegaliaTypeD_23`: `steeringwheel_a.modelbin`,
    `paddleShiftDown|paddleShiftUp|steeringWheel` (`2,664` tris each).
  - `MER_SSK_29`: `steeringwheel_a.modelbin`,
    `paddleShifterL|paddleShifterR|steeringWheel` (`2,944` tris across
    2 draws).
  - `RAE_Tachyon_19`: `steeringcolumn_a.modelbin`,
    `nav|steeringWheel` + `nav_label|steeringWheel` (`898` tris across
    2 draws).
- **Non-pipe / paddle-only steering-assembly draws (`14` cars — `13`
  additional + `RAE_Tachyon_19`, `28` selected / `27` emitted draws,
  `4,558` emitted LOD1/DriverEye tris + `72` LOD2–5 tris):**
  - `steeringWheelBadge_a` (`steeringcolumn_a.modelbin`): `BMW_1M_11`
    (`2` draws, `196` tris), `BMW_2002Turbo_73` (`5` draws across
    LODS0/LOD2–5, `120` LOD1 / `192` total tris).
  - `steeringWheelCustom[_label]_a` (`steeringwheel_a` /
    `steeringwheelcustom_a` / `steeringcolumn_b`): `HOL_MonaroGTS_73`
    (`2` tris), `HOL_SandmanHQ_74` (`12` tris), `JAG_FTypeProject7_16`
    (`54` tris), `POR_911GT3RS_16` / `POR_911GT3RS_RETAIL_16` (`628`
    tris each), `POR_911GT3RS_18` / `POR_Raymond_17` (`878` tris each).
  - `glassSteeringWheel_a` (`steeringwheel_a.modelbin`): `LOT_Cortina_66`
    (`108` tris, center emblem dome).
  - Wheel-mounted paddles on `boneSteeringWheelSpindle`: `BMW_Z4_11`
    (`paddleShifterL|paddleShifterR`, `steeringcolumn_a.modelbin`, `460`
    tris), `BOW_NemesisEXR_12` (`paddleShifterR_label_a`,
    `steeringwheel_a.modelbin`, `4` draws, `324` tris).
  - Wheel-hub displays (`_fixed_dash_display` already excludes them as
    non-root, `fh4-digital-gauges.md` #935 Part 8A): `RAE_Tachyon_19`
    (`nav_a` `2` tris + `nav_label_a` `2` tris; `4`-tri `gls_clear` is
    unemitted), `VW_94_IDR_18` (`gaugeCluster_a`, `2` tris).
- **Excluded separate SmartCluster gauge pod (`1` car, `6` draws):**
  `KOE_Jesko_20` binds `gaugepod_a.modelbin` (`Dash`, `5` draws, `1,396`
  tris) and `gaugecluster_a.modelbin` (`Gauges`, `1` draw, `18` tris) to
  `boneSteeringWheelSpindle`. Including the protruding `gaugePod_a`
  behind the upper rim pulls `cockpit/fit.py`'s PCA wheel axis off the
  true spindle axis by `+6.27°` (`0.99° → 7.24°`) and shifts the wheel
  centre and driver eye by `7.10 mm`.

Rule (`mesh._steering_wheel_draw` in `mesh.section_for_mesh`): route a
rigid (`skinning_elements_count == 0`, `morph_weights_count == 0`) draw
bound to `boneSteeringWheelSpindle` to `steering_wheel` when
`part == "steering"`, or under `Dash` when the attachment `.modelbin`
stem is in `{"steeringwheel", "steeringwheelcustom", "steeringcolumn"}`
(or a pipe-joined mesh name contains a `steeringwheel`/`steering`
token). Across all 759 stock player scenes, `21` cars (`40` selected /
`39` emitted draws, `+20,275` emitted LOD1/DriverEye tris and `+72`
LOD2–5 tris) move from `interior` to `steering_wheel`, with `738` cars
unchanged (including `KOE_Jesko_20` and `MAZ_RX7_97`) and `0` digital
display regressions (`RAE_Tachyon_19` keeps `digital_panel=None`).
Against the true `boneSteeringWheelSpindle` Z-axis, `fit_wheel` improves
on `BAC_Mono_14` (`2.00° → 1.45°`, `dC=3.53 mm`) and `CHE_Camaro1LE_18`
(`1.13° → 0.28°`, `dC=0.30 mm`), stays identical on `MER_SSK_29` and
`RAE_Tachyon_19` (`0.00 mm`, `0.000°`), and stays within `0.36°`/`0.55 mm`
on `QUA_Regalia_23` and `≤0.47°`/`≤0.25 mm` on all other changed cars.

Paired host-free builds (all `8` passing `dsfcar.validate` with `0`
errors; `MAZ_RX7_97` and `KOE_Jesko_20` byte-identical `.chnk`,
`vehc_digest`, and `garage.png`):

| FH4 car | `kind 1` DriverEye `wheel_skin` tris | `kind 2` clean `wheel_skin` tris | Rest DriverEye (same cam) max RGB / px |
| --- | ---: | ---: | ---: |
| `CHE_Camaro1LE_18` | `4,162 → 5,399` | `5,893 → 7,500` (`+1,607`) | `0` / `0` |
| `BAC_Mono_14` | `12,608 → 14,170` | `17,329 → 19,319` (`+1,990`) | `79` / `1` |
| `MER_SSK_29` | `8,572 → 11,105` | `9,160 → 12,104` (`+2,944`) | `0` / `0` |
| `RAE_Tachyon_19` | `4,041 → 4,704` | `4,566 → 5,468` (`+902`) | `0` / `0` |
| `QUA_Regalia_23` | `3,161 → 5,698` | `3,309 → 5,973` (`+2,664`) | `0` / `0` |
| `BMW_2002Turbo_73` | `4,866 → 4,986` (`kind 0`: `0 → 18`) | `5,006 → 5,126` (`+120`) | `0` / `0` |
| `MAZ_RX7_97` (control) | `6,178 → 6,178` (byte-identical) | `11,053 → 11,053` | `0` / `0` |
| `KOE_Jesko_20` (control) | `5,591 → 5,591` (byte-identical) | `6,453 → 6,453` | `0` / `0` |
