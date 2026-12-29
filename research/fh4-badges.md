# FH4 exterior and DriverEye badges (#1239, #1313, confirmed-static)

At b94b26dc the driving exporter reduced the Civic's CLC badge to a
colour swatch and left the Mustang's pony without a resolved colour.
Both paths lost the coverage texture. The driving exporter now sends
admitted exterior draws through the existing FORZA_Decal passes.

## Shader evidence

Read the Steam media _library/Shaders.zip on ocean. For each directory
below, inspect its same-name .shaderbin and disassemble both
*CarLightScenario.pc.vso and *CarLightScenario.pc.pso without the Simple
prefix variant, using D3DDisassemble with flags 0. The table gives byte
offsets into each bundle and one-based listing lines including the header.
CBMP, TXMP and SPMP payloads start with a uint16 count followed by
22-byte records (uint32 hash, uint16 byte offset or register, GUID).
CB0[0][i] is abbreviated [i]. The eight vertex programs all emit
`mad o0.xy, v4.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx`.
These are transformed UV0. Undo the reader's Blender V flip before PS tiling.

| Program | CBMP / TXMP (hex) | PS colour / coverage | Enabled coverage source |
| --- | --- | --- | --- |
| badge_ch1difnormglossao | 704 / 8d4 | 132–154 / 717–718, 797–809 | [10].z selects t23.a |
| dnu_badge_ch1difnormglossao | 764 / 934 | 131–153 / 716–717, 796–808 | [10].z selects t23.a |
| badge_ch1difgloss | 674 / 7d8 | 131–153 / 757–764 | [8].x selects t16.r |
| badge_ch1difnormglossao_rtint | 794 / 964 | 132–156 / 719–720, 799–811 | [10].z selects t23.a |
| badge_metal_ch1normalglossopacitylocalao | 8a4 / a1c | 131–146 / 709–710, 787–791 | [8].x selects t22.a |
| badge_simplemetal | 674 / 780 | 128–136 / 699–700, 764–779 | [5].z selects t21.a |
| badge_clc_diffusemetallerpch1masknorm | 858 / 9bc | 134–149 / 706–707, 768–772 | [7].z selects ramp(t22.a) |
| badge_clc_2metaldiffuselerpch1 | 7ac / 93c | 135–153 / 714–715, 786–790 | [9].y selects ramp(t23.a) |

The eighth roster member has the dnu_ prefix. The distinct
dnu_badge_ch1difgloss program in the archive has no selected draws.
Coverage when disabled is 1. Only the two CLC variants compute
`ramp(a) = saturate((a - 0.3) * 2.5)`. Keep straight RGB at all alpha
values. Neither diffuse alpha nor gloss is a substitute for coverage.

### Clean material equations

Letters below denote linear RGB except scalar weights. These are the
material terms before weather, occlusion, view and direct lighting.
Parameter hashes common to the wheel path are in fh4_emblems.py.
The extra reflection tint is hash 1284940182 with scale 977636089.

* Ordinary CH1, DNU and CH1 gloss use switches [9].xyz ([7].xyz
  on gloss). With x set, clamp diffuse RGB to [0.02, 0.75] and take
  w from the same sample's alpha. Otherwise D = [0] and w = gloss.r.
  Diffuse/gloss are t16/t17 (t17/t18 on gloss), scaled by [4].xy/zw.
  With y set T is t26.rgb (t25 on gloss) at [5].xy, otherwise T = [2].
  H = T × [3]. With z set F0 = lerp([1], H, w), otherwise H.
  [5].zw scales the coverage source.
* RTint has the same switches and samples. With x clear D = [0] × w.
  The constant T becomes [1]. F0 = lerp(T × [2], [3], w) with z set,
  otherwise [3]. CBMP maps [2] to FIRST here.
* Local AO has D = 0. [7].x switches between t25.rgb/a at [3].xy
  and [1] with t16.r at [3].zw. These give T and w.
  [7].y selects lerp([0], T × [2], w) or T × [2]. Coverage uses [4].xy.
* Simple metal uses [5].x to select (D, F0) = (0, [1] × [2]) or
  ([0], 0.04). Coverage uses [3].xy.
* CLC selects min(t17.rgb, 0.75) and t17.a on **unscaled** UV0
  with [7].x, otherwise [0] and t16.r at [4].xy. With [7].y clear
  force the weight w to 1. D = C × w and F0 = lerp([1], [2], w).
  Coverage uses [4].zw.
* Two-metal CLC selects clamp(t18.rgb, 0.02, 0.75) on unscaled UV0
  or [0] via [9].x. Always use w = t16.r and v = t17.r at [5].xy/zw.
  D = C × w × v and F0 = lerp([1], lerp([2], [3], w), v).
  The second mask and scale have hashes 1944199385 and 4223801439.
  fh4_forzavista.bind retains [1] (2764571043). Coverage uses [6].xy.

CH1 lines 1716–1728 transmit D through (1 − F0). As on the
[wheel path](fh4-paint.md), equate clean normal-incidence reflectance
R = D × (1 − F0) + F0 to FORZA_Decal's trim branch
`lerp(trim, reflected, F)` under unit diffuse and reflection.
Use f = decals.spec("wheel_emblem", {}).gloss[2] = 0.060163759344962604
(Fresnel scalar 1). Bake sRGB of saturate((R − f) / (1 − f)),
rounding RGB and linear coverage to nearest uint8. R below f clips to
zero ink. A single RGB texture cannot reproduce angular response,
normal perturbation, local AO or gloss variation.

### Sampling and packing

DX10 formats 99, 29 and 72 decode sRGB on RGB only, including sampled
red masks. The latter two occur on Bosch artwork on the two Porsche
356s and the Jaguar XFR-S reflection tint. Formats 98 and 28 read
linear UNORM. BC4 (80) and BC5 (83) supply 0 for missing RGB components
and 1 for missing alpha. Reject unsupported or incomplete active inputs.

Use the finest active mip-zero grid per axis and bilinear taps on
smaller inputs, in linear space. s1 is LinearWrap (see
[wheel sampler evidence](fh4-paint.md)). In the 8,981 draws the SPMP
material sampler for mapped colour (4027804077 or 2830664354) consistently
has type-7 words (1,1,4), and s12 normal sampler 4004298235 on CLC and
local AO has (3,3,6). Interpret U/V as D3D wrap (1) and clamp (3).
Keep RGB and alpha addressing independent in the gutters. This is a
mip-zero bake, with no claim of equivalent runtime anisotropic filtering.

Require finite referenced source coordinates and scaled coordinates
inside [0,1] inclusive, with one common positive active scale. No
epsilon, per-corner modulo or clamping of geometry. Group equal RGBA
grids with matching border semantics, union their sampled bounds and
extend by half the final mip footprint (4 base texels for four mips)
plus half a binary16 step immediately below 1 (0.5 texel at 2048).
Round outward to whole final-mip BC3 blocks (32 base texels). Skyline
pack complete cells into one 2048-square sheet, rejecting the group
that would exceed capacity. Only filter padding samples beyond edges.
An empty plan allocates no image. A populated plan costs 16 MiB before
compression, plus temporary source grids. Four BC3 levels would cost
5,570,560 bytes plus header per car if emitted at full size.

