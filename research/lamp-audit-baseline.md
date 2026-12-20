# Lamp Audit Baseline (721-Car Roster)

Stage 1 baseline of the lamp architecture overhaul: every ported car in the
721-car roster compared against the exact decoded Forza Xbox 360 race pixel
shader reference (`src/dsfforza/harness/forza_render.py` + `car_render.py`,
`research/forza-lenses-re.md` §1, §2, §7) via `dsff lamp_audit`.

Zero converter changes were made for this baseline; it is the objective
measuring stick for Stages 2–4.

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

### 4.1 `unlit_bleed_or_wrong_slot` — 464 cars (412 rear, 52 front)

The dominant failure mode across both FM4 and FH1. Visually confirmed on the
contact sheets: crisp LED strips/rings (`LAM_GallardoLP570_11`,
`BEN_PMContinental_11`, `SEA_LeonCupraR_10`, `LAM_Miura_06`) flood the entire
taillight cluster in DSF, full-width tailbars light up white on reverse
(`RUF_CTR2_95`, `ACU_NSX_97`, `TOY_Supra20GT_92`), and FH1 `fullbeam` /
`fogwhite` chambers light up on normal headlights (`BMW_M3E30_91`,
`FOR_RS200Evolution_87`, `FER_250GT_60`, `FER_GTO_84`).

Worst 20:
1. `RUF_CTR2_95` (FM4, ID 855) — `rear/reverse` `unlit_bleed` (19.54): 94% (2345px) DSF lit where Forza is off
2. `ACU_NSX_97` (FM4, ID 48) — `rear/reverse` `unlit_bleed` (17.46): 84% (2095px) DSF lit where Forza is off
3. `TOY_Supra20GT_92` (FM4, ID 691) — `rear/reverse` `unlit_bleed` (12.94): 88% (1553px) DSF lit where Forza is off
4. `SEA_LeonCupraR_10` (FM4, ID 653) — `rear/brake` `unlit_bleed` (12.53): 82% (1503px) DSF lit where Forza is off
5. `BMW_850CSi_96` (FM4, ID 784) — `rear/brake` `unlit_bleed` (11.85): 59% (1422px) DSF lit where Forza is off
6. `LAM_GallardoLP570_11` (FH1, ID 474) — `rear/brake` `unlit_bleed` (11.61): 81% (1393px) DSF lit where Forza is off
7. `BEN_PMContinental_11` (FM4, ID 776) — `rear/brake` `unlit_bleed` (11.19): 78% (1343px) DSF lit where Forza is off
8. `HON_NSXR_92` (FM4, ID 442) — `rear/reverse` `unlit_bleed` (10.68): 66% (1282px) DSF lit where Forza is off
9. `LAM_Miura_06` (FM4, ID 477) — `rear/brake` `unlit_bleed` (10.05): 71% (1206px) DSF lit where Forza is off
10. `BMW_M3E30_91` (FH1, ID 1) — `front/running` `unlit_bleed` (9.72): 61% (1167px) DSF lit where Forza is off
11. `FOR_RS200Evolution_87` (FH1, ID 410) — `front/running` `unlit_bleed` (9.43): 54% (1132px) DSF lit where Forza is off
12. `VOL_XC70_12` (FH1, ID 709) — `front/running` `unlit_bleed` (9.39): 80% (1127px) DSF lit where Forza is off
13. `MER_1_CClass_11` (FM4, ID 532) — `rear/brake` `unlit_bleed` (9.38): 77% (1126px) DSF lit where Forza is off
14. `NIS_240SX_94` (FM4, ID 569) — `rear/brake` `unlit_bleed` (9.14): 47% (1097px) DSF lit where Forza is off
15. `FER_250GT_60` (FH1, ID 349) — `front/running` `unlit_bleed` (9.11): 49% (1093px) DSF lit where Forza is off
16. `FER_360_99` (FM4, ID 354) — `rear/running` `unlit_bleed` (8.95): 76% (1074px) DSF lit where Forza is off
17. `BMW_E36M3_97` (FM4, ID 116) — `rear/reverse` `unlit_bleed` (8.82): 84% (1058px) DSF lit where Forza is off
18. `HON_CivicSi_06` (FM4, ID 429) — `rear/running` `unlit_bleed` (8.61): 76% (1033px) DSF lit where Forza is off
19. `SUB_WRXSTi_08` (FM4, ID 670) — `rear/reverse` `unlit_bleed` (8.50): 89% (1020px) DSF lit where Forza is off
20. `REN_Clio_03` (FM4, ID 629) — `rear/reverse` `unlit_bleed` (8.47): 82% (1016px) DSF lit where Forza is off

