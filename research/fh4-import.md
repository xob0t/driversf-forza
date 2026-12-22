# FH4 Steam importer

The optional `dsff fh4` command reads local stock FH4 models. It uses the
[pinned reader and transforms](fh4-native.md) of the RX-7 experiment.
Install that reader in the worktree's linked _ref folder. Supply a full
media tree with the game UI. The FH1/FM4 disc planner does not discover
FH4 automatically. This command builds one package and a test archive per
run. Its stage command combines packages into an install-only build.

## Commands

Use a fresh output directory for each run. The example variable names the
game root containing media. A model's ordinal and media name must both
agree with the optional SQLite Data_Car input. The older title tables used
in these checks supply year and tyre dimensions only. The original Steam
gamedb_temp.slt here was unreadable as SQLite. A readable database with a
unique stock List_UpgradeTireCompound.TireModelName may also supply that
field. Otherwise specify the suffix of an installed tire_<model>.zip.
The c selection below is experimental. The MX-5 run uses manual 205/45R17
inputs to exercise a car absent from the older discs. Its exact in-game
tyre specification remains unverified. Staggered database rows are rejected.

```powershell
$cars = Join-Path $env:FH4_GAME_DIR 'media\cars'
uv run dsff fh4 list $cars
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
The manager retains the old keys' reservations. Check the staging manifest
before using tools/install.ps1 with the current multi-emblem plugin.
Neither list, build nor stage writes to the game.

## Source evidence (confirmed-static)

* All 783 scene streams consumed to EOF with distinct ordinals. The references
  include placeholders and traffic. Inventory success says nothing about
  whether an archive will build. In the Steam set the 1997 RX-7 platform
  is in upgradable_parts. On the 2016 MX-5 it lives in the fixed parts table
  (type 2, 70 models). Include both tables, handling brakes and wheels
  separately. Omitting fixed parts yielded a bumper and wheels even though
  the archive passed lint. Reject missing body, wheel, steering and cabin.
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
* Driver view shares the source geometry. Gauge movement requires explicit
  printed endpoints. The other test cases retain static needles. For
  pictures the optional wheel mask is the manufacturer badge. Separately,
  the garage emblem uses Icons/Anthem-Logo-Vert.swatchbin from the game's
  UI textures (696 by 536 in hires, 348 by 268 otherwise). The stock
  DSF card box is 103 by 73. Use the same aspect-preserving fit and
  DXT5 encoding as the other title emblems. A multi-emblem plugin is needed.
* The scene supplies decoded cockpit, colour and panel data to the shared
  converter. The RGBA atlas is scoped by context and source folder. Every
  writable cache gets a fresh copy. No process-wide method replacements.

## Verification

| Archive | Paints | Generated lamps | Close triangles with wheels |
| --- | ---: | ---: | ---: |
| MAZ_RX7_97 | 5 | 19 | 165238 |
| MAZ_Miata_94 | 4 | 9 | 190635 |
| MAZ_RX7_90 | 6 | 11 | 178415 |
| MAZ_MX5_16 | 5 | 8 | 201555 |
| HON_CivicR_04 | 3 | 10 | 179798 |
| SUB_Impreza22b_98 | 1 | 7 | 180793 |

All six passed archive lint and package validation. DSF host 278 supplies
sound and handling for this experiment (#924). Lamp functions are partial
(#926), with missing indicators on the 1990 RX-7, MX-5 and Impreza. The
material fallback report lists 17 to 30 unresolved swatch names per car.
The wheel finish, masks and trim need more work (#919). No evidence yet
for full-roster compatibility.

The Miata in vm1-20261222-043201 drove to 67.8 mph using the earlier
eight-lamp build. The final build also maps the centre brake light.
The five conventional FH1/FM4 builds in out/controls before and after
used identical port_batch selections and --gui --packages --jobs 2.
render_compare diff in out/rc/controls reported five unchanged and zero
drawn differently (MAZ_RX7_97, MAZ_Miata_94, MAZ_RX7_90, NIS_370Z_10
and MAZ_RX7SpiritR_02).
