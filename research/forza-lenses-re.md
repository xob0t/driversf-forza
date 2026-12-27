# Forza lamp lenses, covers and glass

Sections 1–4 and 7 document FH1 and FM4 race shader inputs and
compositing. Section 8 covers DSF's native effect loader, render states
and damage passes. Section 13 describes the **current v4 shader set**.
For slot allocation see [lamp planning](lights.md).

The source results are confirmed-static, using microcode, file fields
and executable reads. Runtime checks here refer to DSF unless stated
otherwise. The [vanilla DSF lamp model](lights-re.md) provides the
baseline for the earlier single-layer comparisons.

**Round 3b (section 7, issue #370), read out of `default.xex`:** the techniques whose passes
set no blend draw with **`SRCALPHA, INVSRCALPHA`** (the state the lens techniques' `Cleanup`
passes restore, and the only blend the game's code sets itself); **`reflectionScaler` is 1** in
both games (0 only in one special lens draw); and the game converts the RGB of **every float4
material parameter** (`GlassColor`, `BrakeColor`, `PaintColor`...) **from sRGB to linear** on
the CPU before upload, so the values the shaders see are not the XML's. Sections 1 to 6 are
updated for these.

Tools added with this note (`tools/re/`; inputs extracted to `out/re3` by
`forza_lens.py extract`, which reads the FH1 disc and FM4 disc 1):

- `fxl.py`: parses Forza's `.fxobj` effects (the XDK FXLite format): techniques, passes,
  render and sampler states, the vertex and pixel shader of every pass, and disassembles them.
- `xenos.py`: a Xenos (Xbox 360 GPU) microcode decoder, disassembler and emulator, after
  xenia's `ucode.h` and `shader_translator.cc`.
- `forza_lens.py`: runs a technique's race pixel shaders in the emulator on one texel
  (`probe`), holds the decoded maths as closed forms (`spec`) and checks them against the
  emulator (`verify`), and surveys the roster (`survey`).
- `forza_cluster.py`: renders a car's lamp clusters with Forza's own shaders, every lamp
  pixel shaded by the emulator (`render`), and compares head lamps with Forza's thumbnails
  (`compare`; `--authored` uses the XML's colours as written, round 3's inputs).
- `xex.py` (round 3b): reads FH1's and FM4's `default.xex` (XEX2, AES with the retail key,
  basic compression) and writes the loaded image (`out/re3b/<game>/image.bin`).
- `ppc.py` (round 3b): PowerPC helpers over that image: functions from `.pdata`, `lis`-pair
  cross-references, callers, a capstone disassembly annotated with strings and floats.
- `forza_blend.py` (round 3b): `evidence` re-derives section 7's findings from both
  executables; `predict` recomputes section 5's numbers from the roster survey.

## 1. Where the shaders are, and how they are bound (confirmed-static)

Every car technique is in one effect per game: `media/shaders/cars/shaders_v16.fxobj` (FH1:
254 techniques, 258 vertex and 241 pixel shaders; FM4: 196 techniques). The custom
`<technique>.fxobj` files next to it are loaded in the UI only (`CustomCarShaders.xml`,
`inraceload="false"`, `lights.md`, "Lamp glass"); a race uses `shaders_v16`.

An `.fxobj` is Forza's header (type `0x101` = FXLite, hash, size, technique, vertex
declaration and stride counts) around an XDK FXLite compiled effect, which starts with a
12-byte header (magic `0xA3D70141`). Every offset inside the effect counts from the end of
that header. `fxl.py` reads:

| Where (effect offsets) | What |
| --- | --- |
| `+0x200`, `+0x20c` | the technique pointer array and its count |
| technique | name, pass count, 1, flags, pass pointers |
| pass (20 bytes) | name, 0, pass block, render state block, sampler state block |
| pass block (0x2240 bytes, mostly runtime scratch) | `+0x48` vertex shader, `+0x4c` pixel shader (the shader object; its `0x102A110x` container follows at +8 or +0x10) |
| render state block | 6 dirty-mask dwords, a count, (state, value) pairs |
| sampler state block | per-sampler masks, a count, (value, sampler << 16 \| state) pairs |

The render state ids are the Xbox 360 `D3DRS` values (`0x3C` alpha blend enable, `0x48`
source blend, `0x4C` destination blend) and the blend values are the Xenos blend enum (0 zero,
1 one, 6 source alpha, 7 inverse source alpha, 8 destination colour). Read this way, the lamp
and glass techniques split in two:

| Technique | Passes (blend) |
| --- | --- |
| `detail_glass_clear`, `_red`, `_amber` (FH1 and FM4) | p0 (`DESTCOLOR, ZERO`: a multiply), p1 (`ONE, ONE`: an add), Cleanup (`SRCALPHA, INVSRCALPHA`) |
| everything else: `glass`, `window`, `red_glass`, `black_glass`, `lights_glass`, `lights_gls_*`, every lamp, `textured_reflector`, `reflector` | one pass, **no render states at all** |

So the lenses carry their own blend, and every other lamp and glass technique takes the
blend that is current when it draws: `SRCALPHA, INVSRCALPHA` (section 7, confirmed-static).
The `Cleanup` pass (on the lenses and on 30 FM4 and most FH1 paint techniques) is never drawn:
the game finds it by name when it loads the effect and applies its render states when the
car's material switches away from that technique, to put back the state the next draws expect
(section 7, confirmed-static). For the lenses that is `ALPHABLENDENABLE 1, SRCALPHA,
INVSRCALPHA`; for the paint techniques, state `0xF0` back to 0.

**Texture fetch (confirmed-static).** The Lights and nodamage atlases' fetch constants
(`.xds` header +0x1C, dword 0 `0x840000FE`) set `sign_x/y/z = 3` (gamma) and `sign_w = 0`:
the hardware turns each RGB byte into linear light with the Xenos piecewise-linear gamma curve
(xenia `PWLGammaToLinear`: byte `b` to `b`, `2b - 64`, `4b - 256` or `8b - 1024` over 1023 by
segment, close to `(b/255)^2`), and reads alpha as stored. Below, `L` is that linear texel
RGB and `A` its alpha (0..1). The environment map is fetched raw and squared in the shader
(`E^2`).

**Output (confirmed-static).** Every car pixel shader ends with `sqrt` of its linear colour,
so the render target holds `sqrt(linear)` and every blend happens on those values. A multiply
blend in that space is exact (`sqrt(a) sqrt(b) = sqrt(ab)`); an alpha blend mixes
`sqrt`-encoded colours. The scene is HDR (FH1's `TimeOfDay.xml` post effects: filmic tone
map, adaptive exposure), so a lamp's light is not clipped at 1 before the tone map. In both
`default.xex` images (confirmed-static), the `"WorldRender"` RT descriptor (`FH1 0x832295B0+0x98`,
string at `0x8201F754`, format `0x1A2001B6`; `FM4 0x82D5DE18+0x7C`, format `0x182801B6`,
`DataFormat = 0x36`, `Sign = (0,0,0,0)`) pairs with the Xenos **unsigned `7e3`** EDRAM color
format `D3DFMT_A2B10G10R10F_EDRAM` (`0x1A2201BF`, `DataFormat = 0x3F`, `Sign = (0,0,0,0)`, range
`[0, 32)`): FH1 `0x82DC90CC..0x82DC90F0`, `0x82DC93C8..0x82DC93EC`, `0x82DCED74..0x82DCED94`,
and `0x82C3EEE0..0x82C3EF20` (EDRAM exponent-bias setup); FM4 `0x828D3A54..0x828D3A78`,
`0x828D3D50..0x828D3D74`, `0x828D8950..0x828D8970`, and `0x828822E8..0x82882328`. (The
signed-float `0x1A22AB5D` / `0x1A20AB55` path is gated behind a separate runtime toggle at
FH1 `0x8257C244` / FM4 `0x824349BC`.) Because `7e3` EDRAM is unsigned, negative pixel-shader
outputs are clamped to `>= 0` on write/blend.

## 2. The decoded maths (confirmed-static)

Notation: linear light; `hl = sat(0.5 n.l + 0.5)^2` (a wrapped diffuse); `F = F0 + (1 - F0)
(1 - n.v)^5`, `F0 = ((FresnelIndex - 1) / (FresnelIndex + 1))^2` (Schlick);
`Fr = sat(FresnelScalar x reflectionScaler x F)`, `reflectionScaler` = 1 (section 7); `S` the
sun colour (`shDirectionalColour`), `H` the SH ambient interpolant at the normal, `E^2` the
environment; `A`, `L` the texel. Output `sqrt(c)` with alpha `a`. A pixel in sun (shadow 1),
no specular highlight (`SpecularAmount`'s Phong term, small and view-dependent, left out), no
fog. Every material parameter below is the value **as uploaded**: for float4 parameters (written
`r g b a` in ShaderSettings) that is `srgb_to_linear` of the written RGB with the alpha as
written (section 7); scalars (`value=`) as written.

| Family (FH1) | Colour `c` | Alpha `a` |
| --- | --- | --- |
| lens: `detail_glass_clear`, `_amber` | p0: `sqrt(L + GlassColor.rgb)` multiplied onto what is behind; p1: `E^2 x (Glancing + (Direct - Glancing) x (FresnelScale (n.v)^FresnelPower + FresnelBiasA))` added | not read |
| lens: `detail_glass_red` | p0: `sqrt(DarkValues + (LightValues - DarkValues) L.r, L.g, L.b)` multiplied; p1 as above | not read |
| lamp: `tail_light*`, `reverse_light*`, `head_light*`, `textured_reflector`, `hidhead`, `oldhead`, `xenonhead`, `indicator_*`, `taillight*`, `fogred`, `drlwhite*`, `slorange`, `brin*`, `brkreverse`, `l/rindtailside` | `L (PaintScale S hl + AmbientColor H + CubeScale E^2) + glow` | `head_light*`, `tail_light*`, `reverse_light*`: `GlassMaxOpacity`; the rest 1 |
| `reflector` | `L (GlassColor (PaintScale S hl + AmbientColor H) + CubeScale E^2)` | `min(max(A, GlassColor.w) + FresnelScalar x reflectionScaler x F, GlassMaxOpacity)` |
| lamp glass: `lights_gls_*` | `L (GlassColor AmbientColor H + lerp(GlassColor PaintScale S hl, E^2, Fr x dampner)) + glow` | `GlassMaxOpacity` (texel alpha not read) |
| cover: `lights_glass` | `L lerp(GlassColor PaintScale S hl, E^2, Fr)` (its VS leaves `H` 0) | `min(max(A, GlassColor.w) + FresnelScalar x reflectionScaler x F, GlassMaxOpacity)` |
| plain glass: `glass`, `glass_2`, `window`, `red_glass` | `lerp(GlassColor (0.4 + 0.6 hl), E^2, Fr)`; no texture at all | `min(GlassColor.w + FresnelScalar x reflectionScaler x F, GlassMaxOpacity)` |
| `black_glass` | `Fr x E^2` | 1 |

`dampner` is the VS's cube-map dampener (`dp4_sat` of the SH with `shCubeMapDampnerLight`).
`head_light` and `head_light2` have no SH interpolant (their VS doesn't write it), so their
`AmbientColor H` term is 0.

**Glow (FH1)**, added to `c`: `colour x state x A`, the texel alpha as the glow mask. The
colours below are as written in the shared ShaderSettings; the shader gets them linearised
(section 7): `BrakeColor` 2 -> 4.95, 3.6 -> 19.7, 1.5 -> 2.54, 0.7 -> 0.45, 0.6 -> 0.32,
`TailLightColor` 0.4 -> 0.13, 0.5 -> 0.21, `IndicatorLightColor` (1, 0.28, 0) -> (1, 0.064, 0),
`HidHeadlightColor` (1, 0.8, 0.8) -> (1, 0.60, 0.60), `OldHeadlightColor` (1.4, 0.9, 0.6) ->
(2.16, 0.79, 0.32), `XenonHeadlightColor` (1, 1, 1.1) -> (1, 1, 1.24), `SideLightsOrangeColor`
(1, 0.66, 0) -> (1, 0.39, 0); 0 and 1 are unchanged. A brake lamp's glow is therefore about
2.5 times what round 3 read, and the coloured lamps more saturated.

| Technique | Colour (shared default, as written) | State constant |
| --- | --- | --- |
| `tail_light`, `_lod0` | `BrakeColor` (2, 0, 0) | `dynamicLightsAmount.x` (brake) |
| `tail_light_on` | `BrakeColor` (3.6, 0, 0) | brake |
| `tail_light2` | `BrakeColor` (0.6, 0, 0) | brake |
| `reverse_light*` | `ReverseLightColor` (1, 1, 1) | `dynamicLightsAmount.y` (reverse) |
| `indicator_left`, `_right` | `IndicatorLightColor` (1, 0.28, 0) | `dynamicLightsAmount.z`, `.w` |
| `taillightst` | `TailLightColor` (0.4, 0, 0) | `dynamicLights2.x` (lamps on) |
| `taillight2S` | `lerp(TailLightColor (0.4,0,0), BrakeColor (1.5,0,0), brake) x sat(lamps on + brake)` | both |
| `hidhead` / `oldhead` / `xenonhead` | `HidHeadlightColor` (1, 0.8, 0.8) / `OldHeadlightColor` (1.4, 0.9, 0.6) / `XenonHeadlightColor` (1, 1, 1.1) | `dynamicLights2.x` |
| `drlwhite` | `DRLWhiteColor` (1, 1, 1) | `dynamicLights2.z` (DRL) |
| `drlwhiteswitch` | `DRLWhiteColor` x DRL x (1 - lamps on) | both |
| `drlinlwhite` / `drlinrwhite` | probed, closed form not read out (#573): with texel alpha 1 the glow is 0.5 x `DRLWhiteColor`'s with the DRL state (`dynamicLights2.z`) alone and 1 x with the DRL and the left (`dynamicLightsAmount.z`) / right (`.w`) indicator; the indicator alone gives none | DRL and one indicator |
| `fogred` | `FogRedColor` (1, 0, 0) | `dynamicLights2.w` |
| `slorange` | `SideLightsOrangeColor` (1, 0.66, 0) | `dynamicLights3.z` |
| `brinl` / `brinr` | `BrakeColor x lerp(brake, indicator, indicator mode)` | `dynamicLights3.x` / `.y` the mode |
| `l/rindtailside` | `lerp(max(TailLightColor lamps on, BrakeColor brake), IndicatorRedLightColor indicator, mode)` | all three |
| `lights_gls_<lamp>` | as the lamp of the same name (`lights_gls_tail_light` BrakeColor 0.7, `_reverse_light` 0.6, `_taillight2S` 0.7 / 0.5) | the same |
| `head_light*`, `textured_reflector`, `reflector`, `lights_glass`, `lights_gls_noemit`, every lens and glass | none | |

**FM4** differs (confirmed-static, same checks):

- its shaders have no sun colour constant (`S` = 1, times the track lightmap's shadow) and
  add the ambient flat: lamp `c = AmbientColor H + L (PaintScale hl + CubeScale E^2) + glow`
  (`reflector`: `GlassColor PaintScale` in place of `PaintScale`);
- the glow mask is the **texel colour, not its alpha**: `tail_light*` `BrakeColor x
  brakeReverseAmount.x x L`, `reverse_light*` `ReverseLightColor x brakeReverseAmount.y x L`;
  `head_light` has no glow, as in FH1;
- FM4 has only `head_light`, `tail_light`, `reverse_light`, `textured_reflector`, `reflector`,
  `lights_glass`, the lenses and the glass techniques, and its cars use only those (no
  indicators, no running tail glow: `brakeReverseAmount` is brake and reverse);
- lenses, `lights_glass` and plain glass have the same maths as FH1.

**Check.** `forza_lens.py verify` draws 300 random texels, material parameters, normals,
views, sun and sky colours, environment values, `reflectionScaler` and lamp states per
technique and compares the closed forms with the emulator running the microcode: the largest
difference is 0.0 for all 47 FH1 car techniques and all 21 FM4 ones (FH1's `window_traffic*`,
traffic cars only, are not covered). The closed forms were read out of a symbolic run of the
same emulator (sympy values in the registers); the numbers in them are exact: `0.4 + 0.6 hl`
for glass, `169/2809` = `((1.65 - 1)/(1.65 + 1))^2` for the default FresnelIndex. That the
emulator decodes the microcode right is checked by the formulas making physical sense
throughout (Schlick, a wrapped Lambert, `sqrt` output, the lamp colours the shared settings
name) and by the decode following xenia's; the two xenia details the repo's older
`fxobj.py` disassembler got wrong (a scalar op's operand is the swizzle's w slot; an export's
scalar result goes to the vector destination) and two it didn't show (scalar ops with an empty
write mask still feed the next op's `ps`; `cexec_pc` is a bool-constant branch) are fixed in
`xenos.py`.

**What this says about the questions.**

- *Does a lens tint the light behind it?* Yes, all of it: a `detail_glass_*` lens multiplies
  everything behind it (the reflector, the bulb, the lamp's glow, a trim) by `L + GlassColor`
  (red: its red remap), then adds a faint environment reflection. It has no lit colour of its
  own, its texel alpha is never read, and it can't glow. The clear lens's shared GlassColor 0.2
  is uploaded as 0.033, so a white clear-lens texel passes 1.03 (round 3 read 1.2).
- *Covers.* `lights_glass` is a lit, texel-coloured surface (GlassColor x PaintScale, default
  0.5 x 1) with the texel alpha as opacity; `lights_gls_*` is opaque lamp glass (alpha
  GlassMaxOpacity, 1 unless the car sets less) that glows by its own texel alpha;
  `lights_gls_noemit` is the same without glow, so it is not a texel-alpha cover.
- *Plain glass* reads no texel; its colour is GlassColor shaped by the sun's angle (not its
  colour), its opacity at least GlassColor.w (0.3 shared default) plus the Fresnel term.
- *Lamp states* (`dynamicLightsAmount`, `dynamicLights2`, `dynamicLights3` in FH1,
  `brakeReverseAmount` in FM4) are set by the game per car. FH1's time of day has
  `SwitchOnLights` about 0 from 08:00 to 19:00 (`media/tracks/colorado/Ribbon_00/TimeOfDayA.xml`),
  so by day FH1's head and running tail lamps (`dynamicLights2.x`) are off and only brake,
  reverse, indicator, DRL and fog states light (inferred: what feeds the state from that key).

## 3. Roster

`forza_lens.py survey` (566 of the 573 cars of `tools/batches/all.txt`, main carbin, LOD 1;
`out/re3/survey/<car>.json`): technique use and the cars' own ShaderSettings.

| Technique | Cars | Subsections | Triangles | Texel alpha p10 / 50 / 90 | Median texel |
| --- | ---: | ---: | ---: | --- | --- |
| `window` | 538 | 3,095 | 144,736 | (no texel read) | |
| `textured_reflector` | 526 | 1,928 | 382,685 | 117 / 255 / 255 | (149, 121, 118) |
| `tail_light` | 508 | 1,127 | 73,676 | 234 / 255 / 255 | (146, 105, 106) |
| `reverse_light` | 491 | 761 | 33,495 | 163 / 255 / 255 | (156, 154, 154) |
| `black_glass` | 475 | 1,030 | 119,154 | (no texel read) | |
| `glass` | 468 | 1,510 | 128,472 | (no texel read) | |
| `detail_glass_clear` | 447 | 1,432 | 81,873 | 30 / 156 / 255 (not read) | (145, 143, 141) |
| `head_light` | 396 | 789 | 77,219 | 255 / 255 / 255 | (143, 142, 142) |
| `detail_glass_red` | 391 | 920 | 107,090 | 43 / 190 / 255 (not read) | (155, 1, 2) |
| `reflector` | 373 | 1,073 | 72,628 | 156 / 255 / 255 | (154, 98, 57) |
| `detail_glass_amber` | 172 | 341 | 16,903 | 49 / 200 / 255 (not read) | (180, 72, 4) |
| `taillight2S` (FH1) | 139 | 248 | 19,156 | 52 / 178 / 255 | (148, 105, 105) |
| `indicator_left` / `_right` (FH1) | 137 | 571 | 23,630 | 28 / 169 / 255 | (170, 134, 126) |
| `oldhead` (FH1) | 101 | 189 | 12,475 | 44 / 175 / 255 | (174, 174, 174) |
| `lights_glass` | 96 | 240 | 31,870 | 84 / 203 / 253 | (140, 12, 7) |
| `xenonhead`, `hidhead` (FH1) | 70, 52 | 227 | 8,730 | 62 / 176 / 255, 66 / 195 / 255 | grey |
| `taillightst` (FH1) | 67 | 117 | 7,615 | 63 / 201 / 255 | (142, 16, 16) |
| `lights_gls_*` with a glow (FH1, 7 techniques) | 50 at most | 368 | 18,488 | about 10 / 115 / 240 | the lamp's colour |
| `lights_gls_noemit` (FH1) | 39 | 81 | 6,202 | 0 / 96 / 224 | (159, 4, 5) |
| `slorange`, `fogred`, `drlwhite` (FH1) | 46, 41, 41 | 200 | 11,143 | | |
| `lindtailside`, `rindtailside`, `tail_light_on`, `brin*`, `brkreverse`, `drlwhiteswitch`, `red_glass` | 13 or fewer | | | | |

FM4's 391 cars use only FM4's ten lamp and glass techniques (`tail_light` 389 cars, `head_light`
379, `textured_reflector` 376...); FH1's 175 the full FH1 set. On FM4's `tail_light` the texel
alpha is 255 on 92% of the texels (it doesn't correlate with the red, r = 0.11), and Forza
doesn't read it there: FM4's glow mask is the texel colour.

The cars' own ShaderSettings (cars, then min / median / max of the value; GlassColor's w after
the semicolon):

| Parameter | Cars | Values |
| --- | ---: | --- |
| `detail_glass_red` DarkValues / LightValues | 138 / 119 | 0 / 0.5 / 2; 0.29 / 1.2 / 4 |
| `lights_glass` GlassMaxOpacity | 90 | 0.1 / 0.8 / 1 |
| `detail_glass_clear` GlassColor | 84 | rgb 0 / 0.55 / 1.25; w 0 / 0.6 / 1 |
| `lights_glass` GlassColor | 73 | rgb 0.01 / 0.6 / 1.3; w 0 / 0.75 / 1 |
| `textured_reflector` PaintScale / CubeScale | 51 / 34 | 0.1 / 0.6 / 2.4; 0.02 / 1 / 3.5 |
| `lights_gls_*` GlassMaxOpacity | 42 to 46 each | 0.4 / 0.8 / 1 |
| `reflector` PaintScale / CubeScale | 41 / 26 | 0.07 / 0.35 / 1.65; 0.16 / 0.78 / 3.5 |
| `detail_glass_amber` GlassColor | 34 | rgb 0 / 0.74 / 2; w 0 / 0.8 / 1 |
| `tail_light` / `head_light` / `reverse_light` PaintScale | 26 / 24 / 22 | 0 / 0.8 / 2; 0.2 / 1 / 1.5; 0.15 / 0.85 / 1.6 |
| `glass` GlassColor / GlassMaxOpacity | 17 / 13 | rgb 0 / 0.26 / 0.8, w 0 / 0.07 / 1; 0.06 / 0.3 / 0.75 |
| `head_light` CubeScale | 15 | 0.5 / 1.5 / 5 |

The lens filters this gives over the roster's lens texels (linear, per channel, p10 / p50 /
p90; `forza_blend.py predict`, GlassColor as the game uploads it): clear red 0.14 / 0.41 / 0.81,
green 0.10 / 0.40 / 0.79 (5% of the texels pass more than 1); amber red 0.17 / 0.50 / 0.99,
green 0.01 / 0.09 / 0.35, blue near 0; red lens red channel 0.15 / 0.44 / 0.91, green and blue
under 0.02 (DarkValues and LightValues are scalars, not converted). So Forza's clear lenses
pass about 40% of the light behind them, a red lens 15% to 90% of the red and almost nothing
else. (Round 3, with GlassColor as written: clear 0.30 / 0.59 / 1.01 with 11% over 1, amber
red 0.17 / 0.51 / 1.07, green 0.01 / 0.10 / 0.55.)

## 4. Ground truth and validation

**Sources.** No Xenia is installed on this PC, and a Forza run on the host would take over
the user's screen, so nothing here is confirmed-runtime. The discs hold Forza's own pictures
of each car: FM4's 503 and FH1's thumbnails (`media/ui/textures.zip`
`Thumbnails/Thumbnail_<Data_Car.Id>.xds`, 768 x 288, 8888), studio renders from the front left
with the lamps off. They show head lamps only, never tails; their lighting (dark studio, soft
boxes) is unknown; they are small (a head lamp is 50 to 100 pixels wide). Trust: shapes and
colours of the front lamps, qualitatively. The Autovista models are geometry, not pictures.
Of the brief's cars the F50, S60, Mustang GT 05, R8 LMS and Commodore VE have thumbnails; the
Commodore's front lamps are under decals.

**Validation of the maths: exact** (`verify` above): the closed forms are the microcode.

**Cluster renders** (`forza_cluster.py render`, render_compare's rasteriser, every lamp pixel
shaded by the emulator with its own texel, normal and view; car_render's studio light as the
sun, sky and environment; FM4 inputs where FM4's VS has them):

- Commodore VE race car (`HOL_1_CommodoreVE_11`), rear, by day: the tail lamp is a deep red
  lens with the reflector's structure seen through it and a clear reverse strip below it;
  braking, the round lamp glows red. render_compare's reference today draws the same lens as
  a milky pink plate (`commodore-tails.jpg` in the PR).
- Ferrari F50 (`FER_F50_95`), rear: all four round tails are even red lenses, the inner pair
  too (the red lens filters the white reverse lamp behind it); braking, the outer halves glow.
  The reference draws the inner lamps as silver discs, the "white patches in the inner lamps"
  of issue #300 (`f50-tails.jpg`).

**Against Forza's thumbnails** (`forza_cluster.py compare`, head lamps). Pixel registration
with the thumbnails failed: their camera is closer than render_compare's `THUMB_CAMERA` (a
head lamp is about 1.45 times larger there) and the reference scene has no wheels, so
neither outline fitting nor image correlation found a reliable match. The comparison is
therefore registration-free, over a hand-picked head lamp box in the thumbnail
(`THUMB_BOXES`) and the render's front-lamp pixels, after an exposure fit: local contrast over
mean luma, p90/p10 luma spread, saturation.

Contrast / spread / saturation over the head lamp (thumbnail box; the renders' front-lamp
pixels at render_compare's `THUMB_CAMERA`; out/re3/cmp-alpha and cmp-add `compare.json`). The
thumbnail boxes hold some body paint round the lamp, so their saturation reads high on red and
yellow cars:

| Car | Forza thumbnail | this maths, alpha bucket | this maths, additive bucket | render_compare reference |
| --- | --- | --- | --- | --- |
| FER_F50_95 | 0.45 / 3.2 / 0.73 | 0.23 / 1.9 / 0.35 | 0.42 / 2.5 / 0.45 | 0.54 / 5.0 / 0.62 |
| VOL_S60_11 | 0.60 / 9.4 / 0.42 | 0.29 / 3.4 / 0.05 | 0.36 / 6.0 / 0.05 | 0.54 / 30.1 / 0.07 |
| FOR_MustangGT_05 | 0.44 / 6.2 / 0.35 | 0.30 / 9.6 / 0.24 | 0.36 / 14.1 / 0.25 | 0.60 / 8.7 / 0.22 |
| AUD_R8LMS_09 | 0.34 / 25.3 / 0.03 | 0.22 / 2.1 / 0.01 | 0.30 / 3.0 / 0.01 | 0.52 / 16.0 / 0.02 |
| AUD_2_R8_06 | 0.44 / 6.5 / 0.08 | 0.25 / 1.6 / 0.01 | 0.39 / 2.3 / 0.02 | 0.74 / 6.7 / 0.06 |
| LOT_Carlton_89 | 0.56 / 7.4 / 0.05 | 0.23 / 2.0 / 0.05 | 0.23 / 2.0 / 0.05 | 0.24 / 1.8 / 0.05 |
| VW_GTIVR6_98 | 0.29 / 3.6 / 0.24 | 0.28 / 2.7 / 0.01 | 0.28 / 2.9 / 0.02 | 0.32 / 4.8 / 0.03 |

Both models draw the lamp units flatter than Forza's pictures: Forza's chrome bowls carry
bright soft-box highlights that car_render's environment doesn't have, and that term (the
lamps' `CubeScale E^2`) dominates their look. The thumbnails therefore don't separate the lens
models; they do say that the reflection environment, not the lens maths, sets most of a head
lamp's look in a studio. One case is informative: the Audi R8 race car (`AUD_2_R8_06`), whose
head lamps sit behind two plain `glass` layers (the lamp unit's and the `lexan` cover). With
the inferred alpha blend and the shared GlassColor.w 0.3, the two layers veil the lamp to a
dark plate; Forza's thumbnail shows the lamp clearly. With an additive bucket (`--bucket add`,
`SRCALPHA, ONE`) the render's contrast moves toward the thumbnail's (0.25 to 0.38, Forza 0.44;
the S60, also under plain glass, 0.28 to 0.35, Forza 0.61). Round 3 read that as weak evidence
for an additive bucket. Section 7 rules that out: the blend is `SRCALPHA, INVSRCALPHA` and
`reflectionScaler` 1. What closes part of the gap instead is the colour upload: with the
glass and lamp colours linearised as the game uploads them (the shared plain glass tint 0.1
becomes 0.01, so the veil is a dark grey rather than a milky one), the alpha model's contrast is
R8 0.32 (was 0.25), S60 0.34 (0.29), F50 0.27 (0.23), against Forza's 0.44 / 0.61 / 0.45
(`forza_cluster.py compare` with and without `--authored`; out/re3b/cl-game, cl-authored). The
rest is the studio environment, as above.

## 5. Original single-layer comparison

The early converter flattened the lamp stack into opaque `Lights`
texels. To measure the loss, `out/re3/errors.py` compared the baked
atlas bytes against Forza with a grey reflector (170), red lamp
(200, 40, 40) or white bulb (235) behind the lens. Results are median
and p90 CIE76 delta E. These numbers predate the native shaders.

| Technique (original bake) | grey reflector | red lamp | white bulb | glow |
| --- | --- | --- | --- | --- |
| `detail_glass_clear` (`a x lens + (1 - a) x behind`) | 14.9 / 21.8 | 38.8 / 70.8 | 8.0 / 30.7 | Forza passes x 0.14 / 0.41 / 0.81 (p10 / 50 / 90) of a red lamp's light (0.31 / 0.59 / 1.01 with GlassColor as written) |
| `detail_glass_red` (same) | 26.0 / 62.0 | 19.4 / 31.1 | 30.7 / 83.7 | x 0.15 / 0.44 / 0.91 |
| `detail_glass_amber` (same) | 27.8 / 52.9 | 22.1 / 41.6 | 23.3 / 69.0 | x 0.17 / 0.50 / 0.99 |
| `lights_glass` (blend at `min(max(A, w), cap)` in byte space, the texel's own colour) | 11.0 / 20.9 | 11.2 / 21.3 | 11.1 / 21.5 | today 1; Forza 0.007 / 0.038 / 0.197 |
| plain `glass` (left out) | 17.6 | 40.3 | 25.9 | today 1; Forza (shared values, straight on) 0.26 |

The colour columns use authored parameters. The glow column uses
uploaded values (`forza_blend.py predict`, section 7). With the darker
linearised GlassColor the clear and amber bake errors grow.

## 6. What the comparison established

- Clear and amber lenses multiply by `L + GlassColor` in linear light.
  A red lens uses `DarkValues` and `LightValues`. None of these race
  filters use texel alpha. Alpha blending a (155, 1, 2) red lens at
  alpha 190 over a white bulb made it pale pink.
- Only `lights_glass` is a texel-alpha cover. `lights_gls_noemit` is
  non-emitting lamp glass. The former transmits `(1 - alpha)^2` of
  the backing contribution before the cross term (section 9).
- FH1 uses texture alpha for emitting lamps. FM4 brake and reverse
  shaders use the PWL-decoded colour channel. On FM4 `tail_light`,
  92% of texels had alpha 255. The uploaded lamp colours matter too,
  since a written BrakeColor of 2 becomes 4.95 in linear light.

See [the renderer](render-compare.md) for the independent reference
and section 13 for the native backing and glass paths.

## 7. The game's side: blend, `reflectionScaler`, colour upload (round 3b, confirmed-static)

Read in FH1's and FM4's `default.xex` (`xex.py extract`: XEX2, AES-128 with the retail key,
"basic" compression, so no LZX; the image loads at 0x82000000), disassembled with `ppc.py`
(capstone; the Xenon's VMX128 instructions decoded by hand from xenia's opcode masks: `lvx128`
0x100000C3, `stvx128` 0x100001C3, `vmulfp128` op 5 xo 144). `forza_blend.py evidence` prints
every address and constant below for both games.

**Render states.** D3D keeps a table of `{getter, setter, default}` per render state, indexed
by state x 3 (FH1 0x8328ce00, FM4 0x82d74820), and the device copies the setters to
`device + 0x40 + state`. The blend setters write the device's shadow of `RB_BLENDCONTROL`
(`device + 0x2ff8`; the hardware copies at `+0x2938` and `+0x2958..0x2960` for the four render
targets) and confirm the ids `fxl.py` uses:

| State | Name | FH1 setter | Writes | Default |
| --- | --- | --- | --- | --- |
| `0x3C` | ALPHABLENDENABLE | 0x8244ccd8 | `+0x2ffc` bit 31 (off: the hardware gets ONE, ZERO) | 0 |
| `0x40` | SEPARATEALPHABLENDENABLE | 0x82456bb0 | `+0x2ffc` bit 30 (off: the alpha fields copy the colour ones) | 0 |
| `0x48` / `0x4C` / `0x50` | SRCBLEND / DESTBLEND / BLENDOP | 0x824562c8 / 0x82456348 / 0x823ee5e0 | bits 0-4 / 8-12 / 5-7 | ONE / ZERO / ADD |
| `0x54` / `0x58` / `0x5C` | the alpha ones | 0x823ff428 / 0x823ff3c8 / 0x823e63c8 | bits 16-20 / 24-28 / 21-23 | ONE / ZERO / ADD |
| `0x134` | HIGHPRECISIONBLENDENABLE | 0x8244cd80 | `RB_COLOR_INFO`'s format (2_10_10_10 or its 16-bit variant) | 0 |

**Who sets the blend.** The game's own code calls SRCBLEND and DESTBLEND directly only with
`SRCALPHA, INVSRCALPHA` (six and seven calls in each game), plus constant-alpha fades
(`CONSTANTALPHA, INVCONSTANTALPHA`: the ghost car, FH1 0x82d83350, which saves and restores the
blend around it), a blend-factor pass, one premultiplied `ONE, INVSRCALPHA` and FH1's one
`ONE, ONE` with BLENDOP MIN (not a car pass). `ONE, ONE` additive exists only in the effect's
lens p1 passes. Under the car passes (FH1 0x82ddb3a0 and below: the per-object draw 0x82da8cb0,
the technique substitution for the shadow, ghost and drop-shadow passes 0x82da1758, the draw
0x82da1148) the code sets only ALPHABLENDENABLE and HIGHPRECISIONBLENDENABLE: draw buckets
0x2a to 0x3e (and a few others) turn blending on (0x82daa960 sets the object flag
`+0x2e4 & 0x80`, which 0x82da8cb0 turns into ALPHABLENDENABLE 1), pass types 1, 2, 3, 5 and 8
turn it off. The factors are whatever is current.

**The `Cleanup` passes restore it.** When the game loads a car effect it looks up, for every
technique, a pass named `"Cleanup"` and stores its index (FH1 0x82c5c078, the string at
0x82c5c300; FM4 0x8286a688). When the car's material switches technique (FH1 0x82d9cdc8, which
reads that index for the previous technique, kept at `+0x4d4`), it applies the previous
technique's `Cleanup` pass's render states (0x8244c590 runs a pass's state block through
`device + 0x40 + state`) and commits them before setting up the next technique; the pass is
never drawn. A lens's `Cleanup` sets `ALPHABLENDENABLE 1, SRCALPHA, INVSRCALPHA`: after a lens's
multiply (p0) and add (p1), the game puts back alpha blending for what follows. A paint
technique's sets state `0xF0` back to 0 after p0's 4.

**So** `glass`, `window`, `red_glass`, `lights_glass`, `lights_gls_*` and the lamps, which set
no blend, draw with **`SRCALPHA, INVSRCALPHA`** where their bucket enables blending.
Confirmed-static: it is the only blend the car code establishes, and the state every lens
leaves behind. Inferred: that it is also current before the first lens of a frame (the frame
level was not traced; the only other blends the game sets directly are the special ones
above, and an opaque `ONE, ZERO` would draw glass solid), and that plain glass and
`lights_glass` are in a blending bucket (they write an opacity; in a non-blending bucket the
car's windows would be solid). Additive is ruled out.

**`reflectionScaler`** is pixel shader constant `c52.x` in every car technique of both games, a
register the game sets itself (FH1's executable doesn't even name it). Its only writes are in
the car draw (FH1 0x82da1148, FM4 0x828fa8a8), into the device's shadow of `c52`
(`device + 0x1780 + 52 x 16 = +0x1ac0`, dirty bit 50 of `+8`; the same layout puts the vertex
constant written there at `c124`). For one special draw of a `detail_glass_*` lens in the
blending buckets (object flag `+0x2e7 & 4`; depth writes on, `c55.x` set) it loads
`c52 = (0, 0, 0, 0)`, and after it restores **`c52 = (1, 1, 1, 1)`** (FH1 0x82001120, FM4
0x820017e0), unconditionally. So **`reflectionScaler` = 1 in both games, in every view and
mode, for every material and car**, and 0 only for that one lens draw (its purpose isn't
decoded; it doesn't involve plain glass, covers or paint). FH1's `HoodReflectionAmount`
(`GlobalCarAttribs.xml` `ReflectionSettings`, default 0.3 at 0x832b3968) is read only from XML
version 7 up (both games ship version 6), and no reader of the value was found. Confidence:
high. The restore is the renderer's stated invariant; whether FXL could commit the effect's
default 0 into `c52` before the first such draw of a session was not traced.

**Colour upload.** Before a float4 material parameter goes to the shader, the game converts its
RGB with the **sRGB transfer function**: `c / 12.92` up to 0.04045, else
`((c + 0.055) / 1.055)^2.4`; alpha untouched, no clamp (no `vmaxfp` or `vminfp` in the routine,
so 2 becomes 4.95). The routine is FH1 0x8244d220, FM4 0x82346b90 (constants 0.055, 1/1.055,
2.4, 1/12.92, 0.04045 and log2/exp2 polynomials). It runs on:

- every float4 ShaderSettings parameter, in the loader that also turns `D3DRS_*` entries into
  render states (FH1 0x82c44740: type float, class vector; FM4 0x8285cfd0): `GlassColor`,
  `BrakeColor`, `AmbientColor`, `SpecularColor`, `TintColor`, the lamp colours... Scalars
  (`value=`: `PaintScale`, `DarkValues`, `GlassMaxOpacity`...) go up as written;
- `PaintColor` and the other car colours (FH1 0x82dae960, called from 0x82daec98; FM4
  0x82905c80): the car's colour, sRGB to linear, times `(s, s, s, 1)` with `s` = 1 there. Not a
  square: the exact piecewise curve.

Both games skip it only when the developer switch `lineargammaout` is set (FH1 byte 0x83444ba0,
FM4 0x82dfda5c, 0 in the retail image; set from the command line, next to `rebootoncrash` and
`e3demo`). For the paint (`paint-re.md`): `PaintColor` reaches the shader as
`srgb_to_linear(colour)`, alpha as is.

**Predictions** (`forza_blend.py predict` over round 3's survey, 566 cars):

| | Round 3 | Round 3b |
| --- | --- | --- |
| cover glow kept, p10 / 50 / 90 (96 cars, 31,870 texels) | 0.007 / 0.038 / 0.197 if the bucket is alpha | the same, confirmed (opacities are scalars or alphas, not converted) |
| plain glass keeps, one layer, straight on (468 cars) | 0.26 to 0.49 if alpha | 0.26 (shared values; less toward grazing) |
| clear lens filter, red, p10 / 50 / 90 | 0.31 / 0.59 / 1.01, 11% over 1 | 0.14 / 0.41 / 0.81, 5% over 1 |
| amber lens filter, red / green p50 | 0.51 / 0.10 | 0.50 / 0.09 |
| brake glow colour (`tail_light`) | 2 | 4.95 |
| head lamp contrast against Forza's thumbnail (R8 / S60 / F50) | 0.25 / 0.29 / 0.23 | 0.32 / 0.34 / 0.27 (Forza 0.44 / 0.61 / 0.45) |

Plain glass transmits 26% in Forza and 25% with DSF window glass.
Textured covers transmitted a median 4% in this comparison. Linearise
the ShaderSettings colours before computing transmission. Section 13
describes the native shaders that replaced the baked approximation.

## 8. Native DSF custom `GPCH` lamp optics (`Driver.exe` 1.04, confirmed-static & confirmed-runtime)

Static disassembly of stock `Driver.exe` 1.04 and VM testing
(spike `vm2-20261217-032100`) proved that `Driver.exe` natively loads custom `GPCH` `fx_2_0`
shaders appended to `SSIC` (`DRSP[0]` + `DRSP[4]/MDID`, zero ASI hooks) and applies arbitrary
D3D9 blend equations and backface culling via `MARP` type-11 render-state records, restoring
default state onto `GLOBAL_Glass`.

### `Driver.exe` 1.04 pipeline (confirmed-static, confirmed-runtime)

| VA / table | Role |
| --- | --- |
| `0x00BB9F40` | `GPCH` container loader (`GPCI`, `GPVD`, `GPPM`, `GPTS`, `GPUS` from `SSIC` `DRSP[0]` indexed by `MDID` in `DRSP[4]`) |
| `0x00BBB984` | Streaming / resource load loop caller of `0x00BB9F40` |
| `0x00BC4306` (`0x00BC42FA`) | `GPUS` D3DX `fx_2_0` effect loader (`push 0x107` [`D3DXSHADER_NO_PRESHADER` \| `0x7`] at `0x00BC42FA`, `call 0x00CE4E6C` [`D3DXCreateEffect`] at `0x00BC4306`) |
| `0x00BBC491` (`0x00BBC380`) | Default D3D9 render-state setup / restore (`rs_srcblend=4` `SRCALPHA`, `rs_destblend=5` `INVSRCALPHA`, `rs_cullmode=2` `D3DCULL_CW`) restoring state after custom `MARP` type-11 overrides |
| `0x00E985C4` | `rs_srcblend` / `rs_destblend` LUT (15 `u32`): `[1(ZERO), 2(ONE), 3(SRCCOLOR), 4(INVSRCCOLOR), 5(SRCALPHA), 6(INVSRCALPHA), 9(DESTCOLOR), 10(INVDESTCOLOR), 7(DESTALPHA), 8(INVDESTALPHA), 11, 14, 14, 15, 15]` — so MARP values `0=ZERO`, `1=ONE`, `4=SRCALPHA`, `5=INVSRCALPHA`, `6=DESTCOLOR` |
| `0x00E98600` | `rs_cullmode` LUT (6 `u32`): `[1(NONE), 3(CCW), 2(CW), 1, 2, 3]` — so MARP `2 = D3DCULL_CW` (backface cull for DSF's CCW front-facing meshes) |
| `0x006C1EC0` (`0x006C2625..0x006C2666`) | `MODL` submodel sort-key builder: loads `extra[i]` at `0x006C2625`, tests bit 1 `(extra[i] >> 1) & 1` at `0x006C262A..0x006C262F` (set on `0x7`, clear on `0x5`), and packs the submodel index masked to 4 bits (`0x006C2660: mov eax, [ebp-4]`; `0x006C2663: and eax, 0xf`; `0x006C2666: mov [ebp-0x74], ax`), preserving exact `0..T-1` transparent layer order before opaque submodels whenever `T < 16` per LOD |
| `0x00857AF1`, `0x00BB9290` (`0x019B645C`) | `SSIC` graphics-streamer path: `SceneModelType1` (`0x00857AF1`) opens a nested reader on root `dngvehicles.sp` entry `SSIC` (`0x43495353`), and the graphics streamer opens a second nested reader (`0x019B645C`) on its `MDXN` child, reading `DRSP[0]` (`GPCH` shaders) and `DRSP[4]` (`MDID` UID table) via `FUN_00BB9290` -> `h_read_size` (`0x008FB720`) + `h_read_entry` (`0x008FBE90`). In `.dsfcar` package mode against unmodified vanilla `Install\dngvehicles.sp`, `dsfcars.asi` (`tools/asi/src/ssic_optics.cpp`) intercepts that nested `MDXN` reader and streams the 5 embedded `GPCH` chunks into `DRSP[0]` and their 5 UIDs into `DRSP[4]/MDID` in memory with zero disk writes (#716) |

### Custom shader set (`src/dsfforza/convert/lamp_shaders.py`)

The first five custom `GPCH` effects (compiled with `d3dx9_36.dll` `fx_2_0`, `technique Tech`, 5-element
stride-32 `GPVD` matching `Lights_LOD1` GPCH 173 `0xa7ca67ec` and `Lights` GPCH 130 `0x0c8319be`,
DSF `g_PanelTransforms` + `g_v4PerPanelData` `s12` crush morph + `s5.zw` normal-delta unpack +
`g_v4LightColours` broken-lamp shatter via `g_samDecalNormalMap` + linear fog) reproduce Forza's
multi-layer lamp stack natively on the GPU:

1. **`FORZA_LensMultiply` (`0xF024A011`, v2)**: `detail_glass_clear`, `_amber`, `_red` pass 0 —
   `DESTCOLOR, ZERO`, `rs_zwriteenable=0`, `rs_cullmode=2`, `SortMode=1`.
   Samples the lens texel `L` from `g_samDiffuseMap` (hardware sRGB-decoded) and outputs
   `lerp(max(L * scale + bias, 0), 1, fog)` (lower clamp at 0 matches Forza's `sqrt(max(..., 0))`
   output and Xbox 360 unsigned `7e3` `D3DFMT_A2B10G10R10F_EDRAM` `0x1A2201BF` [section 1];
   no upper clamp so overrides such as FH1 `BMW_M6_13` `LightValues=3.999998` pass verbatim):
   - `detail_glass_clear` / `_amber`: `scale = (1, 1, 1)`, `bias = srgb_to_linear(GlassColor.rgb)` (shared defaults 0.2 -> 0.0331 for clear, 0 for amber).
   - `detail_glass_red`: `scale = (LightValues - DarkValues, 1, 1)`, `bias = (DarkValues, 0, 0)` (shared defaults `DarkValues=0`, `LightValues=1`).
   In DSF's linear HDR scene target this multiplies what lies behind (lit reflector + bulb
   emission) by the exact linear Forza filter (`(sqrt(B) * sqrt(flt))^2 = B * flt`).
   On damaged passes (`g_fDamageEnabled = 1.0`), when `g_v4LightColours[s9.z].w > 0.005`
   (lamp broken), blends `flt = lerp(1.0, flt, decalA)` using `tex2D(g_samDecalNormalMap, uv1).a`
   so shattered-away glass (`decalA -> 0`) stops filtering while the backing `Lights` mesh applies
   `decal.a` once without double attenuation.
2. **`FORZA_LensReflect_Full` / `_LOD1` (`0xF024A012` / `0xF024A013`, v2)**: `detail_glass_*` pass 1 —
   `ONE, ONE`, `rs_zwriteenable=0`, `rs_cullmode=2`, `SortMode=1`, sharing the exact same
   VB/IB slice as its `FORZA_LensMultiply` twin (zero extra geometry).
   Computes Forza's decoded `detail_glass_*` pass-1 Fresnel clearcoat without artificial upper
   clamps (`shaders_v16.fxobj` PS microcode, `tools/re/forza_lens.py:390`, `reflectionScaler = 1.0`):
   - `f = FresnelScale * ndv^FresnelPower + FresnelBiasA` (unsaturated, exact `ndv > 0` power),
   - `k = max(lerp(Glancing, Direct, f), 0)` (lower clamp at 0 matches Xbox 360 unsigned `7e3`
     EDRAM `D3DFMT_A2B10G10R10F_EDRAM` `0x1A2201BF` [section 1] clamping negative outputs on cars
     like `FOR_Explorer_10` (`-2.900`) and `AST_DB4GT_60` (`-0.429`) so DSF's signed
     `A16B16G16R16F` RT never subtracts light),
   - `envLdr = saturate(env)` — clamps DSF's HDR `A16B16G16R16F` live `g_texSphericalEnvMap` `T#6`
     to `[0, 1]` before weighting (distinct from vanilla `Lights_LOD1` `GPCH 173`'s post-weight
     `mul_sat_pp`, which clamps after multiplying by `tex.g * g_fTexMul2.z`); `g_fTexMul2.z = 3.0`
     is NOT applied because Forza uses `reflectionScaler = 1.0`,
   - `reflTerm = envLdr * k; refl = (reflTerm * reflTerm) * shadowMod` — Forza's `detail_glass_*`
     pass 1 writes `E² * k` **without `sqrt()`** directly into its `sqrt(linear)` RT, so its
     linear-light reflection energy (on `B = 0`) is `(E² * k)²` (`0.01` facing to `0.16` grazing
     for defaults `Direct=0.1, Glancing=0.4`), attenuated by `(1 - fog)` and by `decal.a` when
     `broken > 0.005`.
   *Encoding-space note:* in Forza's `sqrt(linear)` RT, additive pass 1 produces
   `(sqrt(B*F) + E²*k)^2 = B*F + 2*E²*k*sqrt(B*F) + (E²*k)^2`; DSF's linear HDR RT produces
   `B*F + (E_ldr*k)^2` (matching both endpoints; the cross term `2*E²*k*sqrt(B*F)` cannot be
   represented by a single fixed-function D3D9 blend on a linear RT).
3. **`FORZA_LampCover_Full` / `_LOD1`** (v4 UIDs in section 13). Exterior covers
   (`glass[LR][HT]L`, `lexan[LR][HT]L`, lamp-host sections) and non-window `lights_glass` covers —
   premultiplied alpha **`ONE, INVSRCALPHA`** (`rs_srcblend=1`, `rs_destblend=5`), `rs_zwriteenable=0`,
   `rs_cullmode=2`, `SortMode=1`.
   Matches Forza's decoded `shaders_v16.fxobj` `glass` and `lights_glass` pixel shaders verbatim
   (sections 2 & 9, `tools/re/forza_lens.py`, zero fitted constants):
   - Half-Lambert squared `hl = sat(0.5 * dot(N, L) + 0.5)^2` and exact Forza Phong specular
     `sp = SpecularAmount * dirAmt * rdl^SpecularPower`:
     - on plain `glass` (`isTex = 0`), diffuse is `GlassColor * (0.4 + 0.6 * hl)` (no sun colour
       `S`, no SH ambient `H`), `sp * SpecularColor_lin * s_LightSpecularColour` adds to `litBase`,
       `sp` adds to alpha `a`, and `envLit = saturate(env) * lerp(1.0, shadowMod, envDampner)`
       (`DynamicEnvLightmapDampner = 0.3` from shared `Normal.xml`, pre-weight `[0, 1]` clamp,
       no DSF 3× `g_fTexMul2.z`) is untinted;
     - on textured `lights_glass` (`isTex = 1`), SH ambient is zero (its VS leaves `H = 0`),
       diffuse is `tex.rgb * PaintScale * GlassColor * (hl * S * dirAmt)`, `sp` enters alpha `a`
       ONLY (not RGB), and `envLit` uses `DynamicEnvLightmapDampner = 0.0` (un-dampened by shadow)
       and is multiplied by `tex.rgb` (`lerp(litBase, envLit * tex.rgb, Fr)`) so black stencil
       texels output 0 RGB;
   - Schlick Fresnel `Fr_raw = FresnelScalar * (F0 + (1 - F0)*(1 - ndv)^5)`, `Fr = sat(Fr_raw)`,
     `a = min(max(max(tex.a * isTex, GlassColor.w) + sp + Fr_raw, 0), GlassMaxOpacity)`;
   - On damaged passes (`g_fDamageEnabled = 1.0`), when `broken > 0.005`, scales `a *= decalA`
     so missing glass (`decalA -> 0`) drops cover opacity to ~0 and exposes the backing `Lights`
     mesh's single `decal.a` darkening without double attenuation;
   - Section 9 derives the premultiplied output. Section 13 explains how
     the v4 backing provides the HDR term directly.

### Light transmission and damage checks

1. **Per-region raw lens/cover texels vs opaque lamp off-state darkening (`lights#raw`):**
   Auditing all 722 cached cars shows **185 cars** have UV overlap between `detail_glass_*` and
   opaque `LIGHTS` surfaces (up to 100% overlap, e.g. `FER_355Challenge_95`, `CHE_Express2500Cargo_05`,
   `CHR_PTCruiser_04`, `DOD_Durango_99`, `BMW_1M_11` 96.5%, `AUD_A4Avant_04` 70.7%) and **48 cars**
   have UV overlap between `lights_glass` and opaque `LIGHTS`. Disabling `dsf_materials` off-state
   darkening globally on `fm.LIGHTS` over-brightened opaque lamps (`FER_F50_95` red median 90 -> 205).
   Routing `detail_glass_*` and `lights_glass` into a dedicated virtual atlas family `fm.LIGHTS_RAW`
   (`"lights#raw"`) packs them into their own atlas rectangles with zero UV corruption, keeps full
   off-state darkening + glow alpha on opaque `fm.LIGHTS`, preserves raw Forza opacity alpha for
   `lights_glass`, and converts RGB through `srgb_encode(PWLGammaToLinear(b))` so D3D9's hardware
   sRGB sampler reproduces Xenos's exact `PWLGammaToLinear(b)` transfer curve (e.g. byte 16 -> 34).
2. **`FORZA_LampCover` premultiplied linear-HDR blend & `FORZA_LensMultiply` rear-glow compensation:**
   - In Forza's `sqrt(linear)` render target, `SRCALPHA, INVSRCALPHA` produces linear output
     `O = (a*sqrt(C) + (1 - a)*sqrt(B))^2 = a^2*C + 2*a*(1 - a)*sqrt(C*B) + (1 - a)^2*B`.
     Using premultiplied alpha (`rs_srcblend = ONE`, `rs_destblend = INVSRCALPHA`) with
     `RGB_out = a^2 * C`, `A_out = a*(2 - a) = 1 - (1 - a)^2` yields `a^2 * C + (1 - a)^2 * B`:
     this matches Forza's linear equation **exactly at both endpoints** (`B = 0 -> a^2 * C`,
     `C = 0 -> (1 - a)^2 * B`; e.g., at `a = 0.5`, `B = 0, C = 1` gives `0.25`, not `0.75` as
     non-premultiplied `a*(2-a)*C` gave). The cross term `2*a*(1 - a)*sqrt(B*C)` is a nonlinear
     function of the destination pixel `B` and cannot be expressed in fixed-function D3D9 alpha
     blending on a linear HDR target.
   - On the RX-7's `taillight2S`, BrakeColor 1.75 becomes 3.63 linear.
     The smoked red lens transmits a median 0.086 and the plain cover
     another 0.261. Ranking the backing as if already seen through the
     lens attenuated it twice. Native emitters therefore need the source
     signal **before** filtering. The Viper GTS-R's selective-yellow
     lens likewise supplies the tint once.
   - **Winding & `rs_cullmode = 2` audit (722 cars, LOD1 stock body):** 0 of 722 cars have an
     inverted whole lens/cover mesh (`mean dot(face_n, vert_n) < 0`). Across all LOD1 `detail_glass_*`,
     `lights_glass`, and lamp-cover `glass` subsections, 12 subsections across 7 cars contain 1–2
     degenerate sliver triangles with `dot(face_n, vert_n) < 0` (`fh1/FER_Dino246_69`,
     `fh1/FOR_RS500_87` L+R, `fm4/AUD_RS6_03` L+R, `fm4/BMW_507_59`, `fm4/FOR_Mustang_95` L+R,
     `fm4/FOR_TransitSSV_11` L+R, `fm4/SAA_93Aero_02` L+R), while every one of those 12 meshes has
     mean `dot(face_n, vert_n)` between `+0.951` and `+0.989`, confirming `rs_cullmode = 2`
     (`D3DCULL_CW`) matches Forza's own backface culling roster-wide.
   - The initial 722-car audit found 715 native optics cars and 45
     cars with at least one fallback lamp lacking an emitting backing.
     All retained their drawn LOD 1 functions. The largest transparent
     count was nine submodels per LOD, below the limit of 16.
   - **XML trailing-block edge case (converter consistency check):**
     `fm4/DOD_126_ViperGTSR_03/ShaderSettings.xml` has an orphan
     `<lights_glass><GlassMaxOpacity value="0.870000"/></lights_glass>` block after the closing
     `</ShaderSettings>` root tag. `parse_lamp_settings` ignores tags outside `<ShaderSettings>`,
     consistent with `forza_materials.parse_shader_settings`, `lenses.glass_settings`, and standard
     XML DOM termination at root close (Forza's XEX XML parser itself was not disassembled for this
     malformed trailing block).
3. **Why the baked mask failed.** Splatting 5 mm visibility samples
   onto the atlas hit just 1.4–8.3% of the rear lamp texels in the
   R8 GT, RX-7, Commodore VE, CTS-V and GT-R checks. Post-lens
   corrections produced a visible grid and split solid emitters.
   The intermediate dense UV solution still had to isolate incompatible
   emitters sharing a texel. Section 13 explains how v4 carries emission
   per draw instead. The intermediate comparison used
   `vm1-20261217-120159` and `vm1-20261217-121044`.
4. **Reflection bloom fix, `s12` crush deformation, and broken-lamp shattering (confirmed-static + confirmed-runtime):**
   - **Reflection energy (`FORZA_LensReflect` & `FORZA_LampCover`):**
     1. In Forza's `shaders_v16.fxobj` microcode (`tools/re/forza_lens.py:390`, verified to 0.0 error
        against the Xenos emulator), `detail_glass_*` pass 1 writes `E² * k` **without `sqrt()`**
        directly into the `sqrt(linear)` RT, so its linear-light reflection energy on `B = 0` is
        `(E² * k)²` (`k² = 0.01` facing to `0.16` grazing for defaults `Direct=0.1, Glancing=0.4`),
        not `E² * k`.
     2. DSF sets `g_fTexMul2.z = vehEnvmapmultiplier = 3.0` in ClearDay (`research/paint-re.md`)
        for vanilla materials (`GLOBAL_Glass_LOD1` `g_hReflectionAmount = 0.25`, `Lights_LOD1`
        masked by `tex.g ≈ 0.03`), whereas Forza's decoded shaders use `reflectionScaler = 1.0`.
        Multiplying by `g_fTexMul2.z` tripled both `FORZA_LensReflect` and `FORZA_LampCover`.
     3. On the player's car, `g_texSphericalEnvMap` is the live HDR `A16B16G16R16F` target `T#6`
        (`research/paint-re.md`), where sunlit surfaces exceed `1.0`. The custom shaders clamp
        `g_texSphericalEnvMap` to `[0, 1]` before weighting (`saturate(env)`), distinct from
        vanilla `GPCH 173`'s post-weight `mul_sat_pp` (which saturates after multiplying by
        `tex.g * g_fTexMul2.z`). Removing `g_fTexMul2.z`, clamping `env` with `saturate(env)`,
        and squaring `(saturate(env) * k)` in `FORZA_LensReflect` eliminates ClearDay bloom above
        `La + 0.5 ≈ 0.67` on `BMW_M5_12`, `LAN_037Stradale_82`, and the rest of the roster.
        `src/dsfforza/game/car_render.py` implements these updated intact reflection formulas
        under approximate studio lighting and does not simulate the GPU's broken-decal pass.
   - **Stride-32 `s12` crush deformation & `s9.byte2` broken-lamp shatter (`GPCH 173` `0xa7ca67ec` & `Driver.exe`):**
     - Disassembly of vanilla `Lights_LOD1` (`GPCH 173`, `0xa7ca67ec`) and `Lights` (`GPCH 130`,
       `0x0c8319be`) confirms the exact 5-element stride-32 `GPVD` (`sem=0 cnt=4 fmt=1`,
       `sem=8 cnt=4 fmt=8` `[UV0, UV1]`, `sem=9 cnt=4 fmt=2` `[panel, damagePanel, lightId+1, 1]`,
       `sem=5 cnt=4 fmt=6`, `sem=12 cnt=4 fmt=8` `TEXCOORD4` in car metres), the exact unclamped
       crush morph (`iScratch = trunc(data.w * 0.1); fDamageOffset = data.w - 10 * iScratch - 0.5;
       fDamage = data.x - fDamageOffset * p0.x; p = p0 + fDamage * (dmgPos.xyz - p0)`), the exact
       normal-delta rotation (`angles.xy + fDamage * angles.zw`), and the branchless broken check
       (`broken = g_v4LightColours[s9.z].w > 0.005`, unconditionally sampling `g_samDecalNormalMap`
       `00122b6db3fa1227` at `UV1`).
     - **Per-pass damage gating (`g_fDamageEnabled`):** Disassembly of `Driver.exe` confirms that
       undamaged world draws (`0x008A8DA0`, loop `0x008A8F25..0x008A8F4A`) and frontend/garage
       draws (`0x00594B93..0x00594BA2`) zero-fill `g_v4PerPanelData[0..63]` to `(0, 0, 0, 0)`
       (and garage `0x00594BA7..0x00594BFA` sets `g_v4LightColours.w = 1.0`). Evaluating
       `fDamageOffset = (0 - 0) - 0.5 = -0.5` on Pass 0 produces `fDamage = +0.5 * p0.x` (shifting
       undamaged left/right lenses inward/outward). Vanilla `Lights_LOD1` enables `g_v4PerPanelData`
       and `g_texDecalNormalMap` ONLY on the 2 damaged passes (`0x57937537`, `0xAF357C52`) and
       disables them on the 4 undamaged colour passes (`0x4E7019C2`, `0x529FB1C6`, `0x81A34B93`,
       `0x7AB40164`). All 5 custom shaders take per-pass MARP float `g_fDamageEnabled` (`0.0` on
       undamaged passes, `1.0` on damaged passes), guard untouched zero-filled slots via
       `(pData.x != 0.0 || pData.w != 0.0)`, and gate `broken = g_fDamageEnabled * g_v4LightColours[s9.z].w`.
     - Vanilla depth pass `GPCH 48` (`GPVD n=3`: `sem 0, 9, 12`) and shadow pass `GPCH 53`
       (`GPVD n=2`: `sem 0, 9`) already consume stride-32 buffers natively, and `GPCH 48` already
       executes the `s12` crush morph.
     - Disassembly of `Driver.exe` constant uploaders (`0x00594E70`, `0x008A8208`, `0x008AA5F8`;
       constant hash table `0x00F400F4` `g_PanelTransforms`, `0x00F40108` `g_v4PerPanelData`,
       `0x00F4010C` `g_v4LightColours`, `0x00F40114` `g_texDecalNormalMap`) confirms all three
       vehicle constant arrays are bound unconditionally on every vehicle draw regardless of pass.
     - Visual inspection of vanilla `00122b6db3fa1227` confirms the broken-lamp shatter tile lies
       at `u ∈ [0.62, 0.67], v ∈ [0.25, 0.43]` (three jagged shatter silhouettes with `alpha ≈ 16/255`
       inside broken holes and `255/255` on intact glass rims). When `broken > 0.005`:
       `FORZA_LensMultiply` blends `lerp(1, flt, decalA)`, `FORZA_LensReflect` scales `refl *= decalA`,
       and `FORZA_LampCover` scales `a *= decalA` so shattered holes stop filtering/reflecting/covering
       while the backing `Lights` mesh applies `decal.a` once (zero double attenuation).
     - `LampPlan.bind_native_optics()` propagates `s9.byte2 = lightId + 1` from finalized backing
       lamps to overlying native-optics triangles without modifying `lamps`, `tri_lamp`, UPVH
       type-17 records, or glow baking. Across all 722 cached cars (`0` errors): `715` have active
       native optics, `708` bind `>= 1` optics triangle (`460,410 / 467,321` = `98.5%` of LOD1
       optics triangles; `100.0%` on all 6 build-check cars), `0` lamp regressions, max transparent
       submodels/LOD `T = 9` (`LAN_Delta_92`, `< 16`).
     - **Dedicated host lit-lamp UV1 pool (`damage/uv.py` & `damage/plan.py`):** On 40 vanilla
       hosts (including Host 195 `Ford_RS200_1985` -> `LAN_037Stradale_82` and Host 139
       `Audi_R8_V10_2010` -> `AUD_R8GT_11`), Reflections stored `*_Lights_LOD1` MACOs inside the
       `interior` (`kind 1`) entry rather than `exterior` (`kind 2`), and host `Lights` submodels
       mix `s9.byte2 > 0` lamp triangles (broken-lamp tile) with `s9.byte2 == 0` non-lamp trims on
       the clean texel `(0.98, 0.01)`. Rather than altering `host_cache.py` or filtering triangles
       out of the general `Uv1Field` pool (which preserves vehicle-specific chassis, shared trims,
       and unlit `Lights` UV1s bit-for-bit across all 150 hosts), `Uv1Field` indexes host
       non-shared `s9.byte2 > 0` triangles into dedicated `("lamp_p", pair)` / `("lamp",)` groups
       queried ONLY for vertices with `s9.byte2 > 0` (`lamp=True`), and filters those dedicated
       lamp groups to shatter-bearing host charts whose decoded `00122b6db3fa1227` alpha reaches
       `< 128` (excluding clean-corner opaque lit charts such as Host 147 `(20, 23)`, Host 195
       `(11, 14)`, and Host 278 `(21, 24)` where `alpha == 255` throughout; fallback excludes the
       `u >= 0.92, v <= 0.15` clean corner when `SSIC` is absent). Across the 6 build-check cars,
       clean-corner exterior optics drop from `1,172 / 3,730` triangles (`436 / 436` on
       `MAZ_RX7_97` `FORZA_LampCover_LOD1_0`) to **`0 / 3,730`** (`0 / 4,096` vertices) with
       **`0 / 102,224`** unlit stride-32 UV1 regressions.
   - **Verification (confirmed-runtime):**
     - `upvh lint` passes (`0 problem(s)`) on all 6 before/after build-check cars (`BMW_M5_12`, `LAN_037Stradale_82`,
       `MAZ_RX7_97`, `HOL_1_CommodoreVE_11`, `FER_F50_95`, `AUD_R8GT_11`), with `0 / 210,273` raw unlit
       stride-32 UV1 regressions across all 3 variants (`0 / 102,224` unique unlit keys on full+ext). `render_compare diff`
       (`out/rc/lamp-optics-refl-damage`) reports `6 changed (0 drawn differently, 6 alike)`,
       confirming zero unintended intact-mesh geometry/texture/material regressions while both
       builds share the updated `car_render.py` formulas.
     - Paired headless VM captures (`tools/wsb/run-series.ps1 -Vm -Palette 0`, all `stage=finished`,
       `crashed=False`):
       - **Daylight reflections, Pass-0 flush alignment & partial `+hitfront` (`BMW_M5_12`, `MAZ_RX7_97`, `LAN_037Stradale_82`):**
         `vm1-20261217-182144` (before) vs `vm1-20261217-182500` (after) — confirms 100% flush
         undamaged lenses on Pass 0 (zero extrusion/sinking), eliminates silver-white bloom/glare
         on `BMW_M5_12` and `LAN_037Stradale_82` `detail_glass_*` lenses and chalky sky haze on
         `MAZ_RX7_97` `FORZA_LampCover` covers, and keeps untouched rear lenses 100% flush on Pass 1
         after front-only `+hitfront` damage.
       - **Crash deformation & broken-lamp shattering (`LAN_037Stradale_82`, `BMW_M5_12`, `-Damage -Palette 0`):**
         `vm1-20261217-183843` (before) vs `vm1-20261217-184115` (after) — eliminates floating
         uncrushed rear/front lenses on both cars (`s12` crush morph moves both `FORZA_Lens*` and
         `FORZA_LampCover` flush with crumpled panels) and shatters broken lamps cleanly via
         `g_samDecalNormalMap` at `UV1` without double-attenuating the backing `Lights` mesh.

## 9. `FORZA_LampCover` (`lights_glass`) RE, `DynamicEnvLightmapDampner`, and `sqrt`-RT HDR emission (#751)

- **Status:** confirmed-static (FM4 & FH1 `shaders_v16.fxobj`, `Normal.xml`, FM4 `default.xex`) + confirmed-runtime (paired VM `-Lights -Palette 0` captures `vm1-20261217-235917` before vs `vm1-20261218-001053` after on v3+v2-compat `dsfcars.asi`).
- **Root cause (decoded from FM4 & FH1 shaders and FM4 `default.xex`, zero fitting):**
  1. **FM4 & FH1 `lights_glass` VS & PS microcode (`shaders_v16.fxobj`):**
     - Both FM4 (`vs 0x9c18`: `+sgts oT5.x___, -|r0|.x`) and FH1 (`vs 0x51d74`: `+sgts oT4.x___, -|r0|.x`)
       emit `0.0` for the SH ambient interpolant `H` (zero SH ambient in both games).
     - FM4 `lights_glass` (`ps 0x38244`) multiplies diffuse and specular-alpha by `trackLightmap^2`,
       and modulates environment reflection by `lerp(env^2, env^2 * trackLightmap^2, EnvLightmapDampner)`.
     - FH1 `lights_glass` (`ps 0xd0894`) adds `AmbientColor * GlassColor * tex.rgb * (sat(N.y)^LightmapPower * psLightMapColour)`
       (zero on vertical rear lamps where `N.y ≈ 0`), modulates diffuse by `lerp(1, shadow, a)`, and
       modulates environment reflection by `lerp(env^2, env^2 * shadow, EnvLightmapDampner)`.
     - **Shared `Normal.xml` `DynamicEnvLightmapDampner`:** Both FM4 and FH1 set
       `DynamicEnvLightmapDampner = 0.0` and `StaticEnvLightmapDampner = 0.0` on `lights_glass`
       (**0 / 722 cached cars override it**), and `0.3` / `0.85` on plain `glass` (1 car `TRI_TR3_62`
       repeats `0.3` / `0.85`). v2 `FORZA_LampCover` unconditionally multiplied `envLit` by
       `shadowMod`, crushing cover reflections ~3× in shadow.
  2. **FM4 draw buckets, ordering, and blend (`FM4 default.xex`):**
     - Bucket dispatcher `0x8294d27c..0x8294d588` iterates buckets `0x00..0x3E` in order calling
       `0x82902500`.
     - Visibility filter `0x828fd0c0` calls `0x828ee8a0` -> `0x828ebc88` (`strstr` `"glass" || "window" || "lexan"`)
       and `0x828ee828` (`"black_glass"`). Opaque buckets (`0x00..0x29`, `ALPHABLENDENABLE = 0`) skip
       all `is_glass` materials except `black_glass`, so `tail_light` / `tail_light_on` / `reverse_light`
       draw **first** (opaque, writing `sqrt(linear)` to Xenos unsigned `7e3` EDRAM `[0, 32)`, i.e. linear
       `[0, 1024)`).
     - `lights_glass` draws **after** them in blended glass buckets `0x2a..0x3e` (`ALPHABLENDENABLE = 1`,
       `SRCALPHA, INVSRCALPHA`, `reflectionScaler = 1.0` unconditionally restored at `0x828fac84` from
       `0x820017e0`, `alphaDirtAmount = 1.0` at `0x823129f0`).
     - Note: `BUI_GSX_70` (`tex.A = 227/255 = 0.8902`, `FresnelIndex = 2.0 -> F0 = 0.1111`, `a = min(1.0013, 1.0) = 1.0`)
       has `a = 1.0` at normal incidence even in Forza's race shader (UI `lights_glass.fxobj` omits Fresnel
       from alpha).
  3. **Exact `sqrt`-RT vs linear-RT compositing gap on rear `lights_glass`:**
     - In Forza's `sqrt(linear)` RT, blending cover `(C, a)` over opaque backing `(B_base + B_emit)` yields:
       `O_Forza = (a * sqrt(C) + (1 - a) * sqrt(B))^2 = a^2 * C + (1 - a)^2 * (B_base + B_emit) + 2*a*(1 - a)*sqrt(C * B)`.
     - v2 DSF `Lights` + `FORZA_LampCover` produced `a^2 * C + (1 - a)^2 * (B_base + B_emit_dsf)`, missing
       two large exact terms:
       1. **Clipped HDR emission excess `(1 - a)^2 * max(B_emit_forza - B_emit_dsf, 0)`:** Across the 722
          cached cars, Turn 10 authored `BrakeColor` behind `lights_glass` up to `20.0` (`1173.62` linear
          before Xbox 360 `7e3` `[0, 1024)` EDRAM clamp on `TES_RoadsterS_11`, `18.0` / `912.07` linear on
          `AMC_Pacer_77`, `15.0` / `589.70` on `FER_512TR_91`, `4.0` / `25.31` on `CHE_CorvetteZ06_02`,
          `3.6` / `19.73` on `MAZ_RX7_90` `tail_light_on`, `3.0` / `12.83` on `ACU_NSX_05`; overall roster
          max `60.0` on `LEX_1_SC430_10`, without `lights_glass`) and `ReverseLightColor` up to `10.0`
          (`223.83` linear on `AMC_Pacer_77`, `7.0` / `95.63` on `FER_512TR_91`) specifically to punch
          through `a = 0.75..0.99` covers, whereas DSF `Lights` 8-bit `alpha <= 255` clips `B_emit_dsf` to
          `2.94` braking / `0.588` running (losing up to 99% of emission).
       2. **`sqrt`-space cross-term `2 * a * (1 - a) * sqrt(C * B_emit_forza)`:** at `a = 0.90..0.97`,
          `2 * a * (1 - a)` is `18×` to `65×` larger than `(1 - a)^2`.
     - **Known intentional parity boundaries (by DSF render-pass design):**
       1. The cover shader does not read the opaque framebuffer, so the `sqrt` cross-term uses
          `B_emit_forza` alone (omitting diffuse unlit backing `B_base` inside `sqrt(C * B)`).
       2. Additive excess is floored at `max(mEmit - mDsf, 0)`: because the cover uses standard
          premultiplied alpha (`ONE, INVSRCALPHA`) rather than subtractive blending, it cannot subtract
          excess backing emission when `mDsf > mEmit` (on unlit/over-scaled backing texels).
       3. Emission scales DSF's live `g_v4LightColours.rgb` (`o.lightCol`), preserving DSF's native lamp
          chromaticity (e.g., DSF reverse white `(1.0, 0.9576, 0.7605)` vs Forza `(1, 1, 1)`) so cover
          emission matches the backing `Lights` colour identically across off/running/braking/reverse/
          indicator states.
**Historical cover comparison (#751).** The v3 experiment used a
separate rear XY map per function, with the live slot on each triangle.
The 722-car check found 153 cars with rear `lights_glass`, of which 139
received emission maps. Over 121 brake and tail cases in shadow, median
mip-0 brightness relative to the uncompressed Forza reference rose from
42.6% to 99.6%. The v3 range was 88.5–142.7%. DXT5 rounding at narrow
bezels left nine cars below 95% and two above 105%.

Paired VM runs `vm1-20261217-235917` and `vm1-20261218-001053` recovered
the Ferrari 512 TR's brake bars behind its slats. The 1997 RX-7 control
was unchanged. The remaining multi-chamber problem motivated the draw
order check below. For the shipped unsplit cover see section 13.

### 10. Rear cover depth and separate chambers

On the Lotus Esprit Turbo, horizontal strips of `lights_glass` span
multiple chambers. Two independent errors affected the result.

1. **Inverted `MODL` transparent draw order when `lights_glass` sits behind `detail_glass_*` (`dsf_materials.py`, `lamp_shaders.py`, `upvh.py`):**
   - Full-roster depth survey (722 cars): `58` `(car, end)` pairs have `>= 10` overlapping 5 mm pixels of `lights_glass` and `detail_glass_*`. On **`51 / 58`** (`50` cars after opaque-occlusion filtering), `detail_glass_*` is strictly outside `lights_glass` (e.g. `LOT_EspritTurbo_80` rear: `+4.01 mm` on `100.0%` of `15,915` 2 mm pixels; `VOL_242Turbo_83` `+1.36 mm`, `MAS_Ghibli_97` `+0.99 mm`, `BMW_M5E39_03` `+1.52 mm`, `FER_360_99` `+1.95 mm`, `FOR_MustangBoss302_13` `+4.85 mm`, `ULT_GTR_12` `+20.95 mm`).
   - Previously `optics_order` fixed `mul=0, refl=1, cover=2`, so inner `lights_glass` (`a = 0.9`, `a_lin = 0.99` on Esprit) drew over outer `detail_glass_*`, wiping out 99% of the outer lens tint and Fresnel clearcoat.
   - `_resolve_cover_behind_lens()` measures mutually visible 3D depth on overlapping 5 mm pixels per end and sets `CoverSpec.behind_lens = True` (`optics_order = -1`, drawing before `mul=0, refl=1`; outer covers remain `2`). Only `2` cars (`ALF_Spider_86`, `BMW_M5_95`) split into 2 textured `CoverSpec`s; max transparent submodels per LOD stays `12 < 16`; `ULT_GTR_12` keeps 1 unlit base spec (`0` VEHC bloat). `upvh._check_optics_modl` accepts `inner cover <= mul <= refl <= outer cover <= glass`.

2. **Chamber ownership.** The v3 cover stored one emitting slot per
   triangle. Slicing the covers on 37 cars and preferring emitters to
   passive backing addressed this limitation. FH1
   `lights_gls_indicator_*` and `lights_gls_reverse_light` also needed
   to retain their explicit functions on dark lens ribs. See
   `out/rc/esprit-taillights` and the paired VM runs
   `vm1-20261219-002140` and `vm1-20261219-003219`. The v4 implementation
   removed slicing by using uniform light slots.

### 11. The 8-bit backing limit (#783)

In the 723-car survey, 722 cars had opaque backing colour affected by
the PWL conversion. Of the same cars, 632 used derived emission alpha on indicators,
reverse lamps, sidelights, DRLs or fog lamps. The mapping still clipped
HDR values and needed separate atlas families for shared UVs.
The comparison is in `out/rc/lamp-hue-783` and VM runs
`vm1-20261219-015636` and `vm1-20261219-020718`. Section 13 replaces
that alpha encoding with native emission.

### 12. Front transmission and turn signals

The front audit found 89 cars with textured `lights_glass`. The original
rear-only emission maps missed these covers. Extending the v3 path
added maps on 68 of the 723 surveyed cars. The check included
`out/rc/headlights-front-cover-v2` and `vm1-20261219-054732` against
`vm1-20261219-055221`. Two findings still matter.

- The FM4 Carrera RS (1973) has completely opaque lamp covers.
  Alpha 196/255 plus 0.2757 from FresnelIndex 3.211 reaches
  GlassMaxOpacity 1.0 at normal incidence.
- For bare headlamps, `_is_coloured_lamp_cover` rejects red or amber
  textured covers but keeps plain glass and selective yellow.
  `_filter_bare_head_reflectors` checks the mean diffuse RGB of the
  candidate triangles even on zero-alpha FM4 reflectors. It also
  removes individual red or amber triangles on shared white reflectors.

### 13. Native `FORZA_LampBacking`, `FORZA_LampGlass`, and unsplit uniform-slot `FORZA_LampCover` (v4 GPCH suite, confirmed-static + confirmed-runtime)

Stage 2 of the lamp architecture overhaul replaces DSF's legacy 8-bit `Lights` alpha-encoded glow pipeline, `LIGHTS_REAR[#N]` virtual atlas splitting, `lenses.bake()` raycast baking for translucent FH1 `lights_gls_*` / `reflector`, and v3 per-triangle cover slicing (`_split_straddling_rear_covers`) with three native `Driver.exe` `GPCH` shader families under capability `archive.lamp_shaders_v4` (`9` active GPCHs in `lamp_shaders_data.h`: `0xF024A011..13` lenses, `0xF024A034..35` v4 `FORZA_LampCover`, `0xF024A036..37` `FORZA_LampBacking`, `0xF024A038..39` `FORZA_LampGlass`; v3 cover UIDs `0xF024A024..25` retired):

1. **Unclamped HDR survival in `Driver.exe`'s `A16B16G16R16F` scene render target (confirmed-runtime):**
   - `Driver.exe` renders all opaque and transparent vehicle submodels into `A16B16G16R16F` before `C0305A02` clamps to `[0, 6]` (`research/lights-re.md`).
   - Live headless VM captures on `FER_512TR_91` (`BrakeColor = 15.0 -> 589.70` linear, behind `lights_glass` slats) and `LOT_EspritTurbo_80` (`43.3` linear, `a = 0.90` cover) confirm that `FORZA_LampBacking` writing unclamped HDR (capped at `[0, 1024]`, matching Xbox 360 Xenos unsigned `7e3` EDRAM `[0, 32)^2`) survives cleanly into `FORZA_LensMultiply` and `FORZA_LampCover` across day and dusk (`running`, `brake`, `reverse`, `indicator`) with zero NaNs, overflow, or bloom blowup.
2. **`FORZA_LampBacking_Full` / `FORZA_LampBacking_LOD1` (`0xF024A036` / `0xF024A037`, opaque):**
   - Renders all opaque Forza backing lamp & reflector techniques directly from raw `lights#raw` (`Xenos PWL -> D3D9 sRGB`, raw alpha), eliminating `LIGHTS_REAR[#N]` atlas duplication, 8-bit glow quantization, `LAMP_GLOW_DEFAULTS` 8-bit scaling, `1 / filter` pre-compensation, and `TAIL_RED_ALPHA` fits on the native path.
   - Executes exact decoded Forza unlit shading (`PaintScale`, `AmbientColor`, `CubeScale`, `GlassColor`, FM4 vs FH1 sun/ambient/env equations, `unpackVehicleVert` `s12` crush morph + `s5.zw` normal-delta + broken-lamp `g_samDecalNormalMap(UV1)` shatter gating via `g_fDamageEnabled`) and live Forza emission driven by DSF's `g_v4LightColours[(int)i.s9.z]`:
     - Normalizes live `g_v4LightColours[s9.z].rgb` by Driver.exe `0x008A78E0`'s exact MARP scale (`vehColourBoost * max(LAMP_COLOUR[b2]) * full_scale`) to recover `lvl ∈ [0, 1]` (`0.0` off, `0.2` running on `0x18`, `0.1` daytime head on `0x1D`, `1.0` full).
     - Two-state emitters (`taillight2S`, `lindtailside`, `rindtailside`) ramp `g_v4GlowColorRun` (`TailLightColor_lin`) over `[0, 0.2]` and interpolate to `g_v4GlowColor` (`BrakeColor_lin`) over `[0.2, 1.0]`. Single-state emitters emit `g_v4GlowColor * lvl` (or `g_v4GlowColorRun` at `0.1` on `0x1D` bare headlamps using vanilla 32-car `DAY_HEAD_ALPHA` mean `0.4452`; FH1 low beams stay full on `0x1D`).
     - Supports exact per-technique glow masks (`g_v4BackingFlags.x`): FH1 alpha-masked (`tex.aaa`), FM4 RGB-masked (`tex.rgb`, already PWL linear from sRGB fetch — eliminating LED strip/ring housing flood and 10–30× FM4 reverse overshoot), uniform (`1.0`, FM4 `head_light` / bare-headlight bowls), and passive non-emitters (`g_v4GlowColor = 0`: `textured_reflector`, `reflector`, `lights_gls_noemit`, and FH1 `fullbeam` — all `66/66` roster cars with `fullbeam` have separate low-beam emitters and DSF has no high-beam state).
     - Swatch `detail_glass_*` / `lights_glass` subsections (e.g. `LAM_GallardoLP570_11` `detail_glass_red`) route natively to `FORZA_LensMultiply` / `FORZA_LampCover` rather than falling into opaque backing.
     - Equivalent backing MACOs are deduplicated per car by shader params & slot normalization.
3. **`FORZA_LampGlass_Full` / `FORZA_LampGlass_LOD1` (`0xF024A038` / `0xF024A039`, transparent):**
   - Native GPU shader for translucent FH1 `lights_gls_*` (`GlassMaxOpacity < 1`, `56` cars) and translucent `reflector` (`GlassMaxOpacity < 1`, `5` cars), retiring `lenses.bake()` raycast baking on the native path.
   - Implements Forza's exact `lights_gls_*` / `reflector` shading and live emission with `ONE, INVSRCALPHA` premultiplied alpha (`a_lin = a * (2 - a)`), ordered by 3D depth relative to inner/outer lenses & covers (`upvh._check_optics_modl` allows `inner cover <= mul <= refl <= lamp_glass <= outer cover <= glass`).
4. **`FORZA_LampCover_Full` / `FORZA_LampCover_LOD1` v4 (`0xF024A034` / `0xF024A035`, transparent):**
   - Eliminates per-triangle `s9.z` emission, deletes `_split_straddling_rear_covers()` (`523` lines removed from `lights.py`), and eliminates per-function cover MACO cloning (one unsplit cover MACO per `(end, behind_lens, shader_params)`).
   - Because `FORZA_LampBacking` writes true unclamped Forza HDR `B_emit` into `A16B16G16R16F`, hardware `ONE, INVSRCALPHA` (`A_out = 1 - (1 - a)^2`) automatically computes `(1 - a)^2 * (B_base + B_emit)` at every pixel with zero cover `light_id` and zero `B_excess` excess term.
   - For Forza's `sqrt`-RT cross-term `2 * a * (1 - a) * sqrt(max(coverRgb, 0) * B_emit)`: the VS fetches up to 4 channel pairs of uniform live light-slot levels from MARP constants (`g_v4CoverSlotL`, `g_v4CoverSlotR`, `g_v4CoverSlotScale`, NOT `i.s9.z`), selects per-side slots in the PS via `p0.x >= 0 ? lvlL : lvlR`, and weights a single compact 4-channel `(A=ch0, R=ch1, G=ch2, B=ch3)` cross-term map `g_texCoverEmitMap` per cover end by per-channel Forza linear emission colours `g_v4CoverCol0..3` (folding `brake_ind` into channel 0's per-side `slot_l`/`slot_r` for the 2 roster cars with 5 rear functions: `BMW_M3E30_91`, `MER_SLSAMG_11`). `i.s9.z` on cover vertices is used strictly for broken-lamp shatter (`decalA`), never for emission.
5. **Verification:**
   - **723-car offline structural survey (`0` errors):** `723 / 723` cars convert and plan cleanly; max transparent submodels per LOD across all 723 cars drops to **`9 < 16`** (`0` cars `>= 16`); `56` translucent `FORZA_LampGlass` cars, `169` v4 4-channel cover emit cars, `0` cover-slot overflows, median `5` (max `16`) backing specs per car.
   - **18-car before (`d764c266`) vs after (`ab9cdd5c`) build, `upvh lint`, `lamp_audit`, and `render_compare diff`:**
     - `upvh lint`: `0 problem(s)` on all 18 cars (`563 MiB -> 565 MiB`).
     - `dsff lamp_audit` combined score drops **91.6%: `212.77 -> 17.80`** (`rear 181.36 -> 11.04`, `front 31.41 -> 6.76`; flagged cars `17/18 -> 6/18`, `12/18` cars at exact `R=0.00 F=0.00`): `LAM_GallardoLP570_11` `37.76/0.94 -> 0.00/0.00`, `BEN_PMContinental_11` `28.22/0.00 -> 0.00/0.00`, `RUF_CTR2_95` `21.45/2.80 -> 0.00/2.80`, `BMW_M3E92_08` `20.23/0.00 -> 0.00/0.00`, `ACU_NSX_97` `19.30/0.00 -> 0.00/0.00`, `SAA_93Aero_02` `14.75/0.00 -> 0.00/0.00`, `BMW_M3E30_91` `0.00/12.41 -> 0.00/0.00`, `HOL_1_CommodoreVE_11` `3.52/0.53 -> 0.00/0.00`, `LAN_037Stradale_82` `3.53/0.00 -> 0.00/0.00`, `FER_512TR_91` `2.24/0.00 -> 0.03/0.00`, `VW_RabbitGTI_84` `1.52/0.81 -> 0.00/0.00`, `BMW_M635CSi_84` `1.86/0.20 -> 0.00/0.00`, `MAZ_RX7_97` `2.02/0.00 -> 0.00/0.00`; remaining non-zero scores (`MAZ_16_B09_10` `3.46`, `FOR_FocusZX4_05` `2.63/1.30`, `FER_F50_95` `0.00/2.64`, `CHR_Cuda426_71` `4.92/0.02`) are Stage 3 `lights.py` slot-assignment items.
     - `render_compare diff` (`out/rc/lamp-shaders-v4`): `18 changed`, changes strictly in lamp regions (plus minor badge sharpening from freed atlas space).
   - **Paired headless VM captures (`-Vm`, all `stage=finished, crashed=False`):**
     - **Series 1 (`-Lights -Palette 0`, `FER_512TR_91`, `LOT_EspritTurbo_80`, `RUF_CTR2_95`, `LAM_GallardoLP570_11`):** `vm1-20261219-144950` (before) vs `vm1-20261219-145851` (after). Confirms unclamped HDR survival on `FER_512TR_91` & `LOT_EspritTurbo_80`, razor-sharp Y-shaped LEDs and crisp white reverse bars on `LAM_GallardoLP570_11` (replacing solid pink boxes), symmetric brake/reverse on `RUF_CTR2_95` plus verified broken-lamp shatter after accidental reverse collision at `t116`.
     - **Series 2 (`-Lights -Palette 0`, `HOL_1_CommodoreVE_11`, `BMW_M3E30_91`, `FOR_FocusZX4_05`, `BMW_M635CSi_84`):** `vm1-20261219-151225` (before) vs `vm1-20261219-152126` (after). Confirms translucent `FORZA_LampGlass` brake rings on `HOL_1_CommodoreVE_11`, warm halogen outer `oldhead` + passive inner `fullbeam` + clean rear reverse/tail on `BMW_M3E30_91`, richer red brakes & crisp non-overshooting white reverse on `BMW_M635CSi_84`.
     - **Series 3 (`-Damage -Palette 0 -Asi out\asi\dsfcars.asi`, `FER_512TR_91`, `LAN_037Stradale_82`):** `vm1-20261219-154318`. Confirms live `dsfcars.asi` advertising `archive.lamp_shaders_v4`, intact `s12` crush deformation across `FORZA_LampBacking` and `FORZA_LampCover`, and broken-lamp shatter gating with zero floating geometry or artifacts.
   - **Follow-up fix (`#910`, depth-in-alpha `T#3.a` for soft-particle wheel smoke):**
     `FORZA_LampBacking_Full` / `FORZA_LampBacking_LOD1` (Pass `0x4A`, opaque, `rs_colorwriteenable = 0xF`) originally wrote `oC0.w = 1.0` instead of DSF's inverted NDC depth `1.0 - clipPos.z / clipPos.w` (unlike vanilla `*_Lights` `GPCH 130/155/161/173` and `FORZA_Decal`/`FORZA_Trim`/`FORZA_Dashboard`). Because Pass `0x50` transparent lenses/covers/glass draw with `rs_colorwriteenable = 7` (preserving `T#3.a`) and Pass `0x51` soft particles (`basicParticles.fx` `3A781CFF`/`AF41ACD3`) depth-test against `T#3.a` via `DecodeDepthPC = 1 - T#3.a`, constant `1.0` mapped to `sceneZ = nearPlane` and `texkill`ed all wheel smoke over every lamp (`research/lights-re.md` §7). Updating `FORZA_LampBacking` to pass `o.pos.zw` in `TEXCOORD6` (`lmZw.zw`) and output `1.0 - i.lmZw.z / i.lmZw.w` (`00BC2664` / `4D999677`; `render_compare diff` `out/rc/lamp-smoke-910`: `0 changed, 5 unchanged`; paired VM1 burnout runs `vm1-20261221-200914` before vs `vm1-20261221-201212` after on `MAZ_RX7_90`, `BMW_M6_13`, `RUF_Yellowbird_87`, and vanilla `241`) restores vanilla-identical smoke occlusion across all 723 cars.
   - **Follow-up fix (`#1034`, FM4 & FH1 Hable filmic post-process tone mapper RE and FM4 `0x18` running-tail state):**
     Disassembly of both retail `default.xex` executables (`confirmed-static`) confirms FM4 and FH1 share the identical per-channel Hable filmic post-process tone mapper over squared EDRAM `7e3` `[0, 1024)` samples: FM4 `TrackSettings.xml` `<filmicTone>` loader `0x82918520..0x829186f4` (`white` `+0x170`, `A..F` `+0x174..+0x188`, `exposure` `+0x18c`), CPU constant packing `0x822c0720..0x822c0808` (`filmicParams1/2/E` handles `0x82d2cf34/68/9c`), VS `0x8210861c` (`oT1.z = H(W)`, `oT1.w = adaptiveExposure + exposure_ev`), PS `0x8210de20` / `0x82110788` (combining `bloom^2`, per-channel `H(2^ev * c_lin) / H(W)`, 3D grading LUT `tf7`, and `sqrt` output; representative racing track `Silverstone/TrackSettings.xml`: `W=1.0, A=0.80, B=0.036, C=0.634, D=0.18, E=0.003, F=0.141, exposure=0.31` EV); FH1 VS `0x821aab54`, PS `0x821b2dd0` / `0x821b5928` (`TimeOfDay.xml`: `W=1.0, A=0.90, B=0.038, C=0.634, D=0.22, E=0.003, F=0.107, exposure=0.31` EV). Because FM4 `tail_light*` has no running-tail state (`brakeReverseAmount.x` only), `_resolve_fm4_glow()` now sets `run_lvl = run_frac` (`0.2`) on DSF `RUNNING_LEVEL` slots (`0x18..0x1C`) with `glow_run_rgb_lin = min(run_frac * BrakeColor_lin, VEH_COLOUR_BOOST * RUNNING_LEVEL[dsf_type] * LAMP_COLOUR[dsf_colour])`, eliminating daytime free-roam pink/white blowouts while preserving full `BrakeColor_lin` punch-through behind opaque `lights_glass` covers on braking (verified `confirmed-runtime` in `vm2-20261225-163236` vs `vm2-20261225-163617`; full stats in `research/lights.md`).

## Open

1. **Settled by section 7**: the blend of the passes that set none (`SRCALPHA, INVSRCALPHA`),
   `reflectionScaler` (1), the `Cleanup` passes (never drawn; a state restore). Left from them:
   the frame-level blend before the first lens of a frame, and which bucket each technique is
   assigned (both inferred, section 7); the special lens draw with `c52` 0 (FH1 0x82da1148, FM4
   0x828fa8a8) is not decoded.
2. **Round 3's renders and delta E tables** used the colour parameters as written;
   `forza_lens.py` and `forza_cluster.py` now linearise them like the game (`--authored` for
   the old inputs). The delta E columns of section 5 are not recomputed.
3. **The car colours' source**: `PaintColor` is linearised at upload; whether the colour
   stored for the car (from the database) was already transformed on load is not traced.
4. **No tail lamp ground truth** on the discs: the thumbnails show the front only. A
   confirmed-runtime check of the F50's and the Commodore VE's tails needs Forza running.
5. **Unlit-look calibration**: FH1's noon sun (0.74, 0.64, 0.42 with `SunColorMult`), hemisphere
   light (top 0.17, 0.22, 0.27; bottom 0.16, 0.16, 0.09) and `IBLAmbientScale` 1.1 are in
   `TimeOfDayA.xml`; the cube map's brightness, which carries the lamps' `CubeScale E^2`, is
   not decoded.
