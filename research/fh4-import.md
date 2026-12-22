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
The manager retains the old keys' reservations. On the 721-car installation
the six new keys took six free IDs, leaving 120. There were 727 reservations
for 722 active cars. Check available IDs and back up the save before a
replacement. tools/install.ps1 needs -Force over an existing installation
and does not back up saves. Use -DryRun first. Preserve -WriteProfile if
already enabled. Neither list, build nor stage writes to the game.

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
* Driver view shares the source geometry. Gauge movement requires explicit
  printed endpoints. The other test cases retain static needles. Take the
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
  intact. Keep each source texture in its own slot, reject a second gauge
  diffuse and limit bilinear samples to the image's texel centres.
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
The wheel finish, masks and trim need more work (#919). No evidence yet
for full-roster compatibility.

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
