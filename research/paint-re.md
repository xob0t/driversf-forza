# How DSF draws car paint, and what Forza's paint data means (reverse engineering, round 2)

Updated: 2026-12-19

How Driver: San Francisco PC 1.04 turns a palette entry into paint on screen by day: the
paint shaders' maths, the runtime constants they get, the post chain after them, and what
Forza's colour data (`Combo_Colors`, the paint shader settings) holds. Each formula has its
evidence and a confidence level, as in `lights-re.md`: `confirmed-static` (read in the
disassembly or the data files), `confirmed-runtime` (read back from the running game, with the
run folder), `inferred` (follows from the above, not checked directly). Sections 5 and 6
record the original mapping. Section 7 updates the palette, albedo and second specular
with evidence from both games (#528). Section 8 covers the dark and bright limits of
that mapping and the live transmission of the paint under the clearcoat (#414, #733).

Round 1 (`lights-re.md`, #365) supplied the shader extraction (`tools/re/gpch.py`, the dumps
of the 198 vehicle programs), the post chain (exposure, Reinhard, grade, sRGB) and the mood
table. This round reused its dumps of GPCH 14 to 31 and its post-chain code
(`lamp_model.exposure`, `tonemap`, `srgb`); it did not re-extract anything.

Tools added with this note (`tools/re/`):

- `paintprobe/`: a research plugin (`paintprobe.asi`, `build.ps1`; never installed). It hooks
  `Direct3DCreate9`, creates the device without `D3DCREATE_PUREDEVICE` so state can be read
  back, and for every draw whose pixel shader is a paint, chrome or glass program (by DSF
  Enhanced's FNV hash of the bytecode) logs the pixel constants c0..c55, the vertex constants
  (panel transforms c0..c11, camera c96..c111), the sRGB-read state and the textures of
  samplers 0..5. Every few seconds it also writes the scene target the paint went into (PFM,
  linear float), the back buffer (BMP) and the textures at samplers 1 and 2 (environment and
  light map). `[probe] hooks=` picks how it hooks (below, "The probe").
- `paint_model.py`: the formulas as code. `curve` prints one palette entry's colour by angle,
  sun and shade; `log` the constants the probe read; `frames` rasterises the car's clean
  exterior with the game's own matrices, predicts every paint pixel and compares it with the
  dumped frame; `target` gives the albedo that shows a Forza swatch (the mapping in section
  6); `grade` fits the colour grade across channels from dumped frame pairs
  (`paint_grade.json`). `screen` uses the game's own grade LUT, read from `DSF_GAME_DIR`
  (`dsfforza.convert.paint.grade_lut`), and falls back to that fit.
- `forza_paint.py`: Forza's paint settings per car colour, read from the disc images in place
  (`survey`).

## The whole chain in one place

Per paint pixel of the player's car (GPCH 26), linear light, ClearDay as the game sets it:

```text
f      = 0.01 + 0.99 x max(1e-4, 1 - sat(N.E))^fresnelpower          (bias as stored)
A      = Tint2 + f x (Tint3 - Tint2)                                   the paint's albedo
D      = PSSM shadow x (1 + 0.66 (ao - 1))                             1 in the sun, 0 in shadow
light  = ao x ((upper + lower)/2 + (upper - lower)/2 x N.a)  +  max(N.(-L), 0) x sun x D
spec   = D x 0.565 x vehSpec x ( (R.E)^1500  +  s2i x (R.E)^s2p x A )   R = reflect(specDir, N)
refl   = sat(0.565 x max(0.025, sat(1 - N.E)^cfp - 0.5) x reflAmount
             x (0.638 D + 0.112 ao + 0.25) x 3 x env(R))               env = last frame's scene
HDR    = min(light x A + spec + refl, 6)
screen = sRGB(LUT16(Reinhard(e x HDR)))                                e 1.5..2 (lights-re.md)
```

With the ClearDay values (`sun` (3, 2.92, 2.55), `vehSpec` (40, 39.1, 30.2), ambient
`lower` (0.307, 0.347, 0.4) / `upper` (0.602, 0.687, 0.8)), a panel facing the sun gets about
3 times its albedo in linear light and one turned away from it 0.3 to 0.8 times (`ao` is
the vertex AO; the player car's light map is white, so the ambient amount is `ao`); the
reflection is a few percent of the pixel until the panel is seen at a steep angle. The palette colours are
linear albedos; nothing between the palette and the pixel gamma-corrects them.

## 1. The paint shaders

### Which program draws paint (confirmed-static, confirmed-runtime)

The shared paint materials and their eight passes (`gpch.py materials`):

| Material | Passes 0..7 | Used by |
| --- | --- | --- |
| `GLOBAL_Chassis` | 14 15 2 16 17 18 19 7 | the full entry: traffic, parked cars, the player's car when it isn't the clean exterior |
| `GLOBAL_Chassis_LOD1` | 26 27 10 28 29 30 31 32 | the clean exterior: the car the player drives (`vehicle-model.md`) |

The colour passes differ only in extras: pass 0 (14, 26) is the paint; pass 1 (15, 27) adds
the damage decal (`g_samDecalNormalMap`) and the Shift highlight; 16 / 28 the highlight
alone; 17 / 29 the decal alone; 18, 19, 30, 31 are the locked-zone versions (a progression
map instead of the reflection). The paint maths below is the same in all of them. The
exterior programs (26..29) add the shadow map (PSSM) and `g_hCustomFresnelPower`, and reflect
a spherical environment map instead of a cube map.

In the VM runs the probe saw pass 0 for the player's car (26) and traffic (14), and passes 1,
4 and 5 (15, 17, 18) for other traffic draws (run `vm1-20261030-152849`). The player car's
vertex shader at runtime is not GPCH 26's own (`8E0B446E`, not `905B712A`): DSF Enhanced
swaps in its own vertex shaders (DLAA jitter); its outputs and constant layout match, since
the projection below fits the frames to the pixel.

### The pixel shader, GPCH 26 (confirmed-static; constants confirmed-runtime)

Inputs from the vertex shader (`gpch026_vs_905B712A`): `v1` the normal after the panel
transform (object rotation included: the panel transforms carry the car's rotation), `v1.w`
the vertex sky / AO term (position.w / 4096), `v2` the eye vector (camera minus point),
`v2.w` linear fog, `v3` the light-map UV (world x, z times `g_vLightMapOffsetScale`), `v4`,
`v5` the eye and normal in camera space (for the environment map), `v6` the world position
(shadow map).

```text
N, E      = normalize(v1), normalize(v2)
fresnel   = g_fresnelbias + g_OneMinusFresnelbias x max(1e-4, 1 - sat(N.E))^g_fresnelpower
paint     = Tint2 + fresnel x (Tint3 - Tint2)                        c16, c17 = Tint3 - Tint2
tex       = g_samDiffuseMap(UV0)                                     the atlas paint block
A         = tex.r x (1 + tex.b x (paint - 1))                        CustomBRDFTinting_PS
A         = lerp(dirt colour, A, dirt mask); lerp(A, rust, rust mask)   no effect on a clean car
specMask  = tex.g x (1 - max(dirt, rust))
lm        = g_samLightMap(v3)
ambAmount = (lm.x x 0.4 + 0.6) x ao
dirAmount = lerp(PSSM, sat(2 lm.y), distance fade) x (1 + g_vDirectionalOcclusionAmount.x (ao - 1))
ambient   = ambAmount x (g_LightAmbVariationColBoundLower x N.(-g_LightAmbVariationDirection)
                         + g_LightAmbVariationColBoundUpper)
diffuse   = max(N.(-s_LightDirectionalDirection), 0) x s_LightDirectionalColour x dirAmount
R         = s_LightSpecularDirection - 2 (N.s_LightSpecularDirection) N
s         = max(R.E, 1e-4)
spec      = dirAmount x s_LightSpecularColour x specMask
              x (s^g_hSpecularPower + g_hSecondSpecularIntensity x s^g_hSecondSpecularPower x tex.b x A)
fr        = max(g_fCubemapFresnelMin, sat(1 - N.E)^g_hCustomFresnelPower + g_hReflectionFresnelBias)
shadowMod = dirAmount x g_vecShadowModifier.x + ambAmount x g_vecShadowModifier.y + g_vecShadowModifier.z
refl      = sat(specMask x fr x g_hCustomReflectionAmount x shadowMod x g_fTexMul2.z
                x g_samSphericalEnvMap(uv(R in camera space)) x g_hCubemapLuminanceBoost)
out       = (ambient + diffuse) x A + spec + refl
out       = lerp(out, s_FogColour, v2.w);  lerp(out, g_vec4FinalTintColour.rgb, .a)
oC0.rgb   = clamp(out, 0, 6)
```

The environment lookup (`uv`): the reflection of the eye about the normal in camera space,
`u = R.x / 2 + 1/2`, `v = 1 - (R.y / 2 + 1/2) - 0.5 x sat(WorldToCam[2].y)`, mapped into
`g_vec4ViewportBoundaries`.

GPCH 14 (the full entry) is the same paint, specular and lighting maths. It differs in three
places: no shadow map (the sun term is the light map's `sat(2 lm.y)` alone), a cube map
looked up along the world reflection vector, and a reflection Fresnel without the power,
`max(0.025, 1 - 0.5 - N.E)`. That is the exterior's term with `g_hCustomFresnelPower` 1, which
890 of the 946 vanilla entries use anyway.

The shared materials' own values (`GLOBAL_Chassis` / `_LOD1`, `out/re/matparams.py` over the
MARPs; the palette overrides the eight paint parameters):

| Parameter | Value | Note |
| --- | --- | --- |
| `g_hSpecularPower` | 1500 | the sun glint: a point about 2 degrees across |
| `g_fCubemapFresnelMin` | 0.025 | the reflection's floor (facing panels) |
| `g_hReflectionFresnelBias` | -0.5 | the reflection only grows where 1 - N.E > 0.5 |
| `g_hCubemapLuminanceBoost` | 1.2 / 1.0 | full entry / exterior |
| `g_vDirectionalOcclusionAmount` | 0.66 | how much the vertex AO darkens the sun |
| `g_fSkyReflectionPower` | 6 | a material parameter no paint shader reads |
| `g_vec4TintColour1_Alpha` | | in the palette, read by no shader (round 1 and `lights.md`) |

### The atlas texel (confirmed-static, sampler state confirmed-runtime)

Paint UV0 samples the shared atlas's paint block (`lights.md`, "Paint"). Its DXT1 blocks
there have the end points (255, 190, 255) and (255, 206, 255) with every texel at index 2,
so the texel is **(255, 198, 255)**, not the (240, 192, 240) `lights.md` gives. The game
samples it with sRGB decoding (`D3DSAMP_SRGBTEXTURE` 1 on sampler 0, every paint draw in
`vm1-20261030-152849`), so in the shader `tex = (1, 0.565, 1)`:

- **A = paint exactly.** The palette colour is the albedo, with no floor and no scale.
- `specMask` = 0.565 on a clean car: the specular, second specular and reflection are all
  scaled by it.

`harness/forza_render.PAINT_TEXEL` (render_compare's Forza reference) assumes 240 and takes
0.871 for the texel, so its paint is 13% darker than the car_render side it is compared with
(issue below).

### Fresnel: the DMC-12 note is right (confirmed-runtime)

`g_fresnelpower`, `g_fresnelbias` and the two colours reach the shader as stored in the
palette: c44 = the entry's power (15 for vanilla 126, 1.7 for 224, 10 for 133), c42 its bias,
c43 = 1 - bias, c16 colour 2, c17 colour 3 - colour 2 (every dump of
`vm1-20261030-152849`). N.E is the normal against the eye vector, so a low power mixes toward
colour 3 almost everywhere and a high one only at the edges, as `lights.md` ("The DMC-12 came
out black") found. The pixel comparison below confirms it in the frame: with the stored power
the model matches every angle bin of the seven cars, including entries with power 1.0
(147) and 1.7 (224).

### The terms by size (confirmed-runtime)

What each term contributes to the sunlit paint pixels of the five vanilla cars and the ported
F40 (share of the pixel's luminance, `paint_model.frames` over run `vm1-20261030-152849`):

| Car (entry 0) | View angle | Ambient | Sun | Specular (glint and sheen) | Reflection |
| --- | --- | ---: | ---: | ---: | ---: |
| 126 red, power 15 | facing / oblique | 14 / 20% | 51 / 69% | 41 / 4% | 5 / 7% |
|  | steep / edge-on | 14 / 15% | 50 / 37% | 0 | 36 / 49% |
| 224 white, power 1.7 | facing / oblique | 16 / 21% | 65 / 76% | 20 / 2% | 1 / 2% |
|  | steep / edge-on | 22 / 21% | 71 / 61% | 0 | 7 / 17% |
| 133 black, power 1.5 | facing / oblique | 14 / 14% | 54 / 52% | 8 / 2% | 24 / 32% |
|  | steep / edge-on | 4 / 2% | 13 / 5% | 0 | 84 / 93% |
| 147 silver, power 1.0 | facing / oblique | 18 / 21% | 73 / 75% | 8 / 1% | 1 / 2% |
|  | steep / edge-on | 20 / 15% | 63 / 48% | 0 | 17 / 37% |
| 205 blue, power 1.5 | facing / oblique | 16 / 21% | 68 / 76% | 18 / 1% | 1 / 2% |
|  | steep / edge-on | 21 / 18% | 67 / 49% | 0 | 12 / 33% |
| F40 port (`#c00000` on 126's template) | facing / oblique | 15 / 13% | 74 / 71% | 5 / 5% | 6 / 12% |

(Angle bins by N.E: facing above 0.75, oblique 0.45 to 0.75, steep 0.2 to 0.45, edge-on
below 0.2.)

So, for the clear coat (#345):

- **The reflection is off on panels that face the camera.** Its Fresnel term is
  `max(0.025, (1 - N.E)^cfp - 0.5)`: the floor 0.025 until N.E drops under 0.5, then at most
  0.5 at grazing. With the usual `reflAmount` 0.5, a facing panel reflects about 2% of the
  environment (0.565 x 0.025 x 0.5 x 1 x 3), an edge-on one about 42%. Forza's clear coat
  (section 5) reflects about 4.2% facing (Schlick with `FresnelIndex` 1.55, times
  `FresnelScalar` 0.9; round 3 confirmed the Schlick form by emulation for the glass shaders)
  and 90% at grazing, if the game's `reflectionScaler` is 1: twice DSF's facing reflection, on
  every panel.
- **The "sheen" is the second specular**, and it is tinted by the paint: `s2i x (R.E)^s2p x
  A x 40 x 0.565` around the mirror direction of `vehSpecularLightDirection`. With the common
  0.1 / power 5 it adds up to 2.3 A at the lobe's centre (sun and sky give the median sunlit
  panel 2.1 A), so near the highlight a panel shows its own colour at up to twice the
  brightness, not white.
- **The glint** (`(R.E)^1500 x 22.6`, white) is a point. With the sheen, the specular is
  more than half the diffuse on 0 to 13% of a frame's sunlit paint pixels (median 2%, 33
  dumps).
- **On the player's car the environment is the scene itself**: sampler 1 of GPCH 26 is a
  640 x 352 A16B16G16R16F render target (`T#6` in round 1's trace, the scene combined with the
  particles), read with the reflection vector in camera space. Traffic reflects a static
  256 x 256 DXT1 cube map (sRGB), times 1.2.

## 2. Runtime constants by day (confirmed-runtime)

Run `vm1-20261030-152849` (VM 1; archive `out/re/build/dngvehicles.sp`, a build of master
with seven ports; vanilla 126, 224, 133, 147, 205 and ports 1 (F40) and 3 (370Z), palette 0,
chase, nose, left and deck views):

```powershell
.\tools\wsb\run-series.ps1 -Vm -Archives out\re\build\dngvehicles.sp -Labels p345-master `
  -ProbeIds '126,224,133,147,205,1,3' -Palette 0 -Views 'nose,left,deck' -ShotSeconds 3 `
  -WaitSeconds 600 -Override 'paintprobe.asi=out\re\paintprobe.asi;paintprobe.ini=out\re\paintprobe.ini'
```

`paintprobe.ini`: `log=C:\Output\re-paint\paintprobe-%s.log`, `dir=C:\Output\re-paint\dumps`,
`dump_ms=2000`, `dump_start_s=45`, `dump_count=200`. Log and 122 dumped frames in
`%LOCALAPPDATA%\Temp\dsfforza-wsb\re-paint` (`paintprobe-20261030-152910.log`).

GPCH 26's constants in that world (`paint_model.py log`):

| Register | Name | Value | From |
| --- | --- | --- | --- |
| c5 | `s_LightDirectionalColour` | 3, 2.923, 2.554 | ClearDay `directionalLightColour` |
| c7 | `s_LightDirectionalDirection` | -0.25, -0.76, 0.6 | `directionalLightDirection` normalised |
| c6 | `s_LightSpecularColour` | 40, 39.125, 30.194 | `vehSpecularLightColour` |
| c8 | `s_LightSpecularDirection` | -0.384, -0.768, 0.512 | `vehSpecularLightDirection` normalised |
| c11 | `g_LightAmbVariationColBoundLower` | 0.147, 0.170, 0.2 | (`ambientColourUpperBound` - `LowerBound`) / 2 |
| c12 | `g_LightAmbVariationColBoundUpper` | 0.454, 0.517, 0.6 | (upper + lower) / 2 |
| c10 | `g_LightAmbVariationDirection` | -0.25, -0.76, -0.6 | the hemisphere's axis (N.(-c10) = 1: the upper bound) |
| c9 | `g_vDirectionalOcclusionAmount` | 0.66 | material |
| c13 | `g_hSpecularPower` | 1500 | material |
| c24 | `g_fTexMul2` | 1, 1, **3**, 1 | .z = `vehEnvmapmultiplier` 3 |
| c47 | `g_vecShadowModifier` | 0.638, 0.112, 0.25 | |
| c41 | `g_hCubemapLuminanceBoost` | 1.0 (exterior), 1.2 (full) | material |
| c46 | `s_FogColour` | 0.646, 0.767, 1 | ClearDay `fogColour` |
| c22 | `g_vec4FinalTintColour` | 1, 1, 1, 0 | off |
| c45 | `g_vecDirtinessDecalControl` | 0, 0, 2, 0 | clean |

Before the world loads (the front end) the same programs get a neutral set: sun 1.5 white,
ambient 0.3 / 0.7 grey, shadow modifier (0.511, 0.239, 0.25), fog (1, 0.85, 0.79).

Samplers of the player's car (GPCH 26): s0 the atlas (DXT1, sRGB read), s1 the scene copy
(640 x 352 half float, linear), s2 a 4 x 1 white light map (so `ambAmount` = ao and the sun
term is the shadow map alone near the camera), s3 the 3072 x 3072 shadow map, s4 the dirt
map. Traffic (GPCH 14): s1 the cube map, s2 the city's 528 x 528 light map (sun occlusion by
buildings), s3 dirt.

## 3. Colour space and the screen (confirmed-runtime)

- **Palette colours are linear albedos.** Colour 2/3 are multiplied with linear light in a
  16-bit float target (the atlas texel is sRGB-decoded to 1.0, so it doesn't change them), and
  the post chain encodes sRGB at the very end (`lights-re.md`). There is no exposure or curve
  of their own.
- **Exposure and tone curve** (round 1, used as is): `e = 2 + (1.5 - 2) x sat(1.5 - 0.3 / (2
  La))` with ClearDay's `HDRTonemapOffset` 2 and `middlegrey` 1.5. In these frames La (the log
  average of the scene) was 0.07 to 0.32, so e = 1.5 to 1.9. Then Reinhard on Rec. 709
  luminance with white W = 5: `c = HDR x e (1 + e L / 25) / (1 + e L)`.
- **The colour grade desaturates** (confirmed-runtime). The grade is a 16³ A8R8G8B8 volume in
  `media/SfxMisc.fchunk` ("The grade" below); it mixes channels. Round 1's per-channel fit of
  it is off by 25 to 45 / 255 on saturated paint: a red pixel's green and blue come out on
  screen at 67 to 110, where the per-channel fit gives 36 to 87 (126 and the F40, every angle).
- **What "the shown colour" is.** On screen a paint shows its albedo times the light on each
  panel, through the exposure, the Reinhard curve and the grade. The light factor (HDR of the
  sun and ambient terms over A) on the sunlit paint pixels of the 33 sunlit dumps is p10 0.80
  (panels turned from the sun), median 2.13, p90 2.91, max 3.25 (facing it;
  `out/re/lightfactor.py`). So "the shown colour" of an entry is best defined as
  `screen(2.13 x A)`, the median sunlit panel, with `screen(3 x A)` and `screen(0.8 x A)` as
  the light and dark ends of its shading. `paint_model.LIGHT_REF`, `LIGHT_SUN`, `LIGHT_AWAY`.
- **Why bright reds look flat (#345).** The Reinhard curve works on luminance, so a saturated
  colour of low luminance is barely compressed and its strong channel runs into the grade's
  top. Pure red (A, 0, 0) on screen (`paint_model.screen` with the game's LUT, La 0.2):

  | A | panel turned away (0.8) | median sunlit (2.13) | facing the sun (3.0) |
  | ---: | --- | --- | --- |
  | 0.1 | 69, 38, 49 | 142, 56, 65 | 188, 70, 79 |
  | 0.2 | 111, 45, 57 | 216, 83, 89 | 229, 89, 94 |
  | 0.3 | 158, 61, 70 | 231, 89, 94 | 233, 91, 97 |
  | 0.5 | 212, 81, 88 | 233, 91, 97 | 233, 91, 97 |

  Above A = 0.2 to 0.3 the median and sun-facing panels show the same red: the shading across
  the body is gone. And the most saturated red DSF can show by day is (233, 91, 97): the
  LUT's own top for pure red is (209, 27, 31) display-linear, so the grade lifts green and
  blue under a strong red. Vanilla 126 (colour 2 0.111) and the F40 port (0.143) sit just
  under that knee; any red with more albedo gets flatter, not redder. A grey keeps gaining
  slowly: 215, 233 and 245 on the median panel at A 0.3, 0.5 and 1.0.

## 4. Validation: `paint_model.py frames` (confirmed-runtime)

`uv run python tools/re/paint_model.py frames --log <probe log> --dumps <dumps>
--archive out/re/build/dngvehicles.sp --sids 126,224,133,147,205,1,3 --out out/re/frames3`

For each dump it takes the player car's largest GPCH 26 draw, identifies the car by the
colour 2 the draw received, rasterises the car's clean exterior (`car_render.load_scene`,
`rasterize`) through the logged panel transform (c0..c2) and clip matrix (c96..c99), and for
every paint pixel computes N and E in the world frame, the environment colour from the dumped
scene copy (s1) and the light map from the dumped s2. It predicts the pixel lit and in
shadow (the shadow map isn't dumped) and calls a pixel lit or shaded by which prediction its
luminance is within x1.5 of; the rest (3 to 17%: glints and reflections the model puts a
pixel or two away, silhouette edges) are counted, not compared. On screen it compares the
dumped back buffer (the 1280 x 720 scene centred in the 1600 x 900 window) with
`screen(prediction)` at the frame's own La. The projection lands on the frame to the pixel
(`sid126-f003468.png`, `sid1-f011938.png` in the PR).

Result, 36 dumps of 7 cars, sunlit pixels (`out/re/frames3/frames.json`; the median of each
angle bin, weighted over the car's dumps; lum = observed / predicted Rec. 709 luminance;
predicted sRGB through the game's own grade LUT, nothing fitted; round 1's per-channel grade
in brackets where it differs by more than 10):

| Car | Bin | Pixels | HDR observed | HDR predicted | lum | sRGB observed | sRGB predicted |
| --- | --- | ---: | --- | --- | ---: | --- | --- |
| 126 red | facing | 184,069 | 0.233, 0.014, 0.013 | 0.232, 0.013, 0.012 | 1.02 | 163, 67, 74 | 159, 65, 73 (163, 45, 52) |
|  | oblique | 194,774 | 0.304, 0.018, 0.017 | 0.305, 0.017, 0.016 | 1.02 | 192, 75, 81 | 194, 76, 82 (199, 47, 53) |
|  | steep | 121,445 | 0.355, 0.059, 0.056 | 0.355, 0.057, 0.055 | 1.01 | 205, 87, 90 | 205, 86, 89 |
|  | edge-on | 25,195 | 0.479, 0.145, 0.147 | 0.484, 0.141, 0.142 | 1.03 | 219, 110, 113 | 217, 107, 109 |
| 224 white | facing | 262,450 | 0.743, 0.746, 0.690 | 0.739, 0.742, 0.686 | 1.00 | 216, 207, 198 | 206, 196, 188 |
|  | oblique | 272,142 | 0.500, 0.504, 0.475 | 0.500, 0.504, 0.475 | 1.00 | 188, 177, 169 | 179, 168, 161 |
|  | edge-on | 50,960 | 0.718, 0.724, 0.682 | 0.724, 0.731, 0.689 | 1.00 | 222, 213, 206 | 217, 207, 199 |
| 133 black | facing | 322,047 | 0.018, 0.020, 0.022 | 0.017, 0.019, 0.021 | 1.06 | 39, 46, 53 | 38, 45, 51 |
|  | edge-on | 31,529 | 0.091, 0.090, 0.086 | 0.088, 0.086, 0.082 | 1.04 | 81, 79, 81 | 77, 76, 78 |
| 147 silver | facing | 431,628 | 0.402, 0.424, 0.426 | 0.401, 0.423, 0.426 | 1.00 | 173, 165, 164 | 173, 167, 164 |
|  | edge-on | 53,871 | 0.208, 0.218, 0.221 | 0.211, 0.220, 0.222 | 0.99 | 117, 113, 114 | 118, 114, 114 |
| 205 blue | facing | 225,099 | 0.426, 0.638, 0.777 | 0.423, 0.634, 0.772 | 1.01 | 175, 199, 208 | 169, 195, 205 |
|  | edge-on | 31,726 | 0.230, 0.308, 0.367 | 0.230, 0.315, 0.378 | 1.00 | 124, 142, 159 | 124, 144, 164 |
| F40 port (`#c00000`) | facing | 338,606 | 0.266, 0.003, 0.003 | 0.265, 0.002, 0.002 | 1.02 | 170, 68, 76 | 172, 68, 77 (177, 36, 44) |
|  | edge-on | 43,789 | 0.591, 0.073, 0.067 | 0.591, 0.069, 0.064 | 1.04 | 229, 96, 97 | 229, 95, 96 (236, 64, 68) |
| 370Z port (`#036be3`) | facing | 426,646 | 0.004, 0.095, 0.441 | 0.003, 0.095, 0.441 | 1.01 | 78, 98, 199 | 77, 97, 198 (32, 78, 210) |
|  | edge-on | 43,222 | 0.072, 0.146, 0.440 | 0.071, 0.145, 0.450 | 1.01 | 88, 108, 200 | 86, 107, 203 |

- **Linear light:** all 28 sunlit bins (7 cars x 4 angles) are within x0.99 to x1.07. The
  shaded bins (0.3 to 1% of the pixels: the cars stood in the sun) are within x0.92 to x1.22,
  the model's shade a little too blue (the hemisphere ambient; open).
- **On screen:** over the 28 sunlit bins the mean error is 2.5, 2.3, 2.3 / 255, the largest
  10 (the white's facing panels, slightly dark: bloom, which the model leaves out, lifts the
  brightest pixels). Nothing in this chain is fitted to these frames. With round 1's
  per-channel grade the saturated paints' weak channels were 25 to 45 / 255 too dark.

Not covered: traffic paint (GPCH 14, the city light map and the cube map; same paint maths,
not compared pixel by pixel), the shadow map (each pixel is called lit or shaded from its
own luminance), other moods (all dumps are ClearDay), dirt and damage.

### The grade (confirmed-static and confirmed-runtime)

The tone map's grade textures, dumped by `paintprobe` at the tone map's draw (`2F0359F4`) in
run `vm1-20261030-163744` (`hooks=vtable`, `paintprobe.ini` in `out/re/p3/`; archive and
cars as above, `-ProbeIds '126,1' -Views 'nose,left'`; log in
`%LOCALAPPDATA%\Temp\dsfforza-wsb\re-paint4`): samplers 3 and 4
(`g_samColourGradingFrom` / `To`) are the same managed 16 x 16 x 16 A8R8G8B8 volume. Its
16,384 bytes are, byte for byte, the DDS at offset 4,343,664 of `media/SfxMisc.fchunk`, right
after a chunk header with UID `0012e109a4d88c2d`; the file holds 64 such 16³ DDS volumes
(the other grades). `paint.grade_lut` (the converter's) reads it from `DSF_GAME_DIR`; the repo ships no
copy. This answers round 1's open item ("the exact 3D colour-grade LUTs were not found").
Which `idColourGrading` picks which of the 64 was not traced.

Before the dump, `paint_model.py grade` fitted a 16³ table from 98 dumped frame pairs (Reinhard
output against the back buffer, central three quarters of the frame; `src/dsfforza/data/paint_grade.json`).
Where the frames had colours it agrees with the game's: the grey diagonal within 10 / 255 and
the red axis within 2 ((211, 27, 31) against (209, 27, 31) at full red). Elsewhere in the cube
it is extrapolation (mean 21 / 255 off in sRGB over all nodes, 1,598 of 4,096 nodes > 40 / 255
off, and 839 non-monotonic axis steps). Because the original `fit_grade` regularised the
Laplacian of `y` (`L y = 0`, whose nullspace is a constant colour) instead of the offset from
identity (`L(y - x) = 0`), the unsampled green, cyan, yellow and magenta octants diffused to
grey: pure green `[0, 15, 0]` collapsed to `(0.481, 0.495, 0.377)` (`R/G = 0.973`, `B/G = 0.763`,
cube-wide `max(G - R) = 0.238` vs `0.702` in ClearDay). On 24 held-out frames' saturated pixels
it gave 4.5, 3.0, 3.4 / 255 against round 1's per-channel fit's 17.8, 20.5, 17.9 (`out/re/grade1.txt`).

On MG_MGA_58 sequence 2, sRGB (163, 237, 189) (linear `(0.3663, 0.8469, 0.5089)`), the old
3D extrapolation could not produce green chroma (`R/G = 0.4325`), driving both red and blue to
the `0.00010` solver floor: pre-coat albedo `(0.00010, 0.56435, 0.00010)` before section 9's
bloom limit (game grade `(0.25910, 0.71611, 0.37126)`) and `(0.00010, 0.53493, 0.00010)` with it
(game grade `(0.18571, 0.42570, 0.26584)`). Rendered through ClearDay's real LUT that turned
pastel mint `(145, 216, 168)` into neon green `(85, 222, 90)` (ΔE76 = 47.3). Across all 721
cars (4,204 picked finishes), rendered through ClearDay's real LUT, the old 3D fit caused
**332 spurious floor collapses** (`t2 <= 0.00011` where ClearDay gives `> 0.01`, including
153 of 260 greens and 124 of 701 blues), 160 finishes with ΔE > 20 and 44 with ΔE > 40 (max
63.65 on `HUD_Hornet_52` [5] `(156, 181, 154)`, 54.97 on `SSC_UltimateAero_10` [8] lilac
`(193, 165, 206)`).

Fixed in #811 without shipping any DSF game asset:

- **`paint.grade_lut` / `paint.install` discovery and cache sync:** `grade_lut()` resolves
  `media/SfxMisc.fchunk` dynamically from `DSF_GAME_DIR` (case-insensitively and across
  `dsfcars-backup` parents) and invalidates swatch caches when the grade source changes.
  `paint.install(stream, ...)` also locates `media/SfxMisc.fchunk` from `stream.name` when
  `DSF_GAME_DIR` is unset (e.g., standalone `port_car --dsf`), and `dsff paint` accepts `--game`.
  `paint.grade_source()` reports `"game"` vs `"fallback"` explicitly.
- **Offline fallback (`paint.fallback_grade_lut`):** when no `SfxMisc.fchunk` is supplied (CI /
  offline), `paint.py` restricts `paint_grade.json` to its densely sampled neutral diagonal
  `[i, i, i]`, monotonised per channel (`np.maximum.accumulate`) and applied separably across
  R, G and B — discarding the unsupported 3D off-diagonal extrapolation with zero new fitting.
  Across all 4,204 picked finishes rendered through ClearDay's real LUT: spurious floor
  collapses drop **332 → 0**, finishes with ΔE > 20 drop **160 → 0** (ΔE > 40: **44 → 0**),
  p90 ΔE drops **7.89 → 6.73**, p99 **40.20 → 10.79**, max **63.65 → 18.06**, and whole-cube
  sRGB error drops **21.29 → 9.98** mean (`99.35 → 54.77` max). On MG_MGA_58 sequence 2,
  `Tint2` moves to `(0.20850, 0.41604, 0.27158)` (normalized linear shown `(0.43252, 1, 0.60096)`
  within 0.00007 of target, real-game ΔE **47.3 → 4.9**). `tools/re/paint_model.py:fit_grade`
  also now regularises `y - x` rather than `y`. The roster results in section 9 use the game grade.

## 5. Forza's paint data

### What a Forza colour draws with (confirmed-static)

Forza draws car paint with the `body` technique (also `body_2`, `body_3`, `body_simple`). Its
parameters are layered (`forza_paint.py`):

1. `media/cars/Shared.zip` `ShaderSettings/Normal.xml`, the defaults (FH1 and FM4 alike);
2. `ShaderSettings/Metallic.xml` on top when the colour's `Combo_Colors.Metallic` is 1 (the
   file says: "Override settings applied when using a METALLIC paint style"); FH1's
   Shared.zip also has `Matte.xml`;
3. the car's `ShaderSettings.xml` (no FH1 car sets `body` there; one FM4 car does);
4. the car's `ColorShaderSettings<N>.xml` for its colour N.

| `body` parameter | Normal.xml | Metallic.xml | Matte.xml |
| --- | --- | --- | --- |
| `PaintScale` (the diffuse paint) | 1.0 | 0.5 | |
| `SpecularAmount` / `Power` (sun) | 0 / 75 | | 1 / 1 |
| `SpecularAmount2` / `Power2` | 0 / 4 | 7 / 6 | 1 / 1 |
| `SpecularAmount3` / `Power3` | 0 / 2 | 6 / 4 | 1 / 1 |
| `SpecularCubeScalar` | 0 | 1 | 1 |
| `FresnelIndex` / `FresnelScalar` (the clear coat) | 1.55 / 0.9 | | 1 / 0 |
| `TwoToneScale` (`TwoToneColor` by angle) | 0 | | |
| `MetalScale` (`MetalColor` by angle) | 0 | | 0.06 |

Per-colour files (`forza_paint.py survey`, `out/re/forza_paint_survey.json`): FH1 has them on
43 of its 178 car zips (114 files), FM4 on 21 of 318 (34 files). What they set, most common
first (FH1): `PaintScale` 94, `PaintColor` 92, `SpecularAmount2` 91, `SpecularPower2` 85,
`SpecularAmount3` 85, `MetalColor` 82, `SpecularPower3` 82, `MetalScale` 80, `MetalBias` 76,
`MetalPower` 41, `FresnelScalar` 31, `FresnelIndex` 16, `TwoTone*` 10. Typical values:
`PaintScale` 0.5 (30 files) to 0.87, `SpecularAmount2` 7 (42) or 6 (15), `MetalScale` 0.03
(24) to 1, `FresnelScalar` 0 on 9 (no clear coat: satin finishes).

### What `Combo_Colors.RGB` means (confirmed-static; the CPU upload in section 7)

- It is the colour's **swatch**: the colour the database lists for that paint choice. Where a
  colour has no file of its own, the shader's `PaintColor` is that RGB / 255 (inferred: the
  files that set it mostly repeat it, and `Normal.xml`'s own default `PaintColor`
  (0.0588, 0.0784, 0.051) is `#0f140d` / 255, a `Combo_Colors` value).
- Where a colour has a file, its `PaintColor` is often **not** the swatch. FH1 has 92 files
  that set it; against their `Combo_Colors` row (`forza_paint_survey.json` "colours"), 46 are
  equal within 3 / 255 (TVR Sagaris, Camry, GT-R, Mini, MC12), 24 darker and 22 shifted in
  hue. The darker ones are mostly bright metallics (Beetle `#e0e2e2` to (138, 150, 161), RAV4
  `#fffff5` to (178, 178, 184), `#bec8d7` to (117, 117, 122)); some solids moved too (Beetle
  `#9c002e` to (122, 0, 8), `#ffc53e` to (247, 174, 42)). FM4's 4 such files are all equal.
  The artists darkened the paint the shader gets, mostly where the metallic lobes add light.
  So the swatch is the look and `PaintColor` the means; for a port the swatch is the target.
- The metallic flag is the Metallic.xml layer above: half the diffuse paint, two broad lobes
  (7 x lobe^6 + 6 x lobe^4) and the cube reflection on.
- Forza's car shaders light in linear and write `sqrt(colour)` (the body pixel shader at
  0x7a3e8; round 3, `forza-lenses-re.md` section 2, found the same in every car shader, with
  the textures gamma-decoded by the hardware and the environment map squared in the shader).
  `PaintColor` goes into the lighting without being squared in the shader. Section 7 gives
  the CPU's sRGB conversion.

### Forza's body shader, in outline (specular checked in section 7)

From `uv run dsff fxobj <shaders_v16.fxobj> --shader 0x7a3e8` (`out/re/forza/ps_7a3e8.txt`):

```text
paint  = lerp(PaintColor, StripeColor, stripe mask) x lerp(PaintScale, StripePaintScale, ..)
paint  = paint + twoTone(view) x (TwoToneColor - paint)       TwoTonePower / Bias / Scale
paint  = paint + metal(view) x (MetalColor - paint)           MetalPower / Bias / Scale
spec   = (B2 + B3) x paint                                   sun and sky terms in section 7
refl   = env cube (squared) x sat(FresnelScalar x reflectionScaler x Schlick(FresnelIndex))
out    = sqrt(lit paint + spec + refl, fogged)
```

The two-tone and metal mixes have DSF's shape (a bias, power and scale on the view angle
toward a second colour). DSF's `g_fresnelpower` / `g_fresnelbias` / colour 3 are the same
idea as Forza's `TwoTone*`. Its second specular can follow only one direction. Factory
colours have `TwoToneScale` and `MetalScale` 0 unless their file sets them (`TwoToneScale`
on 5 FH1 and 4 FM4 files, `MetalScale` on 80 and 7, mostly 0.03 to 0.05), so **a factory
Forza paint has almost no colour change with the view angle** apart from the reflection.

The material format is the one round 3 (`forza-lenses-re.md`, #369) reads for the lamp and
glass techniques: `ShaderSettings` XML per technique layered over `Normal.xml`, and the
`shaders_v16.fxobj` effect (`tools/re/fxl.py`). `forza_paint.parse_settings` and
`shared_settings` read any technique, not only `body`.

## 6. From a Forza colour to the palette

What the converter should set for each Forza colour (swatch S = `Combo_Colors.RGB`, metallic
flag M, the colour's layered `body` settings), and the confidence of each rule in the
original conversion (#380). The knee and second specular below are the baseline for section 7.

| Palette parameter | Rule | Replaces | Confidence |
| --- | --- | --- | --- |
| `g_vec3TintColour2` | `paint.albedo_for(S)`: the albedo whose median sunlit panel (`screen(2.13 x A)`, ClearDay) shows S, capped at the knee (0.3 for a saturated colour, 0.5 for a grey: past it the body only flattens) | `SHOWN_GAIN` 0.3, the brightness cap | model confirmed-runtime; the reference panel a choice |
| `g_vec3TintColour3` | = colour 2 (a flat entry), unless the colour's file sets `TwoToneScale` > 0 (then `TwoToneColor` through `albedo_for`) | the template's colour 3 ratio, `recolour`, `HEADROOM` | confirmed-static (Forza factory paint has no view-angle colour) |
| `g_fresnelpower` / `g_fresnelbias` | any (unused when colour 3 = colour 2); 10 / 0.01 like the vanilla flat entries | the template's | |
| `g_hCustomReflectionAmount` | 1.0 x `FresnelScalar` / 0.9 (0 for satin colours) | the template's (0.5 on 917 of 946 vanilla entries) | inferred, test in game |
| `g_hCustomFresnelPower` | 1.0 | | inferred |
| `g_hSecondSpecularIntensity` / `Power` | no lobes (solid): 0.1 / 5; with lobes: 0.3 x ((`SpecularAmount2` + `SpecularAmount3`) / 13) x (0.5 / `PaintScale`), power the lobes' powers weighted by amount | the template's | inferred |
| `g_vec4TintColour1_Alpha` | anything: no shader reads it | | confirmed-static |

Why these values:

- **Colour 2.** `albedo_for` inverts the chain this note confirms (the shader is linear in A,
  then exposure, Reinhard and the grade). Against today's `SHOWN_GAIN` x swatch
  (`paint_model.py target` with the game's LUT, `out/re/target2.txt`), on the median sunlit panel:

  | Swatch | A, model | A, 0.3 x swatch | Shows (model) | Shows (today) |
  | --- | --- | --- | --- | --- |
  | `#c00000` (F50 GT, F40) | 0.146, 0, 0 | 0.158, 0, 0 | 192, 72, 80 | 200, 75, 83 |
  | `#e10d12` (370Z red) | 0.246, 0, 0 | 0.226, 0, 0 | 225, 88, 93 | 222, 85, 91 |
  | `#036be3` (370Z blue) | 0, 0.047, 0.301 (knee) | 0, 0.044, 0.230 | 87, 105, 222 | 80, 98, 211 |
  | `#ffbf19` (S5S Raptor) | 0.301, 0.192, 0 (knee) | 0.300, 0.156, 0.003 | 220, 165, 86 | 223, 148, 88 |
  | `#fcfcfc` (white) | 0.373, 0.437, 0.462 (knee) | 0.292 | 221, 221, 221 | 214, 204, 200 |
  | `#c5c4c3` (silver) | 0.231, 0.256, 0.264 | 0.168 | 197, 196, 195 | 171, 155, 151 |
  | `#999999` (grey) | 0.144, 0.162, 0.165 | 0.096 | 153, 153, 153 | 117, 110, 110 |
  | `#808080` | 0.110, 0.120, 0.123 | 0.065 | 128, 128, 128 | 93, 89, 92 |
  | `#585c61` | 0.058, 0.071, 0.074 | 0.029, 0.032, 0.036 | 88, 92, 97 | 59, 65, 71 |
  | `#060606` (black) | 0 | 0.001 | 34, 38, 46 | 34, 39, 46 |

  So `SHOWN_GAIN` 0.3 is right for bright saturated reds (where it was fitted: the F50 and the
  twin cars), and under-shows mid tones and greys by 25 to 36 / 255, with a warm cast: the
  curve isn't linear (Reinhard's toe and the grade), and the grade warms neutrals, so a grey
  needs a slightly blue albedo. Yellows and oranges keep more of their green (`#ffbf19`
  165 against 148). Whites stop at the knee (221 on the median panel, 231 facing the sun);
  colours the screen can't show are dimmed in their own hue until they fit under it. Blacks
  bottom out at the grade's floor (34, 38, 46) either way. The brightness cap (S5S Raptor)
  becomes the knee.
- **Colour 3.** The dark rims of most vanilla entries (low power, colour 3 at 0.02) are DSF's
  art, and the reason #289's reds went maroon. Forza's factory paint is one colour at every
  angle, so a flat entry is the faithful one; the view-angle darkening that remains is DSF's
  own lighting (ambient against sun, the reflection).
- **Reflection.** DSF's reflection on a facing panel is `0.565 x 0.025 x reflAmount x 3` of
  the environment (with `shadowMod` about 1 in the sun): 0.042 x `reflAmount`; at grazing
  `0.565 x 0.5 x reflAmount x 3` = 0.85 x `reflAmount`. Forza's clear coat (Schlick with
  n = 1.55, F0 0.0465, times `FresnelScalar` 0.9 and the game constant `reflectionScaler`,
  `forza-lenses-re.md`; its runtime value is unknown, 1 assumed here) is 0.042 facing and 0.9
  at grazing. So
  `reflAmount` 1.0 matches Forza at both ends (DSF's middle, N.E 0.3 to 0.5, stays at the
  floor where Forza rises to 7%). That doubles the vanilla value: the strongest lever for
  #345's missing gloss. `g_hCustomFresnelPower` below 1 lifts the middle but overshoots
  (0.5 gives 0.35 at N.E 0.5), so 1.0. The in-game check is open.
- **Second specular.** DSF's sheen is `s2i x 22.6 x A x lobe^s2p` against a sun term of about
  `3 x A x N.L`; Forza's metallic lobes are `(7 lobe^6 + 6 lobe^4) x paint` against a diffuse
  halved by `PaintScale` 0.5. Matching the ratio literally would need `s2i` near 3.5, far above
  any vanilla entry (median 0.15, p75 0.3; 10 at most) and Forza's light units are unknown,
  so the rule keeps vanilla's scale and makes it relative: `s2i` = 0.1 for a Forza colour
  without lobes, and 0.3 x ((Amount2 + Amount3) / 13) x (0.5 / `PaintScale`) with them (0.3
  for the Metallic.xml defaults, vanilla's p75; the 370Z's silver, `SpecularAmount2` 1 and
  `PaintScale` 0.7, gets 0.12), `s2p` the lobes' powers weighted by amount (5.1 for 6 and 4).
  A starting point to tune in game, not a derivation.

Do these replace today's tuned constants? `SHOWN_GAIN` and the brightness cap: yes
(`albedo_for` with its knee). The template matching: for colours 2 and 3 yes (no template
needed: flat entry); for the reflection and specular, the rules above take the Forza
settings instead of a vanilla neighbour's. `HEADROOM` (#358): no longer needed with a flat
entry. The stainless preset (DMC-12): Forza paints that car flat `#999999`, which
`albedo_for` turns into A 0.14 to 0.16, a mid grey (153 on screen); the preset's darker,
less reflective look is DSF's DeLorean, a choice rather than a mapping.

## 7. The palette reader, grade boundary and broad highlights (#528)

### The first 16 distinct finishes (confirmed-static)

In Driver.exe 1.04, 0x88c540 dispatches SPSS children (tag at 0x88c5da) to
0x88c460. That function accepts three sets and calls 0x88c1c0 for each SPSP
(0x88c4d8, 0x88c515). At 0x88c1d3 the reader loads the count at
`set + 0xdc0`. At 0x88c1e0 it compares against **0x10** and jumps straight
to the epilogue on equality. Otherwise it advances the count and fills the next
0xdc-byte record. The sizes agree independently. Each set has 16 × 0xdc bytes
plus its count, stride 0xdc4. Each record holds nine 24-byte parameters and
its own count at +0xd8 (0x88c257). Fourteen was the largest shipped palette.

Both games issue the same query for the factory colour list.

```sql
SELECT RGB, Metallic, Sequence FROM Combo_Colors WHERE Ordinal = %d ORDER BY Sequence
```

FH1 0x8283414c references 0x82071f70, FM4 0x82667dac references 0x820553b0
(`tools/re/ppc.py xref` and `func` on the retail images). Both advance the
row by one and the destination by 0x14 (FH1 0x82834424, FM4 0x82668090).
The query distinguishes this list from random colour selection, e.g. FH1
0x82009650. In the FH1 disc and FM4 disc plus 16 packs databases, respectively,
all 1,281 and 4,122 rows have distinct (Ordinal, Sequence) pairs.
Keep the existing first row per (RGB, metallic) across repeated liveries,
then take that list in order until the SPSP slots or NONR space run out.

### The first clipped signal (confirmed-static, reference lighting from section 3)

The tone-map shader addresses the grade at `c × 15/16 + 1/32`
(`lights-re.md`, post chain). At c = 1 it reaches the last texel centre.
Above that the coordinate cannot show more of that channel. On the red
axis the last two ClearDay nodes have red 208 and 209 out of 255, so even
the last interval still matters. For mixed colours we stop at the first face
of the cube. Other channels can keep moving past that point and change the
hue. This criterion preserves the full set of grade coordinates for the
sun-facing panel. It doesn't require that every display channel has plateaued.

Let h be the linear albedo divided by its maximum, Y = h · REC709 and
x = peak × exposure(La) × LIGHT_SUN. Reinhard scales all channels equally.
The largest coordinate reaches 1 when

```text
x (1 + x Y / W²) / (1 + x Y) = 1
(Y / W²) x² + (1 - Y) x - 1 = 0
x = 2 / (1 - Y + sqrt((1 - Y)² + 4 Y / W²))
```

Divide by exposure and light, bounded by the solver's albedo maximum 1.
At La 0.2, exposure 1.625, W = 5, LIGHT_SUN = 3, this gives red 0.257005,
green 0.564539, blue 0.220332. For neutral h, x = W and the grade alone
would allow 1.

There is another saturation upstream. Bright pass 0CFF7616 computes
`sat(Y601 - (La + g_vThreshold.x)) / max(Y601, 1e-4)` before the blur
(`lights-re.md`, "Bloom threshold"). Its numerator is the luminance
contributed by a uniform patch before the tint. It reaches 1 at
`Y601 = 1 + La + 0.5` in ClearDay. The corresponding peak is
`(1 + La + 0.5) / (LIGHT_SUN × dot(h, (0.299, 0.587, 0.114)))`.
Keep the first of the two bounds. This limits the source of the bloom,
without trying to predict the blur from a single pixel. The grade
calculation still models the unblurred diffuse signal. The inverse
search tests each candidate's own hue, even at the solver's upper clamp.

The difference matters on the Evo VI's white (#ffffff). With just the
grade bound, the solved albedo (0.657, 0.787, 0.843) gave sun-facing
Y601 about 2.26. The rear badge and plate lost contrast in the chase
view of `vm2-20261216-021548` against `vm2-20261216-021045` (shot 02).
The bright-pass bound predicts (0.500, 0.588, 0.630), Y601 1.700,
while the 370Z blue and S5S yellow still reach the grade first.

### Which light each lobe uses (confirmed-static by shader execution)

The earlier CPU questions are answered in `forza-lenses-re.md` section 7.
FH1 0x82dae960 and FM4 0x82905c80 apply the piecewise sRGB transfer to RGB
before upload. The car draw restores c52 (`reflectionScaler`) to ones
(FH1 0x82da1148, FM4 0x828fa8a8). The temporary zero is for a lens draw.
Neither operation supplies a common scale for the two highlights.

Run `tools/re/forza_lens.py extract`, then `Forza.load(game).run("body", ...)`
with `Scene`, the shared Normal.xml and the two amounts and powers overridden.
For the clean unstriped base, no decals, dirt, fog, dynamic lights or light map,
full shadow mask, `UseDiffuseInsteadOfSH` 0 and reflection off to isolate the
terms, the following predicts the **square** of the exported RGB. S is
`shDirectionalColour` (c42), d the vertex shader's oT2.w, H the interpolated
hemispherical light, R the reflected view pointing out, L `psLightDirWS`.
Use the shader defaults for the SH transition here.

```text
P = PaintColor × PaintScale                         (no two-tone or metal mix)
t = sat((d S.r - SHBTransitionLo) / (SHBTransitionHi - SHBTransitionLo))
D = d S × t² (3 - 2t)
B2 = SpecularAmount2 × sat(R · L)^SpecularPower2 × S × min(1, D · REC709)
B3 = SpecularAmount3 × sat(R.y)^SpecularPower3 × H.r
RGB² = P × (D + H + B2 + B3)
```

FH1 PS 0x7a3e8, Xenos execution blocks 1–5 form P and D, 14 takes the
up component of R, 20 takes directional luminance, 28–30 apply the powers,
c42 and the red ambient component, 32 exports square roots. FM4 PS 0x16600
uses blocks 1–5, 15, 24–26 and 33–35 for the corresponding operations.
In both vertex shaders oT2.w is the nonnegative dot product of the unpacked
vertex SH coefficients and c36 (`shDirectionalLightI`). It varies with the mesh.

Check with d = 1, white unit S, H = (0.2, 0.2, 0.2), PaintScale 0.5,
powers 6 and 4, N = E = L = up, base and damage texels all zero.
Both games give the following linear RGB divided by PaintColor.

| Inputs | Neither | Amount2 = 7 | Amount3 = 6 | Both |
| --- | ---: | ---: | ---: | ---: |
| As above | 0.6 | 4.1 | 1.2 | 4.7 |
| Move L to (0.6, 0.8, 0) | 0.6 | 1.517504 | 1.2 | 2.117504 |
| Move E instead to (0.6, 0.8, 0) | 0.6 | 1.517504 | 0.845760 | 1.763264 |
| All three directions along Z | 0.6 | 4.1 | 0.6 | 4.1 |
| PaintScale 1 | 1.2 | 8.2 | 2.4 | 9.4 |

The formula also agrees with 32 non-grey probes per game (maximum absolute
linear error below 2 × 10⁻⁸, `xenos.Machine`, both amounts zero on half).
With both amounts zero the broad term is identically zero under any lighting.
DSF therefore gets zero second-specular intensity. Its white glint and
environment reflection are independent and remain active.

For nonzero amounts the earlier estimate of 3.5 is invalid because `PaintScale`
multiplies diffuse and both broad terms equally, `B2` carries `S × min(1, D · REC709)`,
and `B3` scales with `H.r` rather than 1.

### In-scene Forza lighting, vertex SH and single-lobe projection (confirmed-static)

Recovering the missing scene terms from both retail XEXs, disc XMLs, `.sh` probes and
`.carbin` meshes closes the nonzero case:

- **`SHBTransitionLo` / `SHBTransitionHi` stay at their shader defaults (`0.2` / `0.8`).**
  Neither constant name nor `SHTransition` / `SHTransitionWidth` appears in the FH1 or FM4
  retail XEXs, and zero of the 721 cars override them in `ColorShaderSettings*.xml`.
  `Normal.xml` sets `<SHTransition value="0.5"/>` and `<SHTransitionWidth value="0.3"/>`,
  which do not match the PS CTAB names (`c139`/`c140` in FH1, `c102`/`c103` in FM4).
- **Vertex SH transfer and `shCompressionFactors` (`c126`).** Both `body` vertex shaders
  (FH1 `0x7230`, FM4 `0x51ac`) unpack the per-vertex 4-component SH vector as
  `sh = (0.5 × raw + 0.5).wzyx × c126.y + c126.x` (FH1: 4 signed `int8 / 127`; FM4: 4
  big-endian signed `int16 / 32767`) and compute `d = oT2.w = max(0, dot(sh, c36))` and
  `H = max(0, dot(sh, c37..c39))`. On real `.carbin` body meshes (`fh1/NIS_370Z_10`
  `c126 = (-0.339258, 0.678905)`, `fm4/NIS_370Z_10` `(-0.338994, 0.678613)`,
  `fh1/TVR_Sagaris_05` `(-0.339659, 0.688118)`), the unoccluded idealization of `sh` is the
  Order-2 cosine-lobe transfer `T = (1/π)[√π/2, √(π/3)(-n_y, n_z, -n_x)]`, while actual stored
  per-vertex transfers vary substantially with local self-occlusion.
- **CPU SH upload and outdoor `shDirectionalColour` (`S`).** Both XEXs evaluate Order-2 SH
  with `D3DXSHEvalDirectionalLight` (FH1 `0x83097d78`, scaled by `4π/3`, so unoccluded
  `d = max(0, 1/3 + 2/3 N·L)`) and `D3DXSHEvalHemisphereLight` (FH1 `0x83097ec8`, factor
  `1.5`, so `H(n) = 0.75(Top + Bot) + 0.50 n_y(Top - Bot)`), rotate them into VS `c36..c40`
  (FH1 `0x82435130` / `0x8243d340` / `0x82dd3d68`, FM4 `0x82317f30` / `0x823352f8` /
  `0x82943968`), and upload `shDirectionalColour` to PS `c42` (FH1 `0x8243640c`, FM4
  `0x823169c4`):
  - **FH1 Colorado** (`imageBasedLighting Enable="0"`, no `.sh` files on disc): `0x825cb718`
    evaluates `TimeOfDayA.xml` curves linearly and writes `SunColor × SunColorMult` via
    `ITrackPresentation::vtable[0xb0]` (`0x82d4f258`, base `this + 0xc0` via `0x8243bc78`).
    At 15:00 (`sun_y = 0.760`, matching ClearDay's `0.760`), `S = (0.728, 0.590, 0.331)`,
    `S_lum = S · REC709 = 0.6008`; at 12:00 (`sun_y = 0.805`), `S_lum = 0.5921`;
    minute-sampled 10:00–16:00 median `0.5968` (`0.596782`), minute peak **`0.6608` at 13:42**
    (hourly-sample peak `0.6530` at 14:00).
  - **FM4 outdoor race tracks** (all 24 tracks ship `.sh` probe files sampled via
    `0x82312f38` -> `0x8291a638` -> `0x822d55d8` and set `S = iblSunColor × iblDirectScale`):
    across all 24 tracks `S_lum` spans `0.5390..0.6500`, **median `0.6000`**, mean `0.6099`.
  - Both games converge to **`FORZA_SUN_LUM = 0.60`**.
- **Cancellation in the tested outdoor domain.** Evaluating all LOD 1 `body` vertices of
  `fh1/NIS_370Z_10` (16,475 verts), `fm4/NIS_370Z_10` (16,475 verts), and `fh1/TVR_Sagaris_05`
  (9,653 verts; raw SH bytes unpacked in `[T0, T1, T2, T3]` order as fetched by the vertex
  shader, i.e. positive DC `T0` in channel 0) across 12 evenly spaced headings at ClearDay sun
  elevation `sun_y = 0.760` gives `max(d) = 1.046..1.050`, so `max(D · REC709)` is `0.501..0.507`
  for white `S = (0.60, 0.60, 0.60)`, `0.621..0.624` for FH1 15:00 `S = (0.728, 0.590, 0.331)`,
  and **`0.690..0.694`** even at FH1's 13:42 peak (`S_lum = 0.6608`), strictly below `1.0` on
  100% of tested vertices. Whenever `D · REC709 <= 1` (`D = k S` with scalar
  `k = d × smoothstep(t)`), `min(1, D · REC709) = k S_lum`, giving the exact vector identity
  ```text
  B2 = SpecularAmount2 × S_lum × sat(R · L)^SpecularPower2 × D
  ```
  and under the neutral-sky approximation `H.r ≈ H_lum` (well supported by FH1 midday
  `CarHLColourTop`; sampled FM4 `.sh` probes are visibly less neutral),
  `B3 / H ≈ SpecularAmount3 × sat(R.y)^SpecularPower3`.
  Both `PaintScale` and the vertex SH / `SHBTransition` factor `k` cancel out identically in
  this domain!
- **Projection onto DSF ClearDay's single sun lobe.** Evaluating Forza's relative broad
  highlights in DSF ClearDay's own sun and ambient lighting (`L_dir = max(0, N·L_sun) ×
  SUN_LUM`, `L_amb = AMB_MID + AMB_HALF × (N·A_axis)` from section 2; the geometric sunlit
  filter `N·L_sun > 0` approximates GPCH 26's `dirAmount`, which includes AO and PSSM shadow
  coverage):
  ```text
  T(N, E) = SpecularAmount2 × 0.60 × L_dir(N) × sat(R · L_spec)^SpecularPower2
          + SpecularAmount3 × L_amb(N) × sat(R.y)^SpecularPower3
  ```
  and taking the projected-area (`N·E`) L2 projection onto DSF's single painted sun lobe
  `s2i × (0.565 × vehSpec · REC709) × max(R · L_spec, 1e-4)^s2p` (matching GPCH 26 hash
  `761B0520`'s `1e-4` floor before `log_pp` / `exp_pp`, making fractional powers safe) over the
  8,986 retained visible sunlit upper-hemisphere pairs (`N.y >= 0`, `E.y >= 0`, `N·E > 0`,
  `N·L_sun > 0`, deterministic Fibonacci lattice `256 × 64`, `s2p` on 200 log-spaced powers in
  `0.25..128`; `paint.broad_lobe`; weighted centered `R² = 1 - Σ w(T - T̂)² / Σ w(T - T̄)²`):
  - **Metallic.xml (`7, 6 / 6, 4`)**: `s2i = 0.4815, s2p = 4.614` (`R² = 0.869`, converged to
    `0.869` on a finer grid; real-mesh cross-check averaged over 12 headings and `5°..25°`
    camera elevations gives `0.430 / 4.5` on both FH1 and FM4 `NIS_370Z_10` and `0.405 / 4.2`
    on `TVR_Sagaris_05`).
  - **370Z silver (`1, 6 / 6, 4`, `PaintScale 0.7`)**: `0.1063 / 1.640` (`R² = 0.411`).
  - **Focus RS500 matte black (`8, 12 / 40, 4`, `PaintScale 0.3`, `FresnelScalar 0`)**:
    `0.6440 / 1.589` (`R² = 0.359`; old fit inflated to `1.846 / 5.333` via `0.5 / 0.3`).
  - **AUD_R8GT_11 satin silver (`2.5, 0.5 / 0.5, 4`, `PaintScale 0.87`)**:
    `0.1612 / 0.773` (`R² = 0.794`; old fit compressed to `0.0398 / 1.083`).
  - **KEN_T440_12 #4 (`20, 8 / 4, 4`, `PaintScale 1.1`)**: `1.3017 / 7.619` (`R² = 0.945`;
    old fit compressed to `0.252 / 7.333` via `0.5 / 1.1`).
  - **DOD_Dart_68 #1 (`1, 4 / 10, 120`)**: `0.0635 / 3.480` (`R² = 0.670`; old weighted power
    gave `109.455` because `p3 = 120` dominated the average despite pointing straight up where
    `0.768^120 ≈ 0` at `L_spec`). Because `p3 = 120` is very narrow, the `256 × 64` / 200-power
    quadrature has more discretization error here than on common finishes (`s2p` shifts to
    `~3.303` on a `2048 × 512` grid with 801 candidate powers).
  - **Irreducible `B3` residual**: `B3` is centred on `+Y` (`39.8°` from ClearDay's `L_spec`)
    and stays active in shadow, whereas DSF has only one sun-aligned lobe zeroed by PSSM.
    On `Metallic.xml` finishes (`2,333 / 2,382 = 97.9%` of metallic finishes share the four
    default lobe parameters; `2,310 / 2,382 = 97.0%` also keep `PaintScale = 0.5`), DSF's single
    lobe captures `86.9%` of the combined target's linear variance (`R² = 0.869`); on
    `B3`-dominated finishes (`370Z` silver `R² = 0.411`, `Focus RS500` `R² = 0.359`), `59–64%`
    of the combined target's linear variance remains unexplained by DSF's single sun-aligned
    lobe (reflecting the mismatched `B3` sky-axis lobe and ambient/directional weighting).

### Broad-highlight roster check

Across all 721 cars (4,196 picked finishes from merged FH1/FM4/DLC databases):

- **1,799 zero-lobe finishes** (213 solid-only cars plus solid entries on mixed cars) are
  unchanged (`s2i = 0.0`).
- **2,397 nonzero-lobe finishes on 508 cars** (286 at palette index 0) update from the
  fitted `LOBE_SHEEN` rule to `paint.broad_lobe`:
  - `g_hSecondSpecularIntensity`: old `0.0115..1.8462` (median `0.3000`) -> new
    `0.0353..1.3017` (median `0.4815`, inside vanilla metallic's `0.01..10.00` range, where
    32 of 817 vanilla metallic entries sit below `0.10`).
  - `g_hSecondSpecularPower`: old `1.083..109.455` (median `5.077`) -> new
    `0.773..7.619` (median `4.614`, removing outliers like `DOD_Dart_68`'s `109.5`).

### Bright-pass bound on the broad specular (`sheen_knee`; confirmed-static and confirmed-runtime)

`broad_lobe` matches Forza's `(B2 + B3) / (D + H)` highlight ratio (`s2i = 0.4815, s2p = 4.614`
on `Metallic.xml`), while `albedo_for` solves `A` for the diffuse median (`LIGHT_REF = 2.13`)
and `knee` enforces `0CFF7616`'s bright-pass saturation ceiling (`Y601 <= 1 + La + 0.5 = 1.70`)
on diffuse `LIGHT_SUN * A` alone. In Forza (`FH1 0x7a3e8`, emulated with `xenos.py` under
FH1 15:00 `TimeOfDayA.xml` lighting `S = (0.728, 0.590, 0.331)`, `CarHLColourTop = (0.510,
0.511, 0.501)`), `Metallic.xml`'s `PaintScale = 0.5` halves the diffuse base so metallic's
weighted mean stays energy-conserving (`0.97x` solid) and its lobe peak reaches `2.39x` solid
(compressed by Forza's filmic shoulder). In DSF's `GPCH 26`,
combining diffuse-solved `A` with uncapped `s2i = 0.4815` adds `s2i * 0.565 * (40, 39.125,
30.194) * (R·E)^4.614 * A` (`10.44 * A` at lobe centre, ±30.6° half-maximum cone) on top of
`LIGHT_SUN * A`:

- On `BMW_M5_12 [5]` (Silverstone II Metallic `#d6d6d4`, `A = (0.313, 0.361, 0.366)`,
  `Y601(A) = 0.347`), the broad-lobe peak reaches `Y601 = 1.04 + 3.62 = 4.66` linear — `2.74x`
  above `0CFF7616`'s `1.70` saturation point and above `2F0359F4`'s `c = 1.0` neutral grade
  ceiling (`3.08` linear). Disassembly of `0CFF7616`, `5F91AEC4` and `2F0359F4` in
  `media/SfxMisc.fchunk` shows `0CFF7616` writes unclamped HDR `r1` to `oC0.xyz` and
  `sat(Y601 - (La + 0.5)) / max(Y601, 1e-4)` to `oC0.w`; `5F91AEC4` blurs RGB and alpha
  separately before `2F0359F4` multiplies `bloom.rgb * bloom.a * 0.1`, turning the blown-out
  panel into a flat white halo.
- On `NIS_370Z_10 [3]` (Pearl White Metallic `#fcfcfc`, `Y601(A) = 0.567`), the lobe peak
  reaches `7.59` linear (clamped to `6.0` by `GPCH 26`).

Applying the same `0CFF7616` bright-pass saturation bound from `knee` to the combined
sun-facing + broad-lobe peak (`LIGHT_SUN * A + s2i * 0.565 * s_LightSpecularColour * A`) gives
`paint.sheen_knee(A)` (rounded to 4 decimals in `paint.shade`, introducing a <= `0.0006`
quantization tolerance in modeled peak `Y601`):

```text
s2i_max = max(0, (1 + La + 0.5 - LIGHT_SUN * (A · REC601)) / ((_DSF_SPEC_RGB * A) · REC601))
```

Across all 721 cars (4,196 picked finishes, merged FH1/FM4/DLC databases):

- **852 of 4,196 finishes on 429 cars** (`118` at palette 0) lower `s2i`; all **1,799 zero-lobe
  finishes** and all dark/mid metallics (`302` blacks, `256` reds, dark/vivid blues such as
  `BMW_M5_12 [0]` and `NIS_370Z_10 [0]`) stay unchanged (`s2i = 0.4815`). Three nonmetallic-flagged
  finishes carry explicit broad lobes in their colour XML and also cap (`LAM_GallardoLP570_11 [5]`,
  `LAM_LP7004_12 [9]`, `BEN_PMContinental_11 [0]`).
- `BMW_M5_12 [5]` (`#d6d6d4`) drops from `s2i = 0.4815` (`peak Y601 = 4.66`) to **`0.0875`**
  (`peak Y601 = 1.70`, matching vanilla bright metallic cars' `0.100` median); `AUD_R8GT_11 [0]`
  (`#d0d0d0` satin) moves from `0.1612` (`1.95`) to **`0.1224`** (`1.70`).
- **95 finishes on 92 cars** whose diffuse `LIGHT_SUN * A` already sits near `1.70` (unrounded
  cap `< 0.00005`, e.g. `NIS_370Z_10 [3]` `#fcfcfc`) quantize to `s2i = 0.0` (peak `7.59 -> 1.70`),
  keeping albedo, glint and clearcoat reflection intact.
- Across all 2,397 nonzero-lobe finishes, sunlit broad-lobe peak `Y601` drops from `p90 = 3.87`,
  `max = 7.74` to **`p90 = 1.7001`, `max = 1.7006`** (4-decimal rounding tolerance across 367
  finishes); all-finishes `survey_entry` median ΔE76 is unchanged at **`6.74`**.

Confirmed-runtime in two paired headless VM runs (ClearDay):

- `vm1-20261217-165420` (before) vs `vm1-20261217-165629` (after), `BMW_M5_12` palette `[5]`
  (`chase`, `rear`, `deck`, `fq`, `nose`): the blinding white halo obliterating the hood,
  fender crest, A-pillar, mirror, and lower bumper intakes in matched `fq` (`observe-04`) and `nose`
  (`observe-05`) captures is eliminated while preserving crisp metallic silver sheen and panel contours.
- `vm1-20261217-170001` (before) vs `vm1-20261217-170222` (after), `NIS_370Z_10` palette `[3]`
  (`#fcfcfc`) and `MIT_LancerEvoVIGSR_99` palette `[3]` (`#0140a4` metallic blue): `EvoVI [3]`
  is visually unchanged (`observe-08`, `observe-10`); on `370Z [3]`, `observe-03` captured
  unmatched front angles (nose before vs front three-quarter after, so the matched BMW captures
  are the primary visual check), while matched `370Z [3]` chase (`observe-02`, `s2i = 0.0`)
  exposed a separate residual white-paint bloom from diffuse + additive grazing reflection (#733;
  Xenos emulation of FH1 `0x7a3e8` confirms Forza's clearcoat is energy-conserving
  `(1 - fr) * lit + fr * env^2` with `1 - fr = 0.6775` at `N·E = 0.20` and `0.4518` at `N·E = 0.10`,
  whereas DSF's `GPCH 26` adds `refl` without attenuating `lit`).

### Roster check

Apply `port_car.pick_source` to the 573 disc and 148 DLC requests from
`port_batch --roster`. For each car, compare `pick_colours(forza_colours(...))`
and `shade` against bc021b8b, matching by car and sequence. These counts
precede any reduction for NONR space.

- Of 4,264 distinct factory choices, 4,117 were selected before and 4,196
  after. All 46 palettes longer than 14 gain entries. The first 16 rule
  admits 125 previously omitted choices and displaces 46 on the 25 cars
  with more than 16. The Charger Daytona, for example, loses sequences
  17, 19 and 20, including black. Its first 16 are now consecutive.
- Of the 4,071 common entries, 992 change albedo on 532 cars and 1,763
  lose the broad specular on 645 cars. The overlap is 723 entries.
  In total, 669 of 721 cars change, 479 at palette index 0.
- `survey_entry` with the game's grade on those common entries gives
  median ΔE76 8.04 before and 6.98 after, p90 31.01 and 30.44.
  This measures the median panel against the swatch, excluding specular.
  White #ffffff goes from (221,221,221) to (229,229,229), S5S yellow
  from (220,165,86) to (232,173,91), 370Z blue from (87,105,222) to
  (83,101,215). The blue trades peak brightness for room below the grade
  boundary. The model predicts (88,111,227) on its sun-facing panel.
- The bright-pass constraint changes 448 selected finishes on 401 cars
  relative to using only the grade. In the six test palettes it changes
  the Evo sequence 1, 370Z 4, Daytona 11 and Sagaris 15.
- In `vm2-20261216-022707`, requesting zero-based index 15 on the
  Sagaris and Daytona produced the predicted silver (#ababab) and pale
  yellow (#cdc593) finishes, respectively (nose shots 03 and 08).
  Both are sequence 16. Neither trips the bright-pass constraint.

## 8. Pigment below black and transmission at the bright pass (#414, #733)

### Packed colour and transmission (confirmed-static)

The RGB getter in section 7 returns a packed word. In FH1 the row names
`RGB` at 0x828341e8, reads it into r28 at 0x82834264 and calls 0x82c85678 at
0x828342d0 with that word in r4 and r5 = r6 = 0. The store at 0x82c856bc writes
it unchanged at +0xc. FM4 names the column at 0x82667e40, takes the result
at 0x82667ebc and calls 0x82834788 at 0x82667f28 (store 0x828347cc).
The packed colour getters FH1 0x82c855e8 and FM4 0x828346f8 take bytes
1, 2, 3, 0 of the big-endian word and multiply by 1/255 for RGBA. Thus the
low 24 bits are RRGGBB. The body upload passes `PaintColor` to the sRGB
transfer at FH1 0x82daef40..5c and FM4 0x829061c4..d4 (section 7).
These traces identify the representations at both ends. They do not establish
the precedence of every paint override between those functions.

Run `tools/re/forza_lens.py extract` and execute `Forza.load(game).run("body", ...)`
on both race programs (FH1 0x7a3e8 and FM4 0x16600). Set the base texel to
transparent black, sky to unit white, sun colour and environment to zero,
and eye to `(sqrt(1-x*x), 0, x)` for the default +Z normal. Use Normal.xml,
set PaintColor to the linearised swatch and PaintScale to 1 for solid or
0.5 for metallic, leaving both broad lobes off to isolate diffuse.
With FresnelScalar zero the squared result is `P = PaintColor * PaintScale`.
At Normal.xml's index 1.55 and scalar 0.9 the ratios of squared RGB to P are
0.95813149, 0.95604623, 0.81390533, 0.67693896, 0.45141343 and 0.14205698 at
x = 1, 0.7, 0.3, 0.2, 0.1 and 0.01. Both games give the same values on
`#002300`, `#000b1f`, `#230202` and `#fcfcfc` (nonzero channels).

For index n, scalar s in [0,1] and reflectionScaler 1, encode the Schlick
transmission exactly in DSF's live palette.

```text
bias = F0 = ((n - 1) / (n + 1))²       power = 5
Tint2 = A                               Tint3 = (1 - s) A
f = F0 + (1 - F0) (1 - sat(N.E))^5
Tint2 + f (Tint3 - Tint2) = (1 - s f) A
```

GPCH 14/26 and both #797 decal colour shaders evaluate this mix per pixel.
The 1e-4 floor on the power's base changes its fifth power by at most 1e-20.
The decal path then blends `lerp(paint * PaintScale, ink, alpha)` for body
artwork. Opaque ink is independent of the tints. The diffuse and broad lobe
read the resulting albedo. DSF still computes its own glint, shadowing and
additive environment reflection. Its reflection curve differs from Schlick,
so the **transmitted term** is exact and the combined reflection can still
bloom. One tint mix cannot also represent a second angle-dependent pigment.
Leave active TwoToneScale or MetalScale and saturating scalars outside this rule.

### Black point and diffuse budget (conversion choices)

At zero scene light the ClearDay grade returns B = (4,5,7)/255 in
display-linear RGB, or sRGB `#22262e`. This is the lookup at (0,0,0).
It is not a componentwise lower bound over the cube. Even the blue
neighbour (3,4,9)/255 has lower Y. The old inverse aimed for an absolute
display value below B, driving all three channels to the numeric floor.

For the linear swatch S, n = min(S) is the largest equal amount we can
remove from R,G,B with a nonnegative remainder. Keep that remainder intact
and give it the zero-light baseline when the neutral component is below
black. In each channel the nonnegative neutral signal above black closest
to n − B is max(0,n − B). Thus the target passed to the existing inverse is

```text
B + (S − n) + max(0,n − B) = (S − n) + max(n,B).
```

This is a choice of what to preserve in mapping between the games. It
follows from keeping the source RGB differences above the target black
point, without a fitted transition or extra light. It is continuous,
equals S once n clears all three black values, and maps a zero swatch to
B. Initialise the solver from the target minus B. Apply the same rule to
each dimmer candidate in the section 7 knee search. The grade can couple
channels and some targets remain outside its gamut. The finite inverse
and 1e-4 numerical floor still apply. Only the **target** preserves those
differences exactly. The existing median-panel reference describes the
base before transmission. PaintScale still cancels in the lobe ratio.
No Forza lighting or reflected scene goes into the palette.

Section 7's scalar light 3 misses the ambient contribution at AO = 1.
For the solved albedo A take `w = REC601 * A` componentwise, `m = w·c12`,
`h = w·c11`, `d = w·c5` (GPCH 26 constants in `tools/re/paint_model.py`
CLEAR_DAY), sun axis L = −unit(c7), hemisphere axis U = −unit(c10).
The unoccluded diffuse luminance on the sunlit side is
`m + N·(d L + h U)`. It peaks at `m + length(d L + h U)` because
L·U is positive and the maximising N is sunlit. The shade side is bounded
by m + h. Scale the whole base by min(1, ceiling / peak) using the same
0CFF7616 saturation ceiling 1 + 0.2 + 0.5 = 1.70. Spend only the remainder
on the section 7 broad lobe, dividing by its per-unit Y601 at full strength.
This bounds the sum of two separate maxima conservatively. The existing
four-decimal intensity rounding remains. The lobe goes to zero at the
ceiling. **The transmission above applies on both sides**, also to black,
midtones and metallics. Active MetalScale or TwoToneScale, a nonpositive
index or a scalar outside [0,1] retain the entire section 7 mapping.

### Prediction checks

For 370Z [3] the pre-coat peak is 1.95973. Tint2 goes from
(0.49961,0.58835,0.63012) to (0.43340,0.51037,0.54661), Tint3 to one
tenth of that. Use `paint_model.shade` at AO = shadow = 1, N toward the
sun, a unit environment and the eye displaced along the tangent
perpendicular to world up. GPCH 26 gives the following Y601 including the
native glint and reflection, before spatial bloom.

| N.E | Old total | New diffuse | Reflection both | New total |
| --- | ---: | ---: | ---: | ---: |
| 1 | 2.000 | 1.627 | 0.042 | 1.669 |
| 0.5 | 2.000 | 1.581 | 0.042 | 1.624 |
| 0.3 | 2.296 | 1.382 | 0.339 | 1.721 |
| 0.2 | 2.465 | 1.149 | 0.508 | 1.658 |
| 0.1 | 2.635 | 0.766 | 0.678 | 1.444 |
| 0 | 2.804 | 0.170 | 0.847 | 1.017 |

The total at 0.3 still saturates the bright pass. A brighter environment
or a glint can also do so. A fixed palette cannot know that sample.

Sweep i = 0..255 for solid and metallic (i,i,i), (0,i,0), (i,2,2),
(0,11,i), (i,i,min(i+3,255)), using the same six views then
`paint.screen` at La = 0.2. At grey 225 → 226 the facing red byte goes
236 → 237, both 237 at 0.1. Solid green 45 → 46 gives facing green
88 → 89. Solid greys 0 and 6 both give (46,55,58) facing, 128 gives
(183,177,167). The maximum step in any channel over all ten ramps at
those six views is respectively 12,4,2,2,2,1 codes. The largest is the
facing metallic tinted grey at 46 → 47 as it clears grade black under
the broad highlight. This is not a claim of uniform perceptual steps.
Enabling transmission only beyond the ceiling would introduce a large
downward step at grazing.

### Roster, hue and order

At 742db851 select the 721 sources as in section 7 including the FM4
packs. Read all 4,530 factory rows with their colour XML before livery
de-duplication. 4,450 change, 555 receive the diffuse cap, all 45
`#fcfcfc` or `#ffffff` rows among them. Across changed rows at N.E =
0..1 in steps of 0.01, the largest absolute channel error between
`paint_model.albedo` and the transmission above was 1.67e-16 before
float32 storage. Every capped base has peak 1.70 to within 1e-12.

After de-duplication 4,268 → 4,275 finishes, 4,199 → 4,204 selected before
NONR limits. Of the common selected rows 4,126 change on 713 cars (707 at
index 0). 769 have lower broad intensity. Four previously over-budget
selected entries with extra layers on TOY_RAV4Sport_04 and VW_Beetle_04
retain the old mapping. Of 392 neutral blacks 375 keep Tint2 and 380 keep
their predicted sRGB bytes. The 27 chromatic finishes on 25 cars meeting
#414's diagnostic (`colour_group` and peak Tint2 ≤ 0.002) drop to zero.
Neither diagnostic threshold participates in conversion.

| Car and zero-based index | Factory | Old `shows` | New `shows` |
| --- | --- | --- | --- |
| FER_360_99 [3] | #002300 | #22262e | #20332d |
| BUG_Veyron_09 [4] | #000b1f | #22262e | #202937 |
| TOY_CelicaSupra_84 [5] | #230202 | #23272e | #312a31 |
| DOD_Durango_99 [0] | #0f0c26 | #22262e | #222538 |
| NIS_370Z_10 [3] | #fcfcfc | #e5e5e5 | #dfdfdf |
| MIT_LancerEvoVIGSR_99 [0] | #ffffff | #e5e5e5 | #dfdfdf |

These are projected-area averages at the reference light without
reflection, specular or bloom. Median swatch ΔE76 rises 6.74 → 7.78,
p90 30.34 → 31.26. Transmission costs brightness and the grade still
casts blue on the Supra. Compare signed hue with
`atan2(sqrt(3)*(G-B), 2R-G-B)` on the linear swatch and on the unrounded
display-linear result above grade black. Across the 27 the median absolute
angular error is 1.73°, maximum 9.68°. Ferrari 120° → 118°, Veyron
226.5° → 224.3°, Supra 0° → 0.1°. Repeat with full GPCH lighting as
above, subtracting the same lit and graded zero-pigment pixel to isolate the
paint signal. At N.E = 1,0.5,0.3,0.2,0.1 the median errors are
4.3°,3.2°,6.5°,9.9°,5.9°. The worst is CHE_CamaroZ28_70 sequence 15
at facing (76.6° → 37.3°). Absolute screen hue also includes the coloured
black point and reflected scene. As a check, vanilla 224 [5] likewise
retains a green tint (Tint2 0.01188,0.02422,0.01347) under that grade.

Only FH1 TOY_RAV4Sport_04 changes selection. Ordinal 1530 has 18 factory
rows. Sequences 1–9 use `nodamage.tga` and XML with MetalScale 0.03
(0.05 on 5). Sequences 10–18 repeat those RGB and metallic flags with
`nodamage_silvertrim.tga` and no colour XML. The existing resolved-finish
key used to retain 1–9,15,18. It now distinguishes all 18 and the existing
16-slot limit keeps 1–16 in order. Slots 9 and 10 (zero-based) change
from 15 and 18 (#731933 and #0c080c) to 10 and 11 (#fffff5 and #fafafa).
15 moves to slot 14. 17 and 18 have no slots, though their RGBs remain
at 7 and 8 with layered finishes. No distinct factory RGB disappears.
Garage picture slot 0 is unchanged. A stored numeric selection of 9 or
10 would display a different colour. No save migration or persistence
test was performed.

### In game (confirmed-runtime)

VM1 runs `vm1-20261219-213830` and `vm1-20261219-214404`, IDs
1,2,3,4,5,6,7,8,224,2,6,1,8 with the probe setting slots
3,3,4,5,0,8,5,0,0,12,2,6,3 respectively. The second guest's
`Install/dngvehicles.sp` SHA256 while Driver was running was
`B623E2F61CFAA7B38A3DF15B348473EF09FD85DDBD3AB31BB96DE98D98DDC014`.
Use paired observe shots 07/07 (Verde), 11/11 (blue deck), 17/16
(red Supra), 21/21 (navy Durango). All four separate from black by day.
The dark mood still suppresses much of the tint (08/08, 13/13, 22/22).
Ferrari black 45/47 and metallic 370Z black 55/57 remain black. Gremlin
green keeps its stripes (50/52 and 51/53). The M5 silver 32/31 and
Gremlin off-white 27/26 retain shading. The 370Z hatch seam, badge
and roof outline are clearer (01/01 and 02/02), with residual halo.
Evo VI solid white 36/36 has less glare. Vanilla 224 [0] 41/41 is a
control. The cars advance along the road between probes, so backgrounds,
reflections and shadows vary. Exclude the first 370Z dark pair because
the second frame was still transitioning.

### Residual hatch halo (confirmed-runtime and reconstruction)

Run `vm1-20261219-221935`, corrected 370Z [3]. Use the section 2 probe
with `-ProbeIds 1 -Palette 3 -Views deck`, vtable hooks, dump_start_s 39,
dump_ms 1200, dump_count 37. Log `paint733-22917b00/paintprobe-20261219-221954.log`
in the VM output. GPCH 26 read Tint2 (0.433395,0.510374,0.546608),
Tint3 (0.043339,0.051037,0.054660), bias 0.0465206, power 5, reflection
1 and zero broad intensity. [Frames and crops](https://github.com/xob0t/driversf-forza/issues/733#issuecomment-7873282054).

Reconstruct as in section 4. Match the textures to the draw's sampler
pointers, using the same-frame s1 and the previously dumped static
`f002975-s2-122FB480.tex`. For this analysis force the Python projection
path in `car_render.rasterize` by stubbing `_accel.car_render_project` to
return None and setting ClipView's unused fwd/right/up/focal attributes
to None. The native camera expects a focal length instead of the logged
clip matrix. Keep the paint pixels classified lit in the rectangle between
the rear glass and centre lamp. Coordinates are half-open in 1280×720.
These are mean linear Y601. Only the last column is the measured HDR.
The master column replays the old flat Tint2 with the same captured
light and reflection, retaining the glint and the 6.0 output limit.

| View and rectangle | Pixels | Ambient + sun | Reflection | Glint | Master replay | Corrected model | HDR |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Chase f3693 [520,760) × [450,475) | 6,000/6,000 | 1.269 | 0.105 | 0.00026 | 1.794 | 1.374 | 1.386 |
| Deck f3913 [520,760) × [460,535) | 17,990/18,000 | 1.422 | 0.011 | 0.00014 | 1.722 | 1.433 | 1.439 |

At the nearby chase frame f3702, `2F0359F4` reads the scene from s0
(mean 1.385 in the same rectangle), particles from s2 (zero RGB, alpha
one there) and `g_samBloomSource` from s1. The logged c0 is 0.1 RGB.
The shader multiplies s1.rgb by s1.a then adds that times c0. Read the
FP16 RGBA dump `tone1-s1-122BBA40.tex` directly. In [130,190) × [110,116)
of 320×176, mean Y601 of that **product** is 1.012, with alpha
1.36–2.09. This is at native texel centres before upsampling. The
accumulated blur cannot be estimated as just a tenth of the local
bright-pass excess.

The combined scene s6 in [260,380) × [220,232) of 640×352 has Y601
1.182–1.516. At the section 4 log-average La estimate of 0.303 this whole
strip feeds the bright pass but none of it saturates. The remaining glow
is consistent with the large diffuse area and spatial accumulation.
Section 9 follows the adapted-luminance texture, pre-blur output and
intermediate levels. The game's post chain and lamp parameters stay intact.

## 9. Broad white panels after spatial bloom (#733)

### Following the bright pass (confirmed-static)

Section 8 stops at the first saturation of the bright pass. But the
grade sees the sum of the scene and **the product of two accumulated
textures**. At a fixed hue even a bright-pass numerator well below 1
can put luminance past the tone curve's white point.

Use `tools/re/gpch.py scan` on `media/SfxMisc.fchunk`. Offsets in the
PC 1.04 file and FNV-1a of the shader tokens are as follows.

* 0x9bc6c, `0CFF7616`. Read adapted luminance from s1 at (0.5,0.5)
  and add c0.x. Copy s0.rgb to oC0.rgb. Dot s0.rgb with Rec. 601,
  floor at 0.0001, subtract the threshold with `add_sat_pp`, divide
  by the floored luminance and write **alpha**.
* 0x7b750, `5F91AEC4`. Seven taps of s0 on all four channels. From the
  centre out the weights are 0.238639787, 0.202502653, 0.123735502
  and 0.0544419438, symmetric. They sum to 0.999999985. Treat the
  filter as unit sum in real arithmetic.
* 0xccdd4, `2F0359F4`. After the particle composite, `texld_pp r1, v0, s1`,
  `mul_pp r1.xyz, r1, r1.w`, `mad_pp r0.xyz, r1, c0, r0`, then
  `dp3_pp r0.w, r0, c6` (Rec. 709, a shader-local `def c6` overriding
  the device constants). ClearDay c0.rgb is 0.1. Exposure,
  Reinhard and the colour cube follow.

### Where the six weights come from (confirmed-runtime)

VM1 `vm1-20261220-020553`, dump `20261220-020608`, f3171. Set
`bloom=1` in paintprobe.ini, with distinct `dir` and `log` paths per
launch (`%s` expands to the launch timestamp). Each post dump is the
**input** to the numbered draw. Check the ClearDay constants in the log.

| Draw | Shader | Output and operation |
| --- | --- | --- |
| 1 | 0CFF7616 | 320×176 from 640×352, c0.x 0.5 and s1 1×1 R32F La 0.116527 |
| 2–8 | 5F91AEC4 | 320×176, then two draws at each of 160×90, 80×45 and 40×22 |
| 9 | 5F91AEC4 | 320×176 FP16 target 02069E60, blending off |
| 10–14 | 5F91AEC4 | same target, `blend=1/2/2 op=1 separate=1 alpha=2/2/1` |
| 15 | 2F0359F4 | s1 reads the result of 9–14, c0.rgb 0.1, c5.xy (5, 0.04) |

The D3D9 factors are ONE, ONE, ADD for **both** RGB and alpha.
The six inputs are the two 40×22, two 80×45 and two 160×90 levels.
Mean RGBA goes from (0.31914, 0.28413, 0.21264, 0.05329) entering
draw 2 to (1.91094, 1.70117, 1.27283, 0.31921) on draw 15 s1,
within 0.3% of six times each channel. Recomputing alpha from draw 2
RGB and the measured La gives mean absolute error 0.00002.

The diagnostic command
`uv run python tools/re/paint_model.py bloom DIR 3171 452 408 460 416`
reads the indicated half-open box in 1280×720 scene coordinates. It
composites the captured particles, samples the actual blur with bilinear
clamp at pixel centres, multiplies the interpolated RGB and alpha, and
compares the grade with and without that contribution against the final
back buffer. The prediction omits grain, vignette and vertex jitter.

### A separate source of bloom on the 1977 Firebird (confirmed-runtime)

The same frame shows the FH1 PON_FirebirdTransAm_77 [0] hood in
ClearDay. The fixed camera in car coordinates is (0, 2.7, 2.1) looking
at (0, 0.85, 1.2). The captured 512² BC3 s0 (`f002686-s0-33E6C560.tex`)
contains the gold bird. The 3,887-triangle FORZA_Decal_LOD1 draw,
PS 02637AEB, reads that texture as sRGB with c41 = (1,1,1,1),
Tint2 = (0.00184, 0.00429, 0.00019) and c36 = 0. The white-looking
highlights are in the artwork. The broad sun lobe is disabled.

| Region x,y to x,y | Bright alpha | Blur alpha | Scene Y601 | Added Y601 | Predicted sRGB with bloom | Actual sRGB |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| Gold 440,470 to 446,476 | 0.573 | 2.146 | 1.461 | 1.252 | 245,239,213 | 246,240,213 |
| Pale detail 446,310 to 452,316 | 0.575 | 1.731 | 1.627 | 0.851 | 246,239,218 | 247,240,218 |
| Gap between feathers 452,408 to 460,416 | 0 | 1.262 | 0.010 | 0.463 | 218,191,137 | 217,191,136 |
| Black above bird 504,193 to 566,228 | 0 | 0.021 | 0.009 | 0.0005 | 35,43,46 | 35,43,47 |

The gap would display as (35,43,46) without bloom. It receives light
from neighbouring feathers despite having zero bright-pass weight.
Changing this black palette entry would leave opaque ink untouched.
The palette correction below leaves it unchanged. A decal conversion
can use `paint.diffuse_scales` on linear ink before transmission.
The database swatch inversion has no basis for texture samples.

For an independent check, project the 3,887 paint triangles from the
archive with the same-frame GPCH 26 c96–109 and panel transform, then
interpolate UV0 and the normals with perspective correction. Bilinear
samples of the captured level 0 give mean RGBA (222,194,156,255) on
the gold box and (225,211,180,234) on the pale box. The gap reads
alpha zero. Decode RGB with the live sRGB sampler. Mean diffuse scales
on the two boxes are 0.6145 and 0.5299. N.E is 0.935 and 0.855,
both giving about 0.958 transmission. Multiplying each pre-bloom pixel
by its scale and transmission predicts Y601 0.860 and 0.824. This
approximation treats the entire lit pixel as ink, ignoring reflection,
subpixel coverage changes and the different blend at the pale edge.

VM1 `vm1-20261220-023949`, dump `20261220-024023` f3084, tests that
prediction with a **separate** decal shader (C0A61576) and the same
hood camera. Measured Y601 is 0.852 and 0.833 with another 0.220 and
0.146 from bloom. The gap is 0.0105 plus 0.0846. The black patch above
the bird displays (35,43,47) again. La is 0.11069. A second view,
the standard fixed front f3306 → f3220, gives 1.524 + 0.887 →
0.857 + 0.117 at [435,445) × [486,493). This comparison includes
both ink scaling and transmission. The palette alone changes neither.

### Uniform diffuse limit (conversion choice)

Use the same unoccluded ClearDay panel as section 8, large enough for
the filters to sample the same RGB throughout. This isolates the
pigment's own contribution. Do not assume this spatial limit for
a reflected scene, a directional highlight, a badge or a neighbouring
panel. A constant patch survives both the downsampling and every
normalized blur. Six accumulated draws give six times the RGB **and**
six times the weight. The effective factor on the uniform bright-pass
excess is G = 0.1 × 6² = 3.6. Applying 0.1 once to the excess, as in
the early estimate in lights-re.md, misses that product.

Reinhard maps exposed luminance x to x(1+x/W²)/(1+x). This reaches
1 at x = W, ClearDay's 5. Use that luminance boundary for broad-area
washout. Section 7 still bounds the individual grade coordinates on
the unblurred reference swatch. Individual channels can clip on a
coloured highlight even when its luminance is below white.

Let P and Q be the section 8 analytic diffuse maxima with Rec. 601
and Rec. 709 weights respectively. They bound each normal independently.
For a common pigment scale s and onset T = La + 0.5, keep sP ≤ T+1 as
before. The bright-pass weight above onset is then 1 − T/(sY601),
increasing up to 1 − T/(sP). The post-bloom luminance on that branch
is at most sQ × (1 + G × (1 − T/(sP))). Solve for s at white.

```text
La = 0.2, e = 1.625, T = 0.7
P ≤ T        s = 1
P > T        s = min(1, (T+1)/P, (W/(eQ) + G × T/P)/(1+G))
```

Below onset the bloom term vanishes and Y709 ≤ Y601 × max(REC709 /
REC601), so eY709 is already below W. The two scales meet continuously.
Apply the bound to the pre-coat pigment. For an over-limit swatch,
evaluate it at unit peak for the current hue inside `paint.knee`.
The two diffuse maxima are homogeneous. Their scale at unit peak
therefore gives the largest allowed peak on this ray. Repeat section
7's search for a dimmer linear swatch through the grade, checking
each new hue against this limit. Use the exact peak on the last
accepted ray. Multiplying the already inverted pigment instead would
accentuate pastel casts as channels move off the grade's shoulder.
Texture ink has no swatch target and uses the direct scale.

Retain the section 8 intensity budget from the original pigment.
Changing the pigment must not buy back a stronger highlight.
The assumed panel, the choice to protect luminance and the reference
La are conversion choices. No lighting or bloom is baked into the car.

### Matched ClearDay measurements (confirmed-runtime)

VM1 `vm1-20261220-024403` (dump 20261220-024425) and
`vm1-20261220-031257` (20261220-031312), in that order. Both use
the 00a5f014 build defaults, before #805. Only the two paints' Tint2
and Tint3 MARPs differ. Check the palettes against the independent
six-car builds. The three cars in order are port 1 [3], vanilla 227 [5] and port 2 [0].
Use `bloom=1`, 3,200 ms between completed dumps, 40 s start and 45
dumps maximum. The harness uses 15 chase ticks, 12 deck ticks, then
the next car. The deck camera on the first car is at
(-819.28,80.78,1832.46) looking at (-819.29,78.67,1834.96) both times.
Adaptation varies between runs. The final dump series missed the
vanilla deck view, so use the chase rectangle in both runs for 227.

Use section 8's two hatch rectangles and [560,720) × [180,226)
for the roofs in deck view. Entries are frame means, before → after.
Both Y columns are linear Rec. 601. The last is added light alone.

| Surface | Frames | La | Bright alpha | Scene Y | Bloom Y |
| --- | --- | --- | --- | --- | --- |
| 370Z [3] chase hatch | 2334 → 3154 | .315 → .298 | .412 → .216 | 1.386 → 1.014 | 1.010 → .356 |
| 370Z [3] deck hatch | 2537 → 3495 | .277 → .255 | .460 → .263 | 1.439 → 1.026 | 1.711 → .684 |
| 370Z [3] roof | 2537 → 3495 | .277 → .255 | .443 → .242 | 1.398 → .997 | 1.666 → .636 |
| Vanilla 227 [5] chase | 2857 → 3937 | .296 → .298 | .122 → .122 | .676 → .676 | .168 → .168 |
| Evo VI [0] roof | 3330 → 4830 | .371 → .349 | .367 → .137 | 1.373 → .980 | 1.450 → .372 |

The 370Z peak goes from 1.70 to 1.2080. Multiply section 8's
diffuse alone by 1.2080/1.70 and retain its measured scene residual.
Ignoring the small hue change predicts 1.019 chase and 1.027 deck,
within 0.006 of the captures. In deck view predicted final RGB with
the captured blur is (237,235,231), measured (238,236,232).
The seam and badge regain contrast. The hatch still contributes
more chase bloom than vanilla at similar La. The stock spoiler,
geometry and paint differ. Vanilla serves only as a check.

### Roster and controls

At 00a5f014 use the 721 sources of section 8. Of 4,530 factory rows,
699 change, including all 45 pure whites. For each row, evaluate the
uncoated diffuse at 512 Fibonacci upper-hemisphere normals, then the
uniform bloom and exposure above. 704 rows exceeded W, now five.
These retain the existing layered mapping. TOY_RAV4Sport_04 slots 0
and 1 and VW_Beetle_04 slots 4 and 5 are selected. MAS_GranTurismoS_10
index 16 is outside the 16-entry prefix. The sample checks the analytic
bound and plays no role in choosing it.

Distinct finishes remain 4,275 and the 16-slot prefix keeps 4,204,
with no change of order. 646 selected entries on 475 cars change only
Tint2 and Tint3, 135 at slot zero. By the survey's colour groups
546 are white, 79 yellow and 21 green. This includes bright pastels.
The reference panel without bloom gets dimmer. Median ΔE76 to the
source swatch rises from 7.78 to 9.03, p90 from 31.26 to 31.46.
Among changed entries the median goes from 7.43 to 11.81, and the
median L* difference between the reference and sun panels from 3.17
to 4.39. With uniform bloom on the projected-area reference pigment
(`uniform_panel(LIGHT_REF * apparent(params))` followed by `screen`
and rounding to bytes), median ΔE76 on changed entries rises from
3.84 to 11.77, p90 from 6.62 to 15.52. Both diagnostics omit
reflections and glints.

Of 9,880 same-car pairs with matching metallic flags, five newly
reverse CIE L* order against the source. They are BMW_507_59 7/9,
CHE_BelAir_57 5/6, PON_Firebird_68 6/10, SEA_IbizaCupra_09 9/10
and VW_Beetle_04 7/11 (factory sequences). A separate diagnostic
using Rec. 709 weighted sRGB bytes with source separation above three
codes finds two new reversals, BMW_507_59 7/9 and LAM_Murcielago_05
3/14. The earlier post-inversion scale gave eleven and nine respectively,
including six Ferrari pairs now corrected. BUG_Veyron_09 4/6 fall
from 34 to four codes of maximum channel separation. On a solid
neutral ramp, inputs around 215 through 255 all display near (210,211,211).
See #810 for reproduction and the remaining loss of separation.

370Z [3] gives P = 1.700 → 1.2080 and Q = 1.7240 → 1.2240.
Tint2 goes from (0.43340,0.51037,0.54661) to (0.31342,0.36138,0.38000).
The exposed uniform pre-coat bound is 8.734 → 5.000 at La = 0.2.
At La = 0.116, 0.15, 0.26 and 0.37 the revised values are 6.42,
5.70, 4.40 and 3.69. A darker adaptation can still wash out the panel.

### Highlight-range separation above bright-pass onset (#810)

The hard uniform-field ceiling above solves white bloom washout (#733)
but creates a flat cliff on the reference panel (`LIGHT_REF = 2.13`):
ClearDay's neutral white at the uniform-field Reinhard white point
(`A_white = (0.31342, 0.36138, 0.38000)`, `diffuse_peak = 1.2080`)
displays `W_ref = grade3d(tonemap(LIGHT_REF * A_white, e)) = 0.67302`
in display-linear RGB (sRGB `214.1` pre-coat; `210.6` after Schlick
transmission). Solving `screen(LIGHT_REF * A) == S` verbatim up to
`S = (1, 1, 1)` and clamping at `A_white` therefore collapses every
neutral swatch from sRGB `215` through `255` onto the same albedo,
collapses `BUG_Veyron_09` sequences 4 `(245, 242, 236)` and 6
`(215, 211, 204)` from 34 to 4 channel steps apart, and introduces five
CIE L* reversals (`BMW_507_59` 7/9, `CHE_BelAir_57` 5/6,
`PON_Firebird_68` 6/10, `SEA_IbizaCupra_09` 9/10, `VW_Beetle_04` 7/11)
and two Rec. 709 weighted byte-code reversals (`BMW_507_59` 7/9,
`LAM_Murcielago_05` 3/14).

#### Derivation (conversion choice from ClearDay's decoded thresholds)

Two exact ClearDay thresholds define the highlight range on the
reference panel (`paint.highlight_bounds`, zero fitted parameters):

1. **Bright-pass onset (`Y_onset`):** the neutral display-linear
   luminance on `LIGHT_REF` where `diffuse_peak(A, REC601) == La + 0.5`
   (`0CFF7616` threshold `0.70` at `La = 0.2`). On ClearDay's game grade
   `Y_onset = 0.44444` (sRGB `177.9`); on the offline fallback grade
   `0.45088` (sRGB `179.0`). Below `Y_onset`, ClearDay's bright pass is
   inactive (`alpha = 0`) and the reference panel reproduces `S` 1:1.
2. **Uniform-field white point (`W_ref`):** the neutral display-linear
   luminance on `LIGHT_REF` of `A_white`, where `diffuse_peak` plus six
   accumulated `5F91AEC4` blur passes reaches Reinhard white
   `WHITE / exposure(La) = 5 / 1.625`. On ClearDay's game grade
   `W_ref = 0.67302` (sRGB `214.1`); on the fallback grade `0.70370`
   (sRGB `218.4`).

Above `Y_onset`, source swatches span `[Y_onset, 1]` in linear CIE /
Rec. 709 luminance `Y = S · REC709` while ClearDay's bloom-bounded
reference panel spans `[Y_onset, W_ref]`. Mapping `Y` affinely onto
`[Y_onset, W_ref]` along the swatch's exact linear hue ray before
inverting the grade (`paint._bloom_target` inside `albedo_for(...,
bloom=True)`):

```text
Y <= Y_onset:  T = S
Y >  Y_onset:  Y_tgt = Y_onset + (Y - Y_onset) * (W_ref - Y_onset) / (1 - Y_onset)
               T = S * (Y_tgt / Y)
```

is continuous at `Y_onset`, leaves every sub-bloom colour (`Y <= Y_onset`,
including all darks, midtones, saturated reds, and saturated blues)
bit-for-bit unchanged, preserves exact linear RGB ratios through the
ClearDay grade shoulder (`< 1/255` on `FER_360_99` blue/cream and
`MG_MGA_58` pastel green on both game and fallback grades), maps pure
white `(255, 255, 255)` to the exact `A_white` ceiling (`Y709_post =
1.00000`, zero #733 bloom regression), and keeps the entire neutral
ramp `0..255` strictly monotonic. Applying the same bloom-bounded
highlight map to layered (`MetalScale` / saturating-Fresnel) finishes
while retaining their flat `Tint3 = Tint2` and `relative=False` keeps
`VW_Beetle_04` 7/11 ordered and brings the four remaining over-budget
selected entries (`TOY_RAV4Sport_04` slots 0–1, `VW_Beetle_04` slots
4–5) under Reinhard white (`0` rows over `W` across all 4,204 picked
finishes). The broad-specular budget (`sheen_cap`) continues to be
computed from the original pre-bloom pigment so highlight compression
never buys back extra metallic sheen.

#### Roster survey, adaptation and garage checks (#810)

Full 721-source palette survey (4,204 picked finishes, 9,880
same-metallic pairs, `paint.apparent`, `LIGHT_REF = 2.13`, 6-pass
`paint_model.uniform_panel`, `paint.screen` rounded to 8-bit sRGB):

| Metric | Pre-#809 (`34d3d9f4`) | Master (`#809`+`#811`) | After (`#810`, game) | After (`#810`, fallback) |
| --- | --- | --- | --- | --- |
| CIE L* reversals (9,880 pairs) | 223 | 225 (+5 new) | **210** (0 of 5) | **150** (0 of 5) |
| Rec. 709 reversals (gap > 3) | 304 | 304 (+2 new) | **290** (0 of 2) | **174** (0 of 2) |
| `BUG_Veyron_09` 4 vs 6 (`La = 0.2`) | `(241,238,234)` / `(210,208,200)` (34) | `(212,210,204)` / `(210,208,200)` (4) | **`(205,203,197)` / `(189,185,178)` (19)** | **`(210,206,201)` / `(190,186,179)` (22)** |
| Neutral ramp `190..255` (every 10/5) | levels at `225` (`238`) | levels at `215` (`211`) | **`190→175, 200→179, 210→184, 215→187, 225→193, 235→198, 245→204, 255→210`** | **`190→176 .. 215→188 .. 245→209, 255→214`** |
| Median ΔE76 (ref / ref+bloom) | 7.77 / 5.95 | 9.03 / 9.02 | 10.67 / 10.67 | 9.19 |
| p90 ΔE76 (ref) | 31.28 | 31.47 | 31.58 | 17.45 |
| Median `sun_gain` (L*) | 5.41 | 5.41 | **6.51** | |
| Max pre-coat `Y709_post` (single / all) | 1.256 / 1.256 | 1.000 / 1.235 | **1.00000 / 1.00000** (`0` > W) | **1.00000 / 1.00000** (`0` > W) |

- **Scope of change vs `#809`:** 1,149 of 4,204 picked finishes on 546
  of 721 cars (213 at slot 0): 514 white, 258 yellow, 255 light grey /
  silver, 53 pale blue, 44 bright/pastel green, 24 bright orange, 1
  light red. All 3,055 sub-bloom finishes (including all blacks, dark
  colours, mid-greys, and saturated reds/blues) are unchanged.
- **All six `#810` pairs restored** (ClearDay game grade, `La = 0.2`):
  `BMW_507_59` 7/9 `L*` `76.3 < 79.6` (Rec. 709 `187.9 < 195.8`),
  `CHE_BelAir_57` 5/6 `76.8 < 77.2`, `PON_Firebird_68` 6/10 `77.4 > 76.4`,
  `SEA_IbizaCupra_09` 9/10 `77.5 < 81.3`, `VW_Beetle_04` 7/11 `79.5 < 81.0`,
  `LAM_Murcielago_05` 3/14 Rec. 709 `180.4 < 187.4` (`L*` `74.7 < 79.0`).
  All six also preserve order on the offline fallback grade.
- **`BUG_Veyron_09` 4 vs 6 across `La`, views, and lighting:** `Tint2`
  moves from `(0.323, 0.362, 0.350)` / `(0.314, 0.343, 0.325)` (+3–7%) to
  `(0.284, 0.310, 0.305)` / `(0.227, 0.245, 0.237)` (+25–28%). Across
  `La = 0.116, 0.15, 0.20, 0.26, 0.37` the channel separation is 15, 16,
  19, 21, and 23 codes (`ΔL* = +4.7..+7.2`). Across sunward viewing angles
  `N·E = 1.0..0.1` (`paint_model.shade`, `La = 0.2`), diffuse separation
  is 10..25 codes (`ΔL* = +3.1..+9.0`), staying ordered even with unit
  environment reflection (`env = 1.0`, `ΔL* = +2.5..+2.8` facing to
  `+0.7..+1.7` grazing). Under front-end/garage neutral lighting (`sun
  1.5`, `ambient 0.3/0.7`), a sunward door panel separates by 15 codes
  (`(175, 171, 166)` vs `(166, 160, 151)`).
- **`#733` pure-white check:** `MIT_LancerEvoVIGSR_99 [0]` (`#ffffff`) is
  unchanged at `Tint2 = (0.31342, 0.36138, 0.37999)`, `Y709_post = 1.00000`,
  `s2i = 0.0`. `NIS_370Z_10 [3]` (`#fcfcfc`, 3 codes below `#ffffff`)
  moves slightly down to `Tint2 = (0.30146, 0.34589, 0.36289)`,
  `Y709_post = 0.9737 < 1.0`, `s2i = 0.0`.
- **Confirmed-runtime (paired headless VM, ClearDay):**
  `vm2-20261221-071912` (before, `df57dea2`) vs `vm2-20261221-072634`
  (after), probing `BUG_Veyron_09` seq 4 & 6, `NIS_370Z_10` [3],
  `MIT_LancerEvoVIGSR_99` [0], and `BMW_507_59` seq 7 & 9 (`chase`, `fq`,
  `deck`). Median painted rear-deck RGB / CIE L* on matched `deck` shots:
  - `BUG_Veyron_09` seq 4 vs seq 6: before `(239, 236, 228)` `L* = 93.43`
    vs `(239, 235, 225)` `L* = 93.10` (`ΔL* = +0.33`, max gap `3` codes —
    visually identical); after `(233, 229, 221)` `L* = 91.05` vs
    `(215, 210, 198)` `L* = 84.29` (`ΔL* = +6.76`, max gap `23` codes —
    clearly distinct warm white vs light silver-grey).
  - `BMW_507_59` seq 7 vs seq 9: before `(243, 235, 216)` `L* = 93.20` vs
    `(242, 231, 173)` `L* = 91.26` (reversed in game by `+1.94 L*`); after
    `(220, 210, 183)` `L* = 84.34` vs `(236, 223, 159)` `L* = 88.50`
    (restored to `+4.16 L*` in favour of seq 9).
  - `NIS_370Z_10` [3] (`#fcfcfc`): `(236, 234, 230)` `L* = 92.75` before
    vs `(230, 228, 224)` `L* = 90.64` after — zero `#733` bloom washout,
    with crisp panel lines and badges. `MIT_LancerEvoVIGSR_99` [0]
    (`#ffffff`) unchanged.

### Grazing reflection curve and `MetalScale` transmission (#733)

Even with section 8's Schlick diffuse transmission and section 9's
uniform diffuse ceiling, hardcoded `g_hCustomFresnelPower = 1.0` caused
GPCH 26's additive reflection term
`0.5647115 * 3 * max(0.025, (1 - mu)^p - 0.5)` to overshoot Forza's
Schlick clearcoat `0.9 * (F0(n) + (1 - F0(n)) * (1 - mu)^5)` by
`+0.1527..+0.1852` across `mu = N·E = 0.20..0.30` (chase-view sloping
roofs and rear hatches), pushing `#ffffff` and `#fcfcfc` back past
Reinhard white `W = 5.0` at unit environment (`e·Y709 = 5.938` and
`5.653` under 6-pass `uniform_panel` at `env = 1.0, La = 0.2`). In
addition, excluding `MetalScale > 0` from `_transmitted_finish` left
bright metallic whites (`TOY_RAV4Sport_04 [0, 1]`, `VW_Beetle_04 [4, 5]`)
without grazing transmission (`e·Y709 = 9.286 / 9.124` on RAV4).

#### Derivation (`paint.custom_fresnel_power`, confirmed-static)

Project Forza's Schlick clearcoat onto GPCH 26's reflection curve in
projected-area (`N·E`) weighted L2 over `mu in [0, 1]` (matching
`two_tone_power` and `broad_lobe`), optimised over the positive numeric
search bracket `[0.02, 4.0]` (matching `two_tone_power`'s `0.02` lower
bound; GPCH 26's `pow_sat_pp` accepts any positive finite float):

```text
cfp(n) = argmin_{p in [0.02, 4.0]} integral_0^1 mu * [
    0.5647115 * 3 * max(0.025, (1 - mu)^p - 0.5)
    - 0.9 * (F0(n) + (1 - F0(n)) * (1 - mu)^5)
]^2 dmu
```

For `0 < FresnelScalar <= 1`, `FresnelScalar / 0.9` scales both GPCH 26's
`g_hCustomReflectionAmount` and Forza's Schlick reflection equally and
cancels out identically, leaving a function of `FresnelIndex` alone (at
`FresnelScalar == 0`, reflection is zero regardless of power).
Substituting `x = 1 - mu` splits the integrand at the kink
`x0 = 0.525^(1/p)` into exact closed-form polynomials, strictly unimodal
on `[0.02, 4.0]` for all `F0 in [0, 0.99]`.

- For `Normal.xml`'s `n = 1.55`, `cfp(1.55) = 1.4348` (`1.435` rounded to
  three decimals), halving `N·E`-weighted reflection RMSE from `0.0588`
  to `0.0271` and cutting mid-grazing overshoot at `mu = 0.30 / 0.25 / 0.20`
  from `+0.1527 / +0.1780 / +0.1852` to `-0.0177 / +0.0286 / +0.0598`.
- Across `n >= 1.0`, `cfp(n)` decreases monotonically from `1.601`
  (`n = 1.0`) through `1.435` (`n = 1.55`) and `0.940` (`n = 2.455`) to
  `0.112` on FM4 `BEN_PMContinental_11` (`n = 7.0`, `F0 = 0.5625`,
  `RMSE = 0.1623`).
- **Grazing energy-conservation check** (`paint_model.uniform_panel`,
  worst-case sunlit normal, `env = 1.0`, `La = 0.2`, excluding narrow
  glint `(R·E)^1500`): `#ffffff` drops `5.938 -> 4.935 < 5.0` and
  `#fcfcfc` drops `5.653 -> 4.674 < 5.0` across all `mu in [0, 1]`.
- **`MetalScale > 0` (`TwoToneScale == 0`) transmission:** Forza's body
  shaders (`FH1 0x7a3e8`, `FM4 0x16600`) apply `(1 - fr)` *after*
  `MetalColor` blending, and `paint.py` does not use `Tint3` for
  `MetalColor` when `TwoToneScale == 0`. Allowing `MetalScale > 0` with
  `TwoToneScale == 0` and valid `0 <= FresnelScalar <= 1, FresnelIndex > 0`
  into `_transmitted_finish` gives all 56 such picked finishes on 23 cars
  the same Schlick grazing transmission (`TOY_RAV4Sport_04 [0, 1]`:
  `e·Y709` `9.286 / 9.124 -> 4.935 / 4.529`; `VW_Beetle_04 [4, 5]`:
  `8.751 / 8.935 -> 3.548 / 3.996`) and deduplicates RAV4 sequences
  10–14 back into 1–5 (11 distinct finishes `[1..9, 15, 18]`), leaving
  zero single-pigment or `MetalScale` finishes above `W = 5.0` across
  all 4,195 picked finishes on 721 cars (`362 -> 1`, the sole remaining
  case being the two-tone flip `TVR_Sagaris_05 [7]` at `mu = 0.0`,
  `5.044`, whose `Tint3` encodes the flip colour).
- **Shader interactions:** `FORZA_Decal_LOD1` (`decal_shaders.py`)
  already reads `g_hCustomFresnelPower` and activates `liveBody`
  transmission on `g_fresnelpower == 5`, so body decals match GPCH 26
  automatically; `shows()` is diffuse-only (no reflection); GPCH 14
  traffic ignores `g_hCustomFresnelPower` (hardcoded `cfp = 1`) and
  inherits the transmitted tints. Darker scene adaptation (`La < 0.2`),
  bright sky reflections (`env > 1`), and narrow sun glints `(R·E)^1500`
  are engine-level ClearDay behaviour shared with vanilla white cars.
- **Confirmed-runtime & offline render_compare:**
  - Offline `render_compare diff` (`out/rc/paint-733`, 5 FH1 cars):
    `FOR_FocusRS500_10` (satin `FresnelScalar = 0.0`, `MetalScale = 1.0`)
    renders identically (`0%` diff); `TOY_RAV4Sport_04` (`body` up to `31%`),
    `FER_F40_87` (`body` up to `27%`), `NIS_370Z_10` (`body` up to `9%`),
    and `MIT_LancerEvoVIGSR_99` (`body` up to `3%`) change exclusively on
    `body` grazing surfaces toward the Forza reference with zero unintended
    region changes.
  - Paired headless VM ClearDay runs `vm1-20261226-015213` (before) vs
    `vm1-20261226-022351` (after), probing `MIT_LancerEvoVIGSR_99 [0]`
    (`#ffffff`), `TOY_RAV4Sport_04 [0]` (`#fffff5`, `MetalScale = 0.03`),
    `FOR_FocusRS500_10 [0]` (satin control), and vanilla `224 [0]` (white
    control) in matched `chase` and `deck` views: on `TOY_RAV4Sport_04 [0]`
    chase, the grazing roof strip drops from blown-out `(235, 233, 224)` /
    `(238, 236, 230)` (`L* = 92.3..93.4`) to crisp shaded pearl white
    `(207, 206, 193)` / `(223, 222, 215)` (`L* = 82.5..88.4`, `ΔL* = -5.0..-10.5`);
    on `MIT_LancerEvoVIGSR_99 [0]` chase, the grazing roof tightens from
    `(225, 222, 217)` (`L* = 88.57`) to `(221, 219, 214)` (`L* = 87.43`);
    `FOR_FocusRS500_10 [0]` and vanilla `224 [0]` are visually unchanged.

## Fitted-rule audit (updated for #414 and #733)

Every rule and constant of `convert/paint.py`, against AGENTS.md "Rules come from data,
never from fitting". Classes as in `wheels.md`'s audit (derived, choice, fitted, unknown,
numeric, budget, tooling).

### Left fitted or unknown, with their issues

| Rule | Value | Class | Why it stays | Issue |
| --- | --- | --- | --- | --- |
| The grade without the game (`GRADE_FIT`, `src/dsfforza/data/paint_grade.json` monotone neutral diagonal) | | fitted (offline fallback only) | used only when DSF's `media/SfxMisc.fchunk` is unavailable (CI / offline); ClearDay's 16³ LUT is a copyrighted game asset that cannot be shipped in the repo. Restricted to the densely sampled monotone neutral diagonal `[i, i, i]` in #811 (0 floor collapses across 4,204 finishes; real builds read `SfxMisc.fchunk`) | #811 (resolved) |

### Derived or choice (kept)

- **Section 9:** section 8's diffuse bound extended to the uniform-patch
  Reinhard white point, six filtered inputs to each factor of the bloom product,
  highlight-range mapping above `0CFF7616` bright-pass onset
  (`highlight_bounds`: `[Y_onset, 1] -> [Y_onset, W_ref]` along the swatch's
  linear hue ray, zero fitted parameters; #810), derived `custom_fresnel_power`
  (exact `N·E`-weighted L2 projection of GPCH 26's reflection curve onto Forza's
  Schlick clearcoat over the positive numeric search bracket `[0.02, 4.0]`;
  `n = 1.55 -> 1.435`, halving reflection RMSE `0.0588 -> 0.0271`), and
  `MetalScale > 0` (`TwoToneScale == 0`) Schlick transmission (#733).
- **Section 7:** the 16 SPSP limit, prefix in factory colour order, albedo at the
  first clipped bright-pass or grade signal in sunlight, zero broad highlight when
  both Forza amounts are zero, `broad_lobe` (L2 projection of Forza's `B2 + B3` onto
  DSF ClearDay's single sun lobe using `FORZA_SUN_LUM = 0.60` from FM4's 24 outdoor tracks
  and FH1 Colorado `TimeOfDayA.xml`, with `PaintScale` and vertex SH cancelling identically),
  section 8’s unoccluded diffuse and remaining broad-lobe budget, and for layered finishes
  `sheen_knee` (ClearDay `0CFF7616` bright-pass saturation ceiling `1 + La + 0.5` on the
  combined sun + broad-lobe peak `LIGHT_SUN * A + s2i * 0.565 * s_LightSpecularColour * A`).

- **DSF engine and runtime:** the SPSR layout and `g_vec4TintColour1_Alpha` (read by no
  shader); the fresnel mix (`apparent`, section 1); the post chain (`REC709`,
  `TONEMAP_OFFSET`, `LUMINANCE_W`, `MIDDLE_GREY`, `WHITE`, `exposure`, `tonemap`; section 2);
  the ClearDay grade LUT (`GRADE_UID`, `grade_lut`, section 4); the sRGB encode;
  `REFLECTION` 1.0 (DSF's reflection 0.042 and 0.85 x the amount, facing and grazing; Forza's
  Schlick at n 1.55 x `FresnelScalar` 0.9 gives 0.042 and 0.9: both ends match, with
  `reflectionScaler` assumed 1, section 6).
- **Measured runtime values:** `LIGHT_REF` 2.13 (the median sunlit panel's light over its
  albedo in 33 dumped frames), `LIGHT_SUN` 3.0, `LIGHT_AWAY` 0.8, `LA_REF` 0.2. Taking the
  median panel as the reference is a choice (section 6, "the reference panel a choice").
- **Forza data:** `Combo_Colors` (swatch, metallic flag, order; repeats per livery dropped),
  the colour's `ColorShaderSettings<n>.xml`, `FORZA_BODY` and `FORZA_METALLIC_BODY` (Shared.zip's
  Normal.xml and Metallic.xml), the sRGB decode of their colours (#379), the single pigment and
  Schlick transmission (section 8), the two-tone curve
  (`two_tone_power`: the DSF power whose curve best follows Forza's decoded
  `1 - sat(N.E + bias)^power` over the projected area, a fit to Forza's own function).
- **Numeric:** `_AREA_STEPS`, `_solve`'s exponent and iterations, `albedo_for`'s 14
  halvings, the 10 / 0.01 fresnel of a flat entry (no effect when colour 3 = colour 2), the
  1.0 cap on `TwoToneScale`.
- **Tooling:** `colour_group`, `survey_entry`, `survey`, `build_palettes`.

## The probe

Three things made `paintprobe` harder than `lampprobe`:

- **DSF Enhanced wraps `IDirect3D9`** and installs its device hooks after `CreateDevice`
  returns. The probe hooks `IDirect3D9::CreateDevice` on the object `Direct3DCreate9`
  returns; the device's methods it patches afterwards.
- **The device's vtable entries go back to the d3d9 functions** about every 200 ms (the
  probe's own log, `hooks (watch)` lines in run `vm1-20261030-152849`; most likely d3d9's own
  table swaps). The default (`hooks=vtable`) re-applies the hooks every 200 ms from a thread;
  it misses some frames, but the dumps it caught came out whole (run `vm1-20261030-152849` used an
  earlier build that slowed to every 2 s after two minutes; `vm1-20261030-163744` the final
  one). `hooks=chain` re-points the 5-byte jumps DSF Enhanced puts at the d3d9 functions to
  the probe instead (every frame seen), but both runs with it stalled in the story load
  (`vm1-20261030-154458` and its retry), so it is off by default.
- **The back buffer is 1600 x 900 with the 1280 x 720 3D view centred in it** (offset 160,
  90, not scaled: found by correlating the two), so the final image of a pixel is
  `bmp[y + 90, x + 160]`.

The runtime vertex shader of the player car (`8E0B446E`) differs from GPCH 26's (`905B712A`):
DSF Enhanced replaces vertex shaders (jitter). The probe identifies programs by their pixel
shader, which DSF Enhanced leaves alone.

## Open

- Which of the 64 grade LUTs in `SfxMisc.fchunk` each mood's `idColourGrading` selects
  (ClearDay's is UID `0012e109a4d88c2d`).
- Shade: the shaded bins (few pixels in these frames) come out a little bluer in the model
  than in the frame. A run with the cars parked in a building's shadow would test the
  hemisphere ambient and the shadow map's edge.
- Traffic paint (GPCH 14): the same paint maths, a static cube map and the city light map;
  not compared pixel by pixel.
- Broad highlight `B3` sky-axis residual (section 7): DSF's `GLOBAL_Chassis` shader has
  only one sun-aligned lobe zeroed by PSSM, so the component of Forza's upward `B3` lobe
  orthogonal to `L_spec` (and active in shadow) has no DSF counterpart.
- Section 8 and 9 bound diffuse, restore Schlick transmission (including
  `MetalScale > 0` with `TwoToneScale == 0`), and project GPCH 26's
  `g_hCustomFresnelPower` onto Forza's Schlick reflection so unit-environment
  white finishes stay below `W = 5.0` at every `N·E in [0, 1]`. Darker
  adaptation (`La < 0.2`), bright sky reflections (`env > 1`), and narrow
  glints remain engine-level ClearDay behaviour shared with vanilla cars.
- The upload transfer and reflection scaler are known. The path from database
  colour to the input of the upload is still only partly traced.

### Per-sequence stripes (#1202, confirmed-static)

`StripeColors` joins `Combo_Colors` by **both** Ordinal and Sequence. Only
selected rows override the pixels already in the atlas. `Combo_Colors_Exceptions`
is insufficient to drive the shader. For example, FM4 Chevelle sequences 1
and 5 have ColorStripe 0xf0f0f0 in StripeColors, while the exceptions table
lists 0xffffff and even supplies an entry for the other, black stripes.
FM4 Carrera RS sequences 1 through 4 share 0xf2f2f2 paint and specify red,
green, blue and black stripes. These are distinct finishes before the
16-entry SPSR limit. The FM4 Esprit Turbo has a single nodamage.tga and
two rows, 0xfdfbfc with 0x950618 and 0xe53132 with 0xc89f50. Read the
low 24 bits and linearise the sRGB channels as in section 8.

Reproduce with `tools/re/forza_lens.py` on the FH1 and FM4 race programs
(body 0x7a3e8 and 0x16600, stripe_badge 0xddabc and 0x3f4f4).
Use section 8's unit sky, no direct or reflected light, FresnelScalar zero,
a red base texel, green PaintColor, blue StripeColor and unit paint scales.
Squaring the output for body, body_2, body_3 and stripe_badge gives

| StripeColor.w | alpha 0 | alpha 0.5 | alpha 1 |
| --- | --- | --- | --- |
| 0 | green | (0.5, 0.5, 0) | red |
| 1 | green | (0, 0.5, 0.5) | blue |

With StripePaintScale 0.5 the middle entry in the second row becomes
(0, 0.375, 0.375). With unit scales, changing StripeMetallicAmt alone to
1 leaves this diffuse result unchanged. These ports keep DSF's existing
coat and light budget. They do not model separate metallic stripe lobes.
The stock race branch (`psIsStockRaceCar`, b134) returns texture RGB in
all six cases. Exclude Data_Car.HasRaceLivery (FM4 0x82407bbc..0x82407c0c,
FH1 0x82543894..0x825438e8), even when a StripeColors row exists.

Carry the linear stripe through the spare X, Z and W components of
g_vec4TintColour1_Alpha (see forza-decal-re.md section 1). Store
(R, metallic, G, -1 - B) for a stripe. A zero-initialized parameter,
a vanilla palette or a previous port leaves the texture ink active.
The decal program changes the ink input before coverage and transmission.
It leaves the atlas alpha, depth test, trim and badge programs unchanged.
The optional field also reaches the WebGL packet and headless replay.

A DSF car binds one nodamage atlas. Match BaseTexture to the selected
file (including source.json variants). A different atlas may have a
different mask or multicolour artwork. The other files require separate
texture selection and are outside this palette change.
