# FH4 lamp controllers (#926)

## PC material bindings (confirmed static)

The pinned importer in `scripts/carbin_importer.py` reads each parameter
header, then skips four bytes for type 4 (`Int_ShaderParameter`). In
`fh4_lamps.bind`, read just those four little-endian bytes after the
original reader advances. The parameter map already includes the material
parents, so the instance value wins over a default. Keep the existing
shader reader and the SHA-256 check.

For each supported shader in `media/_library/Shaders.zip`, inspect
`<name>/<name>.shaderbin` and disassemble
`<name>/<name>CarLightScenario.pc.pso` with D3DDisassemble. Read the
CBMP table as in [fh4-lenses.md](fh4-lenses.md). For example,
`lighting_ch1normlite_ch1mask` at 0x886 has the six bytes
`fe 6c 41 19 80 00`. This binds 423718142 to byte 128, CB0[0][8].x.
The other family uses 1227912096 and a separate enable switch, 200487307.

| Shader | Index component in CB0[0] |
| --- | --- |
| lighting_ch1normlite_ch1mask, lighting_ch2normlite_ch1mask, lighting_ch1normlite_ch1mask_ch1opacity | [8].x |
| lighting_ch1normlite_ch1mask_wrad, lighting_ch2normlite_ch1mask_wrad, lighting_ch1simple_wrad | [14].x |
| lighting_ch1simple | [7].x |
| lighting_nomaps | [5].x |
| lighting_ch1normlitertint | [7].x |
| lbk_ch1normal_ch1illumination, lbk_ch1normal_ch3illumination | [9].x |
| int_m_ch1normglossalphaemissive | [9].y |
| m_ch1normglossalphaemissive, m_ch2normglossalphaemissive | [13].x, [12].x |
| gls_ch1glossopacityemissive | [10].x |
| glm_ch1_illuminatingglass_ch1mask | [10].x |

In the first shader, the indexed operation is

```text
ushr r1.w, CB0[0][8].x, l(2)
and r2.w, l(3), CB0[0][8].x
dp4 r1.w, CB3[4][r1.w + 0].xyzw, icb[r2.w + 0].xyzw
mul r3.xyz, r1.wwww, r3.xyzx
```

The first four immediate rows are unit vectors. This reads scalar index i
from row i >> 2 and component i & 3 of the vehicle constants, then multiplies
the emitted RGB. For `int_m_ch1normglossalphaemissive`, CB0[0][11].w
gates the output. In `m_ch2normglossalphaemissive`, CB0[0][14].y
selects this branch. With the switch off, the latter shader instead uses
three indices and the separate RGB mask from T17[27]. Do not assign the
single index to that path.

For the `normlite_ch1mask` family the CBMP entry for 145932671 points to
byte 156 (CB0[0][9].w), or 252 ([15].w) with `_wrad`. In
`lighting_ch1normlite_ch1mask` the shader compares [9].xyzw to zero.
When r3.w is set it samples T6[17]. Otherwise it executes
`mov r6.xyz, l(0,0,0,0)`. The multiply by r6.xyz precedes the indexed
multiply above. A disabled mask therefore contributes no light from this
index. The `simple` shaders have no such mask test.

## Checking the function

`media/cars/_library/DefaultLightControllers.xml` names each output and
its inputs. The XML omits explicit numeric IDs. The labelled stock materials
and the direct register references below identify the slots independently.
In particular, `lighting_ch2normlite_ch1mask_wrad` also multiplies separate
channels by CB3[4][0].y, [8].x, [0].x, [3].w and [3].y, corresponding
to reverse, rear running light, brake, DRL and headlight respectively.

| Scalar index | XML controller | Example stock material |
| ---: | --- | --- |
| 0 | BrakeLightAmount | MX-5 chrome_ridges, I-PACE lights_smooth_CH1_BRAKE |
| 1 | ReverseLightAmount | MX-5 LBK_standardCH1_003(reverse), I-PACE lights_smooth_CH1_REV |
| 13 | HeadlightAmount | MX-5 LBK_custom_001(headlight) |
| 15 | DayTimeRLAmount | MX-5 LBK_custom_001(dayt), I-PACE lights_smooth_CH1_DRL |
| 17 | HighBeamAmount | lights_smooth_CH1_custom_high |
| 18 | FogLightAmount | 1990 RX-7 lights_smooth_CH1_custom_fog |
| 20, 21 | RightTurnLightAmount, LeftTurnLightAmount | Aston Martin DBS right and left turn surfaces |
| 32 | TaillightAmount | I-PACE lights_smooth_CH1_TAIL |
| 48 | FogLightRearAmount | rear lbk_smoothchrome_custom_fog |
| 69 | TailBrakeLight | 1990 RX-7 lights_smooth_CH1_custom_headbr |
| 71 | HighHeadLightAmount | lights_smooth_CH1_headhi |

Keep the model's existing named functions on conflicts except for the
sided turns below. The Bond DB5's turn surface has index 69 and the
Caterham's named reverse also uses 69. A red running light previously
mapped to a generic position surface gets the DSF tail technique when
the controller distinguishes
running (32) or tail and brake (69). The two high-beam combinations both
respond to Headlight in the XML. Use DSF's headlamp state. Leave separate
passive lenses and damage meshes alone. Only use the gloss glass shader
for a bulb mesh. DSF supplies the timing, light slots and glow, as for
the existing labelled assignments.

Index 70 occurs on `lights_smooth_CH1_NULL`, unlabelled surfaces and
named indicators. It cannot select an indicator by itself. When the
material explicitly labels a turn or indicator, use the sided assembly,
including the L/R before the bulbs suffix. Preserve the existing
centre-plane split for merged lamp geometry. On the 2016 MX-5,
`LBK_custom_001(turn)` is a pair of
`int_m_ch1normglossalphaemissive` materials. The old check only looked
under lighting_ shaders. Both use the same linear colour
(0.6239604, 0.1778884, 0) as the RX-7's named `turn_signal`.
This is a cross-check. No colour threshold or per-car mapping is used.

### Rear turn glass (#926, confirmed static)

In `glm_ch1_illuminatingglass_ch1mask.shaderbin`, CBMP maps gain
1866843633 to byte 140 ([8].w), gain 325377669 to byte 144 ([9].x)
and controller 1227912096 to byte 160 ([10].x). With [11].w clear,
the CarLightScenario PS takes T13[23].r, multiplies by T8[18].r if
[11].z is set, then multiplies by [1].rgb. With [12].x enabled it
applies the controller and both gains before the angle term.

```text
mul r2.y, CB0[0][8].w, CB0[0][9].x
ushr r2.z, CB0[0][10].x, l(2)
and r7.x, l(3), CB0[0][10].x
dp4 r2.z, CB3[4][r2.z + 0].xyzw, icb[r7.x + 0].xyzw
mul r6.xzw, r2.zzzz, r6.xxzw
mul r6.xzw, r2.yyyy, r6.xxzw
```

Require positive gains and at least one positive emission component
on this scalar path. Black emission leaves the passive transmission
path available even at index 20 or 21 (see `fh4-lenses.md`, “Black
emission and constant transmission”). On `bmw_isetta_62`, `glassLTL`
uses 21 and `glassRTL` uses 20, matching each labelled indicator
backing. Both masks contribute at all 1,552 triangle centroids.

Of 161,649 selected lamp draws on 759 stock cars, 146 bind 20 or 21
in the two controller fields. 136 already use indicators. Only the
Isetta's ten exterior glass draws change, 776 triangles per side.
In the ten packed pairs, nine control spools match byte for byte.
At LOD 1 the Isetta keeps slots 4 and 5 and goes from 272 to 944
indicator triangles per side. In 512 by 244 axial rear views centred
on the covers, compare off to masks 8 and 16 separately. Only the
selected side responds, also at lateral camera offsets of ±0.65 m.

| Packed LOD | Left pixels before / after | Right pixels before / after |
| --- | ---: | ---: |
| 1 | 7 / 283 | 5 / 281 |
| 3 and 4 | 4 / 253 | 3 / 252 |
| 5 | 0 / 425 | 0 / 425 |

The DSF indicator material makes the unlit rings darker. It transfers
the switching function without reproducing FH4 transmission, intensity
masks or angular falloff. See `out/turn20/{check,mask,final971}.log`
and `out/turn20/latest/{target,compare_all,paired}.log`.

## Verification

Across the 759 player specs in the full stock export, compare role()
against 88e149b4 on stock PrimaryLights and SecondaryLights meshes with
draw-group bit 0, pass bit 16, a material and an active exterior LOD.
Count a mesh record once, including separate LOD variants. The result
in `out/fh4-emitters/final.json` changes 23,986 records on 739 cars.

| Function on at least one source mesh | Before | After |
| --- | ---: | ---: |
| Head | 733 | 758 |
| Tail | 562 | 748 |
| Indicator | 240 | 326 |
| Reverse | 346 | 525 |
| All four | 131 | 265 |
| Fog | 0 | 172 |
| Position | 241 | 224 |

