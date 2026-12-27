# Lamp Audit Baseline (721-Car Roster)

This is the **pre-native** comparison at `4a60ab2a`. The counts describe
the old converter. For the current architecture see [lamp planning](lights.md#native-v4-ground-truth-lamp-planning-stage-3).
Section 8 covers running-to-brake contrast after the conversion.

---

## 1. Run Summary

- **Reference build audited (read-only):** `out/build` (721 cars, built at
  commit `4a60ab2a`, pre-#787/#788; see §6 for the 8-car `master` `b7888c44`
  delta).
- **Command:** `uv run dsff lamp_audit run --build <build> --out out/lamp-audit/baseline --jobs 8`
- **Resolution & views:** `400×225` zoomed rear (`yaw=168°`) and front
  (`yaw=12°`) crops, 4-layer front-to-back depth peeling with Forza `D3DCULL_CW`
  backface culling and exact `sqrt(linear)` EDRAM `7e3` `[0, 32)` compositing.
- **Shader parity:** 59/59 FH1 techniques (`max_rgb_err = 5.39e-7`,
  `max_a_err = 1.11e-16`) and 17/17 standard FM4 techniques (`<= 1e-6`)
  verified against `tools/re/forza_lens.py`'s Xenos GPU emulator over 25 random
  trials per technique (`tests/test_forza_render.py`).
- **Runtime:** `153.0 s` across 8 `jobpool` workers at Idle priority.
- **Totals:**
  - **Audited:** `721 / 721` (`175` FH1, `546` FM4), **errors:** `0`
  - **Any lamp flag:** `607 / 721` (`84.2%`: `163 / 175` FH1 = `93.1%`, `444 / 546` FM4 = `81.3%`)
  - **Clean passes (zero flags across all 8 states):** `114 / 721` (`15.8%`, e.g. `LOT_EspritTurbo_80`, `FER_330P4_67`, `KOE_Agera_11`, `ALF_8C_08`, `MER_300SL_54`, `AST_One77_10`, `POR_CaymanR_12`, `VIP_91_Viper_13`)
  - **Rear flagged:** `542 / 721` (`75.2%`)
  - **Front flagged:** `235 / 721` (`32.6%`)

---

## 2. Real-Game FM4 vs FH1 State Mapping

DSF drives lamps by `VehicleLights` bitmasks (`research/lights-re.md` §2):
`off=0`, `running=4` (`DaytimeRunning`), `brake=6` (`DaytimeRunning|Brakes`),
`reverse=36` (`DaytimeRunning|Reverse`, measured as pure `36 - 4` delta),
`front/running=5` (`DaytimeRunning|Headlights`, plus `DaytimeRunning=4`
daytime glare/cover check), and `indicator=24` (`Left|RightIndicator`, measured
as pure `24 - 0` delta).

Forza's race shaders differ between games (`research/forza-lenses-re.md` §1, §7):

- **FH1** has dedicated shader emission constants for running tails
  (`taillightst`, `taillight2s`, `drlred`, `drlbrakered`), brakes
  (`tail_light*`, `brinl`/`brinr`, `lindtailside`/`rindtailside`, `brkreverse`),
  reverse (`reverse_light*`, `brkreverse`), indicators (`indicator_left/right`,
  `linred`/`rinred`, `brinl`/`brinr`, `drlin*`, `slin*`), fog (`fogred`,
  `fogwhite`), DRL/sidelights (`drlwhite*`, `drlorange`, `slorange`), and
  headlamps (`oldhead`, `hidhead`, `xenonhead`, `fullbeam`), all scaled by
  texture alpha `A`. Every state compares directly (`mode="direct"`).
- **FM4** only has `brakeReverseAmount` (`tail_light*` = `BrakeColor_lin * brake * PWL(L)`,
  `reverse_light*` = `ReverseLightColor_lin * reverse * PWL(L)`); FM4 has no
  separate running-tail, headlamp, or indicator shader glow, whereas DSF lights
  FM4 tails dim on `0x18` (`running`), heads on `0x1D`, and indicators on
  `0x04`/`0x05`. To measure real-game DSF defects without false positives:
  - `rear/running` on FM4 (and FH1 `tail_light`-only cars): compares DSF
    `running` spatial mask, unlit bleed, and hue against Forza's `brake`
    spatial mask (excluding DSF brake-only `0x02` CHMSLs) at DSF's `0.2×`
    running level (`mode="fm4_proxy"`).
  - `front/running` on FM4 (and FH1 `head_light`-only cars): illuminates
    Forza's `head_light*` (or bare front reflectors when no `head_light*`
    exists) with uniform white (`alpha=1.0`, since FM4 `head_light` is opaque
    with no glow term and often carries unused `alpha=0.0` or dark chrome RGB
    in DXT5) behind Forza's exact `detail_glass_*` / `lights_glass` / `glass`
    `sqrt(linear)` stack (`mode="fm4_head_proxy"`). Checks spatial pattern,
    dead lamps, unlit bleed, hue/chroma, and daytime `0x1D` cover blocking /
    glare without penalizing uncalibrated FM4 intensity.
  - `indicator` on FM4: reports `mode="fm4_no_forza_state"` (not counted as
    tested against an unlit Forza shader); still flags stray DSF bleed onto
    non-lamp surfaces.

