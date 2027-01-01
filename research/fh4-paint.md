# FH4 scene paint and solid wheels (#919)

## Attachment material flags (confirmed static)

The reference reader at d126767b, `scripts/carbin_importer.py` lines
1463–1485, skips two arrays in CarRenderModel11. All 59,658 stock
attachments with draw group bit 0 in the 759 player scenes on Steam
1.478.564.0 use version 16. Re-read this prefix after the original
reader, preserving its end position. After the version, path, 4×4 float
transform, u16 LOD mask, bone string, u16 bone index, single flag byte
and 32-bit draw groups, read two little-endian u32 counts, each followed
immediately by its entries.

1. Material overrides have a name and a length-prefixed material bundle.
   Leave those slots alone until their overrides can be applied.
2. The next entries have a length-prefixed name and a u32 mask. Match it
   to the complete material instance name, including the suffix after
   `|`. Zero differs from a missing entry.

Each of the 4,846 player finishes has the primary mask 29 in
`ManufacturerColors.bin` ([palette reader](fh4-native.md)). Its bits
are 1, 4, 8, 16. In the scene survey, counting stock visible attachments
outside InteriorWindows, ControlArm and Plate, explicit `carpaint` names
have 8,535, 1,181, 765 and 288 assignments to those bits respectively.
The assignments include 765 body models under 1, 706 hoods under 4,
681 wing mirrors under 8 and 274 wings under 16. These are counts of
attachments and include separate LOD models. Material names alone miss
the other instances assigned to the same primary paint.

For example, in `MER_190E_90.carbin` the name lengths start at 0x5846
and 0x612c for `carpaint|doorlf_a` and `black|doorlr_a`. Each name
ends immediately before `01 00 00 00`. Both instances use the same
standard paint inputs. The second slot previously went to static trim
because its short name is black. Its LOD0 door draw has 4,366 triangles.
Likewise `AST_DBS_09.carbin` at 0x8c1 gives `carpaint_interior` mask 1.
Use the existing selectable DSF body paint for these primary slots only
where they would otherwise use the trim sheet. Keep named special roles,
lamps, cabin, glass and non-primary assignments unchanged.

## Wheel paint source (confirmed static)

The DBS wheel's `hub` and `rim` name lengths start at 0x9e57 and
0x9e7e in the carbin. Their masks are both zero. The local database
does link Data_Car.StockWheelID to List_Wheels.ID, but the DBS, 190E,
RX-7 and MX-5 stock rows have empty ActualColor and WheelColor and
RGB 0. In the models, both DBS slots have an inherited
UniqueBaseColorColorParam of (0.26225069, 0.01161224, 0.00121411).
The sheet took that first matching colour even though the corresponding
shader switch was off.

In `media/_library/Shaders.zip`, read
`carpaint_standard/carpaint_standard.shaderbin` with the
[CBMP layout](fh4-lenses.md). D3DDisassemble on
`carpaint_standardCarLightScenario.pc.pso` gives the following bindings.

| Entry | Parameter | CB0[0] |
| --- | --- | --- |
| 0x676 | UniqueBaseColorColorParam | [0] |
| 0x68c | PaintColorGroupColorParam | [1] |
| 0x6a2 | PaintColorColorParam | [2] |
| 0x752 | 0x74226c85 | [9].x |
| 0x8b2 | UniqueBaseTextureSwitchBool | [14].x |
| 0x8c8 | ColorGroupSwitchBool | [14].y |
| 0x8f4 | CH1DiffuseTextureSwitchBool | [14].w |
| 0x90a | UniqueBaseColorSwitchBool | [15].x |

The shader selects the unique base in r6 and the paint input in r7.
After converting [14] and [15] to boolean masks in r5 and r4, the
relevant branches are

```text
if_nz r5.y
  mov r7.xyzw, CB0[0][1].xyzw
else
  mov r7.xyzw, CB0[0][2].xyzw
endif
if_nz r5.w
  mov r7.xyzw, r4.xyzw
  mov r1.w, r4.w
endif
...
if_z r4.x
  mul r6.xyz, r7.xyzx, CB0[0][9].xxxx
endif
```

For both binding paths require `carpaint_standard` and explicit false
on UniqueBaseColorSwitchBool, ColorGroupSwitchBool and
CH1DiffuseTextureSwitchBool. This discards the unique base and takes
the ordinary paint input from [2]. On unflagged wheels transfer that
linear RGB through the existing DSF sRGB swatch conversion. The scalar
[9].x only multiplies the FH4 diffuse branch. It is zero for the DBS
rim, but r7 remains in use in the reflective branch (assembly lines
297–298, 559 and 792). DSF handles lighting. This does not attempt to
reproduce the FH4 metallic response or other texture and group paths.

## Survey and prediction

In `out/fh4-swatch-research`, `flags.json` records scene masks and finish
groups. `actual.json` counts changed source slots once per car, model
path, material index, name and role across exterior LODs, using stock
draws with render pass 16, excluding wheel blur and following the same
paired and single-wheel model selection as [the axle importer](fh4-tyres.md).
The 759-car survey found

| Change | Slots | Cars |
| --- | ---: | ---: |
| Static trim to primary paint | 621 | 218 |
| Wheel paint colour | 2,337 | 667 |
| Either | 2,958 | 692 |

The trim slots formerly selected RGB (140,43,14). Wheel slots previously
selected (140,28,4) on 2,310 entries, (140,43,14) on 21 and (135,21,11)
on six. The enabled wheel inputs give 110 distinct RGBs. Both the DBS
and 190E rim parameters are 0.8713671 per channel, predicting (240,240,240).
The RX-7 rim predicts the same silver and its valve stem predicts
(36,36,36). The 2016 MX-5 rim predicts (128,128,128) and the ID.R hub
predicts (36,36,36). AST_DB5Vantage_64 is among the 67 unchanged cars.
These are material inputs, before DSF lighting. The survey counts slot
assignments, not the visible pixel changes in a particular view.
Unresolved swatches from unrelated shaders still need their own sources.

## Package checks

Compared `out/fh4-next/before` and `extra-before` with `after` in the same
directory. The garage images in `paint.jpg` confirm the DBS, 190E, 1997
RX-7, 2016 MX-5 and Impreza 22B lost the red wheel colour. The 190E
rear door now takes the body colour. The ID.R changes at the front
hub only in this view. The DB5 and 1994 Miata garage pixels match.
The three VEHC visual digests in `comparison.json` all match on the DB5.
The Miata also received [moving gauges](fh4-gauges.md), changing the
vehicle data. A separate five-car disc comparison in `out/rc/fh4-next`
found no changed cars.

## Manufacturer wheel emblems (#919, confirmed-static)

In `media/_library/Shaders.zip`, disassemble
`m_ch1normglossalphaemissiveCarLightScenario.pc.{vso,pso}` with
`tools/re/gpch.py`. Match the material CBMP byte offsets (16 bytes per
float4) and TXMP slots to the merged model parameters.

* VS `mad o0.xy, v4.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx` applies the
  mesh scale and offset to TEXCOORD0. The reader already did this and
  then inverted V for Blender. Undo that last inversion once.
* PS [14].y (259058124) selects the diffuse texture t28 over [1]
  (237580586). [14].z (1898331831) blends from [0] using t17.r.
  With both off, `mul r11.xyzw, r10.xyzw, CB0[0][2].xyzw` gives
  [1] times [2] (530277512, type 0 vector) as the base before weather
  and lighting. The old white swatch came from [3] (3272132913) on the
  emission path. Require the emission switch [15].z (200487307) off.
* With [16].y (2797540840) set, the PS multiplies v0.xy by [9].xy
  (1334899531), samples `r4.w` from `T6[16].yzwx` (1770825295,
  **red**) and writes `mul o0.w, r4.w, CB3[4][28].w`. Colour W does
  not supply opacity. t23 supplies normal data.

Only unoverridden zero-mask `wheel_emblem` slots with explicit switches,
unit tiling and BC4_UNORM manufacturer swatches (`mfr`, `mfr_model`,
`mfr_trimlevel`) use this path. The slot can also contain screw heads,
symbol sheets, aftermarket badges or the CH_1 default image. Preserve
the original rim swatch for blur and keep the sharp UVs separately.
The [wheel decal](forza-decal-re.md) receives sRGB colour and the
original BC4 blocks as BC3 alpha at mip zero. Its existing half-alpha
clip, gloss and lighting are DSF conversion choices. FH4 outputs opacity.
This does not reproduce the normal map, metallic shading or soft edges.

In `out/wheel-art/slots.json`, 340 of 759 stock players have a
`wheel_emblem` draw and 64 use this shader. Of those, three have
opacity off and one lacks the explicit scene mask. Of the remaining
60, 33 have eligible manufacturer masks (45 bindings, counting shared
rims once). `manufacturer.py` projected the selected triangles before
and after packing, checking the mip-zero alpha blocks byte for byte.
See `mfr.json` and `mfr0.jpg` through `mfr4.jpg`. A single DDS per
selected car costs 87,168 to 696,448 bytes before spool fitting.

On MAZ_RX7_97 the rim, rim2 and inner_rim still read ordinary paint
(240,240,240). The emblem's linear base (0.549585,0.556114,0.554256)
predicts sRGB (196,197,196) before BC3. The 532 triangles at exterior
LOD 1 sample a solid patch in `maz_badge_001_opac` (U 0.489–0.517,
V 0.553–0.575). At 2 and 3 two triangles sample the whole logo. The
packed exterior keeps the raised shape and the full entry replaces
a rectangle with the Mazda silhouette (`caps-final.jpg`).
The separate wheel_badge, hub and lug use `m_ch2normglossalphaemissive`
with [13].z (582772019) enabled, mixing colours via t17.r on v0.zw.
The layered finish remains unresolved (below). Of 22 players binding a non-default diffuse
texture on `carpaint_standard` wheels, 18 enable it and four select
the colour group. None of those bindings justify applying a texture
to the RX-7 rim.

## Standalone wheel_badge colours (#919, confirmed-static)

In the same archive, `m_ch2normglossalphaemissiveCarLightScenario.pc`
uses a second set of UVs. See `out/wheel-art/ch2.{vso,pso}.txt` and
`shader.log` for the disassembly and parameter bindings.

* VS input v4 is TEXCOORD1. `mad o0.zw, v4.xxxy, CB0[1][2].yyyw,
  CB0[1][2].xxxz` applies the mesh transform. Undo the reader's V flip
  before the PS multiplies v0.zw by [8].xy (2964886654, 3436818853).
* With [13].y (1870714593) off, PS lines 194–205 select constant [1]
  (237580586) instead of t28. The second colour B is [1] times [2]
  (530277512). With [13].z (582772019) on, the shader subtracts
  A = [0] (2434032491), then adds A back in a multiply-add weighted
  by r5.w. The sample `T7[17].yzwx` puts **red** in W (2837404023).
  The base in linear RGB is therefore A + (B − A) × t17.r.
* Require emission [14].y (200487307) and opacity [15].x (2680666280)
  off. The opacity branch at lines 861–868 leaves coverage at one before
  object fade, even for a zero colour weight.

The DSF decal PS already computes `texture.rgb * lerp(tint, 1, texture.a)`
for the wheel. Store B as sRGB, A/B as the linear tint and the BC4
blocks as BC3 alpha. Disable clipping in both passes. Restrict the path
to unequal colours in range with positive B and positive finite tiling.
Use the decal packer's block-aligned islands and wrapped borders at
source resolution, keeping the whole map if packing cannot save space.
Both wheel paths require complete power-of-two BC4_UNORM mip zero.
This recovers base colour only. DSF supplies the lighting and gloss.
The sharp draw uses its own coordinates and blur keeps the rim swatch.

The stock survey in `out/wheel-art/slots.json` covers 759 players.
621 have the CH2 shader on a wheel, 473 enable the blend somewhere.
For the exact unoverridden zero-mask `wheel_badge` slot, 48 players
use the opaque blend. HOT_RipRod_17 has equal endpoints. Exclude
wheel models with a separate `wheel_emblem*` material, including 15
of the other 47 players. On MAZ_RX7_97 the cap samples machine
scratches at twice UV1 (exterior U 0.817–1.085, V 1.397–1.665,
red 224–251 at vertices). Its B equals the CH1 emblem's base. Giving
both the same DSF lighting nearly erased the flat Mazda silhouette
in the full entry despite an unchanged cutout. Keep layered wheels
on their existing paths pending the two finishes' lighting evidence.

`out/wheel-ch2/solo.json` and `solo0.jpg` through `solo4.jpg` cover the
32 changed players and 48 bindings (shared wheels counted once).
44 use machine scratches at 2× and four use coarse roughness at
0.25× or 1.5×. The Mercedes stars on MER_190E_90 and MER_SL65AMG_09
are geometry. The same named material also covers fasteners on
FOR_DuallyHotRod_49 and a single exterior triangle on NAP_Railton_33.
The textures contain no manufacturer artwork. Separate hub, lug,
numbered badge slots and dummy wheels stay outside this rule.

At every triangle corner and centroid, all 412,672 neighbouring
bilinear taps preserved their mip-zero BC4 block and texel offset.
Across all 256 weights, maximum absolute linear RGB error after BC3
was 0.00876. Cropping reduced 21 maps. Each car adds one DDS of
2,848 to 1,392,768 bytes before spool fitting. On seven changed builds
and seven controls, `finalaudit.log` and `finalbudget.log` check the
sharp draws, unchanged speed discs and material counts. Only the rear
changes on SHE_CobraDaytona_65. All three MAZ_RX7_97 visual digests
match the build with the manufacturer cutouts alone.

## Manufacturer artwork on standard wheel paint (#919, confirmed-static)

In the 759-player survey (`out/wheel-art/slots.json`), 22 players have
a non-default t17 on `carpaint_standard` wheel draws. Replaying the
stock wheel models and merged parent and instance parameters gives
34 bindings with explicit zero scene masks and no override bundle.
Only 27 bindings on 18 cars enable [14].w. The other seven select
[14].y and have [14].w off (Civic Type R, NSX-R, NSX-R GT and Jesko).
Their BC4 opacity maps in t17 do not supply RGB.

Disassemble `carpaint_standardCarLightScenario.pc.{vso,pso}` from
`Shaders.zip` and match CBMP and TXMP as above. See
`out/wheel-art/chpaint.{vso,pso}.txt` and `cp.log`.

* VS line 370 applies the first mesh transform to TEXCOORD0 (v4)
  and writes o0.xy. Use the sharp wheel's UV0 with the reader's V
  inversion undone. The PS samples t17 (3165326196) at v0.xy with
  no extra tiling.
* PS lines 142–168 replace r7 and r1.w with t17.rgba and t17.a when
  [14].w is on. This supersedes the earlier t16.r sample, including
  the separate Ford opacity swatch. Require unique base colour and
  group off and [9].x = 1 so r6.rgb and r7.rgb both start at t17.rgb.
  The previous swatch (140,28,4) came from the disabled unique base.
* With [16].x (3780761211) on, lines 917–924 give
  `saturate((r1.w - 0.3) * 2.5)`. Line 2613 multiplies by object fade.
  This crosses half coverage at source alpha 0.5. Preserve the
  original alpha for filtering before the DSF wheel decal's half-alpha
  test in both depth and colour passes. DSF still supplies hard edges
  and lighting. This recovers the paint input before FH4 shading.

The first group uses `wheel_badge` and `detail` with manufacturer
swatches and DXGI 99 (BC7 sRGB, from TXCH encoding and colour profile).
Transcode to sRGB BC3 at source size. The manufacturer path requires
the opacity ramp. Aftermarket badges have a separate check below.
The existing blur swatch is unchanged. Reject nonfinite sharp UVs.
For the separate two-colour path, reject a nonzero A when the constant
B channel rounds to zero in the encoder's RGB565 representation.

`out/wheel-paint/lit.json`, `verified.json` and `projected.jpg` cover
the inputs and all selected levels. Five bindings on four players
pass. The Vantage GT12 has two triangles on each axle at levels 1–3.
The TR6 has 40, 20 and 20 on a shared wheel. The two 2017 Fiestas
have 16 at levels 1 and 2 only. Packed renders confirm the wings,
TR6 lettering and Ford ovals. The full Fiesta entry lacks those
triangles. Compression changes the half-alpha decision on 27 of
131,072 Aston texels, 36 of 262,144 Triumph texels and 14 of 32,768
Ford texels at mip zero. Each car adds one DDS of 43,648 to 348,288
bytes. In 12 paired builds all eight controls match, including the
1997 RX-7 cutout and 190E star. See `paired.log`, `rear.log`,
`audit.log` and `budget.log`.

## Aftermarket wheel artwork on standard paint (#919, confirmed-static)

The same shader selects t17 RGB independently of coverage. On
`FOR_FiestaSTRX43_15` both stock axles use `detail2` and [14].w.
The front binds `52_emblem_001_diff` with [16].x off. PS lines
917–924 move 1 into r1.w in this branch. Only 33,380 of 262,144
source texels pass a half-alpha test. Clipping the face would retain
just 9,878 of 69,328 pixels in a 320-square orthographic projection
of the first level using nearest samples. Use the opaque wheel badge
passes with unit RGB tint, so alpha affects neither colour nor depth.
The rear binds `52_badge_002_diff` with [16].x on. All 65,536 texels
pass the clip (alpha 253–255). Include the switch in binding equality.

Of the 14 active cars left after the manufacturer check, four have
BC7 sRGB in `_library/textures/amw_badges/swatches` on `detail2` or
`wheel_badge3`. All seven bindings have a zero scene mask, no override,
ordinary base, group off and type 2 float 1 at [9].x (1948413061).
Require these inputs and an explicit opacity switch. The other ten
cars use linear BC7 (F9, two Nismos, three Porsches), parts brands
(Nova), local symbols (Woody) or liveries (Agera and Pro2). The
linear manufacturer swatches are covered below.

In `out/wheel-amw`, see `summary.json`, `opacity.log`, `confirmed.jpg`,
`corners.log`, `paired.log` and `other.log`. The Fiesta front has
683/216/86 triangles at levels 1–3. Its rear and the Focus RS RX rear
have two each at all three levels. The Focus front stays plain.
The Viper FD and Maloo FD use `cos_badge_002_diff` on both axles,
two triangles each at levels 1 and 2 only. The packed full entry has
no Cosmis triangles. BC3 changes 14 of 131,072 mip-zero half-alpha
decisions on that swatch and none on the Ford badges. Packed UVs on
both sides match source UV0 rounded to binary16. All seven paired
controls and the speed-blur draws on all eleven cars match the baseline.