No car lost any of the first four functions. The change in position
includes 1,576 generic red DRL records becoming tail and 437 becoming
tail/brake. Rejecting disabled masks excluded 30 records on BMW_M3GTR_05,
SUB_Impreza22b_98 and ope_manta400_84. No separate FH4 lens role changed.
The three LP700-4 variants use a glass-named sealed beam with index 1
on the right taillight. MAZ_MX5_05 and koe_one_15 have carPaint-named
bulb meshes with the active gloss glass shader and indices 18 and 0.
These are source group counts. Other parts such as bumpers can supply
additional lamps, and DSF slot assignment runs later.

The five-car package check used `out/fh4-systems/five.json` and the full
export. All five passed validation and lint. Compare the drawn data
digest and garage pictures in `out/fh4-systems/checked` and
`out/fh4-systems/rx-verified` to `out/fh4-emitters/five`. Results are in
`out/fh4-emitters/compare.json` and `five-cars.jpg`.

| Car | DSF entries before | After | Change |
| --- | ---: | ---: | --- |
| HON_CivicR_04 | 10 | 12 | Additional emitters |
| JAG_IPACE_18 | 7 | 11 | Adds reverse, still lacks indicators |
| MAZ_MX5_16 | 8 | 13 | Both indicators, centre brake and front DRLs |
| MAZ_RX7_97 | 19 | 19 | Same drawn data digest |
| VW_94_IDR_18 | 2 | 2 | Rear position becomes tail/brake |

Only the first three garage pictures changed, in the front lamp regions.
The ID.R still lacks head, indicator and reverse entries. The 1990 RX-7
and Impreza 22B still lack a confirmed indicator assignment. Separate
RGB channels in the multi-index and `_wrad` paths and full reproduction
of the emitted colour and level remain open. These checks establish the
material and package assignments only.

## MX-5 rear indicators (confirmed runtime)

Use `run-series.ps1 -Vm -Lights -ProbeIds '1' -Palette 0 -ShotSeconds 3`
on the two dngvehicles.sp archives in `out/fh4-emitters/mx` and `mx-new`.
In vm2-20261222-202412 the rear indicators did not respond. In
vm2-20261222-202743, dark phases 10b, 16b and 17b show off, left only
and right only on the player's 2016 MX-5. The comparison uses the same
1600 x 922 camera frame and crop (525,527) to (1075,675).

As a check on switching, average the screenshot's green byte over rows
626..640 and columns 599..626 (left) and 971..998 (right). In those three
frames the left means were 61.2, 61.3, 61.4 before and 64.3, 88.1, 64.3
after. The right means were 60.4, 60.5, 60.4 before and 76.6, 76.8,
93.1 after. Sampling a different instant can catch the indicator
between flashes. These measurements check the side of the response only.
The stationary brake test does not isolate centre brake switching.

## Sided turns inside lamp assemblies (confirmed static)

The controller lookup already handles `headlightL`, `headlightRBulbs`
and similar assembly names. Two later defaults hid its result.

* On BMW_E36M3_97 the two `LBK_custom_001_amber` surfaces use
  `lighting_ch1simple` index 21 on the left and
  `lighting_ch1normlite_ch1mask_wrad` index 20 on the right with the
  mask enabled. These match the DBS turn slots above. The generic
  `lighting_` headlight rule treated both as headlights. On ASC_KZ1R_12
  and FOR_EscortRS_86 the same fallback caught `lights_smooth_CH1_turn`
  because the part ends in `Bulbs` after the side letter.
* `turnsignal` and `turn_signal` both default to left in `EMITTERS`.
  ACU_RSXTypeS_02 uses the latter on `taillightRBulbs`. Both spellings
  occur on active emissive materials at index 70. Accept either at the
  same token boundary. Keep the shader, switch, group and sided assembly
  checks. Index 70 alone still says nothing about the function.

Return a sided indicator from `fh4_lamps.emitter` before either fallback.
Predict that each changed mesh lies wholly on that side. Compare `role`
against 638892ac on the 759 player scenes, enumerating stock PrimaryLights
and SecondaryLights with either view bit, pass bit 16, material and active
`view_lods`. Of 161,659 mesh records, 39 change on nine cars. All 2,667
source triangles have strictly negative referenced X on the left or
positive X on the right, before DSF conversion. None have a cockpit view
or a merged side pair. The inputs and counts are in `out/turns/changes.json`.

| Car | End | Source draws | Close exterior backing triangles reassigned |
| --- | --- | ---: | --- |
| BMW_E36M3_97 | Front | 10 | Head to turn, 105 per side |
| ASC_KZ1R_12 | Front | 2 | Head to turn, 22 per side |
| FOR_EscortRS_86 | Front | 2 | Head to turn, 22 per side |
| ACU_RSXTypeS_02 | Rear | 5 | Left to right, 88 |
| BMW_1M_11 | Rear | 4 | Left to right, 287 |
| FOR_MustangCobraR_00 | Rear | 2 | Left to right, 300 |
| MER_SLK55AMG_12 | Rear | 5 | Left to right, 1,026 |
| NIS_370Z_10 | Rear | 4 | Left to right, 88 |
| NIS_SilviaK_92 | Front | 5 | Left to right, 88 |

In those exterior groups, head draws go from 19,874 to 19,860, left
indicators from 2,506 to 2,488 and right from 2,418 to 2,450. The same
326 cars have an indicator. Both sides rise from 319 cars to 320, front
pairs stay at 182 and rear pairs rise from 260 to 261 with the SLK.

### Package check

Build each row and MAZ_RX7_97, MAZ_MX5_16 and SUB_Impreza22b_98 with
`dsff fh4 fleet` and the full export in `out/turns/{before,after}`.
All 24 pass lint and package validation. Only the nine rows change
`render_diff.vehc_digest` for the three VEHC entries in each `car.sp`.
Match close exterior triangles by position and follow semantic 9 byte 2
to the UPVH light table. The table above counts `optics_backing` only.
DSF X is reversed. All nine have types 4 and 5 on the vehicle left and
right respectively at the affected end, with no unassigned lamps.
The three front pairs replacing head draws retain both headlamps.
The paired builds use the same window code from 638892ac. After rebasing
onto 2a832118 the complete lamp survey and all six files in the rebuilt
SLK package matched the previous results byte for byte.

The separate passive `optics_mul` and `optics_refl` passes also follow
nearby slots for breakage (`LampPlan.bind_native_optics`). In each pass
one Mustang triangle moves from tail/brake to right and 12 on the 370Z
move from left to reverse. Neither changes a tail or reverse emitter.
See `out/turns/slots.log` and `render.json`.

Render the packed right lamp with `car_render.DARK` and Lua mask 16.
Seven paired crops differ in `out/turns/close.jpg`. The RSX and Ascari
show no difference. At four camera positions the changed backing
triangles occupy no pixels in the opaque depth buffer (`visible.log`).
Their slot assignments are verified, their visible response remains open.

### SLK right turn (confirmed runtime)

Reassemble the two MER_SLK55AMG_12 chunks with `port_batch.register_cars`
and the vanilla archive, spool 1. The right rear lamp at DSF X = -0.692 m
changes from slot ID 11, type 4 to ID 5, type 5. The left stays at ID 4,
type 4. Both merged archives lint clean. Run the pair with
`run-series.ps1 -Vm -Asi out/asi/dsfcars.asi -Lights -ProbeIds 1 -Palette 0
-ShotSeconds 3 -WaitSeconds 300`. Both runs completed all 18 phases.

Compare the mean green byte in the upper rear lenses, columns 575..617
and rows 591..607 on the left, 981..1023 and 588..604 on the right.
Use the 1600 x 922 frames in `out/turns/slk.jpg` (crops from the PNGs).
Compare within each run because the car settles a few pixels differently.

| Run | Off 10b (L/R) | Left 16b | Right 17b |
| --- | --- | --- | --- |
| vm1-20261223-013303 before | 73.76 / 69.84 | 78.67 / 74.43 | 74.17 / 70.31 |
| vm1-20261223-013752 after | 86.35 / 80.46 | 86.22 / 80.58 | 86.41 / 83.06 |

Before, both lamps brightened on left. After, the right lamp alone
brightened on right. Neither left-phase capture after the change caught
a clear flash, so they do not establish left-side timing.

## Rear plate lights sharing a stop assembly (#957, confirmed static)

The stock SecondaryLights part name `taillightCHMSL` covers more than
the high stop. On CAD_ATSV_16, `lights_smooth_CH1_custom_br` and
`Chrome` use controller 0. In the same mesh `Chrome_platelight` uses
13. All three use `lighting_ch1normlite_ch1mask` with [9].w enabled.
The shader above multiplies the masked RGB by HeadlightAmount for 13
and BrakeLightAmount for 0. Neither the assembly name nor 13 by itself
identifies a plate lamp. The CRX's labelled side marker brake surfaces
also use 13.