## Stock player survey

Run on ocean from an isolated snapshot of c2f06afe plus these modules.
For each player ZIP identified by build.fh4._player_scene, bind a fresh
scene.reader and Library. Follow scene.stock, part_type and
fh4_paint.apply as in parts.models, excluding Plate, ControlArm and
wheel assemblies. Pass model.draw_groups and md.levels_of_detail through
selected_meshes. Count each selected exterior mesh once across its LOD
bits. Exclude CABIN, door cards and steering wheel. Cross-check all
shader names containing badge_ before applying the allowlist. Sum
mesh.index_count / 3. Validate the padded cell bounds of both float
and binary16 UVs on each admitted draw.

| Shader suffix | Cars | Draws | Tris | Planned cars | Planned draws | Planned tris | UV rejects | Missing |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ch1difnormglossao | 468 | 3674 | 164271 | 403 | 2268 | 148982 | 1403 | 3 |
| clc_diffusemetallerpch1masknorm | 268 | 2077 | 122280 | 250 | 1391 | 113628 | 686 | 0 |
| simplemetal | 264 | 1396 | 22053 | 147 | 609 | 18207 | 785 | 2 |
| metal_ch1normalglossopacitylocalao | 180 | 1175 | 70244 | 129 | 642 | 64243 | 533 | 0 |
| ch1difgloss | 77 | 359 | 5649 | 40 | 168 | 2220 | 191 | 0 |
| ch1difnormglossao_rtint | 21 | 125 | 9683 | 17 | 76 | 9408 | 49 | 0 |
| dnu_badge_ch1difnormglossao | 12 | 94 | 19673 | 10 | 60 | 19579 | 34 | 0 |
| clc_2metaldiffuselerpch1 | 16 | 81 | 4550 | 15 | 53 | 4441 | 28 | 0 |
| Unique totals | 686 | 8981 | 418403 | 646 | 5267 | 380708 | 3709 | 5 |

Of 759 cars, 73 had no candidate, 40 had no admitted candidate, 495
had partial coverage and 151 had every candidate admitted. The plan
contains 5,132 cutout and 135 opaque draws (90.99% of candidate
triangles combined). UV rejects span 534 cars and 37,681 triangles.
Five draws (14 triangles) failed texture lookup first, three on
FOR_MustangGT390_68 (gt_021_diff, GUID 6f18ceee-015e-45c5-a128-6431db051a00)
and two on NSH_MetropolitanHW_57 (metropolitan_001_nrml, GUID
da7d7f19-1491-478a-90db-8acd8756e519). No other rejects.

1,419 padded cells used 211,887,104 texels in total. Mean utilization
over all 759 budgets was 6.66%, median 5.81%, p95 16.52%. Among
646 nonempty sheets the corresponding figures were 7.82%, 6.64% and
17.46%. Maximum 32.03% (LOT_Esprit_02), at most seven cells per car.
Zero capacity or guard failures. Seven idle workers took 29.6 seconds
wall time for the dry run including scene reading and sample PNGs.

## Predictions checked against baked pixels

The #1268 contact sheet composites full-resolution bakes on a checkerboard
before BC3. The packed and in-game checks follow below.

| Car and material | Grid | Sample RGBA and exact texel count | Alpha ≥ 128 | Admitted draws |
| --- | --- | --- | ---: | ---: |
| HON_CivicTypeR_18 HON_badge_005 | 512×512 | (199,0,0,255) × 92604, (191,192,192,255) × 80341, (199,0,0,0) × 84655 | 176603 | 7/10 |
| HON_CivicTypeR_18 TypeR_004 | 512×128 | (193,194,193,255) × 8135, (218,0,0,255) × 5994 | 18324 | 0/5 |
| FOR_MustangGT_18 logo_horse | 512×256 | (244,245,246,255) × 32639, (244,245,246,0) × 93583 | 35079 | 4/5 |
| FOR_MustangGT_18 trunk GT | 512×256 | (191,192,192,255) × 38221, (191,192,192,0) × 85052 | 42100 | 0/4 |

The Civic H is CLC with [7].x off. hon_badge_005_glos selects the red
field (w = 1, D.r = 0.57758051 and F0 = 0.04) or chrome H and rim
(w = 0, F0 ≈ 0.55). Normal alpha cuts the outline. Front LOD2–4
reach U = 1.00000253. The separate Type R lettering is CH1. Rear V
reaches −0.0844263 and front U reaches 1.001858. The Mustang pony
has [7].xy off and F0 = (0.913183,0.921494,0.924524). Its near-white
ink is predicted, and for_badge_031_nrml supplies the silhouette.
Front LOD0/2/3/4 fit exactly through U = 1. LOD5 reaches 1.002058.
The simple-metal GT reaches 1.002318. Resolving the grille behind the
pony and representing seam-crossing meshes remain separate work.

## Driving exporter and precedence (#1239, PR 2)

Sheets.plan collects selected exterior meshes while the stock Library
is open. Plan once per car. A route requires one of the eight shader
programs above, complete active inputs and a valid UV window. RTint
with [9].z clear returns [3] directly, so neither the tint texture nor
the tint constant is required. Exclude active primary paint, cabin,
wheel assemblies, door cards and steering wheels. A miss keeps the
existing role and visibility. A hit overrides a slot name for that
exterior draw only. Keep the result of _mesh_role for the driver,
including deferred back faces and draws suppressed in that view.

Stock audit on ocean with the same selection as above, grouped by
fh4.materials.role before applying the exterior route

| Role | Candidates | Routed | Routed triangles |
| --- | ---: | ---: | ---: |
| dsf_trim_art | 8,749 | 5,121 | 374,804 |
| chrome | 59 | 49 | 2,784 |
| None | 92 | 49 | 1,458 |
| body_fh4 | 59 | 43 | 1,610 |
| cockpit_badge | 13 | 2 | 40 |
| black_glass | 6 | 3 | 12 |
| window | 3 | 0 | 0 |

Of the 173 candidates outside trim and chrome, 97 passed, all cutouts.
None used primary paint (fh4_paint.constant_paint requires
carpaint_standard). Of 27 backfacingGeo slots, 21 passed. Of 65
gls_clear slots, 28 passed. RAM_RebelTRX_17 has 22/26 hits, including
18 backfacingGeo draws inheriting ram_008, 62l_supercharged_001 or
rebel_trx_001 under mfr_emblems. ASC_KZ1R_12 has 7/13, with all three
gls_clear draws rejected. AST_DB5Vantage_64 has 14/14, ten named
carpaint. ALF_P3_34 has 1/5, all named carpaint. The two exterior
cockpit_badge hits are a MAZ_RX7_85 sill and SUB_WRXSTi_04 bumper.
No actual backing, glass, lamp or paint shader qualifies.

### From source vertices to VEHC