### 4.2 `detail_glass_optics_or_fallback` — 371 cars (289 rear, 82 front)

Passive `detail_glass_red` / `detail_glass_amber` / `detail_glass_clear`
outer lenses either absorbing the lamp slot (causing full-lens flooding instead
of masked backing emission) or blocking/missing the underlying chamber.

Worst 20:
1. `CHE_CorvetteStingray_67` (FH1, ID 311) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=276px, ours=0px)
2. `DOD_ChargerRT_69` (FH1, ID 335) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=266px, ours=0px)
3. `TOY_SupraRZ_98` (FH1, ID 2) — `rear/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=183px, ours=60px)
4. `FER_California_09` (FH1, ID 368) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=140px, ours=12px)
5. `AST_V12Zagato_12` (FH1, ID 68) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=340px, ours=0px)
6. `BMW_Z4sDrive28i_12` (FH1, ID 204) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=348px, ours=0px)
7. `FER_Dino246_69` (FH1, ID 369) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=99px, ours=0px)
8. `NIS_Versa_09` (FM4, ID 593) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=164px, ours=0px)
9. `PEU_207Super2000_07` (FM4, ID 609) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=453px, ours=0px)
10. `SHE_Series1_99` (FM4, ID 659) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=291px, ours=0px)
11. `BMW_Z8_00` (FM4, ID 209) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=144px, ours=7px)
12. `cad_ctsvcoupe_11` (FH1, ID 247) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=482px, ours=0px)
13. `FOR_GT40_66` (FH1, ID 402) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=468px, ours=0px)
14. `LOT_Elise_99` (FM4, ID 498) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=91px, ours=0px)
15. `PON_GTOJudge_69` (FH1, ID 619) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=326px, ours=0px)
16. `CHR_Cuda426_71` (FH1, ID 7) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=238px, ours=0px)
17. `FER_250GT_60` (FH1, ID 349) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=178px, ours=0px)
18. `FOR_MustangGT_05` (FM4, ID 406) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=288px, ours=705px)
19. `TOY_RAV4Sport_04` (FH1, ID 688) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=152px, ours=0px)
20. `MAZ_Miata_94` (FH1, ID 519) — `front/running` `dead_lamp` (3.13): 90% Forza lit pixels dead in DSF (ref=504px, ours=53px)

### 4.3 `glow_8bit_clipping_or_scale` — 192 cars (189 rear, 3 front)

Two opposing scale errors: (a) FM4 race cars with HDR `BrakeColor` (up to
`ref p95 = 320` linear) crushed to `~1–3` in DSF, and (b) FM4 `reverse_light`
driven `10–30×` brighter than Forza's low `ReverseLightColor` (`ref p95 ~ 0.07–0.28`
vs DSF `1.3–7.4`).

Worst 20:
1. `MAZ_16_B09_10` (FM4, ID 512) — `rear/brake` `too_dim` (6.25): glow ratio=0.01x (ours p95=2.939 vs ref=320.499)
2. `LEX_1_SC430_10` (FM4, ID 489) — `rear/brake` `too_dim` (6.25): glow ratio=0.00x (ours p95=0.769 vs ref=273.665)
3. `HYU_GenesisCoupeForza_10` (FM4, ID 448) — `rear/reverse` `too_bright` (4.00): glow ratio=18.40x (ours p95=1.308 vs ref=0.071)
4. `FOR_MustangSVTCobraR_93` (FM4, ID 409) — `rear/reverse` `too_bright` (4.00): glow ratio=16.96x (ours p95=4.641 vs ref=0.274)
5. `SUB_S204_06` (FM4, ID 667) — `rear/reverse` `too_bright` (4.00): glow ratio=19.95x (ours p95=3.825 vs ref=0.192)
6. `SAA_93Aero_02` (FM4, ID 637) — `rear/reverse` `too_bright` (4.00): glow ratio=29.22x (ours p95=3.941 vs ref=0.135)
7. `SUB_WRXSTi_05` (FM4, ID 669) — `rear/reverse` `too_bright` (4.00): glow ratio=25.72x (ours p95=3.631 vs ref=0.141)
8. `POR_26_GT1_98` (FM4, ID 814) — `rear/reverse` `too_bright` (4.00): glow ratio=17.95x (ours p95=7.426 vs ref=0.414)
9. `MIT_HKS_06` (FM4, ID 557) — `rear/reverse` `too_bright` (4.00): glow ratio=19.73x (ours p95=3.314 vs ref=0.168)
10. `HYU_GenesisCoupe_10` (FM4, ID 446) — `rear/reverse` `too_bright` (4.00): glow ratio=17.61x (ours p95=1.262 vs ref=0.072)
11. `POR_911GT2_95` (FM4, ID 823) — `rear/reverse` `too_bright` (3.90): glow ratio=15.61x (ours p95=2.464 vs ref=0.158)
12. `DET_Pantera_71` (FM4, ID 327) — `rear/reverse` `too_bright` (3.83): glow ratio=15.31x (ours p95=1.725 vs ref=0.113)
13. `SCI_tC_12` (FM4, ID 798) — `rear/reverse` `too_bright` (3.51): glow ratio=14.03x (ours p95=2.055 vs ref=0.147)
14. `HYU_TuscaniElisa_03` (FM4, ID 451) — `rear/reverse` `too_bright` (3.22): glow ratio=12.88x (ours p95=2.598 vs ref=0.202)
15. `BMW_M3Design_08` (FM4, ID 728) — `rear/reverse` `too_bright` (3.15): glow ratio=12.59x (ours p95=1.308 vs ref=0.104)
16. `HON_PreludeSiR_00` (FM4, ID 444) — `rear/reverse` `too_bright` (3.00): glow ratio=11.99x (ours p95=2.749 vs ref=0.229)
17. `NIS_SilviaKs_94` (FM4, ID 585) — `rear/reverse` `too_bright` (2.92): glow ratio=11.68x (ours p95=2.426 vs ref=0.208)
18. `MCL_F1_93` (FM4, ID 528) — `rear/brake` `too_bright` (2.85): glow ratio=11.42x (ours p95=2.754 vs ref=0.241)
19. `VW_PoloGTI_11` (FM4, ID 782) — `rear/reverse` `too_bright` (2.79): glow ratio=11.17x (ours p95=3.165 vs ref=0.283)
20. `BEN_PMContinental_11` (FM4, ID 776) — `rear/reverse` `too_bright` (2.67): glow ratio=10.67x (ours p95=0.941 vs ref=0.088)

### 4.4 `missing_or_wrong_lamp_slot` — 115 cars (81 rear, 34 front)

Forza chambers that emit cleanly in the decoded race shader receive no matching
DSF `VehicleLights` slot (`ours=0px`). Includes FH1 `linred`/`rinred` /
`indicator_*` rear turn signals, dead reverse lamps, and unmapped front lamps
(including NASCAR/prototype `textured_reflector`-only fronts and hidden-headlamp
muscle cars).

Worst 20:
1. `CHE_CorvetteStingray_67` (FH1, ID 311) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=276px, ours=0px)
2. `DOD_ChargerRT_69` (FH1, ID 335) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=266px, ours=0px)
3. `MAZ_Miata_94` (FH1, ID 519) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=159px, ours=0px)
4. `TOY_SupraRZ_98` (FH1, ID 2) — `rear/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=183px, ours=60px)
5. `FER_California_09` (FH1, ID 368) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=140px, ours=12px)
6. `FOR_FocusZX4_05` (FH1, ID 400) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=542px, ours=0px)
7. `POR_16_RSSpyder_08` (FM4, ID 810) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=1877px, ours=0px)
8. `AST_V12Zagato_12` (FH1, ID 68) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=340px, ours=0px)
9. `BMW_Z4sDrive28i_12` (FH1, ID 204) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=348px, ours=0px)
10. `FER_Dino246_69` (FH1, ID 369) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=99px, ours=0px)
11. `FOR_Explorer_10` (FH1, ID 393) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=328px, ours=0px)
12. `NIS_Versa_09` (FM4, ID 593) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=164px, ours=0px)
13. `PEU_207Super2000_07` (FM4, ID 609) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=453px, ours=0px)
14. `SHE_Series1_99` (FM4, ID 659) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=291px, ours=0px)
15. `BMW_Z8_00` (FM4, ID 209) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=144px, ours=7px)
16. `cad_ctsvcoupe_11` (FH1, ID 247) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=482px, ours=0px)
17. `FOR_GT40_66` (FH1, ID 402) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=468px, ours=0px)
18. `LOT_Elise_99` (FM4, ID 498) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=91px, ours=0px)
19. `CHE_2_MonteCarloSS_11` (FM4, ID 253) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=2878px, ours=0px)
20. `FOR_1_Fusion_11` (FM4, ID 387) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=3322px, ours=0px)

