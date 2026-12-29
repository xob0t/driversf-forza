# Garage pictures, HUD badge and model name

Updated: 2026-12-22

How DSF shows a car's picture, maker badge and model name, and how ported cars get their
own. Code: `src/dsfforza/game/gui_assets.py`, `src/dsfforza/game/car_render.py`,
`src/dsfforza/build/car_gui.py`, `tools/asi/src/mod_hud.cpp`. Evidence tags as elsewhere.

## What reads vehicleStats (confirmed-static)

`Driver.exe` calls the Lua global `getVehicleStats(id)` and reads fields via the Lua C API:

| Function | Reads | Use |
| --- | --- | --- |
| `FUN_006c57d0` | `Selectable`, `Manufacturer` (int), `ManufacturerName` | garage maker list: **loops model IDs 0 to `0x12F` (303) only**, groups cars by the first 15 characters of `ManufacturerName` upper-cased, keeps `Manufacturer` as `"%c"` for the badge |
| `FUN_006c4f80` | `Selectable`, `Picture1` | garage picture: hashes the name (`FUN_00baa250`) and looks it up in `gui.sp` |
| `FUN_006f07d0`, `FUN_006f3bc0` | all fields incl. `Picture2/3`, `Speed`... | online lobby and vehicle packs |
| `FUN_007daef0` | `Picture1` | online URL parameter |

`Picture2`/`Picture3` (`*_icon_large`, `*_icon_small`) are online-lobby only and not in
`gui.sp`. Without `dsfcars.asi [garage]` (which lifts the loop to IDs 0..999, `asi.md`),
IDs 304+ never appear in the garage. Free IDs below 304: 0..61 plus 92 unused vanilla gaps
in 62..303 (123, 131, 277 and 289 are in the archive without `vehicleStats`; `ASI_LOW_IDS`).

## Garage pictures: Install/gui.sp (confirmed-static)

```text
root   921 x SPOI 'Spoolable Item'  MDXN/DRSP {TEXC {UIDC u64, DXTC DDS}, MDID u64}
       SSIC, BINF ("SpoolablePackagerDLL v2.15.0.0", 17/08/11)
SSIC/NONR
  UIDL  u32 count (921), count x {u32 name hash, u64 texture UID}
  SPOL  u32 count, count x u64 texture UID, in SPOI order (= each SPOI's UIDC)
  SSLP  0x1C header (+0x02 u16 count; +0x18 slots 10, 16, 2, 0),
        count x {u16 spool id, u16 root index, u16 kind 0}
```

Name hash is the script-package CRC variant (`lua_scripts.CRC_TABLE`, init `0xFFFFFFFF`, no
final xor) of the lower-cased name (`nissan_370z` = `0x320E7FF2` = UIDL 694 = SPOI 495).
142 of 144 `Picture1` names are in `gui.sp` (`chevrolet_camaro_Z28` and `dodge_monaco_cop`
are absent). Pictures are 512 x 256 DXT5, no mips (DDS flags `0x81007`): an opaque backdrop
panel (`x 1..469`, `y 1..199`, monochrome Bay Bridge & San Francisco skyline photo with a
1-px transparent border at `x = 0`, `y = 0`) with maker logo and model name on the left,
front three-quarter car on the right (facing right, overhanging bottom-right with a soft
shadow), transparent elsewhere.

`gui_assets.add_pictures` patches a copy of `gui.sp` without moving vanilla payloads
(appending new SPOIs with vanilla-shaped UIDs `byte 1 = 0x12`, `byte 7 = 0x2D` and a rebuilt
SSIC; `append_patch` shifts root payloads down by a multiple of `0x1000` once the 100 free
root rows fill). Every picture is rendered from the vanilla camera (`render_car`,
`car_render.py`; `--fh1-thumbnails` still supports legacy 768 x 288 `k_8_8_8_8` FH1
thumbnails, which are eye-level and mirrored). Backdrop is recovered per pixel as the
pixelwise median of unmasked vanilla pictures after masking each car's fitted 3D silhouette
plus measured drop shadow and its `vehicles_font` badge/plate glyphs ("Backdrop recovery"
below); logo and name are the car's 1:1 HUD badge and plate glyphs ("Picture layout" below).

### Camera and render

#### Camera

Measured via `uv run dsff gui_assets camera` (silhouette IoU fit against 24 vanilla pictures
and 31 FH1 thumbnails):

| Source | Cars | Yaw (median, range) | Pitch | Distance (car lengths) | Overlap |
| --- | ---: | --- | --- | --- | --- |
| vanilla garage pictures | 24 | 36.5 (33..40) | 13 (9..21) | 1.30 (1.07..2.0) | IoU 0.75..0.94 |
| FH1 thumbnails | 31 | 35 (30..40) | 1 (0..4) | 1.43 (1.10..2.0) | 0.81..0.93 |
| old `render_car` | | 38 | 12 | 2.4 | |

FH1 thumbnails sit at eye level (12° lower) and are mirrored to face right (mirroring badges,
plates and steering side). Every car is therefore rendered from `VANILLA_CAMERA` = yaw 36.5°,
pitch 13°, distance 1.3 car lengths.

**Renderer (`src/dsfforza/game/car_render.py`, ~1 s/car in numpy):**

- **Geometry:** clean exterior (kind 2) and wheel part placed on every UPVH hub quaternion
  (`render_car` calls `load_scene(..., interior=False)`). Kind 2 already contains every car's
  own cabin (the converted cockpit cabin / chase ring for converted-cockpit ports, Forza's
  LOD-1 cabin for non-cockpit ports, and the vanilla chase cabin for stock vehicles); loading
  kind 1 on top drew the host car's vanilla interior (hood, roof, sunroof, mirrors) through
  ports that keep their host's kind-1 interior. Wheel-part submodels whose vertices all have
  semantic 9 byte 3 = 2 are skipped (`_fades_in`, speed-blur discs `#211`/`#221`).
- **Raster & depth bias:** 1–16 px tiles, two-sided with back faces losing depth ties
  (when `load_scene(..., interior=True)` is used by `render_compare`, interior fragments win
  only when nearer by 0.2% behind glass, 3% elsewhere).
- **Glass & materials:** two transparent layers (~58% transmission + Schlick Fresnel +
  highlight); SSIC shared textures read channel-packed (`tex.r * lerp(1, paint, tex.b)`,
  `lights.md`), local textures as colour; paint uses palette entry 0 ("Paint colour").
- **Light & framing:** studio environment + upper-left key + normal-height ambient with
  un-baked AO (`vertex sky / ((1+n_y)/2)` for a nonzero hemisphere, #694) + floor
  shadow, rendered at 1000x1000.
  The projected aspect predicts height and right/bottom alignment, subject to glyph clearance
  (see "Framing" below).

#### Tone

The coordinate search in `b6d76e82` used ten saturated vanilla cars, each
rendered with a palette entry matching the picture's hue. The original list
survives in this note before #659 (159 Ti, 8C, Giulia TZ2, Spider Duetto, Q7,
TT RS, XLR-V, C10, Camaro SS and Corvette). Its score on value and saturation
percentiles and white share fell from 1.37 to 0.27 on those same cars.

- **Paint Fresnel:** `car_render.Paint` mixes colour 2 -> colour 3 by view angle as the
  shader does (`lights.md`), avoiding the washed-out pink of `paint.apparent` (colour 3);
  low-power/high-bias entries have power raised to 2 and bias lowered to 0.05 (`picture_paint`).
- **Lighting:** environment scaled to 0.25x, paint reflection 0.15 (was 1.0), paint highlight
  0.3x, other reflections 0.3, sky ambient 0.62 (was 0.45), key light 0.96 (was 0.8). Red
  ported pairs improved from median saturation 0.18–0.42 (3–7% white) to 0.67–0.84 (0.2–0.3%
  white; vanilla 0.81–0.90, 0.1% white).

#### Tone validation (#550)

After `game_data prepare`, run `uv run python -m tools.re.garage_tone_heldout`.
The survey writes the projections per picture, `errors.csv` and `shadow.csv`
under `out/tone`. The frozen comparisons below use the original archives
and the renderer after #694. The refits below keep these controls.

Use the same lowest spool IDs, five prefix folds and training-only DXT5
anchors as "Framing". Refit the three framing lines in each training set.
Hold the camera, palette entry zero and geometry fixed. Never choose a paint
or camera using a test picture. Fit the studio image to the predicted box
with glyph clearance, then use the same crop, scale and placement for all
three images. The alternatives are `physical=True` with `DAY_LIT` (including
running lights, palette parameters, tone map and grade) and the opaque
garage base colour converted directly to sRGB with unit exposure. The latter
has no lighting, shadow or window layer. The physical path still shares
parts of the studio light, including the environment, key and occlusion.

Only scoring uses the recovered v3 backdrop. Intersect `vanilla_car_mask`
with alpha at least 250 in **all** three projections. Compute mean absolute
sRGB channel error on this overlap and the absolute differences in
`picture_tone`'s four V percentiles, three S percentiles and white fraction.
Tone error averages the eight differences with equal weight. Both scores
use 0 to 1 units and weight every picture equally. The figures include wrong
paint choices, framing and mesh mismatches. They measure the complete look,
so they cannot identify a material parameter or the effect of one light.

The ten original targets cannot be held out from that frozen studio.
Report all 142 for coverage, 132 outside the search, and separately the
108 whose prefix the search never saw. Only the latter exclude related
models too. They exclude all `alfa`, `audi`, `cadillac` and `chevrolet`
pictures, even when the model itself was never used. Each split below
gives mean absolute **RGB / tone** error.

| Pictures | Count | Studio | DAY_LIT | Unlit |
| --- | ---: | ---: | ---: | ---: |
| All, including tuning | 142 | .20559 / .22031 | .23179 / .19671 | .23900 / .23547 |
| Outside tuning | 132 | .20927 / .21680 | .23128 / .19101 | .24272 / .23020 |
| Unseen prefixes | 108 | .20490 / .22025 | .22743 / .19151 | .23784 / .23230 |
| Unseen, fold 0 | 23 | .21813 / .25505 | .23566 / .21580 | .24707 / .26168 |
| Unseen, fold 1 | 18 | .23241 / .25263 | .23523 / .19833 | .26376 / .26556 |
| Unseen, fold 2 | 11 | .19220 / .17711 | .22662 / .17520 | .23343 / .18522 |
| Unseen, fold 3 | 36 | .18516 / .18705 | .21079 / .16600 | .22418 / .21014 |
| Unseen, fold 4 | 20 | .20744 / .23459 | .24135 / .21233 | .23089 / .23437 |

On the 132 pictures outside tuning, the studio beats DAY_LIT on RGB for
85 cars and on tone for 43. Against unlit the counts are 125 and 77.
Here are the component errors on those pictures.

| Look | V10 | V50 | V90 | V99 | S25 | S50 | S75 | White |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Studio | .06812 | .18604 | .18892 | .16977 | .27121 | .38066 | .43837 | .03131 |
| DAY_LIT | .14599 | .16509 | .19425 | .13963 | .19715 | .30701 | .33150 | .04748 |
| Unlit | .07573 | .20288 | .22590 | .15706 | .28489 | .38451 | .44665 | .06395 |

All 142 have overlap (15,497 to 54,362 pixels). The largest tone miss on
unseen prefixes is the Yellowbird (.4630). Its palette entry zero has two
grey tints. Matching the picture's hue by inspecting the target would leak
its colour. Across all five unseen-prefix folds the studio has lower RGB
error but higher tone error than DAY_LIT. This leaves the authored light
and tone unvalidated. Keep the existing settings and fit markers. A useful
next check would isolate paint-independent surfaces by material ID.

**Floor shadow.** In each column use only alpha at y >= 200, below
`PANEL`. Find the last solid pixel (alpha >= 250) there. Measure downwards
from that edge, keeping transparent zeros and excluding missing columns
and samples past the card. All 142 pictures contribute at the offsets
below. Means give equal weight to each picture.

| Pixels below edge | 1 | 2 | 4 | 8 | 12 | 16 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Vanilla mean alpha | .740 | .396 | .338 | .202 | .065 | .026 |
| Studio mean alpha | .862 | .728 | .702 | .633 | .518 | .401 |

The first pixel can mix car and shadow. The median picture peak is
249/255 on both sides, the highest value the solid cut allows. At offsets
2 and 4, the median across pictures of the within-picture median is
94/255 and 92/255 in vanilla versus 191/255 at both in the studio. The
visible falloff is measurable in pixels. It mixes the footprint, distance
from body to floor, projection, resampling and opacity. It does not
uniquely recover an unoccluded peak or a softness in metres.

Compare at the same x and offset from each image's own edge wherever
both are observed. Average absolute errors per picture, then across
pictures. A control takes the median vanilla alpha at each offset across
all columns of the other four folds (zero without samples). Across 142
pictures, MAE is .35018 for the old floor, .13523 for zero alpha
and .03813 for the training median. On the 132 outside tuning the errors
are .34831, .13468 and .03825. The studio loses to both controls on every
picture. This tests the visible profile only. A screen-space curve lacks
the shadow beside the car and under columns without a visible lower edge.
This motivated fitting a drop shadow to the silhouette.

#### Garage drop shadow (#550)

The vanilla shadow follows the tyre, sill and bumper contours. The old
floor projects a rectangle from the bounding box, leaving a dark wedge
in front of the car and filling the space under high bumpers.

Fit a translated Gaussian blur on each training set. For each training
picture take the solid mask below the panel, extending the first visible
row upwards. Compare the translated blur to the measured alpha at every
observable offset from 2 onwards. Exclude only the first, mixed edge
sample from fitting. Search integer radii 1..5 px, horizontal offsets
−12..4 px, vertical offsets 3..11 px and even peak bytes 70..120.
Average absolute errors within each picture, then over training pictures.
The per-picture loss tables contain no other pictures' data. The search
and median reference height (DXT5 training anchors as in "Framing") use
only the other four folds.

All five folds chose 6 px left, 9 px down, radius 2 and peak 92/255.
Reference heights were 233, 232, 232, 228 and 232 px. Refitting on all
142 gives the same shadow at 232 px. At render time scale the distances
by projected solid height divided by reference height. Blur the car
alpha, translate and composite black behind the straight-alpha render,
then run the usual crop, glyph clearance, area filter and overflow fit.
No reference contour is used for prediction. This includes side falloff
and columns without a visible edge. The metric only tests the strip below
the panel. The old world-space floor remains available through `shade()`
and serves as the frozen survey control (`render_compare` disables shadows).

