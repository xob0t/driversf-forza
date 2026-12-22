# FH4 scene paint and solid wheels (#919)

## Attachment material flags (confirmed static)

The reference reader at d126767b, `scripts/carbin_importer.py` lines
1463–1485, skips two arrays in CarRenderModel11. All 59,658 stock
attachments with draw group bit 0 in the 759 player scenes on Steam
1.478.564.0 use version 16. Re-read this prefix after the original
reader, preserving its end position. After the version, path, 4×4 float
transform, u16 LOD mask, bone string, u16 bone index, single flag byte
and 32-bit draw groups, read two little-endian u32 counts, each followed
immediately by its entries.

1. Material overrides have a name and a length-prefixed material bundle.
   Leave those slots alone until their overrides can be applied.
2. The next entries have a length-prefixed name and a u32 mask. Match it
   to the complete material instance name, including the suffix after
   `|`. Zero differs from a missing entry.

Each of the 4,846 player finishes has the primary mask 29 in
`ManufacturerColors.bin` ([palette reader](fh4-native.md)). Its bits
are 1, 4, 8, 16. In the scene survey, counting stock visible attachments
outside InteriorWindows, ControlArm and Plate, explicit `carpaint` names
have 8,535, 1,181, 765 and 288 assignments to those bits respectively.
The assignments include 765 body models under 1, 706 hoods under 4,
681 wing mirrors under 8 and 274 wings under 16. These are counts of
attachments and include separate LOD models. Material names alone miss
the other instances assigned to the same primary paint.

For example, in `MER_190E_90.carbin` the name lengths start at 0x5846
and 0x612c for `carpaint|doorlf_a` and `black|doorlr_a`. Each name
ends immediately before `01 00 00 00`. Both instances use the same
standard paint inputs. The second slot previously went to static trim
because its short name is black. Its LOD0 door draw has 4,366 triangles.
Likewise `AST_DBS_09.carbin` at 0x8c1 gives `carpaint_interior` mask 1.
Use the existing selectable DSF body paint for these primary slots only
where they would otherwise use the trim sheet. Keep named special roles,
lamps, cabin, glass and non-primary assignments unchanged.

## Wheel paint source (confirmed static)

The DBS wheel's `hub` and `rim` name lengths start at 0x9e57 and
0x9e7e in the carbin. Their masks are both zero. The local database
does link Data_Car.StockWheelID to List_Wheels.ID, but the DBS, 190E,
RX-7 and MX-5 stock rows have empty ActualColor and WheelColor and
RGB 0. In the models, both DBS slots have an inherited
UniqueBaseColorColorParam of (0.26225069, 0.01161224, 0.00121411).
The sheet took that first matching colour even though the corresponding
shader switch was off.

In `media/_library/Shaders.zip`, read
`carpaint_standard/carpaint_standard.shaderbin` with the
[CBMP layout](fh4-lenses.md). D3DDisassemble on
`carpaint_standardCarLightScenario.pc.pso` gives the following bindings.

| Entry | Parameter | CB0[0] |
| --- | --- | --- |
| 0x676 | UniqueBaseColorColorParam | [0] |
| 0x68c | PaintColorGroupColorParam | [1] |
| 0x6a2 | PaintColorColorParam | [2] |
| 0x752 | 0x74226c85 | [9].x |
| 0x8b2 | UniqueBaseTextureSwitchBool | [14].x |
| 0x8c8 | ColorGroupSwitchBool | [14].y |
| 0x8f4 | CH1DiffuseTextureSwitchBool | [14].w |
| 0x90a | UniqueBaseColorSwitchBool | [15].x |

The shader selects the unique base in r6 and the paint input in r7.
After converting [14] and [15] to boolean masks in r5 and r4, the
relevant branches are

```text
if_nz r5.y
  mov r7.xyzw, CB0[0][1].xyzw
else
  mov r7.xyzw, CB0[0][2].xyzw
endif
if_nz r5.w
  mov r7.xyzw, r4.xyzw
  mov r1.w, r4.w
endif
...
if_z r4.x
  mul r6.xyz, r7.xyzx, CB0[0][9].xxxx
endif
```

For both binding paths require `carpaint_standard` and explicit false
on UniqueBaseColorSwitchBool, ColorGroupSwitchBool and
CH1DiffuseTextureSwitchBool. This discards the unique base and takes
the ordinary paint input from [2]. On unflagged wheels transfer that
linear RGB through the existing DSF sRGB swatch conversion. The scalar
[9].x only multiplies the FH4 diffuse branch. It is zero for the DBS
rim, but r7 remains in use in the reflective branch (assembly lines
297–298, 559 and 792). DSF handles lighting. This does not attempt to
reproduce the FH4 metallic response or other texture and group paths.

## Survey and prediction

In `out/fh4-swatch-research`, `flags.json` records scene masks and finish
groups. `actual.json` counts changed source slots once per car, model
path, material index, name and role across exterior LODs, using stock
draws with render pass 16, excluding wheel blur and following the same
paired and single-wheel model selection as [the axle importer](fh4-tyres.md).
The 759-car survey found

| Change | Slots | Cars |
| --- | ---: | ---: |
| Static trim to primary paint | 621 | 218 |
| Wheel paint colour | 2,337 | 667 |
| Either | 2,958 | 692 |

The trim slots formerly selected RGB (140,43,14). Wheel slots previously
selected (140,28,4) on 2,310 entries, (140,43,14) on 21 and (135,21,11)
on six. The enabled wheel inputs give 110 distinct RGBs. Both the DBS
and 190E rim parameters are 0.8713671 per channel, predicting (240,240,240).
The RX-7 rim predicts the same silver and its valve stem predicts
(36,36,36). The 2016 MX-5 rim predicts (128,128,128) and the ID.R hub
predicts (36,36,36). AST_DB5Vantage_64 is among the 67 unchanged cars.
These are material inputs, before DSF lighting. The survey counts slot
assignments, not the visible pixel changes in a particular view.
Unresolved swatches from unrelated shaders still need their own sources.

## Package checks

Compared `out/fh4-next/before` and `extra-before` with `after` in the same
directory. The garage images in `paint.jpg` confirm the DBS, 190E, 1997
RX-7, 2016 MX-5 and Impreza 22B lost the red wheel colour. The 190E
rear door now takes the body colour. The ID.R changes at the front
hub only in this view. The DB5 and 1994 Miata garage pixels match.
The three VEHC visual digests in `comparison.json` all match on the DB5.
The Miata also received [moving gauges](fh4-gauges.md), changing the
vehicle data. A separate five-car disc comparison in `out/rc/fh4-next`
found no changed cars.
