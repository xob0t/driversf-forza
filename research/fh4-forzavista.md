# FH4 damage panels and showroom meshes

## Stock scene survey (confirmed static)

The 759 player ZIPs selected by `build.fh4._player_scene` have exterior
Dash and Floor. I enumerated `stock(scene)`, including fixed parts and
stock upgrades with stock parents. The local tables in `out/groups.jsonl`,
`out/meshes.jsonl` and `out/materials.jsonl` list attachment, mesh and
shader fields. The three inventories cover all 759 cars. They contain
game data and stay outside the repository.

The attachment filter in `fh4.models` is not what drops the RX-7's
engine. Its engine has draw groups 5 and LOD mask 1. The first numbered
LOD starts at **2**. The pinned reader d126767b
`scripts/carbin_importer.py` lines 72–73, 1472, 2082 and 2304–2319
separates the two masks. See [driving views](fh4-views.md).
The first five names below are from that reader. The executable
contains `CarDrawAutovista` at file offset 89583240,
`WindshieldReflectionQualityId` at 86043296 and
`DrawGroupData@Scene@CarScene` RTTI at 131703296. These names do
not establish a sixth enum value. Homespace enables CarDrawAutovista
in renderscenarios.zip. No selection here depends on an assumed
Autovista draw-group flag.

| Draw bit | Reader meaning | Cars | Frequent attachments |
| --- | --- | ---: | --- |
| 0x01 | Exterior | 759 | SecondaryLights, PrimaryLights, Doors |
| 0x02 | Cockpit | 759 | Doors, InteriorWindows, Dash |
| 0x04 | Shadow | 759 | SecondaryLights, PrimaryLights, Doors |
| 0x08 | Hood | 755 | Hood, PrimaryLights, Fenders |
| 0x10 | WindshieldReflection | 754 | Dash, Pillar, CenterStack |
| 0x20 | Unnamed in this reader | 759 | Doors, InteriorWindows, Platform |

No higher bit occurred. All stock attachments without either driving
bit have attachment bone `<root>`. By exact mask and part type, the
counts in cars are 0x04 InteriorWindows 21, Engine 9, Doors 1, Plate 1
and Floor 1, 0x08 Platform 2, 0x0c Fenders 1, 0x20 InteriorWindows 2,
0x24 InteriorWindows 3 and Platform 1. In particular none of those nine
Engine attachments proves an independent opening-panel view. Keep
shadow-only draws out.

Bit 0x20 is also distinct from Cockpit. All 759 cars have at least
one Dash with Cockpit and without 0x20. In the other direction 19 cars
have a BumperF and 17 have Doors with 0x20 and without Cockpit.

### Source LODs

For each stock attachment with one of these filename stems, intersect
the attachment and mesh LOD masks. Count material-bearing meshes on
render pass bit 0x10, before the driving group, bone or opaque-pass
filters. Each cell gives cars with geometry and total triangles.
A shared LODS0 mesh contributes to both columns. Never render both
levels together.

| Assembly | SLOD | LOD0 | LOD1 | LOD2 | LOD3 | LOD4 | LOD5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| engine | 619 / 16,591,780 | 192 / 1,298,532 | 174 / 183,901 | 170 / 80,383 | 167 / 40,115 | 135 / 18,673 | 85 / 3,243 |
| enginebay | 597 / 11,645,808 | 650 / 1,441,698 | 635 / 229,558 | 636 / 114,352 | 635 / 73,388 | 624 / 43,670 | 338 / 8,044 |
| trunkbay | 634 / 4,071,940 | 641 / 961,241 | 604 / 150,038 | 602 / 79,019 | 598 / 53,169 | 575 / 34,489 | 207 / 5,063 |
| hoodliner | 705 / 2,982,330 | 705 / 473,993 | 690 / 86,960 | 689 / 57,118 | 684 / 42,830 | 619 / 27,354 | 73 / 1,635 |
| trunkliner | 646 / 1,837,947 | 653 / 487,365 | 621 / 100,285 | 613 / 62,576 | 608 / 46,247 | 572 / 33,166 | 96 / 2,327 |

430 cars have an SLOD engine and no LOD0 engine. There are also 12
such engine bays, 12 hood liners and 5 trunk liners. A missing engine
file does not imply an empty engine compartment. The 911 GT3 RS has
26,386 SLOD triangles in enginebay and 36 at LOD3. Conversely the
458 Italia has an exterior engine at numbered levels and a distinct
SLOD engine. Keep its driving engine and leave both engine assemblies
alone when a stock exterior engine attachment has numbered LODs.

### Bones and ownership

Use the assembly stem, not the CarScene part type. Trunkbay is on
BumperR for 503 cars and BumperF for 122, with other examples on
Fenders, Platform and Trunk. The modelbin bone in `Mesh.bone_index`
governs ownership. Counts overlap when a model has several bones.

| SLOD draw | Rigid bone sought | Cars with that bone before filtering | DSF role |
| --- | --- | ---: | --- |
| engine | root | 608 | 38 chassis |
| enginebay | root | 597 | 38 |
| trunkbay | root | 633 | 38 |
| hoodliner | boneHood | 556 | 4 bonnet |
| trunkliner | boneTrunk | 505 | 5 boot |

There are 12 engine models with boneEngine, 159 hood liners and 142
trunk liners with root draws, and many distinct articulated struts.
Require direct case-insensitive matches, no skinning, an exterior
attachment and pass 0x11. Skip backfacingGeo as in the body reader.
Omit a moving liner if its DSF host lacks the matching role and part.
Do not bind a strut end to a guessed parent. The pinned reader applies
the bone matrix in process_mesh. The resulting arrays go through
`fh4.decode` and the same rake rotation around the axle pivot as the
body, before DSF placement.

## Materials (confirmed static)

The SLOD inventories have 93 engine, 94 enginebay, 86 trunkbay,
55 hoodliner and 65 trunkliner shader names. The seven largest engine
programs by triangle count are int_ch2_simplenormalao_glossvar
(3,990,027), int_ch2_simple_glossvar_001 (2,439,419),
m_ch2normglossalphaemissive (2,047,053), ch2diffnormglossalphaemissive
(1,883,794), int_simplediffuse (1,814,450),
int_ch2_simplenormalao_glossvar_001 (734,374) and ext_simplemetal
(388,941).

For each named program in media/_library/Shaders.zip, read its
shaderbin CBMP entries as hash and byte offset, then disassemble
`*CarLightScenario.pc.pso` with fxc /dumpbin. The following are
16-byte registers of CB0[0]. The interior programs multiply diffuse
by one minus the specular term, e.g. lines 1088–1089 of the
simplenormalao_glossvar_001 dump. The RGB base swatch stores the
normal-incidence sum `diffuse * (1 - F0) + F0` in sRGB as in
[wheel artwork](fh4-paint.md). A pure metal has only the F0 term.

| Program | Diffuse | F0 constant path |
| --- | --- | --- |
| int_ch2_simplenormalao_glossvar | [0] 1472405926 | [1] 2475239088 × [2] 3222774398 |
| int_ch2_simplenormalao_glossvar_001 | [0] 1472405926 | [1] 2475239088 |
| int_ch2_simple_glossvar_001 | [0] 1940513503 | [1] 2916885314 |
| int_simplediffuse | [0] 1472405926 | [1] 2475239088 × [2] 237580586 |
| ext_simplemetal | none | [0] 237580586 × [1] 2475239088 |
| ch2diffnormglossalphaemissive | [0] 4015836681 | [3] 237580586 × [4] 530277512 |
| m_ch1/2normglossalphaemissive | none | [1] 237580586 × [2] 530277512 |

This is a constant-input approximation on mapped paths. It retains
the base endpoints, without sampling gloss interpolation, overlay
artwork or weather. Other programs use the existing FH4 colour
lookup and its unresolved swatch fallback. The material survey found
95 distinct texture parameter hashes. For example 14,262 of 18,207
bindings of 1284940182 are defaultshaderb_diff, 2,840 are
rtint_colors_001_diff. 2165207588 has 6,849 bindings, including 2,730
ch1_normao_diffopac_diff. Opacity 1770825295 includes screws, and
3719701651 includes rivets. A binding alone does not establish
whether the texture switch is on. The swatch path excludes decal and
transparent passes. Selected artwork uses the separate cutout path below.

Among exterior SLOD assemblies, pass 0x38 occurs on 565 cars with
engine draws, 448 with enginebay, 372 with trunkbay, 338 with
hoodliner and 304 with trunkliner. The Bel Air's 38 triangles of
int_symbols and four of Chevy_symbol are examples. These need an
opacity-aware material and their own UVs. The Mustang also has
separate constraint and aim bones for the boot struts. SLOD bones
containing “strut” occur on 212 cars for each liner category.

For fixed finishes the full entry gets one private copy of the existing Chassis MACO
and a DXT5 sRGB texture with the converter's SOLID_CELL per colour.
The last mip has one DXT block per cell. UVs point at cell centres.
The alpha plane is zero, with no extra specular mask on the baked
colour. This avoids changing the shared driving atlas or any of its
UVs.

### Selectable paint (#1153, confirmed static)

The old swatch path discarded the binding already resolved by
`fh4_paint.apply` on the stock attachment. For example, the M4's
`carpaint_001` contributes 3,332 root triangles in the engine bay.
Its constant swatch is (140, 43, 14) even with yellow selected.
Use the same `primary_paint` decision as the body. See
[attachment flags and shader inputs](fh4-paint.md). The complete
slot name must have a primary group bit and no override, with
`carpaint_standard` on its constant path. The unique base, CH1
diffuse and colour group switches must all be off and the paint
colour parameter present. A material name or group bit alone cannot
establish this. In particular the Mustang GT's trunk and hood liners
use `carpaint_standard_interior` with flags 1 and 4 respectively.
Both keep their own swatches.

Separate the two materials within each assembly before batching.
The full entry's `GLOBAL_Chassis` (UID `001283358afd1027`, stride 32)
uses the same UV0 as the outer body, `textures.paint_uv` on the
shared SSIC paint block ([paint masks](lights.md)). No body atlas
cell or palette entry is allocated. Omit the private texture if
no fixed draw remains. Each batch goes through `DamagePlan._finish`
before the next batch appends vertices. This writes the panel's s9,
s12 and normal deltas, plus the donor decal charts or host-free
planar UV1 for paint. The operation leaves panel boxes alone.

For a paint batch of V compact vertices and T triangles, reserve
space for V + 2T vertices within the local index range. In
`_collect_panel_seams` the target chart is the second corner's if
it matches the third, otherwise the first corner's. At least one
corner already has that chart. Thus `_apply_split_seams_arr` can
append at most two copies per triangle. Even with three distinct
vertices per triangle, splitting at floor(65,536 / 5) triangles
fits the unsigned 16-bit range. The merged part uses the resulting
indices, including seam copies. Its actual draw count continues
to determine the chassis variant UID reservation below.

#### Stock paint inventory

`out/inventory.py` read all player ZIPs through `_player_scene`,
`stock`, `fh4_paint.apply` and the assembly, bone and pass filters
above. For each candidate, `out/survey.jsonl` records the slot,
shader, flag, binding, triangle count, original swatch and compact
vertex count. Compare the collected draws in order against those
bindings and counts and compare every remaining swatch against its
old RGB. All 759 cars completed with zero errors. As in the
extraction dry run, 711 have eligible geometry. Counts are before
missing host parts and budget retries. Cars in the rows overlap.

| SLOD paint route | Cars | Draws | Triangles |
| --- | ---: | ---: | ---: |
| Live before | 0 | 0 | 0 |
| Live standard, flag 1 | 285 | 538 | 965,873 |
| Live standard, flag 4 | 173 | 176 | 627,090 |
| Live after | 319 | 714 | 1,592,963 |
| Fixed before | 711 | 28,377 | 27,381,649 |
| Fixed after | 711 | 27,663 | 25,788,686 |
| Of which standard, flag 0 | 83 | 110 | 160,585 |
| Of which standard interior, any flag | 331 | 772 | 1,437,046 |

No other shader or flag produced a live draw. Four standard draws
with flag 1 or 4 (7,459 triangles) also failed the constant-path
test. Counting by slot name instead, the 134 flag-zero names
containing `carpaint` case-insensitively on 90 cars (182,979
triangles) all stayed fixed.

The live triangles are 344,352 enginebay, 41,322 engine including
bundled bays, 273,453 trunkbay, 672,187 hoodliner and 261,649
trunkliner. The 1,455,698 live vertices cost 5,822,792 extra bytes
before seam copies, headers, texture changes and alignment. The
largest V + 2T is 56,340 on the Bel Air Stories trunkbay. None
of these paint batches needs splitting for index range.

## DSF assembly and budget

The individual parts at mask 4 receive the replacement before the
part 0 merge. The existing body goes through normal panel assignment,
seam and box recording. `split_exposed` retags existing triangles and
preserves the source marker through dataclass replacement. It creates
no extra floor. Remove coarse ranges only for replaced assemblies.
The merged draw and the panel draw then index the same vertices, as
on the Desanne in [damage](damage.md). Thus the
Mustang's coarse enginebay and SLOD enginebay are mutually exclusive.

On 60 cars the selected engine has no separate selected enginebay.
All 60 have opaque root engine materials ending in `|enginebay_a`
(803 draws). The Bel Air has `frame|enginebay_a` and
`radiator|enginebay_a` among others. These are the bay bundled with
the engine. Without this distinction the 15 LOD3 enginelow triangles
in the separate driving enginebay hide all but the top of its air
cleaner in a panel-off render. Replace the driving bay on this
explicit suffix too. Preserve it on an engine without that evidence.

