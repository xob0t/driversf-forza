# Wheels: the Forza wheel model in DSF

Updated: 2026-12-26

How vanilla DSF wheels work, how Forza wheels map onto them, and every conversion rule in
`src/dsfforza/convert/forza2dsf/wheels.py`, `car.py`, `wheel_clearance.py`, and `wheel_fit.py`.
Evidence levels follow `dngvehicles.md`.

## Vanilla DSF wheels

Confirmed-static across all 140 four-wheeled vanilla vehicles.

- **Geometry & pose:** One wheel model per MODL part (107 hosts share one part for all four
  corners; 33 keep front and rear in two parts), hub at origin, spin axis `x`, tyre centred on
  `x = 0`. The UPVH wheel table gives each wheel a hub position and quaternion: identity on `+x`
  wheels, `(0, 1, 0, 0)` (180° about `y`) on `-x` wheels. One model serves both sides, authored
  for `+x` (centre cap, spoke face and blur disc at `x +0.05..+0.12`). No brake discs or calipers
  sit inside vanilla wheel parts.
- **Materials:** `GLOBAL_Tyre` (stride 20; `_LOD1` in exterior), `GLOBAL_Wheel_Blur*` (alpha-blended
  speed blur, `s9` byte 3 = `0` fade-out / `1` always / `2` fade-in), and on 109 of 140 vehicles
  the car's own `Chassis` material (stride 28; 108 in both entries, 4–1,184 triangles for centre
  caps/logos; 5 more — 180, 197, 198, 231, 233 — use a stride-32 material).
- **Shared tyre atlas (`00122b7bf7fa1227`, 512 x 512 DXT1):** `R` = grey level, `G` = gloss,
  `B` = 255 (no normal map; stride-20 wheel vertices have no tangents). Surveyed across 30 hosts:

| Region | UV | Vanilla use |
| --- | --- | --- |
| Lower sidewall half-ring ("ZRT PLUS", arrows) | centre `(0.5, 1.0)`, r `0.31..0.50` (lettering `0.33..0.39`, ridge `0.40`) | both sidewalls on every host; 180° of tyre covers the half-ring twice (rim edge `0.33..0.40`, tread edge `0.40..0.50`) |
| Fine tread strip | `u 0.508..0.757`, `v 0.89..1.0` | `u` across width (`0.527..0.73`, shoulders `0.503..0.526`), `v` (`0.897..0.989`) tiled per 14–25° segment |
| Upper half-ring ("UBISOFT TUBELESS"), block tread, rim/nut artwork, swatches | e.g. Desanne rim `(0.906, 0.008)` (grey 131, gloss 190) | rims, caps, barrels; not used for tyres on surveyed hosts |

## Forza wheels, tyre unwrap, and rim textures

Confirmed-static unless noted.

- **Forza model:** The main carbin's `wheel` section shares the origin/x-axis frame but puts its
  outward rim face at `-x` (car left in Forza space) and is sized for the front axle (`Data_Car`
  front tyre). `tire`/`rim`/`inner_rim` UVs tile (x31) into shared textures absent from car zips.
