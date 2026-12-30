# FH4 lamp lenses

## Source tint (confirmed-static)

Each of the six PC glass shaders below binds a material colour to the first
16 bytes of constant buffer 0. In the Steam media tree, open
`_library/Shaders.zip` and read `<shader>/<shader>.shaderbin`. In the
`CBMP` blob (stored tag `PMBC`), a little-endian u16 count precedes
22-byte entries of parameter hash, byte offset and GUID. The first entry
starts with `bf d9 25 19 00 00` in all six. Resolve the inherited material
parameters as described in [the reader notes](fh4-native.md). Parameter
`0x1925d9bf` (421910975) is type 1, a float4 colour. There are 23 distinct
values among the changed stock meshes, all with alpha 1.

| Shader | First CBMP entry in shaderbin | Stock meshes changed |
| --- | --- | ---: |
| glm_ch1bumpglass | 0x65e | 12,920 |
| gls_ch2glossopacityemissive | 0x766 | 10,256 |
| gls_ch1glossopacityemissive | 0x766 | 5,850 |
| rad_gls_ch2bumpglass | 0x6be | 3,686 |
| rad_glm_ch1bumpglass | 0x6be | 753 |
| int_gls_ch1glossopacityemissive | 0x7c6 | 79 |

Disassemble each matching `<shader>CarLightScenario.pc.pso` with
D3DDisassemble. The end of `glm_ch1bumpglass`, for example, contains

```text
mul r1.xzw, r0.yyyy, CB0[0][0].xxyz
mul r1.xzw, r0.xxxx, r1.xxzw
mad r1.xyz, r1.xzwx, r1.yyyy, l(-1,-1,-1,0)
mad o1.xyz, r0.wwww, r1.xyzx, l(1,1,1,0)
```

The second RGB output contains the tint as a **multiplicative** factor.
The other coefficients depend on the view and scene. The shader uses
the three colour channels directly. In the RX-7, the `red_glass` values
(1, 0.0129830325, 0.0030352699) give exactly (255, 30, 10) to byte
precision under linear-to-sRGB encoding. The adjacent amber material
(1, 0.3613068163, 0) gives (255, 162, 0).

## DSF conversion

Use the stock PrimaryLights and SecondaryLights meshes whose part starts
with `glass` or `lens`, a shader above and a bound tint. A material name
alone is ambiguous. For example, the 1994 Miata has amber lens meshes
named `carpaint`. Keep the existing emitter bindings first, including the
Countach's `reverse` on both rear glass parts, the sealed-beam headlamps
and LEGO combined surfaces. Leave illuminating-glass shader families and
lamp bulb parts on their existing paths.

The new technique `detail_glass_fh4` takes the existing DSF native
LensMultiply and LensReflect pair ([section 8](forza-lenses-re.md)).
It gets no emitter of its own. The filter uses unit scale and zero bias,
so a white tint leaves the light behind it unchanged. The existing DSF
optics handle reflection, fog and broken glass. The FH4 filter goes
into a swatch or masked texture encoded for the D3D sRGB sampler. Applying the
Xbox Xenos PWL conversion to these bytes again would give (255, 48, 25)
for the red glass. The offline test `tests/test_fh4_lenses.py` traces
the source float4 through a triangle, atlas layout and UV lookup. It
checks (255, 30, 10) before DSF texture compression and checks that the
same bytes on Xbox glass still use the Xenos transfer.

## Coverage

The local comparison `out/fh4-systems/lens-check.json` compares
`fh4.role` at 3ce290e8 and after this change. Iterate `stock(scene)`
for each car ZIP except Shared, keep the two light groups with draw-group
bit 0, then meshes with render pass bit 4, valid material id and nonempty
`exterior_lods(mesh.levels_of_detail & md.levels_of_detail)`. Count each
source mesh once, including different LOD meshes. All 783 scenes read
successfully. The second column of counts below restricts the same results
to the 757 media names in `out/fh4-database/stock-full/player/specifications.json`.

| Former treatment | All archives | Player selection |
| --- | ---: | ---: |
| Opaque trim | 22,317 | 22,212 |
| Omitted | 8,604 | 8,585 |
| Glass, black glass or window | 2,430 | 2,430 |
| Xbox lens preset | 138 | 138 |
| Body paint or chrome | 55 | 55 |
| Total meshes changed | 33,544 | 33,420 |
| Cars changed | 745 | 742 |

All changed meshes go to the new passive technique. Zero emitting roles
change. The five build controls have 40 changed meshes on HON_CivicR_04,
101 on JAG_IPACE_18, 78 on MAZ_MX5_16, 35 on MAZ_RX7_97 and none on
VW_94_IDR_18. These are source counts, independent of in-game visibility.

## Glass transmission masks (confirmed-static)

In `gls_ch1glossopacityemissive`, the branch on CB0[0][11].x
(hash 3570293091) enables a texture factor on 136 of the 5,850 changed
meshes, across 16 cars. The pixel shader's first instructions include

```text
mul r0.xyzw, v0.xyxy, CB0[0][3].xyzw
sample r0.x, r0.xyxx, T6[18].xyzw, S1[1]
max r0.x, r0.x, CB0[0][6].x
mul r1.xyz, r0.xxxx, CB0[0][0].xyzx
```

The branch selects either that product or the unmodified tint into
r3.xyz, used by the final o1.xyz calculation. In the input signature
v0.xy is TEXCOORD0. In CBMP the tiling vector at byte 48 is parameter
4083908582 and the minimum at byte 96 is 4148941383. TXMP maps
3243737750 to texture slot 18. Use the red channel, decode to linear
for DXGI BC7_UNORM_SRGB and read BC4_UNORM and RGBA8_UNORM as linear.
The importer bakes the maximum at each source texel before DSF filtering.
FH4 applies it after sampling, so bilinear blends across the minimum
and DSF block compression can still differ.

All 25 distinct per-car bindings in `out/fh4-systems/lens-mask.log` use
(1, 1) tiling. The source textures are 32 to 256 pixels square. The
largest set in one car is three bindings (Trailcat and both Titans).
The sheet has three unused 256-square slots starting at (1280, 1536)
below the rivet and heater masks and above the solid swatches. Keep
each binding at source resolution, keyed by texture path, tint and
minimum, using the existing tiled triangle splitter and atlas UVs.
Both flat and textured filters read the unmodified scene sheet from
the LIGHTS_FH4 family, with no second Xbox transfer.

For the RX-7 rear `clear_glass`, the red sample from
`maz_glass_tl_001_mask` spans 0 to 220/255 and the minimum is 0.25.
Multiplying by the linear tint 0.12743768 predicts sRGB bytes 50 to 93
in each channel. The mesh replay in `out/fh4-systems/lens-verify.log`
gave that range for both RX-7s and resolved all 136 masked meshes to
native optics (126 textured, 10 swatches). The full RX-7 build in
`out/fh4-systems/rx-verified.log` reports one lights#fh4 region at 1.000x
and zero lint problems.

## Passive patterned covers (#926, confirmed static)

On the RSX the amber cover in front of the rear indicator used opaque
trim. The material uses a different tint binding from the six shaders
above. In `gls_ch1normmaskglossch2norm.shaderbin` the first two CBMP
records at 0x766 and 0x77c bind 1833211687 and 4104581414 to bytes 0
and 16. Hash 1037986871 is at byte 208, and 200487307 at byte 248.
In the matching `CarLightScenario.pc.pso`, T18[28].r interpolates the
two colours. CB0[0][13].x selects the result or the first colour alone.

```text
sample r0.x, v0.xyxx, T18[28].xyzw, S1[1]
add r0.yzw, -CB0[0][0].xxyz, CB0[0][1].xxyz
mad r0.yzw, r0.xxxx, r0.yyzw, CB0[0][0].xxyz
ine r1.xyzw, l(0, 0, 0, 0), CB0[0][13].xyzw
ieq r1.xyzw, r1.xyzw, l(-1, -1, -1, -1)
if_nz r1.x
  mov r2.xyz, r0.yzwy
else
  mov r2.xyz, CB0[0][0].xyzx
endif
```

The last four RGB operations producing o1 multiply r2.xyz by the
view and scene terms as in the source tint section. Independently,
CB0[0][15].z enables an indexed emission term. The branch on r13.z
uses [12].x to read the controller, or writes zero to r6.xyz when
disabled. Require both switches present and false. Only replace
otherwise opaque trim on glass or lens parts of the two light groups.
Use the first colour with the existing native multiply and reflection
passes. For the RSX `glassRTL` this predicts linear (1, 0.3613068, 0),
or sRGB (255, 162, 0) before compression.

Of the 759 player scenes, 40 have this shader in the selected lamp
groups. Replay both views on those 40 against the existing bindings.
The only changes are 243 opaque trim draws on 17 cars (17,666 source
triangles), all pass 0x3c, none in the cockpit. The five exterior
detail levels have 65, 54, 44, 42 and 38 changes respectively. The
E39 M5 only changes at levels 2 through 4. All seven distinct tints
produce the expected swatches. The 20 turn and 10 reverse draws of
this shader retain their assigned functions. See `out/passive/selected.json`
and `survey.log`.

The Ascari's `glm_ch1_illuminatingglass_ch1mask` has its own emission
on both front turn covers. Its [12].x switch is on and [10].x reads
index 70. T13[23] (1156339763) supplies the radial and gradient masks,
both nonzero at every triangle centroid. The two covers still need a
separate emitting glass path. See `out/vis/binding.log` and
`out/vis/masks.log`.

## Black emission and constant transmission (#926, confirmed static)

In `glm_ch1_illuminatingglass_ch1mask.shaderbin`, CBMP maps 4285001346
to byte 188 ([11].w), 2614023278 to byte 16 ([1].rgb), 200487307 to
byte 192 ([12].x) and 1227912096 to byte 160 ([10].x). In the PC
CarLightScenario pixel shader the compare on [11].xzw puts the last
switch, [11].w, in r2.z. After sampling T13[23] and optionally
multiplying by T8[18], the shader executes

```text
if_z r2.z
  mul r6.xzw, r6.xxxx, CB0[0][1].xxyz
endif
```

With this scalar path selected and the bound colour exactly black,
all three emission components are zero. Even with [12].x enabled, the
controller, gain and angular factors that follow multiply zero. The
index does not enter the decision. This proof fails for the RGB map
branch and for any nonzero colour, including Ascari's amber turn glass.

The independent transmission path uses the same fields as the glass
transmission masks above. T9[19] is 3243737750. When [11].x is false,
the shader copies [0].rgb (421910975) into r3.xyz. Otherwise it uses
that tint times max(T9.r, [6].x). The final o1 calculation uses r3.xyz.
For a minimum of one and a BC4_UNORM sample the multiplier is one at
every UV. Check DXGI format 80 in the actual DDS header before taking
that branch. A floating-point texture can exceed one.

Replay both views of the two lamp groups across the 759 player scenes.
Of 6,603 active glass or lens draws of this shader, 870 opaque trim
draws have a black scalar emission term. Only 99 on 14 cars have the
constant transmission above (8,136 source triangles, all pass 0x3c,
none in the cockpit). The mask is off on 23. All 76 enabled masks
with minimum one are BC4_UNORM. The five predicted swatches are
(255,255,255), (255,30,10), (232,95,0), (255,130,30) and (240,10,10).
The other 771 draws need variable transmission, including the Karmann
Ghia turn covers. See `out/emitting/flatcheck.log`, `variable.log`
and `out/zero/selected.json`.

## Variable transmission with black emission (#926, confirmed static)

The same `glm_ch1_illuminatingglass_ch1mask` shader binds 4083908582
at byte 48, 4148941383 at byte 96 and 3570293091 at byte 176. In the
PC CarLightScenario pixel shader v0.xy is TEXCOORD0. The sequence
before the [11].x select described above is

```text
mul r0.xyzw, v0.xyxy, CB0[0][3].xyzw
sample r0.x, r0.xyxx, T9[19].xyzw, S1[1]
max r0.x, r0.x, CB0[0][6].x
mul r1.xyz, r0.xxxx, CB0[0][0].xyzx
```

S1 is the linear wrap sampler (see `fh4-glass.md`, the Steam DXBC
registers). The reader takes TEXCOORD0 in DXGI format 35 (R16G16_UNORM),
applies the mesh transform (offset + scale times the unsigned
normalized coordinate) and stores (u, 1-v). With unit shader tiling,
`atlas_uv` restores V. For each axis of length N texels, require both
ends of the transform, offset and offset + scale, in
[0.5/N, 1 - 0.5/N]. This keeps the base mip bilinear footprint
inside the tile for every possible vertex and interpolated UV.
Require this on every selected draw of the binding. The filter then
needs neither repeat cuts nor UV clamping.

Use the existing glass filter only for BC4_UNORM with the mask on,
a minimum in [0, 1) and the black scalar emission proof above. Only
opaque fallback trim can change. Baking the minimum per texel before
sRGB encoding approximates filtering across the minimum. Compression
and mip filtering can also change the final samples.

The sheet has three 256-square cells from (1280, 1536) to (2048, 1792)
exclusive. The 128 solid swatches start at y = 1792. Count distinct
path, tint and minimum combinations across the selected views and
detail levels, including previously supported filters. If their
union exceeds three cells, keep only the previous filters.

Of the 771 draws on 42 cars, 656 use BC4_UNORM and unit tiling.
88 exceed a cell. Of the other 568, all have TEXCOORD0 format 35
and 392 belong to bindings reaching outside the inset. Other texture
formats are DXGI 29 (56), 98 (49, including 20 with zero tiling)
and 99 (10). This leaves 176 draws on 13 cars, 22 bindings and
8,760 triangles with no splits. Replay of 161,659 lamp draws in
759 stock scenes found only these changes. All 136 earlier masked
draws kept their roles. Source positions and indices match exactly.
All sets fit, with at most 42 of 128 solid cells used on these cars.
The two Hoonicorn variants release two solid colours each, the CC8
one. Wheel geometry and sampled wheel colours are unchanged. See
`out/mask13/survey.json`, `cutoffs2.log`, `verified/final.json`
and `verified/swatches.log`. Repeating the replay after #963 skips
ten plate draws on the two 1957 Bel Air variants. The resulting
161,649 draws give the same changes (`rebased/final.json`).

An earlier experiment allowed repeat cuts. The existing damage
conversion derives panel boxes from packed vertex populations
(`DamagePlan._finish` and `robust_box`). Changing the tessellation
can change those boxes even at constant surface area. On the
Twerkstallion the boot centre moved from z = -1.252 to -1.284 m.
That binding crosses an edge and stays on the previous path.

The Karmann Ghia has three 32-square BC4 filters. Its red turn
cover uses a minimum of 0.34666669 and a mask spanning 0 to 255.
The predicted sRGB range (159, 14, 3) to (255, 30, 10) matches the
bake. The packed rear view at 512 by 244 changes from zero pixels
per side to 198 on the respective side at LOD 1, 191 at LOD 3 and
190 at LOD 4. LOD 5 has no turn backing and still gives zero.
These are offline light-mask comparisons with unchanged emitter
assignments (`out/mask13/verified/packed.log` and `karmann.jpg`).

The 20 packed pairs (13 changes and seven controls) keep identical
PDL bytes and lamp tables. The Supervan retains its existing 0.996x
packed atlas scale, the other twelve use 1.000x. Removing just the
changed cover faces from both versions leaves a small difference on
Karmann Ghia rear paint and chrome, at most three byte levels. The
affected vertices differ in sky visibility. The body sky calculation
excludes lamp glass from occluders (`forza2dsf/vertices.py`). Positions,
normals, UVs and texture samples agree there. See `verified/isolate.log`
and `verified/chrome.log`.

## Periodic borders for variable transmission (#926, confirmed-static)

The same shader and black scalar emission proof apply at a tile edge.
Checking just the indices used by each draw recovered no additional
inset binding among the 392 draws above (`out/wrap13/inventory.log`).
S1 wraps across both edges, including diagonally at a corner. Repeat
the baked filter three times on each axis and map the continuous UV
to (uv + 1) / 3. With the reader's V flip undone by `atlas_uv`, the
coordinate in each axis is N + N times the original coordinate. This
translation commutes with triangle interpolation. The two neighbours
of each sample are the original texels modulo N, including for
negative UVs. Taking the fractional part at vertices would interpolate
across the wrong part of the texture.

Require 3N <= 256 and both transformed endpoints in [1, 3N - 1]
in the repeated image's texel coordinates. At unit scale the one
texel margin includes the bilinear half texel and at most another
half for binary16 UV rounding (spacing 2^-11 below one on a
2048-square atlas). A missing first UV transform gives no bound.
The same source proof covers all views and LODs sharing the binding.
This reproduces the base mip footprint of the baked filter. The
minimum, sRGB encoding, atlas resampling, compression and mips still
limit agreement with the original shader.

Only use the three reserved cells if the strip is otherwise empty.
In a mixed trial, allocating from the opposite end still changed
the final packing of previous masks on the Mk II, Supra and Gremlin.
Two Mk II samples moved by up to 11 byte levels. Collision bytes also
changed on the Mk II and Supra (`out/wrap13/mixed.log` and `boxes.log`).
This excludes 117 draws on six cars. Both Baja variants need four
bindings each (32 draws), and a Skyline GTS-R binding reaches 113.807
texels past a 64-texel tile (eight draws). Another binding on the
Skyline fits. See `out/wrap13/totals.log`.

Replaying 161,649 draws on 759 stock scenes adds 235 draws on 17
cars, 28 bindings of size 32 or 64 square. All 10,006 triangles keep
their positions and indices. The previous 312 masked draws on 29
cars keep their cells, filter bytes and UVs. Independent bilinear
sampling at triangle vertices, edge midpoints and centroids gave
70,042 samples, 8,599 crossing the inset, with maximum absolute
error below 7e-12 byte levels against modular addressing. See
`out/wrap13/rebased/final.log` and `final.json`.

