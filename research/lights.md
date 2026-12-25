# Lamps and paint

Updated: 2026-12-20

How vanilla DSF cars light their lamps and pick a paint colour, and what the
converter builds for both. Code: `src/dsfforza/convert/lights.py` (lamp plan
and light table), `src/dsfforza/convert/lenses.py` (lens/cover bake, day and
rear glow), `src/dsfforza/convert/dsf_materials.py` (`LIGHTS_ALPHA`, lamp
curves/scales, tiling/cover rules, `PAINT_TEXEL_UV`), and
`src/dsfforza/convert/paint.py` (palettes), called by `forza2dsf.convert`
(`ConvertOptions.lights`, `ConvertOptions.paint`, on by default). Evidence
levels follow `dngvehicles.md`.

## Current lamp rules (summary)

**Planning: which Forza triangles light, and as what** (`LampPlan.build`).

- Techniques in `lights.TECHNIQUE_FUNCTION` light by function: head, position,
  tail/stop (`0x18`), stop (`0x02`), reverse (`0x08`), indicator (`0x04`/`0x05`),
  fog (`0x0C`), brake + indicator (`brinl`/`brinr`, and `lindtailside`/
  `rindtailside` since #220) or DRL + indicator ([converter](#the-converter),
  [brake lights & lindtailside](#brake-lights-rear-texels-and-lindtailside)).
- Lenses (`detail_glass_*`, `linred`/`rinred`) and red covers `Texturing.is_lens`
  moves to the atlas take function from place and texels: rear red texels ->
  tail (over indicator bulb -> `0x19`/`0x1A` brake + indicator); amber ->
  indicator, except front selective-yellow over a head lamp -> head lamp
  ([brake lights](#brake-lights-rear-texels-and-lindtailside),
  [lamp glass](#lamp-glass)).
- Clear lenses, baked covers and rear reflectors light with the lamp right
  behind them (for a reflector, inside its convex hull), else same Forza
  section, else overlapping hull (lenses/covers), else unlit; front reflectors
  never light (#174, #223, [lamp glass](#lamp-glass)). On FH1 cars this is
  decided before stop lamps split off tails (`_placed_before_split`, #558,
  [centre lamps](#centre-lamps-and-the-high-stop-lamp)).
- Rear triangles' mean baked texel (`lights.seen_sampler`): rear indicator
  >=90% red becomes `0x19`/`0x1A` brake + indicator; any other red-drawn
  triangle on reverse or amber indicator moves to the nearest red lamp behind/
  inside its piece, of its section, or within 0.35 m, else unlit; lenses keep
  the lamp they lie over (#103, #257,
  [brake lights](#brake-lights-rear-texels-and-lindtailside)).
- Head-lamp fallbacks: without a head-lamp technique -> front clear lenses,
  else `headlight*`/`glass[LR]HL` reflectors, else their cover glass; with one,
  bare reflector bowls under a headlight cover with no head lamp light too
  (`_bare_head_units`, #158, #168, [converter](#the-converter)). Pop-up lamps
  plan in lowered state only (#88, [pop-up head lamps](#pop-up-head-lamps)).
- Side from technique or `x`; a connected piece straddling `x = 0` inside its
  colour's side lamps is a centre lamp (#405, #430,
  [centre lamps](#centre-lamps-and-the-high-stop-lamp)); groups split at
  `CLUSTER_GAP` 0.2 m. On FH1, brake-only rear techniques (`tail_light`,
  `lights_gls_tail_light` and red lenses over them) are `0x02` stop lamps; on
  FM4, centre tails >8 cm above side tails are `0x02` (`HIGH_BRAKE_RISE`,
  `TODO(fit, #512)`). Head-lamp techniques behind wheelbase midpoint go to
  `_place_clear`, and emptied lamps take no entry (#264).

**Light entries** ([generated entries](#generated-light-entries), `LampPlan.assign`).

- With one proven damage parent per drawn group and 1 to 31 groups, each
  gets its own ID, type-17 leaf and light entry.
- On fallback the host table keeps its size, ids and records. Lamps take entries in priority
  order (head, tail, stop, indicator, reverse, brake + indicator, position, fog;
  second clusters last), taking a host entry at their own end and side (else
  centre, else any; #132, #144,
  [entry assignment](#entry-assignment-breaking-and-rear-pairs)). A centre
  entry has no other entry nearer its mirror image (#430).
- Donor overflow at an end shares there (same function & side -> other side for
  `SIDELESS` types -> fallback), then frees a rear entry by pairing a left/right
  `SIDELESS` rear pair (brake before tail, #146, #261), then takes a free entry
  at the other end (fog lamps never do and stay unlit, #219).
- Front head lamps become `0x1D` (`Headlights + DaytimeRunning`) when the
  front's own position/DRL-indicator entries cover <25% of head-lamp area
  (`DAYTIME_SHARE`, per car so both sides match, #104, #573,
  [head lamp glow by day](#head-lamp-glow-by-day)).
- Front head-lamp colour (`b2`) is the `LAMP_COLOUR` entry nearest in hue to
  colour × glow-weighted lens filter (white under yellow lexan -> `b2 = 11`,
  #416, [lamp glass](#lamp-glass)).
- Used entries receive centroid, direction and flags; spare entries get flags
  `0` parked on nearest lamp. Every full/exterior lamp triangle gets `id + 1`
  in semantic 9 byte 2.

**Glow and colour** (`dsf_materials`, `lenses`).

- Texel alpha is glow. `"matched"` (`LIGHTS_ALPHA`) ranks
  `a × (0.6 + 0.4 × max(r, g, b))` onto vanilla lamp alpha per hue, red per car
  ([matched rule](#vanilla-lamp-alpha-and-the-matched-rule)).
- Each planned rear red lamp (`0x18`, `0x02`, `0x19`/`0x1A`) is ranked on its
  own onto vanilla's visible `0x18` tail alpha (`TAIL_RED_ALPHA`) over its
  straight-behind visible pool using `_detail`, bottom 40% (`TAIL_DARK`) dark,
  no floor at converted alpha (#290, #391, #404); FM4 texels ordered by linear
  red with reflectors last
  ([rear lamp glow](#rear-lamp-glow-lamp-model-and-per-type-measurements)).
- Red lamp texels darken (shared curve + per car) to visible red median <= 92;
  white ones to visible front white median <= 137 (#115); amber keeps Forza
  brightness ([matched rule](#vanilla-lamp-alpha-and-the-matched-rule)).
- Clear front lenses and head-lamp surfaces glow from behind (reflector depth +
  `_detail` local contrast, #124, #286), ranked per lamp onto vanilla `0x1D`
  (`DAY_HEAD_ALPHA`) then multiplied by what glass/lens in front passes
  ([head lamp glow by day](#head-lamp-glow-by-day)). `DAYTIME_GLOW` scaling
  was removed in #389 once `lights-re.md` showed `0x1D` runs at level 1 by day
  and plain glass stays ([lamp glass](#lamp-glass)).

**Glass over lamps** (`lamp_shaders.py`, `lenses.py`, `dsf_materials.py`; decoded Forza
shader maths and native `Driver.exe` `GPCH` pipeline in `forza-lenses-re.md` section 8).

- `detail_glass_clear`, `_amber`, `_red` draw natively on the GPU via custom `SSIC` `GPCH`
  shaders: twin-pass `FORZA_LensMultiply` (`DESTCOLOR, ZERO`, `zwrite=0`, `cullmode=2`) +
  `FORZA_LensReflect` (`ONE, ONE` Fresnel clearcoat sharing the same VB/IB slice). Exterior
  `glass` lamp covers and non-window `lights_glass` covers draw via `FORZA_LampCover`
  (premultiplied `ONE, INVSRCALPHA`, outputting `RGB = a^2 * coverRgb` and
  `a_lin = a*(2 - a) = 1 - (1 - a)^2`, matching Forza's `(a*sqrt(C) + (1 - a)*sqrt(B))^2`
  at both endpoints).
  Transparent submodels are ordered `0..T-1` (`mul -> refl -> cover -> GLOBAL_Glass`, `T < 16`)
  before opaque submodels with `MODL extra = 0x7`.
- `detail_glass_*` and `lights_glass` sample a dedicated raw atlas family (`lights#raw`,
  `Xenos PWL -> D3D9 sRGB`, raw alpha) so opaque `LIGHTS` keeps normal off-state darkening with
  zero UV overlap corruption (185 + 48 cars). Backing rear lamps behind native `FORZA_LensMultiply`
  lenses compensate their target glow alpha by `1 / filter` so GPU multiplication does not
  double-attenuate them; `lenses.bake()` stays for `lights_gls_*` with `GlassMaxOpacity < 1`
  and non-native paths. Tiling lamp parts unwrap per triangle up to 25% outside area or when
  finer LODs lie in one tile (#218, #229), streaks map to one column, rest to
  swatch; `Texturing.planned` keeps `plan()`'s materials across plates/damage
  rebuilds (#158, #173, #175).

**Breaking.** A lamp breaks when its type-17 record's parent part is damaged
(`0x8E84A0`), darkening it and applying the damage decal's broken-lamp blobs
([How a lamp lights](#how-a-lamp-lights), #141). Five groups on two cars still use
a donor entry at the other end (#146). With `--damage`, lamp geometry binds to its
panel record (`damage.md`).

**Open** ([list](#open)): #89, #122, #146, #166, #229, #404, #416, #422,
#512, #515.

## Lamps

### The light table

Confirmed-static. Every full entry's UPVH holds a light table (`upvh.md`:
header `+0x32` count, `0x40`-byte entries; fleet 0–27, Desanne 15) and one
type-17 hierarchy record per entry (`record +0x30` = table index) hanging under
the owning part (Desanne: rear lamps under body role 38, front under headlamp
roles 50/51, high stop under boot role 5).

| Offset | Type | Meaning |
| ---: | --- | --- |
| `0x00` | `vec4` | Position, car space (`+z` forward, `+x` car's left, `w = 1`) |
| `0x10` | `vec4` | Unit direction (`w = 0`): `(0, 0, 1)` on headlamps, ~lens normal elsewhere |
| `0x20` | `f32, f32` | `pi, pi` in all 2,179 vanilla entries (cone angles?) |
| `0x28` | `u32` | `id`: permutation of `0..n-1` per vehicle |
| `0x2C` | `u32` | Flags (little-endian bytes `b0..b3`) |
| `0x30` | `16 B` | Constant within a vehicle on disk. DSF fills the first three words from the parent on load. See [First light records](#first-light-records). |

Flags (`b0..b3`):

- **`b3` (function):** Index into `Driver.exe` file offset `0xA38F98` (30 `u32`)
  yielding the Lua light-type mask (`GameVehicleResource.setLights`, enum at
  `0xDFD8C0`: `1` Headlights, `2` Brakes, `4` DaytimeRunning, `8` LeftIndicator,
  `16` RightIndicator, `32` Reverse, `64` Siren, `128` DippedHeadlights, `256`
  FogLights, `8191` All). Counts across all 150 vanilla full entries:

| `b3` | Mask | Vanilla use (150 vehicles) |
| ---: | --- | --- |
| `0x01` | Headlights | Front white headlamp (218) |
| `0x02` | Brakes | Rear red, mostly centre high stop (158) |
| `0x03` | DaytimeRunning | Front white position (194; 8 amber), rear red tail (93) |
| `0x04` / `0x05` | Left / RightIndicator | Amber indicators, front & rear (292 / 279) |
| `0x06` / `0x07` | Brakes + Left/Right | US-style red rear indicators (14 / 14) |
| `0x08` | Reverse | Rear white (257) |
| `0x09`, `0x0D..0x0F` | Siren | Emergency lights, `b0` = flash phase (54; 25 / 15 / 26) |
| `0x0B` | Siren + Headlights | Wig-wag headlamps (6) |
| `0x0C` | FogLights | Fog lamps (23) |
| `0x10`, `0x11` | `2048`, `4096` (no Lua name) | (2, 1) |
| `0x12` | DaytimeRunning | Front & rear (107) |
| `0x13` | DaytimeRunning + Siren | (2) |
| `0x14..0x17` | DaytimeRunning + Left/Right | (21 / 21 / 22 / 22) |
| `0x18` | DaytimeRunning + Brakes | Standard tail/stop lamp (138) |
| `0x19..0x1C` | DaytimeRunning + Brakes + Left/Right | (47 / 47 / 3 / 3) |
| `0x1D` | Headlights + DaytimeRunning | Day-lit headlamp (65) |

Type `0x0A` (`DippedHeadlights`) is unused; two entries have type `0`.
- **`b2` (colour):** `4` amber, `6` red, `8` white, `9` xenon white, `0` sirens;
  `5` (23 entries), `0x0A` / `0x0B` (siren yellows), `0x02` rare.
- **`b0` (variant):** `2` or `3` on indicators, `1` on centre stop lamps,
  `0x0A..0x11` / `0x26..0x28` flash phases on sirens.
- **`left` is `+x`:** 231/237 `0x04040002` and 2/228 `0x05040002` sit at `x > 0`.

### Lamp vertices carry their light

Confirmed-static. Vertex semantic 9 is `(record +0x34, record +0x2A, light, 1)`
(`cockpit.md`): **byte 2 is `light_id + 1`** (`0` = unlit). Across the vanilla
fleet (4,341 `(entry, light_byte)` groups across 146 full, 149 exterior, 26
interior entries), 4,223 (97.3%) have vertex centroids within 0.25 m of entry
`byte - 1` (rest are long bars/shared ids or 20 orphan bytes). Lamp geometry
uses the vehicle's Lights material (`Lights` in full, `Lights_LOD1` in
exterior; 231,518 + 60,521 vertices; `g_texDiffuseMap` = chassis texture,
`g_texDecalNormalMap`, specular 150, reflection 1), plus minor trim/glass/paint.
Vanilla lamp texel alpha is low and tracks authored hot spots (Desanne medians:
headlamp 63, reverse 76, brake 2).

### How a lamp lights

Confirmed-static (`Driver.exe` 1.04); `lights-re.md` has the complete runtime
trace and notes two refinements: colour is also multiplied by the mood's
`vehColourBoost` (`5` in ClearDay/LastChapter, `10` in Fog, `1` in the old
harness dark mood), and a `0x1D` lamp with running lights alone glows at `1`
(`brightness 0.1 × 10`), reaching `10` only with `Headlights` (never enabled in
free roam).

#### GPCH 130

The Lights vertex shader (`GPCH 130` and variants) reads semantic 9 as
`(panel, panel_data, light, 1)` and indexes `g_v4LightColours[light]` (`c160`,
32 entries). The pixel shader adds `texel.a × colour.rgb` to the lit colour
before fog; when `colour.w` is set (lamp broken), GPCH 130 multiplies diffuse
and glow by the damage decal's alpha at UV1 (`cmp r3.xyz, 0.005 - w, texel,
texel * decal.a` — the three-blob broken-lamp tile). A lamp glows solely via
texel alpha; its diffuse shades like any other surface.

- **Colour upload (`0x8A78E0` / `FUN_008A78E0`):** Entry `0` = zero; entry
  `id + 1 = 0xF3FB68[type] × brightness × colour[b2] × tint`, `w = broken_bit`.
- **Lamp objects (`0x8E82B0`):** Walks UPVH records (skipping subtrees with
  record dword `+0x0C == 0`); each type-17 record creates lamp object `id`
  (`this + id × 16`, `call 0x8E6720`) from table entry `record +0x30`. Breaking
  walk `0x8E84A0` sets bit 0 via `0x8E65B0`; `0x8E6760` keeps broken lamps dark.
- **Brightness (`0x8E6640`, tables `0x8E6C80`):** Single-function types target
  `1` when on; combined `0x18..0x1C` target `1` braking and `0.2` running;
  `0x13`/`0x1D` target `1` (or `0.1` running for `0x1D` per `lights-re.md`).
  Scaled by `0xF3FB68[type]` (returned by `getLightTypeBrightness(n)` for type
  index `n`): `1` Headlights `2`, `2` Brakes `1`, `3` DaytimeRunning `2`,
  `4..7` indicators `0.5`, `8` Reverse `1`, `9..17` `10`, `18` `3`, `19` `10`,
  `20..28` `1`, `29` (`0x1D`) `10`, `30` `0.2`.
- **Player vs traffic control (confirmed-runtime):** On the player's car,
  `setLights` controls `DaytimeRunning`, `Headlights`, and indicators, while
  `Brakes` and `Reverse` are overwritten every frame by driving input (holding
  brake lamps on at rest — explaining why early static `-Lights` runs appeared
  unchanging). Traffic AI runs `0x779960` -> `0x8D0470(3, Brakes, ...)` through
  the same lamp table.

### The converter

`src/dsfforza/convert/lights.py` (`LampPlan.build`, `assign`, `patch_upvh`):

1. **Function mapping (`TECHNIQUE_FUNCTION`):** `head_light`, `hidhead`,
   `xenonhead`, `oldhead`, `fullbeam` (+ `lights_gls_*`) -> head; `drlwhite`,
   `drlred`, `slorange` -> position; `tail_light`, `taillightst`, `taillight2S`
   -> tail/stop; `white_brake` -> stop; `reverse_light` -> reverse;
   `indicator_left/right` -> indicator; `fogwhite`/`fogred` -> fog;
   `brinl`/`brinr` & `lindtailside`/`rindtailside` -> brake + indicator;
   `drlinl*`/`drlinr*` -> DRL + indicator.
2. **Head-lamp fallbacks (#158, #168):** Cars lacking a front head-lamp
   technique fall back to front clear lenses -> `headlight*`/`glass[LR]HL`
   reflectors -> their cover glass (10 roster cars: Corvette GS 10, Ram SRT-10,
   Mustang SVT Cobra R 93, Corvette C5-R, F1 GTR 98, CLK GTR, HKS Evo, 905 Evo;
   NASCAR Monte Carlo/Fusion have `badge` decals and stay dark). Cars that *do*
   have a head-lamp technique also run `_bare_head_units` (any headlight
   section cover with no head lamp within 2 cm pad / 0.3 m depth lights its
   front reflectors: 9 cars — Mustang GT 05, Focus RS500, E36 M3, M635CSi,
   FG Falcon #9, Delta S4, Leon Cupra/R, Volvo S60 11).
3. **Grouping & patching:** Splits `(function, side, end)` clusters at
   `CLUSTER_GAP` 0.2 m, assigns host entries in `PRIORITY` order (keeping table
   size/ids intact), writes centroid/direction/flags via `patch_upvh` (spare
   entries flags `0`), and writes `id + 1` into semantic 9 byte 2 across all
   full/exterior LODs + shadow LOD (`add_geometry`).
4. **Tools & harness:** `uv run dsff lights plan <car_dir>`,
   `uv run dsff lights table <archive> --id N`, `uv run dsff lights_diff <run>`.
   In-game checks use `run-series.ps1 -Lights` / `-LightsDriveOnly` (teleports
   to `marin_4l_centre_01`, traffic off since #228, drives idle/throttle/brake/
   reverse) or `-Views 'nose,rear,nose+lit,nose+night,rear+night'` (`+night` uses
   LastChapter's `moods.lua` table with running lights only since #372).

### Vanilla lamp alpha and the "matched" rule

Offline-checked and confirmed-runtime. Sampling all lamp triangles (LOD 4, 146
vanilla vehicles) shows vanilla alpha is an authored hot-spot glow mask (LED
dots, bulb centres near 255, lens body low; correlation with brightness only
+0.2..+0.4):

| Vanilla lamps | Colour | Mean alpha | p10 / 25 / 50 / 75 / 90 / 99 | >128 | Per-vehicle mean p10 / 50 / 90 / max |
| --- | --- | ---: | --- | ---: | --- |
| tail + stop (`0x18..0x1C`) | red | 49 | 2 / 11 / 30 / 66 / 127 / 247 | 10% | 23 / 43 / 81 / 128 |
| stop (`0x02`) | red | 33 | 0 / 3 / 18 / 44 / 85 / 218 | 5% | 13 / 30 / 62 / 111 |
| tail (`0x03` red) | red | 22 | 0 / 0 / 7 / 22 / 59 / 213 | 4% | — |
| stop + indicator (`0x06`/`0x07`) | red | 30 | 0 / 3 / 20 / 35 / 64 / 251 | 5% | — |
| indicators | amber | 50 | 1 / 11 / 32 / 72 / 125 / 242 | 9% | 23 / 46 / 84 / 153 |
| reverse | white | 58 | 1 / 11 / 36 / 82 / 156 / 253 | 14% | 24 / 53 / 108 / 150 |
| headlamps | white | 71 | 3 / 16 / 49 / 108 / 180 / 255 | 20% | 41 / 70 / 110 / 161 |

Forza's raw lamp alpha is high everywhere (tail+stop mean 187, median 195, 85%
>128). Earlier rules (`"luma"` too dark on red; `"value"` flat saturated red;
`"gamma"`) were removed and replaced by `"matched"` (`LIGHTS_ALPHA`,
`DSFFORZA_LIGHTS_ALPHA=raw` for analysis):

- **Score & curves (`matched_lamp_alpha`):** `s = a × (0.6 + 0.4 × max(r,g,b))`
  mapped monotonically per hue (`lamp_hue`: red, amber, white) through
  `LAMP_CURVES` onto vanilla alpha percentiles. Red texels build a per-car curve
  (`red_lamp_curve`, knots separated by >= `RED_CURVE_MIN_GAP = 0.01` to stop
  DXT noise on flat lenses from blotching, #93 WRX STI 04: std `6.1 -> 1.9`).
- **Unlit lens darkening (`red_lens_scale`, `white_lens_scale`, #115):**
  Forza's unlit red and white lamp texels are brighter than vanilla's (visible
  rear red median 112–177 vs vanilla 140-vehicle median 92; visible front white
  median 145–206 vs vanilla 142-vehicle median 137). After the shared red curve
  (`_LENS_X_RED`/`_LENS_Y_RED`), per-car `red_lens_scale` caps visible rear red
  median at <=92 (31/40 testdrive cars darkened, e.g. Audi TT RS 128 -> 92,
  confirmed-runtime), and `white_lens_scale` caps visible front white median at
  <=137 (311/573 roster cars darkened, median ×0.77, fixing Carlton white blobs
  by day, confirmed-runtime; never brightens; alpha scored on original texels).
  Amber keeps Forza brightness.

### Brake lights, rear texels and lindtailside

Issues #103, #104, #220, #257, #264.

- **Rear lens texels decide (#104, confirmed-runtime on Carlton, Ford GT, GTO):**
  Lotus Carlton drew its red tail cluster under `detail_glass_amber` (only
  0.8 cm² braking). `texel_class` classifies each rear lens triangle's mean
  Forza texel (red: hue <10°, sat >=0.35, alpha >=64; transparent = clear): red
  texels -> tail regardless of technique; "amber" lenses >50% red -> red lens.
  `_red_lens_indicators` inspects the bulb behind: indicator bulb -> `0x19`/
  `0x1A` brake + indicator (52 cars: Ford GT, Mini Cooper S); reverse bulb keeps
  reverse. Fleet (LOD 3): 129 cars changed, brake area `337,268 -> 352,338 cm²`,
  Carlton `0.8 -> 1,117 cm²` (costs: R8 08 / 308 GTI lost LOD-3 reverse lens;
  7 cars' fog lamps lost entries).
- **`lindtailside` / `rindtailside` (#103, #220):** 10 of 12 cars setting it in
  `ShaderSettings.xml` give it `BrakeColor` (1.0–3.0; Express and F-350 left
  set only `TailLightColor`). Reclassified from `DRL_IND` to `BRAKE_IND`
  (`0x19`/`0x1A`) across 16 roster cars; visible red braking area (LOD 3):

| Car | Before: brakes / non-braking red (cm²) | After (cm²) |
| --- | --- | --- |
| `CHE_CorvetteZR1_09` | 59 / 824 | 883 / 0 |
| `FOR_Explorer_10` | 345 / 227 | 571 / 0 |
| `FOR_SVTRaptor_12` | 48 / 402 | 295 / 155 |
| `FOR_F350SuperDuty_08` | 429 / 486 | 658 / 256 |
| `DOD_Durango_99` | 468 / 298 | 519 / 247 |

- **Red-drawn reverse/indicator triangles (#103, #257, confirmed-runtime on S65
  AMG, IS F, Durango):** After placing lenses, `seen_sampler` reads each rear
  triangle's mean baked texel: rear indicators >=90% red (`RED_INDICATOR_SHARE`)
  become `0x19`/`0x1A` (6 cars: Durango, IPL G, Tour Bus...; keeping cluster 0
  first for remaining amber indicators); remaining red-drawn triangles on
  reverse/indicator lamps move to the nearest red lamp behind/inside their
  piece, of their section, or within 0.35 m, else unlit. Lenses choose the lamp
  behind them before this step (preserving white lenses over red-drawn reverse
  bulbs on Integra Mugen, Golf R, Trans Am 02, and Countach amber lenses).

| Roster survey (565 cars, LOD 3 rear view) | Before (#257) | After (#257) |
| --- | ---: | ---: |
| Cars braking with <50% of visible red | 34 | 19 |
| Visible red that brakes | 325,711 cm² | 351,869 cm² |
| Visible red on reverse entries (cars >10 cm²) | 19,701 cm² (149) | 0 |
| Visible red on indicator-only entries (cars >10 cm²) | 6,694 cm² (44) | 0 |
| Visible white reverse / amber indicator | 59,304 / 18,931 cm² | 59,304 / 18,931 cm² |
| Cars changing braking red by >10 cm² | — | 161 |

  The remaining 19 cars under 50% are unlit retro-reflectors & NASCAR decal
  lamps (3,538 cm²), red fogs (495 cm²), M3 E92 `drlred` (`0x03`, 414 cm²),
  Stealth reflector panel, plus LOD-3-empty `FOR_EscortRSCosworth_92` and
  `TOY_6_SC430_08`.

- **Head-lamp techniques at the rear & empty lamps (#264, confirmed-runtime on
  A4 Avant, Mini 65):** 9 cars had rear head-lamp techniques (13 rear head
  lamps) stealing rear entries (vanilla has 0 rear `0x01`, only 257 reverse
  `0x08` and sirens):

| Car | Rear head-lamp part | After (#264) |
| --- | --- | --- |
| `NIS_510_70` | `body` `head_light` LOD 2 | Lights with tail lamps |
| `AUD_A4Avant_04` | `taillightR` `fullbeam` LODs 1–5 | Lights with tail & brake+ind |
| `AUS_MiniCooperS_65` / `ShowCase` | `trunk` `oldhead` LODs 1–4 (plate lamp) | Unlit |
| `MCL_43_McLarenF1GTR_97` | `body` `head_light` LOD 1 (16 tris) | Unlit |
| `TOY_Camry_07`, `TOY_CorollaDX_95` | `taillightR` `oldhead` LOD 4 / `glassRTL` LOD 2 | Lights with tail/reverse |
| `PON_GTOJudge_69`, `CHE_CorvetteZ06_06` | `body` `oldhead`/`head_light` (1 tri) | Unlit (Z06 reflectors unlit) |

  Triangles behind wheelbase midpoint route to `_place_clear`, and `assign`
  skips lamps emptied by #257 (9 lamps on 5 cars: A4 Avant, M3 E30, RS6 09,
  207 RC, 207 Super 2000 -> 0; rear heads `13 -> 0`).

### Missing lamps in the full entry (#103)

Confirmed-static in the FM4 carbin and checked in packed DSF renders.
The default full entry draws Forza LODs 3, 4 and 5 on DSF masks 4, 8
and 16. Some cars lose an entire emitting pair at all three levels.
The cover or a reflector may remain and catch some light. On the SC430
the heads still have `head_light`, only the rear pair is missing.

`lamp_lods.traffic_lamps` checks every stock section at those levels
for the function in `lights.TECHNIQUE_FUNCTION`. A lamp can move to the
glass (the 442 tails) or the body. If all the remaining emitters sit
strictly between the inner edges of the finer left and right emitters,
they cannot be the side pair. The 308 keeps just such a centre stop on
the trunk at LODs 3 and 4. Retained headlight bowls already use
`_promote_fm4_bare_heads`. Where the side function is absent throughout,
take the closest finer positive LOD with both dedicated housings using
`head_light` or `tail_light` and both matching glass sections. Replace
those four sections' coarse draws together, including their own reverse
lamps and reflectors. Positive LODs share the section's vertex pool.
LOD 0 has separate vertices. Plan the materials for both versions, then
draw the replacement only on the full visual masks. Shadow, exterior and
cockpit keep the original geometry. The same lamp pair survives body detail
retries. A whole-body LOD 2 trial cost the Super Bee its calipers under
the vehicle read limit.

This is part of the default FM4 `port_car` ladder. Ambiguous pairs and
FH1 skip it. Explicit `--lods` requests exact source levels and disables
both the ladder and these substitutions, even for the same numbers.
The standalone source lamp survey and low-level converter still show
the supplied geometry. Use the packed archive for this check.

The 721-car survey (546 FM4, 175 FH1) found five changes, all from LOD 2.
To check the result, load the packed full entry with `car_render.load_scene`
at each mask, then shade the same front and rear views with the lamp audit
shader. At 720 × 405 on mask 4, count pixels gaining over 0.03 in any
linear channel, running to brake (4 to 6), running to reverse (4 to 36)
and off to heads with running lamps (0 to 5). This cutoff only counts
rendered pixels.

| Car | Assemblies | Brake | Reverse | Heads with running lamps |
| --- | --- | ---: | ---: | ---: |
| FOR_EscortRSCosworth_92 | Both ends | 293 → 381 | 253 → 279 | 1256 → 1439 |
| TOY_6_SC430_08 | Rear | 0 → 61 | 0 → 29 | 375 → 375 |
| DOD_SuperBee_70 | Both ends | 0 → 495 | 0 → 168 | 624 → 639 |
| OLD_442_69 | Front | 792 → 792 | 215 → 215 | 0 → 830 |
| PEU_308GTI_11 | Rear | 994 → 1209 | 10 → 10 | 643 → 643 |

The Escort's peak brake increase rises from 0.060 to 0.204. All five
changes persist on masks 8 and 16. All seven shadow meshes have the
same triangle positions before and after. The Porsche 996 GT3 and Honda
Civic Si control chunks are byte-identical. Partial losses stay as authored,
including the 996's reverse emitter disappearing at LOD 5.

### Day-lit head lamps and head lamp glow

Issues #104, #124, #167, #250, #286, #389, #573.

#### Head lamp glow by day

- **0x1D day-lit assignment (#104, #573):** Vanilla recount (150 vehicles): 99
  have front `0x03`, 33 have `0x1D` head lamps (31 with no `0x01`), 146/150
  have a front DaytimeRunning lamp; 136/137 two-sided head-lamp vehicles give
  both sides the same type (only RUF CTR3 240 differs). `LampPlan.assign` sets
  both sides' head lamps to `0x1D` whenever the whole front's own position +
  DRL-indicator entries cover `< 25%` (`DAYTIME_SHARE`) of total head-lamp area
  (per-car since #573, fixing single-side day lamps on M3 E92 `drlinrwhite`,
  EB110 SS and Tour Bus; 554/573 show a front day lamp at LOD 1, 512 via
  `0x1D`; confirmed-runtime).
- **Glow profile (`lenses.lens_glow`, `lamp_glow`, `day_glow`, #124, #142, #286, #389):**
  Clear front lenses and head-lamp surfaces take raw glow from the lamp/chrome
  bowl behind (floor 128) scaled by normalized bowl depth (with 2 cm
  morphological closing over bulbs), faded to 0 over the outer 40% rim,
  multiplied by `_detail` (15 mm local brightness contrast squared, clamped
  `0.25..2`, #286), ranked per lamp onto vanilla's `0x1D` alpha distribution
  (`DAY_HEAD_ALPHA`, 32 vanilla vehicles: p10/25/50/75/90 `5/19/55/116/180`),
  then multiplied *after* ranking by what any lens filter or `(1 - a)^2` cover
  passes (#389). Roster (543 cars, lit front lamps; 560 all white Lights):

| Metric (visible white front lamps) | Before (#124/#142) | After (#124/#142) | Vanilla `0x1D` |
| --- | --- | --- | --- |
| Lit lamps mean alpha p10 / 50 / 90 | 21 / 52 / 129 | 61 / 74 / 77 | 41 / 64 / 108 (all front) |
| Lit lamps under vanilla p10 / over p90 | 207 / 89 | 10 / 2 | — |
| All white Lights surfaces p10 / 50 / 90 | 23 / 64 / 130 | 53 / 74 / 107 | — |
| Radial profile outer / middle / inner | 44 / 55 / 66 | 32 / 90 / 126 | 32 / 88 / 131 |

  Built verification (DSF front view, outer/middle/inner thirds): M3 E30
  `60/65/90 -> 23/94/158`, Carlton `48/28/26 -> 26/84/129`, Lancer Evo VI
  `18/40/55 -> 25/90/150` (confirmed-runtime).

- **Superseded `DAYTIME_GLOW` history (#167 -> #250 -> #286 -> #389):** Before
  `lights-re.md` showed `0x1D` runs at level `1` (not `10`) by day and while
  plain glass covers were stripped, `DAYTIME_GLOW` scaled `0x1D` alpha to `0.2`
  (#167) then `0.45` (#286), with #250 fixing S60/Venom/Boss 429 white plates
  (dropping clear swatch lenses when any ray hits a lamp, excluding
  `dropped_lenses` from front views, and reading entry owner type). With plain
  glass kept (#389), `DAYTIME_GLOW`, `set_daytime` and `daytime_mask` were
  removed; the clear-swatch drop and `dropped_lenses` view exclusion remain
  (affecting Venom GT, Viper CC 03, Hyundai ix20 11, BMW M635CSi 84; rear
  `visible_red` still includes dropped rear lenses on 98 cars, open).

### Entry assignment, breaking and rear pairs

Issues #132, #141, #144, #146, #219, #261.

Because `0x8E84A0` breaks a lamp when its type-17 record's parent part takes
damage, handing out host entries in table order (`free.pop(0)`) put 964 head
lamps and 659 tail/brake lamps on the wrong end (Citroen DS3, Mazda 2, Veyron,
Cee'd). `LampPlan.assign` (`entry_place`, `SIDELESS`, `pair_entry`) now assigns
entries strictly by host end and side (centre -> any side), then shares at the
same end (`SIDELESS` twin or fallback), then frees a rear entry by sharing a
left/right rear `SIDELESS` pair (brake before tail, #261), and only then uses
the other end — fog lamps never cross ends and stay unlit (#219).

| Roster metric (566–573 cars) | Master (pre-#132) | After #144 | After #219 | After #261 |
| --- | ---: | ---: | ---: | ---: |
| Lamps on wrong-end entry | 3,041 (570 cars) | 85 (52 cars) | 37 (20 cars) | 6 (4 cars, unique entries) |
| Head lamps on rear entry | 964 (465 cars) | 0 | 0 | 0 |
| Same end, other side (L/R) | 1,161 (537 cars) | 25 (25 cars) | — | — |
| Rear reverse / rear fog on wrong end | — | 45 / 32 | 29 / 0 (unlit) | 2 / 0 |
| Rear reverse/indicator unlit (no entry) | — | — | 15 (7 cars) | 5 (3 cars: Miata 94, Elise, Series 1) |

Confirmed-runtime: Veyron tails survive `+hitfront` and break on `+hitrear`
(#141); BMW 2002 Turbo gains working white reverse lamps (#261). Remaining 6
wrong-end entries: Express reverse, Boss 429 front right indicator (short front
hosts), Corvette GS 96 reverse and SC430 02 rear indicators/reverse on host 161
(only 2 rear entries).

### Pop-up head lamps

Issues #88, #122, #123. 28 Forza cars ship separate `<base>up` and `<base>down`
(or plain `<base>`) sections (27 drew both simultaneously at LOD 1; BMW M1 at
LOD 5; GTO Judge `headlightL_Cover` is single-state):

- `ACU_NSX_97`, `BMW_M1_81`, `CHE_CamaroZ28_69`, `CHE_CorvetteGrandSport_96`,
  `CHE_CorvetteZ06_02`, `CHE_CorvetteZR1_70`, `DET_Pantera_71`,
  `DOD_ChargerDaytona_69`, `FER_355Berlinetta_94`, `FER_512TR_91`,
  `HON_NSXR_92`, `JAG_XJ220_93`, `LAM_Countach_88`, `LAN_Stratos_74`,
  `LOT_ElanSprint_72`, `LOT_Esprit_02`, `LOT_EspritTurbo_80`, `MAZ_RX7_90`,
  `MAZ_RX7SpiritR_02`, `MIT_Starion_88`, `MRC_CougarEliminator_70`,
  `PON_TransAm_02`, `PON_TransAmGTA_87`, `TOY_2000GT_69`,
  `TOY_CelicaSupra_84`, `TOY_MR2GT_95`, `TOY_MR2SC_89`, `TOY_Supra20GT_92`.

**Vanilla DSF (confirmed-static & confirmed-runtime):** Vanilla pop-up cars use
chassis variants (`upvh.md`): Countach (210), Diablo (211) and Jalpa (213) have
role `0x100` (part 0, raised: 308/164/270 more nose tris) and `0x101` (part 1,
flat paint lids: 24/48/88 tris); Stratos (217) has `0x100..0x103` (lamps up/down
× centre pod). Other `0x1xx` pairs are taxi signs (268, 272, 282), roofs and
spoilers; `0x5xx` are convertible roofs. In game (`-Views 'nose,nose+lit,nose+night'`,
#123), Countach and Jalpa draw part 0 raised regardless of lamp state — DSF has
no lamp-driven geometry switch (the 13 UPVH animation blobs are spoilers and
the tow truck).

**Fix (`forza2dsf.raised_lamp` in `vanilla_sections`):** Drops `<base>up`
whenever `<base>down` or `<base>` exists, leaving lowered lids flush in all
views (confirmed-runtime on RX-7 FC, NSX, Countach, Cougar Eliminator,
Stratos; 28 -> 0 cars drawing both states).

#### Production pop-up / hidden headlamp animation (#122, FH1 16/16)

Across the 721-car roster, 47 cars are pop-up/hidden headlamp candidates:
**16 FH1 animated cars** (GR2 `CarAnimationEvents.xml` + `headlight` race
clips) and **31 FM4 mesh-only cars** (`<base>up`/`<base>down` geometry without
GR2 clips).

**`Driver.exe` 1.04 runtime mechanism (confirmed-static):**

- `0087D540` runs on every active vehicle (both player and AI/traffic via
  `00889021`) whenever `word ptr [upvh_hdr + 0x2E] > 0` (`0087D693`). At
  `0087D7F3` it calls `0087B920` (beacon/siren update).
- `008E7AD0` stores the live vehicle light mask at `[vehicle + 0x12E0] + 0x220`
  (bit 0 = `Headlights`).
- Stock dispatchers ignore unknown 16-bit animation descriptor `kind` values:
  `00876C70` checks `kind in {0, 1}`, `0087D310` checks `kind == 2`, and
  `0088EF54..0088EFA4` checks `kind == 4`. Private descriptor kind `0x4C48`
  (`"HL"`) is therefore inert without the ASI and never collides with stock
  active aero or beacon/tow animations.
- `00876F20(vehicle, kind, dir)` lazily allocates the 32-slot hinge animation
  state pool at `vehicle + 0xC08` (`00888900`/`0087E900`), walks hinges via
  `vehicle + 0xAD0`, and triggers matching descriptors. Each 120 Hz step
  (`00899E50`) updates `state[+0x84]` (`1` at identity / closed, `0` when
  displaced, checked by `0058E680` at `0089A7EC`), while `00899D10` reverses
  mid-travel cleanly when `dir != 0` and `0089A850` resets `state[+0x84] = 1,
  dir = 0` on vehicle reset (`00879060`/`008851E4`).
- `008788F0..00878AAA` overrides a hinge matrix only when `body >= 0` and the
  rigid body state byte at `bodies[body * 0x3C + 0x2C] >= 1` (dangling or
  detached); bodyless children (`body == -1`) follow their parent damage node.
- `008E84A0` breaks lights by walking the damaged record's entire subtree, so
  type-17 light leaves under bodyless children of front structure (`role 37`)
  break on front impacts and survive rear impacts.
- `008E8670` reads flare positions directly from the static `0x40`-byte UPVH
  light table (vehicle space), not from the parent hinge matrix.

**ASI hook (`tools/asi/src/mod_popup_lamps.cpp`, `[popup_lamps] enabled=1`):**

- Wraps the single `call 0x0087B920` site at `0x0087D7F3` (coexists cleanly
  with `dsf_enhanced.asi` and all other `dsfcars.asi` modules).
- Guards null pointers (`vehicle`, `[+0x12E0]` lights, `[+0x3C]` spec,
  UPVH header/records/hinges/descriptors), fast-paths vehicles with no
  `0x4C48` descriptor, avoids allocating the lazy `[+0xC08]` pool while
  Headlights are off, and skips hinges whose body (`body >= 0`) is dangling or
  detached (`state >= 1`).
- Derives per-vehicle direction directly from the live `0x4C48` hinge state
  (`state[+0x84]` and `dir`) with zero side-table allocations, so player and
  AI/traffic vehicles, mid-travel reversals, and vehicle resets work cleanly.
- Verified with real-machine-code offline tests in `tools/asi/test/offline.cpp`
  (`mod_popup_lamps_selftest`, 9 scenarios, 0 failures).

**Converter (`active_aero.py`, `damage/independent.py`, `damage/plan.py`, `lights.py`):**

- `active_aero.popup_stage` / `popup_groups` reads `<Part Name="headlight">`
  from `CarAnimationEvents.xml` (`Headlight >= 0.1` open / `Headlight <= 0.9`
  close), samples Forza's GR2 bone chain onto 120 Hz ticks
  (`round(duration * 120)`), writes exact identity `(0,0,0)` at `t = 0` so
  `0089A7EC` sets `state[+0x84] = 1` on close, encodes arbitrary 3D rotations
  via Shepperd's SO(3) log (`rodrigues_matrix`), and clamps closing clip end
  times that exceed GR2 duration (`MAZ_RX7_97`: `3.33 > 3.266667 s`).
- `independent.allocate` mounts each moving pod/cover as a bodyless child
  (`type 1, role 0, body -1, collision -1, vmask 0xFFFF`) under front
  structure (`role 37`, verified unique, `vmask == 0xFFFF`, `body >= 0`,
  active ancestor chain, present in `full_field.by_pair`), leaving `role 37`
  unreserved for stationary nose geometry. This keeps fixed lens covers
  (`FER_F40_87`, `LAM_MiuraP400_67`, `DOD_ChargerRT_69`, `PON_GTOJudge_69`),
  nested lamps (`LAN_Stratos_74`), chassis (`LOT_ElanSprint_72`, `MAZ_Miata_94`,
  `TOY_Sprinter_85`), and bonnets (`MAZ_RX7_97`, `BMW_M1_81`,
  `MAZ_Miata_94`) cleanly independent, avoids variant disappearance on vanilla
  pop-up hosts (`210`, `211`, `217`), and preserves all existing hinge indices
  (`tree.encode(preserve_indices=True)`).
- `plan.py:patch_upvh` unbinds fixed host spoilers (`_unbind_fixed_spoiler`)
  after `independent.finish`, so fixed-wing pop-up cars on spoiler-tracked
  hosts (`FER_F40_87` on host `225`) retain active pop-up tracks while keeping
  their fixed wing inert.
- `lights.py:LampPlan` separates moving pop-up headlamp sections from nearby
  stationary bumper/body lamps during clustering, keeps moving-pod headlamps on
  type `0x01` (never `0x1D` daytime running) so closed pods do not glow or
  show floating flares when headlights are off, and writes their exact
  open-pose position to `table_position` while keeping rest-pose `position`
  for `bind_native_optics`. Fixed bulbs behind moving covers
  (`CHE_CamaroSS_69`, `DOD_ChargerRT_69`, `PON_GTOJudge_69`) stay untouched.

**Offline 16/16 FH1 roster verification:**

All 16 of 16 FH1 animated pop-up cars pass `all_groups`, `validate_groups`,
`independent.allocate`, and float32 round-trip checks (max slots 28/32 before
calipers, 29/32 with calipers; max hinges 22/32; exact `0.0000 mm` rest
identity at `t = 0`; `<= 0.0001 mm` vertex error vs GR2 across all 120 Hz
ticks `t > 0` and `0.0000 mm` at open endpoint on all 16/16 cars; all 13
moving-pod cars receive `0x01` with `37.5..183.7 mm` open-pose table shifts;
all 3 moving-cover cars leave fixed bulbs untouched):

| Car | Host | Type | Slots | Hinges | Open err (mm) | Max tick err (mm) | Light open shift (mm) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| `BMW_M1_81` | 205 | moving pod | 21 | 20 | 0.0000 | 0.0000 | 116.0 |
| `CHE_CamaroSS_69` | 146 | moving cover | 28 | 20 | 0.0000 | 0.0000 | fixed bulbs |
| `CHE_CorvetteStingray_67` | 161 | moving pod | 21 | 16 | 0.0000 | 0.0001 | 37.5 |
| `DOD_ChargerRT_69` | 175 | moving cover | 26 | 20 | 0.0000 | 0.0000 | fixed bulbs |
| `FER_355Challenge_95` | 125 | moving pod | 23 | 20 | 0.0000 | 0.0000 | 114.5 |
| `FER_F40_87` | 225 | moving pod | 25 | 22 | 0.0000 | 0.0000 | 115.5 |
| `FER_GTO_84` | 125 | moving pod | 23 | 20 | 0.0000 | 0.0000 | 139.0 |
| `LAM_Countach_88` | 210 | moving pod | 28 | 20 | 0.0000 | 0.0000 | 117.6 |
| `LAM_DiabloSV_97` | 211 | moving pod | 24 | 18 | 0.0000 | 0.0000 | 155.3 |
| `LAM_MiuraP400_67` | 215 | moving pod | 20 | 16 | 0.0000 | 0.0000 | 40.2 |
| `LAN_Stratos_74` | 217 | moving pod | 24 | 17 | 0.0000 | 0.0000 | 183.7 |
| `LOT_ElanSprint_72` | 129 | moving pod | 18 | 18 | 0.0000 | 0.0000 | 126.1 |
| `MAZ_Miata_94` | 126 | moving pod | 14 | 15 | 0.0000 | 0.0000 | 124.9 |
| `MAZ_RX7_97` | 278 | moving pod | 24 | 22 | 0.0000 | 0.0000 | 135.8 |
| `PON_GTOJudge_69` | 233 | moving cover | 25 | 21 | 0.0000 | 0.0000 | fixed bulbs |
| `TOY_Sprinter_85` | 129 | moving pod | 18 | 18 | 0.0000 | 0.0000 | 125.9 |

**FM4 31 mesh-only candidates (open for follow-up in #122):**

Offline geometry comparison of `<base>down` vs `<base>up` across all 31 FM4
mesh-only cars confirms they cannot be cleanly driven by a single rigid UPVH
hinge: none ship a GR2 clip or opening duration; 20 of 31 have different closed
vs open vertex/triangle topology even at LOD 1 (e.g. `ACU_NSX_97`, `DET_Pantera_71`,
`FER_512TR_91`, `LOT_Esprit_02`, `MAZ_RX7SpiritR_02`, `MIT_Starion_88`,
`MRC_CougarEliminator_70`, `TOY_MR2GT_95`); and while 11 of 31 share LOD 1
topology within `0.005..0.167 mm` rigid fit, several diverge in topology at
LODs 2–5 (e.g. `PON_FieroGT_88` LOD 5: 2 closed tris vs 24 open tris). Driving
those 31 FM4 cars cleanly requires a mesh/surface visibility swap (two rigid
states toggled by Headlights bit 0) rather than rigid hinge interpolation.

**Verification (confirmed-runtime):**

- **Offline `render_compare diff`** (`out/rc/popup-122`, 7 cars: `MAZ_RX7_97`,
  `BMW_M1_81`, `LAM_Countach_88`, `CHE_CamaroSS_69`, `FER_F40_87`,
  `MAZ_Miata_94`, plus active-aero control `POR_997Turbo_07`): **0 drawn
  differently, 7 alike** at rest (`t = 0`), confirming zero unintended rest-pose
  geometry, material, or active-aero regressions.
- **Paired headless VM Series 1 (`nose,nose+lit,nose+night`, IDs `1..6`):**
  `vm1-20261221-163800` (`before`) vs `vm1-20261221-164204` (`after`),
  `crashed=False`, `dsfcars.log` confirmed `popup_lamps: active for UPVH
  animation kind 0x4C48` alongside `dsf_enhanced.asi`. All 6 cars sit flush
  shut in `nose`, pop up / slide open cleanly and glow in `nose+lit` (with
  `CHE_CamaroSS_69` fixed bulbs revealed behind retracted RS covers and
  `FER_F40_87` fixed lower glass stationary), and stow back flush shut when
  headlights turn off in `nose+night` with zero floating flares.
- **Headless VM Series 2 (`-Damage -DamagePanels`, `nose+lit,nose+lit+hitrear,nose+lit+hitfront`, IDs `1,4,5,6`):**
  `vm1-20261221-164659`, `crashed=False`. `fullVisualDamage`,
  `forceOpenPanels`, `removeAllPanels`, `hitrear`, and `hitfront` all succeed
  with zero crashes; bonnets open/detach cleanly without pulling pop-up pods
  (`MAZ_RX7_97`, `MAZ_Miata_94`, `FER_F40_87`), and front hits shatter/break
  front lamps cleanly.

### Lamp glass

Issues #89, #93, #141, #145, #158, #160, #163, #164, #173, #174, #175, #176,
#189, #190, #218, #223, #229, #247, #250, #284, #300, #313, #340, #369, #379,
#385, #389, #403, #416, #418.

#### Forza race shaders (confirmed-static: `shaders_v16.fxobj`, `CustomCarShaders.xml`, `Normal.xml`, `default.xex`)

Full shader trace in `forza-lenses-re.md` (#369, #379):

- All 145 custom techniques in `CustomCarShaders.xml` (`detail_glass_*`,
  `lights_glass`, ...) are `uiload="true" inraceload="false"`; races run
  `shaders_v16.fxobj`.
- **Plain `glass` / `window` (`0x8df3c`, `0x8eb40`):** Samples no texture (only
  env + damage glass). Colour = `GlassColor` (default 0) + reflection; opacity
  = `min(max(GlassColor.w, Fresnel), GlassMaxOpacity)`. Blends `SRCALPHA,
  INVSRCALPHA` on Forza's sqrt output, keeping `(1 - a)^2` of behind (26%
  head-on at shared `GlassColor.w = 0.3`).
- **`detail_glass_*` (UI `0x2d44`, race decoded in `forza-lenses-re.md`):**
  Multiplicative filter over behind in square light space — `L + GlassColor`
  (clear/amber, `GlassColor` sRGB->linear) or red remap
  `DarkValues + (LightValues - DarkValues) × L.r` (UI pass:
  `sqrt(DarkValues + (LightValues - DarkValues) × red^2)`), plus faint
  reflection. Reads no alpha, has no own colour, does not glow.
- **`lights_glass` (`0xd0894`, `0xd11cc`, `0xd71ac`):** Reads Lights atlas:
  `texel × GlassColor × (PaintScale × diffuse + AmbientColor)` + reflection;
  opacity `min(max(texel_a, GlassColor.w), GlassMaxOpacity)`, passing
  `(1 - a)^2` of lamp glow (roster p10/50/90: `0.7% / 3.8% / 20%`).
- **`lights_gls_*` (`0xb800c`, `0xd1bf4..0xd6684`):** Literal `c254.y`/`c255.y`
  = 1 -> opacity = `GlassMaxOpacity` (229 car overrides, 0.8 on 182), texel
  alpha = glow mask (`lights_gls_noemit` = lamp glass without glow).
- **Shared defaults (`Normal.xml`):**

| Technique family | `GlassColor` | `GlassMaxOpacity` | `PaintScale` | Car overrides |
| --- | --- | ---: | ---: | --- |
| `lights_glass` | `(0.5, 0.5, 0.5, 0)` | `1.0` | — | 86 `GlassMaxOpacity` (`0.5..0.95`) |
| `lights_gls_*` | `(1, 1, 1, 1)` | `1.0` | `0.7` | 229 `GlassMaxOpacity` (`0.8` on 182) |
| `detail_glass_red` | `(0.25, 0, 0, 0)` | `0.7` | `0.2` | `DarkValues`/`LightValues` (defaults 0/1) |
| `detail_glass_clear` | `(0.2, 0.2, 0.2, 0.6)` | `0.7` | `0.2` | per-car `GlassColor` |
| `detail_glass_amber` | `(0, 0, 0, 0.8)` | `0.7` | `0.2` | per-car `GlassColor` |

- **Malformed `ShaderSettings.xml` (lenient parse):** 30 of 503 cars have
  malformed XML (25 Latin-1 NBSPs, 1 stray byte on Viper ACR-X 12, 3 mismatched
  closing tags on Mini 65 / GTO 84 / SRT Viper 13, 1 post-root block on Viper
  GTS-R #126). `lenses.glass_settings` now uses
  `forza_materials.parse_shader_settings` (#58)'s lenient token stack,
  recovering lens/cover settings on 13 cars (F50, F50 GT, Diablo SV, F1 GT,
  GTO 84, 8C, F430 Scuderia, LP570, SRT Viper 13, RS4 06, 250 GTO, IS F, Ultima
  GTR; post-root Viper block unread, #416).

#### Baking, covers, tiling and filtering rules (`lenses.py`, `dsf_materials.py`)

- **Multiplicative lens bake (#93, #300, #340, #385):** Every `detail_glass_*`
  texel casts a ray into the car and becomes `behind × sqrt(filter)` (`lens_filter`
  linear `L + GlassColor` or red remap), glowing with `behind_glow × filter`
  (strongest channel). Flat lenses are baked like any other (restoring 238 flat
  lenses on 85 cars, fixing Commodore VE red trim under glass #340 and pink/grey
  lenses on M5 E39/F50/X6 M; 499 cars baked, 42 M texels; confirmed-runtime;
  `render_compare` Forza reference updated to match #313).
- **Filtered per-texel rays & axis fallback (#190, #218, #403):** Casts 1 ray
  per lens texel (block-stepped only past `FINE_RAYS_PER_LENS = 20,000`),
  reading Lights surfaces via mipmap trilinear `_fetch` at lens texel density
  (492/533 cars were undersampled at >=2 behind-texels/ray on master — p50 40%,
  p90 98.5% of texels; fixes starburst/scramble on Commodore #88, E46 M3, M3
  GTR, DS3; confirmed-runtime; bake time 2.9–3.6 s vs 1.9–2.1 s; `lens_glow`
  keeps coarse blocks for speed). Rays missing a lamp along the normal retry
  along the car's axis (`_axis_fallback`) for front and rear lenses facing out
  the car's end (`AXIS_MIN_FACING = 0.25`: 51,082 rays on 207 cars front,
  37,032 rays on 328 cars rear; side markers/domes keep normal rays).
- **Scrambled swatch lenses (#141, #164, #250):** A lens with coarse (>6 mm)
  texels shared across points >3 cm apart (`_scrambled`) is dropped and its
  filter applied to the lamp behind (`_tint_behind`) when >=50% rays meet a lamp
  (any ray for clear swatches, #250: Venom GT lexan, TSX, SX4, Fox, MP4-12C
  wing; coloured: X5 M, Spark, Forte Koup, Ultima GTR, Volvo 242, Scirocco).
  Partly scrambled lenses left: Viper CC left head (343/1000 texels), Scirocco
  R tails (39/1400) (#229).
- **Plain glass & textured covers (#160, #163, #164, #190, #247, #284, #379, #389):**
  Plain `glass` over lamps stays DSF window glass (~52% opaque, passes ~50%
  glow, closest to Forza's 26%; superseding #160/#247/#284 `clear_cover`;
  134/148 vanilla vehicles also place window glass over front lamps).
  `lights_glass` covers over lamps (129 cars, 304 subs; incl. DMC-12 red grid
  `is_lens` — 6 of 40 testdrive cars: M3 E30, Silvia, 300C, M5 E28, 205 T16,
  DMC-12) bake at Forza opacity passing `(1 - opacity)^2` of behind glow;
  `lights_gls_*` (`lights_gls_noemit` included) with cap <1 (44 cars, 222 subs)
  bakes at cap. Second-skin covers sharing >=90% lens texels (`COVER_ON_LENS`,
  23 cars, 37 subs incl. Panoz Esperante, GTI VR6, Yellowbird, 500 Abarth) drop
  via `_drop_lens_skins` (#190). Front selective-yellow amber lenses (hue >=45
  within 0.15 m of a head lamp, e.g. Panoz #51) light as head lamps (#160).
- **Clear covers & rear reflectors placement (#174, #223):** `_place_clear`
  matches rear reflectors to lamps inside their convex hull (<=0.35 m), and
  clear lenses/covers to lamps directly behind (<=0.35 m) -> same section ->
  overlapping hull -> unlit (front reflector bowls inside a lamp unit count
  behind a lens while staying unlit themselves). Roster (565 cars, LOD 1):

| Clear-part category (#223) | Master (lit / unlit tris) | After (lit / unlit tris) | Notes |
| --- | ---: | ---: | --- |
| Covers baked as lenses | 32,258 / 136 | 31,830 / 564 | GTI VR6 & RS2 bumper fogs now unlit |
| Clear lenses | 181,263 / 4,395 | 179,850 / 5,808 | 43 unlit lenses dropped |
| Reflectors (front always unlit) | 231,160 / 223,975 | 228,525 / 226,610 | 83 unlit rear retro-reflectors dropped |

  906 subsections on 334 cars also moved to the lamp directly behind them
  rather than the nearest centroid (confirmed-runtime on GTI VR6).

- **Tiling & drifted coarse-LOD lamp parts (#160, #163, #190, #218, #229):**
  `unwrap_tiles` wraps per triangle into tile 0 when <=25% (`TILE_CROSS_SHARE`)
  of UV area crosses tile edges, or whenever finer LODs lie inside one tile
  (`_finer_in_a_tile`, fixing 9 drifted coarse-LOD subs on 7 cars — Viper
  SRT-10 03, F50 LOD 3 bumper lamps, Mazda 2 / B09, Mazdaspeed3 10, Nissan 510;
  `TileWrapped.drifted` excluded from lens shared-texel checks so F50 LOD-1
  tails stay baked). Multi-tile bands map to 1 column (`_streak_value`: Shelby
  GT500 13, 7 subs); rest take `_tiling_swatch` (68 -> 9 -> 0 subs across
  LODs 1/3/5).
- **Rebuilt-section material preservation (#158, #173, #175):** `Texturing.planned`
  retains `plan()`'s resolved material across plates/`split_exposed` section
  rebuilds for all families:
  - Lights (#175, 49 cars): 23 cars' LOD-1 lamp glass restored from window
    glass to baked lens (2,200 tris), 11 cars' lamp swatches restored from trim
    to Lights (1,549 tris, incl. Mustang GT 05 bowls; confirmed-runtime).
  - Trims (#173, 566 cars): 371 cars' LOD-1 trims restored to #143 gloss
    (150,707 tris: `plastic2` 55,811, `rubber_trim` 33,021, `misc` 30,575,
    `matte_colors` 27,369) and 99 cars to Chassis cells (4,617 tris); #176
    tracks #143's broad-lobe cream splitter on flat panels.
- **Coloured lenses tint head-lamp glow (#416):** `lenses.bake` records per-texel
  filters; `tint_heads` (`glow_colour`) picks the `LAMP_COLOUR` entry nearest
  in hue to `colour × glow_weighted_mean_filter` (`b2 = 11` `(1, 0.916, 0.0002)`,
  `b2 = 10` `(1, 0.640, 0.0005)`). Changes 18 head lamps on 8 race cars:

| Target `b2` | Cars (18 lamps) |
| --- | --- |
| `11` (yellow) | Both Dodge Viper GTS-Rs (#126, #91: 4 lamps each) |
| `10` (warm yellow) | Corvette C5-R 04, C6-R 06, Saleen S7 #2, Esperante #51, M3 GT2 #79 right |
| `4` (amber) | Toyota MR2 GT (1 lamp) |

  Open in #416: multi-cluster day-lit area (85/522 ports have >=2 clusters/side;
  Viper 1,631 cm² vs median 372), Viper bumper squares routed to amber curve,
  coarse lens texels over finer projectors (272 pieces on 82 cars; needs
  dedicated fine atlas copy like #418).

### Rear lamp glow, lamp model and per-type measurements

Issues #286, #290, #372, #389, #391, #404, #422, #425–#427.

**Game lamp model in tools (#372, from `lights-re.md`):** `lights.TYPE_SCALE`,
`LAMP_COLOUR`, `RUNNING_LEVEL`, `VEH_COLOUR_BOOST` (`5`) and `lamp_level` drive
`car_render.dsf_lamp_rgb`, using ClearDay's 3D LUT (`SfxMisc.fchunk`), DSF
glass at 52% sRGB-blue opacity, and glare limit `4.3` (vanilla front p90).
Validated against dumped frames of vanilla 130/241/266 (brightest 1% median
×1.11, screen median 5/255). Harness `darkLighting` switched to LastChapter's
`moods.lua` table (`vehColourBoost = 5`).

**Rear lamps ranked per planned lamp (#290, #391, #404):** Replacing the
pre-plan `tail_glow`, `lenses.rear_lamp_glow` (`Binding.set_rear_lamps`, median
0.56 s/car incremental DXT re-encode) ranks each planned rear red lamp (`0x18`,
`0x02`, `0x19`/`0x1A`) onto `TAIL_RED_ALPHA` over its straight-behind visible
pool using `_detail`, keeping bottom 40% (`TAIL_DARK`, heuristic for ~2.5×
vanilla area) dark, with **no floor at converted alpha** (#404: the old floor
raised >10% of samples on 519 cars and white FH1 `lights_gls_*` texels on 135
cars like Focus RS500, pushing 45 -> 3 cars above vanilla p90). On FM4, texels
order by linear red (`BrakeColor × L`) with reflectors last (`fm4_order`).

Results (render_compare game model, daylight, 142 vanilla vs 76 ports: 16 usual
+ 60 random, p95 glow):

| Type / mode | Vanilla p10 / 50 / 90 (n) | Before #391: med, <p10 / >p90 | After #391: med, <p10 / >p90 |
| --- | --- | --- | --- |
| `0x1D` head (running) | 1.10 / 1.85 / 2.32 (21) | 1.46, 16 / 9 | unchanged (16-car set 0.82/1.75/2.48) |
| `0x03` white front (running) | 1.51 / 3.53 / 4.79 (66) | 2.20, 1 / 0 (7 cars) | unchanged |
| `0x18` tail (running) | 0.13 / 0.24 / 0.47 (56) | 0.19, 15 / 1 | 0.23, 3 / 1 |
| `0x18` tail (braking) | 0.64 / 1.19 / 2.34 (56) | 0.96, 15 / 1 | 1.16, 3 / 1 |
| `0x02` high stop (braking) | 0.32 / 0.80 / 2.17 (86) | 0.92, 4 / 5 | 1.11, 0 / 6 |
| `0x19`/`0x1A` (braking) | 0.36 / 1.19 / 2.66 (40) | 1.13, 0 / 0 (3 cars) | unchanged |

Confirmed-runtime (#290, #403/#425/#426/#427). `0x18` tails are kept over
`0x03` because FH1's `SwitchOnLights` is ~0 by day. Per-type alpha curves were
not needed (white types share one vanilla distribution); replacing fitted
rankings (`DAY_HEAD_ALPHA`, `TAIL_RED_ALPHA`, `TAIL_DARK`) and decoding white
`lights_gls_*` red tails (RS500) waits on #404 / #422 (`wip/tail-glow-mask`).

### Centre lamps and the high stop lamp

Issues #405, #430, #512, #515, #558 (confirmed-static against 150 vanilla
vehicles' 2,921 lamp pieces and 2,179 light-table entries).

- **Centre lamp (replaces `CENTRE_X = 0.3 m`):** A connected piece (`_pieces`)
  that straddles `x = 0` is a centre lamp unless its `|x|` reaches the inner
  edge of the same-colour side lamps at its end (full-width bars split L/R like
  vanilla's 2009 Challenger). In vanilla, 75 red `0x02`, 1 red fog and 10
  reverse lamps straddle `x = 0`, while 0 of 415 `0x18`/`0x03` tails do; pairs
  near `x = 0` that don't cross it (Buggy_Boxy `0.09..0.21`) stay L/R. Fixed
  Viper GTS-R #126 rear emblem and 15 cars gaining `0x02` high stop lamps (#405).
- **Centre entry (replaces `ENTRY_CENTRE_X = 0.15 m`):** A host entry is centre
  when no other entry sits nearer its mirror image (`x -> -x`) than itself
  (vanilla centre entries sit at `|x| <= 0.002 m`, mirrored pairs from `0.05 m`
  out).
- **High stop lamp (FH1 derived; FM4 `TODO(fit, #512)`):**
  - *FH1:* `tail_light` (`BrakeColor × brake`) and `lights_gls_tail_light` (+
    red lens pieces whose lamps behind are all brake-only) are `0x02` stop
    lamps, while `taillightst`/`taillight2S`/`l/rindtailside` light while
    running (`FH1_BRAKE_ONLY`, #422 item 3). Clear parts are placed *before* the
    stop/tail split (`_placed_before_split`, #558), fixing 23 FH1 cars where
    moving centres pulled clear reverse/indicator parts onto tail clusters.
  - *FM4:* Every tail uses `tail_light` (`BrakeColor × brakeReverseAmount.x × L`)
    so Forza data cannot distinguish running vs stop; `HIGH_BRAKE_RISE = 8 cm`
    stays marked `TODO(fit, #512)`.
- **`CLUSTER_GAP` (0.2 m, unknown, kept #515):** Neither vanilla piece gaps
  (touching pairs <1 mm vs single-entry gaps >0.3 m) nor Forza single-link
  merge distances (flat 62–70 edges per 2.5 cm bin across `0.15..0.35 m`) define
  a threshold. The [structural survey](#can-mesh-boundaries-define-a-lamp)
  below also leaves the fit in place.

### Can mesh boundaries define a lamp?

**#515, confirmed-static, converter `a206d4a0`.** No tested boundary identifies
one independent DSF light. For example, the left tail of `MAZ_16_B09_10`
has one `taillightL / tail_light` subsection, **two** vertical strips
(`x = 0.662..0.687` and `0.886..0.912` m), and **96** disconnected pieces
(49 and 47). One area centroid per subsection puts the flare between the
strips (x = 0.785 m, against the two current centres at 0.675 and 0.900).
One per piece would request 96 entries on that side alone. Neither the strip
count nor the current split into two proves a general grouping rule.

#### What the gap actually separates

Run `out/515/` (local, Idle, job pool). Use `dsff lights plan` inputs on host
266 for each cached main carbin, stock body, original atlas texels, no baked
cover list or post-bake `seen` sampler. This measures the planner before a
build's lens bake and host selection. Of 722 inputs count the FH1 370Z once
in preference to FM4's, per `port_car.GAME_PREFERENCE`. That gives 175 FH1
and 546 FM4 cars. Three give no records (`CHE_2_MonteCarloSS_11`,
`FOR_1_Fusion_11`, `SUZ_1_SX4_11`).

Take the main `LampPlan._cluster` call after the brake split, before
`_place_clear`. Exclude the temporary FH1 plan in `_placed_before_split`.
Within each (function, side, end) take only its minimum LOD number.
514,508 triangles in 6,120 groups give 6,762 single-link clusters. 586 groups
on 252 cars split (FH1 268 on 105, FM4 318 on 147). A **split** below counts
one source unit spanning several clusters. A **merge** counts one cluster
containing several source units. Count distinct memberships in both directions
within each group. The last column counts cars with either discrepancy,
including cases where the total count stays the same.

| Source unit within group | Units | Split (cars) | Merged clusters (cars) | Cars differing |
| --- | ---: | ---: | ---: | ---: |
| Section | 8,088 | 123 (62) | 1,336 (483) | 506 |
| Technique (`sub.material`) | 8,291 | 498 (222) | 1,766 (558) | 589 |
| Subsection | 9,096 | 97 (48) | 1,873 (570) | 579 |
| `_pieces` (corners rounded to mm) | 17,315 | 5 (3) | 3,662 (691) | 691 |
| Exact corner | 18,149 | 5 (3) | 3,797 (702) | 702 |
| Exact edge | 18,589 | 5 (3) | 3,851 (702) | 702 |
| Exact edge within subsection | 19,259 | 5 (3) | 3,961 (703) | 703 |

Section name and section object gave identical partitions, as did
section × technique and subsection. For connectivity take the transitive
closure of sharing a placed corner or an unordered pair of corners. Of
1,727 groups with several sections, 1,244 form one cluster, 380 split exactly
on section boundaries and 103 split differently. In 751 clusters the only
sections are `glassLTL` and `taillightL` or their right counterparts. On the
FH1 370Z the left one includes 166 red lens triangles over 48 `taillight2S`
triangles. The lens filters the lamp (`forza-lenses-re.md`, section 2).

- 178 of 550 front indicator groups split. On `AUD_R8GT_11` the same
  `indicator_left` drives `mirrorL` and `headlightL` (FH1
  `dynamicLightsAmount.z`). Mirror sections occur in 39 front indicator groups,
  34 with multiple clusters. On `FER_250GTO_64` one `body / indicator_left`
  subsection contains both front clusters on the left (24 and 36 triangles).
  Its rear indicator in that subsection shares a cluster with `glassLTL`.
  All 119 groups containing `winga` or `winge` are rear stops or tails.
- 191 of 1,435 head groups split, 160 of 1,464 rear tail groups and just
  two of 156 fog groups (both front sides of `LAM_Countach_88`, `body / fogred`
  and `bumperFa / fogwhite`). On `KEN_T440_12` one `taillightR / slorange`
  subsection includes eight left rear markers in two rows at y = 0.284
  and 2.649 m. There is no separate roof section for them.
- All five split pieces share exact edges across the split. One is
  `FOR_FocusRS500_10`'s LOD 3 left `glassLTL / white_brake` (14 + 25
  triangles), three are `MAZ_Furai_08`'s LOD 5 centre `bumperFa / head_light`
  and one is `MER_E63AMG_10`'s LOD 1 centre `glassR / tail_light` (two
  triangles per half). Centre distance depends on tessellation. On the
  Focus, triangles 0 and 19 share an edge but their centres are 228 mm apart.

#### From clusters to entries

`_cluster` measures each cluster then assigns **all** triangles to the nearest
centroid. Even on the finest LOD this moves 52 triangles (`DOD_ChargerSRT8_12`
46, `MIT_GTO_97` 6). The split counts then become 129 sections, 103 subsections
and 11 pieces. After `assign` on 266, counting distinct non-null IDs within
each group, only 76 sections, 63 subsections and 6 pieces span several IDs.
186 of the 586 split groups share one ID. Across cars 6,386 entries are used,
4,511 of flare-capable types. The two R8 left indicators share ID 10 at the
headlamp (z = 2.127 m), with no second flare at the mirror (0.835 m).
Replaying 12 inputs including both 370Zs and reading back `patch_upvh` matched
each owning lamp's position, direction and flags. Shared IDs still allow
separate glow bakes (`rear_tail_lamp` and `front_head_lamp` key by plan lamp).

DSF creates one object per type-17 record (`0x8E82B0`, 32 objects). Its parent
controls breakage (`0x8E84A0`). Semantic 9 bytes 0–1 bind geometry to a panel,
byte 2 selects the light colour and broken bit by ID + 1 (GPCH 130, 32
colours including zero). Vanilla uses 0–27 entries. The #515 baseline kept the
host table fixed. The Kenworth's 46 clusters share 15 entries on host 266.
One request per `_pieces` component would exceed 31 on 125 cars before sharing.
The vehicle slot limits in `spool-limits.md` count vehicles. The 128
sprite budget in `draw-distance.md` section 4 is per frame. A lit, eligible,
camera-facing entry can emit one sprite at distance (`0x8E65D0`, `0x8E8670`,
`0x8E68E0`), regardless of how many pieces carry its byte.

Check the 150 vanilla full entries, part 0 mask 4, triangles agreeing on
semantic 9 bytes 0–2, resolving nonzero light bytes to non-siren types
(`0x01..08, 0x0C, 0x12, 0x14..1D`). Group by identical flags and
`entry_places`. Of 1,963 represented IDs, 20 span two panel pairs and 331
span multiple `_pieces`. Conversely 39 pairs on 19 cars have the same parent
record and panel pair within a group. **14 exact-edge components on seven
cars carry two IDs**. Spool 266's left `0x18060000` tails share an edge,
panel (0, 0) and parent record 2 (role 38), with separate flare positions at
x = 0.757 and 0.521 m (IDs 0 and 1). Spool 231's left tail of the same flags
uses ID 2 on five `_pieces` components (six by exact edges). Thus even one
entry per connected region of a panel would contradict vanilla in both directions.

Keep `TODO(fit, #515)`. A useful next check is whether Forza stores emitter
positions or housing membership outside the decoded draw sections. Test any
candidate against the two Mazda strips, the Ferrari repeaters and the 370Z
lens/bulb pair before using it. Shader state alone identifies what switches
together without locating individual emitters.

### Native v4 ground-truth lamp planning (Stage 3)

**Confirmed-static (723-car offline survey across 99 real assigned hosts: 175 FH1, 548 FM4;
0 errors, `max T = 9 < 16`) & confirmed-runtime (paired headless VM `-Lights -Palette 0`
runs `vm1-20261219-164356`/`vm1-20261219-165333` for `NIS_GTR_12`, `FOR_FocusZX4_05`,
`DOD_StealthTurbo_96`, `FOR_MustangGT_05` and `vm1-20261219-170907`/`vm1-20261219-171859`
for `FER_F50_95`, `CHE_CorvetteStingray_67`, `FOR_RS200Evolution_87`, `PEU_207RC_07`).** With native v4 GPU shaders (`FORZA_LensMultiply`,
`FORZA_LampCover`, `FORZA_LampGlass`, `FORZA_LampBacking`) rendering all optical layers,
`LampPlan.build(..., native_optics=True)` uses Forza's decoded emitting techniques
(`research/forza-lenses-re.md` §2, `forza_render._FH1_*` / `_FM4_GLOW`) as ground truth:

- **Passive optical layers never create emitting lamps or `fallback_lenses` (#563, #275):**
  `detail_glass_*`, `lights_glass`, `glass`, `lights_gls_noemit`, `textured_reflector`,
  and `reflector` do not emit in Forza's shaders. Skipping them in `_build_native_plan`
  drops `plan.fallback_lenses` from `44` cars (`133` subsections) to `0`, stops red lenses
  over FH1 `fogred` from taking `0x18` running tail slots (`5` cars -> `0`: `NIS_GTR_12`,
  `cad_ctsvcoupe_11`, `fer_f142_10`, `FER_F151_11`, `NIS_SkylineGTRVSpecII_02`, #563),
  stops front `detail_glass_amber` over `head_light` from reverting to opaque `Lights` and
  occluding headlamps (`DOD_StealthTurbo_96`, `FOR_MustangGT_05`, #275), keeps cover-only
  blanked headlamps native (`MIT_HKS_06`), and drops passive stolen host slots from `612`
  across `240` cars to `0` (`26` slots remain strictly on the `13` genuine bare-headlight
  FM4 cars). Passive layers receive broken-lamp shatter `s9.byte2` exclusively via
  `bind_native_optics()` (`optics_tri_lamp`), separated from emitting `tri_lamp`
  (`emit_light_map`) so `plan_backing_specs` never mistakes shatter bindings for glow.
- **FH1 emitting techniques as ground truth:**
  - `linred` / `rinred` emit `IndicatorRedLightColor * indicator_l/r` -> `INDICATOR`
    (`0x04`/`0x05`, colour `RED`), fixing all `6` FH1 cars (`AST_V12Zagato_12`,
    `BMW_Z4sDrive28i_12`, `FER_250GT_60`, `FOR_GT40_66`, `SHE_CobraDaytona_65`,
    `TOY_RAV4Sport_04`) where they previously became `TAIL (0x18)`.
  - `slinlorange` / `slinrorange` emit `SideLightsOrangeColor * sidelight * (0.5 + 0.5 * ind)`
    -> `DRL_IND` (`0x14`/`0x15`, `AMBER`), restoring running sidelight glow on all `32` FH1 cars.
  - `fullbeam` has no DSF high-beam state (passive `0` glow in `lamp_shaders.py`) and is
    skipped on all `66` FH1 cars; FH1 `head_light`/`head_light2` has no shader glow when an
    FH1 head emitter (`oldhead`/`hidhead`/`xenonhead`/`lights_gls_*head`) exists (`17/17`
    cars) and is skipped. `fogred` (`41` cars) and `fogwhite` (`40` cars) remain `FOG (0x0C)`.
- **No legacy `r.seen == "red"` stripping of real emitters:** Under `native_optics=True`,
  real Forza emitters keep their decoded function (`78` cars / `159` wrong-function emitter
  subsections -> `0`), restoring `reverse_light` on `PEU_207RC_07`, `PEU_207Super2000_07`,
  `BMW_Z8_00`, `NIS_Versa_09`, etc., and amber indicators on `AUD_TTRS_10`, `BMW_M6_13`, etc.
- **Per-LOD FM4 bare-headlight promotion:** `_promote_fm4_bare_heads` promotes front
  reflectors (`headlightL/R` and `_bare_head_units`, including `detail_glass_clear` covers)
  only on FM4 LODs with zero `head_light*` emitter (`13` cars, including `POR_16_RSSpyder_08`
  LOD 1 and `MER_CLKGTR_98`), and `plan_backing_specs` evaluates `has_head_tech` per LOD.
- **`BRAKE_IND` priority and two-tier `_pair_entry`:** Raising `PRIORITY[BRAKE_IND]` to `3`,
  splitting `same_partner` from degraded `fallback_partner`, generalizing Tier 1 same-end
  `SIDELESS` pairing to any side pair (`C+L` as well as `L+R`), and adding Tier 2 last-resort
  cross-end `SIDELESS` pairing drops unlit non-fog emitters across the 723-car roster from
  `8` (`7` reverse, `1` indicator) to `0` (`MAZ_Miata_94`, `BMW_2002Turbo_73`,
  `LOT_Elise_99`, `SHE_Series1_99`) and dead real emitting techniques from `6` cars (`10`
  entries) to `2` (`AUS_MiniCooperS_65` / `AUS_ShowCaseMiniCooperS_65` rear boot plate
  `oldhead`, intentionally unlit per #264).

### Generated light entries

The converter builds the table from the current LampPlan when the source
groups identify unique damage parents. This replaces the historical role
experiment in [host-free.md](host-free.md). The priority-based flare
sharing experiment in #832 remains outside the converter.

**Confirmed-static.** One object per type-17 leaf (Driver 1.04
`0x008E82B0`), one switch/colour/variant per object (`0x008E7AD0`), one
break state from its parent (`0x008E84A0`). Both GPCH 130 and the native
optics shaders read one of 32 colours by s9 byte 2, with zero reserved.
Thus the usable IDs are 0 through 30. See [the runtime trace](lights-re.md)
and `lamp_shaders.py` (`g_v4LightColours[32]`). Separate flare positions
need separate entries even when the switches agree.

**Order and ownership.** Build the DamagePlan after hub, plate and
subsection edits. Resolve every emitting triangle of each nonempty
`LampPlan.tri_lamp` group through `DamagePlan.assignment` on every source
LOD. Check the filtered chase body too, using the same subsection objects
as exterior geometry. Include that check on full-only budget probes.
Passive `optics_tri_lamp` bindings never choose a parent. Require one panel
with a single MODL-backed record. A missing damage plan or an empty
plan keeps the donor allocation. See [mixed parents](mixed-lights.md)
for ambiguous groups and overflow, and [first light records](#first-light-records)
for an empty host table.

Assign IDs before the backing, glass, cover and s9 maps. Apply the
existing car-wide daytime decision to the groups owning entries. On a
retry resolve ownership again. The material cache includes emitter and
slot bindings and holds no assigned plan. Donor patching resolves IDs
again from the current table. Stored offsets can point into animation
data after panel binding. A change to the ID set or count fails before
writing. After damage, gauge and exhaust edits, resolve
generated parents again by UID, role, transform slot and panel index.
Insert light leaves before the other children using the donor template.
Copy its vehicle-specific 16-byte tail and use both pi angles, position
w=1 and direction w=0 as on all 2,179 vanilla lights. Reindex only lights
in tree order. Check the table by ID, non-light bindings and non-light
tables including animation descriptors, keys and PDL.

**Light subtree bit, confirmed-static.** Bit 0 of the word at record
`+0x0E` equals "has a type-17 descendant". Of all 10,959 records in
150 vanilla vehicles, 753 direct parents, 228 indirect part ancestors
and 149 roots have it set. The other 9,829 records, including the light
leaves, have it clear. Zero exceptions. Compute bottom up on the final
tree, clearing it on former ancestors too. Test by scanning each
serialized subtree, and independently by walking from each leaf to the
root in the survey. Preserve every other flag bit. Driver 1.04
`0x8E82B0` and the marker walk at `0x88E310` skip a subtree on a zero
dword at +0x0C. Preserve +0x0C bit 2 and reject any edit that would
clear the only traversal bit above a marker.

**Isolated flag check, confirmed-runtime on the CTS-V.** In the #832 experiment, run ID 2
with five dark phases (off, fog, All, front hit, rear hit) on the first generated archive
(`out/writer`, SHA-256 prefix `1706fdcb1b32`) and the corrected one
(`out/marked`, `1308474c875d`). Across the entire archives only eight
bytes differ, each by bit 0 at record +0x0E (`out/bits.log`). On this
car only records 53 and 74 change, the front and rear bumper parents.
The dword at +0x0C changes from 4 to 0x10004 in front and from 0 to
0x10000 at the rear. The skip on zero in `0x8E82B0` predicts front fog
in both builds and rear fog only with the bit set. This also explains
why copying the original flags is unsafe even with correct geometry IDs.

Runs `vm1-20261220-184656` and `vm1-20261220-184902` agree. The two
small front fog points on the undamaged facing copy light in both.
Rear red strips on the player appear only in the corrected archive,
survive the front hit and go dark after the rear hit. Maximum R minus G
in each lower bumper recess in shots 01b through 05b (off, fog, All,
front, rear) was 22/26, 22/26, 21/28, 21/27, 11/12 initially and
23/27, 75/75, 75/75, 76/76, 10/12 after correction
(`out/flag-evidence.log`). This tests missing flags. The effect of
clearing a stale flag on a former ancestor remains unmeasured.

**Mixed parents (#146).** All 500 conflicting groups in the 721-car
batch span damage indices. Fourteen share a transform, which leaves
their separate damage states intact. Of the 500, 251 disagree only
across LODs and 249 within a LOD, including 38 within a section.
`NIS_GTR_12` has one front left indicator on both `bumperFa` and
`headlightL` at LOD 1. Splitting across LODs could create simultaneous
flare objects. Splitting by section would still miss some conflicts.

Considering just the currently emitted LODs plus each group's finest
measurement LOD would hide 25 conflicts and admit seven cars
(`ALF_8C_08`, `DOD_91_ViperGTSR_00`, `KOE_CCXR_09`, `LOT_EVORAS_11`,
`MIT_LancerEvoVIGSR_99`, `NIS_510_70`, `PEU_308GTI_11`). A budget retry
could then change the damage parent. Keep all source evidence.
`KEN_T440_12` has a single parent but 46 groups. One flare position
cannot represent multiple distinct positions. Its 16-entry donor plan
stays intact.

**Native covers (#831).** `g_v4CoverSlotL/R` select a byte per side and
channel, with zero disabling emission. A shared donor ID can represent
both sides. Looking up one side per byte kept only the last one.
For a same-function backing triangle, accumulate its area on the side
from its own `tri_lamp` key. The function, source masks, colour, scale
and shatter calculations stay unchanged. Equal bindings on both meshes
in `out/prod-before` and `out/prod-after` (byte numbers, L/R) were checked
from the MARPs in `out/prod-tables.log`.

| Car | Channel | Before | After |
| --- | --- | --- | --- |
| FOR_MustangBOSS429_70 (donor) | position | 0/9 | 9/9 |
| CHE_CorvetteZ06_02 and LEX_SC430_02 | tail, reverse | 0/1, 0/6 | 3/4, 6/7 |
| ALF_Montreal_70 | tail, reverse | 1/0, 2/0 | 3/4, 5/6 |

**Roster replay.** Run `uv run python tools/re/light_table_spike.py survey <batch>`
with a completed batch and cached sources. Rebuild the source LampPlan
and compare function, side, end, triangle counts, IDs and flags to the
manifest. Its placement coordinates are rounded. Resolve each donor panel
in the finished work chunk by MODL part and role because hub insertion
and UID renewal change slots and UIDs. Rewrite the hierarchy in memory.
This measures allocation and serialization, without rebuilding all meshes.

On batch `9e7c2aa0`, all 721 plans matched (`out/prod-survey.jsonl`).
The 6,067 groups include two emptied groups excluded from lights.unlit.
The 530 generated cars (44 animated) go from 7,967 donor entries to
4,079. The 187 mixed, three empty and one overflow cars retain 2,921
entries. Overall the count drops from 10,888 to 7,000, saving 559,872
bytes before alignment, with a largest single increase of 1,584.
The 68 original cars without spare entries become 564 since generated
tables have no parked entries.

- Shared IDs fall from 79 cars to 41. Unassigned fog falls from 59 groups
  on 32 cars to 32 on 19. Eleven assigned position groups change effective
  flags. No already assigned brake or reverse group changes switch.
- Compare the original z sign of each donor entry to the group's end.
  Of 15 groups using 11 opposite-end slots on seven cars, ten groups
  on five cars receive independent entries. Five remain on two cars
  (`out/prod-ends.log`). A chassis parent can legitimately carry lamps
  at either end.
- Of 120 stale light bits on 65 ports after mirror remounts, 80 are
  on 43 generated cars and 40 on 22 mixed cars. After all hierarchy
  edits, set 190 and clear 1,434 bits on 480 cars (5,828 set to 4,584).
  No missing or stale flags remain. All 18,486 original type-3 markers
  remain reachable. No original path relied on the light bit alone.

**Animation order regression.** A synthetic insertion between planning
and donor writing moved the light table 48 bytes (one descriptor and two
keys). In `out/prod-donor-tracks.log`, applying the patch first and
inserting those bytes afterwards produced exactly the same output as
inserting them first and then applying the saved plan. This covers
10,888 rows on 98 hosts for 721 donor plans, including `LEX_LFA_10`.
The integration check in `animation-merge-check/out/order-repro.py`
and `order-fixed.py` used a synthetic brake and appended track on the
149 vanilla vehicles with lights. With saved offsets all 149 passed
structural parsing and failed `panel_animation.read`. Re-resolving by
ID matched fresh plans on all 149, even with the light rows reversed.
These tests deliberately change the order of edits.

**Marker traversal.** The independent-count writer and the marker
checkpoint `2db41553` were loaded together in `out/prod-markers.py`.
Test an exhaust insertion under each of roles 38, 15 and 136 separately
on vanilla host 161 and its Corvette, Lexus and Montreal ports. Set a
stale light bit on the mount and test both donor refresh and a generated
three-light rewrite. In all 12 tests nine markers remained reachable
with unchanged payload, body, parent UID, role, model, slot and bit 2.
After clearing the light bit, 15 and 136 retain a traversal word of 4.
This tests serialization independently of choosing exhaust mounts.

**Production comparison.** Build with `port_batch build --no-store`,
the same vanilla archive, three workers, and the following cars in
order on master and the production branch. Use
`tools/re/light_table_spike.py check <archive> --id <spool>` on both.
`out/prod-check.log` found no mixed s9 triangle bytes or missing table
IDs in 48 full and exterior checks. The four unchanged work chunks
were checked by SHA-256 in `out/prod-chunks.log`. For parity repeat
with `DSFFORZA_NO_ACCEL=1`. The VM build, Python build and final
native rebuild after the animation changes match by SHA-256 on all 12
work chunks and the complete archive (prefix `8500c78a9597`).
See `out/prod-parity.log` and `out/prod-final-parity.log`.

| Spool and media | Entries before / after | IDs seen after, full / exterior | Selection |
| --- | --- | --- | --- |
| 1 MAZ_Miata_94 | 8 / 19 | 19 / 15 | generated |
| 2 cad_ctsvcoupe_11 | 13 / 17 | 17 / 15 | generated |
| 3 KEN_T440_12 | 16 / 16 | 16 / 16 | overflow, unchanged |
| 4 NIS_GTR_12 | 17 / 17 | 14 / 14 | mixed, unchanged |
| 5 BUS_TOUR_12 | 14 / 14 | 14 / 11 | mixed, unchanged |
| 6 ALF_155_92 | 17 / 17 | 6 / 6 | mixed, two stale bits cleared |
| 7 CHE_2_MonteCarloSS_11 | 17 / 17 | 0 / 0 | empty, unchanged |
| 8 FOR_MustangBOSS429_70 | 12 / 12 | 9 / 9 | mixed, cover side restored |
| 9 CHE_CorvetteZ06_02 | 8 / 7 | 7 / 7 | generated |
| 10 LEX_SC430_02 | 8 / 9 | 9 / 9 | generated |
| 11 ALF_Montreal_70 | 8 / 6 | 6 / 6 | generated |
| 12 FER_250GTO_64 | 16 / 12 | 12 / 12 | generated, nested headlamps |

The Monte Carlo fails the same transparent-order lint in both builds.
On part 0, masks 4, 8 and 16 have flag-7 submodels at [2], [2] and [1].
The same check on vanilla 162 gives [1,7], [1,6] and [1] respectively.
No change to MODL ordering.

**Matched renders.** In `out/rc/production`, eight chunks changed and
only two cars drew differently. Both changes were confined to
`day_lit`. The Miata changed 18.3% of front_lamps in front3q and 6.3%
in front. The Corvette changed 21.1% of rear_lamps in rear and 16.0%
in rear3q. Suppress only Miata bytes 14 and 15 in the production
front3q view, or just the Corvette left tail cover byte 3 in rear.
Each full frame then matches its donor frame exactly (269 and 4,077
pixels respectively in `out/prod-final-counterfactual.log`).

The Corvette and Lexus tables, parent roles, model/slot numbers and
cover uniforms also match the respective #832 VM test inputs exactly
(`out/prod-optics.log`). In that earlier drive comparison,
`vm1-20261220-184001` and `vm1-20261220-184246`, the Corvette's
right-dominant red response became bilateral and the Lexus retained
paired stop and reverse responses. Those tests used different spool
numbers. The Montreal and Mustang cover fixes were checked from both
meshes' uniforms. Their standard running-light renders were identical.

**Confirmed-runtime.** Headless `-Lights` runs
`vm1-20261220-194215` and `vm1-20261220-194850` on `out/prod-before`
and `out/prod-after`, IDs 1 and 2, each finished 92 shots. Use a 10 m
facing copy, four day phases (off, headlights, running and fog), dark
off, headlights, running, brakes, running + brakes, reverse, left,
right, fog and All, then two hits with All on. Apply 0.3 damage at
(0, 0.5, 2.2), then (0, 0.5, -2.2). All four calls succeeded in each
run. Use actual driving for braking and reversing because player input
can override Lua.

On the Miata both front position groups had ID 6 on bonnet role 4,
effective `0x01080000` (Headlights). IDs 13 and 14 under front
structure 37 now use `0x03080000` (DaytimeRunning, mask 4). Compare
the small side marker in 06b and 07b. The adjacent larger strips
still respond to running. In n1brake and n3reverse both archives show
the centre stop and two white inner reverse lights. The reverse pair
moves from ID 7 on role 4 to 11 and 12 on chassis 38 with unchanged
`0x08080000`. The centre stop survives the front hit and darkens after
the rear hit. This sequence does not isolate reverse breakage.

The CTS-V's four new fog entries use front bumper 35 and rear bumper
36. In 13b both front points and both rear strips light only in the
generated build. The rear strips survive the front hit and darken
after the rear hit. The brake-only side groups move to boot 5.
Earlier `-Damage -DamagePanels -DamageSide` runs
`vm1-20261220-183349` and `vm1-20261220-183712` used identical work
chunks for IDs 1 and 2 on each side. They completed full visual damage,
opening and removing panels and side hits. Crushed panels can hide
individual lights.

### First light records

**Confirmed-static, #903.** Of 150 vanilla full UPVH hierarchies, only
187 has zero lights. It still has the ordinary front structure, left and
right headlight parts and chassis. No other vehicle is needed to create
its first light.

* **Leaf.** Across all 2,179 type-17 leaves, the only varying bytes
  before +44 are the hinge pops at +16/+18 and table index at +30
  (offsets in hex). The tree writer supplies those, the null UID, type,
  role 0, subtree size 1 and absent table bindings. Flags +0C..13 are
  zero. The unused words in +1A..43 are FFFF except the animation
  bytes FF 00, +2C = 3 and +3C = 0. The 12 bytes at +44 match the
  root on **every record** within each vehicle. Replacing all light
  records with this layout and reindexing the light table in preorder
  reproduced all 150 UPVHs byte for byte, including 137 leaves with
  nonzero pops.
* **Row.** Driver 1.04 at `0089038F..39E` sets the light table pointer
  and advances by header count +32 times 64. At `0088EF24..54` it finds
  a type-17 leaf, follows its signed +30 index and walks back to the
  enclosing parent using subtree sizes. `0088EF9E..A4` writes the
  parent's hinge, first descriptor and rotating-light slot to row
  +30/+34/+38. The last is -1 unless a hinged parent starts with
  animation kind 4. `008E8360..83B2` constructs the lamp by row ID
  and flags, then checks this slot before using the descriptor.
* **On-disk tail.** With no animation keys or descriptors, root dwords
  +44/+48 of 1 and 4, and a mirror or gauge, all 1,942 rows repeat the
  final 16 bytes of the mirror table (127 vehicles) or, absent mirrors,
  the gauge table (4). Rewriting those tails too kept every byte.
  The other 18 lit vehicles include 13 with tracks, three lacking both
  tables and two with different record trailers (192 and 257).
  Require the observed layout for an empty host. Check the input before
  panel edits and copy the final mirror or gauge vector when writing.
  This preserves +3C without assigning it a runtime meaning. Existing
  light tables always supply their own template and tail.

**Ownership.** A zero-row host has no switch to borrow. Keep each
unanimous damage assignment on a [verified front path or rear part](mixed-lights.md),
including rear chassis. Leave conflicts and front chassis groups unlit.
Apply the ordinary daytime decision with only the new owners before
checking for coincident float32 flare positions. Driver's flare masks
at `008E65D0` exclude head type `0x01` and include its daytime type
`0x1D`. On a collision discard the promotion and leave every group
unassigned. Overflow and no eligible group also keep the empty table.
Each new ID costs 80 bytes for its leaf and 64 for its row before
archive alignment.

**Packed check.** In `out/firstlamp` the FH4 stock selection has 17/759
on the empty host. The 721-car disc plan has none. Paired FH4 builds
of all 17 add 58 entries on 15 cars, leaving 48 of 106 groups unlit.
The Monte Carlo and Crown Victoria keep empty tables. The non-light
parent tree, other UPVH tables, PDL and triangle multisets of position,
damage pair and s12 agree. Four normal-host package payloads match.

On `for_superdeluxewoody_46` the two left rear groups on chassis 38
receive IDs 0 (tail and brake) and 1 (position). Each head mixes 320
LOD 1 triangles on its headlight part with 88 on front structure 37.
Both stay dark. In the 388 × 206 rear crop, running and brake masks
change 113 and 102 pixels from off (both zero before). The extra 11
running pixels belong to the position bulb. Head, turn and reverse
masks leave the crop unchanged. LODs 3 and 4 retain 14 and 9 tail
triangles, but opaque textured faces cover all 650 and 604 projected
pixels. LOD 5 shows 412 pixels. See `probe.log`, `views.log`,
`depth.log` and `geo.log`. These are offline views. In-game damage
and flare behaviour remain untested.

### FH1 headlamp colour and daytime level (#973)

**Confirmed-static (`FH1` `media/tracks/colorado/Ribbon_00/TimeOfDayA.xml`,
`TimeOfDay.xml`, `default.xex` `0x82c44740` / `0x8244d220`; `Driver.exe`
`2F0359F4`, `0x008E6F00`, `0x008E6C80`, `0x00F3FB68`).** PR #790 switched
FH1's five low-beam headlamp emitters (`oldhead`, `hidhead`, `xenonhead`,
`lights_gls_oldhead`, `lights_gls_hidhead`) to `FORZA_LampBacking` /
`FORZA_LampGlass` emitting raw linearised Forza `<HeadlightColor>` and placed
them in `_RUNNING_ONLY_TECHS`. Two data-level mismatches caused purple-blue,
orange, and pink daytime headlights across the FH1 roster:

1. **Per-channel night Hable filmic (FH1) vs luminance-preserving ClearDay
   Reinhard (DSF):** In FH1's `TimeOfDayA.xml`, `SwitchOnLights`
   (`dynamicLights2.x`) is `0.0` throughout daytime (`08:02`–`18:50`,
   `t = 482..1130`), so FH1 low-beam emitters only light at night/dusk.
   FH1's post-processor (`TimeOfDay.xml`: `filmicTone`,
   `toneAdaptiveExposure`) runs per-channel Hable filmic compression
   (`A=0.90, B=0.038, C=0.634, D=0.22, E=0.003, F=0.107, W=1.0`) with a
   +2.1 EV night exposure lift (`exp_extraDark=+1.3` vs `exp_extraLight=-0.8`).
   Per-channel shoulder compression desaturates strongly skewed linear RGB
   colours into warm/cool white at night:
   - `RUF_Yellowbird_87` `oldhead` (`Normal.xml` `(1.4, 0.9, 0.6)` ->
     `0x8244d220` linear `(2.163, 0.787, 0.319)`): night filmic `(255, 255, 253)`
     warm white, vs DSF ClearDay luminance-preserving Reinhard (`2F0359F4`,
     `e ≈ 1.7, W = 5.0`) preserving the 6.8:1 R:B ratio verbatim -> solid
     bright orange.
   - `NIS_SkylineGTRVSpecII_02` `hidhead` (`(0.8, 0.8, 1.2)` -> linear
     `(0.604, 0.604, 1.517)`): night filmic `(255, 255, 255)` cool white, vs
     DSF ClearDay Reinhard preserving the 2.5:1 B:R ratio -> bright
     purple-blue.
   - Other severe FH1 raw defaults/overrides: `hidhead` `Normal.xml` default
     `(1.0, 0.8, 0.8)` -> `(1.0, 0.604, 0.604)` pink (`FOR_F350SuperDuty_08`),
     `lights_gls_oldhead` default `(1.0, 0.75, 0.5)` -> `(1.0, 0.523, 0.214)`
     orange (22/23 cars), `PAG_ZondaR_10` `(0.319, 0.319, 1.517)`,
     `LEX_ISF_09` `(1.0, 1.0, 4.954)`, `LR_RangeRover_12` `(1.517, 1.517, 12.83)`.
   - By contrast, `Driver.exe` `0x008E6F00` provides Reinhard-calibrated linear
     headlamp colours (`LAMP_COLOUR[WHITE=8] = (1.0, 0.957607, 0.760489)` for
     halogen, `LAMP_COLOUR[XENON=9] = (0.875801, 0.891845, 1.0)` for xenon/HID),
     already used by FM4 `head_light` (`lamp_shaders.py`).
2. **Broken `0x1D` daytime vs full-Headlights level:** Placing
   `FH1_HEAD_EMITTER_TECHS` in `_RUNNING_ONLY_TECHS` set
   `glow_run_rgb_lin == glow_rgb_lin` at `run_lvl = 0.1`, making all `97`
   daytime-running (`0x1D`) FH1 cars emit 100% night colour in daytime free
   roam with zero response when `Headlights` toggled on.

**Derived rule (`lamp_shaders._resolve_fh1_head_glow`, `lights.TECHNIQUE_COLOUR`):**
For the five `FH1_HEAD_EMITTER_TECHS`, preserve Forza's `tex.a` glow mask
(`mask_mode = 0`, whose `mean tex.a` across all 175 FH1 cars is p10/50/90
`0.189 / 0.365 / 0.593`, p95 median `0.996`, matching vanilla `DAY_HEAD_ALPHA`)
and disabled-bulb check (`max(c_forza) <= 0` -> off, preserving the 3
intentionally zeroed secondary bulbs: `AUD_RS4_06` `hidhead`,
`DOD_ViperSRT10ACRX_12` `oldhead`, `VW_Beetle_04` `oldhead`), and emit DSF's
`LAMP_COLOUR[TECHNIQUE_COLOUR.get(t, WHITE)]` (`XENON` for `hidhead` /
`xenonhead` / `lights_gls_hidhead`, `WHITE` for `oldhead` / `lights_gls_oldhead`)
at `Driver.exe`'s exact levels:
- Daytime running (`0x1D`, `run_frac > 0`):
  `VEH_COLOUR_BOOST * RUNNING_LEVEL[0x1D] * LAMP_COLOUR` = `5.0 * LAMP_COLOUR`
  (`0x008E6C80`).
- Full Headlights (`0x01` or `0x1D` lit):
  `VEH_COLOUR_BOOST * TYPE_SCALE[0x01] * LAMP_COLOUR` = `10.0 * LAMP_COLOUR`
  (`0x00F3FB68`).
- `0x01` daytime: `(0, 0, 0)` (off until Headlights are switched on).

**721-car roster survey (v1.0.0 manifest: 175 FH1, 546 FM4):**
- FM4 (546 cars): 0 cars changed.
- FH1 (175 cars, 248 active technique-car pairs; 97 `0x1D`, 78 `0x01`; 3 zeroed
  bulbs preserved off):
  - Linear saturation `(max - min) / max > 0.4`: `164` pairs on `128` cars
    (`79` daytime `0x1D`) -> `0`.
  - Severe linear saturation `> 0.6` (orange/purple-blue/pink): `103` pairs on
    `88` cars (`57` daytime `0x1D`) -> `0`.
  - `0x1D` cars with `day == full` (no Headlights-on step): `97` -> `0`.

**Verification (confirmed-runtime):**
- **Offline `render_compare diff`** (`out/rc/issue-973`, 7 cars: 5 FH1
  `NIS_SkylineGTRVSpecII_02`, `RUF_Yellowbird_87`, `PAG_ZondaR_10`,
  `BMW_M3E30_91`, `LR_RangeRover_12`, plus 2 FM4 controls
  `NIS_SkylineMinesR34_02`, `POR_911Turbo_82`): 2 FM4 controls unchanged,
  `LR_RangeRover_12` (`0x01`) drawn alike in `day_lit`, and all 4 `0x1D` FH1
  cars changed strictly on `front_lamps` in `day_lit` (`PAG_ZondaR_10` 100%,
  `RUF_Yellowbird_87` 57%/48%, `BMW_M3E30_91` 35%/31%,
  `NIS_SkylineGTRVSpecII_02` 26%/18%).
- **Paired headless VM series (`nose,nose+lit,nose+night`, IDs `1..6`):**
  `vm1-20261224-202120` (`before`) vs `vm1-20261224-202521` (`after`), both
  `stage=finished crashed=False`. In game, `NIS_SkylineGTRVSpecII_02` and
  `PAG_ZondaR_10` turn from purple-blue to cool xenon white, `RUF_Yellowbird_87`
  and `BMW_M3E30_91` turn from solid orange to warm halogen white with a clear
  brightness step on `nose+lit`, `LR_RangeRover_12` (`0x01`) keeps white DRL
  rings in daytime and turns from electric blue to cool xenon white on
  `nose+lit`, and FM4 control `NIS_SkylineMinesR34_02` is unchanged.

### FM4 HDR BrakeColor daytime running blowout

**#1034, confirmed-static + confirmed-runtime.**

In the 721-car visual sweep (`out/sweep-1026/rc` at `da576fd`), FM4 cars with
HDR `BrakeColor > 1.0` blew out their rear tail lamps into blinding pink/white
blobs during daytime free roam (`day_lit`, `mask = 4`, brakes off), flagging
`LEX_1_SC430_10` (`glare_day_lit p95 = 123.1`, `BrakeColor = (60, 0, 0)` ->
`16,319.7` linear), `TES_RoadsterS_11` (`p95 = 10.5`, `(20, 1, 1)` ->
`(1173.6, 1.0, 1.0)`), and `MOR_AeroSS_10` (`p95 = 4.7`, `(4, 0, 0)` ->
`25.3`), alongside `AMC_Pacer_77` (`(18, 0, 0)` -> `912.1`), `MAZ_16_B09_10`
(`(15, 0.2, 0.2)` -> `589.7`), `FER_512TR_91` (`(15, 1, 1)` -> `589.7`), and
`ACU_NSX_97` (`(8, 0.1, 0.1)` -> `131.4`).

**Decoded root cause (confirmed-static: FM4 & FH1 `default.xex`, `shaders_v16.fxobj`, `TrackSettings.xml`, `Driver.exe`):**
1. **FM4 & FH1 post-process tone mapper (`FM4` `0x8210de20`/`0x82110788`, VS `0x8210861c`, XML loader `0x82918520..0x829186f4`, CPU packing `0x822c0720..0x822c0808`; `FH1` `0x821b2dd0`/`0x821b5928`, VS `0x821aab54`):**
   Both games execute the same **per-channel** Hable filmic tone mapper
   `H(2^ev * c_lin) / H(W)` over squared EDRAM `7e3` samples (`[0, 1024)`),
   using track `<filmicTone>` parameters (e.g. FM4 `Silverstone/TrackSettings.xml`:
   `W=1.0, A=0.80, B=0.036, C=0.634, D=0.18, E=0.003, F=0.141, exposure=0.31` EV;
   FH1 `TimeOfDay.xml`: `W=1.0, A=0.90, B=0.038, C=0.634, D=0.22, E=0.003, F=0.107,
   exposure=0.31` EV). Turn 10 authored HDR `BrakeColor` up to `60.0` (`^2.4`
   unclamped via `FM4 0x82346b90`) specifically for braking punch-through behind
   opaque `lights_glass` covers (`AMC_Pacer_77`/`FOR_Pinto_71` `GlassMaxOpacity =
   0.98`, `(1 - a)^2 = 0.0004`) and dark texels, where per-channel Hable clips
   each channel cleanly at `1.0`.
2. **FM4 `tail_light*` has no running-tail state (`shaders_v16.fxobj`):**
   FM4 `tail_light*` emits `BrakeColor * brakeReverseAmount.x * L` only when
   braking (`forza-lenses-re.md` §2). Previously `lamp_shaders._resolve_backing_glow`
   passed FM4 `tail_light*` single-state (`run_lvl = 0.0`) on DSF `0x18..0x1C`
   (`Brakes | DaytimeRunning`, `RUNNING_LEVEL = 0.2`, `Driver.exe` `0x008A78E0` /
   `0x008E6C80`), multiplying `0.2` straight into `BrakeColor_lin` during
   daytime free roam (`3,263.9` linear on `LEX_1_SC430_10`, `(234.7, 0.2, 0.2)`
   on `TES_RoadsterS_11`, `0.991` even on FM4 default `BrakeColor = 2.0`), which
   saturates DSF's luminance-preserving ClearDay Reinhard (`2F0359F4`,
   `e ≈ 1.7, W = 5.0`) + ClearDay LUT (`purest red = (234, 92, 98)`) across the
   entire lamp face while driving with no brakes.
3. **Why braking (`lvl = 1.0`) keeps `BrakeColor_lin`:** Replacing or clamping
   `BrakeColor_lin` before `FORZA_LampCover` kills braking behind opaque
   `lights_glass` covers (`AMC_Pacer_77` / `FOR_Pinto_71` / `PAN_050_Abruzzi_11`
   drop to `0.01..0.03` linear). At `lvl = 1.0`, `Driver.exe`'s post-cover
   `C0305A02` `[0, 6]` clamp and `0CFF7616` `sat(Y - (La + 0.5))` bloom cap
   render crisp, non-blown-out brake lights in game (verified below).

**Derived rule (`lamp_shaders._resolve_fm4_glow`):**
For FM4 `_FM4_GLOW` techniques (`tail_light*`, `reverse_light*`), keep Forza's
disabled-bulb check (`max(glow) <= 0` -> off) and RGB glow mask (`mask_mode = 1`).
On DSF `RUNNING_LEVEL` slots (`0x18..0x1C`, `run_frac = 0.2`), emit two-state
`run_lvl = run_frac`:
- Running (`day_lit` / night driving, `lvl = 0.2`): DSF's decoded running tail
  colour `VEH_COLOUR_BOOST * RUNNING_LEVEL[dsf_type] * LAMP_COLOUR[dsf_colour]`
  (`(0.587755, 0, 0)` on `0x18` red), capped per channel at `run_frac * BrakeColor_lin`
  so dim lamps (`BrakeColor_lin < 2.94`, e.g. `POR_911Turbo_82`, `tail_light2`)
  keep their exact 5:1 brake-to-running step. `FORZA_LampCover` (`_resolve_v4_cover_channels`)
  automatically inherits `col0_run` and `run_lvl0` from `BackingSpec`.
- Full braking (`lvl = 1.0`) and single-state slots (`0x02` high stop, `0x08`
  reverse): full decoded Forza `BrakeColor_lin` / `ReverseLightColor_lin`.

**728-car cached roster survey (`555` FM4, `173` FH1):**
- FM4 (`555` cars, `573` `tail_light*` pairs on `0x18`): `524` cars (`531` pairs)
  updated, `31` dim-only cars (`BrakeColor_lin < 2.94`) unchanged.
  - Daytime running `R > 1.0`: `74 -> 0`; `R > 10.0`: `18 -> 0`; multi-channel
    `G/B > 0` in running: `12 -> 0`.
  - Daytime running linear `R` quantiles `p10/50/90/95/99/max`:
    `0.991 / 0.991 / 2.566 / 5.063 / 82.838 / 3263.94` -> `0.588` across the board.
- FH1 (`173` cars): `0` cars changed (FH1 `taillight2s` / `lindtailside` /
  `rindtailside` already decode separate `TailLightColor` vs `BrakeColor`; auditing
  all 21 non-headlight FH1 cars with raw overrides `> 3.0` confirmed zero
  `rear_lamps` glare flags in `sweep-1026`, with only `SAL_S5SRaptor_10` `drlwhite`
  at `4.62` on `front3q` vs vanilla `0x03` p90 `4.79`, matching Forza).

**Verification (confirmed-runtime):**
- **Offline `render_compare diff`** (`out/rc/issue-1034`, 8 cars: `LEX_1_SC430_10`,
  `TES_RoadsterS_11`, `AMC_Pacer_77`, `MOR_AeroSS_10`, `ACU_NSX_97`, plus FM4 dim
  control `POR_911Turbo_82` and FH1 controls `NIS_370Z_10`, `ULT_GTR_12`):
  `6 changed (5 drawn differently, 1 alike), 2 unchanged`. All 5 changes are
  strictly `rear_lamps` in `day_lit`; all three `glare_day_lit` flags vanish
  (`LEX_1_SC430_10` `10.911 -> 4.911`, `TES_RoadsterS_11` `6.785 -> 0.785`,
  `MOR_AeroSS_10` `6.121 -> 2.838`); `POR_911Turbo_82` is drawn alike (`0%`) and
  both FH1 controls are unchanged.
- **Paired headless VM series (`rear,rear+mph20,rear+night`, IDs `1..4`):**
  `vm2-20261225-163236` (`before`) vs `vm2-20261225-163617` (`after`), both
  `stage=finished crashed=False`. In game while driving (`rear+mph20`),
  `TES_RoadsterS_11` changes from blinding solid hot-pink discs to crisp red LED
  rings with dark centers, `LEX_1_SC430_10` and `MOR_AeroSS_10` drop their
  daytime glare to clean running lamps, and `AMC_Pacer_77` loses its pink running
  strip; while parked/braking (`rear`), all 4 cars light crisp, vivid red brake
  lamps (including `AMC_Pacer_77` punching cleanly through `max_op = 0.98` glass)
  with zero blowout.

### Open

1. **Throttle check:** ZR1 `lindtailside` braking-vs-running not yet driven
   on throttle in game.
2. **Pop-up head lamps (#122):** 16/16 FH1 animated cars now open and stow
   with headlights (`mod_popup_lamps.cpp`, kind `0x4C48`); 31 FM4 mesh-only
   (`<base>up`/`<base>down`) cars remain open for a visibility-switch follow-up.
3. **Wrong-end donor entries (#146).** `CHE_Express2500Cargo_05` and
   `FOR_MustangBOSS429_70` retain five opposite-end assignments. Across
   the 721-car replay 32 fog groups remain unlit on 19 cars.
4. **Partly scrambled swatch lenses (#229):** Viper CC left head (343/1000
   texels), Scirocco R tails (39/1400).
5. **Derived lamp glow & multi-cluster head area (#404, #416, #422):**
   Multi-cluster day-lit head area on `DOD_126_ViperGTSR_03` (`#416` item 1)
   and FM4 `DAY_HEAD_ALPHA` day-glow level still wait on FM4/FH1 runtime glow
   calibration.
6. **FM4 high stop & cluster gap (#512, #515):** `HIGH_BRAKE_RISE` 8 cm (FM4)
   and `CLUSTER_GAP` 0.2 m remain undecoded.
7. **Other notes:** Detachable lamp panels falling off unchecked (`damage.md`);
   `b0` / `(pi, pi)` fields (direction gates flare sprite, `draw-distance.md`);
   ported traffic cars not seen via `RequestTrafficVehicles` (`swapWithModel`
   crashes); keep `-Lights` runs to <=5 IDs; front copy in `-Lights` never faces
   camera (use `-Views nose*` instead).

## Paint

Full shader maths, runtime model and Forza paint data live in `paint-re.md`.

### The palette

Confirmed-static. Each full entry's `NONR/SPSR` holds `SPID` (spool ID) + three
`SPSS` sets: set 1 = paint palette (1–14 `SPSP`, each 9 `MARP` — 7 on 2 cars),
set 2 = `g_shadowDepthOffset`, set 3 = `g_vec4WheelBlurColour`. Overrides
shared `GLOBAL_Chassis` (`001283358afd1027`, default red `(0.8, 0, 0)`).

| `MARP` parameter | Meaning (948 vanilla entries) |
| --- | --- |
| `g_vec4TintColour1_Alpha` | `(x, 1, z, 1)` metallic, `(0, 0, 0, 1)` solid; unused by all 87 shaders |
| `g_vec3TintColour2` | Facing colour, linear RGB (whites up to 0.9–1.0) |
| `g_vec3TintColour3` | Grazing colour: dark (`0.02..0.06`) with low `g_fresnelpower`, or equal on flat paints |
| `g_fresnelpower`, `g_fresnelbias` | Fresnel blend between colour 2 and colour 3 |
| `g_hCustomFresnelPower`, `g_hCustomReflectionAmount`, `g_hSecondSpecularIntensity`, `g_hSecondSpecularPower` | Reflection and clear-coat specular |

**Shared paint atlas:** `GLOBAL_Chassis` and `GLOBAL_Chassis_LOD1` sample
`g_texDiffuseMap = 00122b73d1fa1227` (SSIC 1024×512 DXT1), **not** the vehicle
texture. Vanilla paint UV0 lands in its `(255, 198, 255)` block centred at
`PAINT_TEXEL_UV = (0.8481, 0.7119)` (50×50 texels, sampled with sRGB decode ->
exact palette albedo, `paint-re.md`). UV1 is the damage decal (`damage.md`).
Forza `body` and `body_2` both map to paint (trims use shared trim).

**Forza colours (`gamedb.slt` `Combo_Colors`):** `Ordinal = Data_Car.Id`,
`Sequence`, `Metallic` (0/1), `RGB` (sRGB), `ColorClassId` (`Combo_Colors_Exceptions`
has `HasColor2 = 0` on all 652 FH1 rows). Per-colour tweaks live in
`ColorShaderSettings<Sequence>.xml` (66 roster cars, 147 files).

### What the paint shader does with the palette

Confirmed-static. `GLOBAL_Chassis` is SSIC **GPCH program 27** (variants 26–29
with `g_hCustomFresnelPower`; `Vehicles_Functions.hlsl` / `PixelShader.hlsl`):

```text
tex      = g_samDiffuseMap(UV0)            // shared atlas paint block (255, 198, 255)
fresnel  = g_fresnelbias + g_OneMinusFresnelbias * pow(1 - sat(dot(v1, v2)), g_fresnelpower)
paint    = TintColour2 + fresnel * (TintColour3 - TintColour2)
tinted   = tex.r * fColourShift * lerp(1, paint, tex.b)          // CustomBRDFTinting_PS
base     = lerp(decal metal (decal.g), tinted, min(decal.b, decal.a))   // UV1, undamaged
spec2    = g_hSecondSpecularIntensity * pow(r.l, g_hSecondSpecularPower) * tex.b * base
refl     = cubemap * g_hCustomReflectionAmount * max(g_fCubemapFresnelMin,
           pow(.., g_hCustomFresnelPower) + g_hReflectionFresnelBias)
out      = lerp(lit + refl, g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a)
```

`g_vec4TintColour1_Alpha` appears in no shader constant table (only global
`g_vec4FinalTintColour`). `pow(1 - n.v, g_fresnelpower)` is evaluated literally
as stored ("The DMC-12 came out black").

### The converter (`src/dsfforza/convert/paint.py`)

Since #345, every palette parameter is computed directly from DSF's paint
formulas (`paint-re.md`, replacing vanilla template matching, `SHOWN_GAIN` 0.3,
`brightness_cap` and `FINISH_PRESETS`):

| Parameter | Value |
| --- | --- |
| `g_vec3TintColour2`, `g_vec3TintColour3` | `albedo_for(S)`: albedo whose median sunlit panel `screen(2.13 × A)` (ClearDay exposure `La 0.2`, Reinhard luminance `W = 5`, `media/SfxMisc.fchunk` grade LUT, sRGB) reproduces swatch `S`, capped at knee (`0.3` saturated, `0.5` grey) |
| `g_fresnelpower`, `g_fresnelbias` | `10 / 0.01` (flat, no effect when colour 2 = colour 3) |
| `g_hCustomReflectionAmount` | `1.0 × FresnelScalar / 0.9` (`reflectionScaler = 1` in both games, #379) |
| `g_hCustomFresnelPower` | `1.0` |
| `g_hSecondSpecularIntensity`, `Power` | Without lobes `0.1 / 5`; with Forza lobes `0.3 × (SpecularAmount2 + 3) / 13 × 0.5 / PaintScale` at amount-weighted power (`Metallic.xml` -> `0.3 / 5.08`) |
| `g_vec4TintColour1_Alpha` | `(0, 1, 0, 1)` metallic, `(0, 0, 0, 1)` solid |

Without `DSF_GAME_DIR` (CI), `grade_lut` falls back to
`src/dsfforza/data/paint_grade.json` (within 10/255 on grey axis).
`forza_colours` deduplicates `(RGB, metallic)` rows, `pick_colours` keeps up to
14 most distinct colours, and `install` trims from the end if full-entry NONR
would exceed `0x6D000 - 0x400`.

**Per-colour settings (#380):** `ColorShaderSettings<Sequence>.xml` layered
over `Normal.xml`/`Metallic.xml` (`body_settings`; 129 entries on 56 cars):
- `FresnelScalar`: 9 satin finishes (`0`: Focus RS500, LP700-4, Reventon, Sesto
  Elemento, GranTurismo S, C63 AMG), 19 partial (`0.03..1.11`).
- Specular lobes & `PaintScale`: updates second specular on 82 entries (median
  `0.3 -> 0.18`, up to `1.85` at power `5.3`).
- Two-tone (`TwoToneScale > 0`: TVR Sagaris #1/#8, Tuscan S #1): Forza mixes
  toward `TwoToneColor` by `TwoToneScale × sat(N.E + TwoToneBias)^TwoTonePower`
  (verified in `tools/re/xenos.py` `Forza.run("body", ...)`: `0.755` at
  `N.E = 0.98`, `0.071` at `0.9` for 28/0.01). Mapped to colour 2 (facing mix),
  colour 3 (swatch), and fitted `g_fresnelpower` (`two_tone_power`, `0.098` for
  28/0.01). `MetalColor`/`MetalScale` unmapped (DSF has one second colour).

**DMC-12:** No special preset; Forza's `#999999` maps to `A (0.144, 0.162, 0.165)`
flat, reflection `1.0`, measuring dE 6.1 in game (vs 16.8 with old preset and
12.7 on vanilla 171).

**Roster survey (`dsff paint survey`, 3,230 entries on 572 cars, old #289 vs #345):**

| Group | Entries | dE median | dE p90 | dE > 10 | L* median vs swatch | Flat |
| --- | ---: | --- | --- | --- | --- | --- |
| all | 3,230 | 16.0 -> 8.6 | 36.4 -> 31.6 | 3,001 -> 1,493 | -8.3 -> 0.0 | 514 -> 554 |
| grey | 673 | 15.2 -> 0.0 | 16.1 -> 0.0 | 622 -> 0 | -14.2 -> 0.0 | 0 -> 0 |
| blue | 535 | 15.0 -> 6.3 | 24.4 -> 16.4 | 478 -> 118 | -3.2 -> 1.5 | 41 -> 39 |
| red | 585 | 32.0 -> 28.9 | 39.4 -> 39.1 | 584 -> 562 | 4.9 -> 6.5 | 43 -> 69 |
| white | 429 | 15.8 -> 8.4 | 17.1 -> 11.3 | 429 -> 163 | -15.2 -> -8.4 | 0 -> 0 |
| black | 488 | 14.2 -> 13.7 | 17.0 -> 15.4 | 370 -> 342 | 13.2 -> 12.3 | 405 -> 427 |
| yellow | 236 | 34.9 -> 24.8 | 42.1 -> 35.0 | 236 -> 170 | -14.0 -> -6.5 | 0 -> 0 |
| orange | 113 | 34.2 -> 29.7 | 41.9 -> 37.9 | 112 -> 86 | -5.6 -> 0.0 | 2 -> 5 |
| green | 162 | 18.6 -> 4.8 | 34.1 -> 20.9 | 161 -> 48 | -12.4 -> 0.2 | 22 -> 13 |

Residual dE on reds/oranges/yellows/blacks is DSF's colour grade gamut limit
(purest screen red `(233, 91, 97)`, black floor `(34, 38, 46)`, `paint-re.md`).

### The DMC-12 came out black

Confirmed-runtime A/B diagnosis that established DSF's literal Fresnel curve
(before #345's formula rewrite):

- Copying vanilla DeLorean 171's exact stainless palette (colour 2 `0.267`,
  colour 3 `0.004`, power `0.75`, reflection `0.1`, spec2 `0.3 / 5`) drew the
  port near-black in chase view while vanilla 171 drew light silver.
- Ruled out by A/B builds: palette bytes, vertex normals, sky term, paint UV0/
  UV1, and `_LOD1` exterior materials (switched to `_LOD1` on all ports,
  matching 149/150 vanilla exteriors).
- A red/blue Fresnel probe (colour 2 red, colour 3 blue) showed both cars shade
  identically with `pow(1 - n.v, g_fresnelpower)` applied literally. Vanilla
  171 shows 2.3 m² of paint from behind at mean `n.v = 0.54` (painted rear
  panel and bumper); Forza's DMC-12 has black rear trim and a grey plastic
  bumper, showing only 0.86 m² of grazing flanks at mean `n.v = 0.25`, which
  mixed straight into colour 3 (`0.004`).

**Earlier resolved paint issues (now superseded by #345):**
- *Black ports:* Paint UV0 pointed at the vehicle atlas's plain cell instead of
  the shared paint atlas block; fixed permanently by `PAINT_TEXEL_UV`
  `(0.8481, 0.7119)`.
- *S5S Raptor bloom:* Uncapped linear `#ffbf19` exceeded vanilla's max luminance
  (`0.388`); now capped by #345's knee.
- *Dark maroon paints (#289, F50 GT / M3 E30):* Old `apparent` inverted
  low-power Fresnel templates; fixed first by `SHOWN_GAIN = 0.3`, then by #345.

**Paint open items:**
1. Spawn colour selection & whether garage lists all palette entries.
2. `g_vec4WheelBlurColour` (set 3) from Forza rim colour.
3. Brushed grain cannot be drawn by `GLOBAL_Chassis` (no detail/normal map on
   paint UV0).
4. `MetalColor` / `MetalScale` unmapped (DSF has one second colour).
