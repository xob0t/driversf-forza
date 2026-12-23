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

## Remaining work

FH4 normal maps, other shader layers and view-dependent coefficients
remain outside this transfer (#919). Missing lamp functions (#926)
still require independent emitter evidence.
