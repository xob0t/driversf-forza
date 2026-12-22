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

The other 455 rear panes were already windows. The 39 rear-shader
records outside `glassr` stay unchanged. They include bumpers (14),
tail lamps (9), trunk (3), `glassm` on LAM_Bellissima_17 (3) and
`trunkglass` on the two Huayras (10). Those last two part names
need an independent attachment check. Of the opaque shader draws,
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
