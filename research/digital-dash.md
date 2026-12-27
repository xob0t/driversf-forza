# Digital dash notes (Xbox FM4/FH1)

Confirmed-static research and verification notes for Xbox 360 Forza (FM4/FH1)
Anark digital-dash conversion (`src/dsfforza/convert/dash_tracks.py`,
`src/dsfforza/convert/digital_dash/`). Earlier `#506` findings (BGF action
flags, live tracks, Xenos EDRAM `#813`, and v3 continuous-wipe shaders) are
recorded in `research/cockpit.md`.

## Exact native elimination of 19 / 65 fallback scenes (#506 Part 2 PR 1)

Confirmed-static across all **416/416** cached FM4 + FH1 `.bsg` scenes (`01edea6e`
before vs PR 1 after, zero shader ABI changes, zero fitted constants, all
reconstructions `< 1 EDRAM LSB`):

### 1. Zero-pixel off-patch cleanup (`+16` scenes: 10 `METER_SHIFT_LIGHTS` + 6 `METER_TACH`)

- **`dash_tracks.collect` (10 `METER_SHIFT_LIGHTS` scenes):** When
  `_extract_opacity_meter` returns `full_meter=True` (every active track on the
  component is accounted for) and `_visible_models` finds zero support on the
  display coverage mask `shown`, `collect` now still adds `key` to
  `layers.meters`. This eliminates the 40-step no-op fallback sweep on
  `fh1/FER_599XX_10`, `fh1/FER_Enzo_02`, `fh1/FER_F430Scuderia_07`,
  `fh1/FER_FXX_05`, `fm4/BER_Mantide_10`, `fm4/FER_599GTO_11`,
  `fm4/FER_599_06`, `fm4/HON_CivicTypeR_07`, `fm4/MAS_15_MC12_05`, and
  `fm4/MCL_43_McLarenF1GTR_97` with byte-identical plans and VEHC chunks.
- **`dash_tracks._wipe_layers` (6 `METER_TACH` scenes):** After rasterizing the
  16 coarse `PROGRESS` frames (excluding already-extracted DSF needles and
  opacity/colour layers), `_has_shown_change` checks whether any pixel on
  `shown` differs from `base_u8` (`crop_u8 != base_u8`). When every shown pixel
  is identical to rest across the coarse sweep, `_confirm_off_patch` proves via
  per-segment de Casteljau cubic-Bezier convex-hull enclosure and interval
  transform arithmetic (bounding transformed origin Z against exact static
  occluder sets and preserving `rotation.*` on partially excluded turning
  groups) that no animated model can intersect unoccluded `shown` pixels at any
  real timestamp `t in [0, dur]` before marking `"METER_TACH"` in
  `layers.meters`. This skips the 40-step no-op fallback on
  `fm4/AUD_3_R18TDI_11`, `fm4/MCL_59_MP412C_11` (all 15 `TEXTURE_ON` LEDs
  already extracted; remaining `Flashing` shutter has `0%` opacity at `t = 0`),
  `fm4/CHE_55_FLM09_10`, `fm4/CHE_89_FLM09_10`, `fm4/CHE_99_FLM09_10`, and
  `fm4/POR_17_962C_87`. Non-monotonic passing bars, narrow Bezier dips, and
  Z-crossing drawables remain rejected, and `GEARED_RPM_PROGRESS_BAR` scenes
  (`LAM_Reventon_08`, `LAM_ReventonRoadster_09`) return before the sweep and
  remain in fallback.

### 2. Exact 2-layer `(C0_e, C1_e)` `opacity + RGB` decomposition (`+2` scenes -> `119/119` native `METER_SHIFT_LIGHTS`)

- **Source data (`fm4/WIE_GTMF5_10`, `fm4/WIE_GTMF5_11`):** Both scenes are the
  only 2/416 scenes with simultaneous animated `opacity` and `diffuse.r/g/b` on
  the same model. `GAUGE_SHIFT_LIGHTS` stacks `Top/Light_1..6` (`z = -6`,
  6×20 px axis-aligned solid-colour quads, `unique_alpha = [255]`, `opacity`
  `20 -> 70`, `diffuse` `(238, 9, 30) -> (255, 228, 9)` over 16–30 ms ramps,
  static `FLASH` hold `(70, 255, 228, 9)`) over `Bottom/Light_1..6` (`z = -4`,
  10×24 px pure-opacity quads `0 -> 50`).