Keep the section, positions, indices and attachment metadata from
read_parts. Carry the planner UVs in UV1 on the exterior vertex pool.
A shared draw still gets its driver swatch. Exterior-only decals use
the same unused UV0 placeholder as chrome, so newly visible draws
cannot allocate driver swatches. Both native badge materials bypass
the chassis atlas in Texturing.plan. Crop unused right and
bottom space to enclosing powers of two, as in decals._pack_slices.
The DDS keeps the original texel density, padded cells and four BC3
levels. Multiply UVs by the ratio of planned to stored dimensions.
Resolve each final subsection's triangle indices after plate and damage
splits. No overlay geometry is added to an existing draw.

Use decals.spec("wheel_emblem", {}) for badge.fh4 (clip 0.5) and the
same spec with clip disabled (−1) for badge_opaque.fh4. The stem before
the dot identifies the cutout in upvh._check_decal_maco. decals.install
emits one shared ext_badges TEXC in kind 0 and the required MACOs in
kind 0 (full) and kind 2 (exterior). The existing FORZA_Decal GPCH
programs apply the same alpha test to clean and damaged depth and
colour. dsfcar.shader_requirements and physical car_render already
read these materials. Only FH4 scene sheets carry the extra DDS.

The ink is sRGB and coverage is linear. As on wheel emblems, set
`DDS_HEADER.dwCaps & 0x8000` at file offset 108. Driver.exe reads this
at 0xbc017e and sets D3DSAMP_SRGBTEXTURE at 0xbc3b2c
([wheel evidence](wheels.md)). Without that bit, a red byte of 199
enters lighting as 199/255 instead of the decoded linear value of
about 0.571. Physical car_render already decodes the RGB, so an offline
comparison alone misses this error. The packed check reads the DDS
identified by the ext_badges TEXC UID from car.sp inside each package.

The body sky pass casts rays against solid triangles. Exclude
badge.fh4 like the floating cutouts in #1026, since an opaque triangle
cannot represent the holes. Keep badge_opaque.fh4 in the occluder set.
This can change sky visibility on other surfaces, including the cabin.

### Stock conversions on ocean

Run fh4.run for each of the 759 host-free stock specifications at
b94b26dc and with the exporter, without previews or a merged archive.
Repeat against 4b73cd18 after correcting the sampler and atlas paths.
The byte counts below are from that second comparison.
Lint the chunks and compare hashes, final MDXN sizes and shader
requirements on the packaged bytes. Compare the multiset of (cutout,
LOD, triangle count) per car between the independent plan and read_car.
Both passes completed with zero conversion or lint errors. All 646
planned cars changed and the other 113 chunks were byte-identical.

The 5,267 distinct draws (380,708 triangles) include ten meshes with
multiple LOD bits. They produced 5,290 occurrences (380,762 triangles)
with no mismatches. LODs 1 through 5 had 1,237 / 1,240 / 1,203 / 1,110 /
500 occurrences. These include 1,560 LidSection, 161 DoorSection, 53
DrivingSection, 4 ExhaustDraw and 3,512 ordinary subsections. Stock
export selects LOD1 for kind 2 and source levels 3/4/5 for kind 0 masks
4/8/16. The decal reports count 372,360 triangles at selected levels,
363,101 cutout and 9,259 opaque.

| MDXN bytes | Before | After | Delta |
| --- | ---: | ---: | ---: |
| Full | 6,990,510,080 | 7,672,309,760 | +681,799,680 |
| Driver | 4,092,080,128 | 4,092,080,128 | 0 |
| Exterior | 4,624,951,296 | 4,631,203,840 | +6,252,544 |

No overflow or mip skips. The DDS total was 675,560,688 bytes. The
largest sheet was 5,570,688 bytes on MAS_LevanteS_17 (+5,586,944 full).
The largest full MDXN was 20,682,752 bytes on HON_CRXMugen_84.
SUB_WRXSTi_04 saved 112,640 exterior bytes by replacing the existing
CPU cutout with a shader cutout. Only por_550aspyder_56 newly requires
archive.decal_shaders_v1 (751 to 752 cars). No changes in driver section
names, materials or index counts, lamp records, dial sweeps or wheel
decal triangle counts, texture sizes and UIDs.

All 646 badge DDS headers had dwCaps 0x409008. Chassis solid counts
matched on all 759 cars. Skipping unused swatches removed unresolved
names on 95 cars and added none. Of 759 kind 1 VEHC payloads, 699 were
byte-identical. Rebuild all 60 changed pairs and verify the chunk hashes
against the survey. In physical car_render the positions, normals,
material assignments and RGB/alpha samples at each interior triangle
corner and centroid matched. Repacking changed UVs on 17 cars and sky
visibility changed on 34. At 1280×720 with render_compare's driver
camera and day lighting, 54 pairs rendered identically. Six got lighter,
all with changed sky visibility. No channel darkened.

| Car | Changed pixels | Largest channel increase (out of 255) |
| --- | ---: | ---: |
| BMW_Z4_19 | 5 | 1 |
| BMW_i8Roadster_19 | 948 | 2 |
| BMW_i8_15 | 1,901 | 2 |
| FER_Enzo_02 | 488 | 2 |
| MER_A45AMG_13 | 45 | 1 |
| pag_huayra_16 | 641 | 2 |

### Paired render and ownership checks

Run fh4 fleet --host-free on both snapshots with the following eight
cars. port_car.run_lint returned zero problems on all 16 entries.
Stage the fleet chunks as render_compare plans and supply the FH4
scene and atlas for the source view. The DSF side reads the packed
materials with physical car_render. Run render_compare diff --jobs 3.

| Car | Planned / candidates | Selected triangles | Render differences |
| --- | ---: | ---: | --- |
| HON_CivicTypeR_18 | 7/18 | 504 | Front and rear silver H on red |
| FOR_MustangGT_18 | 8/13 | 18 | Pony, trim visible through cutout, fender lettering |
| HON_CivicTypeR_97 | 19/19 | 2,492 | Front and rear badges |
| por_356a_56 | 16/20 | 239 | Badges including Bosch artwork |
| LOT_Esprit_02 | 3/9 | 448 | Badges on the seven-cell sheet |
| BMW_E46M3_05 | 6/20 | 40 | Below default view threshold, stripes and opaque M3 visible close up |
| POR_914_70 | 0/0 | 0 | Unchanged |
| VW_Beetle_66 | 0/0 | 0 | Unchanged |

After rebasing onto bf850f12, repeat both builds with the four
slot-name checks added. All 16 original chunks matched their earlier
builds byte for byte. The eight additional entries passed run_lint.
render_compare found badge changes on the RAM, Alfa and Ascari.
The DB5 was below the default threshold. Matched close-ups show the
DB5 winged boot badge, the Alfa nose crest, the Ascari bonnet graphic
and the RAM door and supercharger lettering. On the RAM full entry
the two door draws retain separate (6,7) and (8,9) owner pairs.

For the review fixes, build the same twelve plus NIS_SilviaSpecR_00,
SUB_WRXSTi_04 and por_550aspyder_56 on 4b73cd18, with the original PR
and with the fixes. The revised packages all passed run_lint against
the merged shard, as did the controls. Across the 13 cars with artwork,
dwCaps went from 0x401008 to 0x409008. All 6,745 packed badge triangles
matched the reviewed positions and owner bytes. render_compare reported
badge changes on the Subaru and no changes above threshold on the
Silvia and 550 Spyder. Both badge-less packages kept identical car.sp.

