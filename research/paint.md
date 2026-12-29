# Xbox factory base texture cache (#1209, confirmed-static)

[Factory artwork and palette order](forza-materials.md#factory-artwork-and-palette-order-1209-phases-1-and-2-confirmed-static)
describes the finish identity, stripe join and one-sheet limit. The live
default selection and source finish deduplication landed in `aa85e3e4`.
The additional step here is keeping the other originals and applying the
same selection to a cache that already contains them.

## Source and prediction

In each game's `gamedb.slt` (merged database for FM4 DLC), join
`Data_Car.Id = Combo_Colors.Ordinal` by car and order by `Combo_Colors.Sequence`.
The first row has sequence 1 on all 722 cached sources. Deduplicate trimmed,
case-folded `BaseTexture` stems in that order. For each stem, look for
`<stem>.xds` and `<stem>_LOD0.xds` in that car's ZIP directory. For example,
FH1 ordinal 1397 predicts `nodamage_darkGrey` on the Agera even when the
plain member is present.

For FH1 ordinal 1530 (`TOY_RAV4Sport_04`), sequences 1–9 name plain and
10–18 name silver trim. The ZIP contains both mains and only plain LOD0.
The car has `IsSelectable=0` and a [traffic cockpit](cockpit.md#placeholder-cockpits-on-a-same-vehicle-host).
There is no second cockpit sheet to extract. Keep the converter's plain
LOD0 fallback for the silver main. This is a port fallback based on the
available members. Xbox runtime loading of the unselectable cockpit has
not been verified.

## Cache contract

For multi-base cars, `port_car.extract_car` keeps the original members
under `base_textures/` in lower case. The files at the car root retain
the canonical names all consumers use, including the original ZIP spelling
where available. Each ZIP member is decompressed once. The stamp records
the requested ordered stems in `factory_bases`, the members actually
extracted in `files`, and the chosen pair in `variants` as before.
Missing listed files trigger a live refresh. A member absent from the ZIP
does not cause retries. Single-base cars need no duplicate sheets.

Cache-only conversion also accepts loose named sheets at the car root.
It binds the selected paths in memory for the duration of one conversion.
Paint uses the selected main member's identity. An unavailable override
leaves that canonical file and its recorded identity in use. Concurrent
conversions never write the cached sheets or stamp. Copy the
whole car folder, including `source.json` and `base_textures/`, to carry
all variants to another builder. Palette changes still share the selected
pair until phase 3.

## Checks

The local 722 folders cover 721 media names, with `LAM_MiuraP400_67` on
both discs. The 721-folder offline mirror has the same 53 multi-base cars
(21 FH1 and 32 FM4). Comparing ZIP CRCs against plain or first sorted
fallback gives the [same 16 changed pairs](forza-materials.md#roster-check-against-33bfe4a5)
and 706 unchanged sources. Compared with the live selection in `0ee5a18b`,
zero default pairs change. Of the local folders, only `AH_3000_65` and
`CHE_BelAir_57` still had the old pair at survey time.

In `out/all-bases`, all 154 referenced mains and 153 available LOD0
originals matched the ZIP member sizes and CRCs. Keeping those copies
adds 1,082,277,468 bytes across the roster. The extra files stay in the
extraction cache and do not add texture slots to DSF packages.

## Phase 3 shader contract (#1209, confirmed-static)

The [Driver 1.04 trace and Xbox survey](https://github.com/xob0t/driversf-forza/issues/1209#issuecomment-8188664805)
give a maximum of seven distinct main sheets per car (FXX and Agera).
The five new programs support that maximum. Existing conversions still
use their original programs and one sheet. The next step is to emit the
additional bindings and palette values on the 53 cars.

### Palette and material

Index the unique `BaseTexture` stems in first-Sequence order. Multiple
paint choices can use the same index `i`. In the SPSP keep type-3
`g_vec3TintColour2.w = 1` and write `1 + i` to
`g_vec3TintColour3.w` (CRC `0x0C66FD71`, MARP payload +0x2C).
Leave Tint1's stripe RGB and metallic flag intact. Driver caps each
SPSS at 16 choices and each SPSP at nine parameters (0x88C1E0, 0x88C257).
0x88C2AF–E5 and 0x899224–25B keep all four floats. 0x8993A6–40F
subtracts W as well as XYZ and 0xBC2FDF → 0xBC3840 uploads four lanes.
Thus GPPM type 2 `float4 g_vec3TintColour3MinusTintColour2` (full-name
CRC `0x0AF8E7CA`) supplies the paint delta in XYZ and the sheet in W.
All 436 current choices on these cars have W = 1/1. Vanilla has 947
pairs at 1/1 and one at 0/0. All select zero.

Driver skips type 9 in the palette path (0x899450–45B). Each affected
material pass instead needs seven type-9 MARPs counted in MARH +0x20
(0xBBA48E–4C6, 0xBBA3EC–407). `decal_shaders.make_base_marps` binds
`g_texDiffuseMap` then `g_texBase1` through `g_texBase6`, repeating the
first UID for unused slots. There is no duplicate TEXC for padding.
GPPM type 12 refers by CRC to the corresponding type-8 sampler
(`g_samDiffuseMap`, `g_samBase1` through `g_samBase6`). All use the same
type-10 wrap U/V and linear min/mag/mip states. Preserve the source
map's DDS dwCaps bit 15 for sRGB reads on every sheet. Alpha stays linear
([decal conversion](forza-decal-re.md#62-material-and-pass-contract-confirmed-static)).

Each program starts with the sheet-zero sample. For each other slot k
it selects the whole RGBA sample when `abs(W - k) < 0.5`. These disjoint
intervals tolerate roundoff and leave ties and invalid indices at zero.
Decal colour and depth clip the same alpha. Trim retains its biased
sample, cutout and fractional-alpha paths. The rest of each pixel shader
comes from the corresponding single-base source.

### Programs and cost

GPCH UIDs are little-endian pairs with high word 100. The ASI and
archive append these entries in the order below. A reference in any
VEHC kind requires `archive.multi_base_v1` in the package manifest.
Ordinary Decal and Trim references keep their independent requirements.

| Program | UID low word | PS samplers | PS instruction slots | GPCH bytes |
| --- | --- | ---: | ---: | ---: |
| FORZA_DecalMulti_Full | `0xF024A090` | 11 | 198 | 25,552 |
| FORZA_DecalMulti_LOD1 | `0xF024A091` | 12 | 310 | 32,048 |
| FORZA_DecalMultiDepth | `0xF024A092` | 7 | 45 | 15,568 |
| FORZA_TrimMulti_Full | `0xF024A093` | 12 | 140 | 25,472 |
| FORZA_TrimMulti_LOD1 | `0xF024A094` | 13 | 248 | 31,920 |

D3DX9_36 disassembly shows s0–s6, c1.w, seven fetches and conditional
selects. Each pass costs six extra fetches and about 17 extra instruction
slots. The largest uses 13 of 16 PS samplers (0xBC3886–99). Five fixed
variants add 130,560 bytes of serialized GPCH data and fill the ASI's
32-bit presence masks. Building the mask uses a 64-bit shift. A 33rd
program will require wider masks.

### Verification

All five vertex token streams match the original programs byte for byte.
For each compiled pixel shader, the prediction is that binding sheet i
as the original diffuse map gives identical colour and coverage to
selecting i. An offscreen D3D9 test with synthetic interpolants, seven
distinct RGB and alpha patterns, live paint, specular and environment
terms compared 16×16 draws at 0–6, each integer ±0.00001, −1, 7 and
2.5. Colour passes used clip values −1, 0.5 and 0, depth used 0.5.
All 312 pairs matched bit for bit in FP16 RGBA and stencil (79,872 pixels,
`out/headless/probeFalse.raw` and `probeTrue.raw`).

`car_render.load_scene(..., palette_index=n)` reads the SPSP's W
difference before resolving the material texture. `base_index=i`
overrides just the sheet. In a temporary FXX chunk with seven distinct
kind-0 texture UIDs bound in all three kinds, palette indices 0–6
selected 0, 5, 3, 6, 2, 4, 1 respectively in full, exterior and interior
views (`out/render-probe.log`). This exercises texture resolution and
the preview API. Actual Xbox emission, GPU timing and in-game instance,
garage, Shift, damage and DriverEye checks remain for the converter PR.