- **Exact EDRAM algebra (`dash_tracks._decompose_opacity_rgb_model`):** Under
  FM4's FixedFunction PS (`0x820db328`), blending an untextured solid model of
  EDRAM colour $C_T(t) = \sqrt{\mathrm{sRGB}^{-1}(C(t))}$ and squared alpha
  $a_T(t) = (\mathrm{op}(t)/100)^2$ over background $B$ yields
  $(1 - a_T) B + a_T C_T$. When $C_T(t)$ lies within `< EDRAM_LSB` of the chord
  $C_{0,e} \to C_{1,e}$ with projection parameter $p(t) \in [0, 1]$, stacking
  two existing `FORZA_Dashboard` `byte 61 = 0` (linear opacity) layers in
  painter's order:
  - Layer A (`C0_e`): $w_1(t) = \dfrac{a_T(t) - w_2(t)}{1 - w_2(t)}$
  - Layer B (`C1_e`): $w_2(t) = a_T(t)\, p(t)$
  satisfies $(1 - w_2)(1 - w_1) = 1 - a_T$ and
  $(1 - w_2) w_1 C_{0,e} + w_2 C_{1,e} = a_T [(1 - p) C_{0,e} + p C_{1,e}]$
  identically (and commutes with affine static foreground folding
  `_under_foreground`).
- **Quantized fail-closed verification:** Each weight curve is fitted into a
  5-key cubic Bezier (`<= KEYS = 6`) via per-segment least squares on
  `[t0, t1]`, packed to `u16` (`Slide.pack`), and verified end-to-end with
  8-bit quantized EDRAM tile colours `(c0_q, c1_q)` over all backgrounds
  $B \in [0, 1]^3$ across `PROGRESS` and `FLASH`:
  - Analytical worst-case u16 + 8-bit EDRAM error on both Wiesmanns across all
    $B \in [0, 1]^3$: **`0.2572 / 255`** (`< EDRAM_LSB = 1.0`).
  - Post-BC3 2K `dd.preview` vs `ds.render(..., edram=True)` on the 60×24
    shift-light region (`WIE_GTMF5_10`): `0%` rest `mean 0.500 / max 1.000`,
    LED1 mid-ramp `mean 0.616 / max 2.000`, `50%` `mean 0.623 / max 1.010`,
    LED6 mid-ramp `mean 0.821 / max 2.000`, `100%` and `FLASH`
    `mean 0.746 / max 1.010` EDRAM LSBs.
  - Any model whose curve deviates `>= EDRAM_LSB`, has texture/partial alpha,
    exceeds `KEYS`, or has an incompatible `FLASH` fails closed.

### 3. Multi-child turning needle + group opacity pushdown (`+1` scene: `fh1/VIP_Viper_13`)

- **Turning-element survey across all 416 scenes (`172` turning elements):**
  - `13` single-model needles already pass whole-subtree aspect
    `>= NEEDLE_ASPECT = 4.0` (`4.91..37.39`).
  - Exactly **`1`** multi-child turning group exists in the roster:
    `fh1/VIP_Viper_13`'s `[11] Pivot` (`whole aspect = 2.975`), containing
    `[12] Needle` (`aspect = 8.782 >= 4.0`, `z = -25`) and `[15] Hub`
    (`aspect = 1.000`, `z = -33`).
  - Maximum aspect across all `158` rejected turning elements / non-needle
    children is **`3.206`** (`fm4/BMW_15_LMR_99:51`).