Compare each candidate to its own stock LOD1 Plate model, before DSF
placement. Metres in decoded FH4 coordinates, positive y up. The normals
are triangle-area weighted, split by side for the two flanking pairs.

| Car | Light surface | Plate base | Direction |
| --- | --- | --- | --- |
| AH_Sprite_58 | `platelight`, y 0.346..0.348 | top 0.297 | y -0.942 |
| CAD_ATSV_16 | `Chrome_platelight`, y 0.712..0.715 | top 0.687 | y -0.940 |
| LAM_Jarama_76 | `light`, abs(x) 0.163..0.183, y 0.422..0.525 | half width 0.137, y 0.412..0.548 | inward 0.366 |
| CIT_DS23_75 | `Plate_light`, abs(x) 0.304..0.312, y 0.288..0.369 | half width 0.260, y 0.269..0.377 | inward 0.770 |

In the first three assemblies the generic stop fallback overrides
the plate function. In the last, the sided taillights' explicit
`plate_light` default selects white_brake. Keep the plate surfaces as
non-emitting trim like disc numplate (plates.md). Of 2,179 vanilla
UPVH lights on 150 cars, 1,124 are behind z = 0. The only rear white
or xenon lights are 257 reverse and 10 siren entries. None is a rear
headlight or white brake. Keep the Bel Airs' separate PlatelightUS
glass path out of this rule. Its index is 0 on a different shader.

Across 759 stock scenes, 179 SecondaryLights draws use lighting index
13. Require the exact active shader above, the centre assembly or an
explicit plate_light in a sided taillight, and retain existing labelled
functions first. This changes 19 draws (392 triangles). In the packed
Cadillac, look at the underside above the plate from 1.2 m behind and
0.36 m below, FOV 28 degrees at 512 by 244. The 564 brake-responsive
pixels in the changed region disappear. The 198 actual centre stop
triangles switch from combined type 24 to brake-only type 2. From
straight behind the brake image is identical and running loses the
1,000 centre stop pixels. See `out/plate13/{source,platepos,vanilla,
scope,packed,packed2,views,more}.log`.

## Controller enum table, exterior housings and CarScene typos (#926, confirmed static & runtime)

`ForzaHorizon4.exe` stores the 64-entry light-controller enum table at VA
`0x145501640` (file offset `0x54ffe40`). Key entries extending the table
above:

| Scalar index | Enum name (`ForzaHorizon4.exe` VA `0x145501640`) | Mapping / status |
| ---: | --- | --- |
| 1 | `Offset_ReverseLightAmount` | `reverse_light` on `SecondaryLights`, `BumperR` and `Platform` |
| 18 | `Offset_FogLightAmount` | `fogwhite` on `PrimaryLights`, `fogred` on `SecondaryLights` (same `Fog` input as `48`) |
| 20, 21 | `Offset_RightTurnLightAmount`, `Offset_LeftTurnLightAmount` | `indicator_right` / `indicator_left` on sided light groups, exterior attachments (`BumperF`, `Fenders`, `Doors`, `Platform`), and `Platform` `glm_ch1_illuminatingglass` (`CHE_Corvette_53`) |
| 37 | `Offset_HighBeamSepAmount` | `oldhead` on `PrimaryLights` |
| 38 | `Offset_DayTimeRLAmountDay` | `drlwhite` on `PrimaryLights` |
| 67, 68 | `Offset_SidelightIndicatorLeft`, `Offset_SidelightIndicatorRight` | `slinlorange` / `slinrorange` (`DRL_IND`) on exterior attachments |
| 70 | `Offset_Null` | No XML rule; evaluates to 0 in FH4; never identifies a turn by itself |

### Derived rules

* **CarScene secondary-light typos**: across all 759 stock player scenes,
  only `LOT_ExigeS_12` (`SecondayLights`) and `FER_F40Competizione_89`
  (`Secondaryights`) misspell `SecondaryLights`. Normalising both in
  `PART_TYPES` restores their rear tail, brake, reverse, fog and cover
  assignments.
* **Additional active controller slots and singular `bulb` parts**:
  `SecondaryLights` index `18` (`FogLightAmount`) shares the `Fog` input
  with `48` (`fogred`); `PrimaryLights` indices `37` (`HighBeamSepAmount`)
  and `38` (`DayTimeRLAmountDay`) map to `oldhead` and `drlwhite`.
  Relaxing `"bulbs"` to `"bulb"` on `gls_ch1glossopacityemissive` and
  `SIDED` recovers singular bulb meshes such as `headlightllightbulb`
  (`BMW_2002Turbo_73`) and `foglightbulbl` (`CHE_CorvetteZR1_09`).
* **Exterior turn and reverse housings**: stock `BumperF`, `Fenders`,
  `Doors` and `Platform` carry dedicated turn emitters on controllers
  `20`/`21` (`indicator_right`/`indicator_left`) and `67`/`68`
  (`slinlorange`/`slinrorange`). Require an anchored exterior lamp stem
  and matching side suffix
  (`(?:(?:bumperf|fenders|body)?sidemarker(?:custom)?|wingmirror)([lr])(?:bulbs?\d*)?$`),
  which rejects unsided nouns ending in `l`/`r` and artist-swapped fenders
  such as `DOD_ChargerRT_69`. Stock `BumperR` and `Platform` carry active
  `ReverseLightAmount` (`1`) emitters (`reverse_light`). On `CHE_Corvette_53`,
  `Platform` `glassbodysidemarkerl`/`r` use `glm_ch1_illuminatingglass`
  with active scalar emission (`[10].w=True`, `[10].z=False`, `[7].w>0`,
  `[8].x>0`, `[1].rgb>0`) on indices `21`/`20`.

### Roster replay and paired verification (759 player scenes vs `52b9eab6`)

Replaying all 759 stock player scenes on exterior draws (including the
passive unmasked sidemarker glass covers in `fh4-lenses.md`) changes
7,092 draws on 494 cars: 1,145 emitter draws, 116 light-group lens draws
and 5,831 exterior sidemarker lens draws. Every LOD-1 exterior turn
triangle has strictly negative X on left and positive X on right (0
violations); every LOD-1 exterior reverse triangle lies behind `z = 0`
(0 violations); 0 masked sidemarker covers exist.

| Function on at least one source mesh | Before (`52b9eab6`) | After |
| --- | ---: | ---: |
| Head | 758 | 758 |
| Tail | 748 | 750 |
| Reverse | 531 | 591 |
| Indicator | 345 | 348 |
| DRL + indicator (`slinlorange`/`slinrorange`) | 0 | 3 |
| Both indicator sides (L and R) | 325 | 331 |
| All four (head, tail, reverse, indicator/DRL+ind) | 284 | 312 |
| Fog | 172 | 220 |
| Position | 229 | 230 |
| Passive lens | 745 | 748 |

Paired builds against `52b9eab6` (`out/verify/before` vs `out/verify/after1`
and `after2`, all 18 packages passing validation and archive lint):

| Car | `vehc_digest` | Lamps before -> after | Missing functions before -> after |
| --- | --- | ---: | --- |
| `LOT_ExigeS_12` | changed | 4 -> 11 | `['indicator', 'reverse', 'tail']` -> `['indicator']` |
| `FER_F40Competizione_89` | changed | 2 -> 6 | `['indicator', 'reverse', 'tail']` -> `['indicator']` |
| `ALF_4C_14` | changed | 5 -> 6 | `['indicator', 'reverse']` -> `['indicator']` |
| `SUB_WRXSTi_08` | changed | 9 -> 11 | `['indicator']` -> `[]` |
| `PON_TransAm_73` | changed | 6 -> 8 | `['indicator']` -> `['indicator']` (+ `drl_ind` L/R) |
| `CHE_Corvette_53` | changed | 4 -> 6 | `['indicator', 'reverse']` -> `['reverse']` |
| `MIT_EclipseGSX_95` | changed | 10 -> 12 | `['reverse']` -> `[]` |
| `HON_S2000_03` (control) | identical | 7 -> 7 | unchanged |
| `VW_94_IDR_18` (control) | identical | 2 -> 2 | unchanged |

On `FER_F40Competizione_89`, the emitters and UPVH lamp slots are restored
while its outer `glassltl`/`glassrtl` covers use `glm_ch1_illuminatingglass_ch1mask`
with nonzero emission and remain on the open active-emitting-glass path.

### Headless VM runtime verification (`confirmed runtime`)

Merged 5-car archives (`LOT_ExigeS_12`, `ALF_4C_14`, `SUB_WRXSTi_08`,
`PON_TransAm_73`, `CHE_Corvette_53` on spool IDs 1..5, all 10 archive lints
passing) run via `run-series.ps1 -Vm -Asi out\asi\dsfcars.asi -Lights
-ProbeIds '1,2,3,4,5' -Palette 0 -ShotSeconds 3 -WaitSeconds 600`:

* Before: `vm1-20261225-161055` (`stage=finished`, `crashed=False`)
* After: `vm1-20261225-162148` (`stage=finished`, `crashed=False`)

In-game captures confirm:
* `LOT_ExigeS_12` (phases `12b`, `13b`, `15b`): restored red LED tail rings,
  centre high-mounted stop bar, transparent red covers, and white reverse rings.
* `ALF_4C_14` (`10b`, `15b`, `n3reverse`): opaque lower bumper slabs become
  transmissive lenses and the right rear bumper reverse lamp illuminates white
  in reverse gear (`n3reverse`).
* `PON_TransAm_73` (facing copy, `12b`, `16b`, `17b`): both lower front bumper
  `slinlorange`/`slinrorange` lamps glow in running (`12b`), and only the
  commanded left (`16b`) or right (`17b`) side illuminates on indicators.
* `CHE_Corvette_53` (facing copy, `10b`, `16a`, `17b`): lower front platform
  turn glass responds on the commanded side alone.

### Remaining open items for `#926`

* **Active emitting rear/front glass (`R5`, PR 3)** (`glm_ch1_illuminatingglass*`
  and `gls_ch1glossopacityemissive` on `glass*`/`lens*` covers with nonzero
  emission, e.g. `ALF_GTA_65`, `ALF_4C_14`, `FER_F40Competizione_89`,
  `ASC_KZ1R_12`, Woody, Commodore, Hornet; plus `AUD_RS5_11` `lenslhl/rhl`
  `hl_hb` on `lighting_ch1normlite_ch1mask_wrad`): requires an independent
  transmissive + emissive cover pass and runtime FH4 blend/constant capture.
* **Unbound `Offset_Null` (70) turn-signal ceiling (confirmed static,
  reconciled post-PR-2)**: after PR 2, `401` of `759` stock player cars lack
  an indicator assignment (`0` bind an active `20`/`21` turn controller in
  `423718142`, `1227912096` or same-GUID `2019041490`). Of those `401` cars,
  `399` have no `20`/`21` binding anywhere on exterior lamp/attachment draws
  (`318` bind `70` [`Offset_Null`] on at least one exterior draw, `316` on
  `LIGHTING`/`EMISSIVE`/`GLASS_EMISSIVE_SHADERS`/`GLASS_TURN_SHADERS`; the
  remaining `81` include pure track cars such as `VW_94_IDR_18`), and `2`
  have `20`/`21` only with `EMISSIVE_ENABLED=False` (`MIN_CooperS_65` on
  live `1227912096` `lighting_ch1normlitertint`, and `BEN_ContinentalSS_17` on
  same-GUID `2019041490` `m_ch2normglossalphaemissive` 3-channel branch).
  Example ceiling cars: `MAZ_RX7_90` (`68` draws at `70`, `0` at `20`/`21`),
  `SUB_Impreza22b_98` (`48` draws at `70`, `0` at `20`/`21`),
  `JAG_IPACE_18` (`14` draws at `70`, `0` at `20`/`21`),
  `CHE_BelAir_57` (`2` draws at `70`, `0` at `20`/`21`), and
  `VW_94_IDR_18` (`0` draws at `70`, `0` at `20`/`21`).
  Because `Offset_Null` (`70`) evaluates to `0` in FH4 and cannot identify
  a turn or side on its own, these cars cannot receive turn signals without
  inventing data outside Forza.
* **Mask-gated light-bucket and 3-channel shaders**
  (`ch1`/`ch3_nonmetallightbuckets`, `m_ch2normglossalphaemissive` 3-channel
  branch with `EMISSIVE_ENABLED=False`): black plastic bezels also set
  `EMISSIVE_ENABLED=True` on `nonmetallightbuckets`, and all 3-channel
  `m_ch2normglossalphaemissive` draws share default `(32, 69, 0)` indices,
  so both require illumination mask texture decoding before binding.

## Controller precedence, non-bulb emissive glass and LEGO `69` (#926 PR 1, confirmed static)

### Shader disassembly (`Shaders.zip`, `CarLightScenario.pc.pso`)

Disassembling both `gls_ch1glossopacityemissive` and its LEGO variant with
`d3dcompiler_47.dll` and parsing each shaderbin's `CBMP` table confirms
identical emission gating across the same six parameter hashes:

| Shader | CBMP offset | `2614023278` (colour) | `1866843633`, `325377669` (gains) | `1227912096` (offset) | `4285001346` (RGB map) | `200487307` (enable) |
| --- | ---: | --- | --- | --- | --- | --- |
| `gls_ch1glossopacityemissive` | `0x766` (29) | `[1].rgb` | `[8].w`, `[9].x` | `[10].x` | `[12].y` | `[12].z` |
| `gls_ch1glossopacityemissive_lego` | `0xa1a` (26) | `[1].rgb` | `[8].z`, `[8].w` | `[9].x` | `[10].w` | `[11].x` |

In `gls_ch1glossopacityemissiveCarLightScenario.pc.pso` (lines 1184–1195;
and equivalently lines 1113–1126 of `gls_ch1glossopacityemissive_legoCarLightScenario.pc.pso`):

```text
mul r5.xy, v0.xyxx, CB0[0][5].xyxx
sample r5.xyz, r5.xyxx, T10[22].xyzw, S1[1]
if_z r9.y                  ; 4285001346 == False (scalar emission branch)
  mul r5.xyz, r5.xxxx, CB0[0][1].xyzx   ; 2614023278
endif
if_nz r9.z                 ; 200487307 == True
  ushr r0.w, CB0[0][10].x, l(2)         ; 1227912096
  and r6.w, l(3), CB0[0][10].x
  dp4 r0.w, CB3[4][r0.w + 0].xyzw, icb[r6.w + 0].xyzw
  mul r5.xyz, r0.wwww, r5.xyzx
  mul r0.w, CB0[0][8].w, CB0[0][9].x    ; 1866843633 * 325377669
  mul r5.xyz, r0.wwww, r5.xyzx
```

When `200487307` is `True`, both gains are positive, and either
`4285001346` is `True` (RGB texture emission) or `4285001346` is `False`
with nonzero `2614023278` RGB, the shader emits through controller
`1227912096`. Conversely, a black `(0, 0, 0)` colour on the scalar branch
produces identically zero emission regardless of part name.

### Derived rules (`R1a`, `R1b`, `R2`, `R3`)

* **`R1a` front controller precedence (`fh4.py`)**: confirmed-static
  `drlwhite` (`15`/`38`) and `fogwhite` (`18`) controllers take precedence
  over the generic `PrimaryLights` `part.startswith("headlight")` /
  `headlightlbulbs` / `headlightrbulbs` fallback, while explicit material
  labels (`turn`, `_custom_headhigh`, `"head"` in `headlight*` material
  names such as `lights_smooth_CH1_HIGHhead` and `headlightLivery_Emmisive`,
  `gls_sealedbeam_014`, and `EMITTERS["drl"]`) remain intact.
* **`R1b` rear controller precedence (`fh4.py`)**: confirmed-static
  `reverse_light` (`1`) and `fogred` (`18`/`48`) controllers take precedence
  over the generic `SecondaryLights` `part == "taillightchmsl"` fallback and
  the generic `"tail"` -> `"drlred"` fallback (joining existing
  `taillightst`/`taillight2S`), while explicit `brake`, `reverse`, and
  `turn` labels remain intact.
* **`R2` non-bulb `gls_ch1glossopacityemissive` (`fh4_lamps.py`)**: drop
  the `"bulb" not in part` restriction while keeping passive cover and
  damage parts excluded (`part.startswith(("glass", "lens", "damage"))` or
  `part.endswith(("glass", "covers"))`) and requiring `_glass_emissive_active`
  (positive gains `1866843633`, `325377669`, `EMISSIVE_ENABLED=True`, and
  nonzero `2614023278` RGB on the scalar branch `4285001346=False`, or
  `4285001346=True`). Because `emitter_role` runs before `ROLES.get(name)`,
  active emitters on `POR_718CaymanGTS_18` (`taillightl/r` `gls_windsheild`
  at `1` and `blackGlass` at `0`) resolve to `reverse_light` and `tail_light`
  without per-car exceptions. Enforcing the same zero-emission proof on
  `"bulb"` parts also removes `46` unique (`137` LOD) false-positive black
  `(0, 0, 0)` bulb draws across `25` cars (e.g. `unlit`,
  `unl_incandescent_1`, and `MER_190E_90` `gls_lightbulb_c`).