## Linear BC7 manufacturer cutouts (#919, confirmed-static)

In the 759-player survey, replay the 22 stock players with non-default
t17 bindings. Read TXCB metadata directly beside the pinned reader's
DDS. Of 34 bindings, 17 are DXGI 99, ten are 98 and seven are inactive
BC4. All ten linear bindings have TXCH transcoding 0 at +40, profile
0 at +48 and encoding 9 at +64. The 17 sRGB bindings differ at +48
(profile 1). The reader copies each compressed TXCB payload unchanged
after the 148-byte DX10 header. See `out/wheel-linear/source.json`.

In `carpaint_standard` the VS writes transformed UV0 at line 370.
The PS samples t17 at line 142 and copies the sample into r7 at
line 161. With [9].x = 1 the multiply at line 167 leaves RGB unchanged.
BC7_UNORM returns linear RGB. BC7_UNORM_SRGB already has sRGB storage.
DSF reads DDS caps bit 15 at 0xbc017e and sets D3DSAMP_SRGBTEXTURE
at 0xbc3b3c. For DXGI 98 encode the linear RGB bytes to sRGB once
before packing BC3. Keep DXGI 99 RGB and both formats' alpha unchanged
at the encoder input. The same [16].x ramp and DSF clip apply.

Two of the six linear cars use the existing manufacturer cutout path.
`nis_gtrlm_95` and `NIS_GTRLM_HE_95` bind the same `mfr_model`
`nismo_007_diff` on `detail`. Each shares a rim between axles with two
logo triangles at each of levels 1–3. The F9's `detail2` binds a
local symbol sheet, unlike the Fiesta's sRGB aftermarket badges.
Three Porsche variants bind a shared symbol sheet on `wheel_badge2`.
Their UV islands select lettering around the centre lock. Keep these
separate from the manufacturer rule (`source.jpg`, `axles.log`).

On 15,247 covered Nismo texels, decoding the resulting BC3 back to
linear RGB gives mean absolute channel error 0.01872 against t17.
Skipping the transfer gives 0.08758. The two encodes have identical
alpha and BC3 moves three of 32,768 mip-zero texels across the clip.
See `transfer.log` and `confirmed.jpg`. Each car adds one 43,648-byte DDS.

In the paired renders (`front.jpg`, `rear.jpg`), both axles show the
logo in exterior and neither shows it in full. Check the original
morphed rim along its outward axis at 10,100 barycentric samples over
the two triangles per level. At levels 1 and 2 the detail is in front
at every sample. At level 3 the rim covers every sample by 0.165 to
0.482 mm on both cars (`sourceDepth.log`). The packed full draw is
occluded before and after (`depth.log`). No geometry offset applied.

## Linear wheel symbol sheets (#919, confirmed-static)

Eight stock bindings on four of 759 players use linear BC7
`*_doortags_diff_*` under `symbols/swatches`. The Porsches bind a
shared library variant on `wheel_badge2`. The F9 binds its local
sheet on `detail2`. Keep the standard paint checks above, including
the explicit [16].x ramp. The Woody's embossed sRGB sheet and the
Fiesta's aftermarket `detail2` are separate inputs.

Read TEXCOORD0 as R16G16_UNORM and apply the first mesh transform
(VS line 370). This agrees with the reader after undoing its V flip
on all 21 draws. The PS samples that UV directly at line 142. SPMP
at 0xb0a maps hash 4027804077 to s12, with the same type 7 words
(1, 1, 4) on all eight bindings. Keep the original UV range. Porsche
V reaches 1.007947. On the actual triangles, wrap and clamp gave zero
different mip-zero coverage decisions under both point and bilinear
sampling in 864-square projections. F9 UVs stay inside the sheet.
The F9 front level 3 selects a different island from levels 1 and 2.
No atlas remap or extra tiling is needed.

| Source | Front triangles at levels 1/2/3 | Rear |
| --- | --- | --- |
| 911 GT3 RS and retail variant | 60/48/31 | 60/48/31 |
| Raymond | 72/43/0 | 72/43/0 |
| F9 | 12/12/12 | 23/19/0 |

