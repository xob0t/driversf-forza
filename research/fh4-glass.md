# FH4 rear windows and opaque tinted glass

## Shader selection (confirmed static)

The 2018 Jaguar I-PACE uses the material name `ID21_gls_window` on
three different exterior shaders. At the closest exterior LOD the left
rear door pane has 132 triangles on `car_window`, the hatch pane has 524
on `car_rearglass` and the roof has 1,092 on `car_limotintglass`. All
three materials were read. Only the door originally went to DSF glass.
The hatch got an opaque grey swatch and the roof got the white fallback.
The bounds of the roof draw on `body_a_LODS0` in the decoded scene are
X -0.598 to 0.598, Y 1.264 to 1.354 and Z -0.385 to 1.219 metres.

In `media/_library/Shaders.zip`, read each shader's CBMP bindings in
`<name>/<name>.shaderbin` as in [lamp lenses](fh4-lenses.md). Use
D3DDisassemble on `<name>/<name>CarLightScenario.pc.pso` in that folder.
The local copies and disassemblies are in `out/ipace-visual-research`.

| Program | CBMP start | Tint entry | Pixel outputs |
| --- | ---: | ---: | --- |
| car_window | 0x5cc | 0x5e4 | o0 and o1 |
| car_rearglass | 0x614 | 0x62c | o0 and o1 |
| car_limotintglass | 0x674 | absent | o0 only |

In both transmissive programs the bytes `bf d9 25 19 10 00` bind tint
421910975 at byte 16, CB0[0][1]. The first instructions select that tint
with or without the other colour multiplier. In the I-PACE the door and
hatch bind the same linear RGB (0.35153264 in each channel, sRGB 160).
The two shaders end in the same transmission calculation, including
these instructions from the rear glass disassembly (lines 2634-2637).

```text
mul r0.yzw, r0.yyyy, r1.xxyz
mul r0.yzw, r0.xxxx, r0.yyzw
mad r0.yzw, r0.yyzw, r1.wwww, l(0, -1, -1, -1)
mad o1.xyz, CB3[4][28].wwww, r0.yzwy, l(1, 1, 1, 0)
```

Route `car_rearglass` on the `glassr` part to the existing `window`
technique, including aliases such as `gls_clear` which the generic
material-name rule would drop. Keep the mesh check. The Austin Seven
uses the same program on a front bumper. The separate heater and opaque
border on the hatch have their own shaders and keep their existing routes.

The opaque program has only three CBMP entries, no tint binding and
no transmission target. Its final output is lit colour in o0.xyz and
CB3[4][28].w in o0.w. Reuse the existing `gls_limotint` material route
to `black_glass` when the exterior slot would otherwise fall through
to textured trim. This is the converter's opaque trim technique
(`forza_materials.TECHNIQUES`). Preserve explicit roles, omitted meshes
and cabin treatments. These two changes select DSF techniques. They
do not reproduce FH4's view-dependent lighting or its glass tint response.

## Survey and build checks

The Steam player survey in `out/ipace-visual-research/survey.json`
uses the stock selection in `out/fh4-stock/all/specifications.json`.
Keep stock attachments on draw-group bit 0, skip wheels, brakes, tyres,
control arms, plates and interior windows, and require a material,
render-pass bit 4 and an exterior LOD shared by the mesh and its
attachment. Count each mesh record once, including separate LOD meshes.

Of 793 stock `car_rearglass` draws, all 793 have the tint binding.
None of 866 `car_limotintglass` draws has it. The changes are in
`out/ipace-visual-research/changes.json`.

| Route | Previous role | Changed mesh records | Cars |
| --- | --- | ---: | ---: |
| Rear pane to window | 279 textured trim, 20 omitted | 299 | 60 |
| Opaque glass to black_glass | textured trim | 296 | 48 |
| Either | | 595 | 97 |

The other 455 rear panes were already windows. This initial comparison
left 39 rear-shader records outside `glassr` unchanged. They include bumpers (14),
tail lamps (9), trunk (3), `glassm` on LAM_Bellissima_17 (3) and
`trunkglass` on the two Huayras (10). The attachment check below
accounts for the latter two part names. Of the opaque shader draws,
428 already had the named black glass treatment. The cabin (73),
explicit window (39) and body paint (16) routes and 14 omitted draws
remain unchanged.

The I-PACE changes five rear pane and five roof records. JAG_FPace_17
changes five rear pane records and one on each wing mirror. On
VW_94_IDR_18 the four changes are `Material__27` on `glassf`, using
the opaque shader. The other four controls, MAZ_RX7_97, MAZ_MX5_16,
MOR_3Wheeler_14 and MER_24_RaceTruck_15, have no changes from these
two rules.

On `JAG_IPACE_18`, the same garage view in `out/ipace-check/before`
and `out/ipace-check/after` shows the roof changing from solid white to
dark trim. In the matched rear cameras of VM runs `vm2-20261222-231310` and
`vm2-20261222-231527`, observe-06 changes from a white panel to a
transparent hatch with visible heating lines and cabin.

## Additional I-PACE observations

In `out/ipace-visual-research/all.json` the two
`glassBumperRSideMarker` meshes on each side use `glm_ch1bumpglass`
(66 triangles) and `gls_ch2glossopacityemissive` (48 triangles). All
four use linear tint (0.30498734, 0.00303527, 0.00060705), equivalent
to sRGB (150, 10, 2). Before these checks the left draws both went
to textured trim and the right to window and omitted, from material
names `gls_windsheild` and `gls_clear`. The door mirror covers
`glasswingMirrorSideMarker` each have 143 + 4 triangles with unit tint
on `glm_ch1bumpglass`, previously white textured trim. These markers
sit outside the PrimaryLights and SecondaryLights groups covered by
the [initial lens survey](fh4-lenses.md). A lens binding does not
identify an indicator controller.