* **`R3` LEGO `gls_ch1glossopacityemissive_lego` (`fh4_lamps.py`)**:
  enable `gls_ch1glossopacityemissive_lego` under the identical
  `_glass_emissive_active` and non-cover checks, recovering `LEG_Senna_19`
  `SecondaryLights/taillightl` (`gls_colored`, controller `69` -> `taillight2S`)
  while leaving LEGO outer `glass*` covers on `labelled_lamp`.

### 759-car roster replay (`0b01478e` -> PR 1)

Replaying all 759 stock player scenes across exterior `PrimaryLights`,
`SecondaryLights`, `BumperF`, `BumperR`, `Fenders`, `Doors`, and `Platform`
draws changes `2,738` draws (`758` unique `(car, kind, part, mat, shader)`
entries) on `268` cars: `112` cars via `R1a`, `6` via `R1b`, `172` via `R2`
non-bulb emitters, `25` via `R2` black-bulb rejections, and `1` (`LEG_Senna_19`)
via `R3`. Passive-lens conflicts: `0`.

| Function on at least one source mesh | Before (`0b01478e`) | After | Delta |
| --- | ---: | ---: | ---: |
| Head | 758 | 756 | -2 (`ALF_4C_14`, `AUD_RS5_11`*) |
| Tail | 750 | 753 | +3 (`ALF_GTA_65`, `HOL_530_MalooFD_16`, `LEG_Senna_19`) |
| Reverse | 591 | 595 | +4 (`BMW_Z4_19`, `JEE_Wrangler_12`, `POR_718CaymanGTS_18`, `QDA_VTech_77`) |
| Indicator | 350 | 352 | +2 (`AST_Vanquish_13`, `SHE_Cobra427_65`) |
| Both indicator sides (L and R) | 331 | 333 | +2 |
| DRL + indicator (`slinlorange`/`slinrorange`) | 3 | 3 | 0 |
| All four (head, tail, reverse, indicator) | 312 | 313 | +1 (+2 `ALF_GTA_65`, `AST_Vanquish_13`; -1 `AUD_RS5_11`*) |
| Fog | 220 | 223 | +3 (+4 `AST_One77_10`, `FER_512S_70`, `JAG_FTypeProject7_16`, `NIS_370Z_10`; -1 `MER_190E_90` black bulb) |
| Position (DRL) | 230 | 301 | +71 (0 lost) |
| Passive lens | 748 | 748 | 0 (0 conflicts) |

\*On `ALF_4C_14` (`headlightl/r` `lbk_ch1_reflectMap_006`, controller `15` =
`DayTimeRLAmount`) and `AUD_RS5_11` (`headlightl/r` `fog`, controller `18` =
`FogLightAmount`), `0b01478e` only reported `head` because the generic
`headlight*` fallback misclassified their DRL/fog buckets as `oldhead`; their
actual `71` (`HighHeadLightAmount`) headlamps live inside `lenslhl`/`lensrhl`
(`gls_projector_002` on `ALF_4C_14`, `hl_hb` on `AUD_RS5_11`) awaiting PR 3
(`R5`).

### Paired 6-car build, lint and offline render verification

Paired builds (`out/verify-926/{before,after}`, merged archives at
`out/verify-926/merged/{before,after}/dngvehicles.sp`, all 12 spools passing
`port_car.run_lint` with `0` problems):

| Car | Spool | `vehc_digest` | Lamps before -> after | Missing functions before -> after | Offline `car_render.DARK` responding px |
| --- | ---: | --- | ---: | --- | --- |
| `ALF_GTA_65` | 1 | changed | 7 -> 9 | `['tail']` -> `[]` | 0 -> 0 (outer `glassltl/rtl` awaits R5) |
| `POR_718CaymanGTS_18` | 2 | changed | 7 -> 9 | `['indicator', 'reverse']` -> `['indicator']` | mask 32: 0 -> 20 |
| `LEG_Senna_19` | 3 | changed | 2 -> 4 | `['indicator', 'reverse', 'tail']` -> `['indicator', 'reverse']` | mask 6: 0 -> 2,088 |
| `BMW_Z4_19` | 4 | changed | 10 -> 10 | `['indicator', 'reverse']` -> `['indicator']` | mask 32: 0 -> 20 |
| `ACU_NSX_16` | 5 | changed | 7 -> 9 | `['indicator']` -> `['indicator']` (+ `position`) | mask 4: 358 -> 142 (DRL blade isolated from headlights) |
| `MAZ_MX5_16` (control) | 6 | identical | 13 -> 13 | `[]` -> `[]` | front/rear `max_pixel_diff = 0` |

### Headless VM runtime verification (`confirmed runtime`)

Run `.\tools\wsb\run-series.ps1 -Vm -VmId 2 -Asi out\asi\dsfcars.asi -Lights -ProbeIds '1,2,3,4,5' -Palette 0 -ShotSeconds 3 -WaitSeconds 600` on `out/verify-926/merged/{before,after}/dngvehicles.sp`:

* Before (`0b01478e`): `vm2-20261226-131100` (`stage=finished`, `crashed=False`)
* After (PR 1): `vm2-20261226-132427` (`stage=finished`, `crashed=False`)