Compare the entire kind 1 VEHC payload in each package. The original
RAM difference included 4,389 changed vertex bytes. The corrected RAM
payload is byte-identical to master. The Silvia no longer reports an
unresolved gls_clear swatch. Chassis solid counts on the Alfa P3, RAM,
Subaru and 1997 Civic returned from 25/29/30/27 to 24/28/28/26,
respectively. Removing old unused swatches can also repack the driver
sheet. The Subaru and 356 A had changed driver bytes but identical
sampled colours and pixel-identical 1280×720 driver views.

Repeat the 15-car package comparison on 263cec72 after the rebase.
The same 13 cars gained artwork, with the same corrected DDS flags
and chassis solid counts. Both controls and the RAM driver payload
still matched their new baseline. The Civic car.sp was byte-identical
to the version used for the live sampler check below.

For every packed badge triangle in the six changed cars, match the LOD
mask, three positions and both semantic 9 owner bytes at each vertex
against the original. All 3,741 matched across exterior mask 2 and
full masks 4/8/16. The 2018 Civic keeps 258 rear triangles on the boot
(19,22) and 238 front triangles on the bumper (14,16) at mask 2.
The Mustang pony also follows (14,16), the Porsche bonnet badge
(13,15), and BMW fenders (12,14) and (13,15).

This preserves pre-existing assignments, including the 1997 Civic's
rigid root badges (0,0). Hiding UPVH roles 4 and 5 leaves the H behind
on both builds. The same test removes the bonnet badge on vanilla 135.
See #1272 for the panel issue. Out-of-range lettering and missing
textures remain under #1239.

### Civic sampler check (confirmed-runtime)

Compare the original Wine/DXVK run ocean-20261227-124835 with
ocean-20261227-140730 on HON_CivicTypeR_18, ID 304, 1920×1080, nose
camera at (−817.99, 79.05, 1840.26) looking towards (−819.19, 78.51,
1837.75). The sRGB read predicts darker midtones. Measure RGB on the
original PNGs, before JPEG encoding or enlargement. At x=814..821,
y=571..578 inside the red field, the mean went from (164.0, 66.7, 73.4)
in frame 79 to (125.8, 55.7, 63.2) in frame 38. The adjacent grille at
x=870..877, y=559..566 moved from (34.3, 39.0, 47.0) to (33.2, 37.8,
45.6). Frames 38–40 show the darker red field and silver H without an
obvious fringe or flicker. These display pixels include the environment
and lighting. The conversion uses the sampler bit, with no colour gain.

The PR includes the matched nose frames and offline close-ups of the
packed exterior and full entries. Only the Civic was checked in game.
Local evidence under out/1239/final includes the package, panel, lint
and render comparison logs.

## Periodic / OOB UVs, disjoint-cell grouping, and minimal-Po2 packing (#1239, PR 3)

The 3,709 UV rejections in the PR 1/2 survey fell into periodic integer-shifted
UV islands, narrow seam-crossing / margin-overshoot quads (such as
`HON_CivicTypeR_18` front `HON_badge_005` LOD2–4 at `U = 1.00000253`,
`TypeR_004` at `V = -0.0844263` / `U = 1.001858`, and `FOR_MustangGT_18` rear
`GT` at `U = 1.002318`), and 27 oversized tiled draws whose padded cell exceeds
`2048 × 2048`.

### Exact sampler addressing (confirmed-static)

From the `Shaders.zip` DXBC/SPMP evidence above:

* The 5 non-clamp shaders (`badge_ch1difnormglossao`,
  `dnu_badge_ch1difnormglossao`, `badge_ch1difgloss`,
  `badge_ch1difnormglossao_rtint`, `badge_simplemetal`) use `LinearWrap`
  (`s1` / SPMP word `1`) on every active map, and opaque draws on all 8 shaders
  have constant `alpha = 255`. Shifting each connected triangle component `c`
  (via `part_components_arrays`) by `floor((lo_c + hi_c) / 2)` preserves exact
  modulo-1 texel sampling without splitting vertices, leaves `[0, 1]` draws at
  zero shift, and centers shifted or seam-crossing islands near `[0, 1)`.
* On the 3 hybrid shaders (`badge_clc_diffusemetallerpch1masknorm`,
  `badge_clc_2metaldiffuselerpch1`, `badge_metal_ch1normalglossopacitylocalao`)
  when `is_cutout` is true, `s12` (`4004298235`, SPMP word `3 = CLAMP`) clamps
  coverage while chromatic maps wrap. Keep UVs unshifted so `_Group.install`
  wraps RGB (`rows % H`, `cols % W`) and clamps alpha (`rows.clip(0, H - 1)`,
  `cols.clip(0, W - 1)`) identically to FH4.
* Reject a single draw early (`cell exceeds atlas`) when its own 32-aligned
  padded cell exceeds `(2048, 2048)`, preventing oversized tiled draws (e.g.
  `KOE_CCX_06` `LOD0`) from poisoning sibling LODs sharing the same tile.
* In `plan_exterior_badges`, keep identical tiles in one `_Group` only when
  merging stays within `(2048, 2048)` and adds no more area than placing the
  draw in its own cell (`merged_w * merged_h <= cur_w * cur_h + dw * dh`),
  splitting far-disjoint draws into separate cells.
* Pack accepted groups into the smallest power-of-two `(w, h) <= (2048, 2048)`
  ordered by `(w * h, max(w, h))` via `dm.skyline_pack`, keeping the
  incremental `(2048, 2048)` capacity fallback and `dwCaps |= 0x8000` (sRGB).

### 759-car stock survey on ocean (`8f6a99e9` before vs after)

| Shader | Draws | Tris | Before (tris) | After (tris) |
| --- | ---: | ---: | ---: | ---: |
| badge_ch1difnormglossao | 3,674 | 164,271 | 2,268 (148,982) | 3,647 (160,352) |
| badge_clc_diffusemetallerpch1masknorm | 2,077 | 122,280 | 1,391 (113,628) | 2,076 (122,175) |
| badge_simplemetal | 1,396 | 22,053 | 609 (18,207) | 1,394 (22,045) |
| badge_metal_ch1normalglossopacitylocalao | 1,175 | 70,244 | 642 (64,243) | 1,175 (70,244) |
| badge_ch1difgloss | 359 | 5,649 | 168 (2,220) | 357 (5,257) |
| badge_ch1difnormglossao_rtint | 125 | 9,683 | 76 (9,408) | 125 (9,683) |
| dnu_badge_ch1difnormglossao | 94 | 19,673 | 60 (19,579) | 94 (19,673) |
| badge_clc_2metaldiffuselerpch1 | 81 | 4,550 | 53 (4,441) | 81 (4,550) |
| Unique totals | 8,981 | 418,403 | 5,267 (380,708) | 8,949 (413,979) |

