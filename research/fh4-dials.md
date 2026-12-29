# FH4 printed dial faces (#986, confirmed-static)

The 2012 Ascari KZ1R has a two-triangle digital odometer and a separate
164-triangle printed cluster. In the packed #980 cockpit every corner
of the latter sampled (0.03125, 0.001953125), a single white swatch.
The source binds `gauge_diff`. The existing `gauges_diff` filename test
misses it and many numbered maps. Preserve that test for the cars it
already covers, including other shaders such as `w_int_gauges`.

## Binding and base colour

In `media/_library/Shaders.zip`, inspect `int_gauges/int_gauges.shaderbin`
and disassemble the corresponding `CarLightScenario.pc.vso` and
`.pso` with `tools/re/gpch.py`'s `disassemble`.

| Table and offset | Key | Binding |
| --- | ---: | --- |
| TXMP 0x656 | 2165207588 | t16 diffuse |
| CBMP 0x5e4 | 1972415244 | byte 16, diffuse tiling |
| TXMP 0x66c | 3930519298 | t17 lit artwork |
| CBMP 0x5fa | 1447328092 | byte 24, lit tiling |
| CBMP 0x63c | 423718142 | byte 48, controller index |

The VS writes `o0.xy = v2.xy * CB0[1][1].yw + CB0[1][1].xz`
from TEXCOORD0. The pinned reader already expands the mesh transform
and flips V. The PS multiplies `v0.xyxy` by `CB0[0][1].xyzw`, sampling
t16 on xy and t17 on zw. It clamps t16 RGB to [0.001, 0.75] in linear
light. The indexed controller times t17 alpha blends the two colours
and gates a separate emission term. With the controller off the base is
the clamped diffuse alone. Output alpha is t16 alpha times a global
factor. This pass has no discard.

Use that base as DSF artwork. DXGI 98 is linear BC7 and 99 is sRGB
BC7. Decode the latter before the clamp and encode both for the DSF
sRGB sampler (DDS caps bit 15, Driver.exe 0xbc3b3c). Byte 64 becomes
137 or 64 respectively. Black and white become 3 and 225. Preserve
alpha separately and reject maps with any texel below the converter's
`PAINT_THROUGH_ALPHA` because those may be replaced on the chassis
atlas. The three built faces use the normal cabin material and LOD 1
chassis material. The technique name `gauge_emissive` selects the
existing texture path. It adds no light. DSF supplies lighting and
compression. The Ascari cockpit DDS is DXT1 with caps 0x409008, so it
cannot retain continuous alpha. Clamping per texel before filtering
also differs from FH4 at edges. This leaves the t17 lit state open.

## Boundaries and coverage

Enumerate stock player scenes with `fh4.stock`, `fh4_paint.apply` and
`selected_meshes`. Count DriverEye `int_gauges` draws in Gauges and
Dash before and after `Sheets.plan`, passing the sheet into `role`.
In 759 cars there are 647 draws on 604 cars. The old path covered
503 on 482 cars. Of 144 misses, exclude 21 Dash draws. All 123
remaining Gauges draws have pass 0x38, unit diffuse tiling and LOD 1
as well as DriverEye. For each R16G16_UNORM axis check both offset
and offset + scale against [0.5/size, 1 - 0.5/size]. This keeps the
base bilinear footprint inside the texture without inferring wrap mode.
79 pass, 76 are BC7, six of those contain zero alpha. The 70 retained
maps have minimum alpha 247 and minimum edge distance 0.52359 texel.

Use one selected Gauges draw and a free 2048 by 1024 gauge rectangle.
Keep native dimensions at the rectangle origin. Other attachments can
use the same file (three cars) or a second file (five), so select by
material instance. Inspecting all selected parts of the 70 confirmed
no previous gauge allocations and no change to other sheet counts.
The Audi Sport quattro's Dash label shares its path. The Viper's Dash
pod has a second one. Both keep their previous assignments.

This brings coverage to 573 draws on 552 cars. All 77,565 indexed
corners of the 25,855 added triangles gave exactly (u W, (1 - v) H)
in sheet pixels. Comparing the finished sheet with the source transfer
above matched all 47,710,208 texels, 37 linear and 33 sRGB maps.
Source projections for all 70 are on #986. Some show only a central
scale or auxiliary instruments. Mechanical counters already printed
in the diffuse stay there. This count measures source coverage.
Digital pages, needle calibration and live inputs are separate.

## Packed check

