# FH4 digital instrument layout (#935)

## Which surface shows the layout (confirmed-static)

The MX-5 has two display islands in one stock Gauges mesh. Before the
[static island pass](#static-islands-in-the-driver-draw-confirmed-static)
both received generic interior without the UI image. The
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
(mask 0x02 in each), material and pass mask 0x10. For each mesh use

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

## Original player survey

The local `out/digi/survey.jsonl` uses `build.fh4._player_scene` on the
759 player archives. Of 485 with XAML, 222 contain literal `Binding Gear`.
376 cars have a stock **Gauges** driver mesh with either shader (380
meshes). 367 also have XAML, 171 of those have literal Gear. This misses
other attachments such as BMW_M4_14's Dash gaugePod. On 26 of the 367
at least one UV extent leaves the canvas. Sampler addressing there is
open. Explicit clips also require separate handling. CHE_Corvette_20
and MCL_Speedtail_19 use ClipToBounds, KOE_Agera_11, MCL_P1_13 and
MCL_P1Owen_13 have Image.Clip.

The early static-image filter in `out/digi/strict.jsonl` found 134
integral, native-size layers on 105 cars with at least one opaque
or translucent sample on Gauges. It counted candidates before
composition, animation, culling or occlusion. See [static islands](#static-islands-in-the-driver-draw-confirmed-static)
for the visible markings.

## What DSF can drive

See [digital displays](cockpit.md#digital-displays), Driver.exe
0x00891670 and `tools/asi/src/mod_dash.cpp`. Digital dials add a vertical
texture offset from `g_fDigiData`. Native id 2 supplies mph digits,
1 an RPM bar, 6 gear divided by seven (reverse then 1–6 in the existing
strip) and 7 the forward flag. The dash module supplies km/h and RPM
digits, RPM and flash time. The MX-5's Gear has a live input. Its
MaxGear=8 does not expand that strip. The I-PACE uses Speed for digits,
AnalogSpeed for a needle and AnalogGear for separate R/N/D images.
Id 7 distinguishes R from D,
with no neutral state. Fuel, external temperature, odometer, trip and
wall clock have no corresponding live channel in this path.

## Digital gauge fonts and placement (#935, confirmed-static)

The MX-5 style names DG2_LCD. In `media/ui/Fonts.zip` the family at
the start of `DG2_LCD-BOLD.vfont` matches. The u16 count at +128 is 23.
At +196, each 28-byte record gives code point (+0 u32), vertex and
index counts (+8 and +10 u16), and offset (+12 u32) in .vfont0.
There three u32s repeat the code point and counts, followed by eight
bytes per vertex and u16 indices. All 23 records agree, including R
and 0–9. Every index is in range and the last record ends at byte
28,344. The same checks consume DG1_ArialBold and DG5_QuartzMS exactly.

The five DG files have 115 glyph records and 6,405 triangles in total.
The float at record +4 is advance in em. The header float at +144
equals the signed value at +152 divided by units per em at +188, to
float precision. This is the font ascent. DG5 uses 1900/2048 here,
distinct from 2181 at +176. At +130 a u16 counts 12-byte kerning
records after the directory (two code points and a float). The last
three u32s repeat count, page length and count. The offline probe
rejects runs containing listed pairs, including DG1's `11`.

In the readable DXBC at Steam executable file offset `0x5b0fbc0`,
`GlyphInstanceData` holds posOffset and indexInfo. The VS fetches a
float4 from vertData using indexData, passes (abs(x),y) plus the
instance offset to the matrices, and emits (u,v,sign(x)). At
`0x56c9970`, `0x5769a00` and `0x576a950` the PS computes
`d = (v - u*u) * sign(x)` with interpolated attributes. It divides by
the length of the screen derivative and applies `AAtweak` from CB0.
The following checks use just the geometric interior d >= 0. They
do not predict edge alpha. The float4 (−0.5,0,0,1) at `0x5c8f520`
beside the .vfont string supplies the half-em origin hypothesis.
The tests below check that offset independently. The CPU write to
posOffset has not been traced.

### Reproducing the position checks

Use `tools/re/fh4_gauge_text.py` with the archive above. For each
FastTextBlock read the style setters, then override them with local
attributes. Add the parent Canvas.Left and Canvas.Top offsets. For
example, given the open font ZIP `z`, the RX-7's captured odometer gives

```python
from tools.re import fh4_gauge_text as gt

name = "DG5_QuartzMS.vfont"
font = gt.read_font(z.read(name), z.read(name + "0"))
triangles = gt.position(
    font,
    "000,663.7",
    left=430.183,
    width=300,
    size=42.667,
    alignment="Right",
    baseline=332.511 + 42.667 * font.ascent,
    scale_x=0.95,
)
```

Subtract the sum of advances times FontSize from Width. Add half
this remainder to Left for centred text or all of it for right
alignment. Scale X about the block centre where the XAML specifies
origin (0.5,0.5).
For these checks test baseline = Top + FontSize × ascent. Multiply
only the returned XY by capture width / 1280 (all these captures are
16:9). Sample each triangle at pixel centres as above, interpolating
u, v and sign. Compare the union with the high bit of the capture
byte in the indicated field, a fixed diagnostic for light text.
Bounds below exclude the high endpoint. The text values are capture
observations used as inputs, never defaults for a car.

| Car, field and sample | Font | Crop x,y to x,y | Predicted | Capture | Common / predicted / observed pixels |
| --- | --- | --- | --- | --- | --- |
| MAZ_RX7_97 odometer 000,663.7 | DG5 | 255,165–380,190 | 263,171–360,189 | 263,171–360,189 | 457 / 457 / 524 |
| MAZ_RX7_97 trip 000.0 | DG5 | 290,190–348,210 | 300,191–342,202 | 300,191–342,202 | 177 / 177 / 219 |
| POR_911GT2_12 speed 0 | DG5 | 615,177–693,298 | 631,195–677,265 | 631,195–677,264 | 1585 / 1662 / 1685 |
| AST_DBS_09 gear 1 | DG4 | 560,66–650,200 | 594,104–612,168 | 594,104–612,168 | 657 / 657 / 657 |
| JAG_IPACE_18 speed 0 | DG1 | 312,222–387,281 | 335,229–361,270 | 334,235–361,276 | 451 / 646 / 684 |
| FER_355Berlinetta_94 gear 1 | DG2 | 288,139–333,191 | 306,145–319,190 | 306,146–319,190 | 245 / 257 / 258 |
| FIA_124Spider_17 gear 1 | DG2 | 385,185–450,235 | 417,198–425,223 | 416,198–425,223 | 99 / 100 / 108 |

The RX-7 UV triangles exclude 28 odometer samples in both masks and
zero trip samples. The earlier count of 43 includes faint edges down
to the background. Using a full em below Top instead moves the first
odometer row from 171 to 173 and cuts overlap to 244.

**I-PACE discrepancy.** Text_Speed binds Speed at (248.25,219),
width 200, centred, size 56. The ascent 1854/2048 predicts baseline
269.70. The entire zero sits six rows lower in the capture. Both boxes
fit inside the display. DG1 speed on JAG_FPace_17 also starts two rows
lower at half resolution, and gear on ALF_Giulia_16 starts four rows
lower at full resolution. `fontsettings.xml` includes the file as
DG1_ArialBold while its internal name and the XAML say DG1_Arial.
The other four default DG names match their headers. This is a lead,
not proof of substitution. The probe requires an explicit baseline.
Do not add a DG1 offset. The next check is the resolved font and
posOffset for one DG1 run against DG2 at the same size.

The two I-PACE storyboards test different inputs independently.
AnalogSpeed seeks Speedo Analog, rotating Needle_Speed from 47.892 to
311.191 degrees. Rotating its 30 by 59 image centre about (0.5,−1.585)
at the first key and adding (333.25,341.75) predicts (256.99,330.72).
The capture there is white (255). The XAML gives no verified mapping
from DSF mph to seek percentage. AnalogGear seeks Gear Analog, whose
last key shows Shift_D. The Shift_Animation offset (203,103) gives
the D image origin (333.336,164.097). At native size 30 by 35, 570 of
573 source alpha high bits overlap capture high bits there. R and N at
their declared positions overlap only 412 of 618 and 423 of 630.
The D uses image artwork and has no text baseline.

**MX-5 prediction.** The Fiat 124 Spider and MX-5 resolve the same
DG2 gear geometry, including width 100, size 64 and ScaleX 1.2. At
baseline 392 + 64 × 0.851 = 446.464 the predicted 1 has identical
triangles on both. The Fiat shows it. The Mazda capture is blank.
Each of R and 1 through 6 fits entirely inside the Mazda's right UV
island at 640 by 360. This checks geometry only. Font selection,
edge coverage, compositing and the live inputs are still separate work.
Local measurements are in `out/digi/verify-text.log` and `details.log`.

### DG2 gear edges at 640 × 360 (#935, confirmed-static capture checks)

The Ferrari captures distinguish a fractional baseline from a rounded
horizontal pen. For a single centred DG2 glyph, round
`(Width - FontSize * advance) / 2` to the nearest **local Canvas unit**
before ScaleX about the block centre. Keep the fractional Canvas offsets
and `Top + FontSize * ascent`. The 575 pen is 15.4 → 15, the 599 GTO
23.2 → 23 and the 355 30.6 → 31. The 355's Left is 560.793. Rounding
the absolute origin instead misses 48 high bits there. The captures
do not settle half ties or the CPU implementation of posOffset.

All DG2 gear vertices have u = 0 and positive sign. The PS above
therefore uses an affine distance field v. The float4 immediately
after the candidate origin at file `0x5c8f530` is (1, 0.5, 1, 1).
Testing it as AAtweak gives `saturate(0.5 + v / length(gradient(v)))`,
with derivatives in **capture pixels**. Apply opacity to each triangle
and combine coverage by source-over. The controls below check the
result independently of the untraced constant upload. The offline
probe samples pixel centres with inclusive edges. It does not emulate
GPU subpixel rounding or shared-edge tie rules.

Read DG2_LCD-BOLD from the font ZIP as above. Compare rounded red
against the top-level encoding 19 DigitalGaugeCapture in each half-open
crop. For example, on the 575 the matching BGmerged source rectangle
is solid opaque black at [18,42) × [3,55).

```python
f = gt.read_font(z.read("DG2_LCD-BOLD.vfont"), z.read("DG2_LCD-BOLD.vfont0"))
a = gt.dg2_coverage(f, "1", (329, 90, 341, 116), left=640, top=185, width=56, size=48)
red = np.rint(247 * a)
```

| Car | Left, Top, Width, size | Capture crop | Red within one byte |
| --- | --- | --- | --- |
| FER_575_02 | 640,185,56,48 | 329,90–341,116 | 312/312 |
| FER_599GTO_11 | 893,333,80,64 | 460,164–475,185 | 315/315 |
| FER_355Berlinetta_94 | 560.793,285.06,120,112 | 288,140–333,191 | 2,295/2,295 |

The 599 uses red 255 on black. Stop above Gear_Graphics at page
y=371. For the 575 and 599, all 48 partially covered samples in
each crop agree within one byte. Leaving the pen fractional misses
every predicted partial sample on both. Averaging a 2×2 native
raster after rounding the pen leaves maximum errors of 72 and 30.
The 355 has a second DG2 block at the same position with literal
8 and Opacity 0.3. Use `b = dg2_coverage(..., "8", ..., opacity=0.3)`
and red `238 * (a + (1 - a) * b)`. Applying 0.3 to the finished 8
instead misses seven samples by 2–4 bytes, all at triangle overlaps.

For FIA_124Spider_17 and MAZ_MX5_16 use (789,392,100,64), ScaleX
1.2, pen 33 and baseline 446.464. Clip to the small UV0 island
at (640u,360(1−v)). All 1,587 Fiat samples agree by class for 1.
The 1,451 uncovered samples have red 42–43, the 71 solid samples
235–236 and the 65 partial samples lie between. Keeping the fractional
pen misclassifies 19 samples and rounding the scaled page origin
misclassifies 20. The declared
28 → 255 red blend still misses by up to 20 bytes. The Mazda's
2,191 samples are all 28. Its driverViewProjection_digital also
shows blank gear, odometer and trip fields. Neither capture establishes
live behaviour. This probe supplies no readings to the converter.

## Native image layers (#935, confirmed-static)

The first artwork on the MX-5 is usable as a **background**. Treating
it as a finished display would lose both needles and every text field.
A screen capture would instead freeze the needles. The following probe
stops before unsupported content. The converter now uses this same
reader on individual islands.

### Alpha and order

In the same Steam executable, disassemble the DXBC at file offsets
`0x56f9cf0` and `0x56fa760`. The textured UI pixel shaders multiply
the sample RGB by diffuse RGB and vertex opacity times diffuse alpha.
They multiply sample alpha by that same opacity factor. After
`finalOutputMultiply`, the SDR branch divides RGB by output alpha
plus 0.000010, applies `SDRGamma` (cb3[0].w) and multiplies by alpha.
There is no second multiplication by sample alpha at the texture read.
This establishes a candidate convention. Neither the actual constants
for these pages nor the hardware blend state follow from DXBC alone.

Across the 485 player pages above, all 2,941 `UI/*.swatchbin` files
(including subdirectories) have TXCH encoding 13. At the first level
2,394 contain fractional alpha. In all 2,941 every RGB byte is at most
alpha. For untinted images over an opaque base the capture checks below
support premultiplied source-over in encoded bytes. With opacity p, use
`p * RGB + (1 - p * A / 255) * background`. Round to nearest byte
after each layer for the diagnostic. The negative control multiplies
source RGB by A/255 again. These checks compare only red with the one
capture plane. They cannot establish full colour, HDR or runtime gamma.

| Car and native layer | Pixels with 0 < alpha < 255 | Absolute red error > 1 | Same test multiplying twice |
| --- | ---: | ---: | ---: |
| REN_Clio197_07 Graphic_Diag, 48 × 66 at (614,396) | 1,210 | 0 | 1,184 |
| POR_918Spyder_14 Graphics_Battery, 194 × 242 at (948,310) | 5,998 | 0 | 5,595 |
| MAZ_MX5_16 Graphics, 244 × 362 at (227,236) | 2,042 | 6 | 1,679 |
| FIA_124Spider_17 Graphics, 244 × 362 at (224,236) | 2,082 | 1,721 | 1,787 |

Use black under the first two, #FF1C1C1C under the others. For half-size
captures average each **page-aligned** 2 × 2 after composition, including
transparent padding, then round. Average source alpha on the same grid
to select partial samples. All 3,168 Clio samples agree exactly. On
the RX-7 the nested opaque km artwork gives 118 exact matches of 128,
the others within one. In the Holden, black Text_Graphics_3 at opacity
0.7 over #FF428D6C gives 755 exact of 795 complete blocks, all within
one (capture x=321..373, y=172..186). This precision is a measurement,
not a tolerance for deciding what to draw.

**Fiat counterexample.** In capture [0,112) × [0,118), the MX-5 has
13,216 samples of 28. The Fiat has 11,552 of 43 and 1,664 of 42 despite
the same declared base. On row 190, x=116..229, the white divider is
255 on the Mazda and 235 or 236 on the Fiat. The discrepancy extends
to flat areas independent of glyph placement. Capture transfer and
different revisions of the artwork remain possible. Apply no correction.

**Order controls.** On the Porsche, Graphics_Center_Console at (409,0)
is opaque. A later black rectangle of opacity 0.3 covers its width on
rows 52..295. Of 81,095 nonzero red samples there, 78,785 differ by
more than one if the image goes last. With the mask last,
`round(0.7 * R)` matches 64,964 exactly and all within one.
On the I-PACE, for an independent overlap check only, take nearest
texels at pixel centres for Fuel_Animation/Background and the later
Graphics_Main (first pixels at (854,331) and (182,64)). At 7,618
pixels both are opaque with different red. 7,528 equal Graphics_Main
and zero equal Background. The transparent area admits fuel fill as
described above. These checks test order, leaving fractional filtering
and the fuel transform open.

### Reproducing the offline probe

Use `fh4_gauge_layers.native_crop(page, (0, 0, 1280, 720), resolve)`
on the MX-5 XAML. Use the UI swatch resolver from `fh4_gauges.find`
(`_swatch`, TXCH encoding 13). Inspect the returned `layers`, `images`,
`stopped_at` and `reason`.

The probe reads literal Canvas positions, opaque colours, Rectangles
and native Fill images in document order. It neither executes XAML
nor resolves styles. A crop wholly inside a fractional rectangle avoids
its edges. The MX-5 stops at Needle_Temp, the I-PACE at Fuel_Animation.
For RX-7 use (532,332,748,420) to reach Text_Trip_Odo, for the Holden
(56,328,1230,380) to reach Start_Up_Mask. Upper bounds are exclusive.
The Porsche order and battery controls above isolate individual
layers separately because earlier elements use unsupported properties.

### Full-page census

The original probe in `out/digi/census-review.log` stopped at explicit
Z order on 13 of 367 pages, returned no RGB on 58, drew fills alone
on 247 and composited 56 images on 49. Count `prefix.images` even
when the image is unnamed, as on QDA_VTech_77. The most common stops
were unsupported geometry (106 pages) and fractional edges (96).
The probe stopped at the first unsupported layer. Across whole pages,
244 contained both FastTextBlock and StoryboardController, 117 only
text and five only controllers.

The sole page with neither element, HOL_HSVGTSR_96, contains literal
OFF and .0 L/100KM in the alpha masks of Text_Graphics_1 and _3.
The UV union includes
all 1,506 and 985 nonzero texels respectively. Even this case would
bake readings. The per-page results are in `out/digi/census-review.log`.

The initial 1280 × 720 BC3 packing check measured mean absolute RGB
errors of 4.23 and 1.75 bytes on the MX-5 and RX-7 respectively.
With [Volt shading](cockpit.md#digital-displays) and the DSF grade at
LA_REF, the Mazda background (24,28,24) predicts (35.6,41.9,47.8)
on screen. Divider pixel (320,380) decodes to (239,243,239) and
predicts (226.4,219.2,214.1). The check was offline. The converter
uses a square atlas.

### First unsupported MX-5 layer

Check Needle_Temp separately, without baking it. Let C be
RenderTransformOrigin times the native image dimensions, R the
RotateTransform matrix (positive angles turn right towards down)
and T the TranslateTransform vector. For image point P the prediction
is `LeftTop + C + R(P - C) + T`. Invert this at capture centres
(2x+1,2y+1), keep points inside the image, floor and test the red high
bit. These direct children have identity Scale and Skew and no named
storyboard target. Compare to the capture high bit as for glyphs.

On the MX-5, using 189.802 degrees and T=(−5.34,261), 77 of 80
predicted samples are bright. Inside the transformed image there are
79 bright capture samples where the averaged Graphics prefix was dark.
Omitting T gives zero of 78 and translating before rotation misses
the page. The Fiat has 78 of 80. Independently CHE_CorvetteZ06_15's
11 × 270 Needle_Oil_Pressure and Needle_Oil_Temperature use angles
−99.731 and −262.815 with T=(134.539,−136.541). They give 76 of 80
and 79 of 82. Omitting T gives zero of 79 and zero of 80. This checks
position only.

Filtering remains unresolved. Restrict the MX-5 comparison to the 97
capture samples with all four page pixel centres inside the transformed
image. Inverse-map the capture centre and bilinearly sample RGBA at
texel centres, clamping at the edges. Blend over the averaged prefix.
Seven red predictions miss by more than one byte (maximum 33), versus
35 using nearest and 44 sampling bilinearly at page resolution before
2 × 2 averaging. On the native I-PACE logo over black, 150 of 11,218
miss by more than one with bilinear and 1,221 with nearest. Next check
the UI vertex shader's final screen coordinates and sampler state
before adding fractional placement. A live fuel value still needs a
source. Local evidence is in `out/digi/`
(`census-review.log`, `pairs-round.log`, `layer-controls-final.log`,
`verify-fixed.log`, `edge-interior.log` and `layer-controls.png`).

## Static islands in the driver draw (confirmed-static)

The left MX-5 display can show its printed scales, unit labels and
dividers independently of the UI needles and digits. The right display
has no such art and keeps its old material. The RX-7 has a separate
image called Text_Trip_Odo_Baked. Inspection shows just **km**. Both
number fields come later. The Clio's lower panel carries a car outline.
Its clock and odometer occupy other parts of the page.

### Selection and independent check

Repeat the stock Gauges selection above on each player ZIP. Save the
reader's UV0 before sheet mapping. Pass the list of
`(section_name, subsection, uv, indices)` to
`convert.fh4_gauges.find(ns, z, media, meshes)` once per car. The first
two fields are used for binding only. Of 759 players, the same 367
mesh and page pairs give **three** cars with one eligible island each.
These were the only changes from zero static FH4 panels. Inspect all
three crops against the digital capture and driver projection when
repeating this survey. A colour test alone cannot tell a unit label
from a preprinted reading.

1. Split triangles by shared indices. For each component keep one
   texel of filter support around the page coordinates and round the
   crop out to whole 4 by 4 BC3 blocks. Reject crops crossing the page
   or exceeding the existing 512 square atlas. Apply the literal
   reader above to the crop. For instance, the RX-7's fractional
   background edges are all outside its crop.
2. Require one native image on a uniform literal backing with a
   separate bound FastTextBlock or rotated Image at the stop. Leave
   that layer and all later content out. Neither the binding nor the
   angle supplies a reading. This conservative subset can miss other
   usable art behind unsupported nodes. Do not guess their bounds.
3. A capture checks only one channel. Restrict the composite to one
   foreground colour over the base. Take the RGB at maximum red as
   the foreground, requiring red to increase. For each pixel intersect
   the coverage intervals for all three channels with [0,1]. A channel
   must satisfy `abs(base + coverage * (ink - base) - byte) <= 0.5`
   from rounding to a byte. Keep the original composite bytes.
4. For native (Clio) or half resolution (both Mazdas) compare the red
   plane at the corresponding 1×1 or 2×2 source blocks. Require all
   texel centres in a block inside the triangle union and the whole
   block at the same red endpoint. Require an exact match on **every**
   solid foreground block and at least one matching background block.
   Later layers can cover background. No capture pixels enter the DDS.

| Car | Crop x, y and size | Faces | Matching foreground | Matching background |
| --- | --- | ---: | ---: | ---: |
| MAZ_MX5_16 | 216,232 264×372 | 29 of 49 | 584/584 at 255 | 18,540/18,744 at 28 |
| MAZ_RX7_97 | 528,332 224×88 | 10 of 10 | 11/11 at 228 | 3,258/4,225 at 60 |
| REN_Clio197_07 | 588,384 104×92 | 20 of 40 | 186/186 at 253 | 7,002/7,002 at 0 |
| FIA_124Spider_17 control | 216,224 260×384 | 0 moved | 0/580 at 255 | 0/19,193 at 28 |

The Fiat's similar artwork fails this check. The I-PACE cluster
already exceeds the tile width and needs fractional placement. Keep
the old material on a missing or ambiguous result (including multiple
passing islands), an existing digital plan or a host without the
needle path. The generic material survey still sees the source
shader. Check `cockpit.interior.digital_displays` for the actual draw.

### DSF binding and reproduction

Cull with the original opaque geometry in place. Removing 29 faces
before culling raised the MX-5's retained triangle count from 54,395
to 54,801 even before adding those faces back. Transfer just the surviving
faces of the island, preserving positions and winding. All 59 decoded
faces have `cross(b-a,c-a) dot (eye-a) > 0`, the orientation used by
`digital_dash._oriented_fan`. Keep the original chase geometry. Put
the crop at (0,0) with UV = (pageXY - cropOrigin) / 512 and slot (5,0)
in the [Volt draw](cockpit.md#digital-displays). One opaque single-mip
sRGB BC3 texture and the new draw cost 266,240 archive bytes per car
in the five paired builds. No scale change or live field is supplied.

Run `uv run dsff fh4 build $cars --db $db --car $name --out $dir` per
car with the readable Steam media and database. The paired spool 1
builds in `out/islands/base965` and `out/islands/final` differ only in
VEHC kind 1 on those three cars. The Fiat and I-PACE match on all
kinds. Camera and dial calibrations match on all five. Group the
DashboardInstrument vertex bytes by the two half floats at +12.
Slots (1,0) and (2,0) match byte for byte including UVs, with
186/186 vertices on the MX-5 and 296/298 on the Clio.
This RX-7 had neither live channel. Slot 5 adds 31, 12 and 21 vertices
respectively for MX-5, RX-7 and Clio.

For an offline visibility check load each archive with
`car_render.load_scene` (entry interior, physical=True) and rasterise
at `render_compare.cockpit_camera({"entry": report})`, 1280 by 720.
Count pixels whose nearest opaque triangle has the reported digital
material UID. For the paired day_lit illustration the local diagnostic
samples only that UID unlit, with bilinear interpolation of the four
sRGB-decoded neighbours at `UV * 512 - 0.5`. The stock renderer treats
it as ordinary trim. The two Mazdas change 3,439 and 604 pixels, all
on those faces. The Clio changes zero. Its 74 int_simpleglass faces
draw opaque in front of the dials (#967). Hiding just those faces on
both sides exposes the new outline, 8,059 pixels on the lower panel
in the 720 by 400, 15 degree detail from the same eye.

See `out/islands/` locally for `final-survey.log`, `verify.log`,
`render-final.log`, `controls-final.log`, `dials.log`, `face-final.log` and
`gauges.jpg`. This test covered only static markings. The later
gear and speed checks below include motion. Fuel, temperature and
distance remain open in #935.

## Live DG2_LCD gear islands (confirmed-static)

`convert.fh4_gauges` extends the island finder to drive verified single-field
`{Binding Gear}` islands live on DSF's native `GEAR` channel (`slot (6, 0)`,
`v_offset = float32(gear) * float32(1 / 7)` for `R, 1..6` at `Driver.exe`
`0x00891896`; [digital displays](cockpit.md#digital-displays)), on the same
512 × 512 sRGB BC3 Volt digital atlas alongside any static markings island.

### Eligibility and derivation

All rules follow directly from FH4's XAML, `.vfont`/`.vfont0`, DXBC shaders
(`0x5b0fbc0` VS, `0x56c9970` PS, `(-0.5, 0)` origin at `0x5c8f520`,
`AAtweak = (1, 0.5, 1, 1)` at `0x5c8f530`), and DSF's `GEAR` channel:

1. **Font and coverage**: only `DG2_LCD` (`DG2_LCD-BOLD.vfont` + `.vfont0` in
   `media/ui/Fonts.zip`), where every gear glyph vertex has `u = 0` and
   `sign = +1` (affine distance field). Local pen is rounded to nearest Canvas
   unit before `ScaleX` about block centre (`round((Width - size * advance) / 2)`
   for `Center` and `round(Width - size * advance)` for `Right`, requiring
   `RenderTransformOrigin="0.5,0.5"` when `ScaleX != 1`), with fractional
   `Top + size * ascent` baseline and per-triangle source-over coverage
   `saturate(0.5 + v / length(grad(v)))` at the output cell scale.
   `TextAlignment="Right"` local pen rounding is independently verified to
   1 byte on 3 captures (`Left=601.192, Top=273.209, Width=60, FontSize=42.667`,
   `remaining=37.5998 -> 38`): `FER_F430Scuderia_07` (1,292/1,292 within 1 byte,
   1,264 exact), `MAS_MC12_04` (1,292/1,292, 1,267 exact), and `MAS_MC12_HE_04`
   (1,292/1,292, 1,267 exact); negative controls fail badly (fractional
   `remaining` max err 118–121, `floor(remaining)` max err 132–137, absolute
   `round(left + remaining)` max err 93–95). `DG1_Arial` (unsolved vertical
   offset), `DG3`/`Moire`, `DG4` and `DG5` remain excluded until their
   placement and edge filtering are verified.
2. **Per-island XAML subset**: evaluates root/nested `Canvas` elements in
   document order for the island crop, allowing literal backing colours,
   integer-placed native RGBA8 `Image` layers (`BG_Merged`, `Background_Gear`),
   un-controlled `Opacity="0"` masks whose startup storyboard ends at opacity
   `0` (all 8 live gear cars have only `Start_Up_Mask` fading `1 -> 0` at
   `0:0:1`), literal static `DG2_LCD` overlays (e.g. `FER_355Berlinetta_94`'s
   0.3-opacity `"8"`), and one `FastTextBlock` binding `{Binding Gear}` (with
   strict `StaticResource` style resolution). Off-crop rotated needles (guarding
   `CenterX/Y` and transform order) and off-crop text (derived from FH4's
   `DG1`–`DG5` `.vfont` bounds: max `ascent - min(y) = 1.628 em`, min
   `ascent - max(y) = +0.011 em`, and `<= 0.5 em` bearing overhang on the
   non-overflowing side) are skipped; explicit `ZIndex`, `Grid`, `ClipToBounds`,
   non-`"Visible"` `Visibility`, storyboard-targeted `<Canvas>` nodes, active
   `StoryboardController` targets, and non-`DG2_LCD` fonts are rejected.
3. **UV containment and 7-state BC3 block isolation**: tries cell scale `1.0`
   then `0.5` so all 7 rendered cells (`R, 1..6`) fit strictly in one vertical
   column of the 512 × 512 atlas without overlapping any static crop. Every
   scaled glyph triangle coordinate must lie inside the tile crop and every
   interior sample (`cov > 0.5`) of all 7 glyphs must lie strictly inside the
   island's UV0 triangle union (this excludes 3D bezel components such as the
   three outer bezel groups on `FER_355Berlinetta_94`). The 7 enclosing 4-row
   BC3 block ranges `[b0_i, b1_i)` at DSF's `float32(i) * float32(1/7)` offsets
   must be strictly pairwise disjoint; `_blit_gear_column` clamps each tile's
   write strictly to `[b0_i, b1_i)` and pads edge rows through block boundaries
   so bilinear filtering and BC3 compression never bleed across gears.
4. **DSF gearbox check**: `Panel.bind(..., vo3d_data=vo3d_data)` checks that
   the passed `VO3D` has a valid 1..6-speed DSF gearbox (`1 <= p282 <= 6`,
   `p275 < 0`, positive forward ratios `p276..`). At `Panel.bind` time
   (`cockpit/interior.py`), `vo3d_data` is the host's `VO3D` before
   `handling.apply` runs later in `port_car` (all 8 live gear FH4 cars have
   6 forward gears in both FH4 `Data_Car` and their matched hosts).

### Roster survey and paired verification

Across all 759 FH4 player archives (`fh4_gauges.find` with `media/ui/Fonts.zip`),
the three existing static-markings cars (`MAZ_MX5_16`, `MAZ_RX7_97`,
`REN_Clio197_07`) kept their markings. This first gear pass added
eight live `DG2_LCD` islands, bringing coverage then to ten cars.
The MX-5 shared a 512 × 512 atlas with its static markings (+0 bytes).

| Car | Scale | Atlas column | Island tris | 7-state BC3 bleed | Capture full-crop check |
| --- | ---: | --- | ---: | ---: | --- |
| MAZ_MX5_16 | 0.5 | 64w @ x=448 | 20 (+29 static) | 0 (7/7 distinct) | blank capture (28), identical geometry to Fiat |
| FIA_124Spider_17 | 0.5 | 56w @ x=456 | 10 | 0 (7/7 distinct) | 1,587/1,587 class-exact (known Fiat transfer curve) |
| FER_575_02 | 1.0 | 52w @ x=460 | 10 | 0 (7/7 distinct) | 840/840 within 1 byte |
| FER_F430Scuderia_07 | 1.0 | 60w @ x=452 | 11 | 0 (7/7 distinct) | 1,020/1,020 within 1 byte |
| FER_355Berlinetta_94 | 0.5 | 48w @ x=464 | 8 | 0 (7/7 distinct) | 3,072/3,072 within 1 byte |
| FER_360Challenge_03 | 0.5 | 36w @ x=476 | 2 | 0 (7/7 distinct) | — |
| MAS_MC12_04 | 0.5 | 32w @ x=480 | 14 | 0 (7/7 distinct) | 1,408/1,408 within 1 byte |
| MAS_MC12_HE_04 | 0.5 | 32w @ x=480 | 14 | 0 (7/7 distinct) | 1,408/1,408 within 1 byte |

Paired before (`1425322e`) vs after builds of 6 cars (`MAZ_MX5_16`,
`FIA_124Spider_17`, `FER_575_02`, `FER_F430Scuderia_07`, `FER_355Berlinetta_94`,
and control `MAZ_RX7_97`) pass `port_car.run_lint` (`0 problem(s)`), show
`render_compare` visual digests `5 changed, 1 unchanged` (`MAZ_RX7_97`
unchanged), change only VEHC kind 1 on the 5 affected cars, preserve all
pre-existing `DashboardInstrument` vertices and `MAZ_MX5_16`'s static `264 × 372`
BC3 blocks byte-for-byte, and change 100% of offline `car_render` interior
pixels strictly inside the new digital-display islands (`+534`, `+485`, `+241`,
`+278`, `+179` px; `0` outside; `0` on `MAZ_RX7_97`).

## Multi-font Loop-Blinn live gear islands (Part 2, confirmed-runtime)

`convert.fh4_gauges` extends live gear islands from `DG2_LCD` only to all four
capture-verified FH4 digital-gauge `.vfont` families (`DG2_LCD`, `Moire` /
`DG3_Moire-Bold`, `DG4_PF_Ronda_Seven`, and `DG5_QuartzMS`), using the exact
disassembled `.vfont` DXBC shader pair and derived WPF layout/animation bounds.

### Loop-Blinn `.vfont` shader and 640 × 360 capture verification

Disassembling the `.vfont` DXBC shaders in `ForzaHorizon4.exe` (`0x5b0fbc0` VS;
`0x56c9970` and `0x576a950` PS) establishes the exact quadratic curve evaluation:

- VS (`0x5b0fbc0`): transforms `(abs(x), y)` shifted by `(-0.5, 0)` (`0x5c8f520`),
  emitting `(u, v, sign(x))` where `sign(x) = +1` for `x > 0` and `-1` for `x < 0`.
- PS (`0x56c9970` / `0x576a950`): computes `d = (v - u * u) * sign`, screen
  gradient `grad(d) = (grad(v) - 2 * u * grad(u)) * sign`, and
  `alpha = saturate(d / |grad(d)| / AAtweak.x + AAtweak.y)^AAtweak.z * AAtweak.w`
  with `AAtweak = (1, 0.5, 1, 1)` (`0x5c8f530`), i.e.
  `saturate(0.5 + d / |grad(d)|)`. On linear-positive fonts (`DG2_LCD`,
  `DG4_PF_Ronda_Seven`, `DG5_QuartzMS`, where `u = 0, sign = +1`), this
  collapses identically to the affine `DG2` formula above; on `Moire`
  (`DG3_Moire-Bold.vfont`), which contains curved quadratic Bézier triangles
  (`u != 0, sign = -1`), it renders curved edges analytically.

Testing `_vfont_coverage` at `dy = 0.00` (zero vertical offset) against shipped
`640 × 360` DX11 `digitalGaugeCapture.swatchbin` red planes across all four
fonts confirms exact placement and edge alpha:

| Font (`Fonts.zip`) | Verification car (640 × 360 capture) | Pixels within 1 byte | Max abs error | Notes |
| --- | --- | ---: | ---: | --- |
| `DG2_LCD` (`DG2_LCD-BOLD.vfont`) | `FER_575_02`, `FER_355Berlinetta_94`, `FER_F430Scuderia_07`, `MAS_MC12_04`, `TOY_GT86_13` (`0`) | 100% (all 6) | 0–1 | Linear positive; `Center` and `Right` |
| `DG4_PF_Ronda_Seven` (`DG4_PF_Ronda_Seven.vfont`) | `AST_VantageGT12_16` (316/316), `AUD_R8Plus_13` (22/22), `AST_V12Vantages_14` (316/316), `CAD_Escalade_12` (96/96) | 100% | 0–1 | Linear positive |
| `DG5_QuartzMS` (`DG5_QuartzMS.vfont`) | `POR_911GT3RS_18` (208/208 at capture studio endpoints `16..37`) | 100% | 1 | Linear positive |
| `Moire` (`DG3_Moire-Bold.vfont`) | `MCL_650SSpider_14` (241/241 at capture studio endpoints `16..234`) | 100% | 1 | Curved Loop-Blinn (`u != 0, sign = -1`) |

Shipped `1280 × 720` captures (`AST_DBS_09`, `POR_911GT3RS_16`, `FER_488Pista_19`)
show pixel-snapped WPF/DirectWrite authoring renders rather than runtime DX11
`.vfont` output, whereas `640 × 360` captures match the DX11 shader directly.
`DG1_Arial` (`DG1_ArialBold.vfont`) remains excluded on-crop because of its
unsolved +4..6 px vertical offset and is loaded only for exact off-crop literal
advance bounds.

### Derived XAML layout and animation rules (zero fitting)

Expanding beyond `DG2_LCD` uncovered five literal WPF XAML constructs present on
production FH4 gear pages, all handled directly from WPF/Forza definitions:

1. **Stable `Panel.ZIndex` ordering** (`_sort_children_zindex`): sorts direct
   `Canvas` children by integer `Panel.ZIndex` (default `0`, rejecting
   non-integers).
2. **Storyboard keyframe geometry hull** (`_record_geom_anim`, `_animated_outside`):
   for off-crop `Rectangle`/`Image` elements targeted by `Storyboard`
   `ScaleTransform`/`RotateTransform`/`TranslateTransform`/`Width`/`Height`
   animations (e.g. fuel/tach bars and needles on Porsche and Nissan clusters),
   computes the exact convex hull over the base transform and every storyboard
   keyframe and skips the element only when the entire hull stays strictly
   outside the island crop; unknown animated properties or in-crop keyframes
   are rejected.
3. **Axis-aligned scaled solid `Rectangle` backing** (`_rect_transformed_bounds`):
   evaluates exact bounds for `ScaleTransform`/`TranslateTransform` on solid
   backing rectangles with `RenderTransformOrigin` (e.g. `Background_Gear` on
   `NIS_GTR_17` and `POR_911GT3RS_16`), and skips identical-colour rectangles
   over an already-uniform buffer as an exact no-op.
4. **Zero-size unstroked Blend `Path`** (`_is_empty_path`): skips `Width="0"
   Height="0"` unstroked untargeted Blend placeholder paths (`Data="M-32,608"`).
5. **Exact off-crop literal text advance and `ScaleY` envelope**: checks
   non-binding DG literal `FastTextBlock` strings against their actual `.vfont`
   sum-of-advances span (`_literal_text_outside_crop`), and bounds `ScaleY != 1`
   off-crop text with its exact affine `Height`/`RenderTransformOrigin` vertical
   envelope.

Hardening also applied: unsized `<Image>` (`Width <= 0` or `Height <= 0`) is
rejected; `Opacity="0"` mask steady-state checks cover unparenthesized
`"Opacity"`, `AutoReverse`, and `RepeatBehavior`; off-crop text requires a
verified DG `FontFamily` and `ScaleTransform` before `SkewTransform`.

### 759-car roster survey (Part 2)

Across all 759 FH4 player archives, all 3 existing static-markings cars remain
unchanged (`MAZ_MX5_16`, `MAZ_RX7_97`, `REN_Clio197_07`) and live gear coverage
grows from **8** to **20** cars (**+12 new cars**, **22** total FH4 digital-panel
cars), with all 20 verified `7/7 distinct` gear states and `0` cross-cell BC3
bleed after DXT5 encode/decode:

| Font | Count | Cars (`scale`, atlas column, island tris) |
| --- | ---: | --- |
| `DG2_LCD` (existing) | 8 | `MAZ_MX5_16` (`0.5`, 64w@448, 20t + 29t static), `FIA_124Spider_17` (`0.5`, 56w@456, 10t), `FER_575_02` (`1.0`, 52w@460, 10t), `FER_F430Scuderia_07` (`1.0`, 60w@452, 11t), `FER_355Berlinetta_94` (`0.5`, 48w@464, 8t), `FER_360Challenge_03` (`0.5`, 36w@476, 2t), `MAS_MC12_04` (`0.5`, 32w@480, 14t), `MAS_MC12_HE_04` (`0.5`, 32w@480, 14t) |
| `DG5_QuartzMS` (new) | 9 | `FOR_FiestaSTRX43_15` (`0.5`, 36w@476, 16t), `NIS_GTR_17` (`0.5`, 60w@452, 28t), `NIS_GTR_RETAIL_17` (`0.5`, 60w@452, 28t), `POR_718CaymanGTS_18` (`0.5`, 44w@468, 16t), `POR_911GT3RS_16` (`0.5`, 40w@472, 10t), `POR_911GT3RS_RETAIL_16` (`0.5`, 40w@472, 10t), `POR_CaymanGTS_15` (`0.5`, 44w@468, 10t), `por_caymangt4_16` (`0.5`, 40w@472, 14t), `POR_MecanTurbo_15` (`0.5`, 36w@476, 14t) |
| `Moire` (new) | 2 | `MCL_650SSpider_14` (`0.5`, 52w@460, 4t), `NIS_370Z_10` (`1.0`, 60w@452, 13t) |
| `DG4_PF_Ronda_Seven` (new) | 1 | `AST_DBS_09` (`0.5`, 56w@456, 18t) |

Note on DSF 6-gear cap: `Driver.exe FUN_008C2420` and `build/handling.py`
(`MAX_GEARS = 6`) cap DSF vehicles to `<= 6` forward gears, so DSF's 7-state
`GEAR` channel `(R, 1..6)` drives 7-speed Forza cars (`POR_911GT3RS_16`,
`MCL_650SSpider_14`, `POR_MecanTurbo_15`) without wrapping.

### Paired build and headless VM verification (Part 2)

Matched 6-car paired builds (`out/digital-935-p2/before` at `ab2db062` vs
`out/digital-935-p2/after` from the pre-rebase Part 2 tree; all 20 unlocked
cars remain byte-identical after rebase and hardening) covering 4 newly
unlocked cars across all 3 new fonts (`POR_911GT3RS_16`, `NIS_GTR_17`,
`MCL_650SSpider_14`, `AST_DBS_09`) plus 2 controls (`MAZ_MX5_16` `DG2_LCD` +
static, `MAZ_RX7_97` static-only):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- `render_compare diff` (`out/rc/fh4-digital-dash-part2-935`): `4 changed,
  2 unchanged` (`MAZ_MX5_16` and `MAZ_RX7_97` byte-identical across all VEHC
  kinds `0/1/2` and `0` changed offline pixels).
- Offline archive & DriverEye pixel diff: only VEHC kind 1 changed on the 4 new
  cars (`+262,144` to `+266,240` bytes each), all 7 DSF `GEAR (6,0)` shift
  states `(R, 1..6)` are distinct (`7/7`), and 100% of changed offline interior
  pixels land strictly inside the new digital-display islands (`+108`, `+525`,
  `+281`, `+298` px; `0` outside).
- Paired headless VM `-HoldMph '0,40,80'` series on `VM 1: dsfforza-test`
  (`vm1-20261225-191832` before vs `vm1-20261225-192612` after,
  `stage=finished`, `crashed=False`): confirmed live in-game gear progression
  `1 -> 3` from rest to 40/80 mph on all 4 cars (`POR_911GT3RS_16`
  `DG5_QuartzMS` over ghost `"8"`, `NIS_GTR_17` `DG5_QuartzMS` on blue backing,
  `MCL_650SSpider_14` `Moire` Loop-Blinn amber, and `AST_DBS_09`
  `DG4_PF_Ronda_Seven`).

## Live right-aligned digital speedometers (Part 3, confirmed-runtime)

`convert.fh4_gauges` extends the island finder to drive planar right-aligned
`{Binding Speed}` digital speedometers live on DSF's native `SPEED_DIGITS`
(`id = 2, comp = 0..2`, `Driver.exe FUN_00891670`) or `KMH_DIGITS`
(`id = 3, comp = 0..2`, `tools/asi/src/mod_dash.cpp`), while rendering the
complement of the island (backing + unit label such as `MPH`/`mph`) on
`STATIC (5, 0)` on the same 512 × 512 sRGB BC3 Volt digital atlas alongside
any static markings or live gear island.

### Derived rules and capture verification (zero fitting)

Every rule comes directly from FH4's `.vfont`/`.vfont0`, XAML, DXBC shaders,
`Driver.exe`, and `mod_dash.cpp`:

1. **Monospace verification and exact slant derivation from `.vfont` data**
   (`_speed_font_metrics`, `_glyph_contour_xy`, `_convex_hull_2d`):
   rather than hardcoding font names, verifies directly from `.vfont` glyph
   records that digits `'0'..'9'` all share an identical positive advance
   (`DG2_LCD` `0.525 em`, `DG5_QuartzMS` `0.62598 em`, `Moire` `0.70215 em`;
   rejects non-monospace `DG4_PF_Ronda_Seven` where `'1'` is `0.375 em` vs
   `0.75 em`) and have zero digit–digit kerning pairs. Computes the 2D convex
   hull of exact `d >= 0` interior vertices and `d = 0` triangle-edge crossings
   across `'0'..'9'` and solves for the minimum-width parallel strip slope
   `slant_em = argmin_m [max(gx - m*gy) - min(gx - m*gy)]`: `+0.13991` on
   `DG2_LCD` (eliminating `-0.0373 em` axis-aligned slot overlap with symmetric
   inter-digit clearance) and `0.0` on `DG5_QuartzMS` and `Moire`.
2. **Units from FH4 XAML (`_page_use_mph`)**: reads `<local:DigitalGaugeConfig
   UseMPH="True|False"/>` case-insensitively (5 Porsche pages spell `"TRue"`),
   routing `UseMPH="True"` to `SPEED_DIGITS (2, 0..2)` and `UseMPH="False"` to
   `KMH_DIGITS (3, 0..2)`, and rejecting missing, duplicate, or invalid values.
   Only `TextAlignment="Right"` maps without horizontal drift onto DSF's fixed
   `comp 0, 1, 2` digit slots (`Center` shifts X with digit count).
3. **Multi-digit `Right` pen placement and fractional native RGBA8 `Image`
   filtering (confirmed-static on 640 × 360 captures)**:
   - Right-aligned multi-digit pen: `pen_0 = round(W - N * size * advance)`,
     `pen_i = pen_0 + i * size * advance` matches `MAZ_RX8R3_11` (`"50"`,
     `DG2_LCD`, `ScaleX="0.8"`) **675/675 within 1 byte** (648 exact, max err 1;
     negative controls: fractional `542/675` max 107, per-slot round `598/675`
     max 28) and `TOY_GT86_13` (`"0"`, `DG2_LCD`) **1,924/1,924 within 1 byte**.
     Fixed 3-slot pens `pen_k = round(W - step) - k * step` (`k = 0, 1, 2`)
     match 1-digit `0` identically and maintain exact `size * advance` spacing.
   - Fractional-placed native premultiplied RGBA8 `Image` (`_composite_frac_image`):
     D3D11 bilinear clamp at pixel centre `(x + 0.5)/scale - rx`,
     `(y + 0.5)/scale - ry` weighted by exact pixel-box edge coverage matches
     `MAZ_RX8R3_11` (`txt_mph_baked` at `(661.0, 406.03)`) **209/209 within
     1 byte** (206 exact, max err 1) and `MCL_650S_15` (`mph` at `(777.5, 464.5)`)
     **203/209 within 1 byte** (max err 4 vs 63 without edge coverage), while
     leaving the integer-placed path byte-identical.
4. **Planar UV→3D zero-T-junction slicing (`_is_planar_3d`, `_slice_speed_island`)**:
   requires strict 3D planarity of the island mesh (max plane deviation
   `<= 0.1 mm`), consistent UV winding, and complete coverage of all 3 digit
   parallelograms by the island's UV0 triangle union. Clips every original 3D
   triangle in 5D `(x, y, px, py, pz)` across the full 3 × 5 grid
   (`y_top`, `y_bot` and Canvas-space `y`-down slanted lines
   `x + s_slope * y = s_edge`, corresponding to glyph-space `y`-up
   `gx - m_em * gy`) so adjacent
   `STATIC (5, 0)` and `SPEED_DIGITS`/`KMH_DIGITS` cells share exact boundary
   edges with zero T-junctions, exact area conservation, and coplanar `lift = 0`.
5. **11-state BC3 isolation and units cell 0 (`_speed_cells_layout`,
   `_render_speed_slot_column`)**:
   at `DIGIT_PITCH = float32(23/256)` (`46` texels/cell on 512 × 512,
   `11 × 46 = 506 <= 512`), selects `shift_v in (2, 1, 0)` yielding 11 strictly
   pairwise-disjoint 4-row BC3 block ranges `[b0_i, b1_i)`. Tries `digit_scale`
   `1.0`, `0.5`, and exact analytical vector scale `39.0 / h_ink_nat` (when
   `h_ink_nat * 0.5 > 39.0` and no raster `Image` overlaps the digit crop;
   `42 - 1 phase - 2 padding = 39` texels guarantees BC3 disjointness for every
   fractional phase). Because `Driver.exe FUN_00891670`
   (`0x008917A1..0x008918E0`) sets `offset_add = 23/256` only after the first
   nonzero digit, it writes `0.0f` for all places including units (`comp = 0`)
   at `0 mph`, while `10, 20, ... mph` and `mod_dash.cpp` `0 km/h` write
   `1 * 23/256` (cell 1). Putting `'0'` in both cell 0 and cell 1 of the units
   column (`slot_idx == 0`, matching vanilla McLaren MP4-12C `sid=225`'s
   `0, 0, 1..9` strip) shows `"  0"` at rest while keeping cell 0 blank on tens
   and hundreds (`slot_idx in (1, 2)`).
6. **Digital-only `VO3D p605` plumbing (`cockpit/fit.py`,
   `forza2dsf/conversion.py`)**:
   `Panel.provides(static_sections)` verifies 3D planarity and containment before
   `patch_vo3d` (`conversion.py`), passing `provides` into
   `cockpit.gauge_params(cf, provides=...)` so digital-only speedo cars receive
   `VO3D p605 = 255.0, p606 = 0.0` while analog+digital cars keep their
   calibrated `dial_max` and FM4/FH1 cars are unchanged.

### 759-car roster survey (Part 3)

Across all 759 FH4 stock cars (783 player archives, `0` errors), all 3 static
markings cars and all 20 Part 2 live gear cars remain intact, and **5** cars
gain live right-aligned digital speedometers (**22 -> 26** total FH4
digital-panel cars; `MCL_650SSpider_14` combines live `Moire` gear + live
`Moire` speed on the same 512 × 512 atlas), all 5 verified planar with `0`
cross-cell BC3 bleed:

| Car | Font | Units | `comp_scale` | `digit_scale` | `slant_em` | Tris | Atlas comp / digit columns | Coexists with |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| `TOY_GT86_13` | `DG2_LCD` | mph | 1.0 | 0.4570 | +0.1399 | 42 | `(0,0) 288×192` / `3×36w @ 476,440,404` | — |
| `MAZ_RX8R3_11` | `DG2_LCD` | mph | 1.0 | 1.0000 | +0.1399 | 85 | `(0,0) 100×80` / `3×28w @ 484,456,428` | — |
| `POR_911GT2_12` | `DG5_QuartzMS` | mph | 0.5 | 0.5000 | 0.0000 | 152 | `(0,0) 208×112` / `3×36w @ 476,440,404` | — |
| `MCL_650S_15` | `Moire` | mph | 1.0 | 0.5000 | 0.0000 | 42 | `(0,0) 184×100` / `3×28w @ 484,456,428` | — |
| `MCL_650SSpider_14` | `Moire` | mph | 1.0 | 0.5000 | 0.0000 | 42 | `(0,0) 184×100` / `3×28w @ 432,404,376` | `Moire` live gear (`52w @ 460`, 4t) |

### Paired build and headless VM verification (Part 3)

Matched 6-car paired builds (`out/digital-935-p3/before` at `a3df9bc0` vs
`out/digital-935-p3/after`) covering 4 newly unlocked live-speed cars across all
3 verified monospace fonts (`TOY_GT86_13`, `MAZ_RX8R3_11`, `POR_911GT2_12`,
`MCL_650SSpider_14`) plus 2 unchanged controls (`MAZ_MX5_16`,
`POR_911GT3RS_16`):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- `render_compare diff` (`out/rc/fh4-digital-speed-935`): `4 changed (0 drawn
  differently, 2 alike), 2 unchanged` (`MAZ_MX5_16` and `POR_911GT3RS_16`
  byte-identical across all 3 VEHC kinds and `0` changed offline pixels).
- `VO3D p605` & `DashboardInstrument` audit: `TOY_GT86_13` preserves analog
  `p605 = 161.0` (`kind1 +266,240 B`); `MAZ_RX8R3_11`, `POR_911GT2_12`, and
  `MCL_650SSpider_14` set `VO3D p605 = 255.0` (`kind0 +0 B`, `kind1 +266,240 B`
  and `+4,096 B` on `MCL_650SSpider_14` reusing its existing 512 × 512 atlas);
  all 4 emit slots `(2, 0..2)` + `(5, 0)`, with `(6, 0)` preserved on
  `MCL_650SSpider_14`.
- Paired headless VM `-HoldMph '0,40,80'` series on `VM 1: dsfforza-test`
  (`vm1-20261226-010246` before vs `vm1-20261226-012140` after, plus initial
  paired check `vm1-20261226-010538` that caught `FUN_00891670`'s 0-mph blank
  units write; all `stage=finished`, `crashed=False`): confirmed live in-game
  `0 -> 40 -> 82` mph progression on all 4 cars (including simultaneous live
  `Moire` gear `1 -> 3` + speed `0 -> 40 -> 82` on `MCL_650SSpider_14`) with
  zero clipping, zero BC3 bleed, and zero z-fighting.

Remaining open in #935 (as of Part 3): `DG1_Arial` vertical offset, centered /
non-monospace `{Binding Speed}` (`Center` alignment, `DG4_PF_Ronda_Seven`,
`ScaleY != 1` / `SkewTransform`), `AnalogGear`/`AnalogSpeed` image-backed
gauges (`JAG_IPACE_18`), non-`Gauges` pod attachments, and
temperature/odometer/trip/fuel readouts without DSF channels.

## DX11 fractional/scaled `<Image>` compositing and live `AnalogGear` storyboards (Part 4, confirmed-runtime)

`convert.fh4_gauges` replaces the integer-only `<Image>` compositor with the
disassembled DX11 UI shader pair from `ForzaHorizon4.exe` and adds live
`AnalogGear` storyboard evaluation onto DSF's native `GEAR` channel
(`slot (6, 0)`, `v_offset = float32(gear) * float32(1 / 7)` for `R, 1..6`).

### Derived rules and capture verification (zero fitting)

1. **DX11 fractional/scaled `<Image>` and `<Rectangle>` compositing
   (`_vs_aa_cov`, `_composite_dx11_image`, `_composite_dx11_rect`)**:
   - `ForzaHorizon4.exe` VS `0x5a688c0` expands UI quad edges by `0.5` screen
     pixels with a 1-pixel linear screen-space AA ramp (`cov_x * cov_y`), and
     PS `0x56f9cf0` samples premultiplied RGBA8 textures bilinearly at texel
     centres `((x + 0.5) / scale - rx) / rw * sw - 0.5` with
     `D3D11_TEXTURE_ADDRESS_BORDER = (0, 0, 0, 0)`, composited premultiplied
     source-over.
   - Supports fractional placement, non-native `Width`/`Height` with
     `Stretch="Fill"` or aspect-matched `Stretch="Uniform"`, and axis-aligned
     `ScaleTransform`/`TranslateTransform` bounds (`_elem_transformed_bounds`),
     while keeping exact screen-aligned native-size images (`scale=1.0` integer
     or `scale=0.5` even-aligned) byte-identical to Parts 1–3.
2. **Live `AnalogGear` storyboards (`_parse_analog_gear`, `_AnalogGearPlan`,
   `_analog_gear_island`)**:
   - Parses `<StoryboardController SeekPct="{Binding AnalogGear}"/>` targeting
     a single-play `<Storyboard>` and reads integer `MinGear`/`MaxGear`
     (`MaxGear > MinGear`) from `<local:DigitalGaugeConfig/>`.
   - Evaluates Forza's linear seek percentage
     `SeekPct(g) = clamp((g - MinGear) / (MaxGear - MinGear), 0, 1)` across
     DSF's 7 integer gear slots `g in (-1, 1, 2, 3, 4, 5, 6)` for
     `ObjectAnimationUsingKeyFrames` (`Visibility`), and
     `DoubleAnimationUsingKeyFrames` (`Opacity`, `TranslateTransform.X`,
     `TranslateTransform.Y`), rejecting conflicting secondary storyboards,
     non-unit `KeyTime`, easing/splines, or overlapping `{Binding Gear}` /
     `{Binding Speed}` blocks.
   - Packs multiple disjoint `AnalogGear` islands per car (e.g. `ARM_GurkhaFF_14`
     and `CAD_Escalade_12`) into disjoint BC3 columns on the same 512 × 512
     atlas, downscaling to `0.5` when combined `1.0` column widths exceed the
     remaining atlas width.
3. **Analytical tall-island gear scale (`_gear_candidate_scales`)**:
   - When a gear island's height at `0.5x` exceeds `_GEAR_MAX_CELL_PX = 64.0`
     (7 cells on 512 px = 18 BC3 blocks = 72 px, minus 1 block for phase and
     1 block for `±1` bilinear padding and integer rounding = 16 BC3 blocks =
     64 px), evaluates exact `64.0 / h_nat` (governed directly by BC3 layout,
     containment, and distinct-state checks), unlocking tall `{Binding Gear}`
     islands (`FER_F12tdf_15`, `FOR_HooniganEscortCosworth_91`) with strictly
     disjoint 4-row BC3 blocks.

Comparing the rendered predictions at capture resolution against FH4's shipped
`digitalGaugeCapture.swatchbin` red plane confirms both rules to 1 byte:

| Car | Mode / unlock | Capture | Matching gear | Within 1 byte | Exact | Max abs err |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `LAM_LP6704SV_10` | `AnalogGear` (`-1..6`, vis) | 640 × 360 | `1` | 884 / 884 | 880 / 884 | 1 |
| `ARM_GurkhaFF_14` (island 0) | `AnalogGear` (`-1..6`, vis + frac img) | 640 × 360 | `1` | 4,290 / 4,290 | 4,229 / 4,290 | 1 |
| `ARM_GurkhaFF_14` (island 1) | `AnalogGear` (`-1..6`, vis + frac img) | 640 × 360 | `1` | 4,312 / 4,312 | 4,216 / 4,312 | 1 |
| `MER_A45AMG_13` | `AnalogGear` (`-1..1`, `TranslateTransform.X` + frac img) | 640 × 360 | `1` | 5,152 / 5,152 | 5,074 / 5,152 | 1 |
| `FOR_RangerRaptor_19` | `AnalogGear` (`-1..1`, vis + scaled img) | 1280 × 720 | `1` | 38,304 / 38,304 | 38,281 / 38,304 | 1 |
| `CAD_Escalade_12` (island 0 / 1) | `AnalogGear` (`-1..1`, `TranslateTransform.X` + fractional rect: `Reticle` X `0 -> 79 -> 159` at `Canvas.Left="118.917" Canvas.Top="-414.917"`) | 640 × 360 | `1` | 77/78, 72/72 | 60/78, 72/72 | 11 (crop rim), 0 |

### 783-car roster survey (Part 4)

Across all 783 FH4 player archives (`367` with stock `Gauges` digital mesh +
XAML, `0` errors), all 26 existing digital-panel cars are preserved (3 static,
20 `{Binding Gear}`, 5 planar `{Binding Speed}`, 1 combined gear+speed) and
**9** new cars are unlocked (**26 -> 35** total FH4 digital-panel cars, all 9
verified `0` cross-cell BC3 bleed after DXT5 encode/decode):

- **Newly unlocked `{Binding Gear}` (+4 cars: `20 -> 24`)**:
  - `FER_812Superfast_18` (`Moire`, `0.5`, 72w@440, 14t, `7/7` distinct)
  - `FER_F12tdf_15` (`Moire`, `0.46022`, 80w@432, 21t, `7/7` distinct)
  - `FOR_HooniganEscortCosworth_91` (`DG5_QuartzMS`, `0.42763`, 48w@464, 6t, `7/7` distinct)
  - `NIS_GTR_12` (`DG5_QuartzMS`, `0.5`, 60w@452, 28t, `7/7` distinct)
- **Newly unlocked `AnalogGear` (+5 cars: `0 -> 5`)**:
  - `LAM_LP6704SV_10` (`1.0`, 56w@456, 2t, `7/7` distinct `R, 1..6`)
  - `ARM_GurkhaFF_14` (2 islands at `0.5`: 200w@312 `7/7` distinct `6..1`, 200w@112 `2/7` distinct `R/M`, 4t)
  - `CAD_Escalade_12` (2 islands at `1.0`: 28w@484 + 28w@456, `2/7` distinct `D/R` LEDs, 4t)
  - `FOR_RangerRaptor_19` (`0.5`, 308w@204, 2t, `2/7` distinct `R/D`)
  - `MER_A45AMG_13` (`1.0`, 324w@188, 24t, `2/7` distinct `R/D`; note: in full
    cockpit builds on host 136 its lower `P R N D C` bar is culled by driver-eye
    visibility)

### Paired build and headless VM verification (Part 4)

Matched 6-car paired builds (`out/part4-935/before-merged` from `50e0dc88` vs
`out/part4-935/after-merged` from `e44f2057`) covering `LAM_LP6704SV_10`
(sid 304), `MER_A45AMG_13` (sid 305), `ARM_GurkhaFF_14` (sid 306),
`FER_812Superfast_18` (sid 307), plus controls `MCL_650SSpider_14` (sid 308)
and `MAZ_MX5_16` (sid 309):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- `render_compare diff` (`out/rc/part4-935`): `4 changed (0 drawn differently,
  1 alike), 2 unchanged` (`MAZ_MX5_16` and `MER_A45AMG_13` byte-identical across
  all 3 VEHC kinds; `LAM_LP6704SV_10`, `ARM_GurkhaFF_14`, and
  `FER_812Superfast_18` change only VEHC kind 1 by `+266,240 B`;
  `MCL_650SSpider_14` changes only VEHC kind 1 by `+0 B` on its fractional `mph`
  texels).
- Offline 1280 × 720 DriverEye cockpit render diff: `LAM_LP6704SV_10` 285 px,
  `ARM_GurkhaFF_14` 204 px, `FER_812Superfast_18` 992 px, and `0 px` on
  `MER_A45AMG_13`, `MCL_650SSpider_14`, and `MAZ_MX5_16`.
- Paired headless VM `-HoldMph '-15,0,40,80'` series on `VM 1: dsfforza-test`
  (`vm1-20261226-041626` before vs `vm1-20261226-042109` after,
  `stage=finished`, `crashed=False`): confirmed live in-game gear shifts on
  `LAM_LP6704SV_10` (`AnalogGear` green dot-matrix LED `1 -> 3`),
  `ARM_GurkhaFF_14` (`AnalogGear` dual-island `6 5 4 3 2 1` highlighting
  `1 -> 2 -> 4`), and `FER_812Superfast_18` (`Moire` orange gear `2 -> 3`;
  note: Forza's opaque tachometer backing sits 0.275 mm behind the digital
  display polygon, causing intermittent Z-fighting on `FER_812Superfast_18`
  from DSF's world-space float32 depth jitter — filed as #1140).

## Bounded off-crop text culling, fractional `<Rectangle>` compositing, and 2×2 coarse Loop-Blinn derivatives (Part 5A, confirmed-static)

`convert.fh4_gauges` applies three derived improvements from `.vfont` glyph
advances and `ForzaHorizon4.exe` DXBC shaders (`VS 0x5a688c0`, `PS 0x56f9cf0`,
`PS 0x56c9970` / `0x5769a00` / `0x576a950`), plus multi-island `{Binding Gear}`
column packing matching `AnalogGear`, unlocking **+9** FH4 cars (**+11** live
displays: `+3` live km/h Speed, `+8` live Gear displays; **35 -> 44** FH4
digital-panel cars) with zero regressions and zero cross-cell BC3 bleed.

### Derived rules and capture verification (zero fitting)

1. **Bounded off-crop `Right` / `Center` / `Left` text culling
   (`_BINDING_MAX_CHARS`, `_bounded_text_outside_crop`)**:
   - All five FH4 DG `.vfont` files (`DG1_ArialBold`, `DG2_LCD-BOLD`,
     `DG3_Moire-Bold`, `DG4_PF_Ronda_Seven`, `DG5_QuartzMS`) share the exact
     23-glyph charset (`\x1f ",-./0123456789:DNPR°`), have strictly
     non-positive kerning (`max_pos_kern == 0.0`, though `read_vfont` also
     tracks `max_pos_kern` for generality), and have horizontal overhangs
     `<= 0.0596 em` (bounded by `_DG_MAX_OVERHANG_EM = 0.5`).
   - Provable worst-case character counts for bounded `DigitalGaugeViewModel`
     bindings follow directly from `ForzaHorizon4.exe` and `DigitalGaugeConfig`
     across all 485 FH4 XAMLs:
     - `{Binding Gear}`: `2` chars (`MaxGear` across all 485 XAMLs reaches `10`:
       `R/N/P/D/1..10`)
     - `{Binding Speed}`: `4` chars (integer mph or km/h `<= 9999`)
     - `{Binding Time}`: `5` chars (`ForzaHorizon4.exe` `0x505fc28` UTF-16LE
       `"{0}:{1}"` + 23-glyph charset without `A`/`M` -> `HH:MM`)
     - `{Binding BoostText}`: `6` chars (`MinBoost`/`MaxBoost` in `[-11, 60]`
       -> `-NN.NN`)
     - `{Binding ExternalTemp}`: `6` chars (`-99.9°`)
     - `{Binding TripMeter}`: `9` chars (`000.0` on `MAZ_RX7_97` -> `<= 999,999.9`)
     - `{Binding Odometer}`: `11` chars (`000,663.7` on `MAZ_RX7_97` ->
       `<= 9,999,999.9`)
   - Computes worst-case horizontal span from the loaded `.vfont`'s actual
     maximum glyph advance (`span = (n * max_adv + (n - 1) * max_pos_kern) * sz`),
     accounting for alignment (`Right` can overflow left past `Canvas.Left`,
     `Center` extends symmetrically, `Left` can overflow right past `bx1`),
     `ScaleX`, `SkewTransform`, local `round()` pen shift (`<= 0.5 * sx`),
     overhang, and 1-px AA margin. Never culls if the font is unloaded,
     `Width` is omitted (`0`), or the binding is unknown/unbounded.
2. **Fractional `<Rectangle>` compositing on all islands (`_fill_rect_pixels`,
   `_composite_dx11_rect`)**:
   - Removes the `AnalogGear`-only gate on `_composite_dx11_rect` (`VS 0x5a688c0`
     1-px AA ramp + `PS 0x56f9cf0` premultiplied blend) so `{Binding Gear}` and
     `{Binding Speed}` islands also composite fractional `<Rectangle>` edges
     (e.g. `MCL_650S_15`'s `Gear_Background2` at `y = 236.667`, `POR_CarreraGT_03`
     and `POR_996GT3_04`'s `Background_Speed`).
   - Verified against `MCL_650S_15`'s `640 × 360` `digitalGaugeCapture.swatchbin`
     over `[367, 117)..[413, 125)`: **368 / 368 exact (`max_err = 0`)**, matching
     the fractional AA row `47 -> 16 -> 0` byte-for-byte.
3. **DX11 2×2 pixel-quad coarse hardware derivatives in `_vfont_coverage`
   (`PS 0x56c9970`, `PS 0x5769a00`, `PS 0x576a950`)**:
   - Disassembling all three `.vfont` pixel shaders in `ForzaHorizon4.exe`
     (`0x56c9970`, `0x5769a00`, `0x576a950`) confirms each evaluates
     `d = (v - u*u) * sign(x)` followed by `deriv_rtx_coarse r1.x, r0.x` and
     `deriv_rty_coarse r1.y, r0.x` (2×2 render-target pixel-quad finite
     differences anchored at `(x_rt & ~1, y_rt & ~1)`), NOT analytic point
     derivatives.
   - Linear triangles (`u = 0`, constant `sign`, i.e. `DG2_LCD`, `DG4`, `DG5`)
     are mathematically identical to analytic gradients; curved Loop-Blinn
     triangles (`Moire` `u != 0`) match DX11 hardware output directly.
   - Capture check on `MCL_650SSpider_14` (`640 × 360` capture, `Moire` `'0'`,
     rows `205..232` excluding `mph` label, studio endpoints `16..234`):
     **700 / 700 within 1 byte (681 exact)** vs `642 / 700` with analytic
     derivatives (`+58` curved-corner pixels fixed) and `674 / 700` with fine
     derivatives.
4. **Multi-island `{Binding Gear}` column packing (`_pack_gear_islands`)**:
   - Shares the right-to-left BC3 column packer already used by `AnalogGear`
     across `{Binding Gear}` islands so cars with two disjoint live gear
     displays (`FOR_FiestaSTRX43_15`: `Text_Gear` + `Text_Gear_2`) drive both
     displays instead of dropping as ambiguous when the second island unlocks.
5. **`DG1_Arial` deferral note**:
   - `DG1_Arial` (`DG1_ArialBold.vfont`) remains loaded only for off-crop
     horizontal advance bounds and is still excluded on-crop pending runtime RE
     of its `+4..6 px` vertical offset.

Capture spot-checks on newly unlocked cars:

| Car | Mode | Capture | Check region | Within 1 byte | Notes |
| --- | --- | --- | --- | ---: | --- |
| `MCL_650S_15` | `Moire` Gear + Speed | `640 × 360` | `Gear_Background2` top edge (`y = 236.667`) | 368 / 368 (368 exact, max 0) | Blank gear capture (`0`), Speed complement 2,530 / 2,530 (max 1) |
| `MCL_650SSpider_14` | `Moire` Speed `'0'` | `640 × 360` | Curved `'0'` rows `205..232` (endpoints `16..234`) | 700 / 700 (681 exact, max 1) | Up from 642 / 700 analytic (`+58` px from `deriv_rtx/y_coarse`) |
| `NIS_FairladyZ_03` | `DG5_QuartzMS` km/h Speed | `640 × 360` | Complement (~digit) / full `'0'` | 8,890 / 8,890 (max 1) / 10,812 / 10,920 | Minor `< 0.2` capture-px vertical edge delta on `'0'` top row |
| `fer_488gtb_16`, `FER_F151_11` | `Moire` Gear | `640 × 360` | Gear `'1'` full island | 2,244 / 2,295, 1,785 / 1,836 | Identical `-0.23` capture-px vertical edge delta; `FER_F142_10` capture blank (`0`) |
| `POR_CarreraGT_03`, `POR_996GT3_04`, `POR_911TurboS_14`, `POR_Raymond_17` | `DG5_QuartzMS` Speed / Gear | `1280 × 720` | Authoring captures | — | Known `1280 × 720` WPF/DirectWrite authoring-capture edge snapping |

### 759-car roster survey (Part 5A)

Across all 759 FH4 player cars (`367` with stock `Gauges` digital mesh + XAML),
all 35 existing digital-panel cars remain intact (`0` regressions), **9** new
cars unlock, and **2** existing cars gain a second live display (**35 -> 44**
total FH4 digital-panel cars: `3` static, `36` gear, `8` planar speed), all 44
verified `0` cross-cell BC3 bleed after DXT5 encode/decode:

- **Newly unlocked live km/h `{Binding Speed}` (+3 cars: `5 -> 8`)**:
  - `NIS_FairladyZ_03` (`DG5_QuartzMS`, `kmh`, `comp=1.0`, `digit=0.5`, planar, `3×28w @ 484,456,428`, 98t)
  - `POR_CarreraGT_03` (`DG5_QuartzMS`, `kmh`, `comp=1.0`, `digit=0.5`, planar, `3×28w @ 484,456,428`, 90t)
  - `POR_996GT3_04` (`DG5_QuartzMS`, `kmh`, `comp=1.0`, `digit=0.5`, planar, `3×28w @ 484,456,428`)
- **Newly unlocked live `{Binding Gear}` (+6 new cars + 2 upgraded existing cars: `29 -> 36` gear cars)**:
  - `fer_488gtb_16` (`Moire`, `0.5`, `56w@456`, 18t, `7/7` distinct)
  - `FER_F142_10` (`Moire`, `0.5`, `52w@460`, 18t, `7/7` distinct)
  - `FER_F151_11` (`Moire`, `0.5`, `56w@456`, 27t, `7/7` distinct)
  - `POR_911TurboS_14` (`DG5_QuartzMS`, `0.5`, `36w@476`, 10t, `7/7` distinct)
  - `POR_Cayenne_12` (`DG5_QuartzMS`, `0.5`, `44w@468`, 14t, `7/7` distinct)
  - `POR_Raymond_17` (`DG5_QuartzMS`, `0.5`, `40w@472`, 10t, `7/7` distinct)
  - `MCL_650S_15` (existing live `Moire` mph speed now combined with live `Moire` gear `52w@460`, 4t, `7/7` distinct, speed cols shifted to `432,404,376` on the same 512 × 512 atlas, `+0 B`)
  - `FOR_FiestaSTRX43_15` (existing live `DG5_QuartzMS` gear `36w@476`, 16t now combined with its second live `DG5_QuartzMS` gear display `44w@432`, 6t, `7/7` distinct)

### Paired build and `render_compare` verification (Part 5A)

Matched 6-car paired builds (`out/part5a-935/before-merged` at `68c995ca` vs
`out/part5a-935/after-merged` at `4230b2b0`) covering `POR_CarreraGT_03` (sid
304), `NIS_FairladyZ_03` (sid 305), `MCL_650S_15` (sid 306), `fer_488gtb_16`
(sid 307), `POR_911TurboS_14` (sid 308), and untouched control `MAZ_MX5_16`
(sid 309):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- VEHC kind 0/1/2 diff: `MAZ_MX5_16` byte-identical across all 3 kinds;
  `POR_CarreraGT_03` (`k1 +270,336 B`), `NIS_FairladyZ_03` (`k0 +0 B` VO3D
  `p605`, `k1 +266,240 B`), `MCL_650S_15` (`k1 +0 B`, reuses existing atlas),
  `fer_488gtb_16` (`k1 +262,144 B`), `POR_911TurboS_14` (`k1 +262,144 B`).
- `render_compare diff` (`out/rc/part5a-935`): `5 changed (0 drawn differently,
  2 alike), 1 unchanged` (`MAZ_MX5_16` unchanged; `POR_CarreraGT_03`
  `24.642 -> 24.642`, `NIS_FairladyZ_03` `13.323 -> 13.321`; the other three
  FH4-only cars have no FM4/FH1 reference cache).
- Offline 1280 × 720 DriverEye cockpit render diff (`out/part5a-935/before-after.jpg`):
  `POR_CarreraGT_03` 310 px (0 outside digital), `NIS_FairladyZ_03` 370 px (0
  outside), `MCL_650S_15` 298 px (0 outside), `fer_488gtb_16` 896 px (0
  outside), `POR_911TurboS_14` 84 px (48 digital + 36 needle AA edge in front
  of gear window), `MAZ_MX5_16` 0 px.

Remaining open in #935 (as of Part 5A): Part 5B `{Binding Tach}` LED bars /
shift lights, Part 5C `AnalogSpeed` 2D rotating needles, `Dash`-kind
`fh4.py:2084` broadening, `DG1_Arial` runtime RE, `#1140` (`FER_812Superfast_18`
depth jitter), centered / non-monospace `{Binding Speed}`, and non-channel
readouts (odometer/trip/fuel/temp).

## Live `{Binding Tach}` opacity/visibility LED bars and shift lights (Part 5B, confirmed-runtime)

`convert.fh4_gauges` extends the island finder to drive FH4 `{Binding Tach}`
`Opacity` and `Visibility` LED bars and shift-light indicators live through
DSF's existing `FORZA_Dashboard` shader (`dash_shader.UID`,
`archive.dash_shaders_v1`, `g_fDigiData[19]` needle RPM from `mod_dash.cpp`),
sharing the same 512 × 512 sRGB BC3 digital atlas alongside any static markings,
live gear, or live speed displays.

### Derived rules and capture verification (zero fitting)

1. **`{Binding Tach}` SeekPct = `clamp(rpm / MaxRpm, 0, 1)` (confirmed-static)**:
   - Survey across all 784 FH4 player archives finds `271` `{Binding Tach}`
     `StoryboardController`s (`0` `AnalogTach` controllers; `4` `{Binding TachMem}`
     ignored). `ForzaHorizon4.exe` registers `DigitalGaugeConfig.MaxRpm`
     (`rva 0x50607ac`) alongside `Tach` (`rva 0x5060837`). Comparing all 87
     `FLASHING` onset keyframes against FH4 `gamedb` engine redlines confirms
     `KeyTime * MaxRpm == Redline` directly (`FIA_695Abarth_16`: `0.751 * 8000
     = 6008` vs `6000`; `FER_812Superfast_18`: `0.890 * 10000 = 8900` vs `8900`;
     `FER_LaFerrari_13`: `0.900 * 10000 = 9000` vs `9000`; `FER_FXXK_16`:
     `0.930 * 10000 = 9300` vs `9300`).
   - `_page_max_rpm` reads integer `MaxRpm` in `[1, 65535]` from the sole
     `<local:DigitalGaugeConfig/>` and stores it in `FORZA_Dashboard`'s
     `tachMax` word (byte 62 of each layer control block), where `dash_shader.py`
     evaluates `saturate(track.w / max(1, tachMax)) * dur` (`dur = 10000` for
     `0.0001` SeekPct precision, `<= 1` RPM on a 10,000 RPM tach).
2. **Exact ancestor-to-leaf opacity curves, `Loaded` flash gating, and affine
   foreground fold (`_chain_opacity_curve`, `_curve_to_slide`,
   `_merge_identical_live_ops`, `_build_tach_island_layers`)**:
   - Evaluates exact piecewise-linear / step effective opacity `(t, v_left,
     v_right)` along ancestor `Canvas` -> leaf `Rectangle`/`Image` chains for
     `ObjectAnimationUsingKeyFrames` (`Visibility`) and
     `DoubleAnimationUsingKeyFrames` (`Opacity`), rejecting simultaneous
     non-constant linear ramps (quadratic product), non-unit `KeyTime`,
     `AutoReverse`/`RepeatBehavior`, conflicting controlled storyboards, or
     curves exceeding `FORZA_Dashboard`'s 6-key `dash_tracks.KEYS` limit.
   - For `<EventTrigger RoutedEvent="FrameworkElement.Loaded">`
     `RepeatBehavior="Forever"` shift-light flash storyboards (e.g.
     `FOR_FiestaSTRX43_15`, `HON_CivicTypeR_07`, `TVR_Sagaris_05`), requires a
     `{Binding Tach}` ancestor `Canvas` hidden at `t = 0` (`FLASHING`), evaluates
     the authored `t = 0` steady-on state (since `FORZA_Dashboard`'s shader ABI
     gates `FLASH` only on `tachMax == 0 && rpm > 0.9 * redline`, not arbitrary
     `MaxRpm` thresholds), and collapses spatially/visually identical adjacent
     `*_On` + `*_FLASHING` pairs when no intervening static or overlapping live
     layer alters painter order.
   - Encodes each live layer tile in `FORZA_Dashboard`'s premultiplied EDRAM
     space (`E = sqrt(srgb_to_linear(c))`, `on_E = E * a <= a`, stored via
     `linear_to_srgb(on_E)` so hardware sRGB decode recovers `on_E` and squaring
     at shader exit recovers linear light) using the exact DX11 UI compositor
     (`VS 0x5a688c0` AA + `PS 0x56f9cf0` bilinear border clamp, tight-bbox
     cropped). Any static overlays above a live layer are folded exactly via the
     affine identity `e_premul_folded = a * f_r + (1 - f_a) * e_premul <= a`.
3. **512 × 512 BC3 block isolation and coexistence (`_pack_tach_group`,
   `_bind_tach`)**:
   - Control blocks (`128` bytes per layer, up to `128` layers) occupy the top
     `4 * ceil(N / 2)` rows of the alpha channel only (`2` texels × `4` rows per
     byte -> exact DXT5 alpha endpoints, independent of DXT5 RGB blocks used by
     gear/speed/static tiles).
   - Deduplicates identical base crops and layer sequences and shelf-packs all
     base RGB tiles and live RGBA tiles at `y >= max(ctrl_h, reserved_y)` and
     `x < right_limit` (strictly clear of static/speed crops and right-side
     gear/speed columns), each in its own 4 × 4 BC3-aligned rectangle with
     `>= 1`-texel edge padding on all four sides (`0` cross-tile or cross-cell
     BC3 bleed).
   - If all tach faces are culled by driver-eye visibility, `_bind_tach` leaves
     `plan.tracks` and `plan.layers` empty so the stock Volt shader remains
     untouched.

### 784-archive roster survey and capture verification (Part 5B)

Across all 784 FH4 player archives (`0` errors), all **44** existing Part 5A
digital-panel cars remain intact (`0` regressions: `3` static, `36` gear, `8`
speed), **9** new cars unlock, and **1** existing car (`FOR_FiestaSTRX43_15`)
upgrades with live shift lights alongside its dual live `DG5_QuartzMS` gears
(**44 -> 53** total FH4 digital-panel cars; **10** live tach cars). All 10
tach cars pass DXT5 control-block lossless verification (`ctrl_bad = 0`), atlas
block-overlap verification (`overlap_px = 0`), and `digitalGaugeCapture.swatchbin`
checks:

| Car | `MaxRpm` | Onset RPM | Islands / Layers / Tris | Scale | Coexists with | Capture check (`rpm = 0`, red plane) |
| --- | ---: | --- | ---: | ---: | --- | --- |
| `FOR_FiestaSTRX43_15` | 8000 | 5224–7192 | 8 / 44 / 1,792 | 1.0 | 2× `DG5_QuartzMS` Gear | 640 × 360: 655 / 656 w1 (max 2) |
| `POR_918Spyder_14` | 9000 | 180–8460 | 46 / 51 / 16,698 | 1.0 | — | 1280 × 720: 4,420 / 4,420 w1 on dark bars (4 idle bars lit at 244 in capture) |
| `HON_CivicTypeR_07` | 9000 | 6912–8253 | 1 / 12 / 98 | 0.5 | — | 1280 × 720: 19,988 / 20,000 w1 at 1.0× (max 3, mean 0.010) |
| `TVR_Sagaris_05` | 9000 | 5382–7515 | 3 / 14 / 213 | 1.0 | — | 640 × 360: 33 / 33 w1 (max 1) |
| `TVR_Sagaris_HE_05` | 9000 | 5382–7515 | 3 / 14 / 213 | 1.0 | — | 640 × 360: 33 / 33 w1 (max 1) |
| `MIN_JCWBuggy_18` | 5000 | 3520–4495 | 10 / 10 / 1,120 | 1.0 | — | 1280 × 720: 7,925 / 7,925 w1 (max 1) |
| `CHE_DebertiDriftTruck_18` | 10000 | 6000–8130 | 7 / 38 / 2,226 | 1.0 | — | 1280 × 720: 4,452 / 4,580 w1 at studio `16..235` endpoints |
| `POR_906_66` | 10000 | 6000–8440 | 2 / 4 / 72 | 1.0 | — | 640 × 360: 308 / 315 w1 (max 4) |
| `MER_CLKGTR_98` | 8000 | 6008 | 1 / 1 / 69 | 1.0 | — | 640 × 360: 368 / 368 w1 (max 1) |
| `POR_356CEmory_64` | 8000 | 6832 | 1 / 1 / 16 | 1.0 | — | 1280 × 720: 622 / 622 w1 (max 1) |

### Paired build, `render_compare`, and headless VM verification (Part 5B)

Matched 6-car paired builds (`out/part5b-935/before-merged` from `5843223c` vs
`out/part5b-935/after-merged` from `44119eae`) covering `FOR_FiestaSTRX43_15`
(sid 304), `POR_918Spyder_14` (sid 305), `HON_CivicTypeR_07` (sid 306),
`TVR_Sagaris_05` (sid 307), `MIN_JCWBuggy_18` (sid 308), and untouched control
`MAZ_MX5_16` (sid 309):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- VEHC kind 0/1/2 diff & capabilities: `MAZ_MX5_16` byte-identical across all 3
  kinds (`requires` unchanged); all 5 tach cars change only VEHC kind 1 and add
  `archive.dash_shaders_v1` (`FOR_FiestaSTRX43_15` `+0 B` reusing its existing
  512 × 512 atlas, `120` surviving tach tris + `22` gear tris; `POR_918Spyder_14`
  `+262,144 B`, `92` tris; `HON_CivicTypeR_07` `+266,240 B`, `34` tris;
  `TVR_Sagaris_05` `+262,144 B`, `55` tris; `MIN_JCWBuggy_18` `+262,144 B`,
  `100` tris).
- `render_compare diff` (`out/rc/part5b-935`): `5 changed (0 drawn differently,
  2 alike), 1 unchanged` (`MAZ_MX5_16` unchanged; `HON_CivicTypeR_07`
  `20.912 -> 20.912`, `TVR_Sagaris_05` `15.213 -> 15.213`; the other three
  FH4-only cars have no FM4/FH1 reference cache).
- Offline 1280 × 720 DriverEye cockpit render diff: `FOR_FiestaSTRX43_15` 74 px,
  `POR_918Spyder_14` 143 px, `HON_CivicTypeR_07` 133 px, `TVR_Sagaris_05` 158
  px, `MIN_JCWBuggy_18` 153 px (all strictly inside the tach LED / shift-light
  bars), and `MAZ_MX5_16` 0 px.
- Paired headless VM `-DriveSeconds 8 -ShotSeconds 2 -BurstShots 2` series on
  `VM 2: dsfforza-test2` (`vm2-20261226-102237` before vs `vm2-20261226-103135`
  after, both `stage=finished`, `crashed=False`): confirmed live in-game LED
  illumination and dimming with RPM on `FOR_FiestaSTRX43_15` (`3/5` LEDs lit
  `G G R _ _` coasting at 102 mph -> `5/5` LEDs lit `G G R R R` under full
  throttle at 109 mph alongside both live `DG5_QuartzMS` `4 -> 6` gears) and
  `POR_918Spyder_14` (46-segment white tach LED ring tracking the needle live up
  to `~9,000 RPM` at 134 mph and dimming back down to `~7,500 RPM` when coasting
  at 87 mph).

Remaining open in #935 (as of Part 5B #1157): Part 5C `AnalogSpeed` 2D rotating
needles, `Dash`-kind `fh4.py:2084` / `SteeringWheel` broadening, true wall-clock
flashing at arbitrary `MaxRpm`-scaled thresholds, `DG1_Arial` runtime RE,
`#1140`, centered / non-monospace `{Binding Speed}`, and non-channel readouts.

### Part 5B follow-up: exact `.vfont` overhang, identity `Canvas.RenderTransform`, Auto `<Image>`, static hidden skip, and time-disjoint commutation (confirmed-runtime)

Five derived WPF/shader refinements extend Part 5B (`#1157`) from **10 -> 16**
live `{Binding Tach}` LED cars (**53 -> 60** total FH4 digital-panel cars) and
halve `FORZA_Dashboard` layer counts on multi-LED shift bars:

1. **Exact `.vfont` horizontal overhang (`_font_overhang_em`) and `ScaleY != 1`
   horizontal bounding (`_text_node_outside_crop`)**: computes exact max glyph
   overhang past `[0, advance]` from the loaded `.vfont` vertices (`<= 0.0596
   em` across all five DG fonts vs the `0.5 em` placeholder, without downward
   clamping) and delegates `ScaleY != 1` vertically overlapping off-crop text to
   `_bounded_text_outside_crop` with `vert_extent = max(h_max, sy * h_max)`.
   Unblocks `FOR_FiestaSTRX43_15`'s leftmost green shift LED #1 (`8/10 -> 10/10`
   LEDs) and `FOR_14_FiestaGRC_17`'s `ScaleY="1.2" SkewX="-5"` `Text_Gear`.
2. **Exact identity `<Canvas.RenderTransform>` (`_canvas_children_ok`)**: skips
   Blend boilerplate `<Canvas.RenderTransform>` whose `_parse_transform_group`
   equals exact identity `(1, 1, 0, 0, False)` when neither the `<Canvas>` nor
   any named child transform inside `<Canvas.RenderTransform>` is targeted by a
   storyboard, across `_eval_canvas`, `_eval_tach_canvas`, and
   `_subtree_outside_crop` (unlocking `FOR_HooniganEscort_78`,
   `FOR_HooniganF150_77`, `FOR_HooniganFiestaWRC_17`, `FOR_MSportFiesta_17`,
   `NIS_R390_98`, and live `DG2_LCD` gear on `DOD_43_ViperFD_06`).
3. **WPF Auto single-dimension `<Image>` aspect resolution
   (`_image_resolved_dims`)**: resolves omitted `Height` or `Width` from native
   aspect ratio (`rw * sh / sw`, matching WPF `Viewbox.ComputeScaleFactor` for
   `Stretch in {"Uniform", "Fill"}` on `FOR_14_FiestaGRC_17`'s `Width="128"`
   `96 × 96` shift sprites) in both `_eval_tach_image` and
   `_rect_or_image_outside`.
4. **Static hidden skip (`_tach_static_skip`)**: skips un-animated
   `Visibility in {"Hidden", "Collapsed"}` elements (`name not in
   st.all_targets`, rejecting `{Binding ...}` visibility expressions such as
   `FER_FXX_05`'s `TCS_Texture_ON` / `ABS_Texture_ON` / `STM_Texture_ON`) and
   uncontrolled `Opacity="0"` masks regardless of `Visibility`, completing
   `POR_918Spyder_14` from `46/69 -> 69/69` segments (adding its full
   23-segment acid-green right-pod ring).
5. **Time-disjoint commutation in `_merge_identical_live_ops`**: allows
   identical-box/RGBA `*_On` + `*_Flashing` ops to commute past intervening
   live ops whenever every spatially overlapping intervening op has strictly
   disjoint non-zero time support (`_sum_curves(k, j) is not None`), cutting
   layer counts by `41–50%` (`FOR_FiestaSTRX43_15` `44 -> 26`,
   `HON_CivicTypeR_07` `12 -> 6`, `TVR_Sagaris_05`/`_HE_05` `14 -> 7`,
   `CHE_DebertiDriftTruck_18` `38 -> 19`).

#### Roster survey delta (759 FH4 players, 367 `Gauges` + XAML, `0` errors)

- **Zero regressions** on all 53 `#1157` cars (`3` static, `36` prior gear, `8`
  speed, `10` prior tach).
- **+6 new live `{Binding Tach}` LED cars** (`10 -> 16`, all `0` BC3 control
  errors and `0` gear bleed): `FOR_14_FiestaGRC_17` (`MaxRpm=8500`, `10` isl,
  `26` layers, `150t`), `FOR_HooniganEscort_78` (`9500`, `16` isl, `25` layers,
  `96t`), `FOR_HooniganF150_77` (`10000`, `6` isl, `6` layers, `12t`; studio
  capture `5,057/5,207` within 1), `FOR_HooniganFiestaWRC_17` (`9000`, `20` isl,
  `10` layers, `40t`; studio capture `20,743/21,645` within 1),
  `FOR_MSportFiesta_17` (`8500`, `20` isl, `10` layers, `40t`), `NIS_R390_98`
  (`8000`, `2` isl, `2` layers, `96t`; capture `106/111` within 1).
- **+1 new live `DG2_LCD` gear car** (`36 -> 37`): `DOD_43_ViperFD_06`
  (`scale=1.0`, `44w@468`, `2t`, `7/7` distinct, `0` BC3 bleed).
- **Upgraded existing tach cars**: `FOR_FiestaSTRX43_15` (`8 -> 10` islands,
  `44 -> 26` layers, `120 -> 150` tris, `625/626` w1), `POR_918Spyder_14`
  (`46 -> 69` islands, `51 -> 76` layers, `7,284/7,284` w1 at `800` RPM sim
  covering both 62 dark + 7 idle-lit bars), `HON_CivicTypeR_07` (`12 -> 6`
  layers), `TVR_Sagaris_05`/`_HE_05` (`14 -> 7` layers),
  `CHE_DebertiDriftTruck_18` (`38 -> 19` layers).

#### Paired build, `render_compare`, and headless VM verification

Matched 6-car paired builds (`out/part5b-935/before-merged` from `5843223c` vs
`out/part5b-935/after-merged`) covering `FOR_FiestaSTRX43_15` (304),
`POR_918Spyder_14` (305), `HON_CivicTypeR_07` (306), `TVR_Sagaris_05` (307),
`MIN_JCWBuggy_18` (308), and untouched control `MAZ_MX5_16` (309):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after; all 5
  tach `.dsfcar` packages declare `archive.dash_shaders_v1`; `MAZ_MX5_16` is
  byte-identical across all 3 VEHC kinds.
- `render_compare diff` (`out/rc/fh4-tach-part5b-935`): `5 changed (0 drawn
  differently, 2 alike), 1 unchanged` (`HON_CivicTypeR_07` `20.912 -> 20.912`,
  `TVR_Sagaris_05` `15.213 -> 15.213`).
- Offline 1280 × 720 DriverEye interior pixel diff (`entry="interior"`,
  `physical=True`): `FOR_FiestaSTRX43_15` `94/94 px` (up from `74 px` in
  `#1157`), `POR_918Spyder_14` `179/179 px` (up from `143 px` in `#1157`),
  `HON_CivicTypeR_07` `133/133 px`, `TVR_Sagaris_05` `158/158 px`,
  `MIN_JCWBuggy_18` `153/153 px` (`0 px` outside digital material on all 5),
  and `MAZ_MX5_16` `0 px`.
- Paired headless VM `-DriveSeconds 10 -ShotSeconds 2 -Asi out\asi\dsfcars.asi`
  series on `VM 1: dsfforza-test` (`vm1-20261226-123825` before vs
  `vm1-20261226-124315` after, both `stage=finished`, `70` cockpit speed
  samples up to `123.1 mph`): confirmed live in-game LED illumination with zero
  z-fighting on `FOR_FiestaSTRX43_15` (all 5/5 shift LEDs glowing green-green-red-red-red
  at `117 mph` alongside live `DG5_QuartzMS` gear `4 -> 6`), `TVR_Sagaris_05`
  (all 3 amber/red/green shift LEDs lit), `MIN_JCWBuggy_18` (progressive LED
  `#1 -> #2` on the 10-LED arc across `44.6 -> 45.6 mph`), and
  `POR_918Spyder_14` (newly unlocked 23-segment acid-green right-pod ring
  glowing live at `8,000+` RPM).

## Live `AnalogSpeed` 2D rotating speedo needles and startup steady-state mask skip (Part 5C, confirmed-runtime)

`convert.fh4_gauges` (plus a 4-line `panel.bind_gauges(cf)` call in
`convert.forza2dsf.conversion` after `CockpitFit` resolution so both cached
host-free and uncached legacy fits register 2D needles before `add_gauge_records`
and `patch_hierarchy`) adds three derived rules extending FH4 digital-gauge
coverage from **60 -> 64** cars (**+4** newly unlocked, **+2** upgraded, **0**
regressions across all 60 prior cars):

1. **Triggered single-play startup steady-state mask skip
   (`_triggered_startup_sbs`, `_startup_steady_states`, confirmed-static)**:
   - Across all 784 FH4 archives, `89` cars trigger single-play startup
     animations via `<local:EventFireTrigger Event="StartUp"
     Storyboard="{StaticResource ...}"/>` (`StartUp` is the only
     `EventFireTrigger` event in the roster) or `<EventTrigger
     RoutedEvent="FrameworkElement.Loaded"><BeginStoryboard .../></EventTrigger>`.
     None of the 89 non-`Forever` startup storyboards set non-default
     `BeginTime`, `Duration`, `FillBehavior`, or `SpeedRatio`.
   - `_startup_steady_states` collects targets of triggered single-play startup
     storyboards whose tracks are strictly opacity/visibility (`_is_single_play`,
     `_has_default_timing`, not referenced by any non-startup storyboard),
     producing `(startup_hidden, startup_visible)`:
     - Targets ending at `Opacity == 0.0` or `Visibility in {"Hidden",
       "Collapsed"}` enter `startup_hidden` and are skipped in steady-state
       rendering across `_eval_node`, `_eval_canvas`, `_tach_static_skip`,
       `_eval_tach_text`, and `_eval_tach_canvas`.
     - Containers with initial `Visibility="Hidden"` set to `Visible` by the
       startup storyboard (`Start_Up_Graphics` on `FER_F12_13`,
       `FER_458Speciale_15`, `FER_488Pista_19`) enter `startup_visible` so the
       evaluator descends into their children and skips only their
       steady-state-hidden masks (`Masks`, `Mask_ALL`, `Gear`, `Speedo`,
       `StartUp_Gear`, `StartUp_MFD`), without falsely skipping visible
       containers or untriggered orphan storyboards (e.g. `LEX_ISF_09`'s
       untriggered `Gear Analog`).
2. **Auto-width (`w == 0`) bounded off-crop text culling
   (`_bounded_text_outside_crop`, confirmed-static)**:
   - Verified on `FER_F12_13`'s `digitalGaugeCapture.swatchbin` (`640 × 360`):
     `Text_Clock` (`{Binding Time}`, `Canvas.Left="74.2"` inside `Canvas.Left="12"`
     -> `left = 86.2`, omitted `Width`, `ScaleX="1.1"`, `RenderTransformOrigin="0.5,0.5"`)
     renders `"12:00"` across canvas `x = [84..162]`.
   - For any auto-width (`w == 0`) bounded text block (`sy == 1.0, skew_x == 0.0`)
     regardless of alignment (`Left`, `Center`, `Right`) and any `rto_x in [0, 1]`,
     every scaled glyph lies strictly inside `[left - (1 + sx) * span - pad_x,
     left + (1 + sx) * span + pad_x]` using `.vfont` glyph advances and
     `_BINDING_MAX_CHARS`.
3. **Live `AnalogSpeed` 2D rotating speedo needles (`_parse_analog_speed`,
   `digital_dash.needle_geometry`, `_speed_needle_island`, `Panel.bind_gauges`,
   confirmed-runtime)**:
   - **`MaxSpeed` units & linear sweep**: `DigitalGaugeConfig.MaxSpeed` is in
     **m/s** across all 50 `AnalogSpeed` cars (`100 m/s = 360.0 km/h = 223.6936
     mph` on `FER_F12_13`, `FER_F12tdf_15`, `FER_812Superfast_18`, verified
     directly against the `0..360 km/h` printed dial `FER_F12_13_Speedo.swatchbin`).
     Converted via exact `_MPH_PER_MS = 3.6 / digital_dash.KMH_PER_MPH`
     (`= 1 / 0.44704`). `_parse_analog_speed` requires a single `AnalogSpeed`
     storyboard targeting one `<Image>`'s `RotateTransform.Angle` from `t = 0`
     (`a0`) to `t = 1` (`a1`) with collinear intermediate keyframes (`<= 0.001°`
     deviation via `_NEEDLE_LINEAR_TOL_DEG = 1e-3`; all 22 linear `AnalogSpeed`
     cars have 2 keyframes = `0.0°`, while the 5 non-linear multi-keyframe cars
     deviate `>= 0.514°`).
   - **Exact 2D WPF pivot and sprite geometry**: `_needle_canvas_mapper`
     applies `piv + R(a0) * (S * (local - C))` (including `ScaleX="-1"
     ScaleY="-1"` and `RenderTransformOrigin="0.484,0.276"`), verified against
     `digitalGaugeCapture.swatchbin` at `speed = 0`. The original results below
     used 19 silhouette quads with a mean colour of (187, 181, 185) on the F12.
     Since #1203 the four corners of the full sprite go through the same
     mapping and the unpremultiplied image maps to the clipped double-sided quad
     ([moving needle artwork](cockpit.md#moving-needle-artwork-1203)).
     The swept disk uses the farthest corner of any covered texel
     (`alpha >= 128`, minimum mismatched area for binary coverage) after stretch and scale.
     Rotation about the pivot preserves that distance. Post-needle overlays
     inside the swept disk are rejected
     (`_swept_disk_unchanged`), and `<Image.OpacityMask>` / non-`RenderTransform`
     children on the needle `<Image>` are rejected defensively.
   - **Strict 3D planarity & existing `dash_needles` pipeline**:
     `_speed_needle_plane` enforces `_is_planar_3d` and UV->3D affine residual
     `<= 0.1 mm` (`0.0022–0.0041 mm` on the three unlocked Ferraris).
     `Panel.bind_gauges(fit)` feeds the needle into `cockpit.displays.dash_needles`
     (`GAUGE_IDS["speed"] = 2`, existing `digital_dash.NEEDLE_LIFT = 0.0025 m`
     dash-needle lift constant tracked in `research/cockpit.md` / #506,
     `reverse` derived from `dot(e_x × e_y, -towards_eye) * (a1 - a0)`),
     populating `UPVH` gauge record `id = 2`, `VO3D p605 = 223.7 mph`, and
     `mats.needles` while preserving any existing 3D speedo needle and omitting
     `fit.needles["speed"]` so needle-less hosts never promote a stray parked
     needle. `Panel.provides()` stays scoped to `{Binding Speed}` digital digits
     so `cockpit.drop_unturned` cleanly drops `VO3D p605` on needle-less hosts.
   - `Panel.bind` renders the static needle-free dial face onto `STATIC (5, 0)`
     (4-px BC3-aligned box with `>= 1 px` margin), coexisting with live `{Binding
     Gear}` on the same 512 × 512 atlas (`0 px` BC3 cross-cell bleed), and skips
     the dial face if `speed` is absent from `fit.gauges` or in `fit.unturned`.

### 784-archive roster survey and capture verification (Part 5C)

Across all 784 FH4 archives (`759` player scenes, `0` errors) vs `93694f4d`
(**60 -> 64** total FH4 digital-panel cars; **0** regressions on all 60 prior
cars; `0 px` BC3 cross-cell bleed on all 6 changed cars):

| Car | Delta | Source | 3D residual | `MaxSpeed` / Sweep | Capture check (`speed = 0`, red plane) |
| --- | --- | --- | ---: | --- | --- |
| `FER_F12_13` | New | `Moire` live gear + `AnalogSpeed` needle | `0.0041 mm` | `100 m/s` (`223.7 mph`) / `271°` CW | `640 × 360`: dial non-needle MAE `0.04` (`99.92%` w2); needle area MAE `139.70 -> 76.19` |
| `FER_F12tdf_15` | Upgraded | `Moire` live gear + `AnalogSpeed` needle | `0.0041 mm` | `100 m/s` (`223.7 mph`) / `271°` CW | `640 × 360`: dial non-needle MAE `0.04` (`99.92%` w2); needle area MAE `139.70 -> 76.19` |
| `FER_812Superfast_18` | Upgraded | `Moire` live gear + `AnalogSpeed` needle | `0.0022 mm` | `100 m/s` (`223.7 mph`) / `271°` CW | `640 × 360` studio `16..235`: dial non-needle MAE `0.14` (`99.90%` w2); needle area raw MAE `135.52 -> 68.34` |
| `FER_458Speciale_15` | New | `Moire` live gear (startup mask skip) | — | — | `640 × 360`, `0 px` BC3 bleed (`AnalogSpeed` island has `{Binding Time}` `Text_Clock` at `(1059, 192)`) |
| `FER_488Pista_19` | New | `Moire` live gear (startup mask skip) | — | — | `1280 × 720`, `0 px` BC3 bleed (`AnalogSpeed` island has `{Binding Time}` `Text_Clock` at `(1059, 192)`) |
| `FER_CaliforniaT_15` | New | `Moire` live gear (startup mask skip) | — | — | `640 × 360`, `0 px` BC3 bleed |

### Paired build, `render_compare`, and headless VM verification (Part 5C)

Matched 6-car paired builds (`out/part5c-935/before-merged` from `93694f4d` vs
`out/part5c-935/after-merged` from `54c34d3d`) covering `FER_F12_13` (304),
`FER_F12tdf_15` (305), `FER_812Superfast_18` (306), `FER_458Speciale_15` (307),
`FER_488Pista_19` (308), and untouched control `MAZ_MX5_16` (309):

- `port_car.run_lint`: `0 problem(s)` on all 6 cars before and after.
- VEHC kind 0/1/2 diff & `UPVH`/`VO3D` audit:
  - `MAZ_MX5_16`: byte-identical across all 3 VEHC kinds (`0 px` offline diff).
  - `FER_F12_13`, `FER_F12tdf_15`, `FER_812Superfast_18`: VEHC kind 2
    byte-identical; kind 0 updates `UPVH` gauge record `id = 2` (`sweep = 97`,
    `reverse = False`, `normal = [0, 0, 1]`) and `VO3D p605 = 223.7` (`None ->
    223.7`); kind 1 adds the static dial face + single-subsection contoured
    `speed` needle (`19` quads / `76` tris, `needles`: `['tach'] -> ['speed',
    'tach']` on `FER_F12_13` / `FER_F12tdf_15`, `[] -> ['speed']` on
    `FER_812Superfast_18`).
  - `FER_458Speciale_15`, `FER_488Pista_19`: VEHC kinds 0 and 2 byte-identical;
    kind 1 adds the 512 × 512 `Moire` live gear atlas (`+262,144 B`).
- `render_compare diff` (`out/rc/part5c-935`): `5 changed, 1 unchanged`
  (`MAZ_MX5_16` unchanged; the 5 Ferraris are FH4-only without FM4/FH1
  reference cache).
- Offline 1280 × 720 DriverEye interior pixel diff (`entry="interior"`,
  `physical=True`): `FER_F12_13` `17,059 px`, `FER_F12tdf_15` `12,830 px`,
  `FER_812Superfast_18` `15,665 px`, `FER_458Speciale_15` `1,925 px`,
  `FER_488Pista_19` `1,768 px`, and `MAZ_MX5_16` `0 px`.
- Paired headless VM `-ProbeIds '304,305,306,307' -HoldMph '0,40,80' -ShotSeconds 3`
  series on `VM 1: dsfforza-test` (`vm1-20261226-144204` before vs
  `vm1-20261226-144450` after, both `stage=finished`, `crashed=False`, `64`
  cockpit speed samples up to `80 mph`):
  - `FER_F12_13` (304): blank gear + blank speedo -> live `Moire` gear `1 -> 3`
    coexisting with live `0..360 km/h` dial and contoured 2D speedo needle
    sweeping smoothly clockwise from `0` to `~129 km/h` at `80 mph` with zero
    z-fighting.
  - `FER_F12tdf_15` (305) and `FER_812Superfast_18` (306): blank right speedo
    -> live `0..360 km/h` dial + contoured 2D needle pointing accurately to `0`,
    `~64 km/h` (`40 mph`), and `~129 km/h` (`80 mph`) alongside live gear
    `1 -> 3`.
  - `FER_458Speciale_15` (307): blank gear pod -> live `Moire` gear `1 -> 3`.

Remaining open in #935: `Dash`-kind `fh4.py:2084` / `SteeringWheel` broadening
(unlocking steering-wheel Ferrari shift lights and `CAT_R500_13`), true
wall-clock flashing at arbitrary `MaxRpm`-scaled thresholds (requires a
`FORZA_Dashboard` ABI extension), `DG1_Arial` runtime RE, centered /
non-monospace `{Binding Speed}`, and non-channel readouts
(odometer/trip/fuel/temp/clock — including `Text_Clock` on `FER_458Speciale_15`
/ `FER_488Pista_19`'s right-pod speedo).

## Behind-display backing Z-fighting (`#1140`, confirmed-static & confirmed-runtime)

### Root cause (confirmed-static)

- **Transform mismatch between `_Interior` and `Digital_Dials` /
  `FORZA_Dashboard`**: vanilla `_Interior` colour pass (`GPCH
  136de89864000000`) transforms vertices with camera-relative
  `g_mtxWorldRotationToScreen`, whereas `Digital_Dials` (`GPCH
  d1a1ec7a64000000`) and `FORZA_Dashboard` (`dash_shader.py`) transform through
  raw world coordinates (`g_ObjectToWorld` + `s_WorldToScreen`). At San
  Francisco world coordinates (`|W| = 2..4 km`), `float32` cancellation adds up
  to ~`2.9 mm` per-vertex depth jitter plus `sqrt(3)/4096 = 0.423 mm` `int16`
  position quantization (`digital_dash.SHEET_SAFE_DEPTH = 3.5 mm`;
  `research/cockpit.md` #195).
- **Double-sided `_Interior` backing**: `147 / 147` vanilla kind-1 `_Interior`
  MACOs set `rs_cullmode = 0` (`D3DCULL_NONE`), so both front- and back-facing
  backing triangles behind an opaque digital display draw and Z-fight (e.g.
  `MAZ_RX7_97` has both 10 back-facing `interior` tris at `0.000 mm` and 10
  front-facing `gauge_emissive` tris at `-0.421 mm`).
- **Why neither D3D9 depth bias nor forward display lift works**:
  - `Driver.exe 0x00BBC420` does not restore `rs_zbias` or `rs_zslopebias`
    (`research/forza-decal-re.md`, `research/fh4-paint.md`), so MACO depth bias
    is forbidden.
  - Across the 64 unlocked FH4 digital-panel cars, 3D needles sweep as close as
    `+0.07 mm` (`POR_911TurboS_14`), `+0.10 mm` (`POR_CarreraGT_03`), `+1.73 mm`
    (`POR_MecanTurbo_15`), `+2.2 mm` (`FER_F12tdf_15`), 2D speedo needles sit
    at `+2.5 mm` (`FER_812Superfast_18`, `FER_F12_13`, `FER_F12tdf_15`), and
    front bezel rims sit at `+0.04..+1.11 mm`. Lifting the digital display by
    `3.5 mm` would pierce needles and bezels.

### 64-car FH4 digital-panel geometry survey

Surveying all 64 unlocked FH4 digital-panel cars (`Panel.bind` on kind-1 static
sections) finds **35 / 64** cars have opaque backing triangles parallel to a
digital display (`|dot(n_back, n_island)| >= cos(45°) = sqrt(1/2)`) within
`SHEET_SAFE_DEPTH = 3.5 mm` along the driver's line of sight (`29 / 64` have
`0` behind-display backing overlap, including `POR_911GT3RS_16`,
`FER_458Speciale_15`, `FER_488Pista_19`, `FER_CaliforniaT_15`, `AST_DBS_09`):

- **Exact coplanar / sub-millimetre severe Z-fighters**:
  `MAZ_RX7_97` (`0.000` & `-0.421 mm`, `1079.5 mm²`),
  `POR_911TurboS_14` (`-0.003` & `-0.103 mm`, `112.5 mm²`),
  `POR_356CEmory_64` (`-0.089 mm`, `24.3 mm²`),
  `FOR_HooniganF150_77` (`-0.095..-0.152 mm`, `304.2 mm²`),
  `POR_MecanTurbo_15` (`-0.169 mm`, `108.8 mm²`),
  `FOR_RangerRaptor_19` (`-0.180 mm`, `960.0 mm²`),
  `NIS_GTR_12` (`-0.181 mm`, `460.3 mm²`),
  `CHE_DebertiDriftTruck_18` (`-0.215..-0.576 mm`, `93.3 mm²`),
  `CAD_Escalade_12` (`-0.309 mm`, `42.9 mm²`),
  `POR_CaymanGTS_15` (`-0.363 mm`, `86.4 mm²`),
  `FOR_HooniganEscortCosworth_91` (`-0.377 mm`, `795.6 mm²`),
  `ARM_GurkhaFF_14` (`-0.463 mm`, `1253.4 mm²`),
  `POR_918Spyder_14` (`-0.462..-0.857 mm`, `182.8 mm²`, 69 LEDs tilted `39°`),
  `FER_812Superfast_18` (`-0.477 mm`, `989.6 mm²` — 3 large `861 mm²`
  `gauge_emissive` triangles behind the 14-tri `Moire` gear shield plus
  straddling right-pod bezel tails),
  `POR_CarreraGT_03` (`-0.484 mm`, `276.4 mm²`),
  `POR_906_66` (`-0.486..-0.578 mm`, `90.8 mm²`),
  `TOY_GT86_13` (`-0.555 mm`, `327.0 mm²`),
  `FOR_HooniganEscort_78` (`-0.121..-0.473 mm`, `461.5 mm²`),
  `MIN_JCWBuggy_18` (`-0.665..-1.208 mm`, `129.9 mm²`),
  `NIS_R390_98` (`-0.682..-1.020 mm`, `25.0 mm²`),
  `LAM_LP6704SV_10` (`-0.764..-1.526 mm`, `325.4 mm²`),
  `FER_F12_13` (`-1.044 mm`, `37.2 mm²`),
  `FER_F12tdf_15` (`-1.044 mm`, `22.1 mm²`),
  `FIA_124Spider_17` (`-1.121..-2.122 mm`, `992.9 mm²`),
  `FOR_14_FiestaGRC_17` (`-1.558 mm`, `60.9 mm²`),
  `FOR_FiestaSTRX43_15` (`-1.558 mm`, `60.6 mm²`),
  `FOR_HooniganFiestaWRC_17` / `FOR_MSportFiesta_17` (`552.2 mm²`),
  `NIS_GTR_17` / `NIS_GTR_RETAIL_17` (`-1.740 mm`, `512.6 mm²`),
  `MCL_650SSpider_14` / `MCL_650S_15` (`-0.665..-3.42 mm`, `171.9` / `49.6 mm²`),
  `REN_Clio197_07` (`10.8 mm²` straddling bezel tails), plus sub-mm²
  behind-perimeter trim tails on `FER_355Berlinetta_94` (`0.25 mm²`) and
  `MAZ_MX5_16` (`0.06 mm²`).

### Derived fix: watertight conforming eye-frustum backing recess (`_clip_backing_faces`)

In `fh4_gauges.Panel.bind`, directly after `_strip_moved_faces(sections, removed)`
(operating only on visibility-culled kind-1 `sections`; `cf.static`, sky-AO
`uncropped_sections`, kind-2 chase cabin, and kind-0 full entry stay untouched):

1. **Derived constants (zero fitted tolerances)**:
   - `_DSF_QUANT_PAIR = sqrt(3) / POSITION_SCALE` (`0.42286 mm`, from
     `forza2dsf.materials.POSITION_SCALE = 4096`): worst-case opposing 3D
     `int16` position quantization error between an independently quantized
     display vertex and backing vertex (`2 * sqrt(3) / (2 * 4096)`).
   - `_BACKING_SAFE_DEPTH = digital_dash.SHEET_SAFE_DEPTH` (`3.5 mm`);
     normal-plane depth per slab is `z_n_req = SHEET_SAFE_DEPTH * cos_max +
     _DSF_QUANT_PAIR` where `cos_max` is the exact maximum of
     `dn · (ek - p) / |ek - p|` over the quantized display triangle and every
     front camera eye `ek` in `{rest, p542, p583}` (`_tri_max_cos_view`).
     Because `_DSF_QUANT_PAIR` is NOT shrunk by `cos_max`, worst-case opposing
     `int16` rounding along `dn` leaves `>= SHEET_SAFE_DEPTH * cos_max` normal
     separation, guaranteeing quantized ray depth `>= 3.5 mm` from every eye in
     the camera envelope even on steep tilted coplanar displays.
   - `_BACKING_F32_TOL = 8 * float(np.finfo(np.float32).eps)` (`9.54e-7 m`,
     explicit 8-ULP bound across `[-2, +2] m` float32 cabin coordinates);
     `_BACKING_CLIP_EPS = 256 * float(np.finfo(np.float64).eps)` (`5.68e-14 m`,
     float64 dot-product cancellation guard); `_BACKING_MIN_AREA_M2 =
     float(np.finfo(np.float32).eps) ** 2` (`1.42e-14 m²`).
2. **Quantization- and camera-envelope-safe frustum slabs with acute-corner
   bevels** (`_backing_camera_eyes`, `_quad_backing_slabs`, `_tri_backing_slab`,
   `_slab_bevel_planes`):
   - Primary eye is `fit.camera or fit.eye`; extra camera-envelope eyes include
     host `VO3D` `p542` (steady-state speed advance) and `p583` (full-right
     look advance) along Forza `-Z` (`cockpit/visibility.py:cull_offsets`),
     plus `fit.eye` when `fit.camera` overrides it.
   - In host-free builds (`port_car._backing_camera_vo3d` ->
     `ConvertOptions.backing_camera_vo3d` -> `cockpit.convert_interior`),
     `Panel.bind` receives the car's synthesized `VO3D` (`p542`/`p583` from
     `handling_dsf.synthesize_vo3d(..., fh4=mode == "fh4")`, matching
     `apply_handling` — `20 / 64` FH4 cars synthesize `p583 = 200 mm` vs
     template 266's `175 mm`) rather than template 266's `VO3D`. Legacy donor
     builds pass the donor's own `VO3D` (`NOT_HANDLING` leaves `p542`/`p583`
     unchanged).
   - Shared internal edges are detected **geometrically across all quads** via
     `_GeomPointRegistry` (handling unwelded multi-segment displays such as
     `MAZ_RX8R3_11`'s 85-triangle sliced display without cross-segment
     expansion). Outer perimeter edges expand outward by
     `q_side_pad = _DSF_QUANT_PAIR * (1 + d_ray_eye / (2 * L))` plus the exact
     `extra_eyes` back-projection clearance `cam_pad`; internal shared edges
     keep `pad = 0`.
   - Acute offset corners whose miter exceeds the right-angle miter
     `sqrt(2) * pad` (`dot < 0` with both adjacent edges expanded, or
     `dot < -sqrt(1/2)` with one expanded) receive an exact angle-bisector
     bevel plane clamped to `<= pad` (preventing ~25 mm miter spikes on acute
     sliver display triangles such as `POR_911TurboS_14`).
   - Front plane sits at `+_BACKING_F32_TOL * dn`, back plane at
     `-z_n_req * dn`.
3. **Opaque `_Interior` backing filter + exact 45° face-vs-wall partition**
   (`_is_backing_subsection`):
   - Admits only LOD-0 subsections whose cockpit role is not `fm.GLASS` or
     `fm.SKIP` and whose technique is not in `decals.COCKPIT_CUTOUT` (all 7
     alpha-tested decal techniques, which run later in `interior.py`) or
     `{"gauge_needle", "dsf_needle"}`.
   - Selects triangles with `|dot(n_back, n_island)| >= sqrt(1/2)`, excluding
     perpendicular recess/tube walls.
4. **Barycentric partition, attribute-preserving vertex pooling, and
   single-pass T-junction splitting** (`_backing_sub_changes`,
   `_GeomPointRegistry`, `_BackingSectionPool`, `_split_tjunctions_single_pass`):
   - Each hit backing triangle is partitioned into disjoint `outside` and
     `inside` convex polygons in barycentric coordinates, pruning zero-area
     slivers (`<= _BACKING_MIN_AREA_M2`) between slabs so multi-quad displays
     stay O(N) with no polygon-fragmentation blowup.
   - Geometric identity (`_GeomPointRegistry`, 3D position only) is strictly
     separated from per-section attribute identity (`_BackingSectionPool`):
     vertices weld only when `pos`, `uv0`, `uv1`, `normal`, `extra` (vertex
     AO + tail bytes), and hemisphere-aligned `_VertexPool.quaternions` all
     match, preserving hard-normal, UV1, AO, and tangent-frame seams while
     keeping geometry watertight.
   - T-junctions on clipped and adjacent untouched triangles are eliminated in
     a single deterministic O(k log k) sorted-parameter pass per edge
     (`_split_edge_chain`, `_triangulate_split_tri`), handling arbitrary
     numbers of collinear cut points with no pass-count cap.
5. **Watertight ray-recessed pocket, cross-subsection skirts, and lattice
   non-degeneracy filter** (`_split_and_collect_surface_edges`,
   `_emit_recessed_section`, `_filter_quantized_nondegenerate`):
   - Every `inside` vertex shifts away from `eye` along its view ray by at
     least `_BACKING_RECESS_DEPTH + 2 * _BACKING_F32_TOL`, extended as needed
     so oblique surfaces clear every hitting slab's back plane.
   - Undirected geometric surface edges (`surface_geom_edges`) are collected
     globally across all eligible clipped and nearby untouched subsections in
     all sections, so boundary skirts `(u, v, deep[v]), (u, deep[v], deep[u])`
     seal across subsection and attribute-seam boundaries as well as within a
     single subsection.
   - Before writing final indices, `_filter_quantized_nondegenerate` maps
     positions through `place.points_array` onto DSF's `1/4096 m` `int16`
     lattice and drops triangles with exact `int64` `cross == 0`, preventing
     any added zero-area packed triangles.
   - Digital display vertices move `0.000 mm` (`dig_shift == 0.0` across all 64
     cars), preserving all front needle and bezel clearances.

### Verification (64-car audit, paired 5-car packed VEHC check, `render_compare diff`, remote Wine+DXVK)

- **64-car production `Panel.bind` audit** (matching `port_car.py`'s FH4
  `cockpit.fit` call, checking `1/4096 m`-quantized overlap at rest and
  `p583 = +175 mm`):
  - `43 / 64` cars modified, `21 / 64` untouched (`0` tris changed), `64 / 64`
    `dig_shift == 0.0`, `quaternions` preserved, `cf.static` unmutated.
  - **Material inventory hit across all 64 cars**: strictly `interior` (`817`
    triangles across `26` cars) and `gauge_emissive` (`490` triangles across
    `25` cars) — **0** `COCKPIT_CUTOUT` decals, **0** `gauge_needle` /
    `dsf_needle`, **0** glass/skip.
  - **Quantized zero-area triangle delta**: **0 added** on `64 / 64` cars
    (`max_zdelta = 0`; 3 cars dropped pre-existing degenerate backing tris:
    `NIS_GTR_17 -1`, `TOY_GT86_13 -6`, `POR_906_66 -30`).
  - **Quantized overlap reduction**: total behind-display overlap across all
    64 cars dropped from `11,985.59 mm²` to `36.69 mm²` (**99.69%
    eliminated**), with `54 / 64` cars at exact `0.0000 mm²` at rest and
    `p583`; the remaining `0.31%` across 10 cars consists of front curved bezel
    rims straddling `z = 0` from in front (`z_q` up to `+1.4 mm`, e.g.
    `FER_812Superfast_18` right-pod bezel, `FOR_HooniganEscort_78`,
    `MER_CLKGTR_98`).
- **Paired 5-car host-free build & packed VEHC audit** (`ef2947f8` before vs
  `after5` at `6ae80cae`: `FER_812Superfast_18` 304, `POR_911TurboS_14` 305,
  `POR_918Spyder_14` 306, `POR_911GT3RS_16` 307, `MAZ_MX5_16` 308):
  - `port_car.run_lint`: `0 problem(s)` on all 5 cars before and after.
  - VEHC byte-identity: kinds `0` and `2` 100% byte-identical on all 5 cars;
    `POR_911GT3RS_16` 100% byte-identical across all 3 kinds (`0 px` offline
    diff).
  - **Decoded packed VEHC overlap (`< 3.5 mm` unexpanded frustum, rest + host
    `VO3D` `p542` + `p583`) and zero-area triangle counts**:
    - `FER_812Superfast_18` (`p542=150 mm`, `p583=175 mm`): `+239` tris,
      packed zero-area `20 -> 20 (+0)`, gear-display overlap
      **`988.161 -> 0.0000 mm²` (`0` pairs)** at rest, `p542`, and `p583`
      (remaining `19.82 mm²` on right speedo is strictly the front curved
      plastic bezel straddling `z = 0` from `-0.55 mm` in front).
    - `POR_911TurboS_14` (`p542=175 mm`, `p583=100 mm`): `+347` tris, packed
      zero-area `145 -> 145 (+0)`, overlap **`109.850 -> 0.0000 mm²` (`0`
      pairs)** at rest, `p542`, and `p583`.
    - `POR_918Spyder_14` (`p542=150 mm`, `p583=175 mm`): `+2,603` tris, packed
      zero-area `57 -> 57 (+0)` (eliminated `+1,080` packed zero-area tris from
      the initial unquantized pass), overlap **`181.340 -> 0.0000 mm²` (`0`
      pairs)** at rest, `p542`, and `p583`.
    - `POR_911GT3RS_16` (`p542=175 mm`, `p583=175 mm`): `+0` tris, packed
      zero-area `18 -> 18 (+0)`, `0.0000 mm²` at rest, `p542`, and `p583`.
    - `MAZ_MX5_16` (`p542=150 mm`, `p583=170 mm`): `+11` tris, packed
      zero-area `17 -> 13 (-4)`, `0.0000 mm²` at rest, `p542`, and `p583`.
  - `render_compare diff` (`out/rc/fh4-zfight-1140-v5`): `4 changed, 1
    unchanged` (`POR_911GT3RS_16` unchanged; the 4 changed cars are FH4-only
    without FM4/FH1 reference cache).
  - Offline 1280 × 720 DriverEye renders (`out/rc/fh4-zfight-1140-offline-v5`):
    visually verified `FER_812Superfast_18`, `POR_911TurboS_14` (acute-sliver
    miter spikes eliminated), and `POR_918Spyder_14` clean with zero cracks.
- **In-game verification (`-Remote ocean` Wine+DXVK & headless VM)**:
  - Before (`vm1-20261226-192625` & `vm1-20261226-201900`) vs after
    (`ocean-20261226-231823`, `-ProbeIds '304,305,306' -HoldMph '0,40,80'
    -BurstShots 2 -ShotSeconds 3`, `stage=finished`, `crashed=False`, `48`
    speed samples up to `80 mph`, `46` cockpit frames: `10` on 812, `21` on 911
    Turbo S, `15` on 918 Spyder):
  - `FER_812Superfast_18` (304): before reproduces `#1140` (diagonal yellow
    backing bands cutting across orange `3`); after shows **0 Z-fighting
    frames**, **0 T-junction cracks**, and **0 white sky pinholes** across all
    10 cockpit frames, with clean orange `Moire` gear digits, live rotating 2D
    speedo needle, and intact 3D tach needle.
  - `POR_911TurboS_14` (305): before has severe Z-fighting wiping out the
    digital gear digit across moving frames; after shows **0 Z-fighting
    frames**, **0 miter spikes**, and **0 sky pinholes** across all 21 cockpit
    frames, with the 3D red tach needle (`+0.07 mm` in front) sweeping cleanly
    in front.
  - `POR_918Spyder_14` (306): before shows speckled Z-fighting around the 69
    tilted tach LEDs; after shows **0 Z-fighting** and **0 sky pinholes**
    across all 15 cockpit frames with clean RPM LEDs.

## Solid fill colour and off-crop bounds (Part 6, #935, confirmed-static)

A scan of all 485 stock XAML pages found 626 tracks with exactly this
presentation-namespace tag and property path, with no plain
`ColorAnimation` or alternate spelling.

```xml
<ColorAnimationUsingKeyFrames Storyboard.TargetName="Fuel_08"
    Storyboard.TargetProperty="(Shape.Fill).(SolidColorBrush.Color)">
```

The path ends at the colour of the fill brush. Even an alpha change
cannot extend the shape beyond its geometry. Previously this track set
`anim_map[target]["other"]`, so an unrelated rectangle could prevent
`_animated_outside` from proving separation. Skip just this pair in
`_record_geom_anim`. A simultaneous width or transform track still
contributes its full envelope, and an unknown track still prevents culling
in either order. The 27 tint-effect tracks and two gradient-stop tracks
remain unsupported. `_page_context` still records the target, so
`_eval_rect` and `_eval_tach_rect` reject an intersecting animated fill.

### Finder and source captures

Replay `fh4_gauges.find` on the 367 stock cars with both XAML and selected
digital Gauges meshes. Use the cached UV triangles from the static-island
survey, the shipped UI swatches, capture where present and all DG fonts.
Comparing the complete serialized finder results (including array bytes)
against `e6d3d539` gives **64 → 68** panel cars. All 64 prior plans are
identical. The four additions use the existing 512 × 512 tach atlas and
authored `MaxRpm=8000`.

| Car | Solid fill tracks | Live islands / layers | Zero-RPM red samples within one byte |
| --- | ---: | ---: | --- |
| `FIA_695Abarth_16` | 1 | 9 / 24 | 623 / 623 at 640 × 360, 618 exact |
| `CHE_777_CorvetteFD_13` | 114 | 1 / 10 | 12,443 / 12,530 at 1280 × 720, 12,019 exact, max error 3 |
| `JEE_DebertiWrangler_13` | 114 | 1 / 10 | No shipped capture |
| `NIS_118_240SXFD_95` | 114 | 1 / 10 | No shipped capture |

For each accepted island, evaluate `_tach_island` at the capture scale.
All its live layers start at zero, so compare the base red channel to
`digitalGaugeCapture` at texel centres covered by the triangle union
(`_mask`), before BC3 compression. The Fiat's tenth light remains blocked
by the full rotation envelope of `Tach_Black`. Rotation bounds are
unchanged. The Holden `HOL_530_MalooFD_16` image with `Opacity="0.2"`
still needs a capture explanation before expanding that scope.

### Packed cars and DriverEye

Paired `fh4 fleet --host-free --jobs 1` builds in `out/before` and
`out/after` used the four rows above in order, then `MAZ_MX5_16`.
All ten runs of `port_car.run_lint` reported zero problems. VEHC kinds
0 and 2 are byte-identical throughout. Kind 1 grew by 282,624, 262,144,
266,240 and 266,240 bytes respectively. The Mazda's whole CHNK and all
six unzipped package members are byte-identical.

On ocean, `render_compare diff` with merge-plan IDs 304–308 reported
four changed and one unchanged (`out/rc/p6`). The four FH4 cars lack
FH1/FM4 reference caches, so region scoring was unavailable. Direct
1280 × 720 `car_render` comparisons with `entry="interior"`,
`physical=True` and `render_compare.cockpit_camera` changed 183, 519,
469 and 512 pixels, all on the shift lights, and zero on the Mazda.

### In-game check (confirmed-runtime)

Run the host-free packages on Wine + DXVK with `-Remote ocean`,
`-ProbeIds '304,305' -HoldMph '0,40,100,150' -ShotSeconds 3 -BurstShots 2`.
Compare `ocean-20261227-063758` against `ocean-20261227-064320`.

- Fiat 304, before `observe-16`, after `observe-20` and `observe-28`.
  Nine white dots go dark at rest, then light green, amber and red.
  The tenth stays white at the right end.
- Corvette 305, before `observe-70`, after `observe-59`, `observe-66`
  and `observe-71`. The white strip goes dark at rest, shows three lit
  points at the 100 mph hold and all ten at 150 mph.

Neither strip showed visible Z-fighting in the burst pairs. The probe
logs road speed, so these frames check live switching and visibility.
The RPM thresholds come from the XAML tracks.

## Swept rotation bounds (Part 7, #935, confirmed-static)

On `FIA_695Abarth_16`, the `Tach_Black` image is 210 × 210 with
`RenderTransformOrigin="1,0"`. Its base angle and first
`RotateTransform.Angle` key are −302.659°. The last key is −232.714°.
The old crop test let the far corner travel all 360° around the upper
right corner. The authored sweep covers only 69.945°.

### Separation proof

`_record_geom_anim` already takes the minimum and maximum of the numeric
keys over all storyboards for the target. Include the base angle as well,
since the element can start there. Sort the endpoints before reducing
angles modulo 360°. For example, 350° to 380° spans 30°, while 350° to
20° spans 330°. A fixed transform has a zero-length interval.

For each stroke-padded corner, subtract the unpadded element's pivot and
apply the two scale factors. For the resulting vector `(x,y)`, let
`r = hypot(x,y)` and `φ = atan2(y,x)`. At angle θ the offset is
`r (cos(φ + θ), sin(φ + θ))`. Each coordinate reaches its extrema at
the endpoints or where its derivative vanishes. Check each of the four
axis directions whose positive angular distance from the start is within
the sweep. At 360° or more the largest radius reaches all four axes.
The box of these extrema contains the entire rectangle at every angle
because the transformed rectangle is the convex hull of its corners.

For any fixed θ, each coordinate is affine in each of width, height,
scale X and scale Y separately, including the pivot terms proportional
to width and height. Taking extrema over the independent endpoint
combinations therefore covers simultaneous animations, even when some
combinations never occur. Add translation extrema last. Ancestor Canvas
offsets already contribute to the element position. Nonidentity parent
transforms, nested transform groups, matrices, nonzero transform centres
and unsupported animation tracks still block the separation proof.
The change only skips elements proven clear of the padded crop.

The 485-page scan found no `MatrixTransform` or named transform.
Reject named transforms too, since an animation can target them
directly and escape the owner's angle range. The three layouts
exercise different parts of the composition.

- Fiat `Tach_Black` reaches a minimum page Y of 72.703. The old full
  circle reached 70.015. The additional LED's half-scale crop ends
  at page Y = 72.
- Both Mustangs animate `Tach_Fill` from 0° to 5.059° about the lower
  left corner, with ScaleX from 1 to 9.195 and Y translation from −16
  to 0. Every scaled corner has nonnegative X offset and nonpositive
  Y offset, so rotation cannot raise it above the original top edge.
  The minimum page Y is 144 − 16 = 128.
- Holden `Mask_1` rotates from 0° to 89.83° and translates by up to
  614.465 in X and −85.715 in Y. Before translation the minimum Y is
  218.983. Even with the most negative translation, 133.268 clears the
  six LED crops, which end at or above page Y = 104.

### Finder replay

At `14d4cec4` and again at `d12e7c03`, run `fh4_gauges.find` on all 485 stock pages using the
static survey's selected UV triangles, stock archives and DG fonts.
118 pages have no selected digital mesh and return immediately.
Coverage rises from 68 to 71. Comparing protocol-5 pickles including the
array bytes, 67 existing plans match exactly. The Fiat gains the tenth
LED. All four differences use the existing tach path.

| Car | Islands before → after | Layers before → after | XAML MaxRpm |
| --- | ---: | ---: | ---: |
| `FIA_695Abarth_16` | 9 → 10 | 24 → 26 | 8000 |
| `FOR_25_MustangRTRFD_18` | 0 → 10 | 0 → 28 | 10000 |
| `FOR_88_MustangRTRFD_18` | 0 → 10 | 0 → 28 | 10000 |
| `HOL_530_MalooFD_16` | 0 → 6 | 0 → 16 | 8000 |

### Source capture cross-check

Repeat the Part 6 zero-RPM check at 640 × 360. The shipped captures
are single-channel red (swatch encoding 19). Neither Mustang ships one.
The Fiat matches at 687 of 693 texel centres exactly and all 693 within
one byte. The additional island accounts for 70 samples, 69 exact.

On the Holden, all six `Shift_Lights/OFF` images have `Opacity="0.2"`
over the black `Background_ShiftLights`. The authored result matches
0 of 1,062 samples within a byte (maximum error 150). The studio range
from Parts 5B and 5C, `round(16 + 219 * R / 255)`, gives 313 within a
byte (maximum 140). For a separate check on alignment, replay the six
Off swatches at full opacity with the same DX11 sampling and positions.
In studio range this gives 1,056 within a byte and all within two.
Substituting the On swatches gives only 61 within a byte. This confirms
registration but leaves the discrepancy between the capture and XAML
opacity open ([#935](https://github.com/xob0t/driversf-forza/issues/935#issuecomment-8114054204)).
The converter keeps the XAML opacity and applies no capture correction.

### Packed cars and offline DriverEye

Paired `fh4 fleet --host-free --jobs 1` builds on `ocean` at
`d12e7c03` used the table order above, then `MAZ_MX5_16`. All ten
packages passed lint. VEHC kinds 0 and 2 match throughout. Kind 1
changed by 0, +389,120, +389,120 and +303,104 bytes respectively.
The Mazda CHNK and all six unzipped package members match byte for byte.

`render_compare diff` on merge plans 304–308 reported four changed
and one unchanged. Region scores need reference caches unavailable
for these FH4 cars. Instead compare the packed interiors directly at
1280 × 720 with `car_render.load_scene`, `entry="interior"`,
`physical=True` and `render_compare.cockpit_camera`. Changes cover
26, 714, 787, 525 and 0 pixels respectively, all in the LED clusters.

The viewer shows base art. For a second offline check at XAML MaxRpm,
use the same rasterized fragments and evaluate the 512-square
`FORZA_Dashboard` shader on the tach material. Decode the inclusive
layer range from negative position W and interpolate the packed UV4.
Read the final opacity key and rectangles from the BC3 alpha rows,
sample the layers bilinearly and composite in shader order. The visible
range counts are 9 → 10, 0 → 10, 0 → 10 and 0 → 6. This checks the
packed end state. It does not test the game's RPM input or switching.

## Fixed `Dash` display admission (Part 8A, #935, confirmed-static)

### Bone and attachment census across all 759 stock player scenes

Across all 784 FH4 car archives (`759` player scenes via `build.fh4._player_scene`,
`485` with a single `UI/*.xaml` page, `0` errors), `kind == "Dash"` carries
`245` driver-view `digitalgauge` / `digitalgauge_clearcoat` draws across `222`
cars:

- **`217` rigid chassis-root draws**: `section == "interior"`, `bone == "root"`
  (all ancestors strictly in `{"root", "<root>"}`), `skinning_elements_count == 0`,
  `morph_weights_count == 0`, `detached_dash == False`, `door_origin is None`,
  `dial_needle == False`, `deferred == False`, zero animation-clip or active-aero
  bone tracks.
- **`28` non-root / moving draws (strictly excluded)**:
  - `22` `part == "steeringwheel"` draws (`section == "steering_wheel"`,
    `bone == "boneSteeringWheelSpindle"`), including `10` XAML cars whose
    rotating steering-wheel shift LEDs would otherwise match `fh4_gauges.find`
    (`FER_458Speciale_15`, `FER_488Pista_19`, `FER_Enzo_02`, `FER_F12_13`,
    `FER_F12tdf_15`, `FER_F430Scuderia_07`, `FER_FXX_05`, `MAS_MC12Corsa_06`,
    `ULT_EvolutionCoupe_15`, `VW_94_IDR_18`);
  - `2` `section == "interior"` draws bound to `boneSteeringWheelSpindle`
    (`RAE_Tachyon_19` `nav_a_LODS0` and `VW_94_IDR_18` `gaugeCluster_a_LODS0`);
  - `1` `section == "interior"` draw bound to animated Forzavista child bone
    `boneStorage_002` under `boneSteeringWheelSpindle` (`BMW_Z8Bond_99`
    `steeringWheelCustomButtons_a_LODS0`, clips `storage_open` / `storage_close`);
  - `3` `section == "interior"` draws bound to needle bones (`CHE_CamaroIROCZ_90`
    `oilTemp` / `temp` / `voltage` on `boneoilTemps` / `bonetemps` / `bonevoltage`).

Note: `CAT_R500_13` and `CAT_R500_HE_13` author their pod under singular
`kind == "Gauge"` (`materials.py` `PART_TYPES` maps only `"gauges"`), which stays
outside Part 8A.

### Derived admission rule (`convert/fh4/parts.py`)

DSF digital display quads live in the chassis-fixed cockpit frame (`interior`).
`_fixed_dash_display(model, mesh, name)` in `src/dsfforza/convert/fh4/parts.py`
admits a `Dash` driver draw with `digitalgauge` / `digitalgauge_clearcoat` only
when `name == "interior"`, `mesh.skinning_elements_count == 0`,
`mesh.morph_weights_count == 0`, `0 <= mesh.bone_index < len(bones)`, and
`bones[mesh.bone_index].name == "root"` (matching `selection._fixed_instrument_cover`),
after existing `detached_dash` and dial-needle (`part in inputs and part in pivots`)
skips and with final guard `section == "interior" and origin is None`. Existing
`kind == "Gauges"` handling is unchanged.

### 485-XAML `read_parts` replay (`c2f06afe` before vs after)

Replaying `fh4.parts.read_parts` + `fh4_gauges.find` across all `485` XAML
player cars (`0` errors) against the post-`#1258` base (`c2f06afe`) grows live
digital-panel coverage from **`77` → `116`** cars (**`+39` NEW**,
**`+3` UPGRADED**, `74` unchanged byte-for-byte, **`42` total changed**, `0`
regressions, `0` `steering_wheel` or non-root meshes admitted; pre-`#1258` at
`c7027f0d` the same change was `71` → `101`, `+30` NEW / `+3` UPGRADED, with
`#1258`'s `Horizon_A` fallback, transparent-canvas init, and non-DSF text
skipping unlocking `9` additional `Dash` cars):

- **39 NEW cars**:
  - `21` live tach shift-LED cars: `AC_Class10_15`, `AC_Class10_HE_15`,
    `ARI_Atom_13`, `ARI_Nomad_16`, `AST_VulcanAMRPro_19`, `AST_Vulcan_HE_16`,
    `ast_vulcan_16`, `FOR_FocusRSRXG10_16`, `FOR_FocusRSRXWP_16`,
    `FOR_FocusRSRX_16`, `HON_CivicGRC_H4_16`, `KOE_CCGT_08`,
    `LAM_SestoElemento_11`, `LOT_3Eleven_16`, `MER_E63AMG_13`,
    `NIS_777_240SXFD_97`, `PEU_207Super2000_07`, `SUB_199_WRXSTIVT15rWP_16`,
    `SUB_199_WRXSTIVT15r_16`, `VUH_05_17`, `rad_rxc_15`;
  - `7` live `AnalogGear` cars: `DOD_Durango_18`, `FOR_MustangRTRSpec5_18`,
    `LAM_Urus_12`, `MER_C63AMGCoupe_16`, `MER_G63AMG6x6_14`, `MER_G65AMG_13`,
    `MER_XClass_18`;
  - `4` live `Horizon_A` speed-digits cars: `MIN_JCWGP_13` (`mph`),
    `MIN_JohnCooperWorks_09` (`mph`), `VW_SciroccoR_11` (`kmh`),
    `VW_TouaregR50_08` (`kmh`);
  - `2` live `DG4_PF_Ronda_Seven` gear cars: `AST_One77_10`, `AST_Vanquish_13`;
  - `1` live `DG2_LCD` gear car: `FER_Enzo_02` (its rotating steering-wheel
    shift LEDs remain excluded);
  - `1` live `DG2_LCD` speed-digits car: `SUB_BRZ_13` (`mph`, 3 digit slots);
  - `1` live `Horizon_A` gear car: `BMW_X5M_11`;
  - `1` live `Moire` gear car: `TOY_LandCruiserArctic_16`;
  - `1` static markings car: `BMW_1M_11` (`Text_Static_Temp`, `°C` unit label,
    no preprinted reading).
- **3 UPGRADED dual `Gauges` + `Dash` cars** (all `42 / 42` changed cars pass
  4×4 BC3 block disjointness and 0 cross-cell gear bleed):
  - `DOD_43_ViperFD_06`: `DG2_LCD` gear (`Gauges`) → `DG2_LCD` gear + `10`
    tach LED islands / `26` layers (`Dash/gaugePod`, 0 page-bbox overlap);
  - `NIS_R390_98`: `2` tach LED islands (`Gauges`) → `2` tach LED islands +
    `DG2_LCD` live gear (`Dash/gaugePod`, 0 page-bbox overlap);
  - `MIN_JCWBuggy_18`: `10` tach LED islands / `10` layers (`Gauges` cluster)
    → `28` islands / `23` layers adding `2` physically separate `Dash/dashPadCustom`
    shift bars (`8` upper-dash LEDs at `z ≈ -0.80 m` and `10` center-dash LEDs
    at `x ≈ 0.0 m`) sharing the same XAML canvas shift-light crops cleanly.

### Paired `fh4 fleet --host-free` builds, `render_compare diff`, and DriverEye verification

Matched before (`c7027f0d`) vs after builds of 6 changed cars (`FER_Enzo_02`,
`SUB_BRZ_13`, `FOR_MustangRTRSpec5_18`, `DOD_43_ViperFD_06`, `NIS_R390_98`,
`MIN_JCWBuggy_18`) and 2 unchanged controls (`FER_FXX_05` excluded
steering-wheel LED car, `MAZ_MX5_16` existing `Gauges` car) merged to spool IDs
`304..311`, plus paired post-rebase (`c2f06afe` vs `67c9ace7`) host-free builds
of 2 of the 9 `#1258` + Part 8A cars (`VW_SciroccoR_11` and
`MER_C63AMGCoupe_16`):

- `port_car.run_lint`: `0 problem(s)` on all `20 / 20` builds (`10` before + `10` after).
- VEHC byte-identity: kinds `0` and `2` are `100%` byte-identical on all `10` cars;
  both controls (`FER_FXX_05` and `MAZ_MX5_16`) are `100%` byte-identical across
  all `.dsfcar` members and all 3 VEHC kinds (`0 px` DriverEye diff).
- `render_compare diff`: `6 changed, 2 unchanged` (`FER_FXX_05` and `MAZ_MX5_16`
  unchanged; FH4 cars lack FM4/FH1 reference caches).
- Offline `1280 × 720` DriverEye interior renders (`car_render.load_scene`,
  `entry="interior"`, `physical=True`, `render_compare.cockpit_camera`):
  note on `FOR_MustangRTRSpec5_18`, the pre-existing steering-wheel rim occludes
  `358 / 362` projected gear pixels at the rest DriverEye camera (unchanged
  from parent).

| Spool ID | Car | Delta | VEHC kind 1 delta | Changed DriverEye px |
| ---: | --- | --- | ---: | ---: |
| 304 | `FER_Enzo_02` | NEW `DG2_LCD` live gear (SW LEDs excluded) | `+274,432 B` | `269` |
| 305 | `SUB_BRZ_13` | NEW `DG2_LCD` live speed (`mph`) | `+278,528 B` | `733` |
| 306 | `FOR_MustangRTRSpec5_18` | NEW `AnalogGear` live gear (rim-occluded at rest) | `+266,240 B` | `606` |
| 307 | `DOD_43_ViperFD_06` | UPGRADED `DG2_LCD` gear + `10` tach LEDs | `+57,344 B` | `1,693` |
| 308 | `NIS_R390_98` | UPGRADED `2` tach LEDs + `DG2_LCD` gear | `+0 B` | `267` |
| 309 | `MIN_JCWBuggy_18` | UPGRADED `10 -> 28` tach LEDs (`+2` Dash bars) | `+57,344 B` | `346` |
| 310 | `FER_FXX_05` | CONTROL (excluded steering-wheel LEDs) | `+0 B` (identical) | `0` |
| 311 | `MAZ_MX5_16` | CONTROL (existing `Gauges` static + gear) | `+0 B` (identical) | `0` |
| 1 | `VW_SciroccoR_11` | NEW `Horizon_A` live speed (`kmh`, post-`#1258`) | `+274,432 B` | `3,755` |
| 1 | `MER_C63AMGCoupe_16` | NEW `AnalogGear` live gear (post-`#1258`) | `+266,240 B` | `5,106` |

## Tight-sliced `Gear`/`AnalogGear`, composite single UV islands, curved per-triangle UV slicing, and local swept-disk needle planarity (Part 9A-1, #935, confirmed-static)

`convert.fh4_gauges` generalizes UV island slicing and composition on the
512 × 512 Volt / `FORZA_Dashboard` atlas without changing atlas dimensions
or shader ABI, lifting post-rebase production `read_parts` coverage across
all 485 FH4 XAML cars from **116 -> 132** (**+16 new cars**, **+7 upgraded
cars**, **109 unchanged byte-identical**, **0 lost**, **0 atlas overlaps**)
and `Gauges`-only coverage from **77 -> 88** (**+11 new**, **+6 upgraded**,
**0 lost**).

### Derived rules (zero fitting)

1. **Full-line-arrangement per-triangle 5D barycentric UV slicing
   (`geometry.py`: `_slice_tris_into_cutouts`, `_split_poly_by_line`,
   `_unique_cutout_lines`)**:
   - Clips each 3D triangle individually in exact 5D `(u, v, X, Y, Z)`
     barycentric coordinates against the deduplicated set of all cutout
     boundary lines `(a, b, c)` (axis-aligned rectangles for tight
     `Gear`/`AnalogGear` cutouts and slanted parallelograms for `Speed`
     digit columns). Because every triangle is split by the same global line
     arrangement, shared edges across adjacent regions split at identical 3D
     points with zero T-junctions and exact 3D surface interpolation even on
     curved meshes.
   - Rejects the island cleanly (`return None`) if any non-zero-3D-area face
     is UV-degenerate, guaranteeing both 100% 3D area conservation and zero
     unmatched T-junctions along shared edges.
   - Removes the unnecessary global `_is_planar_3d(pos3_all)` gate on
     UV-sliced `Speed` / `Gear` / `AnalogGear` quads, immediately fixing
     `AUD_S1_15` (`Gauges`) and `VW_TouaregR50_08` (`Dash`) curved digital
     speedometers (`speed_3d: False -> True`).
2. **Tight-sliced `Gear` and `AnalogGear` UV cutouts (`digits.py`,
   `canvas.py`)**:
   - Instead of replicating an entire tall UV island 7× vertically
     (`H_cell <= 64 px`), cuts only the tight glyph / animated diff bbox
     (`±1 / scale` bilinear guard) onto `GEAR (6, 0)` while leaving the
     untouched complement on `STATIC (5, 0)` (or `FORZA_Dashboard` base when
     paired with `TachOp`).
   - Enforces strict 4 × 4 BC3 block disjointness (`_pad_box_bc3`, `0`
     cross-cell bleed) against all coexisting cutouts, all occupied backing
     tiles (strip columns must stay strictly right of `max(ox1)` across
     `occupied`), and non-DSF skipped texts (`_check_skipped_texts_clear`;
     for `AnalogGear`, restricts skipped text checks to texts entering the
     tile's `box_n` under actual font Y-bounds so distant non-DSF labels like
     `MER_C63AMG_12`'s `Text_Clock` do not spuriously block the cutout).
   - Unlocks tall single-gear islands (`AUD_R8Plus_13`, `BEN_TurboR_92`,
     `BMW_Z4_11`, `INF_Q50ER_14`, `MER_AMGGTR_17`, `MER_AMGGTR_RETAIL_17`,
     `MER_AMGGT_15`, `MER_C63AMG_12`, `POR_MacanTurbo_19`).
3. **Composite multi-feature single UV islands (`canvas.py`, `digits.py`,
   `needle.py`, `tach.py`, `__init__.py`)**:
   - Evaluates all live features on a shared backing crop in one pass
     (`_eval_composite_backing_nontach` / `_eval_composite_backing_tach`),
     tracking painter Z-order (`z_seq`) and enforcing strict pairwise
     disjointness (`_check_composite_disjointness`):
     - Establishes baseline standalone shift-light LED coverage before
       packing optional non-tach composites (`_find_islands`), retrying
       composites at `0.5×` or dropping them if they would otherwise reduce
       LED coverage (`_tach_group_preserves`).
     - `Gear` / `AnalogGear` + `Speed` on one island (`AUD_RS6_15`,
       `AUD_RS7_13`, `MER_SL65AMG_09`, `MER_SL65AMG_HE_09`, `MER_Unimog_17`,
       `POR_Panamera_17`, `SUB_WRXSTI_15`, `ben_bentayga_16`); running
       non-tach composite packing before `speed_needle` packing reserves
       right-side columns so `POR_Panamera_17`'s `AnalogSpeed` needle scales
       cleanly to `0.5×` and all three features (`AnalogSpeed` needle +
       `Moire` Gear + `Moire` Speed) fit on one 512 × 512 atlas.
     - `Speed` + `AnalogSpeed` 2D needle on one island (`FER_F142_10`,
       `FER_F151_11`, `fer_488gtb_16`): because DSF's `+2.5 mm` lifted 2D
       needle sweeps in front of the dial, a live feature painted *before*
       the needle in XAML Z-order reproduces exact XAML painter's order
       (`_check_needle_z_clear`); any live feature painted *after* the needle
       must remain strictly clear of the needle's swept annulus
       (`_box_clear_of_annulus`, still allowing digits inside a hollow center
       ring). Post-needle static overlays track painted alpha independently
       of backing RGB (`post_needle_painted` in `canvas.py`, dual `(0, 255)`
       sentinel buffers in `_tach_static_post_needle_clear`), so any
       post-needle cover matching the dial colour still fails closed.
     - `AnalogGear` / `AnalogSpeed` / `Tach` 2D needle + `TachOp` (`tach.py`
       composite mode, with `allow_empty_live=True` for corner-invisible
       `TachOp` ops on `Gauges`-only `MER_E63AMG_13`).
4. **Swept-disk local needle planarity and border-clamped BC3 crops
   (`geometry.py`, `needle.py`)**:
   - `_needle_plane` checks full-island planarity first (preserving exact
     byte-for-byte parity on globally planar dials like `FER_F12_13`) and,
     when outer rim/bezel vertices bend out of plane, narrows `_is_planar_3d`
     and the `<= 0.1 mm` UV→3D affine residual check to triangles
     intersecting the needle's swept disk (`_tris_intersecting_disk`). Note:
     `POR_992_19`'s needle island reaches `y = 724.409` (`> 720`) and
     currently fails the OOB UV guard in `needle.py:395-396` before reaching
     the local plane fallback.
   - `_clamped_bc3_crop` + `_pad_clamped_rgb` clamp `render_s` to
     `[0, _PAGE * scale]` and edge-pad (`mode="edge"`, matching DX11
     `CLAMP`), unblocking `FER_488Pista_19`'s right-edge `AnalogSpeed`
     needle (`hi_x = 1279.43`, BC3 pad `644 > 640` at `0.5×`).
5. **`.with_suffix(".swatchbin")` image resolution (`__init__.py`)**:
   - Replaces `.removesuffix(".png")` with
     `PurePosixPath(path).with_suffix(".swatchbin")` so `.jpg` XAML image
     references (`CAD_ATSV_16_DGResources.jpg`) resolve without `KeyError`.

### 485-XAML roster replay and capture verification (Part 9A-1)

#### Post-rebase production `read_parts` (`4b73cd18` vs Part 9A-1)

Full replay across all 485 FH4 XAML archives (`470` with selected stock
`Gauges` + fixed `Dash` meshes via `fh4.parts.read_parts`, `0` errors):

- **Coverage**: **116 -> 132** panel cars (**+16 new**, **+7 upgraded**
  [`5` atlas/feature upgrades + `2` curved-mesh `speed_3d: False -> True`
  upgrades], **109 unchanged byte-identical**, **0 lost**, **0 atlas
  overlaps**):
  - `static`: `4 -> 4`, `gear`: `57 -> 74 (+17)`, `speed` 3D-working:
    `16 -> 29 (+13)`, `speed_needle` 3D-working: `5 -> 9 (+4)`,
    `tach_needle`: `0 -> 0`, `tach`: `45 -> 45`.
- **16 newly unlocked cars** (10 `Gauges` + 6 post-Part-8A `Dash`):
  - **6 `Dash` cars**:
    - `AUD_RS6_15` (`Horizon_A` tight gear `1.0×` `20w@492` + `Horizon_A`
      km/h speed `0.5×`)
    - `AUD_RS7_13` (`Horizon_A` tight gear `1.0×` `20w@492` + `Horizon_A`
      km/h speed `0.5×`)
    - `MER_AMGGTR_17`, `MER_AMGGTR_RETAIL_17` (`AnalogGear` tight `1.0×`,
      `176w@336`)
    - `MER_AMGGT_15` (`AnalogGear` tight `1.0×`, `176w@336`)
    - `SUB_WRXSTI_15` (`Moire` tight gear `1.0×` `56w@456` + `Moire` mph
      speed `1.0× / 0.5×`)
  - **10 `Gauges` cars**:
    - `AUD_R8Plus_13` (`DG4_PF_Ronda_Seven` tight gear, `1.0×`, `20w@492`)
    - `BEN_TurboR_92` (`AnalogGear` tight, `1.0×`, `132w@380`; capture check
      `7,020/7,020` w1, max err `1`)
    - `BMW_Z4_11` (`Horizon_A` tight gear, `1.0×`, `40w@472`; backing capture
      `5,096/5,096` w1)
    - `INF_Q50ER_14` (`AnalogGear` tight, `1.0×`, `44w@468`)
    - `MER_C63AMG_12` (`AnalogGear` tight, `0.5×`, `144w@368`; capture check
      `5,291/5,291` w1, max err `1`)
    - `MER_SL65AMG_09`, `MER_SL65AMG_HE_09` (`Horizon_A` tight gear `24w@488`
      + `Horizon_A` km/h speed on one island)
    - `MER_Unimog_17` (`Horizon_A` tight gear `48w@464` + `Horizon_A` km/h
      speed on one island; studio backing capture `29,977/30,704`)
    - `POR_MacanTurbo_19` (`DG5_QuartzMS` tight gear, `0.5×`, `36w@476`; studio
      capture `1,530/1,530` w1, max err `1`)
    - `ben_bentayga_16` (`AnalogGear` tight `28w@484` + `Horizon_A` km/h speed
      `0.5×` on one island; backing capture `82,167/82,256`)
- **7 upgraded existing cars**:
  - `AUD_S1_15` (`Gauges`) & `VW_TouaregR50_08` (`Dash`): curved `Horizon_A`
    km/h speed (`speed_3d: False -> True`)
  - `FER_488Pista_19`: adds `AnalogSpeed` needle (`0.5×`, border-clamped crop)
    alongside existing `Moire` gear
  - `FER_F142_10`, `FER_F151_11`, `fer_488gtb_16`: add `Horizon_A` km/h speed
    + `AnalogSpeed` 2D needle (`1.0×`) on one composite island alongside
    existing `Moire` gear (capture backing median error `0`)
  - `POR_Panamera_17`: adds `Moire` tight gear (`28w@484`) + `Moire` km/h
    speed on island 2 alongside `0.5×` `AnalogSpeed` needle on island 1
- Note on `MER_E63AMG_13`: in `Gauges`-only replay (`481f144e`), Part 9A-1
  unlocked its `Gauges` `AnalogGear` display (`77 -> 88`, `+11` new, `+6`
  upgraded, `0` lost); in post-Part-8A production `read_parts`, `MER_E63AMG_13`
  is unchanged (`0 px` delta) because its 16-layer `Dash` shift-LED panel
  already wins.

### Paired 8-car post-rebase `fh4 fleet --host-free` builds and `render_compare diff`

Matched 8-car paired builds on `ocean` (`4b73cd18` before vs Part 9A-1 after)
covering 6 newly unlocked/upgraded cars (`AUD_R8Plus_13`, `MER_SL65AMG_09`,
`FER_F142_10`, `POR_Panamera_17`, `ben_bentayga_16`, and newly unlocked
post-Part-8A `Dash` car `MER_AMGGTR_17`) plus 2 untouched controls
(`MAZ_MX5_16`, `FER_F12_13`):

- `port_car.run_lint`: `0` new lint problems across all 16 builds (pre-existing
  exterior `kind 0`/`kind 2` `lamp optics` findings on `AUD_R8Plus_13`,
  `POR_Panamera_17`, `ben_bentayga_16`, `MER_AMGGTR_17`, and `MAZ_MX5_16` are
  byte-identical before vs after).
- VEHC kind `0 / 1 / 2` and `.dsfcar` member audit:
  - Both untouched controls (`MAZ_MX5_16` and `FER_F12_13`) are **100%
    byte-identical** across all 6 `.dsfcar` members and all 3 VEHC kinds
    (`0` DriverEye changed pixels).
  - Newly unlocked cars (`AUD_R8Plus_13`, `MER_SL65AMG_09`,
    `ben_bentayga_16`, `MER_AMGGTR_17`): VEHC kinds `0` and `2` are
    byte-identical; only VEHC kind `1` changes (`+266,240 B` to
    `+270,336 B`).
  - Upgrades (`FER_F142_10`, `POR_Panamera_17`): VEHC kind `2` is
    byte-identical; `FER_F142_10` changes kind `0` by `+0 B` (expected
    `UPVH`/`VO3D` gauge calibration) and kind `1` by `+24,576 B`;
    `POR_Panamera_17` leaves kind `0` byte-identical and changes kind `1` by
    `+20,480 B` (both reusing the existing 512 × 512 digital atlas).
- `render_compare diff` (merge plan IDs 304–311): **`6 changed (0 drawn
  differently, 1 alike), 2 unchanged`** (`MER_SL65AMG_09`: `19.583 ->
  19.583`; the other 5 changed FH4 cars lack FM4/FH1 reference caches).
- Offline 1280 × 720 physical `DAY` DriverEye cockpit renders:
  `AUD_R8Plus_13` `2,646 px`, `MER_SL65AMG_09` `624 px`, `FER_F142_10`
  `6,731 px`, `POR_Panamera_17` `3,693 px`, `ben_bentayga_16` `6,778 px`,
  `MER_AMGGTR_17` `6,689 px`, `MAZ_MX5_16` `0 px`, `FER_F12_13` `0 px`.

## Parameterized multi-size atlas packing (Part 9A-2, #935, confirmed-static)

`convert.fh4_gauges` parameterizes atlas coordinates, cell layouts, and 2D
packing across `(atlas_w, atlas_h)` instead of hardcoding `512 × 512`, using
all four compiled/shipped shader and atlas tiers already wired in
`interior.py`, `dash_shader.py`, and `dsfcar.py` (with zero edits outside
`fh4_gauges/`).

### Derived tier geometry and escalation rules (zero fitting)

Every dimension, pitch limit, and shader constraint comes directly from DSF's
Volt shader (`GPCH 163`), `FORZA_Dashboard` (`v1`, `512 × 512` square),
`FORZA_Dashboard2K` (`v2`, `2048 × 2048` square), and FH4's `.vfont` DXBC
shader (`PS 0x56c9970`):

1. **Separate `(u / atlas_w, v / atlas_h)` normalization and derived cell
   height limits (`resources.py`, `digits.py`, `geometry.py`, `needle.py`)**:
   - `GPCH 163` and `digital_dash.dxt5_dds(w, h, rgba)` support arbitrary
     power-of-two (including non-square `1024 × 512`) textures with normalized
     `(u / atlas_w, v / atlas_h + g_fDigiData[ch])` whenever `tracks` is empty
     (no custom dash-shader capability required).
   - Gear cell height limit at DSF's `1 / 7` pitch (`_gear_max_cell_px`):
     `((atlas_h // 7) // 4 - 2) * 4` = **`64 px`** (`512`), **`136 px`**
     (`1024`), **`284 px`** (`2048`) — preserving 1 BC3 block for phase and
     1 block for `±1` bilinear padding across all 7 states.
   - Speed cell ink limit at DSF's `DIGIT_PITCH = 23 / 256`
     (`_speed_max_ink_px`): `floor(DIGIT_PITCH * atlas_h / 4) * 4 - 5` =
     **`39 px`** (`512`), **`87 px`** (`1024`), **`179 px`** (`2048`). At
     `atlas_h in (1024, 2048)`, `23/256 * atlas_h` is an exact multiple of 4
     BC3 rows (`92 px` and `184 px`).
   - `_speed_slot_glyphs_fit` checks the exact `d >= 0` glyph interior contour
     (`_glyph_contour_xy`, matching `PS 0x56c9970`'s `0.5 px` AA falloff)
     instead of raw `d < 0` exterior AA skirt triangle vertices, which extend
     `> 2 px` outside ink on large `1.0×` native digits (`RAM_RebelTRX_17`,
     `TOY_GT86_13`, `MCL_650SSpider_14`, `FER_F12_13`).
2. **2D obstacle-aware BC3 shelf packing for `FORZA_Dashboard2K` (`tach.py`)**:
   - `FORZA_Dashboard` (`512 × 512`) and `FORZA_Dashboard2K` (`2048 × 2048`)
     are square-only shaders (`atlas_w == atlas_h and atlas_w in (512, 2048)`).
   - On `2048 × 2048`, control rows occupy `[0, 512) × [0, 4 * ceil(N / 2))`
     in the alpha channel (`<= 512 × 256`), leaving `x in [512, 2048)` free
     beside the control rows. `_pack_rects_2d` packs BC3-aligned tach layer
     and composite base rectangles around both the control-row obstacle and
     occupied non-tach boxes while preserving `_shelf_pack_rects` on
     `512 × 512` for exact byte-identity.
   - `fh4_gauges` passes `filter_cells={}` (so `pos.w = 4096` / `i.track.x =
     -4096`), bypassing the Dashboard2K 4 × 4 `o.bounds` clamp branch without
     altering multi-island `STATIC` or 1-px-margin speed cells.
3. **Deterministic native-fit tier escalation (`__init__.py`)**:
   - Always runs `512 × 512` first; cars already fitting `512 × 512` at
     `1.0×` native scale with no missed features exit immediately and remain
     **100% byte-identical**.
   - Escalation ladders (accepting a larger tier only when
     `_result_strictly_better` confirms strictly more features or strictly
     higher native resolution with zero feature or LED regressions):
     - Volt (no tracks): `512 × 512` (`256 KiB`) → `1024 × 512` (`512 KiB`) →
       `1024 × 1024` (`1.0 MiB`) → `2048 × 2048` (`4.0 MiB`); if the page has
       a `TachPlan` that failed to fit on `512 × 512`, `2048 × 2048` also
       evaluates `FORZA_Dashboard2K` (unlocking `FER_F12_13` / `FER_F12tdf_15`'s
       `1256 × 164` passenger display).
     - `FORZA_Dashboard` (tracks present on `512 × 512`): `512 × 512` →
       `2048 × 2048` (`FORZA_Dashboard2K`, `4.0 MiB`, square-only).
   - On taller tiers (`atlas_h >= 1024`), whole-island gears that still drop
     below `1.0×` (`h_nat > 136 px`) are deferred so tight-slicing can place
     them at `1.0×` on `1024 × 1024` (`1.0 MiB`) instead of escalating to
     `2048 × 2048` (`4.0 MiB`), while keeping all `<= 136 px` whole-island
     `1.0×` gears unsliced and `512 × 512` byte-identical.

### 485-XAML roster replay (Part 9A-2)

Full replay across all 485 single-XAML FH4 archives (`976b1692` before vs
Part 9A-2 after, `0` errors, `0` BC3 4 × 4 block overlaps, `0` cross-cell
gear/speed bleed, `0` lost shift-light LED islands/layers):

- **Coverage**: **132 -> 133** panel cars (**+1 new**: `RAM_RebelTRX_17` on
  `1024 × 1024` Volt at `1.0×` native `comp + gear + speed`; **0 lost**).
- **Byte-identical `512 × 512`**: **62 / 132** (`40` `FORZA_Dashboard` + `22`
  Volt); **`0` changed while staying `512 × 512`**.
- **Escalated to larger tier**: **70 cars** (every car strictly improved):
  - `1024 × 512` Volt (`512 KiB`): **4** (`ARM_GurkhaFF_14`,
    `FOR_RangerRaptor_19`, `POR_Panamera_17`, `VW_TouaregR50_08`).
  - `1024 × 1024` Volt (`1.0 MiB`): **58** (`57` upgraded + `1` new
    `RAM_RebelTRX_17`), upgrading `0.5×` / analytical-scale gears, speed
    digits, needles, and composites to `1.0×` native (including
    `BEN_TurboR_92`, `DOD_Durango_18`, `FER_458Speciale_15`,
    `FER_488Pista_19`, `INF_Q50ER_14`, `MCL_650SSpider_14`,
    `MER_AMGGTR_17`, `MER_AMGGT_15`, `MER_C63AMG_12`, `MER_XClass_18`,
    `TOY_GT86_13`, `ben_bentayga_16`, `por_caymangt4_16`, etc.).
  - `2048 × 2048` Volt (`4.0 MiB`): **2** (`MER_C63AMGCoupe_16` `0.093 → 1.0`,
    `SUB_BRZ_13` `0.339 → 1.0`).
  - `2048 × 2048` `FORZA_Dashboard2K` (`4.0 MiB`): **7** (`FER_F12_13`,
    `FER_F12tdf_15`, `FOR_FiestaSTRX43_15`, `HON_CivicTypeR_07`,
    `JEE_DebertiWrangler_13`, `MER_E63AMG_13`, `NIS_118_240SXFD_95`),
    unlocking `FER_F12_13` / `FER_F12tdf_15`'s `1256 × 164` passenger display
    (`20` live RPM layers + live `Moire` gear + live `Moire` speed at `1.0×`)
    and `MER_E63AMG_13`'s `Gauges` `AnalogGear` display at `1.0×` alongside
    its `1.0×` 16 shift-light LEDs.

### Paired 7-car `fh4 fleet --host-free` builds and `render_compare diff`

Matched 7-car paired builds on `ocean` (`976b1692` before vs Part 9A-2 after)
covering 1 new unlock (`RAM_RebelTRX_17`), 4 tier upgrades
(`POR_Panamera_17` `1024 × 512` Volt, `ben_bentayga_16` `1024 × 1024` Volt,
`MER_E63AMG_13` `2048 × 2048` `FORZA_Dashboard2K`, `FER_F12_13` Volt →
`2048 × 2048` `FORZA_Dashboard2K`), and 2 untouched `512 × 512` controls
(`FER_575_02` Volt, `FIA_695Abarth_16` `FORZA_Dashboard`):

- `port_car.run_lint`: **`14 / 14` pass (`0` new lint failures; all before/after
  outputs identical)**.
- `.dsfcar`, VEHC kind `0 / 1 / 2`, and `car.json` `requires` audit:
  - Both untouched controls (`FER_575_02`, `FIA_695Abarth_16`) are **100%
    byte-identical** across all 6 `.dsfcar` members and all 3 VEHC kinds
    (`0` DriverEye changed pixels).
  - All 5 upgraded/unlocked cars leave VEHC kinds `0` and `2` byte-identical
    and modify only VEHC kind `1` (`RAM_RebelTRX_17` `+1,060,864 B`,
    `POR_Panamera_17` `+262,144 B`, `ben_bentayga_16` `+786,432 B`,
    `MER_E63AMG_13` `+3,932,160 B`, `FER_F12_13` `+3,940,352 B`).
  - Capabilities: `MER_E63AMG_13` upgrades `archive.dash_shaders_v1` →
    `archive.dash_shaders_v2`, `FER_F12_13` adds `archive.dash_shaders_v2`,
    and Volt tiers (`1024 × 512` / `1024 × 1024`) require no dash-shader
    capability.
- `render_compare diff` (merge plan IDs `304–310`): **`5 changed (0 drawn
  differently, 0 alike), 2 unchanged`**.
- Offline 1280 × 720 physical `DAY` DriverEye cockpit renders:
  `RAM_RebelTRX_17` `6,841 px`, `POR_Panamera_17` `2,119 px`,
  `ben_bentayga_16` `4,197 px`, `MER_E63AMG_13` `3,481 px`, `FER_F12_13`
  `1,772 px` (driver) + `1,995 px` (passenger display), `FER_575_02` `0 px`,
  `FIA_695Abarth_16` `0 px`.

## Zero-fit XAML/WPF features: hidden `<Canvas>` skip, inset `Rectangle.Stroke`, static `Canvas.RenderTransform`, and affine `<Image>` (Part 9C / Next-Wave Rank 1, #935, confirmed-static)

`convert.fh4_gauges` implements four exact, parameter-free WPF/NoesisGUI and
DX11 rendering features (`geometry.py`, `resources.py`, `canvas.py`, `tach.py`,
`digits.py`) without altering any shader ABI, lifting 485-page FH4 digital
instrument cluster coverage from **135 -> 146** (**+11 new**, **+3 upgraded**,
**132 / 132 unchanged byte-identical**, **0 regressions**, **0 BC3 atlas
overlaps**).

### Derived rules and capture verification (zero fitting)

1. **Un-targeted `Visibility="Hidden"` / `"Collapsed"` `<Canvas>` subtree
   skip (`canvas.py`, `tach.py`)**:
   - In WPF/NoesisGUI, hiding a parent `Canvas` suppresses its entire subtree
     regardless of child `Visibility`. When a `<Canvas>` has static
     `Visibility in {"Hidden", "Collapsed"}`, is not in `startup_visible`, and
     is not targeted by any storyboard (`name not in st.all_targets`), the
     entire subtree is skipped during extraction and rendering (unlocking
     `BMW_98_325iFD_89`, `BMW_M3GTS_10`, `BMW_M5_09` where hidden alternate /
     debug canvases previously blocked live elements). Targeted or
     `startup_visible` canvases are never skipped.
2. **Confirmed-static inset `Rectangle.Stroke` (`resources.py`, `canvas.py`,
   `tach.py`)**:
   - Across all 485 FH4 XAMLs, zero `<Rectangle>` elements use
     `StrokeDashArray` or non-miter `StrokeLineJoin`. Disassembly/capture
     verification confirms `ForzaHorizon4.exe` draws `<Rectangle>` inset
     strokes in two passes using VS `0x5a688c0` mitered edge-distance AA
     (`min(cov_x, cov_y)`):
     1. `Fill` over `[t/2, W - t/2] × [t/2, H - t/2]` at `op`;
     2. `Stroke` over `outer([0, W] × [0, H]) - inner([t, W - t] × [t, H - t])`
        at `op` (`StrokeThickness="0"` or `Stroke` absent draws fill only).
   - Verified **530 / 530 pixels within 1 byte** across 5 FH4
     `digitalGaugeCapture.swatchbin` captures:
     - `MER_SLSAMG_11` (`Stroke="White" StrokeThickness="2"`, no Fill,
       640 × 360): **240 / 240 w1** (max err 1);
     - `VW_GolfR_10` (`Background_Grey`, 1280 × 720): exact 1-px black border
       at rows `0 / 719` and cols `0 / 1279`, interior `78`;
     - `VW_GolfR_14` (`Background_Grey` 640 × 360: **100 / 100 w1**;
       `Background_MFD` 640 × 360: **36 / 36 w1**, exact `10` at `(264, 74)`);
     - `FER_F50_95` (`Background15` `Op=1.0`: **77 / 77 w1**; `Background9`
       `Op=0.25`: **77 / 77 exact**, max err 0).
   - Preserves `_rect_covers_box_interior` full-crop opaque-base detection when
     `Fill == Stroke` at `op == 1.0` (`POR_918Spyder_14`, `PEU_207Super2000_07`,
     `TVR_Sagaris_*`, `MER_E63AMG_13`).
3. **Static `Canvas.RenderTransform` propagation (`geometry.py`, `canvas.py`,
   `tach.py`, `digits.py`, `resources.py`)**:
   - Parses all six static WPF 2D transforms (`TranslateTransform`,
     `RotateTransform`, `ScaleTransform`, `SkewTransform`, `MatrixTransform`,
     `TransformGroup`, with `RenderTransformOrigin` applied about
     `(rto_x * W, rto_y * H)`) into exact `3 × 3` 2D affine matrices and
     composes nested `Canvas` transforms down to child `Canvas`, `Rectangle`,
     `Image`, and `FastTextBlock` elements (including `.vfont` glyph vertex
     transformation in `_vfont_glyph_xy` / `_vfont_coverage` and transformed
     bounding boxes for `_animated_outside` / `_text_node_outside_crop`).
   - Preserves `_elem_transformed_bounds` as the first path when
     `parent_m is None` so axis-aligned and pure-translation cases remain
     100% ULP-identical to pre-Part-9C output.
   - Capture check on `HON_TrophyTruck_15` (`1280 × 720`): `-90°` rotated
     `Shift_Lights` canvas and `-90°` rotated `Moire` `Text_Gear_Right` align
     directly with the capture's lit pixels.
4. **Static affine / rotated `<Image>` compositing (`resources.py`,
   `canvas.py`, `tach.py`)**:
   - Maps output pixel centres through the inverse `3 × 3` affine transform
     into local `[0, W] × [0, H]`, computing exact screen-space edge-distance
     AA (`min` over the 4 signed edge distances divided by local Jacobian norm)
     and sampling premultiplied RGBA8 bilinearly with DX11 `BORDER = (0,0,0,0)`
     (composite and tach EDRAM paths).
   - Capture checks:
     - `FER_F50_95` `Top` (`Angle="-180"`): **113 / 126 exact**, **115 / 126
       w1** (max err 2);
     - `FOR_FocusRSRX_16` `Needle_Oil` (`Angle="110.113"`): **106 / 115
       exact**, **112 / 115 w1** on opaque interior.
   - Note on `FER_F50_95`: static rotated `<Image>` now makes `_eval_node`
     succeed (`ok=True, gear_blocks=1`) on island `g=1` (`UV x = [731.86,
     768.05]`), but `Text_Gear` (`DG5_QuartzMS`, `Left=733.542, Width=50,
     Center`) renders glyphs across `x = [746.5, 771.0]`, overhanging
     `2.95 px` past `g=1`'s UV seam into component `g=2` (which also contains
     animated `Fuel_Background_Anim`), so `_all_gear_glyphs_fit` properly
     rejects `g=1` (`29–36` lit pixels outside `tri_mask`).

### 485-XAML roster replay (Part 9C)

Full replay across all 485 single-XAML FH4 player pages (`0ee5a18b` before vs
Part 9C after, `0` errors, `0` BC3 4 × 4 block overlaps across all 14
gained/upgraded cars):

- **Coverage**: **135 -> 146** live panel cars (**+11 new**, **+3 upgraded**,
  **132 / 132 unchanged 100% byte-identical**, **0 regressions**).
- **11 newly unlocked cars**:
  - Feature 1 (Hidden `<Canvas>` skip, `+3`):
    - `BMW_98_325iFD_89` (`512 × 512`, `tach: 4i / 8L`)
    - `BMW_M3GTS_10` (`512 × 512`, `tach: 0i / 5L`, `comp@1.00(g:Horizon_A@1.000 + t:0..4)`)
    - `BMW_M5_09` (`512 × 512`, `tach: 0i / 5L`, `comp@1.00(g:Horizon_A@1.000 + t:0..4)`)
  - Feature 2 (Inset `Rectangle.Stroke`, `+5`):
    - `PAG_ZondaCinque_09` (`2048 × 2048`, `gear: AnalogGear@1.000:64w@1984`, `tach: 18i / 18L`, `StrokeThickness="0"`)
    - `VW_GolfR_10` (`512 × 512`, `speed: Moire(kmh)@1.00/1.000`)
    - `VW_GolfR_14` (`1024 × 1024`, `comp@1.00(g:Horizon_A@1.000 + s:Horizon_A(kmh)@1.000)`)
    - `BEN_ContinentalGTS_13` (`1024 × 1024`, `comp@1.00(g:Horizon_A@1.000 + s:Horizon_A(mph)@1.000)`)
    - `BEN_ContinentalGTS_HE_13` (`1024 × 1024`, `comp@1.00(g:Horizon_A@1.000 + s:Horizon_A(mph)@1.000)`)
  - Feature 3 (Static `Canvas.RenderTransform`, `+3`):
    - `FER_117_599FD_18` (`512 × 512`, `tach: 10i / 26L`, `TranslateTransform`)
    - `NIS_64_370ZFD_18` (`512 × 512`, `tach: 10i / 26L`, `TranslateTransform`)
    - `HON_TrophyTruck_15` (`512 × 512`, `tach: 10i / 26L`, `RotateTransform Angle="-90"`)
- **3 upgraded cars** (Feature 4, static rotated `<Image>` `Needle_Oil` /
  `Needle_Water`):
  - `FOR_FocusRSRX_16`, `FOR_FocusRSRXG10_16`, `FOR_FocusRSRXWP_16`:
    `512 × 512 [tach: 24i / 50L]` -> `2048 × 2048 [needle_speed:shared,
    needle_tach:shared, tach: 24i / 50L, comp@1.00(g:Horizon_A@1.000 +
    n:tach + n:speed)]`.

### Paired 8-car `fh4 fleet --host-free` builds, `dsfcar.validate`, and cockpit render verification

Matched 8-car paired builds (`0ee5a18b` before vs Part 9C after) covering 6
changed cars (`BMW_M3GTS_10`, `PAG_ZondaCinque_09`, `VW_GolfR_14`,
`FER_117_599FD_18`, `HON_TrophyTruck_15`, `FOR_FocusRSRX_16`) plus 2 unchanged
controls (`MAZ_MX5_16`, `FER_F50_95`):

- `dsfcar.validate`: **`0` problems on all 16 / 16 packages** (`results.json`
  `null` / 0 build errors across all 16 builds).
- `.dsfcar` member & VEHC kind `0 / 1 / 2` audit:
  - Both controls (`MAZ_MX5_16`, `FER_F50_95`) are **100% byte-identical**
    across all 6 `.dsfcar` members and all 3 VEHC kinds (`0 px` DriverEye diff).
  - All 5 newly unlocked cars leave VEHC kinds `0` and `2` byte-identical and
    change only VEHC kind `1`; `FOR_FocusRSRX_16` leaves kind `2` byte-identical,
    updates kind `0` (`+0 B`, `VO3D` gauge calibration for the newly unlocked
    `needle_speed`/`needle_tach`), and upgrades `archive.dash_shaders_v1` ->
    `archive.dash_shaders_v2`.
- Offline `1280 × 720` physical `DAY` DriverEye / cockpit close-up renders:

| Car | Delta | VEHC kind 1 delta | `requires` delta | DriverEye px | Cockpit close-up px |
| --- | --- | ---: | --- | ---: | ---: |
| `BMW_M3GTS_10` | NEW (Hidden Canvas) | `+266,240 B` | `+dash_shaders_v1` | `0` (wheel-occluded) | `10,285` |
| `PAG_ZondaCinque_09` | NEW (`StrokeThickness="0"`) | `+4,276,224 B` | `+dash_shaders_v2` | `499` | — |
| `VW_GolfR_14` | NEW (inset `Stroke`) | `+1,064,960 B` | unchanged (Volt) | `3,022` | — |
| `FER_117_599FD_18` | NEW (`Canvas` Translate) | `+262,144 B` | `+dash_shaders_v1` | `216` | — |
| `HON_TrophyTruck_15` | NEW (`Canvas` Rotate `-90°`) | `+311,296 B` | `+dash_shaders_v1` | `0` (co-driver dash) | `2,575` |
| `FOR_FocusRSRX_16` | UPGRADED (rotated `<Image>`) | `+3,989,504 B` | `v1 -> v2` | `2` (wheel/cowl-occluded) | `62,653` |
| `MAZ_MX5_16` | CONTROL (byte-identical) | `+0 B` | unchanged | `0` | — |
| `FER_F50_95` | CONTROL (UV-split reject) | `+0 B` | unchanged | `0` | — |

Remaining open in #935: **Rank 2** (`FastTextBlock` `TranslateTransform` +
static literal strings + `ScaleY`/`SkewX` pending `FastTextBlock::MeasureOverride`
`ActualHeight` RE) and **Rank 3** (`AnalogGear` `ScaleX/Y` + `Canvas.Top`,
`Tach` `IsEnabled` no-op, border-clamped OOB UV `Tach` shift strips, composite
`v3` rectangular wipes).

## Single-line FastTextBlock layout (Part 9D, #935, confirmed-static)

The [Rank 2 capture study](https://github.com/xob0t/driversf-forza/issues/935#issuecomment-8184679919)
distinguished the vertical pivot from the baseline. These are shipped-image
checks. The AVUI virtual functions have not been identified as Measure or
Arrange by disassembly.

For font size S, the local baseline is S times the little-endian float at
.vfont offset +144. When a transform needs the missing height, the single-line
height is S times the sum of the signed integers at +152 and +156 divided by
the integer at +188. Descent is positive. Leave out the +160 gap and keep both
height and baseline fractional. Use the declared height when present. Pure
translation and horizontal scaling need no height. Reject LineHeight overrides
even with a declared height. Only DG2_LCD, DG5_QuartzMS and Moire have the
automatic-height proof below.

For Left, Center and Right the initial pen is respectively zero, round of half
the spare width, or round of the spare width. The spare width is the block
width minus S times the sum of advances. Add fractional prefix advances from
there. For each glyph vertex and origin P = RenderTransformOrigin * (W, H),

    u = pen + prefixAdvance + S * (abs(glyphX) - 0.5)
    v = baseline - S * glyphY
    dy = sy * (v - Py)
    x = Left + tx + Px + sx * (u - Px) + tan(AngleX) * dy
    y = Top  + ty + Py + dy

Convert the XAML angle from degrees to radians, then apply the parent canvas
matrix to (x, y). The same vertices drive the canvas, static tach operations,
gear crop and fit checks. Speed stays right-aligned and requires horizontal
rows. For the existing contour coordinate s = x + slope * y, the new slope is
(sx * slant_em - sy * tan(AngleX)) / sy. Substituting x and y above cancels
the shear and leaves the font's original projected contour scaled by sx.
Translate the baseline and scale the ink height by sy for slot packing. No
change to the shader or the DSF digit step.

### Capture checks

Read the red plane specifically from Textures/Gauges/digitalGaugeCapture.swatchbin
at 640 x 360. The Durango also has a different 1280 x 720 file at archive root.
Resolve the actual style and ancestor offsets. Evaluate _vfont_coverage at
scale 0.5 and composite the XAML foreground over the surrounding red level in
the capture's raw or studio range. Count every positive-coverage sample,
including antialiased edges. All 2,358 automatic-height samples were within
one red byte. The earlier study found 560, 152 and 205 misses respectively
on the first three rows when substituting S for height.

| Source and run | Transform | Red background / ink | Within one byte |
| --- | --- | --- | ---: |
| MAZ_Twerkstallion_92, 12.94 | DG2 (851+51)/1000, sy 1.5 | 133 / 51 | 961/961 |
| POR_MacanTurbo_19, 0 | DG5 (1900+283)/2048, sy 1.1 | 16 / 234 | 392/392 |
| OPE_Kadett_63, 0 | DG5, sx 0.9, -10 degrees | 70 / 0 | 608/608 |
| DOD_Durango_18, 0 | Moire (1966+512)/2048, sx 1.2, -10 degrees | 16 / 234 | 397/397 |
| HEN_VenomGT_12, 169 | DG4, Left, sx 0.95 | 0 / 120 | 648/648 |
| VAU_MonaroVXR_05, 1 | Moire, translation (1,1) | 51-52 / 16 | 47/47 |
| VW_GolfR32_03, 1 | DG4, translation (1,1) | 252 / 0 | 32/32 |

The Rank 2 study also reports 136/392 misses on POR_CaymanGTS_15. No
correction was inferred from that capture.

### Roster and packed verification

On ocean at nice 19, scan 784 archives and replay the finder on 485 single-XAML
pages, 470 with driver-visible Gauges or fixed Dash candidates. Compare the
same decoded UV0 meshes and component indices at 257651be and Part 9D. The
2,513 blocks include 13 without width, all Time bindings. None are rendered.
All 562 multi-character literals have all their glyphs. Reject 188 targeted
runs and both MIN_JCWBuggy_18 -1.0 runs with a kerning pair. A missing glyph
rejects the whole run. No fallback shaping is assumed.

146 to 156 selected live panels before 3D binding. All 146 retained their
features. 136 had identical serialized panel hashes. No 4 x 4 BC3 tile or
strip overlaps and no layer conflicts with alpha track storage. Count a
shared tach composite base once. The track alpha can share RGB-only blocks.

| Change | Cars |
| --- | --- |
| New translated gear | BMW_E46M3_05, BMW_M3GTR_05, VW_GolfR32_03 |
| New scaled gear | REN_Clio200Cup_10, REN_Clio200Cup_HE_10, VOL_IronKnight_16 |
| New skewed speed or gear | POR_Hoonigan_91, TVR_Cerbera_98 |
| New literal and transformed panels | REN_ClioRS16_16, TG_TrackTor_18 |
| Add speed with declared height | AST_DBS_09, AST_One77_10, AST_Vanquish_13 |
| Upgrade with automatic height | HON_CivicTypeR_07, DOD_Durango_18, FOR_14_FiestaGRC_17, FOR_HooniganF150_77 |
| Add separate DG5 gear, retaining both needles, existing gear and 24 tach islands / 50 layers | FOR_FocusRSRX_16, FOR_FocusRSRXG10_16, FOR_FocusRSRXWP_16 |

Run folder out/rank2 holds before.json, verified.json, delta.log, capture.log,
audit.log and the paired images. Generate specifications with fh4 stock
--host-free and use that same file with fh4 fleet --manifest --jobs 2 on both
sides. All 14 packages passed dsfcar.validate. The controls matched in all
six members and all three VEHC kinds. Only ZIP timestamps differed. All five
changed cars changed only kind 1. The merge-plan render_compare diff (IDs
304-310) found the same five changed and two unchanged by visual digest.
Its region renderer requires batch reports and a Forza reference cache
unavailable for this FH4 fleet. Instead load each packed interior chunk with
car_render.load_scene, physical=True, and compare DAY images at the same
report eye and camera, 1280 x 720, before JPEG encoding.

| Car | Kind 1 bytes added | Changed DriverEye pixels | Region |
| --- | ---: | ---: | --- |
| FOR_FocusRSRX_16 | 0 | 2,465 | steering gear display |
| BMW_E46M3_05 | 1,052,672 | 1,062 | gear display and rim |
| REN_Clio200Cup_10 | 1,056,768 | 0 | opaque cluster cover, #1373 |
| POR_Hoonigan_91 | 315,392 | 4,797 | speed and surrounding tach face |
| TG_TrackTor_18 | 1,052,672 | 960 | speed display |
| MAZ_MX5_16, BMW_M3GTS_10 | 0 | 0 | controls |

The Clio close-up is taken inside the cover. Its 74 opaque glass triangles
also hide the gauges in the baseline. This is offline verification only.

Still open in #935 are LineHeight overrides (AUD_RS3_11, AUD_RS4Avant_13,
AUD_RS4_06), automatic Horizon_A height (AUD_RS6_09, HOL_HSVGTS_11,
INF_Q60_16), kerning, automatic width and Rank 3 (constant gear position
tracks, paint-inert IsEnabled, out-of-bounds sampling and composite wipes).

## Constant position tracks, paint-inert `IsEnabled`, OOB sampler addressing, and composite v3 wipes (Part 9E / Rank 3, #935, confirmed-static)

`convert.fh4_gauges` implements the verified Rank 3 XAML/storyboard rules and
isolated composite `v3` wipes (`storyboards.py`, `tach.py`, `digits.py`,
`canvas.py`, `__init__.py`) with zero fitted thresholds, zero shader ABI
changes, and zero per-car exceptions, advancing live FH4 digital dash panels
across all 485 single-XAML player pages from **156 -> 161** (**+5 new**,
**+1 upgraded**, **155 / 156 existing panels byte-identical**, **0 lost**,
**0 regressed**, **0 BC3 4 × 4 atlas block overlaps**).

### Confirmed-static rules and sampler RE

1. **No-op constant `Canvas.Top` / `Canvas.Left` storyboard tracks
   (`storyboards.py`: `_is_noop_canvas_pos`, `+3` new)**:
   - On `AST_V12Vantages_14`, `AST_VantageGT12_16`, and
     `AST_VanquishZagato_18`, `Gear Analog` animates `Shift_R` and `Shift_N`
     with a single `KeyTime="0"` `(Canvas.Top)` keyframe identically equal to
     each element's static `Canvas.Top` (`8.167` / `8`).
   - When a `DoubleAnimationUsingKeyFrames` / `DoubleAnimation` targets
     `Canvas.Top` or `Canvas.Left` on a unique element (with no `Style`
     ambiguity, no `By`/`EasingFunction`/`KeySpline`/`IsAdditive`/`IsCumulative`,
     and every keyframe identically equal to the static base value), the track
     produces zero motion across the timeline and is excluded from
     `geom_targets` / `anim_map["other"]`. Real animated `ScaleX`/`ScaleY`
     envelopes (`0.5..0.8` and `0.65..1`) remain in `geom_targets`/`anim_map`
     and the targets stay in `all_targets`, so off-crop `DG4_PF_Ronda_Seven`
     live gear unlocks while the PRND centered-Speed island stays blocked.
2. **Paint-inert `IsEnabled` on plain `<Rectangle>`
   (`storyboards.py`: `_is_inert_rect_enabled`, `+2` new)**:
   - In WPF (`System.Windows.Shapes.Shape`) and AVUI (`AVUI::Shape`),
     `UIElement.IsEnabled` governs input hit-testing/routing only;
     `Shape.OnRender` paints `<Rectangle>` `Fill`/`Stroke` unconditionally
     unless a `Trigger`, `DataTrigger`, `MultiTrigger`, `Style`,
     `ControlTemplate`, non-empty `VisualState`, or `{Binding}` observes
     `IsEnabled`.
   - On `FER_599XX_10` and `FER_599XXEvolution_12`, `Hatch_6` is a plain
     unstyled `<Rectangle>` with no children, no page-level property/data
     triggers, no `Style` targeting `Rectangle`/`Shape`/`UIElement`, only
     empty `Day`/`Night` `VisualState` markers, and no `IsEnabled` /
     `ElementName` bindings. Ignoring only proven paint-inert `IsEnabled`
     tracks while keeping `Hatch_6`'s `Visibility` track intact unlocks
     **6 islands / 12 layers** at `512 × 512` (`MaxRpm=10000`) on both cars.
3. **Out-of-bounds UV sampler addressing (`FER_812Superfast_18`, skipped —
   confirmed-static `WRAP`, not `CLAMP`)**:
   - Disassembling all 8 PC pixel shaders for `digitalgauge` and
     `digitalgauge_clearcoat` in Steam `media/_library/Shaders.zip`
     (`CarLightScenario`, `CarLOD15LightScenario`, `SimpleCarLightScenario`,
     `CarDebugLightingLightScenario`) confirms `DigitalGaugeTexture`
     (`T4[12]` / `T3[12]` / `T1[12]`) is always sampled with **`S1[1]`** (`s1`,
     space 0) from raw VS output `mad o0.xy, v2.xyxx, CB0[1][1].ywyy,
     CB0[1][1].xzxx` (no `saturate` or clamp in VS or PS).
   - Across all embedded World/Car DXBC shaders with `RDEF` in
     `ForzaHorizon4.exe` sharing the exact same global root signature
     (`s0..s11`, `t1=SpecularCubeMap`, `t8=SSAOMap`, `t108..114=PSSM/CSM`,
     `t115=g_CloudShadow`, `t117=g_CloudShadowCube`, `t123=AOVolumeTexture`;
     e.g. file offsets `0x5695ef0`, `0x56d0820`, `0x57f3d90`):
     - **`s0` = `g_samplerLinearClamp`** (`16 / 16`; used by `digitalgauge` PS
       for `T3[8]` `SSAOMap` and `T20[123]` `AOVolumeTexture`);
     - **`s1` = `g_samplerLinearWrap`** (`18 / 18`; used by `digitalgauge` PS
       for `T18[115]` `g_CloudShadow`, `T19[117]` `g_CloudShadowCube`, and
       **`T4[12]` `DigitalGaugeTexture`**).
   - Because FH4 samples `DigitalGaugeTexture` with **`WRAP` addressing**
     (`g_samplerLinearWrap`), `FER_812Superfast_18`'s bottom composite
     (`y = 720..723.758`, `v = 1.0..1.00522`) wraps to canvas rows
     `y = 0..3.758` rather than repeating row `719`. Clamped edge-padded OOB
     rendering is therefore **skipped**; both OOB UV guards stay intact,
     keeping `FER_812Superfast_18`, `FER_F12_13`, and `FER_F12tdf_15`
     byte-identical until wrap-aware OOB evaluation is added.
4. **Isolated composite `v3` wipe (`tach.py`, `digits.py`, `__init__.py`,
   `+1` upgrade)**:
   - Enables isolated single-wipe `Rectangle` evaluation inside composite tach
     islands (`_eval_wipe` with `_build_wipe` still enforcing strictly one
     dynamic op on the island, `_layer_key` in `_eval_composite_backing_tach`,
     and post-needle wipe annulus clearance in `_check_needle_z_clear`).
   - Removes the single-speed-island cap inside `_collect_tach_composites` so
     cars with two physical MFDs sharing the same `Speed` + `Gear` + wipe
     canvas region (`FOR_HooniganFiestaWRC_17`: center-console `comp 12` and
     driver-dash `comp 21`) bind both screens live onto `2048 × 2048`
     `FORZA_DashboardWipe2K` (`archive.dash_shaders_v3`, `MaxRpm=9000`,
     `10 -> 12` layers = `10` shift-light LED layers + `2` isolated wipe
     layers + `Horizon_A` live gear + `Horizon_A` km/h live speed across
     both MFDs).
   - `MIN_JCWBuggy_18` (unverified `Horizon_A` skew pivot) and
     `KTM_XBowGT4_18` (unbounded `FuelText` fails BC3 clearance at gear) stay
     cleanly blocked.
5. **PR #1374 review cleanup (`canvas.py`)**:
   - Tightens `_text_layout` singular skew guard from `== 90` to `>= 89.999`
     (matching `geometry.py:_parse_affine_leaf`) and guards non-finite /
     singular `sy`, `shear`, and `slope` in `_speed_geometry` /
     `_speed_block_box`.

### 485-page replay and paired `--host-free` verification (Part 9E)

Full replay across all 485 single-XAML FH4 player pages on `ocean` (`nice -n
19`, `/srv/dsfforza/runs/part9e/{before,after}.json`, `f514185f` before vs
Part 9E after; `470` with display meshes, `0` errors, `0` BC3 4 × 4 block
overlaps across all `161` live panels):

- **Coverage**: **156 -> 161** (`+5` new, `+1` upgraded, `0` lost, `0`
  regressed, **`155 / 156` existing panels byte-identical**):
  - **+3 new (constant `Canvas.Top`)**: `AST_V12Vantages_14` (`1024 × 1024`,
    `DG4_PF_Ronda_Seven` `1.0×` gear), `AST_VantageGT12_16` (`1024 × 1024`,
    tight `DG4_PF_Ronda_Seven` `1.0×` gear), `AST_VanquishZagato_18`
    (`1024 × 1024`, tight `DG4_PF_Ronda_Seven` `1.0×` gear).
  - **+2 new (paint-inert `IsEnabled`)**: `FER_599XX_10`,
    `FER_599XXEvolution_12` (`512 × 512`, `6` tach islands / `12` layers,
    `MaxRpm=10000`).
  - **+1 upgraded (isolated composite `v3` wipe)**: `FOR_HooniganFiestaWRC_17`
    (`512 × 512` `20i / 10L` -> `2048 × 2048` `FORZA_DashboardWipe2K`
    `22i / 12L` [`2` wipe layers, `MaxRpm=9000`] + dual-MFD `Horizon_A` gear
    + `Horizon_A` km/h speed at `1.0×`).
  - **Blocked / controls unchanged**: all 6 conditional Rank 2 cars
    (`AUD_RS3_11`, `AUD_RS4Avant_13`, `AUD_RS4_06`, `AUD_RS6_09`,
    `HOL_HSVGTS_11`, `INF_Q60_16`), `KTM_XBowGT4_18` (`None`), and
    `MIN_JCWBuggy_18`, `FER_812Superfast_18`, `FER_F12_13`, `FER_F12tdf_15`
    (all byte-identical).

Matched 6-car paired `--host-free` builds on `ocean`
(`/srv/dsfforza/runs/part9e/{pkg_before,pkg_after}`, shared manifest
`specifications.json`, `12 / 12` `dsfcar.validate == []`; offline `1280 × 720`
physical `DAY` DriverEye renders via `car_render.load_scene` +
`render_compare.cockpit_camera`):

| Car | Delta | VEHC kind 1 delta | `requires` delta | Changed DriverEye px |
| --- | --- | ---: | --- | ---: |
| `AST_V12Vantages_14` | NEW `DG4_PF_Ronda_Seven` live gear (`1024 × 1024`) | `+1,052,672 B` | unchanged (Volt) | `366` |
| `FER_599XX_10` | NEW `6i / 12L` tach LEDs (`512 × 512`) | `+274,432 B` | `+dash_shaders_v1` | `135` |
| `FOR_HooniganFiestaWRC_17` | UPGRADED `20i/10L -> 22i/12L` (`v3` wipe + dual-MFD gear/km/h, `2048 × 2048`) | `+3,948,544 B` | `v1 -> v3` | `5,826` |
| `FER_812Superfast_18` | CONTROL (OOB wrap guard) | `+0 B` (identical) | unchanged | `0` |
| `FER_F12_13` | CONTROL (`2048 × 2048` v2) | `+0 B` (identical) | unchanged | `0` |
| `MAZ_MX5_16` | CONTROL (`512 × 512` Volt) | `+0 B` (identical) | unchanged | `0` |

All 3 changed cars leave VEHC kinds `0` and `2` byte-identical; all 3 controls
are 100% byte-identical across all `.dsfcar` members and VEHC kinds `0 / 1 / 2`.

Still open in #935: wrap-aware OOB UV sampling (`FER_812Superfast_18`),
`LineHeight` overrides (`AUD_RS3_11`, `AUD_RS4Avant_13`, `AUD_RS4_06`),
automatic `Horizon_A` height (`AUD_RS6_09`, `HOL_HSVGTS_11`, `INF_Q60_16`,
`MIN_JCWBuggy_18`), kerning, automatic width, and non-DSF telemetry channels
(fuel, temperature, odometer, trip, clock).

## Animated nested `<Canvas>` envelopes, `sy != 1` half-plane text bounds, `Horizon_A` auto-height, and wrap-aware OOB UV sampling (Part 9F / Rank 4A + 4B + 4C, #935, confirmed-static)

`convert.fh4_gauges` implements the three confirmed-static Rank 4 layers from
the #935 RE census (`#issuecomment-8191645137`) across `storyboards.py`,
`geometry.py`, `resources.py`, `canvas.py`, `tach.py`, and `digits.py` with
zero fitted constants, zero HLSL ABI changes, zero per-car exceptions, and
zero BC3 4 × 4 atlas block overlaps, advancing live FH4 digital dash coverage
across all 485 single-XAML player pages from **161 -> 177** selected in
`find()` (**+14** new 3D-bound, **+2** upgraded 3D-bound, **+2** `find()`-only
rejected cleanly at non-planar 3D `_needle_plane()`, **`159 / 161`** existing
panels byte-identical, **`0`** lost, **`0`** regressed).

### Confirmed-static rules (zero fitting)

1. **Rank 4A-1 — Animated nested `<Canvas>` movement envelope
   (`storyboards.py`, `geometry.py`, `canvas.py`, `tach.py`; `+6` selected /
   `+5` 3D-bound)**:
   - Tightens `_track_values` to explicitly require `DoubleAnimation` or
     `DoubleAnimationUsingKeyFrames` with bounded keyframe tags only
     (`LinearDoubleKeyFrame`, `EasingDoubleKeyFrame`, `DiscreteDoubleKeyFrame`,
     zero children, no `KeySpline`, no `EasingFunction`, no `By`/`IsAdditive`/
     `IsCumulative`), failing closed on any easing overshoot (`BackEase`,
     `ElasticEase`, non-monotonic `SplineDoubleKeyFrame`) or unknown track.
   - Recursively bounds all drawable descendants of an animated `<Canvas>`
     (including nested `Vertical -> Horizontal -> Image` G-accel markers and
     `Tach_Slider_Body` tach sliders) into a conservative parent-space AABB
     (`_subtree_local_aabb`, `_animated_canvas_local_aabb`), sweeping that
     local AABB through `_animated_box_aabb` over all `(w, h, sx, sy)` endpoint
     combinations, continuous `_swept_bounds` rotation arc, and `[tx, ty]`
     intervals, and skips the subtree in `_subtree_outside_crop` / `_eval_canvas`
     / `_eval_tach_canvas` strictly when disjoint from `st.box_n`.
   - Unlocks **5** new 3D-bound cars (`POR_911GT3RS_18`, `POR_Cayenne_18`,
     `RIM_Concept2_19`, `HYU_VelosterN_19`, `KTM_Xbow_13`) plus `FER_GTC4Lusso_17`
     (`find()`-only, cleanly rejected at 3D `_needle_plane()` because its
     2-triangle quad exceeds `_PLANAR_MAX_DEV_M`).
2. **Rank 4A-2 — Half-plane `Right`/`Left` check for `sy != 1.0` off-crop text
   (`canvas.py`: `_text_node_outside_box`; `+3` new 3D-bound)**:
   - Restores `_text_outside_crop(..., check_y=False)` inside the `sy != 1.0`
     branch before falling through to `_bounded_text_outside_crop`. Vertical
     scaling leaves horizontal half-plane placement independent of string
     length (`Right` cannot grow past `bx1 + pad_x`, `Left` cannot grow left
     of `bx0 - pad_x`), while `skew_x != 0` still expands `pad_x` by
     `|tan(skew_x)| * sy * vert_extent` (using conservative `max(h_max, sz *
     _DG_MAX_BOT_EM)` when `Height` is omitted).
   - Unlocks **3** new 3D-bound cars (`VW_34_BeetleGRC_17`,
     `VW_GlobalRallyCross_Bug_15`, `min_xraidcountryman_13`) blocked only by
     off-crop `sy != 1` unbounded `*LapTime` fields.
3. **Rank 4B — Capture-proven `Horizon_A` (`DG1_Arial`) `auto_height_em`
   (`resources.py`: `_auto_height_em`; `+3` new 3D-bound, `+1` upgraded
   3D-bound)**:
   - Closes the Part 9D holdout: `Horizon_A.vfont` (`i32[+152]=1799`,
     `i32[+156]=463`, `i32[+160]=94`, `i32[+188]=2048`) yields
     `Hauto = (1799 + 463) / 2048 = 1.1044921875 em`, confirmed on `640 × 360`
     DX11 `digitalGaugeCapture.swatchbin` for `MAS_LevanteS_17` (`Text_Gear`
     `"1"`, `S=58.667, sy=0.9`, omitted `Height`: `116 / 117` within 1 byte vs
     `29 / 104` misses for `S` and `32 / 116` for `+gap`) and cross-checked on
     `BUG_Chiron_17` (`Text_Speed` `"0"`, `max=5` vs `24` for `S`).
   - Admits `"Horizon_A"` alongside `{"DG2_LCD", "DG5_QuartzMS", "Moire"}`;
     `LineHeight` overrides and proportional `DG4_PF_Ronda_Seven` Speed remain
     blocked.
   - Unlocks **3** new 3D-bound cars (`AUD_RS6_09`, `HOL_HSVGTS_11`,
     `INF_Q60_16`) and upgrades `MIN_JCWBuggy_18` (`512 × 512` v1 `28i / 23L`
     -> `2048 × 2048` `FORZA_DashboardWipe2K` v3 `28i / 24L` + `Moire` live
     gear).
4. **Rank 4C — Wrap-aware OOB UV sampling via proven `g_samplerLinearWrap`
   (`geometry.py`: `_wrapped_bc3_tiles`, `digits.py`:
   `_eval_wrapped_oob_composite`; `+3` new 3D-bound with 4A synergy, `+1`
   upgraded 3D-bound, `+1` `find()`-only)**:
   - Using the confirmed-static Part 9E proof that `digitalgauge` /
     `digitalgauge_clearcoat` always samples `DigitalGaugeTexture` with
     `S1[1] = g_samplerLinearWrap` (`18 / 18` RDEF shaders), out-of-bounds
     composite crops `[ox, x_end) × [oy, y_end)` are partitioned modulo
     `(1280 * scale, 720 * scale)` into exact in-bounds sub-crops.
   - **Fail-closed invariant**: the primary tile `k = (0, 0)` supplies all live
     channels (`FORZA_Dashboard` `o.uv.zw` and cutouts stay strictly in
     `[0, 1280) × [0, 720)` with zero HLSL changes), while EVERY wrapped tile
     `k != (0, 0)` touching `crop_s` is evaluated against the XAML and MUST
     succeed cleanly with zero live gear, speed, needle, `AnalogGear`, or tach
     ops overlapping the wrapped triangle pixels (dilated by 1 px for bilinear
     filter support). All in-bounds islands retain the exact existing
     `_clamped_bc3_crop` path.
   - Unlocks **3** new 3D-bound cars (`BMW_M4_14`, `BMW_M4GTS_16`, and
     `POR_992_19` via 4A+4C synergy — unlocking both `Moire` live gear + km/h
     speed on `Gauges grp=0` and the planar `AnalogSpeed` needle on `Gauges
     grp=1` onto `1024 × 512` Volt), upgrades `FER_812Superfast_18`
     (`1024 × 1024` Volt -> `2048 × 2048` `FORZA_Dashboard2K` with `+20` live
     tach layers + secondary `Moire` gear + `Moire` km/h speed), selects
     `FER_Portofino_18` in `find()` (cleanly rejected at non-planar 3D
     `_needle_plane()`), and keeps `FER_F12_13` & `FER_F12tdf_15` **100%
     byte-identical**.

### 485-page replay and paired `--host-free` verification (Part 9F)

Full replay across all 485 single-XAML FH4 player pages on `ocean` (`nice -n
19`, `/srv/dsfforza/runs/part9f/{before,after}.json`, `0280f8c6` before vs
Part 9F after; `470` with display meshes, `0` errors, `0` BC3 4 × 4 block
overlaps across all `177` live panels):

- **Coverage**: **161 -> 177** selected in `find()` (`+14` new 3D-bound, `+2`
  upgraded 3D-bound, `+2` `find()`-only rejected at non-planar `_needle_plane()`,
  `0` lost, `0` regressed, **`159 / 161` existing panels byte-identical**):
  - **Rank 4A-1 (Animated nested `<Canvas>`)**: `POR_911GT3RS_18` (`1024 × 1024`,
    `DG5_QuartzMS` gear + km/h speed, `121` tris), `POR_Cayenne_18`
    (`1024 × 512`, `Moire` gear + km/h speed + `AnalogSpeed` needle),
    `RIM_Concept2_19` (`1024 × 1024`, `AnalogGear`, `76` tris),
    `HYU_VelosterN_19` (`512 × 512` v1, `1i / 5L`, `2` tris), `KTM_Xbow_13`
    (`512 × 512` v1, `1i / 1L`, `14` tris); `FER_GTC4Lusso_17` (`find()`-only,
    `0` bound tris).
  - **Rank 4A-2 (`sy != 1.0` off-crop text half-plane)**: `VW_34_BeetleGRC_17`
    (`1024 × 1024`, `DG2_LCD` gear, `26` tris), `VW_GlobalRallyCross_Bug_15`
    (`1024 × 1024`, `DG2_LCD` gear, `26` tris), `min_xraidcountryman_13`
    (`1024 × 1024`, `DG5_QuartzMS` gear, `2` tris).
  - **Rank 4B (`Horizon_A` `auto_height_em`)**: `AUD_RS6_09` (`1024 × 1024`,
    `Horizon_A` gear + km/h speed, `90` tris), `HOL_HSVGTS_11` (`2048 × 2048`,
    `Horizon_A` km/h speed, `102` tris), `INF_Q60_16` (`2048 × 2048`,
    `AnalogGear` + `Horizon_A` mph speed, `142` tris), and upgraded
    `MIN_JCWBuggy_18` (`512 × 512` v1 `28i / 23L` -> `2048 × 2048` v3
    `28i / 24L` [`1` wipe, `MaxRpm=5000`] + `Moire` live gear, `300` tris).
  - **Rank 4C (Wrap-aware OOB UV sampling)**: `BMW_M4_14` (`2048 × 2048` Volt,
    `Horizon_A` gear + mph speed, `382` tris), `BMW_M4GTS_16` (`2048 × 2048`
    Volt, `Horizon_A` gear, `151` tris), `POR_992_19` (`1024 × 512` Volt,
    `Moire` gear + km/h speed + `AnalogSpeed` needle via 4A+4C synergy),
    upgraded `FER_812Superfast_18` (`1024 × 1024` Volt -> `2048 × 2048` v2
    `+20` tach layers + secondary `Moire` gear + `Moire` km/h speed);
    `FER_Portofino_18` (`find()`-only, `0` bound tris).
  - **Controls / blocked unchanged**: `FER_F12_13`, `FER_F12tdf_15`,
    `MAZ_MX5_16` byte-identical; `AUD_RS3_11`, `AUD_RS4Avant_13`,
    `AUD_RS4_06`, `KTM_XBowGT4_18`, `BEN_ContinentalSS_17` remain `None`.

Matched 9-car paired `--host-free` builds on `ocean`
(`/srv/dsfforza/runs/part9f/{pkg_before,pkg_after}`, shared manifest
`specifications.json`, `18 / 18` `dsfcar.validate == []`; offline `1280 × 720`
physical `DAY` DriverEye renders via `car_render.load_scene` +
`render_compare.cockpit_camera`):

| Car | Delta | VEHC kind 1 delta | `requires` delta | Changed DriverEye px |
| --- | --- | ---: | --- | ---: |
| `POR_911GT3RS_18` | NEW `DG5_QuartzMS` gear + km/h speed (`1024 × 1024` Volt) | `+1,077,248 B` | unchanged (Volt) | `426` |
| `VW_34_BeetleGRC_17` | NEW `DG2_LCD` gear (`1024 × 1024` Volt) | `+1,052,672 B` | unchanged (Volt) | `1,171` |
| `AUD_RS6_09` | NEW `Horizon_A` gear + km/h speed (`1024 × 1024` Volt) | `+1,052,672 B` | unchanged (Volt) | `3,365` |
| `MIN_JCWBuggy_18` | UPGRADED `28i/23L -> 28i/24L` (`v3` wipe + `Moire` gear, `2048 × 2048`) | `+3,936,256 B` | `v1 -> v3` | `2,106` |
| `BMW_M4_14` | NEW OOB wrap `Horizon_A` gear + mph speed (`2048 × 2048` Volt) | `+4,202,496 B` | unchanged (Volt) | `18,984` |
| `FER_812Superfast_18` | UPGRADED OOB wrap `+20L` tach + gear + km/h (`2048 × 2048` v2) | `+3,153,920 B` | `+dash_shaders_v2` | `13` (`46,923` passenger MFD) |
| `POR_992_19` | NEW 4A+4C `Moire` gear + km/h + `AnalogSpeed` needle (`1024 × 512` Volt) | `+573,440 B` | unchanged (Volt) | `15,530` |
| `FER_F12_13` | CONTROL (`2048 × 2048` v2) | `+0 B` (identical) | unchanged | `0` |
| `MAZ_MX5_16` | CONTROL (`1024 × 1024` Volt) | `+0 B` (identical) | unchanged | `0` |

All 6 non-needle changed cars leave VEHC kinds `0` and `2` byte-identical;
`POR_992_19` leaves kind `2` byte-identical and updates kind `0` (`+0 B`, VO3D
speed-needle calibration for the newly bound `AnalogSpeed` needle); both
controls (`FER_F12_13`, `MAZ_MX5_16`) are 100% byte-identical across all
`.dsfcar` members and VEHC kinds `0 / 1 / 2`.

Still open in #935: `LineHeight` overrides (`AUD_RS3_11`, `AUD_RS4Avant_13`,
`AUD_RS4_06`), kerning, proportional `DG4_PF_Ronda_Seven` `{Binding Speed}`,
`TextAlignment="Center"` `{Binding Speed}`, `{Binding TachText}`, unproven
non-DSF bounds (`KTM_XBowGT4_18` `FuelText`, `BEN_ContinentalSS_17`
`Odomenter`), and structural/shader-ceiling features (animated non-DSF
telemetry, `ColorAnimation`, circular rotating-arc `Tach`, non-linear
`AnalogSpeed`, `Path`/`ImageBrush`/`GradientBrush`/`OpacityMask`/
`ClipToBounds`/`Image.Clip`).

## Rank 5 Batches 5A + 5B + 5C: hidden leaves, unreferenced storyboards, pure-rotation SAT, off-crop `<Path>`, `#AARRGGBB` alpha, `Gear` + `AnalogGear` coexistence, and verified telemetry bounds (Part 9G, #935, confirmed-static)

`convert.fh4_gauges` implements the confirmed-static Rank 5 Batches 5A, 5B,
and 5C from the #935 DX11 blueprint (`#issuecomment-8203170773`) across
`storyboards.py`, `geometry.py`, `resources.py`, `canvas.py`, `digits.py`,
`tach.py`, and `__init__.py` with zero fitted constants, zero new GPCH
shaders, zero ASI changes, zero per-car exceptions, and zero BC3 4 × 4 atlas
block overlaps. Across all 485 single-XAML FH4 player pages, live digital
dash coverage advances from **177 -> 185** selected in `find()` (**+8** new
3D-bound host-free cars, **+10** upgraded 3D-bound cars — all 8 blueprint
upgrades plus 2 bonus `52`-layer tach upgrades on `VW_34_BeetleGRC_17` and
`VW_GlobalRallyCross_Bug_15` — **5** lossless atlas-size shrinkages at `1.0×`
native, **`162 / 177`** existing panels hash-identical, **`0`** lost, **`0`**
regressed, **`0`** errors). Batch 5D (`{Binding Fuel}` static fallback) is
deferred to Part 9H, and `LineHeight` overrides remain blocked (`NO-GO`).

### Confirmed-static rules (zero fitting)

1. **Batch 5A — Five zero-fit XAML / geometry / colour rules (`+3` new, `+1`
   upgraded)**:
   - **5A-2 — Untargeted static `Visibility="Hidden"` / `"Collapsed"` leaves
     (`storyboards.py`, `canvas.py`, `tach.py`)**: skips non-`Canvas` leaf
     elements (`Rectangle`, `Image`, `FastTextBlock`, `Path`, etc.) with static
     `Visibility in {"Hidden", "Collapsed"}` only when no active storyboard
     targets the element (`name not in st.all_targets`), it is not in
     `st.startup_visible`, its `Visibility` is not a `{Binding}`, and the page
     contains no `Trigger` / `DataTrigger` / `MultiTrigger` / `ControlTemplate`
     / unkeyed `Style` (`_VIS_TRIGGER_SENTINEL`; confirmed `0 / 485` real FH4
     pages).
   - **5A-3 — Strictly unreferenced keyed `<Storyboard x:Key>` resources
     (`storyboards.py`: `_unreferenced_storyboard_ids`)**: excludes keyed
     `<Storyboard>` resources not referenced by any `StaticResource` /
     `DynamicResource` (including `ResourceKey=`) attribute anywhere on the
     page, failing closed on inline storyboards, element-syntax
     `<StaticResource>` / `<DynamicResource>` or `*.Storyboard` property
     elements, or unrecognized controller/trigger targets (unlocks
     `BMW_M3E92_08`'s `Horizon_A` live gear).
   - **5A-4 — Dual-frame interval-bisection SAT for pure-rotation animated
     transforms (`geometry.py`: `_rot_sat_outside`)**: when an off-crop
     animated element has only `RotateTransform.Angle` (no width/height/scale/
     translate/unknown tracks), tests exact separating-axis disjointness
     against `st.box_n` in both page-axis and rotated-element frames (guarding
     singular or non-finite inverse parent matrices), bisecting the angle
     interval up to depth `6` (`<= 64` sub-arcs) while failing closed if any
     sub-arc cannot be proven separated (upgrades `POR_CaymanGTS_15` by adding
     `DG5_QuartzMS` `mph` live speed alongside its existing gear).
   - **5A-5 — Off-crop static bounded polygonal `<Path>` culling (`canvas.py`,
     `tach.py`: `_path_data_poly_info`, `_static_path_outside`)**: parses
     strictly polygonal WPF path mini-language commands (`M/m`, `L/l`, `H/h`,
     `V/v`, `Z/z`) with `Stretch in {"Fill", "Uniform"}` (failing closed on
     Beziers `C/c`, `Q/q`, `S/s`, `T/t`, elliptical arcs `A/a`,
     `Stretch="None"` / `"UniformToFill"`, unknown commands, data bindings,
     animated targets, or non-finite numbers), applies `StrokeThickness` +
     miter/bevel/round join padding + element & ancestor affine transforms,
     and skips strictly when disjoint from `st.box_n` (unlocks `MCL_MP412C_11`;
     any on-crop `<Path>` still fails closed).
   - **5A-6 — `#AARRGGBB` brush alpha parsing (`resources.py`:
     `_xaml_colour_alpha`, `canvas.py`, `tach.py`)**: folds 8-hex-digit
     `#AARRGGBB` alpha (`aa / 255.0`) into `Rectangle` `Fill` / `Stroke`
     (independent `fill_a` and `stroke_a`) and `FastTextBlock` `Foreground`
     compositing (`#00RRGGBB` foreground on a live channel fails closed;
     `_xaml_colour` stays opaque-only for opaque-only callers). Unlocks
     `HON_CivicTypeR_15` (`Foreground="#E1FFFFFF"` -> `225 / 255`, combined with
     5A-2 untargeted hidden leaves).
2. **Batch 5B — Coexisting `{Binding Gear}` + `{Binding AnalogGear}` (`canvas.py`,
   `digits.py`; `+2` new)**:
   - Allows one `{Binding Gear}` block and one `{Binding AnalogGear}`
     storyboard to coexist on the same island / tight cutout, evaluating both
     synchronously across all 7 DSF gear states (`("R", -1), ("1", 1)..("6", 6)`),
     taking the union of the `AnalogGear` diff box and `{Binding Gear}` glyph
     box for tight slicing, and verifying all 7 tiles fit with zero BC3 4 × 4
     block overlaps and zero non-DSF text collisions (`_gear_island_inner` and
     `_render_tight_gear_cutout` also require at least two distinct rendered
     gear tiles so a statically occluded gear never emits a dead constant
     atlas).
   - Unlocks `LAM_GallardoLP570_11` and `LAM_GallardoLP570Spyder_12`
     (`1024 × 1024` Volt, `1.0×` `Horizon_A` gear + red `Gear1..Gear6`
     highlight bar).
3. **Batch 5C — Verified `ForzaHorizon4.exe` (`0x505f1d8..0x505f320`)
   `DigitalGaugeViewModel` bindings, proven `_BINDING_SPECS`, unresolved typos,
   and `AUD_R8Plus_13` pigeonhole deferral (`resources.py`, `canvas.py`,
   `tach.py`, `__init__.py`; `+3` new, `+9` upgraded)**:
   - Adds confirmed `DigitalGaugeViewModel` bindings and tight character-count
     / charset bounds from `ForzaHorizon4.exe` (`resources.py:_BINDING_SPECS`):
     - `TachText`: `(5, "0123456789 ")`, `GAccelText`: `(5, "0123456789.-+ ")`,
       `CurPlace` / `MaxPlaces`: `(2, "0123456789 ")`, `LapMin` / `LapMax`:
       `(3, "0123456789 ")`, `FuelText`: `(6, "0123456789.,- ")`,
       `CurLapTime` / `LastLapTime` / `BestLapTime`: `(9, "0123456789:., ")`.
   - Skips confirmed unresolved typo bindings `{Binding Odomenter}` and
     `{Binding Tripmeter}` (0 matching `DigitalGaugeViewModel` properties in
     `ForzaHorizon4.exe`; paints 0 pixels in `BEN_ContinentalSS_17`'s capture)
     when untargeted by any storyboard.
   - `_should_defer_gear` (`__init__.py`) uses the exact 7-cell vertical
     pigeonhole bound `float(ys.max() - ys.min()) + 2.0 > (2 * _SIZE) /
     len(_GEAR_CHARS)` (`1024 / 7 = 146.2857 px`) at `512 × 512` so islands
     that cannot fit unsliced at `1.0×` on `1024 × 1024` (like `AUD_R8Plus_13`
     at `212.9 px`) defer cleanly to tight-slicing at `512 × 512` (`1.0×`)
     instead of escalating to `1024 × 1024`, while keeping all `<= 144 px`
     whole-island `1024 × 1024` gear cars (including `MAZ_MX5_16`) untouched
     and shrinking 5 composite cars to 2×–4× smaller atlases at identical
     `1.0×` features.

### Capture spot-checks (`digitalGaugeCapture.swatchbin`, `<= 1 byte`)

| Car | Capture res | Checked channel / region | Samples | Median err | `<= 1 byte` | Notes |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `MCL_MP412C_11` | `1280 × 720` | `speed.comp` bright | `293` | `0.0` | `100.0%` (`max=1`) | Off-crop polygonal `Path` verified |
| `HON_CivicTypeR_15` | `640 × 360` | `comp[0]` | `92,272` | `0.0` | `97.8%` (`98.2% <= 2b`) | `#E1FFFFFF` -> `225` (gear) / `226` vs obs `226` (speed) |
| `POR_CaymanGTS_15` | `640 × 360` | `speed.comp` | `9,720` | `0.0` | `94.3%` | Pure-rotation SAT cleared; speed `"0"` aligned |
| `BEN_ContinentalSS_17` | `1280 × 720` | `comp[0]` bright | `29,490` | `0.0` | `99.3%` | `{Binding Odomenter}` / `{Binding Tripmeter}` blank |

### 485-page replay and paired 12-car `--host-free` verification (Part 9G)

Full replay across all 485 single-XAML FH4 player pages on `ocean` (`nice -n
19`, `/srv/dsfforza/runs/part9g/{before,after}.json`, `3f8977e9` before vs
Part 9G after; `470` with display meshes, `0` errors, `0` BC3 4 × 4 block
overlaps across all `185` live panels):

- **Coverage**: **177 -> 185** selected in `find()` (**+8** new 3D-bound,
  **+10** upgraded 3D-bound, **5** lossless atlas-size shrinkages at `1.0×`
  native, **`162 / 177`** existing panels hash-identical, **`0`** lost, **`0`**
  regressed):
  - **+8 new 3D-bound cars**:
    - Batch 5A: `BMW_M3E92_08` (`1024 × 1024` Volt, `Horizon_A` gear),
      `HON_CivicTypeR_15` (`2048 × 2048` v2, `Moire` gear + `DG5_QuartzMS` km/h
      speed + `12` tach layers, `MaxRpm=8200`), `MCL_MP412C_11` (`1024 × 1024`
      Volt, `Moire` gear + `Moire` km/h speed);
    - Batch 5B: `LAM_GallardoLP570_11` & `LAM_GallardoLP570Spyder_12`
      (`1024 × 1024` Volt, `Horizon_A` gear + `AnalogGear` `Gear1..Gear6`);
    - Batch 5C: `BEN_ContinentalSS_17` (`1024 × 1024` Volt, `Horizon_A` gear +
      `Horizon_A` mph speed), `FOR_RangerT6_14` (`2048 × 2048` v2, `Horizon_A`
      gear + `30` tach layers, `MaxRpm=7000`, `speed=None`), `KTM_XBowGT4_18`
      (`2048 × 2048` v3, `Horizon_A` gear + `Horizon_A` km/h speed + `1` wipe
      tach layer, `MaxRpm=8000`).
  - **+10 upgraded 3D-bound cars**:
    - Batch 5A: `POR_CaymanGTS_15` (`1024 × 1024` Volt: adds `DG5_QuartzMS` mph
      speed alongside existing `DG5_QuartzMS` gear);
    - Batch 5C (blueprint 7): `ast_vulcan_16` & `AST_Vulcan_HE_16`
      (`512 × 512` v1 `8i / 42L`, `MaxRpm=8500` -> `2048 × 2048` v2, adds
      `Horizon_A` gear + `Horizon_A` km/h speed), `AST_VulcanAMRPro_19`
      (`512 × 512` v1 `8i / 22L`, `MaxRpm=9000` -> `2048 × 2048` v2, adds
      `Horizon_A` gear + `Horizon_A` km/h speed), `CHE_777_CorvetteFD_13`
      (`512 × 512` v1 `1i / 10L`, `MaxRpm=8000` -> `2048 × 2048` v2, adds
      `DG2_LCD` gear), `HON_CivicGRC_H4_16` (`512 × 512` v1 `8i / 18L`,
      `MaxRpm=8500` -> `2048 × 2048` v2, adds `DG2_LCD` gear),
      `SUB_199_WRXSTIVT15r_16` & `SUB_199_WRXSTIVT15rWP_16` (`512 × 512` v1
      `6i / 6L`, `MaxRpm=8500` -> `2048 × 2048` v2, adds `DG5_QuartzMS` gear);
    - Batch 5C (bonus 2 from `*LapTime <= 9` bounds): `VW_34_BeetleGRC_17`
      (`MaxRpm=10000`) & `VW_GlobalRallyCross_Bug_15` (`MaxRpm=8500`)
      (`1024 × 1024` Volt `DG2_LCD` gear -> `2048 × 2048` v2 `DG2_LCD` gear +
      `Horizon_A` gear + **`52`** live tach layers).
  - **5 lossless atlas shrinkages (identical features at `1.0×` native)**:
    `FER_458Speciale_15` & `FER_488Pista_19` (`1024 × 1024 -> 1024 × 512`,
    `Moire` gear), `RIM_Concept2_19` (`1024 × 1024 -> 512 × 512`, `AnalogGear`),
    `TOY_LandCruiserArctic_16` (`1024 × 1024 -> 512 × 512`, `Moire` gear),
    `VW_GolfR32_03` (`1024 × 1024 -> 512 × 512`, `DG4_PF_Ronda_Seven` gear).
  - **`AUD_R8Plus_13`**: `100%` hash-identical at `512 × 512` (`1.0×` tight
    `DG4_PF_Ronda_Seven` gear).

Matched 12-car paired `--host-free` builds on `ocean`
(`/srv/dsfforza/runs/part9g/{pkg_before,pkg_after}`, shared manifest
`specifications.json`, **`24 / 24` `dsfcar.validate == []`**, **`24 / 24`
`upvh lint` `0 problem(s)`**; offline `1280 × 720` physical `DAY` DriverEye
renders via `car_render.load_scene` + `render_compare.cockpit_camera`):

| Car | Delta | VEHC kind 1 delta | `requires` delta | Changed DriverEye px |
| --- | --- | ---: | --- | ---: |
| `BMW_M3E92_08` | NEW `Horizon_A` gear (`1024 × 1024` Volt) | `+1,052,672 B` | unchanged (Volt) | `0` (`41,364` close-up; rim-occluded at rest) |
| `HON_CivicTypeR_15` | NEW `Moire` gear + `DG5` km/h + `12L` tach (`2048 × 2048` v2) | `+4,202,496 B` | `+dash_shaders_v2` | `2,232` |
| `MCL_MP412C_11` | NEW `Moire` gear + km/h (`1024 × 1024` Volt) | `+1,060,864 B` | unchanged (Volt) | `972` |
| `POR_CaymanGTS_15` | UPGRADED adds `DG5` mph speed (`1024 × 1024` Volt) | `+20,480 B` | unchanged (Volt) | `1,366` |
| `LAM_GallardoLP570_11` | NEW `Horizon_A` gear + `AnalogGear` (`1024 × 1024` Volt) | `+1,052,672 B` | unchanged (Volt) | `1,737` |
| `BEN_ContinentalSS_17` | NEW `Horizon_A` gear + `Horizon_A` mph (`1024 × 1024` Volt) | `+1,052,672 B` | unchanged (Volt) | `8,362` |
| `FOR_RangerT6_14` | NEW `Horizon_A` gear + `30L` tach (`2048 × 2048` v2) | `+4,198,400 B` | `+dash_shaders_v2` | `7,280` |
| `KTM_XBowGT4_18` | NEW `Horizon_A` gear + km/h + `1L` wipe (`2048 × 2048` v3) | `+4,210,688 B` | `+dash_shaders_v3` | `6,705` |
| `ast_vulcan_16` | UPGRADED adds `Horizon_A` gear + km/h (`8i / 42L` tach, `2048 × 2048` v2) | `+3,940,352 B` | `v1 -> v2` | `9,177` |
| `VW_34_BeetleGRC_17` | UPGRADED adds `Horizon_A` gear + `52L` tach (`2048 × 2048` v2) | `+3,149,824 B` | `+dash_shaders_v2` | `6,414` |
| `FER_F12_13` | CONTROL (`2048 × 2048` v2) | `+0 B` (identical) | unchanged | `0` |
| `MAZ_MX5_16` | CONTROL (`1024 × 1024` Volt) | `+0 B` (identical) | unchanged | `0` |

All 10 changed cars leave VEHC kinds `0` and `2` `100%` byte-identical; both
controls (`FER_F12_13`, `MAZ_MX5_16`) are `100%` byte-identical across all
`.dsfcar` members and VEHC kinds `0 / 1 / 2`.

Still open in #935: **Part 9H / Batch 5D** (static `{Binding Fuel}` fallback),
`LineHeight` overrides (`AUD_RS3_11`, `AUD_RS4Avant_13`, `AUD_RS4_06` —
`NO-GO`), kerning, proportional `DG4_PF_Ronda_Seven` `{Binding Speed}`,
`TextAlignment="Center"` `{Binding Speed}`, and structural/shader-ceiling
features (animated non-DSF telemetry, `ColorAnimation`, circular rotating-arc
`Tach`, non-linear `AnalogSpeed`, on-crop `Path`/`ImageBrush`/`GradientBrush`/
`OpacityMask`/`ClipToBounds`/`Image.Clip`).

## Rank 5 Batch 5D: static full-tank `{Binding Fuel}` evaluation at `SeekPct = 1.0` (Part 9H, #935, confirmed-static)

`convert.fh4_gauges` implements Rank 5 Batch 5D from the #935 DX11 blueprint
(`#issuecomment-8203170773`) across `storyboards.py`, `geometry.py`,
`canvas.py`, and `tach.py` with zero fitted constants, zero new GPCH shaders,
zero ASI changes, zero per-car exceptions, and zero BC3 4 × 4 atlas block
overlaps. Across all 485 single-XAML FH4 player pages, live digital dash
coverage advances from **185 -> 197** selected in `find()` (**+12** new
3D-bound host-free cars, **+1** upgraded 3D-bound car, **`184 / 185`**
existing panels hash-identical, **`0`** lost, **`0`** regressed, **`0`**
errors), reaching `#935`'s zero-new-shader / zero-ASI plateau at **`197`**
live digital panels.

### Confirmed-static rule (zero fitting)

- **Static full-tank `{Binding Fuel}` evaluation (`SeekPct = 1.0`, `KeyTime <= 1.0`,
  strictly exclusive; `storyboards.py`: `_parse_fuel_static`,
  `_parse_fuel_track`, `_fuel_sb_keys_exclusive`; `geometry.py`:
  `_parse_affine_rt`, `_element_affine_matrix`, `_apply_tg_overrides`;
  `canvas.py` / `tach.py`: `_fuel_vis_op`, `_is_fuel_zero_op`)**:
  - **Derived source**: DSF has no fuel consumption (constant 100% full tank,
    matching `cockpit.parked_gauge_param("fuel") == 1.0` and `digital_dash`
    `METER_FUEL` at spawn `#504`). FH4 evaluates `<StoryboardController
    SeekPct="{Binding Fuel}"/>` at `SeekPct = 1.0` in free roam and across all
    checked `digitalGaugeCapture.swatchbin` captures.
  - **Frozen `fuel_t1` override map in `_page_context`**: parses strictly
    exclusive `{Binding Fuel}` storyboards into an immutable
    `MappingProxyType[target, MappingProxyType[prop, val]]` without mutating
    the XML tree. Standard Blend/AVUI `<EventTrigger
    RoutedEvent="FrameworkElement.Loaded"><BeginStoryboard .../></EventTrigger>`
    clock initializers on the Fuel storyboard are recognized; any other
    `StoryboardController`, `EventFireTrigger`, or non-`Loaded`
    `BeginStoryboard` referencing a Fuel storyboard fails closed.
  - **Strict fail-closed guards**: rejects the Fuel storyboard if any target is
    shared with (or is an ancestor/descendant of) any other active storyboard
    target (skips `LEX_LFA_10`'s `Fill1`, shared with `Start Up Animation`),
    if any page trigger/unkeyed `Style`/`ControlTemplate`/`VisualState` is
    present, if any storyboard or track has non-single-play or non-default
    timing (`RepeatBehavior`, `AutoReverse`, `BeginTime != 0`, `SpeedRatio != 1`,
    `FillBehavior != HoldEnd`, `Duration`, `By`, `From`, `To`, `IsAdditive`,
    `IsCumulative`, `AccelerationRatio`, `DecelerationRatio`, `KeySpline`,
    `EasingFunction`), if any keyframe has `KeyTime > 1.0` (skips the 4 BMW
    `KeyTime = 1.2` pages: `BMW_M5_12`, `BMW_M6_13`, `BMW_M6_HE_13`,
    `bmw_x6m_16`) or non-strictly-increasing / unparseable `KeyTime`, or if any
    track targets an unsupported property outside Tier 1 (`Visibility`,
    `Opacity`) and Tier 2 (`TransformGroup` child `ScaleX`, `ScaleY`, `Angle`,
    `TranslateX`, `TranslateY` on `Rectangle` / `Image` / `Canvas`, verified
    against the unique child index and transform type; Tier 3 `Width` /
    `Height` / `Canvas.Left` / `Canvas.Top` / `Color` has `0` roster yield and
    remains blocked).
  - **Exact `t = 1.0` evaluation**: since all validated keyframes satisfy
    `0.0 <= KeyTime <= 1.0` with `FillBehavior="HoldEnd"`, both `t = 1.0` and
    `t = SeekPct * natural_duration` evaluate identically to `kfs[-1]`.
    `Visibility`, `Opacity`, and `TransformGroup` overrides (preserving any
    static `SkewTransform` / `CenterX` / `CenterY`) are applied before culling
    and compositing on both Volt (`canvas.py`) and `FORZA_Dashboard`
    (`tach.py`) paths; singular `ScaleX == 0` / `ScaleY == 0` fails closed
    on-crop.

### Capture spot-checks (`digitalGaugeCapture.swatchbin`, red channel, `<= 1 byte`)

| Car | Capture res | Checked Fuel / base region | Samples | Median err | `<= 1 byte` | Notes |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `ALF_8C_08` | `1280 × 720` | `Cell_1..Cell_8` box (`[582..708, 380..407]`) | `3,402` (`3,213` bright) | `0.0` | `100.0%` (`max=1`) | `pred_mean=244.2` vs `ref_mean=244.2` |
| `JAG_FTypeCoupe_15` | `640 × 360` | `Fuel_Fill` (`ScaleY=1.0`, `[359..367, 156..225]`) | `552` (`528` bright) | `0.0` | `100.0%` (`max=1`, bright `max=0`) | `pred_mean=255.0` vs `ref_mean=255.0` |
| `CHE_CorvetteZR1_95` | `640 × 360` | `Cell2..Cell12` box (`[315..355, 167..249]`) | `3,280` (`880` bright) | `0.0` (`0.5` bright) | `100.0%` (`max=1`) | `pred_mean=208.0` vs `ref_mean=208.5` |
| `FER_Enzo_02` | `640 × 360` | `speed.comp` (`Fuel_Gauge` `TranslateX=+149`) | `51,352` (`20,662` bright) | `0.0` | `98.6%` (`96.8%` bright) | `Fuel_Gauge` box (`n=140`): `p50=0.0`, `pred_mean=206.8` vs `ref_mean=211.2` |
| `CAN_Maverick_18` | `640 × 360` | `Cell_6` (`KeyTime="0:0:1"`) | — | — | — | `Cell_6` lit (`pred_p90=143.0` vs `ref_p90=138.0`) |

### 485-page replay and paired 9-car `--host-free` verification (Part 9H)

Full replay across all 485 single-XAML FH4 player pages on `ocean` (`nice -n
19`, `/srv/dsfforza/runs/part9h/{before,after}.json`, `e18184d3` before vs
Part 9H after; `470` with display meshes, `0` errors, `0` BC3 4 × 4 block
overlaps across all `197` live panels):

- **Coverage**: **185 -> 197** selected in `find()` (**+12** new 3D-bound
  host-free cars, **+1** upgraded 3D-bound car, **`184 / 185`** existing panels
  hash-identical, **`0`** lost, **`0`** regressed):
  - **+12 new 3D-bound cars (all pure Volt, `0` new GPCH shaders)**:
    - `ALF_8C_08` & `ALF_8C_HE_08` (`512 × 512` Volt, `114` tris, `Horizon_A`
      live gear; `Cell_1..Cell_8` `Visibility`);
    - `CAN_Maverick_18` (`1024 × 1024` Volt, `367` tris, `DG5_QuartzMS` live
      gear + `DG5_QuartzMS` live mph speed; `Cell_1..Cell_6` `Visibility` incl.
      `KeyTime=1.0`);
    - `CHE_CorvetteZR1_95` (`2048 × 2048` Volt, `93` tris, `DG2_LCD` live mph
      speed; `Cell2..Cell12` `Visibility`);
    - `FOR_F150Raptor_17` (`1024 × 512` Volt, `48` tris, `AnalogGear` live
      gear; `Fuel_Color` `RotateTransform.Angle` + `Fuel_Color_2` `Visibility`);
    - `GTA_Spano_16` (`512 × 512` Volt, `92` tris, `AnalogGear` live gear;
      combined `Visibility` + `ScaleX` + `Angle` + `TranslateX` + `TranslateY`);
    - `JAG_FTypeCoupe_15` (`512 × 512` Volt, `108` tris),
      `JAG_FTypeProject7_16` (`512 × 512` Volt, `298` tris), and `jag_xes_15`
      (`512 × 512` Volt, `256` tris) (`AnalogGear` live gear + `Moire` live mph
      speed; `Fuel_Fill` `ScaleY`);
    - `QUA_Regalia_23` & `QUA_RegaliaTypeD_23` (`1024 × 1024` Volt, `26` tris,
      `AnalogGear` live gear; `Fill` `RotateTransform.Angle`);
    - `RAM_PowerWagon_17` (`1024 × 1024` Volt, `241` tris, `AnalogGear` live
      gear + `Horizon_A` live mph speed; `Low_Fuel` `Visibility="Hidden"` at
      `t = 1.0`).
  - **+1 upgraded 3D-bound car**:
    - `FER_Enzo_02` (`1024 × 1024` Volt, `14 -> 154` tris: adds `Horizon_A`
      live km/h speed MFD alongside existing `DG2_LCD` live gear; `Fuel_Gauge`
      `TranslateX = +149`).

Matched 9-car paired `--host-free` builds on `ocean`
(`/srv/dsfforza/runs/part9h/{pkg_before,pkg_after}`, shared manifest
`specifications.json`, **`18 / 18` `dsfcar.validate == []`**, **`18 / 18`
`upvh lint` `0 problem(s)`**; offline `1280 × 720` physical `DAY` DriverEye
renders via `car_render.load_scene` + `render_compare.cockpit_camera`):

| Car | Delta | VEHC kind 1 delta | `requires` delta | Changed DriverEye px |
| --- | --- | ---: | --- | ---: |
| `ALF_8C_08` | NEW `Horizon_A` gear (`512 × 512` Volt, `114` tris) | `+270,336 B` | unchanged (Volt) | `2,630` |
| `CHE_CorvetteZR1_95` | NEW `DG2_LCD` mph speed (`2048 × 2048` Volt, `93` tris) | `+4,198,400 B` | unchanged (Volt) | `3,282` |
| `FOR_F150Raptor_17` | NEW `AnalogGear` (`1024 × 512` Volt, `48` tris) | `+528,384 B` | unchanged (Volt) | `9,833` |
| `JAG_FTypeCoupe_15` | NEW `AnalogGear` + `Moire` mph (`512 × 512` Volt, `108` tris) | `+266,240 B` | unchanged (Volt) | `7,716` |
| `QUA_Regalia_23` | NEW `AnalogGear` (`1024 × 1024` Volt, `26` tris) | `+1,060,864 B` | unchanged (Volt) | `1,572` |
| `RAM_PowerWagon_17` | NEW `AnalogGear` + `Horizon_A` mph (`1024 × 1024` Volt, `241` tris) | `+1,056,768 B` | unchanged (Volt) | `6,020` |
| `FER_Enzo_02` | UPGRADED adds `Horizon_A` km/h (`1024 × 1024` Volt, `14 -> 154` tris) | `+4,096 B` | unchanged (Volt) | `7,466` |
| `FER_F12_13` | CONTROL (`2048 × 2048` v2) | `+0 B` (identical) | unchanged | `0` |
| `MAZ_MX5_16` | CONTROL (`1024 × 1024` Volt) | `+0 B` (identical) | unchanged | `0` |

All 7 changed cars leave VEHC kinds `0` and `2` `100%` byte-identical; both
controls (`FER_F12_13`, `MAZ_MX5_16`) are `100%` byte-identical across all
`.dsfcar` members and VEHC kinds `0 / 1 / 2`.

With Batch 5D landed, `#935` reaches its confirmed-static **zero-new-shader /
zero-ASI plateau at `197` live FH4 digital panels**. Remaining unselected cars
require either new shaders/ASI support (`TextAlignment="Center"`/`"Left"`
`{Binding Speed}`, proportional `DG4_PF_Ronda_Seven` `{Binding Speed}`,
non-linear/multi-track `Tach`/`AnalogSpeed` needles, `ColorAnimation`,
`VisualState(Night)`), runtime proof (`LineHeight` overrides — `NO-GO`), or
unsupported geometry/compositing (`island:winding`, `< 4 px` BC3 overlap,
on-crop `Path`/`ImageBrush`/`GradientBrush`/`OpacityMask`/`ClipToBounds`).
