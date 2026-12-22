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

Keep the model's existing named functions on conflicts. For example the
Bond DB5's turn surface has index 69 and the Caterham's named reverse
also uses 69. A red running light previously mapped to a generic position
surface gets the DSF tail technique when the controller distinguishes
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