For the packed check, apply `dsf_materials.Region.map` to the source
texel positions using each logged rectangle, scale and four-texel
padding, then round normalized UV0 to binary16 as in
`forza2dsf/vertices.py`. All 8,970 filter triangles across 60 nonempty
levels matched. Maximum rounding was 0.49953 atlas texels. The closest
source edge was 27.24 texels away. The Power Wagon and Woody kept
their 0.996x scales and the other 15 cars used 1.000x. Each filter
has a matching reflection pass. All 27 pairs including ten controls
kept identical UPVH bytes, lamp tables and emitter assignments.
See `out/wrap13/verified/quant.json` and `compare.json`.

Comparing the opaque and filter passes together preserves positions,
panel assignments, packed crush positions and intact normals. Changed
material seams can affect the damaged normal rotation, calculated
per subsection by `damage/plan.py` from area-weighted normals.
The S5.zw differences on the GW400R and 928 GTS are confined to new
glass (39 and 22 triangles respectively). On the RJ Pro2, nine
opaque triangles away from the lights differ by one byte level at
11 corners. See `verified/delta.log`, `faces2.log` and `rj.log`.

The Twerkstallion's 64-square `square_gradiation_001_mask` extends
0.197 and 0.141 texels outside the tile. Its 0.406522 minimum gives
(171, 85, 16) to (255, 130, 30) in sRGB. The 1,002 triangles now
transfer without the boot displacement observed with repeat cuts.
In the axial rear view, 2,752 of 2,769 changed pixels reveal unbound
trim and 17 reveal chrome. The outer backing is `lights_smooth_CH1_off`.
The packed rear still has no turn emitter. Both Falcon XA variants
gain 1,890 responding pixels and the CTS-V gains 378 in the 512 by
244 exterior comparison with all lamps toggled. The Twerkstallion
stays at zero (`verified/under.log` and `response.log`).

## Illuminating-glass parity and exterior sidemarker covers (#926, confirmed static)

Disassembling `glm_ch1_illuminatingglassCarLightScenario.pc.pso` and
`glm_ch2_illuminatingglass_ch1maskCarLightScenario.pc.pso` with
`d3dcompiler_47.dll` confirms the same scalar-emission and transmission
maths as `glm_ch1_illuminatingglass_ch1mask`:

* `glm_ch2_illuminatingglass_ch1mask` uses the exact same CBMP register
  offsets (`[0].rgb` tint `421910975`, `[1].rgb` emission `2614023278`,
  `[3].xy` tiling `4083908582`, `[6].x` min `4148941383`, `[8].w`/`[9].x`
  gains, `[10].x` offset `1227912096`, `[11].x` lens mask enable `3570293091`,
  `[11].w` RGB map switch `4285001346`, `[12].x` emissive enable `200487307`).
* `glm_ch1_illuminatingglass` uses the same parameter hashes shifted by one
  register where the extra mask is absent (`[0].rgb` tint, `[1].rgb`
  emission, `[3].xy` tiling, `[5].x` min, `[7].w`/`[8].x` gains, `[9].x`
  offset, `[10].x` lens mask enable, `[10].z` RGB map switch, `[10].w`
  emissive enable).

Adding both shaders to `ILLUMINATING_GLASS` extends the black-emission
passive transmission proof within `PrimaryLights`/`SecondaryLights` to 11
additional cars (95 draws, including `MIT_EclipseGSX_95`, `BMW_X5M_11` and
`SUB_WRXSTI_15`).

Outside the two light groups, exterior `BumperF`, `BumperR`, `Fenders`,
`Doors` and `Platform` `glass*sidemarker*` / `lens*sidemarker*` covers on
the six `LENS_SHADERS` execute the identical multiplicative `GLASS_TINT`
pass and often sit directly over newly bound exterior reverse and turn
emitters (`ALF_4C_14`, `LEX_LFA_10`, `SUB_WRXSTi_08`, `PON_TransAm_73`,
`OLD_442_69`, `NIS_GTRLM_95`). Routing unmasked `LENS_SHADERS` sidemarker
covers (`sidemarker_cover` with `not masked_lens(mat)`) to `detail_glass_fh4`
converts 5,831 exterior draws across the 759-car roster while keeping
`lamp_cover` and `Sheets.plan` strictly on `PrimaryLights`/`SecondaryLights`
so zero existing `variable_lenses` or `wrapped_lenses` allocations are
displaced (verified unchanged on `FOR_FalconXAStreet_72` and `POR_928GTS_93`,
and 0 masked sidemarkers exist across all 759 stock scenes).

## Fixed instrument covers (#1122, confirmed static)

Both Capri archives have three relevant draws named `Dash/dashStructureBezels_a_LODS0`.
The printed clock uses 168 triangles of `int_gauges` in pass 0x38
([printed faces](fh4-dials.md)). The two amber patterned triangles
use `int_gls_ch1glossopacityemissive` with opacity 0.30, an opacity
map and a coloured tint. The remaining 24 triangles, slot
`gls_clear_Radio|dashstructurebezels_a`, use the same clear material
as the instrument cluster. Only the cluster reached cockpit glass
because the driver binding checked the assembly and part name.

In the Steam `_library/Shaders.zip`, disassemble
`int_simpleglass/int_simpleglassCarLightScenario.pc.pso`. At the end,

```text
add r0.z, l(1.000000), -CB0[0][1].y
mul r1.xyz, r0.zzzz, CB0[0][0].xyzx
mul r1.xyz, r0.xxxx, r1.xyzx
mad r0.yzw, r1.xxyz, r0.yyyy, l(0,-1,-1,-1)
mad o1.xyz, CB3[4][28].wwww, r0.yzwy, l(1,1,1,0)
```