### 4.5 `lights_glass_geometry_or_order` — 114 cars (104 rear, 10 front)

Cars with a `lights_glass` cover over multiple chambers where the cover either
takes a single `VehicleLights` slot (lighting the whole bar on reverse/brake),
straddles chambers, or draws in wrong order relative to the backing (`FER_512TR_91`,
`RUF_CTR2_95`, `ACU_NSX_97`, `HON_NSXR_92`, `BMW_850CSi_96`).

Worst 20:
1. `RUF_CTR2_95` (FM4, ID 855) — `rear/reverse` `unlit_bleed` (19.54): 94% (2345px) DSF lit where Forza is off
2. `ACU_NSX_97` (FM4, ID 48) — `rear/reverse` `unlit_bleed` (17.46): 84% (2095px) DSF lit where Forza is off
3. `BMW_850CSi_96` (FM4, ID 784) — `rear/brake` `unlit_bleed` (11.85): 59% (1422px) DSF lit where Forza is off
4. `HON_NSXR_92` (FM4, ID 442) — `rear/reverse` `unlit_bleed` (10.68): 66% (1282px) DSF lit where Forza is off
5. `BMW_M3E30_91` (FH1, ID 1) — `front/running` `unlit_bleed` (9.72): 61% (1167px) DSF lit where Forza is off
6. `NIS_240SX_94` (FM4, ID 569) — `rear/brake` `unlit_bleed` (9.14): 47% (1097px) DSF lit where Forza is off
7. `FER_360_99` (FM4, ID 354) — `rear/running` `unlit_bleed` (8.95): 76% (1074px) DSF lit where Forza is off
8. `BMW_E36M3_97` (FM4, ID 116) — `rear/reverse` `unlit_bleed` (8.82): 84% (1058px) DSF lit where Forza is off
9. `SUZ_Liana_02` (FM4, ID 671) — `rear/brake` `unlit_bleed` (7.53): 78% (904px) DSF lit where Forza is off
10. `HON_NSXR_05` (FM4, ID 441) — `rear/reverse` `unlit_bleed` (6.62): 60% (794px) DSF lit where Forza is off
11. `BMW_M5E39_03` (FM4, ID 140) — `rear/reverse` `unlit_bleed` (6.42): 78% (770px) DSF lit where Forza is off
12. `HON_CivicSi_99` (FM4, ID 430) — `rear/reverse` `unlit_bleed` (6.40): 60% (768px) DSF lit where Forza is off
13. `POR_996GT3_04` (FM4, ID 829) — `rear/reverse` `unlit_bleed` (6.19): 84% (743px) DSF lit where Forza is off
14. `MER_C32AMG_04` (FM4, ID 534) — `rear/reverse` `unlit_bleed` (5.58): 73% (670px) DSF lit where Forza is off
15. `NIS_SkylineGTRVspec_95` (FM4, ID 588) — `rear/reverse` `unlit_bleed` (5.53): 87% (663px) DSF lit where Forza is off
16. `LOT_Elise111S_05` (FM4, ID 497) — `rear/reverse` `unlit_bleed` (5.20): 82% (624px) DSF lit where Forza is off
17. `EAG_Talon_98` (FM4, ID 347) — `rear/reverse` `unlit_bleed` (4.80): 73% (576px) DSF lit where Forza is off
18. `PON_TransAmGTA_87` (FM4, ID 625) — `rear/brake` `unlit_bleed` (4.73): 38% (568px) DSF lit where Forza is off
19. `PEU_207RC_07` (FM4, ID 608) — `rear/brake` `unlit_bleed` (4.50): 70% (540px) DSF lit where Forza is off
20. `FER_355Berlinetta_94` (FM4, ID 352) — `rear/running` `unlit_bleed` (4.30): 72% (516px) DSF lit where Forza is off

