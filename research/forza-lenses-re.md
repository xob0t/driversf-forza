# What Forza draws for lamp lenses, covers and glass (reverse engineering, round 3)

Updated: 2026-12-17 (section 8: native DSF custom GPCH lamp optics)

Round 1 (`lights-re.md`) gave the DSF side: a lamp is one opaque Lights texel, its RGB the unlit
look and its alpha the glow; glass over a lamp keeps 25% of the glow and can't tint it. This
note gives the target: what Forza Horizon 1 and Forza Motorsport 4 compute for every lamp,
lens, lamp-glass and glass technique the roster uses, read out of the race shaders on the
discs, and what that means for the DSF texels. Nothing here changes the converter.

Confidence levels: `confirmed-static` (read in the shader microcode, the data or the game's
executable, and checked by running that microcode where it is shader code), `confirmed-runtime`
(seen in a running Forza; nothing here is, as no emulator is on this PC), `inferred` (follows
from the above, not checked).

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

## 5. Mapping to DSF

DSF's side (`lights-re.md`): `HDR = (amb + dir) t + spec + refl + a C` per Lights texel, `t`
its linear RGB, `a` its alpha, `C` the lamp colour x 5 x level; window glass keeps `(1 - 0.75)`
of what is behind and can't tint. Each Forza family's best DSF form, with the error expected
from what DSF can't do:

| Forza family | DSF form | Bake (linear light) | Expected error |
| --- | --- | --- | --- |
| opaque lamp, FH1 (`tail_light`, `taillight2S`, `indicator_*`, `hidhead`...) | Lights texel | `t = L x K_t / K_dsf`, `K_t = PaintScale S hl + AmbientColor H + CubeScale E^2` with the car's values; `a` from the texel alpha `A`, scaled from Forza's `colour x state` to DSF's level for the lamp's type | the `CubeScale E^2` term (0.9 to 1 by default, up to 5 on car settings) is a view-dependent sky reflection that DSF's Lights reflection (`tex.g` mask x cube map) only approximates; glow hue is DSF's lamp colour, Forza's is the technique's (the same hue for the standard colours) |
| opaque lamp, FM4 | Lights texel | `t` as above with FM4's flat ambient; `a` from the **texel colour**: `BrakeColor x L` (its red channel) on `tail_light*`, `ReverseLightColor x L` on `reverse_light*`; none on `head_light` | none beyond the row above; an alpha-based glow mask is a flat plate on FM4 tails (their alpha is 255 on 92% of texels) |
| lens `detail_glass_*` over a lamp | the lens keeps its triangles, its texels baked from what is behind it | `t' = t_behind x filter`, `filter = L + GlassColor` (clear, amber) or `(D + (Lv - D) L.r, L.g, L.b)` (red), clipped at 1; `a' = a_behind x filter` in the lamp's colour channel (a red lamp under a red lens: x 0.15 / 0.44 / 0.91 over the roster) | the lens's own reflection (`E^2 x 0.1` straight on, up to `x 0.4` grazing) is left to DSF's Lights reflection; a lamp whose colour differs from the filtered glow (a white reverse lamp behind red glass) glows in its own colour unless the lamp plan types it by the drawn colour (`lights.seen_sampler`); 5% of clear-lens texels brighten (filter over 1; 11% with GlassColor as written) |
| lens over a non-lamp surface (trim, paint, housing) | the same bake | `t' = (that surface's colour) x filter` | none beyond the above: this is the red the Commodore VE's gloss trim takes under its tail glass in Forza (#340) |
| lamp glass `lights_gls_<lamp>` | Lights texel, its own glow | `t = L x K_gls / K_dsf`, `K_gls = GlassColor (PaintScale S hl (1 - Fr) + AmbientColor H) + Fr E^2`; `a` from `A x colour x state`; with GlassMaxOpacity under 1, `(1 - GlassMaxOpacity)` of what is behind blended in the sqrt space | small; the Fresnel share `Fr` is 0.06 straight on |
| `lights_gls_noemit` | Lights texel, no glow | as above without glow; opaque at GlassMaxOpacity 1 (26 of its 39 cars) | none: today it is baked as a texel-alpha cover over the lamp |
| cover `lights_glass` over a lamp | lamp texels baked (**decided**: bake the fraction; neither leave the cover out nor keep it as DSF glass) | `sqrt(t') = alpha sqrt(c_cover) + (1 - alpha) sqrt(t_behind)`, `c_cover = L x GlassColor x PaintScale x (lit)` (GlassColor as uploaded: the shared 0.5 is 0.21), `alpha = min(max(A, GlassColor.w) + FresnelScalar F, GlassMaxOpacity)` (`reflectionScaler` 1); glow `a' = a_behind (1 - alpha)^2` | the blend is `SRCALPHA, INVSRCALPHA` (section 7): covers keep 0.7% / 3.8% / 20% (p10 / p50 / p90) of the lamp's glow over the roster's 96 cover cars, today 100%; DSF window glass (25%, untinted) would be 1.3 to 36 times too bright and can't follow the texel alpha |
| plain `glass` over a lamp | **decided**: (b) DSF window glass; (c) a veil baked into the lamp texels where the glass can't stay; not (a) left out | (c): `sqrt(t') = alpha sqrt(GlassColor (0.4 + 0.6 hl)) + (1 - alpha) sqrt(t_behind)`, `alpha = GlassColor.w + FresnelScalar F` (`reflectionScaler` 1; 0.49 straight on with the shared values: w 0.3, FresnelIndex 3.55, FresnelScalar 0.6; more toward grazing) | Forza keeps `(1 - alpha)^2` = 0.26 of a lamp's glow under one plain glass layer straight on (less at grazing), DSF window glass 0.25: (b) matches within 1%; (a) is 4 times too bright. The veil colour is GlassColor as uploaded (shared 0.1 -> 0.01, a dark grey), which DSF glass, untinted, matches too |
| `reflector` | Lights texel | `t = L x K_r / K_dsf`, `K_r = GlassColor (PaintScale S hl + AmbientColor H) + CubeScale E^2` (0.75, 0.5 shared) | opaque unless the car sets GlassColor.w under 1 (none of the 5 cars that set it) |
| `black_glass` | gloss trim | black with the environment at `Fr` | none |
| `red_glass` (2 cars) | DSF window glass, or a veil as plain glass | an unlit red `GlassColor` (0.85, 0, 0) at opacity 0.6 or more | DSF glass can't be red |

**Errors of today's bakes against the maths** (`out/re3/errors.py` over the survey's texels:
today's rule and Forza's result as atlas bytes, CIE76 delta E median / p90, behind each lens a
grey reflector (170), a red lamp (200, 40, 40) or a white bulb (235)):

| Technique (today's rule) | grey reflector | red lamp | white bulb | glow |
| --- | --- | --- | --- | --- |
| `detail_glass_clear` (`a x lens + (1 - a) x behind`) | 14.9 / 21.8 | 38.8 / 70.8 | 8.0 / 30.7 | Forza passes x 0.14 / 0.41 / 0.81 (p10 / 50 / 90) of a red lamp's light (0.31 / 0.59 / 1.01 with GlassColor as written) |
| `detail_glass_red` (same) | 26.0 / 62.0 | 19.4 / 31.1 | 30.7 / 83.7 | x 0.15 / 0.44 / 0.91 |
| `detail_glass_amber` (same) | 27.8 / 52.9 | 22.1 / 41.6 | 23.3 / 69.0 | x 0.17 / 0.50 / 0.99 |
| `lights_glass` (blend at `min(max(A, w), cap)` in byte space, the texel's own colour) | 11.0 / 20.9 | 11.2 / 21.3 | 11.1 / 21.5 | today 1; Forza 0.007 / 0.038 / 0.197 |
| plain `glass` (left out) | 17.6 | 40.3 | 25.9 | today 1; Forza (shared values, straight on) 0.26 |

The delta E columns use the colour parameters as written (round 3); with the game's linearised
GlassColor the clear and amber lens results are darker still, so the errors against today's
bakes grow. The glow column is recomputed with the uploaded values (`forza_blend.py predict`).

The lens errors are large because today's bake mixes the lens texel's own colour in at its
alpha: a red lens texel (155, 1, 2) at alpha 190 over a white bulb comes out a pale pink,
where Forza shows the bulb through a red filter (deep red); a clear lens texel over a red lamp
greys it, where Forza dims it and keeps it red. The `lights_glass` row compares colour at a
reference light (the cover lit like the lamp); its glow column is what decides the look.

## 6. Rules in `lenses.py`, `forza_materials.py` and the reference

For the lamp rewrite (#300, #340) and the reference (#313). "Confirm": the maths agrees;
"replace": it says otherwise; "remove": the rule rests on a premise the maths contradicts.

`src/dsfforza/convert/lenses.py`:

- **Replace** the lens composite in `bake` (`out = a x lens + (1 - a) x behind`, `a` the lens
  texel alpha capped by `GlassMaxOpacity`, the module docstring's "Forza's blend"): a lens
  multiplies, `t' = t_behind x filter` in linear light, and never reads its alpha or
  `GlassMaxOpacity`. The baked glow follows the lamp behind times the filter, not the lens
  texel's `lamp_score`.