* Admitted cars: `646 -> 685 / 686` candidate cars (`98.94%` of candidate
  triangles; `8,717` cutout + `232` opaque draws; `1,419 -> 1,990` cells).
* Remaining 32 rejected draws: `5` `missing texture` (genuinely absent from
  the ZIPs: `FOR_MustangGT390_68` LOD2–4 `gt_021_diff`, `NSH_MetropolitanHW_57`
  LOD2–3 `metropolitan_001_nrml`) and `27` `cell exceeds atlas` (oversized
  tiled geometry on `AUS_Seven_24` (3), `FOR_Supervan3_94` (4),
  `KOE_AgeraRS_17` (1), `KOE_CCX_06` (1), `LR_Velar_18` (9), `MER_SSK_29` (7),
  `RIM_Concept2_19` (1), `koe_one_15` (1)).
* `0` `atlas capacity` rejects, `0` baseline regressions (every draw admitted
  before kept identical `is_cutout` and vertex-sampled RGBA), `0` guard errors.
* `dwCaps = 0x409008` (`sRGB=True`) on all 685 rebuilt badge DDS headers.
* Max binary16 UV error across all admitted vertices: `0.499990` texels
  (`<= 0.5`), minimum cell border margin: `4.500` texels (`>= 4.0`).
* Total badge DDS bytes across 759 cars: `675,560,688 -> 959,399,040`
  (`+283,838,352` / `+270.69 MiB`). Minimal-Po2 + disjoint-cell splitting
  halved `MCL_Speedtail_19` (`1,392,768 -> 696,448` bytes while going
  `12 -> 20/20` draws), `MAS_LevanteS_17` (`5,570,688 -> 2,785,408` bytes),
  and `HON_CivicTypeR_97` (`2,785,408 -> 1,392,768` bytes).

### Paired `--host-free` builds on ocean (7 cars)

Built before (`8f6a99e9`) and after on `ocean` (`dsfcar.validate` and
`port_car.run_lint`: `0` issues across all 14 packages):

| Car | Draws | Badge tris | Badge DDS before -> after | `dwCaps` | Visual check (physical `car_render`, 7 views) |
| --- | ---: | ---: | --- | --- | --- |
| `HON_CivicTypeR_18` | 7->18/18 | 504->528 | 1024×512 (696 KB) -> 1024×1024 (1.39 MB) | `0x409008` | `full-front3q`/`full-rear3q`: front H + Type R and rear Civic + Type R rescued |
| `FOR_MustangGT_18` | 8->13/13 | 18->30 | 2048×256 (696 KB) -> 2048×256 (696 KB) | `0x409008` | `full-rear3q`: rear decklid GT emblem rescued |
| `MCL_Speedtail_19` | 12->20/20 | 248->324 | 2048×512 (1.39 MB) -> 1024×512 (696 KB) | `0x409008` | `exterior` + `full` badges gained at half DDS size |
| `REN_Clio197_07` | 0->22/22 | 0->64 | none -> 2048×1024 (2.79 MB) | `0x409008` | `exterior` side + `full` rear `197` / diamond / `RENAULT SPORT` rescued |
| `EAE_Speedster_12` | 20->23/23 | 588->1,436 | 2048×1024 (2.79 MB) -> 2048×2048 (5.57 MB) | `0x409008` | `rear` + `full-front3q` badges rescued |
| `POR_914_70` (control) | 0->0/0 | 0->0 | none -> none | — | Chunk byte-identical; pixel-identical across all 7 views |
| `HON_CivicTypeR_97` (control) | 19->19/19 | 2,492->2,492 | 2048×1024 (2.79 MB) -> 1024×1024 (1.39 MB) | `0x409008` | Same 19/19 draws at half DDS size; 2–14 1-px alpha-clip edge toggles from binary16 packing shift |

## DriverEye cabin and steering wheel (#1313 Category 2, confirmed-static)

The exterior exclusion for steering wheels and door cards is correct for
that pass. In DriverEye these draws used their DCC slot role and lost the
shader's colour and coverage. Follow the stock draw selection, then require
`driver`, an `interior` or `steering_wheel` section and one of the eight
programs above. Keep primary paint and the exterior shell on their existing
paths. The shader takes precedence over the slot name for this view only.
Before conversion the 1,303 draws resolved to 1,283 interior, 16 named
cockpit badges, two chrome, one glass and one suppressed slot.

Use the same `CarLightScenario.pc.pso` equations and active texture switches
as the exterior. The DSF target is `decals.cockpit_spec` with zero Fresnel
bias, so clean linear ink is `D * (1 - F) + F` before clipping and sRGB
encoding. Keep the shader's coverage independently. The gloss input on
the `MAS_8CTF_39` floor includes `whitelightmap_mask` in DXGI 81 (BC4
SNORM). Decode signed red with the D3D block palette, retaining negative
values and the missing channels' defaults (0, 0, 1).

All the cabin candidates also have exterior LOD 1. Writing into unused
shared ART pixels changed exterior DDS bytes on the Fiesta and BMW.
Keep the shared allocation intact and supply a separate `cockpit_badge.fh4`
source to the existing kind 1 decal writer. Replace only the driver's UVs
and material. The original section owns the vertices and skin. Existing
wheel geometry contributes the same positions to `fit_wheel`. A newly
restored overlay on a previously suppressed slot contributes none. Including
the 58 restored `gls_clear` triangles on the RX-7 displaced the shared
pivot by about 0.01 mm and changed both exterior entries.

### Stock census on ocean

Scanned `selection.selected_meshes` for every shader containing `badge_`
on the 759 stock player cars. Of 1,881 driver draws, 578 on 383 cars
belong to exterior shell sections. The table counts the remaining draws
before visibility culling. OOB means at least one referenced TEXCOORD0
outside [0,1] after V inversion and shader tiling. Car counts overlap.

| Shader or section | Cars | Draws | Triangles | OOB | Cutout |
| --- | ---: | ---: | ---: | ---: | ---: |
| badge_ch1difgloss | 51 | 83 | 2,719 | 26 | 71 |
| badge_ch1difnormglossao | 338 | 702 | 44,421 | 469 | 678 |
| badge_ch1difnormglossao_rtint | 11 | 14 | 210 | 6 | 9 |
| badge_clc_2metaldiffuselerpch1 | 23 | 34 | 1,751 | 5 | 21 |
| badge_clc_diffusemetallerpch1masknorm | 205 | 271 | 24,446 | 50 | 244 |
| badge_metal_ch1normalglossopacitylocalao | 53 | 67 | 3,496 | 25 | 66 |
| badge_simplemetal | 97 | 130 | 2,015 | 80 | 128 |
| dnu_badge_ch1difnormglossao | 2 | 2 | 6 | 2 | 2 |
| steering_wheel | 388 | 439 | 38,566 | 125 | 409 |
| interior | 391 | 864 | 40,498 | 538 | 810 |
| of which doorcard* | 49 | 99 | 9,068 | 71 | 91 |
| Unique total | 528 | 1,303 | 79,064 | 663 | 1,219 |