### 4.6 `hue_or_colour_mismatch` — 92 cars (11 rear, 81 front)

Dominated by FH1 front headlamps (`oldhead` warm halogen colour `(1.0, 0.90, 0.50)`
sRGB → `(1.0, 0.787, 0.214)` linear, plus `slorange` amber sidelights) washed
out to pure neutral white in DSF, and FH1 indicator hue shifts (`25–30°`).

Worst 20:
1. `FER_355Challenge_95` (FH1, ID 353) — `front/running` `hue_mismatch` (2.31): hue_err=36.5deg chroma_err=0.578
2. `JAG_Etype_61` (FH1, ID 457) — `front/running` `hue_mismatch` (2.13): hue_err=63.9deg chroma_err=0.111
3. `LAM_SestoElemento_11` (FH1, ID 483) — `front/running` `hue_mismatch` (1.82): hue_err=0.0deg chroma_err=0.455
4. `INF_IPLGCoupe_12` (FH1, ID 454) — `rear/indicator` `hue_mismatch` (1.64): hue_err=24.7deg chroma_err=0.411
5. `PAG_ZondaR_10` (FH1, ID 601) — `front/running` `hue_mismatch` (1.59): hue_err=0.0deg chroma_err=0.397
6. `MIN_Coopers_11` (FH1, ID 548) — `front/running` `hue_mismatch` (1.58): hue_err=0.0deg chroma_err=0.396
7. `LEX_ISF_09` (FH1, ID 12) — `front/running` `hue_mismatch` (1.52): hue_err=0.0deg chroma_err=0.379
8. `BMW_M3E30_91` (FH1, ID 1) — `front/running` `hue_mismatch` (1.45): hue_err=0.0deg chroma_err=0.363
9. `VOL_XC70_12` (FH1, ID 709) — `front/running` `hue_mismatch` (1.42): hue_err=0.0deg chroma_err=0.355
10. `CHE_Corvair_69` (FM4, ID 785) — `rear/reverse` `hue_mismatch` (1.36): hue_err=0.0deg chroma_err=0.339
11. `RUF_Yellowbird_87` (FH1, ID 636) — `front/running` `hue_mismatch` (1.32): hue_err=0.0deg chroma_err=0.330
12. `FOR_GT_05` (FH1, ID 403) — `front/indicator` `hue_mismatch` (1.30): hue_err=29.3deg chroma_err=0.326
13. `LAM_LP6704SV_10` (FH1, ID 475) — `front/running` `hue_mismatch` (1.30): hue_err=0.0deg chroma_err=0.325
14. `FOR_TaurusSHO_10` (FH1, ID 414) — `front/indicator` `hue_mismatch` (1.30): hue_err=29.1deg chroma_err=0.325
15. `AST_DBR1_58` (FH1, ID 63) — `front/running` `hue_mismatch` (1.28): hue_err=0.0deg chroma_err=0.319
16. `CHE_CorvetteZR1_09` (FH1, ID 314) — `front/indicator` `hue_mismatch` (1.25): hue_err=27.7deg chroma_err=0.313
17. `DOD_ChallengerSRT8392_12` (FH1, ID 8) — `front/indicator` `hue_mismatch` (1.22): hue_err=26.8deg chroma_err=0.306
18. `DOD_ChargerSRT8_12` (FH1, ID 337) — `front/indicator` `hue_mismatch` (1.22): hue_err=26.6deg chroma_err=0.304
19. `CHE_CamaroSS_69` (FH1, ID 294) — `front/indicator` `hue_mismatch` (1.21): hue_err=26.3deg chroma_err=0.302
20. `DOD_ChargerRT_69` (FH1, ID 335) — `front/indicator` `hue_mismatch` (1.20): hue_err=26.0deg chroma_err=0.299

