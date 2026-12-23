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
