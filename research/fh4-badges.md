# FH4 exterior badges (#1239, confirmed-static)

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
