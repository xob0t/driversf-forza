# FH4 wheel bindings and tyre pairs

## Stock survey (confirmed static)

The local survey `out/fh4-tyres/spans.json` reads the stock wheel model
translations and basis vectors for each of the 783 CarScene streams.
All have one LF, RF, LR and RR wheel binding after expanding the older
`hub` aliases. Two also have LM and RM. All LF and LR models have
draw-group bit 0. Scene X is in metres. The width between the outer
faces is unsigned. On two cars LR and RR appear in the reverse order,
with corresponding reversed basis vectors. Subtracting twice the
left coordinate or using a signed difference makes the track negative.
DSF's `patch_hubs` assigns signs from the host using `copysign`,
so the error increased tyre spacing on these two cars.

| Archive | LR X | RR X | Old rear half-track | New rear half-track |
| --- | ---: | ---: | ---: | ---: |
| bmw_isetta_62 | 0.3425 | −0.3425 | −0.4013 | 0.2837 |
| NSH_MetropolitanHW_57 | 0.7980 | −0.7980 | −0.8823 | 0.7137 |

### Single wheels

We checked every wheel binding for its material set in
`out/fh4-tyres/spindle-materials.json`. Select non-blur wheel meshes
(render-pass bit 4 present, bit 2 absent) with a valid material and at
least one exterior LOD in the mesh/attachment intersection. Four bindings
have only `wheel_badge3`, with no tyre or rim. All four use a copy of
the same small badge model with two meshes. The real rim is on the other
side of that axle. No other binding consists solely of wheel badges.
Where the pair shares one model there is no distinct placeholder.

A placeholder's position cannot locate a tyre face. On the Supervan both
front models have X −0.43055 and face the same way. The LF model has rim
lip X 0 to 0.1425 m, hub X −0.0011 to 0.1436 m and badges on both faces.
The RF placeholder is only a badge at X 0.0422 m. The Morgan rear
bindings are 0.1163 m apart, less than one rear tyre width. The Trident
puts the placeholder at LR and the real rim at RR.

Use the real rim, its longitudinal position and the stock
`Data_CarBody.ModelFrontTrackOuter` or `ModelRearTrackOuter` for this
axle, using the same stock body join as handling. This field is the
outer-face span in metres ([wheel placement](wheels.md)). Without the
body record a single centred tyre occupies its own width. For a rotor
on the single wheel, resolve its X in the wheel basis from the vehicle
centre. For example, the Supervan LF disc has centre X 0.06891 m with
16.2 mm half thickness. The former offset from the dummy-aligned wheel
face put it 0.42946 m from the rim centre. The Trident RR wheel's
X basis is −1, so the brake at X −0.00816 m has local X +0.00816 m.

| Archive | Placeholder | Body outer span (m) | Tyre width (m) | Reported hub span before / after (m) |
| --- | --- | ---: | ---: | ---: |
| REL_SupervanIII_72 | RF | 0.146 | 0.140 | −0.1506 / 0.006 |
| MOR_3Wheeler_14 | RR | 0.176 | 0.175 | −0.0586 / 0.001 |
| PEE_P50_62 | RR | 0.100 | 0.090 | 0.0062 / 0.010 |
| PEE_Trident_65 | LR | 0.105 | 0.090 | 0.280 / 0.015 |

Subtracting the stock Data_Car tyre width from the outer span on each
front and rear axle now gives positive centre spacing on all 783 scenes.
The minimum is the Morgan at 1 mm. These are source predictions under
`out/fh4-tyres/stock-spans.json`. On cars with a shared model and equal
sizes the converter can use the measured width, as on the Isetta.

DSF keeps the four-wheel host's contact, suspension and draw records.
The central pair overlaps. It can show a doubled edge or rotor, and
the vehicle still has four physical contacts. The survey and offline
renders do not establish three-wheel dynamics.

### Separate front and rear models

Three of the 783 stock car rows select compounds with
separate LF and LR tyre models. Two are player cars and the third is
the excluded flatbed. The front and rear library members each morph to
their axle's own width, aspect and rim. The two rear tyres are already
in the LR source with combined width equal to the one rear size in
`Data_Car`. Their independently bound LR rim also spans that width.

| Archive | Library | Front | Rear | Measured LR width / radius before final fit (m) |
| --- | --- | --- | --- | --- |
| FOR_DuallyHotRod_49 | WET_DUALLY_HotRod_c | 235/85R16 | 475/40R16 | 0.47447 / 0.39322 |
| MER_24_RaceTruck_15 | DUALLY_c | 315/70R23 | 575/35R23 | 0.57483 / 0.49195 |

