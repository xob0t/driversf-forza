# FH4 exterior badges (#1239, confirmed-static)

On the driving path the Civic's CLC badge reaches the ordinary colour
swatch and the Mustang's pony lacks a resolved colour. Both paths lose
the coverage texture. This first change is standalone. No car output
changes until the driving exporter consumes the plan.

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

PR 2 can collect `BadgeDraw(kind, part, model, mesh, mat)` for nonempty
exterior lods from selected_meshes and call
`plan_exterior_badges(draws, lib, ns)` once per car, while Library is
open. Use only `plan.routes.get(id(mesh))` hits. UVs already follow
decode vertex order and DDS orientation. Use the wheel-emblem spec,
clip 0.5 for is_cutout and disable clip for opaque cells. Keep the
original path on a miss. No dependencies on wheel geometry or poses.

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

The PR contact sheet composites full-resolution bakes on a checkerboard
before BC3. These are material checks only. No game renders change here.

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