Of 972 fully periodic draws (600 OOB), 214 use whole-triangle integer
translations. Subtract the floor of the UV bounding box midpoint from all
three corners. Integer offsets preserve wrap samples and gradients even
across seams. Adjacent triangles may need different offsets at a shared
vertex. The other 331 draws (63 OOB) wrap RGB but clamp s12 coverage, so
retain their original UVs. Only the Woody's left front `wood_008` draw
has non-unit tiling (3.1739099 on both axes).

Use exterior badge padding, 32-texel cell alignment and minimal power-of-two
packing. To fit the 2048-square budget, take the next box-filtered mip of
an oversized cell first, then of the largest footprint if still needed.
1,142 draws fit at native resolution and 161 on 74 cars used lower mips.
The three reduced wheel draws are stitching. All 1,303 draws fit with
zero rejects. Maximum binary16 rounding error was 0.49995 texel and
minimum distance to the sheet edge was 4.50188 texels.

### Conversion and render checks

Paired stock conversions against `ed908298` produced 70,943 packed badge
triangles. Kind 1 changed on 520 cars. Existing `cull_sections` removed
all badge triangles on eight candidates (`ARM_GurkhaFF_14`, `BEN_8Litre_31`,
`DOD_Durango_18`, `HOL_CommodoreVK_85`, `JAG_FTypeCoupe_15`, `MIN_JCWGP_13`,
`MIN_JohnCooperWorks_09`, `VW_GTIVR6_98`). All three entries stayed identical
on these and the 231 cars without candidates. All 759 pairs retained
identical kind 0 and 2 VEHC hashes and steering reports. Zero atlas or
buffer overflows and no skipped decal mip chains. New badge DDS total
457,183,296 bytes, net kind 1 MDXN +463,642,624 bytes. Peak kind 1 NONR
672 / 4,096 bytes, MDXN 11,796,480 / 33,554,432 and VEHC 11,808,768 bytes.

Repeated ten paired host-free builds against `ef739006`. All 20 packages
passed `dsfcar.validate`. Physical DriverEye renders show the Ford script
on the 1992 Escort RS Cosworth, 2014 Fiesta ST and 2017 F-150 Raptor, and
the hub artwork on the 4C, 2002 Turbo, RX-7, 8CTF and DB10. All eight
have packed steering badge triangles with semantic 9 bytes [1,1,0,1].
The BMW has a CLC draw on `boneSteeringWheelSpindle`. The 1966 Beetle and
1993 Mustang SVT Cobra R retained byte-identical `car.sp` and renders.

Category 1 remains open in #1313. The Cobra R's normal-only emboss uses
`int_ch1_normdiffuseopacity` with `94634471=False` and has no colour badge
draw for this path.

## `FORZA_CockpitEmboss_LOD1` shader ABI (#1313 Category 1, PR 1, confirmed-static)

To render FH4's normal-only embossed steering-wheel and cabin logos (116
steering-wheel draws across 105 cars; 703 cabin+steering-wheel draws across
316 cars) without baking synthetic lighting into `_Interior`, `decal_shaders.py`
defines a dedicated `kind 1` tangent-space normal-mapped GPCH program:

* **GPCH identity & capability:** `FORZA_CockpitEmboss_LOD1`, UID
  `{0xF024A081, 100}` (`81a024f064000000`), gated by capability
  `archive.cockpit_emboss_v1` in `tools/asi/src/patch.h`, `dsfcar.CAPABILITIES`,
  and `dsfcar.shader_requirements` / `_shader_problems`. Compiled to `fx_2_0`
  (`vs_3_0` / `ps_3_0`) with zero warnings under both `d3dx9_36.dll` and
  `d3dcompiler_47.dll`, and mirrored into `tools/asi/src/lamp_shaders_data.h`
  (`kLampGpchCount = 27`) for runtime SSIC injection (`ssic_optics.cpp`).
* **Vertex format (`GPVD_STANDARD`, stride 32, `kind 1` only):**
  Reuses DSF's 5-element stride-32 declaration (`POSITION` `short4 / 4096` with
  sky AO in `.w`, `TEXCOORD0` `half4` `(UV0.xy, UV1.zw)`, `TEXCOORD1` `ubyte4`
  `s9`, `NORMAL` `ubyte4n` spherical angles, `TEXCOORD4` `half4` `s12`).
  Because `kind 1` never runs crush morphing (`g_fDamageEnabled = 0`), `s12`
  carries `(T_dsf.x, T_dsf.y, T_dsf.z, h_dsf)` where `T_dsf` is the DSF-space
  unit tangent and `h_dsf in {-1, +1}` is the DSF-space bitangent handedness.
  The vertex shader never lerps position toward `s12`; it transforms `pos`,
  unpacked spherical `N`, and `T` by `g_PanelTransforms[panel.x * 3 .. +2]`
  so embossed steering-wheel relief rotates cleanly with the wheel.
* **Textures & uniforms:**
  * `g_texDiffuseMap` (sRGB `DXT5`, `dwCaps |= 0x8000`): linear diffuse/F0
    (multiplied by authored local AO `T7[18].a` only when `3900104140=True`) in
    RGB and linear coverage in alpha; clipped via `clip(t.a - g_fAlphaClip)`
    (`g_fAlphaClip = 0.5` for cutouts, `-1.0` for opaque draws).
  * `g_texNormalMap` (linear `DXT5_NM`, `dwCaps & 0x8000 == 0`): `A = nx`,
    `G = ny`, `R = B = 0` (`Driver.exe` 1.04 supports `DXT1`–`DXT5` only).
  * `g_fNormalScale` (`float`): signed relief scale from FH4 hash `4005214566`
    (`+2.0` on `FOR_MustangSVTCobraR_93`; spans `-8.0..+8.0` roster-wide, with
    negative values inverting emboss relief).
  * `g_v4EmbossGloss` (`float4`): `(spec_intensity, spec_power, F0,
    FresnelScalar)` matching `FORZA_Decal_LOD1` / `GPCH 169` (`_Interior`
    default `(0.03, 24.0, 0.04, 0.0)`).
  * `g_v4EmbossTint` (`float4`): `(tint_lin.rgb, 0.0)` linear diffuse scale
    (default `(1, 1, 1, 0)`).

### Exact handedness & tangent-frame sign derivation

In FH4 (`int_ch1_normdiffuseopacityCarLightScenario.pc.vso` L360–368 and `.pso`
L135–153), post-bone normal `N_f`, unpacked tangent `T_f = normalize(v2.xyz * 2 - 1)`,
and handedness `h_f = v2.w * 2 - 1 in {-1, +1}` form:

```hlsl
B_f      = normalize(cross(N_f, T_f) * h_f)
N_bump_f = normalize(nz * N_f + (scale * nx) * T_f + (scale * -ny) * B_f)
```