The different shadow changes the tight crop and hence resampling. First
reproduce the original .35018 / .13523 / .03813 controls. Then require
an observed offset in all three images (vanilla, old and new). Use this
same set for each column below, including the first pixel.

| Test fold | Cards | Old | Zero | Training median | Rendered drop shadow |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 35 | .36538 | .13184 | .03512 | .03940 |
| 1 | 33 | .33921 | .13812 | .03754 | .03901 |
| 2 | 11 | .38003 | .12725 | .03337 | .03809 |
| 3 | 43 | .34026 | .13802 | .04153 | .05098 |
| 4 | 20 | .35444 | .13741 | .03978 | .04826 |
| All | 142 | .35129 | .13560 | .03815 | .04396 |

Mean alpha at 8 px falls from .633 to .219 (vanilla .202). The fit
beats the old floor on 142 cards, zero on 139 and the one-dimensional
median on 49. Zero wins on `unlicensed_buggy_boxy` (.265 fitted MAE),
`unlicensed_stake_truck` (.082) and `volkswagen_baja_beach_buggy` (.224).
The raised bodies leave a second visible contour above the wheels.
No car-specific corrections. The median remains a useful lower-error
control but only describes columns beneath an observed solid edge.

#### Studio search (#550)

The initial coarse neutral-multiplier search (`#699`) scaled the frozen studio's
environment, ambient, key and exposure with neutral grey light, linear clipping
and point-sampled 256 square pixels; it improved RGB MAE (.20559 to .18759) but
lost tone MAE to both controls (.23872 vs .22031 old studio and .19671 DAY_LIT)
in every fold because vanilla garage pictures carry warm golden studio lighting
(neutral white/grey cars and tyres measure linear `R/G ≈ 1.15–1.20`, `B/G ≈
0.65–0.75`), deep unlifted shadows (`V10` mean `0.046` vs old studio `0.107`),
higher contrast (`V90/V99` `0.547/0.775` vs `0.460/0.650`), and richer saturation
(`S50` `0.504` vs `0.116`).