---

## 3. Pass / Flag Rates by State

| View / State | Tested | Flagged | Pass Rate | Notes |
|---|---:|---:|---:|---|
| `rear/off` | 719 | 107 | 85.1% | Unlit tone (`ΔL*`/`ΔE`), structure (`SSIM`), or non-lamp program |
| `rear/running` | 717 | 318 | 55.6% | FH1 direct + FM4 `0x18` spatial/bleed proxy |
| `rear/brake` | 717 | 312 | 56.5% | Direct Forza `brake` shader comparison |
| `rear/reverse` | 608 | 305 | 49.8% | Worst single state; massive FM4 whole-cluster bleed & 10–30× brightness |
| `rear/indicator` | 141 | 46 | 67.4% | FH1 native indicator cars (FM4 skips unlit shader) |
| `front/off` | 719 | 91 | 87.3% | Unlit optics/backing tone and structure |
| `front/running` | 700 | 168 | 76.0% | FH1 direct (`fullbeam`/`fogwhite` bleed + white washout) + FM4 head proxy |
| `front/indicator` | 157 | 20 | 87.3% | FH1 native front indicator cars |

---

## 4. Failure Taxonomy by Root-Cause Architecture Class

Cars can belong to multiple categories when distinct states fail for different
reasons. Counts below are unique cars per root-cause class (`rear` / `front`
split reflects each car's worst flagged view in that class).

| Root-Cause Class | Cars | Rear | Front | Primary Symptom & Converter Root Cause |
|---|---:|---:|---:|---|
| 1. `unlit_bleed_or_wrong_slot` | **464** | 412 | 52 | DSF illuminates pixels Forza leaves unlit: passive housing/lens flooded, FM4 `Lights` RGB/alpha mask dropped on `VehicleLights`, FH1 `fullbeam`/`fogwhite`/`fogred` bound to running/headlights, or full tailbar lit on reverse |
| 2. `detail_glass_optics_or_fallback` | **371** | 289 | 82 | Passive `detail_glass_*` lens layers mis-assigned as emitters or occluding backing lamps (380→371 cars co-occurring with bleed, dead backing lamps, or unlit optics fallback) |
| 3. `glow_8bit_clipping_or_scale` | **192** | 189 | 3 | Glow intensity mismatch (`< 0.25×` or `> 4×`): FM4 HDR `BrakeColor` (`ref p95 = 270–320` linear) crushed by 8-bit `lights` texture, and FM4 `reverse_light` glowing `10–30×` brighter than Forza's low `ReverseLightColor` |
| 4. `missing_or_wrong_lamp_slot` | **115** | 81 | 34 | Forza emitting chamber is completely dead (`>= 35%` to `100%` dark) in DSF: missing FH1 indicators (`indicator_*`, `linred`/`rinred`), dead reverse chambers, or missing FM4/FH1 headlamp slots |
| 5. `lights_glass_geometry_or_order` | **114** | 104 | 10 | `lights_glass` cover straddling multiple chambers, inverted draw order, or cover mesh itself glowing across the whole tailbar (`RUF_CTR2_95`, `ACU_NSX_97`, `BMW_850CSi_96`, `FER_512TR_91`) |
| 6. `hue_or_colour_mismatch` | **92** | 11 | 81 | Chromatic/hue mismatch: FH1 warm `oldhead` (`1.0, 0.90, 0.50` sRGB) and `slorange` washed out to flat neutral white in DSF, plus FH1 amber indicator hue shifts (`25–30°`) |
| 7. `backing_unlit_shading_mismatch` | **71** | 30 | 41 | Unlit (`off`) lamp backing/reflector tone (`ΔE >= 22`, `|ΔL*| >= 18`) or structure (`SSIM < 0.55`) mismatch from `PaintScale`/`CubeScale`/`AmbientColor` differences (`#422`, `JOS_JT1_10`) |
| 8. `lights_glass_cover_blocked` | **30** | 14 | 16 | High-opacity `lights_glass` cover (`GlassMaxOpacity` / `alpha`) blocks backing lamp emission (`drl_p95 < 0.12` on pre-#788 front covers, or dead rear lamps behind covers) |
| 9. `lights_gls_translucency_or_shader` | **27** | 19 | 8 | FH1 translucent `lights_gls_*` baked/unlit tone error (`CHR_Cuda426_71`, `FER_F50_95`) or `4–6×` brightness overshoot (`VW_RabbitGTI_84`, `HON_CRXsi_91`) |
| 10. `geometry_or_program_mismatch` | **3** | 2 | 1 | Lamp geometry converted to a non-lamp DSF shader (`MIT_HKS_06` front 99% `chrome`, `fer_f142_10` rear 28% `chassis`/`glass`) or unmapped indicator geometry (`SHE_CobraDaytona_65`) |

---

To identify outliers on a new build, run the audit in section 1, then
`uv run dsff lamp_audit sheet out/lamp-audit/baseline --build <build>`.
Use the new `summary.json` and per-car results for rankings. In this baseline
the worst reverse bleed was the FM4 RUF CTR2 (94% of the tested pixels).
The FH1 BMW M3 E30 illustrates the separate front problem, with 61%
bleed in the running state even though its rear passed every state.

## 5. Verification Against Known Issues & Sentinels

| Issue / Sentinel | Car (`media`, ID) | Rear | Front | Oracle Detection & Evidence |
|---|---|---:|---:|---|
| Straddling rear cover | `FER_512TR_91` (FM4, 358) | **2.24** | 0.00 | **Caught:** `rear/reverse unlit_bleed` (38%, 58px), `rear/reverse too_dim` (`0.12×`, ours `5.0` vs ref `41.45`), `rear/off unlit_structure` (`SSIM=0.499`). |
| `#275` Front amber/head swap | `DOD_StealthTurbo_96` (FM4, 340) | **3.98** | **1.64** | **Caught:** `front/running dead_lamp` (47%, ref=974px vs ours=521px) + rear bleed. |
| `#275` Front amber/head swap | `FOR_MustangGT_05` (FM4, 406) | **7.06** | **9.38** | **Caught:** `front/running dead_lamp` (100% on Forza `head_light`) + `unlit_bleed` (100%, 705px on `textured_reflector` headlamps). |
| `#416` Viper GTS-R daytime blobs | `DOD_126_ViperGTSR_03` (FM4, 330) | **3.00** | 0.00* | **Caught on rear:** `rear/running dead_lamp` (46%) + `unlit_bleed` (50%). *On `front/running`, raw metrics record `drl_lit_px=1600`, `drl_p95=1.512`, `ours_p95=17.93` (`4.04×` proxy); FM4 has no native headlamp intensity so daytime glare area vs vanilla is recorded in raw metrics rather than flagged as an FM4 shader mismatch. |
| `#563` FH1 `fogred` glowing while rolling | `NIS_GTR_12` (FH1, 33) | **2.49** | 0.00 | **Caught:** `rear/running unlit_bleed` (11%, 103px centre bumper `fogred`), `rear/brake unlit_bleed` (10%, 128px), `rear/running too_dim` (`0.22×`). |
| `#563` FH1 `fogred` / indicator bleed | `FER_F430Scuderia_07` (FH1, 376) | **1.96** | **0.88** | **Caught:** `rear/indicator unlit_bleed` (41%, 54px) + `hue_mismatch` on front/reverse. |
| `#563` FH1 `fogred` / rear bleed | `HON_CivicR_04` (FH1, 17) | **5.75** | **1.82** | **Caught:** `rear/indicator unlit_bleed` (82%, 243px), `rear/reverse unlit_bleed` (55%), `front/running unlit_bleed` (54%). |
| `#422` Fitted rear glow vs Forza | `HOL_1_CommodoreVE_11` (FM4, 422) | **3.52** | **0.53** | **Caught:** `rear/reverse too_bright` (`7.95×`, ours `3.42` vs ref `0.43`), `unlit_bleed` (40%), `spatial_mismatch`. |
| `#422` Fitted rear glow / unlit tone | `JOS_JT1_10` (FM4, 462) | **1.01** | 0.00 | **Caught:** `rear/off unlit_tone` (`ΔE=30.4`, `ΔL* = +14.3`). |
| `#422` Fitted rear glow | `CIT_DS3Racing_11` (FH1, 326) | **7.79** | 0.00 | **Caught:** `rear/brake unlit_bleed` (41%, 467px), `rear/indicator` (53%), `rear/running` (30%). |
| `#422` Fitted rear glow | `BMW_M3GTR_05` (FM4, 122) | **9.09** | 0.00 | **Caught:** `rear/reverse unlit_bleed` (70%, 511px), `too_bright` (`5.76×`), `rear/brake` bleed (16%). |
| `#371` Reference parity sentinel | `FER_F50_95` (FH1, 377) | **0.75** | **4.13** | Exact Forza shader fixes F50 rear (`render_compare` `day` rear score `0.00`); audit flags `rear/off unlit_tone` (`ΔE=22.6`) and `front/running dead_lamp` (77%). |
| Fixed sentinel (#784) | `LOT_EspritTurbo_80` (FM4, 500) | 0.00 | 0.00 | **Clean pass** across all 8 states. |
| Fixed rear sentinel (#783/#784) | `BMW_M3E30_91` (FH1, 1) | 0.00 | **11.41** | **Rear clean pass**; front catches `fullbeam` + bumper `head_light` fog bleed (61%, 1167px) and white washout over warm `oldhead`. |

---

## 6. 8-Car `master` (`b7888c44`) vs `4a60ab2a` Delta

Building the 8 sentinel cars at `master` (`b7888c44`, which includes `#787`/`#788`
front `lights_glass` cover unlocking) and running `lamp_audit` (`out/lamp-audit/master-delta`,
`3.3 s`) shows the exact effect of recent `master` changes:

| Car | Game | `4a60ab2a` (R / F) | `b7888c44` (R / F) | Delta Explanation |
|---|---|---:|---:|---|
| `FER_512TR_91` | FM4 | `2.24 / 0.00` | `2.24 / 0.00` | Unchanged; rear reverse bleed/dimming & unlit structure persist |
| `BMW_M635CSi_84` | FM4 | `1.86 / 0.00` | `1.86 / 0.20` | `#788` unlocked front cover → mild `front/running drl_glare(0.204)` |
| `BMW_M3E30_91` | FH1 | `0.00 / 11.41` | `0.00 / 12.41` | `#788` unlocked bumper fog `lights_glass` cover → bumper `head_light` bleed brighter (`unlit_bleed 9.73→10.13`) |
| `LOT_EspritTurbo_80` | FM4 | `0.00 / 0.00` | `0.00 / 0.00` | Unchanged clean pass |
| `LAN_037Stradale_82` | FM4 | `3.53 / 0.00` | `3.53 / 0.00` | Unchanged (`rear/brake` bleed + `rear/reverse too_bright 4.45×`) |
| `FER_F50_95` | FH1 | `0.75 / 4.13` | `0.75 / 4.13` | Unchanged (`rear/off` tone + `front/running dead_lamp`) |
| `HOL_1_CommodoreVE_11` | FM4 | `3.52 / 0.53` | `3.52 / 0.53` | Unchanged (`rear/reverse too_bright 7.95×` + bleed) |
| `MAZ_RX7_90` | FM4 | `3.67 / 0.00` | `3.67 / 0.00` | Unchanged (`rear/reverse` + `rear/brake` cover bleed) |

---

## 7. Following up the baseline

The two largest categories involved illuminating passive optics and
mixing functions in the same slot. See [lamp planning](lights.md) for
the emitter and cover paths and [Forza lens shaders](forza-lenses-re.md)
for the source masks and colour math. The table in section 5 identifies
controls for #275, #371, #416, #422 and #563.

## 8. Running-to-brake contrast after the native lamp conversion (#820)

The brake score compares braking with lamps off. To check what changes when
the running lights are already on, run a fresh audit and read
`views.rear.brake.running_to_brake` in the per-car JSON.

```sh
uv run dsff lamp_audit run --build <build> --out out/contrast --cars NIS_Fairlady432Z_69 --size 960x540
```

Sample reference rear lamp pixels with brake-minus-off above the existing
0.03 linear floor in any channel and a change from running to braking.
This excludes steady lights and keeps weak increments and missing port
pixels. `ref_running_px` counts those also lit above the floor while running.
FM4 has no running emission, so its reference starts dark even when DSF lights
the tail. The comparison adds no score or flag.

`delta_linear_r` and `delta_r8` are medians of signed per-pixel differences.
The latter uses the DSF scene clamp, daylight tone map (exposure 1.7, white 5),
grade and sRGB rounding on each frame separately, without bloom or grain
([lights-re.md](lights-re.md), §1). The individual frame medians can come
from different pixels.

**Fairlady Z 432, confirmed-static.** The FH1 car's `ShaderSettings.xml` sets
`GlassMaxOpacity=0.8` on `lights_gls_tail_light`. The upper rectangles use
`lights_gls_taillight2S`, whose opacity is 1. Its texel alpha A masks emission.
The inner `taillight2S` (0.4 to 1.5 linear red) is hidden. The outer shader
uses the shared 0.5 and 0.7 colours, linearised to 0.214041 and 0.447988
([forza-lenses-re.md](forza-lenses-re.md), §§1, 7, 13). DSF slot 0x18 levels
0.2 and 1 select these endpoints in `FORZA_LampBacking_LOD1`. The predicted
increase is A × 0.233947.

At 960×540 on build `9e7c2aa0`, the outer material covers all 10,101 sampled
reference pixels and 10,097 in the port. Median A is 0.600 vs 0.592. The
linear red changes are 0.14037 vs 0.13854. Both give off/running/braking red
medians of 219/228/233 and a paired change of 4. Removing reflections in the
port leaves 4. Removing direct light gives 37 on both sides. At the audit
angle with only the key power changed from 0.96 to ClearDay's red intensity
of 3, both give 0 as the grade saturates. This isolates the lighting input.
It does not reconstruct either game's scene.

**Confirmed-runtime in DSF.** Headless run `vm1-20261220-161250`, ID 576,
left upper lamp, `6throttle` to `2brake` crops, gave median red 235 to 235 by
day and 139 to 170 at dusk. At rest the player's brakes are on regardless of
`setLights` ([lights.md](lights.md), “Player vs traffic control”). FH1's own
daytime tails start off ([forza-recomp.md](forza-recomp.md), §4.2, Viper).
The matched reference measures the authored two-state response under DSF
conditions. No FH1 Fairlady frame or live pre-grade DSF buffer was captured.
