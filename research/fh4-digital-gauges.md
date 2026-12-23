# FH4 digital instrument layout (#935)

## Which surface shows the layout (confirmed-static)

The MX-5 has two display islands in one stock Gauges mesh. The converter
assigns generic interior to both and never supplies the UI image. The
[analogue graph](fh4-gauges.md) moves separate needles. In the existing
DSF runs the panels are pale and empty both before that change
(`vm1-20261222-051855`, observe-05) and at rest, 40 and 80 mph after it
(`vm2-20261222-221323`, observe-02 through 04). The I-PACE also has a
blank white cluster in `vm2-20261222-234153`, observe-09.

In Steam 1.478.564.0, open `media/_library/Shaders.zip`. For each of
`digitalgauge_clearcoat` and `digitalgauge`, disassemble
`<name>/<name>CarLightScenario.pc.{vso,pso}` with D3DDisassemble.
Both pairs have the following path.

```text
// VS input TEXCOORD0 = v2.xy, TEXCOORD2 = v3.xy
mad o0.xy, v2.xyxx, CB0[1][1].ywyy, CB0[1][1].xzxx
mad o1.xy, v3.xyxx, CB0[1][3].ywyy, CB0[1][3].xzxx
// PS
sample r0.x, v1.xyxx, T1[3].xyzw, S0[0]
sample r0.y, v1.xyxx, T5[47].yxzw, S0[0]
sample r3.xyz, v0.xyxx, T4[12].xyzw, S1[1]
```

The RGB sample goes through the sRGB decode (0.04045 split, exponent
2.4), then scene multipliers. UV2 feeds the two scalar reads. The mesh
stores each UV transform as offset and scale for U, then offset and
scale for V. Apply each to its unsigned short divided by 65535. The
pinned reader already does this and changes V to bottom origin
(`carbin_importer.py`, `Modelbin.process_mesh`). Undo that last flip once.
Each of the 485 XAML pages has one direct 1280 by 720 Canvas.

To reproduce, use `convert.fh4.reader`, `Library` and `scene_file` as in
`read_car`. For each `stock(scene)` attachment of interest, call
`fh4_paint.apply(lib, md)`, set `model.draw_groups = md.draw_groups` and
take `driver` meshes from `selected_meshes(kind, model, md.levels_of_detail,
set())` with either shader. This selects the cockpit group and LOD0
(both bit 2), material and pass bit 0x10. For each mesh use

```python
xyz, _, start, indices = fh4.decode(model, mesh)
uv = np.asarray(model.uvs[0][start : start + len(xyz)])
xy = uv * (1280, -720) + (0, 720)
triangles = xy[indices.reshape(-1, 3)]
```

Keep the original triangle boundaries. For the counts below sample at
pixel centres, accepting either winding when all three directed edge
cross products have the same sign or zero. Skip zero-area triangles
and take the union. This measures the sampled region before occlusion.
A single bounding rectangle would cover the gap between instruments.
Do not stretch the artwork to a mesh's bounds.

## Cross-checks against shipped images

Two independent checks in the car ZIP are
`Textures/Gauges/digitalGaugeCapture.swatchbin` and
`driverViewProjection_digital.swatchbin` (case insensitive). In these
three cars both use TXCH encoding 19 at +64, transcoding 0 at +40.
Read little-endian u32 width and height at +24 and +28. The first level
size at +76 equals width times height. View that many initial TXCB
bytes as a single plane, top down. Scale the triangle coordinates by
(width / 1280, height / 720) for the capture. The 1680 by 1050 driver
projection already includes the surrounding cockpit. These images
check placement only. They can include frozen readings and omit others.

| Stock Gauges mesh | Triangles | Canvas X | Canvas Y | Capture |
| --- | ---: | ---: | ---: | --- |
| MAZ_MX5_16 left | 29 | 220.87–476.83 | 233.22–602.56 | 640 × 360 |
| MAZ_MX5_16 right | 20 | 797.32–916.11 | 380.25–495.01 | same |
| MAZ_RX7_97 | 10 | 532.35–747.65 | 334.51–416.51 | 640 × 360 |
| JAG_IPACE_18 | 2 | 146.75–1133.25 | 44.93–428.15 | 1280 × 720 |

**MX-5.** Split `gaugeCluster_a_LODS0` by shared vertex index. Its
`digitalGauge` material uses `digitalgauge_clearcoat`. The two components
have 31 and 19 vertices. The root background is #FF1C1C1C. Resolve the
Graphics image's game path within this archive, replacing .png with
.swatchbin. The RGBA8 image is 244 by 362, the declared Fill size at
(227,236). Of 8,004 texels with alpha above zero, 7,998 land in the
left component. Keeping the reader's flipped V gives 4,670. The 230
pixel dividers on artwork rows 143–145 and 211–213 predict capture
rows 189–190 and 223–224. All 115 samples at x=116 through 230 on
each row exceed 0x1c, none on the adjacent rows do. The driver
projection shows those lines, the temperature and fuel scales and the
unit labels on the left. The 2,191 capture samples in the right
component are **all** 0x1c. Its blank projection agrees.