Replace the coarse neutral search with a deterministic 7-parameter studio model
(`GARAGE_STUDIO`: `[w_sky, w_key, w_spec, w_env, tint_r, tint_b, gamma]`, zero
ground ambient, zero glass haze, linear white balance `(tint_r, 1, tint_b)`, and
linear contrast exponent `gamma`) trained on **area-filtered** 512 x 256 card
pixels (four linear basis channels via `car_render.shade` at 512 x 512,
area-averaged onto the card with each fold's training-only framing fit, 1,024
pixels per training card inside that fold's training-only DXT5 anchor mask),
together with three decodable fixes:

1. **GPCH 26 occlusion (`ao_direct=True`, `DIRECTIONAL_OCCLUSION = 0.66`):**
   `ambAmount = ao`, `dirAmount = 1 + 0.66 * (ao - 1)` from SSIC
   `GLOBAL_Chassis(_LOD1)` `g_vDirectionalOcclusionAmount.x` (`paint-re.md`),
   replacing the fitted 0.15 floor and `x 1.6` gain for garage renders.
2. **Real SSIC chrome texture (`00122b73d1fa1227`):** studio mode no longer
   discards chrome's shared atlas; `_shade_studio` reads `tex.r` for diffuse and
   `tex.g` as the specular/reflection mask (GPCH 20/66), eliminating all
   textureless non-paint/non-glass materials (`0 / 142` vanilla scenes).
3. **GPCH 26 paint Fresnel passthrough:** `picture_paint` passes through stored
   `g_fresnelpower` and `g_fresnelbias` unchanged (`PixelShader.hlsl:337`).

Within each training fold use only that fold's training DXT5 anchors for framing
and foreground masks (`interior=False`, matching production `gui_assets.render_car`).
Evaluate every fold's selected parameters at full `1000 x 1000` with glass on
the exact common opaque overlap (`vanilla_car_mask` and `alpha >= 250` across
all five modes). Repeat from the anchors onwards on the stricter 103-card split
excluding all six historical tuning/paint prefixes (`alfa`, `audi`, `cadillac`,
`chevrolet`, `nissan`, `shelby`) from both training and scoring.

| Test fold | Cards | Old studio RGB / tone | DAY_LIT | Unlit | **GARAGE_STUDIO (held-out)** |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0 | 35 | .22416 / .24621 | .24226 / .21530 | .21929 / .24427 | **.20339 / .16369** |
| 1 | 33 | .21550 / .23338 | .24210 / .20819 | .20178 / .22667 | **.18008 / .16173** |
| 2 | 11 | .19117 / .17612 | .22551 / .17346 | .18861 / .17745 | **.17408 / .10788** |
| 3 | 43 | .18103 / .18430 | .21014 / .16601 | .18567 / .19483 | **.16376 / .12475** |
| 4 | 20 | .20650 / .22864 | .24057 / .20929 | .20925 / .22718 | **.18873 / .16794** |
| **All** | **142** | **.20405 / .21658** | **.23096 / .19463** | **.20125 / .21763** | **.18163 / .14772** |
| Outside tuning | 132 | .20766 / .21337 | .23044 / .18908 | .20466 / .21375 | **.18527 / .14715** |
| Unseen prefixes | 108 | .20328 / .21611 | .22675 / .18933 | .20170 / .21671 | **.18190 / .14464** |
| Strict 0 | 23 | .21615 / .24946 | .23507 / .21122 | .21554 / .24950 | **.20191 / .16346** |
| Strict 1 | 14 | .19241 / .21949 | .20694 / .15541 | .20212 / .21650 | **.19097 / .15383** |
| Strict 2 | 10 | .19723 / .18271 | .22920 / .16495 | .19479 / .17732 | **.18359 / .10759** |
| Strict 3 | 36 | .18345 / .18406 | .21062 / .16586 | .18792 / .19479 | **.16461 / .11121** |
| Strict 4 | 20 | .20685 / .22869 | .24101 / .20905 | .20947 / .22649 | **.18965 / .15771** |
| **Strict all** | **103** | **.19785 / .21202** | **.22329 / .18287** | **.20087 / .21442** | **.18323 / .13735** |

`GARAGE_STUDIO` beats old studio, `DAY_LIT`, and `Unlit` on **both** RGB MAE and
tone MAE in **every single fold** on both splits (`5/5` all, `5/5` strict).
Per-card win counts on all 142: beats old studio on 90 RGB / 112 tone, `DAY_LIT`
on 96 / 100, and `Unlit` on 109 / 116 (strict 103: 61 / 83 vs old studio, 66 /
76 vs `DAY_LIT`, 80 / 85 vs `Unlit`). Component errors on strict 103:

| Look (strict 103) | V10 | V50 | V90 | V99 | S25 | S50 | S75 | White |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Old studio | .06511 | .16166 | .18584 | .17106 | .25957 | .38200 | .44637 | .02452 |
| DAY_LIT | .14925 | .15081 | .18181 | .13656 | .17614 | .29684 | .32812 | .04341 |
| **GARAGE_STUDIO** | **.02429** | **.15850** | **.18275** | **.10712** | **.14631** | **.22223** | **.24006** | **.01754** |

Fitted parameters are tightly consistent across all 10 folds (`tint_r` 1.235–1.505,
strict 1.250–1.340; `tint_b` 0.680–0.725, strict 0.680–0.7025; `gamma` 1.17–1.35,
strict 1.27–1.35). Refitting on all 142 cards yields `GARAGE_STUDIO`: `w_sky =
0.4000` (`ambient = 0.645161`), `w_key = 1.1500` (`key = 1.197917`), `w_spec =
1.6562`, `w_env = 2.0000`, `tint = (1.3175, 1.0, 0.6800)`, `gamma = 1.2500`.
`DAY`, `DAY_LIT`, and `DARK` (used by `render_compare`, `forza_render`,
`decal_audit`, `lamp_audit`) keep their default fields (`ao_direct=False`,
`tint=(1, 1, 1)`, `gamma=1.0`, `ground=1.0`, `haze=1.0`) bit-for-bit unchanged.
The garage drop shadow (`GARAGE_SHADOW = (-6, 9, 2, 92, 232)`) reproduces the
validated held-out alpha MAE `.04395` vs `.35107` old floor, `.13556` zero and
`.03807` training median (winning 142/142 vs old floor and 139/142 vs zero).

#### Paint override experiment (#550)

Re-tested at `1000 x 1000` under each fold's held-out `GARAGE_STUDIO` lighting
(comparing exact GPCH 26 passthrough against restoring the legacy
`LOW_POWER_FLOOR = 2.0, LOW_POWER_BIAS = 0.05` override):

- On the **46 affected cards**, exact GPCH 26 improves RGB MAE from `.21494` to
  **`.18550`** (-0.02944, improving all 5/5 folds, 28/46 cards) and tone MAE from
  `.15210` to **`.14133`** (-0.01077, improving 4/5 folds, 20/46 cards).
- On the **34 strict affected cards**, exact GPCH 26 improves RGB MAE from
  `.20491` to **`.18735`** (-0.01756) and tone MAE from `.12427` to **`.12021`**
  (-0.00406); and in the 5-fold re-fit ablation (refitting studio parameters
  separately with vs without the override), exact GPCH 26 wins **5/5 strict
  folds** on both RGB and tone (`.18459 / .13534` vs `.18830 / .13959`; affected
  34 `.18844 / .11802` vs `.20105 / .12723`).

Both overrides (`LOW_POWER_FLOOR`, `LOW_POWER_BIAS`) are therefore removed. On
the 721 ported work chunks, 719 have identical tints, powers and biases; only
`TVR_Sagaris_05` and `TVR_TuscanS_01` change (power 2 to 0.098, bias 0),
restoring their Forza flip-paint saturation (median saturation 0.241 -> 0.623
and 0.561 -> 0.620).

#### Material and depth checks (#550)

**Confirmed-static.** Read the SSIC MACO first passes with
`dsf_materials.material_info` and `tools/re/gpch.py materials`, then the
corresponding pixel programs with `tools/re/gpch.py dis <index>`, and
disassembled `Driver.exe` 1.04 vehicle submission paths:

- **Default paint (`DEFAULT_PAINT`) and shared textures:** SSIC paint MACOs
  `GLOBAL_Chassis` (`001283358afd1027`) and `GLOBAL_Chassis_LOD1`
  (`10122b9653b14e2a`) both carry `g_vec3TintColour2 = (0.8, 0, 0)`,
  `g_vec3TintColour3 = (0, 0, 0)`, `g_hSecondSpecularIntensity = 1.0`,
  `g_hSecondSpecularPower = 3.0`, and `g_vDirectionalOcclusionAmount.x = 0.66`.
  `DEFAULT_PAINT` now uses those exact MACO parameters (replacing the arbitrary
  `DEFAULT_PAINT_SRGB = (150, 20, 20)`). Trim (GPCH 33/41) and chrome (20/66)
  bind SSIC diffuse map `00122b73d1fa1227` (`tex.r` diffuse, `tex.g`
  specular/reflection); tyres (96/104) bind `00122b7bf7fa1227`. Keeping chrome's
  texture in studio mode eliminates all textureless non-paint/non-glass classes
  across all 142 vanilla scenes (`Counter()`, vs 142/142 before); the synthetic
  missing-texture fallback uses D3D9 unbound-sampler white `(1, 1, 1)` (paint
  uses `paint_lin`, glass uses `(0, 0, 0)`), removing the fitted swatch table
  (`0.02`, `0.018`, `0.85`, `0.3`).
- **GPCH 26 Fresnel (`PixelShader.hlsl` lines 337, 340):** takes power directly
  from `c44` (`pow_pp`), multiplies by `c43` and adds `c42` (`mad_pp`), with
  `max(..., 0.0001)` protecting only the base. No floor of 2 or bias cap of 0.05
  exists (`paint-re.md`, "Fresnel"). Both overrides are removed.
- **Confirmed-static, vehicle submission & cull state in `Driver.exe` 1.04
  (resolving why kind-1 and kind-2 never fight in game):**
  - Every vehicle body/wheel submission and entry-lookup path in `Driver.exe`
    1.04 — `0x8a8a50` (`0x8a8b46..0x8a8b94` -> `0x697f10`, body), `0x8a8bb0`
    (`0x8a8c27..0x8a8c4f`, wheels), `0x8a4ef0` (`0x8a4f30..0x8a4f5f`),
    `0x8a50f8..0x8a5124`, `0x8e6250..0x8e6288`, and `0x8f15a6..0x8f15ef` —
    switches a **single scalar draw mask** (`sub eax, 2; je kind_2; sub eax,
    0x3e; je kind_1; else kind_0`): mask `2` submits only kind 2 (clean
    exterior, which already contains its own chase cabin), mask `0x40` (64)
    submits only kind 1 (interior + dials/needles at `0x8a5613` / `0x8a5e6f`),
    and masks `4/8/16/1` submit only kind 0 (full entry). **DSF never submits
    kind 1 (interior) and kind 2 (exterior) in the same view**, so no
    inter-entry depth bias exists in the engine. `gui_assets.render_car` already
    passes `interior=False` (so `LOT_Carlton_89` renders cleanly without kind-1
    bleed and `INTERIOR_BIAS` / `INTERIOR_LENS_BIAS` never execute for garage
    pictures).
  - Default render-state restore (`0x00BBC491` in `0x00BBC380`) binds
    `rs_cullmode = 2` (`0x00E98600[2] = 2 = D3DCULL_CW`, single-sided back-face
    culling for CCW front-facing meshes). Surveying all shared solid SSIC MACOs
    (`GLOBAL_Chassis*`, `GLOBAL_Tyre*`, `GLOBAL_Chrome*`) and all vanilla kind-2
    local MACOs (`94/94` `_Lights`, `60/60` `_Chassis`) shows zero `rs_cullmode`
    overrides (100% inherit `D3DCULL_CW`); only `GLOBAL_Glass*` sets
    `rs_cullmode = 0` (`D3DCULL_NONE`).
  - `BACK_FACE_BIAS`, `INTERIOR_BIAS` and `INTERIOR_LENS_BIAS` remain marked
    `TODO(fit, #550)` solely because `render_compare.build_pair` still passes
    `interior=True` and `dsff_accel` opaque parity tests (`test_accel.py`,
    `test_speed.py`, `test_garage_pictures.py`) assert against them.

**Visual checks (`out/tone/pr_vanilla_compare.jpg`, `out/tone/pr_ported_compare.jpg`):**
reviewed at full `1000 x 1000` render -> `512 x 256` card across 6 vanilla
ground-truth cards (white Quattro S1, white/carbon Zonda Cinque, red Volt, yellow
School Bus, teal Mustang GT390, black/white Charger Cop) and 6 diverse ported
cars (`LOT_Carlton_89`, `TVR_Sagaris_05`, `BMW_M3E30_91`, `FER_F40_87`,
`SUB_WRXSTi_05`, `AST_DB5Vantage_64`). Warm golden balance, rich black tyres/
shadows, real SSIC chrome texturing, and `TVR_Sagaris_05`'s exact `0.098` flip
paint match the vanilla card aesthetic with zero clipping or bleed artifacts.

### Paint colour

Issue `#402`: the garage picture always shows **palette entry 0** (`Combo_Colors.Sequence = 1`,
the maker's lead colour, preserved by `paint.install` across all 573 roster cars), including
black, grey and white.

- Forza has no per-car default colour (`NewProfile_Career_Garage.DefaultManufacturerColorIndex`
  is empty in both games). DSF garage spawns pass `nil` for `ShaderParams`, so the game
  picks a random palette entry on spawn.
- The old "most colourful" picker broke with `#382` (knee-capped albedos tied saturated red
  and yellow, turning 22/33 Ferraris yellow via the mid-grey tie-break).
- Against 74 FH1 UI thumbnails with clear colour matches, entry 0 matched 33 vs 12–17 for
  most-colourful pickers. Across 573 roster cars, Sequence 1 shifts 308 pictures vs v0.1.5
  (29/33 Ferraris red; neutral dark-navy Durango `#0f0c26` -> `#22262e`, `#414`):

| Picker (573 cars) | red | yellow | blue | orange | grey | white | black | green |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| v0.1.4 | 246 | 101 | 72 | 46 | 42 | 36 | 21 | 9 |
| v0.1.5 | 199 | 153 | 78 | 29 | 42 | 36 | 22 | 14 |
| Sequence 1 (current) | 145 | 42 | 94 | 19 | 115 | 89 | 56 | 13 |

## Badge and model name: media/Fonts.fchunk "vehicles_font" (confirmed-static)

The HUD and garage print `Manufacturer` and `Model` as single characters in `vehicles_font`
(`Fonts.fchunk` PCKG 2: `FNTD` + 1024 x 500 DXT5 atlas of 186 glyphs):

```text
FNTD  +0x00 u32 1, u32 glyph count (186), u32 0, u32 ?,
      +0x10 u16 1, 2, 99, 10, 56, 1024, 512, 0
      +0x20 u64 texture UID, u32 width 1024, u32 height 500
      +0x30 count x {u16 code, x, y, w, h, x offset, y offset, 99, 99, 0}, sorted by code
```

Glyphs live in a 99 x 99 cell. Codes 33..255 exist except 60, 127..159, 212, 213 and 245
(`Manufacturer` 33..66 & 253..255; `Model` 67..251; unused glyphs 74..78, 88, 160, 244, 252).
Strings behind `ManufacturerName`/`ModelName` (`"ID:242768"` = `"NISSAN"`) live in
`Locale/<language>/global.fchunk` (`SLRR`: `SLRH`, `SLRC {u32 byte offset, u32 id}` ascending,
`SLRS` UTF-16); the garage uses them for grouping and labels, the HUD does not.

`gui_assets.add_glyphs` appends new rows beneath the vanilla 1024 x 500 DXT5 blocks (keeping
vanilla blocks untouched) and retargets the font root entry. One-byte pool: 212, 213, 245,
then unused glyphs (252, 244, 88, 78..74), then 128..159 (confirmed-runtime to draw as raw
bytes). Code `160` (`0xA0`, NBSP) is excluded: confirmed-runtime to draw blank.

### Accented letters on the nameplates

`text_plate` originally drew only `A-Z`, `0-9`, `- . / &`, silently dropping accents and
punctuation across 96 roster names (6 `É`, 2 `Ó`, 79 `#`, 8 `'`, 1 `( ) ’`, e.g. `REVENTÓN`
rendered as `REVENT N`). Vanilla `vehicles_font` is pre-rendered artwork (4 vanilla plates
draw `É` directly).

Fix (`glyph_strokes`): decomposes precomposed letters via NFD and draws diacritic strokes
above/below, adds dedicated strokes for `Ø Æ Œ Ł Đ Ð Þ Ħ Ŧ Ŋ`, expands ligatures, folds
typographic quotes/dashes, and adds `# ' " ( ) , : ! +` (narrow advance 0.63). Unaccented
names remain byte-identical (`tests/test_speed.py`, `tests/test_nameplates.py`); any
remaining undrawn characters are logged in `_undrawn_characters`. Confirmed-runtime on HUD
and garage cards (`REVENTÓN`, `MURCIÉLAGO`, `TT COUPÉ / S-LINE`, `#02 AUDI A4`).

### Model-script nameplates from Forza emblems (`#139`)

**Vanilla `vehicles_font` plate measurements (confirmed-static, 128 mapped / 141 total model
plates, codes `67..251`):**

- **Geometry in the `99 x 99` cell:** width `19..100` px (median `97`, p90 `99`), height
  `8..47` px (p10 `12`, median `21`, p75 `30`, p90 `37`), aspect `0.45..12.25` (p10 `2.46`,
  median `4.57`, p90 `8.17`), vertical centre `17.5..33.5` (median `25.0`).
- **Luminance & colour (opaque pixels, `alpha >= 128`):** `LumP10` median `85.7`, `LumP50`
  median `186.0` (p25 `157.4`, p75 `211.8`), `LumP90` median `238.0` (p10 `211.2`, p25
  `229.4`); top/mid/bottom thirds median luminance `197.5 / 192.1 / 171.4`; neutral pixel
  blue/red ratio `1.00`. `31 / 128` plates carry authentic colour accents (`SatP90 > 0.25`,
  e.g. red `Ti`, `RS`, `R/T`, `Z06`, `F1`, blue `ZR1`, gold `TRANS AM`).

**Forza emblem source (confirmed-static across 721 unique cached Forza cars: 175 FH1, 546 FM4):**

- Exterior model badges live on stock sections (`forza2dsf.materials.vanilla_sections`,
  excluding `headlight*`, `taillight*`, `interior*`, `wheel*`, `caliper*`, `rotor*`,
  `seat*`, `steering*`, `dash*`, `engine*`, `exhaust*`, `undercarriage*`, `mirror*`,
  `cage*`, `glass*`, `lexan*`) at each section's finest LOD in `<media>.carbin` under
  techniques `emblem` (`643` cars), `badge` (`704` cars), and `badge_chrome` (`11` cars),
  plus small rear `trunk`/`bumperRa` `chrome` lettering within `2.2 cm` of visible emblem
  triangles (per-component bounded `<= 16 x 6 cm` with `+-1.5 cm` vertical Y-baseline
  overlap, capturing hybrid emblems such as `BMW_M6_13`'s chrome `M6` touching the
  coloured `///` `emblem` while excluding chrome trunk moldings).
- **Atlas pairing:** main-carbin (`LOD1+`) UVs always sample `nodamage.xds`
  (`forza_materials.texture_path(folder, NODAMAGE)`), never `nodamage_LOD0.xds` (which
  belongs to `_lod0`/`_cockpit` carbins and has different UV layouts on several cars, e.g.
  `AUD_A4Avant_04` and `DOD_Durango_99`). Forza's alpha-test cutoff is `alpha >= 128`.

**Roster-wide selection and rendering rules (`gui_assets.emblem_nameplate`, zero per-car
exceptions):**

1. **3D spatial clustering & orthographic projection:** visible triangles (`alpha >= 128`
   or `badge_chrome`) are grouped by `2.2 cm` 3D bounding-box proximity (merges 3D-extruded
   multi-letter scripts like `370Z`, `S 2000`, `SLS`, `///AMG`, `M3`, `M5`, `M6`, `RX-7`
   while separating adjacent trunk keyholes and trim bezels). Each cluster's outward surface
   normal is its smallest-variance 3D PCA principal axis (oriented outward by area-weighted
   mean vertex normal, avoiding bevel skew) and rasterized orthographically at 3x
   supersampling with z-buffering and alpha-weighted bilinear RGB interpolation (preventing
   alpha-0 filler bleed).
2. **Physical & geometric filters:** width `5.2..55 cm`, height `0.8..14 cm`, aspect
   `1.4..10.5`, alpha fill `>= 0.12`, horizontal column coverage `>= 0.55` (drops scattered
   rivets), non-uniform luminance on solid blocks (`fill <= 0.94` or `std >= 12`), minimum UV
   span `>= 24` texels unless 3D-modeled (`>= 20` triangles), and mirror-symmetric rear
   hardware pairs (`x1 * x2 < 0`, `|x1 + x2| <= 8 cm`, size within `18%`, NCC `>= 0.72`)
   removed.
3. **Maker logo & wordmark exclusion:** every candidate is compared against the car's
   `ForzaUI.logo(make)` plus its transparent-gap-separated horizontal/vertical symbol and
   wordmark bands (alpha/Sobel/grayscale NCC `>= 0.46` rejected) and against clean-stroke
   silhouettes of `make` tokens (including right-82% sub-crops for `[icon] MAKER` badges;
   rejected when `mk_sim >= 0.29` and `mk_sim >= mod_sim + 0.12`, with `make` words excluded
   from `model` matches so `"1999 LOTUS ELISE SPORT"` still rejects standalone `LOTUS`).
   Unverified single-letter fragments (`w < 6 cm`, `aspect < 2.2`, `mod_sim < 0.45`) are
   dropped before rear pairing.
4. **Zone priority & compositing:**
   - *Tier 1 — rear off-center* (`nz > 0.35`, `z > 0.5`, `|x| >= 0.10`): primary model
     badge zone; when both `rear_left` and `rear_right` survive at similar height
     (`|dy| <= 20 cm`) and combined aspect `<= 9.0`, they are composited left-to-right
     (e.g. `FOCUS ST`, `CIVIC Si`, `C 63 ///AMG`, `SLS ///AMG`, `300 SEL 6.3`).
   - *Tier 2 — rear center* (`|x| < 0.10`): accepted only when model-verified (`mod_sim >=
     0.44`; overrides off-center when `>= 0.48` and `+0.15` above off-center, e.g. `MR2`
     over `GT`, `240SX` over `SE`).
   - *Tier 3 — side fender / rear* (`|nx| > 0.65`): accepted only when strongly
     model-verified (`mod_sim >= 0.46`, rejecting coachbuilder `pininfarina`/`Bertone`/`Zagato`
     and engine badges while keeping `S 2000`, `NSX-R`, `PUNTO`, `CODATRONCA`).
5. **DSF `vehicles_font` styling & fallback:** Forza's `emblem` shader gets its metallic
   brightness from environment cubemap reflection (`CubeScale`, `decals.py`), so dark
   monochrome emblems (`chroma_p90 < 28` and `lum_p90 < 145` or `lum_p50 < 90`, e.g.
   `DeLorean`, `countach`, `TRANSIT`, `GT3`, `GTO`) are lifted to vanilla's vertical studio
   chrome profile (`230 -> 174`, preserving internal relief/3D bevels); dim coloured emblems
   (`max-channel value p90 < 190`) scale toward `220` (`<= 2.4x`) preserving hue without
   clipping saturated reds/blues. Final glyphs
   fit aspect-preserving into `EMBLEM_PLATE_BOX = (98, 34)` (`dsfcar.image_limits`). Cars
   matching a vanilla stock plate keep their vanilla stock plate; cars without a clean
   emblem script (and offline/Web Builder builds without cached `.carbin`/`nodamage.xds`)
   use the model label described below when the source UI font is available.

**Original 721-car emblem survey (49 vanilla-matched + 672 non-vanilla cars):**

Production `gui_assets._collect_emblem_plates` extracts **289 / 672 (43.0%)** non-vanilla
cars as authentic Forza model-script nameplates and falls back cleanly to `_text_plate` on
**383 / 672 (57.0%)** (49 exact vanilla-matched cars keep their stock plates untouched).
Diagnostic tier breakdown across the 672 non-vanilla cars (prior to the final adjacent-chrome
Y-baseline guard that cleanly added 3 hybrid badges):

| Bucket (672 non-vanilla cars) | Cars | Share |
| --- | ---: | ---: |
| Extracted — rear off-center single (`rear_one`) | 208 | 31.0% |
| Extracted — rear left + right combined (`rear_both_combined`) | 42 | 6.3% |
| Extracted — rear left + right single pick (`rear_both_one`) | 24 | 3.6% |
| Extracted — model-verified side (`side_verified`) | 7 | 1.0% |
| Extracted — model-verified rear center (`rear_center` / override) | 5 | 0.7% |
| **Production extracted Forza model scripts (final)** | **289** | **43.0%** |
| **Production fallback to `_text_plate` (final)** | **383** | **57.0%** |

On the 49 vanilla/Forza ground-truth pairs (which retain their vanilla plates in production),
17/49 extracted a Forza script (all 17 authentic: 16 exact model scripts like `370Z`,
`Cygnet`, `RAPIDE`, `V12 Vantage`, `TT RS`, `DeLorean`, `Challenger R/T`, `HORNET`,
`F1 McLaren`, plus Cadillac's `V` crest on `CAD_CTSV_09`), with zero maker logos, zero
coachbuilder badges, and zero hardware false positives. Every one of the 286 non-vanilla
extracted scripts was visually reviewed on contact sheets (`~268/286` clean authentic scripts;
~18 residual misses from framed maker wordmarks/keyhole proximity/trim-only badges such as
`ALF_Montreal_70`, `FIA_Coupe_00`, `GMC_Typhoon_93`, `HUM_H1Alpha_06`, `JOS_JT1_10`,
`KEN_T440_12`, `NIS_Fairlady432Z_69`, `NIS_Micra_11`, `TOY_CelicaSSI_03`, `SUB_WRXSTi_05`).

### Nameplate transport (#139, confirmed-static)

The [follow-up inventory](https://github.com/xob0t/driversf-forza/issues/139#issuecomment-8099268103)
counts the 141 distinct `vehicleStats.Model` codes, including artwork lost by grouping
on 128 maker/model names. For example, Camaro SS codes 108 and 109 measure 98 × 31 and
98 × 19. Of those 141 FNTD rectangles, 28 exceed 98 px wide and 18 exceed 34 px high.
The maxima are 100 × 47. Their top thirds are brighter than their bottoms on 83 plates,
equal on 20 and darker on 38. These measurements give no universal chrome ramp.

In the 721-car build at `1425322e`, every one of the 289 selected scripts had a
`plate.png` byte-identical to generated text. Even the dimensions differed on 283.
`dsfcar` re-rendered unique model strings. Then `car_gui` shared one glyph per string.
Among the 289 selections, 63 cars share 25 model names (22 groups with differing
dimensions), including GTO and INTEGRA TYPE-R across makers.

Resolve each full model under its DSF maker (including unambiguous normalized matches),
then use the existing extracted script or text. A name override skips extraction.
The picture and HUD take the same RGBA image. Before parallel packaging starts,
`gui/nameplates.zip` records the final PNG, source and SHA-256 per car, including on
picture cache hits and builds without pack reuse. Old builds without this snapshot
resolve from available source data. The package fingerprint includes source and PNG
digest. Format 1 adds optional `source.plate_source` (`vanilla`, `emblem`, `text`).
Only vanilla copies may use the original 100 × 47 bounds. The installer retains their
stock codes and offsets. Other plates share a `ModelGlyph` only for identical model
text and PNG bytes, while `ModelName` can still share a string ID. Family-only stock
matches (nine Corvettes) no longer displace resolved plates. Legacy archives keep
their family fallback. The one-byte HUD can still use families under code pressure.

### Source UI model labels (#139, confirmed-static)

For both Xbox games, read the matching `.fbf` objects and `.bgf` elements,
slides and tracks in `media/UI.zip` with `formats.anark`. The UIContract property
`0xacd04674` has the low 24 bits of `h24("TEXT_CAR_MODEL")`. It identifies the
model even when the scene author named the text node `TEXT_2`.

* FM4 `scenes/ui4/245_c_cal_giftcar` binds this field to `TECT_CAR_MODEL`,
  object 10, element 9 at BGF `0x851`. The FBF specifies
  `d_helvetica77-condensed bold`, size 40 and tracking 0. BGF TextColor is
  (47,47,47,255) but Opacity is 0. Both INTRO and IDLE enable the element
  and override **only EndTime**, to 15676. Neither element 9 nor its parent
  CAR_INFO (6) has an opacity track. The 520–1000 ms fade to 100 on element
  **10** belongs to object **11**, WAIT_SPINNER. No visible colour follows
  from that animation alone.
* FM4 `104_c_car_details` binds the same field to `TITLE_BAR_LOGO.TEXT_2`
  (object 138, element 93, BGF `0x346a`, sample “Gallardo Superleggera”).
  FBF `d bold` and the gift-car face both map to D in `fontmap.xml`.
  Size 34, tracking 0, TextColor (255,255,255,255), Opacity 100. LOGO ON,
  LOGO OFF and TIME_TRIAL all enable it, with no colour or opacity override.
  Independent check in `108_c_buy_carselect`, same binding, object 1749
  (BGF `0xf98d`), identical face, size, tracking and opaque white.
* FH1 `104_c_car_details`, object 27 `Text_CAR_MODEL`, element 17 at
  BGF `0x1acc`, is active on Slide1. Face `horizon_a` maps to A, size 16,
  tracking 0, TextColor (233,233,233,255), Opacity 100. No opacity track.
* FH4 `media/UI.zip`, `Resources/Anthem/Shared_CarSelect.xaml`, style
  `A_Style_FZTextBlock_CarSelectCarousel_MainTitle` converts DisplayName with
  `A_StringToUpper`. Its base `A_Style_TextBlock_CarSelect_Car` sets Horizon_A,
  size 34 and `A_Color_CarSelect_ItemTitle`. The inherited Heading and
  HorizonA styles in `Global_TextStyles.xaml` add no tracking or skew.
  The carousel supplies the uppercase full model and face. Its dark
  `#FF3C3C3C` title (Global_Theme_Default.xaml:276) sits on a light
  `#AAE6E6E6` banner (Shared_CarSelect.xaml:269–283).
* For the dark DSF plate cell use FH4's light foreground. In
  `Scenes/Anthem/A_PostRaceCarReward.xaml:24–28,122–124`, CarNameText
  uses `A_StringToUpper` and `A_Style_FZTextBlock_CarName`, based on
  HorizonA with `A_Color_SubHeader_Text`. In `Resources/Anthem/Global_Colors.xaml`
  this resolves to **#FFFFFFFF** (line 112), identical to both HUD text
  colours (117–118). Only the foreground comes from the reward screen.
  Its inline `A_Style_FZRun_CarReward_MODEL` can switch to Horizon_B (30–32).
  The separate NameLine layout in `A_CarSelectCarInfoLabel.xaml` uses a
  −7° skew and a model-dependent TrackingAdjust.

Check on the recovered DSF backdrop (`backdrop-v3-filled.rgba`): the
34-row plate band centred at (20 + 99/2, 147 + 25) has median RGB (16,16,16).
Using WCAG relative sRGB luminance for opaque pixels, the old carousel grey
gives 1.72:1 contrast there and white gives 19.03:1. On a representative
RGB (28,28,28) HUD background the corresponding ratios are 1.54:1 and
17.04:1. These ratios check the source choice. They do not set the colour.

The dashboard cache copies of FM4 `d_vector_aa.dt` and FH1 `a_vector_aa.dt`
matched their disc `media/UI/Fonts.zip` members byte for byte. Read that cache
first, then the selected game discs. The 295 / 237 glyphs have respective
ascender, descender and units per em (879, −250, 1000) / (1115, −372, 991).
Use em advances and header space widths 0.187 / 0.1826438, as in
`Font::MeasureChar` (FM4 `0x823555bc..0x82355820`). The Xbox directory maps
characters to individual glyphs. The FM4 VS `0x82216220` and PS
`0x82215f00/0x822166c8` encode position with |x| and fill where
`(u² − v) × sign(x) ≤ 0`. Use the dashboard rasterizer's 4 × 4 coverage.

FH4 reads `Horizon_A.vfont` and `.vfont0` from `ui/Fonts.zip` next to the
supplied cars directory. The 242 glyphs include a 0.201171875 em space.
After the 28-byte glyph records at +196, each of the 845 little-endian
`<IIf` records adds a signed em adjustment before the second character.
Use the VS `0x5b0fbc0` and PS `0x56c9970` from
[the gauge study](fh4-digital-gauges.md), including coarse 2 × 2 quad
derivatives and alpha compositing. The synthetic curved-glyph test checks
the batched result against `fh4_gauges._vfont_coverage`.

Fit the ink bounds of the full single line, including quadratic extrema
and excluding external AA fins. One uniform scale cancels the source font
size, and centring cancels the common baseline and x origin. Keep the
existing 98 × 34 package limit (`dsfcar.image_limits`). Both atlas writers
use x offset (99 − width) div 2 and round(25 − height / 2) for y.
`font_virtual.cpp` rejects sizes above `kCell − 1` (98) on either axis.
Exact vanilla matches and selected physical emblems keep priority. Missing
files or a missing character send the whole name to the marked stroke fallback.

Resolve UI text before the picture cache lookup. A text plate's dimensions
and RGBA digest distinguish it from the former literal `"text"` picture key.
Both glyph planners distinguish different faces for the same model by image
bytes. Packages retain `source.plate_source = "text"` and the PNG digest
in the reuse fingerprint. The FH4 builder marks the image as a plate before
composing the picture. Without this tag `glyph_y` used the maker badge
offset (99 − height), placing the 759 FH4 labels 57–72 pixels below their
HUD positions. The same placement now applies to the offline fallback.
No font data is distributed.

**Roster check.** Use the 721-car build's `dngvehicles.json` for source game
and `gui-assets.json` for the earlier plate source. Resolve all names again
with `car_texts` since 49 vanilla and nine family matches have localization
IDs in that report. For FH4 use the 759 player specifications from
`fh4 stock` (English string tables). Request UI lettering even for cars that
keep existing artwork, and check every result for nonzero coverage, partial
alpha and package bounds. Distinct characters include space.

| Source | Characters covered | Nonempty UI renders | Stroke → UI | Missing glyphs | Still stroke |
| --- | ---: | ---: | ---: | ---: | ---: |
| FM4 | 45/45 | 551/551 | 309 | 0 | 0 |
| FH1 | 44/44 | 170/170 | 74 | 0 | 0 |
| FH4 | 54/54 | 759/759 | 759 | 0 | 0 |

The 383 Xbox text fallbacks matched the direct UI renders byte for byte
through `_source_plates`. The 49 stock and 289 emblem choices stay in place.
In `out/139/verified/coverage.json`, all 1,480 renders have partial alpha
and at least 240 nontransparent pixels. The single-line fit leaves 11
labels only four pixels tall (2 FM4, 1 FH1, 8 FH4). Long names such as
`ACU_66_JHARX02a_09` and `CHE_CORVETTEGSC_10` can be difficult to read
at native size. Coverage does not establish in-game legibility.

### Model artwork sources still to verify (#139)

No complete raster model-logo set surfaced in the UI inventories.
Physical badge swatches bind `mfr_model` on 415 FH4 cars
and `mfr_trimlevel` on 304. These are leads for extraction.
Review of all 289 Xbox selections identified 181 recognizable models, 86 partial
or ambiguous and 22 non-identifying, plus at least 65 recognizable scripts among
the 383 text fallbacks. Transport preserves these existing choices.

### Names from Forza's string tables (confirmed-static)

`src/dsfforza/formats/forza_strings.py` decodes `media/stringtables/EN.zip` (`LSB2`) and
resolves gamedb `"_&N"` references via `N = (table_hash << 16) | string_hash` (16-bit
rotate-left-7 xor hash of lower-cased names). Resolves all 176 FH1 and 400 FM4
`Data_Car.DisplayName` entries (`car_texts` reads `DisplayName`, `List_CarMake`,
`List_FamilyModel`; `--name MEDIA=TEXT` overrides).

## Scaling to a few hundred cars

### Pictures: one SPOI each and `#540`

`gui.sp` holds 923 vanilla root entries vs the vanilla reader's 1100 cap (177 free). With
`dsfcars.asi [archive]` (`max_entries = 16384`, `spool_lists = 1`), `gui_assets --root-limit
16384` and `car_gui` (`GUI_ROOT_LIMIT = 16384`) give every picture its own SPOI (SSLP IDs
and root indices are `u16`).

**Shared SPOIs crash the garage (confirmed-runtime, `#540`):** packing multiple TEXCs into
one SPOI exhausts graphics pool 19 (`"GUI Image large"`, `.data` `0x00FD25D0` / `0x00FD2678`:
`0x80` SYS range nodes across 10 slots = 12 nodes and 1,632 bytes per slot; 3 nodes go to
slot setup, each TEXC takes 2 render objects of `0x28`/`0x40` bytes in `FUN_00BBA890`, so a
slot holds at most `(12 - 3) // 2 = 4` textures). On the 10th object,
`ResourceIndexPool_Acquire` (`0x00BB47D0`) pops an empty free-node list and dereferences
NULL at `0x00BB47EC`. Observed on both 5-per-SPOI (721 packages) and 3-per-SPOI (360
packages, because a slot can receive multiple loads of a shared item) when entering the
garage or at free-roam start after `writeProfile` unlocks cars (`0x0059B0B0`/`0x0059B0F0`).
Fix: strictly one SPOI per picture; excess pictures without `--root-limit` raise `ValueError`.

**SPOL cap (confirmed-runtime):** vanilla caps SSIC `SPOL` at 1100 items (past 177 added
pictures, every garage card shows a lock icon). `dsfcars.asi [archive] spool_lists` lifts
the cap (`asi.md`, "Spool item lists").

### One-byte glyph budget (without plugin)

Without `dsfcars.asi [hud]`, `Manufacturer`/`Model` format via `"%c"` into 2-byte buffers
(`FUN_006C40C0`), capping the code space at 44 usable codes (or 72 with `--control-codes`).
`plan_glyphs` reuses vanilla maker badges (`dsf_make`) and model plates, shares identical
art for a name, falls back to `List_FamilyModel`, ranks by car count, and assigns blank
glyphs (or space 32) to the rest. On 453 cars, 44 codes leave 49 blank badges and 293 blank
plates — hence `--wide-glyphs` + `[hud]` below.

### Unlimited badges and plates

`dsfcars.asi [hud]` (`tools/asi/src/mod_hud.cpp`; confirmed-static and confirmed-runtime).

**How the HUD reads a badge (confirmed-static):** every screen calls vehicle-data manager
vtable `+0x134` (`0x00E189F0` -> `FUN_006C63D0(&id, record, flag)`), reading `getVehicleStats`
via `FUN_005E8210` (int) / `FUN_005E85E0` (string) and filling a `0x100`-byte record in
`FUN_006C40C0` (sole caller `0x006C6855`: `+0x90 char[2]` Manufacturer, `+0x92 char[2]`
Model, `+0x94` model ID), then passes `+0x90`/`+0x92` to narrow `SetText` (vtable `+0xBC`)
across 5 screens:

| Screen | Elements | SetText calls (badge, plate) |
| --- | --- | --- |
| driving HUD (`vehicle_brand`/`vehicle_model`, bound `0x006D678C`) | `[esi+0x47E0]`, `[esi+0x47E4]` | `0x006D4EA0`, `0x006D4EB8` |
| Shift HUD (`iShift_Stats_*`) | `[esi+edi*4+0x7EC/0x7F4]` | `0x006CFBDD`, `0x006CFBF6` |
| second HUD panel | `[esi+edi*4+0x48B8/0x48C0]` | `0x006DBADD`, `0x006DBAF6` |
| garage shop (`GarageShop_VehicleName`/`ModelName`) | `edi`, `ebx` | `0x0070E361`, `0x0070E373` |
| vehicle panel (`vehicle_brand`/`vehicle_model`) | `ebp`, `[esp+0x34]` | `0x00711687`, `0x0071169F` |

**Font & text element internals (confirmed-static):** `FNTD` (`FUN_00729550`) supports
multiple pages (`+0x20` table `{u64 uid, u32 w, u32 h}`, all sized from page 0; glyph `+0x12`
is page index at `0x0072541A`, texture via `FUN_00729530`). Glyph lookup (`FUN_00729440`) is
binary search on `u16` code. Font manager at `[0x00FE7228]+0x724` holds up to 10 font
pointers (`+0x08`, count `+0x30`; font `+0x00` id `0x6FFB8415`, `+0x04` count, `+0x20`
records). HUD text element (vtable `0x00E84B3C`) stores narrow `char` bytes (`+0x34` buffer,
`+0x30` capacity; `+0xBC` `0x00ADC1D0`, `+0xB8` `0x00ADC230`), so it cannot hold raw UTF-16
codes and plate buffers are too short for `"ID:9xxxxx"`.

**Patch (`mod_hud.cpp`):** `vehicleStats` adds `ManufacturerGlyph`/`ModelGlyph` (`0x100..0xD7FF`,
stored on extra FNTD pages via `--wide-glyphs`; ~800 plates + 60 badges fit in 4 pages of
1024 x 652, ~2.5 MB DXT5). Each hooked element receives one of 12 1-byte slot codes
(`HUD_SLOT_CODES`: 1..8, 14..17; LRU-reused), whose FNTD glyph record is rewritten on the
fly from the 16-bit glyph's record before calling `SetText` (with an empty-string refresh
when changed):

| VA | Original bytes | New | Why |
| --- | --- | --- | --- |
| `0x006C6855` | `E8 66 D8 FF FF` (`call FUN_006C40C0`) | `call ctor_stub` | read `ManufacturerGlyph`/`ModelGlyph`/`GarageEmblem` via `FUN_005E8210`, store by model ID, `jmp FUN_006C40C0` |
| `0x006D4EA0` | `8B 92 BC 00 00 00 8D 84 24 98 00 00 00 50 FF D2` | `lea eax,[esp+0x98]; push eax; call hud_badge; nop x3` | driving HUD badge |
| `0x006D4EB8` | `8B 80 BC 00 00 00 8D 94 24 9A 00 00 00 52 FF D0` | `lea eax,[esp+0x9A]; push eax; call hud_plate; nop x3` | driving HUD plate |
| `0x006CFBDD` | `8B 80 BC 00 00 00 8D 94 24 9C 00 00 00 52 FF D0` | `lea eax,[esp+0x9C]; push eax; call hud_badge` | Shift HUD badge |
| `0x006CFBF6` | `8B 92 BC 00 00 00 8D 84 24 9E 00 00 00 50 FF D2` | `lea eax,[esp+0x9E]; push eax; call hud_plate` | Shift HUD plate |
| `0x006DBADD` | `8B 80 BC 00 00 00 8D 94 24 9C 00 00 00 52 FF D0` | `lea eax,[esp+0x9C]; push eax; call hud_badge` | HUD panel badge |
| `0x006DBAF6` | `8B 92 BC 00 00 00 8D 84 24 9E 00 00 00 50 FF D2` | `lea eax,[esp+0x9E]; push eax; call hud_plate` | HUD panel plate |
| `0x0070E361` | `8B 90 BC 00 00 00 8D 8C 24 B0 00 00 00 51 8B CF FF D2` | `lea eax,[esp+0xB0]; push eax; mov ecx,edi; call hud_badge; nop x3` | garage shop badge |
| `0x0070E373` | `8D 8C 24 B2 00 00 00 51 EB 3C` | `jmp stub; nop x5` -> `hud_plate`, `jmp 0x0070E3C5` | garage shop plate |
| `0x00711687` | `8B 92 BC 00 00 00 8D 84 24 DC 00 00 00 50 8B CD FF D2` | `lea eax,[esp+0xDC]; push eax; mov ecx,ebp; call hud_badge; nop x3` | vehicle panel badge |
| `0x0071169F` | `8B 80 BC 00 00 00 8D 94 24 DE 00 00 00 52 FF D0` | `lea eax,[esp+0xDE]; push eax; call hud_plate` | vehicle panel plate |

**Blank-text checks (confirmed-static & runtime):** the renderer drops strings whose bytes OR
to `<= 0x20` (control/space characters) at two sites, and narrow layout (`FUN_00726320`)
tabs on 9 and breaks lines on 10..13 (hence slots 1..8, 14..17):

| VA | Function | Check |
| --- | --- | --- |
| `0x007216BE` | `FUN_007215E0` (`0x007215E0`, text setup, vtable `0x00E28BD8`; resolves `"ID:n"` via `FUN_00835250` / `FUN_008352B0`) | `or dl,al`; `cmp dl,0x20; ja +2; xor ecx,ecx` |
| `0x0072487A` | `FUN_00724850`, text key `{text, wide, length, hash}` | same; `FUN_00721F80` skips draw if length `< 2` |

`mod_hud.cpp` (`textlen_init`) patches both to preserve length 1 for `kSlotCodes` (and keeps
space `32` blank). Confirmed-runtime on driving HUD and garage vehicle panel across pages 1–2.

### Maker list logos

The garage maker list (`FUN_006C6940`, `ManufacturerLogoReferenceList`) displays each
group's 1-byte `Manufacturer` character, leaving 36 of 92 makers blank or wrong under the
44-code 1-byte budget.

**Fix (`dsfcars.asi [garage]` + `[hud]` + `gui_assets`):**

- `gui_assets --wide-glyphs` writes one UTF-16 string per 16-bit badge into every
  `Locale/<lang>/global.fchunk` at ID `GLYPH_STRING_BASE` (`900000`) + code = `chr(code)`.
- `dsfcars.asi [garage]` intercepts the badge set at `0x006C6AE2` (`FUN_00ACE110`) via
  `menu_set_badge`: if the group's first car has a `ManufacturerGlyph`, it supplies
  `"ID:<900000+code>"` (verified in the string table via `FUN_008352B0` on `[0x0124A794]`).
  Works on both vanilla external list elements (`FUN_00ACE220`) and grown 64-byte elements
  (and `[garage]` grows the four 40-entry `menusmaster.sp` lists to `max_groups`, fixing the
  41st-maker NULL crash at `0x00ACE11F`).
- Missing FH1 logos fall back to FM4 DVD 1 `Media/UI/Textures.zip` (e.g. Renault), then
  chrome text badges (`maker_badge`, e.g. `BUS`, `KENWORTH`). Confirmed-runtime: 92/92
  maker groups show their own logo.

### Missing hud.lua fallback (`#98`)

Previously, if a build lacked `hud.lua` (e.g. when `ForzaUI` hard-coded the FH1 ISO path and
failed on FM4-only builds), `register.lua` picked the closest-year same-make vanilla car's
plate (`pairs()` order), showing `"SHELBY GT500"` on a Ford Ka. Fixed by: (1) `register.lua`
never borrows another model's plate (uses blank `32` when `hud.lua` is absent or `Picture1`
mismatches `dsfforza_<media>`); (2) `gui_assets` discovers discs by title from `--iso`
(`forza_roster.game_discs`); (3) installer refuses builds with missing/mismatched GUI files.

## Garage card emblem

`dsfcars.asi [hud] card_emblem` replaces the vanilla `"SF"` disc on garage cards (and the
`"SF"` crest on the car selection confirmation popup, `#920`) with the car's game emblem for
cars with `GarageEmblem = 1..12` (`#918`).

**What the "SF" disc is (confirmed-static & runtime):** on the garage vehicles screen
(`GUI_FrontEnd.fchunk` / Story `Install/menusmaster.sp`, screen vtable `0x00E27394`, car list
`FUN_007113A0`, 20 cards), card `N`'s disc is `Spr3D.unlocked<N>` (`MmDk::CObjectSprite3D`,
vtable `0x00E8CC54`, resource slot at `+0x104`, full setter `FUN_00AB3800`). All 20 cards
share one `CResSprite` resource (vtable `0x00E28570`, factory `0x006CACE0`; base
`MmDk::CResSprite` `0x00E849AC`), UVs (`+0x30`) `0.4727..0.6738 x 0.0078..0.2930` = texels
`242..345 x 2..75` of atlas `20125a7f761d9d2c` in `GUI_FrontEnd.fchunk` / `menusmaster.sp`
(512 x 256, TEXC at `0x75EB50` in `GUI_FrontEnd.fchunk`). The car list writes `itemState_<N>`
(`FUN_00ACBE20`, `0x007118A5`) and lists (`FUN_00ABD5B0`) plus `Header_Sprite_<NN>`; the menu
script toggles visibility per state. Both the maker-list page and the card-browser page hold
separate `Spr3D.unlocked<N>` objects, and the challenge browser reuses the same card objects
and `Header_Sprite_01..20`. Note `Install/menusmaster.sp` only declares `Header_Sprite_01..20`
(unlike `GUI_FrontEnd.fchunk`'s `01..30`), so multi-emblem support cannot rely on extra sprite
resources beyond `Header_Sprite_20`.

**Per-game emblem extraction & ISO artwork survey (`#918`, `#928`):**

Both Forza discs were surveyed across `media/ui/textures/Horizon.zip`, `media/ui/Textures.zip`
(FH1), and `Media/UI/Textures.zip` (FM4 DVD 1; DVD 2 has no UI zip) to pair matched high-res
official full-title lockups (swoosh + title wordmark):

- **FH1** (read from FH1's disc only — FM4's disc holds FM4 art at the same fallback paths):
  1. `media/ui/textures/Horizon.zip` -> `E3/E3LargeLogo.xds` (`1000 x 300` DXT5, cropped
     `878 x 249` — official `[FM] | FORZA / HORIZON` ribbon lockup with no E3 text; 3.8x
     higher resolution per axis than `Forza_Logo_PhotoMode.xds`, chosen primary).
  2. `media/ui/textures/Horizon.zip` -> `Logos/BigshotWatermark.xds` (`560 x 200`, cropped
     `507 x 144`, identical lockup at medium resolution; fallback 1).
  3. `media/ui/Textures.zip` -> `UI4/Common/Forza_Logo_PhotoMode.xds` (`256 x 71` RGBA,
     cropped `230 x 67`; fallback 2).
  4. `media/ui/Textures.zip` -> `UI4/DynamicLoading/Footer_HorizonLogo.xds` (`256 x 64` DXT5,
     cropped `219 x 62`; fallback 3).
- **FM4** (and fallback default):
  1. `Media/UI/Textures.zip` -> `UI4/Logos/Forza/FM4_Logo.xds` (`410 x 193` uncompressed
     32-bit RGBA `k_8_8_8_8`, complete official `FM` swoosh + `FORZA MOTORSPORT | 4`
     full-title lockup pairing with FH1's full-title lockup; chosen primary).
  2. `Media/UI/Textures.zip` -> `UI4/Splash/FM_Splash_Logo.xds` (`503 x 292` RGBA, identical
     `410 x 193` cropped mark; fallback 1).
  3. `UI4/Common/Forza_Logo3.xds` (`320 x 153` DXT5, swoosh-only mark present on both FM4
     and FH1 discs; fallback 2 when FM4 disc is absent).

**Cache-only builds and FH4 (#1321, confirmed-static and checked offline)**

The 2026-12-27 playtest had five distinct `emblem.dds` payloads across 1,201 cars.
The ocean build had car extractions and databases but no disc images, UI archives
or extracted title marks. `port_batch` passes an empty ISO list in cache-only
mode. Both UI readers returned no artwork, so 374 FM4 and 63 FH1 packages stored
chrome text. The other two FM4 and three FH1 packages matched the original logos.

Run `uv run dsff game_data prepare` with the original discs and include
`out/db/fm4_emblem.xds` (372,788 bytes) and `out/db/fh1_emblem.xds` (393,268 bytes)
alongside the databases when copying inputs to a cache-only builder. These are
the CRC-checked original members listed first above. `ForzaUI` reads each when
its disc is absent, through the same XDS decoder. A missing mark gets a warning
during cache-only preparation. DDS generation fails if no artwork source remains.
Only standalone logo previews retain the text fallback.

FH4's 759 packages held a `512 x 256` legacy canvas with just `103 x 73` texels
for the logo. The hires `Anthem.zip` supplies `Icons/Anthem-Logo-Vert.swatchbin`
at `696 x 536`. Encoding the shared tile directly skips that reduction and
`font_virtual.cpp`'s subsequent bilinear enlargement. `hud.hires_emblem` selects
the runtime path. Older plugins get a compatibility canvas from `car_gui`, so
packages can keep their existing requirements.

In `out/1321`, disc and cache-only tile bytes matched for both Xbox titles with
and without the native accelerator. All three tiles passed `dsfcar.validate`
in repacked playtest cars. The `car_gui` simulation copied all 73 DXT5 block rows
of each tile unchanged into mip 0 of a 12-level atlas. Substituting those payloads
by title across the playtest changes 1,196 cars and leaves three slots.

**Unified style derived from vanilla `CARD_SF_BOX` (`#928`, confirmed-static):** measuring
the vanilla `"SF"` disc in `GUI_FrontEnd.fchunk` (UID `20125a7f761d9d2c`, `512 x 256`
uncompressed `A8R8G8B8`, `CARD_SF_BOX = (242, 2, 345, 75)` = `103 x 73` px): bright ink
(`alpha >= 128`, `lum >= 60`) occupies `(6, 3)..(95, 66)` (`89 x 63` px, margins L=6, R=8,
T=3, B=7), surrounded by a dark drop-shadow halo (`alpha >= 12`, `lum < 40`) in
`(4, 1)..(99, 70)` (`lum p50 = 19.6`, `alpha p90 = 214/255 = 0.839`, offset `~(+1, +1)` px,
Gaussian `sigma ~ 1.5` px at 1x) that separates light silver/white lettering from the yellow
garage card backdrop. `forza_emblem_tile()` applies one shared pipeline at 4x (`412 x 292`
tile) to FM4, FH1 and FH4: fit the RGBA mark with premultiplied-alpha area/bilinear resampling
into `EMBLEM_PAD_X = 24`, `EMBLEM_PAD_Y = 20` (matching vanilla's ~6 px horizontal / ~5 px
vertical margins at 4x, keeping all 4 tile edges at `alpha == 0`), and composite a black
separable Gaussian drop shadow (`EMBLEM_SHADOW_OFFSET = (4, 4)`, `EMBLEM_SHADOW_SIGMA = 6.0`,
`EMBLEM_SHADOW_OPACITY = 214 / 255`) behind the mark.

**High-resolution `2048 x 1024` 12-slot mipmapped atlas (`#918`, `#928`, confirmed-static &
runtime):** `CObjectSprite3D::Draw` (`0x00B41A20`) stores `this` (`Spr3D.unlocked<N>`) at
`res + 4` (`0x00B41ADE` via `0x00ABC910`) and calls `res->vtable[0xB8]`
(`MmDk::CResSprite::vfunc_B8` `0x00ADAD90`) at `0x00B41BC4` (`8B 90 B8 00 00 00 FF D2`).
`vfunc_B8` has no quad cache: every frame it reads `res + 0x30` (four normalized `[0..1]` UV
pairs) into a local stack quad and submits immediately via `renderer->vtable[0x78]`.

Confirmed-static `Driver.exe` 1.04 findings enabling `2048 x 1024` with full mipmaps:

- **Texture-quality mip cap bypass (`0x00BC3EB0`, called by `0x00BB06E0` with `max_dim =
  0x1000`):** at `0x00BC3FB3`, `cmp width, 0x800; jae 0xbc3fe5` skips the graphics quality
  mip-stripping loop (`[0x00FD2580+8]`) whenever `width >= 2048` (`2048 x 1024` always uploads
  full mip 0 regardless of Low/Medium/High texture quality, whereas `1024 x 512` gets top
  mips stripped on lower settings).
- **Full mipmap upload & trilinear UI sampling (`0x00BC00E0`, `0x00BC3D20`, `0x00BAF8F0`):**
  `TEXC` DDS with `dwFlags = 0xA1007` (`DDSD_MIPMAPCOUNT`), `dwMipMapCount = 12`,
  `dwCaps = 0x401008` uploads all 12 mip levels (`2,796,240` B payload + `128` B header =
  `2,796,368` B). `media/SfxSprite.fchunk` MACO 11 (`00122c4d4ae89025`, bound by
  `0x007159C0` for both `CObjectSprite3D` and `CResSprite::vfunc_B4`) sets
  `ss_mipmaplodbias = 0.0`, and `0x00BAF8F0` sets `D3DSAMP_MAG/MIN/MIPFILTER = LINEAR (2)`
  (trilinear), so `2048 x 1024` renders crisp on the `441 x 309` confirmation popup and clean
  without shimmer on small garage cards.
- **No 2.5 MiB `Fonts.fchunk` `DRSP[0]` cap (`0x008FC910`/`0x008FC980`):** sizes above
  `0x280000` dynamically call `_aligned_malloc` (`0x00C2E9D7`) at `0x016DA7D4`.
- **Logical sprite size preservation (`0x006CC640` -> `0x00AC6370` -> `0x00B42100`):**
  `SetTexture` overwrites `slot + 0x0C` / `+0x10` with the bound D3D9 texture's pixel size
  (`2048 x 1024`), which `CObjectSprite3D::SetResource` (`0x00B42100`) reads as the card
  quad's 3D sprite size. `mod_hud.cpp`'s `spare_entry()` therefore restores `slot + 0x0C` /
  `+0x10` back to the vanilla SF slot's logical size (`512 x 256`) immediately after
  `SetTexture`, keeping every card badge's on-screen size identical to vanilla while sampling
  4x texels per axis.

Up to 12 emblems are packed into one `FORZA_LOGO_UID` (`f012ef7ef05a2e2d`) `2048 x 1024`
12-mip DXT5 atlas on the same normalized 12-slot grid (`EMBLEM_SLOTS`, scaled 4x: slot tile
`412 x 292` = `103 x 73` DXT5 blocks at `4 * (242 + dx, 2 + dy)` = block origin
`(242 + dx, 2 + dy)` with `36 x 28` px transparent gutters so mips 0..4 never bleed across
slots). New packages store only the single `412 x 292` 1-mip DXT5 tile (`120,432` B raw,
deflated to 13,699 / 16,519 / 21,954 bytes for FH1 / FM4 / FH4 inside `.dsfcar`).
`font_virtual.cpp` (`hud.hires_emblem`) copies
`412 x 292` DXT5 blocks directly into mip 0 without recompression (and bilinearly 4x-upscales
legacy `512 x 256` packages for 100% backward compatibility) and builds premultiplied-alpha
mips 1..11 at load time. Slot 1 (`GarageEmblem = 1`) stays at `CARD_SF_BOX` UVs;
`sprite3d_draw` wraps `0x00B41BC4`, swaps `res + 0x30` to `g_slot_uv[emblem - 1]` for cards
with `emblem >= 2`, and restores slot 1 UVs immediately after draw so `owns_spare()` stays
invariant.

**Confirmation screen emblem (`#920`, confirmed-static & runtime):** clicking a car in the
Garage opens `afterBuyPopUp` (`"DRIVE THIS VEHICLE?"`, `0x0070F310` after buying, `0x0070F660`
for an owned car; `0x00710630` opens the same page for garages). Its large `"SF"` crest is not
a sprite but a 2D vector mesh object `"garage_logo"` (`MmDk::CObjectMesh2D`, vtable
`0x00E8C35C`, resource `garage_logo.gck.rimodel`, `Install/menusmaster.sp` `MODL[21]` /
`DRSP[25]`, local vertices `x in [-220.29, +220.79]` `w = 441.08`, `y in [-151.52, +157.27]`
Y-up -> `[-157.27, +151.52]` Y-down `h = 308.79`, aspect `1.428` matching `CARD_SF_BOX`
`1.411`). `CObjectMesh2D::Draw` (`0x00B35750`) stores `this` at `mesh_res + 4` and calls
`mesh_res->vtable[0xF4]` (`GameMesh2D::vfunc_F4` `0x0071A7F0`) at `0x00B35840`
(`8B 90 F4 00 00 00 FF D2`) with `(CMatrix2D* mat, ctx, color, flag)`. Wrapping the three
`AfterBuyPopUp` `screen->GetMenu()` (`0x006CC930`) calls records the selected car's emblem slot
(clearing it for vanilla cars, abilities, challenges, and garages) and locates `garage_logo` on
`afterBuyPopUp` / `afterBuyPopUp_noSelection`; `mesh2d_draw` at `0x00B35840` shifts a copy of
`mat` (`MmDk::CMatrix2D`, 36 bytes per `FUN_0071D160`/`FUN_00ADBE70`) to `(-220.29, -157.27)`
and calls stateless `MmDk::CResSprite::vfunc_B4` (`0x00ADAFE0` -> renderer `+0x74` `0x00718C60`
-> `0x00718B40`) on `g_spare_res` with `g_slot_uv[emblem - 1]`, skipping the vanilla SF mesh.

**Card ownership (`#67`):** card `N`'s disc sits on card `N`'s top-right corner, which in
the fanned stack visually overlaps card `N+1`'s left edge. Verified across 428 shots
(`dsff emblem_check`, Chevrolet 46, Ford 49, GMC 8): every disc matches its owning card.

**Engine calls used:**

| VA | Call | Use |
| --- | --- | --- |
| `0x00ABED70` | `page->Find("Spr3D.unlocked1", -1)` | locate card sprite across all menu pages (screen's own page is `screen + 8`, `FUN_006CC9F0`; all pages at `[[screen+4]+8]`, `+0x1B4`/`+0x1B0`, as `FUN_00AB83C0`) |
| `[[[screen+4]+8]+0x280]` vtable `+0x14` | `registry->Find(name, kind, -1)` | look up sprite/text resources (`entry +0x1C`) |
| `0x00ADA7F0` | `fastcall (resource) -> texture slot` | slot `+0x30` u64 UID, `+0x0C`/`+0x10` size |
| `0x006CC6F0` | `slot->Set(lo, hi)` | release (`FUN_00BAEA80`), set, bind (`FUN_006CC640`) |
| `0x00BAC620` | `(engine+0xC)->Find(lo, hi, info)` | check if texture UID is resident |
| `0x00AB3800` | `object->SetResource(slot, entry, flag)` | re-point disc sprite (size follows bound texture via `FUN_00B42100`/`FUN_00B2D630`) |
| `0x006CC930`, `0x006C9E30`, `0x00AB83C0` | `screen->GetMenu()`, `controller->FindScreen()`, `menu->FindPage()` | read selected card index on `CategorySelect_Vehicles` (`+0x26C`) and locate `garage_logo` on `afterBuyPopUp` (`#920`) |
| `0x00ADAFE0` | `MmDk::CResSprite::vfunc_B4(mat, w, h, ctx, color)` | stateless 2D quad draw for `afterBuyPopUp` emblem (`#920`) |

**Patch (`mod_hud.cpp`):**

| VA | Original | New | Why |
| --- | --- | --- | --- |
| `0x007118A5` | `8B 91 F8 00 00 00 89 3A` | `E8 <card_stub> 90 90 90` | per card: `card_emblem(screen=esi, id=[esp+0x18], card=ebp, cars=[esp+0x28])` under `pushfd/pushad` |
| `0x00B41BC4` | `8B 90 B8 00 00 00 FF D2` | `E8 <sprite3d_draw> 90 90 90` | per-card UV slot swap on `g_spare_res` for `GarageEmblem = 2..12` (`#918`) |
| `0x00B35840` | `8B 90 F4 00 00 00 FF D2` | `E8 <mesh2d_draw> 90 90 90` | replace `afterBuyPopUp`'s `garage_logo` SF mesh with selected car's emblem quad (`#920`) |
| `0x0070F31E`, `0x0070F68E`, `0x00710636` | `E8 rel32` (`FUN_006CC930`) | `call popup_menu_{buy,owned,garage}` | track active `afterBuyPopUp` vehicle emblem slot (clear on vanilla / ability / challenge / garage, `#920`) |
| `0x0070D72A`, `0x0070D3BF` | `E8 rel32` (`FUN_00ADA7F0`) | `call slot_stub_challenges` | challenge browser fill/update: restore all discs to SF and spare UVs |
| `0x00711537`, `0x00711354` | same | `call slot_stub_cars` | car list picture fill/update: restore spare UVs if reached |

Because groups of 20+ cars use a 19-card scroll window (`asi.md`, `#66`/`#76`),
`Header_Sprite_20` is spare: once per list fill it gets the SF UVs and texture
`FORZA_LOGO_UID` = `f012ef7ef05a2e2d` (`2048 x 1024` 12-mip DXT5 atlas holding up to 12
emblems, packed at runtime by `font_virtual.cpp` from per-package `412 x 292` or legacy
`512 x 256` `emblem.dds` files, `#510`/`#918`/`#928`), with its slot's logical size restored
to `512 x 256` so card sprites stay vanilla-sized; added cards' `Spr3D.unlocked<N>` across
every page point to it while vanilla cards keep the SF resource.

**Confirmed-runtime (headless VM, `#918`, `#920`, `#928`):**
- `#918` + `#920` baseline: run `vm1-20261222-040125` (`1280 x 720`, 512 x 256 atlas) with
  `FIA_595_68@fh1` and `FIA_131AbarthStradale_80@fm4` alongside the two vanilla Abarths in
  Maker #1 (`ABARTH 4/4 OWNED`).
- `#928` hi-res virtual package mode: runs `vm1-20261222-141015` (`1280 x 720`) and
  `vm1-20261222-140325` (`1600 x 900`) with zero `dsfcars\generated\` files (`font_virtual.cpp`
  assembling `412 x 292` per-package `emblem.dds` tiles into the `2048 x 1024` 12-mip DXT5
  `FORZA_LOGO_UID` atlas, `mod_hud.cpp` binding `2048 x 1024` and restoring logical slot size
  `512 x 256`). `menu-02.png` and `menu-09.png` show FH1 `FORZA HORIZON`, vanilla `SF`, and
  FM4 `FORZA MOTORSPORT | 4` simultaneously at matching card size with vanilla-derived drop
  shadows; `menu-03.png`, `menu-06.png`, and `menu-10.png` confirm razor-sharp `"DRIVE THIS
  VEHICLE?"` confirmation emblems for FH1, untouched vanilla `SF`, and FM4 (`0` crashes).
- `#928` legacy backward compatibility: run `vm1-20261222-141317` (`1280 x 720`) confirms
  existing legacy `512 x 256` `emblem.dds` packages upscale cleanly into the `2048 x 1024`
  12-mip virtual atlas (`0` crashes).

## Garage names and HUD vertical alignment

- **Garage names:** plain `ManufacturerName`/`ModelName` strings don't render in the garage;
  `gui_assets` assigns IDs from `700000` (above vanilla `36190..249144`) into each installed
  `Locale/<lang>/global.fchunk` (`add_strings`).
- **HUD glyph alignment:** vanilla maker badges sit on the cell bottom (`y_offset + h = 99`),
  while model plates centre at `y = 25` (`y_offset = 25 - h/2`). Bottom-aligning plates
  placed them ~60 px too low over the boost bar; `glyph_y` now matches both conventions.

## Fitted-rule audit

Audit of every rule, constant and threshold in `game/gui_assets.py`, `game/car_render.py`
(picture path) and `build/car_gui.py` (`uv run dsff gui_assets layout`). Classes: **derived**,
**choice**, **fitted**, **unknown**, **tooling**. (`render_compare` shading terms are
audited separately in `render-compare.md`.)

### Picture layout

Confirmed-static: matching every vanilla car's `vehicles_font` badge and plate glyph (alpha
`> 200`) against all 142 vanilla garage pictures (best scale 1.0 on every picture):

| | Matched (RMS < 30) | Cell top-left, median | 10th to 90th percentile |
| --- | ---: | --- | --- |
| badge | 121 of 142 | `(20, 51)` | x 18..22, y 43..53 |
| plate | 118 of 142 | `(20, 147)` | x 18..23, y 139..151 |

The remaining ~20 show alternate art of the same size at the same cell (e.g. Cadillac,
Dodge, Lamborghini). `compose_picture` therefore draws the car's 1:1 badge and plate glyphs
at `BADGE_CELL = (20, 51)` and `PLATE_CELL = (20, 147)` (replacing the old fitted
`LOGO_BOX`/`PLATE_BOX`).

### Badge glyphs

Confirmed-static across the 36 vanilla badges: 19 wide badges span 95..100 px (e.g. Bentley
98x49, Dodge 98x13, McLaren 99x14); 15 narrower badges have median height 56 px (35..72);
all are horizontally centred (48.5..51) and bottom-aligned (20 exact, rest 1..9 px above).
`BADGE_BOX = (98, 56)` matches 26/36 within 3 px (median error 1 px vs 37 px for the old
58x58 square; `dsfcar.image_limits` still accepts `LEGACY_BADGE_H = 58`).

The 141 vanilla plates centre at `y = 25` (`PLATE_CENTRE_Y`, range 17.5..33.5) and `x = 49..53.5`;
widths fill up to 97..100 px, heights span 8..47 px (106 one-line, 35 two-line).
The stroke fallback's original 34 px cap and 18 px two-line
threshold stay fitted (`TODO(fit, #139)`). Source UI labels use the existing
package bounds without splitting the line.

### FH4 maker badges (#139, confirmed-static)

Use the player's `Data_Car` row (scene ordinal and media name) in the
supplied SQLite export. Its `MakeID` selects `List_CarMake.ID`. The UI
references are `IconPathLarge` and `IconPath`, independent of the localized
display name, media prefix and DSF grouping. For example, Acura's large
mark is `game:\Media\Stripped\RC0\L_Manu_Logo_ACU.swatchbin`. Resolve the
member case-insensitively at the root of `media/stripped/RC0HiRes.zip`
or `RC0.zip`, using the archive number in each reference. Prefer the
large artwork for a selected car. In `media/UI.zip`,
`Scenes/Anthem/A_CarSelect.xaml:550–559` binds `ManufacturerIcon` in
`CurrentCarLargeIconBox` with the uniform, untinted style at lines 81–89.
Try the regular artwork second, with HiRes first for each to sample the
highest resolution before reduction to the DSF cell.
The separate FH4 title emblem still comes from `Anthem.zip`.

The Grub 1.1 bundle contains one TXCB blob. Its metadata offset, payload
offset and size are the little-endian u32s at +28, +32 and +36. TXCH's
u16 at +6 points from the record to its header. In that header, width
and height are at +24 and +28, mip count at +38, transcoding at +40,
colour profile at +48, encoding at +64 and level size at +76. The pinned
reader's `Texture.deserialize` maps encoding 9, transcoding 0 and profile
0 to DXGI 98 (`BC7_UNORM`, no sRGB conversion). A single level takes
`16 × ceil(width/4) × ceil(height/4)` bytes.

The UI supplies premultiplied RGB in byte space. On the white Acura
large HiRes mark, 9,465 of 9,964 partial-alpha pixels have max(R,G,B)
equal to alpha. The other 499 exceed it by at most seven byte levels
after BC7 decoding. Edge texels include (16,16,16,16) and (48,48,48,48). Treating
those bytes as straight would multiply white coverage twice in
`Image.resize` and `Image.paste`. Convert Pillow `RGBa` to straight
`RGBA` before the common Xbox `trim_logo` (alpha > 12) and `badge_glyph`
steps. Keep the source colours, including outlines and dark ink.

`fh4.images` passes the same bottom-aligned glyph to the garage compositor
and the package's `badge.png`. Without the database fields or a usable
maker archive, the package retains the DSF group text fallback. As for
Xbox packages, `car_gui._plan_entries` keeps vanilla `Manufacturer` codes
and shares the first installed `badge.png` per other maker group through
`ManufacturerGlyph`. This leaves stock HUD matches intact even when their
garage pictures carry FH4 artwork.

**Roster check.** `fh4 stock --all` found 759 players in 783 archives.
They use 125 of 126 makers across 21 RC numbers. PG has no player.
The 499 available swatches all match the pinned reader's DX10 DDS decode
byte for byte after the same alpha conversion and crop. All have partial
alpha and nonempty ink. Dimensions below are source pixels.

| Reference | Archive | Makers | Width | Height |
| --- | --- | ---: | ---: | ---: |
| IconPathLarge | HiRes | 124 | 161–760 | 33–624 |
| IconPathLarge | Standard | 125 | 80–440 | 16–376 |
| IconPath | HiRes | 125 | 440 | 126–376 |
| IconPath | Standard | 125 | 220 | 184–188 |

Lola's large icon is present only in standard RC1 (440 × 376). All
759 cars now use artwork in the garage picture and package. The 125
distinct maker PNGs span 27–98 × 8–56 and passed `dsfcar.validate` with
synthetic vehicle payloads. The English vanilla HUD plan keeps 324 cars
in 27 stock groups and uses the packaged badges for 435 in 99 groups.
Land Rover and Range Rover account for the extra DSF group.

Reviewed all 125 marks on the recovered DSF card at `BADGE_CELL` and
on RGB (16,16,16) and (28,28,28) in `out/139`. No double-alpha fringes
were visible. VUHL and Hyundai are dark on both backgrounds. The smaller
lettering on DS Automobiles, Ascari and Tamo can also be hard to read.
Hoonigan, RAESR, RJ Anderson and Subaru have no fully transparent pixels
in the large source. Preserve those backgrounds and the other authored
panels, including Maserati blue and Ultima white.

### Backdrop recovery (`#552`)

Confirmed-static across all 142 vanilla garage pictures in `Install/gui.sp` (`uv run dsff gui_assets backdrop --rebuild`):

- **No standalone source texture:** scanned `gui.sp` (all 484 512 x 256 textures: 142 `Picture1` cars, 64 exact DDS duplicates, 9 extra Bay Bridge car cards, and unrelated UI), `GUI_FrontEnd.fchunk`, `GUI_SinglePlayer.fchunk`, `GUI_Online.fchunk`, `GUI_Permanent.fchunk`, `GUI_SplitScreen.fchunk`, `GUI_FilmDirector.fchunk`, and `menusmaster.sp` — none holds an empty garage backdrop card. Across all 135 unobstructed top-left 4 x 4 DXT5 blocks (`x = 4..64, y = 4..40`), 135 of 142 pictures are **bit-for-bit identical** (the remaining 7 have long rear tails entering that region). Across 54,419 multi-maker bit-identical DXT5 anchor pixels (`>= 5` distinct `Manufacturer` codes and `>= 10` pictures, excluding uniform `0x0000`/`0xFFFF`), the photo obeys the exact DXT5 RGB565 greyscale theorem: `|R - B| = 0` on 100.00% of pixels (`max 0`) and `|R - G| <= 8` (`RGB565_GREY_TOL = 8`, exact worst-case quantization gap between 5-bit R/B and 6-bit G).
- **Exact panel rectangle (`PANEL = (1, 1, 470, 200)`):** all four panel edges (`x = 1`, `x = 469`, `y = 1`, `y = 199`) have `alpha >= 250` across 100.0% of all 142 pictures (one vehicle, `unlicensed_big_rig`, has 417 interior pixels `< 250`, and `y = 200` / `x = 470` are opaque only on car overhangs: 43.81% and 40.19% respectively). Replaces `(0, 0, 471, 198)`, which clipped two bottom rows, included the `x = 470` overhang column, and left a 1-px black border at `x = 0`.
- **Derived backdrop-independent masks:**
  - *Observable solid car pixels (`_fit_backdrop_car`):* outside `PANEL` where `alpha >= 250`; inside `PANEL` outside glyphs where either (1) the pixel violates the exact RGB565 greyscale invariant (`R != B` or `|R - G| > 8` — true neither of the monochrome backdrop nor of a black drop shadow composited over it, revealing coloured car roofs/hoods/fenders even where DXT5 anchor blocks are absent, fixing e.g. `jaguar_e_type` IoU `0.9784` and eliminating the red-hood/black-roof leaks seen on 138/722 and 102/722 ported cards under v3), or (2) on multi-maker DXT5 anchor pixels, RGB falls outside `[floor(ref * (1 - peak / 255)) - 8, ref + 8]` where `peak = 92` is `car_render.GARAGE_SHADOW`'s validated shadow opacity.
  - *Car silhouette + shadow + DXT5 block alignment:* each car's clean exterior and rest-hub wheels (`car_render.load_silhouette`, `coverage`) fitted in `(yaw, pitch, distance, tx1, ty1, height)` across all candidate spool IDs (no early-exit IoU cutoff), dilated by `_backdrop_shadow_pad(ch)` derived from validated `car_render.GARAGE_SHADOW = (-6, 9, 2, 92, 232)` (`3 * sigma` tail `< 0.13/255 < 0.5` uint8 rounding + 1 px raster AA), and snapped to aligned 4 x 4 DXT5 blocks (`_snap_dxt5_blocks`, `DXT5_BLOCK = 4`). Vehicles whose mask falls below tooling QC gate `BACKDROP_FIT_RECALL = 0.99` on observable solid car pixels (`13/142`, e.g. `unlicensed_buggy_boxy`, `cadillac_escalade_cop`, `gmc_savana_news_van` whose `gui.sp` renders carry rollcages/lightbars/roof hardware absent from `dngvehicles.sp` kind 2) are excluded (`129/142` kept; if none passes, recovery aborts with `RuntimeError`).
  - *Badge & plate glyphs (`_vanilla_glyph_masks`):* `vehicles_font` glyphs matched 1:1 (`121/142` badges, `118/142` plates, `RMS < 30`), dilated by 1 px for integer-match/AA tolerance and snapped to aligned 4 x 4 DXT5 blocks; unmatched alternate-art glyphs mask the matched `CELL x CELL` (`99 x 99`) cell-origin union (`_glyph_cell_fallback`: `(15, 39, 129, 156)` badge, `(10, 128, 125, 200)` plate, clipped to `PANEL` and snapped to DXT5 blocks).
- **Coverage map across `PANEL` (469 x 199 = 93,331 px, 129/142 kept cars, ~7.8 s cold / < 10 ms warm):**

| Region | Pixels | `cov == 0` (unseen) | `cov >= 1` (recovered) | `cov >= 5` | `cov >= 20` | Median obs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Full `PANEL` `(1, 1, 470, 200)` | 93,331 | 27,008 (28.94%) | 66,323 (71.06%) | 54,723 (58.63%) | 43,203 (46.29%) | 13 |
| Left (`x < 140`) | 27,661 | 0 (0.00%) | 27,661 (100.00%) | 27,629 (99.88%) | 23,421 (84.67%) | 76 |
| Former `BACKDROP_TEXT_AREA` (`1..138, 68..190`) | 16,714 | 0 (0.00%) | 16,714 (100.00%) | 16,682 (99.81%) | 12,826 (76.74%) | 45 |
| Right (`x >= 140`) | 65,670 | 27,008 (41.13%) | 38,662 (58.87%) | 27,094 (41.26%) | 19,782 (30.12%) | 2 |

- **Observed medians & explicit unknown interior:** `BACKDROP_MIN_OBS = 1` preserves every genuine unmasked observation (`66,323` pixels, `alpha = 255`, 100.00% of `x < 140` and the former text area) as its exact pixelwise median. Monochrome purity across **all 66,323 `cov >= 1` pixels** is **100.0000%** (`|R - B| == 0`, `max 0`; `|R - G| <= 8`, `max 8`, vs 98.06% / `max 107` in v3), with zero colour or black-roof leaks (0/722 ported cards vs 138/722 red-hood and 102/722 black-roof leaks in v3). Strictly unseen interior pixels (`cov == 0`, `27,008` px — physically covered in every vanilla picture and absent from all game archives) stay explicitly transparent (`alpha = 0`, RGB `(0, 0, 0)`) in `recover_backdrop_from_masks` and cached `backdrop-v3.rgba`/`backdrop-v3.cov`/`backdrop-v3.meta.json`. Because 721 of 722 ported cards expose 10..1,834 `cov == 0` pixels around low/narrow bodies or behind glass, garage-card compositing (`vanilla_backdrop`, `fill_unknown=True`) applies parameter-free discrete Laplace continuation (`_harmonic_fill`, $\nabla^2 u = 0$, `tol = 1e-3`, zero fitted parameters) strictly on `cov == 0` without altering any `cov >= 1` pixel.
- **Validation:**
  - *Against 54,419 multi-maker DXT5 anchor pixels in `PANEL`:* mean max-channel error `0.1422` (`p95 = 0.0`, exact-0 `97.72%`, vs `4.65` / `11.13%` for the old synthesised fog & text blend); former text area (`15,850` px) `0.1262` (`p95 = 0.0`, exact-0 `96.00%`, vs `6.53` / `1.94%`); right of `x = 140` (`27,622` px) `0.2077` (`p95 = 0.0`, exact-0 `97.80%`, vs `4.92` / `4.08%`).
  - *Five-fold prefix-grouped held-out validation across all 129 kept vanilla pictures* (unmasked pixels of held-out maker families vs median of the other four folds): mean max-channel MAE `0.1185` overall (`0.2930` in former text area, `0.0766` right of `x = 140`).

### Framing

Garage framing is authored. The camera fit above found distances of 1.07 to 2.0 car
lengths. For #551 run `uv run python tools/re/garage_framing_heldout.py` after
`game_data prepare`. It writes the measurements and predictions for each picture
to `out/framing/frames.csv` and checks the full fit against `CAR_FRAME`.

**Measurements.** Take one row per existing `Picture1` in vanilla `Install/gui.sp`
(lowest spool ID for a shared picture). Measure the exclusive right and bottom
edges and inclusive top of `vanilla_car_mask` against the filled v3 backdrop.
Keep all 142, even the pictures rejected for backdrop recovery. In particular,
the raised Sierra and boxy buggy score 0.7403 and 0.4500 IoU with the new framing.
Their mismatch with the clean mesh still counts against the prediction.

Use `load_silhouette` and `coverage` on the original `dngvehicles.sp`, at the
fixed production `VANILLA_CAMERA`. No camera is optimized against the test picture.
`_View` fits a bounding sphere to the width. A square of the same width preserves
the projection and includes its full vertical extent. The former 1000x560 window
cut into 24 of 142 silhouettes. All rules below get the same uncut silhouettes
to isolate the effect of placement.

The glyphs obscure the left edge. As in the original audit, implied width is
round(height times rendered aspect). This is a proxy and its error is correlated
with height error. Six implied left edges even fall outside the image (Audi S5,
Cadillac Eldorado, Ford RS200, Jeep Wrangler, Lamborghini Jalpa and Miura).
IoU instead compares the placed silhouette directly to visible picture pixels
at `x >= FIT_LEFT`, using the same nearest-neighbour resampling as the camera fit.
The mask includes compression and shadow residuals and can miss low-contrast edges.

| Pixels | 10th percentile | Median | 90th percentile |
| --- | ---: | ---: | ---: |
| Height | 211 | 232 | 244 |
| Implied width | 335.2 | 399.5 | 458.4 |
| Right | 487 | 497 | 503 |
| Bottom | 235.1 | 242 | 248.9 |
| Top | 1.1 | 9.5 | 28 |

**Held-out validation.** Sort the 30 distinct prefixes before the first underscore
in `Picture1` and assign them round-robin to five folds (35, 33, 11, 43, 20 cards).
All variants stay together, including all `unlicensed_*`. Rebuild
`_multi_maker_dxt5_ref` from training DDS blocks alone in each fold. Measure
training boxes using the same alpha and RGB tests restricted to outside the panel
or known anchors. Only evaluation uses the shared v3 backdrop. On all pictures
the anchor method differs from v3 on five heights and five right edges, with
identical bottoms. The largest height discrepancy is 69 px on the E-Type, whose
roof reaches a region with few shared blocks. This motivates a robust estimator.

- The old box fits 398 x 230 at (498, 244). The median box fits training medians
  of width and height against training medians of right and bottom. Median height
  removes the width limit apart from the card. Length replaces the constant height
  with a Theil-Sen line on the mesh extent along z.
- Aspect fits independent Theil-Sen lines for height, right and bottom on projected
  width/height. Each slope is the median over distinct-aspect pairs and each
  intercept the median residual. Fit on the other four folds for every prediction.
  The final coefficients in code use all cards, rounded to eight decimal places.
- Clearance uses the production fit. In descending integer widths, take the first
  placement keeping the solid car inside the card with one pixel to spare and
  to the right of all nontransparent glyph pixels on each covered row. The font
  glyphs in their production cells are inputs. They can differ from alternate
  art baked into vanilla pictures. The floor shadow does not determine scale.
  Where it overflows, area-average the shadow-only right and bottom strips into
  the remaining card margins, preserving every pixel in the fitted body box.

Each error cell gives **median/mean absolute pixels (percent within 5/10 px)**,
pooled over the 142 predictions. IoU gives median/mean. Overlap counts silhouettes
touching badge or plate ink.

| Rule | Height | Width | Right | Bottom | Top | IoU | Overlap |
| --- | --- | --- | --- | --- | --- | --- | ---: |
| Old box | 12/15.13 (21.1/42.3%) | 20/28.75 (15.5/24.6%) | 5/7.08 (57.0/87.3%) | 4/4.92 (64.1/90.1%) | 11/16.24 (17.6/47.9%) | 0.7205/0.7070 | 44 |
| Median box | 12/14.89 (20.4/43.0%) | 20/28.17 (12.0/23.9%) | 5/7.03 (56.3/89.4%) | 4/4.89 (67.6/91.5%) | 9/14.31 (25.4/56.3%) | 0.7369/0.7194 | 49 |
| Median height | 9/11.20 (27.5/57.0%) | 16/19.92 (13.4/29.6%) | 5/7.03 (56.3/89.4%) | 4/4.89 (67.6/91.5%) | 6/8.39 (44.4/75.4%) | 0.7603/0.7447 | 76 |
| Length | 8/9.63 (33.1/63.4%) | 14/17.25 (20.4/36.6%) | 5/7.03 (56.3/89.4%) | 4/4.89 (67.6/91.5%) | 6/7.95 (46.5/72.5%) | 0.7661/0.7461 | 77 |
| Aspect | 6/8.27 (43.7/73.2%) | 11/14.96 (31.0/47.2%) | 5/6.68 (59.2/90.1%) | 3/4.23 (71.8/95.1%) | 5/6.80 (55.6/81.7%) | 0.7839/0.7632 | 80 |
| Aspect + clearance | 9/14.07 (31.7/51.4%) | 16/27.34 (24.6/34.5%) | 5/6.68 (59.2/90.1%) | 3/4.23 (71.8/95.1%) | 8/13.23 (40.8/57.0%) | 0.7546/0.7349 | 0 |

The unrestricted aspect fit has the lowest height error but intersects lettering
or badges on 80 cards. With clearance, mean error falls on all five measures
against the old box. Heights within 5 px rise from 30 to 45 and within 10 px
from 60 to 73. The remaining spread includes hand placement, camera differences
and mesh mismatches. No per-model correction is applied.

### The table

| Rule | Where | Class | Source, or what it needs |
| --- | --- | --- | --- |
| 512 x 256 DXT5, no mips, header of `nissan_370z` | `PICTURE_SIZE`, `picture_dds` | derived | vanilla pictures |
| name hash, SPOI/SSIC/SSLP layout, one SPOI per picture | `name_hash`, `add_pictures` | derived | confirmed-static; `#540` (pool 19 slots) |
| 16384 root entries in car manager's `gui.sp` | `car_gui.GUI_ROOT_LIMIT` | derived | `dsfcars.asi [archive] max_entries` |
| texture UID shape (byte 1 `0x12`, byte 7 `< 0x80`); seed | `_new_uid`, `_font_uid` | derived; tooling | `upvh.md`; any unused value |
| backdrop panel `(1, 1, 470, 200)` | `PANEL` | **derived (`#552`)** | 142 vanilla pictures' opaque panel edges |
| backdrop observed recovery: pixelwise median for all `cov >= 1` unmasked observations, explicit `alpha = 0` + coverage map for `cov == 0` | `recover_backdrop_from_masks`, `vanilla_backdrop_with_coverage` | **derived (`#552`)** | "Backdrop recovery"; replaced `FOG_FROM`, `FOG_BLEND`, `BACKDROP_TEXT_AREA` |
| backdrop mask derivation: RGB565 greyscale invariant, `GARAGE_SHADOW` support & alpha bound, 4 x 4 DXT5 block alignment, dynamic `CELL x CELL` glyph origin union | `DXT5_BLOCK`, `RGB565_GREY_TOL`, `_is_greyscale_rgb565`, `_backdrop_shadow_pad`, `_snap_dxt5_blocks`, `_glyph_cell_fallback` | **derived (`#552`)** | DXT5 RGB565 format, validated `GARAGE_SHADOW` (#550), `vehicles_font` `CELL = 99` |
| backdrop measurement bootstrap (`_multi_maker_dxt5_ref`, `BACKDROP_FIT_RECALL = 0.99`) & compositor fallback (`_harmonic_fill` on unrecoverable `cov == 0` only) | `gui_assets.py` | tooling; choice | measurement QC; parameter-free $\nabla^2 u = 0$ continuation for pixels absent from all game archives |
| car framing by projected aspect with glyph clearance | `CAR_FRAME`, `_picture_fit` | authored, validated | "Framing" (#551), five grouped folds |
| badge & plate glyphs at 1:1 in cells `(20, 51)` and `(20, 147)` | `BADGE_CELL`, `PLATE_CELL`, `compose_picture` | **derived (this audit)** | "Picture layout"; replaced `LOGO_BOX`/`PLATE_BOX` |
| logo badge box 98 x 56 | `BADGE_BOX`, `badge_glyph` | **derived (this audit)** | "Badge glyphs"; replaced 58x58 square |
| badge on cell bottom, plate centred on y 25, both centred across | `glyph_y`, `add_glyphs` | derived | vanilla glyph records |
| cell 99; free, spare, slot codes; blank 32; wide `0x100..0xD7FF` | `CELL`, `FREE_CODES`, `SPARE_CODES`, `UNTESTED_CODES`, `HUD_SLOT_CODES`, `BLANK_CODE`, `WIDE_FIRST` | derived | font; confirmed-static and -runtime |
| control codes 1..31 | `CONTROL_CODES` | unknown | untested; behind `--control-codes` |
| one-byte code budget: family plates, by car count, blanks | `plan_glyphs` | tooling | allocation without plugin |
| plate width 98 | `nameplate`, `EMBLEM_PLATE_BOX` | derived | cell; vanilla plates fill it (median 97, p90 99) |
| Forza model-script emblem extraction, maker exclusion & chrome luminance lift | `emblem_nameplate`, `_select_emblem_plate`, `_style_emblem_plate` | **derived (`#139`)** | Forza stock `emblem`/`badge`/`badge_chrome` + `nodamage.xds` (`alpha >= 128`), `ForzaUI.logo`, vanilla `vehicles_font` luminance; 721-car roster survey (289/672 non-vanilla) |
| source UI lettering | `plate_fonts` | derived | "Source UI model labels" above, package bounds, Xbox TEXT_CAR_MODEL and FH4 carousel |
| fallback plate height cap 34, two lines under 18 | `nameplate` | fitted | `#139` (missing UI fonts or glyphs, maker badges) |
| text badge height 30 | `TEXT_BADGE_H` | fitted | `#139` |
| stroke font, marks, punctuation advances | `STROKES`, `MARKS_*`, `NARROW`, `MARK_STACK` | fitted | `#139`: car script or Forza UI font |
| chrome look: stroke 0.95, outline 0.55, italic 0.22, gradient 235/150/40, outline 20, blue x 1.03 | `_text_plate` | fitted | `#139` |
| folds: typographic quotes/dashes, ligatures | `CHAR_FOLD`, `TEXT_FOLD` | derived | Unicode |
| supersampling 3, 76 px render height, 8 x 24 tiles | `_text_plate`, `PLATE_RENDER_H`, `PLATE_TILE` | tooling | |
| maker logos: FH1 -> FM4 -> FM4 DLC; folder order, aliases | `ForzaUI.logo`, `LOGO_FOLDERS`, `LOGO_ALIASES` | derived | Forza UI textures & `List_CarMake` |
| logo trimmed at alpha 12 | `logo_image` | tooling | |
| maker keys (SRT/Viper -> DODGE, SLR -> MCLAREN, Range Rover) | `MAKE_ALIASES`, `dsf_make` | derived | DSF `vehicleStats` & Forza `List_CarMake` |
| names | `car_texts` | derived | Forza string tables |
| new string IDs from 700000; badge strings at 900000 + code | `FIRST_STRING_ID`, `GLYPH_STRING_BASE` | tooling | free IDs above vanilla 249144; `mod_hud.cpp` |
| card emblems: FH1 `Horizon.zip:E3/E3LargeLogo` (fallbacks `BigshotWatermark`, `Forza_Logo_PhotoMode`, `Footer_HorizonLogo`) & FM4 `FM4_Logo` (fallbacks `FM_Splash_Logo`, `Forza_Logo3`), 4x `412x292` tile packed into `2048x1024` 12-mip DXT5 atlas | `forza_emblem_logo`, `forza_emblem_tile`, `pack_emblem_atlas`, `EMBLEM_TILE_SIZE`, `EMBLEM_ATLAS_HIRES_SIZE`, `CARD_SF_BOX`, `EMBLEM_SLOTS` | **derived (`#918`, `#928`)** | Forza ISO survey; `Driver.exe` `0x00BC3FB3` (`>=2048` cap bypass), `0x00BAF8F0` trilinear, `0x00B42100` logical slot size |
| unified emblem padding `(24, 20)` & drop shadow `offset=(4,4)`, `sigma=6.0`, `opacity=214/255` | `EMBLEM_PAD_X`, `EMBLEM_PAD_Y`, `EMBLEM_SHADOW_*` | **derived (`#928`)** | vanilla `GUI_FrontEnd.fchunk` `20125a7f761d9d2c` `CARD_SF_BOX` ink margins & dark halo measured at 4x |
| multi-emblem deduplication (up to 12 slots, majority in slot 1) & popup `garage_logo` bounds `(-220.29, -157.27, 441.08, 308.79)` | `car_gui._select_emblems`, `mod_hud.cpp` | derived; tooling | `Install/menusmaster.sp` `MODL[21]`/`DRSP[25]`; confirmed-runtime (`#918`, `#920`) |
| picture paint: palette entry 0 | `paint_colour` | derived | `#402` (Sequence 1) |
| camera yaw 36.5, pitch 13, distance 1.3 car lengths | `VANILLA_CAMERA` | derived | fitted to 24 vanilla pictures (IoU 0.75..0.94) |
| field of view (bounding sphere fills width) | `_View` | tooling | scaled by `_picture_fit`; distance sets perspective |
| camera fit: grid, steps, masks (`FIT_LEFT` 135, alpha 200, diff 40) | `fit_camera`, `vanilla_car_mask`, `_vanilla_score` | tooling | measurement |
| render 1000x1000; car box at alpha 250 (shadow alone peaks at 92) | `RENDER_SIZE`, `render_car` | tooling | |
| geometry: clean exterior (with its own cabin), rest-hub wheels, no kind-1 overlay, no blur discs | `render_car`, `load_scene` | derived | `vehicle-model.md`, `cockpit.md`, `wheel_clearance`, `#221` |
| AO (garage pictures): GPCH 26 `amb = ao`, `dir = 1 + 0.66 * (ao - 1)` | `DIRECTIONAL_OCCLUSION`, `GARAGE_STUDIO.ao_direct` | **derived (`#550`)** | SSIC `GLOBAL_Chassis(_LOD1)` `g_vDirectionalOcclusionAmount.x = 0.66` (`paint-re.md`) |
| garage studio light, warm balance, contrast and material responses | `GARAGE_STUDIO`, `SHADING`, `ENV_*`, `SOFTBOX*`, `KEY_*`, `GLASS_TINT` | **authored, validated (`#550`)** | "Studio search" (`#550`), five grouped folds (`all` 142 and `strict` 103) |
| occlusion floor 0.15 and gain 1.6 (`physical=True` / `render_compare` only) | `_sky_occlusion`, `_shade_physical` | fitted (compare only) | `#550` |
| silhouette drop shadow | `GARAGE_SHADOW`, `_garage_shadow` | authored, validated | "Garage drop shadow" (#550), five grouped folds |
| studio chrome texture (`00122b73d1fa1227`), no-palette default paint, D3D9 neutral fallback | `_build_scene`, `_studio_base`, `DEFAULT_PAINT` | **derived (`#550`)** | GPCH 20/66 chrome `tex.r`/`tex.g` (`0/142` textureless); SSIC `GLOBAL_Chassis(_LOD1)` MACO tints |
| paint Fresnel power and bias passthrough (no floor/cap override) | `picture_paint`, `paint_colour` | **derived (`#550`)** | GPCH 26 `c44`/`c42` (`PixelShader.hlsl:337`); beats override in 5/5 strict folds |
| depth biases (`render_compare` `interior=True` & `dsff_accel` parity only) | `BACK_FACE_BIAS`, `INTERIOR_BIAS`, `INTERIOR_LENS_BIAS` | fitted (compare only) | `#550`; `Driver.exe` 1.04 single-mask draw (`0x8a8b50`) & `D3DCULL_CW` (`0x00BBC491`) decoded |
| GUI copies require vanilla `vehicleStats` | `require_vanilla_stats` | derived | `#544` |
| runtime `gui.sp` SPOI (`143360` B), `Fonts.fchunk` extra pages + `FNTD` (`0x280000` `MDXN`/`DRSP[0]` split), and `"ID:n"` lookup (`0x008352B0`/`00835320`/`008353A0`) | `gui_virtual.cpp`, `font_virtual.cpp`, `mod_locale.cpp`, `car_gui.py` | derived | confirmed-static & confirmed-runtime (`vm1-20261217-184403`, `-184915`; `car-packages.md`) |

## Open

1. Garage shop screen (`0x0070E361`, `0x0070E373`) wide-glyph hooks are wired like the
   driving HUD and vehicle panel (both verified in game) but were not individually captured.
2. Spare `Header_Sprite_20` UV restore when `[garage] max_cars=20` or the challenge
   browser's 20th card uses `Header_Sprite_20` is wired and untested in game.
3. A few dark Forza logos (e.g. Hennessey red, Chrysler grey) have low contrast on the black
   maker list.