In-game captures confirm:
* `LEG_Senna_19` (`13b` dark brake): previously dead grey rear brick bars now illuminate bright red under brake/running (both bars lit on the undamaged rear copy; the player car's left rear bar also shattered cleanly from a spawn traffic tap, confirming breakage linkage).
* `POR_718CaymanGTS_18` (`n3reverse` night reverse): white reverse strips inside both left and right taillights (`gls_windsheild`, controller `1`) now illuminate and cast white reverse light behind the car.
* `BMW_Z4_19` (`n3reverse` night reverse): the centre lower diffuser lamp (`taillightchmsl`, controller `1`) now illuminates white in reverse gear instead of behaving as a stop lamp.
* `ACU_NSX_16` (`12b` dark running vs `11b` dark headlights on the facing copy): only the lower DRL blade (`15` -> `drlwhite`) illuminates in running (`12b`), while the six Jewel-Eye main headlamp pods light independently in headlights (`11b`).

## Same-GUID `2019041490` turn controllers and passive patterned sidemarker glass (#926 PR 2, confirmed static & runtime)

### CBMP GUID identity & shader disassembly (`Shaders.zip`)

Inspecting all `.shaderbin` `CBMP` tables in `media/_library/Shaders.zip`
confirms that hash `2019041490` never appears as a CBMP hash itself (`0/49`
lamp shaderbins). Instead, across all `759` FH4 stock player scenes, all
`3,378` exterior draws carrying parameter `2019041490` store it as a `type == 4`
uint32 in child `MaterialInstance` `MTPR` blobs with the **exact same 16-byte
GUID** as `EMISSIVE_OFFSET` (`1227912096`) in the shader's `CBMP` table
(`3,378/3,378` match `1227912096`, `0` match `423718142`):

| Shader | CBMP `1227912096` reg | Shared 16-byte GUID | `200487307` (enable) | `2614023278` (colour) | `1866843633`, `325377669` (gains) |
| --- | --- | --- | --- | --- | --- |
| `m_ch2normglossalphaemissive` | `[12].x` | `3516e70c236a71439a087080b12fae74` | `[14].y` | `[3].rgb` | `[9].w`, `[10].x` |
| `gls_ch1glossopacityemissive` | `[10].x` | `099da0c6c12e1b46986179f5815ad1ec` | `[12].z` | `[1].rgb` | `[8].w`, `[9].x` |
| `glm_ch1_illuminatingglass` | `[9].x` | `f6ea70beeed40a48aca877c0da5f4f10` | `[10].w` | `[1].rgb` | `[7].w`, `[8].x` |

In `m_ch2normglossalphaemissiveCarLightScenario.pc.pso` (lines 824–832):

```text
if_nz r8.y                                    ; 200487307 == True
  mul r3.w, CB0[0][9].w, CB0[0][10].x         ; 1866843633 * 325377669
  sample r4.w, r6.yzyy, T9[19].yzwx, S1[1]
  mul r7.yzw, r4.wwww, CB0[0][3].xxyz         ; 2614023278
  ushr r4.w, CB0[0][12].x, l(2)               ; 1227912096
  and r5.w, l(3), CB0[0][12].x
  dp4 r4.w, CB3[4][r4.w + 0].xyzw, icb[r5.w + 0].xyzw
  mul r7.yzw, r4.wwww, r7.yyzw
  mul r7.yzw, r3.wwww, r7.yyzw
```

When FH4 silenced exterior side-repeater/sidemarker indicators by writing `70`
(`Offset_Null`) into `1227912096`, the original authored turn controller
(`20` = `RightTurnLightAmount`, `21` = `LeftTurnLightAmount`) remained in the
same-GUID `2019041490` entry.

### Derived rules (`R4a`, `R4b`)

* **`R4a` Same-GUID `2019041490` turn controllers (`fh4_lamps.py`)**:
  unpack `type == 4` for `EMISSIVE_OFFSET_ALT = 2019041490` in `bind(ns)`.
  On verified exterior turn assemblies (`EXTERIOR_TURN_KINDS` and
  `GLASS_TURN_PARTS`), when live `EMISSIVE_OFFSET` (`1227912096`) is `70`
  (`Offset_Null`), `EMISSIVE_OFFSET_ALT` is in `(20, 21)` with the **exact same
  16-byte `guid`**, `EMISSIVE_ENABLED` is `True`, and scalar/glass emission is
  strictly positive (matching `_glass_turn`, `_glass_emissive_active`, and
  lines 824–832 of `m_ch2normglossalphaemissiveCarLightScenario.pc.pso`),
  resolve the turn controller with strict side-suffix agreement (`21 -> l`,
  `20 -> r`). Extend `EXTERIOR_SIDE` to match `wingmirrorsidemarker[lr]`
  (`HON_CivicTypeR_07`, `CAD_XTSLimo_13`; `0` live-controller draws affected
  across all `759` cars) and add `("fenders", "glassbumperfsidemarkerl/r")`
  to `GLASS_TURN_PARTS` (`BMW_850CSi_96`). Artist-swapped bulbs
  (`BMW_MCoupe_02` `bumperfsidemarkerl/rbulbs`), `EMISSIVE_ENABLED=False`
  3-channel materials (`BEN_ContinentalSS_17`, `HOL_HSVGTS_11`,
  `HON_CivicTypeR_07` `BumperR` bucket), black bulbs (`HON_CivicTypeR_07`
  `BumperR` `(0, 0, 0)`), unsided `fenders` (`AST_DBS_09`), and passive
  `gls_ch1glossopacityemissive` covers (`VW_GTIVR6_98`) all fail closed.
* **`R4b` Passive patterned sidemarker glass (`fh4.py`)**:
  extend `passive_pattern_lens()` from `lamp_cover(kind, part)` to
  `lamp_cover(kind, part) or sidemarker_cover(kind, part)` while keeping both
  switches (`PATTERN_MASK_ENABLED`, `EMISSIVE_ENABLED`) explicitly `False` and
  `PATTERN_TINT` present. This converts opaque `dsf_trim_art` patterned
  sidemarker covers (including `BMW_M5E39_03` `Fenders/glassfenderssidemarkerl`,
  which directly sits over `R4a`'s newly bound fender repeaters) to
  `detail_glass_fh4` without touching `Sheets.plan` or `ROLES` overrides.

### 759-car roster replay (`81856feb` -> PR 2)

Replaying all `759` stock player scenes across exterior `PrimaryLights`,
`SecondaryLights`, `BumperF`, `BumperR`, `Fenders`, `Doors`, and `Platform`
draws changes `189` draws across `20` cars (`0` draws on any other exterior
part kind):

* **`R4a`**: `122` draws on `10` cars — `6` newly unlocked L&R indicator cars
  (`BMW_850CSi_96`, `BMW_M5E39_03`, `CIT_DS3Racing_11`, `HON_CivicTypeR_07`,
  `MAZ_RX3_73`, `TOY_2000GT_69`, all `6` also entering "All four") plus `4`
  cars that already had indicators gaining exterior side repeaters
  (`BMW_MCoupe_02`, `CAD_XTSLimo_13`, `MIT_GTO_97`, `REN_Clio_03`). Every
  changed triangle has strictly positive FH4 X on `l` (`21`) and strictly
  negative FH4 X on `r` (`20`) (`0` side violations).
* **`R4b`**: `67` opaque `dsf_trim_art` draws (`render_pass == 0x3c`) on `12`
  cars (`BMW_M5E39_03`, `CHE_CorvetteZR1_70`, `HOL_HSVGTSR_96`,
  `HOL_MonaroGTS_73`, `HOL_SandmanHQ_74`, `JEE_Cherokee_14`,
  `JEE_Trackhawk_18`, `MCL_720S_18`, `MCL_720S_RETAIL_18`, `MCL_F1_93`,
  `MIT_GTO_97`, `VW_GolfGTi16vMk2_92`). Regressions: `0`; passive-lens
  conflicts: `0`.

| Function on at least one source mesh | Before (`81856feb`) | After (PR 2) | Delta |
| --- | ---: | ---: | ---: |
| Head | 756 | 756 | 0 |
| Tail | 753 | 753 | 0 |
| Reverse | 595 | 595 | 0 |
| Indicator (any indicator / DRL+ind) | 352 | 358 | +6 |
| Both indicator sides (L and R) | 333 | 339 | +6 |
| DRL + indicator (`slinlorange`/`slinrorange`) | 3 | 3 | 0 |
| All four (head, tail, reverse, indicator) | 313 | 319 | +6 |
| Fog | 223 | 223 | 0 |
| Position (DRL) | 301 | 301 | 0 |
| Passive lens | 748 | 748 | 0 (0 conflicts) |

### Paired 6-car build, lint and offline render verification

Paired host-free builds (`out/verify-926-pr2/{before,after}`, merged archives
at `out/verify-926-pr2/merged/{before,after}/dngvehicles.sp`, all `12` spools
passing `port_car.run_lint` with `0` problems):

| Car | Spool | `vehc_digest` | Lamps before -> after | Missing functions before -> after | Offline `car_render.DARK` indicator px (L / R) |
| --- | ---: | --- | --- | --- | --- |
| `BMW_M5E39_03` | 1 | changed | 9 -> 11 | `['indicator']` -> `[]` | side: 0 -> 17 (L), 0 -> 16 (R); R4b clear glass |
| `HON_CivicTypeR_07` | 2 | changed | 13 -> 15 | `['indicator']` -> `[]` | front3q: 0 -> 47 (L), 0 -> 47 (R) |
| `TOY_2000GT_69` | 3 | changed | 10 -> 14 | `['indicator']` -> `[]` | front3q: 0 -> 243 (L), 0 -> 243 (R) |
| `BMW_850CSi_96` | 4 | changed | 11 -> 13 | `['indicator']` -> `[]` | front3q: 0 -> 235 (L), 0 -> 235 (R) |
| `CIT_DS3Racing_11` | 5 | changed | 11 -> 13 | `['indicator']` -> `[]` | front3q: 0 -> 1 (L), 0 -> 1 (R) (tiny bulb) |
| `MAZ_MX5_16` (control) | 6 | identical | 13 -> 13 | `[]` -> `[]` | front/rear `max_pixel_diff = 0`; side 7 -> 7 |

### Headless VM runtime verification (`confirmed runtime`)

Run `.\tools\wsb\run-series.ps1 -Vm -Asi out\asi\dsfcars.asi -Lights -ProbeIds '1,2,3,4,5' -Palette 0 -ShotSeconds 3 -WaitSeconds 600` on `out/verify-926-pr2/merged/{before,after}/dngvehicles.sp`:

* Before (`81856feb`): `vm1-20261226-155005` (`stage=finished`, `crashed=False`)
* After (PR 2): `vm1-20261226-160229` (`stage=finished`, `crashed=False`)

In-game captures confirm:
* `TOY_2000GT_69` (facing copy, `16a`, `17b`, `18b`): lower front platform turn
  markers remain dark before and illuminate strictly on the commanded left
  (`16a`), right (`17b`), or both (`18b`) sides after.
* `BMW_850CSi_96` (facing copy, `16b`, `17b`, `18b`): front fender bumper
  `glassbumperfsidemarkerl/r` strips remain dark before and illuminate strictly
  on the commanded left (`16b`), right (`17b`), or both (`18b`) sides after.
* `HON_CivicTypeR_07` (facing copy, `16b`, `17b`, `18a`): wingmirror repeaters
  (`Doors/wingmirrorsidemarkerl/r`) remain dark before and illuminate strictly
  on the commanded left (`16b`), right (`17b`), or both (`18a`) sides after,
  while inactive `BumperR` surfaces remain dark.
* `BMW_M5E39_03`: `Fenders/glassfenderssidemarkerl` switches from opaque white
  trim to clear transmissive glass (`R4b`), allowing the newly bound
  `fenderssidemarkerl/r` repeaters (`R4a`) to illuminate cleanly through the
  lens on the commanded side.

## Explicit turns on Offset_Null (#926, confirmed static)

The controller enum at VA `0x145501640` identifies 70 as `Offset_Null`.
The [759-car audit](https://github.com/xob0t/driversf-forza/issues/926)
found no unused active turn controllers across indices 20–22, 40–45,
53–54, 56–59 and 61–68. The Mini Cooper S and Continental SS examples
with 20/21 have emission disabled. An explicit material label can still
identify a turn surface for DSF to switch. Amber alone cannot.

In `int_m_ch2normglossalphaemissive.shaderbin` the CBMP entries below
give the inputs to the indexed term in `CarLightScenario.pc.pso`.

| Parameter | CBMP file offset | Constant byte | Use |
| --- | ---: | ---: | --- |
| 200487307 | 0x994 | 152 | [9].z enables emission |
| 1227912096 | 0x8fa | 116 | [7].y indexes CB3[4] |
| 2614023278 | 0x808 | 48 | [3].rgb scalar-path colour |
| 1866843633 | 0x8b8 | 104 | [6].z gain |

Require the switch, at least one positive RGB component and positive
gain. The second glass multiplier 325377669 is absent. Limit this new
shader path to labelled turns at 70. The other shader gates stay in force.

Match a complete turn, indicator or signal token, including side and
bulb forms. The function can precede more tokens (`turn_gls_lightbulb`,
`turnsignal_left`, `turn_null`). Exclude the off variant. All eight
`lights_smooth_CH1_turn_off` draws on VAU_InsigniaVXR_10 stay trim.
Use the assembly for side. HON_CivicTypeR_15 has `LBK_LeftSignal` on
both headlights. The Elise has `hoodSideMarkerLBulbs` on Hood, and
GMC_Syclone_92 and MAZ_RX8R3_11 use bare `sidemarkerL/R` on Fenders.
Keep the existing centre-plane split for merged meshes.

### Stock replay and packages

Compare `role` with d12e7c03 on 602,388 selected exterior draws in 759
stock player scenes, counting each source mesh once across its active
LODs. Skip wheels, tyres, brakes, control arms, plates and interior
windows. Of 576 changed draws on 67 cars, 362 are primary or secondary
lights and 214 are exterior attachments. All 22,111 triangles agree
with the chosen sides in decoded coordinates (left X < 0, right X > 0),
including 87 merged draws split with `indicator_faces`. No disabled,
unlabelled, off or non-turn surfaces changed. Five already named draws
on CAD_Escalade_12 and MCL_F1GT_97 switch sides. Four `rightsignal`
draws on lol_6_t70_69 move from head to right indicator. The other
567 move from trim.

| Cars with a source assignment | Before | After |
| --- | ---: | ---: |
| Plain indicator | 356 | 377 |
| Including combined indicators | 358 | 379 |
| Both sides after splitting merged draws | 354 | 373 |
| Head, tail, reverse and any indicator | 319 | 338 |

Head, tail and reverse counts stay at 756, 753 and 595. The report
also counts `drl_ind` and `brake_ind` from `lights.TECHNIQUE_FUNCTION`.
OLD_442_69 and PON_TransAm_73 already had `slinlorange/slinrorange`.
Thus 23 more cars satisfy the reporting rule, including 21 with new
geometry assignments. Of those 21, 19 have both sides at LOD 1.
MER_AMGGTR_17 and MER_AMGGTR_RETAIL_17 supply only a right mirror at
LODs 2–4. Their close mirror materials use `ext_simplemetal`.

Build seven paired `fh4 fleet` packages with the full SQLite export.
All 14 pass lint. In `car_render.DARK`, compare masks 8 and 16 separately
against off at 600 × 294, FOV 36°. Aim at each after-report lamp position
from 0.16 m above, 1.1 m out along the car axis and 0.33 m out laterally
(0.65 m for mirrors). Count changed RGB pixels per side after display.

| Car and view | Lamps before → after | Responding pixels before → after |
| --- | ---: | --- |
| HON_CivicTypeR_15 front | 15 → 19 | 0 → 1,801 each, mirrors 0 → 0 |
| HON_NSXR_92 front | 8 → 10 | 0 → 7,089 each |
| LOT_Elise111S_05 rear | 10 → 14 | 0 → 1,342 each, front 0 → 0 |
| ALF_GTA_65 rear | 9 → 9 | 61 → 61 each |
| MER_AMGGTR_17 right mirror | 12 → 13 | 0 → 557 at full masks 4 and 8, 0 → 0 close |
| MAZ_MX5_16 rear | 13 → 13 | 2,244 → 2,244 each |
| OLD_442_69 | 8 → 8 | Identical drawn data, report corrected |

No opposite-side response. Twelve more right-side views at 420 × 206
find 4 and 6 responding pixels in two low front Elise views. The Civic
mirror stays dark. The Alfa rear slots gain 66 triangles each with no
measured increase in response. Visibility through the covers remains open.
The MX-5 and Oldsmobile drawn digests match. The stock comparison tool
looks for FH1/FM4 reference caches, unavailable for the Civic and AMG.
Use the packed DSF views for those comparisons. Offline evidence in
`out/926` includes `replay.log`, `plan.log`, `regions.log`, `lit.log`,
`angles.log` and `indicators.jpg`. No runtime test in this round.

## Reflector colour and illuminating glass (#1244 and #1243, confirmed static)

### Unlit reflectance

The PC `CarLightScenario.pc.pso` disassembly in
[#1244](https://github.com/xob0t/driversf-forza/issues/1244) separates
emission from normal-incidence reflectance (F0). On the eight `LIGHTING`
programs and the two rainlight variants, IsMetal (2560295535) zeroes
diffuse and selects CB0[0][1].rgb (2475239088) for F0. Reading
ColorColorParam (1472405926) instead gave the Giulia's reflector trim
(5, 5, 5). The F0 vector gives (179, 180, 180) in the sRGB sheet.
The flashing-lights shader uses the same vector unconditionally.

With the texture switch 259058124 off, use 237580586 for
`lighting_ch1normlitertint`. The two `lbk_ch1normal` programs multiply
it component by component by 2475239088 (CH1) or 530277512 (CH3).
Do the product in linear RGB before encoding. The emission colour
3272132913 does not enter that product. The reader keeps type 1 colours,
type 2 gloss (1610174055) and type 3 switches. The Forzavista and emblem
bindings respectively retain the two type 0 vectors. No missing values
for any of these six hashes in the selected draws carrying them.

Native backing and translucent lamp glass read the decoded scene sheet
as `LIGHTS_FH4`, like the existing FH4 lens filter. The disc reader keeps
`LIGHTS_RAW` and the Xenos PWL conversion. The shared swatch table keys
on RGB alone, so it cannot recover metalness or gloss per subsection.
The metallic `BackingSpec` still needs those inputs to remove diffuse
and ambient and set cube scale to 0.75 + 0.25 times gloss (#1244).

### Transmission and switching

In pass 0x3c, the illuminating-glass shaders blend ONE, SRC1_COLOR.
The second target multiplies the background by the two Fresnel
transmission factors, (1 - opacity) and tint. The first adds reflection
and the masked emission term, which includes both gains, the controller
and CB2[3][1141].z. See the indexed multiply above and
[#1243](https://github.com/xob0t/driversf-forza/issues/1243).
An explicit disable, a nonpositive gain or black RGB on the scalar
branch makes the filter passive. So does Offset_Null (70 in the enum
at VA 0x145501640), subject to the same-GUID turn binding above.
Offset_MarkerLight (72) stays unresolved.

Check the filter after emitter bindings and before slot defaults, even
for `gls_clear`. Retain the [mask restrictions](fh4-lenses.md), including
the three-cell strip and the UV footprint check. In the first replay,
new inset candidates displaced 18 periodic draws on MAZ_Twerkstallion_92
and NIS_SkylineGTSR_87. Keep the original black-emission allocation if
the combined plan would lose a filter. Active inner surfaces use existing
DSF backing functions. Exclude glass/lens prefixes and glass/covers
suffixes from that new path. Active outer covers still need an additive
emitter alongside transmission.

### Stock replay and packed views

Against 5898dc41, enumerate stock exterior attachments of 759 player
scenes, skipping wheels, tyres, brakes, control arms, plates and interior
windows. Count each selected mesh once across its active exterior LODs.
Compare `swatch` and `role` after `Sheets.plan`. Counts include separate
LOD meshes and attachments outside the two light groups.

| Measurement | Before (draws / cars) | After (draws / cars) |
| --- | ---: | ---: |
| Reflector swatches changed to F0 | 0 | 44,902 / 755 |
| Of these, IsMetal true | 0 | 40,266 / 752 |
| Illuminating covers at 70 passing the zero-emission test | 903 / 53 | 5,072 / 227 |
| Of these, assigned to the passive filter | 519 / 39 | 3,214 / 185 |
| All passive illuminating-glass filters | 605 / 48 | 3,315 / 192 |
| Non-cover illuminating glass with a live controller and emitter role | 36 / 4 | 747 / 71 |

2,710 draws on 154 cars gain a passive filter, including 102 omitted
`gls_clear` draws. Five are black at index 0 on ALF_155_92 and ten at
69 on ALF_33Stradale_68. The other 2,695 use 70. No passive filter
from master is lost. 711 draws on 68 cars gain
an emitter, including a BumperR reverse on AST_One77_10. No outer cover
gains one. All 288 index-72 roles in the surveyed shader families stay
unchanged, including 54 illuminating-glass draws. Independently, the F0
rule changes 29 LBK/rtint swatches carrying that index on four cars.

Build paired `fh4 fleet` packages and compare physical exterior renders
with `car_render.DARK`. Count displayed RGB pixels differing from mask 0
in the same 1120 by 510 left rear crop, before downsampling. The camera
looks at the target from the listed offset in DSF metres.

| Car | Target | Eye offset | Horizontal FOV | Lua mask | Before | After |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| ALF_Giulia_16 | .622, .135, -2.085 | .34, .1, -1.05 | 34° | 4 | 0 | 52,492 |
| ALF_GTA_65 | .515, -.077, -1.936 | .17, .07, -.83 | 28° | 8 | 237 | 61,498 |
| HON_CivicTypeR_18 | .658, .222, -1.825 | .4, .12, -1.08 | 38° | 2 | 32,565 | 61,157 |
| FOR_MustangGT_18 | .62, .122, -2.11 | .29, .11, -1.04 | 34° | 2 | 105,242 | 105,242 |

The GTA remains dark under brake and reverse in this crop. The four
cars keep their lamp counts. The Civic's main tail assignments grow from
285 to 1,643 triangles per side. The FH1 BMW_M3E30_91 control's merged
archive and vehicle chunk are byte-identical. The disc reference for
the GTA flags bright front lamps (L* 5.6 to 51.3 against 26.7). It is
a different source model. The other three lack disc caches. Direct
packed comparisons cover all four. No runtime capture in this round.

### Named slots sharing a transmission mask

Sheet planning must validate every draw that can use a given path, tint
and minimum. Resolve windows, artwork, emitters and omitted backfaces
before testing passive glass in both passes. A fallback slot name cannot
establish whether a mesh has valid UVs. Validate the whole binding, then
preserve the black scalar filters and trim/omitted allocations when
adding named slots would evict them. This keeps 40 periodic draws on
LAM_DiabloGTR_99 and three inset masks (30 draws) on SUN_Tiger_67.

Replay all 759 scenes before and after this correction on 45d5e0cc.
ALF_33Stradale_68, FOR_HooniganF150_77 and MAS_MC12Corsa_06 gain 10,
10 and 5 named filters respectively. POR_CarreraGT_03 returns to the
master roles for 12 draws. Its two LOD1 `gls_ridgesch1_003` draws use
the same 256-square mask as ten inset `gls_red` draws, but U starts at
-10.1023 and spans 21.2801 repeats. A periodic border cannot fit in
one 256-square cell. The earlier PR build promoted both without checking
the ridged draws. Clamping them into the cell loses the source wrapping.

All 12 packages pass lint. The Diablo and Tiger drawn digests match.
In a 1000 by 460 left rear view of the Carrera GT, target (.677, .003,
-1.842), eye offset (.24, .09, -1.08), horizontal FOV 38°, the unchecked
build shows 16,349 brake and 7,801 left indicator pixels. Master and
the corrected build both show zero. Proper repeat support remains open
in #1243. See `out/lamps/review` for the replay and packed comparisons.

## Native FH4 lamp programs v5 (#1243, #1244)

### Confirmed-static material and blend rules

In the illuminating glass pass above, let D be the colour behind the
lens, T its RGB transmission and S the reflected plus emitted light.
D3D11 ONE, SRC1_COLOR writes S + T ? D. D3D9 can first write T ? D
with DESTCOLOR, ZERO and then add S with ONE, ONE. The two MODL draws
share the same stride-32 vertex and index ranges. The first uses
`FORZA_LensMultiply`. The second uses `FORZA_EmissiveLensReflect`
(0xF024A03A/B), adding mask ? glow ? decal alpha before fog attenuation.
Use the existing FH4 lens tint and Fresnel convention. The separate
controller supplies light and breakage through s9.z. Controller eligibility
uses the switches, gains, scalar colour and offsets above on glass/lens
prefixes and glass suffixes in the two light groups. This includes
`reverselightglass`. Passive filters still get only a shatter binding.

In `lighting_ch1normlite_ch1maskCarLightScenario.pc.pso` lines 110?118,
[9].x selects zero diffuse and [1].rgb for metal, or [0].rgb diffuse
and 0.04 F0 for dielectric. Lines 1228?1235 give the Karis/Lazarov
environment term. DXBC `exp` takes a base-two exponent. The two constants
printed as 1.041667 and 0.018229 are binary32 values 1.0416666269302368
and 0.01822916604578495 in the instruction stream.

```
ndv = saturate(dot(N, V))
r = gloss * (1.04166663, 0.475, 0.018229166, 0.25) + (0, 0, -0.015625, 0.75)
t = r.x * min(exp2(-9.28 * ndv), r.y) + r.z
Fibl = saturate(F0 * (r.w - t) + t)
```

`FORZA_FH4LampBacking` (0xF024A03C/D) multiplies this by the DSF
environment and adds diffuse ? (direct + ambient) only on dielectrics.
`g_v4FH4Backing.xy` holds the material's metal switch and gloss
(1610174055 or 1391041955). Resolve these by material cell bounds in
the current scene's Lights sheet. Equal F0 colours can have different
gloss. The 2048 ? 1024 rectangle used by cabin instruments is available
on the separate Lights copy. Neither the gauge sheet nor disc PWL
conversion changes. The new passes use the same DSF slot normalization,
run/brake interpolation and lamp defaults as the existing backing.
The offline path decodes those MARPs and evaluates the same terms on
undamaged models under the renderer's own lighting.

### Texture bindings and limits

The TXMP and CBMP pairs below are texture and tiling hashes. Sample at
unflipped UVs with periodic bilinear filtering, decoding sRGB before
interpolation. Encode the colour in sRGB and the product of the enabled
red-channel emission samples in linear alpha. A uniform cell uses alpha
one. Keep the earlier transmission mask minimum for active glass too.

| Input | Texture / tiling | Switch or use |
| --- | --- | --- |
| Glass T13, T12 or T10 and rtint T5 | 1156339763 / 763429556 | CH2 glass uses TEXCOORD1 |
| Glass T8 | 3714532035 / 2949269687 | 3589082118 |
| Lighting CH1 lite | 2408123936 / 694459652 | 2088924629 on normlite, simple takes T5.r on its scalar branch or T5.rgb with 3755275132 |
| Lighting CH2 lite | 3692254628 / 11282934 | 2088924629, TEXCOORD1 |
| Normlite CH1 mask | 70589296 / 734603102 | 145932671 |
| rtint T7 or LBK T8 | 1284940182 / 977636089 | 259058124 selects textured F0, apply LBK scales above |

A single atlas UV requires rasterizing CH2 into the CH1 domain. This
cannot preserve multiple CH2 samples at one CH1 position. Source domains
that exceed their cell lose resolution. The two AST_VantageGT12_16
headlight bulb draws span 152.586 ? 834.483 UV repeats and use the
uniform fallback even at one texel per repeat. LBK's view-dependent T9
projection and projected illumination terms still need their own inputs.
The single emission mask carries red intensity even on RGB bindings.
The optional FH4 runtime exposure scalar CB2[3][1141].z is unmeasured.

### Roster replay and packed model check

Using the stock selection above and planning the sheets before role
resolution, compare 759 player scenes against master. Count a selected
exterior mesh once across its active LODs, before UPVH allocation.
Both new shader families start at zero.

| v5 route | Meshes | Cars |
| --- | ---: | ---: |
| Emitting outer lens | 9,522 | 521 |
| Previously opaque dsf_trim_art | 4,071 | 248 |
| Reverse cover (1) | 953 | 110 |
| Combined running and brake cover (69) | 2,256 | 192 |
| PBR backing | 50,366 | 755 |
| Metallic | 48,222 | 755 |
| Inner illuminating glass | 879 | 86 |
| Offset 72, unchanged role | 774 | 66 |

In 1024 ? 480 physical rear views of paired fleet builds with 12 layers,
compare displayed RGB against DARK with mask zero. Camera targets and
offsets are DSF metres. The same five vehicle chunks retained their SHA-256
after rebasing from d1c9b5b6 to 61614324.

| Car and state | Target | Eye offset | FOV | Before | v5 |
| --- | --- | --- | ---: | ---: | ---: |
| FOR_MustangGT_18 reverse (32) | 0, -.365, -2.3 | .08, .03, -.92 | 30? | 2,377 | 41,339 |
| ALF_GTA_65 running (4) | .51, -.08, -1.95 | .17, .07, -.83 | 28? | 0 | 40,523 |
| ALF_GTA_65 braking (2) | .51, -.08, -1.95 | .17, .07, -.83 | 28? | 0 | 41,876 |
| ALF_GTA_65 reverse (32) | 0, -.32, -1.96 | .08, -.02, -.71 | 29? | 12 | 47,731 |

The Giulia and Civic retain running, brake and reverse responses. All four
FH4 packages validate with v5. The FH1 M3 E30 keeps only v4 for lamps,
with identical vehicle chunk, car.sp and images. The ZIPs match after
holding the builder string and member timestamps constant. No in-game
capture in this round.
