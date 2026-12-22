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