The cockpit display slots `17_nav` and `24_digital_gauges` use
`digitalgauge` and `digitalgauge_clearcoat`, respectively. Both still
use the generic interior fallback (#935). The analogue needle reader
does not populate these screens.

## Driver glass and paired panes (confirmed static)

The stock LOD0 audit in `out/fh4-scene-audit/glass.py` and `glass.txt`
covers 759 player cars. Select Windows and InteriorWindows attachments
with the requested draw group, a material, pass bit 0x10 and LOD0
(bit 0x02) in both the attachment and mesh masks. In the pinned
`carbin_importer.py`, lines 72–73 label the exterior and cockpit group
bits 0x01 and 0x02. Lines 2082–2085 and 2304–2309 test the two LOD
masks and pass separately. Among 12,828 records across both views,
5,321 on 747 cars include the cockpit bit. This is a static selection
for the port. It does not establish which LOD FH4 requests at runtime.

### Which side of the pane

In the I-PACE the outer Windows group is 0x05 and the inner
InteriorWindows group is 0x27. The latter also has the exterior bit.
The two sides have different meshes. Sum the cross products of the
two edge vectors of each decoded triangle and normalize the result
to get an area-weighted direction from the winding.

| I-PACE surface | Outer triangles | Outer direction | Inner triangles | Inner direction |
| --- | ---: | --- | ---: | --- |
| Windscreen | 690 | (0, 0.912, -0.410) | 116 | (0, -0.912, 0.409) |
| Left rear door | 132 | (-0.890, 0.453, 0.041) | 112 | (0.890, -0.453, -0.041) |
| Hatch | 524 | (0, 0.937, 0.349) | 180 | (0, -0.937, -0.349) |

The RX-7 windscreen uses 378 triangles on each side at the same
area and centroid, with opposite winding. DSF builds one interior
smear surface and its damage states per window group
(`glass.InteriorGlass._window`). Supplying both sides would give it
two surfaces. Keep the inner side for the cockpit when it exists.
Keep the exterior selection separate.

The main pane programs are `car_window`, `car_window_interior`,
`car_rearglass`, `car_windsheild`, `car_windsheild_interior` and the
two windscreen programs with the `_lego` suffix. Identify the pane
by the lower-case mesh prefix before the first underscore. Collect
positions only from visible InteriorWindows draws on these programs.
For the cockpit omit a Windows draw on one of these programs when its
position is in that set. This leaves mirrors and trim alone. Both
Caterham R500s keep their rear-view mirror in Windows.

Of the 134 Windows draws on these programs with the cockpit bit,
121 on 42 cars have an inner position match after removing a trailing
`int`. Two aliases account for seven more.

* Group `glasslfsmall` and `glassrfsmall` with their respective front
  doors. On CIT_DS3Racing_11 the outer 185 triangles match the 185
  inner triangles named `glasslfint` on the left and `glassrfint` on
  the right, at the same centres and areas. FOR_EscortRS1600_73 and
  FOR_MustangGT390_68 also have the two different names. FER_365GTB4_68
  splits 153 outer triangles per side across two inner draws of 39 and
  114. Preserve each inner draw.
* For `car_windsheild` on `glassc` the inner pane is `glassfint`.
  The canopy on PLY_AtomicPunkBJ_59 has centre (0, 0.7958, 0.7270)
  metres on both sides, areas 1.42337 and 1.42414 square metres and
  opposite directions. Other `glassc` shaders can serve partitions.

The resulting 128 matches on 43 cars include 86 where both attachments
have the exact same draw-group mask. For each match, the dot product of
the outer direction and that of the nearest inner draw by area-weighted
centroid at that position was negative. The largest was -0.6282 on
LEG_Cooper_67. This checks orientation only. It does not prove equal
surface coverage. The six remaining outer draws are the ARI_Atom_13
windscreen, BMW_M5_12 and MAS_Ghibli_14 roof glass, FOR_HooniganRS200_86
partition and two SHE_CobraDaytona_65 vents. The Atom lacks an inner
windscreen. The Ford's inner partition only has group 0x05.

### Transmission and additional layers

Use `media/_library/Shaders.zip` and the PC CarLightScenario programs
as above. LEGO programs are below `pg_vehicles/lego`. The table gives
the line writing RGB transmission to o1 in the saved D3DDisassemble
output and the number of cockpit-selected InteriorWindows mesh records
before conversion.

| Program | Line | Draws |
| --- | ---: | ---: |
| car_window_interior | 492 | 2,825 |
| car_windsheild_interior | 493 | 746 |
| car_windsheild_interior_lego | 473 | 6 |
| car_windsheild_lego | 2588 | 1 |
| int_simpleglass | 1588 | 185 |
| w_int_simpleglass | 1714 | 2 |
| int_simpleglass_lego | 1600 | 4 |

For example, the ordinary and LEGO interior windscreen programs both
end their RGB transmission calculation with these two instructions.

```text
mad r0.yzw, r0.yyzw, r0.xxxx, l(0, -1, -1, -1)
mad o1.xyz, CB4[4][28].wwww, r0.yzwy, l(1, 1, 1, 0)
```

The two interior windscreen programs account for 743 front draws on
742 cars. MCL_Speedtail_19 has two, one named `ID25_gls_opaque`.
Eight ordinary draws are on `glassrint` and a LEGO draw is on
`glasslrint`. Use the mesh position for the DSF panel. A mesh can
still carry other surfaces. LEX_ISF_09 has a side-facing
`car_window_interior` draw on `glassfint` in addition to the windscreen.

All 185 `int_simpleglass` and both `w_int_simpleglass` interior draws
bind tint 421910975 and use pass 0x1c. Of the 185, 177 accompany a main
pane on the same part, including all 13 on `glassfint`. On the Morgan
three-wheeler the windscreen has 0.07412 square metres of inner pane
and 0.00657 of `int_simpleglass` called `gls_edge`. Elsewhere the same
program stands alone, including the 0.10756 square metre partition in
ACU_NSX_16 and the 0.11549 square metre `gls_clear` in BMW_i8_15.
Use transparent glass for these surfaces without letting an edge
alone establish the presence of a main pane. `int_simplediffuse`
writes o0 alone. The I-PACE has 46 triangles of this trim on
`glassfint` alongside the 116 transparent triangles.

The Lotus 2-Eleven also uses `int_gls_ch1glossopacityemissive`
on the lower windscreen (628 triangles, 0.04196 square metres).
Its PC program writes transmission to o1.xyz at line 1728.
Preserve it as glass. The opaque window surround uses pass 0x11.
The `tircockpit` suffix instead identifies an internal-reflection
layer covering the pane on two brick cars. Leave that additional
layer out until the reflection pass is supported.

Additional layers require separate handling. The 140 cockpit-selected
InteriorWindows `ch1_alphablend` draws include 137 on `glassrint`.
On the I-PACE the inner 92-triangle draw covers 0.6124 square metres
and binds `defrostlines_001_opac` at 1770825295, the mask described
in [FH4 import](fh4-import.md). HYU_VelosterN_19 uses
`blankwhite_diff` in the same slot. Check the binding before applying
the heater rule. The 23 `int_ch1_windshieldlivery_001` draws use a
scalar opacity term in o1 (line 1583), as does `ch1_alphablend`
(line 1569). Treating the whole overlay as solid trim risks obscuring
the view. The word `livery` alone cannot decide the role either.
LAM_Jarama_76 uses `car_window_interior` on two side-window parts
ending in `intlivery`. The pane checks do not verify banner opacity,
LEGO internal reflections, damage placement or visibility at runtime.

Local evidence in `out/ipace-visual-research` includes `panes.log`,
`summaryglass.log`, `alias.log`, `confirm.log`, `last.log` and
`glasstargets.log`. The targeted decode in `orient.py` and
`glass-orientation.json` covers 64 cars including all 47 with a
cockpit-selected outer main pane. The alias and shader counts use
the full stock audit.

## Review of the two driving views (confirmed static)

### Exterior aliases

The preceding 595 changes on 97 cars measure the first two routes
in isolation. Replaying the same four shader families with the Windows
attachment check gives 637 changes on 106 cars. The extra 42 include
the following cases.

* On BMW_M5_12 and BMW_M5E39_03, `sunglass` and `glssunroof` are
  sheets of 0.54289 and 0.38082 square metres with normal Y of
  0.9974 and 0.9983. Despite the `gls_limoTint` label, all nine draws
  use `car_window` with tint sRGB 20. DSF glass transmits but does
  not reproduce this dark tint.
* LAM_Bellissima_17 has three `glassm` draws on Windows. Its LOD0
  pane covers 0.14504 square metres and faces (0, 0.1724, 0.9850).
  The `car_rearglass` binding has tint sRGB 225.
* Both Huayras have `trunkglass` using `car_rearglass` with the same
  tint, identical bounds and centres, area 0.20020 square metres and
  normal (0, 0.9461, 0.3237). One is on Windows, the other on trunk.
  Accept that mesh name for the rear shader on either attachment.
  This recovers ten previously omitted `gls_clear` draws. The bumper,
  lamp and unrelated trunk parts still do not qualify.
* ALF_P3_34, LAM_AventadorJ_12 and LR_RangeRover_70 use `glassf`,
  PLY_AtomicPunkBJ_59 the windscreen alias `glassc`. Twenty draws
  change technique from window to frontwindow.

The targeted variant survey found a further 47 changes on five LEGO
cars and 12 on five cars with `car_window_interior` in Windows.
The measured subtotal of 696 records on 116 cars is incomplete for
coarser variant LODs. See `out/ipace-visual-research/review-geo.json`,
`review-baseline-diff.json` and `subtotal-check.log`.

### Cockpit overlays and panels

After excluding main panes and the four supported edge programs, the
759-car LOD0 source survey counts these records before material lookup.

| Pass | Windows | InteriorWindows |
| --- | ---: | ---: |
| 0x11 | 78 | 916 |
| 0x1c | 8 | 159 |
| 0x38 | 16 | 145 |
| 0x3c | 30 | 54 |

Use the same pass test on both attachments. The PC CarLightScenario
`car_windsheildbanner` reads the atlas at line 127 and multiplies
its alpha into o0.w at 2163. Both 599XX cars have a separate 0x11
banner base. `int_ch1_normdiffuseopacity` reads alpha or opacity at
114-120 and multiplies it into o0.w at 1652. The 0x38 draws include
screws and rivets represented by cutouts. All 25 distinct sampled
single-channel masks vary, as do all 11 banner atlas alpha channels.
The 0x3c programs also write transmission or inverse alpha to o1.
Keep unsupported layers out of solid cockpit trim. This costs some
details, including the paired clear mid-side surfaces on FOR_Coupe_32.
Each pair has opposite normals and area 0.05975 square metres on
each side. See `opacity.json`, `roles-special.log` and `hard.log` in
the same survey directory. The alternate rear defroster now has its
own rule below.

Keep 0x11 opaque draws apart from the TIR helpers described above.
The 22 livery-part draws on 15 cars include real opaque bases. On
FOR_RangerT6_14 one spans Y 1.2736 to 1.3756 over a windscreen
spanning 0.9357 to 1.3784 metres. No area or name filter is used.
The sheet planner and geometry now share pass and view selection,
including the rear heater's shader, position and mask binding.

Strip whitespace from the pane prefix and preserve LM, RM, LR, RR
and T as distinct sections. These are the named slots in
`glass.slot_for`. This separates adjacent mid and rear UV frames.
Other positions keep their own groups, with DSF's existing geometric
fallback for orientation. Internal partitions still need damage
checks because `glass_link` uses triangle facing and Z.

### Passive covers in the driver view

The resolved `detail_glass_fh4` role accounts for 292 cockpit draws
on 65 cars, or 94,455 source triangles before visibility. All also
occur in the exterior view. Only the exterior installs the native
multiply and reflection passes. In the cockpit that role would use
opaque textured geometry for both drawing and visibility. Use the
existing clear headlamp technique `glass` for the driver copy. The
material reaches `InteriorGlass.add` through `forza2dsf/geometry.py`.
The resulting `/lamp/` groups get neither a windscreen cut nor a
window donor. Retain the 95 left and 82 right headlight sections
and 20 tail light draws. For the 95 body draws, use `light_cover`
to also bypass the earlier front/rear record override in `glass_link`.
Seven cars have only body-mounted covers. A synthetic forward-facing
triangle retained its original panel bytes in each light section
but took the windscreen record in body. See
`out/fh4-scene-audit/lamp-review/{lamps,glass-test}.json`.
The cockpit glass is neutral and cannot reproduce the exterior tint
and mask. Emitter roles are unchanged.

### Clear instrument covers (#967, confirmed static and VM trial)

The stock Clio 197 has a separate 74-triangle cover over the dials.
Its material `ID01_gls_clear|glassgaugecluster_a` falls through to opaque
`interior`. The DBS uses `Glass` for the same program over its clock.
Both source meshes also draw outside. Only change the driver binding
for `Gauges`, normalised part `glassgaugecluster`, pass 0x1c, shader
`int_simpleglass`, with the complete clear parameter set below and
the existing `interior` role.

| int_simpleglass.shaderbin CBMP | Key | Byte | Stored value |
| --- | ---: | ---: | --- |
| 0x646 | 421910975 | 0 | (1, 1, 1, 1) |
| 0x65c | 1087173465 | 16 | 0.25 |
| 0x672 | 3255745165 | 20 | float32(0.02) |
| 0x688 | 3179414405 | 24 | 1 |

The end of `int_simpleglassCarLightScenario.pc.pso` computes a
transmission term from the tint and the scalar at byte 20.

```text
add r0.z, l(1.000000), -CB0[0][1].y
mul r1.xyz, r0.zzzz, CB0[0][0].xyzx
mul r1.xyz, r0.xxxx, r1.xyzx
mad r0.yzw, r1.xxyz, r0.yyyy, l(0, -1, -1, -1)
mad o1.xyz, CB3[4][28].wwww, r0.yzwy, l(1, 1, 1, 0)
```

Further factors affect the output, so 0.02 alone cannot specify opacity.
The same shader occurs on tinted indicators. Of 262 `int_simpleglass`
driver draws on Gauges across 759 players, 229 have the cluster part
and 224 of those have this quartet. Keep the 140 skipped, three `detail_glass_clear`
and one chrome binding unchanged. The 80 opaque bindings account for
6,699 source triangles on 80 cars.

DSF has a vanilla instrument cover on the Zonda Cinque (232). From
the head camera, rays to the unique vertices and triangle centres of
`Digital_Dials` intersect ten `GLOBAL_Glass_LOD5` faces 1.82–4.71 mm
ahead of the display (278/278 samples, versus 0/150 on `Dials`).
They have UID `0012cc8576953429`, stride 28 and chassis s9 (0,0,0,1).
Use the existing cockpit `glass` technique on `glassgaugecluster_fh4`.
Its `/lamp/` surface group gets no donor cracks, shards or windscreen
cut. The section keeps the default chassis link. The Clio and DBS use
the ordinary DSF surface mapping. All 304 packed corner and centroid
samples pass the blue-channel discard at mip zero in glass bands 0–2
and fail in band 3. This tests the UVs independently of the runtime
chassis damage state.

The [source projections and VM trial](https://github.com/xob0t/driversf-forza/issues/967#issuecomment-7979127142)
cover the same 80 bindings as the current survey. From the wheel-derived
eye, 73 covers have an analogue target, 34 digital, 29 both (78 distinct).
Only 76 have one inside a straight-ahead 70° horizontal view and 77
at 100°. The Racing Puma also has eight opaque `Dash/glassgaugepod`
triangles matching the Gauges cover within 13 micrometres. This leaves
the duplicate in place. The drift 370Z's three circles face carbon fibre.
The DBS clock appears in a tilted detail view. Its downward slope of
0.678 exceeds the 0.670 vertical half-extent at 100° horizontal, 16:9.

VM1 runs `vm1-20261223-071012` and `vm1-20261223-071331` compared
0a2c709d with an in-memory trial. The Clio scales and lower car graphic
became visible, both main needles moved from rest to 20 mph and the
cover stayed clear through the visual damage sequence. The scales
are faint at night. The upper display remains blank (#935). The Mazda
left the cockpit view during damage. The probe did not measure the
chassis crack state.

Rebuilt the Clio, DBS and MX-5 in that order on 074b24e1 before and
after this change. All six kind 1 payloads match their respective VM
archives byte for byte. Only the Clio and DBS cockpit entries change
within the new pair, gaining 74 and two glass faces. The original
glass UV, s9 and s12 data and DashboardInstrument buffers match.
The Clio lower display goes from zero to 754 visible pixels at the
1280 × 720 report eye and 8,064 in the tilted 720 × 400 detail.
See `out/glass967/{scope,confirm,more,bands,views}.log`.

### Diffuse swatches and checks

The opaque limo program has reflection but no diffuse base. Match
the zero diffuse of the existing black glass technique (see
`cockpit.geometry._procedural_flat_colour`). The cockpit classifier
promotes trim to a texture, so it needs a real black texel in the
source sheet. Without that texel the missing colour fallback supplies
white. Of 203 selected opaque-shader draws on 121 cars, 120 resolve
to black glass and 73 to interior. These 193 textured cockpit draws
on 118 cars had no swatch. The other ten have explicit glass or
paint roles. The I-PACE has three affected draws on the overhead
console, dashboard bezel and roof.

The 759-car replay in `out/fh4-review/{source,audit}.json` also finds
44 previously solid overlays on 21 cars removed, two Mustang edges
routed to glass and 934 named LM/RM/LR/RR/T draws on 414 cars. All
counts precede visibility and overlap across categories.

Against the previous driver-group build, the eleven garage PNGs in
`out/fh4-review` have identical pixels. At one selected cockpit angle
per car, changes are visible on AUD_RS7_13, FOR_DebertiMustang_18,
NAP_Railton_33 and ULT_EvolutionCoupe_15. The Napier still shows
overlapping layers in the offline windscreen view. The full rear
views also differ on the Audi and 2016 Huayra. The latter now has
glass on the engine cover. The I-PACE and i8 exterior entries change
digest without a pixel change in the two checked views. See
`comparison.json`, `compare.log` and `windows.jpg`. The VM run
`vm2-20261223-000210` retained the I-PACE's front window divider
and door frame in DriverEye at speed. This checks neither damage
nor the tint of every pane.

## Two-channel window glass (confirmed static)

In the PC CarLightScenario disassemblies, `gls_ch2glossopacityemissive`
writes RGB transmission to o1 at line 2620 and its interior counterpart
`int_gls_ch2glossopacityemissive` at 1580. Both multiply the tint by
the remaining transmission before the final multiply-add. The stock
survey in `out/next-pane/survey.json` checks Windows and InteriorWindows
on all 759 player scenes at every converted exterior LOD and cockpit
LOD0. Do not infer transparency from a slot named clear on other
programs. The exterior program also appears on other slots including
frosted glass and metal.

On Windows the two explicit clear slots carry opposite faces.
FOR_Coupe_32 has both in group 7. At LOD0 each left face covers
0.05975 square metres. The area-weighted winding directions are
(-0.6805, 0, -0.7328) on `gls_clear` and (0.6805, 0, 0.7328) on
`gls_clear_inside`. The right pair mirrors X. Only the outer slot
continues through all four coarser levels. Previously the outer
surfaces were omitted and the two inner faces became exterior trim.
Keep the ten outer draws as exterior glass and the two inner draws
as cockpit glass. Intersect with the source visibility and LOD bits.

Both 2016 Subaru WRX STI VT15r variants have four outer clear draws
apiece. The LOD0 left insert has area 0.02305 square metres and
faces (-0.7876, 0.6148, -0.0417). The main window beside it covers
0.29161 square metres. Four inward draws per car on the interior
program complement that main window. The only other interior draw
is the Escort RS Cosworth roof. Its 0.31726 square metre area and
centre agree with the outer pane and the winding reverses. Restore
these nine as transparent cockpit surfaces without treating every
insert as a replacement for a main pane. See the decoded surfaces
in `out/ipace-visual-research/review-geo.json`. This maps the glass
role only. DSF still supplies the transmission and damage treatment.

For these passes CBMP binds tint 421910975 to CB0[0][0].xyz and
opacity 3255745165 to CB0[0][1].y. The latter is subtracted from
one in the transmission path (interior assembly 1576-1580, exterior
540-544 and 2616-2620). Slot names distinguish views, not opacity.
The Coupe sets 0.02, the Subaru inserts 0.90. The F50's `glassm`
uses slot `glass` with 0.02 on the same exterior program and remains
trim pending classification of the remaining slots (#937).

For the selected insert positions, use the same section in both
views. The existing `pane_position` aliases put `glasslfsmall` and
`glasslf` in one front door frame, likewise on the right. The frame
contains the main pane and slider, so its shatter border follows
the whole window. Vanilla door roles 31/32 move each assembly as one
piece. Preserve the explicit left and right mid-window sections for
the Coupe. The DSF side slots are keyed by section, so treating the
vent wings as a windscreen based on their normals would put them
at opposite edges of one UV rectangle. Likewise the inward roof
normal (0, -0.9992, 0.0411) must not relink it to the rear window.

Packed checks in `out/next-pane/{fixed,roof-fixed}` give the Coupe
vents and Escort roof the same chassis record (0,0) in both views.
The two Subaru windows now have one door record each for all 530
left and 546 right triangles. The exterior state-3 survey's worst
middle shatter is 1% on each car, down from 14% and 10% before
restoring the inserts and 23% and 18% with separate slider frames.

## Rear heater tiling (confirmed static)

The PC `ch1_alphablend` CarLightScenario input signature puts TEXCOORD0
in v0.xy. In the shaderbin, CBMP at 0x69C maps key 3417561480 to byte
64 (texture enabled) and 0x65A maps 1334899531 to byte 32 (UV scale).
TXMP at 0x6B6 maps opacity 1770825295 to slot 16. Lines 95–102 select
between the sampled red channel and constant one. Lines 1567–1569
use the result in the colour and transmission outputs.

```
ine r0.x, l(0), CB0[0][4].x
ieq r0.x, r0.x, l(-1)
if_nz r0.x
  mul r0.xy, v0.xyxx, CB0[0][2].xyxx
  sample r0.x, r0.xyxx, T5[16].xyzw, S1[1]
else
  mov r0.x, l(1.000000)
endif
```

The shader's disabled branch uses opacity one. Keep the original
triangles and swatch in the selected views. The binding identifies
the heater even when disabled, but it needs no texture read, atlas
slot or tiling parameter in that case.

The pinned reader's `MaterialSystemObject` (lines 716–759) inherits
parent parameters, then overwrites them by hash from MTPR or DFPR.
`Library.bind` uses that dictionary directly. The reader supplies
no further default for a missing switch or scale. Reject a rear
heater with no switch, or an enabled one with no scale, giving the
material name and missing hash. The reader initializes UVs to integer
(0, 0) at line 1203. Convert to floating point before the V transform
so a fractional repeat works on an entire slice of those coordinates.

The pinned reader (d126767b, `carbin_importer.py` lines 1291–1296)
applies the mesh transform and stores (U, 1 − V). Recover source V
first, then multiply by the material's Y scale before clipping each
repeated interval. At stored V 0.5 and the E63 S scale 2.75 this
gives 1.375, which wraps to row 12 of 32. Flipping after scaling
would give −0.375 and sample row 20. The [binary mask clipper](fh4-import.md)
uses rows 12–13 on `defrostlines_001_opac` and row 12 on
`defrostlines_008_opac`. U has no effect because each row is constant.

The 759-scene Windows and InteriorWindows survey in `out/next-heater`
intersects attachment and mesh LODs with the selected driving views.
All 533 `ch1_alphablend` defrost records have the switch on and a
two-component scale. Disabled and incomplete bindings are covered by
synthetic tests. Of 517 rear records, 433 on 260 cars have binary
row masks. Replaying
`mesh_data` against 2a832118 reproduces the predicted clipped positions
on all 59 non-unit V records across 34 cars. On 33 cars 42 `glassr`
and 16 `glassrint` records change. The Z4 M Coupe remains empty.
Counting each candidate mesh once before downstream culling gives
10,035 triangles before and 54,042 after. The 374 unit V and 84
two-dimensional rear records are unchanged. A second replay against
b7c9c8c4 in `out/next-heater/review944` produced the same report.
The switch and integer UV fixes preserve all 517 stock mesh results,
including positions, vertices, indices and atlas selection.

The comparison sheets `stripes-1.jpg` through `stripes-3.jpg` show
every candidate. Ten records on eight cars gain geometry, including
2,184 triangles on the Vantage GT12. On the Pulsar GTI-R the inward
wires already have their shape. V near 0.00525 times 76 retains all
248 triangles. The Jarama's stripes run vertically in its source UVs.
On HON_NSXRGT_05 and MER_ProjectEAT_17 the zero vectors select
transparent row zero, removing 4,766 and 752 triangles respectively.
See `summary.log`, `replay.json` and `check.log`. This check covers
neither distant texture filtering nor runtime visibility. Scaling
two-dimensional atlas masks and decoding alternate passes such as
`int_ch1_normdiffuseopacity` remain separate work under #937.

## Two-dimensional rear heaters (confirmed static)

The same multiply above applies to both coordinates of the opacity map.
The PC pixel shader uses implicit LOD. Its RTS0 has no static samplers.
The register names survive in the Steam executable's embedded DXBC
reflection tables. At file offsets 0x56742A0, 0x56807D0 and 0x5688760
the shaders bind `g_samplerLinearClamp` at s0, `g_samplerLinearWrap`
at s1, `g_samplerBilinearClamp` at s3 and `g_samplerSpecCube` at s5.
This shared register layout supports repeating the mask at s1.
The stripped car shader's `mode_default` alone does not specify wrapping.

Of the 84 two-dimensional `ch1_alphablend` rear records on 58 cars,
81 have unit scale. All three exceptions use `defrostlines_005_opac`,
256 by 256 BC4_UNORM with nine mips. On LR_Velar_18 both the exterior
and cabin scale by (3.25, 1.1). Source U 0.11855–0.88145 becomes
0.38529–2.86471. Column 29 now crosses the pane twice. Source V
0.20171–0.79829 becomes 0.22188–0.87812, spanning 14 horizontal wires
(rows 67 through 223 in steps of 12). At U = 1 and 2 both sides of
the base image agree throughout that V range. The only unequal edge
texels are in rows 12 and 27.

FOR_HooniganEscort_78 shares its UV bounds and 96 triangles with the
unit-scale FOR_EscortRS1800_77 but sets (0, 0). The whole draw samples
the origin with zero derivatives. All four texels of the wrapped linear
footprint are transparent at level zero. A zero scale alone would not
establish transparency. The 64 by 64 mip already has one nonzero corner
and the last mip is 20/255.

The converter previously sent all 2D heaters to a 512-square sheet
cell with the reader's unscaled coordinates. `atlas_uv` clamps cell
edges by half a texel. On the exterior, `decals.prepare_body` sends
`cockpit_badge` to `cutout.cut_alpha_tested`. On the inside,
`cockpit.interior` supplies a backing colour to `Texturing` for
alpha-tested art. The cabin material's alpha controls specular
response ([cockpit](cockpit.md)). For scaled binary masks use the
existing heater geometry approach in both views. Group identical rows,
clip first to each repeated V band and then to the opaque U runs in
that band. Full rows need no U cuts. This covers wire intersections
once, retains the original face winding and avoids atlas seams. Keep
unit-scale 2D art on its existing path. Grayscale masks retain the
atlas and use the scaled coordinates with the reader flip restored.
No stock grayscale heater has non-unit scale.

In `out/heater2d`, replaying the 759 scenes against 360dbd44 changed
only these three of 517 supported rear records. The Velar produced
1,157 exterior and 621 inward triangles and the Hoonigan produced
none. The exterior cutout stage previously made 2,053 and 1,152
triangles respectively. The 16 `int_ch1_normdiffuseopacity` records
on four Mustangs use a different shader, covered below.

`projection.py` independently rasterized the source and clipped meshes
at 1600 by 820. Coverage matched the repeated base texel squares on
all 1,080,046 exterior and 1,078,047 inward Velar samples, including
3,615 per view within half a texel of a U seam. All 689,159 Hoonigan
samples were clear. This is binary coverage. Thresholding wrapped
bilinear level-zero samples at half instead differs on 111 exterior
and 115 inward Velar samples. Geometry does not reproduce fractional
opacity or the original mip chain at a distance. See `fields.log`,
`replay.json`, `projection.log` and `projection.jpg`.

## Rear heater cutouts (confirmed static)

In 759 stock scenes, FOR_DebertiMustang_18, FOR_MustangGT_18,
FOR_MustangRTRSpec5_18 and FOR_ShelbyGT350R_16 each have three
`Windows/glassr` draws and one `InteriorWindows/glassrint` draw using
`int_ch1_normdiffuseopacity`, pass 0x38 and `defrostlines_002_opac`.
All 16 bind the same material values. In the PC CarLightScenario
vertex shader, TEXCOORD0 is v3.xy. Line 357 applies the mesh scale
and offset to o0.xy, the same operation the reader performs before
flipping V. Recover (U, 1 − stored V) as for the other heaters.

| Shaderbin map offset | Key | Binding | Value on these draws |
| --- | --- | --- | --- |
| CBMP 0x74E | 4111874494 | byte 0 | linear diffuse, sRGB (57, 43, 40) |
| CBMP 0x7BC | 1334899531 | byte 72 | (1, 1) |
| CBMP 0x814 | 94634471 | byte 112 | false, select t16 |
| CBMP 0x82A | 2560295535 | byte 116 | false, keep diffuse |
| CBMP 0x882 | 2797540840 | byte 132 | true, keep sampled opacity |
| TXMP 0x89A | 1770825295 | t16 | BC4_UNORM opacity |

Pixel shader lines 112–127 select t17 RGBA with its own scale if
CB0[0][7].x is set. Otherwise they take this branch. The destination
is w, so the last component of the swizzle selects red.

```
mul r5.xy, v0.xyxx, CB0[0][4].zwzz
sample r4.w, r5.xyxx, T5[16].yzwx, S1[1]
mov r4.xyz, CB0[0][0].xyzx
```

CB0[0][7].y would zero the diffuse. At lines 178–185 a clear
CB0[0][8].y would replace r4.w with one. Line 1652 writes
`mul o0.w, r4.w, CB3[4][28].w`. Restrict the conversion to the
observed switch combination and rear defrost binding. The program
uses implicit LOD and has no discard instruction. It does not
establish a runtime alpha threshold.

The 512 by 256 base image contains only 0 and 255. Both near meshes
are already 256 triangles of wires. Their V range in texels is
189.382–189.649, entirely within opaque row 189. The area-weighted
unit face directions are approximately (0, 0.956, 0.292) outside
and (0, −0.956, −0.292) inside. Use only the inward draw in the
cockpit, including when the outward attachment also has the cockpit
bit (Deberti group 39). The two coarser exterior meshes each use
four triangles across the pane. Clip both dimensions of the binary
mask even at unit scale. The covered surface drops from 0.697 to
0.050 m² per mesh. Use the existing diffuse swatch on the resulting
geometry. An interior atlas badge would fill the gaps.

In `out/mustang-heater`, `replay.py` found 35,643 previously selected
window draws and four additions. Source triangles, UVs and clipped
triangles match across the four cars for each draw. Independent
1600 by 820 projections match the base texel squares exactly.
Of 881,524 and 881,534 projected samples, 63,735 and 63,716 are
covered on importer LODs 2 and 3. All 97,708 outward and 97,719
inward near samples survive. This represents binary base coverage
only. Bilinear sampling over the near UV bounds gives 217–255 at
level zero, 86–97 at level one and 17 at the last of ten mips.
Geometry cannot reproduce that fade. See `mip.log` and `projection.log`.

Paired builds on ae63dbb7 pack LOD3 into full mask 4. Each replaces
four solid triangles with 188. The cockpit visibility pass retains
220, 239, 244 and 245 new triangles respectively in the order above.
No existing cockpit triangles disappear. Repacking changes interior
UVs and baked occlusion. At 1200 by 640 the forward view's mean
absolute RGB change is 0.014–0.037 on a 0–255 scale. Clean exterior
and full masks 8 and 16 match pixel for pixel from behind. See
`audit.log`, `packed.log`, `extra.log`, `full.jpg` and `interior.jpg`.

## Shift patterns (#1192, confirmed static)

The rear heater shader above also has a textured branch. In the PC
`int_ch1_normdiffuseopacityCarLightScenario` disassembly, VSO line 357
expands TEXCOORD0 by the mesh transform. The reader has already applied
that transform and flipped V. PSO lines 112–127 select the source of
both diffuse RGB and coverage together. With CB0[0][7].x set, lines
115–116 read

```
mul r4.xy, v0.xyxx, CB0[0][4].xyxx
sample r4.xyzw, r4.xyxx, T6[17].xyzw, S1[1]
```

`int_ch1_normdiffuseopacity.shaderbin` maps 142355561 at CBMP 0x7A6
to byte 64 (the xy scale), and 3165326196 at TXMP 0x8B0 to t17.
On the seven stock shift labels the pass is 0x38, the scale is (1, 1),
94634471 is true, 2560295535 is false (keep diffuse) and 2797540840
is true (keep sampled alpha at lines 178–185). Thus
`r4 = t17.sample(u, 1 - stored_v)` and line 1652 writes
`o0.w = r4.w * CB3[4][28].w`. Lines 118–120, which sample t16 red
and take constant RGB from 4111874494, are inactive. That constant
gave six bright green swatches and one grey one (Corsa).

Select the BC7_UNORM_SRGB binding under the shared car texture library's
`shiftpatterns/swatches/`. The Skyline mesh starts with `handBrake_label`.
Keep encoded RGB and linear alpha at native texel density. The 850CSi,
E36 and Skyline UV bounds extend past a tile edge, including a small
float overshoot on the E36. Use `joint_gauge_window` to repeat the
texels over the padded transformed domain of the selected meshes per
binding. Keep vertex interpolation continuous across seams. After all
existing ART reservations, the smallest free fitting symbol cell is
`int_symbolscustom_001` (256 square) for the two 128-square maps and
`symbols_embossed` (512 square) for the five 256-square maps. No ART
owner moved. Without a supported binding and a fitting window the draw
keeps its previous route.

Use the existing DSF `cockpit_badge` route for both views, retaining
the section, positions, normals and winding. The cockpit's
`FORZA_Decal_LOD1` uses `clip(a - 0.5)`. This is DSF's coverage rule.
Exterior LOD1 cuts geometry with `cut_alpha_tested`. The RX-3 has
alpha 254–255 throughout, predicting zero cuts despite its red R,
white diagram and black background.

### Stock survey and packed views

At f21a09ac, scan `selected_meshes` across 759 player scenes for this
shader and pass. Of the 76 diffuse-enabled draws falling through to
`interior` on 46 cars, exactly seven (151 triangles) match. The other
69 on 39 cars remain flat (#1223). All seven are CenterConsole draws
in the cockpit and exterior LOD1. `out/survey.jsonl`, `out/audit.log`
and paired `fh4 fleet --host-free --jobs 1` builds in `out/before`
and `out/after` record selection, allocation and the packed result.

| Car | Source tris | Window (texels) | Extra cut → made | Net cutout Δ | Packed exterior Δ |
| --- | ---: | ---: | ---: | ---: | ---: |
| FOR_Capri_74 | 2 | 260 × 260 | 2 → 224 | +222 | +222 |
| FOR_Capri_HE_74 | 2 | 260 × 260 | 2 → 224 | +222 | +222 |
| BMW_850CSi_96 | 12 | 244 × 276 | 12 → 517 | +505 | +505 |
| BMW_E36M3_97 | 8 | 148 × 144 | 8 → 347 | +339 | +335 |
| MAZ_RX3_73 | 60 | 260 × 264 | 0 → 0 | 0 | 0 |
| NIS_SkylineGTRVSpec_95 | 57 | 272 × 240 | 35 → 723 | +688 | +664 |
| VAU_CorsaVXR_09 | 10 | 88 × 140 | 9 → 361 | +352 | +349 |

The cutout columns subtract the baseline `interior/cockpit_badge`
report. There were no new fallbacks. The last column counts triangles
in the packed clean exterior alone, excluding the cockpit copy.
Packed cockpit totals stayed equal except on the Skyline (52,923 to
52,908). The import retained all 57 source triangles. The existing
decal and visibility passes select a subset for the packed view.
All 16 archives passed lint. The MAZ_MX5_16 control's chunk and all
six package members matched byte for byte.

The draw digests changed on just the seven labels' cars. The reference
region matcher needs a disc extraction cache unavailable for these FH4
inputs. Direct day and dark cockpit comparisons and five standard
exterior views at 800 × 450 used the packed chunks on ocean
(`out/shift-1192/out/views.log`). All standard exterior frames matched.
Centre-console close-ups of each packed cockpit and LOD1 showed each
source diagram, including the BMW stripes and the Skyline's dark ink.

### DriverEye check (confirmed runtime)

In diagnostic copies of FOR_Capri_74, put the eye on the
centreline and aim 25 degrees down via VO3D p430 and p434. Verify
that restoring those fields recovers the original VO3D bytes. At
1920 × 1080 on Wine + DXVK, spool 304 in `ocean-20261227-065453`
frame 26 has the green rectangle in front of the low clock.
`ocean-20261227-070222` frames 39–47 show the white H with 1 and 3
above and R, 2 and 4 below. No green fill or visible depth flicker
in those frames. The shipped camera and label depth are unchanged.

## Interior windscreen liveries (confirmed static)

In 759 stock scenes, 23 cars have one active InteriorWindows draw using
`int_ch1_windshieldlivery_001` each. Intersect the mesh and attachment
LOD masks with 0x02, require attachment group bit 0x02 and mesh pass bit
0x10. The resulting passes are 0x3c (21) and 0x1c (2). Material and
part labels vary, including `blackglass` and `glasslfintlivery`. Use
the shader and its switches. The exterior banners and other interior
livery layers use separate programs.

The PC CarLightScenario vertex shader at line 354 passes TEXCOORD0
through the mesh scale and offset (`mad o0.xy, v2.xyxx, CB0[1][1].ywyy,
CB0[1][1].xzxx`). Undo the pinned reader's V flip to get these coordinates.
The pixel shader samples t17.wxyz and t16.r at that same UV with s12.
In the shaderbin the bindings are

| Offset | Hash | Input |
| --- | ---: | --- |
| 0x77e | 2561877057 | base RGB, byte 0 |
| 0x7c0 | 65870207 | opacity, byte 36 |
| 0x7d6 | 3073366582 | select mask, byte 48 |
| 0x7ec | 1395131121 | force coverage, byte 52 |
| 0x806 | 3809937978 | mask, t16 |
| 0x81c | 4238628311 | diffuse, t17 |
| 0x836 | 2830664354 | sampler, s12 |

Lines 97–109, 120–126 and 1581–1583 give the following inputs to
lighting and final transmission. The material opacity and the scene
factor are separate from the colour mix.

```
weight = select_mask ? mask.r : diffuse.a
albedo = force_coverage ? lerp(base, diffuse.rgb, weight) : diffuse.rgb
alpha = (force_coverage ? 1 : weight) * opacity * CB3[4][28].w
o0.rgb = alpha * lit_colour
o1 = 1 - alpha
```

The 23 source projections in `out/livery/source.jpg` use the resolved
mesh bindings and bilinear base-level samples before scene fade, lighting
and any manufacturer substitution. Of 21 fractional strips (opacity
0.5–0.9), six have varying RGB at this resolution. CHE_777_CorvetteFD_13,
FER_117_599FD_18, FOR_25_MustangRTRFD_18, FOR_88_MustangRTRFD_18 and
NIS_64_370ZFD_18 show red edges. MER_24_RaceTruck_15 shows reversed
lettering at 0.85 opacity. No alpha threshold preserves those layers.
`CockpitBinding.material` binds cabin art to the interior texture.
GPCH 169 uses alpha for specular response ([cockpit](cockpit.md)) and
visibility tests opaque geometry. `InteriorGlass` maps glass to the
shared damage texture and cuts out the windscreen centre. Neither path
provides an arbitrary alpha-blended image over the pane.

Two materials have opacity one. PEU_207Super2000_07 still takes
diffuse alpha. Its BC7 footprint is opaque at levels 0–2 but includes
254 at level 3 and 184 at level 5. Its attachment flag 256 intersects
manufacturer group 3840 referencing `windshieldbanner_base` in its
single finish. Keep it out pending material substitution and blending.
The other nonzero flags belong to the Mercedes and FOR_14_FiestaGRC_17.
Require an explicit zero flag for the full material name. The reader
omits overridden slots from this table ([paint](fh4-paint.md)).

VW_94_IDR_18 has group 0x26, LOD mask 3, pass 0x3c and flag zero.
The shader forces full coverage and uses diffuse alpha only to mix
colour. All 225 vertices have UV (0.01370627, 0.01626158), giving zero
derivatives. The 1024-square BC7 sRGB map at t17 has RGB 240 and
alpha 254, 254, 250, 254 at (13–14, 16–17). Mixing in linear space
over base 0.205078706 gives sRGB 239.68 for point sampling and 239.59
for bilinear. Both round to 240. Accept only an interior footprint with
one UV, this shader branch and matching quantized point and linear
results. This avoids assuming the filter or border state of s12.
Use the original triangles as cabin trim without adding a glass panel.

The packed 1152 by 648 forward view from the reported eye at 90 degrees
horizontal FOV changed 36,775 pixels. Projecting the source onto the
old opaque depth buffer predicted 36,796, with 36,770 in common.
All 346 triangles survived. The compressed swatch reads 238 per RGB
channel. Sky terms 0–0.0625 leave the inward face dark. The glass donor
and panel assignment are unchanged. See `out/livery` (`stock.json`,
`vso.asm`, `pso.asm`, `mips.log`, `project.log` and `final-check.log`).
This tests static coverage. Scene fade, damaged glass and in-game
appearance remain unverified.

## Simple glass on front doors (confirmed static, #937)

The stock replay in `out/side-panes` uses the attachment and mesh masks,
draw groups and selected views of 759 cars. All 1,715 `car_window` draws
on parts ending in `small` already use glass. The F50's five two-channel
`glassm` draws are a separate centre partition. At LOD1 the area centroid
is (0.00024, 0.89339, 0.48060) m with area-weighted normal (0, -0.11539,
0.99331). There is no driver draw. Both F50 front side windows use the
`small` aliases. The I-PACE has a main pane and opaque `int_simplediffuse`
trim on each side in both views. Preserve the frames and mirror mounts.

The 185 selected `InteriorWindows` draws using `int_simpleglass` already
use glass. Of 58 exterior `Windows` draws with that shader (15 cars,
pass 0x1c), ten were glass, 38 fell through to solid trim and ten named
`gls_clear` disappeared. The slot names include `plastic_mgl` and even
`engine_fluid_container`. Check the active program and parameters.

Using the CBMP bindings above, the PC CarLightScenario pixel shader
(lines 136–138 and 1566–1588 of `pso.asm`) gives this clean transmission
at full instance weight and zero fog. Both the distance term r2.w and
the reflection dot product c are saturated.

```
g = saturate(CB0[0][1].z) * r2.w
F = 0.015 + g * (0.0275 + min(exp2(-9.28 * c), 0.475 * g))
o1.rgb = CB0[0][0].rgb * (1 - CB0[0][1].y) * (1 - F)
```

Thus 1 − F lies in [0.4825, 0.985] across angles. Even the darkest
source has a positive transmitted component at grazing incidence.
The table gives the weakest channel at r2.w = 1. Tint alpha never
enters this product (zero on the Lotus).

| RGB | Opacity | Gloss | Draws | c = 0 | c = 0.5 | c = 1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.37626, 0.48515, 0.48515 | 0.60 | 1 | 29 | 0.0726 | 0.1381 | 0.1439 |
| 0.57758 grey | 0.50 | 0.4641 | 12 | 0.2512 | 0.2754 | 0.2806 |
| White | 0.30 | 1 | 10 | 0.3377 | 0.6422 | 0.6691 |
| White | 0.02 | 1 | 6 | 0.4729 | 0.8990 | 0.9368 |
| White | 0.60 | 1 | 1 | 0.1930 | 0.3670 | 0.3824 |

Require a selected front door on the same side at LOD1, a main
`car_window` on the exact part at every insert level, and a single
supplementary `int_simpleglass` surface per level. DSF glass draws
both windings ([culling](gui-assets.md)). Use the source geometry,
with no new opposite face or reflected copy. In `footprints.log` and
`depth.log` each insert is rasterised along the main pane's area normal
in a 1200 × 540 frame. No accepted triangle matches a main triangle
in either winding. The Bowler strips project 99.43% onto the main pane
but lie 1.32–4.52 mm behind it. The Diablo's LOD1 slides are fully over
the main pane with median separation 2.78–2.85 mm. Coarser sheets can
intersect locally. On the Mustangs and C63 only 6.4–6.7% and 0.4–1.1%
of the narrow edge projects onto the pane. The Audi right edge projects
inside it but runs almost across it (normal dot 0.065).

| Stock cases | Draws | Result |
| --- | ---: | --- |
| ACU_NSX_16, POR_356RSREmory_60 | 4 + 6 | Already glass on glassc and the Porsche doors |
| BOW_NemesisEXR_12 | 2 | Restore both skipped inserts |
| LAM_DiabloGTR_99 | 8 | Both slides, LOD1–4 |
| AUD_2_SportQuattro_86, MER_C63AMGCoupe_16 | 1 + 2 | Right edge only on Audi, both edges on Mercedes |
| FOR_DebertiMustang_18, FOR_MustangGT_18, FOR_MustangGT500_20, FOR_MustangRTRSpec5_18, FOR_ShelbyGT350R_16 | 10 | Both edges per car |
| PEE_P50_62, BMW_98_325iFD_89 | 3 + 6 | No corresponding right door or rear doors |
| FER_F40Competizione_89 | 4 | Main on the small alias, inward car_window_interior on the ordinary part |
| LOT_EliseGT1_97 | 12 | Keep the whole assembly separate |

On the Lotus the outward and inward faces at LOD2–3 have identical
parameters and opposite winding. Their projected footprints overlap
92.88–99.27% depending on direction and side, with median depth
separation 1.14–1.59 mm. The outlines differ. Dropping either loses
coverage and keeping both doubles the two-sided layer over most of it.
This leaves eight skipped and 17 solid draws across four cars.

### Door links and shatter

Changing the material alone leaves four of the Diablo's 208 LOD1
insert triangles per side on the chassis. On the Deberti it leaves
all 64 per side there. Use the paired front-door section from #941
for the insert and the selected glass of that position. The section
uses host role 31 or 32, with one `side_front` UV frame. Keep the
driver selection, including the Deberti's two dual-view draws.
Semantic 9 byte 0 follows the swinging panel and byte 1 selects its
damage state. The clean exterior has only merged geometry. In the
full entry the UPVH door record also identifies a separate MODL part.

Sample band 3 of the vanilla glass texture with `glass.panel_looks`
(28 samples per triangle, blue ≥ 3 survives). For the Audi right
mask 4, the 35 `car_window/window_gls` triangles originally split
18 on chassis (0, 0) and 17 on door (7, 8). Each group's own centre
retained 1/28 and 1/130 respectively. Over the whole pane's centre
the same geometry retains 2/171 before and after, with all triangles
now on the door. The new Audi insert only draws in the clean
exterior. Its samples all fall in the hole when the band changes.
For context the same mask and central test on vanilla front doors
gives 1/175 on 147, 2/153 on 227 and 5/95 or 6/95 on 212. These
counts are a check on the existing DSF mapping.

## Ordinary front panes and opening doors (#937, confirmed static)

The regular front pane can split even without a supplementary surface.
The 1986 Sport quattro is a useful pair. Its right-hand insert and
surround already move together under #1001. On the left, the generic
side-window majority and span test assigns adjacent triangles to the
chassis and the moving door. The cockpit takes the section majority
at the finest full-entry level, including opaque trim, then can
redirect individual faces to the front or rear glass by their normals.

### Evidence in the stock scene

Use the selected draws, including the driver view, for each side
independently. For example on the I-PACE, the left-hand exterior
`glasslf` at levels 1 through 5, `glasslfint` in the driver group
and the `doorlf` geometry all use the rigid `boneDoorLF`, with the
same skeleton transform. The two finest door levels use the metal
and rubber trim passes and the coarser ones also carry
`carpaint_standard`. The 1986 Audi has a painted door skin at all
five levels. Its several left-hand window draws, including the slide,
share that door's transform.

Check this identity across models by bone name and full transform,
since the numeric indices are local to their skeletons. Require
same-side Doors geometry at every glass level, a painted skin in
the set and no skin weights. Keep the plain `car_window` and
`car_window_interior` pair with optional `int_simplediffuse` trim.
The unique track for that bone in `Animations/doorLF_open.gr2` or
`doorRF_open.gr2` has to change orientation between zero and the
animation duration. The GR2 track's orientation curve is at +20,
position at +36 and scale at +52 (`fh4.motion`). Opposite quaternion
signs describe the same orientation. On both cars the front doors
turn about 60 degrees. On VW_94_IDR_18 the doors translate 98.88 m
upwards with constant orientation. This supplies no hinge evidence.

Across 759 stock player scenes, 375 sides on 193 cars pass this
source test. The window name alone cannot decide ownership. Keep
the F50's small aliases, the Fiesta ST's mixed door and root-bound
quarter lights, Peel P50's fixed right pane without a door, opaque
limo glass and separately rigged child windows outside this rule.
A frameless edge or sliding inset needs the same rigid evidence as
the rest of the pane. No change to insert selection or its sections.

### Assigning the DSF record

Carry only the source evidence through the scene reader. Retain
the original section names, vertex pools, transforms and trim.
After the finest body assignment decides the actual swinging set,
check for one available UPVH front door on that side (31 for LF,
32 for RF) with a transform slot, hinge and separate MODL part.
For a swinging match only, assign the section's `window` triangles
to that pair before collecting section votes and part membership.
This leaves the original votes for other materials intact. Use the
same pair for the cabin, including faces with front or rear normals.
Recheck against the plan after panel renumbering. A retry can use
a coarser full entry or a cached assignment.

An early change to the paired section is unsafe. The Peel P50 on
host 179 has a real left door, but DSF holds it shut.
`DamagePlan.bound` freezes the transform while preserving the door
damage index. The early trial changed (0, 0) to (0, 11) and added
30/30/10 triangles to detached part 18. At state 3 on that door
alone it left 2.07/2.07/1.45% of the full pane's centre intact in
place of 100%. Waiting for the swinging set preserves the complete
chunk, including the fixed right pane's existing cabin links.

### Packed trial on six stock cars

Match each source triangle to all three packed corners after placement
and position quantisation. Counts below are triangles on the correct
moving door before and after the local trial. The last count in each
cell is the whole pane. At masks 4, 8 and 16 the same counts occur
on the separate door part. Masks 2 and 64 are the clean exterior
and driver entries.

| Side and host | 2 | 4 | 8 | 16 | 64 |
| --- | ---: | ---: | ---: | ---: | ---: |
| AUD_2_SportQuattro_86 LF, 142 | 239 → 264 | 16 → 35 | 14 → 29 | 2 → 4 | 0 → 360 |
| Same Audi RF, #1001 | 277 | 35 | 29 | 3 | 360 |
| JAG_IPACE_18 each, 250 | 127 | 13 | 10 → 11 | 3 → 4 | 105 |
| AUD_SportQuattro_83 each, 142 | 140 | 13 | 11 | 5 | 140 |

Use a synthetic 25 degree rotation around the packed UPVH hinge
axis and pivot. A point left behind misses its door by
`2 sin(25° / 2) × perpendicular distance to axis`. This tests the
links independently of the FH4 opening clip or DSF gameplay angle.
The Audi LF gaps in table order are 414, 469, 469, 450 and 468 mm.
The I-PACE has 527 and 553 mm gaps at masks 8 and 16. All go to
zero. On the Audi the original cabin had 281 triangles on (0, 0),
22 on (0, 21) and 57 on (0, 4). All 360 take (9, 10), as do the
12 crack and 104 shard triangles from donor 138.

Apply band 3 only to the door damage index, with the whole pane
defining the centre as above. On Audi LF masks 2/4/8/16 the share
remaining falls from 15.51/29.24/12.84/38.24% to
0.20/1.17/0/0%. On the I-PACE masks 8 and 16 it falls from
3.59/12.90% to zero. All-record shatter and glass UVs are unchanged.
The 1983 Audi, Peel, F50 and Fiesta keep identical chunks and
reports. The F50 still splits, including a chassis-bound cabin.

Run folder `out/door-glass`. The first six pairs at eb7fb1e7 are
`current` and `guarded`. The rejected early routing is `trial`.
The older fleet is only historical context. Just 171 of its 759
host IDs still matched. Of 320 swinging eligible sides there,
318 had complete exterior matches, 252 split on at least one mask
and 262 missed the door on some or all of a pane. The old cockpit
report linked 21 of 318 to another record. Its reduced geometry
precludes the same per-corner cockpit check.

### Coarser full entries and the cabin cache

Repeat the six pairs on 4f39d7e0 after the Audi dial change
(`base2`, `guard2`, `check2.log`). The table and damage results
above repeat. The Audi chunk shrinks by 4,096 bytes, the I-PACE
size stays equal. No triangles are added. The Audi's left door
box is recomputed from its new membership. UPVH record 34's
reported centre changes from (0.702, 0.476) to (0.701, 0.477)
in X and Y. All right-hand glass vertex bytes are identical,
including the insert. The right driver view is pixel-identical.
Looking through both panes from outside can still show a change.

On ALF_Giulia_16, host 196, deliberately continue past the first
successful size check to exercise the four full-entry choices in
`port_car.FULL_LADDER`. This forces a retry for the experiment.
The stock car fits at the first choice. In `base3` the cockpit
uses the front doors (10, 11) and (8, 9) for 3/4/5, 4/4/5 and
4/5/5. At 5/5/5 both level 5 triangles per side are on the
chassis. The cabin now puts all 84 triangles per side there too.
The separate door parts have no glass at those masks.
In `guard3` the cabin keeps each door through all four attempts.
At 5/5/5 both triangles per side also stay with the detached
door. The unchanged clean exterior level has 114 triangles per
side, of which 15 on each side used another panel before the trial.

For an order check, start cold at 5/5/5, request 3/4/5, then
return to 5/5/5 (`base4`, `guard4`). The ordinary cache has
separate keys for chassis and doors. Cold and warm 5/5/5 both
lose the links in the original Giulia. The cause is the selected
level's majority, not stale cache data. In the trial merge the
exact s9 bytes into the cabin skin before building the cache key.
Also include the names with forced links, since equal defaults
alone do not distinguish whether a face can be redirected by its
normal. The Giulia's key then contains `glassLF = 10,11,0,1`,
`glassRF = 8,9,0,1` and both names, and hits twice. BMW_M5_12
has no level 5 front pane at all. Its cabin also needs the
independent source and swinging-door evidence at this retry.

### Stock assignment coverage and integrated pairs

Replay the 193 eligible stock cars at 4f39d7e0 with the current
database-selected hosts, before and after the door override. Run
the normal scene, placement, material, panel and mirror planning,
then stop before mesh packing. Compare bound pairs on each selected
window triangle at levels 1–5 and each driver triangle for finest
full level 3, 4 or 5. Check the assignment and member cache on
177 cars. The other 16 plans disable reuse. The later #1003 front
bumper backing draws run after this assignment.

Of the 375 sides, 298 on 153 cars have a swinging match. The
other 77 sides on 40 cars keep their original decisions. At the
default exterior level 1 and full levels 3/4/5, 256 sides on
133 cars change. Of these, 252 on 131 cars were split across
records within a level. The rest missed their door without a split.
These are assignment counts, before any individual car's size check.

| Source level | Changed sides | Cars |
| --- | ---: | ---: |
| Exterior 1 | 87 | 48 |
| Exterior 2 (retry) | 97 | 52 |
| Full 3 | 117 | 62 |
| Full 4 | 157 | 84 |
| Full 5 | 205 | 109 |
| Cabin via 3 | 31 | 18 |
| Cabin via 4 | 69 | 42 |
| Cabin via 5 | 93 | 56 |

The union over all retry choices adds only the BMW M5's two
sides. Its left pane also changes at exterior level 2. Of the
moving sides, 95 on 58 cars previously changed cabin links with
the selected full level. Now none do. All 19 previously varying
held sides on 12 cars retain their original variation. No changes
to other section counts or the swinging set in the replay.
See `out/door-glass/review.log` and the [paired views and all
258 projected sides](https://github.com/xob0t/driversf-forza/issues/937#issuecomment-7987055897).

The integrated `before` and `after` pairs use 6f97664e on both
sides, including the Giulia's front bumper. The six original
controls and witnesses repeat the results above. Add MAZ_RX7_85
(held doors and independent headlamps), BMW_M5_12 and ALF_Giulia_16.
Only the 1986 Audi, I-PACE and Giulia change default chunks. The
Giulia's full mask 8 and 16 door-only centre residue drops from
22% and 100% to zero on both sides. Placement, wheels, brakes
and dial calibration reports agree on all nine. The M5's
report changes only at the unused exterior level 2.

In `rbase` and `warm`, run the reverse order above on the Giulia,
M5, Peel and 1986 Audi. Each car's cold and warm 5/5/5 chunks
match byte for byte within each build. Its middle 3/4/5 chunk
matches the separate default build. Both M5 cabin sides now keep
all 97 triangles on the correct door at 5/5/5. All three Peel
chunks are identical across the change, and all three Audi right
pane link sets agree. The two orders test cache reuse deliberately,
independently of whether the default car needs a size retry.

### Following an ordinary door draw through assignment (#937, #1012, confirmed static)

The pane check above answers which door carries the window. The
[contact check](https://github.com/xob0t/driversf-forza/issues/937#issuecomment-7990476602)
found 2,162 new separations on 177 sides of 95 cars after #1005.
The skin sharing the window's bone can still span several DSF records.
At `read_parts`, the bare section name `body` loses which door supplied
the paint or trim. A material can occur on both sides and on several
meshes within one attachment.

For an ordinary side passing `door_panes`, use its common bone name
and exact modelbin bind matrix. Within Doors, Windows and InteriorWindows
record each selected unskinned mesh directly on that binding. This
includes rigid companions such as handles. A child bone has its own
binding. Keep separately routed inserts and unproved sides out.
Within a stock scene the attachment ordinal in `stock(scene)` and
the mesh ordinal in the modelbin identify a draw before pass and
view filtering. The model path, part, shader and binding make the
reference inspectable. One draw keeps the same reference in both
views and through cutout, trim and exposed-surface splits. A culled
face contributes nothing. The reference identifies the source draw,
without a mapping back to individual pre-cut triangle numbers.

After mirror planning, for each source LOD call
`fh4_glass.door_assignments(dmg, lod)` on the full damage plan.
It counts surviving triangles by `(DoorDraw, raw_pair)`, summing
descendants of the same draw. Compare raw pairs for part membership
and damage. For motion use `dmg.bound(pair)[0]` and the final UPVH
parent chain. The check leaves the independent swing decision, body
component votes, pane override and driver links intact.

The offline replay in `out/door-origin/` covered all 134 cars of
the 258-side comparison. Named door paint, other named door trim,
window trim and pane counts on and off the target agree with the
retained assignment inventory across all 1,290 side/level cells.
For example, the I-PACE LF at L4 has 11/11 pane triangles and
44/44 paint triangles on the door, but only 23/39 named door trim
triangles there.

The old companion check followed subsection object identity and lost
cutout replacements. Tracing those replacements accounts for all 52
count differences at L1 on 46 sides of 26 cars. The surviving 14,500
card, 8,480 handle and 1,936 jamb triangles include 12,493 off target.
Those 24,916 triangles were already drawn. Only the attribution changed.
The original edge study's 27 ambiguous matches remain excluded. Source
identity alone cannot resolve a contact with multiple opposing faces or
establish a safe reassignment.

## Offline glass texkill and small-windscreen donors (#937, confirmed static)

### `GLOBAL_Glass*` state-0 `texkill` in `car_render.py`

Disassembling the `GPUS` pixel shaders in `out/vanilla/Install/dngvehicles.sp`
confirms that `GLOBAL_Glass` (GPCH 47), `GLOBAL_Glass_LOD1` (GPCH 55) and
`GLOBAL_Glass_LOD5` (GPCH 60/61/62/63) execute the same blue-channel discard
(`R:\Resources\Shaders\Uber2_0\Vehicles\Vehicles_Functions.hlsl:93`):

```text
texld_pp r0, v0, s0            // 00122b77dffa1227, DDS dwCaps 0x409008 (sRGB bit 0x8000)
add_pp   r1, r0.z, -0.01       // def -0.00999999978
texkill  r1
```

Because `g_texDiffuseMap` (`00122b77dffa1227`) carries DDS `dwCaps 0x409008`
(hardware sRGB decode on `s0`), DSF discards every fragment where
`srgb_to_linear(tex.b) < 0.01`. Sampling all 150 vanilla interiors in
`dngvehicles.sp` at triangle centroids confirms `0 / 216,181` (`0.000%`) of
`crack`, `shard_dull` and `shard_bright` overlay triangles survive `texkill`
in intact state 0, whereas `surface` (`SMEAR_RECT`, median B = 90, linear
`0.102`) and all four exterior slots (B = 189–193, linear `>= 0.508`) survive.

Previously `car_render.rasterize` passed all `GLOBAL_Glass_LOD5` fragments
into `_peel_transparent` without `texkill`, causing intact state-0 offline
cockpit renders (such as `NAP_Railton_33`) to display dark overlapping crack
and shard patches and exhaust the two-layer transparent peel budget.
`car_render._glass_texkill` now discards `GLOBAL_Glass*` fragments with
`srgb_to_linear(tex.b) < 0.01` before depth biasing and transparent peeling,
and `INTERIOR_GLASS_UIDS` loads `00122b77dffa1227` in both `physical=True`
and `physical=False` interior loads.

### Vanilla host windscreen classification and unit-box RMS donor fit (`glass._mismatch_metrics`)

Surveying all 150 vanilla hosts in `out/vanilla/Install/dngvehicles.sp`
(`527` `DonorSet`s: `143` front, `112` rear, `272` side; `6` interiors without
glass; plus `1` car — `car=161`, Classic 10 / 1960 Corvette — whose sole
interior glass `s9=(2, 2)` is a backward-facing hardtop **rear** window)
corrects an earlier misclassification in `glass.host_kinds` and
`glass._donor_sets_for_car`:

* On `car=161`, interior `s9=(2, 2)` (`0.2774 m²`, `0.910 × 0.320 m`, `18` tris,
  `0` overlay tris, UPVH record 2 `role=256`) sits at `z ∈ [-1.008, -0.790]`
  with outward normal `(+0.000, +0.675, -0.738)` facing backward and up. Its
  actual front windscreen is exterior `s9=(0, 6)` (`UPVH idx=16 role=8`,
  `0.5691 m²`, `40` tris, `z ∈ [+0.058, +0.500]`, outward normal
  `(+0.000, +0.736, +0.677)`, ahead of dashboard submodel 0 `z ∈ [+0.039, +0.202]`),
  which simply has no `GLOBAL_Glass_LOD5` interior mesh.
* Across all 143 vanilla interiors that carry an interior windscreen, every
  windscreen spans `x = 0` and has forward-facing outward normal `nz >= +0.302`
  (`ext_wn.z >= +0.303`). Requiring `normal.z > 0` in `host_kinds` and
  `_donor_sets_for_car` reclassifies `car=161 (2, 2)` as `"rear"` while leaving
  all other 149 vanilla hosts and all `527` `DonorSet`s bit-for-bit identical.

| Vanilla kind | Count (with overlay) | Smallest with overlay | Leave-one-out max unit-box `nrms` |
| --- | ---: | --- | ---: |
| Front (`windscreen`) | 143 | `car=183` Mini Car 04 (`0.3587 m²`, `0.970 × 0.390 m`, 685 ov tris) | `0.192` (`0 / 143 > 1`) |
| Rear (`rear`) | 112 | `car=210` (`0.0752 m²`, `0.640 × 0.120 m`, 479 ov tris) | `0.499` (`0 / 112 > 1`) |
| Side (`side`) | 272 | `car=278` (`0.0024 m²`, 11 ov tris); next `car=129` (`0.0250 m²`, 64 ov tris) | `0.635` (`0 / 271 >= MIN_WINDOW_AREA > 1`) |

PR #1133 had gated front windscreens on `MIN_WINDSCREEN_AREA = 0.2774` using
`car=161 (2, 2)`'s area. Because `car=161 (2, 2)` is a rear window (and using
`car=183`'s `0.3587 m²` would falsely drop genuine framed windscreens such as
`FIA_595SS_68` at `0.3459 m²`, `rms = 9.0 mm`, `VW_Beetle_66` at `0.3323 m²`,
`BMW_Isetta_62` at `0.2894 m²`, and `PEE_P50_62` at `0.2833 m²`),
`MIN_WINDSCREEN_AREA` is removed and replaced by a parameter-free geometric
fit criterion derived directly from `_Rim`'s unit-box coordinates
(`[-1, +1] × [-1, +1]`, matching `_Rim.polar`):

```text
norm_rms = sqrt(mean((ds / hs)^2 + (dt / ht)^2 + (1 - cos(phi)) * r^2 * (1/hs^2 + 1/ht^2)))
```

`InteriorGlass._match` accepts a donor candidate only when `norm_rms <= 1.0`,
i.e., moving the donor's rigid crack/shard pieces does not displace corners on
average by more than the target pane's own centre-to-rim half-extent along each
axis. For any target pane larger than its donor, `|ht - hd| / ht < 1` always
holds; the bound triggers only when rigid pieces from an oversized donor would
collapse across a much smaller pane's centre. Leave-one-out across all `526`
vanilla donors `>= MIN_WINDOW_AREA` (`0.02 m²`) yields `0 / 526` rejections.

Surveying all cached FM4 (`552` cars, `549` windscreens) and FH1 (`167` cars,
`166` windscreens) cockpits plus all `759` FH4 player cars (`744` windscreens,
in DSF `Placement` `(-x, y, -z)` coordinates — note that the 18 FH4 non-`glassf`
rear cabin partitions listed in PR #1133 sit at `dsf_z < 0` and already route to
`"rear"`/`"roof"`, not `"windscreen"`) gives `1,447` windscreens `>= 0.02 m²`:

* **Omitted (`min norm_rms > 1.0`, 14 windscreens across 14 cars):**
  * **6 FM4 open-cockpit LMP wind deflectors:** `POR_7_RSSpyder_08` &
    `POR_16_RSSpyder_08` (`0.0283 m²`, `0.84 × 0.05 m`, `min nrms = 4.230`),
    `ACU_66_ARX02a_09` & `ACU_66_JHARX02a_09` (`0.0210 m²`, `0.33 × 0.09 m`,
    `3.167`), `AST_009_AMROne_11` (`0.0280 m²`, `0.45 × 0.12 m`, `2.462`),
    `CAD_6_LMP_02` (`0.0229 m²`, `0.37 × 0.13 m`, `2.162`).
  * **0 FH1 windscreens.**
  * **8 FH4 GP/Brooklands aeroscreens and thin strips:** `BUG_Type35_24`
    (`0.0327 m²`, `2.619`), `MAS_8CTF_39` (`0.0345 m²`, `2.494`),
    `AUD_TypeD_39` (`0.0341 m²`, `2.482`), `ALF_P3_34` (`0.0361 m²`, `2.477`),
    `NAP_Railton_33` (`0.0427 m²`, `2.170`), `SHE_95_MonacoKingCobra_63`
    `window_glassfintcustom` (`0.0386 m²`, `1.15 × 0.09 m`, `2.083`; its main
    `glassf/windscreen` at `0.2417 m²` keeps its donor), `ARI_Atom_13`
    (`0.0253 m²`, `1.954`), `MOR_3Wheeler_14` (`0.0724 m²`, `1.148`).
* **Recovered from PR #1133's `0.2774 m²` floor (34 windscreens, `0` false
  drops on framed/enclosed screens):** includes FM4 closed LMP1 coupes
  (`AUD_3_R18TDI_11` `0.1675 m²`, `PEU_10_908_11` `0.2440 m²`, `PEU_9_908_09`
  `0.2489 m²`, `AST_007_AMRLola_09` / `AST_6_AMRLola_11` `0.2464 m²`), vintage
  framed windscreens (`BEN_Blower_31` `0.2482 m²`, `MG_TA_38` `0.1931 m²`,
  `FOR_RoadsterBJ_32` `0.2109 m²`, `MER_SSK_29` `0.1964 m²`), enclosed
  microcars (`PEE_Trident_65` `0.2465 m²`), and wraparound screens
  (`LOT_Eleven_56`, `JAG_DType_56`, `LOT_2Eleven_09`, `AST_DBR1_58`,
  `MER_300SLR_55`). On `POR_550ASpyder_56` (FM4/FH4) and `FER_166MMB_49` (FH4),
  `car=183` exceeds `1.0` (`1.02–1.07`) and `_match` selects the better-fitting
  donor `car=292` / `car=257` (`nrms = 0.87–0.99`, cutting `ov_area / pane.area`
  from `0.27–0.30` to `0.15–0.21`).
* **Side and rear windows (FM4/FH1):** `0 / 1,415` side windows exceed `1.0`;
  `3` tiny rear slits/portholes omit oversized rear donors (`FH1 FER_458Spider_12`
  `0.90 × 0.05 m`, `nrms = 1.051`; `FM4 KOE_CC8_02` `0.20 × 0.41 m`, `1.428`;
  `FM4 KOE_CCX_06` `0.21 × 0.36 m`, `1.257`), while wider low slits such as
  `FM4 MOR_AeroSS_10` (`1.16 × 0.12 m`, `nrms = 0.420`) keep their donor.
* **All 1,399 windscreens `>= 0.25 m²`** (including `PEE_P50_62`,
  `BMW_Isetta_62`, `VW_Beetle_66`, `FIA_595SS_68`, `JAG_IPACE_18`, `MAZ_MX5_16`)
  have `nrms <= 0.505` and remain byte-identical.

### Paired verification (`out/rc-937-followup`)

Paired `--jobs 1` Idle-priority builds comparing `07382dc4` (PR #1133's
`MIN_WINDSCREEN_AREA = 0.2774`) against unit-box `nrms <= 1.0`:

* **5 FM4/FH1 cars (`port_batch build` + `render_compare diff`):**
  `2 changed (0 drawn differently, 2 alike), 3 unchanged`.

| Car | Area | Chunk delta | Changed kinds | Windscreen donor (`before → after`) | `render_compare diff` | `run_lint` |
| --- | ---: | ---: | --- | --- | --- | --- |
| `AUD_3_R18TDI_11` (FM4) | 0.168 m² | +16,384 B | kind 1 only | none → `car=292` (`rms 113.6 mm`, 32 crack + 284 shard) | `1.659 → 1.659` | `0 problem(s)` |
| `LOT_Eleven_56` (FM4) | 0.121 m² | +12,288 B | kind 1 only | none → `car=232` (`rms 209.9 mm`, 14 crack + 219 shard) | `0.98 → 0.98` | `0 problem(s)` |
| `ACU_66_ARX02a_09` (FM4) | 0.021 m² | 0 B | none | none → none (surface only, `nrms 3.38`) | unchanged | `0 problem(s)` |
| `FIA_595_68` (FH1) | 0.346 m² | 0 B | none | `car=183` → `car=183` (`rms 9.1 mm`) | unchanged | `0 problem(s)` |
| `VW_Beetle_66` (FM4) | 0.332 m² | 0 B | none | `car=183` → `car=183` (`rms 30.7 mm`) | unchanged | `0 problem(s)` |

* **5 FH4 cars (`fh4 fleet`, all garage `picture.dds` byte-identical):**

| Car | Area | `car.sp` delta | Changed kinds | Windscreen donor (`before → after`) | `run_lint` |
| --- | ---: | ---: | --- | --- | --- |
| `BEN_Blower_31` | 0.248 m² | +24,576 B | kind 1 only | none → `car=183` (`rms 79.0 mm`, 25 crack + 574 shard) | `0 problem(s)` |
| `MG_TA_38` | 0.193 m² | +28,672 B | kind 1 only | none → `car=183` (`rms 78.9 mm`, 31 crack + 584 shard) | `0 problem(s)` |
| `NAP_Railton_33` | 0.043 m² | 0 B | none | none → none (surface only, `nrms 2.30`) | `0 problem(s)` |
| `MOR_3Wheeler_14` | 0.072 m² | 0 B | none | none → none (surface only, `nrms 1.15`) | `0 problem(s)` |
| `JAG_IPACE_18` | 1.431 m² | 0 B | none | `car=212` → `car=212` (`rms 83.3 mm`) | `0 problem(s)` |

## Inward door panes without a named exterior section (#937, confirmed static)

On `FER_F50_95` and `POR_996GT1_98`, Windows supplies `glasslfsmall`
and `glassrfsmall` with `car_window`. Their outward draws go into
`body`. InteriorWindows supplies `glasslfint` and `glassrfint` with
`car_window_interior`, which become `glassLF` and `glassRF`. Rear
door glass also goes into `body` outside. Inside, the 1992 Delta has
both mid and rear glass on each rear door. The 1988 M5 even calls its
right rear draw `glassrmsmallint`. A section-name vote in
`interior_glass_skin` finds no exterior section to vote for those
windows, so their kind 1 semantic 9 defaults to (0, 0).

Vanilla Desanne 266, kind 1 mask 64, supplies the check. The 173 glass
triangles on each front door use (10, 11) LF and (8, 9) RF. The 11 per
rear door use (21, 24) LR and (19, 22) RR. These are the slot and model
fields (+0x34 and +0x2a) of UPVH records 40, 36, 70 and 66, roles 31,
32, 54 and 55 respectively. Vanilla 147 has 13 rear glass triangles
on each of its rear pairs. Read the pair from the converted hierarchy
after mirror allocation. For example, the converted M5 uses (22, 25)
and (20, 23) at the rear.

Extend the existing Doors proof to LR and RR. Require one rigid transform
on the selected door meshes and a rotating track on the same bone in
`Animations/door<side>_open.gr2`. Only InteriorWindows gets rear origins.
A missing side-window binding can use a door when every draw in that
section is inward window glass on the same proved bone and DSF supplies
one matching swinging panel with a slot, part and hinge. At the front,
also require a small exterior alias on that bone. Keep existing skins,
per-face redirects and mixed sections intact. See “Assigning the DSF
record” above for the held-door counterexample. No change to exterior
assignment, hinge construction, glazing shaders or UV frames.

### Assignment replay and packed checks

Replayed all 759 stock scenes at `9f0b2b91` and with the change, from
`fh4 stock --all` in each host mode through mirror planning and body
assignment at the default full LODs. These counts are cockpit draws
before culling. Two six-wheel cars use their normal legacy fallback in
the default run.

| Plan | Small fronts, draws / cars | Rear doors, draws / cars | Total moved from (0, 0), draws / cars |
| --- | ---: | ---: | ---: |
| Host-free default | 153 / 75 | 13 / 5 | 166 / 80 |
| Legacy | 169 / 82 | 122 / 54 | 291 / 130 |

Every added pair matched its final role, slot and model. All pre-existing
skins and redirects were identical. Six legacy cars change in both groups. Of the 198
previously unbound small-front draws on 97 cars with rigid proof, DSF
holds 45 shut by default and 29 in legacy mode. Of the 178 previously
unbound rear draws on 82 cars, the default hierarchy lacks the matching
role for 137 and holds 28 shut. Legacy lacks 43 and holds 13 shut.
For example, the host-free Giulia reports two doors despite its two
rigid rear bones and clips. No door record is synthesized here.

In 14 paired host-free builds and two legacy pairs, the only changed
bytes in the vehicle chunks were kind 1 semantic 9 bytes 0 and 1.
The F50 changed 660 indexed glass triangles including cracks and
shards, the Porsche 535 and the E28 M5 322. Rotating the packed hinges
25 degrees as an offline diagnostic, the F50 left pane's maximum
separation from its door transform went from 525 mm to zero, the
Delta's from 397 mm to zero. This checks the transform only. The M5
left rear record drives 6,200 clean triangles but its separate full
part 24 has no draws in either build. The binding cannot restore missing
detached geometry.

All archive lints passed. Nine changed pairs rendered identically at
rest in five exterior views and DriverEye (99 view and light combinations).
The standalone FH4 runs used the before DSF archive as the common reference
in `render_compare diff` because its reference loader requires Xbox
carbins. The two Xbox controls, FM4 `ACU_NSX_05` and FH1 `NIS_370Z_10`,
retained byte-identical chunks and combined archive. Evidence under
`out/937` includes the replay tables, `packed.log`, `hinge.log` and
`rest.log`. No in-game test.

## Hood tach glass and passive lid covers (#1265, confirmed static)

`BUI_GSX_70` has 36 triangles on `Hood/glassTachCluster_a_LODS0`,
slot `gls`, shared by the closest exterior and DriverEye. Its
`int_simpleglass` pass 0x1c has exactly the four CBMP bindings above
(white, 0.25, float32(0.02), 1). The transmission output explains why
opaque trim hid the printed scale. Use the existing passive
`detail_glass_fh4` passes only for this signature on non-damage Hood
draws with exterior LODs that fall through to `dsf_trim_art`. Keep the
DriverEye glass in `glass_<part>_fh4` so the tach has its own surface
group, separate from the Platform side markers in `light_cover`.

The cover and face bind to bone 18, `boneHood`. Their Modelbin also
puts both `tach` draws on bone 19, `boneTach`, a direct child of 18.
These are static in the port (`clips.dial_bindings` separates animated
needles on Dash). The original rigid test missed the 10 needle and 40
hub triangles. Use the parent transform for this child only when the
same model has a rigid clear hood cover on that parent at a shared LOD.
The emitted lid still has to own the same bone and transform uniquely.
Passive lenses share the lights atlas but have no emitter controller,
so they can use the same lid ownership test. Keep all other lights
excluded, including `detail_glass_fh4_*` emitters.

### Roster replay and packed verification

Replayed 656,541 selected mesh records from 759 stock player scenes
against `0b85c454`, including sheet and exterior badge planning. Outside
`CABIN`, 105 records on 34 cars have the simple clear signature.
Of those, 33 exterior trim fallbacks on 13 cars include engine bays,
trunk panels and light assemblies. Only the Buick cover changes material
or DriverEye section. Its original exterior binding survives. The other
64 changes to `_lid_bind` comprise the two needle assembly draws and
62 passive marker draws (54 Hood, eight Trunk). The 30 passive covers
on root bones stay unbound. No changes on `AMC_Rebel_70`,
`PON_GTOJudge_69` or `HOT_TwinMill_69`.

| Stock model | Panel | Newly bound draws | Triangles across source LODs |
| --- | --- | ---: | ---: |
| BUI_GSX_70 | hooda | 2 | 50 |
| ALF_33Stradale_68 | hooda | 1 | 658 |
| ALF_GiuliaTZ2_65 | hooda | 16 | 740 |
| EAE_Speedster_12 | hooda | 7 | 944 |
| FER_F40Competizione_89 | hooda | 10 | 398 |
| FOR_GT40_64 | trunk | 4 | 72 |
| FOR_RS200Evolution_87 | hooda | 3 | 336 |
| FOR_Supervan3_94 | hooda | 1 | 144 |
| LAM_Urus_19 | trunk | 1 | 63 |
| LOT_EliseGT1_97 | trunk | 3 | 480 |
| MAS_MC12_04 and MAS_MC12_HE_04 | hooda | 4 each | 292 each |
| PAG_ZondaR_10 and PAG_ZondaR_HE_10 | hooda | 4 each | 48 each |

All 32 host-free packages (these 14 plus AMC and Pontiac, before and
after) passed archive lint. The assignment report gains the listed
triangle counts on each lid. On both Zondas the mirror marker draws are
directly on `boneHood` at LODs 2 and 3. All control package members
are byte-identical. Only the GT40 and standard MC12 grow, by 4 KiB each.

Match the placed Buick source corners against packed indexed triangles.
All 36 cover triangles match uniquely within 0.123 mm per coordinate.
Kind 2 draws the multiply and reflect passes on bonnet pair (15,17),
now shared by the face, hub and needle. Kind 1 draws the vanilla glass
UID `0012cc8576953429` on (0,0) with the rest of the cockpit bonnet.
The whole kind 1 bonnet lacks its moving link before and after, unlike
vanilla 266, 147 and 234 (#1303). The AMC's separately omitted
`gls_clear` cover gives no such assembly match (#1304).

In `render_compare diff`, use the before DSF scenes as the common
reference because the standard loader expects Xbox carbins. At 800 × 450
no region crosses the reporting threshold. The Buick alone changes
8-bit pixels, six in rear three-quarter and 273 in DriverEye in each
lighting mode. The close-up at (0.39, 0.316, 0.955) looking along
(-0.018, -0.097, 0.33), horizontal FOV 37°, shows the scale, red
needle and Buick lettering. See `out/1265` for the replay, packed
checks and images. No runtime damage test.

## Hood tach needles without an emitted glass cover (#1304, confirmed static)

On stock `AMC_Rebel_70`, `Hood/hoodliner_a.modelbin` puts the bonnet
tachometer pod (`TachPod_a_LODS0`, 29 + 104 tris) and printed scale
(`TachPod_a_LODS0|TachPod_label_a_LODS0`, `int_gauges`, pass `0x38`,
30 tris) directly on `boneHood` (27), whose transform
`[5.1388e-9, 0.6335, 0.9803]` matches `hood_a.modelbin`'s `boneHood`
(27) bit-for-bit. `Animations/hood_open.gr2` rotates `boneHood` by
33.00° at constant position `[0.0, -1.0739, -0.2711]`. The 10
`needle_orange` triangles on `Hood/tach_a_LODS0` bind to `boneTach`
(29), a direct child of `boneHood` (27) in the same `Modelbin`
(`Animations/tachometer.gr2` sweeps `boneTach` 174.17° in FH4; the
port leaves non-Dash needles static). Because `glassTachPod_a_LODS0`
(28 tris) is an omitted `gls_clear` slot on
`int_gls_ch1glossopacityemissive`, `#1265`'s `_covered_tach_parent`
(which checked only `hood_gauge_cover`) returned `None` and left the
needle on chassis `(0, 0)`.

### 759-car skeleton-parent audit and replay

Auditing all 759 stock FH4 player scenes (607,249 selected draws) for
all `Hood` and `Trunk` draws on child bones of `boneHood` / `boneTrunk`
and all lid-attached dial/tach/gauge/needle draws confirms:

* **Exactly two cars** have a `Hood` draw on `boneTach` with direct
  parent `boneHood`:
  * `BUI_GSX_70` (`Hood/hoodcustom_a.modelbin`, `boneTach(19)` ->
    `boneHood(18)`, `hood_open.gr2` 40.00°): 2 `tach_a_LODS0` draws
    (`red_needle` 10 tris, `alum_clc_rgh_003` 40 tris, LOD 1), already
    bound in `#1265`, accompanied by both `gaugeFace_a_LODS0`
    (`int_gauges`, pass `0x38`) and `glassTachCluster_a_LODS0`
    (`int_simpleglass`, pass `0x1c`) on `boneHood(18)`.
  * `AMC_Rebel_70` (`Hood/hoodliner_a.modelbin`, `boneTach(29)` ->
    `boneHood(27)`, `hood_open.gr2` 33.00°): 1 `tach_a_LODS0` draw
    (`needle_orange` 10 tris, LOD 1), accompanied by
    `TachPod_a_LODS0|TachPod_label_a_LODS0` (`int_gauges`, pass `0x38`,
    30 tris) on `boneHood(27)`.
* **Zero** other cars have a `Hood` or `Trunk` dial/needle child bone:
  `PON_GTOJudge_69` mounts its un-boned `hoodGaugeCluster_a_LODS0` on
  `root` and its `tach_a_LODS0` in `Dash/needlescustom_a.modelbin` on
  `boneTach` under `root`; `PON_Firebird_68` has no stock hood tach;
  `BEN_TurboR_92`'s `Trunk/trunkLiner_label_a_LODS0` (`int_gauges`, 2
  tris) is already directly on `boneTrunk`. All other non-aero child
  bones of `boneHood` / `boneTrunk` are hinges, latches, struts, rear
  wipers, parcel-shelf strings, or split panels.

Generalize `_covered_tach_parent` to `_hood_tach_parent` in
`src/dsfforza/convert/fh4/lids.py`: resolve an unskinned `Hood`
`part == "tach"` draw on `boneTach` to its direct `boneHood` parent
when neither bone is in `aero.affected_bones` and the same `Modelbin`
carries an emitted, non-damage, unskinned sibling on that parent at a
shared LOD and visible pass (`render_pass & 0x10`) using either the
printed gauge shader (`int_gauges`) or the clear hood cover
(`hood_gauge_cover`). Do not alter the omitted `gls_clear` cover.
Replaying all 759 player scenes (607,249 selected draws) against
`5a0d3753` increases `_lid_bind` matches from `23,305` to `23,306`
(`+1` draw, `1` car: `AMC_Rebel_70` `Hood/tach_a_LODS0`
`needle_orange`, 10 tris, LOD 1 -> `('hood', 'bonehood')`). Zero
cockpit dials, zero active-aero tracks, and zero other cars change.

### Paired builds and packed verification

Paired host-free `fh4 fleet` builds at `5a0d3753` on `AMC_Rebel_70`,
`BUI_GSX_70`, `PON_GTOJudge_69`, `BMW_2002Turbo_73`, and `MAZ_RX7_97`
all pass `dsfcar.validate`. The four control packages (`BUI_GSX_70`,
`PON_GTOJudge_69`, `BMW_2002Turbo_73`, `MAZ_RX7_97`) are byte-for-byte
identical across all archive members and `render_diff.vehc_digest`.

On `AMC_Rebel_70`:
* `entry[0]` (full) and `entry[1]` (`kind 1` cockpit) are byte-identical;
  `entry[2]` (`kind 2` clean exterior) keeps identical uncompressed
  `.chnk` size (`23,560,192` bytes).
* `report["damage"]["sections"]["1"]["body"]` moves exactly 10
  triangles from `'0,0 chassis'` (`41,416 -> 41,406`) to
  `'15,17 bonnet'` (`5,624 -> 5,634`).
* In `kind 2` `VXDT` (`vb=f012076580c55c2d`), all 20 vertices of
  `tach_a_LODS0` (`[0.2581..0.2937, 0.2761..0.2788, 1.4236..1.4258]` m)
  move from `s9 = (0, 0)` (`v=49139..49158`) to `s9 = (15, 17)`
  (`v=68659..68678`).
* Paired builds at `03e42d6d~1` (prior to `#1336`'s `fh4_forzavista`
  `mask == 2` replacement, which separately drops `AMC_Rebel_70`'s
  `hoodliner_a.modelbin` dial face and needle from `kind 2` `IXDT`;
  filed as `#1345`) confirm unique 3-corner matches for all `10`
  `needle_orange` (`max_err = 0.1212 mm`), `30` `int_gauges` face
  (`0.1404 mm`), and `29 + 104` plastic pod (`0.1327 / 0.1404 mm`)
  triangles in `kind 2`, with the 10 needle triangles moving from
  `s9 = (0, 0)` to `(15, 17)` while the face and pod stay on `(15, 17)`.
* Intact exterior renders across all five standard `render_compare`
  views (`front3q`, `rear3q`, `side`, `front`, `rear`, `day` and
  `day_lit`, `800 × 450`) have `0` differing pixels (`max_rgb_diff = 0`)
  at both `5a0d3753` and `03e42d6d~1`. Rotating all `s9 = (15, 17)`
  vertices by the packed UPVH bonnet hinge angle (`hinge[12]`, pivot
  `[0.0, 0.28345, 1.13745]`, axis `[-1, 0, 0]`, `32.40°`) reduces the
  needle-to-pod separation from `160.5 mm` to `0.0 mm`. No in-game test.

## Exterior rear-door bone ownership and pure-1-DOF rear hinges (#1375, confirmed static)

After PR `#1377` (`54515db5`) raised host-free 4-door FH4 cars with UPVH
roles `54`/`55` from `38` to `117`, `JAG_IPACE_18` gained swinging rear
doors `(21, 24)` and `(19, 22)` and `112` inward rear-window triangles per
side, yet its visible painted rear door skin stayed on chassis `(0, 0)`
(`18` visible exterior side pixels per side at 200 px/m).

### Root cause in `fh4_doors.py` and `hierarchy_gen`

1. `fh4_doors.door_bindings` already proved rigid `boneDoorLR` and
   `boneDoorRR` transforms from stock `Doors` meshes and rotating
   `Animations/door{LR,RR}_open.gr2` clips across `107` 4-door scenes (plus
   `6` single-rear-bone scenes).
2. `fh4_doors.door_origin` explicitly returned `None` for
   `boneDoorLR`/`boneDoorRR` outside `InteriorWindows`, and
   `fh4_doors.swinging_doors` defaulted to `DOOR_ROLES` (front doors
   `31`/`32` only).
3. Consequently, rear-door exterior geometry (`Doors` painted skin, handles,
   jambs, `Windows` exterior rear panes, and `Doors`/`Details` interior rear
   door cards/speakers) had no `DoorSection` tag and fell through to
   host-surface nearest voting and geometric `in_door_card`. On
   `JAG_IPACE_18`, `hierarchy_gen`'s geometry-only rear component picker
   selected `Platform/doorSill_a_LOD0` (`0.786 m²` > the `0.659 m²` rear door
   skin, spanning `z = [-1.358, +0.992]`) for roles `54`/`55`, causing
   `doorSill` to swing on `(21, 24)`/`(19, 22)` while all `4,618` painted L1
   rear-door triangles (`doorHandle{LR,RR}_a_LODS0|door{LR,RR}_a_LODS0` and
   `doorJamb{LR,RR}_a_LOD0`) stayed on chassis `(0, 0)` and coarse full LODs
   (L4/L5) had empty detached MODL parts.

### 759-car audit and before/after replay (`ocean`, `/tmp/fix1375_after`)

Auditing all `759` stock FH4 player scenes at `54515db5`:

* **Rear-door bone provenance:** `113` cars prove at least one rear bone
  (`107` both `LR`+`RR`, `6` one only). Across all `759` scenes, `0`
  rear-bone `DoorSection` draws land outside `nearest`/`majority`/`interior`
  sections (no rear-door mirrors, bumpers, or lamps).
* **Host-free 4-door set (`117` cars with UPVH roles `54`/`55`):**
  * `103` prove both `boneDoorLR` and `boneDoorRR`; `14` are legacy
    static-rear-door assets whose `doorlr`/`doorrr` sit on `root` with no
    `door{LR,RR}_open.gr2` clip.
  * `102 / 103` already have roles `54` and `55` swinging; `1` car
    (`for_superdeluxewoody_46`) keeps roles `54`/`55` held shut
    (`part m2 = 0.111 < PART_MIN_AREA = 0.15` because `hierarchy_gen`
    requires paint on its wood-panel rear doors without `claim_proved=True`,
    left for a separate `hierarchy_gen.py` change).
  * Before the fix, `103 / 103` proved 4-door cars had rear-door body
    triangles missing their rear door across L1–L5 (`558,944` L1 rear-door
    body tris stuck on chassis, `113,231` L1 rear door-card tris stuck on
    chassis, `30,874` foreign body tris and `93,177` foreign interior tris
    leaking onto roles `54`/`55`), including `15` swinging cars with
    `<= 200` painted L1 rear-door triangles on their door (`BMW_M5E28_88`,
    `BMW_M5E28_HE_88`, `CAD_XTSLimo_13`, `DOD_Durango_18`,
    `HOL_CommodoreVK_85`, `JAG_IPACE_18`, `KIA_Stinger_18`, `LAM_LM002_86`,
    `LAM_Urus_19`, `MIN_Countryman_18`, `POR_Cayenne_18`, `REN_MeganeRS_18`,
    `SUB_199_WRXSTIVT15r_16`, `SUB_199_WRXSTIVT15rWP_16`,
    `VW_TouaregR50_08`).
* **Rear-door 1-DOF hinge kinematics:** Inspecting all `41` vanilla role-54
  and `45` role-55 DSF doors in `dngvehicles.sp` confirms the identical
  right-handed axis convention as front doors (`(0, -1, 0)` front-hinged /
  `(0, +1, 0)` rear-hinged on `+x` role `54`, negated on `-x` role `55`).
  Testing `fh4_doors._pure_hinge` across all `220` proved rear sides yields
  `197` passing sides (`0.00 mm` origin translation, `<= 0.03°` drift) and
  `23` compound/drifting exclusions (`>= 1.94 mm` translation or `>= 0.822°`
  drift), matching front-door kinematic chasms. Rear-hinged (suicide) doors
  on `AUS_FX4_64`, `AUS_FX4_Stories_64`, and `FOR_SVTRaptor_12` derive exact
  rear pivots and `(0, ±1, 0)` axes automatically.

Removing the `InteriorWindows`-only gate in `fh4_doors.door_origin` and
defaulting `swinging_doors` and `door_hinges` to `ALL_DOOR_ROLES`
(`31, 32, 54, 55`, while keeping `DOOR_ROLES` front-only so
`hierarchy_gen._collect_body_mesh` does not leak `< 0.05 m²` rear pieces
into `chassis_pts` before `hierarchy_gen` claims proved rear doors):

* **759-car BEFORE vs AFTER replay:**
  * Exactly `102` swinging proved 4-door host-free cars change; `0`
    non-4-door cars, `0` held-rear cars (`for_superdeluxewoody_46`), `0`
    unproved static-rear 4-door cars (`14`), and `0` legacy 6x6 cars
    (`HEN_Velociraptor6x6_18`, `MER_G63AMG6x6_14`, host `152`) change.
  * Across all `102` cars and all LODs `1–5`: `0` rear-bone body or interior
    triangles remain off their rear door (`1,354,770 / 1,354,770` hit),
    `0` foreign body or interior triangles remain on roles `54`/`55`,
    `0` front-door regressions, `0` shared-edge tear increases, and `0` UPVH
    invariant errors.
  * Empty coarse rear-door LODs drop from `9 -> 0` at L3, `11 -> 0` at L4,
    and `20 -> 1` at L5 (the sole remaining L5=0 car is `BMW_M5_12`, which
    has no LOD5 rear door mesh in its source archive).
  * `92` cars (`182` swinging rear sides: `90` both sides plus
    `AUD_RS4Avant_13` RR and `bmw_x6m_16` LR) gain derived 3D FH4 rear
    hinges.
  * `_fh4_rear_doors` changes on `1` car (`FOR_Transit_65`: `True -> False`
    because its rear cargo doors pivot behind the rear axle), with `0`
    effect on door counts because vans are excluded from `DOOR_RULE_BODIES`.
  * Xbox cars (`car.scene is None`, all `722` Xbox inputs) never enter
    `fh4_doors` (`0` Xbox diffs).

### Paired `--host-free` builds and packed verification

Built `7` cars before (`54515db5`) and after (`fh4 fleet --host-free`) on
`ocean` (`/tmp/fix1375/out/paired_before`, `/tmp/fix1375_after/out/paired_after`).
All `14` `.dsfcar` packages pass `dsfcar.validate` (`0` errors) and all
packed meshes have `0` mixed-pair triangles across masks `2, 4, 8, 16, 64`.
Both controls (`NIS_370Z_10` 2-door coupe and `BMW_M5E39_03` static-rear
4-door) have byte-identical `.chnk` and `car.sp` payloads.

| Car | Visible side px (200 px/m, +x / -x) | Mid-door probe `(y=0, z=-0.6m)` | Detached part tris `mask 4 / 8 / 16` (per side) | Rear hinge pivot Z (`54`) |
| --- | --- | --- | --- | --- |
| `JAG_IPACE_18` | `18 / 18` -> `46,892 / 46,892` | `(0,0)` -> `(21,24)/(19,22)` | `5 / 0 / 0` -> `245 / 126 / 11` | `-1.1165` -> `-0.0957` (tilted 3D) |
| `BMW_M5E28_88` | `582 / 462` -> `33,796 / 33,779` | `(0,0)` -> `(22,25)/(20,23)` | `0 / 0 / 0` -> `121 / 102 / 3` | `+0.9241` -> `-0.1308` |
| `VW_TouaregR50_08` | `1,875 / 1,875` -> `40,548 / 40,548` | `(0,0)` -> `(21,24)/(19,22)` | `0 / 0 / 0` -> `150 / 86 / 18` | `+0.9502` -> `-0.1819` |
| `AUS_FX4_64` | `27,398 / 27,399` -> `38,787 / 38,785` | `(20,23)/(18,21)` (unchanged) | `97 / 79 / 24` -> `172 / 89 / 34` | `-0.0081` -> `-0.7759` (suicide `+y/-y`) |
| `ALF_Giulia_16` | `22,622 / 22,622` -> `35,047 / 35,047` | `(21,24)/(19,22)` (unchanged) | `59 / 3 / 3` -> `166 / 73,45 / 9,21` | `-0.2056` -> `-0.2286` |
| `NIS_370Z_10` (ctrl) | — | — | byte-identical `.chnk` / `car.sp` | — |
| `BMW_M5E39_03` (ctrl) | `14,785 / 14,785` (unchanged) | `(21,24)/(19,22)` (unchanged) | byte-identical `.chnk` / `car.sp` | unchanged |

On `BMW_M5E28_88`, this also resolves the empty detached rear-door full
MODL part (`part 24`, previously `0` triangles at masks `4/8/16`, now
`121 / 102 / 3`) noted on `#937`. No in-game test.

## Textured `int_ch1_normdiffuseopacity` interior labels (#1223, confirmed-static)

The `int_ch1_normdiffuseopacityCarLightScenario.pc.pso` textured branch
(`94634471=True`, `2560295535=False`, `2797540840=True`, pass `0x38`,
dielectric `F0 = (0.04, 0.04, 0.04)`) evaluates
`uv = (reader_u, 1 - reader_v) * diffuse_scale` (`142355561`),
`q = t17.Sample(LinearWrap, uv)` (`3165326196`), `D = q.rgb`,
`coverage = q.a`, `o0.w = q.a * CB3[4][28].w`. `t16` (`1770825295`) and
`HEATER_COLOUR` (`4111874494`, often placeholder green `(0, 1, 0, 1)`) are
inactive. `DXGI_FORMAT_BC7_UNORM_SRGB (99)` keeps encoded sRGB RGB and
linear alpha; `DXGI_FORMAT_BC7_UNORM (98)` (9 draws on `FER_F50GTWP_96`,
`fer_f50gt_96`, `HOL_CommodoreVK_85`, `HOL_HSVGTSR_96`) encodes linear RGB
to sRGB for DSF's sRGB sampler while keeping coverage alpha linear.

### 759-car census on `c3003bef` (`ocean`)

Across all 759 stock FH4 player scenes, `147` selected `pass=0x38`
`int_ch1_normdiffuseopacity` draws (`70` cars) use `94634471=True`,
`2560295535=False`, `2797540840=True`, with `0` overlap against PR #1349
(`cabin_routes`) or PR #1387 (`cabin_emboss`):

| Bucket | Draws | Cars | Tris | Green `(0,255,0)` | DriverEye / Ext-only | Alpha |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Existing `shift_pattern_path` (#1224) | 7 | 7 | 151 | 6 | 7 / 0 | 6 cutout, 1 opaque |
| Flat `interior` (Bucket A) | 69 | 39 | 5,195 | 54 | 67 / 2 | 56 cutout, 13 opaque (8 cars) |
| Flat `dsf_trim_art` (Bucket B) | 14 | 11 | 126 | 7 | 9 / 5 | 14 cutout |
| `ART` `symbols_embossed` + `int_symbolscustom_001` (Bucket C) | 57 | 24 | 589 | 43 | 44 / 13 | 57 cutout |

All `127` cutout draws in Buckets A/B/C have `a_min == 0`; all `13` opaque
draws (8 cars: `AUD_2_SportQuattro_86`, `CIT_2CV6Bond_81`,
`HON_TrophyTruck_15`, `JEE_Wrangler_12`, `LAM_GallardoLP570_11`,
`NIS_SilviaKs_94`, `RJ_37_Pro2Truck_16`, `for_superdeluxewoody_46`) have
`a_min in {253, 254}`.

### View-separated routing

* Keep `selection.shift_pattern_path` and `plan_shift_patterns` unchanged so
  all 7 PR #1224 shift-pattern cars stay byte-identical.
* Validate active `int_ch1_normdiffuseopacity` `pass=0x38` bindings
  fail-closed in `selection.interior_label_binding` (strict bool switches,
  non-empty `t17` path, positive finite non-bool `SHIFT_TILING`) and decode
  DXGI `98`/`99` BC7 in `sheets._decode_label_t17`.
* **Alpha-bearing cutouts (`(rgba[..., 3] < 128).any()`):**
  * **DriverEye (`kind 1`):** pack into the existing `sheets.cabin_art` /
    `sheets.cabin_routes` (`cockpit_badge.fh4`, `FORZA_Decal_LOD1`, `clip 0.5`,
    `dwCaps |= 0x8000`, `0` added shaders, `0` exterior cutout triangles),
    merging shared `t17` tiles via `fh4_ext_badges._assign_group` without
    affecting unshared Category 2 badges.
  * **Exterior (`kind 0`/`2`):** never promote non-ART draws to exterior
    `cockpit_badge` (avoiding `+42,345` `decals.prepare_body` geometric cutout
    triangles, `+14,867` on `ATS_GT_18` alone). Non-ART exterior draws stay on
    `interior` / `dsf_trim_art` using `t17`'s opaque-weighted linear area-mean
    RGB (`surface_solids`) instead of dead-param green `(0, 255, 0)`. Named
    `OPACITY`-keyed `ART` slots (`symbols_embossed`, `int_symbolscustom_001`,
    with `OPACITY in mat.params.parameters` so `VOL_242Turbo_83`
    `slot="symbols"` without `DIFFUSE` never splits `ART["symbols"]`) bake
    periodic `LinearWrap` `GaugeWindow` tiles from active `t17` RGBA
    (`self.label_art`, inset by an `ALIGN = 4` px transparent moat) instead of
    clamped `atlas_uv` or inactive white `t16`, coexisting cleanly with sibling
    `HEATER_USE_DIFFUSE=False` `t16` draws.
* **Opaque textures (`a_min >= 128`):** reserve `opaque_count` cells in
  `plan_surfaces` (so `JEE_Wrangler_12` keeps cell space alongside its four
  ForzaVista surfaces), force `alpha = 255`, inset each candidate cell by an
  `ALIGN = 4` px transparent moat (`> cutout.MASK_MARGIN = 2.0`, preventing
  alpha bleed into adjacent badge cells such as `leather_embossedch1_001` on
  `LAM_GallardoLP570_11`), and pack via `_surface_fit` (`self.surfaces`, with
  fail-safe linear 1x1 mip fallback in `self.surface_solids`), staying on
  `interior` in both views (`0` `cabin_art`, `0` exterior cutouts).

### 759-car replay and paired `--host-free` builds (`ocean`)

* **Full 759-car `before` (`c3003bef`) vs `after` replay (`/tmp/fix1223/out/replay_759.json`):**
  * `0` conversion errors, `0` atlas overflows; peak `Sheets.cells = 76 / 128`
    (unchanged).
  * Exactly **`63` cars** changed (exact union of Bucket A `39`, Bucket B `11`,
    Bucket C `24`); **`696` cars** are 100% identical across `body`, `cockpit`,
    and `sheets`.
  * `0` PR #1224 shift-pattern diffs, `0` PR #1387 Cat 1 emboss diffs, `0`
    PR #1349 exterior badge diffs, `0` exterior `body_tris`/`body_mats` diffs.
  * `+1,334` DriverEye `cockpit_badge.fh4` triangles added across `52` cars
    (`107` DriverEye cutout draws); all `13 / 13` opaque draws across `8` cars
    (including both `JEE_Wrangler_12` seat draws) mapped to `interior` artwork
    in both views; all `47 / 47` `label_art` materials use periodic
    `LinearWrap` windows (`0.00%` bilinear coverage diff on wrapped triangles
    of `JEE_Cherokee_14`, `JEE_Trackhawk_18`, `MAS_GranTurismoS_10`); all
    `104` `int_ch1_normdiffuseopacity` `pass=0x38` pure-green `(0, 255, 0)`
    draws eliminated (`26` cars lose `(0, 255, 0)` from `Sheets.cells`
    completely).
  * Net exterior LOD1 `cockpit_badge` geometric cutout delta across all 759
    cars: **`-5,505` triangles** (`+0` on `ATS_GT_18`, `+0` on
    `LAM_GallardoLP570_11` (`13,492 -> 13,492`), `+0` on `VOL_242Turbo_83`).
* **Paired `--host-free` builds (`8` cars, `/tmp/fix1223/out/fleet_{before,after}`):**
  All `16` `.dsfcar` packages pass `dsfcar.validate == []` with identical
  `requires` lists (`0` new shaders/capabilities).

| Car | Role / Category | `car.sp` | Packed ext tris (`kind 2`) | Packed full tris (`kind 0`) | DriverEye close-up (`car_render`, DAY) |
| --- | --- | --- | ---: | ---: | --- |
| `ATS_GT_18` | Bucket A pure-green (10 draws) + ext-tri control | changed | `245,473 -> 245,473 (+0)` | `87,124 -> 87,122 (-2)` | Green blobs -> crisp `ATS` vent, stalk & `Automobili` door labels |
| `HOL_HSVGTSR_96` | Bucket A DXGI-98 linear RGBA (5 draws) | changed | `304,041 -> 304,041 (+0)` | `130,220 -> 130,215 (-5)` | Green blobs -> crisp white headlight dial & vent icons |
| `DOD_ViperACR_16` | Bucket A pure-green dash badge | changed | `265,469 -> 265,469 (+0)` | `94,256 -> 94,256 (+0)` | Neon green rectangle -> crisp carbon-fiber red `ACR 2016` |
| `AUD_2_SportQuattro_86` | Bucket A opaque `t17` (`interior` both views) | changed | `304,035 -> 304,035 (+0)` | `119,432 -> 119,432 (+0)` | Green circle -> crisp multi-pin dash connector socket |
| `CAD_Escalade_12` | Bucket C `symbols_embossed` (`t17` vs dummy `t16`) | changed | `266,301 -> 266,355 (+54)` | `93,375 -> 93,375 (+0)` | Solid white square -> crisp AUX jack icon |
| `FOR_ShelbyGT350R_16` | Bucket A steering + Bucket C `t17` vs `t16` | changed | `292,544 -> 292,743 (+199)` | `131,985 -> 131,985 (+0)` | Wrong white `MAN` (`t16`) -> correct `AIR BAG` (`t17`) |
| `FOR_Capri_74` | Control: PR #1224 shift pattern | **identical** | `254,923 -> 254,923 (+0)` | `120,716 -> 120,716 (+0)` | Byte-identical `car.sp` |
| `MAZ_MX5_16` | Control: unchanged car | **identical** | `228,165 -> 228,165 (+0)` | `67,483 -> 67,483 (+0)` | Byte-identical `car.sp` |

No in-game VM run; verified via full 759-car replay, `dsfcar.validate`, and
physical `car_render` DriverEye close-ups.

## Coarse-LOD bilateral rear-bone merges and remaining inward rear glass (#937, confirmed-static)

After PR `#1396` (`3edd4ade`) added `fh4_doors._rear_sections_on_side` as
defense-in-depth for behind-axle split tailgates (`MIN_Traveller_65`,
`FOR_Transit_65`) and centred canopies (`HOT_2JetZ_18`), `6` inward rear-door
glass draws across `4` genuine 4-door sedans remained `other_unbound` in
host-free mode (`164 / 176` bound across `81` cars; `5` draws across `3` cars
in automatic legacy mode):

* `ALF_Giulia_16` and `ALF_Giulia_HE_16` (`glassLR` and `glassRR`, `2` draws
  each): at `LOD 1` (`LODS0`), every rear `DoorSection` stays strictly on its
  bone's side (`min(x * sign) >= +0.5532 m`). At coarse `LOD 4`
  (`glasslr_a.modelbin#8,9`: `glassLRSmall_a_LOD4|glassLR_a_LOD4|glassRRSmall_a_LOD4`
  and `glassLRSmall_a_LOD4|glassRRSmall_a_LOD4`) and `LOD 5`
  (`glassrr_a.modelbin#9,10`: `glassLRSmall_a_LOD5|glassRRSmall_a_LOD5|glassRR_a_LOD5`
  and `glassLRSmall_a_LOD5|glassRRSmall_a_LOD5`), FH4's coarse LOD packer merges
  opposite-side quarter glass into a single rear-bone mesh (`x ∈ [-0.770, +0.752]`,
  `0` `x = 0`-crossing triangles, `min(|x|) >= 0.586 m`).
* `BMW_M5_09` (`glassLR`, `1` draw): at `LOD 1` (`LODS0`), every `boneDoorLR`
  draw stays strictly on `-x` (`min(x * sign) >= +0.5985 m`). At `LOD 2` and
  `LOD 3`, `doorhandlelr_a.modelbin#15,16,24,25`
  (`doorHandleLR_a_LOD{2,3}|doorHandleRR_a_LOD{2,3}|doorLR_a_LOD{2,3}` and
  `doorHandleLR_a_LOD{2,3}|doorHandleRR_a_LOD{2,3}`) merge both rear door handles
  onto `boneDoorLR` (`x ∈ [-0.913, +0.899]`, `0` crossing triangles,
  `min(|x|) >= 0.599 m`).
* `dod_chargersrthellcat_15` (`glassLM`, `1` draw): at `LOD 1` (`LODS0`), every
  `boneDoorLR` draw stays strictly on `-x` (`min(x * sign) >= +0.6467 m`). At
  `LOD 2..5`, `glasslm_a.modelbin#3..6` (`glassLMSmall_a_LOD*|glassLM_a_LOD*`)
  merge opposite-side `glassRMSmall` onto `boneDoorLR` (`x ∈ [-0.810, +0.792]`,
  `0` crossing triangles, `min(|x|) >= 0.647 m`).

Across all `759` stock FH4 player scenes, `0 / 215` genuine side rear doors
(`110` cars) have any opposite-side or `x = 0`-crossing `DoorSection` vertex at
their finest LOD (`LOD 1` / FH4 `LODS0`, Forza's articulated ForzaVista hero
LOD where doors actually open), while all `3` non-side rear-bone cars
(`MIN_Traveller_65`, `FOR_Transit_65`, `HOT_2JetZ_18`) already touch or cross
`x = 0` at `LODS0`. Evaluating `_rear_sections_on_side` on the finest LOD
present for `bone` preserves the exact `x = 0` symmetry-plane guard with zero
thresholds or per-car exceptions while restoring `swinging_doors`,
`active_door_hinge`, and `cabin_door_glass` on all `4` sedans.

To prevent those coarse-LOD bilateral `DoorSection`s from leaking opposite-side
triangles onto a single rear door in `VEHC` `kind 0` (`mask=4/8/16`),
`fh4_doors.split_rear_side_tris` splits any rear `DoorSection` whose vertices
touch or cross onto the opposite side of `x = 0`:

* `DamagePlan._assign_fh4_body_doors` (`convert/damage/assignment.py`) assigns
  triangles strictly on `bone`'s side (`tri_x * sign > 0`) to `active_doors[bone]`
  and triangles strictly on the opposite side (`tri_x * -sign > 0`) to
  `active_doors[partner_bone]` when active (feeding only matching-side centroids
  into `by_pair` / `door_spans`), or falls back to chassis/nearest when the
  partner rear door is inactive — never binding opposite-side triangles to
  `active_doors[bone]`.
* `fh4_doors.assign_interior_doors` applies the same per-side split defensively
  on `interior` sections, and `fh4_doors.majority_door_subs` omits bilateral
  rear subsections so `plan.py`'s per-triangle `within_span` assigns each side
  to its own door.

Two consistency fixes in `fh4_doors.py` from PR `#1396` review:

* `_donor_upvh_rear_info` prefers non-empty unpatched `damage.upvh` (falling
  back to `raw` when absent or empty `b""`) so `hierarchy_patch._patch_hinge`
  (which runs after `patch_hubs` overwrites wheel Zs in `raw`) evaluates the
  exact same donor rear axle as `swinging_doors` and `finalize_host_free_upvh`.
* `active_door_hinge` checks `len(panels_with((record.role,))) == 1` and
  `panels[0].pair == pair` (matching `swinging_doors`) so duplicate role
  records (such as unusable bus host `167`) stay consistent.

### Full 759-car replay and paired builds (`ocean`, against `6f8df4cc` / `7c1230d1`)

* **Host-free 759-car replay:** inward rear-door glass bindings rise from
  `164 / 176` (`6` `other_unbound`, `6` `no_role`) to **`170 / 176`** (`0`
  `other_unbound`, `6` `no_role`). Exactly `4` cars change (`ALF_Giulia_16`,
  `ALF_Giulia_HE_16`, `BMW_M5_09`, `dod_chargersrthellcat_15`); `755 / 759`
  cars have zero diff. Remaining `6` `no_role` draws are the two 6x6 legacy
  fallbacks (`HEN_Velociraptor6x6_18` LR/RR, `MER_G63AMG6x6_14` LM/RM) and two
  asymmetric 3-door cars (`HYU_VelosterN_19` RR, `VW_DoubleCab_61` RR).
* **Legacy 759-car replay:** inward rear-door glass bindings rise from
  `117 / 176` (`5` `other_unbound`, `43` `no_role`, `11` `held`) to
  **`122 / 176`** (`0` `other_unbound`, `43` `no_role`, `11` `held`). Exactly
  `3` cars change (`ALF_Giulia_16`, `ALF_Giulia_HE_16`, `BMW_M5_09`;
  `dod_chargersrthellcat_15` uses a 2-door automatic legacy host).
* **Controls:** `MIN_Traveller_65` (`--host-free`, `--legacy-host`, and
  `--legacy-host --host 266`), `FOR_Transit_65`, `HOT_2JetZ_18`,
  `VW_Type2_63`, `AUS_FX4_64` (`--host-free`, `--legacy-host --host 259`,
  `--legacy-host --host 198`), and `JAG_IPACE_18` are unchanged.
* **Paired builds (`dsfcar.validate == []` on all packages):**
  * `MIN_Traveller_65 --legacy-host --host 266`, `AUS_FX4_64 --legacy-host --host 259`,
    and `AUS_FX4_64 --legacy-host --host 198` have byte-identical `car.sp`
    payloads.
  * Packed `VEHC` `kind 0` (`mask=4/8/16`, both `part=0` and detached rear doors
    `part=21/23`) and `kind 2` (`mask=2`) have **`0` opposite-side triangles**
    on roles `54`/`55` across all `4` sedans, with exact LR/RR symmetry:
    * `ALF_Giulia_16` & `ALF_Giulia_HE_16`: `mask=4/8/16` `LR=166/59/15`,
      `RR=166/59/15` (`0` leaks; `14` LOD 4 right-side tris moved to RR, `6`
      LOD 5 left-side tris moved to LR).
    * `BMW_M5_09`: `mask=4/8/16` `LR=242/150/10`, `RR=242/150/10` (`0` leaks;
      `82` LOD 3 right-side door-handle tris moved cleanly onto RR `(19, 22)`
      while `165` left-side tris stay on LR `(21, 24)`).
    * `dod_chargersrthellcat_15`: `mask=4/8/16` `LR=167/69/29`, `RR=167/69/29`
      (`0` leaks; `5/5/2` LOD 3/4/5 right-side quarter-glass tris moved cleanly
      onto RR `(19, 22)`).
  * Packed `kind 1` (`mask=64`, `0012cc8576953429`) inward rear glass moves
    from chassis `(0, 0)` onto its rear door pair (`ALF_Giulia_16` &
    `ALF_Giulia_HE_16`: `111` LR `(21, 24)` + `111` RR `(19, 22)`, `s9=(0,0) 700 -> 478`;
    `BMW_M5_09`: `145` LR `(21, 24)`, `s9=(0,0) 1097 -> 952`;
    `dod_chargersrthellcat_15`: `78` LR `(21, 24)`, `s9=(0,0) 78 -> 0`),
    restoring symmetric FH4 3D rear hinges and reducing `55°` open-door
    glass-to-door separation from `923.5 / 1002.5 / 901.8 mm` to `0.0 mm`. No
    in-game VM run.

## Zero-flag `int_ch1_windshieldlivery_001` banners and glazing hygiene (#937, confirmed-static)

### `int_ch1_windshieldlivery_001` pixel shader and zero-flag routing

Disassembly of `int_ch1_windshieldlivery_001CarLightScenario.pc.pso` (CBMP in
`int_ch1_windshieldlivery_001.shaderbin`) confirms the exact blending maths for
the `pass=0x3c` interior livery / sun-strip program:

* CBMP/TXMP parameters (`int_ch1_windshieldlivery_001.shaderbin`,
  `materials.py`): `BANNER_BASE` (`2561877057`), `BANNER_OPACITY` (`65870207`),
  `BANNER_USE_MASK` (`3073366582`), `BANNER_FORCE_COVERAGE` (`1395131121`),
  `BANNER_MASK` `t16` (`3809937978`), `BANNER_DIFFUSE` `t17` (`4238628311`),
  plus runtime `banner_flags` (`paint_flag != 0` reads per-swatch
  `ManufacturerColors.bin` paint registers and remains deferred on `3` cars:
  `FOR_14_FiestaGRC_17`, `MER_24_RaceTruck_15`, `PEU_207Super2000_07`).
* Opaque forced-coverage draws (`force_coverage=True`, `opac == 1`,
  `use_mask=False`, currently `VW_94_IDR_18`) stay on their existing opaque
  `interior` route.
* Zero-flag (`banner_flags == 0`), non-opaque draws with a decoded `t17`
  (`25` draws across `23` cars: `19` `InteriorWindows` sun strips + `6`
  non-`InteriorWindows` draws on `FOR_HoonicornV2_65` `Pillar/pillartrim`,
  `AH_3000_65` `Gauges/gaugecluster`, and `FOR_Phoenix_16` / `FOR_PhoenixWP_16`
  `Doors/doorcardcustomlf/rf`) evaluate DXBC `L97–126` (`sheets.py`):
  * `DXGI_FORMAT_BC4_UNORM (80)` expands to D3D11 `(R, 0, 0, 1.0)` (linear,
    alpha `1.0`); `DXGI_FORMAT_BC7_UNORM (98)` decodes linear RGB/alpha (RGB
    encoded to sRGB before DXT5 pack); `DXGI_FORMAT_BC7_UNORM_SRGB (99)` keeps
    encoded sRGB RGB and linear alpha.
  * When `t16` and `t17` dimensions differ, both are resampled to
    `(max(H), max(W))` with periodic `LinearWrap`.
  * Blending equations (linear light, encoded to sRGB RGB + linear alpha):
    ```text
    weight  = t16.r if use_mask else t17.a
    albedo  = lerp(base.rgb, t17.rgb, weight) if force_coverage else t17.rgb
    a_final = (1.0 if force_coverage else weight) * opac
    ```
* All `25` draws route onto the shipped kind-1 `FORZA_Trim_LOD1` shader
  (`0xF024A051, 100`, `g_fAlphaClip = 0.0`, `rs_zwriteenable = 0`,
  `SortMode = 1`, `lods = []`, `driver = True`, `mat_layout = (32, 7)`),
  ordering banner submodels into the kind-1 `MODL` transparent prefix (`extra = 7`,
  `optics_order = -3`) so `FORZA_Trim_LOD1` alpha-blends behind interior glass
  without touching any GPCH shader or ASI module. `CockpitDecalPlan.layout_for`
  skips `summed_128` culling for `clip == 0.0`, and `interior_banner.fh4` is
  excluded from both cockpit visibility occluders (`cockpit/visibility.py`) and
  sky-AO occluders (`forza2dsf/vertices.py`). Malformed textures or non-finite
  UVs fail closed into `empty_subs`.

### Four glazing-hygiene leaks (`14` cars)

1. **`car_limotintglass` window-slot leak (`39` draws / `8` cars):**
   `materials._slot_role` now checks `shader == "car_limotintglass"` with
   `name in ("gls_window", "gls_winddow", "gls_windsheild")` -> `"black_glass"`
   before `ROLES.get(name)` (`0` collateral diffs).
2. **`gls_backface_totalinternalreflection` (`98` active ext + `19` active cockpit draws / `5` LEGO cars):**
   `materials._pre_lens_role` returns `None` for this backface internal-reflection
   helper material.
3. **`LEG_Senna_19` `InteriorWindows/glassfint/InternalReflection` (`1` draw / `2,882` source tris):**
   `selection.driver_draw` and `materials.inner_panes` omit
   `kind == "InteriorWindows"` with `shader == "car_windsheild_lego"`.
4. **`PLY_AtomicPunkBJ_59` exterior `Windows/glassc` (`5` LOD draws):**
   `parts._window_section_name` assigns `"glassF"` only when
   `kind == "Windows"`, `pane_position(part, shader) == "glassf"`, and
   `tech == "frontwindow"`, leaving all `8` sunroof/rear-partition
   `Windows/glassc` cars untouched.

### Full 759-car replay and paired `--host-free` builds (`ocean`, against `3f8977e9`)

* **Full 759-car BEFORE vs AFTER replay (`0` errors, `0` atlas overlaps):**
  * Exactly **`36 / 759` cars** change (`23` banner + `14` glazing - `1` overlap
    `FER_FXX_05`); **`723 / 759` cars** have zero diff.
  * Exact counts matched: `19` zero-flag `InteriorWindows` banners (`19` cars),
    `6` non-`InteriorWindows` draws (`4` cars), `25` routed / `0` empty banner
    submodels (all `DXT5`, `srgb_cap=True`, `clip=0.0`), `39`
    `car_limotintglass` draws (`8` cars), `98` active exterior + `19` active
    cockpit LEGO TIR draws (`5` cars), `1` `LEG_Senna_19` `InternalReflection`
    draw, `5` `PLY_AtomicPunkBJ_59` exterior `Windows/glassc` LOD draws.
  * Controls (`VW_94_IDR_18`, `MER_24_RaceTruck_15`, `PEU_207Super2000_07`, all
    `8` non-windscreen `Windows/glassc` sunroof/partition cars, `MAZ_MX5_16`)
    had `0` diffs; `FOR_14_FiestaGRC_17` changed only its single `car_limotintglass`
    28-tri draw (`banner_plan = None`).
* **Paired `--host-free` builds (`12` cars: `9` changed + `3` controls):**
  * All `24 / 24` `.dsfcar` packages pass `dsfcar.validate == []` and
    `upvh lint: 0 problem(s)`.
  * Controls (`VW_94_IDR_18`, `MAZ_MX5_16`, `MCL_720Spider_19`) produce
    byte-identical `car.sp`.
  * All `7` built banner cars (`FOR_FocusRSRXG10_16`, `FOR_HooniganRS200_86`,
    `FOR_HooniganFiestaWRC_17`, `FOR_HoonicornV2_65`, `AH_3000_65`,
    `FOR_Phoenix_16`, `FER_FXX_05`) place `FORZA_Decal_cabin_interior_banner_0.matxml`
    (`FORZA_Trim_LOD1`) at kind-1 `MODL` index `0` (`extra = 7`), pass the
    `MODL` transparent-prefix invariant (`trans_prefix_ok = True`), add only
    `archive.trim_shaders_v1` to `manifest.requires`, and export
    `trim_alpha = 1, trim_clips = [0.0]` in `model_preview.pack(..., cockpit=True)`
    (`trim_alpha = 0` exterior).
  * `LEG_Senna_19` drops `2,704` packed kind-1 interior glass tris
    (`4,917 -> 2,213`) and `11,922` packed kind-2 exterior textured tris
    (`123,558 -> 111,636`); `FER_FXX_05` shifts `48` exterior tris from `glass`
    to `trim` (`2,090 -> 2,042`, `374 -> 422`); `PLY_AtomicPunkBJ_59` maps
    kind-0/kind-2 exterior canopy glass UVs into the `glassF` windscreen band
    (`V: [0.006, 0.244] -> [0.006, 0.122]`).
  * Verified visually via `car_render` (`physical=True`, `DAY`) DriverEye and
    dash close-up before/after comparisons; no in-game VM run.

## Breakable glass ownership, defroster suppression, and hatch/door frits & livery (confirmed-static + confirmed-runtime)

### 1. Hatch and clamshell `glassR` / `glassRInt` lid ownership

Across the `759` stock FH4 player cars (`out/fh4-stock/all/specifications.json`),
`190` cars author `Windows/glassR` (and `InteriorWindows/glassRInt`) rigidly on a
lid bone (`186` descending from `boneTrunk`/`boneHood`, including child bones
such as `FER_LaFerrari_13` `boneStorageR -> boneTrunk` and `FOR_Bronco_75`
`Point004 -> boneTrunk`; `14` of those have no `trunk` section, e.g.
`DOD_ViperGTSACR_99`, and `3` use independent upper-glass bones not descending
from `boneTrunk`: `JEE_Wrangler_12` `boneLiftWindow`, `GMC_Typhoon_93`
`boneTrunk002`, `HOL_SandmanHQ_74` `boneTrunk_b`). Matching the vanilla game
(`42 / 150` vanilla hatchbacks bind `glassR` and kind-1 `glassRInt` to UPVH
`role 5`), `fh4/lids.py` extends `_lid_bind` with `_window_lid_bind` for rigid
`Windows`/`InteriorWindows` draws (excluding fixed windscreen sections
`glassF`/`glassF_fh4` and parts `glassf`/`glassfint`/`glassflivery`/`glassfliveryint`
and active-aero bones) whose skeleton ancestor is `boneTrunk` or `boneHood`.

`fh4.lid_accessories` matches each `"window"` `LidSection`'s `(bone, transform)`
against `_lid_owners(body)` — resolving reversed lid bone names such as
`LAM_LP6704SV_10` (`hooda` on `boneTrunk`, `Windows/glasshood` on `boneTrunk` ->
`role 4`) while keeping cars without a matching lid section (`DOD_ViperGTSACR_99`,
`LEG_Chiron_19`, `LEG_Senna_19`) or independent upper glass (`JEE_Wrangler_12`)
on `role 8` / `chassis (38)`. `fh4_glass.cabin_panes` calls
`glass_lid_role(body, "glassR")` (requiring all `window` draws in `glassR` to
agree on a single owning lid role) and writes `damage.bound(pair)` so kind-1
`glassRInt` tracks the moving hatch/clamshell identically to vanilla.

### 2. Lid-embedded glass (`glassT`, `trunkglass`, `glasshood`, `glassmt`)

Removing the `getattr(self.car, "scene", None) is None` gate on
`side_glass.bind_lid_glass` in `damage/plan.py` and extending `fh4/lids.py`
`_lid_bind` for `Trunk` `trunk`/`trunkglass`/`glasstrunk`/`trunkglassint` draws
on `boneTrunkSpindle` (`KOE_Agera_11`) binds engine-cover and lid-embedded panes
to `hood (4)` / `trunk (5)` while keeping roof/targa `glassT` (`41` cars) on
`chassis (38)`.

### 3. Rear-door side glass (`boneDoorLR`/`boneDoorRR`) and FH4 `side_glass.bind_panes`

`fh4/parts.py` routes `Windows` `glasslr`/`glassrr`/`glasslm`/`glassrm`/`glasst`
to `DRIVER_PANELS[part]`. `fh4_glass.py` extends `DOORS`, `door_panes`, and
`swinging_panes` with rear doors (`glasslr`/`glasslm` -> `doorlr` role `54`,
`glassrr`/`glassrm` -> `doorrr` role `55`), gated by
`fh4_doors._is_rear_side_door` (excluding rear cargo barn doors such as
`FOR_Transit_65` and `MIN_Traveller_65`) and `fh4_doors._donor_rear_side_hinge`.
`damage/plan.py` now runs `side_glass.bind_panes(..., skip_subs=frozenset(pane_owners))`
on FH4 as well, preserving bone-proved door assignments while consolidating
remaining un-boned cross-panel side-window splits per connected pane.

### 4. Non-glass defroster grid overlay suppression (`327 / 759` FH4 cars; `0` Xbox)

`Driver.exe` 1.04 only hides broken panes in `GLOBAL_Glass` via
`g_v4PerPanelData[s9.byte1].y`; non-glass shaders (`GLOBAL_Chassis`,
`FORZA_Decal_*`) ignore the shatter flag, leaving separate defroster overlay
meshes floating in midair after glass shatters. Vanilla DSF never emits a
separate non-glass defroster mesh; its `GLOBAL_Glass` rear glass slot already
renders native breakable defroster lines.

Across all `759` FH4 stock cars, every `ch1_alphablend` draw on
`Windows`/`InteriorWindows` (`629` draws across `323` cars, all carrying
`defrostlines_*` opacity maps or defrost slot names `defrost`/`deforst`/
`deforosline`/`derfrost`) plus the `16` `cutout_heater` (`int_ch1_normdiffuseopacity`,
pass `0x38`) draws (`4` Mustangs) — `645` draws (`151,950` tris) across `327`
cars — are non-glass defroster overlays. `fh4/selection.py` (`defroster_overlay`)
and `fh4/parts.py` (`_view_roles`) suppress them before emission (`0` remaining
`Windows`/`InteriorWindows` `ch1_alphablend` or `cutout_heater` draws).

Xbox FH1 (`173` cached cars) + FM4 (`555` cached cars) audit: `defrost_lines`
appears in only `8` carbins (`PEU_205T16_84` `trunk`, `AST_VantageV600_98`
`headlightL/R`, `HOL_HSVw427_09`/`HOL_HSVGTS_11` `body`, and `4` FM4
`_cockpit.carbin` `a_pillar` sections) — `0` Xbox cars author `defrost_lines` on
breakable `glassR`/`glassF`/`glass*`, so `forza_materials.py` and `decals.py`
remain unchanged.

### 5. Hatch and door `black_glass` frits & window livery

Because `_window_lid_bind` tags all rigid non-light, non-windscreen
`Windows`/`InteriorWindows` draws descending from `boneTrunk`/`boneHood`
(including `black_glass` / `int_simplediffuse` / `car_limotintglass` border
frits and `glassrlivery` decals such as `FOR_14_FiestaGRC_17`'s red rear window
decal), `fh4.lid_accessories` reassigns them to the same moving `role 5` /
`role 4` lid panel. Door-boned frits and window livery already receive
`DoorSection` origins via `fh4_doors.door_origin` and follow `door_owners` /
`majority_door_subs` (while edge-connected un-boned side frits follow
`side_glass.bind_panes`). Fixed `glassF` perimeter frits and windscreen banners
(`glassflivery`, `glassfliveryint`) remain untouched on `chassis (38)` / `role 8`.

### Full 759-car BEFORE (`72acff05`) vs AFTER replay and verification (`ocean`)

| Metric (759 FH4 stock cars, `0` errors before & after) | Before (`72acff05`) | After |
| --- | ---: | ---: |
| Hatch/clamshell `glassR` exterior `window` on `role 5` | `0` | `179` cars |
| Kind-1 `glassRInt` (`glassR_skin_role`) on `role 5` (`0` ext/int mismatches) | `0` | `180` cars |
| `glassR` `black_glass` frit bound to `role 5` | `0` | `106` cars |
| Body window-livery / engine-cover glass bound to moving lid (`4`/`5`) | `0` tris | `13,032` tris (`21` cars) |
| Rear-door side glass (`glassLR`/`RR`/`LM`/`RM`) on roles `54`/`55` | `0` cars (`0` tris) | `92` cars (`21,927` tris) |
| Proved `door_panes` (`glassLR`/`RR`/`LM`/`RM` added; `0` removed) | front only | `+47` cars |
| Cross-panel side-window splits (`side_splits`) | `20` (`11` cars) | `4` (`2` cars: `TRI_TR3_62` 2-pane + `AUD_SportQuattro_83` 1-tri) |
| Non-glass defroster overlay draws (`Windows`/`InteriorWindows`) | `645` (`327` cars) | `0` (`0` cars) |
| `glassF` (`win` / `skin`) & windscreen banner (`banners_cp`) diffs | baseline | `0` diffs |

* **Xbox parity (`5` cars on `ocean`: `fh1/PEU_205T16_84`, `fm4/AST_VantageV600_98`,
  `fm4/CHE_CorvetteZR1_09`, `fm4/BMW_M5_12`, `fm4/AUD_RS4_06`)**: `5 / 5`
  identical BEFORE vs AFTER.
* **Paired `--host-free` builds (`8` cars, `16 / 16` `.dsfcar` packages on `ocean`)**:
  `ACU_RSXTypeS_02`, `FOR_14_FiestaGRC_17`, `FOR_SVTRaptor_12`, `MER_SLSAMG_11`,
  `DOD_ViperGTSACR_99`, `JEE_Wrangler_12`, `AUD_2_SportQuattro_86`, `for_gt_05` —
  all `16 / 16` pass `dsfcar.validate == []`, `upvh.lint == 0`, and intact
  `picture.dds`; `AUD_2_SportQuattro_86` produces `0` diffs across all 3 VEHC kinds.
* **Live `-Remote ocean -Damage -DamagePanels` verification**:
  * `ACU_RSXTypeS_02` (`id 325`): BEFORE `ocean-20261230-132247` (`observe-57/59/61`)
    vs AFTER `ocean-20261230-132314` (`observe-54/56/59`) confirms floating orange
    defroster grid is gone and hatch `glassR` + `black_glass` frit swing up and
    detach cleanly with `trunk (5)`.
  * `FOR_14_FiestaGRC_17` (`id 326`): BEFORE `ocean-20261230-133931` (`observe-52/53`)
    vs AFTER `ocean-20261230-133946` (`observe-51/52/53`) confirms the red rear
    window livery decal (`glassrlivery`), rear glass (`glassR`), and `black_glass`
    frit swing up cleanly with `trunk (5)` with zero floating geometry.
  * `JEE_Wrangler_12` (`id 327`): BEFORE `ocean-20261230-133959` (`observe-54`)
    vs AFTER `ocean-20261230-134028` (`observe-55`) confirms the floating orange
    horizontal rear defroster lines vanish after shatter while independent
    `boneLiftWindow` rear glass stays cleanly on `role 8`.