### 4.7 `backing_unlit_shading_mismatch` — 71 cars (30 rear, 41 front)

Unlit (`off`) lamp housing/backing tone (`ΔE >= 22`, `|ΔL*| >= 18`) or
structural detail (`SSIM < 0.55`) mismatches where DSF's baked unlit albedo
diverges from Forza's `PaintScale`/`CubeScale`/`AmbientColor` shading.

Worst 20:
1. `SUB_WRXSTi_04` (FM4, ID 668) — `front/off` `unlit_structure` (1.84): unlit SSIM=-0.063 struct=-0.459
2. `MAZ_16_B09_10` (FM4, ID 512) — `rear/off` `unlit_structure` (1.66): unlit SSIM=-0.003 struct=0.810
3. `MAZ_16_B09_09` (FM4, ID 511) — `rear/off` `unlit_structure` (1.66): unlit SSIM=-0.002 struct=0.763
4. `DOD_2_ViperCC_08` (FM4, ID 331) — `rear/off` `unlit_structure` (1.16): unlit SSIM=0.163 struct=-0.335
5. `POR_26_GT1_98` (FM4, ID 814) — `rear/off` `unlit_tone` (1.04): unlit dE=31.1 dL=+18.9 (L* 47.6 vs 28.6)
6. `JOS_JT1_10` (FM4, ID 462) — `rear/off` `unlit_tone` (1.01): unlit dE=30.4 dL=+14.3 (L* 37.1 vs 22.9)
7. `MIT_HKS_06` (FM4, ID 557) — `front/off` `unlit_tone` (0.94): unlit dE=24.8 dL=+23.4 (L* 59.9 vs 36.5)
8. `POR_550ASpyder_56` (FM4, ID 818) — `front/off` `unlit_tone` (0.93): unlit dE=26.0 dL=-23.2 (L* 34.4 vs 57.6)
9. `SAA_99Turbo_78` (FM4, ID 639) — `front/off` `unlit_tone` (0.91): unlit dE=23.1 dL=+22.7 (L* 51.0 vs 28.4)
10. `AMC_Gremlin_73` (FM4, ID 848) — `front/off` `unlit_tone` (0.87): unlit dE=24.6 dL=+21.8 (L* 51.3 vs 29.5)
11. `AUD_R8LMS_09` (FM4, ID 87) — `rear/off` `unlit_tone` (0.87): unlit dE=26.1 dL=-13.0 (L* 17.2 vs 30.1)
12. `POR_911GT2_95` (FM4, ID 823) — `rear/off` `unlit_tone` (0.87): unlit dE=26.1 dL=+14.2 (L* 35.8 vs 21.6)
13. `FER_F40Competizione_89` (FH1, ID 374) — `rear/off` `unlit_tone` (0.86): unlit dE=25.7 dL=-10.1 (L* 20.4 vs 30.5)
14. `BMW_507_59` (FM4, ID 840) — `rear/off` `unlit_tone` (0.83): unlit dE=24.9 dL=+8.1 (L* 28.3 vs 20.2)
15. `CAD_6_LMP_02` (FM4, ID 223) — `rear/off` `unlit_tone` (0.82): unlit dE=24.5 dL=+10.1 (L* 48.5 vs 38.4)
16. `PON_GTO_65` (FM4, ID 745) — `rear/off` `unlit_tone` (0.82): unlit dE=24.5 dL=+15.8 (L* 32.3 vs 16.5)
17. `GMC_YukonXL_01` (FH1, ID 418) — `front/off` `unlit_tone` (0.79): unlit dE=22.3 dL=-19.8 (L* 25.9 vs 45.7)
18. `FER_F40_87` (FH1, ID 373) — `rear/off` `unlit_tone` (0.79): unlit dE=23.7 dL=-9.9 (L* 20.7 vs 30.6)
19. `CHE_4_CorvetteC6R_06` (FM4, ID 256) — `rear/off` `unlit_tone` (0.79): unlit dE=23.6 dL=+10.6 (L* 22.1 vs 11.5)
20. `TOY_2000GT_69` (FM4, ID 26) — `front/off` `unlit_tone` (0.78): unlit dE=20.7 dL=+19.4 (L* 40.5 vs 21.0)