The first product is 0.98 in each channel before view and scene terms.
Require pass 0x1c and the full `int_simpleglass.shaderbin` CBMP block
at 0x646, white float4 at byte 0, 0.25 at 16, float32(0.02) at 20 and
1 at 24. See [the four parameter hashes and vanilla Zonda cover](fh4-glass.md#clear-instrument-covers-967-confirmed-static-and-vm-trial).

The MGA's `plastic123` bezel uses the other existing clear cluster
program, `gls_ch2glossopacityemissive`, pass 0x3c. Its CBMP starts
at 0x766 with the same first three bindings, then 4193360806 at byte
24 (0.5) and 2807857874 at 28 (1). In its CarLightScenario pixel
shader, lines 535–544 test damage against [1].z and use [1].y for
clean opacity. Lines 2616–2620 multiply `1 - r1.w` by [0].rgb and
the view term before writing o1. Keep both existing parameter checks.
Neither a slot suffix nor a white tint alone establishes this pass.

For Dash, Gauges, CenterStack and CenterConsole, change only the
driver's opaque `interior` fallback. Require a rigid `root` attachment
with no skinning or morph weights for additional covers. The M Coupe's
gauge pod is rigid, while its shifter uses two skinning elements.
Keep the named pod and cluster paths for [coincident covers](fh4-dials.md#one-surface-across-two-position-grids).
The new `glass_<part>_fh4` sections get the same DSF `glass` material,
surface-only `/lamp/` UV group and chassis link. This leaves the
exterior role, window crack records, skipped draws and digital UVs alone.

### Stock player survey

Against 38461568, enumerate `stock` player attachments in the cockpit
draw group, apply scene material overrides and run `selected_meshes`
at LOD0. Replay `driver_binding` on 11,291 glass, window, gauge and
glass-slot draws in 759 player scenes (zero read errors). Of the two
clear signatures on the four instrument assemblies, 548 draws were
skipped, 143 already used cockpit glass and 11 had other non-interior
roles. Of 76 opaque fallbacks, 18 bind to the steering spindle and
three shifters are skinned. The other 55 draws on 47 cars change
from opaque to glass, 4,409 source triangles before head visibility.
No exterior role, selected LOD or window binding changes. The table
counts source draws once, including a combined mesh as a single draw.

Replaying `fh4_gauges.find` with the original UV0 and local indices
of 380 Gauges digital draws on 376 cars finds 64 supported panels.
All 380 driver bindings are identical. Five supported cars change
cover geometry classification only, the two Fiestas, A45 AMG, 718
Cayman and 918 Spyder. The display section, source subsection reference
and local indices passed to `find` are independent of the cover's
section. This checks panel selection, not pixel visibility in every
cockpit. Local evidence under `out/` includes `survey.jsonl`,
`fixed.jsonl`, `panels.jsonl`, `check.log` and `changed.json`.

| Car | Assembly and mesh | Shader | Triangles |
| --- | --- | --- | ---: |
| AST_DB11_17 | CenterStack/centerStackBezels_a_LODS0 | int_simpleglass | 266 |
| AST_DB11_RETAIL_17 | CenterStack/centerStackBezels_a_LODS0 | int_simpleglass | 266 |
| AST_DB5Bond_64 | CenterStack/nav_a_LODS0 | int_simpleglass | 2 |
| BMW_MCoupe_02 | Dash/gaugePod_a_LODS0&#124;glassGaugePod_a_LODS0 | int_simpleglass | 43 |
| BUI_GSX_70 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 14 |
| BUI_GSX_70 | Dash/glassGaugeCluster_a_LODS0 | int_simpleglass | 26 |
| CHE_150UtilitySedan_55 | Dash/dashStructureBezels_label_a_LODS0 | int_simpleglass | 2 |
| FOR_Anglia_59 | Dash/dashStructureBezels_label_a_LODS0 | int_simpleglass | 68 |
| FOR_Capri_74 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 24 |
| FOR_Capri_HE_74 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 24 |
| FOR_DuallyHotRod_49 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 4 |
| FOR_HooniganFiestaWRC_17 | Dash/dashPad_a_LODS0 | int_simpleglass | 48 |
| FOR_HooniganFiestaWRC_17 | Gauges/gaugeCluster_a_LODS0 | int_simpleglass | 236 |
| FOR_HooniganRS200_86 | Dash/glassGaugeCluster_a_LODS0 | int_simpleglass | 160 |
| FOR_MSportFiesta_17 | Dash/dashPad_a_LODS0 | int_simpleglass | 48 |
| FOR_MSportFiesta_17 | Gauges/gaugeCluster_a_LODS0 | int_simpleglass | 236 |
| for_pursuitute_15 | CenterConsole/glassCenterConsoleStructure_a_LODS0&#124;glassShifterAssy_a_LODS0 | int_simpleglass | 94 |
| for_pursuitute_15 | Dash/gaugePod_a_LODS0&#124;glassGaugePod_a_LODS0 | int_simpleglass | 101 |
| FOR_RS200Evolution_87 | Dash/glassGaugeCluster_a_LODS0 | int_simpleglass | 160 |
| GTA_Spano_16 | CenterConsole/centerConsoleStructure_label_a_LODS0 | int_simpleglass | 2 |
| GTA_Spano_16 | CenterStack/centerStackStructure_label_a_LODS0 | int_simpleglass | 104 |
| HOL_CommodoreVK_85 | Dash/dashStructure_a_LODS0 | int_simpleglass | 378 |
| HON_CivicRS_74 | Dash/dashStructure_a_LODS0&#124;glassGaugePod_a_LODS0 | int_simpleglass | 52 |
| INT_Scout800A_70 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 10 |
| JAG_CX75_10 | CenterStack/centerStackBezels_a_LODS0 | int_simpleglass | 244 |
| JAG_FTypeProject7_16 | CenterConsole/centerConsoleStructure_label_a_LODS0 | int_simpleglass | 8 |
| JAG_MkII38_59 | Dash/dashStructure_a_LODS0 | int_simpleglass | 86 |
| JAG_MkII38_59 | Dash/steeringColumn_a_LODS0 | int_simpleglass | 28 |
| LOT_Cortina_66 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 8 |
| LOT_EspritBond_77 | CenterConsole/centerConsoleBezels_a_LODS0 | int_simpleglass | 2 |
| LR_Defender_97 | Dash/dashPad_a_LODS0 | int_simpleglass | 2 |
| LR_RangeRover_70 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 2 |
| MAS_A6GCS53_53 | Dash/glassSteeringWheel_a_LODS0 | int_simpleglass | 145 |
| MAZ_RX7SpiritR_02 | CenterStack/centerStackBezels_label_a_LODS0 | int_simpleglass | 82 |
| MCL_Speedtail_19 | Dash/dashPad_a_LODS0 | int_simpleglass | 16 |
| MER_A45AMG_13 | Gauges/gaugeCluster_a_LODS0&#124;glassGaugeCluster_a_LODS0 | int_simpleglass | 71 |
| MER_AMGHammer_87 | Gauges/gaugeCluster_a_LODS0&#124;glassGaugeCluster_a_LODS0 | int_simpleglass | 23 |
| MER_C63AMGCoupe_16 | CenterStack/glassGaugeCenterStack_a_LODS0 | int_simpleglass | 14 |
| MG_MGA_58 | Dash/dashStructureBezels_a_LODS0 | gls_ch2glossopacityemissive | 98 |
| MIN_Traveller_65 | Dash/steeringColumn_a_LODS0 | int_simpleglass | 70 |
| MOR_AeroSS_10 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 2 |
| MOR_AeroSS_10 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 42 |
| MRC_Coupe_49 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 40 |
| MRS_MinorIITraveler_53 | Dash/dashPad_label_a_LODS0 | int_simpleglass | 134 |
| NIS_510_70 | Dash/gaugePod_a_LODS0&#124;glassGaugePod_a_LODS0 | int_simpleglass | 97 |
| NIS_Skyline2000GTR_71 | CenterStack/centerStackBezels_a_LODS0 | int_simpleglass | 2 |
| PON_GTOJudge_69 | CenterStack/centerStackBezels_a_LODS0 | int_simpleglass | 2 |
| POR_718CaymanGTS_18 | CenterStack/nav_a_LODS0 | int_simpleglass | 34 |
| POR_718CaymanGTS_18 | Dash/dashStructure_a_LODS0 | int_simpleglass | 66 |
| POR_918Spyder_14 | CenterConsole/centerConsoleStructure_label_a_LODS0 | int_simpleglass | 246 |
| RAM_RebelTRX_17 | CenterStack/centerStackStructure_a_LODS0 | int_simpleglass | 12 |
| SHE_1000_12 | Gauges/glassGaugeClusterCustom_a_LODS0&#124;glassGaugeCluster_a_LODS0 | int_simpleglass | 249 |
| VAU_MonaroVXR_05 | CenterStack/centerStackStructure_label_a_LODS0 | int_simpleglass | 6 |
| VW_Baja_70 | Dash/dashStructure_a_LODS0 | int_simpleglass | 192 |
| VW_KarmannGhia_67 | Dash/dashStructureBezels_a_LODS0 | int_simpleglass | 18 |

## CH1 instrument covers (#1373, confirmed-static)

The Clio 200 Cup uses `int_gls_ch1glossopacityemissive` on a separate
74-triangle cover. Its slot `gls_customLitCH1_001` gets the ordinary
`interior` fallback. The simple and CH2 cover tests above missed it.
Use the same DSF chassis-linked glass section as the Clio 197 for a
rigid, unskinned, unmorphed `root` cover on `Gauges/glassgaugecluster`
or `Dash/glassgaugepod`. Keep skipped slots and other techniques intact.
The restriction to named covers matters here. White CH1 materials
also occur on dash structures, steering wheels and centre-stack trim.

### PC shader bindings

Read the 21 CBMP records starting at 0x7c6 and four TXMP records at
0x996 in the interior CH1 shaderbin in `media/_library/Shaders.zip`.
Disassemble the matching `CarLightScenario.pc.pso` and `.vso` with
`D3DDisassemble` from d3dcompiler_47. These are byte offsets in CB0[0].

| Bytes | Parameter hashes in order | Pixel shader use |
| --- | --- | --- |
| 0, 16 | 421910975, 2614023278 | transmission tint, scalar emission colour |
| 32, 40, 48, 56 | 1334899531, 2485952580, 1711498804, 763429556 | opacity, normal, gloss and light UV scales |
| 64, 68, 72, 76 | 1087173465, 3255745165, 691601806, 4005214566 | tint scale in lighting, opacity endpoints, normal strength |
| 80, 84, 88 | 1391041955, 3118343840, 1866843633 | gloss endpoints, emission gain |
| 96, 100 | 2428807807, 1227912096 | additional and main controller indices |
| 112, 116, 120, 124 | 1870311506, 1430086685, 3103923862, 4285001346 | enable opacity, normal and gloss maps, use RGB emission |
| 128, 132 | 150817243, 200487307 | mix controllers, enable emission |

TXMP maps 1770825295, 2837404023, 1156339763 and 4192733069 to
t16 (opacity), t17 (gloss), t18 (light) and t19 (normal) respectively.
The opacity branch at PS lines 101–116 interpolates from [4].y to
[4].z by t16.r (0.5 when CB3[4][44].x is zero). With [7].x false,
only [4].y reaches r1.x. Require all three surface maps off, white
float4 tint and a scalar float in [0, 1). At lines 1723–1728,

```text
add r0.x, -r0.x, l(1.000000)
add r0.y, -r1.x, l(1.000000)
mul r0.yzw, r0.yyyy, CB0[0][0].xxyz
mul r0.yzw, r0.xxxx, r0.yyzw
mad r0.yzw, r0.yyzw, r1.zzzz, l(0,-1,-1,-1)
mad o1.xyz, CB3[4][28].wwww, r0.yzwy, l(1,1,1,0)
```

Thus the transmission factor before view and scene terms is
`(1 - opacity) * tint.rgb`, 0.98 for both Clios and 0.70 for the Ranger.
DSF supplies the neutral cockpit glass response, so these coefficients
classify the surface and do not set DSF's reflection or transmission.

Neither interior program has a shatter threshold or a separate tint
mask. Interior CH2 has only hashes 421910975, 1087173465 and 3255745165
at 0, 16 and 20 (CBMP 0x7c6, PS 1576–1580). The two non-interior
programs use pass 0x3c and CBMP 0x766. CH2 tests 4193360806 at byte
24 against the damage product at PS 535. CH1 tests it at byte 112
(PS 566), uses opacity at 104 and a separate 3570293091 tint mask
switch at 176. Neither layout applies to the Clio.

### Why the enabled light contributes zero at the driver eye

PS 207–229 selects t18.rgb or t18.r times [1].rgb, then multiplies
by controller [6].y, or by `controller([6].x) + 0.15 * controller([6].y)`
when [8].x is set. With [8].y false the result is zero. Otherwise it
is multiplied by [5].z and `1 - CB4[8][0].y`. Both Clios enable RGB
emission with controller 13 and gain 0.035. The texture is decisive.

```text
mad o0.xy, v3.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx
mul r4.xyzw, v0.xyxy, CB0[0][3].xyzw
sample r2.xyz, r4.zwzz, T7[18].xyzw, S1[1]
```

The first line is the VS expansion of TEXCOORD0 (DXGI 35, R16G16_UNORM).
Use the whole offset-to-offset-plus-scale interval before the reader's
V flip. Both Clio draws occupy U 0.02890462–0.03039991 and V
0.02941328–0.03004563 with unit t18 tiling. The shared swatch
`defaultch1_lite_562303fa-94b9-44d0-aa78-7cdd8845774c` decodes as
256 × 256 BC7 sRGB. RGB ranges from 0 to 245, but the first nonzero
row is 27. Every bilinear sample between row centres 0.5 and 26.5 is
black. Require that exact binding, UVs inside the texture, and a span
of at most one base texel per axis for the enabled path. The two spans
are 0.383 and 0.162 texels. Mips 1–3 also sample black there. This is
a magnified cover check, not a claim about arbitrary minification
(the 4 × 4 mip has no black texels). Reject other enabled maps.

### Stock replay and packages

On ocean at nice 19, read stock attachments with scene overrides,
COCKPIT and LOD0 on all 759 players. `runs/glass1373/stock/census.jsonl`
records all 8,105 glass/window candidates, including part, slot, pass,
parameters, bone, skinning, morphs and selection. The table counts
the four gloss/opacity programs before window filtering. Instrument
columns cover Dash, Gauges, CenterStack and CenterConsole together.

| Program | Pass | Draws / cars | Distinct parameter sets | Instrument draws / sets |
| --- | --- | ---: | ---: | ---: |
| Interior CH1 | 0x1c | 384 / 204 | 289 | 150 / 121 |
| Interior CH2 | 0x1c | 353 / 186 | 34 | 199 / 31 |
| CH1 | 0x3c | 583 / 222 | 299 | 5 / 2 |
| CH2 | 0x3c | 583 / 257 | 197 | 19 / 6 |

Interior CH1 opacity values 0, 0.02, 0.30, 0.50, 0.60, 0.85 and 0.90
occur 7, 157, 50, 3, 41, 2 and 124 times. Of 150 instrument draws,
143 are rigid root, seven non-root, 48 enable opacity mapping and
42 enable emission (12 both). Of eight named covers, five already
skip and three use opaque interior. No interior CH2 draw has either
named cover. Its only instrument draw at 0.02 is tinted.

Against f514185f, `stock/replay.jsonl` compares 607,249 selected meshes
and 156,412 driver draws with zero read errors. All 603,341 exterior
LOD selections match. Only these three `Gauges/glassGaugeCluster_a_LODS0`
draws change to `glassgaugecluster_fh4`, 332 source triangles total.

| Car | Slot | Triangles | Driver pixels changed, 1280 × 720 |
| --- | --- | ---: | ---: |
| REN_Clio200Cup_10 | gls_customLitCH1_001 | 74 | 23,477 |
| REN_Clio200Cup_HE_10 | gls_customLitCH1_001 | 74 | 23,429 |
| FOR_RangerRaptor_19 | ID03_stitch_001&#124;glassgaugecluster_a | 184 | 5,315 |

Paired host-free fleets under `runs/glass1373/final/out/{before,after}`
pass UPVH lint and package validation on all ten builds. Kind 0 and 2
visual digests match throughout. Both controls, REN_Clio197_07 and
SUB_WRXSTi_05, retain identical packed car.sp bytes. The latter has
the same CH1 slot on a steering wheel. Physical DAY at the report eye,
17° horizontal toward (0.337036, 0.2146, 0.81885), changes 188,286
of 740 × 440 pixels on the Clio, all under the cover. Both scales,
needles and the red gear display are visible. Comparing with the
pre-#1374 build gives zero display differences behind the opaque cover
and 6,713 pixels through the glass.

At 75° the Clio head-visibility step retains 16 and 17 additional
triangles respectively, including four more cockpit badge triangles
each. Outside the new glass 67 and 46 chassis/decal pixels differ
(15 and 13 by more than one byte). The Ranger has no differences
outside the cover. See `final/{verify,regions,compare}.log`.

## Shared `FORZA_LensMultiply` pass and `MODL T < 16` headroom (#1270, confirmed-static)

`FORZA_LensMultiply` (`UID_LENS_MUL`, `DESTCOLOR, ZERO` blend in `lamp_shaders.py`)
depends solely on vertex attributes (`UV0`, `UV1`, panel/damage `s9`, `s12`),
`g_texDiffuseMap` (the vehicle's `Lights` atlas), `g_texDecalNormalMap`, and
`g_v4LensFilterScale`/`g_v4LensFilterBias`. All FH4 passive `detail_glass_fh4`
lenses and all FH4 v5 emitting lenses (`#1263`) evaluate the identical identity
filter `lens_mul_spec("detail_glass_fh4", {})` (`scale = (1, 1, 1)`,
`bias = (0, 0, 0)`) on the same vehicle texture, independent of which
`BackingSpec` or light function pass 1 (`FORZA_EmissiveLensReflect`, `ONE, ONE`)
draws afterward. Because every `mul` submodel draws at pass rank 0 strictly
before every `refl` submodel at pass rank 1, sharing one `FORZA_LensMultiply`
MACO and merging identical-material `FORZA_LensMultiply` transparent submodels
on each `(part, LOD)` is algebraically invariant and frees transparent submodel
slots under DSF's hard engine limit `T < 16` (`Driver.exe 0x006C1EC0`,
`MAX_TRANSPARENT_SUBS = 15`).

Implementation:
- `dsf_materials/binding.py` (`_shared_fh4_mul`, `_install_emitting_lens`):
  reuses an already-installed passive `detail_glass_fh4` `FORZA_LensMultiply`
  MACO when its MARP list matches byte-for-byte, or installs one
  `FORZA_LensMultiply_FH4` MACO once, binding each emitting lens `BackingSpec`
  directly to its own `FORZA_EmissiveLensReflect` MACO (`mul_to_refl[refl] = shared_mul`).
- `forza2dsf/entry.py` (`rebuild_drsp`, `rebuild_modl`): expands twin
  `FORZA_LensMultiply` slices for emitting lenses and merges identical shared
  `FORZA_LensMultiply` transparent submodels per `(part, mask)` within DSF's
  16-bit vertex-span (`0xFFFF`) and primitive-count (`3 * 0xFFFF`) limits,
  dropping unreferenced pre-merge `SBMC` entries from `DRSP`. FM4 and FH1 cars
  have no `mul` values in `mul_to_refl` and take the untouched 1-to-1 path.
- `formats/upvh.py` (`_check_optics_lod`): validates exact `(vb_uid, v0, v1, v2)`
  triangle multiset equality between `mul` and `refl` passes (in addition to
  strict `mul <= refl` pass ordering and duplicate-slice rejection) when `mul`
  slices are merged.

Across all 759 playable stock FH4 scenes (0 read errors), 521 cars have
emitting lenses and 518 have >= 2 FH4 `mul` passes (267 at 2, 140 at 3, 67 at
4, 33 at 5, and 11 at 6), saving 935 duplicate `FORZA_LensMultiply` MACOs /
transparent submodel slots roster-wide. Paired host-free builds against
`bf850f12` verify:

| Car | `mul` MACOs | Exterior `part 0 mask 2` transparent subs | Full `part 0 mask 4` transparent subs | `upvh` lint | `car_render` pixel diffs (5 views x `day`/`day_lit` + garage) |
| --- | :---: | :---: | :---: | :---: | :---: |
| `TVR_Sagaris_05` | `6 -> 1` | `14 -> 9` | `10 -> 7` | `0 problem(s)` | `0` (`max_diff = 0`) |
| `TVR_Sagaris_HE_05` | `6 -> 1` | `14 -> 9` | `10 -> 7` | `0 problem(s)` | `0` (`max_diff = 0`) |
| `POR_996GT3_04` | `6 -> 1` | `14 -> 9` | `14 -> 9` | `0 problem(s)` | `0` (`max_diff = 0`) |
| `FOR_MustangGT_18` | `3 -> 1` | `7 -> 5` | `7 -> 5` | `0 problem(s)` | `0` (`max_diff = 0`) |
| `ALF_GTA_65` | `4 -> 1` | `9 -> 6` | `9 -> 6` | `0 problem(s)` | `0` (`max_diff = 0`) |

The FH1 control (`BMW_M3E92_08@fh1`, `port_batch build --no-store`) produced a
byte-identical `dngvehicles.sp` archive (matching SHA-256) and `0 changed` in
`render_compare diff`.

## Explicit-turn emitting covers, inner illuminating glass and compound labels (#926, confirmed-static)

The `CarLightScenario.pc.pso` emission proof for `ILLUMINATING_GLASS` and
`gls_ch1glossopacityemissive` (`_glass_emissive_active`: `EMISSIVE_ENABLED=True`,
both `GLASS_EMISSION_GAINS > 0`, and either `GLASS_EMISSION_RGB_MAP=True` or
nonzero scalar RGB `2614023278`) and the `Offset_Null (70)` explicit-label
rule (`fh4-emitters.md`) extend cleanly to three remaining decodable surfaces:

1. **Active `eo == 70` outer covers (`fh4_lamps.cover_function`, `fh4/materials.py`)**:
   on sided cover parts (`COVER_SIDED = (?:glass|lens)([lr])[htf]l$`) inside
   `PrimaryLights`/`SecondaryLights`, an active `_glass_emissive_active` cover
   at `offset == 70` whose slot matches `TURN` routes through `EMITTING_LENS`
   (`detail_glass_fh4_indicator_left`/`right`, native v5 `FORZA_EmissiveLensReflect`
   + shared `FORZA_LensMultiply` after `#1270`). Across all 759 stock player
   scenes, every matched cover carries `GLASS_TINT`, has no merged `|` mesh
   name, and shares no `ILLUMINATING_GLASS` MATI with an inner mesh. This fixes
   4 of the 6 previously one-sided cars (`MER_AMGGTR_17`, `MER_AMGGTR_RETAIL_17`
   via `SecondaryLights/lensltl|rtl` `gls_leftsignal`/`gls_rightsignal`;
   `TVR_Sagaris_05`, `TVR_Sagaris_HE_05` via `PrimaryLights/glasslhl|rhl`
   `gls_sealedbeam_010_turn`/`reflector_seambeam_turn`), adds rear L+R covers
   on `VW_Type2_63`/`VW_Type2_HE_63` (`gls_maskededge_002_turn`), and upgrades
   emitting turn covers on 13 more cars (`ASC_KZ1R_12`, `AST_DB4GT_60`,
   `AST_V12Vantages_14`, `BUG_Chiron_17`, `FIA_X19_75`, `JAG_XJ220_93`,
   `MER_AMGGT_15`, `MIN_JCWGP_13`, `POR_914_70`, `POR_996GT1_98`,
   `REN_AlpineA110_73`, `TOY_HiluxArctic_14`, `ope_manta400_84`).
2. **Non-cover active `eo == 70` `ILLUMINATING_GLASS` diffusers (`fh4_lamps._active_offset`)**:
   `_active_offset` already rejects passive glass (`not _glass_emissive_active`)
   and `*glass`/`*covers` parts, and `emitter()` already rejects `glass*`/`lens*`/
   `damage*` prefixes and gates `offset == 70` on `TURN.search(name)` on sided
   assemblies. Returning `offset == 70` for active non-cover `ILLUMINATING_GLASS`
   recovers front L+R on `AST_One77_10` (`headlightl|r` `turn`), rear L+R on
   `AUD_RS7_13` (`taillightl|r` `turn`), and inner emitters on `BUG_Chiron_17`,
   `FER_LaFerrari_13`, `KOE_Agera_11`, `KOE_AgeraRS_17`, `koe_one_15`,
   `MER_C63AMG_12`, and `ope_manta400_84`.
3. **`BumperR`, `EXTERIOR_SIDE`, and compound explicit `TURN` tokens**:
   adding `"bumperr"` to `EXTERIOR_TURN_KINDS` (0 live `20`/`21`/`67`/`68`
   `BumperR` draws across 759 cars; `HON_CivicTypeR_07` `BumperR` alt-20/21
   draws are black/disabled and fail closed) and extending `EXTERIOR_SIDE` with
   `bumperr` and `sidemarker(?:custom|bulbs?)?` recovers rear L+R on
   `NIS_FairladyZ_03` (`BumperR/bumperrsidemarkerl|r`) and side-marker bulbs on
   `AH_3000_65` (`Fenders/fenderssidemarkerbulbsl|r`). Refining `TURN` for the
   `+` separator, `turnlight[lr]`, `[lr]turn`, `headturn[lr]?`, `turn\d+`,
   `glasssignal[lr]?`, `bulbturn`, `glsturnsignal(?:bulb)?`, and standalone
   `indi` recovers front L+R on `POR_911TurboS_14`, `MAZ_MX5_05`,
   `FER_512TR_91`, `MER_SL65AMG_09`, `MER_SL65AMG_HE_09`, rear L+R on
   `TOY_HiluxArctic_14` (unlocking indicators on that car), and additional bulbs
   on `FIA_595SS_68`, `HEN_VenomGT_12`, `HON_CRXsi_91`, `MAZ_RX8R3_11`,
   `NIS_SilviaSpecR_00`, and `por_959_87`, while continuing to reject `_off`,
   `return`, `turnandbrake`, `gls_window`/`gls_windsheild`, `lights_flashinglights`,
   and unlabelled materials.

### 759-car census and `Offset_Null (70)` ceiling

Replaying all 759 stock player scenes with `Sheets.plan` against `c2f06afe` /
`4c9cdf73` changes `382` exterior draws across `40` cars (`351` indicator draws
with `0` false positives and `0` X-sign violations; `31` bonus passive-cover
upgrades from opaque `dsf_trim_art` to `detail_glass_fh4` on `BUG_Chiron_17`
and `ope_manta400_84` freed in the 3-cell passive lens strip once their
emitting turn covers moved to `plan_lamps`). All `40 / 40` changed cars build
cleanly via `fh4 fleet --host-free` with `0` lint problems after `#1270`.

| Metric (759 stock player cars) | Before (`4c9cdf73`) | After | Delta |
| --- | ---: | ---: | ---: |
| Any indicator (plain or combined) | 379 | 380 | +1 (`TOY_HiluxArctic_14`) |
| Both sides (L and R) | 373 | 378 | +5 |
| One-sided indicator cars | 6 | 2 | -4 (leaves artist-one-sided `CHE_CamaroIROCZ_90`, `TOY_GT86_13`) |
| Front indicator (`PrimaryLights`/`BumperF`/`Hood`) | 240 | 246 | +6 |
| Rear indicator (`SecondaryLights`/`BumperR`) | 284 | 292 | +8 |
| Both front and rear indicators | 169 | 179 | +10 |
| All four (`head`, `tail`, `reverse`, `indicator`) | 342 | 343 | +1 |
| Emitting indicator lenses (`detail_glass_fh4_indicator_*`) | 1 | 20 | +19 |

The remaining `379 / 759` indicator-less cars (including `MAZ_RX7_90` and
`SUB_Impreza22b_98`) hit the confirmed-static **FH4 `Offset_Null (70)` source-data
ceiling**: none carries an active turn controller (`20`/`21`/`22`/`67`/`68`; only
`MIN_CooperS_65` and `BEN_ContinentalSS_17` have `20`/`21`, both with
`EMISSIVE_ENABLED=False`) or an explicit active **`offset == 70`** turn label.
Four of those cars carry turn-named draws bound to other live non-70 controllers
(`42` draws total: `CHE_CamaroZ28_15` offsets `13`/`15`, `CHE_ColoradoZR2_17`
offset `13`, `DOD_ChargerDaytona_69` offset `69`, and `TOY_LandCruiserArctic_16`
offset `48`), whose live controller roles current routing preserves. Because FH4
never actuates player turn signals and binds unlabelled blinkers to
`Offset_Null (70)` (`0.0`), inferring turn signals from amber RGB alone would
conflate blinkers with steady amber side markers/reflectors.

### Paired 6-car fleet verification (`4c9cdf73` vs after)

Host-free `fh4 fleet` builds (`0 problem(s)` lint on all 12 paired packages +
`TVR_Sagaris_HE_05`) rendered with physical `car_render.DARK` (`560 x 260`,
`layers=12`, masks `8` L / `16` R / `24` hazards vs `0` off):

| Car | View | `vehc_digest` / `car.sp` | Lamps | Ind (L/R) | DARK L px | DARK R px | DARK Hazards px |
| --- | --- | --- | ---: | :---: | ---: | ---: | ---: |
| `MER_AMGGTR_17` | rear | changed | 11 -> 12 | 0/1 -> 1/1 | 0 -> 156 | 0 -> 155 | 0 -> 311 |
| `TVR_Sagaris_05` | front | changed | 9 -> 10 | 1/0 -> 1/1 | 20 -> 30 | 0 -> 26 | 20 -> 56 |
| `VW_Type2_63` | rear | changed | 6 -> 8 | 1/1 -> 2/2 | 0 -> 25 | 0 -> 26 | 0 -> 51 |
| `AST_One77_10` | front | changed | 14 -> 16 | 1/1 -> 2/2 | 0 -> 33 | 0 -> 33 | 0 -> 66 |
| `POR_911TurboS_14` | front | changed | 11 -> 13 | 1/1 -> 2/2 | 0 -> 74 | 0 -> 74 | 0 -> 148 |
| `MAZ_MX5_16` (control) | rear | identical | 13 -> 13 | 1/1 -> 1/1 | 69 -> 69 | 69 -> 69 | 138 -> 138 (`maxdiff=0`) |

## Passive headlight housings (#1269, confirmed static)

An unlabelled `lighting_*` draw in a `PrimaryLights/headlight*` assembly
used to acquire `oldhead` when the controller lookup returned no role.
That includes a known zero. The enum at VA `0x145501640` names index 70
`Offset_Null` ([controller notes](fh4-emitters.md)). Check the integer
bound by the shader before using that assembly fallback. Named lamps,
sided turns, live controllers and the rear assembly rules keep their
precedence. A missing index or an unknown shader proves nothing.

### Which index the PC shader reads

Read the CBMP records of each `<name>/<name>.shaderbin` in
`media/_library/Shaders.zip` and disassemble the corresponding
`<name>CarLightScenario.pc.pso`. The table gives file offsets of the
hash, the selected component and the changed stock draws.

| Shader | CBMP | Hash | CB0[0] | Draws |
| --- | --- | ---: | --- | ---: |
| `lighting_ch1normlitertint` | 0x854 | 1227912096 | [7].x | 431 |
| `lighting_ch1simple` | 0x780 | 423718142 | [7].x | 396 |
| `lighting_ch1normlite_ch1mask` | 0x886 | 423718142 | [8].x | 281 |
| `lighting_ch2normlite_ch1mask` | 0x886 | 423718142 | [8].x | 46 |
| `lighting_nomaps` | 0x6f6 | 423718142 | [5].x | 30 |
| `lighting_ch1normlite_ch1mask_ch1opacity` | 0x9ac | 423718142 | [8].x | 12 |

For example, the enabled `lighting_ch1normlitertint` path reads
`EMISSIVE_OFFSET` at byte 112. Its disabled path writes zero.

```text
ushr r1.w, CB0[0][7].x, l(2)
and r2.w, l(3), CB0[0][7].x
dp4 r1.w, CB3[4][r1.w + 0].xyzw, icb[r2.w + 0].xyzw
mul r4.xyz, r1.wwww, r5.xyzx
```

The other five programs use `LIGHT_OFFSET` for the same packed lookup.
With 70 the multiplier is zero regardless of the mask, tint or gains.
The surface still reflects through its existing `LIGHTS_FH4` cell.

### Why radiosity stays active

All three `_wrad` variants index with `LIGHT_OFFSET` at [14].x but
also read the headlight controller directly at `CB3[4][3].y` (index 13).
For example, in `lighting_ch1normlite_ch1mask_wrad`, lines 193–202,
the front branch includes these operations after the indexed lookup.

```text
mul r3.w, CB0[0][13].x, CB3[4][3].y
mul r6.xyz, r3.wwww, r6.xyzx
...
mul r2.w, l(0.062500), CB0[0][13].z
mul r6.xyz, r2.wwww, r7.xyzx
mad r3.xyz, r3.xyzx, r1.wwww, r6.xyzx
```

The final add survives a zero indexed term. The same path appears at
lines 184–193 of `lighting_ch1simple_wrad` and 194–203 of
`lighting_ch2normlite_ch1mask_wrad`. Both scales (CBMP hashes
3362421727 and 2826207697) are 1.0 on all 88 null-index fallback draws
on 10 cars (48 CH1 mask, 40 simple). On `JAG_FPace_17` this preserves
the two `metal_satin_A` buckets at LODs 2–4.

### Stock replay

At `263cec72`, replay `selected_meshes` and `Sheets.plan` on the stock
primary and secondary light models of all 759 player scenes. Compare
`backing_technique(role(...), params)` per draw and collect the exterior
LODs of each `HEAD` technique, including emitting lenses. Of 161,872
draws, only 1,196 on 123 cars changed, all generic `oldhead` to
`fh4_reflector`. Every one had a planned cell with `backing_pbr`
(1,164 metallic, 32 dielectric) for `FORZA_FH4LampBacking`. The amber
scalar colour [1].rgb (hash 3272132913, approximately 0.624, 0.178, 0)
occurs on 186 of the rtint draws on 21 cars including `MAZ_MX5_16`.
Colour plays no part in selection.

The exact sets of 758 cars and 3,775 car/LOD pairs with headlights
were unchanged. `VW_94_IDR_18` had none in either replay. The separate
`taillightchmsl` fallback selected 66 null-index draws on 15 cars
in both runs (tracked in #1281).

### Packed verification

Build the 123 changed cars against the same stock database with
`fh4.run` in host-free mode, linting the chunks in memory. All 246
lints passed. Reading the MODL flags back with `modl_part_lods` found
the same peak transparent count per car, at most 10 of 15 on the two
Sagaris variants. Every car kept its headlight sides. No other lamp
function changed side, switch or triangle count.

On nine cars the smaller headlight area changes the existing
`LampPlan.set_daytime` decision. Their own front running lamps now
reach `DAYTIME_SHARE` of the headlight area, so the heads use type
0x01 instead of 0x1D. These are `AUD_TTS_15`, `BEN_ContinentalGTS_13`,
`BEN_ContinentalGTS_HE_13`, `BEN_ContinentalSS_17`, `FER_F12_13`,
`MCL_650S_15`, `MER_E63SAMG_18`, `NIS_GTR_12` and `SUB_BRZ_13`.

For the paired `fh4 fleet --host-free` packages, `render_compare diff`
with FH4 source scenes found only GT-R front lamps changed under
DaytimeRunning (mask 4). The F-Pace and 1997 RX-7 vehicle chunks are
byte-identical. Separately compare the three changed cars with mask 1
(Headlights) against off. Count differing RGB pixels in a 960 × 480
physical exterior crop (`car_render.DARK`, 12 layers). Each camera
looks at the target from the offset in DSF metres. All three off crops
match exactly. The outer MX-5 bucket, upper GT-R reflector and M5
strip lose their white glow while the main lamps remain lit.

| Car | Target | Eye offset | Horizontal FOV | Before | After |
| --- | --- | --- | ---: | ---: | ---: |
| MAZ_MX5_16 | .612, −.088, 1.675 | .52, .22, .97 | 34° | 12,778 | 7,962 |
| NIS_GTR_12 | .697, −.034, 1.978 | .56, .32, .94 | 31° | 16,252 | 12,133 |
| BMW_M5_18 | .687, −.052, 2.096 | .48, .14, 1.02 | 37° | 14,971 | 10,313 |

## Passive inner lenses and side markers (#1243 Part 2, confirmed-static)

The two Fiestas put both `gls_colored_pattern` and `gls_colored` on
`taillightL` and `taillightR`. The outer glass already transmitted light.
These inner draws still used opaque trim and hid the brake emitters.
The Lancer's `glassLHL` and `glassRHL` use a third shader for the
`gls_ridgesCH2_001` and `gls_ridgesCH2_002` slots.

### Which tint reaches the transmission output

Read the Steam shaderbin CBMP records as in Source tint above. The
following offsets are relative to the shaderbin file for CBMP and to the
start of the SM5.1 SHEX payload for the final `mad o1.xyz` in each
`CarLightScenario.pc.pso`.

| Shader | CBMP tint record | Hash | CB0[0] | SHEX |
| --- | --- | ---: | --- | --- |
| glm_ch1bumpglass | 0x65e | 421910975 | [0].rgb | 0x16064 |
| gls_ch2glossopacityemissive | 0x766 | 421910975 | [0].rgb | 0x12b38 |
| glm_ch2bumpch1mask | 0x6a4 | 1661209993 | [1].rgb | 0x164cc |

All three multiply the destination by a factor containing the linear
tint. None reads an indexed emission controller, including the program
named `gls_ch2glossopacityemissive`. By contrast, `gls_ch1_alphatest`
writes only `o0`. Its 14 opaque light-group draws stay on trim.

In `glm_ch2bumpch1mask`, CBMP at 0x804, 0x81a and 0x830 binds
3655031411, 3570293091 and 3745540453 to [7].xyz. At SHEX 0x6e8
the nonzero tests feed r0.xyz. The selector at 0x740 and tint mask
at 0x7dc give the following branches.

```text
if_nz r0.x
  mov r1.xyz, CB0[0][0].xyzx
else
  mov r1.xyz, CB0[0][1].xyzx
endif
mul r2.xy, v0.xyxx, CB0[0][2].xyxx
sample r0.w, r2.xyxx, T8[18].yzwx, S1[1]
if_nz r0.y
  mul r2.xyz, r1.xyzx, CB0[0][3].xxxx
  mad r3.xyz, -r1.xyzx, CB0[0][3].xxxx, r1.xyzx
  mad r1.xyz, r0.wwww, r3.xyzx, r2.xyzx
endif
```

Require both [7].x and [7].y explicitly false and a bound second
float4. The independent [7].z switch affects the opacity pattern and
normal. It is on for 428 of 1,184 changed draws, including the Lancer's
white ridges. The Fiesta inner slots both bind linear
(1, 0.0129830325, 0.0030352699), which predicts a shared (255, 30, 10)
swatch after one sRGB encode. The lens tests check both predictions.

### Draw selection and stock replay

Compare `_mesh_role` against `757e5d32` after `selected_meshes` and
`Sheets.plan` on each stock player scene. Require exterior LODs,
pass 0x3c and an existing `dsf_trim_art` fallback. Keep every prior
emitter, named material, cover and pane binding. Reject `damage*`,
including the mixed `damage_taillightR_a_LODS0|taillightR_a_LODS0` on
`VUH_05_17`, and unexpected controller offsets. Outside PrimaryLights
and SecondaryLights require a side marker or sided lamp part on the
bumper, fenders, platform, doors, hood, roof or trunk. Every additional
stock match names the marker in the mesh part, including `sidemaker`.
Material names alone give no assembly evidence.

All 759 scenes loaded. Of 607,249 selected non-wheel draws including
161,870 exterior light-group draws, only these 6,356 on 487 cars
changed, all from trim to `detail_glass_fh4`. The 176 also selected
for the driver view use the existing cockpit glass binding. No
cockpit-only draw changed.

| Shader | Light groups | Side markers | Total | Cars |
| --- | ---: | ---: | ---: | ---: |
| glm_ch1bumpglass | 2,602 | 526 | 3,128 | 256 |
| gls_ch2glossopacityemissive | 1,736 | 308 | 2,044 | 323 |
| glm_ch2bumpch1mask | 724 | 460 | 1,184 | 126 |

For each of the 487 changed cars, run the host-free conversion through
both calls to `rebuild_modl`. Read back each part and LOD with
`modl_part_lods` and count flag 7 after merging the multiply passes.
The full entries peak at 8. The exterior entries peak at 10 of 15 on
`TVR_Sagaris_05` and `TVR_Sagaris_HE_05` (part 0, mask 2).

The existing solid cells and shared identity `FORZA_LensMultiply`
restore transmission with the source tint. This adds no shader,
controller, MACO type or atlas strip. DSF still supplies reflection and
damage. Per-texel opacity patterns, perturbed normals and directional
emission remain separate optical work under #1243.

### Packed verification

Compare physical DARK RGB with the indicated mask against off at
exterior LOD 1, 12 layers, shadows off. Aim at each packed lamp
position. For the Fiestas use a 768 × 288 frame, 32° horizontal FOV
and eye offset (0.4, 0.12, −1) on the left, (−0.4, 0.12, −1) on the
right. For the Lancer use 520 × 156, 38° and (0, 0.08749, 1).

| Car | Mask | Before L / R | After L / R |
| --- | --- | ---: | ---: |
| FOR_14_FiestaGRC_17 | Brake 2 | 0 / 0 | 17,042 / 17,035 |
| FOR_FiestaSTRX43_15 | Brake 2 | 0 / 0 | 17,138 / 17,146 |
| MIT_LancerEvoVIGSR_99 | Headlights 1 and DRL 4 separately | 0 / 0 | 6,834 / 6,834 |

The Lancer's LOD 3 already passed 9,365 pixels on each side and
still does. All ten host-free pairs retain identical lamp tables.
All 20 archive lints pass. With FH4 source scenes, `render_compare diff`
reports only front and rear lamp regions on these three, rear lamps
on both Sagaris variants, and front lamps on the 1997 RX-7 and 2016
MX-5. The RX-7's amber fender and bumper markers look darker with
transmission. The MX-5 changes at its two front fog lamps.
Every package member matches byte for byte on `ALF_GTA_65`,
`BMW_M4_14` and `VW_94_IDR_18`.

## Passive centre stop housings (#1281, confirmed static)

The `SecondaryLights/taillightchmsl` assembly can include a brake
surface, its housing and plate lighting. The same PC shaders and CBMP
indices as in #1269 above govern the housing. For example the Titan
binds `metal_ch2_custom` to 0 (BrakeLightAmount) and `unlit` to 70
(Offset_Null). A generic stop assignment to both makes the housing
glow. Apply `passive_lighting` to the assembly fallback only. Explicit
labels, the #957 plate binding, reverse and rear fog retain precedence.
Unknown bindings and independent radiosity still get the old fallback.

### Stock replay and packed coverage

Replay the 161,872 selected PrimaryLights and SecondaryLights draws on
759 stock player scenes at `48512ae4`. Compare `backing_technique` after
`role` and check the planned cell and PBR rectangle for each changed
material. Only 66 draws on 15 cars change, all from `tail_light` to
`fh4_reflector`. All bind integer `LIGHT_OFFSET` 70, none uses `_wrad`.
There are 32 CH1 simple, 23 CH1 mask, 10 CH2 mask and one CH1 mask
with opacity. All retain `LIGHTS_FH4` cells for `FORZA_FH4LampBacking`
(58 metallic and 8 dielectric draws). All 19 plate draws on four cars
keep the same binding.

Count each car and exterior LOD once for each kind of stop evidence,
including emitting covers. Use tail, brake and combined brake/indicator
techniques for overall coverage. Count explicit stop/tail returns of
`emitter` and `labelled_lamp` separately. These are source assignments,
before DSF splits the geometry into lamp groups.

| Evidence | Before | After |
| --- | ---: | ---: |
| Any stop or tail | 3,772 | 3,772 |
| Controller | 3,739 | 3,739 |
| Named | 2,026 | 2,026 |
| Centre controller | 1,606 | 1,606 |
| Centre named | 245 | 245 |
| Centre including assembly fallback | 1,630 | 1,611 |

Only four cars lose the centre assignment. `FOR_14_FiestaGRC_17`,
`FOR_FiestaSTRX43_15` and `POR_Hoonigan_91` lose it at LODs 1–5,
`VUH_05_17` at 1–4 (absent at 5). Each had only a null-index
housing acting as the stop there. Both sides retain controller 69.
The other eleven keep centre coverage at every previously covered LOD.

Build all 15 plus `BMW_M5_18` and `CAD_ATSV_16` with `fh4 fleet --host-free`
(the six-wheel VelociRaptor uses donor 152). All 34 archive lints pass.
Read back MODL flag 7 counts per part and mask. All match, peaking at
9 of 15 on the Land Cruiser. The two controls have byte-identical chunks
and package members. Read the lamp bytes and UPVH types in the exterior
and full masks 4, 8 and 16. All retain brake-responsive triangles on
both sides. The four centre losses above also lose type 2 where present
and retain type 24. The five standard exterior `render_compare diff`
views flag only the VelociRaptor rear lamps (2.7% in rear three-quarter
DaytimeRunning). Some housing triangles had shared type 24.

### Brake visibility

Render each packed exterior at 768 × 288 with 12 layers, `car_render.DARK`,
horizontal FOV 32°, masks 0 and 2. Aim at the original centre brake
position from (0, 0.135, −1.1) metres relative to it. Count RGB pixels
that respond to braking. The Titan falls from 6,100 to 2,771, the
DeBerti Chevrolet from 17,747 to 10,755 and the 488 Pista from 6,555
to 4,758. The VelociRaptor has zero responsive pixels in that crop
afterwards, but from (0, 0.6, −1.1) the count goes from 19,342 to
2,302. The Porsche centre crop shows no response in either build.

At `48512ae4` the rally Fiestas' inner covers hid the side lamps at
LODs 1, 3 and 4. Isolating the left brake geometry at LOD1 gave 17,351
and 17,478 responsive pixels respectively. Matching the opaque triangles
in front of it identified the two inner slots fixed by #1294 above.
See `out/1281/{coverage.jsonl,views,wide,side,origin.log}`.

Repeat the stock replay with `_mesh_role` against `01edea6e` (#1294).
The same 66 draws change. Build both rally Fiestas again with and
without the centre fallback guard. All four archive lints pass.
With the side cameras above and the centre camera used here, the
LOD1 brake response in pixels is as follows.

| Car | Left, both builds | Right, both builds | Centre before | Centre after |
| --- | ---: | ---: | ---: | ---: |
| FOR_14_FiestaGRC_17 | 17,042 | 17,035 | 3,052 | 0 |
| FOR_FiestaSTRX43_15 | 17,138 | 17,146 | 3,113 | 0 |

Both side crops match pixel for pixel between builds with brakes off
and on at every packed LOD (1, 3, 4, 5). The centre housing has zero
brake response at all four. See `out/1289/{pixels.log,coverage.jsonl}`.

## CH3 buckets and textured reflector fallback (#1244, confirmed-static)

Disassemble the Steam `_library/Shaders.zip` versions of
`<shader>CarLightScenario.pc.pso` with D3DDisassemble. Match CB0[0]
to the shaderbin CBMP records as in Source tint above. These are
inputs to the existing [v5 lamp programs](fh4-emitters.md#native-fh4-lamp-programs-v5-1243-1244).

### Unlit material

In `ch3_nonmetallightbuckets` lines 113–121, `ine` and `ieq` form
the branch predicates from [11]. IsMetal is [11].x (hash 2560295535,
byte 176). The two outputs are diffuse and normal-incidence reflectance.

```text
if_nz r3.x
  mov r4.xyz, l(0,0,0,0)
  mov r5.xyz, CB0[0][1].xyzx
else
  mov r4.xyz, CB0[0][0].xyzx
  mov r5.xyz, l(0.040000,0.040000,0.040000,0)
endif
```

Use [1].rgb (2475239088) for metal and [0].rgb (1472405926)
for dielectric. Gloss is [8].y (1391041955, byte 132), used in the
environment calculation at lines 1227–1229. For `AUD_RS2_95`
`taillightc`, predict sRGB (196,197,196) from (.549585,.556114,.554256)
instead of (15,15,15) from .004777 diffuse. Both `chrome_polished`
and `lbk_smoothchrome_custom_break` give that result, gloss .948.

Emission has its own branch at lines 148–179. [11].w selects the
T6[17] sample with [10].x controller and both gains, or the three
T7[18] channels with [10].yzw controllers. [11].z selects RGB versus
red times [2].rgb on the first path. All 150 stock draws select
the first path, including black plastic bezels. 66 use Offset_Null
(70), 84 use other indices. Neither IsMetal nor the index proves
the sampled mask emits. Preserve existing DSF assignments pending
mask decoding (see [emitter exclusions](fh4-emitters.md), #926).

In `lighting_flashinglights_001`, gloss is [4].x (2982486073,
byte 64). Lines 1151–1159 use it for the environment term with
[1].rgb (2475239088). No stock draws use this program.

### Constant colour when a texture cannot be baked

RTNT_TexSwitch (259058124) selects between a texture expression and
[0].rgb (237580586). The two LBK programs apply [1].rgb **after**
that selection. Multiply in linear space before encoding the sheet.

| Program and lines | Switch | Textured | Constant |
| --- | --- | --- | --- |
| lighting_ch1normlitertint 133–138 | [8].y | T7[19].rgb | [0].rgb |
| lbk_ch1normal_ch1illumination 160–169 | [10].y | (T8[20] + T9[21]) × [1] | [0] × [1] (2475239088) |
| lbk_ch1normal_ch3illumination 160–169 | [10].y | (T8[20] + T9[21]) × [1] | [0] × [1] (530277512) |

Use the shader's constant branch as the converter fallback for a
missing T7/T8 or an unrepresentable UV window. A fitted colour map
overwrites this RGB. A separate emission mask may still fit when
the colour map is absent. Its alpha survives. Emission colour
3272132913 has no role in the F0 expression. Keep this fallback
local to lamp cells so it cannot alter marker or cockpit trim.

### Stock replay and packed verification

On ocean, replay the 759 `fh4 stock --all --host-free` specifications
against 7a01325b. Count each selected mesh once across LODs, including
the driver view. Compare lamp collection, backing parameters, map
resolution and UV window placement before rasterizing the cells.

| CH3 result | Draws | Cars |
| --- | ---: | ---: |
| All buckets | 150 | 16 |
| Metal swatches changed from (15,15,15) to encoded F0 | 115 | 12 |
| Dielectric swatches unchanged | 35 | 5 |
| New `fh4_reflector` draws, previously trim or chrome | 147 | 14 |

112 metal and 35 dielectric draws now use `FORZA_FH4LampBacking`
without a new emitter. Two `FER_365GTB4_68` door-jamb draws and one
`PAG_Huayra_12` centre-stack draw retain black glass and interior
respectively. Only their swatches change. The sheet gains 39 cells
over 14,310. No existing window loses its fit. The grid reduces
38 mapped windows on AUD_RS2_95 (2), BMW_Z8Bond_99 (4), INF_Q50ER_14
(11), POR_Cayenne_12 (14) and for_focusrs_03 (7). No change to
lamp allocation on the other 743 cars outside the bucket family.

Of 2,289 textured RTNT draws on 202 cars, 2,250 have lamp cells.
All load and fit, including the 394 on 40 cars whose emission swatch
was black. The other 39 are 38 unresolved marker draws and one
interior draw. Zero stock cells need the fallback. Checking the
constant expression on all 2,250 yields nonblack RGB on all 394.
Offline fixtures exercise missing maps, UV overflow, a surviving
emission mask and successful textured baking.

The five paired host-free packages pass validation and archive lint.
`render_compare diff` finds only rear lamps on AUD_RS2_95 and front
lamps on BMW_E46M3_05. CAD_ATSV_16, FOR_MustangGT_18 and
BMW_2002Turbo_73 have identical drawn digests. In unlit daytime
physical renders of the packed exterior at 1080 × 540, compare
displayed RGB before resizing. Coordinates are DSF metres.

| Car | Target | Eye offset | Horizontal FOV | Changed pixels |
| --- | --- | --- | ---: | ---: |
| AUD_RS2_95 | .54, .04, -2.03 | .38, .10, -.91 | 34° | 145,357 |
| BMW_E46M3_05 | .54, -.089, 1.99 | .32, .075, .95 | 33° | 126,877 |

Still open under #1244 are the lit emission gain pending runtime
capture of CB2[3][1141].z, RGB emission maps and the LBK view-projected
T9[21] reflectance and T6[18] illumination terms.

## Passive emissive-capable and radiosity inner lenses (#1243 Part 3, confirmed-static)

After `#1294` restored `glm_ch1bumpglass`, `gls_ch2glossopacityemissive` and
`glm_ch2bumpch1mask`, the remaining constant-transmission opaque `dsf_trim_art`
covers across the 759 stock FH4 player scenes fall into two decodable families:

1. **Zero-emission constant-transmission glass** (`gls_ch1glossopacityemissive`
   and the three `ILLUMINATING_GLASS` programs): inner `PrimaryLights`/
   `SecondaryLights` draws and exterior side-marker/lamp assemblies were
   previously excluded because `PASSIVE_GLASS` rejected controller-carrying
   programs and `zero_emission_cover` required a `glass*`/`lens*` part inside
   the two light groups. In `gls_ch1glossopacityemissiveCarLightScenario.pc.pso`
   (CBMP `@0x766`, lines 117–127 and 2723–2727), when `LENS_MASK_ENABLED`
   (`3570293091`, `[11].x`) is `False`, `o1.xyz` multiplies destination by
   `(1 - opacity) * CB0[0][0].xyz * (1 - F)` (`GLASS_TINT = 421910975`), and
   its emission branch (lines 1184–1204) is identically zero under
   `fh4_lamps.glass_emission_zero(fields)` (`Offset_Null = 70` without a
   same-GUID `20`/`21` turn override, `EMISSIVE_ENABLED = False`, any
   `GLASS_EMISSION_GAINS <= 0`, or scalar `GLASS_EMISSION_COLOUR == (0, 0, 0)`,
   never `Offset_MarkerLight = 72`). Require `LENS_MASK_ENABLED is False` on
   `gls_ch1glossopacityemissive` (so `masked_lens` stays `False` and never
   allocates unplanned lens strip cells; 0 `LENS_MASK_ENABLED=True`
   `dsf_trim_art` draws exist across 759 cars) and `constant_transmission`
   (`LENS_MASK_ENABLED is False` or BC4_UNORM `LENS_MIN == 1.0`) on
   `ILLUMINATING_GLASS`.
2. **Radiosity bump-glass** (`rad_gls_ch2bumpglass`, `rad_glm_ch1bumpglass`,
   `rad_glm_ch2bump_ch1mask`): the first two already bind `GLASS_TINT`
   (`421910975`, CBMP `@0x6be`, `o1.xyz` at lines 2665–2668 / 3122–3125) and
   have no indexed emission controller. Disassembling
   `rad_glm_ch2bump_ch1maskCarLightScenario.pc.pso` (CBMP `@0x706`) confirms
   `CB0[0][16].x` (`3655031411`, `RIDGED_TINT_SELECTOR`, `@0x9b0`) selects
   `CB0[0][0].xyz` (`31643094`) vs `CB0[0][1].xyz` (`1661209993`, `RIDGED_TINT`,
   `@0x71c`) at lines 121–127 and writes `(1 - opacity) * r1.xyz * (1 - F)` to
   `o1.xyz` at lines 3159–3163, with no `LENS_MASK_ENABLED` parameter and no
   indexed emission controller. All 36 stock `dsf_trim_art` draws bind
   `3655031411 = False` and `1661209993`.
3. **Scalar opacity floor guard**: every program above multiplies clean
   transmission by `(1 - opacity)`, fed by `1769197932` (`CB0[0][3].z` /
   `CB0[0][11].y`) on `glm_ch2bumpch1mask` / `rad_glm_ch2bump_ch1mask` and
   `3255745165` on the remaining shaders. Reject `opacity >= 1.0` (or NaN) so
   zero-transmission bindings stay on opaque `dsf_trim_art`. All 3,717 stock
   draws bind float opacity in `[0.0, 0.9]`.

### Stock replay and paired verification

Replaying all 759 stock player scenes against `0ee5a18b` (`0` errors, `607,249`
selected non-wheel draws including `161,870` exterior light-group draws) moves
**3,717 draws across 433 cars**, all `dsf_trim_art -> detail_glass_fh4` in pass
`0x3c` (`0` cockpit-only changes, `175` shared driver-view draws using the
existing cockpit `glass` binding, `0` `opacity >= 1.0`, `0` pure-black tints,
`0` swatch/UV errors, `0` emitter changes).

| Shader | Light groups | Side markers | Total | Cars |
| --- | ---: | ---: | ---: | ---: |
| `gls_ch1glossopacityemissive` | 2,364 | 587 | 2,951 | 388 |
| `glm_ch1_illuminatingglass` | 213 | 161 | 374 | 48 |
| `glm_ch1_illuminatingglass_ch1mask` | 20 | 172 | 192 | 27 |
| `rad_gls_ch2bumpglass` | 87 | 0 | 87 | 13 |
| `glm_ch2_illuminatingglass_ch1mask` | 19 | 20 | 39 | 6 |
| `rad_glm_ch1bumpglass` | 38 | 0 | 38 | 7 |
| `rad_glm_ch2bump_ch1mask` | 36 | 0 | 36 | 5 |
| **Total** | **2,777** | **940** | **3,717** | **433** |

Nine paired host-free `fh4 fleet` builds (7 changed cars covering all 7 shaders
plus 2 unchanged controls) pass `dsfcar.validate` (`0` errors on all 18
packages), preserve identical lamp tables and peak `MODL` transparent submodel
counts (`TVR_Sagaris_05` peaks stay unchanged at `10/15` exterior and `8/15`
full, while its full-model parts 15 and 16 mask 4 change `0 -> 2`), and produce
byte-identical `car.sp` SHA-256 on both unchanged controls (`FOR_MustangGT_18`,
`MAZ_RX7_97`). Physical `car_render.DARK` (`560 × 260`, 12 layers, lit mask vs
off) verifies clean transmission recovery:

| Car | View / Switch | DARK responsive px (Before -> After) | Shaders covered |
| --- | --- | ---: | --- |
| `CHE_ColoradoZR2_17` | Rear / Brake (`2`) | 298 -> 1,915 | `rad_gls_ch2bumpglass`, `rad_glm_ch1bumpglass` |
| `POR_356CEmory_64` | Front / Headlights (`1`) | 5,580 -> 5,808 | `rad_glm_ch2bump_ch1mask` |
| `MIT_EclipseGSX_95` | Front / Headlights (`1`) | 3,522 -> 3,751 | `glm_ch2_illuminatingglass_ch1mask`, `gls_ch1glossopacityemissive` |
| `AUD_R8Plus_13` | Rear / Brake (`2`) | 2,571 -> 2,575 (`1,084` lit / `1,553` day diff px) | `rad_glm_ch2bump_ch1mask` |
| `VW_SciroccoR_11` | Rear / Brake (`2`) | 1,213 -> 1,213 (`807` lit / `815` day diff px) | `glm_ch1_illuminatingglass`, `gls_ch1glossopacityemissive` |

Still open under `#1243`: `Offset_MarkerLight` (`eo == 72`, pending RenderDoc
capture), Bucket 4 PR 2 (`gls_ch1normmaskglossch2norm`,
`lighting_gls_2ch2maps_ch1lerp`, `lighting_gls_*`, `gls_litch2bump_ch1masktint`),
Bucket 4 PR 3 (`gls_ch1norm_alphaknockout(_updated)`), and per-texel opacity
patterns / perturbed normals.

## Masked passive `ILLUMINATING_GLASS`, `blackGlass`, and bumper covers (#1243 Bucket 4 PR 1, confirmed-static)

From `media/_library/Shaders.zip` (`CarLightScenario.pc.pso` DXBC for
`glm_ch1_illuminatingglass`, `glm_ch1_illuminatingglass_ch1mask`, and
`glm_ch2_illuminatingglass_ch1mask`):

- When `LENS_MASK_ENABLED` (`3570293091`) is `True`, the shader samples
  `T9[19].r` (`T8[18].r` on `glm_ch1_illuminatingglass`, TXMP `3243737750`) at
  `v0.xy * CB0[0][3].xy` (`TEXCOORD0 * 4083908582`, `S1[1]` `LinearWrap`;
  `glm_ch2_illuminatingglass_ch1mask` L120–123 also samples `T9[19]` on
  `v0.xy` = `TEXCOORD0`), computing effective linear tint
  `max(T_mask.r, LENS_MIN) * GLASS_TINT` (`4148941383`, `421910975`).
- `T7[16].r` (`1770825295`) blends `opacity = lerp(3255745165, 691601806, T7[16].r)`.
  Across all 2,599 `ILLUMINATING_GLASS` stock draws, `opacity <= 0.90` everywhere
  (`(1 - opacity) >= 0.10`), and `_valid_lens_opacity` continues to guard
  `GLASS_OPACITY < 1.0`.
- Unorm DXGI formats (`28`, `29`, `71`–`78`, `80`, `98`, `99`) are bounded in
  `[0, 1]`, with hardware sRGB-to-linear decode on `29`, `72`, `75`, `78`, `99`
  and linear UNORM decode on `28`, `71`, `74`, `77`, `80`, `98` (float formats
  such as `95` `BC6H_UF16` and signed `81` `BC4_SNORM` fail closed).

Four zero-new-shader buckets route cleanly to existing `detail_glass_fh4`
(`FORZA_LensMultiply` + `FORZA_LensReflect`, sharing the single `#1270`
`FORZA_LensMultiply` MACO with `0` extra `mul` slots) while leaving all legacy
`LENS_STRIP_X` allocations untouched:

1. **`B1a` — Constant-region masked zero-emission `ILLUMINATING_GLASS`**:
   - Non-BC4 UNORM (`DXGI 28`/`29`/`71`–`78`/`98`/`99`) with `LENS_MIN == 1.0`
     (`AST_DB4GT_60`): `max(T_mask.r, 1.0) == 1.0` identically via generalized
     `constant_transmission`.
   - `LENS_TILING == (0.0, 0.0)` (`343_Warthog_15`, `MIT_Starion_88`,
     `JAG_FTypeProject7_16`): samples wrapped `(0, 0)` once via `_sample_wrap`.
   - Uniform triangle bilinear tap support (`max sRGB spread <= 1` over the
     exact `L_inf <= 1` wrapped triangle footprint via `_mark_triangle`):
     routes directly to a solid `detail_glass_fh4` swatch (`passive_lens_solids`
     keyed by `(id(model), id(mesh))`) with zero atlas cells.
2. **`B1b+c` — Varying masked zero-emission `ILLUMINATING_GLASS`**:
   - Routes varying draws (including `POR_CarreraGT_03`, dark-frit lenses on
     `ACU_IntegraR_01`/`HOL_HSVGTSR_96`/`por_944turbo_89`, `>256` masks on
     `MAS_LevanteS_17`, and high-repeat masks on `BMW_850CSi_96`/`BMW_M1_81`)
     through `Sheets.plan_lamps` dynamic `_surface_window` + periodic
     `LinearWrap` `_passive_lens_image` in the `2048 × 1024` `Lights` sheet
     (`passive_lens_cells` keyed by `(id(model), id(mesh))`, never registered
     as opaque `backings`).
   - UV-span clustering (`_cluster_passive_draws`) keeps wide-repeat outliers
     (such as `POR_CarreraGT_03` `gls_ridgesch1_003` at U scale `21.28`) in
     separate cells so inset `gls_red` draws retain native `256 × 256`
     resolution without shared-key vetoes.
3. **`B5` — `PrimaryLights`/`SecondaryLights` `blackGlass` passive covers**:
   - Evaluates `passive_lamp_lens` for `slot == "blackglass"` inside
     `PrimaryLights`/`SecondaryLights` (pass `0x3c`, proven passive shaders
     only; `REN_AlpineA110_17`, `JAG_IPACE_18`, `BUG_Divo_19`,
     `MAS_MC12Corsa_06`), leaving `car_limotintglass`, `gls_limotint`, and
     non-lamp `blackGlass` untouched.
4. **`B6` — Exterior `BumperF`/`BumperR` `glass*`/`lens*` covers**:
   - Admits `part.casefold().startswith(("glass", "lens"))` in `BumperF`/
     `BumperR` (`MCL_F1_93`, `NIS_510_70`, `AST_V12Vantages_14`,
     `koe_regera_16`) inside `passive_lamp_lens`.

### Stock replay and paired verification

Replaying all 759 stock player scenes against `f2ffe765` (`0` read/plan/finish
errors, `0` `Lights` atlas overlaps, `0` UV out-of-bounds, `0` legacy
`LENS_STRIP_X` diffs, peak `9/128` solid swatches on `HOL_HSVGTSR_96`, `0`
control changes on `eo == 72`, `damage*`, `Windows`, non-lamp `black_glass`,
or driver-only draws) changes **2,415 exterior draws across 144 cars**
(`623` LOD-1 draws):

| Bucket | Draws | Cars | LOD-1 draws |
| --- | ---: | ---: | ---: |
| `B1a` (`passive_lens_solids` + UNORM `lmin=1.0`, incl. 4 `B5+B1a`) | 541 | 56 | 147 |
| `B1b+c` (`plan_lamps` dynamic `Lights` cells) | 1,797 | 104 | 453 |
| `B5` (`PrimaryLights`/`SecondaryLights` `blackGlass`, excl. 4 `B5+B1a`) | 67 | 9 | 18 |
| `B6` (`BumperF`/`BumperR` `glass*`/`lens*`, unmasked) | 10 | 3 | 5 |
| **Total** | **2,415** | **144** | **623** |

Ten paired host-free `fh4 fleet` builds (8 affected cars + 2 unchanged
controls: `MAZ_RX7_97` with legacy `LENS_STRIP_X` and `AUD_R8Plus_13`) pass
`dsfcar.validate` (`0` errors) and `upvh._check_optics_modl` (`0` errors),
keep `FORZA_LensMultiply` MACO count at `[1, 1] -> [1, 1]` and peak `MODL T`
well below `16` (`T <= 7`; `POR_CarreraGT_03` `T = 5 -> 4`), and keep
byte-identical `VEHC` digests and `0` changed pixels on both controls.

## Two-tint pattern glass (`B2`) and lit glass (`B3`) (#1243 Bucket 4 PR 2, confirmed-static)

Disassembling `CarLightScenario.pc.pso` and `.vso` directly from
`media/_library/Shaders.zip` (`d3dcompiler_47`) for all six programs resolves
both transmission tint and spatial emission with zero new GPCH shaders and zero
fitted constants, reusing the shared `#1270` `FORZA_LensMultiply` pass and
existing `detail_glass_fh4` / `EMITTING_LENS` (`FORZA_EmissiveLensReflect` +
`FORZA_LensMultiply`) pipelines:

### Confirmed-static DXBC bindings (`CarLightScenario.pc.pso`)

| Bucket / Shader | CBMP / TXMP | Transmission tint | Opacity floor | Emission index & mask |
| --- | --- | --- | --- | --- |
| `B2` `gls_ch1normmaskglossch2norm` | `0x764` / `0xaac` | `lerp(1833211687, 4104581414, T18[28].r)` (`3686404753`, `TEXCOORD0`, `S1[1]`) gated by `1037986871` (`[13].x`, L124–133) | `3255745165` (`[8].x`), lerped with `691601806` (`[8].z`) when `3869656548` (`[13].w`) is `True` | Gated by `200487307` (`[15].z`), index `3970273188` (`[12].x`, L1287–1291), gains `1866843633 * 325377669`, colours `lerp(3519705867, 1210586378, T18[28].r)`, spatial `lerp(T24(rot(uv1)*sc24), T25(rot(uv1)*sc25), T18[28].r)` × opt `T16[26](uv2)` (`1494378059`, gated by `71343150`) |
| `B2` `lighting_gls_2ch2maps_ch1lerp` | `0x794` / `0xa40` | Unconditional `lerp(1833211687, 4104581414, T16[26].r)` (`3686404753`, L121–123) | Same (`3255745165` / `691601806` / `3869656548`) | Gated by `200487307` (`[14].y`), index `3970273188` (`[12].x`, L1202–1206), same gains & colours; `T25` gated by `2432376131` (else `0.0`) |
| `B3` `lighting_gls_ch2norm_ch1patternmask` | `0x824` / `0xa0c` | Constant linear `1661209993` (`[0].rgb`, L3070) | `1769197932` (`[4].y`, L546–577) | Unconditional `1227912096` (`[7].x`, L1144–1163), gains `1866843633 * 325377669`, `T11[21]` (`1156339763` at `uv0 * 763429556`), `4285001346` / `2614023278` |
| `B3` `lighting_gls_ch1diffuse_ch2norm` | `0x7c4` / `0x9d8` | Direct RGB `T8[18].rgb` (`2380495562`, unscaled `TEXCOORD0`, `S1[1]`, L120–121) | `1769197932` | Same unconditional `1227912096` emission (`T12[22]` `1156339763` at `763429556`) |
| `B3` `lighting_gls_ch1diffuse_ch1norm` | `0x7c4` / `0x9c0` | Direct RGB `T8[18].rgb` (`2380495562`, L120–121) | `1769197932` | Same unconditional `1227912096` emission (`T12[22]` `1156339763` at `763429556`) |
| `B3` `gls_litch2bump_ch1masktint` | `0x74c` / `0x98c` | `3234666774` (`[9].x`, L121–128) selects `T8[18].rgb` (`4008505140`) vs constant `1661209993` (`[0].rgb`) | `1769197932` | Same unconditional `1227912096` (`[8].x`) emission |

Key details derived directly from source data and DXBC:

- `fh4_lamps.bind` unpacks `PATTERN_EMISSIVE_OFFSET` (`3970273188`) for `type == 4`.
- On `HON_NSXR_92` (`gls_sealedbeam_014unlit`), `EMISSIVE_ENABLED=True` and
  `PATTERN_EMISSIVE_OFFSET=13`, but both `PATTERN_EMISSION_COLOURS` are
  `(0, 0, 0)` (proven passive by `pattern_emission_zero`) and `T18[28]` is
  `DXGI 81` (`BC4_SNORM`, `whitelightmap_mask`, `+1.0` everywhere); B2 pattern
  mask decoding accepts `BC4_SNORM` via `fh4_badge_bake.signed_red` while
  `ILLUMINATING_GLASS` and RGB diffuse decoding stay strictly on
  `UNORM_MASK_FORMATS`.
- `B2` active `EMITTING_LENS` cells project `T24`/`T25` (`TEXCOORD1`) and
  optional `T16[26]` (`TEXCOORD2`, fast-pathed on `TEXCOORD0` when
  `uv2 == uv0`, e.g. `FOR_EscortRSCosworth_92`) with triangle-Jacobian
  power-of-two box-mip downsampling (`_mip_plane_for_samples`), preserving exact
  spatial alpha on high-repeat micro-patterns (`NIS_240SX_94` `glasschmsl`).
- `B3` `LIT_GLASS_SHADERS` admit non-`damage*` draws in `PrimaryLights`/
  `SecondaryLights` in `cover_function`, routing inner active emitters such as
  `HYU_VelosterN_19` `SecondaryLights/taillightc|l|r` (`off=69`) to
  `detail_glass_fh4_taillight2S` instead of occluding lamps behind them.
- `Sheets.unorm_mask_size` rejects `width <= 0` or `height <= 0` (fail-closed),
  and `passive_pattern_lens` validates opacity and tint identically to
  `_passive_b2_transmission`.

### Stock replay and paired verification

Replaying all 759 stock player scenes against `6f8df4cc` (`0` before/after
errors, `0` `Lights` overlaps, `0` UV OOB, `0` `em_zero_alpha`, `0` legacy
`LENS_STRIP_X` diffs, `0` other-shader diffs, `0` `eo == 72` / `damage*` /
`Windows` / non-lamp control violations, peak `3` solid swatches on
`LAM_DiabloSV_97`) changes **828 exterior draws across 49 cars (`193` LOD-1
draws)**:

| Bucket / Shader | Passive solid | Passive `Lights` cell | Active `EMITTING_LENS` | Total draws | Cars | LOD-1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `B2` `gls_ch1normmaskglossch2norm` | 212 (`39` unmasked + `154` `c0==c1` + `19` `spread<=1`) | 108 | 78 | 398 | 30 | 96 |
| `B2` `lighting_gls_2ch2maps_ch1lerp` | 0 | 0 | 20 | 20 | 2 | 4 |
| `B3` `lighting_gls_ch2norm_ch1patternmask` | 80 | 0 | 96 | 176 | 11 | 41 |
| `B3` `lighting_gls_ch1diffuse_ch2norm` | 0 | 88 | 103 | 191 | 5 | 40 |
| `B3` `lighting_gls_ch1diffuse_ch1norm` | 0 | 16 | 10 | 26 | 3 | 6 |
| `B3` `gls_litch2bump_ch1masktint` | 8 | 6 | 3 | 17 | 3 | 6 |
| **Total (`B2` `418`/32c + `B3` `410`/17c)** | **300** | **218** | **310** | **828** | **49** | **193** |

Fourteen paired host-free `fh4 fleet` builds (12 representative changed cars
spanning all 6 shaders + 2 unchanged controls `MAZ_RX7_97` and `AUD_R8Plus_13`)
pass `dsfcar.validate` (`0` errors on all 28 packages), UPVH lint (`0
problem(s)` on all 28), and `upvh._check_optics_modl` (`0` errors), keep
`FORZA_LensMultiply` MACO count at `1/1 -> 1/1` and peak `MODL T <= 9 < 16`,
and keep byte-identical `car.sp` / ZIP members and `0` changed pixels on both
controls:

| Car (End / Switch) | `MODL T` (0 / 2) | ClearDay diff px | DARK lit px (Before -> After) |
| --- | :---: | ---: | ---: |
| `BMW_M5_95` (rear / Brake+Tail+Rev) | `4->9` / `4->9` | 8,310 | 0 -> 2,615 |
| `FOR_Capri_74` (rear / Brake+Tail+Rev) | `4->7` / `4->7` | 6,869 | 0 -> 1,520 |
| `TOY_CelicaGT_74` (rear / Brake+Tail+Rev; front / Head) | `4->6` / `4->6` | 4,639 / 923 | 0 -> 2,263 / 2,980 -> 3,798 |
| `FER_575_02` (rear / Brake+Tail+Rev) | `5->5` / `5->5` | 635 | 1,451 -> 1,669 |
| `FOR_HooniganRS200_86` (rear / Brake+Tail+Rev) | `4->5` / `4->5` | 5,185 | 9 -> 1,868 |
| `FOR_EscortRSCosworth_92` (rear / Brake+Tail+Fog) | `4->7` / `4->7` | 4,949 | 0 -> 2,220 |
| `TRI_TR3_62` (rear / Brake+Tail) | `5->5` / `5->5` | 717 | 348 -> 655 |
| `NIS_Titan_17` (front / Head+DRL+Fog) | `8->8` / `8->8` | 93 | 3,089 -> 3,182 |
| `NIS_240SX_94` (rear / Brake+Tail+Rev) | `5->8` / `5->8` | 4,984 | 921 -> 4,116 |
| `HYU_VelosterN_19` (rear / Brake+Tail+Rev) | `4->4` / `4->5` | 701 | 861 -> 1,399 |
| `FOR_ShelbyGT350R_16` (front / Head+DRL) | `5->5` / `6->6` | 130 | 438 -> 438 (`87` lit diff px) |
| `NIS_SentraNismo_18` (rear / Brake+Tail) | `4->5` / `6->7` | 233 | 790 -> 940 |
| `MAZ_RX7_97` / `AUD_R8Plus_13` (controls) | `5->5` / `4->4` | 0 / 0 | 2,765 -> 2,765 / 1,592 -> 1,592 (`0` diff, byte-identical) |

Bucket 4 PR 3 (`B4` `gls_ch1norm_alphaknockout(_updated)`) completes the
`B1`+`B2`+`B3`+`B4`+`B5`+`B6` lamp-cover restoration below (`N1`
`Offset_MarkerLight`, `eo == 72`, remains blocked on runtime capture; `N3`
non-lamp darkening planes / stickers stay intentionally out of scope).

## Radiosity lamp housings (`rad_ch1_diffnorm` & `rad_ch2_diffnorm`) (#1244 PR B, confirmed-static)

Disassembling `rad_ch1_diffnormCarLightScenario.pc.pso` and
`rad_ch2_diffnormCarLightScenario.pc.pso` from `media/_library/Shaders.zip`
(`d3dcompiler_47`, 1,678 PS instructions each, differing only in
`TEXCOORD0`/`WORLDTANGENT0` vs `TEXCOORD1`/`WORLDTANGENT1`) and parsing both
`.shaderbin` CBMP (`@0x65c`, 31 entries, stride 22 B) and TXMP (`@0x908`,
2 entries) tables confirms both shaders share the exact Karis/Lazarov IBL
model already implemented in `FORZA_FH4LampBacking` (zero new GPCH shaders,
zero fitted constants):

### Confirmed-static DXBC bindings (`CarLightScenario.pc.pso`)

| Register / Slot | Offset (`shaderbin`) | `rad_ch1_diffnorm` hash | `rad_ch2_diffnorm` hash | Role (PS lines) |
| --- | --- | ---: | ---: | --- |
| `CB0[0][0].xyz` | byte 0 (`@0x65e`) | `4111874494` | `4111874494` | Dielectric constant diffuse `D` (L114) |
| `CB0[0][1].xyz` | byte 16 (`@0x674`) | `2475239088` | `2475239088` | Metallic base `F0` (type 0, L117) |
| `CB0[0][2].xyz` | byte 32 (`@0x68a`) | `2946951298` | `3222774398` | Metallic tint multiplier (type 1, L117) |
| `CB0[0][3].xyz` | byte 48 (`@0x6a0`) | `707099360` | `707099360` | Dielectric `F0` (`(0.04, 0.04, 0.04)` on 100% of stock draws, L120) |
| `CB0[0][11].xy` | byte 176 (`@0x750`) | `142355561` | `822378793` | Diffuse map UV tiling (`UV0` / `UV1`, L111) |
| `CB0[0][12].y` | byte 196 (`@0x792`) | `1391041955` | `1391041955` | Scalar gloss (L1084, L1133, L1222–1235, L1244–1265) |
| `CB0[0][15].x` | byte 240 (`@0x858`) | `94634471` | `94634471` | Diffuse map switch (`False` on 100% of 13,167 stock draws, L108–115) |
| `CB0[0][15].y` | byte 244 (`@0x86e`) | `2560295535` | `2560295535` | `IsMetal` selector (L108–109, L116–121) |
| `T5[16]` | TXMP `@0x90a` | `3165326196` | `3394122313` | Diffuse map sampled with `S1[1]` when `[15].x != 0` (L112) |

```text
// PS L108-121 (rad_ch1_diffnorm / rad_ch2_diffnorm)
if_nz [15].x (94634471):
  r4.xyz = sample(T5[16], v0.{xy|zw} * [11].xy, S1[1])
else:
  r4.xyz = [0].xyz                                    // 4111874494
if_nz [15].y (2560295535, IsMetal):
  r5.xyz = [1].xyz * [2].xyz                          // 2475239088 * (2946951298 | 3222774398)
  r4.xyz = (0, 0, 0)
else:
  r5.xyz = [3].xyz                                    // 707099360 = (0.04, 0.04, 0.04)
```

Lines 1222–1235 and 1244–1265 evaluate the identical Karis/Lazarov
environment reflectance `Fibl = saturate(F0 * (r.w - t) + t)` from
`gloss = CB0[0][12].y` (`1391041955`), with `r3.w = 1.0` on clean flat
surfaces (lines 243–259, specular curvature AA) and `T6[17].a` (`[16].w`
`4267420983`) feeding ambient/specular occlusion rather than gloss.

- `backing_pbr()` returns `(True, gloss)` for validated metallic draws and
  `(False, gloss)` for constant dielectric draws with `94634471 is False`,
  `707099360 == (0.04, 0.04, 0.04)` (within `1e-4`), valid `4111874494`, and
  finite gloss in `[0, 1]`; fails closed (`None`) on missing, non-finite,
  negative, boolean, non-`0.04` dielectric `F0`, or textured-dielectric
  bindings.
- `reflector_f0()` returns linear `2475239088 * (2946951298 | 3222774398)` for
  metallic draws. `_rad_diffnorm_swatch()` encodes metallic `F0` directly,
  encodes raw diffuse `4111874494` for `0.04` dielectrics (matching
  `FORZA_FH4LampBacking`), and decodes `T5[16]` with strict DXGI UNORM/SRGB
  hardware-linear semantics (BC4 `(R, 0, 0)` zero-fill, rejecting signed/float/
  corrupt payloads) if `94634471 is True`.

### Stock replay and paired verification

Full 759-car BEFORE (`7e13d2c0`) vs AFTER replay on `ocean` (`0` errors before/
after, `0` `Lights` atlas overlaps or OOB, `0` non-`rad_ch{1,2}_diffnorm` draw
diffs, `0` lost mapped lamp or passive-lens windows, `0` banner/gauge/
unresolved diffs, `279` untouched cars byte-identical):

| Shader | Metallic draws (cars / LOD-1) | Dielectric draws (cars / LOD-1) | Newly backed (`FORZA_FH4LampBacking`) | RGB changed (`> 15` sRGB) |
| --- | ---: | ---: | ---: | ---: |
| `rad_ch1_diffnorm` | 4,587 (290 / 1,254) | 2,562 (189 / 644) | 7,096 (`4,486` trim/chrome -> `fh4_reflector` + `48` `LIGHTS` + `2,562` diel) | 4,587 (`4,567`) |
| `rad_ch2_diffnorm` | 3,246 (202 / 804) | 2,772 (224 / 637) | 5,978 (`3,208` trim/chrome -> `fh4_reflector` + `18` `LIGHTS` + `2,752` diel) | 3,246 (`3,246`) |
| **Combined** | **7,833 (416 / 2,058)** | **5,334 (365 / 1,281)** | **13,074 (`7,760` met + `5,314` diel)** | **7,833 (`7,813`)** |

All 93 remaining non-backing `rad_ch{1,2}_diffnorm` draws (`black_glass` 60,
`glass` 20, `None` 10, `window` 2, `mirrorLeft` 1) keep their existing
techniques. `Lights` cells increase from `14,418 -> 17,747 (+3,329)` with
`0` lost windows.

Eight paired `--host-free` `fh4 fleet` packages (6 affected cars + 2 untouched
controls `MAZ_RX7_97` and `AUD_RS2_95`) pass `dsfcar.validate == []` and
`upvh lint` `0 problem(s)` on all 16 builds; both controls have byte-identical
ZIP members and `0` changed pixels. Zoomed ClearDay (`car_render.DAY_LIT`,
420 × 280 front-left headlamp) before/after renders confirm pitch-black
housings are restored to metallic PBR reflectance:

| Car (Shader) | `car.sp` | Target (DSF m) | ClearDay changed px (max Δ) |
| --- | :---: | :---: | ---: |
| `AUD_RS5_11` (`rad_ch1`) | changed | `0.542, -0.083, 2.094` | 18,035 (162) |
| `BMW_Z4_11` (`rad_ch1`) | changed | `0.526, -0.079, 1.940` | 20,835 (148) |
| `JAG_XKRS_12` (`rad_ch1`) | changed | `0.542, -0.089, 2.184` | 16,485 (169) |
| `AUD_RS3_11` (`rad_ch2`) | changed | `0.522, -0.044, 2.045` | 18,410 (162) |
| `NIS_370Z_10` (`rad_ch1+2`) | changed | `0.552, -0.030, 1.979` | 22,472 (166) |
| `BMW_M4GTS_16` (`rad_ch1+2`) | changed | `0.554, -0.068, 2.060` | 23,562 (161) |
| `MAZ_RX7_97` / `AUD_RS2_95` (controls) | byte-identical | — | 0 / 0 |

## Scale-invariant emission chromaticity & RGB emission maps (#1244 PR C, confirmed-static)

Disassembling `CarLightScenario.pc.pso` (and `lbk_ch1normal_ch3illuminationCarLightScenario.pc.vso`)
from `media/_library/Shaders.zip` (`d3dcompiler_47`) and parsing `.shaderbin`
CBMP/TXMP tables across all active FH4 lamp shader families confirms every
custom emission colour and RGB emission map switch without adding any GPCH
shader, ASI change, or fitted constant:

### Confirmed-static DXBC bindings (`CarLightScenario.pc.pso` / `.vso`)

| Shader family | CBMP / TXMP | Switch(es) & PS/VS lines | Emission RGB formula |
| --- | --- | --- | --- |
| `lighting_ch1simple` | `0x68c` / `0x7f0` | `[8].z` `3755275132`, `[8].w` `128760095` (L145–154) | `(T5[16].rgb if 3755275132 else (1,1,1))` if `128760095`, else `T5[16].r * 1149437674` (`2408123936`, `UV0 * 694459652`, `S1[1]`) |
| `lighting_rainlightch1`, `lighting_rainlightch1_nofade` | `0x6d4`/`0x838`, `0x77c`/`0x8c8` | `[7].z` `3755275132`, `[7].w` `128760095` (L141–150) | `(T5[16].rgb if 3755275132 else (1,1,1))` if `128760095`, else `T5[16].r * 1149437674` (`2408123936`, `UV0 * 694459652`, `S1[1]`) |
| `lighting_ch1simple_wrad` | `0x704` / `0x9b0` | `[15].z` `3755275132` (L148–153, L193; no `128760095`) | `(T5[16].rgb if 3755275132 else (1,1,1)) * 1149437674` (`2408123936`, `UV0 * 694459652`, `S1[1]`) |
| `lighting_ch{1,2}normlite_ch1mask*`, `lighting_nomaps`, `lighting_flashinglights_001` | CBMP scalar | None (always scalar) | `T.r * 1149437674` |
| `lighting_ch1normlitertint`, `(int_)m_ch1normglossalphaemissive` | `0x734`, `0x764`/`0x7c4` | `200487307` gate, `128760095` (L139–143 / L833–836 / L189–192) | `T_emit.rgb` if `128760095` else `T_emit.r * 3272132913` (`1156339763`, `UV0 * 763429556`, `S1[1]`) |
| `lbk_ch1normal_ch{1,3}illumination` | `0x794` / `0x990` | `200487307` gate, `128760095`, `1547525043` (PS L171–180; CH3 VS L353 `v1.xy = TEXCOORD2`) | `T6[18](r1 * 763429556) + (T4[16](uv{0\|2} * 3582298242) if 1547525043 else 0)` if `128760095`, else `r5.x * 3272132913` (`T6 = 1156339763`, `T4 = 2343487776`) |
| `gls_ch1glossopacityemissive(_lego)` | `0x764` / `0x9e4` | `200487307` gate, `4285001346` (L1184–1189) | `T10[22].rgb` if `4285001346` else `T10[22].r * 2614023278` (`1156339763`, `UV0 * 763429556`, `S1[1]`) |
| `glm_*`, `lighting_gls_*`, `gls_litch2bump_ch1masktint` | CBMP / TXMP | `4285001346` (`200487307` gate on `glm_*`; `3589082118` T8 check on `glm_*_ch1mask`) | `T_emit.rgb` if `4285001346` else `T_emit.r * 2614023278` (`1156339763`, `UV{0\|1} * 763429556`, `S7[12]` with confirmed `AddressU/V = 1` wrap) |
| `PATTERN_GLASS_SHADERS` (`gls_ch1normmaskglossch2norm`, `lighting_gls_2ch2maps_ch1lerp`) | `0x764`/`0x794` | `200487307` gate (L1284–1285 / L1195–1196) | `lerp(3519705867, 1210586378, T_mask.r)` (`3686404753`, `UV0`, `S1[1]`) |
| `(int_)m_ch2normglossalphaemissive` | CBMP scalar | `200487307` gate (always scalar; IBL deferred to PR D) | `T.r * 2614023278` |

Key implementation facts derived directly from DXBC and source data:

- **Scale-invariant unit chromaticity** `u = c / max(c)` (`materials.unit_chromaticity`,
  `materials.emission_mode`) decouples lamp hue from FH4's unmapped absolute
  lit-gain scaling (`1866843633 * 325377669`, blocked on `CB2[3][1141].z`),
  gating `lighting_ch1normlitertint`, `lbk_ch1normal_ch{1,3}illumination`,
  `(int_)m_ch{1,2}normglossalphaemissive`, `GLASS_EMISSIVE_SHADERS`, and
  `PATTERN_GLASS_SHADERS` on `EMISSIVE_ENABLED` (`200487307 is True`) so
  disabled materials (e.g. `FOR_2_GT40_66`, `AST_DBR1_58`, `FOR_RS500_87`) and
  zero/negative/non-finite/bool vectors fail closed (`None`), preserving DSF
  defaults. `ch3_nonmetallightbuckets` (`0` active stock draws, `UV2`) is
  excluded so it fails closed cleanly.
- **Hardware-linear RGB emission maps** (`sheets._decode_lens_rgb_bytes`,
  `Sheets._resolve_lamp_emission`): DXGI `UNORM` (`28, 71, 74, 77, 80, 98`) is
  decoded linearly, `UNORM_SRGB` (`29, 72, 75, 78, 99`) applies exact hardware
  sRGB decode once (zero double-decode), `BC4_UNORM` (`80`) zero-fills missing
  channels `(R, 0, 0)`, and signed/float/corrupt payloads (`81`, `95`,
  truncated) fail closed. Active `rgb_map` draws bake `max(T_lin.rgb)` (or
  `max(T_lin.rgb * u_col)` on `lighting_ch1simple_wrad`) into `Lights` alpha
  via periodic wrap (`S1[1]` / `S7[12]` `AddressU/V = 1`) on the shader's UV
  channel (`UV0` or `UV1`), recovering blue/green luminance lost by red-only
  `T.r`, and compute UV-footprint mean chromaticity
  `unit_chromaticity(mean_rgb)`. `lbk_rgb` keeps uniform alpha (`1.0`) for
  view-reflected `T6[18]` and combines `mean(T6) + uv_mean(T4)` on `UV0`
  (`ch1`) / `UV2` (`ch3`) when `1547525043` is `True`.
- **Non-lens active `gls_ch1glossopacityemissive` & shared-material safety**:
  `_collect_lamp` admits active (`200487307 == True`, non-`white_brake`)
  non-lens draws into `plan_lamps` so their unconditional `T10[22]`
  (`1156339763`, L1185) emission mask and chromaticity are baked while
  `backing_pbr() is None` keeps them on `FORZA_LampBacking` (never
  `FORZA_FH4LampBacking`). `parts.py` -> `mesh_data()` -> `Sheets.uv(...,
  lamp=...)` gates `lamp_cells` lookup on `fm.classify(tech) == (fm.TEXTURED,
  fm.LIGHTS)` so non-`LIGHTS` (`dsf_trim_art`, e.g. `part=damage` on
  `HUM_H1Alpha_06`, `MAZ_MX5_16`, `MCL_650S_15`, `TOY_2000GT_69`) sharing
  `id(mat)` remain on solid swatch cells, and `plan_lamps()` aggregates
  `lens = any(entry[3] for entry in group)` so mixed non-lens/`EMITTING_LENS`
  groups (`BMW_M5_09` `gls_ML_CH1_Custom`) keep `lens=True`. Disabled
  `gls_ch1normmaskglossch2norm` (`200487307 == False`, 30 draws on 3 cars) and
  passive `fh4_reflector` draws are excluded.
- **Peak-preserving plumbing** (`SceneSheets.emissions` -> `optics.fh4_emissions`
  -> `lamp_shaders.apply_fh4_chromaticity` in `emission.plan_backing_specs`):
  scales `g_v4GlowColor` and `g_v4GlowRunColor` to `max(base) * u`, keeping
  red channels at `1.0 * max(base)` behind red `FORZA_LensMultiply` covers
  (zero dimming) while `FORZA_LampCover` cross-term channels inherit
  `spec.glow_rgb_lin` automatically. `white_brake` (`mask_mode == 3`) and
  `Mock()` `sheets` fail closed unchanged.

### Stock replay and paired verification

Full 759-car BEFORE (`2588be86`) vs AFTER replay on `ocean` (`0` errors before/
after, `0` `Lights` atlas overlaps or OOB, `0` shared-material `dsf_trim_art`
hijacks, `0` `backings` / `passive_lens` / `gauges` / `dial_alpha` / `banners`
diffs, `0` role/technique diffs, `0` lost lamp cells):

- **Resolved emission chromaticity**: `62,427` draws across `756` cars
  (`16,263` `SceneSheets.emissions` entries across `22,045` `lamp_cells`, up
  from `17,747` via `11,288` newly admitted active non-lens
  `gls_ch1glossopacityemissive` draws across `645` cars).
- **Glow colour changed (`> 1e-3` linear vs FH1 default)**: `57,406` draws
  across `756` cars (`scalar`: `55,537` / `756c`, `rgb_map`: `1,282` / `158c`,
  `lbk_rgb`: `559` / `59c`, `pattern_lerp`: `28` / `3c`).
- **Blue-white xenon (`B > R + 0.03`, `B > 0.8`)**: `7,998` draws across `313`
  cars (`710` draws / `78` cars via `rgb_map` + `lbk_rgb`, `285` cars scalar);
  `508` `rgb_map` draws (`58` cars) changed `Lights` alpha (`> 1e-3`) from
  `max(T_lin.rgb)` luminance recovery.
- **DXBC `lighting_ch1simple_wrad` switch fix**: `10` draws on `QUA_Regalia_23`
  (`3755275132 == False`) moved from erroneous unused-texture alpha `0.07257`
  to uniform `1.0` per L148–153.
- **Untouched cars**: `3` LEGO cars (`LEG_911Turbo_75`, `LEG_Cooper_67`,
  `LEG_F40_19`, whose `gls_ch1glossopacityemissive_lego` uses unmapped
  `2024149546` and fails closed cleanly).

Eight paired `--host-free` `fh4 fleet` packages (6 representative changed cars
+ 2 untouched controls `LEG_911Turbo_75` and `LEG_F40_19`) pass
`dsfcar.validate == []` and `upvh lint` `0 problem(s)` on all 16 builds, keep
byte-identical `UPVH` light tables on all 8 cars, and keep byte-identical
`.dsfcar` ZIP members / `car.sp` and `0` changed pixels on both controls:

| Car (End / Switch) | Key MARP `g_v4GlowColor` shift | DARK diff px (max Δ) | DAY_LIT diff px (max Δ) |
| --- | --- | ---: | ---: |
| `CHE_CorvetteZR1_09` (front / `lamps=7`) | Xenon RGB `(7.73, 8.73, 10.0)` + amber DRL `(1.0, 0.285, 0.0)` | 351 (148) | 286 (141) |
| `MER_G65AMG_13` (front / `lamps=7`) | LBK/RGB xenon `(3.50, 5.08, 10.0)` + LED DRL `(0.853, 0.895, 1.0)` | 1,181 (213) | 1,187 (158) |
| `BMW_M5_09` (front / `lamps=7`) | LBK/wrad xenon `(8.53, 8.95, 10.0)` + warm angel eyes `(1.0, 0.665, 0.418)` | 680 (158) | 678 (147) |
| `CHE_777_CorvetteFD_13` (front / `lamps=7`) | Custom green headlamps `(0.073, 10.0, 0.073)` + yellow fog `(10.0, 9.22, 0.0)` | 3,922 (159) | 3,922 (158) |
| `DOD_Demon_18` (rear / `lamps=0x1F`) | US-spec red indicator `(1.0, 0.009, 0.001)`; `0` dimming on tail (`DARK7` max Δ `1`) | 249 (26) | 0 (1) |
| `ACU_RSXTypeS_02` (rear / `lamps=0x1F`) | Warm tail bulbs `(4.95, 3.35, 2.10)` behind red glass + bulb `T10[22]` mask | 1,963 (193) | 1,456 (175) |
| `LEG_911Turbo_75` / `LEG_F40_19` (controls) | Byte-identical `.dsfcar` / `car.sp` | 0 (0) / 0 (0) | 0 (0) / 0 (0) |

## Metallic emissive reflectors (`(int_)m_ch{1,2}normglossalphaemissive`) (#1244 PR D, confirmed-static)

Disassembling all four `CarLightScenario.pc.pso` and `.pc.vso` shaders from
`media/_library/Shaders.zip` (`d3dcompiler_47`) and parsing their `.shaderbin`
`CBMP` and `TXMP` tables confirms every metallic IBL (`F0` + gloss) and
`TEXCOORD0`/`TEXCOORD1` emission-mask binding on active `LIGHTS` draws with
zero new GPCH shaders, zero ASI changes, zero fitted constants, and zero
per-car exceptions:

### Confirmed-static DXBC bindings (`CarLightScenario.pc.pso` / `.vso`)

| Shader | `CBMP` / `TXMP` (entries) | `F0` & gloss switches (PS lines) | Emission UV, texture, and `200487307` gate (PS lines) | IBL lines |
| --- | --- | --- | --- | --- |
| `m_ch1normglossalphaemissive` | `@0x764` (37) / `@0xa94` (17) | `[14].y` `259058124` (`mapped`), `[14].z` `1898331831` (`lerp`), `[15].x` `1510843242` (`glerp`); `F0 = [1]*[2]` (`237580586 * 530277512`), `gloss = [11].x` (`1391041955`) (L152–198, L819–826) | `r13.zw = v0.xy * [8].zw` (`TEXCOORD0 * 763429556`, L748), `T9[19]` (`1156339763`, `S1[1]` wrap, L833), `[15].y` `128760095` RGB vs `T9.r * [3]` (`3272132913`, L834–836); `[15].z` `200487307` True -> indexed `[13].x` (`1227912096`) × `[11].y * [11].z` (L837–843), False -> unsupported 3-channel `T17[27]` (`2582529718`, `TEXCOORD4`, L844–863) | L1901–1915 |
| `m_ch2normglossalphaemissive` | `@0x764` (34) / `@0xa54` (18) | `[13].y` `1870714593` (`mapped`), `[13].z` `582772019` (`lerp`), `[14].x` `4121226912` (`glerp`); `F0 = [1]*[2]` (`237580586 * 530277512`), `gloss = [9].z` (`1391041955`) (L160–205, L811–818) | `r6.yz = v0.zw * [8].xy` (`TEXCOORD1 * (2964886654, 3436818853)`, L194); `[14].y` `200487307` True -> scalar `T9[19].r` (`1156339763`, `S1[1]` wrap) `* [3]` (`2614023278`) × `[12].x` × `[9].w * [10].x` (L824–832; no RGB-map branch), False -> unsupported 3-channel `T17[27]` (`2582529718`, `TEXCOORD4`, L833–852) | L1889–1903 |
| `int_m_ch1normglossalphaemissive` | `@0x7c4` (30) / `@0xa5c` (6) | `[10].y` `259058124` (`mapped`), `[10].z` `1898331831` (`lerp`), `[10].w` `1510843242` (`glerp`); `F0 = [1]*[2]` (`237580586 * 530277512`), `gloss = [7].w` (`1391041955`) (L114–170) | `r6.zw = v0.xy * [5].zw` (`TEXCOORD0 * 763429556`, L159), `T6[18]` (`1156339763`, `S1[1]` wrap, L189), `[11].y` `128760095` RGB vs `T6.r * [3]` (`3272132913`, L190–192); `[11].w` `200487307` True -> controller × `[8].z` (L205–210), False -> `mov r3.yzw, l(0,0,0,0)` (unlit pure metal, L211–213) | L1199–1215 |
| `int_m_ch2normglossalphaemissive` | `@0x7c4` (25) / `@0x9ec` (6) | `[8].y` `1870714593` (`mapped`), `[8].z` `582772019` (`lerp`), `[8].w` `4121226912` (`glerp`); `F0 = [1]*[2]` (`237580586 * 530277512`), `gloss = [6].y` (`1391041955`) (L114–169) | `r3.xy = v0.zw * [5].xy` (`TEXCOORD1 * (2964886654, 3436818853)`, L114), scalar `T7[19].r` (`1156339763`, `S1[1]` wrap, L188) `* [3]` (`2614023278`, L189; no RGB-map branch); `[9].z` `200487307` True -> controller × `[6].z` (L201–206), False -> `mov r4.xyz, l(0,0,0,0)` (unlit pure metal, L207–209) | L1197–1215 |

All four programs have zero diffuse albedo (`D = 0`) and evaluate the identical
Karis/Lazarov environment reflectance
`mad r10.xyzw, r0.zzzz/r0.wwww, l(1.041667, 0.475000, 0.018229, 0.250000), l(0, 0, -0.015625, 0.750000)`
(`F_ibl = F0 * (0.25 * gloss + 0.75)` at normal incidence), matching
`FORZA_FH4LampBacking` directly.

Key implementation details derived from DXBC and the 759-car census:

- **Strict active-`LIGHTS` scoping (`materials.backing_technique`, `materials.swatch(..., lamp=True)`)**:
  `backing_technique()` excludes `METAL_EMISSIVE_SHADERS` so the `17,363+`
  non-lamp chassis/engine/door draws are never promoted to `fh4_reflector`.
  `swatch(ns, mat, lamp=True)` (called only from `plan_lamps()`) encodes
  pure-metal `F0 = 237580586 * 530277512` into `Lights` RGB, fixing the
  `266` active CH1 draws (`206` `int_m_ch1` + `60` `m_ch1`, e.g.
  `AST_V12Vantages_14`, `AUD_R8Plus_13`, `MAZ_MX5_05`, `JAG_XKRSGT_15`) that
  previously baked their orange/red/white emission colour `3272132913` as the
  unlit swatch, while keeping `swatch(ns, mat)` (`lamp=False`) byte-identical
  on all `229` non-`LIGHTS` CH1 draws across `49` cars.
- **`EMISSIVE_ENABLED` (`200487307`) and switch guards**:
  - `backing_pbr()` and `reflector_f0()` require `mapped`, `lerp`, and `glerp`
    explicitly `False`, valid non-negative finite `C1`/`C2`, finite `gloss` in
    `[0, 1]`, and `Offset_MarkerLight != 72`.
  - Exterior `m_ch{1,2}` require `200487307 is True`, failing closed on the
    unsupported 3-channel `T17[27]` (`TEXCOORD4`) branch when `200487307 == False`
    (`REN_MeganeR26R_08`, `10` draws). Interior `int_m_ch{1,2}` evaluate zero
    emission in DXBC when `200487307 == False` (no 3-channel branch) and route
    cleanly as unlit pure metal (`FOR_EscortRSCosworth_92`, `4` draws), while
    `_emission_maps()` and `emission_mode()` strictly require `200487307 is True`
    on all four shaders so unused placeholder masks are never baked.
- **Native `TEXCOORD1` windowing and DXGI hardware-linear emission masks (`sheets.py`)**:
  Across all `759` stock player scenes, `100%` (`1,056 / 1,056`) of active
  `LIGHTS` draws on `(int_)m_ch2normglossalphaemissive` omit `TEXCOORD0` and
  bind only `TEXCOORD1` (`DXGI 35`). `Sheets.plan_lamps()` fits periodic
  `GaugeWindow` cells directly on `TEXCOORD1` (`_padded_bounds_ch` /
  `_surface_window(..., channel=1)` / `_uv_window(..., channel=1)`), stores
  `lamp_uv_channels[id(mat)] = 1` (preserving the 3-tuple `lamp_cells`
  contract), samples `T_emit` (`1156339763`) directly on the cell's native UV
  channel via hardware-linear `_decode_lens_mask_red` + power-of-two box-mip
  `_downsample_plane` + `S1[1]` `_sample_wrap` (or PR C's `max(T_lin.rgb)`
  override on `MAZ_MX5_05`'s `10` `128760095=True` `int_m_ch1` RGB-map draws),
  and maps vertices in `lamp_uv()` from `model.uvs[channel]`. Missing,
  corrupt, signed (`BC4_SNORM 81`), float (`BC6H_UF16 95`), or invalid split
  CH2 tiling (`2964886654`, `3436818853`) inputs fail closed cleanly, and
  unfittable windows fall back to UV-footprint linear mean alpha.

### Stock replay and paired verification

Full 759-car BEFORE (`2ba74e70`) vs AFTER replay on `ocean` (`0` errors before/
after, `0` `Lights` atlas overlaps, `0` UV OOB, `0` shared-material
`dsf_trim_art` hijacks, `0` role/technique diffs, `0` banner/dial/passive-lens/
unresolved diffs, `0` lost existing `Lights` windows, `629` untouched cars
byte-identical including `REN_MeganeR26R_08`):

| Shader | Changed `LIGHTS` draws | Cars | LOD-1 | New `FORZA_FH4LampBacking` | UV window fitted (ch) | Masked alpha baked | Unlit swatch fixed to `F0` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `m_ch2normglossalphaemissive` | 988 | 107 | 250 | 988 | 988 (`UV1`) | 988 | 0 (already `F0`) |
| `int_m_ch1normglossalphaemissive` | 206 | 14 | 48 | 206 | 206 (`UV0`) | 206 (`10` RGB) | 206 |
| `int_m_ch2normglossalphaemissive` | 68 | 8 | 17 | 68 | 64 (`UV1`) | 64 (`4` unlit) | 0 (already `F0`) |
| `m_ch1normglossalphaemissive` | 60 | 3 | 14 | 60 | 60 (`UV0`) | 60 | 60 |
| **Total** | **1,322** | **130** | **329** | **1,322** | **1,318** | **1,318** | **266** |

`lamp_cells` increase `22,045 -> 22,377 (+332)`, `backings` `15,268 -> 15,600
(+332)`, and `emissions` `16,263 -> 16,586 (+323)` across the 759-car roster
(`100%`, `331 / 331` `EMISSIVE_ENABLED=True` groups fit their native UV0/UV1
window; `FOR_EscortRSCosworth_92`'s `4` `EMISSIVE_ENABLED=False` `int_m_ch2`
draws allocate `1` unlit metal cell with uniform alpha `0` and `0` emission
override).

Eight paired `--host-free` `fh4 fleet` packages (`6` representative changed
cars spanning all four shaders + `2` untouched controls `MAZ_RX7_97` and
`REN_MeganeR26R_08`) pass `dsfcar.validate == []` and `upvh lint`
`0 problem(s)` on all 16 builds; both controls have byte-identical `.dsfcar`
ZIP members and `0` changed pixels across `UNLIT`, `DAY_LIT`, and `DARK`:

| Car (Shader / End / Mask) | Target (DSF m) | `UNLIT` diff px (max Δ) | `DAY_LIT` diff px (max Δ) | `DARK` diff px (max Δ) |
| --- | :---: | ---: | ---: | ---: |
| `AUD_R8Plus_13` (`m_ch1`, front / `0x1F`) | `0.74, -0.22, 2.03` | 1,911 (225) | 1,923 (201) | 1,931 (202) |
| `AST_V12Vantages_14` (`int_m_ch1`, rear / `0x1F`) | `0.61, 0.02, -1.83` | 1,735 (132) | 2,126 (177) | 2,103 (187) |
| `MAZ_MX5_05` (`int_m_ch1` RGB + `int_m_ch2`, rear / `0x3F`) | `0.46, 0.05, -1.64` | 766 (228) | 1,216 (222) | 1,106 (211) |
| `BMW_M5_12` (`m_ch2`, front / `0x07`) | `0.56, -0.07, 2.18` | 973 (61) | 629 (137) | 712 (119) |
| `AST_DBS_09` (`m_ch2` `30x30`, rear / `0x1F`) | `0.64, -0.02, -2.05` | 1,629 (121) | 1,824 (220) | 1,815 (220) |
| `MIT_LancerEvoIXMR_06` (`int_m_ch2`, front / `0x1F`) | `0.70, -0.17, 1.97` | 2,313 (104) | 2,356 (172) | 2,448 (173) |
| `MAZ_RX7_97` / `REN_MeganeR26R_08` (controls) | byte-identical | 0 (0) / 0 (0) | 0 (0) / 0 (0) | 0 (0) / 0 (0) |

All `GO` items in `#1244` are complete (`NO-GO` items documented in `#1244`:
new RGB-emission GPCH shader for 10 multi-hue cars, absolute lit-gain scaling
pending runtime capture of `CB2[3][1141].z`, and `Offset_MarkerLight` (`72`)
under `#1243`).

## Alpha-knockout lamp covers (`B4`) (#1243 Bucket 4 PR 3, confirmed-static)

Disassembling `gls_ch1norm_alphaknockoutCarLightScenario.pc.pso` (2,568 PS /
546 VS lines) and `gls_ch1norm_alphaknockout_updatedCarLightScenario.pc.pso`
(2,585 PS / 546 VS lines) from `media/_library/Shaders.zip` (`d3dcompiler_47`)
and parsing their `.shaderbin` `CBMP` (`PMBC` dir `@0x5c`, stride 22 B) and
`TXMP` (`PMXT` dir `@0x74`, stride 22 B) tables confirms both shaders are pure
passive optical covers with zero emission parameters and zero indexed light
controllers:

### Confirmed-static DXBC bindings (`CarLightScenario.pc.pso` / `.vso`)

| Shader | `CBMP` / `TXMP` (entries) | Register / Slot | Offset (`shaderbin`) | Hash | Role (VS/PS lines) |
| --- | --- | --- | --- | ---: | --- |
| `gls_ch1norm_alphaknockout` | `@0x734` (10) / `@0x814` (14) | `CB0[0][0].xyz` | byte 0 (`@0x736`) | `421910975` | `GLASS_TINT` linear RGB (PS L2560) |
| | | `CB0[0][1].zw` | byte 24 (`@0x762`) | `1334899531` | `T5[16]` coverage UV tiling on `v0.xy = TEXCOORD0` (VS L360, PS L537) |
| | | `CB0[0][2].y` | byte 36 (`@0x78e`) | `130281832` | Clean scalar opacity `op` (PS L534–536) |
| | | `CB0[0][3].x` | byte 48 (`@0x7d0`) | `4193360806` | Damage shatter threshold (PS L574) |
| | | `T5[16]` | `t16` (`@0x816`) | `1770825295` | Coverage mask `cov = T5[16].r` (`S1[1]` LinearWrap, PS L571) |
| `gls_ch1norm_alphaknockout_updated` | `@0x7f4` (13) / `@0x914` (15) | `CB0[0][0].xyz` | byte 0 (`@0x7f6`) | `421910975` | `GLASS_TINT` linear RGB (PS L2577) |
| | | `CB0[0][2].xy` | byte 32 (`@0x822`) | `1552850904` | `T6[18]` opacity UV tiling on `v0.xy = TEXCOORD0` (PS L535) |
| | | `CB0[0][3].xy` | byte 48 (`@0x84e`) | `1334899531` | `T5[16]` coverage UV tiling on `v0.xy = TEXCOORD0` (PS L578) |
| | | `CB0[0][4].y` | byte 68 (`@0x87a`) | `130281832` | Clean scalar opacity fallback (PS L542) |
| | | `CB0[0][6].x` | byte 96 (`@0x8d2`) | `699291321` | Enable opacity map `T6[18]` (PS L537–543) |
| | | `T5[16]` | `t16` (`@0x916`) | `1770825295` | Coverage mask `cov = T5[16].r` (`S1[1]` LinearWrap, PS L579) |
| | | `T6[18]` | `t18` (`@0x942`) | `10058461` | Opacity map `op = T6[18].r` (`S1[1]` LinearWrap, PS L536) |

Both shaders produce the identical clean dual-source optical outputs (PS
L2545–2565 on `gls_ch1norm_alphaknockout`, PS L2562–2582 on `_updated`):

```text
cov    = T5[16].r * CB3[4][28].w
op     = T6[18].r if (updated && 699291321) else 130281832
o0.xyz = cov * refl
o1.xyz = lerp(1, (1 - fog) * (1 - F) * (1 - op) * GLASS_TINT, cov)
```

Across all 759 playable stock FH4 scenes, `100%` (`106 / 106`) of target
`PrimaryLights`/`SecondaryLights` `dsf_trim_art` draws (`25` cars) bind pass
`0x3c`, unit coverage tiling `(1.0, 1.0)`, `BC4_UNORM` (`DXGI 80`) coverage
maps, and scalar opacity in `[0.0, 0.7091]`; the `4` `_updated` draws on
`WM_LykanHyperSport_16` enable `699291321` with `BC7_UNORM_SRGB` (`DXGI 99`,
`128 x 128`) opacity maps decoded via hardware sRGB-to-linear. The `25`
non-PS/cockpit `alphaknockout` draws (`Windows`, `Doors`, `BumperR`, `Trunk`,
`Platform`), `8` `FER_599XXEvolution_12` `gls_clear` (`None`) draws, and `2`
`bmw_m2_16` `symbols_embossed` (`cockpit_badge`) draws stay untouched.

### Shader routing and zero-ghosting reflection coverage gating

- **Constant-solid (`cov == 1.0`, `op_map` off)**: `MAS_LevanteS_17` (`12`
  draws, `op = 0.15`, white tint) routes to passive `detail_glass_fh4` solid
  swatch (`o1 = (1 - op) * tint`, `FORZA_LensMultiply` + `FORZA_LensReflect`),
  adding zero extra `FORZA_EmissiveLensReflect` MACOs.
- **Varying coverage (`cov < 1.0`)**: `sheets._knockout_lens_image` bakes
  `o1 = lerp(1, (1 - op) * tint, cov)` in sRGB RGB and linear `cov` in alpha
  into a `Lights` atlas cell (using triangle-Jacobian power-of-two box-mip
  downsampling and `S1[1]` wrap, or a 1 × 1 linear mip fallback when extreme
  repeat such as `MER_E63SAMG_18`'s `145.22 x 17.53` overflows cell capacity).
- **Coverage-gated reflection (`lamp_shaders.py`, `dsf_materials/{optics,emission}.py`,
  `car_render/optics.py`, `web/model-renderer.js`)**:
  `FORZA_EmissiveLensReflect_Full`/`_LOD1` (`0xF024A03A/B`,
  `archive.lamp_shaders_v5`) already bind `g_texDiffuseMap` (`Lights`) and
  sample `tex2D(g_samDiffuseMap, i.uv).a`. Using `g_v4GlowColor.w = -1.0`
  (`ls.knockout_lens_spec()`, `glow = (0, 0, 0)`) as a negative sentinel
  multiplies `refl` by `cov = tex.a` while clamping
  `lvl = saturate(max(lc) * -1.0) = 0.0` (zero emission even behind lit lamps,
  while preserving shatter inheritance). All existing v4/FM4/FH1/FH4
  `FORZA_LensReflect` and `FORZA_EmissiveLensReflect` (`w >= 0`) paths stay
  100% invariant, `FORZA_LensMultiply` stays shared (`#1270`, `0` extra `mul`
  MACOs), and all varying knockout covers on a car share one deduplicated
  `FORZA_EmissiveLensReflect` MACO. `car_render/optics.py` and
  `web/model-renderer.js` (`lensFresnel.w = optics.inv_slot_scale < 0 ? 1 : 0`)
  mirror the exact `cov` factor.

### Stock replay and paired verification

Full 759-car BEFORE (`00945ebe`) vs AFTER replay on `ocean` (`0` errors before/
after, `0` `Lights` overlaps, `0` UV OOB, `0` non-B4 role or `alpha < 255`
diffs, `0` regressions on `B1/B2/B3/B5/B6`/dials/banners/`#1244`, `734 / 759`
untouched cars byte-identical):

| Category | Draws | Cars | LOD-1 draws | Path |
| --- | ---: | ---: | ---: | --- |
| Constant-solid (`gls_ch1norm_alphaknockout`, `cov == 1.0`) | 12 | 1 (`MAS_LevanteS_17`) | 5 | `detail_glass_fh4` solid swatch (`FORZA_LensReflect`) |
| Windowed knockout (`gls_ch1norm_alphaknockout`, `cov < 1.0`) | 86 | 23 | 45 | `Lights` cell (`RGB = o1`, `A = cov`) + `FORZA_EmissiveLensReflect` (`w = -1`) |
| Windowed knockout (`gls_ch1norm_alphaknockout_updated`, `op_map=True`) | 4 | 1 (`WM_LykanHyperSport_16`) | 4 | `Lights` cell (`BC7_UNORM_SRGB` `op_map`) + `FORZA_EmissiveLensReflect` (`w = -1`) |
| High-repeat 1 × 1 mip fallback (`145.22 x 17.53`) | 4 | 1 (`MER_E63SAMG_18`, shared with windowed) | 2 | `Lights` 1 × 1 swatch (`RGB = o1`, `A = cov`) + `FORZA_EmissiveLensReflect` (`w = -1`) |
| **Total** | **106** | **25** | **56 (`38` emitter-occluding)** | `12` solid + `94` `alpha < 255` |

Eight paired `--host-free` `fh4 fleet` packages (`6` representative changed
cars + `2` untouched controls `MAZ_MX5_16` and `POR_CarreraGT_03`) pass
`dsfcar.validate == []`, `upvh lint` `0 problem(s)`, and
`upvh._check_optics_modl == []` on all 16 builds, keep `FORZA_LensMultiply`
MACOs at `[1, 0, 1] -> [1, 0, 1]`, keep peak `MODL T <= 7 < 16`, confirm
`model_preview.pack` parity (`inv_slot_scale == -1.0` + texture bound on all 5
varying cars, `0` on `MAS_LevanteS_17` and both controls), and keep
byte-identical `.dsfcar` ZIP members / `car.sp` and `0` pixel diffs on both
controls:

| Car (End / Note) | `em_refl` MACOs | `MODL T` max | `model_preview` `ak` draws | Target (DSF m) | `DAY_LIT` (`lamps=7`) diff px (max Δ) | `DARK` (`lamps=7`) diff px (max Δ) |
| --- | :---: | :---: | :---: | :---: | ---: | ---: |
| `ACU_NSX_16` (front / `ch1norm_ak`) | `1 -> 2` | `4 -> 5` | 1 | `0.694, -0.137, 2.035` | 284 (198) | 284 (165) |
| `FOR_FocusRS_17` (front / `ch1norm_ak`) | `2 -> 3` | `5 -> 6` | 1 | `0.533, -0.023, 2.166` | 383 (202) | 383 (175) |
| `CHE_Corvette_20` (front / `ch1norm_ak`) | `1 -> 2` | `4 -> 5` | 1 | `0.816, -0.033, 1.940` | 364 (95) | 441 (128) |
| `WM_LykanHyperSport_16` (front / `updated+op_map`) | `1 -> 2` | `4 -> 5` | 1 | `0.585, -0.123, 2.045` | 1,272 (201) | 1,452 (173) |
| `MAS_LevanteS_17` (rear / const-solid) | `0 -> 0` | `4 -> 4` | 0 | `0.651, 0.098, -2.136` | 504 (202) | 486 (174) |
| `MER_E63SAMG_18` (rear / window+mip) | `2 -> 3` | `5 -> 6` | 1 | `0.693, 0.106, -2.242` | 3,244 (199) | 3,616 (186) |
| `MAZ_MX5_16` / `POR_CarreraGT_03` (controls) | `4->4` / `2->2` | `7->7` / `5->5` | `0` / `0` | byte-identical | `0 (0)` / `0 (0)` | `0 (0)` / `0 (0)` |

## Remaining work

FH4 normal maps, other shader layers and view-dependent coefficients
remain outside this transfer (#919). Missing lamp functions (#926)
still require independent emitter evidence.
