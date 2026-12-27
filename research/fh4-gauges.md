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

## Opposing automatic sweeps (#924, confirmed static)

The endpoint quaternion difference `last conjugate(first)` gives a
rotation vector in the hand's **parent** frame. The modelbin hand
transform has already accumulated the parent. The parent can turn the
axis around even when the positive sweep word and dial maximum are
correct. See the [scene skeleton](fh4-skeleton.md) for the independent
bind hierarchy and [face comparison](https://github.com/xob0t/driversf-forza/issues/924#issuecomment-7990122437)
for the seven affected hands.

### Direction and tilt

Let a be the existing `needle_arc` unit direction. It includes the axial
reflection det(B) B and preserves signed quaternion travel past 180 degrees.
B here flips Z. Let H be the hand's parent world bind before placement.
With identity placement, R is the linear part of B H inverse(B). The
source direction b is normalize(R a). Recover the existing DSF axis u
by encoding the placed normal into the float32 seat quaternion, rotating
+Z and undoing the placement half turn. DSF rotates about that axis with
positive slope k (Driver.exe 0x008A2610).

For a fixed axis line and source angular velocity w per input, the squared
error of k u minus that of -k u is -4 k dot(u,w). Thus a negative
integrated projection identifies opposing travel. Only consider a change
if both dot(u,b) and dot(a,b) are negative. Disagreement or zero is
ambiguous. Preserve all agreeing channels, including counterclockwise
dials. For an opposing hand use b itself. Negating a retains the wrong
tilt. On AUD_RS6_09 tach that leaves 66.09 degrees of tilt. At 1,025
evenly spaced inputs, the vertex farthest from the pivot in the dial
plane travels just 13.34 degrees net with 52.22 degrees backwards.
Using b gives 262.40 degrees against 262.35 in the source.

### Guards without dense sampling

Work on already bound automatic hands. Read one scene skeleton per car
and reuse the decoded clip and track. Require one matching hand track,
an unambiguous model group, matching basis, identity placements, zero
track flags and no ancestor track in that group. Test that R is a proper
rotation allowing float32 accumulation error in both matrix chains of
R transpose times R. Require a constant pivot and identity scale for
the candidate. Preserve manual inputs. Bad scene data leave both axes
intact. A failed clip check affects only its hand and logs a warning.

For a candidate also verify the **sign throughout the quadratic spans**.
For normalized span coordinate x, the three weights in
`forza_gr2.Curve._sample_fast` are A = a0 (1-x)^2, C = c0 x^2 and
D = 1-A-C, in order A, D, C. Both a0 and c0 are span length divided
by the corresponding two-span length, in [0,1]. The ends extend the
outer controls. For the unnormalized quaternion q the angular velocity
is proportional to vector(q' conjugate(q)) / norm(q)^2. The coefficients
of the three ordered pair increments are

```text
A D' - A' D = 2 a0 (1-x) (1-c0 x)
D C' - D' C = 2 c0 x (1-a0 (1-x))
A C' - A' C = 2 a0 c0 x (1-x)
```

They are nonnegative. Adjacent positive quaternion dots keep the blend
in the middle control's hemisphere. With increasing knots from zero,
check each control pair one or two indices apart. Transport the vector
part of later times conjugate(earlier) by R det(B) B. Require negative
projection on the old stored axis and positive on the proposed one.
This sufficient test rejects ambiguous candidates without fitting a
cutoff or sampling the input grid during conversion.

### Offline verification

Repeat the stock verification above. Accumulate adjacent spatial
quaternion increments over 65,536 equally spaced GSF inputs per hand,
applying the equation or identity remap. Cross-check using adjacent
world matrix deltas at 33 inputs. Both net signs agree with the endpoint
test on all 592. The seven negative dots span -0.999985 to -0.405248.
The other 585 are at least +0.996484, including all 14 true
counterclockwise hands. These ranges describe the survey. Dually speed
has some backwards movement but positive net travel and stays unchanged.

At 33 inputs compare indexed hand vertices to source playback, holding
bind pose, pivot and sweep word fixed. Errors are peak 3D displacement
in mm. The last column counts peak hidden hand pixels at 33 actual VO3D
clamp inputs against retained static opaque interiors, in order source,
current and transported, at the UPVH eye, 480 square and 16 degrees
horizontal field.

| Hand | Current | Negated | Transported | Packed hidden |
| --- | ---: | ---: | ---: | --- |
| LAN_037Stradale_82 speed | 82.29 | 10.90 | 0.46 | 7 / 77 / 11 |
| LAN_037Stradale_82 tach | 82.33 | 9.96 | 0.26 | 11 / 76 / 12 |
| AUD_RS6_09 tach | 95.09 | 83.19 | 0.05 | 13 / 810 / 14 |
| POR_CarreraGT_03 speed | 71.74 | 11.29 | 0.84 | 0 / 79 / 1 |
| POR_CarreraGT_03 tach | 82.49 | 0.56 | 0.33 | 0 / 9 / 0 |
| JAG_FTypeCoupe_15 tach | 97.44 | 5.17 | 0.10 | 31 / 16 / 30 |
| PLY_AtomicPunkBJ_59 speed | 58.31 | 17.24 | 0.09 | 16 / 223 / 17 |

The Jaguar can lose 23 more pixels than current at an individual input.
Across the seven the largest same-input excess over source is seven
pixels on packed interiors and two on source gauge faces alone. These
are geometric tests before runtime verification. The Hoonigan Nova
has an identity parent and a 133.8834-degree first-key offset. Its
initial reading and off-axis motion remain open in #1007.

### Integrated stock and package checks

Across 759 ZIPs, run `dial_inputs` with clip capture, bind the stock
DriverEye Dash and Gauges parts, then call `corrected_inputs` and `gauges`.
The correction read 399 skeletons and no additional clips, matched all
592 predicted float32 quaternions and emitted no warnings. The correction
alone took 17.90 s wall and 17.52 s CPU on one Idle slot including ZIP
reads, median 43.7 ms and p90 56.3 ms per bound car. Overriding each
affected scale individually preserved that hand. Overriding both on
MAZ_RX7_97 skipped the skeleton. The shared motion reader gave identical
durations, bases and 10,625 tick matrices on 89 headlamp clips and the
same four unsupported results.

Build with `uv run dsff fh4 fleet $cars --db $db --jobs 2 --out $out`
on 210b50cf and the candidate. Append one `--car` per distinct car in
table order, then PAG_Huayra_12 and CHE_HooniganNova_72. Merge each set
in order with IDs 1 to 7. Both packages and merged fleets differ in
vehicle payload only at the seven predicted seat quaternions
(`UPVH.seats + 48 * seat + 16`, 16 bytes each). Both controls, package
images and generated Lua are byte-identical. At 33 VO3D inputs per hand,
compare the packed grid vertices turned by `previews.gauge_pose` with
the corresponding source vertices driven by the scene and clip. Peak
errors on the seven fall from 58.38–97.48 mm to 0.19–1.00 mm and
reproduce the hidden counts above. The [matched crops](https://github.com/xob0t/driversf-forza/issues/924#issuecomment-7991559178)
use 80 mph and 5,000 rpm. The 037 and RS 6 still lack printed scales
in both crops (#986).

`render_compare diff` found five changed digests, two unchanged and no
static region differences for Lancia, Audi or Porsche. Jaguar and
Plymouth lack reference cache folders. Direct packed renders on those
two matched in RGB and alpha in all 11 static view and lighting
combinations per car. Local `out/sign` contains `travel.jsonl`,
`integrated.jsonl`, `actual.jsonl`, `vm-reference.json`, `before`,
`after`, `rc/diff.json` and `static.log`. Runtime verification is open.

## First-key start poses (#1007, confirmed static and runtime)

A bound Dash needle mesh is stored at the skeleton bind pose
$W_{\text{bind}} = H L_{\text{bind}}$, while its GR2 clip starts at
local transform $G(0)$ at playback time $t = 0$. When $G(0) \neq
L_{\text{bind}}$ — in rotation (e.g. `CHE_HooniganNova_72` speed,
133.8834°; `VW_Beetle_66` speed, 179.2426°; `BMW_E46M3_05` tach,
123.1684°) or in local pivot translation (e.g. `FER_F12tdf_15` tach,
13.4963 mm; `PON_FirebirdTransAm_77` tach, 2.7870 mm) — leaving the
rest mesh at bind puts DSF's zero reading on the wrong dial mark or
off the hub.

### Derived start-pose transform

With common art basis $B = \operatorname{diag}(1, 1, -1, 1)$
($B^{-1} = B$), identity scene and group placements, parent world bind
$H$ (`hand.parent_world`), stored inverse world bind $K$
(`hand.inverse_world`) and first-key local matrix $G(0) =
\text{track.matrix}(0)$, the Forza-space deformation from bind to
playback zero and the corresponding rotation pivot are:

```text
D0 = B H G(0) K B
p0 = (B H G(0))[:3, 3]
```

Every subsequent pose along the clip satisfies
$B H G(t) K B = (B H G(t) G(0)^{-1} H^{-1} B) D_0$, so with a constant
local pivot (`len(track.position.controls) == 1`) and identity scale,
transforming rest vertices by $D_0$ (and normals by $D_{0,:3,:3}$,
renormalized) and setting the gauge pivot to $p_0$ places playback zero
on Forza's exact $t = 0$ pose and rotates about the animation's own
pivot. Updating vertices without $p_0$ doubles the error on translated
pivots (`FER_F12tdf_15`: 13.53 mm → 26.99 mm vs 0.17 mm with $p_0$).

`fh4_needles.corrected_dials` reuses the single scene skeleton read per
car and runs after `dial_bindings` on bound automatic hands. Before
applying `(D0, p0)` it requires: the existing parent rigidity and
no-animated-ancestor checks (`_parent`), `knots[0] == 0` with finite
nonzero first orientation control, constant local position, identity
scale, `W_bind @ K ≈ I` and `pivots[family] ≈ (B @ W_bind)[:3, 3]`
within float32 chain roundoff, and a proper rigid `D0[:3, :3]`. When
`p0` agrees with `pivots[family]` within that same float32 accumulation
bound, the original pivot is preserved verbatim so unchanged cars keep
byte-identical UPVH records. Any guard failure warns and leaves that
hand's axis, pivot and rest section untouched without affecting the
other dial.

### 759-car roster survey and offline depth checks

Across all 759 stock player archives:

- **Bound automatic hands (592 hands across 399 cars)**: Dash modelbin
  bind matches the scene skeleton bind to 0.0001 mm on all 592 hands;
  `max |W_bind @ K - I| = 9.013e-7`, `max |R0.T @ R0 - I| = 1.158e-6`,
  and 0/592 fail any track or rigidity guard (`corrected_dials` logged
  0 warnings across 399 cars; 22.50 s CPU total, ~56 ms/car CPU).
- **Changed bound hands**: 165 hands across 144 cars change at least
  one quantized DSF vertex (1/4096 m grid) or move pivot ≥ 0.01 mm
  (427 bound hands are quantized-identical; 360 cars without automatic
  bound needles are untouched). 59 hands (53 cars) have first-key
  displacement ≥ 0.1 mm, 39 hands (37 cars) ≥ 1.0 mm, and 21 hands
  (21 cars) ≥ 5.0 mm. Seven bound hands have real pivot translations
  ≥ 0.05 mm (`FER_F12tdf_15` tach 13.50 mm, `PON_FirebirdTransAm_77`
  tach 2.79 mm, `FOR_DuallyHotRod_49` tach 2.33 mm & speed 1.43 mm,
  `por_928gts_93` speed 0.41 mm, `SAL_S7_04` tach 0.25 mm & speed
  0.08 mm).
- **Unbound / parked gauges (surveyed, left unchanged)**: among clips
  not in automatic `dial_inputs` (angle ≥ 0.5° or pivot ≥ 0.1 mm,
  excluding stray `boneAntenna_001` tracks), 45 `speedometer`, 71
  `tachometer`, 119 `fuel`, 18 `boost`, 3 `temp`/`temperature` and 1
  `speed` tracks also differ from bind. `fuel`, `boost` and `temp` do
  not rest at `t = 0` in Forza (fuel drives to full, `t = 1`; boost to
  idle manifold vacuum), so moving them to `t = 0` would show empty
  fuel tanks; unbound `speed`/`tach` clips lack verified linear/identity
  GSF scales and will pick up the same start-pose rule once their GSF
  remaps or bone bindings are supported.

Over 33 evenly spaced inputs on all 59 hands with ≥ 0.1 mm first-key
displacement, peak 3D vertex error drops dramatically (selected
extremes below), and offline depth checks from the wheel-derived eye
(480 × 480 centred on `p0`, 16° HFOV against opaque stock Dash/Gauges
faces) show at most +14 excess hidden pixels over exact source playback
(`MCL_F1_93` / `MCL_F1GT_97`, 0.5% of 2,831 hand pixels) and +5 on
`CHE_HooniganNova_72` (0.3% of 1,607 hand pixels):

| Hand | First-key offset | Peak 3D err before (mm) | Peak 3D err after (mm) | Peak hidden (src / cur / after) |
| --- | --- | ---: | ---: | --- |
| BMW_E46M3_05 tach | 123.17° | 72.21 | 0.26 | 10 / 30 / 2 |
| MER_CLKGTR_98 speed | 102.97° | 69.49 | 0.27 | 29 / 30 / 29 |
| CHE_HooniganNova_72 speed | 133.88° | 68.91 | 1.44 | 39 / 0 / 5 |
| VW_Beetle_66 speed | 179.24° | 66.57 | 4.09 | 0 / 0 / 0 |
| PON_GTOJudge_69 tach | 177.08° | 60.47 | 0.20 | 0 / 0 / 0 |
| FER_F12tdf_15 tach | 0.00°, 13.50 mm | 13.53 | 0.17 | 110 / 52 / 112 |

`CHE_HooniganNova_72`'s remaining 1.44 mm error comes from 4.857° of
off-axis swing in the GR2 clip (1.433 mm along the endpoint axis at
50 mph), which DSF's single-axis gauge rotation cannot reproduce.

### Paired package builds and verification

Matched six-car `fh4 fleet` builds (`CHE_HooniganNova_72`,
`VW_Beetle_66`, `BMW_E46M3_05`, `FER_F12tdf_15`, plus bound controls
`MAZ_Miata_94` and `PAG_Huayra_12`) on `da576fdc` before and after,
merged with IDs 1 to 6 under `out/needle-pose-v2`:

- Both controls (`MAZ_Miata_94`, `PAG_Huayra_12`) have byte-identical
  `car.sp`, images, and all three VEHC entries (`render_compare diff`:
  4 changed, 2 unchanged).
- All four affected cars have byte-identical kind-2 exterior entries
  and images; diffs are confined solely to the kind-1 interior needle
  vertex buffer (`VXDT`) on all four plus 8 bytes of the kind-0 UPVH
  seat pivot on `CHE_HooniganNova_72` and `FER_F12tdf_15`.
- Offline `previews.render_gauges` crops confirm 0/40/80 mph on
  `CHE_HooniganNova_72` and `VW_Beetle_66`, 0/3000/6000 rpm on
  `BMW_E46M3_05`, and centered 0/4000/8000 rpm hub alignment on
  `FER_F12tdf_15`.
- Headless VM runtime check (`tools\wsb\run-series.ps1 -Vm -Asi
  out\asi\dsfcars.asi -ProbeIds '1,2,3,4,5' -HoldMph '0,40,80'
  -ShotSeconds 3 -WaitSeconds 360`; `before` run
  `vm1-20261225-153857`, `after` run `vm1-20261225-154205`, both
  `stage=finished crashed=False`, 80 cockpit speed samples each):
  `CHE_HooniganNova_72` moves from 120/160 mph to printed 40/80 mph
  with no visible face clipping; `VW_Beetle_66` moves from wrapped
  ~25 mph to printed 80 mph (and printed 0 mph at rest);
  `BMW_E46M3_05` idle tach moves from >9,000 rpm to ~900 rpm;
  `FER_F12tdf_15` tach hub centers on the yellow dial; and
  `MAZ_Miata_94` (control) renders unchanged.

## Digital gauges Part 8B: `fontsettings.xml` fallback, transparent-canvas zero-init, and non-DSF text skip (#935, confirmed-static)

Three derived rules in `convert/fh4_gauges/` (`resources.py`, `canvas.py`,
`digits.py`, `__init__.py`) extend FH4 digital-gauge coverage on stock `Gauges`
by **+6** new and **+4** upgraded cars (**67 → 73** on LOD1 cockpit `Gauges`,
**63** bit-for-bit identical, **0** hash drift, **0** regressions) and on
combined `Gauges` + `Dash` from **102 → 117** (**+15** new, **+4** upgraded,
**98** bit-for-bit identical, **0** regressions), with zero fitted constants:

1. **Derived `DG1_Arial -> Horizon_A.vfont` and `fontsettings.xml` fallback
   chains at `dy = 0.000` (`resources._parse_fontsettings`,
   `resources._load_dg_fonts`)**:
   - Reading `media/ui/Fonts.zip/fontsettings.xml` directly shows `<Include
     lang="default">` declares `DG1_ArialBold` (`DG1_ArialBold.vfont`),
     `DG2_LCD` (`fallback="Horizon_A"`), `Moire` (`fallback="Horizon_C"`),
     `DG4_PF_Ronda_Seven`, and `DG5_QuartzMS`, while `<Include lang="*">`
     declares `Horizon_A` (`Horizon_A.vfont`, `fallback="Horizon_RU_A"`,
     `default="true"`, `baselineadjust = 0.0`). Because `DG1_Arial` has no
     declaration in `fontsettings.xml`, FH4 falls back to `Horizon_A.vfont` at
     `dy = 0.000` (single-page `.vfont`, `242` glyphs, `ascent = 0.878418`,
     monospace digits `0..9` at `0.450195 em`, zero digit kerning, zero
     `x == 0` vertices; verified `1,379/1,379` within 1 byte on
     `MAS_MC12Corsa_06` and `MER_Unimog_17`).
   - `_load_dg_fonts` parses `fontsettings.xml`, wires each font's zero-offset
     `fallback` chain (`DG2_LCD -> Horizon_A -> Horizon_RU_A`, `Moire ->
     Horizon_C -> Horizon_RU_C`, and `default="true"` `Horizon_A` for DG fonts
     omitting `fallback`), and binds `DG1_Arial` to the unique `default="true"`
     font only when `DG1_Arial` is absent from `lang="default"` / `lang="*"`
     and `baselineadjust == 0.0`. `DG1_ArialBold.vfont` (internal family
     `"DG1_Arial"`, whose FM6/FM7 external `+0.105` offset is not in FH4 data)
     stays excluded from rendering (`v.family in _RENDER_VFONTS`).
   - `_font_y_bounds_em`, `_font_overhang_em`, and `_bounded_text_span` resolve
     missing glyphs through `font.fallback` instead of dropping them, and fail
     closed (`(_DG_MIN_TOP_EM, _DG_MAX_BOT_EM)` / `None`) if any required
     glyph is absent from the font + fallback chain. `_BINDING_SPECS` retains
     only the 7 FH4 bindings with verified format bounds from
     `research/fh4-digital-gauges.md` (`Gear`, `Speed`, `Time`, `BoostText`,
     `ExternalTemp`, `TripMeter`, `Odometer`).
2. **Transparent-canvas zero-init (`canvas._eval_canvas_bg`)**:
   - Across 485 FH4 XAML pages, `419` root `<Canvas>` elements declare
     `Background="Transparent"`, `"#00000000"`, or omit `Background`. FH4
     clears `DigitalGaugeTexture` to `(0, 0, 0, 0)` before painting XAML, and
     the `digitalgauge` / `digitalgauge_clearcoat` pixel shaders sample `.xyz`
     only (`research/fh4-digital-gauges.md`). Initializing `st.rgb` to zeros
     when evaluating the root canvas allows alpha-blended first layers such as
     `BG_merged` or `Graphics` to composite directly via premultiplied
     source-over.
3. **Skip unreferenced non-DSF-channel text bindings with BC3-block-isolated
   live-channel disjointness (`resources._NON_DSF_TEXT_BINDINGS`,
   `canvas._eval_text`, `canvas._pad_box_bc3`, `canvas._skipped_texts_clear_live`,
   `digits._analog_gear_island_inner`)**:
   - DSF (`Driver.exe 0x00891670`, `mod_dash.cpp`) has no runtime channels for
     `Odometer`, `TripMeter`, `Time`, `ExternalTemp`, `BoostText`, `FuelText`,
     `CurLapTime`, `LastLapTime`, `BestLapTime`, or `LapMin` (`{Binding Gear}`,
     `{Binding Speed}`, and `{Binding TachText}` remain live channels and are
     never skipped). Bindings absent from `_BINDING_SPECS` (`FuelText`,
     `*LapTime`, `LapMin`) have no horizontal character-count bound and can
     only pass via length-independent vertical or half-plane separation.
   - `_subtree_has_target` rejects any text element whose own or descendant
     `x:Name` or unqualified `Name` (such as an animated `<ScaleTransform>`) is
     referenced by any storyboard target.
   - Every skipped non-DSF binding is required to clear a phase-invariant
     4-atlas-texel (`4.0 / scale`) BC3-block margin around the live channel:
     the union AABB of all 7 gear glyphs (`_gear_block_box`), all 3 live speed
     digit slots (`_speed_block_box` plus strict rejection inside
     `_render_speed_slot_column`), `AnalogGear`'s changing pixel box
     (`diff_mask & tri_mask`), or the outer/inner radii (`r_max + pad` /
     `r_min - pad`) of an `AnalogSpeed` needle's swept annulus
     (`_needle_swept_annulus`).

### Roster survey, BC3 isolation, and paired verification (Part 8B)

- **367-car `Gauges` + XAML survey** (784 FH4 archives, `d1c9b5b6` before vs
  after):
  - **`Gauges`-only**: **67 → 73** (`63` bit-for-bit identical, `0` hash drift,
    `0` regressions), **+6** new (`AUD_S1_15` `Horizon_A` kmh speed,
    `BUG_VeyronSS_11` `AnalogGear`, `KOE_CC8_02` `Horizon_A` mph speed,
    `MIN_Convertible_18` `Horizon_A` gear, `MIN_Countryman_18` `Horizon_A`
    gear, `POR_Panamera_17` `AnalogSpeed` needle) and **+4** upgraded
    (`FER_458Speciale_15` +`AnalogSpeed` needle, `NIS_GTR_12` / `NIS_GTR_17` /
    `NIS_GTR_RETAIL_17` +`Horizon_A` live mph speed).
  - **Combined `Gauges` + `Dash`**: **102 → 117** (`98` bit-for-bit identical,
    `0` hash drift, `0` regressions, **+15** new incl. `BMW_X5M_11`,
    `MER_C63AMGCoupe_16`, `MER_G65AMG_13`, `MER_XClass_18`, `MIN_JCWGP_13`,
    `MIN_JohnCooperWorks_09`, `TOY_LandCruiserArctic_16`, `VW_SciroccoR_11`,
    `VW_TouaregR50_08`; **+4** upgraded).
  - Cars conservatively filtered by the 4-texel BC3 isolation guard and
    verified-only `_BINDING_SPECS`: `BEN_TurboR_92` (`1.6 px`), `MER_C63AMG_12`
    (`0.2 px`), `INF_Q50ER_14` (`3.8 px`), `AUD_R8Plus_13` (unbounded
    `BestLapTime` fallback descender within 4 texels of `Text_Gear`), and
    `CHE_777_CorvetteFD_13` (`CurPlace`/`MaxPlaces`/`FuelText` unverified
    format lengths; keeps its existing `10L` tach unchanged).
- **BC3 isolation**: `0` cross-cell bleed pixels on all changed `Gauges` cars
  after DXT5 encode/decode.
- **Paired host-free `fh4 fleet` builds & `render_compare diff`**
  (`KOE_CC8_02`, `NIS_GTR_17`, `FER_458Speciale_15`, `POR_Panamera_17`,
  `BUG_VeyronSS_11`, plus unchanged controls `MAZ_MX5_16` and `POR_911GT3RS_16`):
  - `0 problem(s)` lint on all builds before and after; VEHC kind 2
    byte-identical on every car; both controls (`MAZ_MX5_16`,
    `POR_911GT3RS_16`) 100% byte-identical across all 3 VEHC kinds and `.dsfcar`
    members (`0 px` offline DriverEye diff).
  - `render_compare diff`: `BUG_VeyronSS_11` `17.629 -> 17.629` (`gauges
    cockpit day 3%`, `dark 2%`), `KOE_CC8_02` `29.106 -> 29.101`; the other
    FH4-only cars lack FM4/FH1 reference caches.
  - Offline 1280 × 720 DriverEye (`entry="interior"`, `physical=True`) pixel
    diffs: `KOE_CC8_02` `2,240 px`, `NIS_GTR_17` `1,360 px`,
    `FER_458Speciale_15` `6,722 px`, `POR_Panamera_17` `9,688 px`,
    `BUG_VeyronSS_11` `472 px`, `MAZ_MX5_16` `0 px`, `POR_911GT3RS_16` `0 px`.
  - Note: in full `fh4 fleet` builds, `AUD_S1_15` (`0.138 mm > 0.100 mm`
    `_PLANAR_MAX_DEV_M`) and `MIN_Convertible_18` (`0/2` gear tris visible
    from driver eye) are cleanly skipped by existing 3D planarity and
    visibility-culling guards in `Panel.bind`.

## Digital gauges Part 8C: single-track linear 2D `{Binding Tach}` rotating needles (#935, confirmed-static)

`convert/fh4_gauges/needle.py` (`_NeedlePlan`, `_NeedleIsland`,
`_parse_tach_needle`, `_find_tach_needle_island`, `_build_needle_dict`,
`_bind_needle_face`), `canvas.py`, and `__init__.py` (`Panel.tach_needle`,
`Panel.bind_gauges`, `Panel.bind`) generalize the Part 5C `AnalogSpeed` 2D
rotating needle pipeline to single-track linear 2D `<Image>`
`RotateTransform.Angle` needles driven by `{Binding Tach}` on DSF's existing
`dash_needles` tachometer channel (`GAUGE_IDS["tach"] = 1`,
`GAUGE_UNITS["tach"] = 5000.0`), with zero fitting and zero new DSF channels:

1. **Derived RPM-to-angle mapping (`_parse_tach_needle`, `_build_needle_dict`)**:
   - FH4 drives `{Binding Tach}` `StoryboardController`s with
     `SeekPct = clamp(rpm / MaxRpm, 0, 1)` where `MaxRpm` is the integer in
     `[1, 65535]` from `<local:DigitalGaugeConfig MaxRpm="..."/>`
     (`_page_max_rpm`, confirmed-static in `research/fh4-digital-gauges.md`).
   - `_parse_needle_track` requires single-play default timing, no `Duration`,
     `By`, `EasingFunction`, `KeySpline`, `IsAdditive`, or `IsCumulative`,
     non-discrete `DoubleAnimationUsingKeyFrames` spanning `KeyTime` `[0, 1]`
     strictly monotonically, `|a1 - a0| > 1e-3`, and collinearity within
     `_NEEDLE_LINEAR_TOL_DEG = 1e-3` deg. Wrapped negative rest angles (e.g.
     `aud_r8v10plus_16`: `-472.047° -> -247.99°`, sweep `+224.057°`) wrap
     modulo `360°` at rest and sweep cleanly by `a1 - a0`.
   - `_parse_tach_needle` permits coexisting pure `Visibility`/`Opacity`
     `{Binding Tach}` storyboards (such as `Shift Lights Progress`) on separate
     islands while failing closed if any other `{Binding Tach}` storyboard
     contains a transform/geometry track (e.g. `ATS_GT_18`) or if any other
     storyboard targets the needle.
   - `Panel.bind_gauges` feeds `family = "tach"`, `top = float(MaxRpm)`,
     `per_unit = |a1 - a0| / MaxRpm` into `cockpit.displays.dash_needles`,
     producing `GAUGE_IDS["tach"] = 1`, `sweep = round(|a1 - a0| / MaxRpm * 5000)`,
     and preserving any existing 3D Forza tachometer needle first. Both
     `speed_needle` and `tach_needle` can coexist simultaneously on disjoint
     BC3-aligned atlas tiles alongside `Shift Lights Progress` (`_TachGroup`).

### 784-archive / 485-XAML roster audit and blocker breakdown (Part 8C)

Scanning all 784 FH4 archives (`485` XAMLs) on `61614324` before vs after:

- **Zero regressions and zero hash drift**: `Gauges`-only (`77 -> 77`, `0`
  errors, `77/77` SHA-256 identical) and combined `Gauges` + `Dash`
  (`120 -> 120`, `0` errors, `120/120` SHA-256 identical). Paired `fh4 fleet`
  builds (`FER_F12_13`, `POR_Panamera_17`, `MAZ_MX5_16`, `POR_911GT3RS_16`)
  produce `6/6` byte-identical `.dsfcar` members per car (`0` diffs).
- **`_parse_tach_needle` matches all 20 linear single-track `{Binding Tach}`
  XAMLs** (`0` false positives across all `8` non-linear/clamped single-track
  tach XAMLs — `AST_DB11_17`, `AST_DB11_RETAIL_17`, `AST_DBSSuperleggera_19`,
  `AST_Vantage_18`, `ATS_GT_18`, `CHE_CorvetteZR1_19`, `REN_MeganeRS_18`,
  `VUH_05_17` — and all `16` multi-track composite tach XAMLs):
  - **11 single-controller XAMLs**: `aud_r8v10plus_16`, `AUD_TTS_15`,
    `DOD_Durango_18`, `ITA_Zerouno_18`, `JEE_Trackhawk_18`, `LEX_RCF_15`,
    `LR_Velar_18`, `MER_ProjectEAT_17`, `QUA_Regalia_23`,
    `QUA_RegaliaTypeD_23`, `REN_AlpineA110_17`.
  - **9 dual-controller (`Tach` + `Shift Lights Progress`) XAMLs**:
    `AC_Class10_15`, `AC_Class10_HE_15`, `CHE_CorvetteZ06_15`,
    `FER_LaFerrari_13`, `FOR_FocusRSRX_16`, `FOR_FocusRSRXG10_16`,
    `FOR_FocusRSRXWP_16`, `FOR_HooniganEscort_78`, plus `SAL_S1_18` (whose
    `<Canvas>` target `Needle_Pivot_GRP` is cleanly rejected at `_eval_node`).
- **Why 0 cars bind a standalone `{Binding Tach}` island before Part 8A/9A/9B**:
  unlike `AnalogSpeed` (where 5 Ferrari/Porsche cars isolate the speedo dial on
  its own `<= 512 px` island), every single one of the 19 `<Image>` tach needle
  cars is currently gated by downstream roadmap items:
  - `QUA_Regalia_23`, `QUA_RegaliaTypeD_23` (2): physical 3D
    `Animations/tachometer.gr2` needles; `digitalgauge` mesh (`28 × 185`) covers
    only a fuel strip.
  - `aud_r8v10plus_16`, `AUD_TTS_15`, `ITA_Zerouno_18`, `LR_Velar_18`,
    `MER_ProjectEAT_17`, `REN_AlpineA110_17`, `FER_LaFerrari_13` (7):
    monolithic full-cluster islands `1034..1324 px` wide (`524..664 px > 512`
    even at `scale = 0.5`) with composite live features (Part 9A; 4 also exceed
    `_PLANAR_MAX_DEV_M` and 2 have OOB UVs).
  - `LEX_RCF_15`, `DOD_Durango_18`, `JEE_Trackhawk_18`, `CHE_CorvetteZ06_15`,
    `FOR_FocusRSRX_16` (x3), `FOR_HooniganEscort_78` (8): fit `<= 512 px` at
    `1.0` or `0.5` (`0.000..0.064 mm` planar except `JEE_Trackhawk_18` at
    `0.212 mm`), but combine the tach needle with live `{Binding Gear}`,
    centered `{Binding Speed}`, `{Binding AnalogSpeed}`, or static rotated side
    needles on the same island (Part 9A/9B; `DOD_Durango_18` also on `Dash`
    Part 8A).
  - `AC_Class10_15`, `AC_Class10_HE_15` (2): `Dash` (`578 × 352`, `292 × 180`
    at `0.5`, `0.000 mm` planar, single-feature tach island) gated by Part 8A
    (`Dash` collection) and 5 static multi-character skewed literal
    `FastTextBlock`s (`SkewTransform AngleX="-10"`).
- **Capture verification of `_needle_canvas_mapper(a0)`**: across real FH4
  `digitalGaugeCapture.swatchbin` red planes, `a0` matches the rest needle peak
  over mid-sweep background (`FOR_FocusRSRX_16` `239.5` vs `40.0`,
  `DOD_Durango_18` `124.6` vs `16.0`, `JEE_Trackhawk_18` `118.9` vs `26.0`,
  `CHE_CorvetteZ06_15` `117.4` vs `53.0`, `aud_r8v10plus_16` `167.8` vs
  `135.7`, `AUD_TTS_15` `129.2` vs `105.3`, `AC_Class10_15` `184.7` vs
  `170.6`), and `base_ang == a0` to `0.1°` on all 16 tested cars.

## Rectangular Tach wipes (#935 Part 9B, confirmed-static)

The two newly supported pages drive a rectangle's geometry directly with
`{Binding Tach}`. The old parser discarded a storyboard with no surviving
opacity/visibility tracks. Both pages use the same normalized time as Part 5B
of [fh4-digital-gauges.md](fh4-digital-gauges.md), `t = clamp(rpm / MaxRpm, 0, 1)`.
The config and binding are registered at FH4 RVAs 0x50607ac and 0x5060837.

### From keyframes to a reveal time

`storyboards.py` checks that the target is one Rectangle, resolves the indexed
TransformGroup child and reads strictly increasing finite linear keys. A Blend
`EasingDoubleKeyFrame` with no easing function interpolates linearly. An omitted
key at zero starts at the property's authored value. No other controller may
seek that storyboard or change the rectangle. The existing LED tracks remain
separate. The standalone painter requires one moving rectangle in the crop and
rejects other live paint, including animated foreground colour, moving highlights,
needles, and overlapping Boost or Fuel controllers.

For layout position L, origin fraction o, size W, scale S and translation X,
the two edges after scaling about oW and translating are

```
left  = L + X + o W (1 - S)
right = L + X + W (o + (1 - o) S)
```

The vertical case exchanges axes. On the union of key times, W, S and X are
affine in each interval's local coordinate u, from 0 to 1. For each outward
edge p (negative left or positive right), the quadratic coefficient q is
`o ΔW ΔS` or `(1 - o) ΔW ΔS`, respectively. Both endpoint derivatives
`Δp ± q` must be nonnegative. This proves nested coverage throughout the
interval, including holds. For an outward distance d from its start, the first
crossing solves `bu + qu² = d` with `b = Δp - q`. The rationalized root
`2d / (b + sqrt(b² + 4qd))` also covers linear intervals.

At column x in scaled pixels, FH4 VS 0x5a688c0 gives
`clamp(min(x + 1 - left, right - x), 0, 1)`. A collapsed rectangle paints
nothing. The crossing of the midpoint of the two endpoint coverages is the
later of the two edge crossings. The transverse AA factor is constant.
The painter composites the entire crop at both endpoints in stable Canvas
Z order with the same sRGB source-over and fractional edges as the static
painter (PS 0x56f9cf0). Only changed pixels contribute thresholds.

* `FER_F40Competizione_89` has `Fill_Tach.Width = 593.154` before the
  first width key (585 at 0.2). Width dips to 580 at 0.3 but ScaleX rises
  from 0.135 to 0.185. The minimum right-edge derivative over all intervals
  is **280.75 px/unit**. The right edge at 0.5 is **556.76607857**.
  The 38 static hatch rectangles stay above the fill. The independently
  controlled boost bar lies on a different UV island.
* `QDA_VTech_77` has `Tach_Fill.Width = 5.334` and ScaleX keys
  1, 36.223, 69.217 at 0, 0.5, 1. Its right edge moves from **843.333**
  through **1031.212482** to **1207.202478**. The initial 5.334 px remain
  painted in the base. `StaticTach_2` and `StaticTach` contain 2 and 29
  disjoint closed rectangular subpaths. For each axis `Stretch="Fill"`
  maps the union bounds [a,b] to `layout + (v-a) size / (b-a)`. The
  curved `Static_0` is strictly outside the crop after its render transform.
  Intersecting curves, open paths, strokes and overlapping subpaths fail closed.

### Packed verification on ocean

The existing v3 wipe shader takes the square root of the sampled linear RGB,
blends in E space, then squares the result. Supply `255 sqrt(linear(full))`
to `_filtered_wipe_tile`, which writes sRGB(E²) and the existing 1..253
reveal levels. Preserve the whole padded allocation while the control UVs
address only the inner artwork. Neither 1024 tier has a wipe shader.

| Car | Atlas and UID | Decoded bytes 60..63 | Changed Canvas box (x, y) | Kind 1 growth |
| --- | --- | --- | --- | ---: |
| F40 | 2048² `0xF024A063` | `00 80 10 27` | [305,899) × [490,510) | 4,198,400 B |
| Quadra | 512² `0xF024A062` | `00 80 40 1f` | [843,1208) × [48,75) | 266,240 B |

The 485-page stock `read_parts` / `find` replay against `af7c27df` found
470 cars with selected meshes and **133 → 135** live panels. All 133 previous
serialized panel hashes matched. Of 67 pages with scale, translation or clip
Tach targets, the other 65 were unchanged. No replay errors.

Paired `fh4 fleet --host-free` builds in `out/before` and `out/after`
passed archive lint on all ten packages. Only the two interiors changed.
All six package members and all three VEHC payloads matched for each of
`JEE_DebertiWrangler_13`, `FOR_HooniganFiestaWRC_17` and `MCL_P1_13`.
`render_compare diff` in `out/rc/935` (merge IDs 304–308) reported two
changed, three unchanged, F40 32.269 → 32.269 with no listed regions, and
no Quadra reference cache. Direct 1280 × 720 physical DAY DriverEye comparisons
changed **824** and **2,795** pixels respectively, all on the tach strips,
and zero on controls. The offline v3 preview decoded the packed BC3 control
rows and rendered the bars at 0, ¼, ½, ¾ and full MaxRpm. These are shader
input checks, independent of the DSF vehicle's engine redline. No in-game
capture was used.