- **Replace** `lens_filter`: for clear and amber lenses the filter is `L + GlassColor`, with
  GlassColor's RGB as the game uploads it, `srgb_to_linear` of the written value (shared 0.2
  grey on clear, i.e. 0.033; 0 on amber; car overrides on 84 and 34 cars), which `lens_filter` leaves
  out, and it may pass more than 1. Its red remap `sqrt(D + (L - D) red^2)` on bytes is the
  shader's `D + (L - D) PWL(red)` in the sqrt space with the PWL curve taken as a square: it
  **confirms** above byte 64 (within 2 codes) and reads darker below (Forza's byte 16 passes
  like byte 32).
- **Replace** `opacity_rule` for lenses (floor 0, cap the car's `GlassMaxOpacity`): lenses have
  no opacity. For `lights_glass` it **confirms** `min(max(A, GlassColor.w), GlassMaxOpacity)`,
  plus a Fresnel term (`FresnelScalar x reflectionScaler x F`, 0.06 straight on at the shared
  FresnelIndex 1.65).
- **Replace** `COVERS = ("lights_glass", "lights_gls_noemit")` (and
  `dsf_materials.TEXTURED_COVERS`): `lights_gls_noemit` is lamp glass, opacity
  `GlassMaxOpacity`, no glow; only `lights_glass` is a texel-alpha cover.
- **Replace** the covers' "whole glow of the lamp behind" (#164): a `lights_glass` cover passes
  `(1 - alpha)^2` of it (blend confirmed, section 7), a median 4% over the roster; bake that
  fraction into the lamp texels' glow, and the cover's veil (`L x GlassColor x PaintScale`, the
  GlassColor linearised) into their colour.
- **Confirm** `GLASS_DEFAULTS` (`lights_glass` (0, 1), `lights_gls_` (1, 1): Normal.xml), lamp
  glass baked at its cap with its own glow (#164), and that covers have no glow of their own
  (`emits`).
- **Remove** the premise of the comment at `GLASS_DEFAULTS` ("a lens colour of texel x
  GlassColor x PaintScale (a twentieth of the texel) and Forza's reflection ... milky plates"):
  a race lens has no lit colour; the `PaintScale` and `GlassColor.w` in Normal.xml's lens
  sections are not read by the race lens shaders (only `GlassColor.rgb` on clear and amber,
  `DarkValues`/`LightValues` on red, and the p1 reflection's terms).
- **Remove** the reason for leaving flat and swatch rear lenses out (`_flat`, the swatch path
  with `_tint_behind`, `SWATCH_TINT`): the filter is what Forza draws over every surface
  behind, so a lens kept and baked by the multiply gives the same picture over a lamp and the
  right one over a trim or paint (#340: the Commodore VE's trim under its red tail glass). The
  scrambled-texel detection (`_scrambled`, #141) stays useful for where each texel's colour
  comes from.
- Not affected: the head lamp day glow (`lens_glow`, `day_glow`, `DAYTIME_GLOW`) is DSF's own
  choice (0x1D lamps lit by day); Forza's head lamp texels glow only on `hidhead`, `oldhead`,
  `xenonhead` and the `lights_gls_` heads, from `dynamicLights2.x`, which FH1's time of day keeps
  near 0 by day.

`src/dsfforza/convert/dsf_materials.py`:

- **Replace for FM4** the glow mask from the texel alpha (`LIGHTS_ALPHA` "matched",
  `lamp_score`): FM4's lamp shaders glow by `BrakeColor x L` / `ReverseLightColor x L`, the
  texel colour, and FM4's `tail_light` alpha is 255 on 92% of the texels. **Confirm for FH1**:
  every FH1 lamp glows by its texel alpha.
- **Replace** `Texturing.clear_cover` (plain `glass` over a lamp left out, #160, #247): one plain
  glass layer keeps 26% of the lamp straight on (blend and `reflectionScaler` confirmed,
  section 7), DSF window glass 25%, so keep the glass as DSF window glass (or, where it can't
  stay, bake the veil); leaving it out draws the lamp 4 times too bright. The veil's colour
  (shared GlassColor 0.1, uploaded 0.01) is a dark grey, which untinted DSF glass also is.
- **Replace** the lamp glow levels' Forza side: the shaders get the lamp colours linearised
  (`BrakeColor` 2 is 4.95, section 2), so a Forza brake lamp is 2.5 times brighter relative to
  its unlit look than the XML suggests, and indicators and old-style heads more saturated.
- The unlit look of the lamp texels: Forza's lamp techniques differ in brightness by their
  `PaintScale`, `CubeScale`, `AmbientColor` (defaults: `tail_light`, `reverse_light`,
  `head_light`, `textured_reflector` 0.3 / 0.9 / 0.1; `hidhead`, `oldhead`, `indicator_*`,
  `taillight2S` 1 / 1 / 0.1; `lights_gls_*` 0.7 x GlassColor 1 with AmbientColor 0.7; and the
  car settings), which the red and white darkening (`red_lamp_curve`, the white cap of
  #115) don't follow. A per-technique gain `K_t` is the Forza-side input for those curves.

`src/dsfforza/convert/forza_materials.py`: `classify` takes `lights_gls_noemit` as a cover with
`lights_glass` (via `dsf_materials.TEXTURED_COVERS`); replace as above.

`src/dsfforza/harness/forza_render.py` (render_compare's reference): its lens model (the lens
picture at `PaintScale x GlassColor` over the lamp, opacity `max(alpha, GlassColor.w)` capped,
`render-compare.md`) is what draws the Commodore VE's lenses milky and the F50's inner lamps
silver; the decoded passes are baked into `forza_render.py` (formerly `forza_lens.spec`).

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

**DSF mapping (section 5).** Covers: bake the fraction `(1 - alpha)^2` of the lamp's glow (a
median 4%) and the cover's veil into the lamp texels; neither leave them out (100%) nor keep
them as DSF glass (25%). Plain glass over a lamp: keep it as DSF window glass (25% against
Forza's 26%); leaving it out is 4 times too bright. Every colour parameter the converter reads
from ShaderSettings must be linearised as above before it enters these formulas.

## 8. Native DSF custom `GPCH` lamp optics (`Driver.exe` 1.04, confirmed-static & confirmed-runtime)

While sections 5–6 assumed DSF could only draw lamps through its opaque `Lights` shader and
fixed `GLOBAL_Glass`, static disassembly of stock `Driver.exe` 1.04 plus VM runtime testing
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

Five custom `GPCH` effects (compiled with `d3dx9_36.dll` `fx_2_0`, `technique Tech`, 5-element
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
3. **`FORZA_LampCover_Full` / `_LOD1` (`0xF024A024` / `0xF024A025`, v3; superseded v2 `0xF024A014` / `0xF024A015`)**: exterior `glass` lamp covers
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
   - Premultiplied linear HDR output: `RGB = a^2 * coverRgb + (1 - a)^2 * bExcess + 2*a*(1 - a)*sqrt(coverRgb * bForza)`,
     `A = a_lin = sat(a*(2 - a)) = 1 - (1 - a)^2` (section 9).

### Two physics resolutions from static analysis & prototype testing (zero fitting)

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
   - On `MAZ_RX7_97`, `taillight2S` (`A = 255`, `BrakeColor = 1.75` -> 3.63 linear) sits behind
     dark smoked `detail_glass_red` (`R_med = 76`, `PWL = 0.086`; `R_p90 = 114`, `PWL = 0.196`)
     and `glassLTL`/`glassRTL` (`a = 0.49`, `(1 - a)^2 = 0.261`). Running `rear_lamp_glow()`
     unmodified on the backing bulb ranked its alpha down to vanilla's **post-lens** `TAIL_RED_ALPHA`
     (`p50 = 30/255`), and GPU `FORZA_LensMultiply` then multiplied that by `0.086` (double-attenuating
     RX-7's brake glow by ~14x relative to Forza's own `0.10..0.21` linear output). Dividing a
     backing bulb's post-lens target alpha by the mean linear transmission `F` across all visible
     samples of that backing texel (`alpha_bulb = min(255, alpha_target / F)` for `F > 0`, leaving
     zero-transmission `F == 0` texels uncompensated with no artificial floor) cancels the double
     attenuation up to DSF's 8-bit `255` alpha hardware ceiling. Front `0x1D` `day_glow` runs
     `lamp_glow` with `passed = 1` on the backing headlamp, and front headlamps behind native
     `FORZA_LensMultiply` lenses keep untinted white `UPVH` `b2` so selective-yellow lenses (e.g.
     `DOD_126_ViperGTSR_03`) tint the bulb once on the GPU rather than twice.
   - **Winding & `rs_cullmode = 2` audit (722 cars, LOD1 stock body):** 0 of 722 cars have an
     inverted whole lens/cover mesh (`mean dot(face_n, vert_n) < 0`). Across all LOD1 `detail_glass_*`,
     `lights_glass`, and lamp-cover `glass` subsections, 12 subsections across 7 cars contain 1–2
     degenerate sliver triangles with `dot(face_n, vert_n) < 0` (`fh1/FER_Dino246_69`,
     `fh1/FOR_RS500_87` L+R, `fm4/AUD_RS6_03` L+R, `fm4/BMW_507_59`, `fm4/FOR_Mustang_95` L+R,
     `fm4/FOR_TransitSSV_11` L+R, `fm4/SAA_93Aero_02` L+R), while every one of those 12 meshes has
     mean `dot(face_n, vert_n)` between `+0.951` and `+0.989`, confirming `rs_cullmode = 2`
     (`D3DCULL_CW`) matches Forza's own backface culling roster-wide.
   - **Roster audit (722 cached cars, `load_car().body` stock body, drawn LODs `{1, 3, 4, 5}`,
     actual `Texturing.plan` + `LampPlan.build` + `drop_native_optics` + rendered atlas sampling):**
     715 cars use native optics (`649` multiply+reflect, `541` plain `glass` cover, `184`
     `lights_glass`); `45` cars retain non-native fallback for at least one lamp with no drawn
     emitting backing (`0` cars left on `fm.LIGHTS_RAW`, `0` cars lose any drawn LOD1
     HEAD/TAIL/BRAKE/REV/IND function; decoded 1024² DXT5 DDS fallback lamps verified including
     `fh1/NIS_GTR_12` `1,696/1,700` (mean `20.38`), `fm4/CAD_CTSV_04` `4,997/5,442` (`15.86`),
     `fm4/NIS_SkylineMinesR32_93` `8,497/8,510` (`59.42`) & `8,500/8,500` (`58.00`),
     `fm4/MER_CLKGTR_98` `21/113` (`4.74`), `fh1/LEX_LFA_10` `13,738/13,772` (`14.06`),
     `fh1/CHR_Cuda426_71` `12,628/12,628` (`90.06`) & `9,538/12,672` (`13.64`), and
     `fh1/CHE_CorvetteGSC_10` `20,103/23,437` (`31.60`)); max transparent submodels per LOD `T = 9`
     (strictly `< 16` on all 722 cars).
   - **XML trailing-block edge case (converter consistency check):**
     `fm4/DOD_126_ViperGTSR_03/ShaderSettings.xml` has an orphan
     `<lights_glass><GlassMaxOpacity value="0.870000"/></lights_glass>` block after the closing
     `</ShaderSettings>` root tag. `parse_lamp_settings` ignores tags outside `<ShaderSettings>`,
     consistent with `forza_materials.parse_shader_settings`, `lenses.glass_settings`, and standard
     XML DOM termination at root close (Forza's XEX XML parser itself was not disassembled for this
     malformed trailing block).
3. **Dense UV filter pull-sampling & derived pre-lens Forza rear glow (confirmed-static + confirmed-runtime):**
   - **Bug 1 — Sparse 5 mm grid polka-dots in `_rear_lens_filter_map()` and `_native_mul_mask()`:**
     Splatting the orthographic `VISIBLE_STEP = 0.005` m hit cells `(rows, cols)` directly onto
     the `(sh, sw)` Lights atlas covered only 1.4%–8.3% of rear lamp texels (`AUD_R8GT_11` 1.4%,
     `MAZ_RX7_97` 4.0%, `HOL_1_CommodoreVE_11` 5.3%, `CAD_CTSV_04` 7.8%, `NIS_GTR_12` 8.3%).
     Dividing backing alpha by `F` only on those scattered hits baked a 5 mm polka-dot grid into
     `taillight2S`, `indicator_*`, and `reverse_light`, and left ~95% of multiply-covered RGB
     texels unmasked in `_native_mul_mask()` (double-darkening front amber/clear lenses too).
     `_pull_filter_to_texels()` now pull-samples `(grid_flt, covered)` across 100% of every opaque
     backing triangle's UV texels by evaluating each triangle's plane `z` at the grid cell centre
     (clamped to the triangle's own `z` span, using `_zbuffer`'s exact `|area_grid| >= 1e-9`
     projected-area criterion and `_native_lens_filter_grid`'s `1e-4` float tolerance), with a
     strict 8-connected 1-texel UV rim fill around directly visible covered samples (`0` texels
     beyond a 1-texel neighbourhood on `FER_F50_95` and `MAZ_RX7_97` front). Multiply RGB coverage
     (`_native_mul_mask(family)`) is computed per atlas family while sharing the full-car depth
     buffer so RGB overrides never cross between `fm.LIGHTS` and split `fm.LIGHTS_REAR[#N]`
     rectangles.
   - **Bug 2 — Pre-optics `lenses.rear_lamp_glow()` cracks & cow-spots on native-optics cars:**
     `lenses.rear_lamp_glow()` (a pre-optics fitted heuristic for baked single-layer meshes)
     grouped texels per triangle on the sparse 4% hits and pushed dark texels to 0 with
     `GLOW_DETAIL_GAMMA = 2.0` / `TAIL_DARK = 0.4`, splitting solid Forza emitting bulbs into
     uneven cracked pie-slice triangles and dark blotches (`AUD_R8GT_11` 16,304 texels wiped,
     `MAZ_RX7_97` 3,928, `NIS_GTR_12` 3,270, `BMW_M3E30_91` 2,638). With native GPU optics,
     outer lenses (`detail_glass_*`) and covers (`glass`/`lights_glass`) already draw on separate
     non-emitting GPU layers, so `_native_rear_lamp_glow()` directly converts Forza's confirmed-static
     pre-lens glow equation (§2 & §7) into DSF's `0x18`/`0x02` linear red scale (`DSF_BRAKE_RED_LIN =
     5.0 * 0.587755`, `DSF_RUN_RED_LIN = 0.2 * 5.0 * 0.587755` for running-only `taillightst`),
     reading the unmodified `Lights.xds` shader mask snapshotted before `lenses.bake()` runs
     (preserving `lights_gls_*` raw alpha on cars such as `CHR_Cuda426_71`):
     - Shared `Normal.xml` defaults (CPU sRGB->linear uploaded) vs compiled `shaders_v16.fxobj`
       register defaults (absent from `Normal.xml`, already linear: `taillight2s` 1.5, `taillightst`
       0.4, `fogred` 1.0, `brinl`/`brinr`/`lindtailside`/`rindtailside` 1.5; `lights_gls_taillightst`
       is 1.0 in shared `Normal.xml`), verified against `tools/re/forza_lens.py`; per-car
       `ShaderSettings.xml` overrides are linearised via sRGB->linear.
     - FH1 emitting techniques: `clip((Colour_lin.r / DSF_scale) * (A_raw / 255), 0, 1) * 255`
     - FM4 emitting techniques: `clip((BrakeColor_lin.r / DSF_scale) * PWLGammaToLinear(R_raw), 0, 1) * 255`
     - Non-emitting reflectors (`FM4_NO_GLOW` and `lights_gls_noemit`): `0` when the car has an
       emitting rear lamp (emitting wins on shared texels)
     - Fallback lenses (`detail_glass_*`): left `NaN` so `matched_lamp_alpha` applies unchanged
     - Front/rear & emitter-scale UV ownership isolation: rear red-emitting subsections whose UVs
       collide with front `fm.LIGHTS` lamps, non-red rear lamps, or other rear red emitters with
       incompatible glow scales (e.g. `LEX_LFA_10` `trunk/tail_light`, `MAZ_RX7_97` `body/tail_light`,
       `FER_F50_95` `bumperRa/taillight2S` vs `bumperRa/taillightst`) are packed onto separate
       `fm.LIGHTS_REAR[#N]` virtual families (same DSF `Lights` material, separate atlas rectangles),
       and front-owned `fm.LIGHTS` UVs are masked out of `fm.LIGHTS` rear overrides so front
       `day_glow`, incompatible rear scales, and rear pre-lens glow never overwrite each other
       (`FER_F50_95` `bumperRa/taillight2S` mean `51.31`, `bumperRa/taillightst` mean `116.20`).
     - Because Forza's backing glow is already pre-lens and DSF's GPU optics apply `F_mul * (1 - a_cover)^2`,
       these derived pre-lens texels are not divided by `F_red` a second time, while unranked
       covered post-lens lamps (`indicator_*`, `reverse_light`) are divided densely by `f_eff_unranked`.
   - **Verification:** Confirmed offline via `render_compare diff` on 6 cars (`NIS_GTR_12` 2.444 -> 1.069,
     fixing `rear_lamps: colour off (dE 27.5)`; `FER_F50_95` 5.535 -> 5.483; `BMW_M3E30_91` 1.241 -> 1.241;
     `HOL_1_CommodoreVE_11` 15.389 -> 15.389; `AUD_R8GT_11` 2.575 -> 3.739 and `MAZ_RX7_97` 0.89 -> 1.926
     each report `rear_lamps: flat glow by day` at 35% and 42% of Forza's spread because Forza's HDR
     `BrakeColor` 1.75–2.0 / 3.63–4.95 linear saturates DSF's 8-bit `255` alpha ceiling at 2.94 linear),
     per-lamp full-entry decoded DDS checks on 8 cars (including all 6 PR #717 fallback-sensitive cars:
     `MAZ_RX7_97` `0x18` tail `44.2 -> 186.3`, `0x02` brake `40.5 -> 168.0`, `0x04/05` rear indicators
     `48.4 -> 96.2`, front lamps within 0.2; `NIS_GTR_12` `0x0C` rear fallback fog `33.8 -> 33.8`,
     `0x02` brake `13.3 -> 225.7`, front `0x01` head unchanged to one decimal place (`84.0`); `LEX_LFA_10` front `0x01`
     headlamps bit-identical `68.9`, front `0x04/05` indicators `18.1 -> 21.6`, front `0x03` pos
     `22.4 -> 23.1`, rear `0x02` brake `35.4 -> 207.9`; front lamps bit-identical on `MER_CLKGTR_98`,
     `CHR_Cuda426_71`, `CHE_CORVETTEGSC_10`, and `NIS_SkylineMinesR32_93`, and within 0.0–2.7 on
     `CAD_CTSV_04`), and earlier-head (`812f9d99` pre-review) paired headless VM `-Lights` captures
     (`vm1-20261217-120159` before vs `vm1-20261217-121044` after, `crashed=False`).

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
     - **v2 GPCH UIDs & capability (`archive.lamp_shaders_v2`):** All 5 custom GPCH UIDs are
       versioned to `0xF024A011..0xF024A015` (v100, distinct from v1 `0xF024A001..0xF024A005`) so
       `inject_ssic_gpchs` and `ssic_optics` always inject v2 even into archives containing v1.
       `dsfcars.asi` advertises `archive.lamp_shaders_v2` (dropping stale v1 `archive.lamp_shaders`),
       and both desktop (`dsfcar.py`) and web-builder (`web/worker_py.py`, `web/runtime-check.js`,
       `tools/web-builder/bundle.py`) require `archive.lamp_shaders_v2`.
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
- **Derived implementation (v3 `FORZA_LampCover`, `0xF024A024` / `0xF024A025`, capability `archive.lamp_shaders_v3`):**
  - `g_v4CoverFlags.y` carries `DynamicEnvLightmapDampner` (`0.0` on `lights_glass`, `0.3` on `glass`,
    with per-car `ShaderSettings.xml` override support): `envLit = saturate(env) * lerp(1.0, shadowMod, g_v4CoverFlags.y)`.
  - `FORZA_LampCover` VS passes `o.lightCol = g_v4LightColours[(int)i.s9.z].rgb` (`TEXCOORD3`), so
    live game lamp state (off / running / braking / reverse / indicator / broken) drives cover emission
    with zero custom runtime hooks.
  - **Per-lamp-function car-local rear `(X, Y)` emission isolation (`TEXCOORD4`):** Many Forza cars
    share `lights.xds` UV0 rectangles across distinct rear lamp functions or unlit pods (e.g.
    `FH1:ULT_GTR_12`, `FM4:FER_360_99`, `FM4:LOT_EspritTurbo_80`), stack distinct lamp functions
    along oblique rear projections (`FM4:FOR_CountrySquire_66`, `FM4:AMC_Gremlin_73`), or share UV0s
    between front and rear `lights_glass` (4 FM4 cars). Indexing `g_texCoverEmitMap` by undeformed
    rest-pose car-local `(X, Y)` (`p0 = i.pos.xyz * 0.000244140625`, preserved by `damage/plan.py`
    for both chassis and detachable parts so emission stays pinned when trunks open or panels crush)
    with rear-half gating `step(p0.z, g_v4CoverEmitParams.y)` AND splitting rear emitting
    `FORZA_LampCover` by lamp function (`tail`, `brake`, `reverse`, `indicator`, ...) gives each
    emitting function its own tight-bbox `g_texCoverEmitMap` TEXC + cloned `FORZA_LampCover` MACO
    (inheriting `optics_order = 2`, routed per triangle in `forza2dsf/geometry.py:add_geometry()`),
    while unbound or non-emitting cover triangles (`lb == 0`, `LOT_EspritTurbo_80` `indicator`,
    `ULT_GTR_12` unlit `tail` housing) stay on the unlit base MACO (`M_max = 0.0`, guaranteed `0.000`
    at every mip level `0..N` and every viewing angle). Across all 722 cached cars: `0` same-function
    different-`lb` XY overlaps, and max worst-case transparent submodels/LOD is `12` (`ALF_Spider_86`,
    safely below `upvh lint`'s `< 16` limit).
  - `Texturing.build_cover_emit_maps()` rasterizes each function's rear opaque `Lights` /
    `LIGHTS_REAR[#N]` backing emitters (excluding transparent `detail_glass_*` swatch lenses and
    other lamp functions' `lb`s so stacked pods never occlude each other) and frontmost rear textured
    `FORZA_LampCover` triangles directly onto a compact power-of-2 `(eh, ew)` grid (`ew ∈ [64, 512]`,
    `eh ∈ [32, 256]`, 2-texel zero border for `CLAMP`, `cull_sign = 1` backface culling, strict
    `bak_lb == cov_lb` and `cov_z >= bak_z - 1e-4` guard) into a linear DXT5 `TEXC` (`caps & 0x8000 == 0`):
    - **Linear-space mip generation:** `_encode_cover_emit_dds()` box-averages linear float64 `(M_emit, M_dsf)`
      for each mip level *before* applying `R = G = B = round(255 * sqrt(M_emit / M_max))` and
      `A = round(255 * M_dsf)` + DXT5 encoding, preserving mean linear energy across mip levels.
  - `FORZA_LampCover` PS gates `emRear = step(0.5, i.emUV.z)` and adds
    `(1 - a)^2 * max(mEmit - mDsf, 0) * lc * decalA + 2 * a * (1 - a) * sqrt(max(coverRgb, 0) * mEmit * lc)`
    (mip-safe and branchless; zero when `M_max = 0`, `lc = 0`, or front half `p0.z > mid_z_dsf`).
  - **Runtime GPCH set & packaging/web guards:** Because no release ever shipped with the
    superseded v2 `FORZA_LampCover` UIDs (`0xF024A014..0xF024A015`), `dsfcars.asi` ships only the
    `5` active GPCHs in `lamp_shaders_data.h` (`0xF024A011..0xF024A013` lenses and
    `0xF024A024..0xF024A025` v3 `FORZA_LampCover`) and advertises `archive.lamp_shaders_v3` only in
    `DSF_CAPABILITIES` (`patch.h`, `dsfcar.CAPABILITIES`). Both `dsfcar.write()` and
    `dsfcar.validate()`/`read()` uniformly reject all retired v1 (`0xF024A001..05`) and unreleased
    v2 cover (`0xF024A014..15`) GPCH UIDs, while active custom lamp GPCHs require
    `archive.lamp_shaders_v3`. In writable web-builder mode (`web/runtime-check.js`, `web/app.js`,
    `web/worker_py.py`), `plugins/dsfcars.asi` capabilities (`archive.lamp_shaders_v3`) are checked
    before starting the build and before any incremental per-car file write.
- **Production-settings roster survey (all 722 cached cars, 0 errors):**
  - **Procedure & assumptions:** `forza2dsf.load_car(cdir, name)` (vanilla `car.body`), `lods = {1, 3, 5}`,
    `Texturing(cdir, size=(512, 512), native_optics=True)`, `lights.texel_sampler(AtlasCache(cdir))` +
    `lights.seen_sampler(tex.atlases)` (`conversion.py:587`), host `135` UPVH, `build_cover_emit_maps()`.
    Output ratios evaluate mip-0 decoded DXT5 texels at actual LOD-1 cover triangle centroids under
    assumed braking-in-shadow lighting (`env = 0.45`, `tex_lin_r = 0.25`, `shadowMod = 0.32`).
  - `153` cars have rear `lights_glass` in vanilla `car.body` (`62` also have front `lights_glass`);
    `152` have rear textured `FORZA_LampCover`; **`139` cars** receive `g_texCoverEmitMap` (`238`
    per-function maps total: `49` cars with 1 map, `81` with 2 maps, `9` with 3 maps; `13` bezel-only /
    unlit rear covers). Per-car total emit DDS size: `p50 = 42.8 KiB`, `p90 = 72.7 KiB`, `max = 213.5 KiB`.
  - Unbound cover triangles (`lb == 0`): **`0 / 70`** routed to any emit map; `2,068` non-emitting-function
    cover triangles stay on the `M_max = 0` base MACO (`0.000` at all mip levels `0..N`).
  - Review cars (mip-0 decoded DXT5 `M_emit` sum / true uncompressed `M_forza` sum on LOD-1 triangles):
    - `FH1:ULT_GTR_12`: brake `97.2%`, reverse `95.6%`, unlit tail housing `0 / 198` (`0.0%` at all mips).
    - `FM4:FER_360_99`: reverse `93.7%` (`n=102`, `max 0.106`), tail `102.4%` (`n=674`).
    - `FM4:LOT_EspritTurbo_80`: indicator `0 / 478` (`0.0%` at all mips `0..N`), reverse `63.4%`, tail `73.4%`.
    - `FM4:FOR_CountrySquire_66`: reverse `100.9%` (`n=144`), tail `98.2%` (`n=96`), braking `53.9% -> 99.7%`.
    - `FM4:AMC_Gremlin_73`: reverse `83.7%` (`n=116`), tail `92.7%` (`n=144`), braking `44.2% -> 91.8%`.
  - Braking-in-shadow mip-0 decoded DXT5 vs true uncompressed Forza Xenos on `tail`/`brake` LOD-1 cover
    triangles (`121` cars):
    - Before (v2): `p10 = 11.1%`, `p50 = 42.6%`, `p90 = 72.7%` (`75 / 121` `< 50%` of Forza;
      `FER_512TR_91` `1.7%`, `ACU_NSX_05` `22.8%`, `CHE_CorvetteZ06_02` `23.7%`, `MAZ_RX7_90` `45.1%`).
    - After (v3, decoded DXT5): `min = 88.5%`, `p10 = 96.8%`, **`p50 = 99.6%`**, `p90 = 101.0%`,
      `max = 142.7%` (`9 / 121` `< 95%` and `2 / 121` `> 105%` from DXT5 4×4 block rounding at narrow
      bezel transitions; `FER_512TR_91` `98.2%`, `MAZ_RX7_90` `98.2%`, `CHE_CorvetteZ06_02` `96.2%`,
      `ACU_NSX_05` `96.9%`, `FOR_CountrySquire_66` `99.7%`, `ULT_GTR_12` `99.2%`).
- **Verification:**
  - `upvh lint` passes (`0 problem(s)`) on all 12 build-check cars (`MAZ_RX7_90`, `FER_512TR_91`,
    `ACU_NSX_05`, `CHE_CorvetteZ06_02`, `ULT_GTR_12`, `FER_360_99`, `LOT_EspritTurbo_80`,
    `FOR_CountrySquire_66`, `AMC_Gremlin_73`, plus controls `MAZ_RX7_97`, `BMW_M5_12`, `AUD_R8GT_11`).
  - `render_compare diff` (`out/rc/lamp-cover-751`, `origin/master` `6331da5a` vs clean code commit
    `47adc86f`): `12 changed (7 drawn differently, 5 alike)`:
    - 7 target/review rear-cover cars change strictly on rear lamps (`CHE_CorvetteZ06_02` 53%/50%,
      `AMC_Gremlin_73` 41%/29%, `FOR_CountrySquire_66` 40%/37% improving score `7.191 -> 5.94`,
      `LOT_EspritTurbo_80` 24%/23%, `ACU_NSX_05` 17%/11%, `MAZ_RX7_90` 11%/10%, `FER_512TR_91` 10%/7%).
    - Deduplicating equivalent front/rear unlit `lights_glass` base MACOs keeps `ULT_GTR_12`
      kind-2 exterior `VEHC` at `0x27d000` (< `0x280000`, zero cabin-detail fallback) and `0%` drawn differently.
    - `ULT_GTR_12`, `FER_360_99`, and all 3 controls (`MAZ_RX7_97`, `BMW_M5_12`, `AUD_R8GT_11`) are `0%` drawn differently.
  - Paired headless VM `-Lights -Palette 0` captures on the final shader bytecode & newly built
    v3+v2-compat `dsfcars.asi` (`vm1-20261217-235917` before [`6331da5a` v2 covers] vs
    `vm1-20261218-001053` after [`94816ad1` v3 per-function XY covers], both `stage=finished`,
    `crashed=False`): confirms both v2-cover and v3-cover archives run cleanly on the v3 ASI, and
    confirms vivid, crisp taillight/brake/reverse glow on `MAZ_RX7_90` (matching the `detail_glass_red`
    CHMSL), `FER_512TR_91` (glowing red horizontal bars behind the slats in day & dusk vs dead-black
    before), `ACU_NSX_05` (matching the spoiler brake light, zero reverse-lamp bleed), and
    `LOT_EspritTurbo_80` (bright red braking & white reverse with zero bleed into the unlit indicator),
    while control `MAZ_RX7_97` remains identical.

### 10. Rear `FORZA_LampCover` draw order, straddling-cover slicing, emit-priority binding, and `lights_gls_*` preservation (confirmed-static + confirmed-runtime)

Follow-up investigation on `FM4:LOT_EspritTurbo_80` (where PR #751 noted `reverse 63.4%, tail 73.4%` and in-game shots showed horizontal black zebra stripes plus muddy brown-red outer amber indicators) and `FH1:BMW_M3E30_91` revealed four data-derived root causes across the 722-car roster (zero shader or ASI changes; `archive.lamp_shaders_v3` unchanged):

1. **Inverted `MODL` transparent draw order when `lights_glass` sits behind `detail_glass_*` (`dsf_materials.py`, `lamp_shaders.py`, `upvh.py`):**
   - Full-roster depth survey (722 cars): `58` `(car, end)` pairs have `>= 10` overlapping 5 mm pixels of `lights_glass` and `detail_glass_*`. On **`51 / 58`** (`50` cars after opaque-occlusion filtering), `detail_glass_*` is strictly outside `lights_glass` (e.g. `LOT_EspritTurbo_80` rear: `+4.01 mm` on `100.0%` of `15,915` 2 mm pixels; `VOL_242Turbo_83` `+1.36 mm`, `MAS_Ghibli_97` `+0.99 mm`, `BMW_M5E39_03` `+1.52 mm`, `FER_360_99` `+1.95 mm`, `FOR_MustangBoss302_13` `+4.85 mm`, `ULT_GTR_12` `+20.95 mm`).
   - Previously `optics_order` fixed `mul=0, refl=1, cover=2`, so inner `lights_glass` (`a = 0.9`, `a_lin = 0.99` on Esprit) drew over outer `detail_glass_*`, wiping out 99% of the outer lens tint and Fresnel clearcoat.
   - `_resolve_cover_behind_lens()` measures mutually visible 3D depth on overlapping 5 mm pixels per end and sets `CoverSpec.behind_lens = True` (`optics_order = -1`, drawing before `mul=0, refl=1`; outer covers remain `2`). Only `2` cars (`ALF_Spider_86`, `BMW_M5_95`) split into 2 textured `CoverSpec`s; max transparent submodels per LOD stays `12 < 16`; `ULT_GTR_12` keeps 1 unlit base spec (`0` VEHC bloat). `upvh._check_optics_modl` accepts `inner cover <= mul <= refl <= outer cover <= glass`.
2. **Watertight plane-slicing of straddling rear `lights_glass` covers (`lights.py`, `dsf_materials.py`, `conversion.py`):**
   - On `LOT_EspritTurbo_80`, `taillightL/R / lights_glass` uses horizontal strip triangles (`x_span = 0.451 m`) spanning `indicator | tail | reverse | inner`. Because DSF binds one `s9.byte2` (`light_id + 1`) and one emit MACO per triangle, `46 / 64` emitting cover tris straddled `tail` and `reverse`, alternating `lb` per triangle and producing horizontal black zebra stripes (`tail` `64.2%`, `reverse` `61.4%`).
   - `_split_straddling_rear_covers()` detects straddling rear `lights_glass` covers via rasterized behind-cover `lb` overlap (`z_cov >= z_bak - 1e-4`) and slices only straddling triangles watertightly (shared-edge vertex cache, zero T-junctions, area conserved to `1e-6 m^2`) along backing-lamp XY boundaries across all drawn LODs, remapping `Texturing` ownership via `remap_split_triangles()`.
   - Full-roster impact: **`37` cars** sliced (`0` errors on all 722 cars). On `LOT_EspritTurbo_80`, `tail` coverage rises **`64.2% -> 99.1%`** (`8043 / 8114`), `reverse` rises **`61.4% -> 100.0%`** (`1376 / 1376`, DDS shrinks `43.8 KiB -> 22.0 KiB`), and `indicator` stays `0 / N` (`0.0%`).
3. **Emit-priority rear cover binding (`lights.py`):**
   - On `16` cars (`FER_360_99`, `TOY_CelicaSSI_03`, `FOR_Mustang_95`, `LAM_MurcielagoLP640_07`, `CHE_Corvair_69`, `MER_C32AMG_04`, `PEU_206RC_04`, etc.), non-emitting `textured_reflector` bezels slightly ahead of `reverse_light` stole rear `lights_glass` triangles in `_inside_xy_batch()`.
   - `bind_native_optics()` now probes emitting rear backing triangles (`COVER_EMIT_TECHNIQUES`, strictly behind cover `depth > -1e-4`, centroid + 3 vertex-inset points) before falling back to non-emitting reflectors. Roster cover holes (`ok < 99%` or `>= 20 px` missed) drop **`28 -> 13`** (and 2 of those 13, `TOY_Aygo_11` tail `0% -> 52.2%` and `PEU_206RC_04` reverse `0% -> 89.3%`, are newly recovered lamps).
4. **Explicit FH1 `lights_gls_indicator_*` and `lights_gls_reverse_light` preservation (`lights.py`):**
   - In Forza FH1, `lights_gls_indicator_left/right` and `lights_gls_reverse_light` are explicit outer lamp-glass shaders emitting only `IndicatorLightColor` / `ReverseLightColor` (US-spec all-red indicators like `VW_Beetle_04` already promote to `BRAKE_IND` via `RED_INDICATOR_SHARE`).
   - Previously `lights.py`'s per-triangle `r.seen == "red"` rule stripped shadowed-orange lens ribs (`BMW_M3E30_91`: `14 / 93` tris per side at hue `4.1°–9.3°`, `PEU_205T16_84` `32 / 81`, `HON_CRXsi_91` `26 / 80`, `LAM_Countach_88` `12 / 38`, `LAM_MiuraP400_67` `34 / 50`, `LAN_DeltaS4_86` `15 / 38`) and hairline reverse seams (`BMW_M3E30_91`: `2 / 18` tris per side; `NIS_SilviaSpecR_00` `2 / 8`; `FER_355Challenge_95` `2 / 22`) onto `tail`/`brake` across **`18` FH1 cars**, producing bright glowing stripes across unlit amber indicators and dark cuts/brake slits across reverse lenses.
   - Skipping `lights_gls_indicator_*` and `lights_gls_reverse_light` in the per-triangle red-reassignment loop fixes all `18` FH1 cars while keeping `VW_Beetle_04` as `BRAKE_IND` and all `#103` reflector/bulb cases intact. (A separate daylight yellow/brown blotch + inverted alpha hole on `BMW_M3E30_91`'s amber indicators comes from `dsf_materials.lamp_hue` `r > 1.6 * g` in legacy `matched_lamp_texel` and is tracked in issue #783.)
- **Verification:**
  - `render_compare diff` (`out/rc/esprit-taillights`, `08954026` vs `e648bb81`, 10 cars): `8 changed (4 drawn differently, 4 alike), 2 unchanged` — `LOT_EspritTurbo_80` (80%/68% rear_lamps), `MAS_Ghibli_97` (83%/78%), `FOR_MustangBoss302_13` (22%/21%), `BMW_M3E30_91` (2% `rear3q day_lit`); `TOY_CelicaSSI_03`, `VOL_242Turbo_83`, `ULT_GTR_12`, `FER_360_99` drawn alike on `day`/`day_lit` (reverse not lit in `day_lit`); controls `MAZ_RX7_90` and `MAZ_RX7_97` unchanged; `upvh lint` `0 problem(s)` on all 10 cars.
  - Paired headless VM `-Lights -Palette 0` captures (`vm1-20261219-002140` before [`08954026`] vs `vm1-20261219-003219` after [`e648bb81`], both `stage=finished`, `crashed=False`, 5 cars): confirms `LOT_EspritTurbo_80` zebra stripes completely eliminated on both brake and reverse and outer amber indicator restored; confirms `BMW_M3E30_91` glowing pink indicator stripe and reverse brake slit/cut completely eliminated across day/dusk run, brake, and reverse; confirms `FOR_MustangBoss302_13` and `TOY_CelicaSSI_03` clean; confirms control `MAZ_RX7_90` identical.

### 11. Derived opaque `Lights` RGB (Xenos PWL × ClearDay `paint.knee`) and all-technique emission alpha (confirmed-static + confirmed-runtime, #783)

Legacy `matched_lamp_texel` / `_convert_lights_batch()` (`dsf_materials.py`) split every opaque `fm.LIGHTS` texel at the fitted hue threshold `is_red = (r > 1.6 * g) & (r > 1.6 * b)` (`hue < 37.5°`): pixels below `37.5°` were darkened by `_LENS_Y_RED * red_lens_scale` (~0.5×) while hotter amber pixels stayed at `1.0×`, and non-tail emitting techniques (`indicator_*`, `lights_gls_indicator_*`, `reverse_light*`, `lights_gls_reverse_light`, `slorange`, `slin*orange`, `drl*`, `fogwhite`) fell through to `LAMP_CURVES["red"]` vs `LAMP_CURVES["amber"]`, cutting an inverted dark alpha hole inside brighter amber centres (e.g. `BMW_M3E30_91` `lights_gls_indicator_left/right`: `raw=(255, 85, 0, 201)` vs hotspot `(255, 165, 0, 201)` split into darkened brown-orange `A ≈ 112` vs bright yellow `A ≈ 52`; `VW_GolfGTi16vMk2_92`: checkerboard noise across both unlit and lit indicators).

1. **Derived unlit opaque `Lights` RGB (`dsf_materials.py`: `_clear_day_knee_batch`, `_derived_lamp_rgb_batch`, `derived_lamp_rgb`, confirmed-static):**
   - For every opaque `fm.LIGHTS` / `fm.LIGHTS_REAR[#N]` texel when `native_optics=True`: decode Forza's `Lights.xds` bytes via Xbox 360 Xenos hardware `PWLGammaToLinear(b)` (section 1), scale linearly by DSF ClearDay's exact unclipped, non-blooming albedo ceiling `paint.knee(L)` (`research/paint-re.md` section 7: ClearDay `2F0359F4` Reinhard `W = 5`, `exposure(La = 0.2) = 1.625`, `LIGHT_SUN = 3.0` grade ceiling and `0CFF7616` bright-pass saturation ceiling `(1 + La + 0.5) / Y601(h) / 3.0`), and encode to D3D9 sRGB (`paint.encode_srgb`).
   - `albedo = L * paint.knee(L)` is homogeneous of degree 1 along every constant-hue ray, preserves exact linear chromaticity `R:G:B`, is `C^∞`-smooth everywhere on `(0, 1]^3` with zero hue threshold (pure red `cap = 0.2569` -> `sRGB 139`, white `cap = 0.5667` -> `sRGB 198`, smooth transition across amber `0.28..0.38`), and prevents direct-sun bright-pass clipping/bloom on unlit reflectors (`#115`).
   - Backing texels behind native `FORZA_LensMultiply` (`_apply_lights_overrides` `_native_mul_mask`) decode exact `PWL_TO_SRGB_LUT[texels_in]` so both lens (`LIGHTS_RAW`) and backing share Xenos PWL linear space without double attenuation.
   - Note: multiplying unlit RGB by Forza's `PaintScale` alone without `CubeScale * E^2` (Open item 5) crushes `tail_light` (`PaintScale = 0.3, CubeScale = 0.9`) and `tail_light2` (`PaintScale = 0.01, CubeScale = 0.6`) to near-black; `PaintScale` + `CubeScale * E^2` remains tracked under Open item 5 and `#166`/`#422`.
2. **Derived Forza-to-DSF emission alpha across all non-headlamp emitting techniques (`lamp_shaders.py`: `OTHER_LAMP_GLOW_DEFAULTS`, `LAMP_GLOW_DEFAULTS`, `lamp_glow_scale`; `dsf_materials.py`: `_collect_native_lamp_tris`, `_native_rear_lamp_glow`, `_scan_lights_uv_ownership`, confirmed-static):**
   - Probing all FH1 & FM4 non-headlamp emitting techniques in `shaders_v16.fxobj` + shared `Normal.xml` via `tools/re/forza_lens.py` confirms:
     - **FH1** emits `Colour_lin * (A_raw / 255.0)` across every emitting technique (`indicator_*` shader default `1.0`, `lights_gls_indicator_*` `Normal.xml` `(1.0, 0.28, 0)` sRGB -> `(1.0, 0.0637, 0)` linear, `reverse_light` `1.0`, `lights_gls_reverse_light` `Normal.xml` `0.6` sRGB -> `0.31855` linear, `slorange`/`slin*orange`/`drl*`/`linred`/`rinred`/`brkreverse` `1.0`, `fogwhite` `0.8`).
     - **FM4** emits `Colour_lin * PWLGammaToLinear(R_raw)` on `tail_light*` and `reverse_light*` (`A` ignored; `ReverseLightColor = 1.0`).
   - `set_native_lamp_tris(sections, lamps)` records every finest-LOD opaque `Lights` / `LIGHTS_REAR[#N]` emitting and non-emitting (`lights_gls_noemit`, rear planned `FM4_NO_GLOW`) triangle alongside its finalized `LampPlan.slots` `(dsf_type, dsf_colour)` so `lamp_glow_scale()` divides Forza's linear emission by Driver.exe `0x008A78E0`'s exact live `VEH_COLOUR_BOOST * LAMP_COLOUR[b2].r * level` (automatically matching US-spec red indicators promoted to `0x19`/`0x1A` and shared/fallback slots).
   - `_scan_lights_uv_ownership` / `_assign_rear_buckets` protect front non-derived lamps (`HEAD` + front reflectors + `lamp_raw`) in `_front_lights_uv` while packing all `LAMP_GLOW_DEFAULTS` emitters (front and rear) into `fm.LIGHTS` or `fm.LIGHTS_REAR[#N]` whenever UV scales conflict (max 5 extra buckets across 722 cars, 0 extra MACOs/submodels).
- **Verification (723-car offline survey, `render_compare diff`, and paired VM `-Lights`):**
  - 723-car offline survey: `722` cars (`11,291` subs) updated to derived opaque RGB, `632` cars (`2,158` subs) gain derived emission alpha on indicators/reverse/sidelights/DRLs/fog, `322` amber subs across `108` cars previously split across `r = 1.6 * g`, amber alpha inversions (`> 20` alpha drop on hotter yellow side) drop **`23 -> 0`**. (1 FM4 car, `MAZ_FamiliaMazdaspeed_01`, uses `white_brake` whose exact shader factor stays undecoded and remains on fallback.)
  - `render_compare diff` (`out/rc/lamp-hue-783`, 8 cars: `BMW_M3E30_91`, `AUD_SportQuattro_83`, `VW_GolfGTi16vMk2_92`, `LAN_DeltaS4_86`, `DEV_GTX_10`, `AUD_TTRS_10`, `LOT_EspritTurbo_80`, `MAZ_RX7_97`; `upvh lint` `0 problem(s)` on all 8): `AUD_TTRS_10` improves `2.318 -> 1.194` (fixing `"front_lamps: flat glow by day"` via derived `drlwhite`), `DEV_GTX_10` improves `2.09 -> 1.955` (rear structure `0.728 -> 0.772`), `LOT_EspritTurbo_80` `4.778 -> 4.763`, `MAZ_RX7_97` `1.876 -> 1.864`, `BMW_M3E30_91` rear structure `0.765 -> 0.921` (`side day`) / `0.751 -> 0.786` (`rear day`), `AUD_SportQuattro_83` front amber structure `0.352 -> 0.646`.
  - Paired headless VM `-Lights -Palette 0` captures (`vm1-20261219-015636` before [`d0bfcf99`] vs `vm1-20261219-020718` after, both `stage=finished`, `crashed=False`, 5 cars: `BMW_M3E30_91`, `AUD_SportQuattro_83`, `VW_GolfGTi16vMk2_92`, `DEV_GTX_10`, `AUD_TTRS_10`): confirms the jagged bright-yellow blotch on `BMW_M3E30_91`'s outer amber indicators and checkerboard splitting on `VW_GolfGTi16vMk2_92`'s unlit & dusk-lit (`lights-3-16b.png`) amber indicators are completely eliminated, `BMW_M3E30_91` reverse glow drops from nuclear bloom to crisp white (`alpha = 14`), `BMW_M3E30_91` `TEXC` indicator alpha on `lb=4, 7` moves from `[52, 112]` (inverted hole) to uniform `[80, 81]`, `DEV_GTX_10` unlit tail housing lifts cleanly, and `AUD_TTRS_10` stays deep rich red with zero pink washout.

### 12. Front `FORZA_LampCover` (`lights_glass`) `g_texCoverEmitMap` and coloured-turn-signal `_bare_head_units` exclusion (confirmed-static + confirmed-runtime)

Investigation of front headlights across `FH1:BMW_M3E30_91`, `FM4:LAN_037Stradale_82`, the full BMW roster, and all 723 cached cars revealed two data-derived front-lamp bugs (zero shader, ASI, `geometry.py`, or `car_render.py` changes; `archive.lamp_shaders_v3` unchanged):

1. **Front textured `FORZA_LampCover` (`lights_glass`) blocking 89%–99.7% of front headlamp/fog emission (`dsf_materials.py`, `forza2dsf/conversion.py`):**
   - `Texturing.build_cover_emit_maps()` (section 9) previously processed only rear covers (`z_forza > mid_z_forza`) and left front `lights_glass` covers with `M_max = 0.0`.
   - Across the 723-car roster, `89` cars have front textured `lights_glass` (`a_0 = 0.70..0.95` -> linear transmission `(1 - a_0)^2 = 0.0025..0.09`), crushing backing front headlamps and fog lamps to 0.3%–11% (e.g. `FM4:BMW_M5_95` `a = 0.89 -> 1.2%`, `FM4:BMW_M635CSi_84` `a = 0.70 -> 9.0%`, `FH1:BMW_M3E30_91` lower bumper `bumperFa/head_light` behind `bumperFa/lights_glass` `a = 0.80 -> 4.0%`, `FH1:TOY_SupraRZ_98` `a = 0.90 -> 1.0%`, `FM4:VOL_850_97` `a = 0.90 -> 1.0%`, `FM4:BMW_850CSi_96`, `FM4:BMW_M1Design_81`, `FH1:RUF_Yellowbird_87`, `FM4:DOD_Dart_68`).
   - Meanwhile, `FORZA_LampCover` v3 (`lamp_shaders.py`) already gates emission by `emUV.z = step(p0.z, g_v4CoverEmitParams.y)`. Setting `g_v4CoverEmitParams.y = max_z_dsf + 1.0` on cloned front per-function cover MACOs (`front_head`, `front_indicator`, ...) evaluates `step(p0.z, max_z_dsf + 1.0) == 1.0` for all front cover triangles without touching the shader bytecode, while keeping `M_max = 0.0` on unlit front covers (`lb == 0` or unlit bumper reflectors).
   - **Pre-cover target derivation (zero fitting):**
     - Front `LAMP_GLOW_DEFAULTS` emitters behind `lights_glass` (FH1 `indicator_*`, `slorange`, `drl*`, `fogwhite`) already have decoded Forza linear pre-cover emission `sc * mask`, identical to rear lamps.
     - Front post-cover DSF targets (`lenses.day_glow()` headlamps and non-derived front lamps behind `lights_glass`) target DSF's post-cover `m_dsf` (`alpha / 255` of `DSF_HEAD_LIN`). Rasterizing the front cover's exact straight-on Forza transmission `T_cov = (1 - a_0)^2` on the `(eh, ew)` grid and dividing `m_dsf` by each lamp's emission-weighted mean transmitting cover transmission `T_lamp = mean(T_cov[T_cov > 1e-6])` recovers exact average post-cover energy `(1 - a)^2 * (m_dsf / T_lamp)` plus Forza's `sqrt`-RT cross-term `2 * a * (1 - a) * sqrt(coverRgb * m_emit * lc)` while excluding opaque `a_0 == 1.0` stencil borders (preventing per-pixel `1/(1 - a_0)^2` blow-ups on `GlassMaxOpacity = 1.0` cars such as `RUF_Yellowbird_87` [`M_max = 20.14`] and `FER_365GTB4_68` [`M_max = 12.1`]). Intact covers emit cleanly; shattered covers (`decalA -> 0`) reveal unmodified bare `day_glow` backing; lights-off (`lc = 0`) adds `0`.
     - **Single opaque-cover exception in Forza data:** `FM4:POR_CarreraRS_73` (`glassLHL/RHL/lights_glass`, `140` tris/side) has `Lights.xds` `alpha = 196/255 = 0.7686` with `GlassMaxOpacity = 1.0`, `FresnelIndex = 3.211` (`F0 = 0.2757`), `FresnelScalar = 1.0`, giving `a_0 = min(0.7686 + 0.2757, 1.0) = 1.000` (`T_cov = 0.0` on 100% of headlight pixels — identical to `BUI_GSX_70` rear in section 9). `T_lamp <= 1e-4` cleanly returns `None` with zero division-by-zero or artificial floor.
2. **Coloured front turn-signal covers and reflectors promoted to white `0x1D` headlights (`lights.py`):**
   - `lights._bare_head_units()` promotes `textured_reflector` triangles inside front `glass`/`lights_glass` cover boxes to `0x1D` headlights for cars whose headlamps lack `head_light`/`oldhead` (e.g. `FOR_MustangGT_05`, `#158`).
   - Previously it accepted any front `lights_glass` cover regardless of tint and any reflector regardless of diffuse colour, turning amber corner turn-signal reflectors into bright white `0x1D` headlights on `6` cars (`FM4:BMW_M635CSi_84` `104 -> 0` tris behind orange `lights_glass`, `FM4:BMW_E36M3_97` `150 -> 0` behind clear glass over an amber housing with a silver rim, `FM4:AMC_Pacer_77` `216 -> 0`, `FH1:FOR_FocusRS500_10` `104 -> 0`, `FM4:LEX_GS350_13` `110 -> 0`, `FM4:MAS_GranTurismoMC_10` `36 -> 0`) and trimming stray amber edge triangles on `7` white-headlight cars while preserving all `16` genuine bare-headlight cars (`FOR_MustangGT_05` `236 -> 236`).
   - `_is_coloured_lamp_cover()` excludes red/amber textured `lights_glass`/`lights_gls_noemit` covers (never excluding untextured plain `glass` whose UVs ignore `Lights.xds`, nor selective-yellow covers), and `_filter_bare_head_reflectors()` drops any candidate reflector subsection whose candidate triangles have red/amber mean diffuse RGB (`texel_class((*mean[:3], 255)) in ("red", "amber")`, handling `alpha == 0` FM4 reflectors and clear-lens corners with chrome trim) as well as individual red/amber triangles in shared white reflectors.
- **Verification (723-car offline survey, `render_compare diff`, and paired VM front shots):**
  - **723-car offline survey (`0` errors):** `68` cars gain front `g_texCoverEmitMap` maps (`65` `front_head`, `7` `front_indicator`; `21` front `lights_glass` cars cleanly skipped for unlit bumper reflectors or `POR_CarreraRS_73`'s `a_0 = 1.0`). Max worst-case transparent submodels per LOD across all 723 cars is `13 < 16`. `_bare_head_units` filters `13 / 22` cars (`6` false turn-signal cars drop to `0` tris, `7` white-headlight cars trim amber edge tris, all `16` genuine bare-headlight cars preserved).
  - **`render_compare diff` (`out/rc/headlights-front-cover-v2`, `4a60ab2a` vs `9edb576b`, 8 cars, `upvh lint` `0 problem(s)` on all 8):** `6 changed (6 drawn differently, 0 alike), 2 unchanged` — controls `FM4:LAN_037Stradale_82` and `FM4:BMW_M5E28_88` unchanged (`0%`); all `6` targets change strictly on `front_lamps day_lit` (`0%` off-state or rear changes): `BMW_M5_95` (`65%/64%`), `VOL_850_97` (`39%/36%`, score `6.522 -> 3.522`, fixing `"front_lamps: no glow day lit"`), `BMW_M635CSi_84` (`30%/22%`), `BMW_M3E30_91` (`19%/14%`, bumper fogs lit with zero bleed onto upper amber reflectors), `BMW_E36M3_97` (`18%/11%`, corner turn signals no longer glow white), `TOY_SupraRZ_98` (`16%/8%`, score `8.757 -> 5.757`, fixing `"front_lamps: no glow day lit"`).
  - **Paired headless VM `-Palette 0` captures (`vm1-20261219-054732` before [`4a60ab2a`] vs `vm1-20261219-055221` after [`9edb576b`], both `stage=finished`, `crashed=False`, 7 cars: `BMW_M635CSi_84`, `BMW_M5_95`, `BMW_M3E30_91`, `BMW_E36M3_97`, `TOY_SupraRZ_98`, `VOL_850_97`, `LAN_037Stradale_82`):** confirms bright, crisp day and night headlights on `BMW_M635CSi_84` (inner pair lit, outer bowls & amber corners dark), `BMW_M5_95` (all 4 round bowls lit vs dead-dark before), `BMW_M3E30_91` (all 4 main round headlamps unchanged + lower bumper fogs now lit with zero bleed), `BMW_E36M3_97` (white-glowing corner turn signals eliminated), `TOY_SupraRZ_98` (all 6 projectors lit vs dark before), and `VOL_850_97` (crisp headlights vs dark before), while control `LAN_037Stradale_82` stays identical (outer low beams lit, inner high-beam reflectors dark).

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
