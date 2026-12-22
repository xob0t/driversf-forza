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
optics handle reflection, fog and broken glass. The FH4 constant goes
into a single swatch encoded for the D3D sRGB sampler. Applying the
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

## Remaining work

This transfers the base tint. FH4 normal maps, texture modulation and
view-dependent coefficients remain outside the DSF glass model (#919).
In `gls_ch1glossopacityemissive`, the branch on CB0[0][11].x
(hash 3570293091) enables a texture factor on 136 of the 5,850 changed
meshes, across 16 cars. The shader multiplies the tint by the larger
of the red sample from T6[18] and CB0[0][6].x. On the RX-7 rear
`clear_glass`, TXMP maps 3243737750 to slot 18
(`maz_glass_tl_001_mask`), with a floor of 0.25 (4148941383). The
current swatch retains only the base tint. A follow-up needs to carry
the actual sampled mask and its UVs through packing. Missing lamp
functions (#926) still require independent emitter evidence.