- **Selective child extraction (`digital_dash/needles.py`):** When a
  multi-child turning group's combined aspect is below `NEEDLE_ASPECT`,
  `_select_needle_tree` checks each descendant model's aspect against
  `NEEDLE_ASPECT` and extracts only the passing needle child model(s) onto
  `_Dials` (`[12] Needle`, `0.034286 deg/rpm`, clockwise), returning
  `_subtree(dash, needle) | {element}` so `[15] Hub` remains on the display
  surface and `[7] Redline_Icon` (`[8] Tach_Redline`, `z = -35`) stays visible
  in front of `Hub` instead of being covered by `_Dials` `NEEDLE_LIFT = 2.5 mm`.
  **Z-order & ceiling trade-off:** leaving `[15] Hub` on the display keeps its
  subtle bevel highlight stationary at rest pose (mean 9.46 EDRAM across its
  disc under rotation), `[12] Needle` on `_Dials` (`+2.5 mm`) draws over the
  narrow ring where it crosses `[8] Tach_Redline`, and the packaged vehicle
  clamps at `p42` (`6,200 RPM` redline) whereas the offline preview strip shows
  the `6,500 RPM` scene pose (above the `920..938 / 1050` = `6,133..6,253 RPM`
  `Redline_Icon` fade-in).
  `dash_tracks._is_excluded_track` excludes only `rotation.*` tracks on a
  partially excluded turning group so any non-rotation group track or sibling
  child track is never silently dropped.
- **Group-opacity pushdown & latent bug fix (`dash_tracks._flatten_groups`,
  `_extract_opacity_meter`):**
  - `_flatten_groups` now pushes a non-full group opacity curve onto direct
    static-opacity child models (scaling by child static opacity across active
    slides and recording the parent group in `opaque_ancestors` so
    `dash.drawables(opaque=...)` renders the child even when the parent group is
    `0%` at rest), moving `[7] Redline_Icon -> [8] Tach_Redline` alongside
    nested static `[18] RedlineGlow -> [20] RedlineCircle` onto 2 native
    `FORZA_Dashboard` layers (`bar_pieces: 1732 -> 0`, `rpm_pixels: 174992 -> 0`).
  - Fixed a latent bug in `_extract_opacity_meter` where a failed
    `_flatten_groups` did not set `has_unsupported = True` when `nested_curves`
    was non-empty, which could silently drop group opacity tracks.

### Full 416-Scene Replay & Paired Build Verification

- **416-scene Xbox replay (`01edea6e` before vs PR 1 after):**
  - Fallback scenes entering `plan.py:167`: **`65 -> 46`** (`-19`: active
    fallback `49 -> 46`, zero-pixel off-patch no-ops `16 -> 0`).
  - `METER_SHIFT_LIGHTS`: **`107/119 -> 119/119`** (100% native, 0 fallback).
  - `METER_TACH`: **`62/115 -> 69/115`** (`+7`: 6 off-patch no-ops +
    `fh1/VIP_Viper_13`).
  - **0 unintended diffs** across all `397` other scenes (all 13 existing
    needles, 62 native tachs, and 107 shift lights byte/plan-identical).
- **Paired 5-car builds & `render_compare diff` (`WIE_GTMF5_10@fm4`,
  `VIP_Viper_13@fh1`, `AUD_3_R18TDI_11@fm4`, `FER_F50GT_96@fh1`,
  `POR_26_GT1_98@fm4`):**
  - `5/5` archive lint ok in both before and after builds.
  - `AUD_3_R18TDI_11.chnk`, `FER_F50GT_96.chnk`, and `POR_26_GT1_98.chnk` are
    byte-identical (`sha256` match).
  - `render_compare diff`: `2 changed (0 drawn differently, 2 alike), 3 unchanged`
    (`WIE_GTMF5_10: 2.141 -> 2.141`, `VIP_Viper_13: 3.548 -> 3.548`).
- **Remaining open under `#506`:** 43 hand-keyframed MFD L-bars (design
  decision on projecting away Forza's rim jitter on `v3` wipe),
  `fh1/KOE_Agera_11` (non-monotonic rotating cyan/blue wedge),
  `fm4/LAM_Reventon_08` & `fh1/LAM_ReventonRoadster_09` (2D
  `GEARED_RPM_PROGRESS_BAR`), and `TEXT_CLOCK` `"12:00"` (`dash_scene.py:697`).