- **Exceptions across all 573 main carbins:**
  - 6 lack a `wheel` section (`FER_360_99`, `FER_360Challenge_03`, `FER_Dino246_69`,
    `LAM_Gallardo_05`, `PAN_Esperante_05`, `CHE_CORVETTEGSC_10`); 2 Minis (`1965`) use `wheela` /
    `wheelb`; 2 have no `tire` technique at any LOD (`MER_SLR_05` uses `4_MER_SLR_05_damage`,
    `AST_V12Zagato_12` uses `body`/`interior`; #407). `forza2dsf.load_car` falls back to `wheela`
    or the wheel archive's `wheel.carbin` (`port_car.extract_wheel`). `DOD_StealthTurbo_96` has a
    tyre and draws its rim as `wheel_emblem`.
  - Individual LODs without a `tire`/`tyre` subsection (e.g. RX-7/Civic LOD 1 `body`+`interior`,
    Golf R/DMC-12 missing LODs 3–5, Durango/Express LOD 5 `wheel_LOD5`) swap to the nearest LOD
    with a tyre (`wheel_lod`).
- **Wheel archives (`media/wheels/<car>.zip` or `<car>/`):** Hold `<car>.carbin` (LOD 0–5),
  `wheel.xds` (256² on 36/40 testdrive cars, 512² Veyron/300C, 128² Durango/Express; DXT1 or DXT5
  where alpha = gloss mask, not cutout), `wheel_LOD0.xds`, and `wheel0..3.xds` (blur discs).
  521 of 573 roster cars ship `wheel.xds`; 52 race cars do not and use flat `WHEEL_UV` swatches.
- **Core conversion rules (`forza2dsf/wheels.py`):**
  - `wheel_point` / `wheel_normal`: rotate 180° about `y` around `tyre_centre` so the rim face
    sits at `+x`.
  - Drop all `*blur*` subsections (replaced by DSF blur disc below), shadows, and alpha-cut emblems.
  - `TyreMap`: triangles with `|n.x| > 0.55` (~55°) unwrap onto the sidewall half-ring
    (r `0.33..0.492`, 180°/half-ring); the rest unwrap onto the fine tread strip (seam-snapped to
    vertex angles, 8–31 tiles).
  - `forza_materials.classify_wheel` assigns rim techniques (`rim`, `inner_rim`, `outer_rim`,
    `chrome_rim`, `wheel_emblem`, `wheel_black`) to family `WHEEL`, packed into the car's chassis
    atlas by `dsf_materials.Texturing.plan(wheels=...)` (512² weighted to 256²; average scale cost
    4%, max 16%) and drawn on host `Chassis`/`Chassis_LOD1` or gloss copies of `Lights`
    (`forza-materials.md`, "Gloss"). Confirmed-runtime across testdrive and roster VM runs.

## Wheel shading

Confirmed-static and confirmed-runtime. Forza wheel vertices carry AO byte 0 everywhere. Without
self-occlusion, the inside barrel lit as brightly as the rim face (making e.g. `PEU_205T16_84`'s
white wheels look flat with bright holes). Median `s0.w` across all 140 vanilla four-wheeled
exteriors and the two earlier port bakes (historical comparison):

| Surface (DSF wheel frame) | Vanilla (140 cars) | Old flat AO | Previous `wheel_sky` (40 cars) |
| --- | ---: | ---: | ---: |
| outward faces (`+x`) | 0.64 (tyre), 0.635 (caps) | 0.42 | 0.56 (rim), 0.61 (tyre) |
| inward faces (`-x`) | 0.02 | 0.42 | 0.00 |
| facing axle (barrel interior) | 0.15 | 0.42 | 0.24 |
| tread (radial outward) | 0.29 | 0.42 | 0.29 |

**Current bake (#525).** `wheel_sky` keeps the 24 cosine-weighted hemisphere rays and the
3 mm wheel and rotor voxel grid (skip hits closer than three voxels, close the inboard
half-space). The previous comparison of this wheel march with direct triangle intersections
gave 0.03 mean error and r = 0.97. Each escaping ray now contributes the fraction of a
revolution for which it is above the horizon and clears the car at its hub. The open limit
is 0.5. See "Wheel sky term" for the integral, shared wheel parts and measured change.

## Wheel clearance

Confirmed-static and confirmed-runtime (#51).

### Engine visual rest offset (confirmed-static)

The engine does not draw wheels at their UPVH hub-table height. Given suspension compression `c`,
`FUN_0088D620` (called from `FUN_00874EA0`, per-wheel draw state, on `wheel+0xE4`) computes:

```text
up  = clamp(c * (1 - p1 / p469) - sag - p25, p292, p188)
sag = max(p4, 17 * m / (100 * p1))          // FUN_0088D750 (p140 = -17, 4 wheels, const 25 @ 0x00DD6970)
```

At rest `c` balances axle load against `FUN_008BA900`'s spring force: stiffness `k = p1` (times
`p505` on rear wheels where flag `+0x15C == 0`), zero force below dead zone `p4`, linear ramp to
full force over `0.1 m` (`0x00F3F2E8`), progression `p507`, and `5x` past `p3`. Across the 573
roster ports, rest offsets exceed 10 mm on 441 cars and 30 mm on 68 (up to 149 mm on
`KEN_T440_12`, host 197 `p25 -0.13`; vanilla fleet median +4 mm front, -8 mm rear).

Forza also scales its single wheel model to each axle's `Data_Car` tyre (`FrontTireWidthMM`,
aspect, rim inches): 160 of 573 wheel models differ from front tyre radius by > 5 mm (e.g.
`FER_F151_11` 0.393 vs 0.340 m; `SUZ_Liana_02` 0.248 vs 0.298 m), and 35 sit > 10 mm off their
origin (5 Commodore VE race cars 300 mm in z, `TOY_6_Supra_05` 49/80 mm).

### How a port's wheels are placed (`forza2dsf.axle_fits`, `settle_wheels`) & steering lock (#54)

- **`axle_fits`:** Scales each axle's wheel model (unclamped since audit) to its `Data_Car` tyre
  radius and width around `tyre_centre`, standing front tyres on Forza's ground and shifting rear
  hubs by the radius difference and `RearTrackOuter - rear_width`.
- **`settle_wheels`** (called after handling; `--no-settle` disables): lowers each axle's hubs,
  hinges, and wheel rigid bodies by `rest_offsets`, lowers VO3D `p30`/`p599` by the axle mean
  (keeping hub-to-CoG physics identical), and raises VO3D camera mounts (`p301`, `p328`, `p536`…)
  by the same amount so cameras stay fixed to the body. `car_render` also draws wheels at rest.
- **Steering lock (#54, #138):** `VO3D p298` is set to `Data_Car.SteerMaxAngle` (`handling.md`).
  `wheel_clearance.gap` excludes body points inboard of the unsteered tyre's inner wall (liner /
  suspension points that previously produced false lock overlaps up to -83 mm).

### Survey & in-game check (`dsff wheel_clearance`, 573 cars)

Cars with a tyre > 10 mm deeper in the body than Forza's own tyre in the same pose:

| Pose | Before clearance/lock fixes | After clearance + split rear + Forza lock |
| --- | ---: | ---: |
| at rest deeper in body | 74 (worst `FER_F151_11` 91, `JAG_33_XKR_10` 60) | 1 (`KEN_T440_12` 15 mm, travel-clamped) |
| rest gap off Forza either way | 372 (217 tighter, 155 looser) | 3 (after split rear; see below) |
| at full lock deeper in body | 110 (29/10 after clearance alone) | 0 |

Confirmed in game (AUD_2_A4_11, FER_F151_11, MAS_MC12_04, NOB_M600_10, LAM_LP7004_12, ARX-02a,
AMR-Lola, LMR): rest offsets matched `rest_offsets` to ~1 mm (40.7/36.1 mm measured vs 41.2/34.9
predicted across VO3D variants; `Atlas.GetGroundInfo` carries an unexplained 12–40 mm offset on
vanilla cars too; `performance.GetTerrainHeight` returns -500), Bonnet camera and dyno handling
unchanged. Full bump (`p188`) overlaps arches like Forza's `MaxCompressHeight` and is left as-is.

## Rear wheel parts

Confirmed-static and confirmed-runtime (#53, #82).

107 of 140 four-wheeled vanilla hosts share one wheel MODL part across both axles, causing ports
with staggered Forza tyres to draw rear wheels at front size (leaving 67 cars > 10 mm looser at
the rear, up to 60 mm on `FER_330P4_67` and 58 mm on `JAG_33_XKR_10`/`AUD_R8LMS_09`).

- **How the 33 split vanilla hosts work:** Rear wheel records (`+0x00`) name a second full MODL
  part, and rear LOD links' exterior halves name a second exterior MODL part (every vanilla
  vehicle already uses separate LOD links for front vs rear wheels). Hinges, bodies, wheel
  indices (`+0x42`), roles 27–30, panel index (`+0x2A` = 0), and PDL are unchanged; the 6
  attachments point to the rear exterior wheel part.
- **Fix (`forza2dsf.split_rear_wheel`, `add_modl_part`; `--no-rear-wheel-part`):** When a shared
  host's rear `Data_Car` tyre differs by `> REAR_PART_RADIUS (5 mm)` in radius or `>
  REAR_PART_WIDTH (10 mm)` in width, appends cloned full/exterior wheel MODL parts under seeded
  UIDs and repoints rear records and LOD links. `car_render` draws each exterior wheel part only
  on hubs referencing it.
- **Roster impact (134 cars split of 573):** Cars > 10 mm off Forza rest gap drop from 68 to 3
  (`KEN_T440_12`, `CHE_ImpalaSS_64`, `FOR_Thunderbird_57`; same tyres front/rear). Rebuilt rear
  `|gap - Forza|` drops from median 10 -> 0 mm (max 60 -> 8 mm). MDXN cost: +36 KiB median full
  (max 302), +94 KiB exterior (max 134), all well under `--mdxn-limit`. Confirmed in game across
  driving, steering, and `-Damage -DamagePanels`.

### Per-hub parts

Confirmed-static for the links and confirmed-runtime for a two-car trial
([#919 archive check](https://github.com/xob0t/driversf-forza/issues/919#issuecomment-7985569549),
[VM1 comparisons](https://github.com/xob0t/driversf-forza/issues/919#issuecomment-7986244669)).

Across all 150 vanilla vehicles each of 620 active hubs has one type-2 record
and an exclusive LOD link. Opposite sides always share parts. The wheel index
at +0x42 selects the hub position. Positive X is left and Z above the mean is
front on four-wheelers. Record order and role numbers alone do not identify
the corner. Ignore the extra inactive rows on 123 and 131 (wheel and link
both −1). All ten six-wheelers are outside the four-corner layout.

`forza2dsf.entry.split_wheel_hubs` takes explicit corners after the axle split.
In both MODLs each axle needs one distinct, populated wheel part shared by
its two sides. In a dry run on vanilla copies, requesting RF and RR split
all 33 such hosts and left the other 117 byte-identical. For each requested
corner the helper copies both templates, changes the full UID at record
+0x00 and the exterior UID at +8 in the 16-byte link indexed by +0x3E.
Keep the interior half (used on 293), pivots, collisions and trail attachments.
The [trail reader](marker-roles.md) at 008E8950 uses position and type for
roles 85/86 and ignores the exterior UID. Builder counters 3–6 follow the
two rear-part IDs under the same per-car wheel prefix. All 3,036 candidate
IDs for 759 FH4 cars were distinct and clear of 52,986 vanilla definitions.

The copies still name their original draws until the caller rebuilds them.
Emit separate vertex and index ranges even for identical geometry. Sharing
the old ranges lost 14,672 Eagle and 18,004 Triumph right exterior triangles
in the offline renderer, which deduplicates by draw range and material.
There is no default caller. Choosing FH4 side variants and emitting those
draws remain experimental.

In the trial, RF/RR used their authored CH2 spinner geometry on both axles
of `EAE_Speedster_12` and `TRI_TR3_62`. Replaying with the helper reproduced
the VM1 chunks byte for byte after substituting the four new part IDs per car.
The separate buffers cost 624 and 688 KiB respectively. All three merged
cars passed lint, including the unchanged `NIS_FairladyZvSTwinTurbo_94`
control with readable Z badges. Full masks 4/8/16 were checked offline.
Only mask 4 and exterior mask 2 changed their spinner geometry.

VM1 runs 20261223-113757 / 114147 showed all four wheels, opposite right
spinners and right-front blur at 35 mph. Runs 114655 / 115001 showed rear
rotation at 3 mph, steering and wheels retained after opening and removing
panels. The repeated TR3 request found it resident. Forced eviction, individual
suspension travel, direct trail activation and isolated full LODs remain
unverified in game.

## Rim brightness

Confirmed-static and confirmed-runtime (#108, #109, #143, #424, #1020).

Forza does **not** use the car's `ShaderSettings.xml` or `ShaderSettings/Normal.xml` for wheels.
Wheel settings are built from `Shared.zip` `ShaderSettings/Tire/Normal.xml` (`Tire/Slod.xml` for
far LOD) overridden by the wheel archive's own `ShaderSettings.xml` (FH1 `0x82543558`, FM4
`0x82407848`; `forza-lamps-blur-re.md` section 2.5). Races draw the `_V2` techniques
(`forza-recomp.md` section 4; showrooms use `Tire/ui.xml`).

**Shader verification (`shaders_v16.fxobj`, confirmed-static, #1020):**
- **`rim_V2` / `inner_rim_V2` / `outer_rim` (`FH1 ps 0xe87d0 / 0xeb8e4 / 0xea2cc`, `FM4 ps 0x44104 / 0x4587c`):**
  sample `baseSampler` (`wheel.xds`; all 675/675 cached `wheel.xds` have Xenos `+0x1C` low byte
  `0xFE`, hardware gamma-to-linear) and multiply linear RGB by `PaintScale` (0/675 cars override
  `TintColor` away from white). Because DSF's chassis atlas sets `dwCaps = 0x409008`
  (`D3DSAMP_SRGBTEXTURE = 1`, `Driver.exe 0xbc017e -> 0xbc3b2c`), scaling sRGB bytes directly
  (`scale * u8`) scaled linear light by `scale^2.2` (`0.65` became `0.39` linear; `0.10` became
  `0.0063`). `_wheel_paint_scale` now scales in linear light before sRGB encoding:
  `_srgb_encode(_srgb_decode(u8 / 255) * scale) * 255`.
- **`chrome_rim` / `chrome_rim_V2` (`FH1 ps 0xe9304 / 0xe9ae8`, `FM4 ps 0x44d48`):**
  never sample `baseSampler` (`wheel.xds`); their samplers are strictly `envSampler(s1)`,
  `envStaticSampler(s2)`, `ShadowMaskSamp(s13)` (+ `trackLightmapSampler(s10)` in FM4). Diffuse
  is uniform scalar `ChromeDiffuseScale` (linear; `Tire/Normal.xml` default `0.10`, 5 roster
  overrides `0.02..0.05`: `AH_Sprite_58`, `MER_300SLR_55`, `VW_Beetle_66`, `VW_BEETLE_68`,
  `LIN_Continental_62`), reflection is uniform `CubeScale` (default `0.75`) with no Fresnel, and
  specular is `0`. Because Forza ignores `wheel.xds` on `chrome_rim`, 53/104 non-tiling cached
  `chrome_rim` cars have `raw_g min <= 16` (`25/104` literally `0`, e.g. `VW_Beetle_66`, which
  previously projected unrelated dark/striped texels onto its hubcap), and `JAG_XK120_54` tiles
  its unused UVs.

**Rule (`forza_materials.wheel_shader_settings`, `WHEEL_RACE_V2`, `WHEEL_PAINT_SCALE`,
`GLOSS_DEFAULTS`, `CHROME_GLOSS_DEFAULTS`, `dsf_materials.Texturing._wheel_paint_scale`,
`Texturing._resolve`, `Texturing.wheel_albedo`):**
- Defaults from `Tire/Normal.xml` race sections (FH1 & FM4 alike):
  - `rim`: `PaintScale 0.65`, `SpecularAmount 5.5`, `SpecularPower 6.5`, `FresnelScalar 0.7`,
    `CubeScale 0.2`, `FresnelIndex 2.05`
  - `inner_rim`: `PaintScale 0.4`, `CubeScale 1.0`, no specular
  - `chrome_rim`: `ChromeDiffuseScale 0.1`, `CubeScale 0.75`
  - `outer_rim`: `PaintScale 0`
- Overridden by the wheel archive's `wheel_shadersettings.xml` (`port_car.WHEEL_FILES`, `_V2`
  section where defined in `WHEEL_RACE_V2`, else plain); car `ShaderSettings.xml` is ignored for
  wheels.
- `Texturing._resolve` maps `chrome_rim` / `chrome_rim_V2` on wheel sections directly to a
  procedural solid swatch `(c, c, c, 255)` with `c = round(_srgb_encode(ChromeDiffuseScale) * 255)`
  (`89` for `0.10`, `48` for `0.03`, `39` for `0.02`), and `_wheel_paint_groups` skips
  `chrome_rim` so its unused UVs never touch `rim` / `inner_rim` texels in `wheel.xds`.
  `Texturing.wheel_albedo` reads swatch wheel subsections alongside textured ones, so speed-blur
  discs inherit the chrome swatch and `gloss_material` reflection automatically.
- `Texturing.plan` scales `wheel.xds` RGB for `rim` / `inner_rim` / `outer_rim` in linear light
  by the covering technique's `PaintScale` before atlas packing (alpha follows scaled luminance).

**Roster & verification:**
- Earlier (#424, 573 cars): 521 shipped `wheel.xds` (508 `rim`), 56 wheel archives carried their
  own `ShaderSettings.xml` (35 with race sections).
- #1020 (721 unique cached cars, 669 with `wheel.xds`; `107` `chrome_rim` cars at any LOD, `105`
  at finest LOD (`104` with `wheel.xds`), `663` non-chrome `rim` / `inner_rim` cars with
  `wheel.xds`): effective/target reflection ratio on `chrome_rim` rises from median `0.085`
  (`p10..p90 0.047..0.093`, min `0.0015`, max `0.099`) to median `1.066` (`p10..p90 1.066..1.066`,
  min `0.530`, max `1.863`, strictly within `GLOSS_STEPS["reflection"] = 4x`), and on non-chrome
  `rim` / `inner_rim` (`n = 644`) from median `0.394` (`p10..p90 0.224..0.497`) to median `1.088`
  (`p10..p90 0.583..1.656`).
- 7-car paired `render_compare diff` (`out/rc/issue-1020`): 6 cars drawn differently solely in
  `wheels`, 1 byte-identical control (`ACU_26_ARX01b_08`), 0 new flags, 3 fixed flags
  (`FOR_F350SuperDuty_08` `2.35 -> 1.78`, `FER_250GT_60` `3.749 -> 3.017`, `JAG_XK120_54`
  `7.002 -> 6.884`). Paired headless VM runs (`vm1-20261224-221949` before vs
  `vm1-20261224-222415` after; IDs 1–5 + vanilla 227, `wheel`, `fq`, `wheel+mph50`) confirm
  mirror-chrome stationary and 50 mph spinning wheels on `FOR_F350SuperDuty_08`, `VW_Beetle_66`,
  `FER_250GT_60`, and `JAG_XK120_54`, with clean non-chrome rim brightness on
  `NIS_SkylineGTRVSpecII_02`.

## Speed blur

Confirmed-static and confirmed-runtime (#211).

### How vanilla wheels blur (confirmed-static)

- **SSIC materials** (all `rs_alphablendenable`, `SortMode 1`, `rs_cullmode 1`, discs
  `rs_zwriteenable 0`, stride 20, MODL flag 7 vs opaque 5):
  - `GLOBAL_Wheel_Blur` (`001251d20eeac228`, `_LOD1` `10122b9d53b14e2a`; shared tyre atlas)
  - `GLOBAL_Wheel_Blur_SpokeDisc` (`001262258aa7c428`, `_LOD1` `10122b9e53b14e2a`; texture
    `0012622354a4c428`, mean R 136 / G 60 / B 210)
  - `GLOBAL_Wheel_Blur_Disc` (`0012622488a6c428`, `_LOD1` `10122b9c53b14e2a`; texture
    `0012622143a4c428`)
- **Shader (SSIC second DRSP, programs 21–40; `Vehicles_Functions.hlsl`, `CustomVertexTransform_VS`):**
  ```text
  b       = 1.15 * g_v4PerPanelData[s9.byte1].y           // wheel blur amount
  t       = s9.byte3 - 1                                   // typeSpecificData
  fadeIn  = saturate(t);  base = 1 - fadeIn
  opacity = saturate(t * (b * (1 + 1.5 * fadeIn) - 0.15) + base)
            // byte 3 = 0: 1.15 - b (fades out); 1: 1 (always);
            // 2: 2.5 * b - 0.15 (fades in, opaque from b = 0.46)
  ```
  `Blur` PS outputs `R` grey, `G` specular/reflection (`g_hReflectionAmount` 1), `alpha = opacity`.
  `SpokeDisc`/`Disc` PS outputs `R * g_vec4WheelBlurColour` (SPSR set 3; vanilla grey, 1.0 on
  37/150), `G` gloss, `alpha = B * opacity`. No other program reads `s9` byte 3, so `Chassis` and
  `Lights` rims cannot fade out. CPU link from `FUN_00874EA0` spin rate to `.y` is untraced
  (`VehicleWheelBlur` at `FUN_00DC44F0` is unused; `.y` is half-in at ~15 mph and full by 35 mph).
- **Vanilla usage (140 exteriors):** 116 sharp rim on `Blur_LOD1` (byte 3 = 0), 93 SpokeDisc / 26
  Disc (byte 3 = 2, shallow dish mapped `u = 0.5 - z/2R, v = 0.5 - y/2R`, normal `+x`, sky
  0.9–1.0), 111 cap on `Chassis` (byte 3 = 1).

### Converter (`forza2dsf.wheel_blur_section`, `wheel_blur_skies`, `dsf_materials.Texturing._wheel_blur_ramp`)

Forza ships `wheel0..3.xds` on 520 cars (planar `blur_rim` on all but 23) and uses `blur_rim` as
the sole rim at LOD 5 on 503/573 cars (previously leaving far LODs rimless on 526/539/15 cars).

- **Geometry:** Dish hugging the front-most front-facing sharp-rim swept envelope `x_env(r)`
  (excluding Forza's `blur_*` subsections when a sharp rim covers both radial halves, falling back
  to the LOD's own `blur_*` geometry with `always = True` on hollow-barrel / partial-rim far LODs;
  sampled on 64 rings × 180 angles via `face_raster`, simplified iteratively until both
  `WHEEL_BLUR_FLAT` = 1 mm depth and `WHEEL_BLUR_NORMAL_FLAT` = 0.05 rotational-mean normal bounds
  hold simultaneously, lifted by `WHEEL_BLUR_LIFT = WHEEL_BLUR_FLAT + 2/4096 m` ≈ 1.488 mm so the
  `rs_zwriteenable = 0` disc stays strictly in front of the `rs_zwriteenable = 1` sharp rim even
  after int16 quantization during the 15 mph cross-fade and on vanilla `GLOBAL_Wheel_Blur` wheels),
  out to the rim's outer radius clamped by the pooled outboard tyre inner bead (`x < tx_mid`).
  LOD 1 median 20 rings / 936 triangles (`p10..p90` 15..27 rings, 696..1,272 triangles); flat rims
  prune to 1 ring (24 triangles). See `forza-lamps-blur-re.md` §2.9.
- **Material & binding:** Cloned `GLOBAL_Wheel_Blur_SpokeDisc` (`_LOD1` ext) pointing at car's
  atlas (stride 20, MODL flag 7). `s9 = (0, 0, 0, 2)` (fades in), or `(0, 0, 0, 1)` (always
  drawn) on LODs with no sharp rim (`wheel_has_rim`). `car_render` omits fading discs for garage
  renders (#221/#222).
- **The rule** (`forza-lamps-blur-re.md` 2.4, derived from the decoded programs; #407, #419):
  the disc is the converted rim spinning. Everything comes from the port's own wheel as the build
  draws it: the front-most non-disc, non-tyre surface along the axle (`face_raster`), the brake
  rotor behind the spokes included. Its albedo is `Texturing.wheel_albedo`: the wheel atlas after
  `_wheel_paint_scale`, or GLOBAL_Tyre's swatch (`TYRE_SWATCH_RED`, read from the vanilla
  texture: rim 131, inner 65, chrome 197, plus `ROTOR_TYRE_SWATCHES` and fallbacks `ROTOR_DISC` /
  `ROTOR_HUB`) for the rotor and rims off the atlas.
  - **Texels** (#560): red `encode_sRGB(lum(M(r)) / lum(C))`, blue 255. `M(r)` is the angle mean
    of the drawn albedo. `C` (`g_vec4WheelBlurColour`, `paint.set_wheel_blur_colour`) is M's
    area-weighted chroma, largest channel 1. The texels go into an atlas slot the size of
    Forza's `wheel2.xds`; none of its texels are kept.
  - **Sky** (#407, replaces the fitted `WHEEL_BLUR_SKY` 0.9): the disc and the rim draw with the
    same light function, affine in the vertex sky (`L(ao) = amb ao + dir (1 + k (ao - 1))`).
    So the spinning rim's ring shows `L(S/M) x M`, with `S(r)` the angle mean of sky x
    luminance. The disc's vertex skies are the least-squares fit of `S(r) / M(r)` on 64 rings,
    linear between the dish's rings and weighted by each ring's light (area x M). Summed over
    the knots, the normal equations conserve the rim's total ambient light exactly before
    clipping to the rim's sky range (clipping can shift the ratio slightly, e.g. 1.017 in the
    bounded test case and 21/669 roster cars outside 0.95..1.05). A LOD without a sharp rim
    takes the finest rim's sky — including its source-LOD axle brake rotor — as its texels do.
    Without a known albedo (a rim drawn all black), covered samples weigh alike.
  - **UV0** (#407, replaces Forza's fitted planar `blur_picture_map`): the vanilla disc map
    `u = 0.5 + dz / 2R, v = 0.5 - dy / 2R`, with R the largest edge over the disc's LODs (one
    map, since they share the slot). Under Forza's map 301 of 638 discs had vertices clamped at
    the picture's edge, and the slot's radius was 0.47 / 0.50 / 0.60 (p10/50/90) of the
    disc's. UV1 stays the per-LOD vanilla map, for the shared SpokeDisc.
  - **Green & disc material parameters** (#700, replaces the fitted `WHEEL_BLUR_GLOSS` 0.44):
    confirmed-static via `Driver.exe` `0xbc017e` (`DDS_HEADER.dwCaps & 0x8000` ->
    `SamplerStateCache::Flush` `D3DSAMP_SRGBTEXTURE = 0x0B` at `0xbc3b2c`), vanilla `SpokeDisc`
    (`0012622354a4c428`), `GLOBAL_Tyre` (`00122b7bf7fa1227`), and all 150/150 vanilla host chassis
    textures set `dwCaps = 0x409008` (sRGB=True, copied via `template` into every port's atlas
    DDS), so GPCH 114/120 decodes `tex.r`, `tex.g`, `tex.b` from sRGB to linear (while `Chassis`
    `tex.a` stays linear). GPCH 120's specular term is
    `max(R.V, 0.0001)^g_hSpecularPower x tex.g x s_LightSpecularColour x dirAmount` (where
    `dirAmount = shadow x (1 + g_vDirectionalOcclusionAmount (ao - 1))` is the scalar directional
    shadow/occlusion factor). `dsf_materials.wheel_blur_gloss` runs after `_plan_gloss` so every
    rim and rotor triangle carries its actual drawn DSF material (`GlossMaterial` GPCH 155, host
    `Chassis` GPCH 133 `0.03 x tex.a x (R.V)^24`, or `GLOBAL_Tyre` GPCH 104 `TYRE_SWATCH_GREEN`:
    rim 190, inner 5, chrome 239, plus `ROTOR_TYRE_SWATCHES` / `ROTOR_DISC` / `ROTOR_HUB`):
    - `g_fCubemapFresnelMin`, `g_hReflectionFresnelBias`, and `g_hReflectionAmount`: discrete
      solid-angle L2 fit (41-point trapezoidal quadrature over `mu = N.V in [0, 1]`, 99 candidate
      knees; converges within `0.00113` relative RMSE and `0.0005` hemispherical mean against a
      4001-point / 1000-knee reference) of GPCH 120's `A_tot x max(F_min, 1 - mu + bias)` to the
      rim's area-weighted reflection curve, then `A_disc = A_tot / G_tot` from the sRGB-quantized
      disc green;
    - per-ring linear green `g(r) = S_tot x (K_spec E(r) + K_refl R_hem(r)) / L_tot` (ClearDay
      confirmed-runtime `s_LightSpecularColour` `(40, 39.125, 30.194)` Rec. 709 luma
      `38.6662068`, `g_vDirectionalOcclusionAmount = 0.66` -> `K_spec = 12.953179278`;
      `g_vecShadowModifier = (0.638, 0.112, 0.25)`, `g_fTexMul2.z = 3.0`, wheel open sky `0.5`,
      and SSIC cubemap `00122b6970fa1227` linear luma `0.2126` -> `K_refl = 0.331483794`). For
      reflection-dominated chrome rims whose specular mean `S_tot` lies below DXT5's 6-bit RGB565
      green LSB (`g6 = 1 -> 4/255`; 4 cars: `FOR_F350SuperDuty_08`, `VW_Beetle_66`, `VW_BEETLE_68`,
      `GMC_Vandura_83`), `g(r)` follows the radial reflection profile normalized to `<= 1.0`
      (preventing ring clipping) and scaled so it clears the DXT5 floor while conserving
      hemispherical specular flux within `VANILLA_MAX_SPECULAR_POWER = 1500.0` (the highest
      `g_hSpecularPower` shipped on vanilla vehicle materials: `GLOBAL_Chassis(_LOD1)` and
      `GLOBAL_Glass(_LOD1)`). Low representable specular-only inputs without reflection stay on
      the specular path;
    - `g_hSpecularPower = min(1500.0, max(1.0, G_tot / E_tot - 1))` computed against the quantized
      disc green `G_tot` (exact hemispherical Phong flux conservation
      `int (R.V)^p dOmega = 2 pi / (p + 1)`; `1500.0` when `E_tot == 0`), conserving specular flux
      even when `g(r)` is lifted on the chrome fallback or shifted by sRGB quantization.
    - **722-car shipping survey (669 custom discs, 0 failures; 624 `gloss_normal`, 38
      `gloss_chrome`, 6 `tyre_rim`, 1 `chassis`):** total specular flux ratio `0.146 -> 1.000`
      median (`1.0000..1.0056` min..max across all 667 non-zero-specular cars; worst
      `FOR_F350SuperDuty_08` `1.0056`); total reflection ratio `1.228 -> 1.000` (`0.153 -> 1.000`
      on `gloss_chrome`, `0.185 -> 1.000` on `tyre_rim`; RGB565 6-bit endpoint quantization
      approximation median `1.002`, worst `0.905` on `SAL_S331Supercab_08`); per-ring ClearDay
      gloss flux error `80.9% -> 0.7%` median (`0.5%..1.0%` p10..p90, max `4.6%`).
    - **Built packed-atlas verification** (resized DXT5-compressed exterior atlas, bilinear-sampled
      directly from built `dngvehicles.sp`, before -> after):
      - `FOR_FocusRS500_10`: spec `0.027 -> 0.930`, refl `1.184 -> 0.935`
      - `NIS_370Z_10`: spec `0.094 -> 0.937`, refl `1.339 -> 0.950`
      - `FER_250GT_60`: spec `0.802 -> 0.918`, refl `0.277 -> 0.963`
      - `FOR_F350SuperDuty_08`: spec `26.81 -> 0.950`, refl `0.072 -> 0.956`
      - `VW_Beetle_66`: spec `326.95 -> 0.911`, refl `1.230 -> 0.870`
      - `POR_Cayenne_12`: spec `0.086 -> 0.976`, refl `0.173 -> 0.976`
  - **Fading sharp rims, brake transparency & live HDR blur reflections** (#974 Part B,
    `wheel_shaders.py`, `dsf_materials.wheel_blur_gloss_hdr`, `Texturing._plan_wheel_rims`;
    `forza-lamps-blur-re.md` §2.8): replaces the static-cubemap opaque `SpokeDisc` clone with four
    custom stride-20 SSIC GPCH programs (`FORZA_WheelRim_{Full,LOD1}`,
    `FORZA_WheelBlur_{Full,LOD1}`, capability `archive.wheel_shaders_v1`):
    - Sharp atlas rims draw on `FORZA_WheelRim` (`s9.byte3 = 0`, `1.15 - b` fade-out,
      `rs_zwriteenable = 1`, `clip(opacity - 0.0039)`), and off-atlas / no-`wheel.xds` rims route
      to vanilla `GLOBAL_Wheel_Blur(_LOD1)` (`s9.byte3 = 0`), eliminating sharp-spoke ghosting at
      speed.
    - The blur disc draws on `FORZA_WheelBlur` (`rs_zwriteenable = 0`), sampling DSF's live HDR
      `g_samSphericalEnvMap` on both `Full` and `LOD1` (matching vanilla `Lights` `d3f06377` and
      `Lights_LOD1` `ef85326d`). Front-facing rim triangles only (excluding brake rotors and
      back-facing `inner_rim` backs) supply per-ring coverage `cov(r)` -> sRGB-encoded `tex.b(r)`,
      rim-conditioned albedo `tex.r(r)`, normalized reflection `tex.g(r)` with Schlick Fresnel
      (`g_hFresnelPower` in `{1, 5, 16}`), and decoupled linear specular `tex.a(r)`. Rimless far
      LODs (`s9.byte3 = 1`) draw opaque `rgb * cov(r)` so the wheel well stays solid.
    - **675-car cached wheel survey (`out/cache`, 0 errors):** 591 spoked (`cov_mean < 0.90`), 84
      solid; `cov_mean` p10/p50/p90 = `0.532 / 0.668 / 0.919`; HDR reflection and specular flux
      conservation `1.0000` min/p50/max, Schlick Fresnel rel RMSE p50 `0.0011` (max `0.0379`).
      Verified with 6-car `render_compare diff` (`0 drawn differently, 6 alike`) and paired
      headless VM runs `vm1-20261224-234216` vs `vm1-20261224-235247`.
  - 53 roster cars without a wheel archive keep the shared `SpokeDisc` (and the host's colour)
    with the rim's sky and fade their sharp rims out via `GLOBAL_Wheel_Blur(_LOD1)`.
    `--no-wheel-blur` disables the disc and keeps sharp rims on opaque `Chassis`/`Lights`/`Tyre`.
- **Isolated sky-rule roster survey** (`tools/re/blur_sky_survey.py`, 722 cached cars, 669 with a
  disc on the atlas; front wheel part at the exterior LOD, arches at Forza's static pose,
  split-axle approximated by unequal front/rear tyre fits rather than `split_rear_wheel`). Both
  baselines share the new per-ring albedo ramp, so `sky 0.9` vs `this rule` isolates the sky
  change (it does not model master's old Forza UV0 picture map or the 9 previously omitted
  tiling-rim swatches — e.g. `POR_Cayenne_12` measures 2.94 → 1.00 in this isolated sky check
  vs 0.76 → 1.00 in the built archives below). Area-weighted ambient ratios over the rings:

  | | p10 | p25 | median | p75 | p90 |
  | --- | ---: | ---: | ---: | ---: | ---: |
  | albedo (new texels / M) | 0.999 | 0.999 | 1.000 | 1.001 | 1.001 |
  | lit, sky 0.9 baseline (new ramp) | 2.18 | 2.35 | 2.57 | 3.01 | 4.40 |
  | lit, this rule | 0.973 | 0.988 | 0.997 | 1.000 | 1.001 |
  | ring-by-ring error, sky 0.9 baseline | 1.18 | 1.35 | 1.57 | 2.01 | 3.40 |
  | ring-by-ring error, this rule | 0.071 | 0.091 | 0.124 | 0.164 | 0.215 |

  - The darkest decile of rims (mean luminance ≤ 0.042) went from 4.8× (p90 7.9) to 0.995.
  - Named cars (isolated sky 0.9 → this rule): Focus RS500 8.53 → 1.00, 370Z 2.39 → 1.00,
    Beetle 68 3.12 → 1.00, LP700-4 10.9 → 1.00, Carlton 2.51 → 0.98, SLR 2.73 → 1.00.
  - 21 cars stay outside 0.95..1.05, where the fit hits the rim's sky range: 0.90..0.95 on 20,
    AUD_R8LMS_09 1.28.
  - 11 cars clip a ring at red 1 (up to level 1.12, POR_17_962C_87).
  - Nine cars' rims were left out of M on master: their Forza UVs tile (`fm.resolve` kind
    "tiling"), so the build drew them on GLOBAL_Tyre's rim swatch. They are POR_Cayenne_12,
    MIT_GTO_97, BMW_MCoupe_02, REN_Clio_03 and AST_DB5Vantage_64 (`rim`), JAG_XK120_54
    (`chrome_rim`, since #1020 resolved directly to the procedural `chrome_rim` swatch on
    `gloss_material`), and AMC_JavelinAMX_71, BMW_2_M3GTR_05 and CHE_CorvetteGrandSport_96
    (`inner_rim`). `wheel_albedo` now gives them their swatch: the Cayenne's built disc /
    rim albedo went from 0.25 to 0.95 (`dsf_blur.py`).
- **Built check** (`dsf_blur.py vanilla`, one car per run, `blur407-before/out/before` vs
  `out/after`). Disc / spinning rim lit with AO, per wheel part: Focus RS500 8.26 → 0.96,
  370Z 2.22 / 2.28 → 0.94 / 0.94, Beetle 68 2.61 → 0.87, LP700-4 10.6 / 13.9 → 0.97 / 1.78,
  Carlton 2.36 / 2.41 → 0.95 / 0.95, SLR 2.44 / 2.57 → 0.91 / 0.93, Cayenne 0.76 → 1.00.
  The LP700-4's rear part (albedo 1.30 on both builds) shows a residual: a split car's two
  parts share one ramp, computed with the front rotor.
- **Residuals:** the direct term's `N.L` (flat disc normals against the rim's); per-ring chroma
  reduced to one `C` per car; on mixed-material/two-tone rims GPCH 120's single `tex.g(r)`
  cannot split specular and reflection radially (total specular, total reflection, and per-ring
  total gloss flux are conserved; radial split residual median 33% on reflection, 1.6% on
  specular); GPCH 120's piecewise-linear Fresnel approximates Schlick to 8.5% median relative
  RMSE (2.0% chrome, 0.0% `GLOBAL_Tyre`); the 2 zero-specular chrome rims (`GMC_Vandura_83`,
  `VW_BEETLE_68`) keep a tiny narrow (`p = 1500`; `1.39%` on `VW_BEETLE_68` and `0.66%` on
  `GMC_Vandura_83` of ClearDay reflection flux) specular lobe because GPCH 120 lacks a
  `g_hSpecularIntensity` uniform; one ramp for split front and rear parts.
- **Cost & verification:** ~48 KB/car (+24–32 KiB full, +16–20 KiB ext), +2 mask-4 SBMCs (max
  123 vs vanilla 129), mean atlas scale 0.992 (unchanged on 46/72). Confirmed in game at 0, 15,
  35, 60 mph (250 GTO, Carlton, 370Z, Veyron SS, Huayra vs vanilla 227).

## Brake rotors

Confirmed-static and confirmed-runtime (#212).

- **Forza data (573 cars):** 567 cars ship `<car>_rotor{LF,RF,LR,RR}_LOD0.carbin` and `_caliper*`
  (missing on PT Cruiser, Explorer, F-350, Focus ZX4, Prius, Beetle 04), LOD 0 only, TypeId 1,
  hub frame (`RF`/`RR` mirror `LF`/`LR`). For texture binding see #524 below. Median 540 front / 638
  rear triangles (p90 2,144 / 2,472; max 9,410 / 4,038). Calipers sit off-axis (median 1,138 /
  1,016 tris) and cannot spin with the wheel.
- **Converter (`extract_brakes`, `forza2dsf.brake_rotor_section`; `--no-brake-rotors`):** Adds
  `rotorLF_LOD0` (and `rotorLR_LOD0` on split hosts) to each entry's finest LOD (ext LOD 1, full
  mask 4 / LOD 3) at Forza's unscaled size around `tyre_centre`, shaded by `wheel_skies`. Drawn
  on `GLOBAL_Tyre` (`00122b7bf7fa1227`) mip0..mip3-consistent flat swatches (`ROTOR_TYRE_SWATCHES`,
  all 68 distinct RG pairs within one DXT1 RGB565 quantization step) derived per UV chart from the
  car's Xenos-decoded `nodamage_LOD0.xds` and Forza's `rotor` shader (see #524 below; Xenos-decoded
  `shared/rotor0.xds` fallbacks: FH1 `ROTOR_DISC` R 128 / G 240 and `ROTOR_HUB` R 21 / G 0; FM4
  R 161 / G 38 and R 28 / G 4). Full source rotor geometry is kept unless an entry hits DSF limits
  in `port_car.check_entry` or crowds out the LOD-0 chase cabin, in which case `port_car.build_car`
  retries with `plain_rotor` (32 segments, `<= 448` tris, rebuilding the matching blur ramp and
  gloss) before dropping rotors.
- **Cost & verification:** +23 KiB median (+75 p90, +112 max). Confirmed in game at rest, 8 mph,
  night, locked steering, and damage (370Z, Veyron SS, Ibiza, 250 GTO, Beetle, 205).
- **Calipers on the original host.** Front wheel records hang under front hub records (roles 155/156
  under 188, hinge x limit `0.5655`, full MODL part, no exterior LOD link); rear wheels hang
  directly under rear suspension (190). Carrying calipers in the exterior entry requires new LOD
  links and rear hub records. See "Non-spinning calipers" below.

### Non-spinning calipers (#267)

**Confirmed-static, source and placement.** The stock car archives contain four independent
`_caliper{LF,RF,LR,RR}_LOD0.carbin` files. The section name agrees with the corner. They are
clocked in the same frame as the rotor. On each side use the actual indexed LOD0 vertices
with the wheel's two axis reversals, no tyre rescaling or extra rotation. With DSF +x left,
the position relative to the wheel is `(side * tyre_centre.x - x, y, -z)`, side +1 left and
-1 right. Keep the UV seams and vertex normals. The hub centre comes from the axle fitted
by `patch_hubs`. Apply the same vertical displacement as the final VO3D s0/s12 wheel table
to both the packed position and damaged position in the full and exterior entries.

The source survey of 721 distinct cars found 715 with all four files. CHR_PTCruiser_04,
FOR_Explorer_10, FOR_F350SuperDuty_08, FOR_FocusZX4_05, TOY_Prius_11 and VW_Beetle_04 lack
them. Join `Data_Car.Id = List_UpgradeBrakes.Ordinal` with `IsStock = 1`, then front and rear
brake type IDs to `List_BrakeType.BrakeTypeID`. Exclude 236 `PartName = Drum` corners even
when an upgrade mesh exists. A further 44 are traffic placeholders (eight triangles over
the UV unit square), and the two rear files on AUS_ShowCaseMiniCooperS_65 have just one
triangle each. The actual section reader accepted 2,578 corners, up from zero converted.

| Stock geometry | Both axles | Front only | Total cars |
| --- | ---: | ---: | ---: |
| FH1 | 140 | 12 | 152 |
| FM4 including DLC | 470 | 57 | 527 |
| Total | 610 | 69 | 679 |

These are source counts before rotor, material, host and size checks. Require a drawn rotor
on the same axle. MAZ_Roadster_07 has a parsed rotor but only shadow materials. Missing
files, the stamp from a different extraction, a drum or a missing side never authorize a
mirrored part. The brake extraction stamp includes the six wanted files, so a rotor-only
cache refreshes on the next extraction. Omitting rotors or textures also omits calipers.

**Confirmed-static, material.** FH1 `0x82da05e8..0698` and FM4 `0x828f9c30` remap the
section to caliper even for source names such as `badge` and `misc`. Shadow passes are
separate. VIP_Viper_13 also has `brake_badge` on all four corners, retained as a clipped
colour and depth pass with its own texture binding. The race LOD0 diffuse sampler uses
`nodamage_LOD0.xds` (FH1 `0x82da3394`, FM4 `0x828fc82c`). The caliper pixel programs
at offsets `0xe0ab8` and `0x40a94` give `T.rgb * lerp(tint.rgb, 1, T.a) * PaintScale`
plus scalar Phong lighting. No cube or Fresnel term. Both Normal.xml files default to
scale 1, specular 0 and power 128. Use the native decal program's unbaked tint vector
and existing Phong units. Keep RGBA including filtered edges and mips. A centroid alpha
survey cannot establish opacity over the sampler footprint.

Both games read `CaliperRGBFront` into paint slot 3 for both axles, default `0xffb2b2b2`
(FH1 `0x82543904..3a20`, FM4 `0x82407c40..7d60`). The slot passes through FH1
`0x824d2da0..2db8` / FM4 `0x823d58a0..58b8`. The routines at `0x82548f0c..0fa8` /
`0x82412150` extract ARGB bits 16, 8 and 0 times 1/255 into the +0x30 vector.
FH1 `0x82db1e58..1e68` and `0x82db1980..19dc` replicate this tint across the car.
The shader upload reads +0x530 (FH1 `0x82d97104`) / +0x550 (FM4 `0x828f0cfc`).

**Confirmed-static, caliper sampler state (#267).** In both games' race effect
(`media/shaders/cars/shaders_v16.fxobj`), `caliper/p0`, `rotor/p0` and
`brake_badge/p0` share the same sampler-state block (FH1 `ss = 0xf8350`, FM4
`ss = 0x4c950`, `+0x88` literal count 3) — identical on sampler 0 (`baseSampler`,
bound to `nodamage_LOD0.xds` by FH1 `0x82da3394` / FM4 `0x828fc82c`) to all 50
FH1 / 48 FM4 baseSampler car techniques (`body`, `badge`, `frame`, `rim`, etc.):

- `(sampler 0, 0x00 AddressU) = 2` (`D3DTADDRESS_CLAMP` / `GPUCLAMP_CLAMP_TO_EDGE`)
- `(sampler 0, 0x04 AddressV) = 2` (`D3DTADDRESS_CLAMP` / `GPUCLAMP_CLAMP_TO_EDGE`)
- `(sampler 0, 0x18 MipFilter) = 1` (`D3DTEXF_LINEAR`)
- `BorderColor` (`0x0c`) is unused. (Tiling techniques such as `tire` and
  `grille1_alpha` explicitly set `AddressU = AddressV = 0` = `D3DTADDRESS_WRAP`.)

Both games' `caliper` VS (FH1 `0x5ee50`, FM4 `0xf594`) and `brake_badge` VS
(FH1 `0x605e4`, FM4 `0xf594`) emit only `uv1CompressionFactors` (`uv * scale +
offset`) into `oT4.xy`. Their `tfetch` microcode on `tf0` (`a1 = 0x1f1ff688`,
`a2 = 0x00004000`, `denorm = 0`) uses fetch-constant filter/aniso states and
computed LOD (`comp_lod = 1`). In `default.xex`, the car draw function (FH1
`0x82da0c58..1144`, FM4 `0x828fa3b0..a8a4`) passes `flags = 0` at `0x2b4(effect)`
into `FXLEffect::BeginPass` (FH1 `0x8244c590`, FM4 `0x82350698`), whose literal
loop (`FH1 0x8244c8ac..8f0`, `FM4 0x823509b4..9f8`) dispatches
`D3DDevice->SetSamplerState[state]` via the D3D sampler table (`FH1 0x8328d2c0`,
`FM4 0x82d74ce0`): `SetAddressU` (`FH1 0x823f0be8`, `FM4 0x8239b728`,
`rlwimi r9, r5, 0xa, 0x13, 0x15` -> `clamp_x` bits 10..12), `SetAddressV`
(`FH1 0x82467430`, `FM4 0x822a7500`, `rlwimi r9, r5, 0xd, 0x10, 0x12` ->
`clamp_y` bits 13..15) and `SetMipFilter` (`FH1 0x824673f0`, `FM4 0x8239b680`,
`rlwimi r8, r5, 0x17, 7, 8` -> `mip_filter` bits 23..24). The car renderer
subsequently sets only sampler 0's `MinFilter`/`MagFilter`/`MaxAnisotropy`
(FH1 `0x82da1090..1114`, FM4 `0x828fa7fc..a884`) and never modifies `AddressU`
or `AddressV`.

**Out-of-tile UVs and `CLAMP_TO_EDGE` packing (`calipers.py`).** Across all 721
roster cars (679 eligible, 2,578 corners), 45 corners (49 subsections) on 18
cars cross a UV tile boundary or lie outside `[0, 1]^2`. Because DSF's
`FORZA_Decal` sampler uses `D3DTADDRESS_WRAP`, keeping the uncropped 2048²
`nodamage_LOD0.xds` both bloated `caliper_lod0` to 5,440 KiB and wrapped
out-of-tile coordinates onto unrelated atlas regions (e.g. `DOD_ChargerRT_69`
and `PON_TransAm_73` at `v = [-0.855, -0.771]`). `calipers._clip_clamp_uv` and
`calipers._pack_clamped` now enforce Forza's `CLAMP_TO_EDGE` mode:

- Wholly in-bounds triangles are untouched. Wholly outside triangles clamp to
  `[0, 1]` without splitting. The 89 straddling triangles across 10 cars split
  cleanly along `u = 0, u = 1, v = 0, v = 1` (+250 triangles roster-wide),
  interpolating positions, renormalized normals and `calipers.bake` sky via
  barycentric weights (`ClippedMesh`) so the interior retains its exact UV
  gradient with zero T-junctions.
- Packed sub-atlases fill their 4-texel block-aligned guard borders by
  `np.clip` (`CLAMP_TO_EDGE`) rather than modulo wrap (also fixing guard-border
  wrap bleed on 101 in-bounds cars whose caliper charts touch an atlas edge),
  preserving bit-exact BC3 alpha blocks for every in-bounds source block while
  retaining clamped edge-texel DXT5 alpha on out-of-bounds guard blocks.
- When packing cannot shrink below the full sheet (`AUD_3_R18TDI_11`, whose
  remapped `grille1` covers `[0, 1]^2`), UVs inset to `[0.5/w, 1 - 0.5/w] x
  [0.5/h, 1 - 0.5/h]` to prevent opposite-edge wrap bleed at mip 0.

Across the 679 eligible cars (2,578 corners), fleet-wide `caliper_lod0` DDS
storage drops from 245.17 MiB (pre-#901) / 144.76 MiB (`e64770a0`, PR #901's
`D3DTADDRESS_WRAP` layout) to 142.69 MiB (-2.06 MiB vs `e64770a0`, -102.48 MiB
vs pre-#901, 0 bigger). Six of the 18 out-of-tile cars shrink 2x–16x further
against `e64770a0` (`DOD_ChargerRT_69` and `PON_TransAm_73` `256x256` 85 KiB ->
`128x32` 5 KiB; `MER_35_SLSAMG_11` `1024x1024` 1,360 KiB -> `256x256` 85 KiB;
`ACU_NSX_97` `512x512` 340 KiB -> `256x512` 170 KiB; `MAZ_55_787B_91` `512x512`
340 KiB -> `512x256` 170 KiB; `POR_Panamera_10` `512x1024` 680 KiB -> `256x1024`
340 KiB), while the remaining 12 keep the same DDS dimensions and switch from
`WRAP` to Forza's `CLAMP_TO_EDGE` on every out-of-tile triangle. The 370Z's
five packed regions are already inside one tile.

**Confirmed-static, Driver 1.04.** Of 150 vanilla hierarchies, 130 have roles 155 and
156 and none have roles 157 through 162. All 138 four-wheel hosts accepted all 15
non-empty corner subsets (2,070 trials). The wheel table, existing LOD links and panel
aliases survived, including host 268's two model-1 records. Leave the 12 six-wheel hosts alone.
Reuse existing front records, including hosts 187 and 236 where they are not wheel parents.
Move the selected records' hinge pivots to their own wheel centres.
Hosts 118, 277 and 301 have front records with no hinge or slot. Supply the missing pivots
using the same type-1 layout as 227's front pair. Insert absent uprights immediately before
the corresponding wheel in preorder, retaining the physics wheel as child. Update subtree
sizes, leaf/pop fields and the independent panel slot and model numbers. VDCL semantic 9
holds the pair. Leave semantic 8 alone. Each upright has its own MODL part and exterior
LOD link. The body and individual part reference the same draw at the nearest full and
exterior masks, as for detachable panels.

The normal transform loop at `0x8a3c2e..3d5b` dispatches 155 through 162 via
`0xf3ee88 = [2,0,3,1,5,4,6,7]`. It passes spin 0 at `0x8a3d34` to `0x8a28d0`.
The wheel path passes 1 at `0x8a4376`. Thus use LF 155, RF 156, LR 157, RR 158.
The clean loop at `0x8a43c0` tests the flag from `0x87a8e0` (vehicle +0xc04/+0xc08
both zero or masked LOD 1). Its role test at `0x8a459c..45b8` only admits 1, 155 and 156.
Neither parentage nor a pivot selects the rear branch there.

The runtime module checks the complete role test before extending its last jump.
Only type-1 records with role 157 or 158 and the reserved hub UID bytes match (swapped
UID +3 = 0x2d, +5/+6 = 0x12/0xf0, Builder counters 0xf01 through 0xf08). The test
uses the live record in both archive modes. It allocates no per-car state and calls
the game's existing no-spin path once per tagged rear part. The package builder
requires `archive.rear_hubs_v1` from actual type-1 rear records after all size retries.
Front-only and budget fallbacks carry no such requirement. The manager checks the file
marker. It cannot verify a live patch. The plugin checks the PC 1.04 PE timestamp
`0x4ec0d92b`, image size `0x19c0000` and .text size `0x9c7171`. A different executable,
changed branch bytes or `[rear_hubs] enabled=0` leaves the loop untouched and logs
the reason. With this module inactive, the stock clean path leaves the rear upright
static. Use `--no-brake-calipers` for a build without that dependency.

**Confirmed-runtime, VM1.** Vertex shader matrices sampled at the rotor and upright
draws in the same frame distinguish spin, steering and suspension. Apply the upright
matrix to its rest pivot and compare to the wheel translation in chassis space. Compare
the signed axle vectors and track the two up vectors separately.

- `vm1-20261219-212306` gave 520 front marker samples each with axle error below
  0.000003. Reusing front roles at the rear in `vm1-20261219-213534` inherited steering
  (0.772 axle z). In `vm1-20261219-214943`, clean stock 157/158 stayed at identity.
- With actual 370Z geometry in `vm1-20261219-220548`, the front pivot error stayed
  below 0.010 mm. The rear missed by 27.14 mm clean and less than 0.006 mm after
  damage. The diagnostic extension in `vm1-20261219-220906` gave 464 exterior and
  12 full samples per corner. Rear error stayed below 0.0061 mm per axis over
  26.38/29.67 mm travel. Front axle z reached 0.9654, rear stayed below 0.000002.
  Rear upright up stayed above 0.99959 while the rotor crossed both signs.
- `vm1-20261219-225104` used the guarded production plugin with a merged archive,
  packages off, 370Z trial ID 304 and vanilla 227. The logger sampled every fifth
  frame. Each corner had 549 exterior and 50 full samples, one draw each. The rear
  centre error stayed below 0.0062 mm per axis through 38.66 mm vertical travel,
  front below 0.010 mm through 66.94 mm. The rear axle z stayed below 0.000002
  while the front reached 0.9568. Rear up exceeded 0.99949 and rotor up reached
  both -0.999 and +0.999. Both IDs completed the 8 mph views, steering lock,
  fullVisualDamage, forceOpenPanels and removeAllPanels. The 370Z was a diagnostic
  build with a chase ring. The final budget policy omits its calipers.
- `vm1-20261219-230201` used the Countach (8) with its whole cabin and vanilla
  210. The first launch failed before world load. On retry each corner had 587
  exterior and 48 full observations. The four 293-triangle draws at exterior index
  offsets 199446/200325/201204/202083 and full 97923/98802/99681/100560 each occurred
  once per sampled car frame. Another 293-triangle draw at 64887 is unrelated.
  Peak error per axis was below 0.0065 mm front and 0.0063 mm rear over 46.78 and
  33.73 mm travel respectively. Front axle z reached 0.9454, rear stayed below
  0.000002, rear up above 0.99963. Both IDs completed all three damage stages.
  A wall obstructed the control's late fixed views.
- `vm1-20261219-230529` loaded the diagnostic 370Z as a remapped package (1 to
  304) over the stock archive using the plugin rebuilt after #798. The log reported
  one package kept and hooked, none failed. The non-player car was observed before
  Shift entry at rest and in motion, then under player control. All four draws
  occurred once per sample, 82 full and 269 exterior observations each. Full rear
  rotor up ranged from -0.9996 to +1 while upright up stayed above 0.99969.
  Maximum rear error was 0.0054 mm full, 0.0059 mm exterior. Exterior front
  travel reached 67.41 mm and rear 36.02 mm. The run completed all damage stages.

**Spool limits and controls.** Measure each entry at its actual aligned size. Preserve
the no-caliper build's cabin, rotors and artwork mips. Allow the caliper family to spend
its own mips. If that fails, omit the optional parts and clear the conversion caches
before rebuilding with the original panel numbering. A provisional LOD 1 cabin with
crowded rotors still takes the normal plain-rotor retry. Do not introduce new cross-entry
material dependencies. In all 150 stock cars, excluding local and SSIC definitions,
239 exterior SBBH material references resolve only in the interior and 45 only in the
full entry (108 cars overall). Another 120 interior references on 86 cars resolve only
in the full entry. None were unresolved. The two load predicates are independent, so
those counts do not guarantee arbitrary MACO availability in another entry.

The paired ten-car run with the same trim and spool recovery changes produced 14 new
parts. Countach, F430 Scuderia and 575 kept both axles and the Mini Cooper S kept the
front pair. The 370Z stepped down to a chase ring and the 250 GTO to LOD 1 on their
trials. Ibiza exceeded the 0x280000 full read limit at 0x2ad000. All three retained
the original whole cabin by omitting calipers. The Beetle, Durango (placeholder)
and Roadster controls were unchanged. No other family lost a mip. Repeating Countach,
Ibiza and 250 GTO with and without a remembered full-only probe gave byte-identical
vehicle triplets. The Countach's skip-full triplet was identical with the option on or
off, and its full-only entry matched the full entry of the normal build. A rotor-only
stamp refreshed once and the next extraction reused the cache. All ten packages passed
lint and both desktop and web worker manifest validation. Only the three four-corner
packages requested rear support. Removing that requirement failed validation.
The Mini has 1,289 triangles per front caliper, 2,578 in total.
The retained cars have 2/16/4/8 caliper submodels per body at both LODs (Mini,
F430, Countach, 575). Each draw belongs to exactly one upright. The Countach's
second chassis has its own four IDs with identical SBBH bytes after the UID.

The repeat against the integrated cabin recovery code (`out/calipers/recheck-before`
and `recheck-after`) kept the same 14 parts. All six omitted cars had byte-identical
worker chunks and package vehicle data. The Countach differed from the VM1 car only
in 22 SPSR paint parameters. In a separate VIP_Viper_13 build the calipers would
have reduced the whole cabin to a chase ring, so the converter omitted them.
The source material check counted 8,024 caliper triangles and 72 badge triangles
in total, with 18 badge triangles per corner. On a test MACO template,
both colour and depth checks passed for the full and exterior materials, with
the source PaintScale of 0.25 and badge alpha clip of 0.5. The badge has no
in-game confirmation.

**Caliper-first mip fit and retry ordering (`port_car.py`, `calipers.py`, #267).**
On a full-entry overflow with calipers, `calipers.fit_texture` tries spending
only `caliper_lod0` mips before `decals.fit` touches any other artwork family
(restoring `caliper_lod0` cleanly if that alone cannot resolve the overflow).
During a paired comparison, `calipers.restore_artwork` syncs every non-caliper
family whose mip count differs from the no-caliper baseline (both over-shrunk
and under-shrunk) and resets `caliper_lod0` from its full packed payload so the
largest fitting caliper mip is chosen without degrading any other family. In
`port_car.build_car`, whenever the no-caliper build independently steps down
along its ordinary ladder (`brake_rotors_crowded_cabin -> "plain"`, converted
cockpit overflow -> host interior, `brake_rotors_simplifiable -> "plain"`, or
coarser full/exterior LOD while drawn rotors remain), `_retry_calipers`
re-enables calipers on the new tier instead of leaving them disabled for all
remaining attempts.

Paired `port_batch` verification against `e64770a0`:
- **6-car `--vehicle-buffer --damage` (`out/before` vs `out/after`, `out/rc/calipers-267`):**
  All 6 cars retained their 20 calipers and passed lint. Three out-of-tile cars
  shrank `caliper_lod0` and kind-0 VEHC reads further vs `e64770a0`
  (`ACU_NSX_97` `340 -> 170 KiB`, `k0 0x8c6000 -> 0x89b000`; `DOD_ChargerRT_69`
  `85 -> 5 KiB`, `k0 0x7ea000 -> 0x7d6000`; `PON_TransAm_73` `85 -> 5 KiB`,
  `k0 0x7c0000 -> 0x7ac000`), `BUG_Veyron_09` kept `340 KiB` while switching its
  16 out-of-tile triangles from `WRAP` to `CLAMP_TO_EDGE`, and `NIS_370Z_10` /
  `LAM_Countach_88` stayed byte-identical. `render_compare` reported 4 changed
  cars (1 drawn differently: `PON_TransAm_73` `added side day 2%`, switching
  its out-of-tile `v = [-0.855, -0.771]` caliper from wrapped bright interior
  texels `[215, 211, 202]` to Forza's dark clamped top edge `[16, 14, 13]`;
  `ACU_NSX_97`, `DOD_ChargerRT_69`, `BUG_Veyron_09` rendered alike) and 2
  unchanged controls, with zero new flags.
- **27-car stock 2.5 MiB buffer (`--mdxn-limit 0x2C0000 --damage --no-forza-sound`,
  all 18 out-of-tile cars + 9 heavy/control cars, `out/before-stock` vs
  `out/after-stock`):** All 27 passed lint; 4 -> 4 cars (16 -> 16 corners:
  `CHE_3_CorvetteC5R_04`, `LAM_Murcielago_05`, `NIS_SkylineGTR_93`,
  `LAM_Countach_88`) kept calipers with zero cabin, rotor, or non-caliper
  artwork mip regressions. `NIS_SkylineGTR_93` resolved its full-entry overflow
  in a single conversion (2 -> 1 runs) via `calipers.fit_texture` (`caliper_lod0`
  `512x256 -> 256x128`) without touching `undercarriage.xds`, and
  `HOL_HSVGTS_11` / `FER_F151_11` retried calipers after stepping to plain
  rotors (`3 -> 4` attempts, omitting them because calipers would degrade the
  plain-rotor chase cabin under 2.5 MiB). Under `--vehicle-buffer` (32 MiB),
  all 675 eligible-with-drawn-rotor cars of the 721-car roster (2,560 corners;
  the other 4 of 679 stock-caliper cars lack drawn rotors) retain calipers on
  attempt 1.
- **Confirmed-runtime headless VM2 (`vm2-20261221-163829` before on `e64770a0`
  vs `vm2-20261221-164158` after, `ProbeIds '1,2,3,4,5'`, `Views 'wheels,fq'`):**
  All five cars (`ACU_NSX_97`, `DOD_ChargerRT_69`, `BUG_Veyron_09`,
  `PON_TransAm_73`, `NIS_370Z_10`) spooled and completed every view with
  `stage=finished`, `crashed=False`. Visual inspection of the wheel closeups
  confirmed crisp calipers across all five cars, including `DOD_ChargerRT_69`
  and `PON_TransAm_73` at `128x32` (5 KiB), `ACU_NSX_97` at `256x512` (170 KiB),
  and `BUG_Veyron_09` with its 16 out-of-tile triangles clamped cleanly.

### Uprights in static renders

**Confirmed-static, Driver 1.04 and the Web Builder scene loader.** The wheel
and upright paths at `0x8a4376` and `0x8a3d34` call `0x8a28d0` with and without
spin. The runtime matrix captures above establish that their pivots travel
together. At rest the upright vertices are already in body space.
`calipers.settle` shifts their encoded Y to follow the raw UPVH wheel table
after handling. Moving only the rotating wheel to its visual rest position
therefore leaves the upright behind by exactly the opposite travel, up to
vertex quantisation.

`car_render` pairs type-1 roles 155/156/157/158 with type-2 roles 27/28/29/30
respectively (`forza2dsf.hubs.CORNERS`). Read the active wheel index at
`+0x42` and add `rest_hubs[i].y - UPVH.wheels[i].y` to vertices with the
upright's semantic 9 slot and model (bytes 0 and 1, record `+0x34` and
`+0x2a`). This works for vanilla 187, whose uprights aren't wheel parents.
Apply once per vertex buffer before gathering body draws, including the
positions-only silhouette. Both kind 0 and kind 2 can list an upright draw
in part 0 and again under its own part. Keep wheel-local positions separate
and leave kind 1 alone.

Prediction and check on FH1 `BMW_M1_81` (ID 120, host 205). Its front and
rear hubs move −16.043 and −22.393 mm at rest. Compare the Y coordinates of
all 3,856 caliper triangles relative to the displayed hubs with the four
Forza LOD0 caliper files, sorted per corner. The Web Builder exterior
(`model_preview._load`) and full mask 4 give the same mean errors.

| Axle | Triangles | Before | After |
| --- | ---: | ---: | ---: |
| Front | 1,932 | +16.114 mm | +0.071 mm |
| Rear | 1,924 | +22.461 mm | +0.068 mm |

The largest absolute error was 0.193 mm or less. The two rounding steps,
`encode_vertices_batch` and `calipers.settle`, each allow half a position
short, together 1/4096 m (0.244 mm).

Survey of indexed draws in the existing 721-car build and 150 vanilla
vehicles (`out/posed.jsonl`). Compare raw and posed vertex buffers, count
each repeated draw once, and check the bound pairs and wheel indices
against each port's `brake_calipers` report. All 2,580 drawn corners
matched. No wheel or cabin draw used those pairs.

| Source | Cars with travel, full / exterior | Upright triangles, full / exterior |
| --- | ---: | ---: |
| FH1 (170) | 152 / 152 | 800,821 / 800,821 |
| FM4 (551) | 528 / 528 | 2,704,696 / 2,704,696 |
| Vanilla (150) | 125 / 127 | 2,961 / 13,187 |

The other 41 ports have no drawn calipers. Vanilla 152 and 197 bind
upright vertices only in the exterior at these LODs. The translation
also applies to vanilla front upright geometry with ordinary body
materials. It requires no new suspension mesh or archive changes.

### FH4 stock non-spinning calipers

Confirmed-static across all 761 non-traffic FH4 cars (759 player scenes) and
confirmed-runtime in-game. Implemented in `src/dsfforza/convert/fh4_calipers.py`,
wired through `fh4.py`, `build/fh4.py`, `forza2dsf/car.py` (`SceneCalipers`),
`forza2dsf/calipers.py`, and `forza2dsf/conversion.py`.

**Filtering and pairing (`fh4_calipers.read`, `calipers.prepare`).**
Selects `scene.part_brakes.models` with `bone_name in ("hubLF", "hubRF", "hubLR",
"hubRR")` and `draw_groups & EXTERIOR` (excluding 6-wheel middle axles
`hubLM`/`hubRM` on `HEN_Velociraptor6x6_18` and `MER_G63AMG6x6_14`, and
chassis-mounted `inboardCaliper*` on 3 inboard-brake cars). Each corner pairs
with its stock rotor on raw `m.bone_name == "spindle" + corner` (`"rotor" in
m.path.lower()`; `fh4.spindle("hubLF")` maps to `"spindleLF"` and is not used
here). Rejects corners whose paired rotor filename contains `"drum"`, axles
marked `"Drum"` in stock `List_UpgradeBrakes` / `List_BrakeType` (16 corners on
8 cars: `AMC_Rebel_70`, `CHE_ElCaminoSS_70`, `DOD_ChallengerHemi_70`,
`FOR_FalconXAStreet_72`, `FOR_FalconXAStreet_HE_72`, `NIS_Skyline2000GTR_71`,
`OLD_442_69`, `TRI_TR7_79`), and 12-triangle drum-placeholder cubes
(`tri_count <= 12`, defensive guard alongside `"drum"` rotor filename rejection
which already drops `TRI_TR7_79` front spindles). Drops `nodraw` and true cavity-backing
`backfacinggeo` (`shader in ("simplediffuse", "zeroblack")` or `parent_stem in
("backfacinggeo", "zeroblack", "frame")`) while keeping real caliper geometry
whose slot happens to be named `backfacinggeo` (`CHE_CorvetteStingray_67`, 560
tris per corner on `ch1ch2normlerpch1glossdiff`).

**Hub-relative 3D transform (`CarScene::BrakePart::InitLocalTransforms`
`0x14250F5B8`, `CarPresentation::SetWheelAndTireTransforms` `0x142A57058`).**
Reads `rc = bone.transform[3][0]` from the paired rotor's `skeleton.bones` in
priority order `rotor{corner}_center` -> `rotor_center` -> `rotorLF_center` ->
any `rotor*_center` -> `0.0` (recovering 20 corners such as `BMW_M5E39_03`,
`LAN_Delta_92`, `MAS_Ghibli_14`, and `VOL_850_97`). Applies the full 3x3 linear
part `cal_T[:3, :3]` (automatically handling 47 non-unit scales `0.81..1.32`,
including 3 cars with non-uniform `cal_T[:3, :3]` scales via `mat_3x3` +
`inv(mat_3x3).T`, and reversing triangle winding when `det < 0`, as on
`JEE_Gladiator_20` `hubRF`), hub-relative translation
`x_off = (spindle_x + rc + hs - width_m / 2) * (-1 if is_right else 1)`,
`dy = cal_T[3][1] - rot_T[3][1]`, `dz = cal_T[3][2] - rot_T[3][2]`, converts to
Forza space `(x, y, -z)` (never pitched by `_apply_rake_pitch`), and bakes
per-axle `tyre_centre` alignment so both front and rear calipers align to
sub-millimetre precision with `fh4.py`'s embedded rotors.

- **Skeleton `hub -> spindle` offset choice (`_hub_spindle_x_correction`):**
  `MCL_Speedtail_19` is the sole car in the 761-car roster whose stationary
  front aero covers (`suspension_a.modelbin`) bind to `hubLF`/`hubRF` and whose
  `*_skeleton.modelbin` offsets `hubLF`/`hubRF` inboard of child
  `spindleLF`/`spindleRF` by `±0.1500 m`, matching `mcl_caliperlf_099.modelbin`
  / `mcl_caliperrf_099.modelbin`'s `translate.x = -0.1500 m` to four decimals.
  When a caliper misses its paired rotor disc without the skeleton offset,
  applying `*_skeleton.modelbin`'s exact `hub - spindle` inboard offset (when
  `spindle.parent == hub` and `|dy|, |dz| < 1 mm`) restores rotor straddle
  (`MCL_Speedtail_19` `LF`/`RF`: `mid = -0.0402` vs `disc_mid = -0.0407`,
  0.5 mm error, tucked cleanly behind the front aero cover cutout) while leaving
  all already-straddling cars (including stale-skeleton `MAS_Ghibli_14` and
  `MER_CLKGTR_98`) untouched.

**Materials, overrides, cutout atlas, and dual-LOD (`CarLightScenario.pc.pso`
DXBC, confirmed-static).**
- Applies CarRenderModel11 v16 `material_overrides` (122 overrides across 24
  cars, e.g. `BMW_M4GTS_16`, `CHE_Camaro1LE_18`, `HYU_VelosterN_19`,
  `BUG_Divo_19`, `DOD_ViperACR_16`) and `ManufacturerColors.bin` `seq=0` finish
  groups when `paint_flags` is nonzero (9 cars, e.g. `BUG_Chiron_17`,
  `KOE_Jesko_20`, `MER_CLKGTR_98`).
- Opaque shaders (`render_pass == 0x11`, 20 shaders): evaluates normal-incidence
  linear reflectance `R_fh4 = diff_lin * (1 - F0) + F0` -> sRGB swatch,
  including `ch1ch2normlerpch1glossdiff` unconditional `F0 = lerp([3]*[4], 0.04,
  0.5)` (`MER_AMGGTR_17` satin gold `(184, 143, 73)`), `ext_simplemetal` type-0
  vector `2475239088`, `ambakes_genericmaterials` type-0 vector `3222774398`,
  and `carpaint_standard` `PaintColorColorParam [2]` (`CHE_CorvetteZ06_15`
  yellow). Active opaque diffuse textures (`BASE_MAP` / `carpaint_standard`
  `[14].w`, 6 draws across the roster including `CIT_DS3Racing_11` and
  `MER_CLKGTR_98`) are preserved as textured tiles.
- Alpha-tested logos & badges (`opac_on` / `render_pass & 0x20`, 14 shaders):
  decodes opacity masks (including `DXGI_FORMAT_BC4_SNORM` via `fh4.signed_mask`
  for `POR_911TurboS_14`) and optional `BASE_MAP` diffuse into RGBA tiles
  emitted on `brake_badge` (`clip=0.5`). Undecodable/missing cutout draws (2
  across 761 cars) are skipped cleanly and never emitted on opaque swatches.
- Packs `16x16` swatches + 4-texel wrap-padded tiles (0 horizontal guard pad on
  full-width tiles, which wrap into themselves under `D3DTADDRESS_WRAP` at every
  mip) into one smallest power-of-two sRGB DXT5 DDS (`dwCaps |= 0x8000`).
- Emits dual LOD: FH4 LOD0 (`bit 1`, `lod=0`) for exterior and FH4 LOD1 (`bit 2`,
  `lod=1`, falling back to LOD0 on `FIA_131AbarthStradale_80`'s 4 corners) for
  full, cutting median triangles per corner from `1,370` to `305` in kind-0
  entries. `calipers.bake` builds its self-occlusion BVH from `lod == 0` only
  and bakes sky onto both `lod0_vertices` and `lod_vertices`.

**761-car offline roster survey:**
- **761** non-traffic FH4 cars (**759** player scenes): **664** cars emit
  calipers (**573** both axles + **91** front-only = **2,474** corners), **0**
  crashes, **0** invalid UVs.
- Draws: **6,124** opaque (including **6** textured opaque), **1,829** cutout
  logos decoded, **2** missing-texture cutouts skipped, **4** LOD1 fallbacks.
- Geometry & atlas: median `1,370` tris/corner LOD0 (max `8,473`), `305`
  tris/corner LOD1 (max `3,890`); atlas median `43,648` B (~43 KiB; 275 cars at
  `64x64` = 5.4 KiB, p90 `348,288` B, max `696,448` B).
- Rotor straddle: **2,473 / 2,474 corners (99.96%)** straddle their paired rotor
  disc within 15 mm; the sole remaining miss is `MIT_LancerEvoVIGSR_99` `RF`
  (authored defect: `rotorRF` names its `0.0463` bone `controlArm` instead of
  `rotorRF_center`).

**Paired builds, control checks, and in-game verification (confirmed-runtime):**
- **FM4/FH1 non-regression (`NIS_370Z_10`, `72f73142` vs `feat/fh4-brake-calipers`,
  `out/rc/fm4-control`):** `render_compare diff` reports `0 changed, 1 unchanged`
  (100% byte-identical drawn data).
- **6-car FH4 paired builds (`out/before-fh4` vs `out/after-fh4`, `out/rc/fh4-brake-calipers`):**
  `POR_911GT3RS_16`, `MER_AMGGTR_17`, `CHE_CorvetteZ06_15`, `BMW_M4GTS_16`,
  `MCL_Speedtail_19` (+376..+968 KiB/package, all 5 gain `archive.rear_hubs_v1`
  and `archive.decal_shaders_v1`, 0 lint problems) and 0-caliper control
  `PEE_P50_62` (byte-identical `18,138,472` B, no `rear_hubs_v1`, 0 changed
  pixels across exterior and full).
- **In-game verification (`-Remote ocean` Wine/DXVK + `dsfcars.asi`, all 5 runs
  `stage=finished`, `crashed=False`):**
  - `POR_911GT3RS_16` (ID 304) and `MER_AMGGTR_17` (ID 305): paired `before`
    (`ocean-20261226-061613`) vs `after` (`ocean-20261226-062800`,
    `wheel,wheels,wheel+mph50`) and steering lock (`ocean-20261226-063948`,
    `lock` + `Left`) confirm sharp front & rear calipers with crisp alpha-cutout
    `PORSCHE` and `AMG CARBON CERAMIC` lettering, stationary under 50 mph wheel
    blur and turning cleanly with full front steering lock.
  - `CHE_CorvetteZ06_15` (ID 306) and `MCL_Speedtail_19` (ID 307): paired
    `before` (`ocean-20261226-064336`) vs `after` (`ocean-20261226-065344`,
    `wheel,wheels,wheel+mph50`) confirm bright yellow `CORVETTE` calipers
    stationary under 50 mph blur and `MCL_Speedtail_19`'s silver `McLaren`
    caliper sitting cleanly behind the front aero cover cutout with zero
    blur-disc clipping.

**Documented scope / follow-ups:**
- 19 authored-defect caliper corners across FH4 (including `MIT_LancerEvoVIGSR_99`
  `RF` missing `rotorRF_center`), 3 inboard-brake cars (`inboardCaliper*`), and
  2 6-wheelers (`HEN_Velociraptor6x6_18`, `MER_G63AMG6x6_14`, outside the
  4-wheel hub table).
- `MCL_Speedtail_19`'s front aero covers live in `suspension_a.modelbin` (bound
  to `hubLF`/`hubRF` in FH4, currently static on `body` in `fh4.py`), separate
  from `part_brakes` calipers.

### Caliper sky (#819)

**Source check (confirmed-static).** FH1 `RUF_Rt12R_11` has four
`caliper_noOcclude` colour subsections. The section remapper above selects
`caliper`. At 8,454 of 8,774 triangle centres the nearest level-zero texel
of the 2048² `nodamage_LOD0.xds` at transformed UV0 is RGBA (249,201,65,255).
Xenos PWL gives linear (0.95308, 0.57478, 0.06452). Alpha 1 selects the
texture alone in the lerp above. Although the slot contains 0xF0BE00,
changing that tint would have no effect here. In the PC draw, the repacked
BC3 s0 reads as sRGB and decodes to (0.92158, 0.56471, 0.06848) on the
two patches below. Recompression slightly reduces luminance.

FH1 VS 0x5ee50 and FM4 VS 0xf594 unpack all four SH coefficients with
c126, then dot against c37–39 for hemisphere light H and c36 for directional
transfer. The PS uses H from interpolator 2.xyz. With scale 1, zero
specular and fog off, the linear result of FH1 PS 0xe0ab8 (clauses at
15, 21, 27, 33, 39) and FM4 PS 0x40a94 (34, 40, 46) is

```text
T.rgb * lerp(tint, 1, T.a) * (H + shadow * c42.rgb * ((1 + N.L)/2)^4)
```

`out/replay.py` ran the two disc effects through `tools/re/xenos.py` with
the source yellow, alpha 0, 0.5, 1 and N.L −1, 0, 0.5, 1. FH1 tf13
visibility 0, 0.3, 1 and FM4 full track light without self-shadow gave
48 matches within 3e-16 after squaring the output. No paint coat.

**DSF bake (derived).** The old converter treated byte 0 alone as a
scalar divided by 105 and multiplied by the unobstructed sky fraction.
Median first bytes on LF, RF, LR, RR are 110, 109, 110, 109. All saturate.
That calculation sees neither the arch nor the wheel. Apply the same
cosine sky integral as the body and wheel bakes below at the stationary
upright. DSF has no rotating caliper sky channel. Average visibility over
relative wheel angle, retaining the upright's orientation to the horizon.

* In each fitted hub frame (+x outboard), test upward rays against the
  caliper itself and that corner's opaque arch geometry. For each clear
  ray rotate both its origin and direction about x and test the sharp
  wheel, tyre and rotor together. Count the ray once if both tests clear.
  The horizon stays fixed. A blur disc is a rendering of those spokes.
  Including it would seal their gaps.
* Use the body bake's front-face test, normal offset and 32 Fibonacci
  directions. Pair sample k with a full turn times its base-2 radical
  inverse, a third integration dimension. Both entries use the same bake
  from the finer wheel, just as the wheel uses the finest body arch.
  This is a geometric extension of the DSF bake to a new upright part.
* For each corner of both 2011 RUFs, the 2013 Viper and the 370Z,
  `out/converge.py` checked 256 evenly spaced pool indices against 1,024
  rays. Per-corner RMSE was 0.023–0.040, with mean bias within ±0.008.
  On the Rt 12 R, the arch and caliper alone gave mean 0.201–0.230
  across corners at 256 rays. Including the wheel gave 0.058–0.075
  at 1,024 rays. Native and NumPy agreed exactly on its 32-ray checks.
  Four corners cost 0.22–0.24 s per bake with native acceleration.

**ClearDay (confirmed-runtime, PC 1.04).** Build ID 1, palette 0, VM2
`vm2-20261220-161526` and `vm2-20261220-162118`. Local paintprobe
copies captured all decal samplers and VS panel and projection constants
with bloom enabled. Fixed cameras at (±1.92, 0.44, 1.22) looking at
(±0.75, 0.33, 1.20). Use half-open 1280×720 scene boxes and the
post-composite calculation from paint-re.md §9. All four captures have
exposure 2.0 (adapted luminance 0.06970, 0.05427, 0.03271, 0.02944).

| Face and scene box | Before → after frames | Interpolated sky | Predicted Y601 | Scene Y601 | Added bloom Y601 |
| --- | --- | --- | --- | --- | --- |
| LF sun (740,371)–(748,379) | 2602 → 3408 | 0.500 → 0.169 | 0.469 → 0.262 | 0.473 → 0.264 | 0.00261 → <0.00001 |
| RF shade (532,347)–(538,353) | 2684 → 3523 | 0.500 → 0.144 | 0.138 → 0.040 | 0.140 → 0.041 | 0.0000103 → <0.00001 |

For PS C0A61576, c41=(1,0,0,0), c42=(0,128,0,0), c43=(240/255,
190/255,0,0). Project the packed triangles through panel slots 7 and
6 and c160–166, interpolate sky, normal and UV. The prediction uses
the clean diffuse term before fog. The 4×1 s3 light map is white.
All nine s2 packed depth comparisons pass on both patches before and
after (3072² PSSM, c6–18). The clamped N.L is 0.252 left and 0 right.
The game multiplies ambient by sky and direct light by
`PSSM * (1 + 0.66 * (sky - 1))`. There is no second shadow-map test
in the bake. The full PS 69B729D2 uses the city light map for directional
visibility and the same sky factors. Checked the full entry statically.
Both patches had zero local bright-pass alpha. Their apparent glow came
primarily from surface illumination. The measurements do not bound
bloom on other facets or in other moods.

**Scope.** Of 721 installed-build chunks at 9e7c2aa0, 635 retained
calipers (143 FH1, 492 FM4). In both entries every one of their 2,400
uprights contained an indexed sky short off the new 4096/32 lattice.
Thus all 635 must change, with the same caliper eligibility. In
`out/before` and `out/after` every differing vehicle byte belonged to
a caliper position.w, including the Viper's brake badge. The Rt 12 R
changed 6,392 of 6,408 such vertices per entry. The Beetle chunk was
identical. See `out/rc/calipers/diff.json` for the five-car comparison.

### The hub and disc boundary (#524)

Confirmed-static on both left axles of 721 cars including DLC. Of 1,442 slots, 12 lack a
file and nine more have no drawn triangles after excluding shadows and blur. Of 1,421
drawable rotors, 567 have exactly `hub` and `rotor`, 304 exactly `hub` and `brake`. The
names alone can mislead. On the FM4 Elise 111S front the hub reaches the outer edge of
the disc. On the Veyron SS the `brake` mesh extends to the axis on the back.

Use the carbin's triangle assignments when the geometry confirms the two parts meet.
Intersect their sets of exact decoded positions, ignoring vertex splits for normals or
UVs. The shared points must surround the spin axis (no empty half-turn). The remaining
hub points lie inside the joint and the hat projects outboard (-x) of the disc. The
disc extends beyond the joint. Disc-only points at or inside its radius must be behind
the whole hub, as on a rear cap. This identifies the modelled parts, not the precise
contact area of the brake pads.

459 axles on 266 cars pass. As an independent check, intersect the undirected triangle
edges by endpoint positions. On all 459, every shared point has exactly two shared
edges, as predicted for a closed boundary. Forza's own disc triangles now stay on the
disc swatch, including the rear cap. For example, on the 370Z front the 32-point joint
is at 107.70–107.71 mm. The disc gets the 158 `brake` triangles, down from 242 when
the centroid cut crossed the hub. On the Veyron SS it gets 350 instead of 450.

The initial comparison against `39f887e0` changed the split on 416
axles (248 cars). The other 43 already matched. Paired face-on plots
showed no new gaps. The small R18 TDI hubs are in the source (20 shared
vertices on each axle).

The later size retry below supersedes the unconditional simplification
of 50 of these axles. Where `plain_rotor` is needed, meet the disc and
hat at the outer shared radius (Ibiza Cupra front 77.92 mm, 250 GTO
front 74.92 mm). The Ibiza rear hub extends past the joint.
`_rotor_hub_boundary` uses its outer radius of 70.88 mm on retry.
The full 1,040-triangle rear mesh fits without simplification.

### Rotor textures, calipers and limits (#524)

Confirmed-static. The stock `List_UpgradeBrakes.FrontBrakeTypeID` and `RearBrakeTypeID`
select part names. FH1 `0x824d24cc`, `0x824d281c` and FM4 `0x823d50bc`, `0x823d5410`
reference the columns. The `SELECT PartName FROM List_BrakeType` references at
`0x824d2548` and `0x823d5138` lead to the `.rmb.carbin` suffix and front rotor path
at +0x6f4 / +0x6e4. IDs 1–5 are Drum, Rotor_Steel, Rotor_Drilled, Rotor_Slotted,
Rotor_Carbon. Check the generic `media/brakes/14_rotor_*.rmb.carbin` meshes on both
discs. The largest number of `rotor` triangle UV0 centroids for each design falls
in its expected quadrant of **the same** texture (96/160 steel, 126 drilled, 130
slotted, 96 carbon). The car loaders reference the literal `cars/shared/rotor0.xds`
at FH1 `0x82da29d0` and FM4 `0x828fbe64`, pass the path to the resource load at
`0x82da2fbc` / `0x828fc454` and copy that resource across wheel records. No evidence
for a brake type minus one texture index.

Both games' `Shared.zip` has five DXT5 atlases. FH1 rotor0 is 256 square, all others
512. Each contains drilled and slotted discs above steel and carbon. Rotor1–4 show
blurred patterns. Rotor0 alpha cuts holes and slots, with opaque hub and disc faces.
On FM4 rotor0 the mean red bytes in those four quadrants (row order) are 132.7,
92.9, 156.2, 73.6 on the rings and 12.1, 13.7, 13.8, 18.0 inside. Measured from
texel centres at radius [85,128) and <83 around each quadrant centre, omitting the
transition for this measurement only. Across both games and all five images the
corresponding ring means span 131.8–132.9, 92.0–93.4, 154.8–156.2 and 73.3–73.6.
These are texture samples, not DSF red/gloss values.

The cached car-specific LOD0 meshes do **not** bind `shared/rotor0.xds` — they bind the car's own
`nodamage_LOD0.xds` (confirmed-static). In the car brake loader (`FH1 0x82da2938`, `FM4 0x828fbdd8`),
the branch at `FH1 0x82da2b98` splits generic/upgrade brakes (`media/brakes/*.rmb.carbin`, which
load `shared/rotor0.xds` at `0x82da2f88..0x82da3020` / `0x828fc454`) from stock car-specific brakes
(`<car>_rotor{LF,RF,LR,RR}_LOD0.carbin`, `FH1 0x82da3028..0x82da33f4`). After loading the stock
carbins, `FH1 0x82da3394` copies the car's own base diffuse texture (`r31+0xce4`, populated with
the 4 exterior textures at `0x82db540c..0x82db54d4`) into all 8 brake texture slots (`+0x4314`..
`+0x6bc4`), and `FM4 0x828fc82c` copies `r31+0xd84` (from `0x8290ba8c..0x8290bb4c`) into `+0x4b94`..
`+0x7754`. Visually, `nodamage_LOD0.xds` carries each car's exact brake disc, drilled holes,
vented edge strip, hub hat, drum, and floating-rotor bolts directly under the carbin's decompressed
UV0s (whereas `nodamage.xds` has a different UV layout).

In the technique remapper (`FH1 0x82da03d0` at `0x82da0514..0x82da05c8`, `FM4 0x828f9c30` at
`0x828f9cb0..0x828f9d4c`), for any section whose name contains `"rotor"`, every subsection other
than `ghost`, `geoShadowBrake`, `shadowMap`, `SMask` (FH1), `dropShadowBrake`, and `brake_badge`
is rewritten to technique `"rotor"` in normal race rendering (`!(lod == 0 && hi && showroom)`).
The `rotor` vertex shader (`FH1 0x5f62c`, `FM4 0xf594`) outputs standard decompressed UV0 (`uv *
scale + offset`, no extra UV transform), and its pixel shader (`FH1 0xe10c8`, `FM4 0x41178`)
fetches `tf0.rgb` via Xbox 360 Xenos piecewise-linear gamma (`sign_x/y/z = 3`, `sign_w = 0`,
`PWLGammaToLinear`, `research/forza-lenses-re.md` section 1; ignoring alpha), scales linear diffuse
RGB by unclamped `PaintScale` (`Normal.xml`: `0.6` FH1, `1.0` FM4, overridden by car
`ShaderSettings.xml` `<rotor>` — e.g. `TOY_Aygo_11` `5.0`, no 4.0 clamp), adds Phong specular
(`FH1`: `SpecularAmount * SpecularColor_lin * shDirectionalColourAndLum.w * (R.L)^SpecularPower`;
`FM4`: `SpecularAmount * SpecularColor_lin * (R.L)^SpecularPower`, where `Normal.xml` sets
`SpecularAmount = 2.0` FH1 / `0.9` FM4, `SpecularPower = 10`, and `SpecularColor = (1, 0.95, 0.8)`
CPU-linearised per channel to `(1.0, 0.8900, 0.6038)`, Rec. 709 luma `0.8927`, RGB mean `0.8313`,
per `forza-lenses-re.md` section 7), and adds zero cubemap reflection (`CubeScale = 0`).

**Derived swatches and part split (`wheels._sample_rotor_texture`, `_textured_roles`,
`ROTOR_TYRE_SWATCHES`):**
- Sample `nodamage_LOD0.xds` at four interior barycentric points per triangle, rejecting unmapped
  full-atlas placeholder meshes whose max triangle UV area is `>= 0.5 - 1/65535` (half the `[0,1]^2`
  unit exterior sheet minus one 16-bit UV quantisation step: exactly the 12 FH1 traffic cars whose
  8-triangle boxes have UV area `0.50`/tri — `AUD_A4Avant_04`, `BUS_TOUR_12`,
  `CHE_Express2500Cargo_05`, `DOD_Durango_99`, `FOR_TaurusSHO_10`, `GMC_YukonXL_01`, `KEN_T440_12`,
  `NIS_Leaf_11`, `TOY_Camry_07`, `TOY_CorollaDX_95`, `TOY_RAV4Sport_04`, `VOL_XC70_12` — vs
  `<= 0.010985`/tri on all 1,397 mapped rotors). Decode RGB with Xenos `PWLGammaToLinear`, multiply
  by unclamped `<rotor> PaintScale`, and group triangles by Forza's own authored UV charts
  (`(Forza subsection material, (3D position, UV0) connected component)`). Across the 62
  single-chart axles (4 drums, 24 unmapped traffic placeholders, and **34 mapped non-drum axles**
  such as `FOR_GT_05` and `TOY_Altezza_04`), the 34 mapped non-drum rotors partition radially by
  two-level area-weighted linear-luminance least squares (over radii past one `.carbin` encoded
  vertex-pool radial quantisation step `q_rad`) when the two halves map to distinct swatches (all
  34 split).
- Match each chart's area-weighted linear luminance to the closest of all **68** distinct `(R, G)`
  DXT1-RGB565-uniform 4-mip swatches measured directly from vanilla `GLOBAL_Tyre`
  (`00122b7bf7fa1227`, 512² DXT1, 4 mips): aligned 8×8 mip-0 blocks (the footprint of one mip-3
  texel) whose total min-to-max spread across all 4 mips stays within one DXT1 RGB565 quantization
  step (`R <= 255/31`, `G <= 255/63`), picking the block with smallest normalized RGB565 spread per
  distinct centre `(R, G)` and decoding with DSF's sRGB transfer. Equal-diffuse ties break by
  closest linear green to the derived Forza-to-`GPCH 104` hemispherical specular-to-sun flux ratio:
  `g_lin = (forza_spec_rel) * (D_sun / D_spec) * (30 + 1)`, with ClearDay `D_sun = 2.9127`
  (`2.9127284`) and `D_spec = 38.6662` (`38.6662068`, `research/paint-re.md` section 2). In FH1,
  `c42.w` (`shDirectionalColourAndLum.w`) is computed on the CPU using Rec. 601 `(0.299, 0.587,
  0.114)` (`0x82001110`, `vmsum3fp128` at `0x824363d0`, upload at `0x82436424`), so
  `c42.w / S_lum_709` cancels exactly for neutral sunlight and within ~0.18% for coloured 15:00
  sunlight (`0.601736` vs `0.600639`, zero swatch changes), giving
  `forza_spec_rel = SpecularAmount * SpecularColor_lum / (SpecularPower + 1)`. In FM4 (`0x41178`),
  specular omits `c42.w`, so `forza_spec_rel` divides by `FORZA_SUN_LUM = 0.60` (`research/paint-re.md`
  section 7). All drawn race rotor subsections use `rotor` gloss (respecting the race technique
  remapper; no showroom `<hub>` override). `dsf_materials.TYRE_SWATCH_RED` / `TYRE_SWATCH_GREEN`
  are built from `ROTOR_TYRE_SWATCHES` so the wheel blur ramp and gloss match automatically.
- Without `nodamage_LOD0.xds` (untextured builds, the 12 unmapped FH1 traffic boxes, synthetic
  tests), fallback swatches come from Xenos-decoded `shared/rotor0.xds` steel quadrant matched
  against the 68 swatches: FH1 (`PaintScale = 0.6`, ring `0.2161`, hub `0.0070`) -> `ROTOR_DISC`
  (`R 128, G 240`) and `ROTOR_HUB` (`R 21, G 0`); FM4 (`PaintScale = 1.0`, ring `0.3601`, hub
  `0.0117`) -> `R 161, G 38` and `R 28, G 4`.

The whole caliper is also a poor proxy. Read the left caliper carbins from the car
archives and compare the innermost vertex to the outermost shared position on the
642 paired axles with shared edges. It falls inside on 181, outside on 461 (370Z
front 102.1 vs 107.7 mm, Veyron SS front 129.0 vs 118.4 mm).

**Engine-limit fallback (`BRAKE_ROTOR_MAX_TRIANGLES` removed, #524):** No DSF 2,000-triangle limit
exists. The largest source rotor (`SEA_IbizaCupra_09` front, 9,410 tris / 8,320 unique vertices) is
well under `geometry.add_geometry`'s 16-bit submodel vertex bound. `brake_rotor_section` now keeps
full source geometry by default; `port_car.build_car` retries with `brake_rotors="plain"` (only
simplifying axles larger than `PLAIN_ROTOR_MAX_TRIANGLES = 448`, rebuilding the matching blur ramp
and wheel gloss via `dsf_materials.prepare`'s `tex_key`) if an entry hits `check_entry` limits or
crowds out the exterior's LOD-0 chase cabin (`conversion.py`), before falling back to dropping
rotors. In `plain_rotor`, the hat always meets the disc cleanly at `r0` (removing the fitted
`0.85 * r0` gap). For `r0`, `_rotor_hub_boundary` uses `_rotor_joint` on closed-seam two-material
rotors (459 axles) and `max(r_hub)` on the 411 additional two-material (`hub` + `brake`/`rotor`)
axles outside `_rotor_joint` (182 sharing triangle edges, 229 edge-disjoint; e.g. `HOL_HSVGTS_11`,
`AST_One77_10`, `SEA_IbizaCupra_09` rear) whose `hub` surrounds the spin axis strictly inside
`r_disc` beyond one `.carbin` encoded vertex-pool radial quantisation step
(`carbin._decode_pool` stores per-axis `step_a = |tmax - tmin| / |span| * max(|s|) / 32767` on
`_VertexPool.position_step`, giving `q_rad = hypot(step_y, step_z) = 6.6304 um` on `LOT_Elise111S_05`
front and cleanly rejecting `r_disc - r_hub = 3.5394 um`; minimum real ring width is `30.50 mm`).
`plain_rotor` computes disc/hat axial extents via `hub_mask` so stepped hats stay stepped even when
hub and disc map to the same swatch, preserves both outboard and inboard protrusions independently
on two-sided hats (50 axles under strict `hx[0] < rx[0]` / `hx[1] > rx[1]`: 41 macroscopic plus 9
sub-micrometre, all 9 below 448 tris, so 37 simplifiable `> 448` tris, e.g. `AST_Rapide_10`,
`BMW_M5_12`, at `14 * 32 = 448` tris), and emits no cylindrical hat wall inside `[rx[0], rx[1]]`
when the hat is recessed/flush (e.g. `SAL_S5SRaptor_10`: zero overlapping or opposing walls across
all 1,421 axles).
On single-material rotors, `drum` subsections build a uniform closed cylinder and non-drum rotors
split radially by two-level linear least squares when the two halves map to distinct swatches.

**721-car canonical roster survey (`fm4_dlc.for_source`, merged FM4/DLC DBs):**
- 711 cars with drawable rotors (1,421 axles), 10 cars without.
- **Texture-derived swatches:** 1,397 of 1,421 axles (699 of 711 cars, 98.3%) derive swatches and
  part boundaries directly from Xenos-decoded `nodamage_LOD0.xds` + Forza's `rotor` shader; only 24
  axles (the 12 FH1 8-tri traffic boxes listed above) use the `shared/rotor0.xds` fallback. All 711
  cars (1,421 axles) update swatches and/or geometry vs master.
- **Unconditional `plain_rotor` simplifications:** 207 axles (135 cars) before -> **0** after.
  Across all 1,421 axles (835 simplifiable `> 448` tris), `plain_rotor` uses `_rotor_joint` on
  459 (284), additional two-material `_rotor_hub_boundary` on 411 (258; 182 edge-sharing, 229
  edge-disjoint), two-level radial least squares on 411 (177), uniform `drum` cylinder on 111
  (111), uniform single-swatch cylinder on 5 (5), and untextured fallback on 24 (0 simplifiable).
  Verified 0 overlapping/opposing wall triangles and `<= 448` tris across all 1,421 axles under
  `plain=True` (including all 50 two-sided protruding hats: 41 macroscopic + 9 sub-micrometre, 37
  simplifiable `> 448` tris).
- **Geometry totals (before DSF wheel-part reuse / limit retries):** triangles `926,092 -> 1,431,375`,
  vertices `860,747 -> 1,252,165`, stride-20 + IB bytes per car delta: median `+0.0 KiB`, p90
  `+69.8 KiB`, p95 `+90.8 KiB`, max `+227.2 KiB` (`HOL_HSVGTS_11`).
- **Paired build, `render_compare diff`, and VM verification (`out/rc/brake-rotors-524-v2`,
  `vm1-20261216-155829` before on `990cea8c` vs `vm1-20261216-160524` after on `a816c73d`):**
  Built 7 cars (`SEA_IbizaCupra_09`, `FER_250GTO_64`, `NIS_370Z_10`, `BUG_VeyronSS_11`,
  `AUS_MiniCooperS_65`, `HOL_HSVGTS_11`, and no-rotor control `FOR_F350SuperDuty_08`; 7/7 lint ok).
  `SEA_IbizaCupra_09` (9,410 tris) and `FER_250GTO_64` (2,944 × 2 tris) both kept full source
  rotors and `"whole cockpit cabin"` on attempt 1 (`+392 KiB` and `+152 KiB` `.chnk`);
  `HOL_HSVGTS_11` (4,840 × 2 tris) caught exterior `VEHC` static buffer overflow
  (`0x282000 > 0x280000`) and retried cleanly with stepped 352-tri `plain_rotor` + rebuilt blur
  ramp, preserving `"chase ring"` (`+0` bytes). `render_compare diff` reported `FOR_F350SuperDuty_08`
  unchanged and every drawn difference strictly in `wheels` (`BUG_VeyronSS_11` side 9%,
  `NIS_370Z_10` side 6% / front3q 3%, `FER_250GTO_64` side 3% / front3q 2%). Confirmed in-game
  across all 6 rotor cars in both static `wheel` and `wheel+mph35` views (including Holden 35 mph)
  with zero crashes. Note: these paired builds, `render_compare diff`, and VM captures were taken at
  `a816c73d` (the 43-swatch palette); expanding to the 68-swatch DXT1 RGB565 palette at HEAD refines
  swatch granularity on five of the verification cars (`SEA_IbizaCupra_09` and `FER_250GTO_64` gain
  `R98/G53`, `NIS_370Z_10` / `BUG_VeyronSS_11` / `AUS_MiniCooperS_65` gain `R68/G6`, while
  `HOL_HSVGTS_11`'s simplified rotor is unchanged).

**Final #524 resolution — traffic placeholder omission, `shared/rotor0.xds` hub ratio, `Area_yz`
radial weighting, and multi-material hub boundaries (2026-12-21, confirmed-static):**
- **Traffic placeholder omission (`_is_rotor_placeholder`):** Disassembly of FH1 `CarModel::LoadBrakes`
  (`0x82da2938`, called from `0x82db5c38` at `0x82db5dfc`) shows it reads `CarModel+0x8fac`
  (`0x82da2968`), extracts bit 3 (`0x08` into `r28` at `0x82da2984`, copied from request `+0x830`
  bit 0 into `+0x8f80` bit 3 at `0x82db6570` / `0x82db6698..0x82db6e14` and into `+0x8fac` via
  `0x82d9d4c8`), and branches to `0x82da3898` skipping all brake loading when `0`. On 12 FH1 traffic
  cars (24 axles: `AUD_A4Avant_04`, `BUS_TOUR_12`, `CHE_Express2500Cargo_05`, `DOD_Durango_99`,
  `FOR_TaurusSHO_10`, `GMC_YukonXL_01`, `KEN_T440_12`, `NIS_Leaf_11`, `TOY_Camry_07`,
  `TOY_CorollaDX_95`, `TOY_RAV4Sport_04`, `VOL_XC70_12`), Turn 10 exported 8-triangle square-base
  exporter placeholder pyramids (`[-0.1, 0.1]^3`, or `[-0.0161, 0.0161]^3` on `TOY_Camry_07` /
  `[-0.0235, 0.0235]^3` on `TOY_RAV4Sport_04`, UV area `0.50`/tri spanning `[0, 1]^2`) into both
  rotor and caliper carbins while the other 6 FH1 traffic cars omit brake carbins entirely. All
  1,399 real Forza rotors have `>= 180` triangles and max triangle UV area `<= 0.010985`. Previously
  these 24 axles fell through to the untextured fallback and drew spinning 20 cm pyramids inside the
  wheels; `_is_rotor_placeholder` now detects the full-unit-square UV placeholder and
  `brake_rotor_section` returns `None`.
- **`shared/rotor0.xds` hub-to-ring ratio (`_ROTOR0_HUB_RATIO_FH1`, `_ROTOR0_HUB_RATIO_FM4`,
  removing the last `TODO(fit, #524)`):** Parameter-free two-level linear-luminance radial split
  (after Xenos `PWLGammaToLinear`) over opaque steel-quadrant texels of `Shared.zip/rotor0.xds`
  gives `41.970 / 63.973 = 0.6561` on FH1 (`256²`, sharp step at `r = 41..42`) and
  `83.759 / 127.994 = 0.6544` on FM4 (`512²`, sharp step at `r = 83..84`; drilled and carbon
  quadrants match the same ratio). `_untextured_rotor` replaces the fitted `ROTOR_RING = 0.6` with
  this per-game ratio on untextured single-material non-drum rotors and keeps `drum` axles uniform
  `fb_hub` in untextured mode.
- **Disc-plane projected area `Area_yz` in `_radial_two_level_split`:** Weighting the 1D radial
  two-level luminance split by disc-plane projected area `0.5 * |e1_y*e2_z - e1_z*e2_y| = Area_3D *
  |n_x|` (the exact 2D measure `r dr dtheta` on the `(y, z)` disc plane, zero thresholds; falls back
  to 3D `tri_area` if all edge-on) assigns weight 0 to cylindrical outer rim/barrel walls, cutting
  rim-edge hijacks (`r/R > 0.80`) from `46 -> 8` on plain splits (`LEX_IS350_06` `0.998 -> 0.664`,
  `POR_997GT3RS_07` `0.997 -> 0.656`, `CHE_CorvetteZ06_06` `0.997 -> 0.674`,
  `LAM_008_Gallardo_11` `0.215 -> 0.700`, `KOE_CCGT_08` `0.278 -> 0.727`) and `2 -> 0` on
  single-chart full rotors (`SAL_2_S7_03` front `176.89 -> 100.62 mm`, `0.929 -> 0.528`; rear
  `160.52 -> 67.58 mm`, `0.902 -> 0.380`).
- **Extended multi-material `_rotor_hub_boundary`:** `_rotor_mat_group` / `_is_hub_material` now
  classify `hub`/`hub_`, `brake`/`brake_noOcclude`/`rotor`/`rotor_`, and optional inner `badge`
  strictly inside `r_hub + q_rad`, promoting 9 more axles on 6 cars (`BMW_M5_12` x2,
  `BMW_M5Design_12` x2, `BMW_507_59` F, `BUI_RegalGNX_87` F, `MCL_59_MP412C_11` x2, `TRI_TR3_62` F)
  to exact Forza hub geometry.
- **728-folder cached roster survey (700 cars with real rotors / 1,399 real axles, 28 without):**
  **0** textured fallback hits across all 1,399 real axles; `plain_rotor` max `448` tris with 0
  overlapping/opposing walls (`_rotor_joint` 459, plain 2-mat `_rotor_hub_boundary` 411, extended
  `_rotor_hub_boundary` 9, `Area_yz` radial split 402, uniform `drum` 111, uniform single-swatch 7).
  Changes vs prior `master`:
  - Textured full: **15 cars (28 axles)** — 12 FH1 traffic cars (24 axles) omit 8-tri placeholder
    pyramids; 3 FM4 cars (4 axles) refine single-chart `Area_yz` split (`SAL_2_S7_03` F/R,
    `NIS_SkylineGTR_93` R `103.23 -> 93.37 mm`, `MAZ_Mazdaspeed3_09` R `86.26 -> 53.01 mm`).
  - Textured plain: 6 cars (9 axles) promoted to `_rotor_hub_boundary`; 77 cars (135 axles, 49
    simplifiable `> 448` tris) refined by `Area_yz`.
  - Untextured (`--textures none`): 111 `drum` axles uniform hub, 372 single-material non-drum axles
    use `shared/rotor0.xds` ratio, 9 axles promoted to `_rotor_hub_boundary`, 24 placeholders
    omitted.
- **Paired build, `render_compare diff`, and VM verification (`out/rc/rotors-524`,
  `vm2-20261221-102743` before on `ed942a68` vs `vm2-20261221-103123` after on
  `fix/brake-rotors-524`):**
  Built 6 cars (`AUD_A4Avant_04`, `FOR_TaurusSHO_10`, `SAL_2_S7_03`, `MAZ_Mazdaspeed3_09`,
  `NIS_370Z_10`, `SEA_IbizaCupra_09`; 6/6 lint ok). `MAZ_Mazdaspeed3_09` (single-part host uses
  2-chart front rotor), `NIS_370Z_10`, and `SEA_IbizaCupra_09` are byte-identical unchanged
  controls. `render_compare diff` reported 3 unchanged and 3 changed (2 drawn differently, 1 alike),
  every drawn difference strictly in `wheels`: `AUD_A4Avant_04` `wheels rear3q day 3%`
  (`structure 0.919 -> 0.937`, `pixels 9432 -> 9215`) and `front3q day 3%` (`0.936 -> 0.943`),
  `FOR_TaurusSHO_10` `wheels front3q day 2%` (`0.943 -> 0.948`, `pixels 9334 -> 9180`),
  `SAL_2_S7_03` alike at full-car framing. In-game VM 2 probe (`-ProbeIds '1,2,3,5,6'`,
  `-Views 'wheel,wheels,wheels+mph60'`, `stage=finished`, `crashed=False` on both runs) confirmed
  the spinning 8-tri placeholder pyramids behind the spokes of `AUD_A4Avant_04` and
  `FOR_TaurusSHO_10` are gone (and `FOR_TaurusSHO_10`'s 60 mph blur disc center is clean),
  `SAL_2_S7_03`'s front rotor gains its metallic friction ring behind the spokes (`0.929 ->
  0.528 R`), and `NIS_370Z_10` / `SEA_IbizaCupra_09` controls are unchanged at rest and 60 mph.

## Tyres in the road

Confirmed-static and confirmed-runtime (#317).

- **Cause:** Where a car's tyres meet the road is set by each wheel record's (type 2, `+0x20`)
  **PDL collision cylinder**: one primitive, flags `2305`, extents `(half_width, radius, 0)`,
  header radius `sqrt(x² + 2y²)`. Ruled out in game on `HUM_H1Alpha_06`: `VO3D p360` (gearing
  radius only) and `p188` (visual travel) did not move the tyres. On vanilla (140 vehicles), the
  cylinder radius equals the drawn tyre to 1 mm on 132 vehicles, median width 1.005x.
- **Before fix:** 544 of 573 ports had cylinders > 1 mm off their drawn tyre: 168 > 10 mm sunken
  (23 > 30 mm: `KEN_T440_12` 113 mm, `HUM_H1Alpha_06` 82 mm, `LAM_Miura_06` 48 mm) and 197 > 10 mm
  floating (`AUS_MiniCooperS_65` 86 mm, `GMC_Syclone_92` 68 mm).
- **Fix (`forza2dsf.fit_wheel_collision`):** Updates every 1-primitive `z == 0` wheel cylinder to
  `(tyre_width / 2, tyre_radius)` and recomputes header radius (`--no-wheel` skips). Zero entry
  size change; confirmed in game on H1 Alpha, SVT Raptor, Mini Cooper S, Range Rover, Bus, T440.

## Wheel body center

Confirmed-static (`Driver.exe` 1.04 + 150-host / 620-wheel vanilla survey, #936).

Each indexed vanilla wheel record (`r.type == 2`, `0 <= r.wheel < N`, 620 records across all 150
hosts; four extra `r.wheel == -1` records on hosts 123 and 131 are unbound auxiliary bodies)
uniquely owns one `0xB0`-byte body entry (`r.body`, `M_body = [R, 0; b, 1]` at `+0x00..+0x3F`,
vehicle-to-body-local `p_body = p_veh R + b`, identity secondary matrix at `+0x50..+0x8F`) and one
single-cylinder PDL model (`|c_pdl| < 0.5 µm`, max `0.000481 mm`; local cylinder axis `(±1, 0, 0)`
to `2.30e-4` Euclidean / `0.013°` on hosts `175` and `303` wheels `0`/`2`, `max(1 - |axis.x|) =
5.96e-8` across all 620/620).

- **Engine consumers (`Driver.exe` 1.04):**
  - **`0088E549..0088E6A8` (`spec + 0x3800`):** loads `body + 0x30` (`b`), negates it directly
    (`-b`, dropping `R`), adds the CoG shift `spec + 0x35F0`, and stores the wheel slot origin at
    `spec + 0x3800 + 0x10 * slot`. Consumed by `004155F0` (`spec[0x3800] - spec[0x3880]`, 34
    callers: `008B0809` `PhysicsWheel::Init` hardpoints, `008B0AAC` per-frame Havok suspension
    raycasts/contacts, deformation/AI bounds), `005B3B30` (`004155F0 - (0, radius, 0)` -> `0088F595`
    resting ground height `spec + 0x48F0`), and `0088D9A0` (wheelbase/track readout).
  - **Attached visuals (`008A3F40` -> `008A28D0` gameplay; `008A78E0` / `008A7EA8` preview):** read
    `wheels[r.wheel]` (`spec + 0x4898`) and `hinges[r.hinge].pivot`, not `body`.
  - **Detached wheels (`008827C0` `DetachWheel`):** `008828F7` inverts `M_body`
    (`M_body^-1 = [R^T, 0; -b R^T, 1]`) to spawn the detached Havok cylinder body (`00BD0650`);
    `00882BD6` computes `M_vis_in_body = M_hub * M_body = [Q R, 0; W R + b, 1]` for the detached
    visual wheel mesh (`00887780`). Every other `vehicle + 0xAB0` consumer (`00873499`, `00878A70`,
    `00880B29`, `00883955`, `00885F72`, `0089C384`, `0089C4EB`) treats `M_body` uniformly as
    vehicle-to-body-local; `0087EC78` copies `+0xA0..+0xAF`.
- **Vanilla survey (150 hosts, 620 indexed wheels):** `inv_c = (c_pdl - b) R^T` tracks the full
  opaque wheel mesh midpoint (`p50 = 0.73 mm`; on off-center vanilla meshes 123, 164, 288, `inv_c`
  matches the full mesh midpoint within `0.02–0.04 mm` on 164/288 with `pdl_w == all_w` to
  `0.2 mm`, whereas `|-b - W|` exceeds 100 mm). On the 23 rotated wheel bodies (16 hosts, all
  left-side pure Y-yaw `0.275°–4.044°`), `inv_c` matches `W` to `0.000 mm` on exact-hub hosts
  (`144, 159, 190, 214, 252`), while `-b` drifts `8.42–94.79 mm` (median `32.92 mm`) because
  `0088E549` drops `R^T`.
- **Derived rule (`forza2dsf.entry.patch_hubs`):** Replacement Forza wheels are recentered on
  their hub `W` (`wheels.wheel_point` shifts by `-tyre_centre`). Aligning both `spec + 0x3800`
  (`-b = W`) and detached rolling cylinders (`W R + b = c_pdl`, `(±X) R = ±X`) has the unique
  simultaneous solution `R = I` and `b = c_pdl - W` (with `|c_pdl| < 0.001 mm` on all 620 vanilla
  wheel PDLs). Applied strictly to reachable, uniquely owned indexed wheel records (`r.type == 2`,
  `0 <= r.wheel < N`, `0 <= r.body < M`, cylinder PDL), leaving unbound `r.wheel == -1` records
  untouched. Eliminates the 100 mm proximity guard (which skipped 3 of 4 bodies on host 164 /
  `CHE_ElCaminoSS_70`), removes donor mesh offsets and rotated-body `spec + 0x3800` drift across
  the 16 rotated hosts, and is exact/idempotent across repeated `patch_hubs` / `settle_wheels`
  calls.

## Body height and wheelbase

Confirmed-static and confirmed-runtime (#301, #406, #421).

- **Two Forza sources (573 cars):** `Data_CarBody.BottomCenterWheelbasePosZ` (gamedb.slt) equals
  `-MAXData.z` (= converter `mid_z`) on 558 cars and differs on 15 (wheelbase differs on 22).
  Where they disagree by > 10 mm (35 cars), arch circle fits select gamedb on 23 (`PAG_Huayra_12`,
  `ASC_KZ1R_12`, `SAL_S7_04` -178/-380 -> 6/9 mm, `BUS_TOUR_12`, `CIT_C1_11` whose MAXData is
  PEU 107's, `AST_V8Vantage_77` 78/5 -> 11/-11 mm, `VIP_Viper_13`, `LAM_LP7004_12`), tie on 4,
  and keep the 5 Commodore VE race cars (whose wheel model sits +0.300 m in z) aligned with their
  arches. Gamedb `ModelWheelbase` also matches `VO3D p392` (`handling.py`, equal to hub wheelbase
  on 140/140 vanilla cars).
- **Body height (`BottomCenterWheelbasePos.y`):** On the 15 cars with negative `y` (e.g.
  `VW_BEETLE_68` `-0.158`, `TOY_RAV4Sport_04` `-0.070`, `AUD_A4Avant_04` `-0.055`), `y` is the
  floor offset below model 0 and must be added to `StockRideHeight` (`CarDims.ride_height`). On
  the 9 cars with positive `y` (`+0.024..+0.031`, e.g. `MAZ_Furai_08`, `BUG_Veyron_09`), floors
  already sit below 0, so positive `y` is ignored.
- **Fix (`forza2dsf.car_dims`, `cached_gamedb`):** Wheelbase and `mid_z` come from `Data_CarBody`
  (fallback MAXData + `tyre_centre.z`; per-car `MID_Z_FIXES` removed). 58 cars change; > 40 mm
  fore/aft arch misses drop from 13 to 3 (all square arches: H1 Alpha, T440, GT500KR). Confirmed
  in game on Beetle 68, V8 Vantage 77, S7 04, Commodore VE, C1.

## Wheel fit

Confirmed-static and confirmed-runtime (#417, #436).

`dsff wheel_fit` (`src/dsfforza/convert/wheel_fit.py`) measures built archives at rest
(`rest_offsets` + `tyre_centre`) using a 5 mm orthographic side depth map (`side_depth`) and first
half-height climb from well to fender (`step_edge`): `fore_aft_mm` (arch midpoint at 0.3–0.9 R
above hub), `top_gap_mm` (tyre top to edge directly above), `lateral_mm` (outer tyre wall vs step
crest within ±60° of vertical; `+` outboard).

**In-game validation (5 cars, fixed-camera ray comparison every 5° within ±30° of top):**

| Car | Front rest offset | Seen - predicted (top) | All rays (median, MAD) |
| --- | ---: | ---: | --- |
| `VW_BEETLE_68` (port) | -43 mm | +14 mm | +30, 18 |
| vanilla 257 (Beetle) | -43 mm | +19 mm | +22, 2 |
| `AST_V8Vantage_77` (port) | -23 mm | +18 mm | +29, 9 |
| `SAL_S7_04` (port) | +5 mm | +22 mm | +33, 10 |
| vanilla 162 (Corvette Z06) | +20 mm | +51 mm (50 mm grey flange) | +59, 15 |

Across a 48 mm rest-offset span (`-43` to `+5`), the over-the-top difference shifts only 8 mm
(confirming the rest-pose model to ~8 mm; the common +14..22 mm is the brightness lip curl).

**Vanilla yardstick (`wheel_fit.VANILLA_BAND`, 120 vanilla cars & SUVs, 5 / 50 / 95%):**

| Measure | Front | Rear |
| --- | --- | --- |
| `fore_aft_mm` | -12.5 / 0 / +16.6 | -17.5 / -1.2 / +12.5 |
| `top_gap_mm` | -18.2 / +29.3 / +117.8 | +3.4 / +40.1 / +141.3 |
| `lateral_mm` | -99.9 / -21.3 / +16.2 | -90.7 / -23.8 / +20.2 |

### Track and ride height per car (`forza2dsf.car.arch_fit`, `car_dims`, #417, #526)

Neither MAXData nor gamedb is universally right (`SAL_S7_04`'s MAXData is another car's, putting tyres
-156 mm inboard and +131 mm low; gamedb puts `AUD_A4Avant_04` 30 mm outside fenders and
`CHR_JeepGCSRT8_12` 110 mm high). When track or ride height differs by `> 0.5 mm`, `car_dims` evaluates
each source at its **own coherent 4-wheel pose** (`MAXData.xml` with its own wheelbase and midpoint
`+ tyre_centre.z`, `Data_CarBody` with its own wheelbase and midpoint) on the Forza LOD 1 body at
Forza's static pose with `Data_Car` tyres (`axle_fits`), measuring two physical quantities over
equivalent wheel coverage (`_arch_fit_wheels`, `compare_arch_wheel_fits`, zero reference to vanilla's
distribution):

1. **Containment violation (`violation_m`):** sum of 3D body penetration `max(0, -gap)`
   (`wheel_clearance.gap`, outboard half of tyre) over all 4 wheels plus fender protrusion
   `max(0, lateral)` (`wheel_fit` outer tyre wall past the arch's fender crest) over wheels where
   both sources detect an arch. Zero when every tyre clears the body and stays inside its fender.
2. **Arch-opening alignment (`alignment_m`):** sum of `|lateral|` (distance from fender crest) and
   `|dy|` (`arch_vertical_offset`: first-order linear vertical offset of the arch centre from the
   wheel centre fitted to `d(theta) = R + dy * cos(theta)` over the `[-60°, +60°]` ray fan,
   requiring `cos(theta)` to span at least `ARCH_MIN_COS_SPAN = 0.25` — half the fan's 0.50 range —
   so narrowly clustered top rays cannot blow up) over wheels where both sources have readings.
   A source with strictly fewer detected arches cannot beat a source that stays under its arches.

`better_arch_fit` uses strict lexicographic ordering with zero tolerance constant: higher arch
coverage wins first (`compare_arch_wheel_fits`), then strictly smaller `violation_m`, breaking
exact ties by strictly smaller `alignment_m` (exact tie and non-finite inputs keep MAXData).
Evaluating `MAXData.xml` at its own wheelbase/midpoint prevents wrong-car donor XMLs (such as
`ASC_KZ1R_12`, which carries `ACU_RSX_06`'s XML with 263 mm penetration at its own hubs,
`PAN_51_Esperante_05`, `POR_045_GT3RSR_11`, `POR_17_911GT3RSR_11`, and `AST_Virage_12`) from being
rescued by `Data_CarBody`'s hubs. `VANILLA_BAND` stays strictly a survey yardstick for `wheel_fit`.

**Roster (721 cars: 573 disc + 148 FM4 DLC, 192 disagreeing > 0.5 mm):**
- Before (`VANILLA_BAND`): 53/192 picked gamedb.
- After (coherent zero-tolerance physical `arch_fit`): 134/192 pick gamedb; **85** cars change
  source vs `master` (83 MAXData -> gamedb, 2 gamedb -> MAXData: `AUD_8_TTR_04` 21.1 mm and
  `LOT_2Eleven_09` 15.0 mm).
- Checked visually across changed cars (orthographic side/front/rear sheets + Forza thumbnails):
  fixes fender protrusions missed by `VANILLA_BAND` (`PEU_205T16_84` +15/+10 -> -39/-24 mm,
  `MER_C63AMG_12` +16/+13 -> -14/-16, `NIS_510_70` +11/+8 -> -33/-35, `BMW_M6_13` +10/+7 -> -16/-3,
  `MAS_MC12Corsa_08` +10/+15 -> -9/0, `VAU_VX220_04`, `TOY_SupraRZ_98`), wrong-car/sunken poses
  (`ASC_KZ1R_12` RSX XML, `PAN_51_Esperante_05` road XML, `POR_045_GT3RSR_11` / `POR_17_911GT3RSR_11`
  997 GT3 RS XML, `AST_Virage_12`, `LAM_LP7004_12` -48 -> -5 mm front, `CIT_C1_11` PEU 107 MAXData,
  `PEU_308GTI_11`, `VIP_91_Viper_13` / `VIP_93_Viper_13`, `BMW_M5Design_12`, `BMW_M5_95`,
  `AUD_2_SportQuattro_86`, `CHE_CobaltSS_10`, `JAG_Etype_61` -13/-17 -> +25/+7 mm gap,
  `BUS_TOUR_12`, `MAZ_RX7_85`), and keeps bad gamedb poses on MAXData (`CHR_JeepGCSRT8_12`,
  `AUD_A4Avant_04`, `AST_007_AMRLola_09`, `OPE_5_AstraV8_03`, `KOE_CCGT_08`,
  `LAM_008_Gallardo_11`, `BEN_PMContinental_11`).
- **Remaining misses (6 of 721 cars):** `AUD_8_TTR_04` (gamedb -> MAXData, 21.1 mm diff: rear gap
  -19 mm + front +4 mm lateral gives 46.1 vs 35.2 mm violation), `VW_KarmannGhia_67` (MAXData ->
  gamedb, 70.0 mm diff: overhanging rear skirt clips MAXData rear tyre -30 vs -20 mm on narrower
  gamedb), and four cars flipped by sub-4 mm fender-crest variation at zero tie tolerance
  (`LOT_2Eleven_09` gamedb -> MAXData 15.0 mm: 8.1 vs 8.0 mm viol; `BMW_2_M3GTR_05` MAXData ->
  gamedb 25.8 mm: 43.1 vs 43.7 mm; `BMW_6_M3GTR_01` 51.8 mm: 43.1 vs 44.3 mm;
  `SEA_LeonSupercup_07` 65.8 mm: 20.9 vs 24.7 mm).

## Wheel sky term

Static RE round (#525, 2026-11-12/13; `tools/re/sky_bake.py`, `tools/re/gpch.py dis 104`).

### What the engine does with `s0.w` (confirmed-static, GPCH 104 = `GLOBAL_Tyre_LOD1` pass 0)

Vertex shader (`Vehicles_Functions.hlsl` line 631): `o2.w = c106.y * v0.w` (`int16 / 4096`).
Pixel shader (`PixelShader.hlsl`, `v1.w = ao`):

```text
#line 86   mad r0.w, lightmap.x, 0.4, 0.6            // ambientlightamount
#line 121  mul r0.y, r0.w, v1.w                      // ambientlightamount * ao
#line 461  dp3 r0.z, N, -c9                          // fAmbNdotL, c9 = g_LightAmbVariationDirection
#line 465  mad r2.xyz, r0.z, c10, c11                // vec3AmbientLight = Lower * fAmbNdotL + Upper
#line 469  mul r2.xyz, r0.y, r2                      // * ambientlightamount * ao
#line 126  add r0.y, -1, v1.w ; mad r0.y, c8.x, r0.y, 1 ; mul r0.x, r0.x, r0.y
                                                     // direct * (1 + g_vDirectionalOcclusionAmount * (ao - 1))
```

`s0.w` is a plain occlusion multiplier on ambient and sun; the engine applies facing variation
from the runtime normal and defines no open level itself.

### Vanilla's body bake

Confirmed-static across 140 four-wheeled clean exteriors (`sky_bake.py body`, excluding wheel
parts and blur discs; including body tyre pieces on hosts 119, 208, 215, 217; closed top bin):

| `n_y` | `(1 + n_y) / 2` | All panels p90 | Fixed body p90 (`--fixed-only`) |
| --- | ---: | ---: | ---: |
| +0.95 | 0.975 | 0.986 (p97 0.996, p99 0.998) | 0.984 |
| +0.55 | 0.775 | 0.789 | 0.790 |
| +0.15 | 0.575 | 0.589 | 0.589 |
| -0.05 | 0.475 | 0.496 | 0.495 |
| -0.25 | 0.375 | 0.397 | 0.398 |
| -0.55 | 0.225 | 0.251 | 0.253 |
| -0.95 | 0.025 | 0.130 (p97 0.248) | **0.052** (bin top 0.050) |

- **No ground bounce or floor below `n_y = -0.6` (#597):** Splitting all 43,632 unique downward
  paint vertices (`n_y < -0.92`, where `(1 + n_y)/2 <= 0.040`) across the 140 exteriors by UPVH
  panel role (`damage/core.py` `ROLES`) shows that the `0.13..0.25` envelope comes predominantly
  from flat artist-painted constant `s0.w` values (sharp `int16` spikes at `1024 = 0.2500`, `410 =
  0.1001`, `819 = 0.2000`, `369 = 0.0901`, `328 = 0.0801`) on the hidden undersides of detachable
  hinged panels so they are not pitch-black when popped open: `bonnet` (role 4: 72.9% > 0.08,
  p50 0.105, p75 0.250), `boot` (role 5: 53.7% > 0.08, p90 0.251), `hatch/spoiler` (role 124:
  22.6% > 0.08, p90 0.197), and `doors` (roles 31/32/54/55: 20–23% > 0.08). On fixed exterior
  panels, `s0.w` follows `(1 + n_y)/2` to `n_y = -1` through p90 (`chassis` role 38: p50 0.006,
  p75 0.024, p90 0.040; `front bumper` role 35: p50 0.005, p90 0.036; `rear bumper` role 36:
  p50 0.009, p90 0.039; `front structure` role 37: p50 0.002, p90 0.032; fixed-only `n_y = -0.95`
  p90 drops from `0.130` to `0.052`, with a small tail p97 `0.157` from residual fixed undersides).
  Tall flat vertical walls (buses/vans `h = 0..2.8 m`, `n_y = 0`) stay height-independent at
  `0.514`, ruling out a finite ground plane or distance cutoff. Converted cars already paint
  detached inner faces separately in `damage/exposed.py` (`INNER_SKY = 0.2`).
- **Single-sided cosine sky visibility (confirmed-static, 16 vanilla exteriors, 206,793 opaque
  vertices; SIDs `125, 135, 139, 146, 147, 162, 167, 173, 175, 181, 182, 189, 205, 227, 257, 274`;
  64 cosine-weighted Fibonacci rays):** Exact BVH ray tracing on vanilla's own geometry
  confirms Reflections baked **single-sided** front-face occlusion (`det > 0`), **excluding
  glass** (adding glass degrades RMSE `0.222 -> 0.255`) and **excluding wheels** (adding wheels
  degrades arch RMSE `0.203 -> 0.215`), with rays below the horizon (`d_y <= 0`) blocked by the
  ground plane. On clean paint (`SID 227`, 7,475 vertices): single-sided `V_sky` gives RMSE
  `0.1374`, MAE `0.0659`, bias `-0.0066`, `r = 0.900` (vs double-sided RMSE `0.1831`, bias
  `-0.0547`). Across the 39,006 vertices of the 16 vehicles where `V_sky` and `AO_noground *
  (1 + n_y)/2` disagree by `> 0.05`, `V_sky` beats the product decisively (MAE `0.084` vs `0.137`,
  bias `-0.035` vs `-0.086`, `r = 0.835` vs `0.780`).
- **Vanilla glass & interior (`kind 1` & `kind 2`, 140 vehicles):** Exterior glass (`kind 2`,
  171,057 corners) follows unoccluded sky visibility at scale 1 (`s0.w / ((1 + n_y)/2)` median
  `0.961`, IQR `0.882..0.999`). Interior glass (`kind 1`, `GLOBAL_Glass_LOD5`, 845,763 corners)
  is nearly flat around `0.60` (`p25 0.568`, `p50 0.603`, `p75 0.672`, independent of `n_y`).
  Interior opaque surfaces (`*_interior*`, 5.17M corners) have `p25 0.068`, `p50 0.166`, `p75
  0.318`, `p90 0.488` (other interior opaque: `p50 0.372`).

### Forza's PRT bytes and body sky derivation (#597)

- **What Forza's trailing vertex bytes hold (measured data & inference):** `carbin.Vertex.extra`
  (FH1 4 bytes = `4 x int8 / 127`, FM4 8 bytes = `4 x >int16 / 32767`) exhibits the axis signs and
  band ratio of **DirectX L=1 Spherical Harmonics** `(c_0, c_1, c_2, c_3)` in Forza space
  (`Y_0^0`, `Y_1^{-1} ~ -y`, `Y_1^0 ~ +z`, `Y_1^1 ~ -x`): across the 19 matched pairs, open `c_0`
  p99 is `0.835` (`106/127`), `c_1` p01 is `-0.958`, and `-c_1 / c_0 = 1.151` matches D3DXSH L=1
  `2 / sqrt(3) = 1.1547`. In crevices and undersides, Forza's `c_0` stays systematically brighter
  than direct ray-traced occlusion on the same mesh (bias `+0.184`, `r = 0.545`; e.g. FM4
  `DOD_CHALLENGERSRT8_09` LOD-1 `bumperFa/body` has `min(c_0) = 0.19889`, and `c_1 ~ 0` on
  downward faces, making SH sky evaluation fail on undersides with `r = 0.032`). This bright floor
  is consistent with an inferred multi-bounce / inter-reflection bake (not confirmed by baker
  disassembly).
- **Pools without valid AO bytes (80 FH1 + 80 FM4 cars, LOD 0/1):** In FM4, glass and lamp
  subsections carry unbaked constant `0`/`1`/`253`/`254`/`255` (`window` 90%, `tail_light` 69%,
  `reverse_light` 71%, `lights_glass` 70%, `glass` 58%, `textured_reflector` 37%, `black` 8%).
  In FH1, `_pool_has_ao`'s `len >= 3` check also rejected 24% of `window` and 12% of `glass`
  pools whose byte was uniformly `105..106` (open = `1.0`), downgrading them to `DEFAULT_AO = 0.8`.
- **19 vanilla/Forza matched pairs (`handling_dsf.PAIRS`, stock Forza body only; SIDs `125`
  `ALF_8C_08`, `128` `ALF_MITO_09`, `134` `AST_RAPIDE_10`, `135` `AST_V12VANTAGE_10`, `139`
  `AUD_R8V10_10`, `143` `AUD_TTRS_10`, `146` `CHE_CAMAROSS_69`, `147` `CAD_CTSV_09`, `160`
  `CHE_CHEVELLE_70`, `173` `DOD_CHALLENGERSRT8_09`, `175` `DOD_CHARGERRT_69`, `181`
  `DOD_RAMSRT10_06`, `182` `DOD_VIPERSRT10ACR_08`, `189` `FOR_GT_05`, `196` `FOR_TAURUSSHO_10`,
  `205` `JAG_ETYPE_61`, `206` `JAG_XFR_10`, `227` `NIS_370Z_10`, `255` `AUD_RS6_09`; 36,396
  matched paint-to-paint vertices within 3.5 cm and `dot(n) >= 0.96`; plus 8 matched cockpits
  SIDs `125, 139, 173, 182, 189, 206, 227, 255`, 166,855 vertices):**

| Region | Old fit `AO*(0.25+0.55h)` (RMSE / MAE / Bias) | `ForzaAO * (1+ny)/2` (RMSE / MAE / Bias) | Derived `body_sky` (1-side) (RMSE / MAE / Bias) | Vanilla `V_sky` ref |
| --- | --- | --- | --- | --- |
| All paint (36,396) | 0.139 / 0.101 / +0.003 | 0.140 / 0.083 / +0.033 | **0.133 / 0.077 / +0.004** | 0.113 / 0.050 / +0.002 |
| Open paint (22,469) | 0.123 / 0.088 / -0.045 | 0.107 / 0.060 / -0.004 | **0.110 / 0.059 / -0.008** | 0.097 / 0.036 / +0.017 |
| Occluded paint (4,095) | 0.220 / 0.178 / +0.127 | 0.258 / 0.193 / +0.158 | **0.224 / 0.157 / +0.016** | 0.198 / 0.130 / -0.077 |
| Roofs/hoods (`n_y>0.7`) | 0.198 / 0.163 / -0.071 | 0.208 / 0.116 / +0.100 | **0.195 / 0.103 / +0.026** | 0.177 / 0.083 / +0.019 |
| Sides (`\|n_y\|<=0.3`) | 0.102 / 0.068 / +0.028 | 0.100 / 0.068 / +0.008 | **0.098 / 0.066 / -0.003** | 0.076 / 0.037 / -0.002 |
| Sills (`-0.7..-0.3`) | 0.108 / 0.086 / +0.063 | 0.091 / 0.071 / -0.041 | **0.082 / 0.061 / -0.019** | 0.060 / 0.032 / -0.011 |
| Undersides (`n_y<-0.7`) | 0.142 / 0.122 / +0.113 | 0.069 / 0.045 / -0.031 | **0.064 / 0.040 / -0.021** | 0.044 / 0.023 / -0.012 |
| Cockpits (8 pairs, 166,855) | 0.183 / 0.136 / +0.011 | 0.202 / 0.138 / +0.039 | **0.199 / 0.127 / -0.043** | — |

- **Derived converter rule (`forza2dsf/vertices.py` `body_sky` / `body_skies`,
  `tools/accel/src/body_sky.cpp` `dsff_body_sky`):** Eliminates all three fitted constants
  (`SKY_FLOOR`, `SKY_RANGE`, `DEFAULT_AO`). For each body/cockpit mesh, builds one binned-SAH
  BVH over the opaque triangles (`fm.classify(mat)[0] not in (fm.SKIP, fm.GLASS)` and not
  `lenses.is_glass_technique(mat)`) at per-section finest positive LOD (0 for cockpits) and traces
  `BODY_SKY_RAYS = 32` cosine-weighted Fibonacci rays from `p + BODY_SKY_EPS * unit(n)`
  (`BODY_SKY_EPS = 1e-4` m = `0.1 mm`, just above one Forza carbin `int16` normalized position
  quantum `~5 m / 65535 ~= 7.6e-5 m`, sitting in the self-intersection plateau `[5e-5, 2e-4]`
  across all 5 test cars without skipping real panels separated by 1–2 mm; RMSE `0.025` vs 256
  rays). Vertices are deduplicated on exact `(pos, nrm)` (no rounding). Rays with `d_y <= 0`
  return 0 immediately; upward rays are occluded iff they enter a front-facing triangle
  (`det > 1e-12`) and subsequently exit a back-facing triangle (`det < -1e-12`) with
  `min_t_front < max_t_back` (both `>= 1e-6`; updated from single-sided `front_any` in #895, see
  below). Works identically in Forza space (`Placement` is a proper 180° rotation about `+y`).
  Interior, shell, and chase-cabin variants all trace against the complete uncropped car
  (`car.body` minus `LOD1_CABIN`/wheels plus uncropped static cockpit before head-camera culling
  or decimation) so camera culling never alters sky visibility. Standalone `vertex_sky` fallback
  (e.g. `forza_render.py`) uses `SKY_FLOOR = 0.0`, `SKY_RANGE = 1.0`, `DEFAULT_AO = 1.0`, and
  `car_render._sky_occlusion` undoes `(1 + n_y) / 2` consistently across vanilla, ported, and
  Forza reference scenes.
- **Solid entry-before-exit occlusion (#895, confirmed-static):** Under single-sided `front_any`
  (`det > 1e-12`), coarsely triangulated inward-facing underside/inner liners (`black`, `body`,
  `interior`, `frame`, `undercarriage`) whose flat chords bulge `0.1–2 mm` outside a finely
  triangulated curved outer skin are invisible from outside (backface-culled) yet block upward
  rays from the outer skin with lone front hits `[F]` (or grazing outer-skin backface + poking
  liner `[B, F]`) and open sky beyond — baking `s0.w = 0.000` (pitch-black blotches on light
  paints, e.g. four hood blotches on `FER_355Berlinetta_94` where `hooda/black` bulges `0.54–0.88 mm`
  above `hooda/body`, and nose emblem halos on `BMW_M6_13` / `BMW_M5_95` where `emblem`/`chrome`
  `B` sits ahead of inverted `badge` `F`). Requiring solid entry before exit
  (`min_t_front < max_t_back`, zero parameters) rejects lone `[F]`, lone `[B]`, and separated
  `[B, F]` while preserving every real solid occluder (`[F, B]`), even behind a poking liner
  (`[F_liner, F_solid, B_solid]`).
  - **19 vanilla/Forza matched pairs (59,768 paint verts within 3.5 cm and `dot(n) >= 0.96`) + 8
    matched cockpits (203,706 verts within 5 cm and `dot(n) >= 0.90`), RMSE / MAE / Bias vs
    vanilla `s0.w`:**

| Region | `front_any` (#597) | `back_any` | `front_and_back` | **`ordered_fb` (`min_tf < max_tb`, #895)** | `last_is_back` | `front_le_back` | `two_sided` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| All paint (59,768) | 0.136 / 0.079 / -0.002 | 0.164 / 0.090 / -0.025 | 0.136 / 0.079 / -0.002 | **0.136 / 0.079 / -0.002** | 0.164 / 0.090 / -0.025 | 0.136 / 0.079 / -0.000 | 0.164 / 0.090 / -0.025 |
| Open paint (38,345) | 0.092 / 0.056 / -0.040 | 0.131 / 0.067 / -0.052 | 0.092 / 0.056 / -0.040 | **0.092 / 0.056 / -0.040** | 0.131 / 0.067 / -0.052 | 0.091 / 0.055 / -0.039 | 0.131 / 0.067 / -0.052 |
| Occluded paint (9,066) | 0.269 / 0.182 / +0.127 | 0.266 / 0.180 / +0.061 | 0.269 / 0.182 / +0.127 | **0.269 / 0.182 / +0.127** | 0.266 / 0.180 / +0.062 | 0.271 / 0.185 / +0.135 | 0.266 / 0.180 / +0.061 |
| Roofs/hoods (`n_y>0.7`, 15,254) | 0.196 / 0.105 / +0.023 | 0.225 / 0.118 / -0.015 | 0.196 / 0.105 / +0.023 | **0.196 / 0.105 / +0.023** | 0.225 / 0.118 / -0.014 | 0.197 / 0.106 / +0.027 | 0.225 / 0.118 / -0.015 |
| Sides (`\|n_y\|<=0.3`, 21,950) | 0.101 / 0.067 / -0.009 | 0.122 / 0.076 / -0.025 | 0.100 / 0.067 / -0.009 | **0.100 / 0.067 / -0.009** | 0.122 / 0.076 / -0.024 | 0.100 / 0.067 / -0.008 | 0.123 / 0.076 / -0.025 |
| Sills (`-0.7..-0.3`, 6,135) | 0.082 / 0.061 / -0.023 | 0.101 / 0.071 / -0.037 | 0.082 / 0.061 / -0.023 | **0.082 / 0.061 / -0.023** | 0.101 / 0.071 / -0.037 | 0.082 / 0.061 / -0.023 | 0.101 / 0.071 / -0.037 |
| Undersides (`n_y<-0.7`, 4,249) | 0.063 / 0.042 / -0.024 | 0.067 / 0.045 / -0.029 | 0.063 / 0.042 / -0.024 | **0.063 / 0.042 / -0.024** | 0.067 / 0.045 / -0.028 | 0.063 / 0.042 / -0.024 | 0.067 / 0.045 / -0.029 |
| Cockpits (8 pairs, 203,706) | 0.230 / 0.144 / -0.088 | 0.377 / 0.246 / -0.217 | 0.230 / 0.143 / -0.087 | **0.229 / 0.143 / -0.084** | 0.374 / 0.242 / -0.208 | 0.257 / 0.178 / +0.009 | 0.377 / 0.246 / -0.218 |

  - **721-car cached roster survey (`out/cache/{fh1,fm4}`, LOD 1 deduplicated vertices):**
    - `back_any` and `last_is_back` darken `319,729` and `319,428` paint vertices across all 721/721
      cars (grazing self-backfaces and floating decals); `front_le_back` leaks sky on `1,282` wing,
      `496` mirror, `52,049` underside, and `97,212` other vertices (and degrades cockpit RMSE
      `0.230 -> 0.257`).
    - `ordered_fb` (`min_t_front < max_t_back`) has **0** darkened paint vertices across all 721
      cars and fixes **496 severe top/hood blotches on 80 cars** (`diff >= 0.40, cur <= 0.15`;
      `+114` verts / `+12` cars over unordered `front_and_back`'s `382 / 68`), **1,576 moderate top
      blotches on 194 cars** (`diff >= 0.20`), **300 severe side blotches on 69 cars** (`diff >=
      0.25, cur <= 0.15`; `+136` verts / `+20` cars over `front_and_back`'s `164 / 49`), and
      **922 moderate side blotches on 155 cars** (`diff >= 0.15`). Total: `115` cars with severe
      paint blotches fixed (`246` moderate, `631` any paint vertex changed). Top fixes include
      `BMW_M6_13` (`61` sev top, `3` sev side), `NIS_TopSecretSilvia_00` (`26` top, `23` side),
      `AUD_14_R10_10` / `AUD_2_R10_08` (`6` top, `40` side), `HON_IntegraMugen_02` (`44` top),
      `MAS_GranSport_06` (`12` top, `22` side), `MOS_MT900S_10` (`30` top), `BMW_M5_95` (`28` top),
      `FER_GTO_84` (`24` top, `4` side), `LAN_Stratos_74` (`8` top), `FER_355Berlinetta_94` (`6`
      top; side channel shadow on `FER_355Berlinetta_94` is the real 90 mm door air-intake overhang,
      not a poke-through). Separated `[B, F]` fixes missed by unordered `front_and_back` include
      `LAN_Delta_92` (`223` rays grazing `hooda/body` before poking `hooda/black`), `BMW_M6_13`
      (`581` rays `emblem`/`chrome` before `badge`), `BMW_M5_95` (`466` rays), `FER_GTO_84` (`238`
      rays), `LAN_Stratos_74` (`41` rays), `sal_s281_06` (`409` rays), and `AUD_14_R10_10` (`562`
      rays).
    - Non-paint exterior impact (`diff >= 0.25`) is tiny and also poke-through fixes: `1` car (`4`
      verts) on wings (`POR_959_87` `winga/black` poking `winga/rubber_trim`), `3` cars (`4` verts)
      on mirrors, `6` cars (`9` verts) on grilles. Across a 30-car cockpit sample (including
      `TOY_MR2SC_89` T-top and `LR_RangeRover_12` panoramic roof), median `0.01%` of vertices shift
      by `>= 0.25` (mean delta `+0.0002`, max `0.37%`).
    - Native ABI 14 (`dsff_body_sky`, SSE2 conservative `LeafQuad` pre-filter + per-ray
      `(last_front, last_back)` cache) matches pure-NumPy `_body_sky_py` bit-for-bit across all
      `126,067` deduplicated LOD-1 vertices (`4.03M` rays) of `FER_355Berlinetta_94`, `BMW_M6_13`,
      `FER_GTO_84`, `NIS_TopSecretSilvia_00`, `FOR_Fiesta_09`, and `NIS_370Z_10` (`0` diffs,
      `0.206–0.302 s` 1-thread / `0.066–0.102 s` 4-thread). `body_skies_refine` detects affected
      vertices via two-sided `extra_tri` ray hits (`ray_hits_bvh(..., two_sided=True)`) and
      re-traces against `base U extra` so cross-set `[F_base, B_extra]` pairs match full union
      bit-for-bit. `dsff_ray_hits_bvh` and single-sided `_trace_packet_bvh` remain unchanged for
      `calipers.py` and `visibility.py`.
    - **Paired 5-car build, `render_compare diff`, and VM 2 verification (confirmed-runtime):**
      Built `FER_355Berlinetta_94` (ID 1), `BMW_M6_13` (ID 2), `FER_GTO_84` (ID 3),
      `LAN_Stratos_74` (ID 4), and control `NIS_370Z_10` (ID 5) before (`a604db17`, `out/before`,
      5/5 lint ok) vs after (`out/after`, 5/5 lint ok). Vertex audit confirms 100% identical XYZ
      and zero darkened vertices (`-0` across all 5 cars x ext/full/int): exterior brightened
      vertices `321` (`max +1.000`) on `FER_355Berlinetta_94`, `499` (`+0.938`) on `BMW_M6_13`,
      `224` (`+0.750`) on `FER_GTO_84`, `208` (`+0.844`) on `LAN_Stratos_74`, and `177` (`+0.375`)
      on `NIS_370Z_10`. `render_compare diff` (`out/rc/body-sky-895`) reported `5 changed (1 drawn
      differently, 4 alike), 0 unchanged`: `BMW_M6_13` `0.899 -> 0.899` (`badges front day 46%;
      badges front day_lit 32%`, the nose roundel halo), `FER_355Berlinetta_94` `0.113 -> 0.113`,
      `FER_GTO_84` `0.27 -> 0.27`, `LAN_Stratos_74` `0 -> 0`, and control `NIS_370Z_10`
      `2.254 -> 2.254` (alike in every view/region). Paired headless VM 2 probe
      (`vm2-20261221-151224` before vs `vm2-20261221-151453` after; `-ProbeIds 1,2 -Palette 3
      -Views fq,nose,left,right`, both `stage=finished crashed=False`) confirmed all four charcoal
      hood blotches on white `FER_355Berlinetta_94` and the nose roundel halo on silver `BMW_M6_13`
      are eliminated in game, with clean sides and interiors on both cars.
- **Smooth tangent frame & 256-ray convergence (#975, confirmed-static & confirmed-runtime):**
  Under `BODY_SKY_RAYS = 32` and the discontinuous `_tangent_basis` (`|n_x| < 0.9` 90° flip),
  closed cabins (where roof/pillars/dash block 85–100% of the upper hemisphere) quantized `s0.w`
  to 0–4/32 steps with 100% p90 relative error on lit dark surfaces (`0.005 < V_sky < 0.20`),
  `3.24%` median false zeros (`V_sky >= 0.015` clamped to `0.000`), and `|n_x| = 0.9` seams
  crossing A-pillars, door cards, steering-wheel sides, and fenders (`mean 0.0333 / p99 0.1250 /
  max 0.1562` across a `0.002` normal step at `|n_x| = 0.9`), producing polygonal dark shading
  blotches in game (`DOD_ChargerSRT8_06`, `CHR_JeepGCSRT8_09`, `OLD_442_69`, `CHE_ImpalaSS_96`,
  `LAM_LP7004_12`).
  - **Vanilla kind-1 interior check (147 vanilla `_Interior` meshes in `dngvehicles.sp`):**
    median zero-sky `4.70%` (IQR `2.32..7.00%`), median `s0.w = 0.160`, dropping smoothly to
    `p50 = 0.014` on downward faces (`n_y in [-1.0, -0.8]`). On 8 vanilla kind-1 interiors,
    direct sky visibility matches vanilla best (`r = 0.72..0.85`); 1-bounce diffuse skylight
    (unconstrained `corr(gt - e0, b1) = 0.02..0.20`, does not improve `r` or MAE, overshoots
    downward faces `0.015 -> 0.049`) and gamma encoding (`r` degrades, MAE worsens) are ruled out.
  - **Derived fix (`vertices.py`, `body_sky_internal.h`, `body_sky.cpp`, `body_sky_avx2.cpp`, ABI 17):**
    1. Replace the `|n_x| < 0.9` flip with a smooth right-handed Duff/Frisvad orthonormal basis
       whose single singularity sits at `n = (0, -1, 0)` (where no cosine-hemisphere ray has
       `d_y > 0`, using `1 + n_y = (n_x^2 + n_z^2) / (1 - n_y)` for `n_y < 0` to avoid
       cancellation; zero discontinuity anywhere `sky > 0`, cutting the `|n_x| = 0.9` jump by
       `8.5x` to `mean 0.0039 / p99 0.0156`).
    2. Raise `BODY_SKY_RAYS` uniformly from `32` to `256` (stack buffers in `body_sky.cpp` /
       `body_sky_avx2.cpp` raised `128 -> 256`; bit-for-bit C++ AVX2/SSE2 vs pure-NumPy parity:
       `0` diffs across 2,000 `DOD_ChargerSRT8_06` vertices at 32/128/256 rays).
  - **30-car cockpit survey (15 FM4 + 15 FH1, 2,500 vertices/car vs 2,048-ray reference):**
    median zero-sky drops `17.26% -> 8.44%` (steering wheels `9.2..16.9% -> 2.2..5.6%`, matching
    vanilla's `2.3..7.0%` IQR), false zeros (`V_sky >= 0.015 -> 0`) drop median `3.24% -> 0.00%`
    (max `5.28% -> 0.04%`, 29/30 cars at `0.00%`), RMSE drops `4.4x` (`0.0279 -> 0.0063`), and
    p99 error drops `0.0811 -> 0.0183` (max `0.0942 -> 0.0215`). Exterior LOD-1 `body` RMSE vs
    512 rays drops `0.025 -> 0.006`, with shadowed-recess zeros (`10–20%` at 32r) eliminated.
  - **Paired 5-car build, `render_compare diff`, and VM 1 verification (confirmed-runtime):**
    Built `DOD_ChargerSRT8_06` (ID 1), `CHR_JeepGCSRT8_09` (ID 2), `OLD_442_69` (ID 3),
    `CHE_ImpalaSS_96` (ID 4), and `LAM_LP7004_12` (ID 5) before (`4fbe8026`, `out/before`, 5/5
    lint ok) vs after (`ab032859`, `out/after`, 5/5 lint ok, `15–26 s`/car at Idle priority).
    Vertex audit confirms 100% identical XYZ across all 5 cars x int/ext/full, with kind-1
    zero-sky cut more than in half (`15.3 -> 6.8%`, `20.1 -> 9.1%`, `16.0 -> 7.1%`,
    `18.1 -> 8.1%`, `20.0 -> 10.6%`). `render_compare diff` (`out/rc/interior-sky-975`) reported
    `5 changed (3 drawn differently, 2 alike), 0 unchanged`: `DOD_ChargerSRT8_06` `2.02 -> 1.207`
    (`cabin rear day_lit 9%; cabin rear day 9%; added side day 8%` — spoiler underside, chase
    cabin, calipers), `OLD_442_69` `4.261 -> 4.454` (`trims cockpit day 4%` — gauge pods),
    `CHR_JeepGCSRT8_09` `1.952 -> 1.986` (`added side day 2%` — calipers/recesses),
    `CHE_ImpalaSS_96` `0.541 -> 0.541`, `LAM_LP7004_12` `0.716 -> 0.716`. Paired headless VM 1
    probe (`vm1-20261224-192644` before vs `vm1-20261224-193016` after; `-ProbeIds '1,2,3,4,5'
    -ShotSeconds 3 -WaitSeconds 360 -Asi out\asi\dsfcars.asi`, both `stage=finished
    crashed=False`) confirmed polygonal dark shading blotches on steering wheel rims, dashboard
    brows, gauge pods, and A-pillars are eliminated in game across all 5 cars.
- **Glass frit, floating decals, and duplicate LOD-1 cockpit occluders (#1026, confirmed-static &
  confirmed-runtime):** Even at 256 rays with a smooth ONB, sharp polygonal shadows persisted on
  dashboards / A-pillar corners (`DOD_ChargerSRT8_06`, `HON_CivicR_04`, `NIS_370Z_10`) and
  exterior paint behind badges (`HON_CivicR_04` `HONDA` / `TYPE R` rear hatch). Static audit of
  all 254 FH1 + 196 FM4 techniques in `media/shaders/Cars/shaders_v16.fxobj`,
  `CustomCarShaders.xml`, and all 489 disc cars (328 with `_cockpit.carbin`) identified three
  occluder-filtering bugs:
  1. **Glass ceramic frit (`black_glass`, `black_glass_breakable`) & floating badge/decal overlays
     in `body_occluder_triangles()` (`vertices.py` `_is_sky_occluder_material`):** `black_glass`
     and `black_glass_breakable` sit directly inside Forza's glass group (FH1 #34..46, FM4
     #32..42; 866+19 body / 264+6 cockpit subsections across 489 disc cars) and are classified as
     `fm.TRIM` only so DSF draws the frit opaque; treating them as solid walls paired with
     inward-facing `interior:solid` to form 1.7–3.9 mm `[F, B]` sandwiches over dashboard tops and
     A-pillar corners and darkened chase cabins behind rear glass. Likewise, `fm.ALPHA_TESTED`
     (`emblem`, `badge`, `badge2`, `stripe_badge`, `liveryBadge`, `cockpit_badge`, `brake_badge`,
     `wheel_emblem*`, `grille1/2_alpha`, `z_gauge_emissive_alpha`) and Forza's floating decal
     techniques (`badge_chrome` FH1 #174/FM4 #126, `defrost_lines` FH1 #106/FM4 #100,
     `scaling_text` FH1 #220/FM4 #162, `interior_banner` FH1 #179/FM4 #131,
     `gauge_emissive_alpha` FH1 #58) sit 0.1–3 mm above paint/glass or are perforated grilles and
     cast dark polygonal stars onto paint. Because `decals.prepare_body` (`trim_art`) renames
     trim subsections (`black_glass` -> `dsf_trim_gloss~black_glass`) before `convert_interior`
     and `body_skies`, `_is_sky_occluder_material` resolves `fm.technique_source(material).lower()`
     (and `removeprefix("cockpit_")`) before checking `_non_occluder_techniques()`, `fm.SKIP` /
     `fm.GLASS`, and `lenses.is_glass_technique`. Structural `solid` / `cockpit_solid` remain
     occluders.
  2. **Duplicate LOD-1 `car.body` sections in `cockpit_occluders` (`interior.py`
     `_cockpit_occluder_sets`):** Coarse LOD-1 `car.body` sections whose lowercased names already
     exist in `uncropped_sections` (`hooda`, `mirrorL`, `mirrorR`, `hood*`, `glass*`, `lexan*`)
     diverged 0.1–10 mm from LOD-0 curved surfaces and falsely occluded LOD-0 exterior cockpit
     parts. All three cockpit occluder tuples (`cockpit_occluders`, `swap_up_occluders`,
     `popup_open_occluders`) now omit `car.body` sections present in `cp_names`.
  3. **LOD-1 `body` overlapping LOD-0 `a_pillar` (`interior.py` `_trace_cockpit_skies`):** Across
     all 328 disc cockpits, `a_pillar` (313/328 cockpits) is the only exterior cockpit section
     split out of `car.body`'s `body` (A-pillars, windscreen frame, wiper cowl). `cockpit_occluders`
     retains LOD-1 `body` for cabin/shell/chase (pairing outer roof skin with inward
     `interior:headliner`), while `a_pillar` traces against `apillar_occluders` (without LOD-1
     `body`).
  - **8 matched vanilla/Forza pairs (`ALF_8C_08`, `aud_r8v10_10`, `CHE_CamaroSS_69`,
    `DOD_ChallengerSRT8_09`, `DOD_ViperSRT10ACR_08`, `FOR_GT_05`, `JAG_XFR_10`, `NIS_370Z_10` vs
    vanilla `dngvehicles.sp`, `decals.prepare_body` included):** exterior paint (10,894 verts)
    RMSE `0.1505 -> 0.1504`, MAE `0.0711 -> 0.0710`; all cockpit opaque (65,122 verts) RMSE
    `0.2050 -> 0.1982`, MAE `0.1251 -> 0.1209`, bias `-0.0671 -> -0.0528`; cockpit `a_pillar`
    (10,277 verts) RMSE `0.2454 -> 0.2277`, MAE `0.1406 -> 0.1272`, bias `-0.0922 -> -0.0688`.
  - **489-car / 328-cockpit FH1+FM4 disc roster survey (before vs after, `0` darkened vertices
    across all regions):**
    - Exterior paint: `459/489` cars shift (`>= 0.01`), `289` cars (`4,915` verts) by `>= 0.15`,
      `72` cars (`483` verts) severe (`>= 0.30, old <= 0.25`), `0` darkened.
    - Cockpit `interior`: `237/328` cars (`70,084` verts) by `>= 0.15`, `205` cars (`12,740` verts)
      severe, `0` darkened; mean `interior` delta `p50 +0.0078 / p90 +0.0260 / max +0.0950`
      (roof occlusion preserved).
    - Cockpit `a_pillar`: `313/313` cars (`150,493` verts) by `>= 0.15`, `313/313` (`39,535` verts)
      severe, `0` darkened.
    - Cockpit exterior (`hood*`/`mirror*`): `310/328` cars (`52,537` verts) by `>= 0.15`, `0`
      darkened.
  - **Paired 5-car build, `render_compare diff`, and VM 1 verification (confirmed-runtime):**
    Built `HON_CivicR_04` (ID 1), `DOD_ChargerSRT8_06` (ID 2), `POR_944Turbo_89` (ID 3),
    `FIA_595_68` (ID 4), and `NIS_370Z_10` (ID 5) before (`15067fbb`, `out/before`, 5/5 lint ok) vs
    after (`da1df438`, `out/after`, 5/5 lint ok). Built-archive vertex audit confirms 100%
    identical XYZ and `0` darkened vertices across all 5 cars x `ext`/`int`/`full`: brightened
    `>= 0.15` (`ext`/`int`/`full`) on `HON_CivicR_04` `469/537/29` (max `+0.910`),
    `DOD_ChargerSRT8_06` `229/1,684/0` (max `+0.871`), `POR_944Turbo_89` `7/373/0` (max `+0.938`),
    `FIA_595_68` `12/121/6` (max `+0.629`), and `NIS_370Z_10` `572/706/96` (max `+0.859`).
    `render_compare diff` (`out/rc/body-sky-1026`) reported `5 changed (1 drawn differently, 4
    alike), 0 unchanged`: `NIS_370Z_10` `2.418 -> 2.396` (`added rear day_lit 58%; added rear day
    57%; added rear3q day 12%` — rear Nissan emblem halo + rear chase cabin behind `black_glass`),
    `HON_CivicR_04` `1.35 -> 1.37`, `DOD_ChargerSRT8_06` `1.356 -> 1.356`, `POR_944Turbo_89`
    `0 -> 0`, `FIA_595_68` `2.419 -> 2.419`. Paired headless VM 1 probe (`vm1-20261225-103417`
    before vs `vm1-20261225-103941` after; `-ProbeIds '1,2,3,4,5' -Views 'rear' -ShotSeconds 3
    -WaitSeconds 360 -Asi out\asi\dsfcars.asi`, both `stage=finished crashed=False`) confirmed the
    rear-hatch badge shadow stars on `HON_CivicR_04` and the dashboard/A-pillar polygonal shadow
    wedges on `HON_CivicR_04`, `DOD_ChargerSRT8_06`, and `NIS_370Z_10` are completely eliminated in
    game, with clean rear and cockpit shading on `POR_944Turbo_89` and `FIA_595_68`.
- **CPU cost:** Native AVX2 `dsff_body_sky` (ABI 17, 256 rays) takes `0.726 s` 1-thread /
  `0.177 s` 4-thread on `NIS_370Z_10` body (4 LODs, 23,280 unique verts), and `2.87–3.78 s`
  1-thread on full 52k–61k-vertex cockpits (`DOD_ChargerSRT8_06`, `CHR_JeepGCSRT8_09`); full
  end-to-end `port_batch build` at Idle priority finishes in `15–26 s`/car. Earlier 32-ray
  pure-NumPy fallback (`_body_sky_py`, bit-for-bit identical) took `6.872 s` body / `32.804 s`
  cockpit on `NIS_370Z_10` (`210 s` convert / `259 s` total).

### Converted body survey & in-game check (#597, confirmed-runtime)

Five-car before/after `port_batch build` (`8f0fbdd6` vs updated `fix/body-sky-597`, `out/before`
and `out/after-v3`). Decoded clean exterior paint `s0.w` medians (roof `n_y > 0.7` p50/p90, side
`|n_y| <= 0.3`, sill `n_y in [-0.7, -0.3)`, under `n_y < -0.7`), exterior glass, and cockpit
interior opaque surfaces against each car's vanilla counterpart:

| Car (vanilla ID) | Roof p50 (p90) | Side | Sill | Under | Ext glass | Interior |
| --- | --- | --- | --- | --- | --- | --- |
| `NIS_370Z_10` (227) | 0.767 -> 0.906 (0.796 -> 1.000; v 0.90/0.99) | 0.496 -> 0.500 (v 0.47) | 0.304 -> 0.219 (v 0.25) | 0.184 -> 0.094 (v 0.02) | 0.695 -> 0.875 (v 0.78) | 0.258 -> 0.125 (v 0.14) |
| `DOD_ChallengerSRT8_09` (173) | 0.779 -> 0.938 (0.798 -> 1.000; v 0.92/0.99) | 0.496 -> 0.438 (v 0.46) | 0.334 -> 0.250 (v 0.26) | 0.218 -> 0.094 (v 0.04) | 0.508 -> 0.500 (v 0.67) | 0.207 -> 0.125 (v 0.16) |
| `aud_r8v10_10` (139) | 0.765 -> 0.906 (0.795 -> 1.000; v 0.88/0.98) | 0.512 -> 0.500 (v 0.48) | 0.338 -> 0.250 (v 0.22) | 0.200 -> 0.062 (v 0.01) | 0.584 -> 0.781 (v 0.76) | 0.217 -> 0.125 (v 0.19) |
| `PEU_205T16_84` (—) | 0.765 -> 0.875 (0.799 -> 1.000) | 0.495 -> 0.469 | 0.298 -> 0.200 | 0.200 -> 0.062 | 0.712 -> 0.750 | 0.262 -> 0.156 |
| `VW_SciroccoR_11` (274) | 0.753 -> 0.875 (0.784 -> 1.000; v 0.85/0.98) | 0.487 -> 0.500 (v 0.48) | 0.293 -> 0.219 (v 0.21) | 0.168 -> 0.062 (v 0.06) | 0.661 -> 0.719 (v 0.62) | 0.210 -> 0.125 (v 0.18) |

- **`render_compare diff` (`out/rc/body-sky-597-v3`, 5/5 changed, with `car_render._sky_occlusion`
  decoding `(1 + n_y) / 2` consistently):** `aud_r8v10_10` `4.516 -> 4.045`, `NIS_370Z_10`
  `2.297 -> 2.300`, `PEU_205T16_84` `2.424 -> 2.429`, `VW_SciroccoR_11` `1.791 -> 1.873`,
  `DOD_ChallengerSRT8_09` `2.480 -> 2.758` (front recessed grille chrome `s0.w` moved
  `0.405 -> 0.125`, matching vanilla 173 front chrome `0.143`; `render_compare` compares against
  Forza's brighter crevice `c_0` byte).
- **In-game VM 2 verification (`vm2-20261216-060644` before, `vm2-20261216-061147` after):**
  probed `227, 1, 173, 2, 139, 3` (`top, left, exhaust, cockpit, chase`, 0 crashes). Roofs and
  hoods brighten to match vanilla; sills, rear diffusers, undersides, and cockpit A-pillars /
  lower dash ground cleanly toward vanilla; FM4 glass, sunroof, and lamp lenses stay artifact-free.

### Vanilla wheel bake and derivation (confirmed-static / derived)

- **Vanilla wheel bake (140 vehicles, `sky_bake.py wheel` per part):** No rotation-angle term
  (tread is uniform round the axle: 274 `0.389..0.391`, 162 `0.468..0.480`). Shape matches
  `wheel_sky` at scale 1 (median `r = 0.87`, IQR `0.79..0.92`, rays past tyre = 1; 107 one-part
  hosts `0.88`, 33 two-part `0.84`). Per-vehicle scale `k` varies per asset: `0.46 / 0.55 / 0.64 /
  0.75 / 0.85` (p5/p25/p50/p75/p95; 370Z 0.46, Scirocco 0.68, R8 0.71, GT-R 0.76; max `0.59..0.98`),
  so `WHEEL_SKY_OPEN = 0.64` is a fleet median fit.
### Continuous turn integral (#525, derived)

For unit normal `n` and up vector `Y`, let `S` be the intersection of the unit hemispheres
centred on `n` and `Y`. A cosine-weighted sample already has density `n.u / pi` there.
Its sky test is simply `u.y > 0`. By the vector area formula,
`integral_S u dOmega = (1/2) integral_boundary u cross du`. The two boundary semicircles
contribute `pi*n` and `pi*Y`, respectively. Taking the dot product with `n/pi` gives
`(1 + n.y)/2`, including the parallel cases by continuity. In `tests/test_wheel_sky.py`
65,536 cosine samples at each of nine inclinations reproduce this to within 0.001.

Rotate both the ray origin (the voxel march's vertex plus its one-voxel normal offset)
and direction around the axle. Choose the angle origin separately for each ray so that its
direction is `d = (dx, dy, 0)`, `dy > 0`. In that frame let its origin be `p = (x,y,z)`.
At angle `alpha`, world up sees `dy*cos(alpha)`. The upper half-turn spans
`(-pi/2, pi/2)` and a precisely axial direction stays on the horizon. For each escaping
ray and hub the contribution is

```text
(pi - length(union of blocked intervals within the upper half-turn)) / (2*pi).
```

Average over all rays (including zero for wheel hits and inboard rays) and hubs. This
counts the ground once. Both front and lateral exits from the wheel's rectangular voxel
box can encounter bodywork. Test the original forward ray for both, since an arch can
lie inside the box corners. The `WHEEL_SKY_SIDE` export remains only for the isolated
wheel experiment in `sky_bake.py`, which compares open and closed box sides.

For oriented body triangle `ABC`, plane normal `N = (B-A) cross (C-A)`, the three
cyclic edge tests `d . ((A-p) cross (B-p))` sum to `d.N`. A hit requires a nonzero sum,
all edges of its sign or zero, and the forward numerator `(A-p).N` of that sign or zero.
Expand each edge as `d . (A cross B) + (p cross d) . (B-A)`. Both `d` and `p cross d`
rotate rigidly, so all four tests have form `k + c*cos(alpha) + s*sin(alpha)`.
With `t = tan(alpha/2)` their signs are those of
`(k-c)*t^2 + 2*s*t + k+c`. Split `[-1,1]` at the real roots, test each interval once
and merge overlaps before measuring angle by `2*atan(t)`. The turn integral is analytic
for each ray. Sampling remains in the hemisphere and wheel voxel march. A binary tree
rejects triangle groups using their axial and radial bounds, since at distance `l`
the squared radius is `(y+l*dy)^2 + z^2` at every angle. No distance cutoff is needed.

`conversion.convert` supplies the same straight-ahead rest hubs as `patch_hubs`, before
the suspension compensation described under "Wheel clearance". Use the selected Forza
body's finest positive LOD for all wheel LODs, excluding skipped and glass techniques.
`Placement.forza` gives each centre in that mesh. On the DSF +x side turn the offsets
180 degrees about y. On the -x side the UPVH turn cancels that rotation. Even matching
left and right arches may meet the ray at different angles, so test both. A shared part
uses all four hubs at their own track and height, a split one uses its two. The cache
key includes body section identity and the participating hubs. As a static bake this
holds steering, suspension and body damage at rest.

The tests check overlapping double-sided plates, a slit with half-width 0.00001 at
unit height, and direct plane intersections at 65,536 angles for 24 offset rays.
The native and NumPy paths also agree on the final four-decimal values on the 370Z
and 205 T16 front LOD 1 wheels (2,842 and 2,691 input vertices).

**Earlier lower-bound prediction (`wheel_sky` `(0.64, 0.5)` vs `(0.5, 0)` lower bound, LOD 1 cached wheels):**

| Car | Faces | Previous p50 (p90) | Derived p50 (p90) |
| --- | --- | --- | --- |
| `PEU_205T16_84` | outward (`n_x > 0.9`, 732 verts) | 0.613 (0.640) | 0.479 (0.500) |
| `PEU_205T16_84` | barrel (facing axle) | 0.053 (0.293) | 0.042 (0.229) |
| `NIS_370Z_10` | outward (707 verts) | 0.613 (0.640) | 0.479 (0.500) |
| `NIS_370Z_10` | tread (31 verts) | 0.147 (0.160) | 0.000 (lower bound; needs arch) |
| `AUD_R8V10_10` | outward (849 verts) | 0.613 (0.640) | 0.479 (0.500) |
| any | inward (back of disc) | 0.000 | 0.000 |

Ruled out: engine-defined open level (shader passes `s0.w` directly), single vanilla wheel level
(per-asset spread `0.45..0.90`), and rest-angle `(1 + n_y)/2` (turns with wheel).

### Converted wheel survey (#525, confirmed-static)

Compared `fb3e26c8` with `d237bd33` in `out/before` and `out/after` (five-car
`port_batch build --gui --packages --jobs 2`). Medians of decoded clean exterior
`s0.w` over distinct position/normal pairs per submodel, pooling both wheel parts when
split. Omit the fade-in disc and the rotor UV swatches. Outward means `n.x > 0.9`.
Barrel and tread mean radial normal below -0.9 on the rim and above 0.9 on the tyre.
These bins describe the survey only. Position, normal and UV arrays match in every pair.

| Car | Parts | Rim face | Tyre face | Barrel | Tread |
| --- | ---: | ---: | ---: | ---: | ---: |
| NIS_370Z_10 | 2 | 0.613 -> 0.479 | 0.627 -> 0.490 | 0.133 -> 0.104 | 0.280 -> 0.153 |
| PEU_205T16_84 | 1 | 0.613 -> 0.479 | 0.613 -> 0.479 | 0.133 -> 0.104 | 0.320 -> 0.243 |
| AUD_R8V10_10 | 2 | 0.587 -> 0.458 | 0.627 -> 0.500 | 0.160 -> 0.125 | 0.307 -> 0.225 |
| VW_SciroccoR_11 | 1 | 0.627 -> 0.499 | 0.627 -> 0.497 | 0.080 -> 0.063 | 0.267 -> 0.262 |
| FER_F40_87 | 2 | 0.560 -> 0.438 | 0.600 -> 0.479 | 0.320 -> 0.250 | 0.300 -> 0.278 |

Inward medians stayed zero. The two predicted 0.479 rim faces match, and all five
treads retain sky. Vanilla 227, 139 and 274 have tread medians 0.273, 0.238 and 0.390.
The 140-vehicle `sky_bake.py wheel` rerun gives open-side scale p5/median/p95
0.456/0.641/0.852. The new wheel bake is darker than many vanilla assets. No
per-vehicle adjustment or additional ground light enters the integral.

On these five source wheels the native front LOD 1 bake without the rotor took
0.188-0.219 CPU seconds including both front hubs, versus 0.031-0.063 without body
tests (per-car median of three alternating calls with the bake cache cleared).
The side-by-side build totals include the shared RAM queue and store, so they
cannot isolate the cost of the integral.

## Fitted-rule audit

Audited 2026-11-05 across `forza2dsf/wheels.py`, `wheel_fit.py`, `wheel_clearance.py`, and wheel
placement in `forza2dsf/car.py` against AGENTS.md. Classes: **derived** (Forza/DSF data, engine
code, physical definition), **choice** (roster-measured selection among Forza evidence), **fitted**
(tuned visually, matched to vanilla distribution, fleet median, per-car exception), **unknown**
(no source), **numeric** (sampling/tessellation tolerance), **budget** (cost cap with no engine
limit), **tooling** (surveys/checks only).

### Changed by this audit

| Rule | Was | Now | Source |
| --- | --- | --- | --- |
| `axle_fits`: wheel scaling to `Data_Car` tyre | clamped `0.6..1.6` width, `0.77..1.3` radial | unclamped | Forza draws its wheel at exact `Data_Car` size. Roster radial `0.865..1.202` (never clamped), axial `0.637..1.654` (clamped only on rear of `AST_007_AMRLola_09`, `AST_6_AMRLola_11`, `AUD_2_R15TDI_09`: +12.2 / +12.2 / +10.8 mm wider, hubs 6.1 / 6.1 / 5.4 mm inboard; outer wall unchanged) |
| `car.arch_fit` track/ride-height source selection (#526) | `wheel_fit.VANILLA_BAND` (vanilla 5th–95th percentiles) | coherent per-source pose, coverage first then strict lexicographic containment violation (`gap`, `lateral`) and arch alignment (`\|lateral\| + \|dy\|`), zero tie tolerance | Pure tyre-to-own-arch geometry on Forza's body; 721-car roster (192 disagreeing): 134/192 pick gamedb, 85 cars change vs master (83 MAXData -> gamedb, 2 gamedb -> MAXData), 6 listed misses ("Track and ride height per car") |
| Wheel sky (#525) | open 0.64, side share 0.5 | open 0.5, body visibility integrated per ray | Cosine sky and the port's own arches at every hub sharing the part ("Wheel sky term") |
| Body sky (#597, #895, #975, #1026) | `ForzaAO * (0.25 + 0.55 * (1 + n_y)/2)`, `DEFAULT_AO = 0.8` | solid entry-before-exit BVH ray-traced sky visibility `body_sky` (256 cosine rays, smooth `-Y`-pole ONB, `d_y > 0`, `min_t_front < max_t_back`, glass, `black_glass*` frit, alpha-tested/floating decals & duplicate LOD-1 cockpit sections excluded); fallback `SKY_FLOOR = 0`, `SKY_RANGE = 1`, `DEFAULT_AO = 1` | Vanilla's body bake across 140 exteriors, 147 vanilla interiors, 16 ray-traced vanilla cars, 19 matched vanilla/Forza pairs, 8 matched cockpits, 721-car exterior, 489-car/328-cockpit disc & 30-car cockpit surveys ("Vanilla's body bake", "Forza's PRT bytes and body sky derivation") |
| Blur disc texels (#560, #407) | Forza's `wheel2.xds` over a grey backdrop 60, x rim PaintScale; UV0 Forza's planar picture map (`blur_picture_map`) | red the converted rim's rotational mean (rims off the atlas at their GLOBAL_Tyre swatch), tint its chroma; UV0 the vanilla disc map | `forza-lamps-blur-re.md` 2.4 and the decoded GPCH 120 ("Speed blur") |
| Blur disc sky (#407) | `WHEEL_BLUR_SKY` 0.9 (vanilla discs' 0.9..1.0, a 370Z shot) | the rim's sky weighted by its drawn luminance, least squares on the dish's rings (`wheel_blur_skies`) | the light function is affine in the sky (GPCH 120/124, "What the engine does with `s0.w`"); roster lit ratio 2.57 -> 0.997 ("Speed blur") |
| Blur disc texel green & params (#700) | `WHEEL_BLUR_GLOSS` 0.44 x red; cloned vanilla `SpokeDisc` params unchanged | per-ring linear `tex.g(r)` + cloned MACO's `g_hSpecularPower`, `g_hReflectionAmount`, `g_fCubemapFresnelMin`, `g_hReflectionFresnelBias` (`wheel_blur_gloss`) | GPCH 120 shader + `Driver.exe` `0xbc017e` -> `0xbc3b2c` sRGB decode + rim's own drawn `GlossMaterial` / `Chassis` / `GLOBAL_Tyre` terms ("Speed blur") |
| Brake rotor swatches, geometry, limits & untextured hub ratio (#524) | 2 fitted swatches (`R 106/G 58`, `R 65/G 5`), `ROTOR_RING = 0.6`, `0.85 * r0` hat gap, `BRAKE_ROTOR_MAX_TRIANGLES = 2000`, 8-tri traffic pyramids drawn | all 68 DXT1-RGB565-uniform 4-mip `GLOBAL_Tyre` swatches derived per UV chart from Xenos-decoded `nodamage_LOD0.xds` + `rotor` PS; 8-tri full-UV traffic placeholders omitted; full geometry kept unless whole-entry limits / chase cabin trigger `plain_rotor` retry (`rh = r0`, extended `_rotor_hub_boundary`, `Area_yz` radial split, two-sided & recessed hats); untextured fallback uses `shared/rotor0.xds` steel-quadrant hub ratio (`0.6561` FH1 / `0.6544` FM4) and uniform `drum` | FH1 `0x82da2938`/`0x82db5c38`/`0x82da3394`/`0x82da03d0`/`0xe10c8`/`0x82001110`, FM4 `0x828fbdd8`/`0x828fc82c`/`0x828f9c30`/`0x41178`, `GPCH 104`, Xenos PWL gamma, DXT1 RGB565, `shared/rotor0.xds` ("Rotor textures, calipers and limits") |

### Left fitted or unknown, with their issues

None — every wheel rule audited here is now derived or roster-surveyed choice.

### Derived or choice (kept)

- **Vanilla parts:** `TYRE_TREAD_UV`, `TYRE_RING_UV` (180°/half-ring), fallback `WHEEL_UV`
  (`tyre`, `rim`, `inner`, `chrome`), shared SpokeDisc materials/map, blur dish (`+x` normals,
  stride 20, MODL flag 7).
- **DSF engine:** `s9` byte 3 (`WHEEL_BLUR_FADE_IN = 2`, `WHEEL_BLUR_ALWAYS = 1`),
  `g_vec4WheelBlurColour`, `-x` 180° turn (`wheel_point`), `rest_offsets` (`SAG_PER_KG` from
  `FUN_0088D750`, `DEAD_ZONE_RAMP` from `FUN_008BA900` @ `0x00F3F2E8`, 5x past travel).
- **Forza data:** wheel model / `tyre_size` / `tyre_centre`, `Data_Car` `axle_tyres`,
  `Data_CarBody` wheelbase/midpoint, rotor carbins (left mirrored for right), LOD 5 `blur_rim`
  stand-in, wheel technique names (`wheel_role`, `fm.classify_wheel`).
- **Roster-surveyed choices:** `wheel_lod` (nearest LOD with tyre); `wheel_has_rim` half-radius
  (2,783 LODs: 0 on 1,067, `0.95..1.0` on 1,645, only `LOT_ElanSprint_72` LOD 4 in `0.3..0.7` at
  0.42 cap); `TyreMap` `|n.x| > 0.55` (56% < 0.05, 36% > 0.95, 1.7% in `0.45..0.65`); tread tile
  aspect; `car.arch_fit` / `better_arch_fit` (physical containment violation + arch-opening
  alignment on Forza's own body, #526).
- **Numeric / tooling:** `WHEEL_BLUR_RINGS` 6, `WHEEL_BLUR_SEGMENTS` 24, `WHEEL_BLUR_FLAT` 1 mm,
  `WHEEL_BLUR_LIFT` 3 mm, `face_raster`'s edge slack (1e-9), `WHEEL_AO_RAYS` /
  `VOXEL` / `SKIP` / `BLOCK`, `PLAIN_ROTOR_SEGMENTS`, `tyre_centre` 1 mm, `rest_offsets` CoG
  guard (`0.05..0.95`); `wheel_fit` (`ARCH_*`) and `wheel_clearance` (`TYRE_CORE`, `SAMPLE_STEP`,
  `tyre_dims` 0.85, `as_fixed`).

## Transverse suspension links on Xbox ports (#1324)

### What the two games supply

Confirmed-static on FM4 `LR_RangeRover_08` and FH1 `LR_RangeRover_12`.
The Xbox cars include inner shafts and uprights on `undercarriagea`.
The 2008 front left shaft is a six-triangle half hexagon. Its outermost
point is 238 mm inboard of the hub. The 2012 has a capped hexagonal stub
centred on the axle. Its end is 211 mm inboard. These pieces remain on the
fixed chassis (role 38). The wheel archives, calipers and rotors contain
no intervening link. Using the wheel positions from `CarPartPositions`,
the first axial body hits at LODs 0, 1 and 2 are 251.8 and 211.0 mm inboard
respectively. The FH1 wheel skeleton agrees with all four database pivots
to within 0.08 mm.

The default part name `suspension` in `Shared.zip/CarPartAttributes.xml`
does not supply a mesh. None of 552 FM4 and 170 FH1 cached main carbins
contains that exact section name. The `wishbone` prefix checks at FM4
`0x828f8dc0` and FH1 `0x82d9f798` classify existing sections for, among
other things, the ghost material. Both Range Rovers use the undercarriage
technique for the entire LOD1 section (1,822 and 3,157 triangles). The
vertex programs in `shaders_v16.fxobj` at FM4 `0x5d70` and FH1 `0xd2c0`
unpack `pack.xyz + raw.xyz * raw.w * pack.w` with `pack_partPosition` in
c130 and c159 respectively, optionally deform for damage, then project.
They have no wheel compression input. With the morph disabled and the
transform set to identity, replay of all 6,137 pooled vertices in
`tools/re/xenos.py` reproduced that expression. A separate draw generated
at runtime in Forza remains unverified.

With the stock tyre and converter placement the static front left intervals
between the body and wheel assembly are 214.056 and 193.204 mm in the source
reconstruction, 214.180 and 193.194 mm in the packed DSF exterior. The
difference is below one DSF position unit. The apparent separation becomes
obvious when DSF removes the surrounding panels and turns the wheels under
front crush (`p502`, see `handling.md`). The steering and wheel pivots agree.

### DSF geometry and travel

Confirmed-static. Of 150 stock DSF cars, 143 have front suspension geometry
and 146 have rear geometry. No defined front or rear suspension part is
empty. Every triangle of the 966 populated suspension submodels is also in
the merged body at the same LOD. Most use the shared chassis trim material
at masks 4 and 2. Stock 239 and 138 use its dark trim block on the arms.

Spool 126 (Alfa Romeo Giulia TZ2), exterior role 190, has a transverse
member on each side made of four quads forming an open-ended prism around
the axle. The two end rings have identical dimensions. In packed position
units the lower edge spans Z -4504 to -4295 at Y -997, the upper edge -4569 to -4230 at
Y -764. That gives widths 209 and 339 and height 233, all divided by 4096
to obtain metres. At |X| 504 the vertices are fixed. At |X| 2055 they have
`s12.y - y = 0.099976 m`. Both rings select the suspension slot and model.

`forza2dsf/suspension.py` uses that measured section, centred on the wheel
axis. For each side of each axle it intersects the line through the rest
hub with the emitted triangles in the closest full model and the exterior.
The inner ring goes at the first body hit towards the car centre. The outer
ring reaches the wheel or rotor face from inboard, accounting for the
shaft opening as described below. The right
wheel turns 180 degrees around Y, so its local X is negated. Calculate both
ends before adding the calipers. The coarse model often folds the wheel
well into a body panel. Requiring a chassis skin pair alone missed three
corners on each Range Rover's full model. If the line misses the body, use
the axle section below. Skip an absent surface or an interval that is
closed after position quantization. Keep the body and wheel meshes
untouched. The added draw is shared by part 0 and the part resolved
through the suspension record or its exterior LOD link.

The stationary ring uses its own position as the morph target. The wheel
ring adds `1 / 10` metre in Y, the inverse of the compression multiplier
at `0x008A3731..0x008A380C` (see `host-free-mesh.md`, Suspension vertex
morphing). After handling, only the wheel ring follows the final hub table
offset, including on retry cache hits. For equal compression on the two
sides this predicts the same vertical translation as the wheel. Unequal
inputs retain DSF's own interpolation across X. The link does not spin
or steer with the wheel.

### Initial checks at `cf4ce233`

A read-only replay on the 442 installed Xbox cars at the time of #1324
started with all suspension parts empty. It used the packed body without
calipers, the wheel parts linked by the hierarchy, and the rest positions
from the wheel table plus the VO3D rest offsets. Of 3,536 corners across
the two models, 3,450 get a link on 436 cars. 22 exterior corners already
overlap. 16 full-model corners have no body hit. Six cars lack a separate
undercarriage section and are outside this rule (48 corners). These counts
describe a projection of the installed archives. A rebuild can select other
LODs under the spool budgets. The rule covers Xbox host-free damage builds.
FH4 has its own scene geometry and wheel hierarchy.

Seven-car check at `cf4ce233` against `1d875dce`, using the same IDs,
`--damage --vehicle-buffer --no-forza-sound`, in `out/before` and `out/final`.
Both Range Rovers, `HON_CivicSi_99`, `LOT_Elise_99`, `BUG_Veyron_09` and
`SUZ_1_SX4_11` each gained 32 triangles per model. `AST_007_AMRLola_09`
has no undercarriage section and stayed unchanged. In the packed models the
moving end followed hub Y to within 0.27 mm at zero, rest and equal
compression of +/-50 mm. Each model adds at most 32 vertices, 96 indices
and two draws (1,088 bytes of geometry). Aligned vehicle chunks grew by
0 to 8 KiB. Wheel placement, brake detail and cabin selection stayed the same.
On all seven cars the UPVH and VO3D payloads matched byte for byte, as did
the indexed vertex data and material references outside the new draws.
The five standard undamaged views in `out/rc/final` had no changed regions.

Confirmed-runtime in DSF. Runs `vm1-20261228-114446` (before) and
`vm1-20261228-114731` (after) applied `fullVisualDamage` and
`removeAllPanels` to IDs 2 (2008) and 1 (2012). Both calls succeeded on
both cars in each run. The front links are visible against the discs in
shots 05 and 16, the rear links in 07 and 17. The damaged wheels still
steer apart. These views check the visible connections, while the travel
figures above are from the packed vertices. Unequal wheel travel was
not measured in game.

### Integrated floors and open axle sections

Confirmed-static. Six Xbox cars have no separate `undercarriage*` mesh.
Using `CarPartPositions` at LOD1, the first surface inboard of each hub is
part of `body` on all six. The material is `black` on `BUS_TOUR_12`,
`TOY_RAV4Sport_04`, `AST_007_AMRLola_09` and `AST_6_AMRLola_11`, and
`matte_colors` on `AUD_A4Avant_04` and `KEN_T440_12`. The two Aston
Martin LOD0 models still have gaps. Their first body hits are 212.4 mm
and 240.6 mm inboard of the front and rear pivots. Use the emitted
triangles regardless of the section name.

The straight line misses 18 of 1,768 full-model positions. Eight axle
pairs run below the simplified floor. On the Kenworth rear axle it runs
through an uncapped tube. The four boundary vertices of the left opening
lie 300.3 to 300.5 mm inboard and span -49.1 to +82.0 mm relative to
the hub in Y. On the exterior the ray reaches the differential inside
the tube. The link emerges from the same opening.

When the ray misses, cut the body triangles at the hub's Z. Clip each
segment in that plane to the space between the centre line and the
innermost X of the wheel assembly on that side, excluding the arch above
the tyre. Project the hub onto each clipped segment and choose the
nearest point. This gives a mount on the car's surface without moving
the outer end. For a shaft of slope `m = delta Y / delta X`, the normal
is parallel to `(1, m, 0) x (0, dy, dz)` for profile tangent `(dy, dz)`.
Stock 126 also has sloping links. On exterior role 188 a fixed edge at
`(1575, -30, 4682)` and `(1467, -216, 4682)` joins a moving edge at
`(2037, -670, 4682)` and `(1899, -788, 4682)` in packed units.

Measured left mounts relative to the wheel centre, rounded to a millimetre,
on the previously missed full-model axles.

| Source | Axle | Inboard (mm) | Up (mm) |
| --- | --- | ---: | ---: |
| `CHE_Express2500Cargo_05` | front | 304 | 31 |
| `CHE_Express2500Cargo_05` | rear | 295 | 56 |
| `DOD_Durango_99` | rear | 264 | 45 |
| `FOR_Explorer_10` | rear | 192 | 51 |
| `FOR_F350SuperDuty_08` | front | 233 | 61 |
| `FOR_F350SuperDuty_08` | rear | 216 | 147 |
| `KEN_T440_12` | rear | 300 | -49 |
| `VW_BoraVR6_03` | rear | 317 | 9 |
| `VW_IECorrado_95` | rear | 183 | 8 |

The same 442-car replay now yields 3,514 links, 1,768 full and 1,746
exterior. All 64 additional links reach the body to within 0.27 mm
after position packing, measuring the nearest of 64 samples around each
fixed ring against the triangles. The other 22 exterior positions have
overlapping parts on nine cars. The survey predicts 433 cars with eight
links, seven with six and two with four. All 442 have front and rear
links in the full model.

### Tapered wheel faces

The stock transverse member has no end cap. A cone protruding from a
wheel can enter the shaft opening without touching its walls. In the
Bora full model the axial hit is 41.75 mm inboard of the hub but the
first wall contact is 27.14 mm inboard. On the Durango the two surfaces
are 102.29 and 106.09 mm outboard. A centre-line test alone leaves a
14.61 or 3.79 mm gap in those cases.

Project each wheel triangle into YZ. On a profile edge parameterised
by `q` from 0 to 1, each triangle barycentric weight is affine in `q`.
Intersect the three nonnegative intervals with `[0, 1]`. The smallest
X on the clipped edge occurs at one endpoint. Take the first such
contact across all four edges and all faces. The first version at
`e494cbc2` only extended the link if the tip fell inside the opening.
The domed-disc check below supersedes that one-sided rule. Retain the
axial overlap test to preserve existing connections. The wheel is
straight ahead in this construction. The
suspension stays transverse as DSF steers the wheel.

On the same archive survey this changes the quantized outer X of 496
links on 77 cars (224 full, 272 exterior). The largest extension is
32.23 mm on the `INF_G35Coupe_03` rear exterior. Counting X as stored
in either the packed position or the half-precision morph target gives
504 links on 79 cars, adding the F-350 and Mercedes C63. Three of the
79 also needed the axle-section fallback above. Across both changes
88 cars differ from the initial version. All 22 existing overlaps are
preserved (1.85 to 50.92 mm on the axle).

### Follow-up verification

At `e494cbc2` the 14-car build (`out/remaining-complete`) used the
same IDs and options as `out/remaining-base` at `8c05886d`. All twelve
affected cars now have four links in each model. The Range Rover 2008
and GT-R SpecV 2010 controls have byte-identical chunks. UPVH, VO3D and
indexed draws outside suspension still match on all fourteen. In both
models the wheel ends followed hub Y to within 0.320 mm at zero, rest
and symmetric +/-50 mm of travel. On the bus the front link vertices
are more than four metres from the origin in Z. The largest difference
between packed position and half-precision morph Z is 1.953125 mm,
half the binary16 spacing there. All X and Z values are within the
combined rounding bounds of those two formats.

A separate static check turned the front wheel triangles to half and
full lock in either direction using VO3D `p298`. All straight-ahead
profiles met the wheel and all half-lock checks retained contact. At
full lock the largest axial clearance to the profile was 4.14 mm on
the F-350 full model. Other positive clearances were 3.43 mm on the
Durango, 1.73 mm on the Kenworth, 1.05 mm on the A4, and 0.45 mm on the
two Aston exteriors. These are geometric projections with a fixed wheel
spin angle. Live unequal compression and the extreme steering poses
after crush have not been measured.

In DSF, `vm1-20261228-210011` and `vm1-20261228-210555` ran full visual
damage and opened panels on all six integrated-floor cars plus the F-350
and Corrado. Both runs finished without crashes. The second run used
`4d64d2c2`, before the tapered hub change. Seven of those eight chunks
match the final build byte for byte. The F-350's full-model end moves
0.17 mm before packing, affecting its morph target. The final exterior
was unchanged.

### Domed discs and cabin retries (#1324)

Confirmed-static. On a convex wheel disc the apex at the axle lies
outboard of the surrounding face. An open trapezoid has no vertex at the
apex. Stop at the minimum X on the clipped walls in both directions,
using the axial hit only when no projected wall intersects. Skip the
link if either the centre or the first wall already reaches the body
after packing. For a square pyramid receding at unit slope the widest
two corners touch first, 339 / 8192 metres before the apex. The
synthetic dome test checks that distance and its mirror.

The 442-car replay (`out/wheels-check/survey-dome.csv`) still has 3,514
links and 22 overlaps. Relative to `905f505c`, 118 ends on 25 cars move
inward in packed position or morph X (76 full, 42 exterior, 100 with a
position change). The largest move is 23.93 mm to the inboard lip of
the Honda #33 Lola front hub. Six FH1 full models with domed discs
account for 24 ends. The Explorer and Kenworth shorten by 16.11 and
11.34 mm before packing. The other four are the Corolla DX, Focus ZX4,
Express and A4 Avant. Together with the earlier tapered faces, 622
ends on 99 cars differ from the axial hit. The change from the first
version including the missing mounts affects 104 cars.

Paired builds at `905f505c` and `bfa5c18e` in `out/dome-base` and
`out/dome-fixed` changed the six FH1 cars. The Bora and 2008 Range
Rover were unchanged. UPVH, VO3D and indexed geometry outside suspension
matched for all eight. The standard exterior and cockpit comparison
reported no changed regions. For the full model, recomputing first
contact from the packed left link rings at rest gave a maximum absolute
axial difference of 0.43 mm on these six cars, down from 16.23 mm
(`out/dome-rest.log`). In the same static projection, turning the wheel
about Y while the shaft remains transverse can leave clearance at the
end. At half lock the Explorer measured 4.18 mm and at full lock the
Kenworth measured 12.93 mm. These projections use one spin angle.
They do not establish a visible gap in game.

Cabin selection can change the set of triangles in the exterior body
used for these intersections. `spool_limits.recover_cabin` restores
the saved entry's children and returns the paired report. Snapshot
the suspension dictionary with each candidate because the next attempt
replaces its exterior key. Otherwise settling could use a discarded
candidate's list of moving ends. The regression test exercises an
omitted axle in the fallback. No affected production car was confirmed.

## Open

1. **Positive `BottomCenterWheelbasePos.y`:** Unexplained on 9 cars.
