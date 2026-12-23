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
1028 × 1028 and 1044 × 1036 with the native padding. Keep both unchanged.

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