The packed exterior shows both GT3 RS centre locks, the Raymond
rear and both F9 logos. At the Raymond front, the source layer clears
the rim by 0.079–0.137 mm. DSF rounds positions to 1/4096 m.
Only 199 of 12,679 ink pixels are visible in the packed crop, the
same 199 locations as on the old swatch (#984). In the full F9 front
crop 94,828 of 100,246 pass depth before and after. The source tyre
already hides part of the level-3 logo. Leave the geometry alone.

Each car adds one 348,288-byte DDS shared between axles. BC3 changes
50 of 262,144 half-alpha decisions for the Porsche sheet and 77 for
the F9 at mip zero. See `out/wheel-symbols` for `mapping.log`,
`sampling.log`, `tyres.log`, `check.log`, `packedDepth.log` and the
per-car paired renders. These are static checks of the standard
paint layer. The separate rectangular centre emblems use the shader below.

## Embossed wheel symbols (#919, confirmed-static)

In `ch1diffnormglossalphaemissiveCarLightScenario.pc`, VS line 370
applies the TEXCOORD0 mesh transform. The shaderbin CBMP at 0x794
and TXMP at 0xa6c give the following PS inputs.

* With [15].x (83425786) and [15].y (4285728127) off, lines 166–190
  select [1].rgb (4111874494) without t17 or the overlay. The
  [3] × [4] calculation at 206–208 belongs to the specular path.
  All ten bindings have the black t27 emission mask (2582529718,
  lines 855–870). Their t23 embossed normal maps affect lighting.
* [16].w (2797540840) enables t16.r (1770825295) at 877–881.
  Multiply UV0 by [10].xy (1334899531), unit on all ten. Line 2356
  writes the sample times object fade. The Dino's [1].w is zero
  but its letters still have coverage.

Use the existing DSF half-alpha wheel decal and lighting. Keep the
stock diffuse RGB, crop whole BC4 blocks into BC3 alpha and append
these materials after the existing wheel artwork. The 2016 ring
retains its original texture and material IDs. This recovers the
cutout, without reproducing the embossed normal or specular response.

Of 759 stock players, 54 bind this shader on `wheel_emblem` (77
bindings counting shared wheels once). Nine use embossed opacity
sheets (13 bindings). Seven match `*_symbols_embossed_opac_*` (ten
bindings). ALF_155_92 (one) and AUD_TypeD_39 (two) instead bind
`*_symbolsembossed_opac_*`. See `out/wheel-centres/reviewScope.log`
and the separate checks below.

Replaying R16G16_UNORM and the first transform matched all 34
axle/level draws on the seven matching players including both uses
of shared rims. At mip zero, sample positions must lie between the
first and last texel centres so bilinear filtering stays on the sheet.
The original #988 crops also required a one-texel expansion and a
BC4 border. See the mip comparison below for the revised bounds.
The smallest accepted margin was 6.07 texels on the 2016
Porsche sheets (512 × 256, maximum V 0.976284, `reviewMargins.log`).
The DeBerti Wrangler rear reaches
V 1.00896 at levels 1 and 2. Radical front level 2 reaches U 2.37152
and V −0.39788. Wrap and clamp disagree on 543 samples in its
448-square source projection. Both draws stayed on swatches in
#988. See the periodic sampling check below for the Radical.

| Stock player | Triangles per affected wheel at levels 1/2/3 | sRGB before BC3 | DDS bytes in #988 |
| --- | --- | --- | --- |
| 911 GT3 RS 2016 and retail, both axles | 2/2/2 | 220 grey | 43,648 |
| 911 GT3 RS 2012, both axles | 2/2/2 | 220 grey | 43,648 |
| Nomad, both axles | 80/32/32 | 20 grey | 43,648 |
| Dino Coupé, both axles | 28/24/8 | 180 grey | 174,208 |
| Radical RXC, front | 16/skipped/absent | 20 grey | 11,008 |

The stock builds use levels 1 and 3. Every ink sample passes depth
on the three Porsches. In the matched crops the Nomad tyre covers
798 ink samples per wheel at level 3. On the Dino 4,318 of 20,569
are behind other wheel surfaces at level 1, by 4.45–33.16 mm. The
source projections also show both occlusions. See `out/wheel-centres`
for `fresh.json`, `verifySrc.log`, `check.log`, `paired.log`,
`detail.log`, `audit.log`, `controls.log` and the six paired crops.

## Local symbolsembossed wheel masks (#919, confirmed-static)

All three local `*_symbolsembossed_opac_*` bindings use the same
CH1 shader branch above. Both [15] switches are off, t27 is black,
[10].xy is unity and [16].w enables t16.r. Both cars use 512 × 512
BC4_UNORM masks spanning 0–255. The Alfa's [1].rgb is linear
0.71569347 (sRGB 220), the Audi's 0.30498731 (150). The Audi's
zero [1].w does not zero the sampled opacity. R16G16_UNORM UV0
through the VS mesh transform matched the reader on all ten axle
and level combinations after undoing the V flip. No scene UV flags
were set. This evidence does not cover `symbolsembossed_diff` or
shared library sheets with the joined spelling.

On ALF_155_92 the original cropper would pack the two levels alone
or together as three regions in 256 × 512. The BC4
border fits at mip zero, but four of 48 triangles at **each** level
(4, 5, 18, 19) would read across the copied region at mip 3.
The box filters feeding the bilinear taps include nonzero source
texels beyond that border. Both spellings now follow the same
layout rule below. Either can emit a whole sheet when packing cannot
reduce its size. Before layout require half a texel of clearance on
each source axis at the smallest emitted mip, both before and after
binary16 packing. That also covers every finer mip and prevents an
unsafe draw from forcing a companion to use the whole sheet.
In #992, replaying all seven nonempty combinations of levels 1–3 on the
seven older players kept the same routes, UVs, IDs and packed
textures as #988 in all 49 cases (`out/wheel-compact/reviewPlanner.log`).

The Alfa keeps all 16,384 source blocks in BC3 alpha at mip zero,
with packed UV clearances of 21.5, 10.75, 5.375 and 2.6875 texels.

Only the Alfa changed in #992 among 759 players. Three rounded strips
replace solid swatches on each wheel. The lettering is in t23,
so this opacity change cannot recover it. There are 48 triangles
per wheel at levels 1 and 2, none at 3. In 704-square projections
all 9,275 covered samples per wheel pass depth at stock level 1.
At forced level 2, 9,221 pass on each wheel, with the same partial
occlusion as in the source. One shared 348,288-byte DDS and a
material per entry add 364,544 bytes to the car archive.

Leave both AUD_TypeD_39 axles on swatches. Their masks are
identical. U reaches 1.002635 at level 1 and 1.00178742 at 2 and 3,
outside by 1.5 and 1 texels respectively after packing. No nonempty
subset of the six draws crops safely. Wrap and clamp agree in the
sampled projections at mips 0–3 but diverge at source mip 4.
The left and right inscriptions differ. Depth alone passes on all
six draws. See `out/wheel-compact` for `inputs.log`, `shader.log`,
`source.log`, `foot.log`, `mips.log`, `edge.log`, `verifyWhole.log`,
`pairedWhole.log`, `auditWhole.log` and the matched wheel renders.

## Preserving embossed wheel cutouts through the mip chain (#919, confirmed-static)

The reference is the same DSF wheel material and BC3 encoder on
the complete opacity sheet. Compare the decoded emitted alpha at
the whole sheet's binary16 UVs against the cropped DDS at its own
binary16 UVs. Project each stock draw face-on into a 512-square
view spanning 500 pixels on its longest axis. Count fragments before
depth, once per source draw (a shared rim counts once), at levels
1 and 3. Apply the wheel material's 0.5 cutout to bilinear samples
at each mip. These are fixed-mip diagnostics. The offline physical
renderer samples nearest at mip zero, and runtime LOD was not measured.

| Stock player | Samples per mip | Old clip differences at mips 0 / 1 / 2 / 3 | Mip 3 footprints crossing a copied border | Clip differences among those | New DDS |
| --- | ---: | --- | ---: | ---: | --- |
| 911 GT3 RS 2016 and retail, each | 324,900 | 738 / 738 / 1,846 / 4,242 | 0 | 0 | 256 × 128 |
| 911 GT3 RS 2012 | 452,000 | 824 / 2,452 / 2,472 / 60,296 | 9,040 | 0 | 256 × 128 |
| Nomad | 40,133 | 129 / 262 / 528 / 8,611 | 43 | 0 | 512 × 64 |
| Dino Coupé | 11,275 | 16 / 19 / 39 / 458 | 16 | 0 | 512 × 512 |
| Radical RXC | 17,166 | 78 / 167 / 392 / 3,100 | 312 | 50 | 256 × 64 |
| Alfa 155 | 9,024 | 0 / 0 / 0 / 0 | 0 | 0 | 512 × 512 |

Border crossings count the box-filter support of the bilinear taps.
They alone do not predict changed coverage. On the 2016 Porsches the
old translation was (24, 8) modulo 32 source texels. Even holding the
packed sample positions fixed, the alpha palettes changed 1,688 cuts
at mip 2 per car. At mip zero all discrepancies disappeared when
rounding the UVs before translation. Rounding afterwards had moved
some vertices by up to 0.125 source texel across the six cars.

Use a single rectangle in the original sheet. Let s be the number
of source texels along one edge of the last mip's texel. With
`dds.dds_file` this is 8 for four mips, reduced if either dimension
would fall below 4. Expand the packed UV extrema by s/2 for the
bilinear taps and round outwards to blocks of 4s. Each such block
feeds a complete BC3 block at the last mip, so every 2 × 2 box
filter and every 4 × 4 alpha palette keeps its source neighbours.
Grow each axis to the next power of two, sliding the aligned origin
back if the rectangle would overrun the sheet. Subtract that origin
from the already rounded texel positions and divide by the new
dimensions. Subtraction reduces the magnitude on the same grid and
power-of-two scaling preserves the binary16 positions.

All sampled cutouts now match, including midpoint blends between
adjacent mips and the alternate levels 2 and 3. All 108 accepted
draws over 63 level combinations on nine cars match the whole sheet's
packed coordinates up to translation and have byte-identical BC3
blocks throughout the rectangle at every mip. The stock Dino DDS
grows by 174,080 bytes and the Radical by 10,880. No other cost in
texture bytes. See `out/wheel-mips` for `samples.log`, `border.log`,
`newSamples.log`, `packed.log`, `paired.log` and `mip3.jpg`.

## Repeated wheel opacity masks (#919, confirmed-static)

In `ch1diffnormglossalphaemissive` and `m_ch1normglossalphaemissive`
the six PC passes each read t16 with physical **s1** in space 0.
The first index identifies the descriptor range. The bracketed
index is the register. CarLightScenario uses `T6[16]` with `S1[1]`
(CH1 PS lines 53, 68, 879). CarShadowDepth uses `T0[16]` with
`S0[1]`. CarDebugLighting, CarLOD15, SimpleCar and WheelBlur also
use s1. All twelve RTS0 headers have zero static samplers.

The stripped declaration alone gives no address mode. The three
Steam DXBC reflection tables at 0x56742A0, 0x56807D0 and 0x5688760
name s1 `g_samplerLinearWrap` alongside s0 LinearClamp, s3
BilinearClamp and s5 SpecCube (also in `fh4-glass.md`). Both shader
bundles map opacity hash 1770825295 to t16. SPMP at 0xbfc maps the
first shader's three material sampler parameters to s12–14. At
0xc0c the second maps four to s12–15. The stock type 7 records
match those slots. Neither material overrides s1. DSF's generated
FORZA_Decal_Full, LOD1 and Depth GPPM records for g_texDiffuseMap
all set address U/V to 0 (wrap) and min/mag/mip filters to 1
(linear). See `decal_shaders._parameters` and `lamp_shaders._ss_recs`.

For each triangle subtract the integer tile of its first corner
from **all three** corners. Require the coarsest mip's half-texel
clearance on both axes before and after binary16 packing, in the
same tile. Reject the draw if any triangle fails. Translate the
packed coordinates before applying the aligned crop above. A
negative UV near zero can lose precision when moved to positive
coordinates. If the final mapping cannot round-trip through binary16
exactly, use the original sheet and UVs with DSF's wrap sampler.

Of 759 players only rad_rxc_15 gains a draw, front level 2. The
normal level 1 + 3 build is unchanged. Both sides have the same
16 triangles, transformed UVs and BC4 mask. Fourteen triangles use
tile (0, 0) for RADICAL SPORTSCARS. The other two use (2, −1)
on the back of the rim. A 256 × 256 crop from (0, 128) preserves
all packed gradients and BC3 blocks. The last mip has 0.830078125
texel clearance. Against a repeating full-sheet reference, 21,819
projected fragments per side had zero cutout differences at four
mips and three halfway blends. In the packed 640-square wheel
renders 9,047 of 9,639 samples per side pass depth face-on. The
two repeated triangles are hidden from outside. They account for
131 visible samples per side in the reverse view, matching the
full-sheet trial. Forcing level 2 adds an 87,168-byte DDS and
102,400 archive bytes.

AUD_TypeD_39 crosses a tile boundary on 5/108 left triangles at
level 1 and 2/18 at levels 2 and 3 per axle. Its right model
selects RECHTE-SEITE with the opposite arrow. Reusing the left
draw would put LINKE-SEITE on both sides. JEE_DebertiWrangler_13
shares its rear mesh across sides but two triangles cross the
boundary at both levels. Quantizing positions in the 448-square
projection also gives 2,498/2,510 depth ties at levels 1/2.
Both remain excluded. See `out/wheel-address` for `passes.log`,
`second.log`, `bindings.log`, `both.log`, `compare.log`, `depth.log`,
`survey.log`, `packedSamples.log`, `actual.log` and `controls.log`.

## Wheel cutout clearance on DSF's 1/4096 m position grid (#984, confirmed-static, confirmed-runtime)

DSF encodes wheel vertex positions as `int16 / 4096 m` (`0.244140625 mm` per
step; `forza2dsf/materials.py`, `vertices.py`). Zero vanilla SSIC or exterior
MACOs set `rs_zbias`, `rs_zslopebias`, or `rs_zfunc`, and `Driver.exe` at
`0x00BBC420` does not restore `rs_zbias` or `rs_zslopebias`
(`forza-decal-re.md`, §2.1). Across 114 vanilla four-wheeled vehicles with
`Chassis` wheel centre caps, overlapping caps clear the rim purely in quantized
`int16` coordinates (`>= 1` step, median 42 steps).

When an FH4 cutout wheel emblem clears the underlying rim by less than one grid
step in source space (`0.062–0.197 mm`), fractional rounding phase—which differs
between staggered front and rear axles because tyre fit shifts `x`—can round
emblem vertices behind or coplanar with the rim. On `POR_Raymond_17`, the front
LOD 1 `wheel_badge2` centre-lock lettering clears the rim bevel by
`0.070–0.137 mm` in source but falls behind (`-0.143 mm`) on the grid, losing
98.4% of its ink, while the wider rear axle clears. On `MER_AMGGTR_17`, the rear
LOD 1 `AMG` rim-lip lettering clears by `+0.062 mm` in source but ties at
`0.000 mm` on the grid.

In `fh4_emblems._clear_grid`, for each planned cutout `Emblem` subsection
(`clip >= 0`), transform front-facing emblem triangles and front-facing non-tyre
rim triangles of the same wheel section and LOD through that section's
`wheel_point(p, fit)`. For every pair whose exact 2D overlap `P = T_E ∩ T_R` in
`(y, z)` has strictly positive source clearance (`min_P (x_E - x_R) > 0`,
preserving genuine source occlusion and 3D rim intersections), clip `P` against
the quantized overlap `T_{E,q} ∩ T_{R,q}` and `x_{E,q} - x_{R,q} <= 0`, and
require wrapped mip-zero packed alpha `>= 128` (`FORZA_Decal`'s
`clip(t.a - 0.5)`). Over all such alpha-bearing overlaps, the minimum integer
quantum shift that restores strict positive clearance on the grid is
`steps = floor(max(0, -min_gq + 1e-12) * 4096) + 1`. Affected vertices are
appended as fresh entries in the section's vertex pool at
`qx = rint(x_dsf * 4096) + steps`, leaving shared rim vertices untouched and
advancing odd and even `.5` half-ticks by exact `+steps` under round-half-to-even
(both NumPy `np.rint` and C++ `_accel` `std::nearbyint`).

Across all 759 stock FH4 players (0 errors; 4,484 wheel overlay draws; 319
planned draws across 80 cars: 201 cutout draws on 52 cars and 118 opaque cap
draws on 29 cars), exactly **8 cars** require a shift, all by `+1/4096 m`
(`+0.244 mm`), and all drop to `0` remaining steps afterwards:

| Car | Axle & LOD | Slot | Tris | Source issue | Shift |
| --- | --- | --- | ---: | --- | ---: |
| `POR_Raymond_17` | front L1 | `wheel_badge2` | 72 | bevel inversion (`0.070–0.137 mm` -> `-0.143 mm`) | `+1` |
| `MER_AMGGTR_17` | rear L1 | `wheel_emblem` | 12 | flat-lip tie (`+0.062 mm` -> `0.000 mm`) | `+1` |
| `MER_AMGGTR_RETAIL_17` | rear L1 | `wheel_emblem` | 12 | flat-lip tie (`+0.062 mm` -> `0.000 mm`) | `+1` |
| `NIS_GTR_17` | rear L1 | `wheel_emblem` | 2 | bevel inversion (`0.068–0.197 mm` -> `-0.213 mm`) | `+1` |
| `NIS_GTR_RETAIL_17` | rear L1 | `wheel_emblem` | 2 | bevel inversion (`0.068–0.197 mm` -> `-0.213 mm`) | `+1` |
| `VW_Type2_63` | front+rear L2/L3 | `wheel_emblem` | 40/20 | hubcap dome inversion | `+1` |
| `VW_Type2_HE_63` | rear L2/L3 | `wheel_emblem` | 40/20 | hubcap dome inversion | `+1` |
| `MAZ_MX5_05` | front+rear L3 | `wheel_emblem` | 20 | bevel inversion | `+1` |

The other 751 FH4 players (including 44 other cutout cars, 29 opaque cap cars,
and both handed-spinner cars) and all FM4/FH1 disc ports are unchanged. 374
unplanned swatch-only wheel overlays across 166 FH4 cars also have sub-grid
clearance; those stay unshifted until `#919` decodes their shader branches.

Paired builds against `d563dd9e` on four affected cars (`POR_Raymond_17`,
`MER_AMGGTR_17`, `NIS_GTR_17`, `VW_Type2_63`) and two controls
(`POR_911GT3RS_16`, `MAZ_RX7_97`) confirmed byte-identical VEHC visual digests
on both controls, changes confined to kind 2 (`POR_Raymond_17`, `MER_AMGGTR_17`,
`NIS_GTR_17`) or kind 0 (`VW_Type2_63`), exact `+0.2441 mm` decal shifts on the
affected axle only, and packed speed-blur discs remaining strictly in front by
`1.221–12.695 mm` (`5.0–52.0` grid steps). Paired headless VM runs
(`vm2-20261225-165005` before vs `vm2-20261225-165334` after, `crashed=False`,
views `wheel`, `wheels`, `wheel+mph60`) confirmed the `POR_Raymond_17` front
centre-lock lettering and `MER_AMGGTR_17` rear `AMG` lip lettering render
cleanly in game with intact 60 mph speed blur.

## Colour-group paint cutouts, `badge_simplemetal` and `badge_ch1difnormglossao` (#919, confirmed-static)

Disassembling the three `CarLightScenario.pc.{vso,pso}` programs in
`media/_library/Shaders.zip` and matching CBMP/TXMP blobs gives three further
unoverridden zero-mask wheel artwork paths on stock badge/detail slots
(`wheel_emblem`, `wheel_badge`, `wheel_badge2`, `wheel_badge3`, `detail`,
`detail2`), all reading transformed UV0 (`VS mad o0.xy, v4.xyxx, CB0[1][1].ywyy,
CB0[1][1].xzxx`; undo the reader's V flip once):

1. **`carpaint_standard` `[14].y` (`ColorGroupSwitchBool`, hash `2013285020`)
   wheel cutouts (`PaintCutout`).**
   * PS lines 144–168: with `[14].x` (`2518010538`, `UniqueBaseTextureSwitchBool`),
     `[14].z` (`3494355569`, `UseDiffuseAlphaBool`), `[14].w` (`1902750849`,
     `CH1DiffuseTextureSwitchBool`) and `[15].x` (`3789039613`,
     `UniqueBaseColorSwitchBool`) all `False`, `[14].y` `True` and `[9].x`
     (`1948413061`, type 2) `= 1.0`, the base linear RGB is `CB0[0][1]`
     (`PaintColorGroupColorParam`, hash `1352962`, type 1) and `r1.w` is sampled
     from `T7[16].r` (`3719701651`, DXGI 80 `BC4_UNORM`).
   * PS lines 917–924 and 2613: with `[16].x` (`3780761211`, `CH1AlphaSwitchBool`)
     `True`, coverage is `saturate((r1.w - 0.3) * 2.5)`, crossing `0.5` at
     `t16.r = 0.5` (matching DSF `FORZA_Decal` `clip(t.a - 0.5)`). Pack
     `linear_to_srgb(CB0[0][1].rgb)` with the authored mip-0 BC4 blocks into sRGB
     BC3 (`_pack`).
   * Across all 759 stock players (58 `[14].y=True` wheel bindings on 25 cars;
     54 are solid paint with `[16].x=False` and `[9].x=0.3`), exactly **4 cars
     (4 bindings)** match with `MANUFACTURER` BC4 masks: `HON_CivicTypeR_07`
     (`wheel_emblem`, red `(199, 0, 0)`), `HON_NSXR_05` (`wheel_badge`),
     `HON_NSXRGT_05` (`wheel_badge`), and `KOE_Jesko_20` (`wheel_badge3`, silver
     `(220, 220, 220)`).

2. **`badge_simplemetal` wheel cutouts (`BadgeMetal`).**
   * PS lines 128–136: explicit bool `[5].x` (`2560295535`) selects metallic F0
     `CB0[0][1].rgb * CB0[0][2].rgb` (`237580586` type 1 × `530277512` type 0,
     diffuse `0`) when `True`, or dielectric diffuse `CB0[0][0].rgb` (`4111874494`
     type 1, F0 `0.04`) when `False`.
   * PS lines 699–700, 772–774 and 2246: samples `T10[21].w` (`4192733069`,
     DXGI 28 `R8G8B8A8_UNORM` normal alpha) at `v0.xy * CB0[0][3].xy`
     (`2485952580`, require unit `(1, 1)`) when `[5].z` (`2797540840`) is `True`,
     writing `o0.w = r11.x * CB3[4][28].w`. Pack constant `linear_to_srgb(rgb)`
     with mip-0 `t21.a` into sRGB BC3.
   * Across all 759 stock players (100 bindings on 73 cars; 25 use `amw_badges`),
     **58 cars (75 bindings)** use `MANUFACTURER` DXGI 28 normal maps (all on the
     six badge/detail slots, including `POR_Raymond_17`'s `RS` centre cap).

3. **`badge_ch1difnormglossao` wheel badges (`BadgeDiffuse`).**
   * PS lines 132–154: with `[9].x` (`83425786`) `True` and `[9].y` (`259058124`)
     `False`, samples `T5[16]` (`2165207588`, DXGI 99 `BC7_UNORM_SRGB` or DXGI 98
     `BC7_UNORM`, under `MANUFACTURER`) at `v0.xy * CB0[0][4].xy` (`1972415244`,
     require `(1, 1)`), clamping linear `t16.rgb` to `[0.02, 0.75]`. Line 150
     always computes `f0_hi = CB0[0][2] * CB0[0][3]` (`237580586` type 1 ×
     `530277512` type 0). When `[9].z` (`1898331831`) is `True`, lines 152–153
     blend `F0 = lerp(CB0[0][1], f0_hi, t16.a)` (`2434032491` type 0); when
     `[9].z` is `False`, `F0 = f0_hi`. Lines 1716–1727 scale diffuse by `1 - F0`
     and add Fresnel `F0` at normal incidence, giving total normal-incidence
     linear reflectance `R_fh4 = diff_lin * (1 - F0) + F0`. Because DSF's
     `FORZA_Decal` (`decal_shaders.py`, `wheel_emblem` `FresnelIndex = 1.65`,
     `f0_dsf = ((1.65 - 1) / (1.65 + 1))^2 ≈ 0.06016`) outputs
     `R_dsf(A) = A * (1 - f0_dsf) + f0_dsf`, solving `R_dsf(A) = R_fh4` recovers
     `A = clip((R_fh4 - f0_dsf) / (1 - f0_dsf), 0, 1)` before sRGB encoding.
     This handles both normal (`CB0[0][1]` metal, `f0_hi` dielectric) and
     inverted (`MER_ProjectEAT_17`, `POR_356ACoupe_59`: `CB0[0][1] = 0.04`
     dielectric, `f0_hi` chrome/gold) endpoint layouts, as well as
     dielectric-both-ends badges that use `t16.a` solely for gloss variation
     (`HON_CivicTypeR_97`, `SUB_WRXSTi_08`, `HON_CivicRS_74`), without lifting
     dark dielectrics (`diff_lin = 0.02`, `F0 = 0.04` -> `A = 0`).
   * PS lines 717–718, 797–809 and 2283: when `[10].z` (`2797540840`) is `True`,
     opacity is `T12[23].w` (`4192733069`, DXGI 28 `R8G8B8A8_UNORM` under
     `MANUFACTURER`) at `v0.xy * CB0[0][5].zw` (`2485952580`, require `(1, 1)`),
     bilinearly resized to `t16`'s dimensions if they differ (`AST_Vantage_18`:
     `1024×1024` vs `512×512`). When `[10].z` is `False`, line 808 forces opacity
     to `1.0`, routed as an opaque `wheel_badge` (`clip = -1.0`, alpha `255`).
   * Across all 759 stock players (145 bindings on 112 cars), **45 cars
     (58 bindings)** match on the six badge/detail slots (all 58 pass `COLOUR` /
     `MULTIPLIER` / `FIRST` type and `[0, 1]` bounds checks: 50 with `[9].z=True,
     [10].z=True`, 6 with `[9].z=False, [10].z=True`, 1 with `[9].z=True,
     [10].z=False` on `CHE_CamaroZ28_79`, and 1 with `[9].z=False, [10].z=False`
     on `HEN_VenomGT_12`). Non-badge slots (`POR_911Turbo_82` `valve_stem`,
     `ALF_Giulia_16` / `ALF_Giulia_HE_16` `alf_badges_013`, `JAG_XFRS_15` `rim3`,
     `LAM_DiabloSV_97` `wheel_emblem_002`), missing `t16` (`FOR_MustangGT390_68`),
     `[9].x=False` constant-diffuse bindings and `amw_badges` remain excluded.

In `fh4_emblems.plan`, `(PaintCutout, BadgeMetal, BadgeDiffuse)` are appended
after `Embossed` in `order`, preserving existing `wheel_emblem.0` /
`wheel_badge.0` UIDs on all 7 overlapping cars (`ARI_Nomad_16`,
`EAE_Speedster_12`, `HON_CivicRS_74`, `NIS_GTRLM_HE_95`, `POR_Raymond_17`,
`VW_KarmannGhia_67`, `nis_gtrlm_95`). All new cutout draws inherit `#984`
`_clear_grid`. In total **107 stock players (137 bindings, 0 packing errors,
DDS 21,888–1,392,768 bytes)** gain wheel badges/cutouts.

Paired 9-car builds (`out/verify-919`, `port_car.run_lint` `0 problem(s)` on
all 18 archives; before at `273d9478`, after on `fix/fh4-wheel-badges-919`)
confirmed:
* Controls `MAZ_RX7_97` and `MER_AMGGTR_17`: byte-identical VEHC visual digests
  across kinds 0, 1 and 2 (`+0 B`).
* Targets `HON_CivicTypeR_07` (`+364,544 B`), `POR_Raymond_17` (`+188,416 B`),
  `JAG_IPACE_18` (`+364,544 B`), `for_superdeluxewoody_46` (`+364,544 B`),
  `MER_ProjectEAT_17` (`+364,544 B`), `POR_356ACoupe_59` (`+364,544 B`) and
  `HON_CivicTypeR_97` (`+364,544 B`): changes confined strictly to kinds 0 and 2
  (kind 1 interior byte-identical).
* Close-up physical wheel renders (`out/rc/wheel-badges-919/wheel-badges-before-after.jpg`)
  confirm the Honda red H cutout, Porsche `RS` cap alongside the preserved `#984`
  centre-lock ring, Jaguar silver-metallic/red growler badge, Ford hubcap script,
  Mercedes-Benz chrome star (inverted F0 endpoints), Porsche 356A gold/crimson
  crest (inverted F0 endpoints), and 1997 Civic Type R red H (dielectric `t16.a = 0`).

## Wheel CLC and constant CH1 badges (#919, confirmed-static)

Disassembled the Steam `media/_library/Shaders.zip` DXBC with
`d3dcompiler_47.dll` (`tools/re/gpch.py`, `disassemble`). The register numbers
below are `CB0[0]` in each `CarLightScenario.pc.pso`. Match them to material
hashes through the corresponding `.shaderbin` CBMP byte offsets and TXMP
texture registers. Both vertex shaders pass transformed UV0 to `v0.xy`
(line 363). Only unit tiling is handled for the active scaled samples.

* `badge_ch1difnormglossao` (CBMP at `0x704`, TXMP at `0x8d4`), PS
  132–154. With `[9].x` (83425786) off, `mov r5.yzw, CB0[0][0].xxyz`
  supplies linear diffuse D directly. Offset 0 is **4111874494**
  (`0xf51639be`, `DiffuseColorGroupColorParam`). The 0.02–0.75 clamp
  belongs only to the other branch. The lerp weight w is `t17.r`
  (2837404023) at `v0.xy * [4].zw` (1711498804). This is BC4 or
  sRGB-decoded red on the BC7 aftermarket artwork, e.g. `AST_Vulcan_HE_16`.
  With `[9].y` off, F0 is `lerp([1], [2] * [3], w)` when `[9].z` is set
  and `[2] * [3]` otherwise. As on the mapped path, `[10].z` selects raw
  `t23.a` or opaque (717–718, 797–809).
* `badge_clc_diffusemetallerpch1masknorm` (CBMP at `0x858`, TXMP at
  `0x9bc`), PS 134–149. With `[7].x` (94634471) set, use
  `C = min(t17.rgb, 0.75)` and `w = t17.a` (2165207588, unscaled UV0).
  Otherwise C is `[0]` (1661209993) and w is `t16.r` (70589296) at
  `v0.xy * [4].xy` (734603102). With `[7].y` (145932671) off, force w to 1.
  The shader computes `D = C * w` and `F0 = lerp([1], [2], w)`
  (530277512 and 2434032491 respectively). PS 706–707 and 768–773
  give coverage `saturate((t22.a - 0.3) * 2.5)` with `[7].z`
  (3417561480) set, otherwise 1. The normal map (4192733069) uses
  `[4].zw` (2485952580). BC5_UNORM has only RG, so D3D supplies alpha 1.

Both paths use the #1125 normal-incidence inversion above. In particular
`FOR_MustangGT_18` has D near 0.007 and F0 from 0.04 to zero. Both
endpoints fall below the DSF decal's minimum reflectance, so the decal
albedo clips to black and the normal alpha supplies the silhouette.
The new routes follow existing emblem IDs, including on wheels that carry
both a cap and a separate emblem. Blur keeps sampling the wheel swatch.

Two passes over 759 stock player scenes (stock axle, rim and tyre selection,
one binding per selected model material, counting a common rim once) give
the following new routes. Previously all these bindings fell back to swatches.

| Program | Candidates | Routed | Cars routed | Cutout | Opaque |
| --- | ---: | ---: | ---: | ---: | ---: |
| CLC | 280 | 274 | 141 | 214 | 60 |
| CH1 constant | 82 | 80 | 50 | 79 | 1 |

The two sets of cars are disjoint and no existing badge binding changed type.
Of the 274 CLC bindings, 215 use mapped colour and 59 use a constant.
All 100 distinct new inputs across both programs packed successfully,
with 43,648–1,392,768 bytes per DDS before spool budgeting.
CLC on `BMW_Z4_19` rim3 and `ITA_Zerouno_18` badge lies outside the six
supported slots. `MCL_650SSpider_14` detail lacks the zero paint mask.
Constant CH1 on `PON_Firebird_68` and `PON_GTOJudge_69` has `[9].y` set,
which replaces `[2]` with a separate `t26` specular texture.

## Wheel paint on shared solid cells (#1240, confirmed-static)

`fh4/sheets.py:Sheets.solid` interns RGB and repeats the same UV at every
vertex. The UV rasterizer assigns the degenerate triangles to that centre
texel. Whichever scale group draws last then controls every technique at
that RGB. For example, the DBS rim and hub share (240, 240, 240) and the
911 GT3 RS rim and rim2 share (232, 232, 235).

Resolve point swatches on the decoded scene atlas per subsection, applying
the existing `wheel_paint_scale` in linear light and keeping alpha. This
puts the scale before final swatch deduplication and feeds the same colours
to sharp and blur. Rim uses 0.65 and hub and rim2 use 1.0 under the existing
wheel technique mapping (see “Rim brightness” in `wheels.md`). This fixes
which draw gets each scale. The FH1/FM4 wheel texture rasterizer, chrome
constants and the choice of technique factors stay as before.

Replaying the old descending triangle-count priority over all selected
sharp wheel LODs, with the shared rear rotor contributing only new cells,
gives 6,350 changed RGB bindings on 754 of 759 players. These include
4,378 wheel bindings (748 cars) and 1,972 brake bindings (351 cars).
Of the 753 changed `rim` technique bindings (406 cars), 326 on 182 cars
previously took 1.0, 346 took 0.4 and 81 took 0.0. The count includes
`wheel_emblem` slots mapped to `rim` for blur. This is a material survey.
An individual build can select fewer LODs, and a sharp badge can cover
the swatch. The union of badge and scale changes covers 755 players.

Paired host-free fleet builds at `d12e7c03` and with the change applied
passed archive lint on all ten chunks. Kind 1 visual digests matched.
Kinds 0 and 2 changed on all five. Measured packed wheel texels at
exterior triangle centroids and inspected matched physical close-ups
(`out/rc/919`).

| Car | Chunk delta | Result |
| --- | ---: | --- |
| HON_CivicTypeR_18 | +364,544 B | Silver H on the red cap |
| FOR_MustangGT_18 | +368,640 B | Black cutout, still no pony relief |
| AST_DBS_09 | +192,512 B | Wings replace the blue rectangle. Rim linear Y 0.855 to 0.563, hub stays 0.855 |
| POR_911GT3RS_16 | 0 B | Rim stays 0.517 in this LOD selection, rim2 recovers from 0.517 to 0.796 |
| MAZ_MX5_16 | 0 B | Badge and lugs regain white. The shared rotor colour stays scaled |

The FH1 `BMW_M3E30_91` chunk and merged archive and the FM4
`BMW_X6M_10` chunk matched byte for byte.

## Specular mapping and `#796` blockers (confirmed-static)

The DSF vehicle pixel shaders targeted by FH4 ports (`tools/re/gpch.py dis 133 155
159 161 104 124`, `forza-materials.md`, "Specular units") all use Phong highlights
against ClearDay `s_LightSpecularColour` (`D_spec = 38.66621` vs directional sun
`D_sun = 2.91273`, ratio `D_sun / D_spec = 0.07533`):

- `GPCH 133` / `GPCH 159` (`Chassis` / `Chassis_LOD1`): `0.03 * tex.a * (R·V)^24`
  where linear DXT5 `tex.a` currently uses `CHASSIS_ALPHA_LUM = 45,
  CHASSIS_ALPHA_GAIN = 0.55` (`TODO(fit, #796)`).
- `GPCH 161` / `GPCH 155` (`Lights` / `Lights_LOD1`, cloned by `GlossMaterial`):
  unmasked `g_hSpecularIntensity * (R·V)^g_hSpecularPower`.
- `GPCH 104` / `GPCH 124` (`GLOBAL_Tyre_LOD1` / `GLOBAL_Wheel_Blur_LOD1`):
  `tex.g * (R·V)^g_hSpecularPower` (sRGB-decoded linear `tex.g`).

PR 1 of `#796` linearises `SpecularColor` in `forza_materials.gloss_params()`
matching FH1 `0x82c44740` / FM4 `0x8285cfd0`. FH4 `wheel_emblem` decals
(`decals.spec("wheel_emblem", {})`) and other empty-parameter callers use the
default white `(1, 1, 1)` `SpecularColor` and are invariant (`linear(1.0) = 1.0`).

Deriving the full FH4 PBR rim and trim specular conversion onto DSF's Phong
parameters remains blocked under `#796`: FH4's PC `CarLightScenario` PBR shaders
(`carpaint_standard`, `m_ch1normglossalphaemissive`, `m_ch2normglossalphaemissive`,
`ch1diffnormglossalphaemissive`, `badge_simplemetal`, `badge_ch1difnormglossao`)
evaluate GGX microfacet specular using runtime scene constant-buffer values
**`CB2[3][107]` (`GGXRemapping`)** and **`CB2[3][1145].w`**. Closing FH4 PBR
rim/trim specular requires a PC RenderDoc frame capture logging those `CB2`
constants alongside the Xbox `c42` / tone-map exposure log needed for
`GLOSS_SPECULAR_SCALE` and `CHASSIS_ALPHA_LUM`/`CHASSIS_ALPHA_GAIN`.

## Driving and SLOD base colours (#1238, #1241, #919, confirmed-static)

Read the CBMP and TXMP blobs of each `<name>/<name>.shaderbin` in
`media/_library/Shaders.zip`. In both blobs the u16 count precedes
22-byte records. The u32 hash and u16 byte offset or texture slot are
the first six bytes. Disassemble each matching
`<name>CarLightScenario.pc.pso` (also `.vso` for the UV paths) with
`d3dcompiler_47.dll` via `tools/re/gpch.py`. Brackets below index
CB0[0] in float4s. The local dumps and binding reader are in
`out/*.pso`, `out/*.vso`, `out/disasm.py` and `out/cb.py`.

### Metal and fabric swatches

The metal programs below share [0] 2434032491 (A), [1] 237580586
(constant tint) and [2] 530277512 (multiplier). The first switch
selects texture RGB 1284940182 over [1]. The second enables interpolation
from A using the red channel of 2837404023. The result is F0, with
zero diffuse. For example the dual-metal PS lines 145–155 select
t18 or [1] into r4.yzw, then execute

```text
mul r6.xyz, r4.yzwy, CB0[0][2].xyzx
sample r2.w, r3.xyxx, T4[16].yzwx, S1[1]
if_nz r5.z
  mad r3.xyz, r4.yzwy, CB0[0][2].xyzx, -CB0[0][0].xyzx
  mad r6.xyz, r2.wwww, r3.xyzx, CB0[0][0].xyzx
endif
```

| Shader | First CBMP / TXMP | Switches | Tint / mask | PS lines |
| --- | --- | --- | --- | --- |
| m_ch2normglossalphaemissive | 0x766 / 0xa56 | [13].yz | t28 / t17 | 194–205 |
| int_m_ch2normglossalphaemissive | 0x7c6 / 0x9ee | [8].yz | t21 / t18 | 153–163 |
| int_ch2_dualmetal_rtintmap | 0x74e / 0x8c6 | [6].yz | t18 / t16 | 145–155 |
| int_m_ch1normglossalphaemissive | 0x7c6 / 0xa5e | [10].yz | t21 / t17 | 152–164 |

CH2 switch hashes are 1870714593 and 582772019. CH1 uses 259058124
and 1898331831. In the last row [3] 3272132913 is emission, so the
old generic swatch could return white without reporting an unresolved
slot. Preserve that CH1 colour on driving lamps when [11].w 200487307
is on, including the MX-5's orange indicators. PS 189–213 multiplies
emission by the indexed light controller. The unlit SLOD chassis
palette has no such controller, so it takes the base F0 even there.
As in the caliper swatches, collapse each enabled map to one
linear texel by area averaging before evaluating the expression.
This loses spatial variation and correlations between maps. The
previously decoded SLOD exterior metal keeps its existing constant
endpoint. For `ext_simplemetal` (first CBMP 0x646) line 158 is simply
`mul r7.xyzw, CB0[0][0].xyzw, CB0[0][1].xyzw` (237580586 × 2475239088).

Both fabric shaders use [0] 520862240. In `fabric_alcantara` (0x65e /
0x6ce) PS 114–120 reads CH2 × [1].xy (2035803067), t16 3557266243.
The fibre terms are saturate(base + 0.106715 × (R + 0.6 × G)) and
saturate(base + R). In `fabric_suede_custom` (0x6a6 / 0x75a) PS
110–121 [4].x 3039418349 selects weight t16.r 2722134177 at CH2 ×
[1].xy 3808268795 or 1. The two terms are weight × base and
saturate(weight × (base + 0.1)). The solid DSF swatch retains the
base before fibre, normal and view dependence. For the Mustang's
1,846-triangle steering wheel, 0.006995411 per channel predicts sRGB 20.

### Opaque maps and symbols

VS lines 354–361 for all three programs apply the TEXCOORD0 transform
with `mad o0.xy, vN.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx`. Undo the
reader's V flip before PS tiling. Use the same normal-incidence
`D × (1 − F0) + F0` encoding as [the SLOD palette](fh4-forzavista.md).

* `int_ch1diffusemap` (0x676 / 0x6fe), PS 109–120 and 136–138.
  Sample t16 82358208 at UV × [1].xy 4135425886. [3].x 2560295535
  selects metal (D = 0, F0 = RGB × [0]) or dielectric
  (D = clamp(RGB, 0.02, 0.75), F0 = [0]). [0] is 2475239088.
  [3].z 2797540840 off forces coverage to 1. The Mustang's LOD0
  engine bay selects the 512-square linear BC7 long_v6_fi_diff and
  dielectric F0 0.005. The M4 selects long_v8_fi_t_diff.
* `undercarriage` (0x616 / 0x686), PS 126–128 and 630–636.
  RGB = t16 2165207588, w = t17.r 2837404023, both at UV without
  extra tiling. D = clamp(RGB, 0.02, 0.8). Lines 631–632 use
  **unclamped** RGB in B = lerp([0], RGB × [1], w), hashes
  2434032491 and 530277512. Lines 633–636 use
  F0 = lerp(B, 0.04, lerp([2].x, [2].y, w)), hashes 3118343840
  and 1391041955. The Mustang binds BC7 sRGB and BC4 UNORM.
* `int_symbols` (0x5e6 / 0x6c6), PS 107–132, 1046–1047 and 1586.
  Sample t16 2165207588 at UV × [3].xy 1972415244. [6].x 623365166
  selects [0] 3877557170 over clamp(RGB, 0.02, 0.75). [2] 530277512
  is F0. [6].y 4285001346 chooses texture versus [1] for emission.
  [6].z 3154614827 enables a lerp towards that emission input with
  the indexed controller. Use the unlit endpoint (controller zero).
  `mul o0.w, r3.w, CB3[4][28].w` retains t16.a on both colour paths.
  Thus the Mustang's red and blue buttons share the same source alpha
  but need separate RGB tiles even though both use the same filename.

The driving atlas reserves every existing named allocation, the gauge
rectangle, shift patterns, the lens strip and the palette. The remaining
512 × 128 gap below leather and unused art cells can hold periodic windows.
Split the largest available cell along its longer side if more bindings
need space. Use each binding's joint padded UV bounds, reducing texture
resolution to fit where necessary. Keep triangles continuous across wrap
seams. A name such as `int_symbolscustom_001` reserves a cell only
when its named opacity input exists. An `int_symbols` instance with
that name can still bind t16 without the opacity map. A shared SLOD
photo (MX-5) or underbody uses the full entry's
existing artwork pages, retaining opaque ownership.

On 12 cars the joint undercarriage UV range exceeds every available
cell even at one texel per period (e.g. about 6,980 periods on the
Mustang). Plan the other draws sharing that texture separately. Where
the decoded UVs fall outside the resulting window, use the 1 × 1 mip
of the baked opaque reflectance, averaged in linear light. This loses
detail on those draws while retaining the source colour.

### Group paint

Extend the [wheel paint branch](#wheel-paint-source-confirmed-static)
to the other solid r7 path. Require [14].y true and [14].w and [15].x
false before using [1] instead of the inherited unique base. Leave
wheel artwork, primary body selection and texture branches alone. The
Mustang rim has [1] (0.038204368, 0.045186199, 0.045186199) and
predicts (55, 60, 60) in place of (140, 28, 4).

### Stock binding check and render predictions

For #1238 and #1241, replayed the stock material bindings of 759
player scenes. Count one selected mesh once across its numbered
LODs and driver flags, before triangle culling and the host budget.
Exclude existing artwork, glass filters and other paths that bypass
swatches. Unresolved driving car/slot pairs fell from 20,918 to 7,927
on the same inputs, fewer on 755 cars. The corresponding draw counts
fell from 111,950 to 33,767. Two further cars changed already-resolved
colours. The only unchanged sets were LEG_Chiron_19 and LEG_Cooper_67.

| Driving shader | Cars with changed bindings | Unresolved draws before | After |
| --- | ---: | ---: | ---: |
| ext_simplemetal | 751 | 34,748 | 0 |
| m_ch2normglossalphaemissive | 755 | 26,688 | 0 |
| int_m_ch2normglossalphaemissive | 167 | 591 | 0 |
| int_ch2_dualmetal_rtintmap | 97 | 186 | 0 |
| fabric_alcantara | 189 | 559 | 0 |
| fabric_suede_custom | 168 | 537 | 0 |
| undercarriage | 735 | 8,182 | 0 |
| int_ch1diffusemap | 540 | 2,313 | 0 |
| int_symbols | 590 | 4,386 | 7 |
| int_m_ch1normglossalphaemissive | 238 | 0 | 0 |
| carpaint_standard | 91 | 0 | 0 |

The last two rows changed 784 and 859 already-resolved inputs
respectively. Checking TEXCOORD0 transforms against source dimensions
confirmed windows for all 2,313 photo and 4,379 sourced symbol draws.
Seven symbol draws (70 triangles) have empty t16 paths in KOE_AgeraRS_17,
koe_one_15 and POR_MecanTurbo_15. No replacement image is inferred.

For opaque SLOD candidates, exclude primary paint and backfacingGeo.
White RGB inputs fell from 1,161 to 451 draws across all shaders.
The reductions by shader were 153 CH1 and 175 CH2 interior metals,
190 dual metals, 35 Alcantara, 40 suede, 110 diffuse maps and seven
undercarriages. White here counts the actual RGB, including any
authored whites. The targeted inputs account for 5,220 formerly white
triangles on the M4, 9,915 on the F40, 354 on the Mustang and 14 on
the MX-5.

Paired host-free builds against d12e7c03 confirmed the predicted
unresolved slot counts in all five reports. Mustang 24 → 10, M4
28 → 11, F40 24 → 9, 911 GT3 RS 26 → 10 and MX-5 20 → 10.
In the physical offline viewer the Mustang's wheel and button panels
lose their solid white areas and its red rims become grey. Hiding the
M4 hood (UPVH role 4, model 17) exposes engine artwork on the former
white plane in kind 2. The kind 0 view still has the detailed engine.

## Exterior CH1 and CH2-lerp metal swatches (#1240 PR 1, confirmed-static)

Disassembled the three remaining exterior/wheel/brake metal shaders in
Steam `media/_library/Shaders.zip` (`CarLightScenario.pc.pso` with
`tools/re/gpch.py`'s `disassemble`) and matched their `.shaderbin` CBMP
and TXMP tables:

| Shader | CBMP / TXMP | Switches | Tint / mask | PS lines |
| --- | --- | --- | --- | --- |
| `m_ch1normglossalphaemissive` | `0x764` / `0xa94` | `[14].yz` (`259058124`, `1898331831`), `[15].z` (`200487307`) | `T18[28]` (`1284940182`) / `T7[17].r` (`2837404023`) | 152–198, 819–845 |
| `m_ch1normglossalphaemissive_updated` | `0x824` / `0xb80` | `[15].xyz` (`259058124`, `1898331831`, `2361114463`), `[16].w` (`200487307`) | `T18[28]` (`1284940182`) / `T7[17].r` (`2837404023`) | 143–163, 838–849 |
| `m_ch1norm_ch2gloss_sch1lerp` | `0x764` / `0x9d0` | `[12].x` (`1870714593`, unconditional `T17.r` lerp) | `T17[28]` (`1284940182`) / `T6[17].r` (`2837404023`) | 139–149, 800–828 |

* `m_ch1normglossalphaemissive`: Previously fell through in
  `fh4/materials.py:swatch` to `[3]` (`3272132913`, usually white), even
  when `[15].z` (`200487307`) was off and PS 833–845 bypassed `[3]`. With
  `[15].z` explicitly false, clean diffuse is zero and normal-incidence
  reflectance is `F0 = colour * [2]` (where `colour` is `T28` if `[14].y`
  else `[1]`), linearly blended from `[0]` (`2434032491`) by `T17.r` when
  `[14].z` is set. When `[15].z` is true (86 active lamp/marker draws
  across 5 cars), preserve `[3]`. When `[15].z` is false on any
  emission-gated metal shader, never fall through to `3272132913`.
* `m_ch1normglossalphaemissive_updated`: Shifts the metal registers by one
  (`[1]` low, `[2]` tint, `[3]` multiplier, `[4]` emission) and adds
  dielectric override `[15].z` (`2361114463`). At PS 158–163, when
  `2361114463` is true, `D = [0]` (`915893291`, type 1) and `F0 = 0.04`
  (overriding `r7`), giving `R = D * 0.96 + 0.04`; otherwise the metal
  branch matches `m_ch1normglossalphaemissive`.
* `m_ch1norm_ch2gloss_sch1lerp`: No `3272132913` emission term; PS 139–149
  unconditionally evaluates `F0 = [0] + T17.r * (colour * [2] - [0])` on
  shared `TEXCOORD1 * [8].xy` (`2675727233`, `3810360922`), with `[12].x`
  selecting `T28` over `[1]`. When `[12].x` is true, evaluate per-texel on
  the finer grid before area averaging. Decoding honors D3D11 hardware
  sRGB-to-linear transfer on `DXGI 29/72/75/78/99` (including the two
  `BC7_UNORM_SRGB` `T17` maps where linear red mean is `0.1805`/`0.2472`
  vs raw `0.4117`/`0.4850`) and zero-filled missing channels on `BC4`
  (`(R, 0, 0)`) and `BC5` (`(R, G, 0)`), rather than Pillow's greyscale
  expansion.

### 759-car stock replay and paired fleet builds

Replayed all 759 stock FH4 player scenes (`b2b3d4ef` vs after, counting
active swatch-consuming selected draws across numbered exterior LODs and
driver views):

| Shader | Changed cars | Changed draws | Trim | Wheels | Rotor edge | Ext-int | Driver (`driver=True`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `m_ch1normglossalphaemissive` | 737 | 14,442 | 723 / 12,762 | 239 / 1,186 | 76 / 212 | 116 / 282 | 544 / 2,544 (114 cabin) |
| `m_ch1normglossalphaemissive_updated` | 17 | 77 | 12 / 37 | 7 / 40 | 0 / 0 | 0 / 0 | 3 / 4 |
| `m_ch1norm_ch2gloss_sch1lerp` | 645 | 3,565 | 205 / 1,175 | 2 / 6 | 623 / 2,351 | 13 / 33 | 19 / 40 (10 cabin) |
| **Union** | **753** | **18,084** | **734 / 13,974** | **245 / 1,232** | **638 / 2,563** | **126 / 315** | — |

* Unresolved car/slot pairs dropped `5,208 → 4,333` (`-875`) and unresolved
  draws dropped `17,478 → 13,913` (`-3,565`, resolving 100% of
  `m_ch1norm_ch2gloss_sch1lerp` draws).
* Zero errors across all 759 cars, max `Sheets.cells` solid swatches
  `61 → 68` (well under the 128-cell atlas limit), zero lamp-cell changes,
  zero badge-count changes, and zero active-emission (`[15].z=True`)
  changes.
* Only 6 cars have zero draws of all three shaders (`JEE_WillysMB_45`,
  `LEG_911Turbo_75`, `LEG_Chiron_19`, `LEG_Cooper_67`, `LEG_F40_19`,
  `LEG_Senna_19`).
* `ACU_IntegraR_01`: `Steel` (`bumperFrameR`) `None (255) → (57, 57, 57)`,
  `rotor_edge` `None (255) → (174, 175, 175)`, `trunkemblem` `chrome_alpha`
  `(255, 255, 255) → (196, 197, 196)`.

Paired `--host-free` fleet builds (`out/rc/pr1-1240`, before at `b2b3d4ef`
vs after) for 7 affected cars (`ACU_IntegraR_01`, `BMW_2002Turbo_73`,
`GMC_Vandura_83`, `TAL_SunbeamLotus_79`, `JAG_XFRS_15`, `BMW_M5E28_88`,
`CHE_DebertiDriftTruck_18`) plus 2 controls (`JEE_WillysMB_45`,
`LEG_F40_19`) passed `dsfcar.validate` on all 18 packages with `+0 B`
chunk delta on every car. Both controls matched byte for byte in `car.sp`
and all VEHC digests. ClearDay physical renders (`pr1-1240-exterior.jpg`,
`pr1-1240-details.jpg`) confirm blown-out white grilles (`JAG_XFRS_15`
`255 → 89`, 6,672 changed px), satin trim (`BMW_M5E28_88` `255 → 90`,
1,451 changed px), updated dielectric wheel badge (`CHE_DebertiDriftTruck_18`
`255 → (159, 246, 75)`, 881 changed px), cockpit `steel_embossed` trim
(`GMC_Vandura_83`, 81 changed px), under-rear `Steel` + `rotor_edge`
(`ACU_IntegraR_01`, 98 changed px), and `bodygascap` + `rotor_edge`
(`TAL_SunbeamLotus_79`, 49 changed px).

## Brake-disc `rotor` and `ambakes_rotor` decoding (#1240 PR 2, confirmed-static)

Disassembled `rotor/rotorCarLightScenario.pc.{vso,pso}` and
`ambakes_rotor/ambakes_rotorCarLightScenario.pc.{vso,pso}` from Steam
`media/_library/Shaders.zip` (`tools/re/gpch.py`, `disassemble`) and matched
the `CBMP` (`PMBC`) and `TXMP` (`PMXT`) tables of `rotor.shaderbin` (16 CBMP,
16 TXMP) and `ambakes_rotor.shaderbin` (15 CBMP, 17 TXMP). Both programs share
identical parameter hashes and clean reflectance equations:

* **Vertex shader** (`rotor` VS 369–372, `ambakes_rotor` VS 363–366):
  `mad o1.zw, v7.xxxy, CB0[1][4].yyyw, CB0[1][4].xxxz` transforms `TEXCOORD3`
  by `mesh.uv_transforms[3]` and passes it to `v1.zw` (undoing the pinned
  reader's V-flip once recovers exact `v1.zw`). `TEXCOORD0` passes to `v0.xy`
  via `CB0[1][1]`.
* **Constant buffer (`CB0[0]`) and textures (`S1[1]` `g_samplerLinearWrap`)**:

| Register | Hash (dec) | Type | Role in `CarLightScenario.pc.pso` |
| --- | ---: | ---: | --- |
| `CB0[0][0].xyz` | `1152988284` | 1 (Color) | Clean diffuse endpoint A (`C0`) |
| `CB0[0][1].xyz` | `3713749629` | 1 (Color) | Clean diffuse endpoint B (`C1`) |
| `CB0[0][2].xyz` | `2434032491` | 0 (Vector, `FIRST`) | F0 endpoint A (`C2`) |
| `CB0[0][3].xyz` | `530277512` | 0 (Vector, `MULTIPLIER`) | F0 endpoint B (`C3`) |
| `CB0[0][4].xy` | `2912882079` | 11 (Vector2) | `T18` tiling scale (`v1.zw * C4.xy`) |
| `CB0[0][7].x` | `2992870666` | 3 (Bool) | Enable `D = lerp(C0, C1, T18.a)` (else `D = C0`) |
| `CB0[0][7].y` | `4242362410` | 3 (Bool) | View-dependent brushed anisotropy `r8 = max(0.6, saturate(dot(axle, -R))^2)` |
| `CB0[0][7].z` | `926621450` | 3 (Bool) | Enable `T19.r` blend between `T18.a` and `T17.a` |
| `CB0[0][8].x` | `1992599822` | 3 (Bool) | Enable `T24` detail normal + `T16.g` local AO (`v0.xy * C5.xy`) |
| `T7[18]` / `T8[19]` | `3905994620` | 6 (Tex2D) | Disc surface normal+alpha (`T18.a` at `v1.zw * C4.xy`) |
| `T6[17]` / `T7[18]` | `398211992` | 6 (Tex2D) | Brushed grain normal+alpha (`T17.a` at `v1.zw * (18.043480, 7.173913)`) |
| `T8[19]` / `T9[20]` | `2896880834` | 6 (Tex2D) | Radial gradient mask (`T19.r` at `v1.zw`, `gradient_001_mask` BC4 32×32) |

* **Clean normal-incidence reflectance** (`rotor` PS 129–194, 1732–1733;
  `ambakes_rotor` PS 119–165):
  1. Sample `a18 = T18(v1.zw * C4.xy).a` (D3D11 linear alpha; 1- and 2-channel
     BC4/BC5 bindings such as `rotor_drilled_040_nrml` on `MER_AMGHammer_87`
     and `MER_ProjectEAT_17` return hardware default `1.0`).
  2. Clean diffuse `D = lerp(C0, C1, a18)` when `C7.x` is true, else `C0`
     (evaluated **before** the `T19.r` blend).
  3. On outer rotor faces, model-space `NORMAL0.x = -1` (opposite `spindleLF`
     local `+X` axle column `CB4[9][8..10].x`), so at normal incidence
     `V = N = -axle`, `r8 = V - 2*dot(V,N)*N = +axle` gives
     `dot(axle, r8)^2 = 1.0`; `C7.y` only attenuates grazing angles toward `0.6`.
  4. Blended weight `w = lerp(a18, T17(v1.zw * (18.043480, 7.173913)).a,
     T19(v1.zw).r)` when `C7.z` is true, else `w = a18`.
  5. `F0 = lerp(C2, C3, w)`, giving normal-incidence linear reflectance
     `R = D * (1 - F0) + F0` before sRGB encoding (cold clean state: brake
     glow `CB3[4][35] <= 0.08`, zero dirt/snow).

### Why UV3-evaluated solid swatches rather than per-texel baked textures

Auditing all 759 stock FH4 players (2,951 selected rotor draws across 679 cars)
showed two architectural constraints against emitting per-texel baked rotor
textures into `Sheets` or `fh4_emblems`:

* `dsf_materials/wheel_plan.py:_scene_wheel_solids` requires every `fm.WHEEL`
  draw (`Brakes` -> `inner_rim`) to have point UVs (`bounds[:2] == bounds[2:]`);
  any textured rotor rectangle on `Sheets` forces fallback to the legacy
  `_wheel_paint_scale` full-atlas rasterizer, regressing `#1240`'s shared-solid
  wheel paint fix and competing with gauges/badges/interiors inside DSF's
  single `Chassis` atlas.
* Routing rotors through `fh4_emblems` (`FORZA_Decal`) would add 1–4 separate
  BC3 DDS textures (`+87–348 KB` raw per car across 666 cars) with glossy
  `wheel_emblem` lighting instead of `inner_rim`, while drilled/slotted holes
  (`T16.g`, `C8.x=True` on 1,410 draws / 350 cars) live on `TEXCOORD0`
  (wrapping `> 2.0`, up to `52×` on 257 draws) whereas `T18`/`T17`/`T19` live
  on `TEXCOORD3` (`18×`–`22×` tiled, wrapping `> 2.0` on 87 draws).

Evaluating `R(u3, v3)` over each mesh's actual transformed `TEXCOORD3`
triangles (64 equal-area sub-triangle centroids per triangle, `n=8` matching
`n=16` within `<= 2` sRGB on all 2,951 draws and `<= 1` sRGB on 2,927/2,951)
preserves exact `UV3` sampling for constant-UV and narrow-V rotor hubs/edges
(where full-texture means err by up to 37 sRGB levels, e.g. `LAM_Reventon_08`
`rotor_solid_001` `180 -> 143`, `FOR_GT40_64` `180 -> 150`, `POR_918Spyder_14`
`132 -> 112`) at `+0 B` DDS/MDXN/NONR cost and zero atlas impact.

### 759-car stock replay and paired fleet builds

Replayed all 759 stock FH4 player scenes (`49c56e05` vs after):

| Scope | Cars | Draws | Total tris | LOD1 tris |
| --- | ---: | ---: | ---: | ---: |
| `Brakes` (`rotor` + `ambakes_rotor`) | 666 | 2,835 | — | 338,121 |
| Non-`Brakes` (`InboardBrakes` / `Engine`) | 17 | 116 | — | 21,110 |
| `ambakes_rotor` subset | 5 | 20 | — | — |
| **Union (`rotor` + `ambakes_rotor`)** | **679** | **2,951** | **480,165** | **359,231** |
| Unchanged (drum-brake / no-rotor) | 80 | 0 | 0 | 0 |

* Zero errors, zero metadata/lamp/badge mismatches, zero changes on all 80
  no-rotor cars, peak `Sheets.cells` `74 -> 77` (limit `128`), and unresolved
  car/slot pairs dropped `7,110 -> 6,280` (`-830`, resolving 100% of all 2,951
  `rotor` and `ambakes_rotor` draws, which previously fell through to
  `Sheets`' unresolved `(255, 255, 255)` white cell before wheel scaling).
  Keying planned rotor swatches by `(id(model), id(mesh))` eliminates all 42
  draw-key collisions across the 19 player cars whose LOD meshes share a vertex
  range and UV3 buffer (e.g. `JAG_MkII38_59` and `JAG_XFRS_15` `LODS0`
  `(180, 181, 180)` vs `LOD123` `(180, 181, 181)`), with 0 collisions and 0
  `mesh_data` mismatches across all 2,983 rotor draws (692 archives).
* Distinct material families cleanly separate by shader inputs without fitting:
  iron discs (`ACU_IntegraR_01` `(179, 180, 180)`, `NIS_GTR_17` `(180, 181, 180)`),
  metallic carbon-ceramic (`POR_911GT3RS_16` front `(65, 65, 65)`,
  `FER_458Speciale_15` `(126, 127, 126)`, `AUD_R8Plus_13` `(136, 137, 136)`),
  dielectric carbon-ceramic (`BMW_M4GTS_16` `rotor_drilled_027` `(114, 115, 115)`),
  constant-endpoint rotor edges (`BMW_M4GTS_16` `rotor_edge_001` `(89, 89, 89)`),
  inboard carbon-ceramic (`343_Warthog_15` `(65, 65, 65)`, previously unscaled
  white `255`), and `ambakes_rotor` (`FOR_ShelbyGT350R_16` `(194, 195, 195)`).

Paired `--host-free` fleet builds (`out/rc/pr2-1240`, before at `49c56e05` vs
after) for 7 diverse rotor cars (`ACU_IntegraR_01`, `POR_911GT3RS_16`,
`FER_458Speciale_15`, `BMW_M4GTS_16`, `NIS_GTR_17`, `AUD_R8Plus_13`,
`FOR_ShelbyGT350R_16`) plus 2 drum-brake/no-rotor controls (`CHE_BelAir_57`,
`FIA_595SS_68`) passed `dsfcar.validate` on all 18 packages with `+0 B`
uncompressed `car.sp` / `MDXN` / `NONR` delta on every car (`-5 B` to `+103 B`
compressed DSFZ). Both controls matched byte for byte in `car.sp`, DSFZ, and
all three VEHC kinds. On all 7 rotor cars, kind 1 interior was byte-identical
and changes were strictly confined to kinds 0 and 2. ClearDay front-wheel
close-ups (`pr2-1240-rotors.jpg`) confirm dark carbon-ceramic rotors on
`POR_911GT3RS_16` (`3,802` px, max Δ `34`), `FER_458Speciale_15` (`3,143` px,
max Δ `47`), `BMW_M4GTS_16` (`3,675` px, max Δ `30`), and `AUD_R8Plus_13`
(`2,257` px, max Δ `26`), plus brushed iron discs on `NIS_GTR_17` (`1,777` px,
max Δ `24`), `ACU_IntegraR_01` (`779` px, max Δ `16`), and `ambakes_rotor` on
`FOR_ShelbyGT350R_16` (`2,780` px, max Δ `10`), with all spokes, badges, and
calipers unchanged.

## CH2 diffuse-textured, fabric-diffuse and clearcoat metal swatches (#1240 PR 3, confirmed-static)

Disassembled the six `CarLightScenario.pc.{vso,pso}` programs in Steam
`media/_library/Shaders.zip` (`tools/re/gpch.py`, `disassemble`) and matched
their `.shaderbin` `CBMP` (`PMBC`) and `TXMP` (`PMXT`) tables:

| Shader | CBMP / TXMP | Key CB0[0] & TXMP bindings | Clean normal-incidence reflectance `R` | PS lines |
| --- | --- | --- | --- | --- |
| `int_ch2_norm_diffuse` | `0x6bc` / `0x784` | `T5[16]` (`700810370`), `[2].y` (`1243282170`), `[1].y` (`1610174055`) | `D = T5.rgb` (unclamped), `F0 = 0.04 * [1].y` if `[2].y` else `0.04`, `R = D*(1-F0) + F0` | 111–144, 1086–1087 |
| `w_int_ch2_norm_diffuse` | `0x6ec` / `0x7a0` | `T5[16]` (`700810370`), `[2].y` (`1243282170`), `[1].z` (`1610174055`) | Same hashes and clean equation as `int_ch2_norm_diffuse` | 116–180, 1112–1113 |
| `fabric_diffusetexture` | `0x6d4` / `0x770` | `T5[16]` (`3394122313`), `T6[17].a` (`4192733069`), `T7[18].r` (`2908767733`), `[2].x` (`309112195`) | `r6 = T5.rgb + 0.035*T6.a`, `k = sat([2].x)`, `D = r6*(1 - k + k*T7.r)`, `F0 = 0.04`, `R = D*0.96 + 0.04` | 109–151, 1057, 1067 |
| `w_fabric_diffusetexture` | `0x704` / `0x7e4` | `T5[16]` (`3394122313`) | `D = T5.rgb`, `F0 = 0.04`, `R = D*0.96 + 0.04` | 114–120, 1117, 1127 |
| `clc_ch2norm_ch1knockoutmask` | `0x764` / `0x920` | `[0]` (`2475239088`), `[1]` (`1472405926`), `[2].x` (`188194408`), `[10].x` (`1812199748`) | `[10].x` off: `R_base = [0]*[1]`, clearcoat `F_cc = 0.045`, `w = sat([2].x)`, `R = R_base*(1 - 0.045*w) + 0.045*w` | 667–708, 734–737, 1625–1712 |
| `int_clc_metalch2normalch1mask` | `0x794` / `0x990` | `[0]` (`2475239088`), `[1]` (`1472405926`), `[2].x` (`188194408`), `[9].xz` (`1812199748`, `1312426078`), `[10].z` (`200487307`), `T6[18]` (`3878017450`) | `[10].z` & `[9].x` off: `tint = T6.rgb` if `[9].z` else `[1]`, `R_base = [0]*tint`, `R = R_base*(1 - 0.045*w) + 0.045*w` | 138–177, 1079–1163 |

* **`(w_)int_ch2_norm_diffuse`**: Both VS programs pass transformed `TEXCOORD1`
  to `v0.zw` (`mad o0.zw, v3.xxxy, CB0[1][2].yyyw, CB0[1][2].xxxz`, VS 357).
  `T5[16]` (`700810370`, `272` `BC7_UNORM_SRGB` + `8` `BC7_UNORM` on
  `int_ch2_norm_diffuse`, `36` `BC7_UNORM_SRGB` on `w_int_ch2_norm_diffuse`) is
  sampled via `S1[1]` (`g_samplerLinearWrap`) without clamping. When `[2].y`
  (`1243282170`) is set (`94/280` instances), dielectric `F0 = 0.04` multiplies
  by `[1].y`/`[1].z` (`1610174055`, `[0.0, 1.0]`). `T6[17].w` only modulates
  specular occlusion and tiled local lights (`731078420` is `False` on
  `280/280`).
* **`(w_)fabric_diffusetexture`**: In `fabric_diffusetexture`, `T5[16]`
  (`3394122313`, `437` `BC7_UNORM_SRGB` + `8` `BC4_UNORM` on
  `BEN_ContinentalSS_17`, where D3D11 returns `(R, 0, 0)`) and `T6[17]`
  (`4192733069`, `423` `RGBA8_UNORM`, `17` `BC5_UNORM` defaulting alpha to
  `1.0`, `3` `BC7_UNORM`, `2` `BC7_UNORM_SRGB`) share rotated/scaled `v0.zw`
  (`r7.xy`), so `E[T5.rgb + 0.035 * T6.a] = E[T5.rgb] + 0.035 * E[T6.a]`
  exactly. `T7[18]` (`2908767733`, `glossvariation_004_mask` `BC5_UNORM` on all
  `445/445` instances, linear red mean `0.6746`) samples on separate unrotated
  `v0.zw * [0].xy` (`1.0–2.0×`) and attenuates `r6` by `lerp(1, T7.r,
  saturate([2].x))` (`309112195` is `1.0` on `442`, `0.6` on `3`). At normal
  incidence (`N·V = 1.0 >= 0.866667`), PS 143–151 clamps the grazing velvet
  sheen factor identically to `0.0`. `w_fabric_diffusetexture` uses `T5[16].rgb`
  directly (`17/17` `BC7_UNORM_SRGB`) with `F0 = 0.04` and neither the `0.035`
  height lift nor `T7[18].r`.
* **`clc_ch2norm_ch1knockoutmask` & `int_clc_metalch2normalch1mask`**:
  Previously fell through in `fh4/materials.py:swatch` to `1472405926`
  (`ColorColorParam` = `(1, 1, 1)` on `385/460` and `19/21` stock instances),
  rendering metallic trim and `94 + 3` Forzavista engine/trunk bays pure white.
  Both shaders place a `0.045` normal-incidence dielectric clearcoat weighted
  by `[2].x` (`188194408.x`, `[0.0395, 1.0]`) over a zero-diffuse metallic
  substrate `[0] * tint` (`2475239088` already retained by `fh4_forzavista.bind`
  and `fh4_calipers.bind`). Both `1812199748` (`460/460` and `21/21`) and
  `int_clc` emission `200487307` (`21/21`) are `False` across the entire stock
  roster, and `clc_ch2norm_ch1knockoutmask` binds `flatcolor_maskonechnblack`
  to `T14[25]` (`2582529718`) on `460/460` instances. Because
  `fh4_forzavista.swatch` delegates all six shaders to `fh4.swatch`, one
  shared fail-closed implementation in `fh4/materials.py` covers both driving
  and Forzavista SLOD palettes.

### 759-car stock replay and paired fleet builds

Replayed all 759 stock FH4 player scenes (`ff98d042` vs after, `nice -n 19` on
`ocean`; 0 player-car errors, 0 unexpected shader diffs, 0 lamp/badge/rotor
metadata diffs):

| Shader | Driving cars / draws / tris | Resolved from `None` | Forzavista cars / draws / tris | Forzavista white cars |
| --- | ---: | ---: | ---: | ---: |
| `fabric_diffusetexture` | 174 / 401 / 137,141 | 401 | 80 / 109 / 63,980 | 80 → 0 |
| `clc_ch2norm_ch1knockoutmask` | 156 / 397 / 137,080 | 0 | 97 / 188 / 259,275 | 94 → 0 |
| `int_ch2_norm_diffuse` | 114 / 332 / 153,522 | 332 | 5 / 5 / 5,377 | 5 → 0 |
| `w_int_ch2_norm_diffuse` | 27 / 40 / 52,995 | 40 | 0 / 0 / 0 | 0 → 0 |
| `int_clc_metalch2normalch1mask` | 13 / 22 / 11,813 | 0 | 4 / 4 / 8,312 | 3 → 0 |
| `w_fabric_diffusetexture` | 7 / 19 / 33,090 | 19 | 0 / 0 / 0 | 0 → 0 |
| **Union** | **406 / 1,211 / 525,641** | **792** | **168 / 306 / 336,944** | **—** |

* **470 / 759** stock player cars changed (`289` unchanged); unresolved driving
  car/slot pairs dropped `3,247 → 2,762` (`-485`, resolving 100% of all 792
  unresolved draws across the four CH2 diffuse/fabric shaders), and peak
  `Sheets.cells` stayed `73 → 73` against the `128`-cell budget (0 overflows).
* Paired `--host-free` fleet builds (`pr3-1240`, before at `ff98d042` vs after)
  for 6 affected cars (`HON_CivicRS_74`, `AH_3000_65`, `FOR_EscortRS_86`,
  `ARI_Nomad_16`, `fer_488gtb_16`, `POR_CarreraGT_03`) plus 2 unchanged controls
  (`AST_DBS_09`, `ACU_RSXTypeS_02`) passed `dsfcar.validate == []` on all 16
  packages (`+0 B` raw `car.sp` delta on 5 affected cars, `+4,096 B` on
  `HON_CivicRS_74` as its Forzavista palette grew from 4×4 to 8×8 cells). Both
  controls were byte-identical across all ZIP members, `car.sp`, and all three
  VEHC kinds (`0` changed pixels). ClearDay physical renders
  (`pr3-1240-cockpit.jpg`, `pr3-1240-exterior.jpg`) confirm walnut/mahogany
  steering wheels and dash panels (`HON_CivicRS_74` `12,726` px, `AH_3000_65`
  `18,437` px), charcoal cabin fabric and headliner (`FOR_EscortRS_86` `10,484`
  px, `ARI_Nomad_16` `14,675` px), satin gunmetal/brushed aluminum cockpit trim
  (`fer_488gtb_16` `14,930` px, `POR_CarreraGT_03` `22,890` px), and cast
  aluminum engines / dark carpeted trunk bays in Forzavista (`HON_CivicRS_74`
  `3,439` px, `AH_3000_65` `1,042` px, `FOR_EscortRS_86` `8,074` px,
  `fer_488gtb_16` `1,807` px).

## Standard wheel paint metallic, diffuse-scale and gloss decoding (#1240 PR 5, confirmed-static)

Disassembled `carpaint_standard/carpaint_standardCarLightScenario.pc.{vso,pso}`
(2,616 PS instructions) from Steam `media/_library/Shaders.zip` (`tools/re/gpch.py`,
`disassemble`) and matched its `carpaint_standard.shaderbin` `CBMP` (35 entries)
and `TXMP` (18 entries) tables:

| Register / Slot | Hash (dec) | Type | Role in `CarLightScenario.pc.pso` |
| --- | ---: | ---: | --- |
| `CB0[0][0].xyz` | `3933310910` | 1 (Color) | `UniqueBaseColorColorParam` (selected by `[15].x`, PS 165–167) |
| `CB0[0][1].xyz` | `1352962` | 1 (Color) | `PaintColorGroupColorParam` (selected into `r7` by `[14].y`, PS 144) |
| `CB0[0][2].xyz` | `3234539552` | 1 (Color) | `PaintColorColorParam` (default `r7`, PS 144) |
| `CB0[0][3].xyz` | `2752865311` | 0 (Vector) | Metallic/flake F0 `r11.xyz` (skipped by `carbin_importer`; retained by `bind_wheel_paint`) |
| `CB0[0][4].x` | `1068103113` | 1 (Color) | Clearcoat gloss base (`[4].x` only; `.yzw` differ on 3,697/3,716 rows; PS 895) |
| `CB0[0][9].x` | `1948413061` | 2 (Float) | `DiffuseScale` (`r6 = r7 * [9].x` when `[15].x` is false, PS 167) |
| `CB0[0][9].w` | `2580310449` | 2 (Float) | `FlakeGloss_floatVal` (PS 246–248) |
| `CB0[0][10].y` | `2263846833` | 2 (Float) | Metallic weight `w_m` when `[15].w` is false (PS 253–255) |
| `CB0[0][11].y` | `418977416` | 2 (Float) | Clearcoat gloss scale (`cc_gloss = sat([11].y * [4].x)`, PS 895) |
| `CB0[0][14].x/y/w` | `2518010538` / `2013285020` / `1902750849` | 3 (Bool) | `UniqueBaseTextureSwitchBool`, `ColorGroupSwitchBool`, `CH1DiffuseTextureSwitchBool` |
| `CB0[0][15].x/w` | `3789039613` / `4030612271` | 3 (Bool) | `UniqueBaseColorSwitchBool`, metallic weight map switch (`T22[31].r` `729748373`) |

* **Clean sub-clearcoat base reflectance** (PS 142–183, 241–299, 895–898,
  1808–1925, 2003–2056):
  1. On solid non-textured wheel paint (`[14].x = False`, `[14].w = False`):
     `r7 = [1]` if `[14].y` else `[2]`.
  2. Base colour `r6 = [0]` if `[15].x` else `r7 * [9].x`, clamped to clean
     diffuse `D = clamp(r6, 0.0, 0.75)` (PS 182–183).
  3. Metallic weight `w_m = min(T22[31].r if [15].w else [10].y, 1.0)` (PS 250–255).
  4. Sub-clearcoat base reflectance:
     `R_base = (1 - w_m) * D + w_m * (r7 * F0_m)`, where `F0_m = CB0[0][3].rgb`
     (e.g. gold `(1.0, 0.766, 0.336)` on `SUB_Impreza22b_98`, bronze
     `(0.625, 0.425, 0.21)` on `FOR_BroncoBJ_75`, titanium `(0.55, 0.556, 0.554)`,
     aluminum `(0.913, 0.921, 0.925)`).
  5. Clearcoat Fresnel `F_cc = 0.04` is a sharp mirror specular layer whose
     direct-sun contribution outside the narrow highlight is `0.96 * R_base`,
     not an additive diffuse floor. DSF's `FORZA_WheelRim` already adds cubemap
     reflection and specular on top of `tex.rgb`; baking `0.04` into DSF
     diffuse albedo would lift 1,741 black wheel draws (e.g. `POR_911GT3RS_16`
     `hub` sRGB `36 -> 67`, `BMW_M4_14` `rim2` `20 -> 61`) into grey. Using
     `R_base` lifts zero black draws while preserving `flake_gloss` and
     `clearcoat_gloss` on `WheelPaint` for PR 6's runtime-blocked PBR lighting
     transfer.
* **Gating and wheel-plan preservation**: Only unoverridden zero-mask
  (`paint_flags[mat.name] == 0`), non-emblem, non-textured (`[14].x = [14].w =
  False`) wheel `carpaint_standard` materials enter `decode_carpaint_wheel`,
  failing closed (`None`) on any missing, `None`, non-bool switch, bool-in-numeric,
  `NaN`/`Inf`, or out-of-range field. Non-zero-mask wheel rows (73 rows across
  31 cars) carry placeholder colours overridden by `ManufacturerColors.bin` and
  stay untouched. `dsf_materials/wheel_plan.py` needs no changes: `_scene_wheel_solids`
  (`#1251`) already preserves per-subsection solid wheel swatches without
  rescaling, keeping all 722 Xbox cars untouched.

### 759-car stock replay and paired fleet builds

Replayed all 759 stock FH4 player scenes (`0280f8c6` vs after, `nice -n 19` on
`ocean`; 0 errors, 0 new `None` draws, 0 non-`carpaint_standard` wheel diffs,
0 non-wheel / Forzavista / rotor / lamp / badge / cabin-art diffs):

| Finish family | Changed cars | Changed wheel draws | Example (`before -> after` sRGB) |
| --- | ---: | ---: | --- |
| Gold metallic (`F0=(1.0, 0.766, 0.336)`) | 26 | 163 | `SUB_Impreza22b_98` `rim`: `(224,227,224) -> (224,202,137)` |
| Bronze metallic (`F0=(0.625, 0.425, 0.21)`) | 22 | 52 | `FOR_BroncoBJ_75` `wheel_badge`: `(240,240,240) -> (195,164,119)` |
| Dark metal / titanium (`F0=(0.22..0.55)`) | 28 | 142 | `FOR_BroncoBJ_75` `rim`: `(240,240,240) -> (166,167,167)` |
| Silver aluminum (`DS=0`) | 214 | 1,558 | `POR_911GT3RS_16` `rim`: `(232,232,235) -> (170,171,174)` |
| Satin / matte (`cc_gloss < 0.9`) | 167 | 1,144 | `APO_Intensa_18` `rim`: `(254,156,9) -> (221,136,7)` |
| White diffuse clamp (`0.75`) | 36 | 269 | `HON_NSXR_92` `rim`: `(240,240,240) -> (228,228,228)` |
| Other (`DS < 1`, `[14].y`, `[15].x`) | 339 | 2,945 | `FOR_MustangGT_18` `rim`: `(55,60,60) -> (46,51,51)` |
| **Union (`carpaint_standard` wheels)** | **562** | **6,273** | **3,680,768 total tris / 2,526,582 LOD1 tris** |

* Peak `Sheets.cells`: `72 -> 73` against the `128`-cell budget (`0` overflows).
  All `197` unchanged cars (including matte-black `carpaint_standard` wheels
  and non-`carpaint_standard` wheels) had zero diffs.
* Paired `--host-free` fleet builds (`pr5-1240`, before at `0280f8c6` vs after)
  for 6 affected cars (`SUB_Impreza22b_98`, `FOR_BroncoBJ_75`, `POR_911GT3RS_16`,
  `APO_Intensa_18`, `FOR_MustangGT_18`, `HON_NSXR_92`) plus 2 unchanged controls
  (`AST_Vanquish_13`, `AUD_R8Plus_13`) passed `dsfcar.validate == []` on all 16
  packages with `+0 B` raw `car.sp` delta on every car (`-20 B` to `+136 B`
  compressed DSFZ). Both controls were 100% byte-identical across all ZIP
  members, `car.sp`, and all three VEHC kinds (`0` changed pixels). On all 6
  affected cars, kind 1 interior was byte-identical and changes were strictly
  confined to kinds 0 and 2. ClearDay front-wheel close-ups
  (`pr5-1240-wheels.jpg`) confirm metallic gold on `SUB_Impreza22b_98`
  (`50,645` px, max Δ `90`), dark gunmetal titanium + bronze hub detail on
  `FOR_BroncoBJ_75` (`33,047` px, max Δ `123`), satin aluminum spokes with
  preserved matte-black hub (`36 -> 36`) on `POR_911GT3RS_16` (`43,759` px,
  max Δ `73`), anodized satin orange on `APO_Intensa_18` (`41,748` px,
  max Δ `50`), `ColorGroupSwitchBool` dark alloy on `FOR_MustangGT_18`
  (`19,404` px, max Δ `10`), and `0.75`-clamped Championship White on
  `HON_NSXR_92` (`34,657` px, max Δ `17`), with calipers, rotors, tyres, and
  badges untouched.

## Spare-tire reflectance, `carpaint_standard_interior` live paint, and `ch1diffnormglossalphaemissive` cutout liveries (Wave 2 M1, confirmed-static)

Disassembled the `CarLightScenario.pc.pso` programs in Steam `media/_library/Shaders.zip`
(`d3dcompiler_47`) and verified their `CBMP`/`TXMP` tables:

### 1. Spare tires (`sparetire`, `sparetirech1`, `tiretread`, `tiretread_whitewall`)

| Shader | CBMP | Key CB0[0] bindings | Clean normal-incidence reflectance `R` | PS lines |
| --- | --- | --- | --- | --- |
| `sparetire` / `sparetirech1` | `@0x5b4` / `@0x5fc` | `F0 = CB0[0][0].xyz` (`530277512`) | `D = (0.006049, 0.006049, 0.006512)`, `R = D*(1 - F0) + F0` -> sRGB `(60, 60, 61)` at `F0 = 0.04` | L685, 769-770, 789, 1695-1706, 2263 |
| `tiretread` | `@0x5b4` | Sidewall letters (`1925863744`), F0 lerp (`4132851909`) both `False` | `D = (0.001821, 0.001214, 0.002125)`, `F0 = 0.04` -> sRGB `(58, 57, 58)` (fails closed otherwise) | L137-156, L887-893 |
| `tiretread_whitewall` | `@0x6a4` | `D = 3130746511`, `F0 = 530277512` | `R = D*(1 - F0) + F0` -> sRGB `(215, 215, 215)` on `CHE_BelAir_57` SLOD whitewall | L661-700, 766-767, 788, 1695, 1706 |

Keeping spare tires on `dsf_trim_art` and decoding them inside
`fh4/materials.py:_spare_tire_swatch` covers both driving exterior and Forzavista
SLOD palettes (`fh4_forzavista.swatch` delegates to `fh4.swatch`), without routing
mounted spare tires to wheel-only `GLOBAL_Tyre`.

### 2. `carpaint_standard_interior` live paint, `UniqueBaseColorSwitchBool` guard, and `ManufacturerColors` swatches

`carpaint_standard_interiorCarLightScenario.pc.pso` (CBMP `@0x74c`) shares the
exact parameter hashes and base-colour selection branches of
`carpaint_standardCarLightScenario.pc.pso` (CBMP `@0x674`, PS L117-142): when
`UniqueBaseColorSwitchBool` (`3789039613`) and `CH1DiffuseTextureSwitchBool`
(`1902750849`) are `False`, `UniqueBaseColorColorParam` (`3933310910`, library
placeholder crimson `(87, 0, 54)` on `carpaint_standard_interior` and
orange-red `(140, 43, 14)` / `(140, 28, 4)` on `carpaint_standard`) is discarded
and `r7` selects `PaintColorGroupColorParam` (`1352962`) if `ColorGroupSwitchBool`
(`2013285020`) else `PaintColorColorParam` (`3234539552`).

* `fh4_paint.constant_paint` now admits both `carpaint_standard` and
  `carpaint_standard_interior` for non-wheel attachments, promoting unoverridden
  primary masks `(1, 4, 8, 16)` to `primary_paint = True` (never secondary masks,
  `mask == 0`, or override bundles, and keeping wheel paint strictly on
  `carpaint_standard`).
* `fh4/export.py` parses `ManufacturerColors.bin` seq=0 finish groups
  (`fh4_calipers.parse_manufacturer_groups`) into `ns["manufacturer_groups"]`, and
  `fh4_paint.apply` stamps `material.mfr_paint` on `constant_paint` non-wheel
  materials with positive paint-group masks matching seq=0 groups. Exterior and
  Forzavista primary slots still route to live selectable `body_fh4` paint; cabin
  primary slots whose `fallback_role` returns `"interior"` (e.g. `MER_SLSAMG_11`
  `doorcardlf_a:carPaint_interior`) and secondary-mask slots (e.g. `DOD_Demon_18`
  mask `256`/`512`, `DOD_Dart_68` mask `4096`, `QDA_VTech_77` mask `2`/`256`/`1024`)
  receive their exact stock `ManufacturerColors` swatch.
* `fh4/materials.py:_carpaint_swatch` extends the `UniqueBaseColorSwitchBool == False`
  and `CH1DiffuseTextureSwitchBool == False` guard to both shaders and never falls
  through to a disabled `UniqueBaseColorColorParam`, recovering authored `mask == 0`
  colours (e.g. silver `(240, 240, 240)` spare rim on `JEE_Wrangler_12` and matte
  black `(25, 25, 27)` hood vent on `FOR_SVTRaptor_12`).

### 3. `ch1diffnormglossalphaemissive` exterior cutout liveries and badges

`ch1diffnormglossalphaemissiveCarLightScenario.pc.pso` (CBMP `@0x794`, TXMP `@0xa6c`,
PS L166-214, L795, L855-882, L2356) drives exterior coplanar livery/badge cutouts
such as `FOR_SVTRaptor_12`'s rear half-door and bedside graphics (`for_livery_053_opac`),
`QDA_VTech_77` (`VTech_TurboR`), and `LAM_DiabloGTR_99` (`doorTag`).

* `fh4_badge_bake` adds confirmed-static baking for `ch1diffnormglossalphaemissive`
  (kept outside `SHADERS` so cabin badges in `fh4/sheets.py` and Forzavista keep
  their existing owners) requiring `USE_OPACITY (2797540840) is True`,
  `OVERLAY (4285728127) is False`, `DIFFUSE_MAP (259058124) is False`,
  `EMISSION_MAP (2582529718)` matching `flatcolor_maskonechnblack_*.swatchbin`, and
  matching positive finite tilings across all active maps:
  - `D = clamp(t17, 0.02, 0.75) * CB0[0][0] (524203945)` if `BASE_MAP (83425786)` else `CB0[0][1] (4111874494)`
  - `F0 = lerp(CB0[0][2] (2434032491), CB0[0][3] (237580586) * CB0[0][4] (530277512), t18.r)` if `LERP (1898331831)` else `CB0[0][3] * CB0[0][4]`
  - `A = t16.r (1770825295)`, `clamp_alpha = False` (`S1[1]` is `g_samplerLinearWrap`), encoded with `FORZA_Decal`'s normal-incidence gloss bias inversion.
* `fh4_ext_badges.is_exterior_badge` admits exterior non-primary
  `ch1diffnormglossalphaemissive` draws whose `USE_OPACITY` is `True` and `OPACITY`
  path matches `fh4_forzavista._art_path`. Multi-island wrapped UVs (e.g.
  `FOR_SVTRaptor_12` `bodyLivery_a_LOD3/4` with UVs shifted by `(-28, -8)`) shift
  cleanly under `_shift_wrap_islands`.

### 759-car stock replay and paired fleet builds

Replayed all 759 stock FH4 player scenes (`72acff05` vs after, `nice -n 19` on
`ocean`; 0 errors, peak `Sheets.cells` `74 -> 76` against the `128` budget,
unresolved car/slot pairs `5,366 -> 3,727`, 701 cars affected across the union,
58 genuinely untouched):

| Target | Changed cars | Key verification |
| --- | ---: | --- |
| Spare tires (`sparetire`/`sparetirech1`/`tiretread`/`tiretread_whitewall`) | 72 (39 driving-ext + 33 SLOD-only) | `0` remaining unhandled `*tire*` draws; `JEE_Wrangler_12` `(60, 60, 61)`, `CHE_BelAir_57` SLOD whitewall `(215, 215, 215)` |
| `carpaint_standard_interior` primary paint | 563 | Primary-slot crimson `(87, 0, 54)` `563 -> 0`; Forzavista crimson cars `331 -> 0`; live-paint Forzavista tris `1,592,963 -> 2,975,674` |
| `ManufacturerColors` seq=0 swatches & `mask == 0` guard | 128 cabin / 200 secondary / 321 `cp` + 152 `cpi` `mask == 0` | `MER_SLSAMG_11` doorcard `(210, 14, 26)`, `DOD_Demon_18` secondary `(38, 38, 41)`, `JEE_Wrangler_12` spare rim `(240, 240, 240)` |
| `ch1diffnormglossalphaemissive` `_art_path` cutouts | 149 (737 draws) | `0` atlas overflows; only `4` draws rejected across all 759 cars (`ALF_P3_34` `OVERLAY=True`, failing closed) |

Paired `--host-free` builds on `ocean` (`72acff05` vs after):
* **3 Xbox controls** (`ACU_IntegraR_01@fm4`, `ACU_NSX_05@fm4`, `ALF_8C_08@fh1`):
  100% byte-identical (`dngvehicles.sp` SHA-256 `ef2654f8f5b3a3cc...`).
* **9 FH4 cars** (`JEE_Wrangler_12`, `FOR_SVTRaptor_12`, `ACU_RSXTypeS_02`,
  `MER_SLSAMG_11`, `DOD_Demon_18`, `QDA_VTech_77`, `MAZ_MX5_16`, plus controls
  `BMW_M4_14` and `BMW_i8_15`): all 18 packages pass `dsfcar.validate == []` and
  `upvh.lint_vehicle == 0`. `BMW_M4_14` is 100% byte-identical across all package
  members and all 3 VEHC kinds; both `BMW_M4_14` and `BMW_i8_15` have `0` changed
  pixels across all 7 ClearDay physical views. ClearDay physical renders confirm:
  - `JEE_Wrangler_12`: `rear` `15,823` px (max Δ `252`), `rear3q` `11,297` px (max Δ `255`) — dark rubber spare tire and silver alloy spare rim;
  - `FOR_SVTRaptor_12`: `side` `11,883` px (max Δ `214`), `rear3q` `8,608` px (max Δ `180`) — cutout side/half-door/hood livery graphics over live red paint;
  - `QDA_VTech_77`: `front3q` `8,157` px (max Δ `174`), `side` `5,149` px (max Δ `251`), `rear3q` `4,311` px (max Δ `171`) — `VTech_TurboR` cutout + gold secondary paint;
  - `DOD_Demon_18`: `rear3q` `5,195` px (max Δ `109`) — satin-black secondary trunk instead of orange-red placeholder;
  - `MER_SLSAMG_11`: `doorcard` `2,755` px (max Δ `168`) — body-red doorcard instead of crimson `(87, 0, 54)`;
  - `ACU_RSXTypeS_02`: exposed engine bay `2,857` px (max Δ `246`) — live blue body paint instead of crimson `(87, 0, 54)`;
  - `MAZ_MX5_16`: `rear` `44` px (max Δ `108`) — crisp Skyactiv cutout badge.

## Exterior livery decals, windshield banners, and `ManufacturerColors.bin` `seq=0` material refs (confirmed-static)

Disassembled `carpaint_standard`, `carpaint_standard_flakeglossmask`,
`carpaint_liverylerp`, `car_windsheildbanner`, and `car_windsheildbanner_livery`
`CarLightScenario.pc.{vso,pso}` from Steam `media/_library/Shaders.zip`
(`d3dcompiler_47`) and audited all 759 stock FH4 player scenes.

### 1. Confirmed-static DXBC bake equations (`fh4_badge_bake.py`)

All five shaders stay outside `fh4_badge_bake.SHADERS` so cabin badges
(`fh4/sheets.py`) and Forzavista (`fh4_forzavista.py`) keep their existing
owners untouched. `fh4_badge_bake._decode` adds `DXGI 71` (`BC1_UNORM`, 8 B/block,
linear) alongside `DXGI 72` (`BC1_UNORM_SRGB`). `fh4_paint.bind` retains
type-0 metallic flake F0 (`2752865311`) in `ShaderParameter.deserialize`.

| Shader | Active guard | Clean normal-incidence reflectance `R_fh4` | Coverage `a` |
| --- | --- | --- | --- |
| `carpaint_standard` | `1902750849=True`, `3789039613=False`, `4030612271=False`, real `t17` (`3165326196` or `mfr_livery_t17`) | `r7 = t17.rgb`, `D = clamp(r7 * 1948413061, 0, 0.75)`, `R_base = (1 - w_m)*D + w_m*(r7 * 2752865311)` (`w_m = 2263846833`, dielectric `D` if `2752865311` absent), `R_fh4 = R_base * 0.96 + 0.04` | `3780761211=False`: `1.0`; `True`: `saturate((t17.a - 0.3) * 2.5)` (PS L160–163 unconditionally overwrites `r1.w` with `T8[17].a`, ignoring `UseDiffuseAlphaBool` and `T7[16]`) |
| `carpaint_standard_flakeglossmask` | Same as `carpaint_standard` | Same as `carpaint_standard` | `3780761211=False`: `1.0`; `True`: `saturate((t17.a - 0.2) * 7.501876)` |
| `carpaint_liverylerp` | `1902750849=True`, real `t17` | PS L138–150, L177, L211–219: `base = 3234539552 * 1948413061`, `D = clamp(lerp(base, t17.rgb, t17.a), 0, 0.75)`, `w_eff = w_m * (1 - t17.a)`, `R_base = (1 - w_eff)*D + w_eff*(3234539552 * 2752865311)`, `R_fh4 = R_base * 0.96 + 0.04` | `3780761211=False`: `1.0`; `True`: `t17.a` (straight through, no ramp) |
| `car_windsheildbanner` / `car_windsheildbanner_livery` | Boolean `94634471` and `3780761211`; real non-placeholder `t17` whenever either switch is `True` | `D = t17.rgb` if `94634471` else `1472405926`, `F0 = 2475239088`, `R_fh4 = D*(1 - F0) + F0` | `3780761211=False`: `1.0`; `True`: `t17.a` (straight through, no ramp) |

All five use `tiling = (1, 1)` and `clamp_alpha = False` (`S7[12]` = `WRAP`),
followed by the existing `FORZA_Decal` normal-incidence gloss bias inversion.

### 2. `ManufacturerColors.bin` `seq=0` materialbin refs (`fh4_paint.py`, `fh4/export.py`)

`fh4_paint.parse_manufacturer_materials(mfr_data)` retains both `(r, g, b)` and
the `.materialbin` ref path for every `seq=0` layer into
`ns["manufacturer_materials"]`. `fh4_paint._read_material_flags` preserves both
the filtered `paint_flags` (excluding scene override bundles) and the unfiltered
`raw_paint_flags` on each `CarRenderModel11` attachment. In `fh4_paint.apply`
(non-wheel attachments), every material records `raw_paint_mask` (when present)
and `paint_mask` (when unoverridden), and positive unoverridden masks matching a
`seq=0` layer load the cached ref `.materialbin` (failing closed on
missing/unreadable refs):

| `seq=0` ref condition | Materialbin `t17` state | Action | 759-car count |
| --- | --- | --- | --- |
| `ref.shader_name == "nodraw"` (`nodraw.materialbin` / `nostripe.materialbin`) | Any | Set `mfr_nodraw = True`; `_pre_lens_role` returns `None` (suppressed in both exterior and DriverEye) | 289 draws (10 cars, e.g. `ast_vulcan_16`, `343_Warthog_15` `mask=1048576`) |
| `ref` is solid (`CH1DiffuseTextureSwitchBool=False` or `carpaint_pbc`) | Placeholder (`defaultch1_diff`, `defaultshader*`, `ch1_normao_diffopac_diff`, or empty) on `carpaint_standard` / `_flakeglossmask` with `ch1d=True` | Set `mfr_solid_override = True` and `mfr_paint` from `ref`'s linear `PaintColorColorParam` (`3234539552`, sRGB-encoded) when `ref` is a solid `carpaint_standard` with unique/group switches off (e.g. `DOD_ViperSRT10ACR_08` Viper Red `(232, 30, 25)`, `FOR_Coupe_32` Cream `(233, 224, 181)`), falling back to `mfr_rgb` for `carpaint_pbc` (e.g. `fer_fxxk_16`) | 302 draws (15 cars, e.g. `AMC_Hornet_74`, `DOD_ViperSRT10ACR_08`, `FOR_Coupe_32`, `fer_fxxk_16`) |
| `ref` has `CH1DiffuseTextureSwitchBool=True` with real non-placeholder `ref.t17` | Placeholder `t17` on `carpaint_standard` / `_flakeglossmask` with `ch1d=True` | Store both `mfr_livery_t17 = ref.t17` and `mfr_livery_ref = ref_obj`; `fh4_paint.effective_livery_params(mat)` binds `ref_obj`'s shader name and parameters (`CH1AlphaSwitchBool`, `DiffuseScale`, `PAINT_METALLIC_WEIGHT`, `PAINT_METALLIC_F0`, etc.) across admittance, baking, and swatch fallback (fixes opaque `DOD_ViperACR_16` wing + red driver stripe, metallic opaque `jee_cj5renegade_76`, and cutout `PON_GTOJudge_69`) | 158 draws (8 cars, e.g. `DOD_ViperACR_16`, `jee_cj5renegade_76`, `PON_GTOJudge_69`) |
| Any non-`nodraw` ref | Real non-placeholder modelbin `t17` | Keep modelbin's real `t17` (e.g. `HOL_SandmanHQ_74`, `TG_TrackTor_18`, `KOE_Agera_11`) | Preserved |

### 3. Swatch fail-safe, admittance guard, and mip-step atlas packing

* **`swatch()` & `_carpaint_swatch()` fail-safe (`fh4/materials.py`)**:
  `swatch()` resolves `(shader, params)` via `_effective_swatch_params(mat)`
  when `mfr_livery_ref` is attached so fallback scans never read disabled
  placeholder modelbin parameters (even if a ref enables
  `UniqueBaseColorSwitchBool=True` or uses another shader). `_carpaint_swatch`
  covers `carpaint_standard`, `carpaint_standard_interior`,
  `carpaint_standard_flakeglossmask`, and `carpaint_liverylerp`. Whenever
  `UniqueBaseColorSwitchBool` (`3789039613`) is `False`, never returns
  `(False, None)` to fall through to `swatch()`'s blind scan of unused red
  `UniqueBaseColorColorParam` `(140, 28, 4)` / `(140, 43, 14)`; textured
  fallbacks (e.g. DriverEye `InteriorWindows`) resolve from visible-texel linear
  mean of `t17`, else `mfr_paint`, else `PaintColorColorParam` /
  `PaintColorGroupColorParam`, else `None`. `carpaint_liverylerp` never falls
  through to neon-green `PaintColorGroupColorParam` `(0, 1, 0)`.
* **Admittance (`fh4_ext_badges.is_exterior_badge`)**: Rejects `mfr_nodraw`,
  `mfr_solid_override`, and primary full-body panels whose `paint_mask` OR
  unfiltered `raw_paint_mask` is in `PRIMARY_PAINT_MASKS` (`{1, 4, 8, 16}`) AND
  `mat.name.lower().split("|")[0] == "carpaint"`. Checking `raw_paint_mask`
  keeps scene-overridden primary body panels (`FOR_FiestaSTRX43_15`
  hood/bumperf/trunk/wing/skirts/doorhandles, `FOR_FocusRSRXG10_16` door
  handles) on `body_fh4` instead of punching cutout holes, while continuing to
  admit scene-overridden secondary overlays (`raw_paint_mask == 2` on
  `FOR_2_GT40_66` and `EXO_ExocetOffRoad_18`) and named livery slots
  (`POR_23_917_71` `carPaint_livery`).
* **Mip-step downsampling (`fh4_ext_badges._pack`)**: Mirrors
  `fh4/sheets.py:_pack_badges` on oversized cells first (e.g.
  `2048^2`/`4096^2` liveries whose padded bounds exceed `2048`), then on the
  largest-area group whose padded cell can still shrink, preserving smaller
  native `badge_*` cells at full resolution. Cutout tiles (`is_cutout=True`)
  use alpha-weighted RGB box downsampling (`sum(rgb * a) / sum(a)` where
  `sum(a) > 0`, straight mean of `a`, unweighted RGB fallback when all 4 alpha
  are zero) to prevent dark border fringe halos on black-background cutout
  liveries (`HON_CivicGRC_H4_16`, `VW_Baja_70`, `MAZ_Twerkstallion_92`,
  `NIS_232_240SXFD_96`); opaque tiles keep `dds.downsample`.

### 4. 759-car audit and paired `--host-free` verification (`81e21c64` vs after)

Replayed all 759 stock FH4 player scenes on `ocean` (`nice -n 19`, 0 errors):

| Metric | Before (`81e21c64`) | After |
| --- | ---: | ---: |
| Unused red exterior draws (`carpaint_standard` / `_flakeglossmask`) | 4,912 draws (183 cars) | 0 draws (0 cars) |
| Unused red DriverEye draws (`carpaint_standard` / `_flakeglossmask`) | 519 draws (146 cars) | 0 draws (0 cars) |
| Neon-green `(0, 255, 0)` `carpaint_liverylerp` draws | 134 draws (7 cars) | 0 draws (0 cars) |
| Direct or `mfr_nodraw` `nodraw` draws emitted | 59 direct (17 cars) + 289 `mfr_nodraw` (10 cars) | 0 draws (0 cars) |
| Solid-white `(255, 255, 255)` `car_windsheildbanner*` exterior draws | 279 draws (38 cars) | 0 (all 374 banner draws routed via `fh4_ext_badges`) |
| `defaultch1_diff` checker bakes | — | 0 draws (0 cars) |
| Admitted livery/banner draws (`fh4_ext_badges`) | 0 | **5,478** draws across **192** cars (`4,490` cutout + `988` opaque, `0` rejected) |

Breakdown of admitted `fh4_ext_badges` draws (`sheets._collect_badges`):
`carpaint_standard` 4,846 draws (186 cars), `car_windsheildbanner_livery` 229
(35 cars), `carpaint_liverylerp` 164 (7 cars), `car_windsheildbanner` 145
(27 cars), `carpaint_standard_flakeglossmask` 94 (3 cars). (The exact −49 draw
delta from the initial 5,527 count is 41 scene-overridden primary body-panel
draws on `FOR_FiestaSTRX43_15` + 8 overridden door-handle draws on
`FOR_FocusRSRXG10_16` kept on `body_fh4` via `raw_paint_mask`.) On
`FOR_14_FiestaGRC_17`, all exterior livery draws, both windshield banners, and
both native badges pack into 6 cells inside a `2048×2048` atlas with 0
rejections.

Paired `--host-free` builds on `ocean` (`81e21c64` vs after) passed
`dsfcar.validate == []` on all verified cars, with both unchanged controls
(`POR_914_70`, `HON_CivicTypeR_18`) 100% identical across every VEHC chunk:

* Initial 9-car batch: `FOR_14_FiestaGRC_17`, `AUD_2_SportQuattro_86`,
  `FOR_88_MustangRTRFD_18`, `POR_23_917_71`, `ast_vulcan_16`, `AMC_Hornet_74`,
  `DOD_ViperACR_16`, plus unchanged controls `POR_914_70` and
  `HON_CivicTypeR_18`.
* Review follow-up 10-car batch: `DOD_ViperACR_16` (opaque black center stripe,
  red driver-side stripe, and intact black+red ACR wing), `FOR_FiestaSTRX43_15`
  (full Hoonigan/Monster livery + intact primary body panels with 0 cutout
  holes), `FOR_FocusRSRXG10_16` (full livery + intact door handles),
  `DOD_ViperSRT10ACR_08` (Viper Red `(232, 30, 25)` wing accent),
  `FOR_Coupe_32` (Cream `(233, 224, 181)` pinstripes), `PON_GTOJudge_69`
  (cutout Judge side decals), `jee_cj5renegade_76` (opaque metallic Renegade
  hood/side stripes), `HON_CivicGRC_H4_16` (clean alpha-weighted cutout rally
  decals), plus unchanged controls `POR_914_70` and `HON_CivicTypeR_18`
  (`changed_kinds=[]`).

## Cabin white-material fixes: `int_ch1_normdiffuseopacity` / `ART[OPACITY]` and `lod1interior` (Part of #1240, confirmed-static)

Disassembled `int_ch1_normdiffuseopacityCarLightScenario.pc.pso`,
`w_int_ch1_normdiffuseopacityCarLightScenario.pc.pso`, and
`lod1interiorCarLightScenario.pc.pso` from Steam `media/_library/Shaders.zip`
(`tools/re/gpch.py`, `d3dcompiler_47`) and matched their `CBMP`/`TXMP` tables
across all 759 stock FH4 player scenes.

### 1. `int_ch1_normdiffuseopacity` & `ART[OPACITY]` cutouts (`materials.py`, `sheets.py`)

`int_ch1_normdiffuseopacity` (`CBMP @0x74c`, 15 entries; `TXMP @0x898`, 3 entries)
and `w_int_ch1_normdiffuseopacity` (`CBMP @0x77c`, `TXMP @0x8f4`, PS L110–127,
L170–178):

| Register / Slot | Hash (dec) | Type | Role in `CarLightScenario.pc.pso` |
| --- | ---: | ---: | --- |
| `CB0[0][0].xyz` | `4111874494` | 1 (Color) | `DIFFUSE_COLOR` (used when `[7].x` is `False` and `[7].y` is `False`) |
| `CB0[0][1].xyz` | `2395847380` (`2475239088` on `w_`) | 1 (Color) | Metallic base factor when `[7].y` (`IS_METAL`) is `True` |
| `CB0[0][2].xyz` | `1559741323` | 0 (Vector) | Metallic F0 multiplier (`F0 = [1] * [2]`, `D = 0` when `IS_METAL` is `True`) |
| `CB0[0][3].xyz` | `707099360` | 1 (Color) | Dielectric F0 when `IS_METAL` is `False` |
| `CB0[0][4].zw` | `1334899531` | 0 (Vector) | `OPACITY_TILING` (`UV0 * [4].zw` for `T5[16]`) |
| `CB0[0][7].x` | `94634471` | 3 (Bool) | `USE_DIFFUSE_NORM`: `True` selects `T6[17]` (`3165326196`) RGBA and skips `T5[16]` |
| `CB0[0][7].y` | `2560295535` | 3 (Bool) | `IS_METAL`: `True` sets `D = 0, F0 = [1] * [2]`; `False` uses dielectric `D` + `[3]` |
| `CB0[0][8].y` (`[8].z` on `w_`) | `2797540840` | 3 (Bool) | `USE_OPACITY`: `False` forces opacity `= 1.0` |
| `T5[16].r` | `1770825295` | 6 (Texture) | `OPACITY_MAP` sampled at `UV0 * [4].zw` when `[7].x` is `False` |

* **`_ndop_swatch`**: When `[7].x` (`USE_DIFFUSE_NORM`) is `False`, evaluates
  exact normal-incidence `reflectance(D, F0)` from `[1] * [2]` with `D = 0` when
  `IS_METAL` is `True`, or `D = [0], F0 = [3]` when `IS_METAL` is `False` (and
  linear mean of `T6[17]` when `[7].x` is `True` and `IS_METAL` is `False`).
* **Active cutout gating (`art_opacity_state` / `_art_slot_role`)**: Only
  routes `ART[OPACITY]` slots to `"cockpit_badge"` when opacity is genuinely
  active (`USE_OPACITY` / `3417561480` is not `False`, and when `[7].x` is not
  `True` and `OPACITY_TILING == (0, 0)` samples texel `(0, 0)` of `OPACITY_MAP`:
  opaque `>= 128` falls through to opaque `interior` / `dsf_trim_art`;
  transparent `< 128` suppresses with `None`). Fixes `55` non-cutout draws on
  `31` cars (including `AUD_S1_15` `dashPad_a_LODS0` and
  `centerStackStructure_a_LODS0`, whose `OPACITY_TILING = (0, 0)` sampled solid
  opaque texel `255` as white cutout panels).
* **Colour tinting & key separation (`Sheets._art_uv`, `Sheets.plan`)**: Every
  `OPACITY` slot in `_art_uv()` now tints its RGB with `swatch(self.ns, mat)`
  (falling back to `"white"` only when `swatch` is `None`), instead of hardcoding
  `"white"` for all non-heater slots. `Sheets.paths` and `Sheets.plan` slot
  counting key `ART[OPACITY]` entries by `(name, path, colour)` so distinct
  swatches sharing one opacity texture (e.g. `AUD_S1_15` `symbols_embossed`
  `(203, 203, 203)` vs `(57, 57, 57)`) get separate atlas cells without
  overwriting each other (`62` cars gain split colour cells; `0` overflows).

### 2. `lod1interior` DXBC reflectance decode (`materials.py`)

`lod1interiorCarLightScenario.pc.pso` (`CBMP @0x5fc`, 1 entry; `TXMP @0x614`, 2
entries; PS L104–108) samples `T5[16]` (`2165207588` `DIFFUSE`) and computes:

```text
D  = 0.6 * t16.rgb * (1 - t16.a)
F0 = clamp(t16.a, 0.005, (0.549585, 0.556114, 0.554256))
R  = D * (1 - F0) + F0
```

`_lod1_interior_swatch` decodes `T5[16]` directly (cached per car and texture
path; handles DXGI 99 `BC7_UNORM_SRGB`, DXGI 98 `BC7_UNORM`, DXGI 72
`BC1_UNORM_SRGB`, DXGI 71 `BC1_UNORM`, DXGI 77 `BC3_UNORM`, DXGI 28
`R8G8B8A8_UNORM`, failing closed on missing or unreadable textures) and computes
the linear area mean of `R`. Resolves `6,193 / 6,197` draws (`1,258,552` tris)
across `753 / 759` stock player cars (the remaining `4` draws / `584` tris have
missing texture paths in their Forza archives and fail closed).

### 3. 759-car audit and paired `--host-free` verification (`25df22a2` vs after)

Replayed all `759` stock FH4 player scenes on `ocean` (`nice -n 19`, `0` errors,
`0` atlas overflows):

| Fix | Before (`25df22a2`) | After |
| --- | ---: | ---: |
| 2A `ART[OPACITY]` active cutouts tinted by `swatch()` | 0 (all hardcoded `"white"`) | 342 cars (1,262 draws, 76,442 tris); 62 cars split colour keys |
| 2A `USE_OPACITY=False` / `OPACITY_TILING=(0,0)` non-badge | 0 | 31 cars (55 draws, 4,840 tris) |
| 2A `int_ch1_normdiffuseopacity` exact DXBC reflectance | 0 | 753 cars |
| 2D `lod1interior` `T5[16]` DXBC decode | 0 resolved (6,197 unresolved / 1,259,136 tris) | 753 cars (6,193 draws, 1,258,552 tris; 4 missing-path fail-closed) |

Paired `--host-free` fleet builds on `ocean` (`25df22a2` vs after) for `AUD_S1_15`,
`POR_914_70`, and unchanged negative control `LEG_F40_19` passed
`dsfcar.validate == []` on all `6` packages:

* `LEG_F40_19` (negative control): `changed_vehc=[]`, byte-identical unpacked
  `car.sp` (`15,462,400 B`), `0` changed pixels (`max_d = 0`) across `driver_dash`
  and `full_lod2_front3q`.
* `AUD_S1_15`: interior `cockpit_badge` `265 -> 234` tris (`-31` tris moved off
  cutout badge back to opaque `_Interior`). ClearDay physical renders confirm
  `cabin_wide` `1,725` px (`max_d = 185` — white dashboard-top cutout bar gone)
  and `full_lod2_front3q` `4,448` px (`max_d = 168` — white LOD2 interior
  replaced with dark charcoal).
* `POR_914_70`: `driver_dash` `7,137` px (`max_d = 165` — hardcoded white
  seatbelts fixed to charcoal) and `full_lod2_front3q` `7,765` px
  (`max_d = 223` — white LOD2 interior fixed to dark charcoal).

## Exterior neutral bare-metal conductors routed to `chrome` (`GLOBAL_LOD_Chrome`, confirmed-static)

Previously, `fh4/materials.py` (`ROLES`) mapped only the exact DCC slot name
`"chrome"` to `"chrome"`. Every other exterior neutral bare-conductor slot
(`ID10_metal_smooth`, `ID11_chrome`, `ID07_painted_metal_RGH`,
`ID24_blackGlass`, `aluminum_rgh`, `chrome_satin`, `screw_003`, `weldSeam`,
etc.) fell through `fallback_role()` to `"dsf_trim_art"`, where `swatch()`
encoded specular normal-incidence reflectance $R = F_0 \approx 0.913$ (aluminum)
as sRGB `(245, 246, 246)` or $F_0 \approx 0.55$ (chrome) as `(196, 197, 196)`.
Under DSF's Lambertian `Chassis` shader, high diffuse albedo blows out to flat
glowing white (for example, `MER_XClass_18`'s entire pickup bed tonneau cover
`ID10_metal_smooth` + `rp=0x38` ridge overlay `ID24_blackGlass`, front grille
bars, skid plate, side running boards `ID11_chrome`, door handles, and rear
bumper chrome).

### 1. Shared physical-conductor predicate (`fh4/materials.py`, re-exported in `fh4_forzavista.py`)

Moved `_pure_metal_diffuse_f0(ns, mat)` and `is_pure_metal_chrome(ns, mat)`
from `fh4_forzavista.py` into `fh4/materials.py` (re-exporting both in
`fh4_forzavista.py` for SLOD and test compatibility), reusing the confirmed-static
PBR conductor criterion from `research/fh4-forzavista.md`:

* **Diffuse bound**: $0 \le \max(D) \le 0.02$ (zero diffuse on pure-metal,
  clearcoat-metal, and metallic NDOP shaders, or Forza's `0.0048` black diffuse
  floor on `int_simplediffuse` / `int_ch2_simplenormalao_glossvar*` /
  `ch2diffnormglossalphaemissive`).
* **Conductor $F_0$ floor**: $\min(F_0) \ge 0.50$ (above all dielectrics
  $F_0 \le 0.08$ and dark gunmetals, capturing Fe `0.56`, Cr `0.55`, Ti `0.54`,
  Ni `0.66`, Al `0.91`, Ag `0.97`).
* **Achromatic guard**: $(\max(F_0) - \min(F_0)) \le 0.10 \cdot \max(F_0)$
  because DSF's `GLOBAL_LOD_Chrome` / `GLOBAL_Chassis_Chrome` is achromatic,
  keeping tinted conductors (brass, copper, gold) colored on the diffuse atlas.
* **Paint/override guard**: fails closed (`False`) whenever `mat.primary_paint`
  or `mat.mfr_solid_override` is `True`, and on any non-finite or boolean
  parameter value.
* **`(w_)int_ch1_normdiffuseopacity` extension**: added `_ndop_diffuse_f0`
  matching `int_ch1_normdiffuseopacityCarLightScenario.pc.pso` and
  `w_int_ch1_normdiffuseopacityCarLightScenario.pc.pso` (PS L122–127 above):
  when `IS_METAL` (`2560295535`) is `True`, $D = (0, 0, 0)$ and
  $F_0 = [1] \times [2]$ (`2395847380` on `int_ch1_normdiffuseopacity`,
  `2475239088` on `w_int_ch1_normdiffuseopacity`, multiplied by `1559741323`).

### 2. Exterior-only promotion, DriverEye isolation, and atlas hygiene (`fh4/materials.py`, `fh4/parts.py`)

* **`_mesh_role` / `exterior_pure_metal`**: runs strictly after `role(...)`,
  `hood_gauge_cover`, `passive_lamp_lens`, `cockpit_backfacing_role`, and
  `backing_technique(...)`, promoting only exterior (`bool(lods)`) fallback
  `dsf_trim_art` draws matching `is_pure_metal_chrome(sheets.ns, mat)` to
  `"chrome"`. Higher-priority roles (`body_fh4`, `window`, `black_glass`,
  `fh4_reflector`, `detail_glass_fh4`, emitters, `interior`) and planned
  `fh4_ext_badges` routes (`_exterior_draw` overrides `tech` with
  `route.material`) keep precedence. Both opaque `rp=0x11` and unclaimed
  `rp=0x38` bare-metal overlays are promoted.
* **DriverEye isolation (`_view_roles`, `read_parts`)**: for shared draws with
  both `lods` and `driver=True` (`5,109` draws across `701` cars, e.g. wing
  mirrors, pillars, doorsills), exterior LODs receive `"chrome"` while
  DriverEye keeps `drv_tech = "dsf_trim_art"` and its original diffuse swatch
  UV0.
* **Atlas hygiene**: exterior-only promoted draws (`drv_tech != tech and not
  driver`) pass `chrome=True` to `mesh_data(...)`, avoiding dead solid swatch
  allocations in `Sheets.cells` while leaving existing `ROLES["chrome"]` draws
  and shared DriverEye draws untouched.

### 3. 759-car stock audit and paired `--host-free` verification (`3fa2df0c` vs after)

Replayed all `759` stock FH4 player scenes on `ocean` (`nice -n 19`, `0` errors):

| Metric | Result |
| --- | ---: |
| Promoted player cars (`rp=0x38` cars) | **753 / 759** (`701`) |
| Promoted draws (`rp=0x11` / unclaimed `rp=0x38`) | **29,422** (`20,833` / `8,589`) |
| Promoted triangles (total / LOD1) | `5,428,557` / `4,685,526` |
| Shared exterior+DriverEye draws kept intact in DriverEye | `5,109` (`0` cabin diffs across all `759` cars) |
| Dead swatch cells saved (`Sheets.cells`) | `268` across `235` cars (`0` grew; peak `85 -> 84`) |
| False positives (`carpaint*` / tinted metal / badge override) | `0` / `0` / `0` |

Breakdown of the `29,422` promoted exterior draws by shader:
`ext_simplemetal` (`9,859`), `m_ch1normglossalphaemissive` (`9,615`),
`m_ch2normglossalphaemissive` (`6,841`), `int_simplediffuse` (`972`),
`int_ch1_normdiffuseopacity` (`833`), `int_ch2_simplenormalao_glossvar` (`681`),
`int_m_ch1normglossalphaemissive` (`342`), `int_m_ch2normglossalphaemissive`
(`191`), `clc_ch2norm_ch1knockoutmask` (`50`), `w_int_ch1_normdiffuseopacity`
(`22`), `int_ch2_dualmetal_rtintmap` (`12`), `int_clc_metalch2normalch1mask`
(`4`).

Paired `--host-free` builds on `ocean` (`3fa2df0c` vs after):

* **Xbox control (`ACU_IntegraR_01@fm4`)**: 100% byte-identical
  (`dngvehicles.sp` SHA-256 `665004990306c025a74081f89d6466053baa38f56a7e7470ade620b9ceb661db`).
* **5 FH4 cars** (`MER_XClass_18`, `FOR_SVTRaptor_12`, `AUD_S1_15`,
  `FER_355Berlinetta_94`, and white `carpaint_standard` trim control
  `FOR_MustangGT500_13`): all `10` packages pass `dsfcar.validate == []`.
  ClearDay physical renders confirm `0` changed pixels (`max_d = 0`) in
  DriverEye (`entry="interior"`) on all `5` cars:
  - `MER_XClass_18`: `bed_high` `20,970` px (`max_d = 252`), `rear3q`
    `12,290` px (`max_d = 231`), `front3q` `9,374` px (`max_d = 236`), `side`
    `8,697` px (`max_d = 231`) — tonneau cover (`ID10_metal_smooth` +
    `ID24_blackGlass`), grille bars, front skid plate, running boards
    (`ID11_chrome`), door handles, and rear bumper step draw as metallic chrome
    while dark satin dielectric `ID15_metal_satin` stays unchanged;
  - `FOR_SVTRaptor_12`: `side` `7,082` px (`max_d = 234`), `front3q` `6,633` px
    (`max_d = 241`), `rear3q` `5,047` px (`max_d = 251`), `bed_high` `4,549` px
    (`max_d = 246`) — skid plate and running boards draw as chrome with cutout
    livery graphics intact;
  - `FER_355Berlinetta_94`: `rear3q` `166` px (`max_d = 99`), `front3q` `145`
    px (`max_d = 95`), `side` `10` px (`max_d = 95`);
  - `AUD_S1_15`: `0` changed pixels across `front3q`, `rear3q`, `side`, and
    `drivereye`;
  - `FOR_MustangGT500_13` (white `carpaint_standard` trim control): `0` changed
    pixels in `front3q`, `side`, and `drivereye` (white racing stripes intact;
    `136` px rear bare-metal trim in `rear3q`).
