# FH4 analogue gauge endpoints (#924)

## Evidence from the animation graph (confirmed static)

The stock Steam 1.478.564.0 survey covers the 759 player archives listed in
`out/fh4-stock/all/specifications.json`. `Data_Car.GaugeID` is -1 for all
783 scenes. The 1997 RX-7's `UI/MAZ_RX7_97.xaml` sets digital MaxSpeed 120
and MaxRpm 10000. Its analogue face reads 180 km/h and 9000 rpm. The stock
engine limit describes the drivetrain. None of these fields identifies
the analogue scale.

Open the sole `Animations/*.gsf` in each car ZIP. This is a Granny 7 state
machine with a typed graph. The reader handles the 169 little-endian
32-bit graphs and 589 little-endian 64-bit graphs with eight sections.
The remaining DON_D8GTO_13 has one section and no speedometer or
tachometer GR2. Its graph is skipped.

The file header specifies the type section, root and tag 0x806574E2. As in
[the GR2 clip reader](fh4-native.md), bytes 104 onward are covered by the
file CRC. The two relevant raw sections are 0 (graph data) and 6 (types).
Each relocation gives three little-endian u32s, field position, target
section and offset in that section. Offsets below are within section 0.
Use pointer width P from the Granny magic. Follow section 6 name references
to `ContextUID_*` at +4 of the first member of each node type. In data,
the variant pair pointing to that type and its instance has two pointers
of width P. This identifies the class even when its user-visible node
label is only "Time select" or "Linear Eq.".

- A node starts with its four-byte ContextUID, the nodeToken reference
  at +4 and its own payload reference at +4+P. NodeToken holds a Name,
  NameIsDefault and two editor coordinates, then InputEdges at +P+12
  and OutputEdges at +2P+16. Each array is a u32 count and a pointer.
- Each edge takes 16+3P bytes. After its name, type, internal flag and
  forward index, its OtherNode variant stores the instance at +12+2P.
  OtherNodeEdge is a u32 at +12+3P.
- For a `timeselect`, follow Pose to `anim_source`, then the slot pointer
  at the start of that payload and its Name. Match speedometer or
  tachometer. Follow Time to `linear_equation`. TimeIsUnitRelative in
  the time selector must be 1. The equation contains f32 AValue and
  BValue. Read a positive slope and zero bias only.
- Follow the equation's Input to the linked socket through blend_graph
  and state_machine records until reaching `parameters` named gauges.
  The output edge and corresponding Parameters array element share an
  index. Require speed for speedometer and tach for tachometer. A record
  has six floats and three integers, 36 bytes. MinValue is +0 and
  MaxValue +8. Require zero to a positive finite maximum. Reject cycles
  and disconnected inputs. A missing OtherNode relocation on Pose has no
  associated clip. A disconnected Time input disqualifies the identified
  dial only. Synthetic graphs exercise both cases at both pointer widths.
  The 759-car survey was unchanged. Where multiple selectors address the same
  slot, require the same equation and maximum across all branches.

On MAZ_MX5_16 the parameter node at 0x1d4 has records at 0x2a8 in speed,
tach order. Autovista speed and tach use equation payloads 0x17c0 and
0x1a64. InRace_Focus uses 0x4720 and 0x49b8. Both branches give the same
pairs (0.006666666828095913, 0) and (0.125, 0). On MAZ_Miata_94 at
0xf9d4 the records run tach, speed, fuel. The 1990 RX-7 records at
0x123d4 instead run boost, fuel, speed, tach.

## Face checks and DSF conversion

The graph's speed input is mph and tach is thousands of rpm. Check the
predicted full scale at unit time (1 / AValue) against MaxValue and the
diffuse artwork selected by the bound gauge material. The local face
crops in `out/fh4-gauges-research` use the media name with suffix 1.jpg.
On the MX-5 the outer mph marks continue one tick past the 140 label
and its inner metric scale ends at 240. The Miata's outer scale ends at
140 mph. The RX-7 and Impreza show metric faces. The graph's 112 mph is
180.25 km/h, within the precision of the integer mph source. The
converter uses the authored value.

| Archive | Gauge face | GSF speed / tach | GR2 sweep in degrees | DSF integer degrees per 80 mph / 5000 rpm |
| --- | --- | --- | --- | --- |
| MAZ_MX5_16 | 150 mph / 8000 | 150 / 8 | 268.29 / 260.87 | 143 / 163 |
| MAZ_Miata_94 | 140 mph / 8000 | 140 / 8 | 267.38 / 267.06 | 153 / 167 |
| MAZ_RX7_90 | 180 km/h / 8000 | 112 / 8 | 266.12 / 266.22 | 190 / 166 |
| SUB_Impreza22b_98 | 180 km/h / 9000 | 112 / 9 | 256.57 / 257.54 | 183 / 143 |

