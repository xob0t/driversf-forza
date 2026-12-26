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
masks, the shadow hull, kind 1 or kind 2.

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