where `nx = 2 * nrm.a - 1`, `ny = 2 * nrm.g - 1`, and
`nz = sqrt(saturate(1 - nx^2 - ny^2))` with D3D top-down UV coordinates
(undoing the ForzaTech reader's Blender V flip).

Converting geometry from FH4 post-bone space to DSF car space applies two
linear maps:

1. `fh4/mesh.py` (`_geometry`): `M_1 = diag(+1, +1, -1)` (`z *= -1`,
   `det(M_1) = -1`, triangle winding reversed `[0, 2, 1]`).
2. `dsf_common.Placement`: `M_2 = diag(-1, +1, -1)` (180-degree proper rotation
   about `+Y`, `det(M_2) = +1`, winding preserved).

Their composition is `M = M_2 M_1 = diag(-1, +1, +1)` (an improper orthogonal
reflection across YZ with `det(M) = -1`, and `M^{-T} = M`). For any orthogonal
`M`, `cross(M u, M v) = det(M) * M * cross(u, v)`. Transforming both `N_f` and
`T_f` by `M` (`N_dsf = M N_f`, `T_dsf = M T_f`) therefore satisfies:

```text
M B_f = M (cross(N_f, T_f) * h_f) = cross(N_dsf, T_dsf) * (det(M) * h_f)
                                  = cross(N_dsf, T_dsf) * (-h_f).
```

Under any subsequent proper panel rotation `R` (`g_PanelTransforms`, `det(R) = +1`),
`cross(R N_dsf, R T_dsf) = R cross(N_dsf, T_dsf)`, so DSF-space handedness
`h_dsf` is invariant. `FORZA_CockpitEmboss_LOD1` therefore stores DSF-space
`(T_dsf.xyz, h_dsf)` in `s12` and evaluates the canonical PSO equation directly
in DSF space:

```hlsl
N = normalize(inN);
T = normalize(inT);  // FH4 PSO L132-134: direct normalization, zero-length guarded
B = normalize(cross(N, T) * (h_dsf >= 0.0 ? 1.0 : -1.0));
N_bump = normalize(nz * N + (g_fNormalScale * nx) * T + (g_fNormalScale * -ny) * B);
```

Exporters converting from FH4 Modelbin through `M = diag(-1, +1, +1)` pack
`h_dsf = -h_f` (more generally `sign(det(M_total)) * h_f` if a model/bone
matrix also reflects), so `M N_bump_f == N_bump_dsf` identically on both
positive and negative handedness meshes and convex/concave relief matches FH4.

### Four-term DSF lighting (`FORZA_CockpitEmboss_LOD1` & `car_render`)

`N_bump` drives all four DSF lighting terms (matching `GPCH 169` /
`FORZA_Decal_LOD1`, plus software parity in `car_render.physical._shade_emboss`):

1. **Hemisphere ambient:** `amb * (Upper + dot(N_bump, -AmbDir) * Lower)` with
   `amb = (lm.x * 0.4 + 0.6) * ao` — preserves embossed relief inside
   PSSM-shadowed cabins where `dir -> 0`.
2. **Directional diffuse:** `dir * max(0, dot(N_bump, -LightDir)) * LightCol`
   with `dir = sunlight(world, saturate(2 * lm.y)) * ao` — matching vanilla
   `GPCH 169` (`_Interior`, PS `92496A8B` L346), which multiplies both ambient
   and directional/specular directly by vertex `ao` (`v1.w`) rather than the
   exterior chassis `1 + 0.66 * (ao - 1)` factor.
3. **Specular highlight:** `dir * SpecCol * gloss.x * pow(max(1e-4, dot(E, reflect(SpecDir, N_bump))), gloss.y)`
   (algebraically identical to `dot(-SpecDir, reflect(-E, N_bump))`).
4. **Spherical environment reflection:** transforms `N_bump` into camera space
   via `(float3x3)g_WorldToCam`, reflects `-vc` across `nc`, samples
   `g_samSphericalEnvMap`, and blends via Schlick Fresnel
   `F = saturate(gloss.w * lerp(gloss.z, 1, (1 - saturate(dot(N_bump, E)))^5))`.

## Category 1 embossed cabin exporter (#1313 PR 2, confirmed-static)

`src/dsfforza/convert/fh4_emboss.py` wires FH4's normal-only embossed
steering-wheel and cabin logos into `FORZA_CockpitEmboss_LOD1` (`0xF024A081`,
`archive.cockpit_emboss_v1`).

### Confirmed-static shader equations (`Shaders.zip`, `CarLightScenario.pc.{vso,pso}`)

Disassembled from `/srv/dsfforza/fh4/media/_library/Shaders.zip` via
`d3dcompiler_47.dll` (`D3DDisassemble`) with Grub `CBMP`/`TXMP` hash tables:

* All four shaders unpack `TANGENT0` (`DXGI 24`, `R10G10B10A2_UNORM`) via
  `T_f = normalize(v2.xyz * 2 - 1)` and `h_f = v2.w * 2 - 1` (`.vso`), sample
  all maps via `S1[1]` (`g_samplerLinearWrap`), apply `normal_scale`
  (`4005214566`) only when `use_normal_map` (`1430086685`) is true, and gate
  cutout alpha from `1770825295` (`T5[16].r`) on `2797540840`.
* `int_ch1_normdiffuseopacity` (`CBMP 0x74c`, `TXMP 0x898`) and
  `w_int_ch1_normdiffuseopacity` (`CBMP 0x77c`, `TXMP 0x8f4`) with
  `94634471=False`:
  * If `2560295535` (`is_metal`): `D = 0`, `F0 = colour_a * 1559741323`
    (`colour_a = 2395847380` or `2475239088` for `w_`).
  * Else: `D = 4111874494`, `F0 = 707099360`.
  * Normal `T7[18].rg` (`4192733069`); local AO `T7[18].a` gated by
    `3900104140`.
* `int_ch1diffnormglossalpha` (`CBMP 0x734`, `TXMP 0x930`) with
  `83425786=False`:
  * `D = 4111874494`; `tint = T10[21].rgb` (`1284940182`) if `259058124` else
    `237580586`; `high = tint * 530277512`; `F0 = lerp(2434032491, high, T7[18].r)`
    if `1898331831` else `high` (`T7[18] = 2837404023`).
  * Normal `T9[20].rg` (`4192733069`); local AO is a separate map `T8[19].r`
    (`4101427739`, tiling `1737689294`) gated by `3900104140`.
* `int_ch1_dualsurface_diffuse` (`CBMP 0x764`, `TXMP 0x94c`) with
  `83425786=False`:
  * `w = T7[18].r` (`2837404023`); `D = lerp(1525282501, 1472405926, w)`.
  * `tint = T9[20].rgb` (`1284940182`) if `259058124` else `237580586`;
    `base_f0 = tint * 1535809763`; `F0 = lerp(base_f0, 1141578547, w)` if
    `1898331831` else `base_f0`.
  * Normal `T8[19].rg` (`4192733069`); local AO `T8[19].a` gated by
    `3900104140`.

Clean normal-incidence linear reflectance is baked as
`R = saturate((D * (1 - F0) + F0) * local_ao)` (matching `fh4_badge_bake`
`bias=0.0` and `fh4_forzavista.reflectance`), sRGB-encoded into `emboss_diff`
(`DXT5`, `dwCaps |= 0x8000`) with linear opacity in alpha, while normal `.rg` is
packed linearly into `emboss_nrm` (`DXT5_NM`: `A = nx`, `G = ny`, `R = B = 0`,
`dwCaps & 0x8000 == 0`).

### Candidate scope, DXGI formats, and fail-closed rules

* **Data-derived folder scope:** `cars/_library/textures/{mfr,mfr_model,mfr_trimlevel,mfr_partsbrands,amw_badges,mfr_emblems}/swatches/`
  and `car_local/textures/mfr/swatches/`, excluding `bmw_stitch_*` and
  `carpaint_standard` / enabled diffuse-map draws (`94634471=True` /
  `83425786=True`). Driver-only draws (`interior` + `steering_wheel`);
  exterior sections (`Platform`, `Engine`, `Doors`, `Hood`, `PrimaryLights`)
  are never routed.
* **DXGI normal-map decoding (759-car census across 642 driver draws):**
  * `DXGI 28` (`R8G8B8A8_UNORM`, 544 draws), `DXGI 83` (`BC5_UNORM`, 80 draws),
    `DXGI 80` (`BC4_UNORM`, 10 draws — D3D11 `(R, 0, 0, 1)`), `DXGI 99`
    (`BC7_SRGB`, 2 draws: `FOR_FiestaST_14` `st_002_diff`, `LOT_ExigeS_12`
    `alpine_002_diff` — hardware sRGB decode to linear).
  * **`DXGI 84` (`BC5_SNORM`, 5 draws — confirmed on `86_002_nrml`,
    `mustang_006_nrml`, `svt_001_nrml`):** FH4 stores `[0, 1]`-encoded normals
    in the `[0, +127]` half of SNORM (median `0.500` for flat normals) so D3D11
    hardware returns `~0.5` before the shader's `2 * nrm - 1`. Clamping decoded
    SNORM `[-1, 1]` to `[0, 1]` matches D3D11 directly.
  * **Fail-closed:** Missing texture (`por_928gts_93` `por_emblem_005_nrml`),
    flat normal map (`max(|nx-128|, |ny-128|) == 0`), inactive draw
    (`normal_scale == 0` with `use_opacity=False` and `use_local_ao=False`,
    e.g. `TOY_CelicaGT_74`), mismatched active tilings, missing/non-DXGI-24
    `TANGENT0`, or active vertex morphing all fail closed to the prior path.
* **Geometry, tangents, and capability gating:**
  * `fh4/parts.py` emits `cockpit_badge_emboss.fh4` (cutout, excluded from sky
    occluders in `forza2dsf/vertices.py`) or `cockpit_badge_emboss_opaque.fh4`
    (opaque, kept as occluder), both marked `driver_only_overlay=True` so
    `fit_wheel` is unchanged, and carrying steering-wheel spindle skinning on
    `steering_wheel`.
  * `fh4_emboss.attach_pool_tangents` writes Forza-carbin-space `(T_c.xyz, h_dsf)`
    onto `lod0_vertices.quaternions` after `_apply_rake_pitch` (rotating by
    `rake_pose[2]` about `+X`), `cockpit/geometry.py` (`transform_cockpit_wheel`)
    preserves `_VertexPool` and rotates emboss tangents on cockpit wheel
    overrides, `cull_sections`/`decimate_section` preserve `pool.quaternions`,
    and `forza2dsf/geometry.py` packs DSF-space `(T_dsf.xyz, h_dsf)` into
    stride-32 `s12` across fused C++, NumPy batch, and scalar paths.
  * `decals.plan_cockpit` runs after `cull_sections`, so `emboss_diff` /
    `emboss_nrm` TEXCs, `FORZA_CockpitEmboss_LOD1` MACOs, and
    `archive.cockpit_emboss_v1` in `car.json` `requires` are emitted strictly
    when at least one embossed draw survives.

### 759-car stock FH4 replay and paired verification (`ocean`)

* **Full 759-car `before` (`5cbda24f`) vs `after` `read_car` replay:**
  * `0` conversion errors across all 759 cars (`0` exterior emboss leaks, `0`
    exterior subsection hash diffs, `0` Category 2 `cockpit_badge.fh4` count
    diffs).
  * **306 cars changed**, **640 draws**, **8,509 triangles**:
    * Steering wheel (`steering_wheel`): **105 cars / 116 draws** (100% of
      steering-wheel candidates, including `FOR_MustangSVTCobraR_93`).
    * Other cabin sections: **261 cars / 524 draws** (the 2 excluded draws are
      the fail-closed `por_928gts_93` missing normal map and `TOY_CelicaGT_74`
      inactive draw).
  * **453 cars** have 0 embossed draws.
  * Raw emboss DDS (`emboss_diff + emboss_nrm`) across the 306 cars: min 43 KiB,
    median 1,360 KiB, max 10,880 KiB (`2048x2048` on 3 cars: `FER_599XX_10`,
    `FER_599XXEvolution_12`, `FER_FXX_05`).
* **Paired `--host-free` `.dsfcar` builds (`ocean`, `dsfcar.validate == []` on all 12 pairs):**
  * **Unchanged controls (`ACU_NSX_16`, `ALF_GTA_65`):** 100% byte-identical
    `car.sp` (`+0 B`), `0` emboss MACOs, NO `archive.cockpit_emboss_v1` in
    `car.json` `requires`.
  * **Showcase cars (`FOR_MustangSVTCobraR_93`, `FOR_FiestaST_14`,
    `TOY_GT86_13`, `HON_NSXR_05`, `FOR_MustangCobraR_00`, `FOR_RacingPuma_99`):**
    byte-identical kind 0 & kind 2 exterior VEHC, `d_sp = +5 KB..+208 KB`
    compressed DSFZ, `kind 1` VEHC `6.39..8.25 MiB`, `g_texDiffuseMap`
    `dwCaps & 0x8000 == True` and `g_texNormalMap` `dwCaps & 0x8000 == False`,
    `archive.cockpit_emboss_v1` present in `requires`.
  * **Peak kind-1 VEHC check (heaviest 2048x2048 emboss cars):**
    `FER_599XX_10` `17.93 MiB` (`+238.8 KB` DSFZ), `FER_599XXEvolution_12`
    `17.47 MiB` (`+239.5 KB`), `FER_FXX_05` `16.20 MiB` (`+299.7 KB`),
    `KOE_CCX_06` `11.60 MiB` (`+251.7 KB`) — >14 MiB headroom below the 32 MiB
    cap with zero mip shedding or overflows.
  * **Physical DriverEye renders (`car_render.load_scene(entry="interior", physical=True)`):**
    crisp 3D normal-mapped relief verified on `FOR_MustangSVTCobraR_93`
    (steering-wheel Ford oval + dash Running Pony), `FOR_RacingPuma_99` (Ford
    oval), `HON_NSXR_05` (`BC5_UNORM` MOMO cutout + relief), `TOY_GT86_13`
    (`BC5_SNORM` 86 hub), `FOR_MustangCobraR_00` (Mustang script), and
    `FOR_FiestaST_14` (`BC7_SRGB` ST cutout). Both Category 1 and Category 2
    of #1313 are now complete.