Sum Canvas.Left and Canvas.Top through the Text canvas at (640,177).
Before text transforms, Gear starts at (789,392), width 100, centred
at x=839 inside the right island. ExternalTemp starts at (264,336),
Odometer at (259,406) and TripMeter at (259,453), aligned right at
x=364, 409 and 409 respectively beside the left artwork's units.
Those three left readouts have negative local X and no explicit parent clip.
The positions identify the intended fields. The capture has no such
digits to validate glyph baselines or runtime formatting. Needle_Temp
has a fixed rotation. Needle_Fuel has a Fuel controller and angle keys
400.568 and 319.726 degrees. A check against the capture even rejects
simply freezing the first key. Rotate the 10 by 45 image centre about
its declared origin (0.5, −2.6) then translate by (−5.34,261), adding
the two Canvas offsets. That predicts (255.94,523.65), capture pixel
(127,261), which is background. The needle crosses that row at x=129–135.
Neither the capture nor the Loaded trigger establishes a driving fuel value.

**RX-7.** The nested baked km label at (698,390) is entirely inside
the mask (512 of 512 centres, zero with flipped V). The first odometer
digit extends past the left edge. The capture has 43 samples above the
centre background byte 60 outside the mask, all in columns 263–265.
The driver projection cuts off that digit at the left edge.

**I-PACE.** All 281,132 nonzero-alpha samples of Graphics_Main at
(181.996,64) land on `24_digital_gauges`. The capture and projection
show the two dials, D and zero mph. The fuel background is at
(902.667 − 48.669, 607 − 276.337), outside its parent canvas yet
inside the right dial. At x=920, y=381–386 the capture shows white
fuel fill (255) through transparent Graphics_Main texels. Clipping
Fuel_Animation children at the parent's y=607 would remove this arc.
The capture also contains CenterStack_Logo at (561.062,546).
All 3,777 nonzero-alpha samples miss the cluster. The projection has
no logo there. Even the separate CenterConsole `17_nav` mesh covers
only x=35.02–163.39, y=585.91–692.77, all 13,696 capture samples zero.
On the MX-5, CenterStack `nav_a_LODS0` shares the cluster material name
and shader but covers only background plus two UV-degenerate triangles.

## Scope of a first offline pass

The local `out/digi/survey.jsonl` uses `build.fh4._player_scene` on the
759 player archives. Of 485 with XAML, 222 contain literal `Binding Gear`.
376 cars have a stock **Gauges** driver mesh with either shader (380
meshes). 367 also have XAML, 171 of those have literal Gear. This misses
other attachments such as BMW_M4_14's Dash gaugePod. On 26 of the 367
at least one UV extent leaves the canvas. Sampler addressing there is
open. Explicit clips also require separate handling. CHE_Corvette_20
and MCL_Speedtail_19 use ClipToBounds, KOE_Agera_11, MCL_P1_13 and
MCL_P1Owen_13 have Image.Clip.

For a minimal diagnostic, intersect the triangle union with individual
static image layers. In `out/digi/strict.jsonl`, take only direct root
Canvas Image children with Stretch=Fill, no children, no attributes
besides Name, Source, Canvas.Left/Top, Width, Height and Stretch, no
matching storyboard TargetName and a local UI swatch. This gives 363
images on 180 cars. Requiring native dimensions gives 314 on 165.
For each canvas pixel centre subtract Left and Top, floor each component
and sample alpha within the image. 266 images on 160 cars have at least
one nontransparent sample on Gauges. Requiring integral placement as
well leaves 134 on 105, including the MX-5 Graphics. These are candidate
layers before compositing, animation, culling or occlusion. No count
here estimates how many cars show a fault.

## What DSF can drive

See [digital displays](cockpit.md#digital-displays), Driver.exe
0x00891670 and `tools/asi/src/mod_dash.cpp`. Digital dials add a vertical
texture offset from `g_fDigiData`. Native id 2 supplies mph digits,
1 an RPM bar, 6 gear divided by seven (reverse then 1–6 in the existing
strip) and 7 the forward flag. The dash module supplies km/h and RPM
digits, RPM and flash time. The MX-5's Gear has a live input. Its
MaxGear=8 does not expand that strip. The I-PACE uses Speed and
AnalogGear with separate R/N/D artwork. Id 7 distinguishes R from D,
with no neutral state. Fuel, external temperature, odometer, trip and
wall clock have no corresponding live channel in this path.

The MX-5 style names DG2_LCD. In `media/ui/Fonts.zip` the family at
the start of `DG2_LCD-BOLD.vfont` matches. The u16 count at +128 is 23.
At +196, each 28-byte record gives code point (+0 u32), vertex and
index counts (+8 and +10 u16), and offset (+12 u32) in .vfont0.
There three u32s repeat the code point and counts, followed by eight
bytes per vertex and u16 indices. All 23 records agree, including R
and 0–9. Every index is in range and the last record ends at byte
28,344. The same checks consume DG1_ArialBold and DG5_QuartzMS exactly.

Next test the font positioning and edge rendering on the RX-7's
captured digits and I-PACE speed before attempting the uncaptured
MX-5 gear. Separately check layer order, alpha and lighting before
using the static layers in DSF. This study establishes coordinates and
coverage only. It does not execute XAML or change the converter.