Existing panel records and `DamagePlan._finish` supply
s9, s12 and damage normals without adding box points. The exposed
bay, boot and inner facing terms light the new vertices. They are
never in body AO, hull, plate, backing or light planning, the distant
masks, the shadow hull or kind 1. The loaded player exterior now
receives the same assemblies (see #1319 below).

The limiting index is relative to each draw. Split by 16-bit index
span, then let split_scene_draws handle the independent 65,535
primitive limit. See [spool limits](spool-limits.md). FH4 uses the
32 MiB plugin read limit. The completed entry goes through
`port_car.check_entry` including DRSP count, NONR, MDXN and rounded
read size. On overflow retry once with the original driving geometry
and exactly the same cockpit, calipers, rotors and LOD ladder position
before any reduction. There is no fitted triangle cap.

## Extraction dry run

The local `out/dry.jsonl` has one row per player ZIP. Using the stock
models above, decode positions, normals and indices, compact referenced
vertices, resolve the material swatches and batch by assembly. All 759
completed without an exception. 711 have eligible SLOD detail, 696
have fixed draws, 539 have an engine or enginebay and 48 have no
eligible draws. The 60 bundled bays count under engine. Counts overlap.
No numbered LOD is added.

| Selected assembly | Cars | Triangles | Vertices | Geometry bytes |
| --- | ---: | ---: | ---: | ---: |
| engine | 419 | 10,501,762 | 10,221,700 | 349,218,172 |
| enginebay | 479 | 9,017,054 | 8,757,418 | 299,310,028 |
| trunkbay | 584 | 3,925,153 | 3,662,173 | 126,091,762 |
| hoodliner | 535 | 2,477,651 | 2,232,893 | 77,386,910 |
| trunkliner | 485 | 1,460,029 | 1,346,598 | 46,464,918 |

These are gross inputs to kind 0 before host availability, removal of
driving draws, resource headers, alignment and budget retries. At 28
bytes per vertex and six per triangle the total is 898,471,790 bytes
for 27,381,649 triangles. Among the 711 cars the medians are 43,506
triangles and 1,473,866 geometry bytes. POR_356RSREmory_60 has both
maxima at 139,826 triangles and 4,664,624 bytes. The additional merged
index ranges cost six more bytes per triangle (164,289,894 bytes
across the roster, 1,062,761,684 with the geometry). Two assemblies needed
two index batches and 2,500 fit one. The largest single source mesh
uses 27,296 vertices. The private DDS payloads total 2,455,248 bytes
and peak at 5,248 per car. Only paired builds measure net archive cost.

### Chassis variants

A second chassis record can alias the merged draw. The RX-7 has a
variant in part 1. Its copy of part 0 grew from 54 to 55 SBMCs.
The original chassis_variants.fill assigned consecutive IDs across
all three entries. That moved the four cockpit and 33 exterior copy
IDs by one, changing 20 and 175 bytes respectively in SBBH, VXDP,
IXDP, MDID and MODL. No vertex, index, material or picture changed.

For hosts with variant parts, build the original mask 4 on a scratch
builder to count its merged draws, including primitive splits and
reflection twins. Reserve that original count per variant when
assigning IDs. Additional full copies count down from the end of the
same 12-bit UID space. The two ranges must remain disjoint. This
preserves the byte representation of both driving entries, including
on a host where a replacement reduces the number of merged draws.

## Paired builds

The paired archives in `out/final-before` and `out/verified-after`
use the same SQLite export and stock specifications. Baseline
66a6c507 includes stock brake calipers. The one-worker batches
used `out/rebase-before`, `out/merged-work` and the RX-7 UID
recheck in `out/stable-work`. All 14 paired archive lints reported
zero problems. The six cars with calipers retained identical caliper
reports. All seven kept their factory palette counts. In the table,
bytes are uncompressed VEHC payload lengths. Triangle counts are new
individual SLOD triangles before subtracting replaced driving draws.

| FH4 media | Kind 0 before | Kind 0 after | Delta | New triangles | DDS bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| BMW_M4_14 | 7,254,016 | 9,531,392 | 2,277,376 | 57,718 | 5,248 |
| CHE_BelAir_57 | 6,721,536 | 9,232,384 | 2,510,848 | 61,393 | 1,408 |
| FER_F142_10 | 6,889,472 | 7,430,144 | 540,672 | 12,672 | 1,408 |
| FOR_MustangGT_18 | 7,032,832 | 8,982,528 | 1,949,696 | 51,379 | 5,248 |
| MAZ_RX7_97 | 7,532,544 | 8,830,976 | 1,298,432 | 36,566 | 1,408 |
| NIS_370Z_10 | 7,176,192 | 7,196,672 | 20,480 | 386 | 448 |
| POR_911GT3RS_16 | 7,389,184 | 8,704,000 | 1,314,816 | 39,809 | 5,248 |

The total increase was 9,912,320 bytes. All seven have byte-identical
kind 1, kind 2 and picture.dds. Resolving each new MACO through
MODL → SBMC → index → vertex showed only mask 4. Each individual
draw had the s9 pair for its role (38, 4 or 5). The merged part 0
referenced the same vertices, with the same multiplicity. The 370Z
has no SLOD engine and gained only its trunk well. The 458 kept its
driving engine. The FH1 MAZ_Miata_94 control in `out/disc-before`
and `out/disc-after` has identical full three-entry CHNK bytes.

The builder counts below include both index lists. Net serialized
triangles are the index delta divided by three. One copy is drawn
at a time.

| Car | Vertex bytes before → after | Indices before → after | Net serialized triangles |
| --- | ---: | ---: | ---: |
| BMW_M4_14 | 797,996 → 2,367,536 | 102,660 → 447,108 | +114,816 |
| CHE_BelAir_57 | 456,920 → 2,219,240 | 67,383 → 435,009 | +122,542 |
| FER_F142_10 | 552,000 → 927,788 | 77,550 → 152,964 | +25,138 |
| FOR_MustangGT_18 | 694,132 → 2,014,556 | 98,046 → 404,916 | +102,290 |
| MAZ_RX7_97 | 670,380 → 1,518,584 | 102,363 → 320,703 | +72,780 |
| NIS_370Z_10 | 660,580 → 670,296 | 93,582 → 95,598 | +672 |
| POR_911GT3RS_16 | 596,076 → 1,420,480 | 89,334 → 327,312 | +79,326 |

The largest full payload was the BMW's 9,531,392 bytes before
read rounding. The largest NONR was 379,936 bytes on the 458,
leaving 66,528 bytes of 0x6d000. In `out/rc/merged`, render_compare
found seven changed archives and zero cars drawn differently across
front three-quarter, rear three-quarter, side, front and rear views.
The local adapter supplied FH4 reports, the decoded scene and its atlas
in place of the disc cache. A second diff in `out/rc/verified` compared
`out/merged-after` with `out/verified-after` after the UID fix. Six
archives were unchanged and the RX-7 drew identically. Its full entry
matched byte for byte after substituting the one variant UID in five
places. The ordinary disc comparison in
`out/rc/disc` reported one unchanged car.

## Panel removal (confirmed runtime)

The active player's exterior stays on the driving path. To isolate
kind 0 the local clonetest probe spawned a different stationary car
beside the player and aimed the copybay and copyboot cameras at it.
The player IDs 5, 6, 7, 5 kept the test models out of the player
spool. Driver.log recorded parked models 1–4 with both interior and
exterior unloaded. The sequence used Damage, DamagePanels and
DamageSide on VM 2 with three-second shots.

In vm2-20261226-082447 (baseline) and vm2-20261226-082812 (individual
parts only), panel removal still exposed the coarse surfaces. In
vm2-20261226-084952 the same geometry also went into the merged part
0 indices. Shots 03, 11, 19 and 27 then show the Bel Air, Mustang GT,
RX-7 and M4 engines on the chassis with the bonnets off. This is why
the replacement runs before the merge. In that build the yellow M4 still showed
fixed red bay paint (#1153, resolved below). Opacity-mapped symbols (#1147) and the
two-ended struts (#1148) were separate work at this checkpoint.

After the variant UID fix, vm2-20261226-092942 repeated the first
three cars in the same order. Frame 29 shows the RX-7 engine again
with both driving entries unloaded. The earlier single-car check
vm2-20261226-092617 requested traffic model 1 and was discarded.

## Paired paint builds (#1153)

The one-worker stock fleets in `out/before` and `out/after` used
the same seven specifications and SQLite export at c596222c,
changing only the Forzavista module. The table gives uncompressed
kind 0 bytes. Seam copies are the increase in `damage.seam_vertices`.
The 370Z has only carpet and plastic in the selected trunkbay.
The RX-7 has a flag-zero hood liner and a chassis variant. The
458's hood liner uses the interior shader.

| Car | Kind 0 before | Kind 0 after | Delta | Live triangles | Extra seam copies |
| --- | ---: | ---: | ---: | ---: | ---: |
| BMW_M4_14 | 9,531,392 | 9,580,544 | +49,152 | 8,175 | 438 |
| CHE_BelAir_57 | 9,232,384 | 9,400,320 | +167,936 | 20,007 | 2,050 |
| FER_F142_10 | 7,430,144 | 7,430,144 | 0 | 0 | 0 |
| FOR_MustangGT_18 | 8,982,528 | 9,015,296 | +32,768 | 5,630 | 514 |
| MAZ_RX7_97 | 8,830,976 | 8,830,976 | 0 | 0 | 0 |
| NIS_370Z_10 | 7,196,672 | 7,196,672 | 0 | 0 | 0 |
| POR_911GT3RS_16 | 8,704,000 | 8,724,480 | +20,480 | 4,096 | 103 |

The net kind 0 increase is 270,336 bytes. At mask 4 the largest
local index on paint after seam splitting is 30,556 on the Bel Air.
No seam was skipped. Part 0 has the same multiset of paint vertex
references as the individual panels. Its triangle increase on the
paint material equals the sum of the new per-assembly
`paint_triangles` counts. The three controls kept all three VEHC
payloads byte-identical.

The other four cars kept kind 1, kind 2, garage pictures and paint
palettes byte-identical. All 14 archive lints found zero problems.
For the clean views, `out/compare_final.py` supplied FH4 reports
and scenes to `render_compare diff` over `out/merged-before` and
`out/merged-after` with one worker. In `out/rc/paint/diff.json`
three cars were unchanged and the other four rendered alike, with
zero changed regions or errors. Comparing the raw arrays before
scoring found zero differing RGB or alpha pixels across 64 pairs
of exterior and cockpit images (`out/rc.log`).

The stock `--host-free` pairs in `out/native-before` and
`out/native-after` passed all four lints. Kind 0 grew by 36,864
bytes on the M4 and 16,384 on the Mustang. The same 8,175 and
5,630 triangles use paint respectively. The planar path makes no
seam copies. The engine bays have 983 and 1,671 distinct UV1
values. Both driving entries, pictures and palettes stayed
byte-identical (`out/final-check.log`).

With roles 4 and 5 removed, the offline comparisons in
`out/BMW_M4_14.jpg` and `out/FOR_MustangGT_18.jpg` use the same
camera for both builds and both palette entries. The M4 wheel
housings now follow yellow and blue (entries 0 and 1) and the
Mustang towers follow red and blue (0 and 4). For both cars, resolve
the original bay index ranges by candidate order and compare the
position and sky bytes to the new paint draw. They agree on every
corner. The new UV0 is the shared paint texel throughout. The M4
has 377 distinct UV1 values and the Mustang 276. The Mustang's
900 flag-zero `ID21_carPaint` triangles still use the same private
28-byte material and decoded DXT5 RGBA (139, 28, 0, 0). The brace
stays red in both selections.

### Panel-off palette check (confirmed runtime)

The parked-copy test above used `out/merged-before` and
`out/merged-after` with the same fixed copybay view. The player
IDs 5, 6, 7, 5 kept the parked models out of the player spool.
The probe spawned model 4 twice with ShaderParams[0] set to 0 and
1, then model 2 with 0 and 4. Driver.log recorded successful
`removeAllPanels` calls and both driving entries unloaded on all
four parked cars.

In vm2-20261226-113458 (baseline), frames 14 and 25 show red M4
wheel housings with either factory colour. In vm2-20261226-112641
(after), frames 06 and 17 show yellow and blue respectively. In
frames 26 and 35 the Mustang towers change colour and the brace
stays red. The last baseline Mustang frame (43) caught the camera
transition, so use the offline pair for that comparison. Discard
vm2-20261226-110827, where the initial local probe exceeded Lua
5.1's upvalue limit and never ran.

## Damage-panel artwork (#1147, confirmed static)

The opaque filter discarded the decals before their UVs reached the
builder. On the same 759 stock scenes, intersecting exterior attachment
and mesh SLOD bit 1 gives 9,312 draws on 0x38. There are also 680 on
0x1c and 213 on 0x3c. The latter two include glass, window tint,
lamp and alpha-blend programs. Their transmission is outside this
cutout path. For 0x38 use the same bone, skin, driving-engine and
backface exclusions as for 0x11. Require a surviving opaque draw on
the **same attachment**. An isolated label cannot replace a bay.

### Source bindings

The local audit joined the mesh and material tables above with the
shaderbin CBMP and TXMP tables (hash, byte offset or slot, GUID).
`out/switches.txt` records material switch combinations and swatch
libraries. `out/bindings.txt` gives registers and disassembly lines
from the PC CarLightScenario programs. Of the 33 distinct 0x38
names, 32 have matching programs in Shaders.zip. The archive lacks
`carpaint_lego`. Register numbers below index CB0[0], in float4s.
For example the int_symbols VS writes
`mad o0.xy, v2.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx`.
Use process_mesh's transformed UV0, undo its Blender V flip, then
apply the pixel shader's tiling. No second mesh transform.

The shader selects the **active** opacity source. Require switch
2797540840 for conditional coverage. The symbol programs always
use texture alpha. The resource must be a symbol, livery or manufacturer
swatch. Include filenames containing `_symbols_` in other swatch
directories, e.g. the M4 actually samples `donotuse/swatches/bmw_symbols_049_opac_…`.
This excludes the screws, grille holes and repeating geometric patterns
that use the very same shader slots. A slot name like `ID24_sticker`
has no effect on selection.

| Program | Active samples and static base colour |
| --- | --- |
| int_symbols, w_int_symbols | PS 110–134 and 116–140 respectively. t16 (2165207588) × UV scale [3].xy (1972415244). Require [6].x (623365166) and [6].z (3154614827) off. RGB clamped to [0.02, 0.75], F0 [2] (530277512). [6].y changes only the inactive controller input. Alpha passes to o0.w (int_symbols line 1589). |
| int_ch1diffusemap | PS 112–141, 1597. t16 (82358208), UV scale [1].xy (4135425886), alpha when [3].z. [3].x (2560295535) selects metal RGB × [0] (2475239088) or the same diffuse clamp with [0] as F0. This is the GT3 RS sticker. |
| int_ch1_normdiffuseopacity | PS 115–130, 181–188, 1655. [7].x (94634471) selects t17 (3165326196) **including alpha** at [4].xy (142355561) or [0] and t16.r (1770825295) at [4].zw (1334899531). F0 [3] (707099360). For [7].y metal, support only the separate mask and [1] × [2] (2395847380 × 1559741323). |
| int_ch1_dualsurface_diffuse | PS 117–132, 164–173, 209–213. [9].x (83425786) selects t17 (2165207588), clamp RGB to [0.005, 0.75] and keep alpha, or [1] (1472405926) with t16.r. t18.r (2837404023) interpolates from [0] (1525282501) to that RGB. With [9].z off, F0 is [2] × [3] (237580586 × 1535809763), interpolated towards [4] (1141578547) by the same t18.r if [9].w. Require matching scale [6].xy (1711498804) and [5].xy or zw. |
| badge_simplemetal | [5].x selects [1] × [2] metal or [0] with literal F0 0.04. Coverage t21.a (4192733069) at [3].xy (2485952580). The Bel Air binds che_badge_047_nrml and the metal product (0.625, 0.425, 0.21). |
| badge_ch1difnormglossao, badge_ch1difgloss | PS [9].xyz or [7].xyz. With base map on and tint map off, clamp t16 or t17 RGB to [0.02, 0.75]. If lerp is enabled, diffuse alpha interpolates F0 from [1] to [2] × [3]. Coverage comes separately from t23.a or t16.r respectively. Require equal UV scales. See [wheel badges](fh4-paint.md). |
| m_ch1normglossalphaemissive, int_m_ch1normglossalphaemissive | t16.r at [9].xy or [6].zw. Only constant metal [1] × [2] with emission, tint texture, lerp and any overlay off. |
| ch1diffnormglossalphaemissive, int_ch1diffnormglossalpha, badge_ch1difgloss | Separate t16.r at [10].xy, [7].zw or [5].zw. Constant diffuse 4111874494 and F0 237580586 × 530277512. Require base map, tint texture, lerp and any overlay off, and black t27 for the emissive program. |

As for the swatches, store linear diffuse × (1 − F0) + F0 at
normal incidence (e.g. int_symbols PS 1049–1050), encoded to sRGB.
Use the caliper DXGI decoder, including linear UNORM and sRGB
diffuse inputs. Coverage remains linear. With differing resolutions
and identical scales, sample the secondary mask bilinearly on the
primary grid. These are baked colours. The source normal, weather,
view-dependent gloss and emission are outside the bake.

### DSF draw and texture

Translate each triangle by a whole repeat using its UV box centre.
Include that shift in the vertex key. Expand its box by half a texel
of the fourth mip on each side and round out to that mip's complete
BC3 blocks (32 base texels). Pack the resulting regions with the
existing atlas region finder and skyline packer, copying periodic
source texels at 1:1. Use the smallest fitting power-of-two area up
to fh4.SIZE on each axis. At 2048 a binary16 UV in [0, 1] rounds
by at most half a texel. Omit an oversized source draw or an atlas
that cannot fit. The same applies if the full Lights template is absent.

The private sRGB DXT5 TEXC and `FORZA_Decal_badge.bay` MACO only
enter the full DRSP. `decals._maco` uses the opaque Lights template,
unit ink, no paint blend and no added gloss over the baked F0.
`decal_shaders._TRANSFORM` reads s9.y for panel data and s9.x
for transforms, with the s12 position and s5 normal morph gated by
g_fDamageEnabled. Use FORZA_Decal_Full (0xf024a040) on six colour
passes and FORZA_DecalDepth (0xf024a044) on both depth passes.
Both clip at alpha 0.5, DSF's existing badge rule. This is a binary
approximation of source coverage. No vertex offset or depth bias.

Like paint, each 32-byte draw reserves V + 2T local vertices and
passes through _finish before part 0 is merged. The variant count
includes the resulting merged draws and primitive splits. The same
entry checks and without_detail retry discard both the optional
geometry and its private resources together.

### Stock artwork survey

The local inventory `out/roster.jsonl` repeats the stock extraction
above with the resolved materials. For each source mesh, record the
assembly, material, program, triangles, referenced vertices after
UV splits, crop count and maximum alpha. Pack once per car. Of the
9,312 draws, 7,482 (510,777 triangles on 570 cars) survive the
attachment, bone and driving-engine checks. Previously none went
into the full entry. The following counts are before donor panel
availability and entry budget retries. A car can have several
assemblies and each assembly can have several source draws.

| Assembly | Cars | Programs | Draws | Triangles |
| --- | ---: | ---: | ---: | ---: |
| engine | 326 | 12 | 665 | 13,082 |
| enginebay | 308 | 11 | 857 | 18,885 |
| trunkbay | 120 | 11 | 184 | 2,858 |
| hoodliner | 74 | 6 | 79 | 424 |
| trunkliner | 48 | 5 | 57 | 382 |
| All 876 car/assembly pairs | 466 | 12 | 1,842 | 35,631 |

| Program | Cars | Draws added | Triangles added | Other draws excluded |
| --- | ---: | ---: | ---: | ---: |
| int_ch1_normdiffuseopacity | 296 | 737 | 12,901 | 1,612 |
| int_symbols | 307 | 530 | 11,770 | 128 |
| int_ch1_dualsurface_diffuse | 89 | 163 | 3,351 | 1,292 |
| int_ch1diffnormglossalpha | 77 | 109 | 1,720 | 354 |
| ch1diffnormglossalphaemissive | 51 | 96 | 1,685 | 816 |
| m_ch1normglossalphaemissive | 42 | 68 | 1,780 | 801 |
| int_ch1diffusemap | 36 | 48 | 574 | 0 |
| badge_ch1difgloss | 26 | 36 | 635 | 2 |
| badge_simplemetal | 24 | 26 | 359 | 6 |
| badge_ch1difnormglossao | 15 | 17 | 550 | 27 |
| int_m_ch1normglossalphaemissive | 7 | 10 | 194 | 179 |
| w_int_symbols | 1 | 2 | 112 | 0 |

Exclusions in those programs include unrelated swatch libraries,
unsupported switch combinations, unavailable textures and unmatched
scales. For example the M4's bmw_m4_05_069 binds
`geometricpatterns/swatches/loops_001_opac`. Three entire source
draws stay below DSF's alpha clip even at their crops' maxima
(ACU_RSXTypeS_02 66, STU_GoldenHawkHW_57 0, SUN_Tiger_67 6 out
of 255). Box filtering and bilinear sampling cannot raise the
maximum. HON_CRXMugen_84's 36-triangle engine symbols|enginebay_a
crop exceeds 2048. No remaining car failed atlas packing.

Other programs after the assembly checks, in draws, remain out.

- Unverified badge, coloured layer and tint paths include
  badge_clc_diffusemetallerpch1masknorm (14), badge_clc_2metaldiffuselerpch1
  (1), badge_ch1difnormglossao_rtint (2),
  badge_metal_ch1normalglossopacitylocalao (2),
  dnu_badge_ch1difnormglossao (2) and clc_metalch2normalch1mask (1).
- Separate paint, texture or UV programs include carpaint_standard
  (95), carpaint_standard_interior (91), ch1diffnormglossalpha
  (100), int_ch2diffnormglossalpha (5), car_cf_embossed_interior
  (2) and m_ch1norm_ch2gloss_sch1lerp (2). The matching pass
  number alone does not establish a static decal.
- Grilles, screws, stitches, gauges, fan and plain base use
  ext_grille (46), int_grille (35), int_ch1_dualsurface_simple
  (10), int_ch1_normopacity (11), int_gauges (2), rotatingfan (1)
  and car_simplebase (1). Neither carpaint_lego nor
  w_int_ch1_normdiffuseopacity survives the assembly checks.

Across the 466 cars the DDS payloads total 510,478,528 bytes.
The median is 696,448 bytes and 13 cars reach the maximum of
5,570,688 bytes. The 44,074 vertices at 32 bytes and the panel
and merged indices at 12 bytes per triangle add 1,837,940 bytes
before seam copies, variant copies, resource headers and alignment.
The other 293 cars get no artwork resources.

### Paired builds

Baseline e3629372. Use `fh4 fleet --jobs 1` with stock specifications
and the same database in both directions. The local host-free results
are in `out/before` and `out/verified`. The latter collects five
packages from `out/after` and two from `out/retry` (Bel Air and
Mustang). Discard the first two attempts in `out/after`. Their
initial MACO name failed the cutout validator. For `--legacy-host`
use `out/legacy-before` and `out/legacy-after`.

| Car | Template | Kind 0 before | Kind 0 after | Added bytes | Added triangles | DDS bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CHE_BelAir_57 | 266 | 9,314,304 | 9,670,656 | 356,352 | 42 | 348,288 |
| FOR_MustangGT_18 | 266 | 8,978,432 | 10,383,360 | 1,404,928 | 59 | 1,392,768 |
| MAZ_RX7_97 | 266 | 8,798,208 | 8,798,208 | 0 | 0 | 0 |
| BMW_M4_14 | 266 | 9,539,584 | 10,948,608 | 1,409,024 | 114 | 1,392,768 |
| FER_F142_10 | 266 | 7,401,472 | 7,401,472 | 0 | 0 | 0 |
| POR_911GT3RS_16 | 266 | 8,704,000 | 9,408,512 | 704,512 | 49 | 696,448 |
| NIS_370Z_10 | 266 | 7,176,192 | 7,176,192 | 0 | 0 | 0 |
| CHE_BelAir_57 | 153 | 9,400,320 | 9,756,672 | 356,352 | 42 | 348,288 |
| MAZ_RX7_97 | 278 | 8,830,976 | 8,830,976 | 0 | 0 | 0 |
| POR_911GT3RS_16 | 240 | 8,728,576 | 9,437,184 | 708,608 | 49 | 696,448 |

`port_car.run_lint` reported zero problems and `dsfcar.validate`
zero errors in all 20 packages. The local `out/check.log` compares
the three VEHC payloads, paint colours and packaged picture.dds.
Only the four artwork cars change, only kind 0. Resolve the private
material through every MODL part and SBMC. All six affected builds
use the six full colour and two depth programs above, only on mask
4. The merged and individual index ranges select identical vertices
with the expected s9 pairs, 32-byte stride and in-bounds UV0.
The largest local index is 8,917. The Bel Air's two source draws
give four Chevy_symbol and 38 symbols triangles. The GT3 RS has 33
enginebay triangles including two for ID24_sticker, 14 trunkbay and
two hoodliner triangles.

Run `render_compare diff --jobs 1` on the two merged pairs with the
FH4 source reader and scene atlas as above. `out/rc/art` has four
changed but drawn alike and three unchanged. `out/rc/legacy` has
two drawn alike and one unchanged. Comparing the render_view
arrays directly in `out/rc.log` and `out/legacy-rc.log` gives zero
changed colour or alpha pixels in 64 and 32 comparisons respectively.
This checks intact driving views. It does not establish visibility
with the panels removed.

### Open bays and the Porsche vent

Render the individual kind 0 panels at mask 4 with roles 4 and 5
omitted, palette zero, using the same camera for each pair. At
1200 × 850 the Bel Air changes 3,194 RGB pixels (Chevrolet script
and the oval label), Mustang 5,643 (5.0 and GT plaques, Powered
by Ford lettering, cap and warning labels), M4 3,352 (small
markings including the warning label next to the headlamp).
The M4's large M Power lettering was already there. See the local
`out/engine.jpg` and `out/stickers.jpg` crops.

On the 911 GT3 RS, trace a vertical ray through DSF x = 0.338,
z = −1.740. The support and sticker hit at y = 0.09283 and
0.09538 respectively. The stock engineBay_a_LODS ID09_painted_metal_rgh
and engineBay_label_a_LODS ID24_sticker predict 0.09273 and
0.09537 after rake and placement. A camera at (0.338, 0.153, −1.747)
shows the oil-level label with its original border and lettering.
From outside, a surface at 0.16310 obscures it even with the boot
removed. This is trunkVent_a_LOD3 plastic_smooth on boneTrunk,
still on chassis part 1, s9 (0,0), in both archives. See #1161 and
`out/allcover.log`, `out/ownership.log`, `out/trace.log`. The
close-up checks the artwork under the vent only.

### Game check (confirmed runtime)

Use `run-series.ps1 -Vm` on the seven-car merged archives in the
table order above. The local probe requests player models 5, 7,
5, 7 and parks copies of 1, 2, 4, 6 alongside them with palette
zero. Apply forceOpenPanels and removeAllPanels to both vehicles.
Only the player takes fullVisualDamage, keeping the parked panels
repeatable. Driver.log for vm1-20261226-140118 (before) and
vm1-20261226-140632 (after) records eight successful removals in
each run and interior=false, exterior=false on all 12 parked views
in each. These are full-entry draws.

The copybay camera shows the Chevrolet script on the valve cover
(frame 4 in each) and the Mustang warning sticker on the front
crossmember (19 and 17). The two closer cameras clip through the
vehicle in this series, so discard those views.

With the cameras farther back, vm1-20261226-141146 and
vm1-20261226-141600 repeat the four parked models. Eight removals
and eight unloaded parked views per archive. Compare frames 7
(both Chevrolet scripts and the oval), 18 (Mustang 5.0 plaque
and side lettering) and 26 (M4 labels inside both headlamps).
The script edges and the mask holes stay clear in successive
shots. No visible halo or alternating patches in these views.
Glare washes out the Mustang strut brace GT lettering. The rear
Porsche view still has the fixed vent. Use the offline pairs
for those details.

## Additional pass 0x38 programs (#1147, confirmed static)

Read the 12 program directories in media/_library/Shaders.zip again.
The local `out/shaders.py` extracts the shaderbin and disassembles
CarLightScenario.pc.pso and .vso with `fxc /dumpbin`. In `out/dxbc.py`,
follow the PMBC and PMXT directory pointers at +12, then read the
16-bit count and the leading hash and offset from each 22-byte record.
`out/bindings.txt` lists the results. As above, [i] is material
CB0[0][i], D is diffuse, F is F0, and A is coverage before the shared
scene multiplier. Bake D times (1 minus F) plus F for the clean
material. Keep the existing DSF 0.5 cutout in both colour and depth.
Lighting, local AO, weather and the view-dependent lobes are outside
this calculation.

The vertex programs write the transformed first UV to o0.xy and
second to o0.zw. See e.g. badge_clc_diffusemetallerpch1masknorm
VS 366-367, ext_grille VS 369 and int_grille VS 358. The grille and
interior CH2 programs only export the second set, zeroing o0.xy.
The pinned reader applies each corresponding mesh.uv_transforms pair
in process_mesh, lines 1291-1297. Undo its V flip on the selected
channel before multiplying by the PS scale. No material name, vehicle
ID or image statistics take part in choosing a program.

### Badges

For the two CLC programs the opacity switch is 3417561480. The
normal texture (4192733069) uses scale 2485952580. Both output
saturate((normal.a - 0.3) * 2.5) with the switch on. This remap
is specific to these PSs. The other three badge programs use
normal.a directly under switch 2797540840. Require a shared sampling
grid for linked maps. As in Part 1, secondary single-channel masks
are sampled bilinearly on the primary grid when their scales match.

| Program and PS lines | Inputs and computation |
| --- | --- |
| badge_clc_diffusemetallerpch1masknorm 137-152, 709-710, 771-776 | Require [7].y (145932671). When [7].x (94634471) is on, sample t17 (2165207588) at UV0, use its alpha as w and min(rgb, 0.75) as C. Otherwise w is t16.r (70589296) at [4].xy (734603102), C is [0] (1661209993). D = C w, F = lerp([1], [2], w), A from t22.a. |
| badge_clc_2metaldiffuselerpch1 138-155, 717-718, 789-794 | [9].x off. w as in the separate-mask path above, v from t17.r (1944199385) at [5].zw (4223801439). D = [0] w v, F = lerp([1], lerp([2], [3], w), v), A from t23.a. The reader skips the type-0 float4 at [1] (2764571043), so retain it as for the other F0 vectors. |
| badge_ch1difnormglossao_rtint 135-159, 723, 802-814 | [9].y off, [9].z on. With [9].x on use t16 RGB clamped to [0.02, 0.75] and w = t16.a. Otherwise w = t17.r and D = [0] w. F = lerp([1] times [2], [3], w). A from t23.a. |
| dnu_badge_ch1difnormglossao 134-156, 799-811 | [9].xy off, [9].z on. w = t17.r, D = [0], F = lerp([1], [2] times [3], w). A from t23.a. |
| badge_metal_ch1normalglossopacitylocalao 134-149, 712-713, 790-794 | [7].x off. D = 0, F = [1] times [2]. When [7].y is set interpolate from [0] to F with t16.r. A from t22.a. |

The last three use 2837404023 for the red mask, 1711498804 for its
scale, 259058124 for the tint map switch and 1898331831 for the F0
lerp switch. The two CLC F0 endpoints are 530277512 and 2434032491.
RTint multiplies the low endpoint by tint 237580586, while DNU and
local AO multiply the high one.

### Grilles, stitching, fasteners and labels

| Program and PS lines | Inputs and computation |
| --- | --- |
| int_grille 110-111, 131-147 | [4].x (1955064695) on, t16.a at [2].xy. This sets the RGB ceiling to one. With [4].y (2560295535) on use D = 0, F = [1]. Otherwise D = [0], F = 0.04. |
| ext_grille 136-144, 187-200, 795-800 | Same switches in reverse order, t20.a. [3].x (1230746363) rotates UV1 around (0.5, 0.5) before tiling. All 46 angles are -360 degrees. Accept only whole turns. Before weather, cap F at A and use min(D A, A). Both grille programs use 4111874494 and 2475239088 for the two colours, 4192733069 and 2485952580 for normal and scale. |
| int_ch1_normopacity 116-117, 137-139, 155-157, 1071-1072 | [5].y on. A = t16.a at [3].xy. D = [0] (1472405926), F = [1] times [2] (237580586, 2475239088). |
| int_ch1_dualsurface_simple 121-130, 182-186, 193-194, 218-223 | [9].w on. A = t16.r at [6].zw, w = t18.r (1362743256) at [5].xy (574333161). D = [1], or lerp([0], [1], w) with [8].x (1457362472). F = [3] times [4] (530277512, 3222774398), interpolated from [2] with w if [8].z. |
| ch1diffnormglossalpha 169-180, 191-195, 208-220, 861-876, 889-893 | [17].x on, [15].yzw off and black t27. [15].x on selects t17 at [8].xy. D = clamp(rgb, 0.02, 0.75) times [0] (524203945), A = t17.a. Otherwise D = [1], A = t16.r at [8].zw. F = [3] times [4]. |
| int_ch2diffnormglossalpha 118-126, 153-162, 200-206 | [9].x (2680666280) on, [7].xzw (1873099624, 1870714593, 582772019) off. A = t16.r at [5].xy (2964886654, 3436818853). D = [0] (4015836681), F = [3] times [4]. |

Both diffnormglossalpha programs have the same F0 inputs 237580586
and 530277512. The separate red opacity texture is 1770825295.
On HON_TrophyTruck_15, clc_metalch2normalch1mask PS 892-896
does establish t16.r at UV0. Its second specular lobe, however,
uses UV1 local AO, scene state and a separate tint and mix
(803-804, 820-832, 1850-1862). Leave it out pending a derivation
of the combined base response. Neither paint program nor rotatingfan
enters this route.

### Native sheets and UV precision

The CRX Mugen's symbols|enginebay_a has one triangle spanning
0.99583252 periods in U, or 2,039.46 texels. Adding the two
fourth-mip filter taps and rounding out to complete 32-texel blocks
exceeds 2,048 for this placement even before merging islands. So
splitting the list into smaller groups does not fix it. Instead use
one unscaled 2,048-square period. The 36 triangles need 66 local
vertices. The existing hood liner and embossed symbols keep their
own atlas. This adds 5,570,688 DDS bytes on this car.

The colour and depth samplers both take the regular 2D address
settings in decal_shaders._parameters and lamp_shaders._ss_recs. This is
the same wrap addressing used by decals._find_wrapped_regions.
For oversized crops and for repeated UV1 crops whose area reaches
a full source period, use the source sheet directly if power-of-two,
large enough for the last mip block and within fh4.SIZE. Subtract
the nearest integer to each triangle's box centre on each axis.
Include those integer translations in the vertex key.

Check each translated corner's actual float16 error in texels.
If any error exceeds half a texel, use fh4.tiled_uv on the mesh
with one clipping cell spanning 2 times 2048 divided by the sheet
dimension in each axis. This number is an even integer. Recentring
each cell therefore only translates samples by whole periods. For
width W, the final U range is [-2048/W, 2048/W]. Float16 spacing
just below 1 is 1/2048, so each sample rounds by at most 0.5/W.
V follows the same rule. The helper interpolates positions and
normals barycentrically and triangulates each clipped polygon.
For example, the Sport Quattro's 256 by 128 meshes use scales
60 and 50. Its 20 bay and 55 liner triangles become 40 and 155.

If a combined crop atlas no longer fits, halve its draw list
recursively and pack each half. Only full periods use their own
wrapping pages. Every page uses the same private full-entry MACO,
s9 and s12 binding rules and cutout programs. It goes through the
existing seam and local-index reservation and the same entry retry.

### Paired roster inventory

Use stock player ZIPs at ef2947f8. The local baseline in
`out/before.jsonl` and the paired extraction in `out/final.jsonl`
both cover 759 cars and 7,482 eligible source draws. Check each
previously accepted source by assembly, material, shader, source
triangles, compact vertices, crop count and peak alpha. No losses
or count differences on the original 466 cars. 154 cars gain
artwork, 15 for the first time. Counts precede donor availability
and entry budget checks.

Each car can have several shaders sharing one DDS. To make the byte
columns additive, `out/vfinal.py` packs the car with each successive
alphabetical prefix of its accepted programs, retaining original draw
order. Charge the difference from the preceding prefix to that
program. These marginal costs include packing and padding and can
move between rows when another shader joins an atlas. The All row
is the actual sum of the final packed DDS sizes including headers.
T counts source triangles and emitted T includes UV splits.

| Program | Before cars | Draws | T | DDS bytes | After cars | Draws | T | Emitted T | DDS bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| All | 466 | 1,842 | 35,631 | 510,478,528 | 481 | 2,068 | 55,443 | 58,777 | 552,558,976 |
| badge_ch1difgloss | 26 | 36 | 635 | 13,255,168 | 26 | 36 | 635 | 635 | 13,255,168 |
| badge_ch1difnormglossao | 15 | 17 | 550 | 5,137,280 | 15 | 17 | 550 | 550 | 5,137,280 |
| badge_ch1difnormglossao_rtint | 0 | 0 | 0 | 0 | 2 | 2 | 86 | 86 | 435,456 |
| badge_clc_2metaldiffuselerpch1 | 0 | 0 | 0 | 0 | 1 | 1 | 2 | 2 | 696,448 |
| badge_clc_diffusemetallerpch1masknorm | 0 | 0 | 0 | 0 | 13 | 14 | 560 | 560 | 6,050,816 |
| badge_metal_ch1normalglossopacitylocalao | 0 | 0 | 0 | 0 | 2 | 2 | 22 | 22 | 522,496 |
| badge_simplemetal | 24 | 26 | 359 | 13,711,360 | 24 | 26 | 359 | 359 | 13,014,784 |
| ch1diffnormglossalpha | 0 | 0 | 0 | 0 | 58 | 99 | 3,595 | 3,595 | 18,937,600 |
| ch1diffnormglossalphaemissive | 51 | 96 | 1,685 | 17,593,408 | 51 | 96 | 1,685 | 1,685 | 17,918,016 |
| dnu_badge_ch1difnormglossao | 0 | 0 | 0 | 0 | 1 | 2 | 12 | 12 | 696,448 |
| ext_grille | 0 | 0 | 0 | 0 | 43 | 46 | 8,939 | 10,051 | 2,486,528 |
| int_ch1_dualsurface_diffuse | 89 | 163 | 3,351 | 30,320,384 | 89 | 163 | 3,351 | 3,351 | 28,861,056 |
| int_ch1_dualsurface_simple | 0 | 0 | 0 | 0 | 7 | 8 | 188 | 188 | 4,439,424 |
| int_ch1_normdiffuseopacity | 296 | 737 | 12,901 | 145,235,136 | 296 | 737 | 12,901 | 12,901 | 145,057,600 |
| int_ch1_normopacity | 0 | 0 | 0 | 0 | 10 | 11 | 746 | 866 | 1,246,656 |
| int_ch1diffnormglossalpha | 77 | 109 | 1,720 | 52,380,416 | 77 | 109 | 1,720 | 1,720 | 50,965,504 |
| int_ch1diffusemap | 36 | 48 | 574 | 15,994,112 | 36 | 48 | 574 | 574 | 15,558,784 |
| int_ch2diffnormglossalpha | 0 | 0 | 0 | 0 | 5 | 5 | 28 | 28 | 435,840 |
| int_grille | 0 | 0 | 0 | 0 | 31 | 35 | 5,598 | 7,700 | 2,354,560 |
| int_m_ch1normglossalphaemissive | 7 | 10 | 194 | 435,328 | 7 | 10 | 194 | 194 | 435,328 |
| int_symbols | 307 | 530 | 11,770 | 205,458,752 | 307 | 531 | 11,806 | 11,806 | 211,942,976 |
| m_ch1normglossalphaemissive | 42 | 68 | 1,780 | 10,609,024 | 42 | 68 | 1,780 | 1,780 | 11,762,048 |
| w_int_symbols | 1 | 2 | 112 | 348,160 | 1 | 2 | 112 | 112 | 348,160 |

The 226 new draws have 19,812 source triangles. Splitting 17
draws adds 3,334 triangles. The 23,146 emitted triangles include
8,559 enginebay, 6,462 trunkliner, 3,271 hoodliner, 2,627 trunkbay
and 2,227 engine. The net DDS increase is 42,080,448 bytes. 45,091
new vertices at 32 bytes plus both index lists add 1,720,664 bytes
before seams, variants, resource headers and alignment.

All 81 grille sources and all 21 badge sources in the requested
programs are present. Apart from the Honda layered shader above,
the Jeep DeBerti Wrangler's four trunkbay blackHole triangles have
a decodable circle mask but no opaque draw on the same eligible
model. They cannot claim a bay on their own. On the Jarama both screw_015_tarnished
crops (four engine and eight trunkliner triangles) have maximum
alpha zero and stay out.

### Paired builds and panel removal

Build the same stock selections on ef2947f8 and with the new paths
using `fh4 fleet --jobs 1`. The first seven rows use the default
template 266 in `out/before` and `out/after`. The last two repeat
with `--legacy-host` in `out/legacy-before` and `out/legacy-after`.
Sizes are the aligned kind 0 entries. The triangle counts include
the panel geometry once and exclude its merged duplicate.

| Car | Artwork T before | After | Bytes before | After |
| --- | ---: | ---: | ---: | ---: |
| ALF_Giulia_16 | 50 | 67 | 11,251,712 | 11,251,712 |
| BMW_M3E92_08 | 43 | 57 | 9,969,664 | 9,969,664 |
| ast_vulcan_16 | 250 | 638 | 11,603,968 | 11,624,448 |
| HON_CRXMugen_84 | 49 | 85 | 14,671,872 | 20,254,720 |
| AUD_2_SportQuattro_86 | 2 | 197 | 9,211,904 | 9,334,784 |
| CHE_HooniganNova_72 | 32 | 257 | 9,555,968 | 10,285,056 |
| MAZ_RX7_97 | 0 | 0 | 8,798,208 | 8,798,208 |
| ALF_Giulia_16 legacy | 50 | 67 | 11,280,384 | 11,284,480 |
| HON_CRXMugen_84 legacy | 49 | 85 | 14,712,832 | 20,295,680 |

All 18 archives had zero lint problems and all 18 packages passed
`dsfcar.validate`. Kinds 1 and 2 and the garage DDS matched byte for
byte on all nine pairs. The RX-7's full entry also matched. In
`out/check.py`, resolve the new materials through MODL, SBMC and
VXCK. All use mask 4, stride 32, the six full colour and two depth
programs and the expected s9 owner. The absolute vertex indices of
each merged draw set match the individual panels as a multiset.
The highest local artwork index was 942 on the Vulcan. Legacy
templates 196 and 184 kept the same triangle totals as template 266.

Run `render_compare diff --jobs 1` with the FH4 scene and report
adapter used above. The merged host-free comparison in `out/rc/art`
has six changed cars rendering alike and one unchanged control.
Both legacy pairs in `out/rc/legacy` render alike. The view callback
also compared RGB and alpha directly on the five exterior views
and cockpit across their lighting modes. All 96 host-free and 32
legacy image pairs have zero differing pixels.

In `out/open_bay.py`, draw the individual mask 4 panels excluding
roles 4 and 5 with physical palette 0. At 1200 by 850 with the same
47 degree horizontal field of view, the six changed cars in table
order differ at 499, 740, 947, 3,813, 1,712 and 2,032 pixels.
`out/zoom.py` uses a closer view of each detail. In particular the
Vulcan adds markings on the suspension, and the Nova adds the mesh
around the air filter. These are offline renders.

For the game check use `run-series.ps1 -Remote ocean -Packages`
(headless Wine and DXVK). Assign IDs 304 through 310 in table order.
Drive 310 and request each subject separately as a parked copy.
The probe logs `removeAllPanels ok` for both vehicles before the
fixed views. The parked models report both interior and exterior
LODs unloaded, so these views exercise the full entry. Compare
the following `observe` frames under the local run root.

| Before run | After run | Frames before / after | Visible change |
| --- | --- | --- | --- |
| ocean-20261226-222727 | ocean-20261226-224308 | 49 / 49 | Giulia green cloverleaf on the white triangle |
| ocean-20261226-222727 | ocean-20261226-224308 | 109 / 109 | BMW tricolour M beside V8 |
| ocean-20261226-223532 | ocean-20261226-224309 | 34 / 33 | CRX battery, cap and front crossmember labels |
| ocean-20261226-223532 | ocean-20261226-224309 | 68 / 67 | Sport quattro mesh below the windscreen |

## Rigid liner hardware (#1148, confirmed static)

The modelbin gives the transform for the closed-car draw. Its flattened
skeleton cannot decide who owns the draw as a lid opens. For example the
M4 GTS liner and the upper half of its gas spring have different parents
in the [scene hierarchy](fh4-skeleton.md). Their common name prefix hid
a 5,410-triangle liner from the direct-bone filter.

### Proving ownership

Start with the same stock exterior, SLOD, material, skinning and pass
checks as the direct draws. Resolve the attachment path through the FH4
library index to the ZIP containing that model. Use the unique
`scene/*_skeleton.gr2` and the matching pair of `Animations/hood_open`,
`hood_close` or `trunk_open`, `trunk_close` GR2 files. Read FileInfo +120,
Animation +20 and the 60-byte transform track records at TrackGroup +20
through `fh4_aero._read_clip`. Decode all three curves, including the
quaternion at +20, with the same basis as the scene. Require positive
duration and varying orientation controls for the lid in both directions.
A missing file, unreadable curve, absent parent or wrong assembly fails
closed. Read the compressed skeleton only for candidates without a track.

A GR2 bone without a local track keeps its bind matrix. Let W be the
world transform and C the ordered product of all local binds from the
rigid owner to the draw. Then W_draw(t) = W_owner(t) C, so multiplying
by the inverse bind cancels C for the whole clip. Conjugation by the
common art basis preserves equality. No sampled angle or position
tolerance is needed. Reject even a constant track on the chain, since
it could override the local bind. A moving child does not move its parent.

For a bonnet use the path `GrannyRootBone / root / root_boneHood`.
The path and all links below it must be untracked in both directions
except for `boneHood` itself. A liner below that lid follows role 4.
A foot on the fixed branch follows chassis 38. The equivalent boot
path uses `root_boneTrunk`, `boneTrunk` and role 5. A direct root draw
requires every component of the mesh to identify itself as the
matching liner's hinge base. This covers the Corsa's combined left
and right feet. Its four moving arms are on separate strut bones.
Use distinct mount groups so the feet cannot claim either driving
bay or the lid. A missing DSF panel never redirects a liner to 38.

### Stock inventory

Read all 759 player scenes via `_player_scene` and `stock`. Keep
attachment and mesh LOD bit 1 and exterior draw bit 1. Record every
material-bearing liner draw with "strut" in its modelbin bone name,
including both opaque and artwork passes. The 310 cars comprise
212 with bonnet draws and 212 with boot draws, with 114 in common.
The other 449 have no such draws. There are 438 stock attachments.
The inspection tables in `out/roster.jsonl` include the complete
parent chain and variation of the control arrays per available clip.
For this inventory count a directly varying track before an inherited
one. Count motion in either direction and include storage clips,
since the Countach has two boot strut bones under `root_boneStorage`.
They explain the increase from 741 directly driven boot bones in the
opening-only audit to 743 here. The converter cannot admit either
under the required boot path.

| Liner | Opaque draws | Opaque triangles | Artwork draws | Artwork triangles | Direct motion | Inherited motion |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Bonnet | 906 | 129,319 | 48 | 5,084 | 744 of 767 | 11 |
| Boot | 1,069 | 136,074 | 11 | 256 | 743 of 759 | 11 |

The 1,487 directly moving and 22 indirectly moving bindings contain
259,540 and 3,917 triangles respectively. Seven more bindings (770
triangles) lack proof. The Rebel and Bronco have unresolved bone
names, the Gallardo lacks the matching clips, and the LM002 and
Viper have branches outside the required bay. None can qualify.

Of the ten remaining strut-bone bindings, seven are recoverable.
Two pieces on JAG_XKRSGT_15 follow the bonnet but are the upper arms
of articulated links. Their lower arms inherit independent motion.
Require every lid mesh component (separated by `|`) to have the
matching liner stem before the first underscore. This distinguishes
`hoodLiner_a_LODS` from `hoodLinerHingeUpperL_a_LODS` and
`hoodLinerStrutUpperR_a_LODS` even when all three have the bonnet
delta. Leaving half a link attached would expose its free end.

For a chassis foot, require an edge of a source triangle to pierce
an opaque root bay triangle, or conversely. Cull disjoint boxes,
then use the existing two-sided Moller-Trumbore ray test with the
edge itself as direction, so its endpoint has parameter 1. There
is no gap allowance. The Chevrolet 150 Utility Sedan's 168 triangles
on `boneTargetHoodLinerStrutLower` overlap the bay box in all three
axes but have zero triangle intersections with either bay. The arm
they meet is omitted. The two NSXs open their boots over the engine
and have a shared SLOD/LOD0 engine bay. Use that surface as evidence
even though it stays on the driving path.

For an independent check, `out/contact_test.py` tests all triangle
pairs on the seven candidate cars in both directions, counting each
intersecting pair once. The table counts intersections with the
bonnet skin for the liner and the engine bay for the feet.
`out/evidence.py` evaluated the world delta in art space conjugated
by B at eleven evenly spaced times including both endpoints in
each available opening and closing clip. The last column is the
largest absolute matrix element of the difference from the proposed
owner. This measures float32 bind precision and plays no part in
selection.

| Car | Stock attachment | GR2 bone | Role | Triangles | Intersections | Max difference |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| BMW_M4GTS_16 | 79 hoodliner | boneHoodStrutUpperAim | 4 | 5,410 | 140 | 2.32e-7 |
| HOL_MonaroGTS_73 | 75 hoodliner | strutL_front_pivot_lower, strutR_front_pivot_lower | 38 | 130 + 130 | 18 + 18 | 1.45e-7 |
| HON_NSXR_05 | 51 trunkliner | boneTrunkStrutLower, boneTrunkStrutLower001 | 38 | 53 + 53 | 98 + 100 | 3.21e-7 |
| HON_NSXRGT_05 | 21 trunkliner | boneTrunkStrutLower, boneTrunkStrutLower001 | 38 | 53 + 53 | 98 + 100 | 1.99e-7 |
| VAU_CorsaVXR_16 | 82 hoodliner | root | 38 | 680 | 32 | 0 |

This adds 5,882 triangles on strut-named bones plus 680 on root.
The Corsa's root draw is outside the strut-bone totals. All 5,340
artwork triangles in the inventory follow articulated chains and
stay out. [#1148](https://github.com/xob0t/driversf-forza/issues/1148#issuecomment-8095307341)
remains open. None of the 150 vanilla hierarchies has a controller
that can keep both endpoints of a telescopic strut aligned as a
damage joint moves or detaches.

<details>
<summary>Complete stock strut-bone inventory by car and attachment</summary>

The number after each car is the zero-based index in `stock(scene)`.
H and T mean `hoodliner_a__slod` and `trunkliner_a__slod`.
H0 and T0 mean `hoodliner_a` and `trunkliner_a`. TB means
`trunkliner_b__slod`. Counts are opaque triangles plus artwork
where present. Identical rows share one line. Unmarked bones have
direct motion, I indicates inherited motion and U indicates missing
or mismatched evidence. X indicates excluded links or unsupported
targets. The only accepted strut bones have a role suffix.

| Player and attachment | Model | Bone, triangles and disposition |
| --- | --- | --- |
| `ACU_IntegraR_01 #55` | T | `boneAimStrutLowerRR 28`, `boneAimStrutLowerRR001 28`, `boneAimStrutUpperRR 48`, `boneAimStrutUpperRR001 48` |
| `ACU_RSXTypeS_02 #42` | T | `bone_trunkStrutLower_L 114`, `bone_trunkStrutLower_R 114`, `bone_trunkStrutUpper_L 162`, `bone_trunkStrutUpper_R 162` |
| `AH_Sprite_58 #55` | H | `boneHoodLinerStrutLower 212`, `boneHoodLinerStrutUpper 64` |
| `ALF_155_92 #15` | T | `boneStrutLowerC_001 224`, `boneStrutLower_001 56 I`, `boneStrutLower_002 56`, `boneStrutUpperC_001 392` |
| `ALF_4C_14 #34` | T | `bone_strut 376` |
| `ALF_Giulia_16 #76`, `ALF_Giulia_HE_16 #74` | H | `boneAimStrutLowerLR 138`, `boneAimStrutLowerRR 138`, `boneAimStrutUpperLR 70`, `boneAimStrutUpperRRw 70` |
| `ALF_Stelvio_18 #18` | T | `boneAimStrutLowerLR 180`, `boneAimStrutLowerRR 180`, `boneAimStrutUpperLR 133`, `boneAimStrutUpperRR 132` |
| `ALF_Stelvio_18 #72` | H | `boneAimStrutLowerLF 120`, `boneAimStrutLowerRF 120`, `boneAimStrutUpperLF 30`, `boneAimStrutUpperRF 30` |
| `AMC_Hornet_74 #69` | H | `boneHoodLinerStrut 1728` |
| `AMC_Rebel_70 #52` | T | `boneTrunkStrutUpperAim 60` |
| `AMC_Rebel_70 #77` | H | `boneAimStrutUpperL 80 U`, `boneStrutLowerL 80` |
| `ASC_KZ1R_12 #23` | T | `boneTrunkLinerStrutLower 436`, `boneTrunkLinerStrutUpper 352` |
| `AST_DB11_17 #68`, `AST_DB11_RETAIL_17 #69` | H | `boneHoodLinerstrutLowerL 22`, `boneHoodLinerstrutLowerL_001 108`, `boneHoodLinerstrutLowerL_002 108`, `boneHoodLinerstrutLowerR 22`, `boneHoodLinerstrutLowerR_001 108`, `boneHoodLinerstrutLowerR_002 108`, `boneHoodLinerstrutUpperL 92`, `boneHoodLinerstrutUpperR 92` |
| `AST_DBS_09 #16` | T | `boneAimStrutLowerLR 90`, `boneAimStrutLowerRR 90`, `boneAimStrutUpperLR 42`, `boneAimStrutUpperRR 42` |
| `AST_DBS_09 #44` | H | `boneAimStrutLowerLF 304`, `boneAimStrutLowerRF 302`, `boneAimStrutUpperLF 135`, `boneAimStrutUpperRF 133` |
| `AST_DBSSuperleggera_19 #55` | H | `boneHoodLinerStrutLower 184`, `boneHoodLinerStrutLower_01 168` |
| `AST_One77_10 #69`, `FER_F12_13 #70` | H | `bone_hoodStrutLower_L 228`, `bone_hoodStrutLower_R 228`, `bone_hoodStrutUpper_L 133`, `bone_hoodStrutUpper_R 133` |
| `AST_V12Vantages_14 #22` | T | `boneTrunkStrutLowerAimL 42`, `boneTrunkStrutLowerAimR 42`, `boneTrunkStrutUpperAimL 60`, `boneTrunkStrutUpperAimR 60` |
| `AST_V12Vantages_14 #77` | H | `boneHoodStrutLowerAimL 42`, `boneHoodStrutLowerAimR 42`, `boneHoodStrutUpperAimL 42`, `boneHoodStrutUpperAimR 42` |
| `AST_VanquishZagato_18 #65` | T | `boneTrunklinerStrutLowerAimL 62`, `boneTrunklinerStrutLowerAimR 62`, `boneTrunklinerStrutUpperAimL 126`, `boneTrunklinerStrutUpperAimR 126` |
| `AST_VanquishZagato_18 #71` | H0 | `boneHoodStrutLowerL001 186`, `boneHoodStrutLowerR001 186`, `boneHoodStrutUpperL002 312`, `boneHoodStrutUpperR002 312` |
| `AST_VanquishZagato_18 #72` | H | `boneHoodStrutLowerLAim 62`, `boneHoodStrutLowerRAim 126`, `boneHoodStrutUpperLAim 126`, `boneHoodStrutUpperRAim 62` |
| `AST_Vantage_18 #53` | T | `boneTrunkLinerStrutLowerL 80`, `boneTrunkLinerStrutLowerR 80`, `boneTrunkLinerStrutUpperL 88`, `boneTrunkLinerStrutUpperR 88`, `boneTrunkStrutLowerL 116`, `boneTrunkStrutLowerR 116`, `boneTrunkStrutUpperL 232`, `boneTrunkStrutUpperR 232` |
| `AST_Vantage_18 #66` | H | `boneHoodLinerStrutLowerL 0+112`, `boneHoodLinerStrutLowerR 0+112`, `boneHoodLinerStrutUpper 0+168`, `boneHoodLinerStrutUpperL 0+168`, `boneHoodStrutLowerL 66`, `boneHoodStrutLowerR 66`, `boneHoodStrutUpperL 148`, `boneHoodStrutUpperR 148` |
| `AST_VantageGT12_16 #89` | H | `boneTrunkStrutLowerAimL 42`, `boneTrunkStrutLowerAimR 42`, `boneTrunkStrutUpperAimL 60`, `boneTrunkStrutUpperAimR 60` |
| `ast_vulcan_16 #68`, `AST_Vulcan_HE_16 #68`, `AST_VulcanAMRPro_19 #73` | H | `hoodLiner_bonestrutLower 116`, `hoodLiner_bonestrutUpper 232` |
| `ATS_GT_18 #27` | T | `boneAim_trunkLinerStrutLowerL_a_LODS 138`, `boneAim_trunkLinerStrutLowerR_a_LODS 138`, `boneAim_trunkLinerStrutUpperL_a_LODS 38`, `boneAim_trunkLinerStrutUpperR_a_LODS 38` |
| `aud_r8v10plus_16 #28` | T | `boneAimStrutLowerRR 58`, `boneAimStrutUpperLR 34`, `boneAimStrutUpperRR 34` |
| `aud_r8v10plus_16 #33` | T0 | `boneAimStrutLowerLR 58` |
| `aud_r8v10plus_16 #70` | H | `boneAimStrutLowerLF 122`, `boneAimStrutLowerRF 122`, `boneAimStrutUpperLF 68`, `boneAimStrutUpperRF 68` |
| `AUD_RS2_95 #67` | T | `bone_trunkStrutLowerL 252`, `bone_trunkStrutLowerR 252`, `bone_trunkStrutUpperL 300`, `bone_trunkStrutUpperR 300` |
| `AUD_RS2_95 #82` | H | `bone_hoodStrutLower 42`, `bone_hoodStrutUpper 48` |
| `AUD_RS4_01 #0` | T | `boneAimStrutLowerLR 43`, `boneAimStrutLowerRR 43`, `boneAimStrutUpperLR 22`, `boneAimStrutUpperRR 22` |
| `AUD_RS4_01 #85` | H | `boneStrutLowerL 132`, `boneStrutUpperL 228` |
| `AUD_RS4Avant_13 #1` | T0 | `trunkLiner_boneStrutLowerL 108`, `trunkLiner_boneStrutLowerR 108`, `trunkLiner_boneStrutUpperL 228`, `trunkLiner_boneStrutUpperR 228` |
| `AUD_RS4Avant_13 #82` | H0 | `hoodLiner_boneStrutLowerRR 108`, `hoodLiner_boneStrutUpperRR 228` |
| `AUD_RS6_03 #39` | T | `boneStrutLower 48`, `boneStrutUpper 32` |
| `AUD_RS6_03 #87` | H | `boneHoodStrutLowerAim 60`, `boneHoodStrutUpperAim 42` |
| `AUD_RS6_15 #35` | T | `boneTrunkStrutLowerAimL 182`, `boneTrunkStrutLowerAimR 206`, `boneTrunkStrutUpperAimL 74`, `boneTrunkStrutUpperAimR 92` |
| `AUD_RS6_15 #82` | H | `boneHoodStrutLowerAimL 58`, `boneHoodStrutLowerAimR 58`, `boneHoodStrutUpperAimL 98`, `boneHoodStrutUpperAimRR 98` |
| `AUD_RS7_13 #40` | T0 | `boneAimStrutR 452` |
| `AUD_S1_15 #45` | T | `boneTrunk_strutLowerL 60`, `boneTrunk_strutLowerR 60`, `boneTrunk_strutUpperL 64`, `boneTrunk_strutUpperR 64` |
| `AUD_S1_15 #64` | H | `boneHood_strutBottomL 64`, `boneHood_strutBottomR 64`, `boneHood_strutTopL 82`, `boneHood_strutTopR 82` |
| `AUD_TTS_15 #20` | T | `boneStrutLowerLF 112`, `boneStrutLowerRF 112`, `boneStrutUpperLF 238`, `boneStrutUpperRF 238` |
| `AUD_TTS_15 #67` | H | `bone_StrutLowerLF 112`, `bone_StrutLowerRF 112`, `bone_StrutUpperLF 40`, `bone_StrutUpperRF 40` |
| `AUS_FX4_64 #51`, `AUS_FX4_Stories_64 #50` | T | `boneTrunkLinerStrutLowerL 122`, `boneTrunkLinerStrutLowerR 122`, `boneTrunkLinerStrutUpperL 70`, `boneTrunkLinerStrutUpperR 70` |
| `BEN_8Litre_31 #34` | T | `boneTrunkLinerStrutLowerL 103`, `boneTrunkLinerStrutLowerR 103`, `boneTrunkLinerStrutUpperL 64`, `boneTrunkLinerStrutUpperR 64` |
| `ben_bentayga_16 #107` | H | `hoodLiner_bonestrutLower 272` |
| `ben_bentayga_16 #61` | T | `trunkLiner_bonestrutLower 168` |
| `BEN_Blower_31 #54` | H0 | `boneHoodLinerStrutLowerL 232+20`, `boneHoodLinerStrutLowerR 232+20`, `boneHoodLinerStrutUpperL 232+20`, `boneHoodLinerStrutUpperR 232+20` |
| `BEN_ContinentalGTS_13 #64`, `BEN_ContinentalGTS_HE_13 #64`, `BEN_ContinentalSS_17 #18` | T | `boneStrutLowerLR 134`, `boneStrutLowerRR 134`, `boneStrutUpperLF 228`, `boneStrutUpperRF 228` |
| `BEN_ContinentalGTS_13 #80`, `BEN_ContinentalGTS_HE_13 #80` | H0 | `boneStrutLowerppRR002 137`, `boneStrutUpperppRR002 22`, `bonestrutUpperLd_a_LODS001 50`, `bonestrutUpperRd_a_LODS001 50` |
| `BEN_ContinentalGTS_13 #81`, `BEN_ContinentalGTS_HE_13 #81` | H | `boneStrutLowerLR_a 134`, `boneStrutLowerLR_b 134`, `boneStrutLowerRR_a 134`, `boneStrutLowerRR_b 134`, `boneStrutLowerppRR001p001 137`, `boneStrutUpperLR_a 228`, `boneStrutUpperLR_b 228`, `boneStrutUpperRR_a 228`, `boneStrutUpperRR_b 228`, `boneStrutUpperppRR001 22`, `bonestrutLowerLd_a_LODS002 34`, `bonestrutLowerRd_a_LODS002 34` |
| `BEN_ContinentalSS_17 #68` | H | `boneStrutLowerLR_a 134`, `boneStrutLowerLR_b 134`, `boneStrutLowerRR_a 134`, `boneStrutLowerRR_b 134`, `boneStrutLowerppRR001p001 137`, `boneStrutLowerppRR002 137`, `boneStrutUpperLR_a 228`, `boneStrutUpperLR_b 228`, `boneStrutUpperRR_a 228`, `boneStrutUpperRR_b 228`, `boneStrutUpperppRR001 22`, `boneStrutUpperppRR002 22`, `bonestrutLowerLd_a_LODS002 38`, `bonestrutLowerRd_a_LODS002 34`, `bonestrutUpperLd_a_LODS001 50`, `bonestrutUpperRd_a_LODS001 50` |
| `BEN_TurboR_92 #80` | H | `boneHoodStrut001 208`, `boneHoodStrut003 56`, `boneHoodStrut004 3472`, `boneHoodStrutUpper 308`, `boneHoodStrutlower 280 I` |
| `BMW_850CSi_96 #60` | T | `boneAimStrutLowerLR_001 136`, `boneAimStrutLowerRR_002 136`, `boneAimStrutUpperLR_001 96`, `boneAimStrutUpperRR_002 96` |
| `BMW_850CSi_96 #81` | H | `boneHoodAimStrutLowerLR 228`, `boneHoodAimStrutLowerRR 228`, `boneHoodAimStrutUpperLF 133`, `boneHoodAimStrutUpperRF 133` |
| `BMW_i8Roadster_19 #61` | H | `boneTargetHoodLinerStrutLower 304`, `boneTargetHoodLinerStrutUpper 304` |
| `BMW_i8Roadster_19 #67`, `FER_812Superfast_18 #39` | T | `boneTrunkStrutLowerL 210`, `boneTrunkStrutLowerR 210`, `boneTrunkStrutUpperL 356`, `boneTrunkStrutUpperR 356` |
| `BMW_M3E92_08 #22`, `BMW_M3GTS_10 #70` | H | `boneAimStrutLowerLF_001 212`, `boneAimStrutLowerRF_001 212`, `boneAimStrutUpperLF_001 140`, `boneAimStrutUpperRF_001 140`, `boneHoodLinerStrutUpperR 32` |
| `BMW_M3E92_08 #47`, `BMW_M3GTS_10 #44` | T | `boneAimStrutLowerLR 224`, `boneAimStrutLowerRR 224`, `boneAimStrutUpperLR 128`, `boneAimStrutUpperRR 128` |
| `BMW_M3GTR_05 #29` | T | `boneAimTrunkStrutLowerL 110`, `boneAimTrunkStrutLowerR 110`, `boneAimTrunkStrutUpperL 68`, `boneAimTrunkStrutUpperR 68` |
| `BMW_M3GTR_05 #72` | H | `boneHoodStrutLowerL 28`, `boneHoodStrutLowerR 28`, `boneHoodStrutUpperL 182`, `boneHoodStrutUpperR 182` |
| `BMW_M4_14 #85` | H | `boneHoodStrutUpperAimL 100`, `boneHoodStrutUpperAimM 18`, `boneHoodStrutUpperAimR 122`, `boneHoodStrutlowerAimL 56`, `boneHoodStrutlowerAimR 56` |
| `BMW_M4GTS_16 #79` | H | `boneHoodStrutLower 144`, `boneHoodStrutUpper 184`, `boneHoodStrutUpperAim 5410 role 4` |
| `BMW_M5_09 #74` | H | `boneTargetHoodLinerStrutUpper001 88`, `boneTargetHoodLinerStrutUpper002 152` |
| `BMW_M5_95 #80` | H | `boneHoodStrutLowerLook 39`, `boneHoodStrutLowerLookR 39`, `boneHoodStrutUpperLook 70`, `boneHoodStrutUpperLookR 70` |
| `BMW_M5E28_88 #73`, `BMW_M5E28_HE_88 #76` | H | `strutLowerL_constraint 22`, `strutLowerR_constraint 22`, `strutUpperL_constraint 38`, `strutUpperR_constraint 38` |
| `bmw_x6m_16 #15` | T | `bone_hoodStrutLower 174`, `bone_hoodStrutUpper 332` |
| `BMW_Z4_19 #15` | T | `boneTargetTrunkLinerStrutLowerL 166`, `boneTargetTrunkLinerStrutLowerR 76`, `boneTargetTrunkLinerStrutUpperL 92`, `boneTargetTrunkLinerStrutUpperR 92` |
| `BMW_Z4_19 #41` | H | `boneHoodStrutLowerL 210`, `boneHoodStrutLowerR 210`, `boneHoodStrutUpperL 316`, `boneHoodStrutUpperR 316`, `boneTargetHoodLinerStrutLower 296`, `boneTargetHoodLinerStrutUpper 280` |
| `BMW_Z4MCoupe_08 #72` | H | `boneHoodLinerStrutLower 0+280`, `boneHoodLinerStrutUpper 0+312` |
| `BMW_Z8Bond_99 #44` | T | `boneAim_strutLower_001_L 82`, `boneAim_strutLower_001_R 82`, `boneAim_strutUpper_001_L 228`, `boneAim_strutUpper_001_R 228` |
| `BMW_Z8Bond_99 #62` | H | `hoodLiner_boneAimStrutLowerLF 58`, `hoodLiner_boneAimStrutLowerRF 58`, `hoodLiner_boneAimStrutUpperLF 204`, `hoodLiner_boneAimStrutUpperRF 204` |
| `BOW_NemesisEXR_12 #73` | T | `boneTrunkAimStrutLowerRR 312`, `boneTrunkAimStrutUpperRR 156` |
| `BOW_NemesisEXR_12 #75` | H | `boneHoodStrutLower 172`, `boneHoodStrutUpper 248` |
| `CAD_ATSV_16 #78` | H | `boneStrutLowerL 72`, `boneStrutLowerR 72`, `boneStrutUpperL 126`, `boneStrutUpperR 126` |
| `CAD_Escalade_12 #51` | T | `bone_StrutUpperC 34`, `bone_strutLowerL 58`, `bone_strutLowerR 58`, `bone_strutUpperL 34`, `bone_strutUpperR 34` |
| `CHE_150UtilitySedan_55 #64` | H | `boneHoodLinerStrutLower006 508`, `boneHoodLinerStrutUpper007 184`, `boneHoodLinerStrutUpper008 548`, `boneHoodLinerStrutUpper009 412`, `boneTargetHoodLinerStrutLower 168 X`, `boneTargetHoodLinerStrutUpper007 80` |
| `CHE_777_CorvetteFD_13 #75` | T | `boneTrunkLinerStrutL 188` |
| `CHE_Camaro1LE_18 #19`, `che_camarozl1_17 #48`, `CHE_CamaroZL1_RETAIL_17 #58` | T | `boneStrutLowerAim 136`, `boneStrutUppeAim 168` |
| `CHE_Camaro1LE_18 #36`, `che_camarozl1_17 #81`, `CHE_CamaroZL1_RETAIL_17 #81` | H | `boneHoodStrutLower 620`, `boneHoodStrutUpper 572` |
| `CHE_CamaroZ28_15 #7` | T | `bone_strutA 28`, `bone_strutB 28`, `bone_strutC 60`, `bone_strutD 60`, `bone_strutELower 46`, `bone_strutEUpper 130`, `bone_strutFLower 46`, `bone_strutFUpper 130` |
| `CHE_ChevelleBJ_70 #69` | H | `boneAimStrutL 176`, `boneAimStrutUpperRR 276`, `boneHoodStrutF 180`, `boneHoodStrutFLower 152`, `boneHoodStrutR 288` |
| `CHE_CorvetteZ06_15 #37`, `CHE_CorvetteZR1_19 #28` | T | `boneAimStrutLowerLR 55`, `boneAimStrutLowerRR 36`, `boneAimStrutUpperLR 44`, `boneAimStrutUpperRR 32` |
| `CHE_CorvetteZ06_15 #72` | H | `boneAimStrutLowerLF 228`, `boneAimStrutLowerRF 132`, `boneAimStrutUpperLF 132`, `boneAimStrutUpperRF 228` |
| `CHE_CorvetteZR1_09 #10`, `FOR_MustangGT500_13 #42`, `SHE_1000_12 #58` | T | `boneAimStrutLowerLR 228`, `boneAimStrutLowerRR 228`, `boneAimStrutUpperLR 133`, `boneAimStrutUpperRR 133` |
| `CHE_CorvetteZR1_09 #13`, `FOR_SVTRaptor_12 #74` | H | `boneAimStrutLowerL 228`, `boneAimStrutLowerR 228`, `boneAimStrutUpperL 133`, `boneAimStrutUpperR 133` |
| `CHE_CorvetteZR1_19 #72` | H | `boneHoodStrutLowerL 132`, `boneHoodStrutLowerR 132`, `boneHoodStrutUpperL 228`, `boneHoodStrutUpperR 228` |
| `CHE_HooniganBelair_55 #78` | H | `boneHoodLiner_strutLower 200`, `boneHoodLiner_strutUpper 456` |
| `CHE_HooniganNova_72 #86` | H | `boneHoodLinerStrutLower 504`, `boneHoodLinerStrutUpper 504` |
| `CHE_LUVHW_72 #50` | H | `boneHoodLinerStrut 0+164` |
| `CHE_NovaSS_66 #73` | H | `strutL_front_pivot_lower 270`, `strutL_front_pivot_upper 322+2`, `strutL_rear_pivot_upper 214`, `strutR_front_pivot_lower 270`, `strutR_front_pivot_upper 322+2`, `strutR_rear_pivot_upper 214` |
| `CIT_DS23_75 #81` | H | `boneHoodLiner_StrutLowerL_1 235`, `boneHoodLiner_StrutLowerL_2 219`, `boneHoodLiner_StrutLowerR_1 235`, `boneHoodLiner_StrutLowerR_2 219`, `boneTargetHoodLinerStrutUpper 188` |
| `DOD_43_ViperFD_06 #34` | T | `boneTrunkLinerStrut 426` |
| `DOD_ChallengerHellcat_15 #28`, `DOD_Demon_18 #6` | T | `boneStrutLowerLR_002 82`, `boneStrutLowerRR_003 82`, `boneStrutUpperLR_001 30`, `boneStrutUpperRR_002 30` |
| `DOD_ChargerDaytona_69 #4` | H | `boneHoodStrut001 620+12`, `boneHoodStrut002 500+8`, `boneHoodStrut003 40+4` |
| `DOD_ChargerRT_69 #73` | H | `bone_hood_strutA 660+8`, `bone_hood_strutB 40+4`, `bone_hood_strutC 618+12` |
| `dod_chargersrthellcat_15 #73` | H | `boneAimStrut_L_lower 40`, `boneAimStrut_L_upper 56`, `boneAimStrut_R_lower 40`, `boneAimStrut_R_upper 56` |
| `DOD_Durango_18 #50` | T | `boneTrunkLinerStrut001 96+208` |
| `DOD_ViperACR_16 #9`, `VIP_Viper_13 #27` | T | `boneStrutUpperL_a 74 I`, `boneStrutUpperL_a_lookAt 184`, `boneStrutUpperR_a 74 I`, `boneStrutUpperR_a_lookAt 184` |
| `DOD_ViperGTSACR_99 #31` | T0 | `boneAimStrutL_Lower 133`, `boneAimStrutL_Upper 228`, `boneAimStrutR_Lower 133`, `boneAimStrutR_Upper 228` |
| `FER_250GT_60 #15` | T | `bone_trunkstrutLower 36`, `bone_trunkstrutUpper 40` |
| `FER_250GT_60 #25` | H | `bone_hoodstrutLower 36+2`, `bone_hoodstrutUpper 40` |
| `FER_458Speciale_15 #21` | H | `bonehoodStrutLowerAimL 72`, `bonehoodStrutLowerAimR 72`, `bonehoodStrutUpperAimL 220`, `bonehoodStrutUpperAimR 220` |
| `FER_458Speciale_15 #5` | T | `boneTrunk_StrutLowerAimL_LODS 228`, `boneTrunk_StrutLowerAimR_LODS 228`, `boneTrunk_StrutUpperAimL_LODS 133`, `boneTrunk_StrutUpperAimR_LODS 133` |
| `fer_488gtb_16 #2` | T | `bonetrunkLiner_StrutLowerAimL 74`, `bonetrunkLiner_StrutLowerAimR 74`, `bonetrunkLiner_StrutUpperAimL 192`, `bonetrunkLiner_StrutUpperAimR 192` |
| `fer_488gtb_16 #82` | H | `bonehoodLiner_StrutLowerAimL 80`, `bonehoodLiner_StrutLowerAimR 80`, `bonehoodLiner_StrutUpperAimL 56`, `bonehoodLiner_StrutUpperAimR 56` |
| `FER_599GTO_11 #41` | T | `bone_trunkStrutLowerL 133`, `bone_trunkStrutLowerR 133`, `bone_trunkStrutUpperL 228`, `bone_trunkStrutUpperR 228` |
| `FER_599GTO_11 #74` | H | `bone_hoodStrutLowerL 133`, `bone_hoodStrutLowerR 133`, `bone_hoodStrutUpperL 228`, `bone_hoodStrutUpperR 228` |
| `FER_812Superfast_18 #66` | H | `boneHoodlinerStrutLower 420`, `boneHoodlinerStrutUpper 712` |
| `FER_CaliforniaT_15 #72` | H | `boneAimStrutLowerLF 162`, `boneAimStrutLowerRF 162`, `boneAimStrutUpperLF 190`, `boneAimStrutUpperRF 190` |
| `FER_Dino246_69 #52` | T | `bone_trunkstrutLower 72+2`, `bone_trunkstrutUpper 32` |
| `FER_Dino246_69 #64` | H | `bone_hoodstrutLower 64+2`, `bone_hoodstrutUpper 56` |
| `FER_Enzo_02 #64` | H | `boneAimStrutLowerRR 228`, `boneAimStrutLowerRR001 228`, `boneAimStrutUpperRR 133`, `boneAimStrutUpperRR001 133` |
| `FER_F12_13 #37` | T | `bone_trunkStrutLower_L 133`, `bone_trunkStrutLower_R 133`, `bone_trunkStrutUpper_L 228`, `bone_trunkStrutUpper_R 228` |
| `FER_F12tdf_15 #69` | H | `boneHoodLinerStrutLowerAimL 300`, `boneHoodLinerStrutLowerAimR 300`, `boneHoodLinerStrutUpperAimL 108`, `boneHoodLinerStrutUpperAimR 108` |
| `FER_F142_10 #18` | T | `boneTrunk_StrutLowerAimL_LODS 133`, `boneTrunk_StrutLowerAimR_LODS 133`, `boneTrunk_StrutUpperAimL_LODS 228`, `boneTrunk_StrutUpperAimR_LODS 228` |
| `FER_F142_10 #77` | H | `boneHood_StrutLowerAimL_LODS 133`, `boneHood_StrutLowerAimR_LODS 133`, `boneHood_StrutUpperAimL_LODS 228`, `boneHood_StrutUpperAimR_LODS 228` |
| `FER_F40_87 #51` | T0 | `boneStrutLowerAim 198`, `boneStrutLowerLR 50` |
| `FER_F50_95 #19` | H | `bone_hood_strutLower_L 574`, `bone_hood_strutLower_R 574`, `bone_hood_strutUpper_L 474`, `bone_hood_strutUpper_R 474` |
| `FER_F50_95 #50` | T | `BoneTrunk_StrutLower 2188` |
| `FER_GTC4Lusso_17 #26` | T | `boneTrunkStrutLowerL 226`, `boneTrunkStrutLowerR 226`, `boneTrunkStrutUpperL 230`, `boneTrunkStrutUpperR 240` |
| `FER_GTC4Lusso_17 #66` | H | `boneHoodStrutLowerL 143`, `boneHoodStrutLowerR 143` |
| `FER_Portofino_18 #70` | H | `boneAimStrutLowerLF 86`, `boneAimStrutLowerRF 86`, `boneAimStrutUpperLF 113`, `boneAimStrutUpperRF 113` |
| `FIA_124Spider_17 #37` | T | `boneAimStrutLowerLR 68`, `boneAimStrutLowerRR 68`, `boneAimStrutUpperLR 18`, `boneAimStrutUpperRR 18`, `boneStrutLowerLR_002 28`, `boneStrutLowerRR_002 28`, `boneStrutUpperLR_002 28`, `boneStrutUpperRR_002 28` |
| `FIA_695Abarth_16 #15` | T | `bone_trunkStrutLowerL 92`, `bone_trunkStrutUpperL 170` |
| `FIA_695Abarth_16 #2` | T0 | `bone_trunkStrutLowerR 92`, `bone_trunkStrutUpperR 176` |
| `FOR_14_FiestaGRC_17 #93`, `FOR_FiestaSTRX43_15 #92` | H | `boneHoodLinerStrutLower 440`, `boneHoodLinerStrutUpper 344` |
| `FOR_5_EscortMk2_77 #76` | H | `boneTargetHoodLiner_StrutUpperL_1 60`, `boneTargetHoodLiner_StrutUpperL_2 100`, `boneTargetHoodLiner_StrutUpperR_1 60`, `boneTargetHoodLiner_StrutUpperR_2 100` |
| `FOR_Anglia_59 #16` | T | `boneTrunkLinerStrutLowerR 28+4`, `boneTrunkLinerStrutUpperR 44+4` |
| `FOR_Anglia_59 #71` | H0 | `boneHoodLinerStrutLowerL 112`, `boneHoodLinerStrutUpperL 168+4` |
| `FOR_Bronco_75 #75` | T0 | `bone_strutB_lower 96`, `bone_strutB_upper 28`, `bone_strutC_lower 96`, `bone_strutC_upper 28` |
| `FOR_BroncoBJ_75 #55` | H | `boneHoodStrutLowerLAim 130`, `boneHoodStrutLowerRAim 130`, `boneHoodStrutUpperLAim 164`, `boneHoodStrutUpperRAim 164` |
| `FOR_BroncoBJ_75 #60` | T | `bone_strutA_lower 280`, `target_strutA_lower 260 U` |
| `FOR_DebertiMustang_18 #65`, `FOR_MustangGT500_20 #48`, `FOR_MustangGT_18 #20`, `FOR_MustangRTRSpec5_18 #56`, `FOR_ShelbyGT350R_16 #17` | T | `boneAimStrutL 462`, `boneAimStrutR 462`, `boneStrutLowerL_001_constraint 682`, `boneStrutLowerR_001_constraint 682`, `strutArmL_constraint 18`, `strutArmLowerL_constraint 176`, `strutArmLowerR_constraint 176`, `strutArmR_constraint 18` |
| `FOR_EscortRS1600_73 #69` | H | `boneHoodStrut_003 286`, `boneHoodStrut_01 142` |
| `FOR_EscortRS1800_77 #74` | H | `boneStrutAim_a_upper 200`, `boneStrutAim_b_upper 248` |
| `FOR_FalconGTF_15 #51` | T | `boneTrunkLiner_StrutLowerAimL_a_LODS 106`, `boneTrunkLiner_StrutLowerAimR_a_LODS 106`, `boneTrunkLiner_StrutUpperAimL_a_LODS 86`, `boneTrunkLiner_StrutUpperAimR_a_LODS 86` |
| `FOR_FalconGTF_15 #77` | H0 | `boneHoodLiner_StrutLowerLAim 12`, `boneHoodLiner_StrutUpperLAim 126` |
| `FOR_FalconGTF_15 #78` | H | `boneHoodLiner_StrutLowerRAim 12`, `boneHoodLiner_StrutUpperAimR 126` |
| `FOR_FalconXAStreet_72 #82`, `FOR_FalconXAStreet_HE_72 #83` | H | `hoodLiner_boneAimstrutUpper_001 0+56`, `hoodLiner_boneAimstrutUpper_002 0+80`, `hoodLiner_bonestrutLower 0+220` |
| `FOR_Fiesta_81 #33` | T | `BoneStrutLowerL_constraint 78`, `BoneStrutLowerR_constraint 78`, `boneTrunkStrutUpperL_constraint 104`, `boneTrunkStrutUpperR_constraint 104` |
| `FOR_Fiesta_81 #88` | H | `bone_strutLower 144 I`, `bone_strutUpper 120` |
| `for_focusrs_03 #36` | T | `boneAimStrutLowerLR 228`, `boneAimStrutLowerRR 228`, `boneAimStrutUpperLR 132`, `boneAimStrutUpperRR 132` |
| `FOR_FocusRS_17 #42`, `FOR_FocusRS_RETAIL_17 #42` | T | `boneTrunkLiner_strutUpperL 26`, `boneTrunkLiner_strutUpperR 26` |
| `FOR_HooniganEscort_78 #68` | H | `boneHoodLiner_strutLower 384`, `boneHoodLiner_strutUpper 278` |
| `FOR_HooniganEscortCosworth_91 #50` | T | `boneTrunkStrutLowerL 122`, `boneTrunkStrutLowerR 122`, `boneTrunkStrutUpperL 120`, `boneTrunkStrutUpperR 120` |
| `FOR_HooniganRS200_86 #41`, `FOR_RS200Evolution_87 #1` | T | `boneTrunkStrutLowerL 215`, `boneTrunkStrutLowerR 215`, `boneTrunkStrutUpperL 154`, `boneTrunkStrutUpperR 116` |
| `for_pursuitute_15 #42` | T | `boneAimStrutLowerLR 68`, `boneAimStrutLowerRR 68`, `boneAimStrutUpperLR 180`, `boneAimStrutUpperRR 180` |
| `for_pursuitute_15 #75` | H | `boneHoodStrut_Lower 40`, `boneHoodStrut_Upper 216` |
| `FOR_RacingPuma_99 #79` | H | `boneHoodLinerStrut 74` |
| `FOR_RoadsterBJ_32 #27` | T0 | `boneTrunkLinerStrut 444` |
| `for_superdeluxewoody_46 #26` | T | `boneTrunkStrut_002 664 I`, `boneTunkStrut_001 664` |
| `for_superdeluxewoody_46 #69` | H | `boneHoodStrut 112`, `boneHoodStrut001 144 I`, `boneHoodStrutArm 168`, `boneHoodStrut_002 104` |
| `FOR_Supervan3_94 #27` | T | `boneTrunkLinerStrutUpper 304` |
| `FOR_XBFalconGT_73 #72` | H | `boneHoodStrut_lower 172`, `boneHoodStrut_upper 24` |
| `GMC_Typhoon_93 #75` | H | `boneHoodLinerStrut 64` |
| `GTA_Spano_16 #57` | T | `boneStrutLowerLR 74`, `boneStrutLowerRR 74`, `boneStrutUpperLR 66`, `boneStrutUpperRR 66` |
| `HOL_CommodoreVL_88 #4` | T | `boneAimStrutLowerRR 58`, `boneAimStrutUpperRR 10` |
| `HOL_HSVGTS_14 #35` | T | `boneAimStrutLowerLR 68`, `boneAimStrutLowerRR 68`, `boneAimStrutUpperLR 32`, `boneAimStrutUpperRR 32` |
| `HOL_HSVGTSMaloo_16 #64` | T | `boneTrunkStrutLowerAimL 84`, `boneTrunkStrutLowerAimR 84`, `boneTrunkStrutUpperAimL 68`, `boneTrunkStrutUpperAimR 68` |
| `HOL_HSVGTSR_96 #77` | H | `boneHoodLinerStrutLowerL 128`, `boneHoodLinerStrutLowerR 128`, `boneHoodLinerStrutUpperL 204`, `boneHoodLinerStrutUpperR 204`, `boneStrutUpperL 36+4`, `boneStrutUpperR 40+4` |
| `HOL_MonaroGTS_73 #75` | H | `strutL_front_pivot_lower 130 role 38`, `strutL_front_pivot_upper 220`, `strutL_rear_pivot_upper 230`, `strutR_front_pivot_lower 130 role 38`, `strutR_front_pivot_upper 220`, `strutR_rear_pivot_upper 230` |
| `HOL_SandmanHQ_74 #41` | TB | `Bone_StrutLower 336+2`, `Bone_StrutLower001 336+2`, `Bone_StrutUpper 166+2`, `Bone_StrutUpper001 166+2` |
| `HOL_SandmanHQ_74 #66` | H | `strutC_pivot_front_lower 260`, `strutL_front_pivot_upper 220`, `strutL_rear_pivot_upper 230`, `strutR_front_pivot_upper 220`, `strutR_rear_pivot_upper 230` |
| `HOL_Torana_77 #74` | H | `strutL_front_pivot_lower 104`, `strutL_front_pivot_upper 220`, `strutL_rear_pivot_upper 230`, `strutR_front_pivot_lower 104`, `strutR_front_pivot_upper 220`, `strutR_rear_pivot_upper 230` |
| `HON_CRXMugen_84 #68` | T0 | `boneStrut_lower 80`, `boneStrut_upper 432` |
| `HON_CRXsi_91 #43` | T0 | `boneTrunkStrutL_lower 158`, `boneTrunkStrutL_upper 62`, `boneTrunkStrutR_lower 158`, `boneTrunkStrutR_upper 62` |
| `HON_NSXR_05 #51`, `HON_NSXRGT_05 #21` | T0 | `boneTrunkStrutLower 53 role 38`, `boneTrunkStrutLower001 53 role 38`, `boneTrunkStrutLowerAim 38`, `boneTrunkStrutLowerAim001 38`, `boneTrunkStrutUpperAim 112`, `boneTrunkStrutUpperAim001 112` |
| `HYU_VelosterN_19 #11` | T | `boneAimStrutLowerLR 188`, `boneAimStrutLowerLR001 188`, `boneAimStrutUpperLR 76`, `boneAimStrutUpperLR001 76` |
| `HYU_VelosterN_19 #46` | T0 | `boneAimStrutLowerLR002 174`, `boneAimStrutLowerLR003 158`, `boneAimStrutUpperLR002 12`, `boneAimStrutUpperLR003 12` |
| `INF_Q50ER_14 #0` | H | `boneHoodStrutLowerAimL 216`, `boneHoodStrutLowerAimR 216`, `boneHoodStrutUpperAimL 92`, `boneHoodStrutUpperAimR 92` |
| `INF_Q50ER_14 #49` | T | `boneTrunkStrutLowerAimL 84`, `boneTrunkStrutLowerAimR 84`, `boneTrunkStrutUpperAimL 216`, `boneTrunkStrutUpperAimR 216` |
| `JAG_FPace_17 #45` | T | `trunkLiner_bonestrutLower 144`, `trunkLiner_bonestrutLowerL 95`, `trunkLiner_bonestrutLowerR 95`, `trunkLiner_bonestrutUpper 188` |
| `JAG_FTypeCoupe_15 #29` | T | `bone_trunkStrutLowerL 60`, `bone_trunkStrutLowerR 60`, `bone_trunkStrutUpperL 60`, `bone_trunkStrutUpperR 60` |
| `JAG_FTypeCoupe_15 #73` | H | `bone_hoodStrutLowerL 20`, `bone_hoodStrutLowerR 20`, `bone_hoodStrutUpperL 46`, `bone_hoodStrutUpperR 46` |
| `JAG_FTypeProject7_16 #54` | T | `boneAimStrutLowerLR 98`, `boneAimStrutLowerRR 98`, `boneAimStrutUpperLR 58`, `boneAimStrutUpperRR 58` |
| `JAG_FTypeProject7_16 #68` | H | `boneAimStrutLowerLF 98`, `boneAimStrutLowerRF 98`, `boneAimStrutUpperLF 58`, `boneAimStrutUpperRF 58` |
| `JAG_IPACE_18 #48` | T | `boneTrunkLinerStrutUpperL 12`, `boneTrunkLinerStrutUpperR 12` |
| `JAG_IPACE_18 #80` | H | `boneHoodLinerStrutL01 72+196`, `boneHoodLinerStrutL02 0+242`, `boneHoodLinerStrutR02 0+242`, `boneHoodLinerStrutUpperR01 72+196` |
| `JAG_MkII38_59 #72` | H | `boneHood_Strut001 0+128`, `boneHood_Strut004 0+176`, `boneHood_Strut005 0+108` |
| `jag_xes_15 #83` | H | `strutLower_joint 88`, `strutUpper_joint 58` |
| `JAG_XFRS_15 #32` | T | `bone_trunkStrutLower_Aim 86`, `bone_trunkStrutUpperL 352` |
| `JAG_XFRS_15 #70` | H | `bone_hoodStrutLowerL 196`, `bone_hoodStrutLowerR 196`, `bone_hoodStrutUpperL_aim 54`, `bone_hoodStrutUpperR_aim 54` |
| `jag_xjs_90 #70` | H | `boneAimStrutLowerLF 174`, `boneAimStrutLowerRF 174`, `boneAimStrutUpperLF 134`, `boneAimStrutUpperRF 134` |
| `JAG_XK120_54 #58` | H | `boneHoodStrutLong 80`, `boneHoodStrutShort 80` |
| `JAG_XKRSGT_15 #50`, `REN_Clio197_07 #33`, `REN_Clio200Cup_10 #19`, `REN_Clio200Cup_HE_10 #71` | T | `boneAimStrutLowerLR 74`, `boneAimStrutLowerRR 92`, `boneAimStrutUpperLR 182`, `boneAimStrutUpperRR 206` |
| `JAG_XKRSGT_15 #67` | H | `boneStrutLowerL 134 I`, `boneStrutLowerR 133 I`, `boneStrutUpperL 228 X`, `boneStrutUpperR 228 X` |
| `JEE_Cherokee_14 #16`, `JEE_Trackhawk_18 #80` | H | `boneStrutLowerRF_a 204`, `boneStrutUpperRF_a 342` |
| `JEE_Cherokee_14 #36`, `JEE_Trackhawk_18 #27` | T | `boneAimStrutLowerLR 86`, `boneAimStrutLowerRR 144`, `boneAimStrutUpperLR 74`, `boneAimStrutUpperRR 68` |
| `JEE_Wrangler_12 #39` | T | `boneAimStrutL 44`, `boneAimStrutR 44`, `boneBoltStrutLLowerLookAt 26`, `boneBoltStrutRLowerLookat 26` |
| `KIA_Stinger_18 #70` | T | `boneTrunkLinerStrutUpperL 43`, `boneTrunkLinerStrutUpperR 43` |
| `KIA_Stinger_18 #78` | H | `boneTargetHoodLinerStrutLowerL 170`, `boneTargetHoodLinerStrutLowerR 170`, `boneTargetHoodLinerStrutUpperL 84`, `boneTargetHoodLinerStrutUpperR 84` |
| `KOE_Agera_11 #26` | T0 | `boneAimStrutLowerLR 69`, `boneAimStrutLowerRR 69`, `boneAimStrutUpperLR 114`, `boneAimStrutUpperRR 124` |
| `KOE_Agera_11 #79`, `KOE_AgeraRS_17 #76`, `koe_one_15 #86` | H | `boneAimStrutLowerLF 69`, `boneAimStrutLowerRF 69`, `boneAimStrutUpperLF 114`, `boneAimStrutUpperRF 114` |
| `KOE_AgeraRS_17 #65`, `koe_one_15 #17` | T | `boneAimStrutLowerLR 62`, `boneAimStrutLowerRR 62`, `boneAimStrutUpperLR 114`, `boneAimStrutUpperRR 124` |
| `KOE_CCX_06 #17` | H | `boneHoodLinerStrutLowerL 500`, `boneHoodLinerStrutLowerR 500`, `boneHoodLinerStrutUpperL 334`, `boneHoodLinerStrutUpperR 334` |
| `KOE_CCX_06 #20` | T0 | `boneTrunkLinerStrutLowerL 420`, `boneTrunkLinerStrutUpperL 352` |
| `KOE_CCX_06 #73` | T | `boneTrunkLinerStrutLowerR 420`, `boneTrunkLinerStrutUpperR 352` |
| `koe_regera_16 #50` | T | `boneAimStrutLowerRR001 104`, `boneAimStrutLowerRR002 104`, `boneAimStrutUpperRR001 94`, `boneAimStrutUpperRR002 94` |
| `koe_regera_16 #66` | H | `boneHoodLinerStrutLowerAimLF 102`, `boneHoodLinerStrutLowerAimRF 102`, `boneHoodLinerStrutUpperAimLF 12`, `boneHoodLinerStrutUpperAimRF 12` |
| `LAM_Countach_88 #67` | T | `bone_trunkStrutLower 376`, `bone_trunkStrutUpper 236` |
| `LAM_Countach_88 #82` | H | `bone_hoodStrutLower 348`, `bone_hoodStrutUpper 222` |
| `LAM_DiabloGTR_99 #4` | T | `boneTrunkLinerStrutLowerL 40`, `boneTrunkLinerStrutLowerR 40`, `boneTrunkLinerStrutUpperL 80`, `boneTrunkLinerStrutUpperR 80` |
| `LAM_DiabloSV_97 #12` | H | `hoodStrutLowerL 64`, `hoodStrutLowerR 64`, `hoodStrutUpperL 84`, `hoodStrutUpperR 84` |
| `LAM_DiabloSV_97 #54` | T | `trunkStrutLowerL 104`, `trunkStrutLowerR 92`, `trunkStrutUpperL 84`, `trunkStrutUpperR 84` |
| `LAM_GallardoLP570_11 #11` | H | `boneHoodStrutLowerL001 32`, `boneHoodStrutUpperL001 244` |
| `LAM_GallardoLP570_11 #54` | T | `boneTrunkStrutLowerL001 682`, `boneTrunkStrutUpperL001 474` |
| `LAM_GallardoLP570Spyder_12 #51` | H | `boneTrunkStrutLowerL001 32 U`, `boneTrunkStrutUpperL001 244 U` |
| `LAM_Huracan_15 #33` | T0 | `bone_strutLower 50`, `bone_strutLower001 48`, `bone_strutUpper 196`, `bone_strutUpper001 204` |
| `LAM_Huracan_15 #82`, `LAM_HuracanP_18 #86` | H | `boneAimHoodStrutLowerLR 228`, `boneAimHoodStrutUpperLR 138` |
| `LAM_HuracanP_18 #26` | T | `boneTrunkLinerStrutLR_001 248`, `boneTrunkLinerStrutLR_003 200 I`, `boneTrunkLinerStrutLowerLR 260`, `boneTrunkLinerStrutLowerRR 260`, `boneTrunkLinerStrutRR_001 248`, `boneTrunkLinerStrutRR_003 200 I` |
| `LAM_Jarama_76 #80` | H | `boneHoodStrutLowerLAim 256`, `boneHoodStrutLowerRAim 244` |
| `LAM_LM002_86 #64` | H | `boneStrutLowerRF 146`, `boneStrutUpperLookLF001 98 U`, `boneStrutUpperLookRF 98` |
| `LAM_LP7004_12 #20`, `LAM_LP7004_HE_12 #20`, `LAM_LP7004WP_12 #20` | H | `boneAimHoodStrutLowerLR 228`, `boneAimHoodStrutLowerR001 228`, `boneAimHoodStrutUpperLR 133`, `boneAimHoodStrutUpperR001 133` |
| `LAM_LP7004_12 #39`, `LAM_LP7004_HE_12 #39`, `LAM_LP7004WP_12 #39` | T | `boneAimTrunkStrutLowerRR 228`, `boneAimTrunkStrutLowerRR001 228`, `boneAimTrunkStrutUpperRR 133`, `boneAimTrunkStrutUpperRR001 133` |
| `LAM_LP7504SV_16 #34` | T | `boneTrunkStrutLowerL 128`, `boneTrunkStrutLowerR 128`, `boneTrunkStrutUpperL 300`, `boneTrunkStrutUpperR 300` |
| `LAM_LP7504SV_16 #67` | H | `boneHoodStrutLowerAim 128`, `boneHoodStrutUpperAim 228` |
| `LAM_Reventon_08 #14`, `LAM_Reventon_HE_08 #0` | H | `boneStrutLowerL 204`, `boneStrutLowerR 204`, `boneStrutUpperL 395`, `boneStrutUpperR 395` |
| `LAM_Reventon_08 #23`, `LAM_Reventon_HE_08 #7` | T | `bone_strutLowerL 282`, `bone_strutLowerR 204`, `bone_strutUpperL 392`, `bone_strutUpperR 392` |
| `LAM_Urus_12 #43` | T | `boneAimStrutLowerL 228`, `boneAimStrutLowerR 228`, `boneAimStrutUpperL 133`, `boneAimStrutUpperR 133` |
| `LAM_Urus_19 #84` | H | `bonehoodLinerStrutLowerL 128 I`, `bonehoodLinerStrutLowerR 128 I`, `bonehoodLinerStrutUpperL 12`, `bonehoodLinerStrutUpperR 12` |
| `LAN_Fulvia_68 #60` | T0 | `boneStrutAimLower 68`, `boneStrutUpper 177+22` |
| `LAN_Fulvia_68 #79` | H | `boneStrut 19` |
| `LEX_RCF_15 #95` | H0 | `boneStrutLowerLF_a 204`, `boneStrutLowerRF_a 204`, `boneStrutUpperLF_a 180`, `boneStrutUpperRF_a 180` |
| `loc_rallyfighter_14 #18` | T | `boneStrut_lower 72`, `boneStrut_upper 152` |
| `loc_rallyfighter_14 #83` | H | `boneStrutArm_lower 288`, `boneStrutArm_upper 104` |
| `LOT_EspritBond_77 #69` | H | `boneHoodLinerStrutLower 156`, `boneHoodLinerstrutUpper 108` |
| `LOT_EvoraS_11 #8` | T | `boneTrunkStrutLowerAimL 8`, `boneTrunkStrutLowerAimR 8`, `boneTrunkStrutUpperAimL 12`, `boneTrunkStrutUpperAimR 12` |
| `LR_RangeRover_70 #31` | T | `boneStrutLower 168`, `boneTargetStrutLower 104` |
| `lr_rangeroversvr_15 #35` | T | `boneStrutTrunkLowerLook 84`, `boneStrutTrunkUpper 80` |
| `lr_rangeroversvr_15 #81` | H | `boneHoodStrutLower 44`, `boneHoodStrutUpper 152` |
| `LR_SeriesIII_72 #50`, `LR_SeriesIII_HE_72 #39` | T | `boneTrunkLinerStrutUpper 268` |
| `LR_SeriesIII_72 #82`, `LR_SeriesIII_HE_72 #82` | H | `boneHoodLinerStrutLower 136`, `boneHoodLinerStrutUpper 168` |
| `LR_Velar_18 #19` | H | `boneHoodStrutLowerL 210`, `boneHoodStrutLowerR 210`, `boneHoodStrutUpperL 356`, `boneHoodStrutUpperR 356`, `boneTargetHoodLinerStrutLowerL 332`, `boneTargetHoodLinerStrutLowerR 332`, `boneTargetHoodLinerStrutUpperL 292`, `boneTargetHoodLinerStrutUpperR 292` |
| `MAS_Ghibli_14 #68` | H | `boneAimStrutLowerLR 100`, `boneAimStrutLowerRR 100`, `boneAimStrutUpperLR 58`, `boneAimStrutUpperRR 58` |
| `MAS_LevanteS_17 #84` | H | `boneHoodStrutLowerLAim 128`, `boneHoodStrutLowerRAim 128`, `boneHoodStrutUpperLAim 105`, `boneHoodStrutUpperRAim 105` |
| `MAS_MC12_04 #46`, `MAS_MC12_HE_04 #49` | T | `BoneTrunk_StrutLower 416` |
| `MAZ_RX7_85 #35` | T | `boneAimStrutL 462`, `boneAimStrutR 462`, `boneBoltStrutL 472`, `boneBoltStrutR 472` |
| `MAZ_RX7_90 #37` | T | `trunkLiner_bonestrutUpperL 8`, `trunkLiner_bonestrutUpperR 8` |
| `MAZ_Twerkstallion_92 #2` | T | `boneTrunkStrutLowerL 164`, `boneTrunkStrutLowerR 164`, `boneTrunkStrutUpperL 216`, `boneTrunkStrutUpperR 216` |
| `MCL_570S_16 #69` | H | `boneAimStrutLowerLR 90`, `boneAimStrutLowerRF 80`, `boneAimStrutUpperLR 138`, `boneAimStrutUpperRR 138` |
| `MCL_650S_15 #27`, `MCL_MP412C_11 #58` | T0 | `bone_trunkStrutLower_R 254`, `bone_trunkStrutUpper_R 258` |
| `MCL_650S_15 #28`, `MCL_MP412C_11 #5` | T | `bone_trunkStrutLower_L 254`, `bone_trunkStrutUpper_L 258` |
| `MCL_650S_15 #81`, `MCL_650SSpider_14 #79`, `MCL_MP412C_11 #77` | H | `bone_hoodStrutLower_L 44`, `bone_hoodStrutLower_R 44`, `bone_hoodStrutUpper_L 452`, `bone_hoodStrutUpper_R 452` |
| `MCL_650SSpider_14 #46` | T0 | `boneTrunkStrutUpper 224` |
| `MCL_650SSpider_14 #47` | T | `boneTrunkStrutLower 816` |
| `MER_280SL_67 #62` | H | `boneHoodStrut 60` |
| `MER_A45AMG_13 #41` | T | `bone_StruTrunktUpper_R 228`, `bone_StrutTrunkLower_R 133`, `bone_strutTrunkLower_L 134`, `bone_strutTrunkUpper_L 228` |
| `MER_AMGGT4_18 #27` | T | `boneStrutLowerLR_002 68`, `boneStrutLowerRR_002 68`, `boneStrutUpperLR_002 178`, `boneStrutUpperRR_002 178` |
| `MER_AMGGT4_18 #72` | H | `boneStrutLowerLF_002 28`, `boneStrutLowerRF_002 28`, `boneStrutUpperLF_002 28`, `boneStrutUpperRF_002 28` |
| `MER_AMGGT_15 #33`, `MER_AMGGTR_17 #1`, `MER_AMGGTR_RETAIL_17 #25` | T | `boneAimStrutLowerLR 132`, `boneAimStrutLowerRR 132`, `boneAimStrutUpperLR 228`, `boneAimStrutUpperRR 228` |
| `MER_AMGGT_15 #79` | H | `boneAimStrutLowerLF 88`, `boneAimStrutUpperLF 122`, `boneAimStrutUpperRF 122`, `boneStrutLowerRF 88 I` |
| `MER_AMGGTR_17 #68`, `MER_AMGGTR_RETAIL_17 #70` | H | `boneAimStrutLowerLF 88`, `boneAimStrutUpperLF 122`, `boneAimStrutUpperRF 122`, `boneStrutLowerRF 88 I`, `hoodLiner_boneTagetstrutLower 342`, `hoodLiner_boneTagetstrutUpper 246` |
| `MER_AMGHammer_87 #81` | H | `boneHoodLinerStrutLowerUpperLF_001 10+278`, `boneHoodLinerStrutLowerUpperLF_002 16+388`, `boneHoodLinerStrutLowerUpperRF_001 0+278`, `boneHoodLinerStrutLowerUpperRF_002 16+416` |
| `MER_C63AMG_12 #74` | H | `boneAimStrutLowerLL 16`, `boneAimStrutLowerRR 44`, `boneAimStrutUpperLL 44`, `boneAimStrutUpperRR 16` |
| `MER_C63AMGCoupe_16 #66` | H | `boneAimStrutLowerLF 323`, `boneAimStrutLowerRF 323`, `boneAimStrutUpperLF 102`, `boneAimStrutUpperRF 102` |
| `MER_E63AMG_13 #85` | H | `boneAimStrutLowerLR 228`, `boneAimStrutLowerRR 228`, `boneAimStrutUpperLR 134`, `boneAimStrutUpperRR 134` |
| `MER_E63SAMG_18 #23` | H | `boneStrutLowerLF_002 52`, `boneStrutLowerRF_002 52`, `boneStrutUpperLF_002 28`, `boneStrutUpperRF_002 28` |
| `MER_ProjectEAT_17 #105` | H | `boneHoodLinerStrut 0+240` |
| `MER_SLK55AMG_12 #52` | T | `boneAimStrutLowerLR 228`, `boneAimStrutLowerRR 228`, `boneAimStrutUpperLR 133`, `boneAimStrutUpperRR 133`, `boneBoltStrutL004 82`, `boneBoltStrutL011 114` |
| `MER_SLK55AMG_12 #77` | H | `boneAimStrutLowerLF 228`, `boneAimStrutLowerRF 228`, `boneAimStrutUpperLF 133`, `boneAimStrutUpperRF 133` |
| `MER_SLSAMG_11 #26` | T | `bone_StrutLowerTrunk_L 64`, `bone_StrutLowerTrunk_R 64`, `bone_StrutUpperTrunk_L 149`, `bone_StrutUpperTrunk_R 149` |
| `MER_SLSAMG_11 #71` | H | `boneAimStrutL 51`, `boneAimStrutR 51`, `boneBoltStrutL 80`, `boneBoltStrutR 80` |
| `MER_XClass_18 #65` | H | `boneHoodLinerStrut 396` |
| `mg_metro6r4_86 #14` | T | `boneTrunklinerStrutLowerAimL 18`, `boneTrunklinerStrutLowerAimR 18`, `boneTrunklinerStrutUpperAimL 46`, `boneTrunklinerStrutUpperAimR 46` |
| `MG_MGB_65 #44` | T | `boneTrunkLinerStrutUpper 184` |
| `MIN_Countryman_18 #11` | T0 | `boneTrunkStrutUpper_002 642+8 I` |
| `MIN_Countryman_18 #14` | H | `boneHoodLinerStrutLower 264`, `boneHoodLinerStrutLower001 144`, `boneHoodStrutUpper 240`, `boneTargetHoodStrutLower 218` |
| `MIN_Countryman_18 #54` | T | `boneAimTrunkStrutLowerL 110`, `boneAimTrunkStrutLowerR 110`, `boneTrunkStrutLowerL 66`, `boneTrunkStrutLowerR 66`, `boneTrunkStrutUpper_001 164` |
| `MIN_JCWGP_13 #57` | T | `boneStrutLowerLR 134`, `boneStrutLowerRR 134`, `boneStrutUpperLR 228`, `boneStrutUpperRR 228` |
| `MIN_JCWGP_13 #93` | H | `boneHoodStrutLowerAimL 133`, `boneHoodStrutLowerAimR 133`, `boneHoodStrutUpperAimL 228`, `boneHoodStrutUpperAimR 228` |
| `min_xraidcountryman_13 #31` | T | `boneAimStrutLowerLR 110`, `boneAimStrutLowerRR 110`, `boneAimStrutUpperLR 26`, `boneAimStrutUpperRR 26` |
| `MIT_LancerEvoXGSR_08 #26` | T | `boneAimStrutLowerRR 140`, `boneAimStrutLowerRR001 140`, `boneAimStrutUpperRR 80`, `boneAimStrutUpperRR001 80` |
| `MOR_AeroSS_10 #76` | H | `boneHoodLinerStrutL 1188`, `boneHoodLinerStrutR 1188` |
| `MOS_MT900S_10 #10` | T | `boneTrunkStrutLowerL 56`, `boneTrunkStrutLowerR 56`, `boneTrunkStrutUpperL 128`, `boneTrunkStrutUpperR 128` |
| `MRS_Minor_53 #71` | H | `boneHoodLinerStrutLower 96`, `boneHoodLinerStrutUpper 256` |
| `MRS_MinorIITraveler_53 #69` | H | `boneHoodLinerStrutLower 94`, `boneHoodLinerStrutUpper 254` |
| `NIS_GTR_17 #9`, `NIS_GTR_RETAIL_17 #12` | T | `boneTrunkStrutLowerAimR 188`, `boneTrunkStrutUpperAimR 392` |
| `nis_gtrlm_95 #8`, `NIS_GTRLM_HE_95 #23` | T | `boneTrunkLinerStrutLowerL 52`, `boneTrunkLinerStrutLowerR 52`, `boneTrunkLinerStrutUpperL 44`, `boneTrunkLinerStrutUpperR 44` |
| `NIS_PulsarGTIR_90 #77` | H | `boneEngineBayStrut_a_LODS 188` |
| `NIS_SkylineGTRVSpec_95 #63` | T | `boneAimStrutLowerRR 24`, `boneAimStrutLowerRR001 24`, `boneAimStrutUpperRR 24`, `boneAimStrutUpperRR001 24` |
| `NIS_SkylineGTRVSpecII_02 #26` | T | `bone_trunkStrutLower_L 96`, `bone_trunkStrutLower_R 96`, `bone_trunkStrutUpper_L 352`, `bone_trunkStrutUpper_R 352` |
| `NOB_M600_10 #2` | H | `boneHoodStrutLong 56`, `boneHoodStrutShort 168` |
| `PAG_Huayra_12 #22`, `pag_huayra_16 #5` | T | `bone_strutLower_001_L 354`, `bone_strutLower_001_R 354`, `bone_strutLower_003_L 282`, `bone_strutLower_003_R 282`, `bone_strutUpper_001_L 2566`, `bone_strutUpper_001_R 2566`, `bone_strutUpper_002_L 282`, `bone_strutUpper_002_R 282` |
| `PAG_Huayra_12 #3` | H | `hoodLiner_boneAimStrutLowerLR 228`, `hoodLiner_boneAimStrutLowerRR 228`, `hoodLiner_boneAimStrutUpperLR 133`, `hoodLiner_boneAimStrutUpperRR 133` |
| `pag_huayra_16 #82` | H | `hoodLiner_boneAimStrutLowerLR 216`, `hoodLiner_boneAimStrutLowerRR 216`, `hoodLiner_boneAimStrutUpperLR 128`, `hoodLiner_boneAimStrutUpperRR 128`, `hoodLiner_boneStrutLowerR_004 256 I`, `hoodLiner_boneStrutUpperR_004 64`, `hoodLiner_boneStrut_01 352`, `hoodLiner_boneStrut_02 352` |
| `PAG_ZondaCinque_09 #4` | T | `boneTrunk_struts 306` |
| `PAG_ZondaCinque_09 #42` | H | `boneHood_AimStrut_lower_01 100`, `boneHood_AimStrut_upper_01 108` |
| `PEU_205Rallye_91 #74` | H | `boneHoodLinerStrutLowerLF_001 244`, `boneHoodLinerStrutLowerRF_001 244`, `boneHoodLinerStrutUpperLF_001 152`, `boneHoodLinerStrutUpperRF_001 152`, `boneHoodLinerStrutUpper_001 180`, `boneHoodLinerStrutUpper_003 136` |
| `PEU_205T16_84 #51`, `PEU_205T16_HE_84 #48` | T | `boneStrut001 120` |
| `PEU_205T16_84 #74`, `PEU_205T16_HE_84 #74` | H | `boneStrutJoint001 42`, `boneStrutLower001 260`, `boneStrutUpper001 236` |
| `PLY_HemiCudaBJ_70 #83` | H | `boneHoodStrutF 148`, `boneHoodStrutFLower 56`, `boneHoodStrutR 336` |
| `PON_GTO_65 #77` | H | `HoodStrutBaseL_constraint 212`, `HoodStrutBaseR_constraint 212`, `StrutArmBack_L_constraint 220`, `StrutArmBack_R_constraint 220`, `StrutArmFront_L_constraint 304`, `StrutArmFront_R_constraint 304` |
| `POR_911GT2_12 #65` | T | `boneTrunkStrutLowerAim 38`, `boneTrunkStrutUpperAim 148` |
| `POR_911GT3RS_12 #26` | T | `trunkBone_strutLower 38`, `trunkBone_strutUpper 148` |
| `POR_911GT3RS_12 #73` | H | `hoodBone_Strut_lowerL 38`, `hoodBone_Strut_lowerR 38`, `hoodBone_Strut_upperL 41`, `hoodBone_Strut_upperR 41` |
| `POR_911GT3RS_16 #43`, `POR_911GT3RS_RETAIL_16 #61` | T | `boneTrunkStrut001 168`, `boneTrunkStrut003 120 I`, `boneTrunkStrutLowerR 112`, `boneTrunkStrutUpperR 156` |
| `POR_911GT3RS_16 #79`, `POR_911GT3RS_RETAIL_16 #74` | H | `Bone_StrutLowerL 76`, `Bone_StrutLowerR 76`, `bone_StrutUpperL 78`, `bone_StrutUpperR 78` |
| `POR_911GT3RS_18 #4` | T0 | `boneTrunkLinerStrutUpper 168` |
| `POR_911GT3RS_18 #53` | T | `boneTrunkLinerStrutLower 544`, `boneTrunkLinerStrutUpper 592` |
| `POR_911Turbo_82 #90` | H | `boneHoodStrutLowerAim 18`, `boneHoodStrutUpperAim 118` |
| `POR_911TurboS_14 #24` | T | `boneTrunkAimStrutLowerLR 112`, `boneTrunkAimStrutLowerRR 112`, `boneTrunkAimStrutUpperLR 238`, `boneTrunkAimStrutUpperRR 238` |
| `POR_911TurboS_14 #69` | H | `boneHoodAimStrutLowerLF 116`, `boneHoodAimStrutLowerRF 117`, `boneHoodAimStrutUpperLF 376`, `boneHoodAimStrutUpperRF 374` |
| `POR_918Spyder_14 #60` | H0 | `boneHood_strutLowL 116`, `boneHood_strutTopL 240` |
| `por_928gts_93 #31` | T | `boneAimStrutLowerRR001 110`, `boneAimStrutLowerRR002 110`, `boneAimStrutUpperRR001 94`, `boneAimStrutUpperRR002 94` |
| `por_928gts_93 #76` | H | `boneAimStrutLowerRR003 108`, `boneAimStrutLowerRR004 108`, `boneAimStrutUpperRR003 98`, `boneAimStrutUpperRR004 98` |
| `por_944turbo_89 #38` | T | `boneTrunkStrutLowerAimL 80`, `boneTrunkStrutLowerAimR 80`, `boneTrunkStrutUpperAimL 20`, `boneTrunkStrutUpperAimR 20` |
| `por_944turbo_89 #72` | H | `boneHoodStrutLowerAimL 22`, `boneHoodStrutLowerAimR 22`, `boneHoodStrutUpperAimL 38`, `boneHoodStrutUpperAimR 38` |
| `POR_992_19 #35` | T | `boneTrunkLinerStrutL 148`, `boneTrunkLinerStrutR 148` |
| `POR_996GT3_04 #40` | T | `boneTrunkStrutLowerAimL 56`, `boneTrunkStrutLowerAimR 56`, `boneTrunkStrutUpperAimL 102`, `boneTrunkStrutUpperAimR 102` |
| `POR_996GT3_04 #64` | H | `boneHoodStrutLowerAimL 64`, `boneHoodStrutLowerAimR 64`, `boneHoodStrutUpperAimL 124`, `boneHoodStrutUpperAimR 124` |
| `POR_CarreraGT_03 #14` | T | `boneAimStrutLowerLR 364`, `boneStrutUpperLR 268` |
| `POR_CarreraGT_03 #23` | H | `bone_hoodStrutLower_LF 46`, `bone_hoodStrutLower_RF 46`, `bone_hoodStrutUpper_LF 142`, `bone_hoodStrutUpper_RF 142` |
| `POR_Cayenne_12 #21` | H | `bone_lowerstrut 92`, `bone_upperstrut 70` |
| `POR_Cayenne_12 #48` | T | `bone_strut_LowerL 73`, `bone_strut_LowerR 73`, `bone_strut_UpperL 25`, `bone_strut_UpperR 25` |
| `POR_CaymanGTS_15 #34` | T | `boneTrunkStrutLowerAimL 48`, `boneTrunkStrutLowerAimR 48`, `boneTrunkStrutUpperAimL 35`, `boneTrunkStrutUpperAimR 35` |
| `POR_CaymanGTS_15 #74` | H | `boneHoodStrutLowerAimL 24`, `boneHoodStrutLowerAimR 24`, `boneHoodStrutUpperAimL 138`, `boneHoodStrutUpperAimR 138` |
| `POR_Hoonigan_91 #84` | H | `boneHoodLinerStrutLowerL 108`, `boneHoodLinerStrutLowerR 108`, `boneHoodLinerStrutUpperL 98`, `boneHoodLinerStrutUpperR 98` |
| `POR_MacanTurbo_19 #52`, `POR_MecanTurbo_15 #17` | T | `boneAimStrutLowerLF 20`, `boneAimStrutLowerRF 20`, `boneAimStrutUpperLF 40`, `boneAimStrutUpperRF 40` |
| `POR_MacanTurbo_19 #8`, `POR_MecanTurbo_15 #87` | H | `boneStrutUpperL 356`, `boneStrutUpperR 356` |
| `POR_Panamera_17 #10` | T | `boneTrunkLinerStrutLower 224`, `boneTrunkLinerStrutUpper 184` |
| `POR_Panamera_17 #83` | H | `boneHoodLinerStrutLowerL 126`, `boneHoodLinerStrutLowerR 126`, `boneHoodLinerStrutUpperL 90`, `boneHoodLinerStrutUpperR 90` |
| `POR_Raymond_17 #12` | T | `boneTrunkLinerStrutLower 332`, `boneTrunkLinerStrutUpper 380` |
| `rad_rxc_15 #40` | T | `boneStrutLowerL 60`, `boneStrutLowerR 60`, `boneStrutUpperL 48`, `boneStrutUpperR 48` |
| `RAM_PowerWagon_17 #80` | T | `boneTrunkLinerStrutLower 220`, `boneTrunkLinerStrutUpper 344` |
| `RAM_RebelTRX_17 #74` | H | `boneHoodStrutLowerL 72`, `boneHoodStrutLowerR 72`, `boneHoodStrutUpperL 112`, `boneHoodStrutUpperR 112` |
| `REN_5Turbo_80 #10`, `REN_5Turbo_HE_80 #25` | T | `boneAimStrutL 462`, `boneAimStrutR 462`, `boneBoltStrutL 570`, `boneBoltStrutR 570` |
| `ren_cliors_13 #26` | T | `boneTrunkStrutLowerL 36`, `boneTrunkStrutLowerR 36`, `boneTrunkStrutUpperL 44`, `boneTrunkStrutUpperR 44` |
| `ren_cliors_13 #88` | H | `bonehoodStrutLowerL 30`, `bonehoodStrutUpperL 72` |
| `REN_ClioWilliams_93 #67` | T0 | `bone_trunkStrutLowerL 37`, `bone_trunkStrutLowerR 37`, `bone_trunkStrutUpperL 216`, `bone_trunkStrutUpperR 216` |
| `REN_MeganeR26R_08 #80` | H | `boneHoodLinerStrut 178` |
| `REN_MeganeRS_18 #7` | T | `boneAimTrunkStrutLower 220`, `boneTrunkStrutLower 296`, `boneTrunkStrutUpper_001 48` |
| `REN_MeganeRS_18 #90` | H | `boneHoodStrutUpperLF 128`, `boneHoodStrutUpperRF 128`, `boneTargetHoodStrutLowerLF 198`, `boneTargetHoodStrutLowerRF 198` |
| `SAL_S7_04 #46` | H | `boneAimStrutLowerLR 228`, `boneAimStrutLowerRR 228`, `boneAimStrutUpperLR 133`, `boneAimStrutUpperRR 133` |
| `SAL_S7_04 #74` | T | `boneTrunk_AimStrutL_lower 462`, `boneTrunk_AimStrutL_upper 682`, `boneTrunk_AimStrutR_lower 462`, `boneTrunk_AimStrutR_upper 682` |
| `STU_GoldenHawkHW_57 #2` | H | `boneHoodStrutLower002 304`, `boneHoodStrutLower003 128`, `boneHoodStrutUpper002 376`, `boneHoodStrutUpper003 112`, `boneStrutLowerL 162+2`, `boneStrutLowerR 162+2`, `boneStrutUpperL 70+8`, `boneStrutUpperR 70+8` |
| `SUB_BRZ_13 #32`, `TOY_GT86_13 #40` | T | `boneAimStrutLowerRR 34`, `boneAimStrutLowerRR001 34`, `boneAimStrutUpperRR 40`, `boneAimStrutUpperRR001 40` |
| `SUB_WRXSTi_08 #98`, `SUB_WRXSTi_11 #95` | H | `boneAimStrutLowerL 42`, `boneAimStrutLowerR 42`, `boneAimStrutUpperL 76`, `boneAimStrutUpperR 76` |
| `SUB_WRXSTI_15 #86` | H | `boneHood_strut_lowerL 108`, `boneHood_strut_lowerR 108`, `boneHood_strut_upperL 68`, `boneHood_strut_upperR 68` |
| `SUN_Tiger_67 #16` | T | `boneTrunk_StrutLower 72` |
| `SUN_Tiger_67 #17` | T0 | `boneTrunk_StrutUpper 96` |
| `TAL_SunbeamLotus_79 #41` | T | `boneAimStrutLowerLR 108`, `boneAimStrutLowerRR 360`, `boneAimStrutUpperLR 699`, `boneAimStrutUpperRR 699` |
| `TOY_CelicaGT_74 #25` | H | `boneStrutL_lower 146`, `boneStrutL_upper 68`, `boneStrutR_lower 146`, `boneStrutR_upper 68` |
| `TOY_CelicaST185_90 #60` | T | `boneStrutLowerL 43`, `boneStrutLowerR 43`, `boneStrutUpperL 93`, `boneStrutUpperR 93` |
| `TOY_LandCruiserArctic_16 #64` | T | `boneAimStrutLowerR 63`, `boneAimStrutUpperR 48` |
| `TOY_LandCruiserArctic_16 #88` | H | `boneAimStrutLowerLR 180`, `boneAimStrutLowerRR 180`, `boneAimStrutUpperLR 97`, `boneAimStrutUpperRR 97` |
| `TOY_SupraRZ_98 #39` | T | `bone_strutLower_L 106`, `bone_strutLower_R 106`, `bone_strutUpper_L 136`, `bone_strutUpper_R 136` |
| `TRI_TR6_70 #7` | T | `boneTrunkLinerStrutLowerL 60`, `boneTrunkLinerStrutUperL 28` |
| `TRI_TR7_79 #61` | H | `boneHoodLinerStrutLower 96`, `boneHoodLinerStrutUpper 24` |
| `TVR_TuscanS_01 #54` | T | `boneTargetTrunkLinerStrutLower 120`, `boneTargetTrunkLinerStrutUpper 228` |
| `ULT_EvolutionCoupe_15 #14` | T | `boneTrunkStrutLowerLR 164`, `boneTrunkStrutLowerRR 164`, `boneTrunkStrutUpperLR 172`, `boneTrunkStrutUpperRR 172` |
| `VAU_CorsaVXR_09 #69` | T | `bone_strutLower 96`, `bone_strutUpper 64` |
| `VAU_CorsaVXR_16 #82` | H | `boneStrutLowerL001 176`, `boneStrutLowerR001 176`, `boneStrutUpperLsxs 300`, `boneStrutUpperR 300` |
| `VAU_InsigniaVXR_10 #72` | H | `boneTargetHoodLinerStrutLower 120`, `boneTargetHoodLinerStrutUpper 144` |
| `VIP_Viper_13 #65` | H | `bonehingestrutL_a 28 U`, `bonehingestrutL_a_lookAt 44`, `bonehingestrutR_a 28 U`, `bonehingestrutR_a_lookAt 44` |
| `VOL_850_97 #74` | H | `strut_upper 268` |
| `vol_v60polestar_15 #83` | H | `bone_StrutL_Upper 88`, `bone_StrutR_Upper 88`, `bone_strutL_lower 176`, `bone_strutR_lower 176` |
| `VW_Baja_70 #73` | H | `boneAimStrutLowerLR 54`, `boneAimStrutLowerRR 54`, `boneAimStrutUpperLR 50`, `boneAimStrutUpperRR 50` |
| `VW_GolfGTI_83 #22` | T | `boneTargetTrunkLinerStrut 208` |
| `VW_GolfR_14 #38` | T | `boneAimStrutLowerLR 244`, `boneAimStrutLowerRR 244`, `boneAimStrutUpperLR 144`, `boneAimStrutUpperRR 144` |
| `VW_GTIVR6_98 #64` | T | `boneTrunkStrutLeftLowerAim 190`, `boneTrunkStrutLeftUpperAim 288`, `boneTrunkStrutRLowerAim 190`, `boneTrunkStrutRUpperAim 288` |
| `VW_SciroccoS_81 #51` | T | `boneParcelShelf_Strut_lower 288`, `boneStrutL_lower 682`, `boneStrutL_upper 462`, `boneStrutR_lower 682`, `boneStrutR_upper 462` |
| `VW_TouaregR50_08 #78` | H | `boneHoodLinerStrutLower 68`, `boneHoodLinerStrutUpper 68` |
| `WM_LykanHyperSport_16 #25` | H | `boneHoodStrutLowerAim 24`, `boneHoodStrutUpperAim 184` |
| `WM_LykanHyperSport_16 #4` | T | `boneTrunkStrutLowerAimL 44`, `boneTrunkStrutLowerAimR 46`, `boneTrunkStrutUpperAimL 44`, `boneTrunkStrutUpperAimR 46` |
| `ZEN_ST1_16 #8` | T | `boneStrutLowerR 144`, `boneStrutUpperR 92` |

</details>

### Damage verification (confirmed runtime)

The final candidate pass over all 759 scenes (`out/final.jsonl`)
selected eleven opaque draws on the five cars above, 6,562 triangles
in total. No other liner draws changed. The two ownership cases
predict different results after `removeAllPanels`. The liner must
leave with the bonnet and the feet must remain in the bay.

The remote ocean runs used `-Damage -DamagePanels` on a parked copy.
The probe logged both driving entries unloaded for that model and
successful `forceOpenPanels` and `removeAllPanels` calls. The driving
car in the screenshot caption is the camera host.

| Parked model | Before | After | Observation |
| --- | --- | --- | --- |
| 304 M4 GTS | ocean-20261227-043430 frame 22 | ocean-20261227-043244 frame 24 | The raised bonnet carries the vent opening, ribs and two latch loops. After removal the bay is clear in frame 44. |
| 307 Monaro GTS | ocean-20261227-052953 frame 72 | ocean-20261227-053033 frame 75 | The lower pivot stays on the inner wing beside the cylindrical motor after bonnet removal. No free strut arm remains. |

### Package costs

Paired one-worker host-free fleets in `out/before` and `out/after`
used the same stock specifications at 8184c5de, varying only the
Forzavista converter. The table counts uncompressed kind 0 bytes.
Reading the MODL index spans and vertex s9 pairs back gives the same
triangle delta in the individual part and the merged part 0, only
in mask 4. The BMW replaces a 66-triangle driving liner. The feet
add to the existing chassis. No extra texture bytes were needed.

| Car | Before | After | Mask 4 net triangles | s9 pair | Role |
| --- | ---: | ---: | ---: | --- | ---: |
| BMW_M4GTS_16 | 10,686,464 | 10,858,496 | +5,344 | 15, 17 | 4 |
| HOL_MonaroGTS_73 | 12,042,240 | 12,054,528 | +260 | 0, 0 | 38 |
| HON_NSXR_05 | 8,843,264 | 8,847,360 | +106 | 0, 0 | 38 |
| HON_NSXRGT_05 | 8,843,264 | 8,847,360 | +106 | 0, 0 | 38 |
| VAU_CorsaVXR_16 | 11,001,856 | 11,030,528 | +680 | 0, 0 | 38 |

## Remaining bay badges and stickers (#1147, confirmed static)

Disassembling the `CarLightScenario.pc.pso` DXBC blobs and shaderbin
CBMP/TXMP tables from `media/_library/Shaders.zip` for the Part 1
programs resolves the remaining unlit bay badges and sticker layers
across five tiers without fitting:

1. **Assembly-level opaque owner**: track opaque pass `0x11` ownership
   by assembly stem (`name`) instead of `(name, id(model))` so split
   `*_a__slod.modelbin` / `*_a.modelbin` pairs (`BUG_Chiron_17`,
   `BUG_Divo_19`, `DOD_ViperGTSACR_99`, `AUD_RS7_13`, `FOR_Coupe_40`,
   `NIS_232_240SXFD_96`, `fer_250lm_65`, and `JEE_DebertiWrangler_13`
   with its 4-tri `blackHole` detail on `trunkbay_a__slod.modelbin`)
   retain their pass `0x38` decals while isolated art on an assembly
   without an opaque draw remains excluded.
2. **`int_symbols` / `w_int_symbols` static unlit branch**: PS 111–131
   (`int_symbols`) and 117–137 (`w_int_symbols`) evaluate `[6].x`
   (`623365166`) by substituting `[0].rgb` (`3877557170`, unclamped)
   while keeping `t16.a`, and evaluate `[6].z` (`3154614827`) with
   controller index `[5].x` from `CB3[4]`; at controller `0` diffuse
   is unchanged and emission is zero. Lifting the `not driving` block
   on `[6].x` and `[6].z` while keeping the `_art_path` gate recovers
   the static unlit plaques (e.g. `AST_One77_10`).
3. **Unified zero-bias badge baking**: `fh4_badge_bake.bake_badge`
   accepts an optional `bias: float | None = None` (defaulting to
   `wheel_emblem`'s gloss bias so `fh4_ext_badges` stays byte-identical;
   `bias=0.0` matches `FORZA_Decal_badge.bay`'s zero-gloss vector).
   All eight `badge_*` / `dnu_badge_*` shaders route through it on
   pass `0x38` (coverage switch on) and pass `0x11` (coverage switch
   off, emitting opaque `alpha=255` into the bay atlas), gated by
   `_art_path` on active texture slots (`fh4_badge_bake.active_paths`)
   so stitches and geometric diamonds (`LAM_DiabloGTR_99`,
   `MOR_3Wheeler_14`, `RIM_Concept2_19`) remain excluded.
4. **Expanded `_art_path` libraries**: admit `mfr_sponsorlogos`,
   `amw_badges` and `mfr_fabric` alongside the existing manufacturer
   swatch libraries.
5. **DXBC-confirmed Part 1 switch, sampling and pass `0x11` extensions**:
   - `m_ch1normglossalphaemissive` (PS 186–198, 869–879) and
     `int_m_ch1normglossalphaemissive` (PS 152–164, 214–227): reflection
     tint map `1284940182` (`t28`/`t21`) at `977636089` when
     `DIFFUSE_MAP` (`259058124`) is on, multiplied by `MULTIPLIER`, and
     F0 lerp from `FIRST` (`2434032491`) using `GLOSS.r` (`2837404023`)
     at `1711498804` when `LERP` (`1898331831`) is on.
   - `ch1diffnormglossalphaemissive` (PS 168–176, 202–214, 877–882) and
     `int_ch1diffnormglossalpha` (PS 117–125, 158–170, 208–215): base
     map `2165207588` (`t17`) at `1972415244` when `BASE_MAP`
     (`83425786`) is on, with `[0]` (`524203945`) applied *after*
     `[0.02, 0.75]` clamping on `ch1diffnormglossalphaemissive`
     (PS 171–173) and *before* clamping on `int_ch1diffnormglossalpha`
     (PS 120–122), plus the same tint map and F0 lerp path. On pass
     `0x11` with `USE_OPACITY` off and `BASE_MAP` on (`_art_path`),
     output `alpha=255` into the bay atlas.
   - `int_ch1_dualsurface_diffuse` (PS 161–171): tint map `1284940182`
     (`t20`) at `977636089` when `DIFFUSE_MAP` (`[9].z`) is on.
   - `int_ch1_normdiffuseopacity` (PS 114–127, 183–185): on pass `0x11`
     with `_NDO_DIFFUSE` (`[7].x`) on, `BADGE_METAL_SWITCH` (`[7].y`)
     off, `USE_OPACITY` (`[8].y`) off and `_art_path` on `t17`
     (`3165326196`), output `alpha=255` into the bay atlas.
   - **Format-aware linear red and wrapped bilinear mask/gloss sampling**:
     DXBC samples sRGB DXGI formats (`29`, `72`, `75`, `78`, `99`) to
     linear float on `.r` (keeping `.a` linear) and uses linear-wrap
     filtering across mismatched-resolution gloss/mask textures. Decoding
     red through `_SRGB_TO_LINEAR` for sRGB DDS formats (e.g.
     `por_944turbo_89` attachment 20 mesh 6, DXGI 99 `BC7_UNORM_SRGB`:
     2,098 fewer falsely surviving cutout texels, crop `(65, 153)`
     encoded `156 -> linear 85`) and resampling secondary gloss/mask
     channels via floating-point wrapped bilinear (`fh4_badge_bake._sample(..., clamp=False)`)
     eliminates the 8-bit clamped resize mismatch on `HON_CivicTypeR_18`
     and the other mismatched-resolution gloss cars.

### Paired roster survey and builds

Comparing baseline `d30849dd` against the changes across all 759 stock
FH4 player cars:

- **Roster coverage**: 137 cars gain draws (+10 first-time artwork cars,
  `567 -> 577`: `AUD_RS4_06`, `BMW_M3GTR_05`, `BMW_Z4_11`,
  `BUG_Chiron_17`, `BUG_Divo_19`, `LEX_LFA_10`, `MAS_A6GCS53_53`,
  `POR_46_356SL_51`, `WM_LykanHyperSport_16`, `por_928gts_93`), adding
  200 source draws / 6,200 triangles (0 regressions; 4 non-art stitch /
  diamond draws on `badge_ch1difnormglossao`, including 140 stitch
  triangles on `RIM_Concept2_19`, stay excluded). In addition to those
  137 cars, 23 existing artwork cars receive pixel-only DXBC fixes with
  unchanged draw/triangle counts (160 cars with changed artwork total):
  2 existing `badge_ch1difgloss` cars (`MRS_Minor_53`: `122,634 ->
  119,568` covered texels; `MRS_MinorIITraveler_53`: `55,753 -> 53,306`
  covered texels) from sharing `bake_badge`'s sRGB linear-red coverage,
  4 existing cars with DXGI 99 sRGB opacity/gloss masks
  (`CHE_Corvette_20`, `FOR_MustangGT390_68`, `JAG_EtypeLightweight_64`,
  `for_superdeluxewoody_46`), and 17 existing dual-surface/CH1 cars
  with mismatched gloss/mask resolutions upgraded from 8-bit clamped
  resize to floating-point wrapped bilinear sampling.
- **Shader and atlas-page budget**: opaque pass `0x11` draws share the
  existing `FORZA_Decal_badge.bay` shader type without introducing a
  new shader. Across the roster, 12 cars gain an additional atlas page
  (each page installs a texture + MACO: the 10 first-time artwork cars,
  including `por_928gts_93`'s first 348,288-byte page, plus
  `TVR_Griffith_18` and `fer_250lm_65` moving from 1 to 2 pages). Total
  bay DDS grows from 615,935,232 to 688,343,168 bytes (+72,407,936);
  peak DDS among changed cars is 5,679,744 bytes (5.42 MiB on
  `FER_GTC4Lusso_17`), well under the 32 MiB read cap.
- **Closed-lid check**: 0 newly added artwork draws protrude > 1 mm
  above closed bonnet/boot surfaces; `fh4_ext_badges` exterior badge
  textures remain SHA-256 byte-identical.

Paired `--host-free` fleet builds on `d30849dd` before vs after (all 14
packages pass `dsfcar.validate` and archive lint with 0 issues; kind 1,
kind 2 and `picture.dds` are byte-identical on all 7 cars):

| Car | Artwork T before | After | Kind 0 before | Kind 0 after | Delta | Intact closed-lid diff |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| BUG_Chiron_17 | 0 | 56 | 9,666,560 | 11,071,488 | +1,404,928 | 19 px rear / 4 px rear3q (`badge.bay` through open W16 deck) |
| AST_One77_10 | 42 | 148 | 10,350,592 | 11,747,328 | +1,396,736 | 0 px |
| FOR_MustangCobraR_00 | 240 | 993 | 12,881,920 | 15,699,968 | +2,818,048 | 9 px front (`badge.bay` behind grille/lamp opening) |
| BMW_M5_18 | 28 | 132 | 10,027,008 | 10,027,008 | +0 | 0 px |
| BMW_M6_13 | 11 | 61 | 10,526,720 | 11,218,944 | +692,224 | 0 px |
| HON_CivicTypeR_18 | 63 | 69 | 12,070,912 | 12,070,912 | +0 | 0 px |
| MAZ_RX7_97 (control) | 0 | 0 | 8,876,032 | 8,876,032 | +0 | 0 px (full CHNK byte-identical) |

## Loaded player exterior (#1319, confirmed static)

In PC 1.04 `Driver.exe`, the selector at `0x87A1A4` tests the player
flag at `+0x12AB` (`0x87A23B`). At `0x87A27C` it checks the two
vehicle-detail spool slots via `0x5A8510`. The loaded path selects
mask 2 at `0x87A29B`. The unloaded fallback at `0x87A2C4` selects
mask 4. At `0x8A633E–0x8A63AB` mask 2 resolves through the exterior
UPVH LOD link to VEHC kind 2. See also [vehicle submission](gui-assets.md)
at `0x8A8A50`. Only one entry draws. Changing kind 0 mask 8 would
leave the loaded player's flat engine photo in place.

The 759 packed stock exteriors have 5, 6, 8, 9 or 10 MODL parts
(36, 59, 89, 49 and 526 cars respectively). Following each part UID
back through the UPVH exterior link gives the merged body (type 5,
role 256), gauge cluster and suspension (185, 188, 190), wheel models
(27–30, also 42/43 on six-wheel cars) and optional hubs (155–158).
The chassis (38, 759 records), bonnet (4, 726) and boot (5, 699)
all have LOD link -1. Kind 0 has separate panel draws. Kind 2 carries
the same panel slot/model pairs in semantic 9 of part 0.

Use the assemblies actually installed at mask 4, including the existing
numbered-engine exclusion, bundled bays and chassis-side liner mounts.
Separate the exterior's own coarse ranges during panel assignment,
compact them out and install the detail before the part 0 merge.
`_finish` uses the exterior damage field for s9, s12, UV1 and normals
without growing panel boxes. The shared TEXCs stay in kind 0. Kind 2
uses the original cell centres and mapped artwork UVs with its own
`Chassis_LOD1` and decal colour/depth MACOs and `PAINT_LOD1` for
selectable paint.

### Stock package replay

On ocean, generate one `fh4 stock --host-free --all` manifest and run
`fh4 fleet` on it three times. Compare the original player exterior,
an engine + enginebay trial (including bundled bays), and all installed
assemblies. The trial filters only the exterior owners, draws and
referenced pages. Both trials keep the full entry's palette layout.
Measure the parsed entries from each package. MODL is the payload
inside NONR, DRSP includes its child table, and the VEHC read includes
sector rounding. Count draw references across all MODL parts, including
shared submodels, and also count distinct SBMCs. Package totals sum
whole `car.sp` streams raw and after `compress_car_sp(..., "deflate")`
(DSFZ), excluding ZIP wrappers and garage pictures.

| Measure (bytes unless counted) | Original | Engine + bay | All |
| --- | ---: | ---: | ---: |
| Changed kind 2 entries | 0 | 539 | 711 |
| Changed garage picture DDS files | 0 | 452 | 645 |
| Peak NONR | 2,048 | 2,064 | 2,064 |
| Peak MODL | 1,988 | 2,012 | 2,012 |
| Peak DRSP | 13,439,984 | 14,588,912 | 14,848,160 |
| Peak DRSP children | 100 | 104 | 104 |
| Peak MDXN | 13,443,072 | 14,592,000 | 14,852,096 |
| Peak VEHC read | 13,459,456 | 14,606,336 | 14,868,480 |
| Peak draw references / part 0 / distinct SBMCs | 71 / 55 / 63 | 73 / 57 / 65 | 73 / 57 / 65 |
| Total draw references | 38,022 | 39,167 | 40,090 |
| Total raw | 17,174,339,584 | 17,829,851,136 | 18,077,503,488 |
| Total DSFZ | 4,332,418,621 | 4,601,592,444 | 4,704,819,557 |
| Peak raw | 33,357,824 | 34,766,848 | 35,053,568 |
| Peak DSFZ | 8,593,508 | 9,153,519 | 9,782,790 |

All 2,277 packages passed archive lint, `dsfcar.validate` and an
independent `port_car.check_entry` on kind 2. Every MODL reference
resolved, all masks were 2 and no SBMC exceeded 65,535 triangles.
The [limits](spool-limits.md) are 4,096 bytes of NONR including
MODL, 1,100 children and 33,554,432 bytes per read. The largest
whole stream spans multiple entries. `SHE_1000_12` has the largest
read. No retry or LOD reduction was needed. No kind 2 contains a TEXC.

Use all assemblies. Compared with the original this costs 903,163,904
raw and 372,400,936 DSFZ bytes, versus 655,511,552 and 269,173,823 for
engine + bay alone. The largest increase is on `POR_356RSREmory_60`
(4,538,368 raw, 1,879,221 DSFZ). `FER_812Superfast_18` gains the most
draws (9). The full and exterior reports agree on every assembly's
pair, vertex, triangle, paint and artwork counts, including 419 engines,
479 engine bays, 584 boot bays, 533 bonnet liners, 480 boot liners and
two sets each of bonnet and boot mounts. Counts overlap. All 48 cars
without detail keep their entries and pictures unchanged.

Kind 1 is byte-identical throughout. In kind 0, 12 cars (9 in the
engine trial) differ only in a TEXC UIDC and its matching MDID entry.
The changed UID is referenced by a kind 2 `Chassis_LOD1` MACO.
Texture payloads, material data and geometry in kind 0, including
mask 8, match throughout. Garage pictures render kind 2, so the DDS
counts include detail visible through glass and gaps.

### Paired verification

Build the same six stock specifications twice. Compare source triangles
after placement at 1/4096 m against packed kind 2 part 0 by multisets
of three positions, ignoring winding. Hide only UPVH type 1 role 4
in the offline renderer (clear its visibility mask at +0x32) and keep
the camera fixed on the original bonnet bounds.

| Car | Photo triangles before → after | 3D matches after | Raw byte delta | DSFZ byte delta |
| --- | ---: | ---: | ---: | ---: |
| GMC_Vandura_83 | 74 → 0 | 32,299 bundled engine | +1,531,904 | +638,480 |
| TAL_SunbeamLotus_79 | 62 → 0 | 23,417 engine + 20,526 bay | +1,777,664 | +686,077 |
| FER_F142_10 | — | 4,503 numbered engine retained | +450,560 | +186,501 |
| BMW_2002Turbo_73 | — | no replacement | 0 | 0 |
| HOT_2JetZ_18 | — | — | +1,945,600 | +802,001 |
| MCL_600LT_19 | — | — | +3,543,040 | +1,506,937 |

The Talbot also shares 31 triangle positions between a second driving
trim range and the SLOD bay. Both stripped views expose the 3D engine.
The Ferrari gains only the boot bay and two liners. The 2JetZ's
66,492-triangle boot bay exercises the primitive split.

Run `render_compare diff` separately for full and exterior, using the
FH4 source reader and atlas, with `interior=False` for single-entry
submission. The BMW skips on equal inputs. All 45 full comparisons
(nine view/lighting combinations on five cars) match pixel for pixel.
Exterior regions are GMC added/body (including cargo detail through
glass), Talbot added/trims, Ferrari added/front_lamps/trims (including
lid edges), McLaren added behind the rear openings. The 2JetZ is below
the region threshold with up to 161 changed pixels at 800×450.
All twelve packages pass archive lint and `dsfcar.validate`.
Local evidence is under `out/1319/` (stats, `tri.log`, `open2.py`,
`out/solo/{full,exterior}`). No in-game motion check. The headless
series was cancelled at the host RAM gate before launch.

## Preserving non-replaced driving draws (#1345, confirmed static)

Extending `Replacement.separate` to `mask == 2` (`kind 2` clean
exterior) in `#1336` (`03e42d6d`) popped every subsection carrying
`assembly` in a replaced assembly (`engine`, `enginebay`, `trunkbay`,
`hoodliner`, `trunkliner`), even when `fh4_forzavista.collect` skipped
that draw. On `AMC_Rebel_70`, the exterior hood tachometer lives in
`Hood/hoodliner_a.modelbin` as shared `LODS0` meshes (`mask & 3 == 3`):
`collect` takes the two opaque `TachPod_a_LODS0` housing draws (`29 +
104` tris on `boneHood`) but skips `TachPod_a_LODS0|TachPod_label_a_LODS0`
(`int_gauges`, pass `0x38`, `30` tris) and `tach_a_LODS0` (`needle_orange`,
`boneTach`, `10` tris), so `separate` dropped both and left a hollow pod
in `kind 2` (and hid `#1304`'s bonnet binding `(15, 17)` on the needle).

### 759-car audit

Auditing all 759 stock FH4 player scenes (711 with replaced Forzavista
assemblies) classifies every exterior driving draw inside a replaced
assembly by `collect` outcome:

| Category | All LODs | `lod 1` (`kind 2`) | Cars (`lod 1`) | `lod 3` (`kind 0`) | Disposition |
| --- | ---: | ---: | ---: | ---: | --- |
| Coarse numbered-only (`not_slod_mesh`) | 14,329 | 4,935 | 570 | 2,934 | Strip (coarse proxy replaced by SLOD; except coarser LODs of a preserved non-lid bone below) |
| Shared `LODS0` collected (`0x11`) | 1,079 | 1,079 | 284 | 0 | Strip (re-emitted by `Replacement.install`) |
| Shared `LODS0` collected (`0x38`) | 52 | 52 | 30 | 0 | Strip (re-emitted in bay artwork atlas) |
| Shared `LODS0` skipped (`0x38`, `int_gauges`) | 2 | 2 | 2 | 0 | **Preserve** (non-cutout printed dial/label face) |
| Shared `LODS0` skipped (`0x38`, cutouts) | 146 | 146 | 66 | 0 | Strip (opacity-masked screws/rivets/patterns/livery excluded by `artwork()`) |
| Shared `LODS0` skipped (`0x1c`/`0x3c`) | 23 | 23 | 21 | 0 | Strip (7 `car_tinthack` tint planes, 16 glass/lens draws outside cutout path) |
| Shared `LODS0` skipped (`0x11`, non-lid bone) | 28 | 28 | 5 | 0 | **Preserve** (independent bone outside `hood`/`trunk` open/close GR2 clips and, for lid descendants, lid-bound in the driving model; plus 4 coarser `LOD3` draws on `LEX_ISF_09`) |
| Shared `LODS0` skipped (`0x11`, lid-clip / `root` / unbound lid-descendant bone) | 177 | 177 | 50 | 0 | Strip (128 articulated struts/hinges, 48 lid-animated sub-parts/root hinges, and 1 unbound `boneHood001 -> root_boneHood001 -> boneHood` sub-panel on `TVR_TuscanS_01`) |

Two data-derived classes are preserved across `Replacement.separate`
without touching `fh4/parts.py`:

1. **Shared `LODS0` `int_gauges` on pass `0x38`** (no `USE_OPACITY`
   cutout switch): `AMC_Rebel_70` (`TachPod_a_LODS0|TachPod_label_a_LODS0`,
   30 tris) and `BEN_TurboR_92` (`trunkLiner_label_a_LODS0`, 2 tris).
   All other 146 skipped `0x38` `LODS0` draws across the roster bind
   opacity cutout masks (138 with `USE_OPACITY = True` in `screws/`,
   `geometricpatterns/`, `donotuse/`, etc., including `TAL_SunbeamLotus_79`'s
   four trunk-bay screws/rivets; 8 `carpaint_standard*` with screw/livery
   masks) and remain stripped.
2. **Opaque `0x11` unskinned non-assembly bones outside `hood_open` /
   `hood_close` / `trunk_open` / `trunk_close`**: bones present on a
   shared `LODS0` mesh that are not `BONES[assembly][0]`, not collected
   by `_strut_mesh`, not `root`/`<root>`/`root_*`, and have neither the
   bone nor any ancestor below `boneHood`/`boneTrunk` in the lid
   open/close GR2 clips. Any draw whose bone is `boneHood`/`boneTrunk`
   or descends from it in either the modelbin or GR2 skeleton is only
   preserved when its driving subsection itself carries that lid
   binding (`LidSection` or `hooda`/`trunk`), preventing lid-descendant
   geometry from ever staying on chassis `(0, 0)` (excluding
   `TVR_TuscanS_01`'s `boneHood001 -> root_boneHood001 -> boneHood`,
   which has no driving lid binding). Coarser numbered driving LODs of
   those same preserved bones in the same modelbin are also preserved
   so `kind 0` (`mask 4`) keeps them too. Across all 759 cars this
   matches 5 cars (28 `LODS0` draws + 4 `LOD3` draws; **6 cars total**
   combined with `int_gauges`, leaving 705 Forzavista cars untouched):
   - `AMC_Rebel_70` (`hoodliner`, `boneTach -> boneHood` — `tachometer.gr2`, `LidSection` on bonnet `(15, 17)`, 10 tris)
   - `LEX_ISF_09` (`enginebay`, `boneWiperL/R`, `boneBladeL/R` — `wiperFront.gr2`, 2,564 `LODS0` tris + 71 `LOD3` tris)
   - `REN_5Turbo_80` and `REN_5Turbo_HE_80` (`enginebay`, `boneStorage`, `boneStorageDoor` — `storage_open.gr2`, 2,458 tris each)
   - `for_superdeluxewoody_46` (`trunkliner`, `boneRoof`, `boneRoof_Hinge` — `roof_open.gr2`, 610 tris)

`fh4_forzavista.collect` records each preserved mesh as a `_Preserved`
entry in `forzavista` (with `positions`, `normals`, and optional
`lid_bone` so `fh4._apply_rake_pitch` pitches it in lockstep with
`body`). `Replacement.separate` matches triangles using a `0.1 mm`
3x3x3 centroid spatial hash and `1 nm` winding-preserving cyclic
corner tolerance (immune to `.5` rounding boundaries across float64
rake pitch, zero overlap with stripped meshes on all 6 cars, and zero
cost on the other 705 cars where `preserved` is empty).

### Paired verification

Paired host-free builds (`fh4 fleet --manifest`, baseline `d8dfe7a9`)
across 5 affected cars and 4 controls (`0` `dsfcar.validate` errors
across all 18 packages):

| Car | `kind 2` `dT` | `kind 0` (`mask 4`) `dT` | Restored `s9` pair(s) | `car.sp` / `picture.dds` |
| --- | ---: | ---: | --- | --- |
| `AMC_Rebel_70` | +40 | 0 | `(15, 17)` (bonnet: 30 face + 10 needle) | `kind 2` +0 B / same pic |
| `BEN_TurboR_92` | +2 | 0 | `(20, 23)` (boot: 2 `int_gauges` label) | `kind 2` +0 B / same pic |
| `LEX_ISF_09` | +2,564 | +71 (+142 serialized) | `(0, 11)`, `(0, 0)` (chassis wipers) | `kind 2` +16,384 B / wipers visible |
| `REN_5Turbo_80` | +2,458 | 0 | `(0, 0)` (rear storage compartment) | `kind 2` +12,288 B / changed pic |
| `for_superdeluxewoody_46` | +610 | 0 | `(0, 0)` (upper liftgate) | `kind 2` +4,096 B / changed pic |
| `TVR_TuscanS_01` (lid-descendant guard) | 0 | 0 | — | 100% byte-identical (0 chassis tear-off tris) |
| `GMC_Vandura_83` (control) | 0 | 0 | — | 100% byte-identical (0 flat photo tris) |
| `TAL_SunbeamLotus_79` (control) | 0 | 0 | — | 100% byte-identical (0 flat photo tris) |
| `BUI_GSX_70` (control) | 0 | 0 | — | 100% byte-identical (0 flat photo tris) |

## Front bay crush routing, outer-shell clamping, and pure-metal SLOD chrome (confirmed static)

### 1. Front-half bay & mount routing to `role 37` (`FRONT_STRUCTURE`) and `s12` clamping

`fh4_forzavista.replacement()` previously bound all bay/mount assemblies
(`engine`, `enginebay`, `trunkbay`, `hoodmount`, `trunkmount`) to
`damage.chassis` (`role 38`), which `Driver.exe` leaves uncrushed (`f = 0`)
on front impact. On front-engine cars and mid-engine cars with a front trunk
bay (`for_gt_05`, `FER_355Berlinetta_94`), rigid `role 38` bays projected past
the crushed front bumper/bonnet at `f = 1` (e.g. `AUD_S1_15` `+156.5 mm` nose /
`+597.5 mm` hood, `FER_F12_13` `+255.6 mm` nose / `+572.1 mm` hood,
`ACU_RSXTypeS_02` `+101.8 mm` nose / `+414.5 mm` hood, `FOR_14_FiestaGRC_17`
`+106.4 mm` nose / `+616.3 mm` hood, `FOR_SVTRaptor_12` `+23.9 mm` nose /
`+775.6 mm` hood).

- **Role routing (`fh4_forzavista._bay_owner_pair`):** For each assembly in
  `("engine", "enginebay", "trunkbay", "hoodmount", "trunkmount")`, compute the
  placed DSF Z centroid (`+Z` forward) against `damage.forza_box.centre[2]`.
  Front-half assemblies (`z_cent > mid_z`) bind to `damage._first((37,))` when
  the host has a `role 37` part (falling back to `damage.chassis` only if
  absent); rear-half bays stay on `role 38` (`damage.chassis`). On front-engine
  cars (`AUD_S1_15`, `FER_F12_13`, `ACU_RSXTypeS_02`, `FOR_14_FiestaGRC_17`,
  `FOR_SVTRaptor_12`), `engine`/`enginebay`/`hoodmount` route to `role 37` and
  `trunkbay` stays on `role 38`; on mid-engine cars (`FER_355Berlinetta_94`,
  `for_gt_05`), front `trunkbay` routes to `role 37` and rear
  `engine`/`enginebay` stay on `role 38`.
- **Outer-shell & wheel-cylinder `s12` clamping (`damage/inner_core.clamp_forzavista_crush`):**
  Invoked from `DamagePlan.full_lod` (`mask == 4`) and `DamagePlan.exterior`
  (`mask == 2`) right after `vista.install(...)` on every newly installed
  `role 37` Forzavista submodel (tracked by monotonic `s.uid` so removing
  `self.coarse` never skips or aliases newly appended bay submodels). Reuses
  the cached `CoreEnvelope`, `_dense_crushed_shells`, `_crushed_shell_grids`,
  and `mesh_fields._clamp_to_wheel_cylinders` with zero duplicate envelope
  work, and caches clamped `s12` per `(field_key, raw_p0)` on
  `dmg._vista_clamp_cache` so `mask == 2` reuses `mask == 4` and only runs
  dense tightening on the delta vertices whose initial `p1` differs (cutting
  `AUD_S1_15` `mask 2` clamping from `1,090 ms` to `86 ms`). Retracts only
  `s12` (`p1`) inside the crushed outer shell (`yc1_full`, `zf1_eff`, `x_side`,
  plus 100-slice dense containment over `f in {0.01..1.00}` comparing each
  slice `dense[k]` against `dense[0]` at the **same** `(px(f), py(f), pz(f))`
  cell with firewall lower bound `z_fw = min(p0.z, env.z_front_firewall)` so
  stepping across a 5 cm raster boundary cannot trigger `1/f` overshoot) and
  inflated front wheel cylinders (with float16 rounding back-off along
  `p1 -> p0`), leaving intact `p0` 100% byte-identical and recomputing `s5`
  damage normal deltas via `_write_normal_deltas`.

### 2. Pure-metal high-reflectance SLOD draws routed to DSF Chrome

On `AUD_S1_15`, bare aluminium SLOD draws — `enginebay_a__slod`
`aluminum_alpha_26` (`int_ch2_simplenormalao_glossvar`,
`D = (0.0048, 0.0048, 0.0048)`, `F0 = (0.9132, 0.9215, 0.9245)`) and
`engine_a` `aluminum_clearCoat_rough_002_03` (`int_clc_metalch2normalch1mask`,
`D = (0, 0, 0)`, `F0 = (0.9132, 0.9215, 0.9245)`) — baked via
`D * (1 - F0) + F0` into chalk-white `(245, 246, 246)` cells on the flat
unreflective Forzavista diffuse palette.

**759-car SLOD `diffuse` vs `F0` audit (all 759 stock FH4 player scenes,
`26,824` fixed SLOD draws, 0 errors):**

| Population | Draws | Observed `diffuse` / `F0` distribution |
| --- | ---: | --- |
| Diffuse-bearing shaders (`int_ch2_*`, `int_simplediffuse`, `ch2diff*`) | 16,812 | Dielectrics (`max(D) > 0.02`): `4,599 / 4,721` (`97.4%`) have `F0 <= 0.05`; **0 draws** in the gap `F0 in [0.075, 0.175]` |
| Low-diffuse conductors on diffuse-bearing shaders | 3,036 | `3,020 / 3,036` (`99.5%`) sit at Forza's exact `0.0048` black diffuse floor (`max(D) <= 0.02`) with metallic `F0` |
| Pure metal shaders (`ext_simplemetal`, `m_ch1/2normglossalphaemissive`, `int_m_*`) | 4,064 | Zero diffuse term (`D = 0`), metallic `F0` (including `DIFFUSE_MAP`/`LERP` on `m_ch1normglossalphaemissive`) |
| Clear-coat metal shaders (`int_clc_metalch2normalch1mask`, `clc_metalch2normalch1mask`, `clc_ch2norm_ch1knockoutmask`) | 395 | Decoded linear `(D, F0)` (`clc_metalch2normalch1mask` blends `(1 - w) * [1940513503]` diffuse against `w * ([2475239088] * [2221386404])` metal specular with `w = [2263846833]`, matching `fh4_calipers.py:489-493`) |
| Physical achromatic bare conductors (`max(D) <= 0.02`, `min(F0) >= 0.50`, `(max(F0) - min(F0)) / max(F0) <= 0.10`) | **3,391** (**557 cars**) | `1,771 / 1,771` (`100%`) at `min(F0) >= 0.65` are neutral aluminium/steel/chrome; tinted conductors (`brass_satin_29` `(0.625, 0.425, 0.21)`, copper, gold, tarnished titanium `(0.503, 0.427, 0.342)`) stay on the coloured palette |

- **Rule (`fh4_forzavista.is_pure_metal_chrome`, `Replacement.install`):**
  Non-primary-paint SLOD draws on decoded constant-input shaders with
  `max(D) <= 0.02`, `min(F0) >= 0.50`, and relative chroma spread
  `(max(F0) - min(F0)) / max(F0) <= 0.10` set `Draw.chrome = True` and split out
  in `Replacement.install()` onto `GLOBAL_LOD_Chrome` (`CHROME`, stride 32,
  `kind 0`) and `GLOBAL_Chassis_Chrome` (`CHROME_LOD1`, stride 32, `kind 2`)
  with `CHROME_UV`, preserving `s9`/`s12` damage and `clamp_forzavista_crush`.
- **Verification on `AUD_S1_15`:** `5` pure-metal SLOD draws (`1,941`
  triangles: `engine 1,175`, `enginebay 732`, `trunkbay 34`) move from the flat
  diffuse palette to `CHROME` / `CHROME_LOD1`; bright chalk-white fixed draws
  (`min(rgb) >= 240`) drop to **`0`**.

### Paired verification (7 host-free FH4 builds, baseline `25df22a2`)

All `14 / 14` packages pass `dsfcar.validate == []`, keep `kind=1` DriverEye
100% byte-identical, and add `0` `mask=1` shadow triangles. Across 5 intact
exterior views (`front3q`, `rear3q`, `side`, `front`, `rear`, `640x360` day,
`1,152,000` px/car) on both `k0m4` and `k2m2`, only `0.000%–0.032%` of pixels
differ (`>20` RGB), exclusively where previously chalk-white bay metal turned
dark metallic chrome through grilles or previously see-through single-sided
bumper/arch undersides gained dark `TRIM` backing. Every front-bay `role 37`
vertex stays strictly forward of the firewall (`verts < min(p0.z, z_fw) == 0`,
`past_rear == 0`), with bounded `max(|p1 - p0|) <= 1.484 m` and `0.00 mm`
nose/hood protrusion:

| Car | Front bay `role 37` assemblies | Chrome tris added (`m4`) | `f=1` nose / hood protrusion | `min(p1.z)` / `max(\|p1-p0\|)` |
| --- | --- | ---: | --- | ---: |
| `AUD_S1_15` | `engine`, `enginebay` (`trunkbay` -> `38`) | `+1,941` | `0.00 / 0.00 mm` (was `156.5 / 597.5 mm`) | `0.913 m` / `1.019 m` |
| `FER_355Berlinetta_94` | `trunkbay` (`enginebay` -> `38`) | `+0` | `0.00 / 0.00 mm` (was `0.5 / 191.8 mm`) | `1.400 m` / `0.890 m` |
| `FER_F12_13` | `engine`, `enginebay` (`trunkbay` -> `38`) | `+4,332` | `0.00 / 0.00 mm` (was `255.6 / 572.1 mm`) | `0.453 m` / `1.484 m` |
| `for_gt_05` | `trunkbay` | `+11` | `0.00 / 0.00 mm` (was `0.0 / 160.2 mm`) | `1.096 m` / `0.866 m` |
| `ACU_RSXTypeS_02` | `engine` (`trunkbay` -> `38`) | `+12,989` | `0.00 / 0.00 mm` (was `101.8 / 414.5 mm`) | `1.065 m` / `0.917 m` |
| `FOR_14_FiestaGRC_17` | `engine`, `enginebay` (`trunkbay` -> `38`) | `+4,180` | `0.00 / 0.00 mm` (was `106.4 / 616.3 mm`) | `0.958 m` / `1.066 m` |
| `FOR_SVTRaptor_12` | `engine`, `enginebay` | `+8,329` | `0.00 / 0.00 mm` (was `23.9 / 775.6 mm`) | `1.243 m` / `1.246 m` |