### 4.8 `lights_glass_cover_blocked` — 30 cars (14 rear, 16 front)

High-opacity `lights_glass` covers blocking underlying lamps (note: the 16
front cars here are from the `4a60ab2a` pre-#788 build; `#788` unlocked front
covers on `master`, see §6).

Worst 20:
1. `PEU_207RC_07` (FM4, ID 608) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=450px, ours=0px)
2. `BMW_2002Turbo_73` (FH1, ID 110) — `rear/reverse` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=363px, ours=0px)
3. `TOY_MR2SC_89` (FM4, ID 685) — `front/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=479px, ours=0px)
4. `LAM_Countach_88` (FH1, ID 470) — `rear/running` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=246px, ours=0px)
5. `LAN_Delta_92` (FH1, ID 486) — `front/indicator` `dead_lamp` (3.49): 100% Forza lit pixels dead in DSF (ref=276px, ours=1px)
6. `TES_RoadsterS_11` (FM4, ID 747) — `front/running` `front_cover_blocked` (2.80): front lights_glass blocks daytime 0x1D glow (drl_p95=0.000 < 0.12)
7. `FIA_Coupe_00` (FM4, ID 766) — `front/running` `front_cover_blocked` (2.80): front lights_glass blocks daytime 0x1D glow (drl_p95=0.000 < 0.12)
8. `RUF_CTR2_95` (FM4, ID 855) — `front/running` `front_cover_blocked` (2.80): front lights_glass blocks daytime 0x1D glow (drl_p95=0.000 < 0.12)
9. `AUD_RS2_95` (FM4, ID 89) — `front/running` `front_cover_blocked` (2.80): front lights_glass blocks daytime 0x1D glow (drl_p95=0.000 < 0.12)
10. `MAS_Ghibli_97` (FM4, ID 843) — `front/running` `front_cover_blocked` (2.77): front lights_glass blocks daytime 0x1D glow (drl_p95=0.002 < 0.12)
11. `DOD_ShelbyOmniGLHS_86` (FM4, ID 765) — `front/running` `front_cover_blocked` (2.67): front lights_glass blocks daytime 0x1D glow (drl_p95=0.009 < 0.12)
12. `FER_365GTB4_68` (FM4, ID 356) — `front/running` `front_cover_blocked` (2.62): front lights_glass blocks daytime 0x1D glow (drl_p95=0.012 < 0.12)
13. `ALF_155_92` (FM4, ID 773) — `front/running` `front_cover_blocked` (2.41): front lights_glass blocks daytime 0x1D glow (drl_p95=0.026 < 0.12)
14. `VOL_850_97` (FM4, ID 799) — `front/running` `front_cover_blocked` (2.40): front lights_glass blocks daytime 0x1D glow (drl_p95=0.027 < 0.12)
15. `TOY_SupraRZ_98` (FH1, ID 2) — `front/running` `front_cover_blocked` (2.10): front lights_glass blocks daytime 0x1D glow (drl_p95=0.047 < 0.12)
16. `DOD_Coronet_67` (FM4, ID 735) — `rear/reverse` `dead_lamp` (2.03): 58% Forza lit pixels dead in DSF (ref=50px, ours=37px)
17. `DOD_Dart_68` (FM4, ID 736) — `front/running` `front_cover_blocked` (2.02): front lights_glass blocks daytime 0x1D glow (drl_p95=0.052 < 0.12)
18. `PAN_050_Abruzzi_11` (FM4, ID 781) — `front/running` `front_cover_blocked` (2.00): front lights_glass blocks daytime 0x1D glow (drl_p95=0.053 < 0.12)
19. `DOD_126_ViperGTSR_03` (FM4, ID 330) — `rear/running` `dead_lamp` (1.60): 46% Forza lit pixels dead in DSF (ref=153px, ours=254px)
20. `BMW_850CSi_96` (FM4, ID 784) — `front/running` `front_cover_blocked` (1.51): front lights_glass blocks daytime 0x1D glow (drl_p95=0.086 < 0.12)

### 4.9 `lights_gls_translucency_or_shader` — 27 cars (19 rear, 8 front)

FH1 translucent `lights_gls_*` techniques whose alpha-blended `GlassMaxOpacity`
unlit shade (`CHR_Cuda426_71`, `PEU_205T16_84`, `FER_F50_95`) or emission level
(`VW_RabbitGTI_84`, `HON_CRXsi_91`) diverges from Forza's `sqrt(linear)` blend.

Worst 20:
1. `CHR_Cuda426_71` (FH1, ID 7) — `front/off` `unlit_tone` (1.62): unlit dE=41.4 dL=-40.6 (L* 30.9 vs 71.5)
2. `VW_RabbitGTI_84` (FH1, ID 721) — `rear/reverse` `too_bright` (1.52): glow ratio=6.08x (ours p95=2.84 vs ref=0.467)
3. `HON_CRXsi_91` (FH1, ID 436) — `rear/brake` `too_bright` (1.22): glow ratio=4.86x (ours p95=2.651 vs ref=0.545)
4. `VW_GolfGTi16vMk2_92` (FH1, ID 715) — `rear/reverse` `too_bright` (1.11): glow ratio=4.45x (ours p95=2.039 vs ref=0.459)
5. `MAZ_Miata_94` (FH1, ID 519) — `rear/running` `too_bright` (1.11): glow ratio=4.44x (ours p95=0.502 vs ref=0.113)
6. `FIA_595_68` (FH1, ID 382) — `rear/off` `unlit_tone` (1.11): unlit dE=33.3 dL=-7.3 (L* 31.8 vs 39.1)
7. `VW_Corrado_95` (FH1, ID 713) — `rear/off` `unlit_tone` (1.04): unlit dE=31.3 dL=+14.4 (L* 41.8 vs 27.4)
8. `PEU_205T16_84` (FH1, ID 18) — `front/off` `unlit_tone` (1.04): unlit dE=31.1 dL=-25.6 (L* 49.0 vs 74.6)
9. `BMW_2002Turbo_73` (FH1, ID 110) — `front/off` `unlit_tone` (0.99): unlit dE=25.3 dL=-24.7 (L* 42.7 vs 67.4)
10. `FER_355Challenge_95` (FH1, ID 353) — `rear/running` `spatial_mismatch` (0.98): IoU=0.123 spatial_corr=0.999 (ref=96px, ours=779px)
11. `VW_IECorrado_95` (FH1, ID 720) — `rear/off` `unlit_tone` (0.92): unlit dE=27.7 dL=+9.5 (L* 35.2 vs 25.7)
12. `MCL_F1GT_97` (FH1, ID 529) — `rear/off` `unlit_tone` (0.85): unlit dE=25.6 dL=-13.8 (L* 19.8 vs 33.6)
13. `DOD_ViperSRT10ACRX_12` (FH1, ID 345) — `rear/off` `unlit_structure` (0.84): unlit SSIM=0.269 struct=0.764
14. `LAN_DeltaS4_86` (FH1, ID 487) — `front/off` `unlit_tone` (0.81): unlit dE=23.1 dL=-20.2 (L* 38.5 vs 58.7)
15. `VW_Beetle_04` (FH1, ID 710) — `rear/off` `unlit_tone` (0.76): unlit dE=22.9 dL=-5.4 (L* 22.8 vs 28.2)
16. `AST_DB5Vantage_64` (FH1, ID 60) — `rear/off` `unlit_tone` (0.76): unlit dE=22.7 dL=-12.8 (L* 31.1 vs 43.9)
17. `FER_F50_95` (FH1, ID 377) — `rear/off` `unlit_tone` (0.75): unlit dE=22.6 dL=-8.4 (L* 27.1 vs 35.4)
18. `MIT_LancerEvoVIGSR_99` (FH1, ID 559) — `rear/off` `unlit_tone` (0.75): unlit dE=22.5 dL=-10.7 (L* 24.3 vs 35.0)
19. `TOY_CorollaDX_95` (FH1, ID 683) — `rear/off` `unlit_tone` (0.75): unlit dE=22.5 dL=-9.8 (L* 14.9 vs 24.6)
20. `FER_F50GT_96` (FH1, ID 378) — `rear/off` `unlit_tone` (0.75): unlit dE=22.4 dL=-8.2 (L* 27.5 vs 35.6)

### 4.10 `geometry_or_program_mismatch` — 3 cars (2 rear, 1 front)

1. `SHE_CobraDaytona_65` (FH1, ID 656) — `rear/indicator` `dead_lamp` (3.50): 100% Forza lit pixels dead in DSF (ref=105px, ours=0px)
2. `MIT_HKS_06` (FM4, ID 557) — `front/off` `non_lamp_program` (2.48): 99% drawn as non-lamp program (`{'chrome': 0.994}`)
3. `fer_f142_10` (FH1, ID 371) — `rear/off` `non_lamp_program` (0.71): 28% drawn as non-lamp program (`{'chassis': 0.131, 'lights': 0.171, 'glass': 0.284, 'optics': 0.401}`)

---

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

## 7. Stage 2–4 Priority Guidance From Baseline Data

1. **Preserve Forza's exact per-pixel emission mask & keep passive optics passive**
   (`unlit_bleed_or_wrong_slot`: 464 cars, `detail_glass_optics_or_fallback`: 371 cars):
   Never emit on passive `detail_glass_*` / `lights_glass` / `reflector` layers;
   carry Forza's `PWL(L)` (FM4) or `A` (FH1) emission mask cleanly into DSF's
   `lights` texture so LED rings/bars do not flood the whole cluster.
2. **Stop conflating FH1 `fullbeam`, `fogwhite`, `fogred`, and `head_light` with running/headlamp slots**
   (`front/running` top outliers + `#563`):
   Directly fixes the worst FH1 front cars (`BMW_M3E30_91`, `FOR_RS200Evolution_87`,
   `FER_250GT_60`, `FER_GTO_84`, `CHE_ImpalaSS_64`, `PON_FirebirdTransAm_77`,
   `AST_DBR1_58`) and `#563` (`NIS_GTR_12`).
3. **Derive Forza-to-DSF glow scaling & colour from shader constants**
   (`glow_8bit_clipping_or_scale`: 192 cars, `hue_or_colour_mismatch`: 92 cars, `#422`):
   Replaces the fitted glow distribution, fixes `10–30×` FM4 reverse overshoot,
   and restores warm `oldhead` / `slorange` headlamp colour.
4. **Separate multi-chamber `lights_glass` covers and map missing FH1 indicator/reverse slots**
   (`missing_or_wrong_lamp_slot`: 115 cars, `lights_glass_geometry_or_order`: 114 cars,
   `lights_glass_cover_blocked`: 30 cars):
   Fixes `RUF_CTR2_95`, `ACU_NSX_97`, `FER_512TR_91`, and dead FH1 indicators.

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