DSF uses one angular slope per gauge (Driver.exe 0x00891670, see
[cockpit](cockpit.md#calibration-and-converter-rules)). Convert both
independent endpoint fields to mph or rpm, then require identical
`GaugeCalibration` top marks rounded to tenths and identical integer
sweep encodings. These are the converter's stored precisions. Use the
declared maximum for the accepted pair. The source GR2 provides the
angle between the start and end orientations, keeping the long arc.

GR2 motion within the clip can be nonlinear even for a linear time
equation. At half clip time the MX-5's speed and tach have turned 134.15
and 130.43 degrees, matching half their endpoint angles to 0.01 degree.
The Miata tach has turned 120.59 degrees, while a constant slope would
give 133.53. DSF cannot reproduce that intermediate shape with one
sweep. These checks establish endpoints only.

## Coverage and exclusions

Survey with `fh4_gsf.read_archive`, then `fh4.motion` for the named
GR2 clip and bone, `needle_arc` and `fh4_gsf.dial_limit`. The local
`out/fh4-gauges-research/final.json` records maxima, coefficients,
sweeps, encoded values and intermediate angles. The input geometry
survey in `geometry.json` reads the stock Dash and Gauges parts and
needle models at exterior LOD 1. Compare the part prefix with the
animated bone and check all matched meshes have a common pivot.

| Stage | Speed | Tach |
| --- | ---: | ---: |
| Named bone and conventional GR2 clip, before graph checks | 514 | 516 |
| Linear GSF graph, before clip checks | 264 | 347 |
| Both graph and clip | 259 | 337 |
| Both endpoint fields agree at DSF precision | 257 | 336 |
| Strict Dash screen with matching mesh set, bone, material and pivot | 250 | 320 |

The last screen is a source survey, prior to DSF host assignment. It
finds 192 cars with both, 58 speed only and 128 tach only. The 1997
RX-7 retains its separately measured endpoints when explicitly supplied.

- FER_GTO_84 declares 199 and 10 but its equations imply 200 and 9.
  NIS_370Z_10 declares 220 while its equation implies 200 and the printed
  speed scale ends at 180 mph. These disagree and are left out.
- Some 2017 and 2018 Camaros bind meshes labelled speed to boneTach and
  vice versa. The Hennessey 6x6 and F-150 Raptor also have mismatched
  bindings. A named clip alone cannot identify safe moving geometry.
- A `linear_remap` needs the table and motion checks below. The 1997
  RX-7's LE32 speed remap at
  0x27dc has six points, including (7021, 4004), and tach at 0x2a70 has
  eleven. On AUD_RS4_01 the speed graph has MaxValue 320 but its final
  pair is (40754, 65535). Direct use of MaxValue would ignore where the
  graph reaches full travel. The reader leaves these cases static unless
  the caller provides a manual calibration.

## Conversion check

The converter resolves each dial separately before dividing the cockpit
into moving and fixed parts. A missing automatic clip leaves that part
in the cabin. A missing explicitly requested clip fails the build. The
mesh prefix and animated bone must identify the same dial on all its
visible Dash meshes at the closest exterior LOD. A conflicting pivot
or a needle in a different gauge section disqualifies that dial.

Running the converter's own input and binding functions over 759 archives
in `out/fh4-next/gauges.json` reproduced every entry in `eligible-final.json`.
In the eight builds under `out/fh4-next/after`, the cockpit hierarchy
reports speed and tach sweep words of 82 and 141 for AST_DBS_09, 153
and 167 for MAZ_Miata_94, 143 and 163 for MAZ_MX5_16 and 183 and 143
for SUB_Impreza22b_98. The other four kept static dials. A separate
MAZ_RX7_97 build in `out/fh4-next/manual` retained its printed endpoints
of 180 km/h (111.8 mph) and 9000 rpm. The roster survey counts source
eligibility. The builds check the DSF output on these samples.

## Full-range identity tables (#924, confirmed static)

Follow the same unit-relative selector and gauges parameter edges as for
an equation. The third member in the `ContextUID_linear_remap` type is a
reference to `linear_remapToken`. Its first field, `RemapPoints`, is a
Granny array (type 3) of two type-16 scalar fields, x then y. The section
6 member stride is 20 + 3P. In section 0 read a u32 count and a relocated
P-byte pointer at the payload, then four bytes per pair, little-endian
u16 x and u16 y. On HUM_H1AlphaOpenTop_06 the array field's schema is at
0x1780, with x at 0x17c0 and y at 0x17e0. On AMC_Hornet_74 (LE64) the
same offsets are 0x1e14, 0x1e6c and 0x1e98.

### Axis and scale

The prediction is that x spans the parameter range and y spans relative
clip time, both divided by 65535. Check this on **non-identity** tables
where the axes are distinguishable. For MAZ_RX7_97 speed the animation
duration and step (two f32s at animation + 8) give N = round(duration /
step) = 360. For each interior code q, test whether the closed interval
[qN/65535, (q+1)N/65535] contains an integer. The four y codes contain
steps 22, 62, 236 and 320. None of the x codes contain a step. Scaling
x by MaxValue instead gives intervals containing 12, 24, 74.5 and
99.4 mph. The tach gives N = 1800 and all nine y codes contain a step.
The corresponding x intervals contain 500 rpm and every 1000 rpm from
1000 to 8000.

Repeat once per family and car on the 759 stock player archives,
requiring a bound needle, two identical unit-relative full-range tables,
strict increase on both axes and a valid parameter. Excluding identities
leaves 149 speed and 105 tach tables. 752/755 speed and 522/522 tach y
codes contain whole steps. The other three contain half steps on
LOT_ElanSprint_72. Dividing by 65536 gives only 474/755 and 325/522.
These checks leave the runtime interpolation between distinct marks open.

The two H1 Alphas supply a separate identity check. Compare indexed
positions and UVs on the four Dash needle draws (96 triangles per dial),
pivots, GR2 orientation knots, controls and basis. Each matches between
the two cars. The gauge textures differ. HUM_H1Alpha_06 uses equations
with AValue 0.01 and 0.2. On the Open Top, both speed tables (0x33e0,
0xa2c4) and both tach tables (0x3674, 0xa550) start at (0,0) and end at
(65535,65535). The only interior pair is (6553,6553) for speed and
(13107,13107) for tach. Both cars declare maxima of 100 mph and 5 krpm.
Thus the identity predicts the same relative time, input / MaxValue,
and the same DSF words, 221 and 271, from sweeps of 276.0943 and 270.9442
degrees. The common report label “GSF linear equation” describes the
reduced function. For a remap its coefficient is derived from MaxValue,
so the reciprocal check alone supplies no independent evidence.

### Check the motion before reducing a table

Accept only two agreeing selectors with the same complete code sequence
and maximum, a single Input and Output, and x = y strictly increasing
from 0 to 65535. Mixing an equation and a remap disqualifies the dial.
Keep the existing clip, bone, material and common pivot checks.

Let S be MaxValue divided by the DSF unit (80 mph or 5 krpm). One
integer sweep count changes the full-scale angle by S degrees. Take
W = round(GR2 sweep / S) directly from the endpoints. At every
t = q / 65535, q = 0 through 65535, sample the GR2 orientation at
t times duration. Compare its normalized quaternion with the constant
rotation through t W S degrees in the great-circle plane of the first
and last controls. Preserve the signs to keep the long arc. Twice the
arccosine of the dot product measures rotation error including axis drift.
Require it to be below half a count at full scale (S/2 degrees) across
this grid. At each nonzero authored mark also require it below half a
count at that input (t S/2). These are conservative acceptance checks
based on the packed integer precision. They neither adjust W nor prove
continuous equality between grid samples.

The Open Top's maximum errors are 0.156 and 0.071 degrees. SHE_1000_12
speed misses by 28.27 degrees despite an identity table. NSH_MetropolitanHW_57
tach has just the two corners yet misses by 9.06 degrees between them.
TVR_TuscanS_01 speed passes the full-scale bound but needs a different
word at code 3276. The 1997 RX-7 fails earlier on both tables. At its
speed pair (7021,4004) the clip turns 15.421 degrees near 12 mph, where
endpoint word 181 would overshoot by 11.727 degrees.

### Stock verification

Run `dial_inputs(z, None, None)` and `dial_bindings` over stock Dash and
Gauges parts as above. The paired run on 6779d2eb starts one speed-only
car above the earlier geometry survey. It checks all prior inputs and
pivots for equality. Seven of 43 graph identities lack a usable clip.
Of the remaining 36, 15 fail the motion checks. The 21 additions span
45 meshes and 2015 triangles on 20 previously static cars. The source
projections in `out/identity/needles.jpg` show every newly eligible mesh
at rest, half and full input around its bound pivot.

| Automatic binding | Before | After |
| --- | ---: | ---: |
| Speed | 251 | 259 |
| Tach | 320 | 333 |
| Both | 192 | 193 |
| Either | 379 | 399 |

Matched six-car `fh4 fleet` builds in `out/identity/before` and
`out/identity/after` verify the packed UPVH and the triangles drawn with
the Dials material. The Open Top gains 96 faces on each ID with the
predicted words. AMC_Hornet_74 gains 88 speed faces (199) and
ASC_KZ1R_12 gains 61 tach faces (169). HUM_H1Alpha_06, MAZ_RX7_97
and SHE_1000_12 keep identical visual digests. Existing equation and
explicit calibrations still have their original endpoint semantics.