From master fdc86134 (including #983) and the change, run

```powershell
uv run dsff fh4 fleet $cars --db $db --jobs 1 --out $out `
  --car ASC_KZ1R_12 --car AUD_SportQuattro_83 --car DOD_ViperGTSACR_99 `
  --car MAZ_MX5_16 --car ALF_33Stradale_68 --car AUD_RS6_15 --car HUM_H1AlphaOpenTop_06
```

Merge in that order with `port_batch.merge`, IDs 1 to 7. Compare via
`render_compare diff` and `cockpit.previews` at the same head position,
40 mph and 2500 rpm. All 164/224/116 face triangles match the source
positions in both kind 1 and kind 2, with changed UVs. They are absent
in kind 0 mask 4 (source LOD 3). All three retain 1.000x cockpit
atlas scales. Packed positions, normals, UPVH, VO3D, needle channels
and VEHC sizes agree, including the Ascari's 73 tach vertices. All
three entry digests agree for each control (existing plural artwork,
out-of-range UVs, zero alpha and a legacy shader respectively).

The final DSF atlas repacks other regions. At 1280 by 720 in the
day-lit eye view, 0/618/48 changed pixels fell outside the selected
faces. For all 58 Audi and 15 Viper triangles under those pixels,
the decoded texture bounding boxes matched byte for byte after
translation by whole BC blocks. The same check passed for every
other triangle with a changed centroid sample (Audi 11 interior
and 428 exterior, Viper 4 and 55). Packed half-float UVs differ from
that translation by up to half a texel. In the 800 by 450 Audi
rear-three-quarter view, 120 of 122 changed day-lit pixels landed
on the dials through the side window. These are offline checks.
Local evidence is in `out/panels` under `verified.jsonl`, `packed.log`,
`translation.log`, `rear.log`, `packed.jpg` and `rc/diff.html`.

## Periodic daytime faces (#986, confirmed static)

The inset test above leaves out triangles whose bilinear footprint
crosses a texture edge. Check the sampler register as well as TXMP.
In `media/_library/Shaders.zip`, disassemble the six PC pixel shaders
under `int_gauges` with `tools/re/gpch.py`. CarLightScenario reads
`T5[16]` with `S1[1]`. All six use s1 in space 0 for t16, including
ShadowDepth's local `S0[1]` declared `S0[1:1]`. The declaration's
`mode_default` alone doesn't specify addressing. As in
`fh4-glass.md`, the three reflected DXBCs at file offsets 0x56742a0,
0x56807d0 and 0x5688760 in the supplied PC executable agree on
`g_samplerLinearWrap` at s1 and `g_samplerLinearClamp` at s0.

Use the same unit tiling, BC7 transfer, alpha test for eligibility,
pass and unique allocation as above. For an edge-crossing face take
both R16G16_UNORM endpoints per axis in texels. Call the ordered
values L and H. At native scale `dsf_materials._find_regions_arr`
extends floor/ceil by one texel, `_pack` adds PAD = 4 to both sides
and rounds each block size up to ALIGN = 4. A split inside the face
can therefore read up to three more texels at the high end. Round
[L − 5, H + 8] outwards to whole blocks. Decline if the result
exceeds the free 2048 × 1024 slot. For integer origin O, put
source texel (i + O) modulo the source dimensions at window texel i.
Map the reader's UV to (u W, (1 − v) H) − O in that window.
An integer translation preserves interpolation even across a seam.
Wrapping vertices independently would change the interior of a triangle.
This covers the native source padding. The final shared atlas has its
own mip filters and block palettes.

Repeat the stock survey above against b2cc41e7. On all 65 cars with
misses also check the complete selected parts for allocation conflicts.
Of 74 missing draws, set aside 21 Dash, eight non-BC7 and 11 remaining
maps with zero alpha. Of 34 left, eight exceed the slot even with a
one-texel margin (half a texel for bilinear and at most half for binary16
at 2048). BMW_Z4_11 and LAM_LP6704SV_10 already have a gauge allocation.
Of the remaining 24, LAN_037Stradale_82 and MER_C63AMG_12 need
1028 × 1028 and 1044 × 1036 with the native padding. Keep both unchanged
in the shared-atlas sheet path (both are handled by the private periodic
path documented in [Oversized periodic faces](#oversized-periodic-faces-986-confirmed-static-and-confirmed-runtime)).

The 22 additions are ALF_33Stradale_68, AST_V8VantageBond_87,
AST_Vanquish_13, CHE_CamaroIROCZ_90, FER_250GT_60, FER_575_02,
FER_F12_13, FER_F12tdf_15, FER_F430Scuderia_07, FER_GTO_84,
FOR_Capri_74, FOR_Capri_HE_74, JEE_Cherokee_14, LAN_DeltaS4_86,
LOT_2Eleven_09, LOT_ExigeS_12, MCL_650S_15, MCL_650SSpider_14,
MCL_F1_93, MCL_MP412C_11, SUB_WRXSTi_05 and VW_GolfR_14.
The Bond Vantage and both Capris also use the file on a Dash draw.
Only the Gauges material instance changes. The survey now counts
595/647 draws on 574/604 cars. The other 52 misses on 46 cars
include Dash labels. These counts measure source coverage, not
the number of visibly blank speedometers.

Compare source DriverViewProjection_analog red planes and front
projections of the indexed UV0 faces for all 22 (sheets on #986).
Fourteen cross the texture domain, eight only the half-texel inset.
All 32,979 indexed corners matched the translated coordinates exactly.
All 15,942,096 window texels matched independent periodic indexing
and the transfer above (10 linear, 12 sRGB). For each triangle sample
the 45 barycentrics (i,j,8−i−j)/8 with nonnegative numerators.
Of 494,685 points, 4,143 cross a base bilinear boundary. Window and
periodic source agree within 2e−11 byte levels. Clamping changes
86 by at least one level, peaking at 73.97 on the Vanquish.

### Packed comparisons and filter reach

Use the fleet command and merge procedure above, once per side of
the change on b2cc41e7. In order, build AST_Vanquish_13, FER_F12_13,
FOR_Capri_74, BMW_Z4_11, LAM_LP6704SV_10, ASC_KZ1R_12 and MAZ_MX5_16.
Build LAN_037Stradale_82 and MER_C63AMG_12 as a separate pair.
All 18 builds linted. `render_compare diff` found the first three
changed and six unchanged. It could not score the three against
Forza because none had a matching FH1/FM4 cache. Repeat the five
`render_compare.VIEWS` and the cockpit camera with the two packed
DSF scenes at 800 × 450, same framing and lighting, using
`car_render.rasterize` and `shade`. Match the source triangles by
placed position and count changed output pixels by triangle ID.

| Car | Cockpit triangles / LOD 1 | Day face pixels | Other day / dark cockpit pixels |
| --- | ---: | ---: | ---: |
| Vanquish | 1925 / 1925 | 6668 | 0 / 0 |
| F12 | 411 / 411 | 3465 | 17 / 15 |
| Capri | 891 / 892 | 10698 | 7 / 7 |

The Capri cockpit omits the same triangle on both sides. Positions,
normals, UPVH, VO3D, needle IDs and channels, pose and VEHC sizes
agree. The other cockpit differences are F12 wheel symbols and
embossed symbols, and Capri dash symbols. The only exterior differences
are Vanquish rear heater lines in day and day_lit. Rear three-quarter
loses two bright pixels and gains one, rear loses one and gains three.
The matched crops show changed strokes without losing a readable
label, gauge marking or complete heater line. All affected outside
triangles have identical decoded base texture boxes under whole BC
block translation. Their packed UVs differ from that translation by
up to half a texel. This also holds for the 45/134/24 exterior and
0/1/2 cockpit non-face triangles whose centroid samples change.

For the three changed cars and the existing inset Ascari, record each
`Texturing` region, raw atlas and DDS at encoding. Match DDS payloads
to the final archives. All dial regions pack at 1×. Adding dst + PAD
and subtracting src from sheet pixels predicts all packed corners
after binary16 conversion (maximum rounding 0.480 texel). All padded
RGB texels on the three new faces agree with the periodic source.

For each triangle and mip m divide packed pixel coordinates by 2^m.
Bound bilinear taps by floor(min − 0.5) through ceil(max − 0.5)
and expand to enclosing 4 × 4 BC blocks. Each mip texel covers a
2^m square of original atlas pixels. The first column pair below
gives first exit from the triangle's own padded rectangle. Separately
test the 45 positive-weight sample footprints per triangle against
occupied regions and solid cells outside all dial blocks. The last
column is the first level where replacing those unrelated regions
by the atlas background, then rebuilding the DDS, changes a sampled
RGB channel by at least one byte level. Values are cockpit / exterior,
mips 0–9 DXT1 and 0–3 DXT5 respectively. A dash means no hit.

| Face | Exit taps | Exit BC | Unrelated taps | Unrelated BC | Replacement delta |
| --- | --- | --- | --- | --- | --- |
| Ascari | 3/3 | 2/2 | 7/– | 6/– | 6/– |
| Vanquish | 4/3 | 2/2 | 4/3 | 2/2 | 2/2 |
| F12 | 3/3 | 2/2 | 3/– | 2/– | 2/– |
| Capri | 3/– | 2/2 | 3/– | 2/3 | 2/3 |

An isolated periodic 2048-square reference at each region's packed
offset gives identical samples at levels 0 and 1 on all three new
faces. The Ascari's old placement already differs at level 1 because
its source padding stops at the original image edge. At level 9 the
entire cockpit shares one BC block. Even without neighbors, samples
can change from half rounding, a different box-filter origin, or a
different BC palette. For example the F12 cockpit peaks at 23.89,
87.26 and 106.56 levels respectively across mips. Compare in sequence
the periodic base with source-aligned box mips, the same at rounded
coordinates, the translated uncompressed mips and their BC encoding.
These are encoded-byte diagnostics, not screen colours.

Estimate relevance with the packed cockpit ID buffer, 75° horizontal
FOV and `cockpit_camera`. For each visible sample, evaluate the same
triangle's perspective UVs across its 2 × 2 pixel quad. Blend adjacent
levels at log2(max(length(dx), length(dy))) in atlas pixels, clamped
to the emitted levels. At 1280 × 720 the maximum estimates are
3.41/3.40/4.03/4.71 in table order, reaching levels 4/4/5/5.
No active dial tap hits unrelated occupied art. Shared BC palettes
still let the replacement experiment change 0/1/11/0 dial pixels
by at least one level (peak 7.26). At 1920 × 1080 those counts are
0/1/19/0 (peak 3.74). In the reverse experiment replace only the
dial regions. At 720p, 20 Capri symbol pixels change (peak 8.09,
level 3 contributes), none on the others or at 1080p. These probes
keep the layout fixed. They are separate from the actual before/after
renders and do not establish runtime LOD, filtering or visibility.

Local evidence under `out/day` includes `sampler.log`, `verified.jsonl`,
`guarded.log`, `base`, `after`, `base2`, `after2`, `rc.log`, `rc2.log`,
`views.log`, `ident.log`, `show.log`, `match.log`, `filter-asc.log`,
`filter-packed.log`, `eye.log`, `opposite.log`, `packed.jpg` and `other.jpg`.

### Native scale check for the 22 periodic faces

Both FH4 build and fleet go through `build.fh4.run`. It supplies
`--vehicle-buffer` and no MDXN limit. `port_car.build_limits` then
allows at least PLUGIN_READ_BUFFER (0x2000000) for both entries.
`primary_atlas_size` selects HD_ATLAS_SIZE (2048 × 2048) once before
the retry loop. The FH4 commands expose no smaller buffer, atlas size
or quality switch. Retrying coarser geometry keeps these dimensions.
The separate `Texturing._pack` search can still reduce region scale
if the rectangles do not fit.

On 4faf5cd4, read the 22 stock scenes above with `fh4.read_car`. Inside
`fm.scene_atlas`, run `Texturing.plan` on the unculled cockpit at LOD 0
with `classify_cockpit` and `CockpitOptions.atlas_weights`, and on
`decals.prepare_body` with wheels, native decals and optics. All 22
have LODs 1–5. Only LOD 1 has the exterior dial. Taking the union of
full, shadow and exterior LODs across the retry ladders leaves three
sets with dials, {1,3,4,5}, {1,4,5} and {1,5}. All 66 chassis plans
kept nodamage at 1×. All 22 cockpit plans kept interior at 1×.
These are source plans. Culling, needle cells and geometry retries
can change the final layout. Source rectangles, sizes and scales
matched the saved Vanquish, F12 and Capri dial blocks on both sides.
Some cockpit destinations differed.

Match each indexed face to the planned source rectangles, 35 per
atlas type for the first LOD set. With 1× scale the padded reads
are [src.min − PAD, src.min − PAD + size). All fit. The Cherokee
and Golf touch the left edge. The Camaro's 1080 × 1024 window supplies
[2,1074) × [0,1024), exactly the full height. A single Camaro stock
conversion confirmed those bounds and 1× in both encoded layouts.
The captured DDS payloads match the archive. All 1,097,728 RGB texels
per padded block match periodic source indexing before compression.

This does not guarantee padding at lower scales. Forcing a hypothetical
0.5× dial scale would extend at least one padded read outside each of
the 22 windows. No supported downscaling failure was reproduced.
Recheck the source footprint if packing pressure or the FH4 atlas
options change. Local logs are in `out/bc1` under `scalecheck.log`,
`lods.log`, `edge.log` and `layouts/edge`.

## BC1 daytime faces (#986, confirmed static)

The eight remaining non-BC7 Gauges misses all have native BC1 at
t16. Inspect the TXCH metadata of the TXCB blob in each swatch.
Width and height are at 24 and 28. Transcoding at 40 and encoding
at 64 are both zero. Colour profile at 48 selects DXGI 71
(BC1_UNORM, 0) or 72 (BC1_UNORM_SRGB, 1) in the pinned
`carbin_importer.Texture.deserialize`. Offset 76 is the compressed
base size, W × H / 2 here. The TXCB bytes match the generated DDS
payload following the DX10 header. Require a complete base level.

Check every block independently. Expand both little-endian RGB565
endpoints by bit replication. The low two selector bits address
the first pixel, then proceed in row order. For endpoint 0 greater
than endpoint 1 the remaining entries are the two opaque 2:1 and 1:2
interpolants. Otherwise use the midpoint and transparent black.
Integer division rounding down matches Pillow on all eight maps.
Retag 72 as 71 only for the decoder, as in `Sheets.texture`. Preserve
the original format for the shader transfer. The four-colour block
with endpoints 0xf800 and 0x07e0 gives stored RGB (170,85,0) at
index 2. The existing linear clamp and DSF sRGB encoding give
(213,156,3) for 71 and (170,85,3) for 72. The alpha gate still
applies to the whole decoded image.

All eight have one DriverEye Gauges instance with a free slot,
pass 0x38, R16G16_UNORM UV0, unit tiling and exterior LOD 1.
Their `int_gauges` t16/t17 bindings and controller 46 distinguish
base colour from lighting. Each source projection shows printed
artwork. Only five pass the existing allocation and alpha checks.

| Stock cars | t16 | Result |
| --- | --- | --- |
| AUD_2_SportQuattro_86 | 72 | 1056 × 548 periodic. The same `_lite` file is bound at **both** t16 and t17 |
| BEN_ContinentalGTS_13, BEN_ContinentalGTS_HE_13 | 71 | 1036 × 1020 periodic. A separate CenterStack instance shares the image |
| PAG_Huayra_12, pag_huayra_16 | 72 | 512 × 512 inset. Identical t16 payloads, distinct BC7 t17 maps |
| BMW_850CSi_96 | 71 | 155,808 transparent texels, including actual UV samples |
| LR_Defender_97, VAU_CorsaVXR_09 | 71 | Padded periodic heights 1028 and 1032 exceed 1024 (handled by the private periodic path below) |

Three-colour blocks alone do not imply a cutout. Only the BMW
actually selects transparent black. On the same barycentric test
as above with denominator 16, five of its 14,382 samples reach zero
alpha and another 20 interpolate partial alpha. The five accepted
draws are fully opaque. Their 171,054 points match the day transfer
with periodic source indexing within 8e−12 encoded byte levels.

Repeat the stock DriverEye survey above, comparing `Sheets.plan` on
eb7fb1e7 and the change. Include all selected attachments for the 65
cars with a missed draw after the initial inset pass. Only the five
Gauges draws above change role. The 3,354 indexed corners match the
predicted sheet coordinates exactly. All 3,216,416 window texels
match the independent decode and transfer. The 92 existing BC7
faces retain identical RGBA. Both Continental CenterStack bezels
(28 triangles each) keep the interior role and original sheet UVs,
as does the 2016 Huayra's separate 90-triangle label. Coverage rises
from 595 to 600 of 647 draws, from 574 to 579 of 604 cars. The 47
outstanding draws on 41 cars include 21 Dash draws.

### Packed BC1 comparisons

Repeat the fleet and merge procedure above in two groups, assigning
IDs from 1 in each. The first group in order is both Continentals,
both Huayras, BMW, Defender and Corsa in table order within each pair.
The second is AUD_2_SportQuattro_86, ASC_KZ1R_12 and CHE_CamaroIROCZ_90.
Use 4faf5cd4 as the first baseline and eb7fb1e7 as the second, so both
Audi builds include the right door insert from #1001. The intervening
rear lining and glass changes affect none of the first group.

All 20 builds linted. BMW, Defender, Corsa, inset Ascari and periodic
Camaro have identical CHNK bytes. `render_compare diff` detects the five
expected changes. The 2012 Huayra reports gauges (90% day, 86% dark)
and the Audi cockpit (3% each). Their reference caches are FH1 and FM4
respectively. Neither Continental nor the 2016 Huayra has a cache.
Compare the packed DSF scenes directly as above for all five.

| Car | Matching triangles per atlas | Day face pixels | Other cockpit pixels day / dark | Rear three-quarter day face / other |
| --- | ---: | ---: | ---: | ---: |
| Continental | 124 | 7658 | 11 / 11 | 0 / 0 |
| Continental HE | 124 | 7658 | 11 / 9 | 0 / 0 |
| Huayra 2012 | 100 | 5121 | 9 / 9 | 4 / 0 |
| Huayra 2016 | 100 | 5631 | 1 / 1 | 8 / 0 |
| Audi | 670 | 6464 | 102 / 94 | 43 / 1 |

At 800 × 450 all visible face pixels change. Other changes are small
strokes on symbols, including wheel and console markings. All their
decoded base footprints agree under whole-block translation, with
binary16 residuals up to 0.5 texel. No complete readable label was
lost in the crops. No other exterior views change. Both Audi side
views at ±90° match. Compare the indexed vertex bytes and material
UIDs of every glass submodel by entry, part and mask. All 5,370 Audi
glass triangle records agree, including the door and damage channels.
The CenterStack draws still use their original materials. Their solid
cells move during packing but every corner samples the same RGBA.

All VEHC sizes, UPVH, VO3D, needle IDs and pose stay fixed. The Audi
has no driven needle IDs on either side. These are static markings.
The central digital screens and the t17 illumination state remain open.
The captured DDS payloads match the archives. All dial regions stay
at 1×. Every packed corner matches the binary16 prediction and all
padded RGB matches source indexing before compression.

Repeat the fixed-layout filter experiment above. The five faces match
the isolated reference through mip 1. BC blocks can cross the padded
rectangle at mip 2 and taps at mip 3. In table order, replacing unrelated
art changes 7/7/27/0/69 estimated face pixels at 720p and 5/5/0/0/30 at
1080p by at least one encoded level. Replacing just the dial regions
changes 46/46/1/6/40 other pixels at 720p and 1/1/0/1/31 at 1080p.
These are filter estimates, separate from the actual image differences.

Local evidence under `out/bc1` includes `source.log`, `compare.log`,
`verified.jsonl`, `base`, `after`, `baseA`, `afterA`, `rc`, `rcA`,
`controls.log`, `show.log`, `stack.log`, `glasscheck.log` and paired
`match`, `views`, `filters`, `eye` and `opposite` logs (suffix A for Audi).
See #986 for the eight source projections and packed comparisons.

## Dash instrument covers (#1006, confirmed static)

The 1949 Ford Dually has two driven hands behind a 78-triangle
`Dash/glassGaugePod_a_LODS0`. Its `ID13_gls_clear` material fell
through to opaque `interior`. This is the same pass as the clear
`Gauges/glassGaugeCluster` on the Clio 197. See [Clear instrument
covers](fh4-glass.md#clear-instrument-covers-967-confirmed-static-and-vm-trial)
for the `int_simpleglass` transmission instructions and vanilla Zonda
Cinque (232) instrument cover. Require pass 0x1c and the complete CBMP
block, white tint at byte 0 and 0.25, float32(0.02), 1 at 16, 20, 24.
Change only the opaque driver binding to cockpit glass. The
`glassgaugepod_fh4` section keeps the chassis link and the surface-only
`/lamp/` group. The exterior still uses its own role.

Repeat the stock survey above on Dash and Gauges. Of 345 DriverEye
Dash pods on 337 of 759 cars, 310 on 310 match that shader, pass and
parameter block. Leave 251 skipped and two `detail_glass_clear` draws
alone. All 57 remaining draws also select exterior LOD 1. To isolate
selection from packing, replay `read_parts` with the stock wheel hubs
and just the two types of cover in the selected models. All 57 reach
the cabin before visibility culling, 3,541 opaque triangles on master.
After the change 56 add 3,533 glass triangles and one uses an existing
cover. The three existing cluster covers retain all 92 triangles.

Project the selected Dash and Gauges triangles two-sided from the
wheel-derived eye, framing each pod at 374 × 174. Compare the nearest
pod depth to the nearest non-glass depth. Behind exposed pod pixels
20 cars have analogue targets only (printed faces or hands), five
digital only and 32 both. These [source projections and packed
comparisons](https://github.com/xob0t/driversf-forza/issues/1006#issuecomment-7988097462)
distinguish candidate coverage from the seven observed obstructions
below. The source projection omits other cabin parts and does not
establish straight-ahead visibility.

### One surface across two position grids

The Racing Puma's pod and cluster have the same 24 indices in the
same order and identical normals at all ten referenced vertices.
All 35,337 exposed pod pixels overlap the cluster. Both draws have
zero skinning elements and morph weights, bone 1 (`root`), identity
accumulated bone and model transforms. In the pinned carbin importer's
`process_mesh`, POSITION0 format 13 is signed normalized 16-bit.
For each axis the coordinate is `q * scale / 32767 + translate`.
The basis changes leave the scale magnitudes in XYZ order after
`fh4.decode`. A shared coordinate can round to both stored samples
only if their cells intersect. Compare the absolute separation to
`(abs(scaleA) + abs(scaleB)) / (2 * 32767)` on **each axis of every
referenced vertex**. The Puma maxima are 12.396, 4.000, 2.869 µm
against cell sums 12.663, 4.639, 4.790 µm. Rounding to the DSF grid
before placement would split three of eight triangle pairs.

Defer the pod until the clear cluster has actually been added to
the driver sections, in either source order. Require the full index
and normal match, valid rigid root bindings, identity transforms and
the position test above. This is deliberately conservative for other
encodings, differently indexed surfaces and animated parts. The other
two pairs have disjoint X bounds, separated by 152.647 mm on the Delta
S4 and 36.273 mm on the Carlton. Their two surfaces must survive.

### Packed driver check

Run on 1fb7a2a6 and the change, then merge as above in argument order,
IDs 1–9. Lint each merged entry and run `render_compare diff`.

```powershell
uv run dsff fh4 fleet $cars --db $db --jobs 2 --out $out `
  --car FOR_DuallyHotRod_49 --car FOR_RacingPuma_99 --car LAN_DeltaS4_86 `
  --car LOT_Carlton_89 --car REN_ClioRS16_16 --car ren_cliors_13 `
  --car REN_Clio197_07 --car MAZ_MX5_16 --car PLY_AtomicPunkBJ_59
```

Compare kind 1 mask 64 as multisets of material UID and indexed
positions, then compare complete glass vertex records. Match source
triangles after placement within half a 1/4096 m step plus the
0.00005 m rounding of the report. Only the opaque pod positions
disappear. Every prior glass triangle survives byte for byte. All
615 new triangles use UID `0012cc8576953429` and s9 (0,0,0,1).
The head visibility pass now retains more geometry behind the glass.

| Car | Opaque pod removed | New glass | Cluster retained | Other triangles gained | VEHC read increase (KiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Dually | 78 | 78 | 0 | 83 | 4 |
| Racing Puma | 8 | 0 | 8 | 1197 | 36 |
| Delta S4 | 37 | 37 | 56 | 1059 | 36 |
| Carlton | 20 | 20 | 28 | 365 | 8 |
| Clio RS16 | 80 | 80 | 0 | 27 | 4 |
| Clio RS 2013 | 80 | 80 | 0 | 0 | 0 |
| Atomic Punk | 320 | 320 | 0 | 9 | 0 |

The 2007 Clio (74 cluster triangles) and MX-5 (skipped pod) retain
identical CHNK bytes. All 18 entries lint. Only kind 1 changes.
UPVH, VO3D, needle geometry and IDs agree. On the Dually, Delta and
Carlton the atlas moves the hands' solid cells. Only semantic 8 XY
changes on Dials, with identical four base texels and sampled RGBA
at every corner. The comparison reports Delta cockpit 7.8% day and
5.4% dark, Carlton added 6.7% and cockpit 2.8% in both. The other
five changed cars lack reference caches.

For all seven inspect the packed scenes directly with `car_render`,
interior entry, physical geometry, glass included. From the packed
head position, centre a 480-square view on each Dually pivot, 16°
horizontal field. Pose both 52-triangle hands with `gauge_pose`,
sampling each clamp at 33 evenly spaced inputs. Compare each hand
against the nearest static opaque depth and the glass layers.
Exposed pixels rise from zero throughout to 945–960 on speed (0–90 mph)
and 216–359 on tach (650–3800 rpm), all through glass. The wheel
partly obscures the tach. These are offline checks. In-game tint,
damage, digital content and needle calibration remain separate.

Local evidence under `out/pod` includes `bindings.jsonl`, `new.jsonl`,
`footprints.jsonl`, `post.jsonl`, `puma3.log`, `before`, `after`, `rc`,
`packed.log`, `changed.log` and `tex.log`.

## Oversized periodic faces (#986, confirmed-static and confirmed-runtime)

Twelve stock FH4 cars have valid, opaque 1024² `int_gauges` `t16`
maps (unit diffuse tiling, render pass `0x38`, vacant gauge slot,
minimum alpha ≥ 247, exterior LOD 1 as well as DriverEye) that still
miss the shared-atlas path solely because their padded UV windows
exceed the 2048 × 1024 gauge rectangle. In the retained #924 pair
(`LAN_037Stradale_82` and `AUD_RS6_09`, both VM1-confirmed blank),
the padded windows are 1028 × 1028 and 1040 × 1116; every triangle in
both the cockpit and clean exterior entries samples a single solid
swatch (`out/seam/report.md`). Even placing split padded rectangles
into free bottom-half space of the shared 2048² cockpit atlas shares
BC blocks at coarse mips 7–9, and substituting source mip 1 for mip 0
changes at least one encoded RGB code on 48,121 of 233,730 sampled
points across the 12 cars.

### DSF wrap sampler and shader programs (confirmed-static)

FH4 `int_gauges` samples `t16` with `s1` (`g_samplerLinearWrap`,
see above). Across all eight vanilla donor hosts used by the 12 cars,
trace `SSIC` → `MACO` → `MARH +16` → `GPCI` (`out/seam/samplerstate.log`,
`out/seam/programs.log`, `out/gaugespool/donors.json`):

| Entry | Material suffix | Exact `MARH +16` program list (pass order) |
| --- | --- | --- |
| Interior (kind 1) | `_interior.matxml` | `136de898 0ca05817 93b45ec3 555b303b fbf4e15f 1084d289 2bd6d1fb abfce5f3` |
| Chassis LOD1 (kind 2) | `_chassis_lod1.matxml` | `0d112776 67b6a56a 93b45ec3 34bde47b b4023436 43e7c653 9c8f8d6d abfce5f3` |

In all six diffuse passes of each material, GPPM sampler `4256497666`
(`g_texDiffuseMap`) sets `ss_addressu = 0, ss_addressv = 0` (wrap)
with no per-material address override, and all 12 diffuse VS/PS pairs
pass `TEXCOORD0` straight from `v1` to `o1.xy` and `v0.xy` into
`texld_pp s0`. The two depth passes (`93b45ec3`, `abfce5f3`; GPCH 2
and 45) have no diffuse read. Both shaders multiply specular intensity
(0.03, power 24) by diffuse alpha, so the cockpit and exterior views
cannot share one texture: Interior requires 9-level 1024² DXT1
(opaque alpha, 699,176 B) in kind 1 with its retargeted `MACO` in
kind 1; Chassis LOD1 requires 4-level 1024² DXT5 (with DSF's
luminosity/specular alpha mask, 1,392,768 B) in kind 0 with its
retargeted `MACO` alongside the original donor (kind 1 on nine cars,
kind 2 on three; none of 150 vanilla kind 2 entries owns a `TEXC`).

### Whole-period component UVs and stock coverage (confirmed-static)

`PrivateGauge` (`src/dsfforza/convert/fh4_dials.py`) retains the
decoded 1024² `t16` only when `gauge_window` rejects an otherwise
valid draw for padded size alone. `corners()` undoes the reader's V
flip, partitions triangles by shared source vertex index, and
subtracts `round((min + max) / 2)` per axis per component. Whole-period
component shifts preserve periodic sampling and triangle derivatives
across integer seams while minimising coordinate magnitude for DSF's
binary16 stream. Across all 12 stock draws (5,194 triangles, 5,273
referenced source indices, 233,730 barycentric points at denominator 8,
`out/dial986/final-results.json`), base-mip RGB agrees within
`5.51e-10` byte levels before half rounding (peak binary16 corner
rounding `0.249616` texel); per-vertex modulo changes 889 samples and
clamping changes 725. `welded_uv()` rejects any reused DSF vertex whose
binary16 corners disagree, and `fh4_dial_art._run` rejects any vertex
shared with unrelated draws.

The 12 accepted stock cars are `AUD_RS6_09`, `FOR_BroncoBJ_75`,
`JAG_MkII38_59`, `JEE_Wrangler_12`, `LAN_037Stradale_82`,
`LR_Defender_97`, `MER_C63AMG_12`, `MER_SL65AMG_09`,
`MER_SL65AMG_HE_09`, `TOY_1_BajaTruck_93`, `TOY_1_BajaTruckWP_93`
and `VAU_CorsaVXR_09` (six DXGI 98, four DXGI 99, two DXGI 71).
Roster coverage rises from 600 to 612 of 647 selected `int_gauges`
draws (579 to 591 of 604 cars). The remaining 35 misses are 21 `Dash`
draws, 12 maps with zero-alpha texels and two occupied gauge slots
(`BMW_Z4_11`, `LAM_LP6704SV_10`).

`fh4_dial_art.install` runs on a disposable copy only after the
winning baseline conversion passes all retries. Raw DDS overhead is
2,091,944 B per affected car (2,109,440–2,113,536 B total MDXN
delta); any missing trace, donor mismatch, shared vertex, or
`port_car.check_entry` budget failure discards the trial and returns
the baseline bytes unchanged.

### Paired VM1 runtime trial (confirmed-runtime)

One paired headless VM1 series (`out/vm986/report.md`,
`vm1-20261223-155921` baseline vs `vm1-20261223-160253` donor,
`ProbeIds 1,2,1,2`, Palette 0, 1280 × 720, `out/gaugespool/mirror`
CHNK v4 archive) tested `LAN_037Stradale_82` (host 136, exterior
`MACO` in kind 1) and `AUD_RS6_09` (host 255, exterior `MACO` in
kind 2). Both restored crisp printed numerals, graduations, sectors
and markings in DriverEye across both visits with zero nearby artwork
loss, zero crashes and zero pool exhaustion. Limits: printed scales
remain dim under dark lighting (`t17` illumination open), Audi's
separate digital windows remain blank (#935), exterior cameras did
not resolve the scales, and revisits tested resident reuse rather
than cold eviction/respooling.

### Paired 17-car production check

Built all 12 eligible cars plus five stock controls (`ASC_KZ1R_12`,
`AST_Vanquish_13`, `AUD_RS6_15`, `BMW_Z4_11`, `MAZ_MX5_16`) before
(`1425322e`) and after under `out/verify986`. All 34 archive lints
passed (`0 problem(s)`). `render_compare diff` reported 12 changed
and 5 unchanged. Every eligible car matched `PrivateGauge.corners()`
(binary16) and independent `dds.dds_file` payloads on both views,
preserved index buffers, non-face vertices and baseline UIDs
(including `JEE_Wrangler_12` chassis-variant part 1 copies), and
passed `check_entry` and `_interior_over` (peak `VEHC` read
8,626,176 B on `VAU_CorsaVXR_09` against the 32 MiB buffer).
Production outputs for `LAN_037Stradale_82` and `AUD_RS6_09` matched
the VM1-tested `out/gaugespool/mirror` archive byte-for-byte on both
private DDS payloads, UV multisets, triangle counts and resource
ownership. Forced `MDXN` and `VEHC read` failures on 037, RS 6 and
Wrangler returned byte-identical baseline chunks. Paired DriverEye
crops changed 0 pixels outside the matched dial face on all 12 cars
(10 visibly restored; `TOY_1_BajaTruck_93` and `TOY_1_BajaTruckWP_93`
restore all 196 triangles / 50,268 projected pixels underneath an
unrelated opaque `gls_ch2glossopacityemissive` cluster cover, #1029).

## Duplicate-GUID gauges, shared-t16 Dash and footprint opacity (#986 Part 2, confirmed-static)

Of the 35 remaining `int_gauges` misses on 759 stock scenes after
`PrivateGauge`, nine draws across nine cars are opaque daytime dials
blocked only by three overly restrictive planner checks:

1. **Duplicate-GUID occupied `gayge_001` slots (`LAM_LP6704SV_10`,
   `BMW_Z4_11`, plus `VW_GolfGTi16vMk2_92` across `Gauges` + `Dash`):**
   One draw matches the legacy `"gauges_diff"` filename check while a
   second `int_gauges` draw references the same source texture under a
   `_library` path. On `LAM_LP6704SV_10` (158 of 195 cluster tris flat)
   and `VW_GolfGTi16vMk2_92` (2-tri `Dash` coolant gauge), decoded base
   BC7 levels are bit-for-bit identical (`0` differing pixels). On
   `BMW_Z4_11` (28 of 480 warning-indicator tris flat), both swatchbins
   share TXCH GUID `{7561468F-ABC8-4EB5-8DB5-56CDB8E4EACE}` (`DXGI 99`,
   1024 × 512) and 32,766 of 32,768 BC7 blocks; the remaining two Mode-1
   blocks differ by 1–2 RGB levels on 7 pixels, all outside `gauge_001`'s
   covered + `PAD=4` wrap footprint (`0` differing pixels hit within
   `r = 5.0` texels). By contrast, `CHE_CorvetteStingray_67` reuses TXCH
   GUID `{051C1F1F-57E8-43DB-B4D9-E73B488124AB}` on two differently laid
   out textures (`33,034` differing pixels, `2,624` inside the `Dash`
   ROI). `resolve_shared_face` (`fh4_dials.py`) therefore accepts
   identical decoded images immediately and allows distinct swatchbins
   with a matching TXCH GUID only when one image agrees byte-for-byte
   with every other draw over that draw's covered + `PAD` bilinear wrap
   footprint (`radius = 1 + PAD`). Legacy `"gayge_001"` slots are
   superseded only when all legacy draws are unified alongside at least
   one previously uncovered `int_gauges` draw under one joint
   `GaugeWindow` (`joint_gauge_window`) fitting inside 2048 × 1024,
   leaving all single-draw and already-covered legacy `"gauges_diff"`
   cars byte-identical.

2. **Shared-`t16` `Dash` and lone `Dash`-only `int_gauges` draws:**
   `Sheets.plan` previously ignored `kind == "Dash"`. Secondary DriverEye
   `Dash` `int_gauges` draws (pass `0x38`, unit diffuse tiling, not in
   `ART`) whose `t16` resolves to the exact same face via
   `resolve_shared_face` and whose joint padded window fits inside
   2048 × 1024 now join `Sheets.printed_gauges` without splitting
   `gayge_001` (`AST_V8VantageBond_87`, `AUD_SportQuattro_83`,
   `FOR_Capri_74`, `FOR_Capri_HE_74`, `VW_GolfGTi16vMk2_92`). On
   `AST_V8VantageBond_87` and both Capris the `Dash` window lies
   strictly inside the existing `Gauges` window; on `AUD_SportQuattro_83`
   both remain inset at native 1024². `HOL_CommodoreVK_85` has no
   `Gauges` `int_gauges` draw at all; its entire 52-triangle instrument
   cluster lives on `Dash/gaugePod_a_LODS0` (1024² `DXGI 98`, opaque,
   padded window `((-4, 4), (1048, 1012))`) and is admitted into the
   vacant slot. Distinct-`t16` `Dash` draws (`DOD_ViperGTSACR_99`,
   `CHE_CorvetteStingray_67`, `TVR_Sagaris_05`, `TVR_Sagaris_HE_05`,
   `FER_250TestaRossa_57`, `FIA_124Spider_17`, `CHR_Cuda426_71`,
   `PLY_HemiCudaBJ_70`, `POR_Panamera_17`) stay excluded so `gayge_001`
   never halves the main cluster's resolution.

3. **Triangle-covered ±1 bilinear wrap opacity gate and `out_a = 255`:**
   `int_gauges` samples `t16` with `s1` (`g_samplerLinearWrap`). A
   continuous point `(x, y)` on a triangle reads texel `(tx, ty)` via
   bilinear filtering iff `|x - (tx + 0.5)| <= 1` and
   `|y - (ty + 0.5)| <= 1`. When whole-image `getextrema()[3][0] < 16`
   (`PAINT_THROUGH_ALPHA`), `footprint_opaque` tests exact Separating
   Axis Theorem intersection of each unwrapped triangle with
   `L_inf <= 1.0` squares in wrap coordinates. On `AUD_RS6_15`,
   `a_min = 186` across the `L_inf <= 1.0` bilinear footprint (`17` even
   at `L_inf <= 1.5`), whereas all 11 other zero-alpha `Gauges` cars
   (`AUD_RS4_06`, `AUD_TypeD_39`, `BMW_850CSi_96`, `BUG_EB110SS_92`,
   `FER_599GTO_11`, `MAZ_MX5_05`, `MIT_LancerEvoIXMR_06`,
   `POR_911TurboS_14`, `SHE_Cobra427_65`, `SUB_LegacyRS_90`,
   `SUN_Tiger_67`) hit `a_min = 0` (`39` to `575,334` texels `< 16`) and
   remain excluded. `decode_face` writes `out_a = 255` once opacity
   passes so unused zero-alpha canvas texels inside `Texturing`'s
   `PAD = 4, ALIGN = 4` bounding box cannot trigger `NODAMAGE`
   `_paint_through`; for all already-opaque cars (`a >= 247`),
   `Texturing._convert_texels_batch` computes `out_a` from luminance
   alone, keeping packed outputs byte-identical.

### Roster survey and paired 7-car production check

Across all 759 stock FH4 player scenes (before vs after `Sheets.plan`
comparison), coverage rises from **612 to 621 of 647** DriverEye
`int_gauges` draws (`+9`) and from **591 to 593 of 604** cars (`+2`:
`AUD_RS6_15`, `HOL_CommodoreVK_85`). Exactly the nine expected cars
change (`AST_V8VantageBond_87`, `AUD_RS6_15`, `AUD_SportQuattro_83`,
`BMW_Z4_11`, `FOR_Capri_74`, `FOR_Capri_HE_74`, `HOL_CommodoreVK_85`,
`LAM_LP6704SV_10`, `VW_GolfGTi16vMk2_92`), each with
`counts["gayge_001"] == 1`, `roles = 1` (`interior -> gauge_emissive`),
and all indexed UVs inside the placed sheet image; the other 750 scenes
are unchanged. The 26 remaining misses across 20 cars are the 11 `2b`
alpha-blended/rim-grazing `Gauges` draws (plus 2 zero-alpha `Dash` draws
on `BUG_EB110SS_92` and `SUB_LegacyRS_90`) and 13 distinct-`t16` `Dash`
draws across 9 cars; `t17` night illumination also remains open.

Built a paired 7-car fleet before (`227a9f16`) and after under
`out/verify986p2` (`LAM_LP6704SV_10`, `BMW_Z4_11`, `AUD_RS6_15`,
`FOR_Capri_74`, `HOL_CommodoreVK_85`, plus unchanged controls
`DOD_ViperGTSACR_99` and `MAZ_MX5_05`), merged IDs 1–7 with
`port_batch.merge`. All 14 archive lints passed (`0 problem(s)`). Both
controls produced byte-identical CHNK payloads (`17,481,728 B` on
`DOD_ViperGTSACR_99`, `16,596,992 B` on `MAZ_MX5_05`).
`render_compare diff` (`out/verify986p2/rc/diff.html`) reported 5
changed and 2 unchanged, with reference-cached changes restricted solely
to `gauges cockpit` (`LAM_LP6704SV_10`: `20.432 -> 20.417`, 48% day /
41% dark; `BMW_Z4_11`: `11.358 -> 11.358`, 6% day). Packed 1280 × 720
physical DriverEye renders (`out/verify986p2/shots/fh4_dials_part2_before_after.jpg`)
visibly restore the four center auxiliary gauges and dark surround on
`LAM_LP6704SV_10` (`14,826` px), warning-icon quads on `BMW_Z4_11`
(`4,719` px), both dials on `AUD_RS6_15` (`17,530` px), and the full
instrument cluster on `HOL_CommodoreVK_85` (`18,197` px). On
`FOR_Capri_74`, all 168 center-console clock triangles map to the
printed clock artwork underneath an unrelated opaque
`Dash/dashStructureBezels_a_LODS0` `gls_clear_Radio` cover (filed as
#1122).

## Part 3 — sibling clusters and auxiliary faces (#986, confirmed-static)

### Shader bindings

Read the 22-byte CBMP/TXMP entries in each sibling's `.shaderbin` in
`media/_library/Shaders.zip`. Offsets below point to the key, followed
by the two-byte constant offset or texture register. Disassemble the PC
`CarLightScenario` VS and PS as in [Binding and base colour](#binding-and-base-colour).

| Stock Gauges shader | Pass | TXMP 2165207588 diffuse | CBMP 1972415244 tiling | TXMP 3930519298 lit |
| --- | --- | --- | --- | --- |
| `int_gauges_normal` | 0x38 | 0x76c → t17 | 0x68c → byte 16 | 0x782 → t18 |
| `gauges_diffemissivelerp` | 0x11 | 0x8c2 → t18 | 0x75e → byte 64 | 0x8d8 → t19 |

Both vertex shaders expand TEXCOORD0 with
`mad o0.xy, v3.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx`. The pixel
shaders multiply by `CB0[0][1].xy` or `CB0[0][4].xy` respectively,
sample `T6[17]` or `T7[18]` with `S1[1]`, then clamp RGB to
[0.001, 0.75] before the light controller blend. This gives the same
daytime transfer as `int_gauges`. In the normal variant t16 is the
normal map. In the lerp variant `CB0[0][9].x` (CBMP 0x80e, key
83425786, byte 144) selects the map over constant RGB, and
`CB0[0][10].y` (0x87c, key 2797540840, byte 164) selects opacity
t16 over 1. Require explicit true and false respectively. All four
clusters have unit tiling and minimum diffuse alpha 254.

### Sharing the existing 2048 × 1024 rectangle

Include driver-visible `int_gauges` on CenterStack, CenterConsole and
Hood alongside Dash. Test all draws of each material together. Keep
materials used by exterior-only draws out of the selection. First try
the existing shared-face test and joint UV bounds. The Camaro's two
BC7 encodings carry the same TXCH GUID and differ outside the cluster
footprint. The console copy also supplies the cluster's padded samples.
The Viper and Sagaris use the same GUID across linear and sRGB copies
whose decoded colours disagree, so GUID equality alone cannot decide.

For a distinct source, group its draws by case-folded path and apply
the same pass, tiling, format and opacity checks independently. Take
both padded windows even for inset UVs. Each already fits both axes.
Place the second at (first width, 0) if the widths sum to at most
2048, else at (0, first height) if heights sum to at most 1024.
If neither fits, retain the original placement. Both copies use
`(u W, (1 − v) H) − window.origin + placement` in sheet texels.
Keep the legacy allocation unless the new set of material IDs strictly
contains the legacy set. No new private texture is allocated.

| Group | Cars | Added draws | Native placement |
| --- | --- | ---: | --- |
| D1 | AUD_S1_15, MAZ_MX5_13, SUB_WRXSTi_08, SUB_WRXSTi_11 | 4 | Inset cluster |
| C1 | BEN_ContinentalGTS_13, BEN_ContinentalGTS_HE_13, BMW_MCoupe_02, BUI_GSX_70, CHE_CamaroSS_69, VW_Corrado_95 | 6 | Shared image |
| C2 | CHE_CorvetteStingray_67 | 1 | 1016 × 516 beside 104 × 36 |
| C2 | DOD_ViperGTSACR_99 | 1 | 1004 × 1000 beside 500 × 500 |
| C2 | JAG_XKRS_12, JAG_XKRSGT_15 | 4 | 1000 × 456 beside one 40 × 28 window per car |
| C2 | MAS_MC12_04, MAS_MC12_HE_04 | 2 | 504 × 516 beside 424 × 500 |
| C2 | TVR_Sagaris_05, TVR_Sagaris_HE_05 | 2 | 1068 × 540 above 1336 × 172 |

### Verification against c2f06afe

Run `fh4 stock --all`, collect the same models and panes as
`read_parts`, and compare both `Sheets.plan` results by draw role,
private and printed assignments, indexed UVs, counts and image hashes.
Across all attachments and these three shaders, daytime coverage
including private faces rose from 638 to 658 of 695 DriverEye draws
and 595 to 599 of 616 cars. All 3,960 indexed corners of the 1,320
added triangles matched the native mapping above. Exactly 18 plans
changed and 741 agreed. The narrower Dash/Gauges `int_gauges` count
from Part 2 rose from 621 to 625 of 647.

The seven DXGI 80 masks and the alpha-blended overlays remain excluded.
The Continental SS 2017 primary needs 1028 × 1032 with padding. The
Corvette ZR1 1995 has a 1112 × 1036 primary and Doors labels. On the
124 Spider 2017 the legacy primary fails the opacity test, so the Dash
navigation draw cannot supersede it. Night illumination remains open.

Build paired `fh4 fleet` runs with repeated `--car` arguments. The
first pair uses AUD_S1_15, MAZ_MX5_13, SUB_WRXSTi_08, BUI_GSX_70,
CHE_CamaroSS_69, DOD_ViperGTSACR_99, TVR_Sagaris_05 and controls
POR_911TurboS_14 and AUD_RS6_15. The second uses the other 11 in
media-name order. Merge each with `port_batch.merge` starting at ID 1.
All 40 builds linted. All three MDXN sizes, TEXC counts and CHNK lengths
matched per car. Nodamage and interior kept 1.000×. Both controls'
whole chunks matched byte for byte.

Compare packed physical daylight renders at 2400 × 1350 using
`render_compare.cockpit_camera`. The four clusters gain scales.
Turn toward the console from the same eye for the MC12 clocks outside
the forward frame. On the Buick, both entries retain the 36 hood tach
triangles but an opaque `glassTachCluster` hides them. Hiding only its
36 triangles in the renderer exposes the new RPM markings (#1265).
The Viper pod is very dark. These are offline checks.

`render_compare diff` found 18 changed draw digests and two unchanged.
Seven changed cars lacked FH1/FM4 reference caches. The only flagged
exterior regions were rear lamps in rear day_lit on the Camaro, Viper
and Corvette Stingray (38, 173 and 88 pixels above ΔE 6). Check the
opaque and transparent triangles under those pixels. Geometry, lamp
IDs and material indices agree. All 22, 289 and 258 textured triangle
boxes including bilinear taps match decoded RGBA after whole-block
translation. Binary16 UVs depart from that translation by up to half
a texel. Local records in `out/p3` include `baseline.jsonl`, `final.jsonl`,
`why.log`, `diag.log`, `diag2.log`, `diff.json`, `diff2.json`, `probe.log`,
`cut.log`, `lamps.log` and `corvette.log`.

## Part 4B — legacy overflow and engine-running screens (#986, confirmed-static)

### Keeping both printed faces at native resolution

A single opaque 1024² `int_gauges` primary with a `gauges_diff` name
already owns the 2048 × 1024 `gayge_001` slot. The legacy mapping
stretches it across the slot and cannot supply periodic padding.
The existing private DDS installer needs the `interior` role for its
trace, whereas these faces use `gauge_emissive`. It would also add
2,091,944 bytes of DDS data per car. Use the same
`PrivateGauge.from_overflow` eligibility check, then try to fit that
face alongside the uncovered auxiliary before changing either mapping.
Keep the existing private DDS route for a vacant slot.

Read the indexed triangles with the geometry decoder. In unwrapped
source texels, each triangle samples a continuous interval from the
minimum to the maximum of its three V coordinates. Apply the same
`1 + PAD` expansion, extra `ALIGN - 1` on the high side and outward
block alignment as the full window. Sort by the low ends and subtract
the running maximum high end from each next low end. A positive gap
contains no samples or padding. Omit the largest such gap from the
periodic copy and subtract its height from every V below it. No
triangle straddles the cut. The translation preserves all derivatives
and DXT block alignment. Decline if the two padded rectangles still
cannot share the slot or if any previously covered material would drop.

| Primary | Full window | Rows omitted relative to origin | Packed primary | Auxiliary at right |
| --- | --- | --- | --- | --- |
| BEN_ContinentalSS_17 | 1028 × 1032 | [360, 512) | 1028 × 880 | CenterStack Breitling clock, 320 × 320, 28 triangles |
| CHE_CorvetteZR1_95 | 1112 × 1036 | [316, 328) | 1112 × 1024 | Doors LF and RF striped markings, shared 76 × 76, 4 and 3 triangles |

### EngineStart base colour

Disassemble the PC `int_gaugesCarLightScenario.pc.pso` from
`media/_library/Shaders.zip` with `tools/re/gpch.py`. After the t16
sample and its max/min shown under Binding and base colour, the PS
executes the following instructions.

```text
sample r3.xyzw, r3.zwzz, T6[17].xyzw, S1[1]
ushr r1.w, CB0[0][3].x, l(2)
and r2.w, l(3), CB0[0][3].x
dp4 r1.w, CB3[4][r1.w + 0].xyzw, icb[r2.w + 0].xyzw
mul r1.w, r1.w, r3.w
add r5.xyz, -r4.xyzx, r3.xyzx
mad r4.xyz, r1.wwww, r5.xyzx, r4.xyzx
```

Controller 12 reads `CB3[4][3].x` (`Offset_EngineStart`, enum table
at 0x145501640, see fh4-emitters.md). In
`media/cars/_library/DefaultLightControllers.xml` lines 101–106
this controller has zero slew and moves `Engine` to its output.
With Engine = 1 and a decoded all-black BC4_UNORM t16, linear base
RGB is `0.001 + t17.a * (t17.rgb - 0.001)`. The max/min only apply
to t16. Decode sRGB inputs before the blend and encode once for DSF.
Keep the independent t16 and t17 tiling checks at (1, 1) and require
an opaque native BC1/BC7 t17 with a fitting padded UV window. The
minimum alpha of the six stock screens is 253/255. Keep those last
two alpha steps in the blend. As with the printed faces this is a
per-texel bake before filtering. DSF supplies the lighting. There is
no new emissive pass or live engine transition.

All six sources are DXGI 99. `MCL_720S_18` and `MCL_720S_RETAIL_18`
each add 14 triangles. `MCL_Wellington_18`, `MCL_WellingtonAE3_18` and
`MCL_WellingtonSE3_18` each add six. These use inset 512² maps.
`MER_G63AMG6x6_14` adds two triangles in a 272 × 172 window beside
the 1016 × 1024 cluster. The 512 × 2048 map on `MCL_570S_16` needs
284 × 1844 even after cropping and remains excluded.

### Paired checks against 4de051b2

Repeat Part 3's stock survey. Of 759 plans, 751 matched by role,
private and printed assignments, indexed UV digest, sheet counts and
image bytes. Coverage rose from 658 to 667 of 695 draws and 599 to
604 of 616 cars. No coverage was lost. Across the eight changed plans,
all 1,908 indexed corners of planned faces had an integer translation
constant within each triangle. All copied RGB texels matched an
independent linear blend or diffuse clamp at the corresponding
periodic source coordinates.

Run paired `fh4 fleet --host-free` builds in the order Bentley SS,
Corvette, 720S, Wellington, 6x6, 570S, Bentley GTS 2013. The 6x6
automatically uses the six-wheel donor. All 14 archive lints returned
zero problems. All 21 MDXN sizes and seven CHNK lengths matched.
Both control chunks matched byte for byte. With merge plans at IDs
1–7, `render_compare diff` found five changed and two unchanged
digests. None of the five has an FH1/FM4 reference cache, so compare
the two packed builds directly with the same physical renderer,
five exterior views and cockpit camera. Turn from DriverEye toward
the affected surfaces for the close-ups.

At 800 × 450 the five forward cockpit views changed 1,104, 213,
10,897, 13,022 and 8,200 cabin pixels respectively above ΔE 6 in
daylight. The door labels are outside the forward frame. Exterior
differences include small areas behind glass, one Bentley chassis
pixel and lit optics (up to 344 pixels on the Corvette rear).
Positions, normals, AO, material indices and lamp indices matched.
Across the lit optics differences all 378 textured triangle boxes
including bilinear taps matched after whole-block translation.
Packed binary16 UVs differ from that translation by up to one texel.
These are offline checks. Local records in `out/p4b` include
`before.jsonl`, `final.jsonl`, `proof.log`, `compare.log`, `views.log`,
`diag.log` and the paired images under `out/`.

## Part 4A — Bucket D2 alpha-cutout overlays (#986, confirmed-static)

### Shader alpha semantics

Inspect `int_gauges/int_gaugesCarLightScenario.pc.pso` and
`int_gauges/int_gaugesCarShadowDepthLightScenario.pc.pso` in
`media/_library/Shaders.zip` via `tools/re/gpch.py`'s `disassemble`.
In `CarLightScenario.pc.pso`, lines 108–111 scale `v0.xyxy` by
`CB0[0][1].xyzw`, sample `T5[16]` through `S1[1]`
(`g_samplerLinearWrap`), and clamp linear RGB to `[0.001, 0.75]`.
Line 1576 writes `mul o0.w, r4.w, CB3[4][28].w` (`o0.w = t16.a * 1.0`,
no discard; `render_pass == 0x38` alpha-blended forward pass).
`CarShadowDepthLightScenario.pc.pso` lines 28–31 sample `T0[16].w`
through `S0[1]` and emit `mov o0.w, r0.x`.

Previous printed-dial passes rejected any `t16` map containing texels
below `PAINT_THROUGH_ALPHA` (`16`) because `gayge_001` on DSF's DXT1
cabin atlas cannot represent cutout alpha (leaving blank white/grey
dials on `AUD_RS4_06`, `MAZ_MX5_05`, `POR_911TurboS_14`,
`BMW_850CSi_96`, `MIT_LancerEvoIXMR_06`, `SUB_LegacyRS_90`, etc.,
and white button cards on `POR_Panamera_17` and `LOT_ElanSprint_72`).

### Routing to existing kind-1 `FORZA_Decal_LOD1` (`z_gauge_emissive_alpha`)

DSF's existing kind-1 decal shader `FORZA_Decal_LOD1`
(`src/dsfforza/convert/decal_shaders.py`, `g_texDiffuseMap` with
`D3DTADDRESS_WRAP` and `g_PanelTransforms` supporting `steering_wheel`
rotation) already wires `z_gauge_emissive_alpha` (`clip(t.a - 0.5)`,
`128/255 > 0.5 > 127/255`, in `forza_materials.ALPHA_TESTED` and
`decals.COCKPIT_CUTOUT`) with zero new GPCH shaders and zero fitted
constants.

Keep the same pass (`0x38`), unit tiling, native BC1/BC7 format, and
daytime linear `[0.001, 0.75]` -> DSF sRGB transfer on RGB while
preserving linear source alpha. Gate selection on the actual covered
±1 bilinear periodic UV footprint: require `min(alpha) < 16`
(`PAINT_THROUGH_ALPHA`) and `max(alpha) >= 128` (visible above the
`0.5` alpha-test threshold). Skip any draw already covered by opaque
`printed_gauges`, legacy `gauge_art`, `private_gauge`, or a `gayge_001`
slot. Key planned draws by unambiguous `(id(model), id(mesh))` identity
and emit only in DriverEye (kind 1), leaving exterior LODs untouched.
Exclude LOD-0 `z_gauge_emissive_alpha` subsections from cockpit
visibility occluders (`cockpit/visibility.py`) so mostly-transparent
dial cards do not cull solid dial backplates behind them:

1. **Vacant `gayge_001` cell (8 cars / 10 draws)**: when `gayge_001`
   is unused and `joint_gauge_window` fits inside the `ALIGN=4` inset
   interior `(4, 4, 2040, 1016)` (4-texel transparent moat preventing
   adjacent atlas bleed), bake the periodic wrapped RGBA window onto
   `gayge_001` and route the DriverEye draw to `z_gauge_emissive_alpha`
   (`AUD_TypeD_39`, `BMW_850CSi_96`, `BUG_EB110SS_92` [2], `FER_599GTO_11`,
   `MIT_LancerEvoIXMR_06`, `SHE_Cobra427_65`, `SUB_LegacyRS_90` [2],
   `SUN_Tiger_67`).
2. **Dedicated `DialAlphaSheet` via `decals.plan_cockpit` (8 cars / 12 draws)**:
   when `gayge_001` is already occupied or the periodic window exceeds
   `2040 × 1016` (the three `1024²` overlays `AUD_RS4_06`, `MAZ_MX5_05`,
   `POR_911TurboS_14`, plus `CHR_Cuda426_71`, `LOT_ElanSprint_72`,
   `PLY_HemiCudaBJ_70`, `POR_Panamera_17` [5: 3 `dashstructurebezels` +
   2 `steeringwheel`], and `pag_huayra_16`), attach one shared
   `DialAlphaSheet(key, rgba)` per source texture and emit unflipped
   source UVs for `decals.plan_cockpit` (`dial_alpha_N`, `DXT5` sRGB
   with `dwCaps |= 0x8000`, stored in `CockpitDecalPlan.inline_images`
   so two-stage encoding via `cockpit.body_art.plan_cockpit_decals`
   never falls back to `scene_atlas`).

### Full-roster replay and paired checks against `7c1230d1`

Replaying all 759 stock FH4 scenes before (`7c1230d1`) vs after:

- **Coverage**: `677/705` (96.0%, `614/626` cars) -> **`699/705` (99.1%,
  `625/626` cars)** across all DriverEye gauge shaders; excluding
  `w_int_gauges`, `667/695` -> **`689/695` (99.1%)**.
- **Scope**: 16 changed cars / 22 newly covered draws (8 `gayge_001`
  cars / 10 draws + 8 `DialAlphaSheet` cars / 12 draws); 743/759 cars
  have byte-identical sheet digests.
- **Zero regressions**: `0` errors, `0` atlas overlaps, `0` opaque
  dial regressions, `0` emboss regressions (`306 -> 306`,
  `FOR_MustangSVTCobraR_93` digest identical), `0` lamp-cover
  regressions, `0` live digital-dash regressions.
- **Remaining 6 excluded draws**: `FER_250TestaRossa_57` (`fp_a=(0,0)`),
  `JAG_XKRSGT_15` (`fp_a=(6,24)`), `JAG_XKRS_12` (`fp_a=(9,12)`),
  `MCL_570S_16` (`ctrl=12`, `t17` `512 × 2048`), `FIA_124Spider_17`
  (`Dash/dashpad` all-black `mean_rgb=(0,0,0)`), and `JAG_XFRS_15`
  (`Doors/doorjamblr`, `sec=body`).

Paired `--host-free` builds on 9 changed cars (`AUD_RS4_06`,
`MAZ_MX5_05`, `POR_911TurboS_14`, `BMW_850CSi_96`,
`MIT_LancerEvoIXMR_06`, `BUG_EB110SS_92`, `SUB_LegacyRS_90`,
`POR_Panamera_17`, `LOT_ElanSprint_72`) plus 5 controls
(`ASC_KZ1R_12`, `MAZ_MX5_16`, `FOR_MustangSVTCobraR_93`,
`BEN_ContinentalSS_17`, `MER_G63AMG6x6_14`):

- `dsfcar.validate == []` on all 28 packages.
- Kind-0 and kind-2 chunks are 100% byte-identical on all 14 cars.
- All 5 controls are 100% byte-identical across kind 0, kind 1, and kind 2.
- Kind-1 size deltas match exact `DXT5` allocation: `+1364..1368 KiB`
  (`1024²` `dial_alpha_0` or `interior` growth on `AUD_RS4_06`,
  `MAZ_MX5_05`, `POR_911TurboS_14`, `MIT_LancerEvoIXMR_06`,
  `SUB_LegacyRS_90`), `+684..688 KiB` (`BMW_850CSi_96`,
  `BUG_EB110SS_92`), `+348 KiB` (`LOT_ElanSprint_72`), `+96 KiB`
  (`POR_Panamera_17`, cropped `256²` `dial_alpha_0`); max kind-1 VEHC
  is `9.0 MiB` (`< 24 MiB` budget).
- Physical `DAY_LIT` DriverEye renders at `960 × 540` confirm crisp
  dial markings, alpha-cutout LCD windows (`AUD_RS4_06`), Sport Chrono
  dash clock (`POR_911TurboS_14`), and steering-wheel / dash switch
  icons (`POR_Panamera_17`), with live digital gear displays intact.