Use the existing FH4 morph weights independently per axle, then
measure each mesh and apply the existing `axle_fits` against its own
dimensions. For example, the Ford's target rear radius is
`(475 × 0.4 + 16 × 12.7) / 1000 = 0.3932` m. Retain those target
dimensions for collision, hub height and track. If the host shares a
single wheel part, invoke the existing
[rear part split](wheels.md#rear-wheel-parts) even when tyre sizes
match. Rims, optional rotors, blur disc geometry and the tyre come from
the correct axle in both entries. A separate rear model requires a
separate host part. Failure to make one stops conversion.

## Stock wheel positions (confirmed static)

The I-PACE exposes a difference between the wheel bindings saved in
CarScene and the stock pose. The pinned ForzaTech-extraction-tools
`d126767b`, `scripts/carbin_importer.py:76`, defaults to suspension mode
2 (database). Mode 1 uses the saved transforms. Lines 1884–1954 read the
tyre and body fields and 2094–2138 rebuild the wheel transforms. These
are static source predictions. The reference script does not establish
the in-game suspension pose of either FH4 or DSF.

### Source coordinates

Join `Data_Car.Id` to `List_UpgradeCarBody.Ordinal` with `IsStock = 1`,
then `CarBodyID` to `Data_CarBody.Id`. Use the stock tyre compound and
the axle's `Data_Car` fields `*TireWidthMM`, `*TireAspect` (percent)
and `*WheelDiameterIN`. In metres, define `B` from the body fields
`BottomCenterWheelbasePosx`, `BottomCenterWheelbasePosy` and
`BottomCenterWheelbasePosZ`. Let `T` and `H` be `ModelFrontTrackOuter`
and `ModelFrontStockRideHeight` at the front, and their rear counterparts
at the rear. Use `s = −1` on the left and `+1` on the right. The
converter keeps X and Y and negates CarScene Z, placing the front at
negative Z relative to the axle midpoint.

```text
width  = width_mm / 1000
radius = width_mm * aspect / 100000 + rim_inches * 0.0254 / 2
face_x = B.x + s * T / 2
hub_x  = B.x + s * (T - width) / 2
hub_y  = B.y + radius - H
front_z = B.z - ModelWheelbase / 2
rear_z  = B.z + ModelWheelbase / 2
```

The reference puts the rim origin on the outer face and reverses
local X and Z on the right. Moving inward by half the tyre width
locates the centre. The DSF converter takes a **span** and subtracts
the fitted axle width once in `forza2dsf/conversion.py`. Its symmetric
half-tracks do not encode a common X translation. With no stock body
the paired-wheel fallback is the absolute difference of the scene X
translations. The single-wheel fallback is described above.

### Wheel and brake origins

The reference at lines 2184–2200 and 2237–2254 cites
`CarScene::BrakePart::InitLocalTransforms` (0x14250F5B8) and
`CarPresentation::SetWheelAndTireTransforms` (0x142A57058).
It multiplies a translation along the rim's local X by the wheel
transform. The offset is `transform[3][0]` of the wheel model's
`spindle` bone. Centring the paired wheel therefore puts the rotor
origin at `spindle_x - width / 2` in wheel space. On the I-PACE the LF
and LR offsets from the rim origin are both 122.875 mm. Subtracting
saved scene translations instead gives 142.099 and 145.411 mm.
The single-wheel case retains the projection from the vehicle centre.

### Survey of 759 stock cars

The input is `out/fh4-stock/all/specifications.json`. This survey
covers the 759 selected cars from the larger archive survey above.
Local results are under `out/ipace-wheel-evidence`. Comparisons at
four decimals round each value separately in metres.

- `survey.json` records each stock body, both saved outer spans and
  the LF and LR wheel models. Each of the 1,518 models has exactly
  one local `spindle` bone. All 1,518 stock outer spans exceed their
  axle's nominal width. Both stock track-spacing upgrade tables have
  zero spacing throughout. Excluding the four single-wheel axles
  already using the stock span, the span changes at four decimals
  on 718 front and 717 rear axles across 729 cars.
- `pose.json` compares `ModelWheelbase` and `B.z` with the LF/LR
  separation and midpoint after the Z flip. At four decimals the
  separation differs on 486 cars and the midpoint on 454, with 557
  cars in the union. The separate `Wheelbase` column differs from
  `ModelWheelbase` on 352 cars. Counts of nonzero `B.x`, `B.y` and
  `B.z` are 72, 25 and 272 respectively.
- Front and rear stock sizes differ on 365 cars and stock ride heights
  differ on 531. A shared tyre library member can still need two
  different axle fits. For example, `HOL_HSVGTS_11` has widths 245 and
  275 mm, radii 339.75 and 336.50 mm and outer spans 1.84175 and
  1.84494 m. Its scene wheelbase matches to four decimals but the
  saved midpoint is 108.88 mm forward of the body record.
- As a cross-check, join the stock `List_UpgradeSpringDamper` on
  `Ordinal` and each axle's `*SpringDamperPhysicsID` to
  `List_SpringDamperPhysics.SpringDamperPhysicsID`. `TirePivotX`
  equals the nominal width in metres on all 1,518 axles.
  Comparing `DefRideHeight` and model height with Python's `round(x, 4)`
  flags 11 front and 12 rear axles (`spring-summary.json`). One rear
  flag is a rounding artefact. See [the stock settings check](#what-the-saved-y-values-constrain-936-confirmed-static).

### Six wheels

The reference maps LM and RM to indices 4 and 5 (lines 1999–2031).
Only indices 0 and 1 take the front size and track. The middle pair
therefore uses the rear width and span. The reference's front/rear
Z branch alone would put the middle wheels on the rear axle.
Both stock bodies with a middle pair have a matching
`Data_CarBody_DummyAxle.Id` and `DummyAxleInRear = 1`. Measuring
`DummyAxleWheelbase` back from the front predicts a distinct middle
axle close to the saved LM position.

| Archive | Front Z (m) | Dummy wheelbase (m) | Predicted middle Z (m) | Saved LM after Z flip (m) |
| --- | ---: | ---: | ---: | ---: |
| HEN_Velociraptor6x6_18 | −1.7185 | 3.700 | 1.9815 | 1.98628 |
| MER_G63AMG6x6_14 | −2.1075 | 3.100 | 0.9925 | 0.97466 |

The left middle tyre clears the LOD 1 body in both poses on both
cars (`fits.json`). These two examples cannot establish how other
dummy axle layouts behave.

### I-PACE control and limits

`JAG_IPACE_18` has 255/40R22 tyres at both ends. The nominal radius
is 0.3814 m. With zero offsets, model wheelbase 2.990 m and stock
heights 0.158 and 0.165 m the source predicts absolute hub X of
0.815 and 0.810 m, Y of 0.2234 and 0.2164 m and Z of −1.495 and
+1.495 m.

To isolate track, `arch-exact.json` holds `_arch_fit_wheels` readings
on the decoded LOD 1 body with the same measured wheel (radius
0.38455 m, width 0.25617 m), scene wheelbase, midpoint and ride
height in both passes. Positive lateral means the outer sidewall
extends past the detected fender crest. Gap measures clearance of
the outboard half of the tyre to the body. Both sides agree to the
precision shown.

| Axle | Scene → stock span (m) | Lateral before → after (mm) | Gap before → after (mm) |
| --- | ---: | ---: | ---: |
| Front | 1.636119 → 1.885 | −123.83 → +0.61 | 48.83 → 50.30 |
| Rear | 1.578321 → 1.875 | −156.80 → −8.46 | 58.15 → 59.62 |

The Y formula above is a source hypothesis for placement. For the
25 cars with nonzero `B.y`, `fits-y.json` probes the left wheels with
nominal tyres and the stock span. Comparing the shared scene ride and
scene Z with the per-axle database pose also changes Z. All 22 sampled
axles on negative-offset cars clear the body in the database pose.
On positive-offset cars the database pose introduces intersections on
`MCL_F1GT_97`, `TVR_Sagaris_HE_05` and `VW_Type2_HE_63`. On the VW
even omitting the Y offset leaves a 62 mm rear intersection. Arch
measurements alone cannot determine a sign correction or how DSF
should handle unequal front and rear stock heights.

### Model placement and independent clearance checks

The stock body defines both outer spans, the wheelbase and midpoint.
The importer reads these even if the export lacks the engine tables.
An export without the relevant body columns uses the saved attachments.
The two rear dummy axle rows give the longitudinal positions above.
The Y coordinate still uses the front scene attachment and DSF's common
ground plane. The converter does not translate the whole car by B.x.
In particular the source equations above describe the reference reader,
not the position of a suspension under load.

The local `out/fh4-scene-audit/arches` survey measured 759 stock
exterior LOD0 bodies. For each, use the stock material-bearing pass
0x10 exterior meshes, excluding wheels, control arms, plates and inner
glass. Pass their decoded triangles and nominal stock tyre dimensions
to `arch_fit_wheel` at all four end wheels. Compare the smallest
outboard tyre-to-body clearance per car. A negative gap flags possible
contact. It cannot identify clipping at runtime, especially on open
wheels and cars with suspension parts in the body. These are static
measurements without the engine's rest correction, based on nominal
tyres rather than the exact converted meshes. The six-wheel middle
axles are not included. The four single-wheel cars are excluded from
the paired comparison since a dummy binding is not a wheel position.

For the paired baseline take the two saved X spans and the left
attachments' Z values, using nominal front radius minus saved LF Y for
both axles' ground plane. Compare with the body spans and longitudinal
positions at that same height. 729 of 755 cars have finite readings
on all four ends on both passes. The numbers with at least one
negative clearance are 181 before and 160 after. Of these, 28 clear
and seven acquire a negative reading. The extra longitudinal change
alone clears 18 and introduces none across its 731 complete pairs.
The Holden HSV GTS 2011 left front improves from -60.45 to +35.79 mm.
The I-PACE left front outer sidewall moves from 123.83 mm inside the
fender crest to 0.61 mm outside, the rear from 156.80 to 8.46 mm inside.

New flags, in millimetres (minimum of the four surveyed wheels):

| Car | Saved attachments | Body spans and Z |
| --- | ---: | ---: |
| FOR_RoadsterBJ_32 | 0.48 | -15.41 |
| CHE_CorvetteStingray_67 | 1.72 | -6.34 |
| REN_Clio197_07 | 0.32 | -4.84 |
| FOR_Anglia_59 | 22.34 | -4.76 |
| JAG_DType_56 | 19.84 | -4.65 |
| HEN_VenomGT_12 | 14.17 | -4.59 |
| EAE_Speedster_12 | 4.69 | -3.05 |

As a second check, intersect the fitted tyre triangles with the
body triangles for those seven cars. Use the mesh dimensions,
the actual axle fits and the converter's ground plane, without steering
or suspension deflection. The new outboard crossing is on the rear
of FOR_RoadsterBJ_32, at Platform/body_a_LODS0/Material__35 around
|X| 820 mm. An inboard crossing was already present. REN_Clio197_07
already intersected frame geometry. Its rear cylinder gap with the
fitted mesh worsens from -1.43 to -6.58 mm. The other five have no
outboard triangle crossings in this check. Changing only Z caused
no new outboard crossings on these seven. See #936 and the local
`out/ipace-wheel-evidence/seven-cross.json` and `seven-depth.json`.
These tests do not imply the other cars are clear in motion.

On 730 complete pairs, also applying both database ride heights and
the shared lateral offset changes 161 flags to 118 but introduces 37
new ones. Applying the mean height without the lateral offset changes
161 to 128 on 731 complete pairs, with 43 new flags. Neither is a
universal replacement for the current ground plane. Confirm the
suspension state and ride-height fields before changing it. No
placement rule switches between sources based on these readings.

### What the saved Y values constrain (#936, confirmed static)

The wheel attachment, the skeleton bind pose and the stock suspension
setting can be read independently. None of the three records a sprung
body at rest under a measured load.

**Stock settings.** Repeat the stock body and spring joins above on the
759 specifications, once per axle. For `Front` and `Rear`, compare
`Data_Car.*StockRideHeight` with `Data_CarBody.Model*StockRideHeight`
and the corresponding `List_SpringDamperPhysics` row. In metres,
`Decimal(str(model)).quantize(Decimal("0.0001"), ROUND_HALF_UP)` equals
the car value read as a decimal on all 1,518 axles. 341 need rounding.
The extra rear flag in the earlier 11 front / 12 rear comparison is
MIT_EclipseGSX_95. Its model value 0.19035 is exactly halfway in
decimal. The binary float lies just below halfway, so `round(x, 4)`
gives 0.1903. Decimal half-up gives 0.1904, matching both the car
and `DefRideHeight`. That leaves 11 front and 11 rear exceptions.

All 1,062 fixed settings (`MinRideHeight == MaxRideHeight`) have
`DefRideHeight` equal to the car value. Of 456 adjustable settings,
434 agree. The 22 exceptions are both axles of 11 cars. Five car
values are outside the stock adjustment interval, both ends of
FOR_TransitSSV_HE_11 and AST_DB11_RETAIL_17 and the rear of
MCL_720S_RETAIL_18. All defaults lie inside their intervals.
`ChassisPivotY` is zero and `UseProgressiveSpring` is one on every
axle. The adjustment interval is distinct from travel. For example,
the Clio 197 has fixed settings of 209/196 mm, `MaxCompressHeight`
120/107 mm and `MaxStretchDeltaFromRideHeight` 133.5/133.5 mm.
These fields alone supply neither a loaded deflection nor a force law.

**Saved transforms.** Read `scene.skeleton_path` from the same ZIP as
the CarScene. The pinned reader's `Skeleton.deserialize` multiplies each
bone by its parent. In LF, RF, LR, RR order (expand hub aliases), compare
the four wheel `model.transform` matrices and the four accumulated
`skeleton.bones[model.bone_index].transform` matrices. Use exact numeric
equality on all entries and count unordered pairs of cars. 69 pairs
share all four wheel matrices, 68 also share all four bone matrices.
Of those 68, 50 give different `hub_y` predictions above, including 24
with identical tyre size tuples at both ends. The saved matrices cannot
identify the stock height setting. Even the exact same pair of LF/LR
bone Y values (212.12452/235.54833 mm displayed) occurs on 322 cars.

| Stock car | Saved LF/LR Y (mm) | Skeleton LF/LR Y (mm) | Model H front/rear (mm) | B.y (mm) | Reference hub Y (mm) |
| --- | ---: | ---: | ---: | ---: | ---: |
| REN_Clio197_07 | 143.77 / 143.77 | 144.21 / 144.21 | 209 / 196 | 0 | 103.65 / 116.65 |
| FOR_RoadsterBJ_32 | 162.11 / 163.37 | 161.22 / 160.72 | 140 / 220 | 0 | 153 / 135.5 |
| VW_Type2_HE_63 | 0 / 0 | 0 / 0 | 120 / 150 | 110 | 287.75 / 283 |
| JAG_IPACE_18 | 211.09 / 195.44 | 211.09 / 195.44 | 158 / 165 | 0 | 223.4 / 216.4 |

**Independent ground check.** Test the reference centres against the
body without fitting the arches. Assume circular nominal tyres on a flat
road with no roll. In model Y,Z coordinates let the upward unit normal
be `(cos(a), sin(a))`. Each centre must be its radius above the same
plane. Subtracting the two distance equations gives the near-level
solution below. This allows for body pitch even with unequal radii.

```python
dy, dz = rear_y - front_y, rear_z - front_z
a = asin((rear_radius - front_radius) / hypot(dy, dz)) - atan2(dy, dz)
clearance = front_radius + (y - front_y) * cos(a) + (z - front_z) * sin(a)
```

Use `fh4.stock`, exterior draw bit 0 and `selected_meshes` at imported
level 1 with a resolved `role` and the attachment's draw groups and
LOD mask. Exclude InteriorWindows, ControlArm,
Plate, Wheels, Brakes and TireCompound. Take the minimum over
`xyz[np.unique(indices)]` from `fh4.decode` per mesh. A plane's distance
is linear over a triangle. For a pair compare multisets of those
position arrays in index order, retaining duplicate meshes.

Tested the 25 nonzero B.y cars and the 11 spring exceptions (two in
both), plus the Clio 197, Roadster, I-PACE, standard Type 2, both
Clio 200 Cup and Alfa 8C variants, standard DB11 and Transit SSV.
Of 44 bodies only VW_Type2_HE_63 goes below the plane. The Clio 197,
Roadster and I-PACE minima are +143.82, +100.80 and +103.22 mm.
Substituting the spring defaults gives the same single failure.

Both Type 2 variants share all 283 position arrays. The same
`Chassis/exhaust_a_LODS0` Steel vertex at Y,Z = −77.239, 1965.223 mm
is 167.76 mm above the road on the standard car and **27.65 mm below**
on the HE. Reproduce the latter with wheelbase 2400 mm, B.z zero,
radii 297.75/323 mm and the centres above. The normal angle is
0.7162°. Adding B.y to both centres reduces clearance by
`B.y * cos(a)`. Omitting it gives +82.35 mm but still leaves the
previous rear arch failure. This falsifies universal ground clearance
under these assumptions. It cannot establish the runtime sign of B.y.

**Discriminating measurement.** For every car in each pair, record
body-relative spindle Y, active ride setting, suspension compression
and tyre deflection per wheel in the same stationary FH4 frame.
Compare the measured changes with these static predictions. Each
pair shares all eight matrices and both tyre sizes.

- AST_DB11_17 and AST_DB11_RETAIL_17 (ordinals 2527 and 3098) share
  394 body position arrays. Model height predicts 191/192.25 mm on
  both. The spring defaults predict the same on the base car but
  261/262.25 mm on RETAIL (95 instead of 165 mm). Curb weight differs.
- REN_Clio200Cup_10 and REN_Clio200Cup_HE_10 share 287 position arrays,
  curb weight and weight distribution. Equal load can still compress
  different springs by different amounts. Front/rear `DefSpringRate`
  changes from 40.9657/33.3 to 85.7304/62.16 and `MaxCompressHeight`
  from 124.5/123.5 to 100/100 mm. Both database sources predict HE
  centres 39.9/38.9 mm higher. The saved matrices predict no change.
- As a separate control, ast_vulcan_16 and AST_Vulcan_HE_16 share all
  292 surveyed position arrays, curb weight, weight distribution and
  `DefSpringRate` (116.964/110.4). Both model and default heights fall
  from 60/80 to 40/60 mm, predicting HE centres **20 mm higher** at
  both ends. Saved matrices predict no change. The HE also shifts
  `MaxCompressHeight` down 20 mm and has wider tracks, so still record
  compression and tyre deflection.

**DSF rest is a separate check.** In 21 existing four-wheel packages
(18 cars from `next-wheel/after`, `rotors/final` and
`rotors/coverage/after`), add `rest_offsets` from the final VO3D to each UPVH wheel Y
as in `car_render._rest_hubs`. All 84 agree within 0.045 mm with
`placement.host_hub_y` or `rear_hub_y` reported to four decimals.
On the Clio 197 the raw −421.683/−409.440 mm plus +11.821/−0.422 mm
returns −409.862 mm at both ends in DSF space. This checks
[`settle_wheels`](wheels.md#engine-visual-rest-offset-confirmed-static)
against the converter's target. It does not measure FH4 or DSF at runtime.
Local evidence in `out/pose` includes `roster.json`, `reuse.log`,
`matrices.json`, `geometry/`, `detail.log`, `dsf.json`, `review.log`
and the separate Vulcan comparison in `control.log`.

### Partial exports and manifest checks

The tyre width subtracted from each outer track comes from the stock
specification. Check both axle sizes and the year against the same
database connection that supplies the body, even if the export lacks
engine tables. Mixing a stale width with a current track changes the
hub span by the full width error. With no database the existing scene
fallback still applies.

The extra axle is optional. Both stock six-wheelers have a single
rear entry with a finite distance between zero and the wheelbase.
Reject ambiguous or invalid entries before converting the car.
An export without that table or matching row keeps the middle
spindle Z. Synthetic SQLite cases in `tests/test_fh4_db.py` exercise
these paths, including wrong front and rear sizes independently.

## Offline controls

Run `fh4 fleet` with the full export, the original hosts and the stock
specifications. The nine controls are under `out/fh4-tyres`. The original
importer rejected paired tyre libraries, so only the two truck baselines
used a manual shared `c` model while retaining their real sizes. This
reproduces the stretched single tyre fault without a donor size change.
The other seven controls used the same data before and after. The nine
builds in `after` all passed archive lint and package checks. Compare
against `before` and `extra-before`. The RX-7's three-VEHC render digest
and rear wheel geometry are unchanged. All eight target cars changed.

On both trucks, host 251 split its full wheel part 33 into parts 33 and
34 and its exterior wheel part 4 into parts 4 and 5. On the Ford rear
axle, the exterior wheel triangles increased from 19,010 to 26,298.
On the Mercedes they increased from 18,854 to 25,138. The reported
rear axial fit changed from 2.0219 to 1.0011 on the Ford and 1.8267
to 1.0003 on the Mercedes. Both retain their target hub spacing and
show two tyre bands per rear hub.

To isolate the affected axle, load each clean exterior with
`car_render.load_scene((vanilla, chunk), 1, interior=False)` and keep
the triangles flagged by `scene.info["wheel"]`. Use triangle centre Z
to select the front axle on the Supervan and rear on the other eight
cars. Frame each pair from its combined bounds and render both with a
fixed camera. The first pass exposed the Supervan's displaced front
rotor, also present on the baseline. Check these renders independently
of body, lamp or garage framing changes.

The final rotor reruns under `single` cover both Peels and the Supervan.
All three passed both checks. In `final-wheels.jpg` the Supervan rotor
sits on the centre wheel, the Trident's formerly spaced rear wheels
overlap and both trucks have separate tread bands. The paired axle
reports, exterior triangle counts, bounds and render digests are in
`final-comparison.json`. The P50 and Trident still have small hub
separations from their body track data. No drive test was made in this
comparison.

## Staggered stock sizes on a shared tyre basis (confirmed static)

The tyre ZIP supplies geometry for morphing, not a completed front
wheel to scale for the back. In the pinned reader
`scripts/carbin_importer.py`, lines 2097–2107 morph the rim using the
axle's width and rim diameter. Lines 2144–2154 morph the tyre using
the axle's width, aspect and rim diameters.
For example, FOR_RoadsterBJ_32 specifies 205/50 R15 and 275/60 R15.
The two nominal tyre radii are 293 and 355.5 mm. Scaling the whole
assembly by their ratio would increase the rim diameter too, although
both rim morphs take the same 15-inch input. Apply the normal LR
selection and its own rotor and tyre weights whenever the tyre tuples
differ. Fit that wheel using its own tyre bounds and centre, as for
the two paired tyre libraries. The rule has no size tolerance.

The stock replay in `out/next-wheel` covers 759 players. Of 365
different-size pairs, three already had a separate rear assembly.
For the remaining 362, the decoded LOD0 tyre triangles differ on all
362 and the rim triangles on 359. The LR rim path differs from LF
on 107 and the local spindle X on 88. Both rotor bindings are present
on 348 cars and absent on nine. ALF_33Stradale_68, fer_250lm_65,
FUN_F9_18, LOT_Eleven_56 and TG_TrackTor_18 have only a front rotor.
Do not copy it to the back. See `roster.json`, `geometry.json` and
`summary.log`.

All 95 selected vanilla hosts support distinct front and rear parts
after the normal DSF split in both the full and exterior entries.
Among these 362 cars, 57 already have separate parts on the host
and 303 already triggered a copy by size. AUD_RS3_11 and BMW_M5_18
add a copy. Their nominal widths differ by 10 mm and radii by 3.5 mm.
The previously shared part used the front dimensions for both.
See `hosts.json` and `hosts.log`.

At the Roadster's rear hub, the fitted rim's outer radial extent
changes from 249.69 to 205.49 mm, against 205.79 mm at the front.
This is the mesh extent including the lip, not the bead diameter.
On TG_TrackTor_18 it changes from 450.95 to 266.28 mm. Its rear
tyre centre correction is -7.008 mm in local X. The static Roadster
replay no longer finds an outboard tyre crossing with the body,
but still needs attention inboard at the knuckles. The Clio uses
equal sizes and keeps its previous overlap. See `intersections.json`.
This does not establish ride height under load. The 27 equal-size
cases with distinct rim paths and the common blur texture are
separate questions. No new height or centre offset is applied.

### Checking the rear track in the clearance survey

In `forza2dsf/conversion.py`, the rear half-track is half the outer
span less half the fitted rear width. To recover the span from a
placement report, add `rear_model.width * rear_fit[0]` to twice
`rear_half_track`. A shared model uses `tyre_width` instead. Reports
from before the axle fit have unit scale.

Compare both `wheel_clearance.as_fixed` and `forza_wheel` with the
two rear X coordinates in each full entry's UPVH wheel table. On the
five staggered builds in `out/next-wheel/{after,extra-after}`, using
the front width with the rear fit misplaced the predicted hubs by
4.963–99.095 mm. The largest error was on TG_TrackTor_18. With the
rear width, all ten predictions from each diagnostic agree within
0.015 mm. The reports round the fit and half-track to four decimals.

## Equal sizes with independent rim bindings (confirmed static)

In the pinned reader, `scripts/carbin_importer.py` lines 2091–2107
assign each Wheels model by bone index before applying its morph.
Equal weights do not imply equal models. Lines 2184–2200 and 2237–2254
locate the brake using that wheel's own spindle. Follow the LR binding
when the two left rim paths differ, including its own optional rotor.
For a shared tyre and equal sizes, compare the two decoded wheel
sections after giving both the same name. This includes indices,
positions, normals, UVs and material assignments at all imported LODs.
Keep a single section when they match. Keep the existing measured
tyre dimensions and centre in either case. Enabling nominal axle fits
just to add the rim would also change track and ground radius.

The `out/rims` survey checked all 759 stock specifications against
the readable database and CarScene. Of 394 equal-size cars, the three
single-wheel layouts already select a separate rear assembly.
Among the other 391, LF/LR paths differ on 27. RF/RR agree with this
classification throughout. Decode the non-blur exterior draws with
`selected_meshes`, `role` and `decode`, using the local spindle shift
above. Compare the indexed position triangles per LOD, also sorting
the corners and triangles at float32 precision to ignore ordering.
See `check.json`, `three.json`, `integrated.json` and `geometry-1.jpg`
through `geometry-3.jpg`.

- 24 of the 27 have different rim triangles. The Fiesta ST RX and
  Focus RS RX lose the solid front wheel cover at the rear. Spindle X
  differs on 18, including the Gurkha at 184.271 and 274.788 mm.
  The DeBerti drift truck has no rear rotor to attach at 706.123 mm.
- 19 have different rotor triangles or presence. On AST_DB4GT_60 the
  rim triangles match, but the rotor radius falls from 152.6 to
  139.7 mm. The union is 25. JAG_CType_53 and MG_TA_38 have identical
  sections, although only the MG has byte-identical rim files.
- All 364 shared rim paths have the same spindle X, rim LOD masks
  and paint flags. The rotor survey for #936 follows below.
  Of 352 different rotor paths or presence, 289 differ in the raw
  indexed positions, 286 after sorting at float32 precision. Of those,
  284 differ at the finest level. MAZ_Miata_94 and PON_GTOJudge_69
  differ only at coarser levels. JAG_IPACE_18 has radii of 175.0
  and 162.4 mm at the same spindle X. The next section checks which
  of those differences survive conversion.

Independent rear assemblies increase from 368 to 393. Of the 25
changes, 24 need a host wheel part copied. The Gurkha already has
two. In `out/rims/{before,after}` the Gurkha, DB4 GT, drift truck,
Escort Mk2 and Bronco BJ change rear triangles only in the clean
exterior position comparison. The C-Type, MG TA, I-PACE and Ford
Roadster keep identical visual digests. All 36 UPVH wheel positions
and collision cylinder dimensions agree exactly (`packed.json`).
These offline checks do not establish motion blur or loaded height.

## Independent brake rotors on shared rims (confirmed static)

A shared rim fixes the spindle offset, but it does not select the
rotor. In the pinned reader, `scripts/carbin_importer.py` lines
2155-2166 index the brake model by spindle. Lines 2184-2200 and
2237-2254 read the offset from the rim and translate the rotor by
that offset in spindle space. On the 364 stock cars with a shared
rim and tyre this gives the same local X on both axles, spindle X
minus half the tyre width. Decode that common rim and tyre once.
Attach only each spindle's own rotor draws, leaving them absent on
a spindle with none. This does not enable nominal axle fits.

The `out/rotors` survey checked all 759 stock CarScenes and database
sizes. First compare the material and indexed position, normal and
mapped UV tuples per imported LOD on the same sheet. Rotate each
triangle cyclically to its least tuple and count occurrences. This
ignores triangle order and vertex numbering while retaining winding
and duplicates. No rounding or distance threshold is used. See
`survey.json`, `report.log` and the eight `rotors-*.jpg` sheets of
the first differing LOD, with matching scale and a side profile.

- 286 differ in positions or presence. Three more differ only in
  normals (BMW_M3E30_91, HOL_Torana_77 and JAG_MkII38_59). All map
  to `inner_rim`. On 62 the sets of solid swatches differ, including
  missing rotors. None change only by material or UV.
- 75 match, including five with no rotor bindings. 72 have identical
  sections. FER_365GTB4_68 and MIT_LancerEvoVIGSR_99 reorder triangles.
  FOR_SVTRaptor_12 has different section data with identical draws.
- JAG_IPACE_18 uses 175.0 and 162.4 mm outer radii at spindle X
  122.875 mm. FOR_HooniganF150_77 binds its rear brakes to
  `inboardRotorLR/RR` instead of the wheel spindles. They remain
  unsupported. TOY_1_BajaTruck_93 and TOY_1_BajaTruckWP_93 have no
  rear rotors. All three lose the incorrect front rotor at the rear.
- On HEN_Velociraptor6x6_18 and MER_G63AMG6x6_14 the decoded LM and
  LR sections match at spindle X 152.686 and 110.624 mm respectively.
  Host 152 routes both pairs to its rear part in both entries
  (`extra.log`).

For selection, compare the same triangles with DSF's vertex encoder.
Subtract the measured tyre centre and turn about Y as in `wheel_point`.
The shared tyre has unit fit. `encode_vertices_batch` gives position
in 1/4096 m steps and the two spherical normal bytes. The common
sheet's solid UVs are exactly representable in half precision. Use
the material and those attributes before the axle-dependent sky bake.
PON_GTOJudge_69 differs by up to 0.14247 mm along X at LODs 2 and 3,
yet every position packs identically. A trial split cost 444 KiB and
changed only wheel sky. This is why source differences alone do not
justify a part copy.

Across the 289 source differences, seven pack identically at every
level. These are the GTO, HOL_Torana_77, HON_CivicGRC_H4_16,
JAG_MkII38_59, REN_Clio197_07, REN_Clio200Cup_10 and its HE variant.
Only split for levels used by the current attempt, after `wheel_lod`
substitution. The default full 3/4/5 and exterior 1 skip MAZ_Miata_94's
only difference at LOD 2. BMW_M3E30_91, POR_914_70 and SUN_Imp_66
first differ at the default full LOD 3 (`coarse.jpg`). The other 278
differ at the closest exterior level. Independent assemblies therefore
rise from 393 to 674. Of 281 new selections, 19 already have separate
host parts and 262 need a copy. These are default counts before size
retries. See `final-selection.json` and `verify-final-selection.log`.
The latter checks every differing source level independently with
integer positions and the two normal angles from `vertices.py`.

The first trial also submitted both assemblies for the common rim's
paint and blur. `Texturing._wheel_paint_scale` resolves overlapping
texels in triangle-count order. On FOR_HooniganF150_77 the 0.4 and
1.0 groups went from 2158 and 1932 triangles to 2468 and 3864.
This reversed their order and darkened the white rim details. Across
the 281 selections, 29 have overlapping swatches whose scale can
change when both assemblies contribute to coverage. Plan both
assemblies' material bindings. Keep the original rim and LF brake
for the common blur picture, paint priority and uncovered texels'
fallback. See `paint.json`, `sample.log` and `final-sample.log`.

The comparison in `paint.json` only checked common cells. LR also
has swatches that no front triangle samples. Let the additional LR
subsections paint those texels with their own technique before
applying the lookup tables. The rotors map to `inner_rim`, so
`forza_materials.wheel_paint_scale` gives the existing race
`inner_rim_V2` PaintScale of 0.4 (Tire/Normal.xml, #424).
Using the front fallback alone gave 1.0 on the Gremlin and 0.65
on the Capri. Both have a grey 150 rear swatch and must give 60.

Confirmed static in `out/rotors/coverage/survey.json`. Replay both
paint passes on all 281 selected cars' 2048-square wheel atlases.
All 1591 front cells match, including 393 also used by LR.
Of 21 LR-only cells on 20 cars, 17 change on 16 cars (two on the
Capri HE). The Hornet, Commodore VK, MINI Convertible and Skyline
2000GTR already had the correct fallback. All other atlas bytes
match. Native and Python application agree on the 20 and the
Hoonigan. See `swatches.jpg` for all 20.

In `out/rotors/{before,final}`, the packed I-PACE exterior changes
1152 triangles per rear wheel, reaching 175.1 then 162.5 mm from
the static hub. The Hoonigan loses 1296 per rear wheel. At full mask
4 the BMW changes 91 rear triangles' normals with unchanged positions.
All three change the wheel sky term on both axles as the arch bake
gets separate parts. Body draws and front positions, normals and UVs
match. The Miata, GTO, Integra R, C-Type and Ford Roadster have
identical visual digests. All 32 hub and collision cylinder records
agree in position and dimensions. The three packages grow by 312,
320 and 392 KiB respectively. See `final-packed.json`, `final-cost.json`
and `final-check-routed.log`. For full entries the local comparison
reader uses wheel record UIDs as documented in `upvh.md` (#947).
One alternating eight-car wheel decode took 6.97 then 7.86 CPU
seconds (`final-cpu.json`). The loaded machine's package timings
also varied on unchanged controls.

The paint correction alone in `out/rotors/coverage/{before,after}`
changes rear texture samples on 4752 exterior triangles across both
rear wheels on the Gremlin, 432 on the Capri, 4942 on the Capri HE,
2876 on the Mustang GT390 and 64 on the E-Type. Packed grey 150 on
the Gremlin decodes to RGB (148,149,148) before and (57,60,57)
after. The Capri goes from (98,97,98) to the same result. At full
mask 4 the standard Capri never samples the changed cell. On both
entries front and body samples, positions, normals and sky match.
Rear atlas UVs and derived gloss can change with the swatches.
The Hornet and Hoonigan have identical visual digests. Package
sizes, hubs and collision dimensions match on all seven. See
`coverage/packed.json`, `coverage/full.jpg` and `coverage/wheels.jpg`.
These are static checks. Ride height and steering remain open.

## Handed spinners (#919, confirmed static)

CarScene binds a model to each spindle. The stock audit in
`out/wheel-parity/audit.jsonl` covers 759 players. The opaque CH2 cap path
in `fh4_emblems.badge` applies on 32. Only three of those have different
local positions on opposite sides. NAP_Railton_33 has one L1 triangle
per hub, with zero visible samples in the packed face view. The Eagle
Speedster and Triumph TR3 have sculpted, oppositely handed knock-offs on
both axles at L1, L2 and L3. Re-reading the 32 and ten other controls
selects just those two cars (`out/handed/halfcell.log`). The Nissan
Fairlady Z uses CH1 and keeps its readable Z on both sides at L3.

### Source and precision

Require four exterior bindings. Cross-check spindle labels against
CarScene X (negative left) and Z relative to the axle midpoint (positive
front). The Nash Metropolitan swaps rear labels. In local wheel space
the right UPVH hub turns X and Z together about Y. Check each stock
mount against that basis, including YZ clocking. An extra half turn of
spin, as seen on the Wrangler, would invalidate this comparison.

The pinned reader's `Mesh.deserialize`, `read_sn16` and `process_mesh`
give POSITION0 format 13 as signed code / 32767 times mesh scale plus
translation, followed by weighted half-float morphs. Use identity model
and mesh bone frames only. The source cell width on each axis is
abs(scale) / 32767. Require the mount residual on every drawn point to
fit half a cell. The reader's `SetWheelAndTireTransforms` block sets the
wheel transform to the spindle matrix. `process_mesh` multiplies the
morphed row vector by that matrix before changing axes. Undo the tyre
shift and Z reversal from `fh4.decode` before testing the difference
from the hub basis. Across both cars at L1 through L3 the maximum is
0.02228 micrometres (1.045 percent of a half cell) on the Eagle and
0.01734 micrometres on the TR3 (`out/handed/review/bounds.log`).

At the finest level require the projected part to surround the axle and
have depth at a common YZ. Match the unique positions one-to-one under
local Z reflection. Check the mesh origins and the morphed positions
relative to those origins separately. For each comparison the two
independent half cells must overlap. Compare the shape difference at
the scale field's binary32 precision. The output retains the original
physical coordinates.

Measurements in `out/handed/bounds.log`, in micrometres on either axle,
use X, Y, Z order.

| Car | L1 unique points | Sum of half cells | Maximum physical reflection error |
| --- | ---: | --- | --- |
| EAE_Speedster_12 | 554 | 15.270198, 4.263436, 4.263436 | 0, 0, 4.248534 |
| TRI_TR3_62 | 233 | 15.917201, 4.263436, 4.263436 | 15.887399, 0.023146, 4.278337 |

Both sides store translate.z = -7.4505805969e-9 m. Reflection adds
0.01490116 micrometres to the gap on 16 TR3 points. Their raw Z codes
differ by one after reflection and their morph deltas agree. The 13
other TR3 points with unequal reflected morphs move by at most 0.08515
micrometres from that difference. The Eagle's morphs match. With the
origins removed, one Eagle and four TR3 points per axle exceed the
nominal Z cell in double arithmetic by at most 1.89e-18 m. All land
exactly on the boundary at binary32. The next representable value and
a shifted origin fail the tests in `tests/test_fh4_spinners.py`.

### Which draws to use

At every selected level require matching CH2 finishes, equal multisets
of scaled UV1 samples and opposite angular order in physical YZ. A
rotation preserves radii and the signed area determinant of any two
radial vectors. Take only mutually unique radii within the norm e of
the combined YZ half cells, with reflected YZ coordinates. Use the
match with the largest minimum radius across both sides as the first
vector. An on-axis point contributes no direction to the enclosure
test and would have zero determinant against every vector. A pair must
have opposite determinant signs, clear of the maximum perturbation
e (r1 + r2) + e squared from expanding the determinant. This excludes
spin, reordered indices and UV-only differences.

Take the authored right triangles, normals and UV1. Only 122 of 406
TR3 L1 triangles have the same reflected vertex triples and winding.
Simplification also moves vertices at lower levels (`out/handed/raw.log`).
The L1/L2/L3 draws carry 1104/420/54 triangles per Eagle hub and
406/211/94 per TR3 hub. Keep the original wheel swatch for blur and
the axle's own tyre and rotor. Plan the added sharp draws together
with the originals against the same 1,392,768-byte scratch DDS.

After the normal axle split, use the per-hub parts in `wheels.md` only
when this attempt draws a handed level. Both entries need independent
vertex and index ranges for every wheel draw. If either entry still
shares a single template across both axles, keep that template and
its original arch set. A spinner alone never forces a rear split.
Of the 16 full/exterior ladder combinations per car, 13 use a spinner
level and all 13 have distinct axle templates. The Eagle keeps two
axle templates for its staggered tyres on all 16. The TR3's rotors
differ at exactly L1 through L3, so the other three combinations share
one template (`out/handed/review/matrix.log`).

A split pair gets individual arch frames in `wheel_arches` order
(DSF +X left, -X right). This
changes baked s0.w on **both** sides even on tyre-only L4 and L5.
The 264-triangle fade discs at L1 and L3 keep their geometry and take
their own wheel's ring lighting. The body shadow mask stays identical.
FH4 supplies no `wheel2.xds`. Both original and added blur sections
use the shared `SPOKE_DISC` in full and `SPOKE_DISC_LOD1` in exterior
(`wheels.wheel_material`, `out/handed/review/discs-base.log`). This
route assumes the shared disc and does not plan a separate blur atlas.
Loose rotor and caliper builds keep the original axle path. FH4 already
puts its rotors in the wheel section and supplies no loose caliper mounts.

The packed trial, direct source comparison and contact sheets are in
`out/handed` (`pack.log`, `exact.log`, `sides.log`, `dispatch_sides.log`).
Forcing the Eagle from exterior L1 and nearest full L3 to L4 on both
removed the side split and reproduced all 11,583,488 bytes of a fresh
coarse control (`dispatch_retry.log`). No ride height or hub pose edits.

## Static ride height, nominal hub spacing and body rake (`#936`, confirmed static)

### ForzaTech showroom and 1g equilibrium (`FH1 default.xex`)

Disassembly of `FH1 default.xex` showroom placement
(`0x8265BE18..0x8265CF30`) and driving suspension initialization
(`0x82BF6904`, `0x82D32B10`, `0x82D33530`, `0x82D2EC70`) proves that
both showroom and 1g static equilibrium place wheels at the same
body-local position (`out/loaded936/report.md`):

- **Nominal tyre radius** (`0x8265C5D8..0x8265C628`):
  `R_nom = 0.0127 * WheelDiameterIN + 0.01 * W_nom * Aspect`.
- **Ride height** (`0x8265C798`, `0x8265C8C0`): `List_SpringDamperPhysics.DefRideHeight`
  via stock `List_UpgradeSpringDamper` (`IsStock = 1`), falling back to
  `Data_CarBody.ModelFrontStockRideHeight` / `ModelRearStockRideHeight`.
  In driving physics `0x82D33530` solves a 2x2 spring preload (`wheel+0x35c`)
  so static 1g equilibrium sits at `DefRideHeight` with zero extra sag.
- **Body-local hub coordinates** (`0x8265CCE4..0x8265CD70`):
  `X = ±(T_axle - W_nom) / 2 + B_x` (always nominal `W_nom`, even when
  morphed tyre meshes remain unscaled),
  `Y = B_y + R_nom - DefRideHeight` (`+B_y`, confirmed in both showroom
  `vaddfp128` at `0x8265CD64` and driving scalar `fadds`/`fmadds` at
  `0x82D32B88..0x82D32BCC`),
  `Z = ±WB / 2 + B_z`.
- **Body rake** (`0x8265CC8C..0x8265CCD0`): body world orientation is
  pitched along `(0, H_f - H_r, WB)`.
- **Legacy `CarTrackOffsets`** (`0x8265CC50`): across all 130 nonzero
  axles of the 79 FH4 cars carrying legacy `CarTrackOffsets` rows, both
  signs degrade LOD0 arch alignment at `(T - W_nom)/2 + Y_def`
  (`-offset`: 49 improved vs 81 worsened, fender-protruding axles
  `11 -> 47`, `paint` crossings `0 -> 4`; `+offset`: 43 improved vs 87
  worsened, `|lat|` 27 vs 102, `paint 0 -> 1`). Keep `CarTrackOffsets`
  ignored for FH4.

### 759-car FH4 tyre-to-body crossing sweep (`out/rake936/report.md`)

Across all 759 FH4 stock cars (3,040 corners including 6x6 middle
axles), moving from saved `CarScene` spindle `Y` + measured equal-axle
width (`base`) to `(T - W_nom)/2` + `Y_def = B_y + R_nom - DefRideHeight`
cuts crossings across every category:

- Any crossing: `219 -> 178` cars (`-41`), `593 -> 462` corners (`-131`).
- Outboard half: `143 -> 113` cars (`-30`), `381 -> 295` corners (`-86`).
- Painted exterior body: `39 -> 16` cars (`-23`, `-59%`), `89 -> 42`
  corners (`-47`, `-53%`); outboard painted body `30 -> 13` cars
  (`33 -> 13` vs nominal X + `saved_y`).
- All three `span936` paint-crossing blockers (`POR_356CEmory_64`,
  `FOR_Capri_HE_74`, `TOY_LandCruiserArctic_16`) plus
  `FOR_RoadsterBJ_32`, `REN_Clio197_07`, `BMW_M3E30_91` and
  `FOR_RangerRaptor_19` clear painted/body crossings. All 9
  `saved_LF_Y == 0` cars have zero painted crossings. Zero regular
  production road cars gain an outboard painted crossing (all 11
  outboard new paint hits are factory-slammed, wide-track `_HE_`,
  `_RETAIL_`, `WP`, `Hoonigan` or drift variants; 5 of the 11 clear to
  zero under Forza's `StaticCamber`).

### DSF rake requirement (`Driver.exe` 1.04 + 150 vanilla hosts)

- **150 vanilla hosts** (`out/rake936/vanilla_rake_survey.log`,
  `vanilla_body_rake.log`): among the 140 four-wheel hosts,
  `hub_y - mesh_r` agrees between front and rear within `0.5 mm` on 94,
  `2 mm` on 120, `5 mm` on 129, `10 mm` on 134, and `20 mm` on all 140
  (`p50 = 0.00 mm`). All 13 classic staggered supercars keep
  `hub_y_f - hub_y_r == R_f - R_r` (`|d_bot| <= 1.97 mm`) and author
  rake directly into the body mesh (e.g. host 210 Countach has
  `-110.4 mm` sill slope with `-0.79 mm` tyre-bottom delta).
- **`Driver.exe` 1.04** (`out/rake936/dsf_rake_analysis.md`):
  `0088F550` / `0088F595` computes the single scalar ground height
  `spec + 0x48F0 = R_0 - hub_0.y` from **slot 0 only** (11 call sites +
  35 direct reads: spawn `00749C0A`/`0082F60A`, cameras
  `005B7858`/`0088DF80`, shadow/ground contact `00872353`, undercarriage
  `008A9300`), and static/preview rendering (`008A7E00`) + offline
  `car_render.py` apply no chassis pitch. Leaving unequal tyre bottoms
  would spawn one axle up to 80–92 mm underground or floating and tilt
  cameras up to `±1.7°`.
- **Rigid axle-height pivot**: for the 492/759 stock FH4 cars with
  `|H_f - H_r| > 0.5 mm` (`-80.0 mm` on `FOR_RoadsterBJ_32` to
  `+92.0 mm` on `HON_TrophyTruck_15`, `|theta| <= 1.772°`), pitching all
  non-wheel body-frame geometry, gauges, exterior backing, popup tracks
  and 6x6 `middle_z` around the axle-height midpoint
  `(0, B_y + (R_f + R_r)/2 - (H_f + H_r)/2, mid_z)` by
  `theta = atan2(H_r - H_f, WB)` with `WB' = hypot(WB, H_r - H_f)` keeps
  tyre bottoms strictly level (`Y_bot_f == Y_bot_r`), avoids the
  `R * sin(theta)` longitudinal arch shift of a ground-plane pivot (up
  to `13.53 mm`), and bounds hub-to-arch residual to `<= 0.935 mm`
  longitudinal and `<= 0.014 mm` vertical across all 759 cars.
