# Cockpit view: interior entry, steering wheel, gauges, head camera

Updated: 2026-12-31

How DSF draws the cockpit view, where Forza keeps the same data, and what
`src/dsfforza/convert/cockpit/` (`--cockpit` in `forza2dsf.py`, on by default in
`port_car.py`) builds from it. Vanilla examples use Saloon 15 (ASYM Desanne,
spool 266, VEHC 3/4/5), also the [default template](host-free.md).
See [hosts.md](hosts.md) for legacy donor builds. Evidence levels follow
`dngvehicles.md`.

## Current rules

- **What DSF draws:** The interior entry (`N+1000`, kind 1) alone
  (confirmed-runtime). Everything seen from the driver's seat — cabin, bonnet,
  wipers, mirrors, pillars, glass — belongs to the interior entry.
- **Interior geometry** (`cockpit.fit`, `convert_interior`):
  - Forza cockpit carbin LOD-0 sections, minus `cagerace`, upgrade bonnets
    (`forza2dsf.vanilla_sections`) and static headlights, visibility-culled
    around the head camera (`CULL_OFFSETS`). Animated pop-up headlamp sections
    bound to UPVH `POPUP_HEADLAMP` (`0x4C48`) tracks are kept, skinned to their
    UPVH `(slot, model)` pair in semantic 9, visibility-culled across their
    motion sweep (`POPUP_CULL_FRACS = (0.0, 0.25, 0.5, 0.75, 1.0)`), given
    `max(closed, open)` vertex sky AO, and add `lights_LOD0` to the interior
    atlas only when kept pop-up geometry draws non-glass `lights_LOD0`
    subsections (#909). FM4 mesh-pair pop-up headlamp cars bound to UPVH
    `POPUP_SWAP` (`0x4C53`) pull their paired main-carbin LOD-1 `<base>up`
    sections into kind 1 (skinned to `UP`'s `(slot, model)`, visibility-culled
    and sky-AO baked without stowed `<base>down` occluding them, resolving
    against main-carbin `nodamage.xds`/`Lights.xds` via `_CockpitAtlasCache`)
    and skin the outer shell's `<base>down` sections to `DOWN`'s `(slot, model)`
    so stowed lids vanish when `Headlights == 1` (#909).
  - Outer shell: main carbin's remaining exterior sections (excluding sections
    matching Forza's 20-substring LOD-0 cabin allowlist `fm.is_cockpit_cabin`
    when `cf.lod0_atlases` is true, and stripping main-carbin `body`'s
    low-poly `interior`-technique subsection when main-carbin `interior` has 0
    triangles at that LOD) at LOD 1 (`CockpitOptions.shell_lod = 1`),
    visibility-culled from the driver's head eyes alongside the cockpit
    (reducing LOD-1 shell triangles by 88%: median `16,660 -> 2,067` tris,
    eliminating coarse LOD-5 chords across gauges, fenders, pillars, and
    windscreens on 437/697 cars, #1035). Flat shell trims and badges sample
    main-carbin `nodamage.xds` / `Lights.xds` (`atlases._main`). Callers that
    explicitly request a coarser `shell_lod > 1` still step finer while
    `shell_blocks_view` or `shell_lids_cockpit` (#157) triggers. Over the MDXN
    limit (`0x12D000` vanilla max, `--mdxn-limit` override or the batch plugin
    budget of `0x2000000`) or the rounded VEHC read limit, the converter fits
    decal mips and merges gloss pairs as needed before trying a coarser vertex
    cluster (`DECIMATE_LADDER`) on both cockpit and culled shell.
  - Placeholder Forza cockpit (`is_stub`): main carbin's cabin at finest LOD, or
    the host's vanilla interior when `same_vehicle` is true (Express, F-350,
    Taurus SHO).
- **Materials:** Cabin sections matching Forza's 20-substring LOD-0 cabin allowlist
  (`forza_materials.COCKPIT_CABIN_SECTIONS` / `is_cockpit_cabin`, decoded from FH1
  `0x82da03d0` and FM4 `0x828f9c30`) sample `interior_LOD0`; all other cockpit-carbin
  sections (`a_pillar`, `hood*`, `mirror*`, `glass*`, `lexan*`, `headlight*`, `cagerace`)
  keep their exterior techniques on `nodamage_LOD0` / `lights_LOD0`, packed into
  one DXT1 atlas on local `_Interior` (`forza_materials.classify_cockpit`). On
  outside parts and the shell, chrome uses `GLOBAL_LOD_Chrome` and specular/
  reflective cockpit trims use copies of the full entry's Lights material
  subject to the serialized entry budgets (#232, #507). Rearview and side mirrors use
  `GLOBAL_Chassis_Chrome` (`INTERIOR_MIRROR`, 147/147 vanilla interiors), tiling
  cabin chrome uses `GLOBAL_LOD_Chrome`, and flat detail/tiling/stitching trims
  use Forza-derived flat atlas cells (`CockpitBinding`, #507). Paint uses
  `GLOBAL_Chassis_LOD1` (`INTERIOR_PAINT`); glass uses `GLOBAL_Glass_LOD5` in
  the three-layer damage layout (`vehicle-model.md`, "Interior glass").
- **Gauges & displays:** Speed and tach needles go on `_Dials` (gauge ids 2 and 1)
  calibrated from `CarAttribs.xml` tick tables; one-gauge hosts receive the
  missing UPVH gauge record (`add_gauge_records`, #62). Other undriven needles
  (`fuel`, `boost`, `power`) are posed statically at Forza's derived idle/operating
  parameter (`parked_gauge_param` / `parked_needle`, #504). Digital displays draw Forza's Anark dash scenes live on DSF's
  digital dials (`digital_dash`), with 1 mm watertight cells and convex-hull
  segments (#188). No virtual dials are generated where no Forza needle or scene
  drives a readout (removed 2026-11-19). Steering-wheel-only displays move live
  onto a virtual pod on the dash or open-cockpit cowl, clear of DSF's HUD (#147).
  Open: #195 (1-pixel specks).
- **Head camera:** VO3D `p430..435` from Forza's `CarPartPositions[PartId=9]`
  anchor + `CameraOverrides` (falling back to `CameraSettings.ini`'s
  `(0, 0.21, -0.51)` when all seven cockpit override fields are zero), with
  DSF's look-at target set level (`p433 = 0`, `p434 = eye.y`, `p435 = -10`) to
  match Forza's `0°` cockpit pitch, and `CockpitWheelPosition/RotationOffset`
  applied to the cockpit `steering_wheel` (#503).
- **Steering wheel & hands:** Skinned to the host's steering record at Forza's
  size in both views. Real FM4/FH1 cockpits read Forza's authored rotation pivot
  and axis (`SteeringWheelPositionLOD0` at `0x228`/`0x22C` and
  `SteeringWheelAxisLOD0` at `0x238`/`0x23C`, `header_wheel`, #507), falling
  back to geometry PCA (`fit_wheel_points`) only when header data is absent
  (FH4, stubs, host interiors). Hinge and all host steering markers sit on the
  Forza hub shifted along the column only, so the wheel turns about its hub and
  every steering marker moves (host 132 has two, #318). `p538`/`p559` = 0; `p95`/`p87`
  pass the rim to `dsfcars.asi [hands]`, which places cockpit arms and chase/AI
  drivers' hands on it (#99, #117). The driver seat follows DSF's own
  `seat_for_marker` relation (`VANILLA_MARKER_FROM_SEAT`) on the steering
  marker, lowered vertically only where John Tanner's measured posed crown cap
  (`OCCUPANT_CROWN_CAP`, `roof_drop`) would intersect Forza's outer exterior
  roof (4 of 721 cars, #509). Main-carbin wheel aligns onto the cockpit wheel (`align_main_wheel`,
  Kasa rim fit without hub decals, #86). Wheel turn scales by steering share of
  `p298` (PR #138).
- **Exterior chase cabin:** Clean exterior (kind 2) draws Forza's cockpit cabin
  whole by default (`ConvertOptions.chase_cabin`, #429, #572), stepping down
  (ring cull -> rear half -> LOD 1) only if kind-2 size checks fail.
## What DSF draws

Confirmed-static unless marked.

**Interior entry (`N+1000`, kind 1) is the whole cockpit model.** Its MODL has
four parts, each with one mask-64 LOD (full entry kind 0 has no mask-64 LOD in
any of its 32 parts):

| Part | Desanne contents | LOD link |
| --- | --- | --- |
| 0 | 7 submodels: cabin, seats, dashboard, steering wheel, door cards, roof lining, glass, and low-detail outer body (hood, fenders, rear deck; paint spans z `-2.48..2.38`) | 0, chassis record |
| 1, 2 | empty | 5 and 2 (rear and front bumper records) |
| 3 | gauge needles, one stride-20 submodel (`_Dials`) | 1, gauge-cluster record |

**Cockpit view draws the interior entry alone (confirmed-runtime).** Removing the
outer shell and outside sections (`hood*`, `a_pillar`, `mirror*`) from FM4 Cougar
Eliminator's interior entry left bare road where the bonnet, scoop, wipers and
mirrors sat, proving the exterior entry is not rendered in cockpit view.

**Interior materials (Desanne / vanilla `SSIC`):**

| Material | UID / scope | Stride | MODL flag | Notes |
| --- | --- | ---: | ---: | --- |
| `_Interior` | local MACO | 28 | 5 | All 147 vanilla interiors sample 512² DXT5. The nine kind-1 DXT1 textures belong to digital dials. `rs_cullmode` 1 (`D3DCULL_NONE`). `g_hSpecularIntensity` 0.03, power 24, no reflection. |
| `_Dials` | local MACO | 20 | 1 | GPCH 151 samples kind-1 TEXC RGB only (see #1203). |
| `GLOBAL_Chassis_LOD1` | `10122b9653b14e2a` | 32 | 5 | Shared clean-exterior paint in 145/147 interiors (`lights.md`, "Paint"), specular power 1500, second specular, sky + cubemap reflection. |
| `GLOBAL_Glass_LOD5` | `0012cc8576953429` | — | 7 | Shared glass, reflects (`vehicle-model.md`, "Interior glass"). |
| `GLOBAL_Chassis_Simple` | `0012833b12fe1027` | — | — | Shared trim. |
| `GLOBAL_Chassis_Simple_LOD1` | `10122b9753b14e2a` | — | — | Shared exterior trim (also on vanilla mirrors/grilles of 116 interiors). |
| `GLOBAL_Chassis_Chrome` | `00128338d7fd1027` | — | — | Shared chrome, reflects (not a trim). |
| `GLOBAL_LOD_Chrome` | `a012f01306d57a2a` | 32 | 5 | Shared chrome used by vanilla interiors (e.g. host 193: 3,700 tris) and full entry. |

One Desanne submodel also references the full entry's Chassis material.

**Steering wheel skinning.** Vertex semantic 9 (`4 x u8`) is a hierarchy binding:
`(record +0x34, record +0x2A, light index, 1)`. Chassis vertices carry
`(0, 0, 0, 1)`; steering-wheel vertices in all three entries carry `(1, 1, 0, 1)`
on Desanne (record 11, kind-0 part 30, hinge 0). Hinge 0's pivot is the wheel
hub and its axis is the column (`(0, 0.413, -0.911)`, 24.4° up). Marker role
`0x2F` (47) sits on the hub; its quaternion rotates `(0, 0, -1)` onto the column.
Fleet check: 146/146 vanilla cars with a role-47 marker and hinge within 5 cm
match the interior rim's semantic-9 pair (4 vehicles — 123, 131, 243, 289 — lack
a role-47 marker or hinge there).

**UPVH gauge ("seat") table.** Each `0x30`-byte entry holds: needle pivot
(`vec4`), dial-plane quaternion (turns `(0, 0, 1)` onto the dial normal pointing
into the dash), `u32` gauge id (`1` tachometer, `2` speedometer), `u32` sweep
(degrees per 5000 rpm or per 80 mph; Desanne 95 / 137), and a byte flag at
`+0x28`. Needle semantic 8 (`DashboardInstrument`) is `(u, v, gauge_id, 0)`.
Gauge records (type 18) are children of the cluster record (role 185).

**Head camera.** `FUN_0088DF80` case `0x14` calls `FUN_0088D3B0` for the first
type-3 record with role `0x2F` and returns `(p430 - marker.x, p431, p432)` in a
frame rotated 180° about y (`p432 ≈ 0.5 - marker.z`). In model space:

```text
eye = (marker47.x - p430, p431, -p432)
```

The cockpit camera's look-at target (`Driver.exe` `0x005b6324..0x005b63a0` and
`0x005b7971..0x005b7a12`) reads `p433..p435` (`vehicle_spec + 0x3334..0x333c`):

```text
target = (eye.x + p433, p434, eye.z + p435)
```

`p434` is an **absolute** Y coordinate, not an offset from `p431` (149/150
vanilla cars set `p435 = -10.0`, 1 sets `-2.0`; median vanilla `p434 - p431` is
`-0.09 m` = `-0.52°` pitch). Leaving the host's `p433..435` untouched pitched
or yawed ports whenever the Forza car's eye height differed from the host's.
Cockpit FOV (`0x005b7a57..0x005b7abf`, `0x005b8967..0x005b89eb`) interpolates
`p436` (`70.0°` horizontal on all 150 vanilla cars = `42.99°` vertical at 16:9,
`draw-distance.md`) to `p540` (`100.0°` on 149/150 cars) with speed.

Vanilla eyes sit 0.25–0.37 m above and ~0.5 m behind the steering marker; only
one vanilla car sets `p430`. `cockpit.head_camera()` computes the eye from an
archive. The mirrors table (two `vec4`) holds side mirror positions (records 37
and 42).

**Parked DriverEye side looks (#937, confirmed static and runtime).** In
`Driver.exe` 1.04, `0x005b8159..0x005b82da` uses the smoothed angle at
`+0x43c`. Up to the separate rear-view switch the side-look transform is

```text
u = clamp(angle / radians(p459), -1, 1)
yaw_degrees = u * (p458 if u >= 0 else p584)
eye_delta = neutral_forward * p583 * max(-u, 0)
```

At `0x005b8252..0x005b82a7` the code subtracts that distance from local
translation Z. Composition through `0x00573af0` and `0x00408f70` subtracts
the pre-look camera's backward row (viewing direction is minus row 2).
The advance is along the **neutral** direction even as the view turns.
Left rotates in place. The separate speed term at `0x005b8a3e..0x005b8b06`
uses the yawed basis and `p542 * speed_fraction * (1 - abs(u))`, which
vanishes at either full look. No moving or collision test here.

VM1 run `vm1-20261223-163301` held A, released, held D and released in
two parked ports with the **same** `p542 = 0.175 m`. Both looked along
model +Z at rest, turned +45° left without translating and returned to
neutral. Right matched the independent host fields below. X and Y stayed
constant at the logger's millimetre precision.

| Port | Host | Right yaw | p583 | Logged car-frame Z, neutral → right |
|---|---:|---:|---:|---:|
| RHD Clio 197 | 179 | −35° | 0.200 m | −0.146 → +0.054 m |
| LHD DBS | 135 | −37° | 0.150 m | −0.375 → −0.225 m |

Across 49 timed samples per car (t2–98, including transitions), using
`atan2(direction.x, direction.z)` to recover yaw, the largest Z residuals
were 0.979 and 0.517 mm respectively. Each delta uses the same car's logged
neutral. The hub-minus-p360 ground estimate differs from the absolute logged
eye Y by about 13 mm on both cars. No correction was inferred from it.

For FH1, FM4 and FH4, `camera_params` sets `p433 = 0`, `p434 = p431`,
`p435 = -10` before the common interior pass. This level target means
model +Z, hence Forza −Z under `Placement`, for either seat. Cubes cover
every direction, so only the distinct full-right **origin** needs adding.
Rounding to six decimal places as for the other offsets avoids repeating
the 100 mm sway eye. Zero is already sampled. The old rearward samples
and the no-host preview set remain unchanged.

The extra eye applies to 137/150 vanilla host definitions and 687/759
stock FH4 assignments (69 already sampled at 100 mm, 3 at zero). This is
pose coverage. On 16 retained FH4 controls, the source union grew on 14,
from 917,316 to 923,306 triangles in total, losing none. The 12 → 13 eyes
add six cube faces per pose, including the five popup poses where used.
Matched packed right views at 1280×720 gained 615 covered pixels on the
Bond Vantage and 85 on the i8 Roadster, none on the I-PACE or F50. The
parked projection uses `(0.0035 + (0.0026 - 0.0035) * 0.5 * abs(u)) * 56 /
radians(p436)` for near (`0x005b8b0c..0x005b8b38`, `0x005aba02`), 0.140 m
at full look. The visibility cube itself still clips at 0.010 m. Neither
the extra origin nor this check guarantees coverage throughout a turn.

**Steady-state driving DriverEye speed advance (#937, confirmed static and runtime).**
In `Driver.exe` 1.04 (`0x005b6660..0x005b6792`, `0x005b8a3e..0x005b8b06`, `0x008d4470`),
the speed term `p542` advances the DriverEye camera **forward** along the yawed viewing
direction (`+Z` DSF / `-Z` Forza, opposite the legacy rearward "speed pullback" comment):

```text
dZ_DSF(q, s) = max(-u, 0) * p583 + cos(yaw) * p542 * s * (1 - q) <= max(p583, p542 * s)
```

where `q = abs(u)` and `s` is the speed fraction (0.0000 mm excess across all 150 vanilla
hosts). Confirmed-runtime on 5 archived cars across 8 runs (Clio 197 host 179, `AST_DBS_09`
host 135, MX-5 host 179, RX-7 host 278, I-PACE host 250): forward `+Z` sign, `p542` field
identity, LHD/RHD independence, and linear scaling up to 13.5 m/s (`resid = +0.13 mm` at
steady 20 mph).

When `round(p542, 6) > max(GFORCE_SWAY_MAX, round(p583, 6))`, `cull_offsets(vo3d)` adds
the steady-state full-speed forward eye `(0.0, 0.0, -round(p542, 6))` while preserving the
parked right-look eye `(0.0, 0.0, -round(p583, 6))`, the 5 legacy rearward samples, and
the 12-eye no-host preview set (`CULL_OFFSETS`). Intermediate `-p542` eyes where
`p542 <= max(0.100, p583)` and collision-sway forward eyes (`-p542 - 0.10`) are not added.

Scope: 51/150 vanilla hosts (13 move 12 → 13 eyes, 38 move 13 → 14 eyes; 99 unchanged),
172/759 stock FH4 assignments (72 move 12 → 13 eyes, 100 move 13 → 14 eyes; 587 unchanged),
and 228/721 legacy FM4/FH1 build assignments (54/170 FH1, 174/551 FM4; 39 move 12 → 13,
189 move 13 → 14; 493 unchanged). Adding 1 eye adds 6 cube faces per pose (+7.7–8.3%
culling work on affected cars, including the 5 popup poses where used). Matched packed
FH4 builds (`out/before-5` vs `out/after-5`) kept kind 0 and kind 2 byte-identical on all
5 cars and kept unchanged controls (`REN_Clio197_07` host 179, `JAG_IPACE_18` host 250)
byte-identical in `.chnk`; affected cars gained only interior triangles with 0 lost:
`LAM_LP7004_12` (host 134, 12 → 13) +543 tris (`44,832 → 45,375`, MDXN +18 KiB, +450
opaque pixels at `+0.150 m` closing the dash/wiper holes), `AST_DBS_09` (host 135, 13 → 14)
+203 tris (`52,503 → 52,706`, MDXN +6 KiB, +269 opaque pixels at `+0.175 m` closing the
overhead mirror-stem hole), and `FER_F50_95` (host 134, 12 → 13) +212 tris (`43,687 →
43,899`, MDXN +4 KiB).

## Forza side

Confirmed-static. `<car>_cockpit.carbin` (LOD 0 only) parses with
`formats/carbin.py` in both FH1 and FM4. Sections: `interior`, `a_pillar`,
`seatL/R`, `steering_wheel`, `mirrorL/R`, `glassF/LF/RF`, `hooda`,
`headlightL/R`, `cagerace` (upgrade), and needle poses `speed_min/mid/max`,
`tach_min/mid/max`, `fuel_*`, `boost_*`. Section offset is its bounding-box
centre, not a pivot. The main carbin's `interior`, `seatL/R`, `steering_wheel`
(LODs 1–4) are part of `vanilla_sections`.

| Techniques | Texture |
| --- | --- |
| `gauge*`, `z_gauge_emissive_alpha`, `digital_gauge`; `badge` in cabin sections | `interior_LOD0.xds` (512²; alpha = label cut-out mask; needle swatch `(252, 45, 8)`) |
| Cabin sections' `leather`, `plastic`, `metal`, `headliner`, `bump_*`, `reflector`, ... | `interior_LOD0.xds` (cabin artwork and colour swatches) |
| Outside sections (`a_pillar`, `hood*`, `mirrorL/R`): `chrome`, `black`, `plastic2`, `badge`, ... | `nodamage_LOD0.xds` (2048²) |
| Lamps | `lights_LOD0.xds` |
| `mirrorLeft/Middle/Right` | Render targets in Forza (`GLOBAL_Chassis_Chrome` dynamic cubemap in DSF, 147/147 vanilla interiors) |

**Eye point and cockpit wheel overrides (confirmed-static, #503).**
- **Anchor (`CarPartPositions[PartId=9]`):** `CCamDriver::vt[27]` (`FM4
  0x8267ce90` via `CCar+0x24::vt[7](9)`, `FH1 0x8284cdf8` via `CCar+0x28::vt[7](9)`)
  reads `CarPartPositions[PartId=9]` (`FM4 0x823acda8`, `FH1 0x824a3dd8`),
  loaded by `FM4 0x823c3be0` (`SELECT * FROM CarPartPositions WHERE Ordinal=%d`).
  `PartId=9` is present for **718/718** cached cars (**546 FM4 + 172 FH1**), with
  13 FH1 traffic/placeholder cars (`BUS_TOUR_12`, `AUD_A4Avant_04`, etc.)
  storing an empty `(0, 0, 0)` entry that the converter rejects in favour of
  the wheel-centre fallback. On all 703 real cockpits it equals
  `0.5 * (RightHandOuterPosition + LeftHandOuterPosition)` from the carbin
  header's `CDriverControls` (`FM4 0x8286df00..0x8286e200` at `0x1C8`/`0x1D8`,
  FH1 at `0x1CC`/`0x1DC`; `read_header_hand_midpoint` returns a usable midpoint
  on **707/718** cached carbins, with **701** matching `PartId=9` within 1 mm
  and 6 real cockpits differing by 2.8–67.0 mm, e.g. `CHR_JeepGCSRT8_12` and
  `FER_FXX_05`, so `CarPartPositions[PartId=9]` stays primary). `PartId=9` sits a median **+5.77 cm higher**
  and **2.16 cm further forward** than `wheel.centre` (total eye delta including
  the default-offset Z change `-0.46 -> -0.51` is `-1.58 cm` in Z; on FH1
  `NIS_370Z_10`, `PartId=9` sits 5.4 cm left of the wheel centre, which
  `CamCockpitOffsetX = +0.05` cancels out to put the eye dead centre over the
  wheel). `CCamCockpit::Update` (`FM4 0x82687e74..0x82687e7c`) adds the offset
  in Forza `+z` forward space; in carbin space (`-z` forward):
  `eye = (PartPosX + ox, PartPosY + oy, -PartPosZ - oz)`.
- **Default offset & fallback condition:** Both `FM4 Media/Camera/CameraSettings.ini`
  and `FH1 media/camera.zip::CameraSettings.ini` set
  `Driver\DefaultOffsetFromSteeringWheel{X,Y,Z} = (0.0, 0.21, -0.51)`
  (registered under `"Camera\FileData\Driver"` at `FM4 0x8267cbc8..0x8267ce8c`,
  overriding the static initializer `(0, 0.25, -0.75)`). `CCamDriver::vt[28]`
  (`FM4 0x8267cf18`, `FH1 0x8284ce80`) compares all **seven** cockpit
  `CameraOverrides` columns (`CamCockpitOffset{X,Y,Z}` at `+0x34..+0x3c`,
  `CockpitWheelPositionOffset{X,Y,Z}` at `+0x4c..+0x54`, and
  `CockpitWheelRotationOffset` at `+0x58`) against exact `0.0`: only when all
  seven are `0.0` (or the row is absent; 207/703 real cockpits) does it
  substitute `(0.0, 0.21, -0.51)` and zero wheel offsets. Otherwise it uses the
  row's literal `CamCockpitOffset` and wheel offsets.
- **Pitch & FOV:** `CCamCockpit::vt[29]` (`FM4 0x82680710`, `FH1 0x82851518`)
  computes the forward look direction strictly horizontally (`0.0°` pitch).
  `Driver\FOV = 62` feeds `CPresentationCamera::SetFOV` (`FM4 0x828c9df8`) ->
  `BuildProjectionMatrix` (`FM4 0x822a39f0`: `P11 = cot(fov/2)`, `P00 = P11 / aspect`,
  i.e. `62°` vertical FOV vs DSF's `70°` horizontal = `42.99°` vertical at 16:9).
  At the 703-car median rim drop (`9.78°`), the steering rim projects to
  **64.3%** of screen height in Forza versus **71.9%** in DSF (leaving more
  windscreen above the rim in DSF's narrower vertical FOV).
- **Cockpit steering wheel overrides (`CockpitWheelPosition/RotationOffset`):**
  `CCar` (`FM4 0x823449d8..0x82344a1c`, `FH1 0x824d5b84..0x824d5bc4`; FH1 override
  reader at `0x824c3058`) passes `CockpitWheelPositionOffset` and
  `CockpitWheelRotationOffset` (non-zero on 133/703 real cockpits; `MCL_F1_93`
  is the sole car with rotation `+0.1 rad`) to
  `ICarPresentation::SetSteeringWheelAngle` (`FM4 0x823143f8`). The cockpit
  wheel matrix (`this+0x1230`, `FM4 0x82314794..0x823147ac`) translates by
  `-SteeringWheelPositionLOD0` (serialized at `FM4 0x8286e0f8`, carbin header
  `0x228` in FM4 v2 / `0x22C` in FH1 v3; `MCL_F1_93` `(0.000628, 0.578976, -0.460058)`),
  applies steering rotation and `XMMatrixRotationX(rot_rad)` (`FM4 0x82363db0`,
  Row 1 `(0, cos, +sin, 0)`, Row 2 `(0, -sin, cos, 0)` — in carbin `-z` forward
  space, right-handed `-rot_rad` about `+x`, tilting the wheel top forward for
  `+rot_rad`), and translates back by `+(SteeringWheelPositionLOD0 + CockpitWheelPositionOffset)`
  (`(+dx, +dy, -dz)` in carbin space). The camera itself is not moved. Prediction
  check: applying these wheel offsets with the `PartId=9` eye raises gauge sight
  from `0.423 -> 0.827` (`AUD_RS6_03`), `0.750 -> 1.000` (`AUD_S4_04`),
  `0.500 -> 1.000` (`LAM_DiabloGTR_99`), and `0.692 -> 1.000` (`HON_NSXR_05`),
  and fixes the negative rim drop on `NIS_3_GTR_08` (`PosY = -0.05`).
- **Steering wheel rotation axis (`SteeringWheelPositionLOD0` & `SteeringWheelAxisLOD0`, confirmed-static, #507):**
  Immediately following `SteeringWheelPositionLOD0` (`0x228` FM4 v2 / `0x22C` FH1 v3),
  the cockpit carbin header stores `CDriverControls::SteeringWheelAxisLOD0` (`4 x f32` BE
  at `0x238` FM4 v2 / `0x23C` FH1 v3; `carbin.read_header_wheel_axis`): a unit steering-column
  axis pointing toward the driver (`+z`) directly in carbin space. The 2026-12-26 audit covered **729** cached
  FM4/FH1 car folders (**709** real non-stub cockpits, 10 stubs, 10 missing):
  - **709/709** real cockpits carry valid `(position, axis)` pairs (`||a||` in
    `0.99999988..1.00000010`, `max |w| = 0.0`, `az > 0` on 709/709). Direct carbin-space
    `ax` sign is confirmed on all 13 `|ax| > 0.005` cars (`fh1/JAG_DType_56` `0.00°` vs
    `10.92°` negated, `fh1/AUS_MiniCooperS_65` `0.02°` vs `10.00°` negated).
  - `header_wheel` preserves Forza's exact rotation line `(position, axis)` and places
    `centre = position + depth * axis` in the rim plane (`rad >= RIM_RADIUS_FRAC * r_max`;
    boss axial offset spans `-51.44..+118.72 mm`, median `+0.44 mm`, e.g. `CHE_CamaroSS_10`
    `+83 mm`), retiring PCA, `COLUMN_DEPTH = 0.30`, and `WHEEL_DEPTH = 0.22` from all 709
    real FM4/FH1 cockpits (kept only in the header-less `fit_wheel_points` fallback for
    FH4, stubs, host interiors, and `steering_axle`). `_fit_cockpit_wheel` transforms
    `(position, axis)` identically through `CockpitWheelPosition/RotationOffset` on all
    118 override cars (incl. `MCL_F1_93` `+0.1 rad`: `0.17°` / `1.13 mm` vs post-move PCA).
  - **709-car before (`fit_wheel`) vs after (`header_wheel`) deltas:**
    - Axis angle: median `0.34°`, p90 `1.42°`, p99 `3.65°`, max `10.91°` (`AUD_2_R8_06`,
      vertical LMP1 butterfly yoke `(0, 0, 1)` where PCA tilted `10.9°`), `37 > 2°`.
    - Centre distance: median `0.61 mm` (perp `0.26 mm`), p90 `12.41 mm`, p99 `38.98 mm`,
      max `54.65 mm` (`MIT_GTO_97`, `rim_scatter 66.13 -> 26.61 mm`; `VW_Corrado_95`
      `49.18 mm`, `65.81 -> 23.71 mm`; `FOR_5_FGFalcon_11` 1 m column `0.986 m` handled
      without slicing), `140 > 5 mm`.
    - Radius `|diff|`: median `1.38 mm`, p90 `5.88 mm`, max `17.84 mm` (`LOT_EVORAS_11`,
      eccentric flat-bottom wheel); `rim_scatter` median `23.90 -> 23.56 mm`, max
      `66.13 -> 50.66 mm`.
    - Main-carbin `fit_main_wheel` seeded by `header_wheel.axis`: `709/709` fit cleanly
      (`r = 0.1014..0.2315 m`, max move `0.3522 m`, `0/709` rejected, `0/709` retries,
      including `FOR_MustangBOSS429_70` at `r = 0.1638 m`), retiring the fitted
      `1.3 * r + 0.05` retry window.
  - **Paired 6-car build verification (`out/before` `6d02ea2d` vs `out/after` `0d88904f`:**
    `FOR_5_FGFalcon_11`, `AUD_2_R8_06`, `MIT_GTO_97`, `VW_Corrado_95`, `MCL_F1_93`,
    `DOD_Durango_99` control):
    - `6/6` pass batch archive lint (`0` failures); `DOD_Durango_99` (stub cockpit) is
      byte-identical across all three entries (`k0`/`k1`/`k2`); all 5 real-cockpit cars
      keep `k1` (interior) byte-identical at rest, updating only `k0` (`UPVH`/`VO3D`/`VXDT`)
      and `k2` (`VXDT`).
    - `render_compare diff` (`out/rc/wheel-axis-507`): `5 changed (0 drawn differently,
      5 alike), 1 unchanged` (`FOR_5_FGFalcon_11` `2.729 -> 2.729`, `AUD_2_R8_06`
      `1.585 -> 1.585`, `MIT_GTO_97` `1.4 -> 1.4`, `VW_Corrado_95` `0.59 -> 0.59`,
      `MCL_F1_93` `0 -> 0`).
    - `dsff steering_axle` cockpit `ring_error` (rim eccentricity around the hinge axis):
      drops from median `0.99 cm` / max `2.65 cm` (`MIT_GTO_97` `2.65 -> 0.45 cm`,
      `VW_Corrado_95` `1.93 -> 0.43 cm`, `AUD_2_R8_06` `1.0 -> 0.3 cm`, `3 > 0.5 cm`) to
      median `0.30 cm` / max `0.45 cm` (`0/6 > 0.5 cm`).
- **Why `RIM_DROP_DEG = 7.9°` was removed:** Using the wrong `wheel.centre`
  anchor placed the raw Forza eye 5.77 cm too low (703-car rim drop median
  `+3.69°`, min `-11.01°`, 667/703 below `7.9°`). With `PartId=9`,
  `(0, 0.21, -0.51)`, and the cockpit wheel overrides, the 703-car rim drop
  jumps to **median `+9.78°`** (quartiles `8.42°..10.71°`, min `+3.75°`,
  **0/703 negative**), already above vanilla DSF's median `7.9°` (`7.0°..9.0°`),
  requiring no artificial camera raise.
`CarAttribs.xml` holds `DriverHandsOffset` and gauge tick tables, no camera.

## What the converter does

The [current rules](#current-rules) cover the source sections, wheel
and needle fits, materials, camera and UPVH changes. Two details matter
when diagnosing missing geometry in kind 1.

1. **Glass.** `glass.InteriorGlass` builds a smear frame, damage-state
   1–2 crack slivers and state-3 rim shards on each window's panel
   record. The shards measure 1.2–3.5 cm at 3.5 cm intervals. The
   `-GlassLadder` check confirmed the three layers in game.
2. **Visibility culling (`visible_triangles`).** The 256² cube-map ID
   buffer samples `cf.eye` and `cull_offsets(vo3d)`. These cover the
   1.04 engine's G-force sway (±10 cm X/Z, ±7 cm Y), rearward samples
   at `max(p542, p583)`, the parked right-look advance `p583` and the
   speed-forward advance `p542` when `p542 > max(0.100, p583)`. Glass
   is transparent. Clip triangles at the near plane and keep sub-pixel
   triangles within 3% depth slack, everything within 25 cm and one ring
   of neighbours. Across 40 cars, hole pixels dropped from median 1,497
   (worst 5,748) to <=23 edge noise; kept triangles grow ~50% (e.g. IS F
   30,907 -> 44,778, MDXN `0x18B800`, covered by `0x2C0000`).

### Shared-trim garbage, stub cockpits, shell lids and outside badges

- **Shared-trim garbage & interior paint (`CockpitBinding`):** Sending
  unpacked cockpit subsections (tiling `wood`, `bump_stitching`, `mottled`,
  tiling cabin trims) to a host shared trim caused scrambled UVs (e.g. host 193
  picked `Chassis_LOD1`). Mirror glass uses `GLOBAL_Chassis_Chrome`
  (`INTERIOR_MIRROR`), tiling cabin chrome uses `GLOBAL_LOD_Chrome`, and all
  other flat subsections take Forza-derived flat atlas cells on `_Interior`
  (`FORCE_FLAT`, `derived_flat_colour`); no converted interior uses a shared
  trim. Interior paint explicitly picks `INTERIOR_PAINT` (`10122b9653b14e2a`,
  145/147 vanilla interiors) rather than "largest stride-32 shared material"
  (host 193 had more `GLOBAL_LOD_Chrome` than paint).
- **Stub / missing cockpit carbins & shell lids (`is_stub`, `shell_closes`):**
  18 FH1 traffic cars have placeholder 17-vertex/8-triangle or missing cockpit
  carbins (with leftover Prius `_LOD0` atlases). `is_stub` (<1000 tris,
  `interior` <100 tris, or extent <0.5 m) promotes the main carbin's finest-LOD
  cabin (`promote_lod`, `lod0_atlases=False`), skipping the driver's seat with
  its baked driver. The `blur*` rename was removed in #431. Body models
  substitute `missing` for wheel-blur techniques (`CCarBodyModel`, FH1
  `0x82da0c58`, FM4 `0x828fa3b0`, `forza_materials.BODY_WHEEL_BLUR_TECHNIQUES`).
  - With an explicitly coarser shell (#157), `shell_blocks_view` tests
    a 3×3 fan from 0–11° up. Six or more hits within 2.5 m trigger a
    finer LOD. `shell_lids_cockpit` tests rays to the hub and eight rim
    points, stepping finer on three hits. On the old 573-car build 17
    windscreens and three lids triggered these checks. The default shell
    now starts at LOD 1 (#1035).

### Badges seen through the windscreen

PR #10: `classify_cockpit` originally sent every `badge` technique to
`interior_LOD0`, mis-mapping outside-section badges (`a_pillar`, `hood*`,
`mirror*`: Firebird `6.6`, M5 E28 mirrors, S5S Raptor pillar, Mustang Boss 429
scoop, SVT Raptor `F-150` and `stripe_badge`; Agera `liveryBadge` skipped). Fix:
`badge` maps to `interior_LOD0` in cabin sections only; outside sections follow
`classify` (`nodamage_LOD0`), alpha-tested.

### Placeholder cockpits on a same-vehicle host

When `is_stub` holds (the 18 FH1 traffic cars: A4 Avant 04, tour bus, Express
2500, PT Cruiser, Durango 99, Explorer 10, F-350 Super Duty, Focus ZX4, Taurus
SHO, Yukon XL, Kenworth T440, Leaf, Camry 07, Corolla DX 95, Prius 11, RAV4
Sport 04, XC70 12, Beetle 04) and `host_select.same_vehicle` is true — same body
class, model year ±4, wheelbase ±2.5%, length ±4%, plus either same model by
`identity_score` or corporate badge twin (`MAKE_GROUPS`: GM, Chrysler, Ford, VW,
Toyota, Nissan, Honda; wheelbase & length ±1%) — the host's vanilla interior
stays intact (gauges, wheel, hands, camera, glass; damage still moves panel
records onto Forza panels). 27/573 roster hosts are same-vehicle, 3 are stubs:
Express (198 GMC Savana), F-350 (252) and Taurus SHO (196); confirmed-runtime.
Report records `cockpit_host`.

## Cabin trims sample interior_LOD0

Confirmed-static; confirmed-runtime. Early builds read cabin `leather`, `plastic`,
`metal`, `bump_*` from `nodamage_LOD0`, producing white/grey/red cabins on
Challenger SRT8 392, Range Rover and Mustang Boss 429. UV overlays settle that
all cabin-section trims map to `interior_LOD0`:

| Car | `interior_LOD0` (match) | `nodamage_LOD0` (wrong) |
| --- | --- | --- |
| `BMW_M5_12` | Dial bezels, pedal plate, blue stitch strip, swatches | White alpha-0 filler |
| `NIS_370Z_10` | Seat leather band (v `0.94..0.99`) | Nissan emblem on black |
| `LR_RangeRover_12` | Analogue clock, harman/kardon, AIRBAG, speaker grille | Badge artwork & white filler (235) |
| `DOD_ChallengerSRT8392_12` | Dark swatch palette `(13, 13, 13)` | Brushed brake disc `(160, 160, 168)` |
| `FOR_MustangBOSS429_70` | Dark plastic & leather (34–52) | Red badge swatch `(249, 0, 0)` |
| `DOD_ChargerDaytona_69` | Wood-grain panel, hub/horn logo, clock | White filler |

Forza's Xbox 360 executables settle the exact section rule (confirmed-static, #443):
the LOD-0 technique remapper (`FH1 0x82da03d0` at `0x82da069c..0x82da0a6c`,
`FM4 0x828f9c30` at `0x828f9e0c..0x828fa1c4`, called from `FH1 0x82da1148` /
`FM4 0x828fa8a8` when `subsection->+0x20 == 0` and `car_is_lod0 != 0`) uses an
explicit **20-substring cabin allowlist**, never an exterior-section blacklist. It
tests `section->name` (`section + 0x04`) with case-insensitive substring search
`stristr` (`FH1 0x82c01680`, `FM4 0x82938238`) against the identical 20 strings
in both games (in binary order):

`interior`, `seat`, `steering_wheel`, `speed`, `fuel`, `boost`, `oiltemp`,
`oilpressure`, `watertemp`, `volt`, `gaugea`, `gaugeb`, `gaugec`, `gauged`,
`gaugee`, `gaugef`, `power`, `doorCard`, `tach`, `boot` (structural cabin parts
plus all 15 carbin-header gauge slots).

Matched sections prepend `"cockpit_"` to the technique name (`FH1 0x82da0a34`,
`FM4 0x828fa18c`; FH1 skips `shadowMap`), selecting the `cockpit_<name>` variant
in `shaders_v16.fxobj` / `CustomCarShaders.xml` (binding `CockpitInteriorHiSampler`
= `interior_LOD0`). Every other section (`a_pillar`, `hood*`, `mirror*`, `glass*`,
`lexan*`, `headlight*`, `taillight*`, `cagerace`/`cageRace`) keeps its exterior
technique on `nodamage_LOD0` / `lights_LOD0` (and `glassF` / `lexanF` remap
`window` -> `frontwindow`, `window_2` -> `frontwindow_2` at `FH1 0x82da0bc4..0x82da0c44`
/ `FM4 0x828fa31c..0x828fa39c`).

**Roster check (718 cached `<car>_cockpit.carbin`, 54 distinct LOD-0 section names, #443):**
Replacing the old exterior-prefix regex (`^(a_pillar|hood|mirror|glass|headlight|taillight)`)
with `forza_materials.is_cockpit_cabin` / `is_cockpit_exterior` changes only:
- `lexanF` (96 cars), `lexanLF` (91), `lexanRF` (92), `lexanLM` (14), `lexanRM` (15):
  **54 cars** have non-glass trim/badge/chrome/reflector subsections on `lexan*`
  whose `classify_cockpit` changes (`50,899` triangles across 12 techniques:
  `matte_colors` 19,467 tris / 18 cars, `black_glass` 12,670 / 27, `misc` 8,049 / 15,
  `chrome` 6,016 / 8, `chrome_2` 1,744 / 5, `black` 894 / 8, `black_glass_breakable`
  856 / 1, `plastic2` 690 / 2, `emblem` 192 / 1, `badge` 140 / 3, `reflector` 125 / 5
  -> `lights_LOD0`, `grille1_alpha` 56 / 1). Previously these sampled `interior_LOD0`
  (e.g. `CHE_4_CorvetteC6R_06` `lexanF/black` landing on bright red needle swatch
  `(255, 47, 10)` vs `(2, 4, 2)` on `nodamage_LOD0`; `MAZ_16_B09_09` `lexan*/matte_colors`
  on olive green `(106, 125, 46)` vs dark grey `(23..58)`; `FER_F40Competizione_89`
  `lexanLM/RM/chrome` on maroon `(127, 63, 63)` vs chrome `(189, 188, 186)`), and their
  chrome/gloss trims now route through `interior.py`'s `outside(section)` predicate;
- `cagerace` (543 cars) / `cageRace` (4 cars): also absent from Forza's 20-string
  allowlist and authored with exterior-only techniques (`misc`, `rubber_trim`, `black`,
  `plastic2`, `chrome_2`). Only 2 stock ShowCase cars (`fh1/FIA_ShowCase500AbarthSS_10`
  `rubber_trim` 1,084 tris, `fh1/PEU_ShowCase205T16_84` `black` 932 tris) keep
  `cagerace` after `vanilla_sections`; those now sample `nodamage_LOD0` with exterior
  shading while `chase.cabin_sections` still carries stock `cagerace` to match
  `LOD1_CABIN` (#575).

**Fix:** `forza_materials.classify_cockpit(name, section)` (`section_aware`)
uses `is_cockpit_exterior(section)` (`not is_cockpit_cabin(section)`) to map every
cabin trim/textured technique to `interior_LOD0` (unchanged texels;
dark cabins land at luminance 25–60 vs Desanne median 44; `atlas_weights`
interior = 4, capped 1:1 per family). Stub cockpits keep technique-only mapping
on main atlases.

*Note (not a bug):* Charger Daytona's brown rear deck is `body` over alpha-0
`nodamage` (its dark bronze factory paint), while the boot/tail are opaque black
texels — matching Forza.

## Gloss and chrome on the outside parts

Issue #232 (closing out #136's exterior-only gloss in #143; #178). Because the
cockpit view draws the interior entry alone, outside trims (`forza_materials.is_cockpit_exterior`
and the outer shell) lacked reflection on `_Interior` (specular 0.03, power 24).

**Fix (`cockpit.convert_interior`, `CockpitBinding`, `Texturing.gloss_filter` /
`gloss_max`, `forza2dsf.lights_template`):**

- Outside and shell chrome (`role == chrome`) draws with `GLOBAL_LOD_Chrome`
  (`a012f01306d57a2a`, stride 32, flag 5) at `CHROME_UV`.
- Outside cockpit atlas trims with Forza specular/reflection get a copy of
  the full entry's Lights material per distinct quantised parameter set. The
  diffuse texture is rebound to the interior atlas and the UIDs are seeded
  with `seed[3] ^ 0x2B`. Only the head-view sections at LOD 0 enter
  `Texturing.plan`. Shell-only sections add no gloss copies.
- Cabin trims keep `_Interior`. Flat shell trims sample the main carbin's atlas.

**Historical roster (2026-12-13, 564 non-stub cars, unculled upper bound):** 554 get gloss materials
(1–4 on 535 cars, cap of 6 merges on 3; median 4,350 tris; mostly `plastic2`,
`rubber_trim`, `misc`, `emblem`), 306 get cockpit-carbin chrome (median 1,478
tris) and 265 shell chrome; 4 get neither. MDXN growth on 5 test cars: +0x8800
to +0x14000 (largest interior MC12 GT1 `0x248000` still has `0x78000` headroom
under `0x2C0000`). Confirmed-runtime on Camaro Z28, Boss 429 and Cougar
Eliminator (overcast daylight; direct sunlight and night not tested).

### Kind-1 gloss budget (#507, confirmed-static, 2026-12-27)

The old `COCKPIT_GLOSS_MATERIALS = 6` approximated space for Lights copies.
Driver.exe has no such count check. In the vanilla spool's 150 vehicles,
147 kind-1 entries have an `_Interior` MACO. Counting local MACOs under
`MDXN/DRSP` and distinct material UIDs at `SBMC/SBBH +8` gives maxima of
5 and 13 respectively. The largest such MDXN is `0x12D000`, the converter's
default interior budget. These measurements describe vanilla content.
The engine reads the enclosing VEHC with both rounds of alignment
(`FUN_008FB720`, [spool limits](spool-limits.md), “Shared spool read buffer”).

The cockpit starts each geometry attempt with `gloss_max=None`. After decal
mip fitting, `_interior_over` checks `chnk.entry_size(mdxn)` and
`vehc_read_size(interior)` against the configured limits. A no-glass probe
cannot reject the cell while a merge could save it. On overflow, merge the
closest pair by the existing gloss parameter distance, keeping the member
covering more triangles. Sorted material order breaks ties. Rebuild with
fresh window donors and the original DRSP, including the decal textures,
until the entry fits or one gloss material remains. Only then step down
the geometry ladder. Full and exterior entries still keep the twelve most
used materials and map the rest to the nearest retained one.

**Prediction and check.** The stock plans should be unchanged. On ocean at
`ca94d153`, replaying the old and new planners on the same culled cockpit
sections gave identical parameters, subsection bindings, material routes
and triangle reports for all 1,480 cars. The 721 Xbox cars had 550 gloss
subsections. Counts of cars with 0, 1, 2, 3 and 4 materials were 422, 235,
55, 8 and 1. All 64 with a pair available fit on the first serialized pass
under the batch budget. Only `FER_12_333SP_98` had four, across six `misc`
subsections (5,794 triangles). All 759 FH4 player cars had zero. A synthetic
kind-1 entry kept eight at exact fit and seven at one byte below that MDXN
or VEHC read size. The five paired builds (FM4 Ferrari, `aud_r8v10_10`,
FH1 `BMW_M5_12`, FH4 `ACU_NSX_16` and `VOL_IronKnight_16`) passed archive
lint and `render_compare diff` reported no changed cars.

## Gauges

Confirmed-static (Ghidra); confirmed-runtime.

1. **UPVH parse (`FUN_008902C0`):** Stores gauge-table pointer at `spec+0x487C`
   (count: header byte `0x2C`, entries `0x30` bytes). `FUN_0088E310` records
   each type-18 gauge record index (role != 185, gauge id < 8) at
   `spec+0x47D4 + seat*4` (others `-1`). `FUN_00876770`/`FUN_00874700` copy the
   table pointer to render object `+0xABC` and the 7 record indices to `+0x104`.
2. **Inputs (`FUN_00891670`):** Per-player `0x98`-byte object at
   `[mgr+4] + 0x2251C` (`FUN_00887D70`), for `gauge_id = index + 1`:
   - `id 1` (tach): engine rpm (`FUN_008C27D0`), slewed <= 150 rpm/update,
     clamped to `[p40, p42]` (idle, redline), × `0.0002` (`DAT_00E39EE0`).
   - `id 2` (speed): `|speed| × 2.23704` (`DAT_00DE2EB4`, m/s -> mph), clamped
     to `[p606, p605]`, × `0.0125` (`DAT_00DDB93C`). Defaults: `p605 = 255`,
     `p606 = 0` (46 vanilla cars set `p605` to last dial mark; 1 sets `p606`).
   - `ids 3..7`: always 0 (cases 5 and 6 write other shader constants).
   `FUN_0087A8E0` copies the 7 inputs to render snapshot `+0x944` and lights-off
   byte to `+0x9D0`.
3. **Matrix upload (`FUN_008A4660`, `FUN_008A4970`):** Builds
   `g_InstrumentTransforms` (hash `0xF8B7F22A` in `DAT_00F400F8`; 8 matrices).
   For each gauge record, `FUN_008A2610(entry, input, out)` rotates about the
   entry quaternion's z axis through the pivot by
   `sweep × DAT_00DD9A80 × input` radians (`FUN_00514150`, right-handed D3DX:
   normal into dash => positive = clockwise; counter-clockwise dials flip the
   normal, as on vanilla Pacer and Aston Martins). If entry `+0x28` is set and
   snapshot `+0x9D0` is clear, the matrix is zeroed (unused in vanilla).

So needle rest pose = 0 rpm / 0 mph, `sweep` = degrees per 5000 rpm or per
80 mph, tach clamps at `[p40, p42]`, speed clamps at `[p606, p605]`.

### Forza gauge runtime (confirmed-static, #504)

Decoded from both Xbox 360 executables (FM4 and FH1) and verified against
decoded `interior_lod0.xds` dial faces (`ACU_NSX_05`, `AST_DB9_05`,
`BMW_E46M3_05`, `CHE_CamaroZ28_69`) and all 718 cached cockpits (703 non-stub):

1. **Tick evaluator (`FM4 0x82944320`, `FH1 0x82dd4bd0`):** Called by
   `Presentation_Unified::CCarPresentation::SetAnalogGaugeInformation`
   (`FM4 0x823a4548` vt `+0x94`, `FH1 0x82dd4cc0` vt `+0xbc`) with
   `(ticks, val, minVal, maxVal) -> param`.
   - `NumTicks == 0`: returns `(val - minVal) / (maxVal - minVal)`.
   - `NumTicks > 0`: piecewise-linear interpolation over
     `[(0.0, minVal), *ticks, (1.0, maxVal)]`, clamping endpoints to `[-1, 1]`
     and each segment fraction to `[0, 1]`. For single-tick tables
     (`fh1/BMW_M6_13` speed `[(0.5, 45.6 m/s)]`, `fh1/CIT_DS3Racing_11` speed
     `[(0.5, 35.3 m/s)]`, `fm4/DOD_ViperGTSACR_99` tach `[(0.0, 0.0)]`), the
     endpoints supply the scale. Multi-tick tables (`>= 2` ticks) fit strictly
     over the authored ticks: on JDM 180 km/h speedometers (`fh1/MAZ_RX7_97`,
     `fm4/NIS_FairladyZ_03`, `fm4/SUB_LegacyB4GT_05`, `fh1/HON_IntegraR_02`),
     the last tick sits at `0.95..0.995` = `113 mph`, and appending `(1.0,
     GetMaxSpeed())` into a single linear DSF fit would distort `0..180 km/h`
     by 30–55° (trade-off: dials whose last tick stops short of the printed end,
     e.g. `fm4/BMW_135iCoupe_09` at `0.875 = 140 mph`, clamp `p605` at that
     last tick).
2. **Inputs passed by `CCar::UpdatePresentation` (`FM4 0x82344cf0..0x82344e5c`,
   `FH1 0x824d5e90..0x824d5ff4`):** Populates the `0x30`-byte struct for only
   5 of the 15 gauge slots (`speed`, `tach`, `fuel`, `boost`, `power`);
   indices `4..13` (`oiltemp`, `oilpressure`, `watertemp`, `volt`,
   `gaugea..f`) are zero-initialized in `CCarPresentation`'s constructor
   (`FM4 0x8294bd24`, `FH1 0x82dda2e8`) and never written in gameplay:
   - **Speed (`idx 0`):** `minVal = 0.0`, `maxVal = CCarDynamics::GetMaxSpeed()`
     (`FM4 0x822d5880` vt `+0x6c`, `FH1 0x82d32268` vt `+0x90`, m/s):
     - `w_mid = 0.5 × (RedlineRPM + TorqueCurveMaxRPM) × (π/30)` for ICE
       (`FM4 0x82819ec0..0x82819ef8`) or `Data_Motor.RedlineRPM × (π/30)` for
       electric (`FM4 0x8281a2cc..0x8281a2d0`).
     - `v_gear = (w_mid / (top_gear_ratio × final_drive)) × driven_wheel_radius`
       (front tyre radius for FWD `DrivetypeID == 1`, rear for RWD/AWD).
     - `drag_k = 0.01 × 9.806650161743164 × 0.0002223948516610489`
       (`FM4 0x8281e82c..0x8281e854`; constants `0x82000fd4`, `0x820cfa88`,
       `0x820cfa80`).
     - `drag_total = BodyAeroLongitudinalDrag × clamp(GameDragScale, 0.5, 1.5) × drag_k + front_aero_drag + rear_aero_drag`,
       where stock front bumper (`List_UpgradeCarBodyFrontBumper`) and rear wing
       (`List_UpgradeRearWing`) drag each add
       `(Drag0 + DefaultTuneSlider × (Drag1 - Drag0)) × drag_k`
       (`FM4 0x8281e934..0x8281ea04`).
     - `v_aero = (SimPeakPower × clamp(GameTorqueScale, 0.5, 1.5) / drag_total) ** float32(1/3)`
       (`FM4 0x82001480`).
     - `GetMaxSpeed() = v_aero` when CVT (`CVTShiftTime > 0`), else
       `min(v_gear, v_aero)`.
     - Dial-face verification on `NumTicks="0"` cars: `ACU_NSX_05` face 180 mph
       (`GetMaxSpeed` 186.4 mph vs old fallback 160), `BMW_E46M3_05` face 185
       mph (182.7 mph), `CHE_CamaroZ28_69` face 120 mph (148.9 mph),
       `TES_RoadsterS_11` 125.6 mph (real 125), `NIS_Leaf_11` 96.7 mph.
   - **Tach (`idx 1`):** `minVal = 0.0`, `maxVal = CCarDynamics::GetMaxRPM()`
     (`FM4 0x822ca530` vt `+0x160`, `FH1 0x82d1d0d0` vt `+0x198`) =
     `CEngine+0x84 × (30/π)` = `List_UpgradeEngineCamshaft.TorqueCurveMaxRPM`
     (`FM4 0x82819ea0..0x82819eb0`), or `Data_Motor.RedlineRPM` for pure EVs
     (`FM4 0x8281a28c..0x8281a294`). Dial-face verification: `ACU_NSX_05` face
     9000 (`9000`), `CHE_CamaroZ28_69` face 8000 (`8000`), `AST_DB9_05` face
     8000+overmark (`8500`). Across `with_ticks` cars, median
     `TorqueCurveMaxRPM / dial_max` is 1.000 (FH1) and 1.045 (FM4). All 703
     non-stub cached cars resolve in the merged FM4/FH1 gamedbs (0 missing).
   - **Fuel (`idx 2`), Boost (`idx 3`) & Power (`idx 14`) — derived parked poses
     (confirmed-static; confirmed-runtime `vm1-20261216-171301` vs
     `vm1-20261216-171644` on `BMW_2002Turbo_73`, `BUI_RegalGNX_87`,
     `BMW_M5E39_03`, `BMW_M5_12`, `FOR_GT_05`, closes #504):**
     - **Fuel (`idx 2`, 479/703 non-stub roster cockpits: 91 ticked, 388 unticked):**
       `Data_Engine.GasTankSize` is loaded unmodified into `CEngine+0x760` /
       `CCarDynamics+0x8a4` in FM4 (`0x8289eff0 -> 0x82819f08 / 0x822c6f60`) and
       `CEngine+0x764` / `CCarDynamics+0x8a8` in FH1 (`0x82becbb8 -> 0x82d1d830`,
       `GetMaxFuel()`; 0/479 missing across merged gamedbs). `CEngine::Initialize` (`FM4 0x8281a650..0x8281a670`) sets
       `fuel_cur = fuel_init = (TuneGasTankFillMin + FuelLoad ×
       (TuneGasTankFillMax - TuneGasTankFillMin)) × fuel_max`, with default
       `FuelLoad = 1.0` (`FM4 0x8281fe38..0x8281fe54`) and `PhysicsSettings.ini`
       (both FM4 and FH1) `TuneGasTankFillMin = 0.3`, `TuneGasTankFillMax = 1.0`,
       so at spawn `fuel_cur = fuel_max = GasTankSize`. `SetAnalogGaugeInformation`
       (`FM4 0x823a45b0`, `FH1 0x82dd4d28`) calls
       `eval_ticks(fuel_ticks, fuel_max, 0.0, fuel_max)`:
       - All 388 unticked cars and 88/91 ticked cars (`0..20`, `0..1`,
         `MCL_F1_93` `[(0,0)]`, incl. `PAG_Huayra_12` and `BUG_VeyronSS_11`)
         evaluate to `param = 1.0` (Full).
       - The 3 FM4 cars with `0..300` fuel ticks (`BMW_M5E39_03` `GasTankSize=70.03`,
         `DOD_ChargerDaytona_69` `68.0`, `PON_FirebirdTransAm_69` `70.03`) evaluate
         verbatim under Forza's own `eval_ticks` to `param = 0.233 / 0.227 / 0.233`
         (quarter tank, pointing inside the fuel arc).
     - **Boost (`idx 3`, 60/703 non-stub cockpits: 36 ticked, 24 unticked; 60/60
       have stock forced induction):**
       `CCar::UpdatePresentation` (`FM4 0x82344c98..0x82344da0`, `FH1
       0x824d5e30..0x824d5f38`) subtracts `14.7 psi` (`FM4 0x82008db0` in
       `UpdatePresentation` / `0x820cf79c` in `GetMaxBoost`, `FH1 0x82006c74` in
       `UpdatePresentation` / `0x822368a4` in `GetMaxBoost`) from absolute intake
       pressure:
       - `minVal = vt[0x1a4]() - 14.7 = 0.0 - 14.7 = -14.7 psi` (`FM4 0x828b7588`,
         `FH1 0x82b72fe8`).
       - `maxVal = GetMaxBoost() - 14.7` (`FM4 0x822c7228`, `FH1 0x82d23568`):
         checks stock turbo (`List_UpgradeEngineTurbo{Single,Twin,Quad}.MaxScale`,
         `FM4 0x8289e6d0`, disabled if `|MaxScale - 1| < 0.001` at `0x8289ea44`)
         then stock supercharger (`List_UpgradeEngine{DSC,CSC}.RedlineRPMScale`,
         `FM4 0x8289eae0`), converts `raw_abs = ((scale - 1) × 2 + 1) × 14.7`
         (`FM4 0x8281a038..0x8281a0bc`, `FH1 0x82d269a8..0x82d26a14`), and applies
         the linear RPM torque drop-off (`TorqueDropOffRPM{0,1}`,
         `TorqueDropOffScale{0,1}`) at `w_mid = 0.5 × (RedlineRPM + TorqueCurveMaxRPM)
         × (π/30)`.
       - `val = boost_cur`: at idle (`throttle = 0.0`), both `CTurbo::Update`
         (`FM4 0x82305d08 -> 0x82305eb8`, `FH1 0x82d2b920 -> 0x82d2bad4`, blow-off
         valve open) and `CSupercharger::Update` (`FM4 0x82305c78`, reading
         `3.675` loaded at `FM4 0x8281a004` / `FH1 0x82d26974` and stored via
         `stfs` to `CEngine+0x73c` at `FM4 0x8281a094` and `CEngine+0x740` at
         `FH1 0x82d26a04`) drive absolute intake pressure to **`3.675 psi`**
         (0.25 atm -> **`-11.025 psi`** gauge; confirmed NA cars pass `0.0` at
         `FM4 0x82344ccc` / `FH1 0x824d5e64`, while missing engine DB rows return
         `None` so callers never guess NA or full fuel).
         Turn 10's own `CarAttribs.xml` vacuum+boost ticks confirm `-11.0 psi` as
         the exact idle mark (`fh1/BMW_2002Turbo_73` `(0.19, -11.0)`,
         `fm4/SAA_99Turbo_78` `(0.115, -11.0)`, `fm4/VOL_242Turbo_83` `(0.16, -11.0)`,
         `fm4/TOY_CelicaST185_90` `(0.0, -11.0)`). On boost-only ticked dials
         (`FER_F40_87`, `FOR_FocusRS_09`, ...), `eval_ticks` clamps `-11.025` to
         `param = 0.0`; on vacuum+boost ticked dials (`BMW_2002Turbo_73` `0.189`,
         `FOR_GT_05` `0.124`, `BUI_RegalGNX_87` `0.123`) and unticked dials
         (`KOE_CCXR_09`, `AUD_2_SportQuattro_86`, `GMC_Typhoon_93`, ...), it lands
         directly on Forza's idle vacuum reading (`param = -0.0025..0.1887`,
         median `0.0977`).
     - **Power (`idx 14`, 4/703 non-stub cockpits, all ticked: `fh1/BUG_VeyronSS_11`,
       `fh1/SSC_UltimateAero_10`, `fm4/BUG_Veyron_09`, `fm4/TES_RoadsterS_11`):**
       At idle zero load (`power_cur = 0.0 HP`), all 4 cars include `(0.0, 0.0)` in
       `CarAttribs.xml` and evaluate to `param = 0.0`.
     - **Needle pose application (`parked_needle`):** Rotates `_min` (`g.rest`)
       linearly by `g.sweep_deg × param` about `(g.pivot, g.normal)`, matching
       `FM4 0x8236ff50` / `FH1 0x8245a870` (falling back to nearest authored pose
       only for non-rotating gauges where `g is None`: `fm4/NIS_510_70` horizontal
       sliding fuel ribbon -> `fuel_max`, and `fh1/LAM_ReventonRoadster_09` origin
       dummy box). Also fixes `fit_gauge` on `fm4/EAG_Talon_98` `boost` (header
       `MaxRotation = 0`, `mid` pose vertex order reversed relative to `min`/`max`:
       13.2 mm vs 0.0003 mm point error -> comparing unordered cloud registration
       error between `min->mid`/`mid->max` (`15.6 mm`) and `min->max` (`0.002 mm`)
       with zero thresholds recovers the true `-88.55°` CCW sweep, 0/543 `>5 mm`
       mismatches across the 721-car roster; the only other effective gauge
       changed by `_reordered_mid_fit` is `fm4/PON_G8GXP_09` `fuel`, by
       `0.000111°` / `0.00153 mm` max vertex displacement).
     - **Roster & vanilla DSF check (721 cached cars, 703 non-stub cockpits):**
       Only `tach` (535), `speed` (531), `fuel` (479), `boost` (60), and `power`
       (4) exist as animated needle sections (`oil`/`water`/`temp`/`volt` are
       baked static into Forza's `interior`, 0 animated sections; vanilla DSF
       kind-1 interiors likewise drive only UPVH gauge ids `1`/`2` — 144 speed,
       126 tach, 0 other IDs across 147 non-trailer interiors — and bake static
       3D operating needles into the cabin, e.g. vanilla `142` Sport Quattro and
       `229` Skyline GT-R). Replacing `PARK_MID` moves **519 undriven needles
       across 480 unique cars** (`fuel`: 477/479, actual `mid`-mesh angular delta
       median `42.6°`, max `149.5°` on `FOR_1_Fusion_11`; `boost`: 42/60, median
       `11.4°`, max `51.8°` on `BMW_2002Turbo_73`; `power`: 0/4; 0 out-of-range
       params).
3. **Needle animation & carbin header `Gauges` table (`FM4 0x8236fed8 -> 0x8236ff50`,
   `FH1 0x8245a7f8 -> 0x8245a870`):** Forza never interpolates `_mid` or `_max`
   meshes at runtime. Instead, the carbin header carries a 15-entry `Gauges`
   table parsed by `FM4 0x82880a68 -> 0x8286fb20 -> 0x8286e218` (offset `0x270`
   in FM4 section-version 2) and `FH1 0x82c58580 -> 0x82c55da0` (offset `0x274`
   in FH1 section-version 3), in slot order `speed, tach, fuel, boost, oiltemp,
   oilpressure, watertemp, volt, gaugea..gaugef, power`. Each entry is 36 bytes
   BE: `GaugePivot` (4×f32), `GaugeAxis` (4×f32), `MaxRotation` (f32 radians).
   At runtime, `0x8236ff50` / `0x8245a870` rotates `_min` strictly linearly by
   `angle = MaxRotation × param` (`fmuls f1, f1, f2` at `FM4 0x8236ff70`,
   `FH1 0x8245a890`) about `GaugeAxis` through `GaugePivot`.
   - All 576/576 cached cockpit carbins pass sanity checks on all 15 header
     entries; 1,062/1,064 speed/tach needles have valid non-sentinel entries
     (only the AI showcase stub `fh1/PEU_ShowCase205T16_84` has sentinel
     `-1.0°` / `-0.06°`, falling back to `fit_gauge`).
   - Reading `GaugePivot` and `MaxRotation` directly fixes 69 speed/tach sweeps
     that differed by >2° under pose-matching `fit_gauge` due to mismatched
     triangle ordering or >180° pose steps (e.g. `fm4/LR_RangeRover_08` tach
     `-48.9° -> +272.6°`, `fm4/NIS_R390_98` tach `-56.7° -> +254.8°`,
     `fh1/MER_SL65AMG_09` speed `+68.7° -> +248.7°`, `fm4/ALF_GTA_65`
     `+95.8°/+87.0° -> +272.1°/+262.7°`, `fm4/DOD_ChargerSRT8_06` speed
     `+49.5° -> +223.6°`, `fm4/LIN_Continental_62` speed `+64.2° -> +108.5°`).
   - Across tilted dials (`|ax| >= 0.05`, N=52), `(-ax, -ay, az)` matches the
     mesh-pose dial plane normal with median dot `1.0000` (and all 13 CCW dials
     match sign and magnitude to 0.03°); on ~12 older FM2 cars (`EAG_Talon_98`,
     `BMW_E46M3_05`, `MER_CLK55AMG_03`, ...) whose header left `GaugeAxis` at
     default `(0, 0, -1)` on a tilted cluster, using the poses' dial-plane
     normal keeps the needle flush on the face (0.7–1.7 mm vs 15–20 mm lift).
4. **Needle colour & digital-dash needles:**
   - Across all 3,033 LOD-0 needle subsections on the cached roster, 0 have
     `family is None`; the only 5 cockpits missing `interior_lod0.xds` are FH1
     traffic stubs already dropped by `is_stub()`. The old `(200, 200, 200, 255)`
     grey fallback never fired on any real car and is removed.
   - In `CDigitalGauge` (`FM4 0x824f4904`), Forza reads `LONG_MAX_SPEED`
     (`SPEED_MAX`) from the Anark scene with no `200.0` fallback; all 8/8
     turning speed needles in the roster define `SPEED_MAX > 0`. Across all 12
     digital-dash needles, 10/12 are linear (`<= 1.4°` residual) and the 2
     non-linear ones (`LEX_LFA_10` tach, `DOD_ShelbyOmniGLHS_86` speed) fit
     unweighted OLS over the full `[0..top]` range (matching `calibrate_gauge`,
     cutting LFA's 0-rpm / idle error from 39.2° / 21.0° to 16.8° / 3.7°).

### Calibration and converter rules

`cockpit.gauge_ticks` parses `CarAttribs.xml` `<Gauges>` `(Param, Value)` ticks
(speed m/s, tach rpm). `carbin.read_header_gauges` reads Forza's `GaugePivot`,
`GaugeAxis`, and `MaxRotation` from the cockpit carbin header (falling back to
`fit_gauge` only when the header entry is a sentinel or absent).
`calibrate_gauge` fits `angle = a + b × value` over the tick table:

- `sweep = round(|b| × 80)` (speed) or `round(|b| × 5000)` (tach); `b < 0` flips
  dial normal.
- Min needle mesh is rotated by `a` about its pivot to sit on 0.
- VO3D `p605` = last speed mark in mph (`p606 = 0`).
- When `CarAttribs.xml` has `NumTicks == 0` (240 needles across 703 non-stub
  disc+DLC cockpits; 229 in the earlier 570-car disc build), `calibrate_gauge`
  uses Forza's linear `0..GetMaxSpeed()` (mph) / `0..GetMaxRPM()` (rpm) from
  `gamedb.slt` (`forza_dial_limits`); single-tick tables use
  `[(0.0, 0.0), *ticks, (1.0, maxVal)]`.
- Non-linear dials are linearly approximated (unweighted OLS over the full
  scale, for both analog tick tables and digital-dash needles).
- Non-speed/tach needles stay static, rotated from `_min` by
  `MaxRotation × parked_gauge_param(...)` (`parked_needle`, #504).
- Verification: `uv run dsff cockpit gauges <archive> --id N --png out.png --at 0,0 --at 60,4000`
  renders exact engine rotations; confirmed-runtime across test fleet.

| Car | Speedometer (deg / 80 mph, host) | Tachometer (deg / 5000 rpm, host) | `p605` |
| --- | ---: | ---: | ---: |
| `NIS_370Z_10` (host 227) | 101 (100) | 128 (127) | 180 |
| `BMW_M5_12` (host 147) | 92 (88) | 146 (137) | 205 |
| `NIS_SkylineGTR_93` (host 229) | 170 (102) | 120 (130) | 113 |

### Needles past the dial's end: DSF Enhanced's FOV scalar (#547, confirmed-static)

When DSF Enhanced `[Ultrawide] FOVScaling=1` runs (e.g. 3440×1440), it patches
the shared degrees-to-radians global `DAT_00DD9A80` (RVA `0x009D9A80` + base
`0x400000` = `0xDD9A80`) from `0.017453` to `0.023453` (1.344×). Because
`FUN_008A2610` multiplies `sweep × DAT_00DD9A80 × input`, every needle (vanilla
and port) overshoots by 1.344× (matching RX-7 '90 shots: 236°/251°/237° ->
318°/337°/318° vs ~310°/~330°/~310°). Workaround: `FOVScaling=0`; fix belongs
in DSF Enhanced.

Without that patch, vanilla tachs stop on/before their last mark at `p42` (except
Sport Quattro 142: 258° vs 240°); on ports (469 cars), all 446 speedometers stop
at `p605`, while 26 of 459 clockwise tachs exceed max pose at `p42` (19 fallback
#504, 7 with `p42` above max tick, up to +42° on Q7).

### Static needles regression and one-gauge hosts (#62, #234, #266)

- **Decal UV1 overwrite fix:** `damage.DamagePlan.interior_uv1` previously
  overwrote stride-20 needle semantic 8 because it matched "semantic 8 = 4
  halves", destroying gauge ids. Fixed by skipping VDCL name hash `0x75FAD367`
  (`DASHBOARD_INSTRUMENT`); `cockpit.needle_gauge_ids` validates ids at build.
- **One-gauge hosts & needle VDCL mismatch (#62, confirmed-static/runtime):**
  Of 150 vanilla hierarchies, 125 have both gauge records (leaves under cluster
  role 185: speed = role 0, tach = role 187), 19 speed-only (146, 149, 153, 156,
  178, 187, 191, 198, 200, 202, 230, 231, 249, 257, 259, 271, 272, 287, 302), 1
  tach-only (225 MP4-12C), and 5 none (123, 131, 250, 289, 293). Additionally,
  hosts 119, 146 and 208 have a second stride-20 VDCL without
  `DashboardInstrument` after the needles' buffer, which `rebuild_drsp` picked
  when taking the last buffer of the stride.
  - *Fixes:* (1) `cockpit.add_gauge_records` inserts a missing speed/tach record
    and table entry and recomputes tree/hinge-pop fields (`damage._tree_fields`:
    `+0x0C` bit 0, `+0x16`/`+0x18`, fixing double hinge-pop on hinged clusters
    146/230/249, #266); (2) `rebuild_drsp` matches VDCL by host buffer material;
    (3) `drop_unturned` drops needles on hosts with zero gauge records (250).
  - *Survey:* 12/573 cars with unturned needles -> 0 (449 -> 461 with both
    turning); confirmed-runtime.

| Host issue | Affected cars (12) |
| --- | --- |
| Host 249 (speed record only) | C1 (323), Ka (404), 107 (605), Agila (698): tach |
| Host 230 (speed record only) | 442 (595): tach |
| Host 225 (tach record only) | F40 (373), Venom GT (420), Ultimate Aero (662): speed |
| Host 146 (wrong VDCL + speed only) | Camaro SS 69 (294), Z28 69 (295), Z28 70 (296): both |
| Host 119 (wrong VDCL) | S5 (96): both |
- **Digital dials excluded from `needle_check` (#234):** Digital dial vertices
  share `DashboardInstrument` (ids 1/2/3/5/6, stride 16 on hosts 250/293)
  without needing gauge records. `needle_check` / `needle_survey` now inspect
  only the needle material (`dials_material`), clearing false lint failures on
  Spark (318) and Volt (319).

## Gauges under the cowl

- The old wheel-centred eye raise hid more than 5% of the needle sweep
  under the cowl on 70 of 573 cars. Using Forza's `PartId=9` anchor
  removed the need for `camera_eye` and `GaugeSight` (#503).
- **Mismatched needle pose welding:** When one pose (min/mid/max) has different
  triangle counts (Cooper S 2003, Evo IX MR, Insignia VXR), the matched pair
  gives pivot/normal and `_turn_onto` fits the unmatched step's rotation.
## Digital clusters

Forza's `digital_gauge` subsections carry a planar 0..1 UV0 with two UV
transforms (`uv_transform`):

- **First transform (`uv_transform[0:4]`):** Display's window into the Anark
  dash scene's 1280×720 render target (`digitalGaugeSampler`).
- **Second transform (uv1 slot):** Over 22 test cars, one of three things:

| Kind | Examples | Median anisotropy | UV units / m |
| --- | --- | ---: | ---: |
| Baked display picture | S2000, Challenger, 500 Abarth, Civic R, LFA, 370Z | 1.00–1.40 | 2.9–4.6 |
| One-texel swatch | Silvia, WRX, IS F, 300C, Golf R, Jeep, Veyron, Agera, Huayra, GT-R, TT RS, M5, Focus | any | 0–0.13 |
| Stretched strip | S65 (36.7), Range Rover (320), SVT Raptor (29.9) | 17–320 | — |

**Fallback for displays without a live scene (`cockpit.display_face`,
`with_display_faces`, PR #11):** Any `digital_gauge` subsection whose second
transform has median anisotropy <= `FACE_MAX_ANISOTROPY` (2) and density >=
`FACE_MIN_DENSITY` (1 UV/m) becomes `digital_gauge_face`, textured from
`interior_LOD0` with that transform first (confirmed-runtime on S2000, LFA,
370Z). Where a dash scene exists, live "Digital displays" below replaces the
static face.

## Digital displays

Issue #63. Drives Forza's `digital_gauge` clusters live using DSF's native
digital-dashboard shader path (`convert/digital_dash.py`, `formats/anark.py`,
`convert/dash_scene.py`).

### What Forza draws (confirmed-static)

Every car with a `digital_gauge` has `DigitalGauge/Dash_<car>.bsg/.fbf/.bgf`
("FGBkranA" = "AnarkBGF" reversed — an Anark Gameface 1280×720 orthographic UI
scene). Uses per-car `.xds`, `Media/cars/Shared.zip` `dashboards/`, and vector
fonts `dg1..dg5_vector_aa.dt` (`Media/UI/Fonts.zip`, `fontmap.xml`). UIContract
bindings: `TEXT_SPEED`, `TEXT_GEAR`, `TEXT_TACH`; `METER_TACH`/`METER_SPEED`/
`METER_FUEL` (PROGRESS slide Bezier tracks); `COCKPIT_LIGHT` (ON/OFF slides);
`SHIFT_LIGHTS` (progress + FLASH). Scene carries `TACH_MAX` and a speed-unit
enum (see #601 below). All 376 scenes in the original FH1/FM4 survey decode
and render.

### What DSF can draw live (confirmed-static; confirmed-runtime)

14 vanilla interiors (Volt, LP670, Alfa 8C, Maserati GT, MP4-12C...) use
`*_Digital_Dials.matxml`. Vertex shader (`Dashboard_Functions.hlsl` line 215,
GPCH 153/163/181) adds `g_fDigiData[(id - 1) × 4 + comp]` to `v`, where
`(u, v, id, comp)` is semantic 8 `DashboardInstrument`.

`FUN_00891670` writes into the per-player gauge object (`+0x1C`), copied to the
snapshot and uploaded by `FUN_008A4660` as `g_fDigiData` (28 floats):

| `id`, `comp` | Value |
| --- | --- |
| `1, 0` | `rpm / p42 × 0.5` (clamped `[p40, p42]`) |
| `2, 0..3` | mph digits (units..thousands): `(digit + 1) × 23/256`, `0` = leading blank (clamped `[p606, p605]`) |
| `3..5` | Vanilla leaves these zero. The dash module supplies km/h, RPM digits, elapsed FLASH time and RPM (below). |
| `6, 0` | `gear / 7` (`0` = reverse; no neutral) |
| `7, 0` | `0.5` when gear != reverse |

**Engine constraints (confirmed-runtime):** No alpha test (transparent texels
draw black); requires the Volt's stride-16 VDCL (`s0` pos `4×i16`, `s8` `4×f16`,
no normal; stride-20 caused screen-filling triangles); uses `g_ObjectToWorld`
only (cannot follow steering-wheel skinning).

### Conversion (`digital_dash.build_plan`, `cockpit.digital_displays`)

Extracts `DigitalGauge/` and `dash_media/` into cache; projects onto every
off-wheel LOD-0 `digital_gauge` (`DisplayPatch` barycentric UV0 -> 3D) into one
512×512 DXT5 1-mip texture per car on a copy of the Volt's material
(`e012cc80f0aa8829`, stride-16 buffer in needle part, MODL flag 1):

1. **Artwork (`id 5.x`):** Rest scene at 2 px/RT-px with the speed, gear and
   RPM cells cleared. Some undriven fields still use placeholders (#513).
2. **Speed digits (`id 2` mph / `id 3` km/h):** Three slots (units/tens/hundreds
   laid out at `"888"`), each an opaque 11-cell column (`23/256` pitch, blank +
   `0..9`) composited over that slot's artwork. Sets `p605 = 255` when no speed
   needle exists.
3. **Gear (`id 6`):** 7-cell column (`1/7` pitch: `R, 1..6`).
4. **RPM bars** use the live Anark tracks below where supported. The fallback
   for mixed transforms and masks samples at `RPM_STEPS` (40) over
   `min(redline, TACH_MAX)`
   (up to 2 colour changes per pixel; sweeping needles ignored), filtered onto
   >= 1 mm cells (`PIECE_SIZE`, Gaussian blur sigma 0.4 cell), grouped into
   watertight zipper-triangulated row runs (`cell_runs`, `run_outline`, `zipper`)
   and convex-hull whole segments (`_segment_labels`, `bar_segments`) for shift
   lights/segmented bars, avoiding static detail (`static_detail`). Up to 16
   k-means (12-colour) sequence columns; `v = (0.5 + 0.5 / 512) - min(BAR_MAX, 0.5 × rpm / redline)`.
5. **Scene needles (`dash_needles`):** Turning needles in scenes (12 on 10 cars)
   become real `_Dials` needles (ids 1/2), rate fitted
   over the full `0..top` scale (matching `calibrate_gauge`).
6. **Layer geometry:** Coplanar, non-overlapping partition of `DisplayPatch`
   into artwork, live tracks, sampled bars and digit/gear strips (`lift = 0`,
   removing `PIECE_LIFT` / `DIGIT_LIFT` to eliminate world-space `float32`
   z-fighting, #195); needles remain lifted at `NEEDLE_LIFT = 2.5 mm`.

**Original fleet survey (573 cars):** 300 cars get live scene displays (speed digits 153
[36 km/h], gear 145, rpm pieces 91–93, scene needles 10); 225 have no
`digital_gauge`; 30 are wheel-only (moved by #147 below). Confirmed-runtime
(Panoz, S2000, LFA, Viper, Virage, RCZ, C63 AMG).

### Moving needle artwork (#1203)

**Confirmed-static.** The turning Anark subtree includes the hub, tapered
shaft and antialiased edge. The old conversion turned its principal-axis
bounds into a solid rectangle. The three FH4 `AnalogSpeed` needles used the
same one-colour contract with a polygonal outline (see
[FH4 digital gauges](fh4-digital-gauges.md), part 5C). Both lost all colour
variation before the kind-1 mesh was written. A larger hub made the whole
shaft wider on the 458, 458 Spider, FF and Aventador.

- `render_cropped` returns straight RGBA and half-open bounds relative to
  `view`. Keep every nonzero-alpha texel. Only recognition uses the PCA of
  alpha > 0.3. For each TL, TR, BR, BL edge point, divide by `SCALE`, add the
  view origin, rotate about the scene pivot by the fitted rest angle in
  y-up coordinates. Keep UV edges in that order. For FH4 unpremultiply
  the WPF sprite and map all four image edges through the authored
  stretch, scale, rotation origin, rest rotation and translation.
- **Rigid frame.** DSF turns a fixed mesh about one axis. A nonplanar
  display cannot follow the original per-fragment warp through that turn.
  The fixed point of the sweep is its pivot. All 12 Xbox pivots have a
  containing triangle. Use the same frontmost hit as `DisplayPatch.point`
  and require containment. Solve the two RT edge vectors of that triangle
  against its two 3D edge vectors. For each displacement from the pivot,
  keep the component of the mapped vector perpendicular to the existing
  DSF rotation axis, i.e. subtract `dot(v,n) n`. Anchor the plane at the
  original 3D pivot with the existing 2.5 mm lift. This preserves the
  pivot's local map in the sweep plane and a constant axial depth before
  1/4096 m vertex rounding.
  Interpolating four independently projected corners let the Omni speed
  sprite's empty lower-right corner pull the shaft up to 1.29 mm off
  its face. Projecting every boundary vertex independently also fails.
  The Aventador's tach has 23 boundary vertices outside the display at
  rest. The extrapolation at RT (639, 595) picks triangle 5 and puts the
  tip 24.60 mm from the continuation of pivot triangle 75. Extending the
  pivot frame avoids both discontinuities.
- `DashboardInstrument` semantic 8 carries `(u, v, gauge_id, 0)`.
  Changing the first two components and the rest mesh leaves
  `FUN_00891670` / `FUN_008A2610` above in charge of the sweep.
- **Why the mesh supplies coverage.** All 145 vanilla `_Dials` materials
  (including the Desanne donor) use GPCH 151/157/151/157. Their
  `g_hAlphaTestRefValue = 0.5` is misleading. In `tools/re/gpch.py dis 151`,
  pixel shader E57F1EA5 at 0x1c74, the preshader computes
  `c0.x = 1 - g_hAlphaTestRefValue`. PixelShader.hlsl:274 executes
  `mov_pp r0,c0.x`, `texkill r0` **before** `texld_pp r1,v0,s0`.
  The diffuse sample enters `mul_pp r2.xyz,r0,r1` as RGB only.
  `oC0.w` holds depth. GPCH 157 (37133069 at 0x1038) samples no
  texture in the depth pass. Thus transparent padding on a full quad
  occludes the face, as observed in VM1 20261227-045554. The 14
  `_Digital_Dials` use a different program (Volt disassembly below).
- **Lossy silhouette.** A unit texel of fractional coverage a loses a
  in mismatched area if omitted and 1 − a if drawn. The smaller error
  selects filled for a ≥ 1/2 (128..255 in RGBA8). This is a binary
  approximation for opaque geometry. Keep the complete RGBA for filtering.
  Merge identical consecutive mask rows, splitting each horizontal span
  at every adjacent endpoint before triangulation (`run_outline`, `zipper`).
  This preserves holes and shares quantised edges across forks. Each
  vertex gets its original texel-edge UV and the corresponding point on
  the mapped quad. No depth or preview shader changes are needed.
- Retarget only the host needle material's diffuse map to a separate
  kind-1 texture, preserving the host DDS flags. This keeps the source
  resolution and isolates the short mip chain from cabin trim. For the
  four-level decal mip chain a final-level bilinear neighbour spans eight
  base texels. Leave that margin transparent, sum RGB times alpha and
  alpha separately in 32-bit integers and divide once per box. Extend
  weighted RGB into zero-alpha bilinear neighbours and use each touched
  block's weighted mean for any remaining empty texels. Store only the
  opaque BC1 RGB blocks after filtering. These are the same colour blocks
  as BC3 at half the payload size. The endpoints
  (`dds._colour_blocks_chunk`) include all 16 texels regardless
  of alpha. With black padding even a pure red one-pixel shaft decodes
  to red 239 from the endpoint inset. With colour extension it stays
  255 across all four mips. Align rows and
  solid companion cells to a full BC1 block at the last level (32 base
  texels) so different colours never share endpoints.

**Scope.** The 721 Xbox reports contain 12 moving sprites on 10 cars.
Of 172 turning elements in 416 cached scenes (164 tach, 8 speed), 13
pass the existing aspect test. The Zonda R's tach element 28 is outside
its display (pivot x = 199, visible x = 349..934). The other 12 reach
`dash_needles`. Across 783 FH4 car archives, 485 have a single XAML page,
50 bind `AnalogSpeed`, 22 have eligible single linear tracks and three have supported
needle islands, unchanged by using the image corners. Native 3D needles
have different semantics. Of 2,074 speed/tach subsections in 718 cached
cockpits, 2,064 have readable texture bounds. In 1,261 the entire bound
is below half alpha, 706 are opaque throughout at that threshold and 97
straddle it. None of the 97 is a simple quad (at most four triangles).
Applying sprite alpha to those meshes would erase real needles. Keep
their existing opaque colour and geometry, including when they share
`_Dials` with a sprite.

### Flicker, glare (#161, #171) and shimmer (#188)

- **Overlap & off-display clipping (#161/#171):** `coverage` masks pieces and
  the legacy bar cells. The partition clips digit/gear cells to the actual
  display triangles, eliminating off-face shift lights (Devon GTX: 53 cars -> 0)
  and splitting overlapping digit slots (`_shown_spans`: 65 cars -> 0).
- **Glare (#506).** Without `DDS_HEADER.dwCaps` bit 15 the engine
  sampled sRGB bytes as linear floats. This predicted 157 → 213.5 and
  108 → 187.4 against 205 and 181 measured on the Esperante. Setting
  `0x8000` replaced #161's fitted luminance correction.
- **Shimmer (#188, confirmed-runtime):** Sub-pixel bar rectangles (0.27 mm vs
  0.24 mm `1/4096 m` lattice) caused moiré and T-junctions. Filtering to >=1 mm
  watertight cells + convex-hull segments (91-car survey, real redlines):

| Metric | Before (#171) | After (#188) |
| --- | ---: | ---: |
| RPM pieces | 43,898 | 27,201 |
| Pieces thinner than 1 mm | 40,840 (83 cars) | 589 (22 cars; thin segments) |
| T-junctions | 74,041 (81 cars) | 9 (3 cars) |
| Overlapping pieces | 609 pairs (34 cars) | 0 |
| Simulated shimmer (50% / 90% redline) | 4.27 / 6.05 (S2000 7.13) | 3.33 / 3.15 (S2000 2.35) |
| Lit pixels omitted | 0 | 2.0% (sub-pixel lines) |

Confirmed-runtime on S2000 (107 mph frame-to-frame delta 5.78 -> 3.50), Devon
GTX and R8 LMS.

- **Transient hundreds digit & doubled gear check (#172, confirmed-static;
  confirmed-runtime — no defect on current `master`):**
  Static RE of `Driver.exe` 1.04 rules out any engine speed-source mismatch,
  digit-math rounding bug, temporal snapshot interpolation, or post-process
  frame-accumulation ghosting:
  - **Same speed source as HUD:** Both `FUN_00891670` case `1` (`0x008917C7`,
    digital speedometer) and the HUD speedometer (`0x006C5A80`, vtable
    `0x00E189F8`, `0x006C5AD3`) call the same `0x008D6A70` (`GetDisplayedSpeed`),
    which reads the cached rigid-body `|velocity|` (`0x008D5030` -> `0x008D4470`)
    and applies `0x008994F0` (`InflateSpeed`: identity for `v <= 22.0 m/s` =
    `49.2 mph`; `v * min(1.3, 1 + ((v - 22.0) * 0.00995)^1.7)` above). The
    digital dash never reads wheel angular velocity or a separate drivetrain
    speed. Lua `gameVehicle.speed = v` (`0x00650900`) scales forward row
    `matrix[2]` by `v` and writes the physics velocity and cache directly
    (`0x008D69D0 -> 0x008D49F0 -> 0x008DC1B0`).
  - **Exact digit & gear maths (`FUN_00891670`, `0x008917A1..0x008918E0`):**
    Clamps `|v| * 2.23704` (`DAT_00DE2EB4`) to `[p606, p605]` (`[0, 255]` on
    both `PAN_51_Esperante_05` and `ACU_66_ARX01b_08`), then loops `esi = 3..0`
    computing `digit = fmod((int)(mph / 10^esi), 10.0)` (`0x00891590`,
    `0x00C28630` `_ftol2_sse` truncating toward zero, `0x00C28F2A` `_CIfmod`)
    multiplied by `DAT_00E39EDC` (`23/256`), setting `offset_add = 23/256` only
    after the first nonzero digit. For every `0 <= mph < 100.0f`, both
    `int(mph / 1000)` and `int(mph / 100)` are `0`, so `g_fDigiData[1][2]`
    (hundreds) is strictly `0.0f` (blank cell 0). Case `5` (`0x00891896`, gear)
    converts integer `[drivetrain + 0x98]` (`0x008AD620`) via `cvtsi2ss` ×
    `DAT_00DDEABC` (`1/7`).
  - **Verbatim upload & shaders:** `FUN_0087A8E0` (`0x0087AA49..0x0087AA86`)
    copies all 28 `g_fDigiData` floats verbatim (`rep movsd`) into render
    snapshot `+0x110`, and `FUN_008A4660` (`0x008A48BC`) / `FUN_008A4970`
    (`0x008A4BBB`) upload `+0x110` directly to `g_fDigiData` (`0x00F40104`,
    hash `0xFFD93511`) with no temporal interpolation. `GPCH 163` (Volt),
    `FORZA_Dashboard.fxb`, and `FORZA_Dashboard2K.fxb` all compute
    `a0.x = floor((id - 1) * 4 + comp)` and add `g_fDigiData[a0.x]` directly
    to `v`. In every converted single-mip (`mipMapCount = 1`) DXT5 strip,
    cell 0 (blank) and cell 2 (`1`) are separated by cell 1 (`0`, 46 texels at
    512 / 184 texels at 2K), with `CELL_MARGIN = 2` repeated edges and 4×4
    cell-clamped quadrature in `FORZA_Dashboard2K`, so UV/bilinear filtering
    cannot leak `1` into a blank cell. `media/SfxMisc.fchunk`
    `PixelMotionblur/PPPixelShader.hlsl` (`ps DFC4F775`) is a plain 1-tap
    `texld` + HDR clamp with no temporal frame-accumulation ghosting.
  - **Confirmed-runtime.** The Panoz, ARX-01b and vanilla controls 225
    and 250 showed no stray hundreds digit or doubled gear in
    `vm2-20261221-082202`, `vm1-20261221-083852` and `vm1-20261221-084133`.
    In the latter two runs, all 2,072 and 1,838 telemetry frames had
    `d[6] = 0` below 100 mph. At the 100 mph hold (107.982 displayed)
    `d[6]` reached 2 × 23/256. The 39/40 mph discrepancy also occurs on
    vanilla cars because the dash and HUD truncate with different
    conversion factors (2.23704 and 2.23694).

- **World-space `float32` z-fighting (#195, confirmed-static; confirmed-runtime):**
  Disassembly of `Chevrolet_Volt_2011_Digital_Dials` (`gpus_volt_colour.bin`
  `vs_3_0` `@0x1f34`, `Dashboard_Functions.hlsl` lines 205 & 220; `ps_3_0`
  `@0x19e8`) and `Driver.exe` 1.04 (`0x005aba02..0x005abbba`, `0x008a5c90`)
  shows the digital-dials vertex shader does not use `g_ObjectToScreen`; it
  transforms vertices in two `float32` passes through raw San Francisco world
  coordinates (`r0 = mul(v0/4096, g_ObjectToWorld)`, then
  `o0 = mul(r0, s_WorldToScreen)`). At San Francisco world coordinates
  (`|W| = 1835..4000 m`), catastrophic cancellation in `dp4(r0, s_WorldToScreen[2..3])`
  adds `0.67..2.9 mm` of per-vertex `float32` depth jitter at any non-zero yaw
  or pitch, exceeding the `0.8 mm` `PIECE_LIFT` (`0.503 mm` min eye-Z separation
  after `i16` quantization on `HON_S2000_03`). Colour-coding `id=5` dark artwork
  neon cyan in five VM runs (164 cockpit frames) proved 100% of interior specks
  were `id=5` winning the depth test over `id=1` (persisting with single-sided
  and welded-index meshes, disappearing at `2.4 mm`). Because `Volt ps_3_0` is
  opaque (`texkill(1 - 0.5)` is a no-op), `build_plan()` now partitions each
  `DisplayPatch` coplanar on Forza's exact surface (`lift = 0`) into mutually
  disjoint `SPEED`/`KMH`/`GEAR`, `RPM`, and `STATIC` convex polygons with
  T-junction insertion, deduplicated single-sided vertices (`VANILLA_MATERIAL`
  `rs_cullmode = 1`, `RS_CULL_CCW`), and frontmost triangle selection in
  `DisplayPatch.point()`. Stacked duplicate sub-sheets whose entire UV0 is
  covered by a larger sheet on the same display (`HON_S2000_03` `+2.09 mm`
  masked glass overlays; `LEX_LFA_10` rear ring `4.69 mm` behind its front oval)
  are dropped so opaque DSF copies cannot parallax-occlude the base screen.
  Confirmed-runtime on `HON_S2000_03` (`vm1-20261218-141425` before: 21 interior
  dark specks across 32 cockpit frames -> `vm1-20261218-141639` after &
  `vm1-20261218-141851` neon-cyan diagnostic: 0 interior Z-fighting specks and
  0 cracks; interior VEHC shrank `2,592,768 -> 2,560,000` bytes).

### Derived display rules (#506, confirmed-static; confirmed-runtime)

Static RE of `Driver.exe` 1.04, Forza FM4/FH1 XEX (`out/re3b`), 28 directly
loadable `.dt` vector fonts (30 cached `.dt` files including 2 comparison
fixtures), and all 415 cached `.bgf` dash scenes replaced seven fitted/guessed
rules in `digital_dash.py` and `dash_scene.py`:

1. **sRGB sampler flag (`DDS_CAPS_SRGB = 0x8000`):** `Driver.exe`
   `parse_dds_header` (`0xbc017e`) reads `DDS_HEADER.dwCaps & 0x8000` (offset
   `0x6C`, bit 15) -> `desc.is_srgb` (`+0x24`) -> `CreateTexture` (`0xbb0c71`)
   -> `SetPixelTexture` (`0xbb0886`) -> `SamplerStateCache::Flush` (`0xbc3b3c`,
   `D3DSAMP_SRGBTEXTURE = 0x0B`). All **14/14** vanilla `*_Digital_Dials`
   textures set bit 15 (`0x409008` or `0x009000`). Setting `dwCaps |= 0x8000`
   in `dxt5_dds()` causes GPCH 163 (`paint.screen` at `la = LA_REF = 0.2`) to
   map sRGB texels nearly 1:1 (`48 -> 41.2`, `108 -> 97.1`, `128 -> 120.4`,
   `157 -> 165.4`, `224 -> 222.1`, `255 -> 231.8`), removing
   `DISPLAY_MEAN_LUMINANCE` (48) and `DISPLAY_PEAK_LUMINANCE` (160) (which
   previously dimmed 305/415 scenes, down to `0.210×` on `fh1/SUB_WRXSTi_11`).
2. **BGF property type (`Dash.number()`):** FM4 loader (`0x82aa6df4..0x82aa6e1c`)
   and FH1 (`0x82f2683c..0x82f26864`) move file bits 27–29 into runtime bits 2–4,
   and both games' numeric getters mask `0x1c` (`kind = (top >> 3) & 7`): `1` =
   signed `int32` (`GetLong_inner` `0x82354f70`, masked tag `4`), `3` = `float32`
   (`GetFloat_inner` `0x822e4568`, masked tag `12`); non-numeric/non-finite
   values return `0.0`. Verified across all 415/415 cached scenes (0 mismatches
   across 2,905 numeric fields).
3. **Shift lights (`SHIFT_LIGHTS_REDLINE_FRAC = 0.9`):** FM4
   `CDigitalGauge::Update` (`0x82369a38..0x82369a88`, `0.9` double at
   `0x820323a8`) + `CShiftLights::SetProgress` (`0x826373c8`) and FH1
   (`0x826ae994..0x826ae9e0`, `0.9` at `0x82043938`, `0x827d82b0`):
   `frac = rpm / (0.9 * redline)`; `> 1.0` plays the looping `FLASH` slide over
   wall-clock time, `<= 1.0` scrubs `PROGRESS` at `frac`. Affects 119/415
   scenes (all 119 carry both slides). The live path evaluates both slides in
   the native shader. The offline scene takes elapsed milliseconds and loops
   at the same slide duration.
4. **Vector font concave curves (`_glyph_triangles`, `_rasterize_curves_batch`):**
   FM4 Xenos VS `0x82216220` computes `pos.x = abs(x)` and
   `sign = (x > 0) - (x < 0)`. Both PS variants evaluate signed `u^2 - v`:
   `0x822166c8` computes antialiased coverage and `0x82215f00` executes
   `kill_gt c255.x, r0.x`. Previously `_glyph_right()` dropped all `x < 0`
   triangles, omitting concave inner counters across **172/415** scenes using
   `dg1`/`dg3` (**174/415** including other fonts with genuine varying-`u`
   concave triangles; 409/415 reference fonts with retained `x < 0` triangles,
   though `dg2`/`dg4`/`dg5` digits yield zero negative-curve coverage).
   `_glyph_triangles()` now uses `abs(x)` and tags `kind = 0` (solid), `+1`
   (convex `u^2 - v <= 0`), and `-1` (concave `u^2 - v >= 0`, dropping
   pure-exterior AA fins where all 3 vertices satisfy `v - u^2 >= 0`), and
   `_rasterize_curves_batch()` approximates exact shader execution via 4×4
   supersampled coverage of `(u^2 - v) * sign <= 0`.
5. **Vector font metrics (`_text_geometry`):** FM4 `VFont` vtable `0x820058dc`,
   `ComputeAlignOffset` (`0x8234c7d0..0x8234c980`), `VFont::DrawGlyph`
   (`0x82339e90`), and `Font::MeasureChar` (`0x823555bc..0x82355820`):
   `header[0]` = space width/em (`vt[+0x20]`), `header[1]` = nominal em height
   `14.0` (`vt[+0x1c/+0x4c]`; missing-glyph advance `10.0 / header[1]`, `10.0`
   at `0x82000e9c`), `header[9]` = `hhea_ascender` (`vt[+0x3c]`), `header[10]`
   = `hhea_descender` (`vt[+0x40]`), `header[12]` = `units_per_em` (`vt[+0x48]`).
   Y-up Anark baseline: `valign 0: -asc`, `1: -0.5 * (asc + desc)`, `2: -desc`
   (agrees to `0.000` on FH1 `dg2`/`dg4`/`dg5`/`d`/`e` while fixing FM4 `dg2`
   `+0.074`, `dg4` `-0.125`, `dg5` `-0.113`, `sym` `-0.414`; shifts 254/415
   scenes by >1% em).
6. **RPM bar UV bounds (`BAR_LIT_FROM = 0.5`, `BAR_MAX = 0.5 - 0.5 / 512`):**
   `BAR_LIT_FROM = 0.5` puts the rest/lit transition at `y = 256` on `H = 512`,
   an exact DXT5 4×4 block boundary (no cross-block colour bleed). With
   `lit_v = 0.5 + 0.5 / H` and `BAR_MAX = 0.5 - 0.5 / H`, `v >= 1.0 / H` at
   rest and `v + 0.5 >= (256 + 1.0) / H` at redline, surviving `f16` UV
   quantization and bilinear wrap (166/415 scenes).
7. **Needle vs cover/fan separation (`NEEDLE_ASPECT = 4.0`):** Roster-wide
   physical criterion over all 172 turning elements in 415 cached dash scenes:
   all **13/13** plain needles have aspect `>= 4.91` (`4.91..37.39`), while all
   **159/159** rotating covers, masks, and fans (including `VIP_Viper_13`'s
   combined needle+fan at `2.98` and 30+ race MFDs at `3.18`) have aspect
   `<= 3.18`.

**Confirmed-runtime (VM 2, `vm2-20261216-085934` before vs `vm2-20261216-090301`
after; `-HoldMph '65,120'` on `MAS_GranTurismoS_10`, `HON_S2000_03`,
`VIP_Viper_13`, `FER_599XX_10`, `PAN_51_Esperante_05`):** With `dwCaps |= 0x8000`
and no luminance dimming, `PAN_51_Esperante_05`'s pale turquoise LCD renders
cleanly with high-contrast black digits and no #161 glare (median face RGB
`(65, 130, 115)` -> `(61, 150, 112)`), `HON_S2000_03` / `FER_599XX_10` /
`MAS_GranTurismoS_10` / `VIP_Viper_13` lose the washed-out grey linear-read
background lift and match their surrounding bezels, and `dg1`/`dg3` curved
digits (`MAS_GranTurismoS_10` gear `5`, `FER_599XX_10` `65 4.0 67 75`) recover
their full concave inner contours. Offline `render_compare diff` (`out/rc/digital-dash-506`)
confirms zero non-display changes across all 5 digital-dash cars and zero byte
changes on analog control `FOR_MustangBOSS429_70`.

### Speed-unit contract (#601, confirmed-static)

`LIST_SPEED_UNIT` hashes to `0x447e03` in both games (FH1 string
`0x82042c28`, FM4 `0x82031888`). FH1 `0x826a5f10..54` reads the integer
enum, maps 0 to unit 0x15 and 1 to 0x16, and stores it at gauge +0x1a4.
The speed needle uses it at `0x826addac` and the text formatter at
`0x826a6574..7c`. Conversion at `0x8255eb90` uses the double at
`0x834870e8 + 24 * unit + 8`. Initializer `0x82ca81a0..8248` copies
2.23690009 from `0x82230428` and 3.59999990 from `0x82230420`. Those
convert m/s to mph and km/h. Keep DSF's existing international-mile
conversion for the resulting speedometer and digits.

FM4 `0x824f494c..4990` maps 0 and 1 to units 0x14 and 0x15 at +0x19c.
`0x8237a250` reads `0x82e028f0 + 24 * unit + 8`. Initializer
`0x829a38d0..3998` copies the doubles 2.23690009 and 3.59999990 from
`0x8215c070` and `0x8215c068` to +0x1e8 and +0x200, respectively.

All 415 cached scenes supply the integer field (306 mph, 109 km/h).
The previous label search disagrees in 65 scenes, including 22 with
a bound speed text or meter. It remains a fallback only for a missing or
invalid field. The FH1 Mercedes S65 AMG has enum 1 and a 360 km/h scale.
The same port changes from 51 to 82 degrees per 80 mph and from a p605
limit of 360 to 223.7 mph. The CL65 and Range Rover have enum 0.

### RPM text (#506, confirmed-static)

FH1 binds TEXT_TACH (0x1bb29c) at `0x826a5bc0` (+0x1d1 flag, +0x1d4
target) and LIST_TACH_UNIT (0xb664b0) at `0x826a6058..606c` (+0x1e0).
`0x826a6678..66b4` selects minimum one digit in r6 and precision in r7
(three decimals for unit 1, zero otherwise). `0x82cadfe8` calls
`0x82cad210`, which stores them at +0x1c and +0x20.
`0x826ae164..e1b4` scales RPM by 0.001 (0x82000c50) only for unit 1,
then calls `0x82cae140` → `0x82cae2e0` → `0x82cab650`. At zero precision
`0x82cab688..b690` adds ±0.5 (doubles at 0x82000e80 and 0x82000f08)
and truncates with fctiwz before integer formatting at `0x82cab4b0`.

FM4 binds the text at `0x824f4620..4638` (+0x1c9 and +0x1cc) and the
unit at `0x824f4a94..4aa8` (+0x1d8). `0x824f5198..51d4` passes the
same digit count and precision to `0x829a9c58` → `0x829a91e0`.
`0x823690a0..90e0` scales only unit 1 (0x82000f7c) before calling
`0x822d08e0` → `0x822d0a80` → `0x822cfd98`. The same fadd/fctiwz
pair at `0x822cfdd0..fdd8` uses doubles at 0x82046278 and 0x82001358,
then `0x822cff20` emits the digits. Positive half RPM rounds up.

All 47 bindings use typed integer zero (0x8e) and one common advance
for the ten digits. Of these, 46 align right (halign 2). All 44 emitted
strips are in that group (`out/align.log`). Five is the DSF strip
capacity. With tabular advances and right alignment, blank leading cells
leave the other glyphs in their source positions. Guard both properties
and the unit before emitting. The centred Audi #3 R18 TDI, Audi #2 R15
without a redline and McLaren #59 without a usable viewport had no strips.

### Undriven digital-dash readouts (#506, confirmed-static)

Disassembly of `CDigitalGauge::CDigitalGauge`, `CDigitalGauge::Init` and
`CDigitalGauge::Update` in both retail XEXes (`FM4 0x824ed214`, `0x824f494c..55b0`,
`0x82369100..9ca8`; `FH1 0x8269fa90`, `0x826a60d8..68c0`, `0x826ae39c..e994`)
plus the unit table (`FM4 0x829a36a8`, `FH1 0x82ca81a0`) and number formatter
(`FM4 0x829a9c58`/`0x822d08e0`/`0x822cfd98`/`0x822cff20`, `FH1 0x82cadfe8`/`0x82cae140`)
replaces the fitted placeholders in `dash_scene.Dash.apply_state`:

- **Water temp, oil temp and oil pressure bars (`METER_WATER_TEMP` 24 scenes,
  `METER_OIL_TEMP` 17, `METER_OIL_PRESSURE` 12):** Neither game simulates these
  bars. `Init` sets each range to `[0.0, 1.0]` and writes `0.45 + (rand() / 32767) * 0.15`
  once (`FM4 0x824f4e1c..4f44`, `FH1 0x826a63b4..64c8`), never updating them or
  reading `WATER_TEMP_MIN/MAX` or `OIL_TEMP_MIN/MAX`. Using the exact expected value
  `SIM_BAR_MIDPOINT = 0.525` also fixes 17/24 water-temp and 12/17 oil-temp Celsius
  scenes (e.g. `LAM_Reventon_08` `50..130 °C`) that the old `190 °F` placeholder
  pegged to 100% overheat.
- **Water temp, oil temp and oil pressure text (`TEXT_WATER_TEMP` 17,
  `TEXT_OIL_TEMP` 9, `TEXT_OIL_PRESSURE` 5):** All three contract strings are
  absent from both FM4 and FH1 XEXes. `CDigitalGauge` never binds or writes them,
  so leaving their `.fbf` text untouched matches Forza and restores the authored
  values (e.g. `LAM_SestoElemento_11` `'83.5'` / `'90.5'`, `NIS_GTR_12` `'90.0'`,
  `MAS_MC12Corsa_08` `'90'` / `'5'`, `AST_V12Zagato_12` `'129.5'`).
- **Fuel (`METER_FUEL` 81, `TEXT_FUEL` 34):** Spawn fuel fraction is `1.0`
  (`FuelLoad=1.0`, `TuneGasTankFillMax=1.0`, #504). `TEXT_FUEL` multiplies the
  fuel fraction by contract float `FLOAT_MAX_FUEL` (non-zero on 33/34 scenes:
  `10..99.9`; `0.0` on `MER_35_SLSAMG_11`) and formats to 1 decimal
  (`FM4 0x824f5268`/`0x8236937c`, `FH1 0x826a671c`/`0x826ae420`), e.g. `"15.0"`
  on `FER_599XX_10` instead of `"75"`.
- **External temperature (`TEXT_EXT_TEMP` 134):** `CDigitalGauge` reads the track's
  `EnvironmentTimeOfDay.Temperature` (`Id=0` = `72 °F` in both `fm4_gamedb.slt`
  and `fh1_gamedb.slt`, fallback `65 + rand*10 °F` at `FM4 0x824ed2e8..d348`,
  `FH1 0x8269fb40..fb9c`), converts via `LIST_EXTERNAL_TEMP_UNITS` (`0` = °F
  unit `0x2b`, `1` = °C unit `0x2d` `(T - 32) * 5/9` at `FM4 0x829a3670`) and
  formats to 1 decimal (`FM4 0x824f5564`): `"72.0"` °F (285 scenes) or `"22.2"` °C
  (105 scenes, fixing °C dashboards like `LOT_EvoraS_11` that previously showed `"72"`).
- **Odometer and tripmeter (`TEXT_ODOMETER` 232, `TRIP` 160):** Ctor sets default
  odometer to `Uniform(0, 2414016.0)` m (`0..1500 mi`; expected value
  `DEFAULT_ODOMETER_M = 1207008.0` m, `FM4 0x824ed2b8..d2e4`, `FH1 0x8269fb14..fb3c`)
  and trip starts at `0.0` m. `LIST_SPEED_UNIT` selects miles (`0x0f`, `0.0006213711`)
  or km (`0x0c`, `0.001`); the formatter zero-pads odometer to 6 integer digits + 1
  decimal (`"000750.0"` mi / `"001207.0"` km) and trip to 3 integer digits + 1
  decimal (`"000.0"`) (`FM4 0x824f53f8..548c`, `FH1 0x826a6844..68c0`).
- **G-acceleration (`METER_G_ACCEL_X` 3, `METER_G_ACCEL_Y` 3, `TEXT_G_ACCEL` 6):**
  `Init` maps `[-2, 2]` g (X) and `[2, -2]` g (Y) onto `[0, 1]` (`0.5` at rest) and
  formats `TEXT_G_ACCEL` to 2 decimals (`"0.00"`; `FM4 0x824f4b38..4b94`, `0x824f5210`).
- **Boost (`METER_BOOST` 12, `TEXT_BOOST` 21):** `Init` binds `FLOAT_MIN_BOOST`,
  `FLOAT_MAX_BOOST` and `LIST_BOOST_UNIT` (`0` = bar `0x25`, `1` = psi `0x24`),
  with pressure formatter default 1 decimal (`FM4 0x829a3f40`). At `0.0` gauge boost
  (NA / atmospheric), `METER_BOOST` clamps `(0 - lo) / (hi - lo)` onto `[0, 1]` and
  `TEXT_BOOST` displays `"0.0"` (`FM4 0x823693b8..9538`, `FH1 0x826ae448..e5b4`).
- **Still fitted:** `TEXT_CLOCK` (`"12:00"`, 125 scenes: FM4 reads `GetLocalTime`
  `0x8238d700`, FH1 reads in-game time of day `0x825c6ac8`; DSF has no live clock
  input) and standalone `apply_state` race-session defaults (`TEXT_CURRENT_LAP`,
  `TEXT_MAX_LAPS`, `PLACE`, `PLACE_OF`, `TEXT_*_LAP_TIME`, which `digital_dash.py`
  blanks via `BLANK_TEXT`).

**415-scene survey & confirmed-runtime (`vm1-20261221-111258` before vs
`vm1-20261221-111606` after, `-HoldMph '40,100'`):** 302/415 cached scenes
changed rest state (300/415 changed rendered pixels; 17 water-temp and 11
oil-temp overheat bars un-pegged to 52.5%; 74 Celsius `TEXT_EXT_TEMP` scenes
fixed `72 -> 22.2`; mean display luma `10.30 -> 10.38`). Offline `render_compare diff`
(`out/rc/digital-dash-506`) across `LAM_SestoElemento_11`, `HON_S2000_03`,
`FER_599XX_10`, `LOT_EVORAS_11`, `LAM_Reventon_08` and non-digital control
`BMW_M3E30_91` confirmed 5 changed (0 non-display regions drawn differently) and
1 unchanged. Both headless VM runs finished with 0 crashes, verifying restored
`90.5`/`83.5` on `LAM_SestoElemento_11`, `FUEL 15.0` on `FER_599XX_10`,
`22.2` °C + `000750.0` on `LOT_EVORAS_11`, and centred `0.00 G` + normal
water/oil temp bars on `LAM_Reventon_08` alongside live speed, gear and RPM.

### Live Anark display tracks (#506, confirmed-static)

The private Volt material retains GPCH 157 for depth. Both 157 and the
original colour program 163 reconstruct position from short4.xyz / 4096
and a constant 1. The replacement colour program `FORZA_Dashboard`
(`0xF024A060,100`) keeps that transform, `1 - z/w` output alpha and the
ordinary digital UV offsets. A negative short4.w stores
`-(1 + first + 128 * last)` for the span of intersecting layers. In those
vertices TEXCOORD.xy samples the static scene and .zw holds presentation
coordinates relative to (640, 360). The VS adds the origin back. Over the
1280×720 presentation the largest half-float step is then 0.5 pixel on
x and 0.25 on y, including positions above x=1024. When a digit cell
intersects a layer, w is `-(16385 + 128 * channel + layer_count - 1)`,
outside the 1..16384 span codes. The VS applies its digit offset and
passes all layers to the pixel bounds test. The partition clips pieces against actual UV triangles,
including slivers whose centres are outside. Overlapping light halos share
one surface. Their boxes select the layers composited in source order.

The hook after `FUN_008919A0` supplies inputs in the unused portion of the
28-float array copied at `0x0087AA7F`. Four RPM digits use id 4, the fifth
uses 5.y, and 5.x stays zero for static artwork. Two strips of eleven
cells share a column, so the pitch is `floor(256/11) / 512 = 23/512`.
Id 5.w is the first needle input times 5000. Both digits and tracks see
RPM clamped to p40..p42 by DSF. The preview accepts p40 as its floor
(zero for standalone scenes). On the Lotus even an engine speed of 8,973.5
reaches only 7,250 / 8,000 of the tach slide. Id 5.z is elapsed milliseconds
since that player's bar value first exceeded 0.45, reset on leaving FLASH,
vehicle change or loss of vehicle. The threshold follows from id 1.x =
0.5 × RPM / p42 and the Forza 0.9 rule above. The shader uses RPM / TACH_MAX
for a tach and id 1.x / 0.45 for shift progress. It loops FLASH modulo the
authored duration. FM4 Lotus Evora Type 124 has 58 tach elements over
2810 ms at TACH_MAX 8000, with the first two transitions at 0–10 and
100–110 ms. Its lamp has no PROGRESS keys. FLASH is a 1000 ms loop with
opacity keys 30%, 100%, 100%, 30% at 100, 150, 800 and 850 ms.

Parent and child opacities multiply. When one factor is a single key at 100%
on a slide, the other factor supplies the exact curve. FM4 Civic Si 2012
uses per-LED PROGRESS, then a group FLASH over 250 ms. The child keys hold at
100% throughout FLASH. FH1 Jaguar XKR-S has two RGB ramps with FLASH holding
the PROGRESS endpoint. The converter requires the same endpoint in every
channel before using that constant slide.

Material colour ramps are separable when the changing R/G/B curves agree
after normalization to their endpoints, including both cubic handles.
Constant channels stay constant. With fixed alpha the source composite
is affine in each changing colour, so the two fully composited endpoints
retain the static foreground over the ticks. Reject overlapping or incomplete
supports. FH1 Ferrari 599XX has 46 such ticks (37 white, nine red) over
6500 ms. FXX and MC12 Corsa have 54 each.

For opacity tracks, each model M stores the result of drawing all later
static elements over its colour. The base already includes those draws.
For static foreground F, `F(C) = premultipliedRGB + (1 - alpha) * C`.
Thus `mix(F(B), F(M), t) = F(mix(B, M, t))` for background B and
model opacity times coverage t. In painter order this also holds for
successive live layers. Before resizing, premultiply by coverage. Encode
that product as sRGB so the sampler returns covered EDRAM `E = sqrt(linear)`
after decode and filtering. Blend into the recovered EDRAM register `sqrt(L)`,
squaring track opacity when byte 61 is set (FM4 `FixedFunction` PS `0x820db328`),
then square back to linear light (`rgb *= rgb`, matching `cockpit_digital_gauge`
PS `r * r`; see "Anark EDRAM blend and resolve (#813)" below). A half-covered
white edge on black contributes half in EDRAM space before squaring. Multiplying
by coverage again after filtering would give a quarter.

The compiled `FORZA_Dashboard` shader uses 39 VS instruction slots and 357 PS
slots (37 texture, 320 arithmetic, Shader Model 3; `FORZA_Dashboard2K` uses 60
VS and 434 PS slots, 40 texture and 394 arithmetic). The VS uses c0..27 for
the 28 digital values. Both matrices follow those constants. The dynamic
loop runs only on marked polygons and covers the overlapping model range.
The packaged interior declares `archive.dash_shaders_v1` for this GPCH.

The texture remains one 512×512 single-mip sRGB BC3. The opaque colour
pass ignores base alpha. Each model gets two 64-byte records there,
PROGRESS and FLASH. Duration and millisecond key times use unsigned 16-bit
integers. Values and both cubic handles are UNORM16, so the worst rounding
error is 0.5/65535 of full scale. The shader evaluates the BGF cubic between
actual keys and holds the first and last values outside. Each BC3 alpha
block has two constant 2×4 halves. The endpoints are the two original bytes,
including coincident values. Reads at `((2*k+1)/512, (4*row+2)/512)` put all
four bilinear taps inside the same half-block, even at the first and last
bytes with wrap addressing. Explicit zero derivatives select level zero.
sRGB decoding affects RGB only. Model tiles start below the control rows,
with BC3-aligned allocations and a repeated border. The test decodes the
actual DDS and checks all four taps of every byte for all 128 positions.

### Gauge pixel shaders (#506, confirmed-static)

The race `cockpit_digital_gauge` pass in `shaders_v16.fxobj` samples
`digitalGaugeSampler` (tf1), squares RGB and multiplies by DigitalGaugeScale
(FH1 PS 0x9f250 c157, FM4 PS 0x25cdc c81). Shadow is bounded below by
MinShadowValue (c156 and c82 respectively). Both shared Normal.xml blocks
set scale 0.09 and minimum shadow 0.95. With fog disabled the output after
the square root is `fetchedRGB * sqrt(0.09 * shadow)`. Running each pass
through the Xenos emulator in `tools/re/forza_lens.py` gives 0.300000 for a
white fetch in light and 0.292404 at the minimum, as predicted. A fetch
of 0.248289 gives 0.074487 and 0.072601. These shader input/output values
do not establish the transfer into the Forza render target or a gain to
apply before DSF's exposure and grading. DSF retains its own unlit sRGB
sampler rule above.

The race DigitalGaugeTexture allocations in FH1 `0x824cc458..c47c` and
FM4 `0x823cb73c..b75c` both set r4=512, r5=288 and r6=0x18280186
(low six bits 6, Xenos `GPUTEXTUREFORMAT_8_8_8_8`, unsigned). FH1 `0x82c38828`
stores the format at descriptor +0x28 at `0x82c38878`.

### Anark EDRAM blend and resolve (#813, confirmed-static)

Full static trace of the retail FH1 and FM4 executables (`out/re3b/{fh1,fm4}/image.bin`),
embedded `FixedFunction` FXL shaders, standalone `vfont` shaders, `shaders_v16.fxobj`,
and all 1,678 cached dashboard `.xds` textures settles every stage between Anark's
authored scene and `cockpit_digital_gauge`:

1. **Dashboard `.xds` texture fetch (`1,678 / 1,678` cached files: 499 FH1 + 1,179 FM4):**
   Every dashboard `.xds` uses `fmt = 51` (`DXT1_AS_16_16_16_16`, 52 FH1 + 54 FM4) or
   `fmt = 53` (`DXT4_5_AS_16_16_16_16`, 447 FH1 + 1,125 FM4) with fetch constant
   `dword0` (`+0x1C`) low byte `0xFE` -> `sign = (3, 3, 3, 0)`: Xenos
   `GPUSIGN_GAMMA` (`PWLGammaToLinear`, `lamp_shaders._pwl_gamma_to_linear`) on RGB
   and `GPUSIGN_UNSIGNED` (linear `[0, 1]`) on A, with zero exceptions.
2. **CPU material and text colour conversion (`SetMaterial`, `D3DCOLOR`):**
   `CFixedFunctionRendererX360::SetMaterial` (`FM4 0x82346df8 -> 0x82346d80 -> 0x82346b90`,
   `FH1 0x82c521e0 -> 0x8244d220`) and the text `D3DCOLOR` helper (`FM4 0x8234c6c8 -> 0x82346b90`),
   guarded by `"lineargammaout"` (`FM4 0x82dfda5c` at `0x823e2638..0x823e2658`,
   `FH1 0x83444ba0` at `0x824e4888`, default `0`), convert authored material and text
   RGB via exact IEC sRGB-to-linear (`XMColorSRGBToRGB`, VMX128 constants
   `0.04045`, `1/12.92 = 0.07739938`, `0.055`, `1/1.055 = 0.94786733`, `2.4`) while
   leaving alpha untouched (`a^1.0`). `CRenderEngineForza::RenderMesh`
   (`FM4 0x8233e7b8..0x8233e7d0`, `FH1 0x82e643b4..0x82e643c8`) multiplies
   `layer_op * mat_op * obj_op` with plain `fmuls` and passes `fOpacity` verbatim into
   `g_Material.fOpacity` (`FM4 c5.x` via `0x8234a508`, `FH1 c4.y`).
3. **Anark pixel shaders (`FixedFunction` FXL and `vfont`):**
   - **RGB (identical in both games):** Every pass `p0..p9` of all three techniques
     (`RenderScene`, `RenderSceneBlur`, `RenderSceneBasicLighting`) in the single
     embedded `FixedFunction` FXL (`FM4 0x820db328`, `FH1 0x82185bb8`) multiplies
     linear texture RGB by linear material RGB (`C_lin = T_lin * M_lin`, or `M_lin`
     untextured) and exports gamma-2.0 (`+sqrt oC0.x, |r|.x`, `+sqrt oC0.y, |r|.y`,
     `+sqrt oC0.z, |r|.z` -> `oC0.rgb = sqrt(|C_lin|)`). Both games' standalone `vfont`
     pixel shaders (`FM4 0x82215f00 / 0x822166c8`, `FH1 0x82247548..0x82248ab8`) also
     export `oC0.rgb = sqrt(|textColour_lin|)`.
   - **Alpha (FM4 vs FH1 divergence):**
     - **FM4 `FixedFunction` (`0x820db328`, all passes `p0..p9`):** `p0` executes
       `mul oC0.___w, r0.w, r0.w` and `p1..p9` execute `mul oC0.___w, r1.w, r1.w`,
       outputting **squared alpha `oC0.a = (tex.a * fOpacity)^2`**.
     - **FH1 `FixedFunction` (`0x82185bb8`, all passes `p0..p9`):** `p0` executes
       `mov oC0.___w, r0.w`, `p1..p8` `mad oC0.___w, ...`, `p9` `mul oC0.___w, r0.w, c4.y`,
       outputting **linear alpha `oC0.a = tex.a * fOpacity`**.
     - **`vfont` PS (both FM4 and FH1):** outputs **linear alpha** (`textColour.a * aa_coverage`),
       never squared in either game.
4. **EDRAM surface and blend state (`mode == 3`, `rt_type = 2`):**
   The gauge render pass (`FH1 0x82480d38..0f94`, `FM4 0x822b99c8..9c24`) calls
   `BeginRenderModeInternal(3, 0)` (`FH1 0x82462ab0`, `FM4 0x822d8130`), renders
   `CUserInterface4::Render` into a `512×288` viewport, and finishes with
   `EndRenderModeInternal(3, DigitalGaugeTexture)` (`FH1 0x8245aef8`, `FM4 0x822d78f0`).
   `CreateEDRAMSurfaces` (`FH1 0x82c3ee70`, `FM4 0x82882278`, format table `[2]` at
   `FH1 0x832a6070` / `FM4 0x82d89bd0`) creates EDRAM surface `0x18280186` =
   `D3DFMT_A8R8G8B8` (`COLOR_FORMAT_8_8_8_8`, format `0`, cleared to `(0,0,0,0)`): plain
   8-bit unsigned with no hardware sRGB/PWL write conversion. Across all `8,230 / 8,230`
   cached dashboard materials (`1,786` FH1 + `6,444` FM4), `srcBlend = 6` and
   `dstBlend = 7`. `CRenderEngineForza::RenderMesh` (`FM4 0x8233ec38..ece0`,
   `FH1 0x82e65248..5398`; verified against FH1's stride-12 `D3DRS` dispatch table at
   `0x8328ceb8`) sets `ALPHABLENDENABLE (0x3c) = 1`, `SRCBLEND (0x48) = 6`
   (`BLEND_SRC_ALPHA`), `DESTBLEND (0x4c) = 7` (`BLEND_ONE_MINUS_SRC_ALPHA`),
   `SEPARATEALPHABLENDENABLE (0x40) = 1`, `SRCBLENDALPHA (0x54) = 6`,
   `DESTBLENDALPHA (0x58) = 7`, and `HIGHPRECISIONBLENDENABLE (0x134) = 1` — which
   `0x8244cd80` (`0x8244cd94..b4`) proves is a hardware no-op on `COLOR_FORMAT_8_8_8_8`
   (it checks `RB_COLOR_INFO[0].color_format` against `{2, 3, 0xa, 0xc}` and returns via
   `bnelr` for format `0`). Blending therefore happens directly in EDRAM `E = sqrt(linear)`
   space: `E_new = a_ps * sqrt(C_lin) + (1 - a_ps) * E_old`.
5. **`Resolve` and `cockpit_digital_gauge` fetch (`tf1`):**
   `EndRenderModeInternal(3)` (`FH1 0x8245b654 -> 0x823f12e4 -> 0x824079b8`,
   `FM4 0x822d7c24 -> 0x82377154 -> 0x822e2120`) calls `IDirect3DDevice9::Resolve` with
   `Flags = 0x300` (`RENDERTARGET0 | CLEARRENDERTARGET | CLEARDEPTHSTENCIL`),
   `expAdjust = 0`, `{0, 0, 512, 288}`, `DestLevel = 0` into `DigitalGaugeTexture`
   (`0x18280186`, `sign = (0,0,0,0)` unsigned — exact identity copy; FH1 then generates
   mips 1..3 via `0x82c3ce58`). `cockpit_digital_gauge` PS binds `digitalGaugeSampler`
   (`FM4 0x828f3e7c`, `FH1 0x82d9be90`, wrap/filter/aniso only), fetches raw `r = E`,
   and squares RGB (`L = E^2`).
6. **Exact DSF mapping (`dash_scene.py`, `dash_tracks.py`, `dash_shader.py`, `digital_dash.py`):**
   - `dash_scene.Canvas` blends in Forza's EDRAM space `E = sqrt(linear)`:
     `decode_xds_edram()` decodes `.xds` RGB via `sqrt(PWLGammaToLinear(u8))` (checking
     `dword0` `+0x1C` `GPUSIGN_GAMMA` bits), `Dash.drawables()` converts material and
     text RGB via `sqrt(srgb_to_linear(c))`, and FM4 scenes (`is_fm4=(version == 2)`)
     square `(tex.a * opacity)^2` on quads/meshes (never on `vfont` text).
   - Finished DSF sRGB DDS pixels (`DDS_CAPS_SRGB = 0x8000`) encode `linear_to_srgb(E^2)`
     (`edram_to_srgb_u8`), so DSF's `D3DSAMP_SRGBTEXTURE = 1` hardware decode recovers
     `L = E^2` directly (an opaque untinted `.xds` texel maps to `PWL_TO_SRGB_LUT[u8]`,
     and an opaque material/text colour round-trips identically).
   - `FORZA_Dashboard` / `FORZA_Dashboard2K` enter EDRAM space via `sqrt(max(rgb, 0))`,
     square track opacity when control-row byte 61 is `255` (set by `dash_tracks.Track`
     for FM4 opacity tracks only; `0` for FH1 and all colour-ramp tracks), and exit via
     `rgb = saturate(rgb); rgb *= rgb;`.
7. **Prediction check & roster survey (`415` cached scenes: `94` FH1 + `321` FM4):**
   - **Evora 30%/100% FLASH slide (`fm4/LOT_EvoraType124_10`, `Light_Texture`):** All 10
     cars in the roster with a 30%/40% "unlit" `FLASH` keyframe are FM4 cars (0 in FH1).
     On FM4, `opacity = 0.30` -> `oC0.a = 0.09` -> `E = 0.09` -> `L = 0.0081` -> DSF sRGB
     **`22/255`** (mean `20.6` across the 1,716-px lamp at `t = 100 ms`), vs peak `255/255`
     (mean `242.2`) at `100%` (`123:1` linear contrast vs the old `77/255` = `0.073` linear,
     which was `9×` too bright). Under FH1 linear alpha, `30%` white over black encodes to
     `85/255` (`L = 0.09`).
   - **Roster impact:** **414 / 415** scenes change at rest (`94 / 94` FH1, `320 / 321`
     FM4; `413 / 415` by `>= 4/255`, max `80/255` on FM4 static partial-alpha overlays like
     `MAS_Quattroporte_12`, `SCI_tC_12`, `LAM_Reventon_08`). **119** live opacity scenes
     (`13` FH1 / `216` models linear; `106` FM4 / `1,175` models with byte 61 squared alpha)
     and **5** live colour-ramp scenes (`4` FH1 / `156` models + `1` FM4 / `55` models,
     all byte 61 = `0`) use the decoded EDRAM shader math.
   - **5-car `render_compare diff` (`out/rc/gauge-edram-813`):** `LOT_EvoraType124_10`,
     `PAN_050_Abruzzi_11`, `LAM_SestoElemento_11`, `FER_599XX_10` changed strictly inside
     cockpit displays (`4` changed, `0` exterior or non-display cockpit regions changed);
     analog control `FOR_MustangBOSS429_70` unchanged (`0` bytes changed).
   - **Confirmed-runtime (VM 2, 1600×900, `-HoldMph '60,120' -BurstShots 3`,
     `vm2-20261221-144129` before vs `vm2-20261221-144407` after, 0 crashes across all 4
     digital-dash cars):** On FM4 `LOT_EvoraType124_10` (`observe-02`/`observe-03`), the
     30% dim shift-light housing and translucent unlit tach bars drop from bright grey
     (upper unlit tach `(65.9, 54.6, 56.0)`) into the dark display bezel (`(37.1, 39.9, 47.3)`),
     while the 100% FLASH peak (`max 240` vs `239`) and lit tach banks stay full bright.
     On FM4 `PAN_050_Abruzzi_11` (`observe-06`/`observe-07`), the 30% dim MoTeC shift-light
     bar dims cleanly instead of glowing mid-grey. FH1 `LAM_SestoElemento_11` (`observe-10`)
     and `FER_599XX_10` (`observe-14`) render crisp linear-alpha shift lights and
     colour-ramp tach with zero regressions.

### Checking the live dashboard (#506)

**Scene survey.** On 415 cached FH1/FM4 scenes, the plan builder emitted
1,436 live layers. It selected 103 of 119 shift bindings and 13 of 115
tachometer bindings. Their union is 110 scenes. Of 47 RPM text bindings,
44 produced strips, bringing the shader total to 116. Of the 22 speed
binding disagreements above, 21 produced a speed readout, making 136
distinct scenes with a live shader or changed speed output. These are
candidate counts using the static display geometry or, if absent, the
wheel UVs. They include 29 wheel-only cases and precede pod placement,
the final cockpit budget and host fallback. A separate comparison of
the old digit coverage test with viewport clipping found 28 potential
partial-cell changes, seven outside the 136. The survey used
`out/study`, `out/recheck` and `out/clipstudy`. The Ferrari 599XX
gear picture remains at R even for a third-gear input (#807).

**Partition audit.** Rerunning all 116 shader candidates (`out/ovfinal`)
found 50 digit/layer rectangle intersections in 28 scenes. In 26 scenes
at least one layer had nonzero coverage inside the cell. All 28 emitted
the combined offset and layer code, with at most ten layers in a scene
using that code. No layer rectangle intersected a sampled bar run or
segment box. All 50 intersections were with FM4 gear cells. Intersecting
the union of gear glyph masks with layer alpha found 36 nonempty pairs
on those 26 cars (maximum alpha 10/255). The source draw list puts the
lights after the gear in every case (`out/order.log`, `out/order2.py`).
The mixed path therefore composites lights over the selected gear cell.

**Mixed gear cells (confirmed-runtime).** In the FM4 packages from
`out/mixed-gear`, the cockpit LOD contains 9 mixed triangles on
`AUD_4_A4_11` and 14 on `BMW_2_M3GTR_05`. All decode to gear channel
20 and layers 0 through 9 (`out/mixed-markers.log`). VM1 run
`vm1-20261220-044358` shows 1, 4 and 6 on both displays in that order
(Audi captures 03, 05, 06 and BMW 11, 13, 15-b2). This checks digit
selection through the mixed path. The faint overlapping light coverage
is below what the captures can verify. These frames are unsuitable for
checking speed calibration. The Audi shows 114 and 198 mph during the
105 and 155 mph holds. The harness logs the requested speeds at its Lua
ticks, without a frame-synchronous sample of the stock mph inputs.

The build report records `bar_layer_overlaps` when a live layer intersects
a sampled bar run or segment bounding box. It counts potential conflicts
before partitioning and does not change the geometry. Of the six scenes
using both live meters, two mix opacity and RGB curves. FH1 MC12 Corsa
uses 10 opacity and 54 colour layers, FM4 458 Challenge uses 6 and 55.
None of their colour boxes intersect an opacity box in the 6 × 55 and
10 × 54 pair checks (`out/audit-layer-kinds.log`). Drawing the colour
pieces last is safe for these scenes. Future overlapping scenes would
need source ordering across the two types.

**Packaged controls.** The eight-car comparison used the same spool limits
on both sides (`out/before`, `out/checked`). The four cars using the new GPCH
each had two colour passes and a single sRGB BC3 mip. Reading the alpha
blocks back from the packaged DDS yielded 5 controls on the M3 E92, 46 on
the 599XX, 9 on the R8 LMS and 59 on the Evora. Across 1,322 evaluations
at keys, ±0.01 ms either side, midpoints and slide ends, all millisecond
times survived and the worst normalized value error was 0.00000763
(`out/unpack.log`). This checks storage and CPU evaluation of the decoded
keys. It does not measure GPU arithmetic roundoff.

The revised shader on the 4 MiB default was checked against d6a587ad
(`out/review-before`, `out/review-after`). All seven packages passed.
The four using FORZA_Dashboard (599XX, Sesto Elemento, R8 LMS and Evora)
require both `archive.vehicle_buffer_v1` and `archive.dash_shaders_v1`.
Removing either requirement failed validation independently. From those
packages, 222 control records gave 2,300 checks with the same maximum
error and exact key times (`out/revcheck.log`).

The first VM comparison (`vm1-20261220-022045` and `-022405`) showed
the Lotus flash varying above threshold. Three frames could not establish
its period. On the Mercedes the needle reached 100 km/h at 62 mph.

**Revised shader (confirmed-runtime).** VM1 `vm1-20261220-042334`
(d6a587ad) and `vm1-20261220-042558` (5e5e980d) used the same ASI with
the matched 4 MiB builds. Both completed without a crash. At 04:27:13.761
Lotus `observe-03` records a 180 mph hold, with 8,973.5 RPM at 04:27:13.772
and p42=7,250. Both tach banks light. In the three live captures the
mean RGB of x=802..810, y=623..627 was 227.7, 150.0 and 69.0. These
are graded DSF captures and cannot identify the Xenos blend mode.
Sesto Elemento `observe-07` shows the RPM field and bar ticks absent
in the baseline (9,617.1 RPM at 04:27:30.951, p42=8,500). The ticks
alias at cockpit distance and the text is too small to verify each
digit visually. R8 LMS `observe-11` shows the green, amber and red lamps.

**Sesto minification.** In the 627×421 presentation crop the first
tach tick occupies [342,344) × [219,275) in absolute scene coordinates,
with six units to the next tick. In `observe-07` at 1600×900, mapping
the four red panel corners (0,74), (627,74), (62,420), (565,420) to
(726,598), (902,607), (738,680), (885,687) projects the ticks to
0.56 pixel width at a pitch of 1.70 pixels. The first tick shifts
0.95 pixel horizontally over its 12.75-pixel height. Reprojecting
the same compressed plan at 8,500 RPM reproduces broken sections at
that scale and continuous ticks with four times the linear resolution
(`out/projection.log`, `out/proj.jpg`). This diagnostic uses the panel
outline independently of the ticks. Pixel-centre undersampling suffices
to explain the breaks. The higher resolution check is offline only.

**2048-square displays (2026-12-21, confirmed-runtime).** The 32 MiB batch
profile gives the interior atlas and the separate digital DDS 2048 texels
per side. The display remains a single BC3 level. Speed steps stay 23/256,
RPM steps 23/512 and gear steps 1/7 because the game and `mod_dash.cpp`
add normalised offsets. The sampled bar starts half a texel inside its lit
half, so that offset is 0.5 divided by the physical height.

The two 128-byte control records per block row still occupy the first 512
texels. In `FORZA_Dashboard2K` (UID 0xF024A061, type 100), the byte sampler
divides its half-block and block-row coordinates by (1024, 512). The tile
sampler divides pixel coordinates by 2048. Existing packages keep the
original 512 shader. Both variants survived a 128-layer BC3 round trip.

VM1 runs `vm1-20261221-002838` and `vm1-20261221-003158` exercised the
Lotus Evora Type 124, Sesto Elemento and 599XX at 62 and 180 mph. Compare
`observe-03` and `observe-08` in each run for the Lotus and Sesto at 62.
The Sesto artwork grew from 288 by 193 to 1220 by 819 with 108 layers and
five RPM digits. The camera still projects the fine ticks below a pixel.
Extra atlas space alone cannot guarantee legible text or continuous ticks.

### Cockpit-distance sampling of 2K displays (#506, confirmed-static and confirmed-runtime)

**What is in the atlas.** Starting at 47b1b174, the Sesto has 100 tach
models plus eight shift lights. Transforming the untextured Anark quad
corners (±50, ±50) by the matrices from `Dash.drawables` gives 2×55 for
all 100. Model 35 spans x=342..344, y=219.5..274.5 and model 37 starts
at x=348. The 2×56 above is the nonzero **raster** support returned by
`dash_tracks._layer` at one sample per presentation unit. The Evora's
58 tach quads are six high on a nine-unit pitch. The 599XX's 46 quads
are 7×25 with the first at x=387.5..394.5, y=366.5..391.5, yielding
8×26 in the raster (`out/source.log`). These half-unit edges still need
a separate check of Forza's viewport and sample positions before changing
the crop, rest composite and ramp endpoints together.

**Pixel footprint.** A PS cannot see a layer if the display partition
assigns the pixel centre to static artwork. For each isolated live tach
box, split the nearest empty space equally with its neighbour. Expanding
both raster regions by half the minimum L-infinity distance to any other
box or digit guarantees disjoint interiors. Leave the source rectangle,
tile and curve intact. Disable expansion for sampled bar scenes. BC3
record byte 60, between the presentation rectangle and TACH_MAX, is
255 for these partitions and zero in older records. It is read at the
same level-zero half-block centre as every other field.

Take ddx and ddy of the interpolated presentation position before
branching. On each axis use width `sqrt(ddx² + ddy²)`. A uniform screen
pixel has independent variances 1/12, so this axis-aligned box matches
the projected marginal variances. Intersect it with the original layer
box. Sample at the intersection centre, composite with the existing live
opacity and Canvas transfer, then mix that result with the base in DSF
linear light by intersection area / footprint area. Only a single marked
layer takes this path. It is exact for an axis-aligned pixel over constant
colours when the guard contains the filter radius. Rotation, shear,
varying tiles and pixels wider than the gap can still give errors.

For static artwork and standalone speed and tach strips, a screen step
longer than one texel selects 4×4 midpoint quadrature over the derivative
parallelogram. Sixteen bilinear reads are a sampling budget. Clamp each
to the current cell's texel centres, after the live row offset and the
two-texel margins. Positive short4.w carries width, with 4096 still the
unfiltered marker. The fractional part of the component carries the
column origin divided by 2048, or artwork height divided by 2048 (zero
for full height). Four-texel column alignment is exactly representable
even on component 3. The compiled VS removes the fractional part before
`mova`. Gear, mixed cells, sampled columns and overlapping lights keep
the original sampler. The 512 program binary is unchanged. D3DX reports
60 VS and 443 PS slots for 2K, up from 39 and 365. The effect grows by
1,504 bytes. The live loop adds a byte fetch per tested layer.

**Prediction and checks.** Of 410 roster plans, 118 use Dashboard2K
and 292 stay on Volt. Rebuilding the 118 before and after preserved
all 1,453 layer descriptors and packed curves, including all 45 scenes
with RPM digits. Of 593 tach layers, 565 on 11 cars get guards. All
565 source tiles had full alpha. The 118 plans total 83,793 → 81,538
quads (`out/roster-{before,after}.jsonl`, `out/guards.log`). The six
paired builds in `out/before` and `out/after` have identical decoded
display RGB. All four alpha taps of every byte in 223 records matched
the planned controls, with only byte 60 changing on 204 of them.

Reprojecting those BC3 texels through the Sesto corners above at 8,500
RPM gives a five-cell RPM field of 18.8×5.6 screen pixels. Against the
baseline sampled at 12×12 subpixels and averaged in linear light, mean
absolute linear RGB error falls from 0.04630 to 0.00171 over the tick
band (x=340..938, y=219..275 in the presentation) and 0.04184 to 0.00797
over the RPM field (779..844, 345..365). Mean tick-band linear RGB goes
from 0.19737 to 0.19851 against 0.19825. This checks sampling of the
converted display, before DSF grading (`out/projection.log`).

VM1 `vm1-20261221-005814` and `vm1-20261221-010142` used matching
1600×900 runs with 62 and 180 mph holds. In Sesto `observe-07-b2` both
show gear 6 and 234, with nearby logged 9,617.1 RPM and p42=8,500.
The ticks are continuous but fainter. In x=740..829, y=667..673 the
graded red-channel mean rises from 190.4 to 225.5 and mean absolute
vertical neighbour difference falls from 8.92 to 4.44. The unlit region
at x=845..859 averages 234.6 and 234.1. Camera motion and grading prevent
a pixel-exact comparison. The smallest labels remain difficult to read.
Evora `03` shows both banks and the lamp, 599XX `11` shows the white
ramp and speed 62, Audi #4 A4 `16` retains gear 6. The Audi captures
sample different speeds. The Ferrari gear remains R (#807).

**Open under #506.** Mixed transform, sliding texture and rotating cover
tracks still take the sampled fallback. Its 40 steps, morphology, detail
and palette thresholds are still fitted. The native path handles at most
128 layers with six keys per slide. Unsupported components fall back as a
whole. The Forza render-target transfer and exact cross-game brightness
remain unproven. Undriven fields are tracked separately in #513.

### Picture gear gauges (`METER_GEAR`, #807, confirmed-static)

`CDigitalGauge::Init` (FH1 `0x826a59b0..0x826a60fc`, FM4
`0x824f4430..0x824f4b38`) binds two gear-meter contracts guarded by
boolean tag-4 flags (FH1 `0x82e5d2b0` / `0x82e73470`):

- `BOOLEAN_PROGRESS_BAR_GEAR_EXISTS` (`0xf77f3b`) +
  `CONTROL_PROGRESS_BAR_GEAR` (`0x8ec7d5`, `METER_GEAR`), a
  `CProgressBar` with interpolation disabled (`+0xdc = 0`);
- `BOOLEAN_ANALOG_GEARED_RPM_TACH_EXISTS` (`0xf59520`) +
  `CONTROL_GEARED_RPM_PROGRESS_BAR` (`0xffb820`).

When either exists, `Init` reads signed int32 `LONG_MIN_GEAR` (`0x946c81`)
and `LONG_MAX_GEAR` (`0xb42f93`, previously named `GEAR_COUNT`) and sets
`CProgressBar`'s `m_minValue` (`+0xd4`) and `m_maxValue` (`+0xd8`) to
those floats.

`CDigitalGauge::Update` (FH1 `0x826ade64..0x826adf28`, FM4
`0x82368d78..0x82368e30`) reads the car's raw gear byte (`0` = R, `9` = N,
`1..8` = forward), maps it to signed `g` (`R -> -1`, `N -> 0`,
`1..8 -> 1..8`), and clamps `g` to `[LONG_MIN_GEAR, LONG_MAX_GEAR]`.
For `CONTROL_PROGRESS_BAR_GEAR`, `CProgressBar::Update` (FH1 `0x82807be0`,
FM4 `0x822a6d80`) computes `frac = (g - min) / (max - min)` and calls
`SetProgress` (FH1 `0x82e74c20`, FM4 `0x82383420`), which sets the
`PROGRESS` slide time to `int(dur * frac + 0.5)` ms. For
`CONTROL_GEARED_RPM_PROGRESS_BAR`, `CGearedRpmProgressBar::SetGear` (FH1
`0x827d8380`, FM4 `0x82637498`) selects the gear's own slide (`R`, `N`,
`1..6`) and drives its `PROGRESS` time with RPM.

**Fleet survey (415 cached FH1/FM4 scenes):** 62 scenes bind a gear meter
(60 `PROGRESS_BAR`, 2 `GEARED_RPM_PROGRESS_BAR`: `LAM_Reventon_08` and
`LAM_ReventonRoadster_09`, both with `BOOLEAN_PROGRESS_BAR_GEAR_EXISTS =
False`). The `PROGRESS_BAR` scenes split cleanly into `[min, max] = [-1, 6]`
/ `[-1, 7]` / `[-1, 5]` (single-window pictures such as `FER_599XX_10`,
multi-digit strips such as `JAG_XKRS_12`, and dual `R/N/D` + gear cars
such as `BEN_Continental_04`), `[1, 6]` / `[1, 7]` (forward-only rollovers
such as `LAM_Gallardo*` and `MER_C63AMG_12`), and `[-1, 1]` (automatic
`R/N/D` indicators). Across all 60 `PROGRESS_BAR` scenes, the exact
disassembled time `int(dur * (clamp(g, min, max) - min) / (max - min) + 0.5)`
aligns with every authored opacity/position/colour keyframe (`FER_599XX_10`:
`R=0, N=100, 1..6=200..700 ms`, so gear 3 lands on `400 ms` instead of
the old `280 ms`).

In `digital_dash.build_plan`, all **54/54** `PROGRESS_BAR` scenes whose
`METER_GEAR` changes appear on cockpit `DisplayPatch`es (53 static, 1
wheel-only `MAS_MC12Corsa_08`; 0 overlap live RPM/shift layers) now emit
7-cell live strips (`R, 1..6`) on DSF's native `GEAR` (`id 6, comp 0`,
`gear / 7`) channel — one column per disjoint changed indicator region,
rendered against the static scene so opacity, position, scale, and diffuse
colour tracks all work identically at both 2K and 512. Because DSF's gear
channel has no neutral slot, cell 0 is Reverse (`-1`) and cells 1..6 are
forward gears `1..6`. On the 14 scenes that bind both `TEXT_GEAR` and
`METER_GEAR`, `TEXT_GEAR` partitions first so hollow selection frames
(such as `fm4/DOD_Challenger392_12`) wrap around the live text digit
without overlap. The two `GEARED_RPM_PROGRESS_BAR` Reventon scenes remain
outside 1D gear strips because their white `Strands` couple gear and RPM
simultaneously (`f(gear, rpm)`).

**Confirmed-runtime (VM 1, 2K `--vehicle-buffer`, `vm1-20261221-050623`
before vs `vm1-20261221-051436` after; `-HoldMph '62,140'`):**
- `FER_599XX_10` (`observe-03`, 169 mph): `GEAR R` -> `GEAR 6`, matching the live speed and RPM ramp.
- `LAM_LP7004_12` (`observe-08`, 274 km/h): yellow `R` -> yellow `5` on `RN1234567`.
- `PAG_Huayra_12` (`observe-17` before vs `observe-13` after, 140 mph): magenta `R` highlight -> magenta `6`, matching `TEXT_GEAR` (`6`).

### Dash textures with a side of 16 px or less (confirmed-static, 2026-11-19)

Xenos packed mip tail rule (`xds.packed_base_offset`): when the XDS fetch
constant's `packed_mips` bit (`dword5` bit 11; bits 9..10 = dimension, 1 = 2D)
is set and `min(w, h) <= 16` (`ceil(log2) <= 4`), level 0 sits 16 texels (4
blocks) into its tile — along `y` if `ceil(log2(w)) > ceil(log2(h))`, else along
`x`. Survey of all 1,826 `digitalgauge`/`dash_media` textures (all have
`packed_mips` set): 1,436 (>16 px) start at `(0, 0)`; 374 (<=16 px) have blocks
only at the predicted offset; 16 copies of `hon_18_nsx_05_txt_km` (32×16) and
`Generic_RGB_White` (16×16) decode cleanly only at the predicted offset. No
non-dash car texture has a side <= 16 px.

Fixed 62 dash textures (46 previously transparent) across 93 cars: Dodge Shelby
Omni GLHS (`8×90` and `8×128` needles) recovers both live scene needles
(confirmed-runtime); 88 cars recover missing labels/panels (F458, Range Rover,
shared `km` labels, `DASH_MFD_CARROT`).

### No virtual dials (2026-11-19, owner's decision)

Removing generic stand-in dials affected 31 of 718 cars. Live Forza
needles and dash scenes remain, including relocated wheel displays.
`drop_unturned` reports `no_host_gauge` when the host lacks a suitable
gauge. Confirmed-runtime on the ForTwo, Camry and Omni GLHS.

## Displays on the steering wheel

Issues #147, #148.

### Can a display turn with the wheel? (confirmed-static)

No, not through vertex data. Disassembly of SSIC vertex programs:

- **Needles (GPCH 151, 193):** Inputs position, `DashboardInstrument`, normal;
  no semantic 9. Transforms `M[0] (M[k] (p - t_k))` where `M = g_InstrumentTransforms`,
  `k = floor(id)`. `FUN_008A4660` writes `M[0]` from world matrix `+0x40`,
  resets `M[1..7]` via `FUN_0040A4F0`, then populates active gauge records.
- **Digital dials (GPCH 153, 158, 163, 178, 181, 184):** `g_ObjectToWorld` and
  `g_fDigiData` only.

Neither reads `g_PanelTransforms` (semantic 9), so neither can skin to the
wheel. No vanilla steering record has a MODL LOD link (`FUN_008A5C90` draws the
interior under one `g_ObjectToWorld`), and no vanilla interior mounts gauges on
the wheel (nearest vertex: 14.5 cm from hinge on E-Type).

### Moving a wheel-only display

When steering-wheel displays are the only source of a missing speed or
tach readout, `wheel_display_pod` preserves their UVs and puts them on
a dash or cowl housing. The original 573-car survey moved 23 displays.
The ARX-02a, GT-R GT1 and FLM09 checks covered straight ahead and full
steering lock. The placement rules below replace the fixed HUD angles
and scale ladder from #147 and #148.

- **Volt / hosts 250 and 293:** Their dial material (`Chevrolet_Volt_2011_Digital_Dials`,
  `Buggy_Boxy_Digital_Dials`, stride 16) uses the digital shader (`g_fDigiData`),
  not `g_InstrumentTransforms`, so needles cannot turn on them. The Volt has no
  tachometer in Forza; its speed digits work.
### Derived pod placement rules (#505; confirmed-static; confirmed-runtime)

Static RE of `Driver.exe` 1.04, `media/GUI_SinglePlayer.fchunk` (`SDFF[0]` `SDF4`),
and `Install/character_global.fchunk` (`UPCB+0x7e10` `skel_ica`,
`tanner_in_car_arms.matxml` / `_ica_new_flesh2.matxml`) plus runtime arm poses
(`dsfcars.asi [hands] debug=1`, `vm2-20261216-051712`) replaced the fitted pod rules
in `convert/cockpit/displays.py` (with new `convert/cockpit/arms.py`):

1. **Camera eye (`place_pod`):** Already resolved by #503 (`camera_eye` and
   `GaugeSight` removed); `fit.py` passes the exact Forza eye (`cf.eye =
   eye_point(anchor, ov.eye_offset)`) to `digital_displays` -> `wheel_display_pod`,
   matching VO3D `p430..p435`. Dead `POD_SIZES` (left over from removed virtual
   dials, #633) is removed.
2. **Straight-ahead camera and finite speed sweep (#505, confirmed-static).**
   - In `Driver.exe` 1.04, `0x005b6660..0x005b6792` computes the clamped speed
     fraction using `p541 × [0x00de37a0]` (0.44701925). `0x005b8927..0x005b895f`
     smooths it into camera `+0x4c8` using `+0x4d0/+0x4d4`. `0x005b89bc` loads that same value `s`
     into `xmm5` for both the FOV interpolation (`0x005b89d4..0x005b89eb`) and
     the eye displacement (`0x005b8a3e..0x005b8b06`). The latter subtracts the
     camera back axis (`+0x128`) times `[esi+0x34e8]` (`p542`), `xmm5` and
     `1 − |look|` from the eye at `+0x138`. At zero look this advances the
     eye along Forza −Z. The sign also agrees with the parked probes in the
     speed-forward culling section above. This sweep covers straight-ahead
     steady driving, excluding look, collision sway and transient camera effects.
   - For rest-eye coordinates `(x,y,z)`, `0 ≤ s ≤ 1`, set `a = p542`,
     `D = −z − a s`, `H = radians(p436) + s Δ`, `Δ = radians(p540 − p436)`,
     `F = D tan(H/2)`. Projection (`0x005aba3e..0x005abab3`) gives
     `u = 0.5 + x/(2F)`, `v = 0.5 − A y/(2F)`. All 150 vanilla VO3Ds have
     `p436 = 70°`. Only Ford GT 189 has `p540 = 90°`, the other 149 have
     `100°`. Travel is 125, 150, 175, 190, 200, 225, 250 or 275 mm
     (4, 26, 40, 1, 67, 2, 9, 1 cars). Omitted fields take the executable
     defaults 70°, 100°, 200 mm. Host-free handling replaces the template
     after fitting. For wheel-only pods we run the same `synthesize_vo3d`
     selection early (`cockpit_look` includes `p542`). Hub re-anchoring and
     later Forza camera overlays do not change these three fields. Legacy
     ports use the host VO3D.
   - **Near and viewport.** Straight ahead, `0x005b8b0c..0x005b8b38` calls
     `0x0049a2d0(1)` for `0.0035` (`0x00dda8c8`), with zero blend toward
     `0.0026` (`0x00dda8c4`). `0x005ab680` writes camera `+0x1d8`.
     With `+0x205` enabled (`0x005abf31`), `0x005aba02..0x005aba31` scales
     by `56/H` (`0x00dda920`). Thus `D H ≥ 0.0035 × 56` (near 160.428 mm
     at 70°, 112.300 mm at 100°). This product has second derivative
     `−2aΔ ≤ 0`. For the viewport require `max(|x|, A|y|) ≤ F`.
     `2 cos²(H/2) F′ = ΔD − a sin H`, whose right side has derivative
     `−aΔ(1 + cos H) ≤ 0`. Both minima are at endpoints, even if a corner
     reverses direction. Checking 16:9 bounds also contains 4:3.
   - **HUD.** Vanilla `A = 16/9` (`0x00de50b0`) or `4/3` (`0x00de408c`) has
     identical horizontal FOV. For 70° to 100°, vertical FOV widens from
     42.995661° to 67.672748° or 55.412927° to 83.581657°. Menus Master
     (`0x008105cb..0x0081064a`, `0x0081259c..0x00812638`) scales the canvas
     by `1/1280` and `1/720` (`0x00e1a8fc`, `0x00dd6560`). At 4:3, u stays
     fixed while `v = 0.5 + 0.75(v₁₆:₉ − 0.5)`. A clear (977, 600) at 16:9
     becomes (977, 540) inside the badge. This differs from a fixed-eye FOV
     change, which scales **both** offsets by as little as
     `tan(35°)/tan(50°) = 0.587543887`.
   - Each corner stays on a radial segment with its own depth. Its innermost
     projection can occur **between** two clear endpoints. For a sign change
     of `ΔD − a sin H`, bisect to adjacent floats and bound the maximum F
     from above by `D(lo) tan(H(hi)/2)`. Otherwise the maximum is at an endpoint.
     The convex hull of the four finite segments contains every instantaneous
     projected quad, since all depths are positive. This is conservative on
     tilted faces where neighbouring corners can reach extrema at different
     speeds. `_camera_clear` tests this hull against the HUD at **each** aspect.
     The search raster can reject a centre at rest, but a unit ray alone has
     no placement depth and cannot veto a moving pod.
3. **Exact driving HUD keep-out (`HUD_RECTS`, `in_hud`, `_quad_hits_hud`):**
   Decoded from `media/GUI_SinglePlayer.fchunk` `SDFF[0]` `SDF4` payload at `+0x20`
   (pointer base `SDFF[0]+0x34 = SDF4+0x14`, `1280×720` Omegame Menus Master
   canvas, verified to 1 px against `1280×720` in-game `-Ui` shots):
   - Bottom-left tier-4 resource bar: `SP_resource_bar_front_4`
     (`@SDF4+0x390ed8`, `410×26` centred at `(330, 642)` -> `x ∈ [125, 535]`,
     `y ∈ [629, 655]`; `SP_resource_bar_back_4` `@SDF4+0x390b88`, `407×26` at
     `(331, 642)`), extended to left/bottom edges: `u ∈ [0, 535/1280]`,
     `v ∈ [629/720, 1]`.
   - Bottom-left `~ HINT` prompt: `Msh.HintIcon` (`@SDF4+0x397804`, `43×43`
     centred at `(143, 595)` -> `x ∈ [121.5, 164.5]`, `y ∈ [573.5, 616.5]`) +
     `hint_text` (`@SDF4+0x3dce8c`, left-centred at `(165, 596)`, rendered
     `"HINT"` right edge `x = 209 px` on `1280×720`), extended to left edge and
     down to the resource bar: `u ∈ [0, 209/1280]`, `v ∈ [573.5/720, 629/720]`.
   - Bottom-right brand badge: `vehicle_brand_driving` (`@SDF4+0x3d21bc`,
     bottom-centre anchor `(1020, 586)`, scale `0.9×0.9` on `BADGE_BOX 98×56` =
     `88.2×50.4`): `u ∈ [975.9/1280, 1064.1/1280]`, `v ∈ [535.6/720, 586/720]`.
   - Bottom-right car panel: `speedometer_number` (`@SDF4+0x3d22f8`, right-centre
     `(1147, 605)`, scale `0.8×0.9`, cap top `y = 576`), `2d_car_mph`
     (`@SDF4+0x37f7c4`, `32×18` at `(1164, 614)`), `2d_cardamage_front`
     (`@SDF4+0x37f1f8`, `175×26` at `(1065, 642)` -> left `x = 977.5`),
     `vehicle_model_driving` (`@SDF4+0x3d2080`, top-centre `(1020, 585)`),
     extended to right/bottom edges: `u ∈ [977.5/1280, 1]`, `v ∈ [576/720, 1]`.
   - Top-centre minimap (`2d_MiniMap_front` `@SDF4+0x380928`, `v < 0.27`) never
     intersects the lower dashboard (`v > 0.5`).
   - `_poly_hits_hud` uses the separating axis theorem on the finite
     projected hull and each closed rectangle. Contact counts as overlap.
4. **3D posed cockpit-arms keep-out & fist overhang (`cockpit/arms.py`,
   “Posed hand sweep” below):** Measured from `skel_ica` (`UPCB+0x7e10`, 46
   joints, inverse-bind quaternion at `0x7e40 + j * 0x70 + 0x50` and translation
   at `+0x60`, matching runtime skeleton `+0x80`) + `tanner_in_car_arms.matxml`
   (`SBMC 70134165f8d95a2d`, `VB 40f238b981e4da2d`, 2,343 verts, 3,598 tris)
   skinned with the steady-state runtime rest pose from `vm2-20261216-051712`
   (identical across spools 1, 2, 3, 6). Clenched-fist radial overhang outside
   the `0.177 m` vanilla rim is `0.0506 m` (`0.2276 m` R, `0.2248 m` L;
   `_ica_new_flesh2`: `0.0503 m` R, `0.0475 m` L), replacing fitted
   `POD_WHEEL_CLEAR = 0.04 m`. Each arm's 3 IK segments (hand, forearm, upper
   arm) are stored as seam-inclusive 3D convex hulls (446 verts, 868 tris total:
   `0` missed pixels against rigid-group IK across all 31 wheel-display cars;
   against per-bone blended skinning of the full 3,598-tri mesh, 18 missed pixels
   on sample 1 [all outside 16:9] and 43 on sample 2 [2 in-view], with `0` placed
   display pixels occluded in either sample), posed onto each car's Forza rim
   with `mod_hands.cpp::fix_arm`'s exact 2-bone IK (`posed_arm_triangles`), and
   rasterised directly into `pod_display`'s 256×256 depth buffer in **all**
   passes (`hands=True` by default), replacing fitted `POD_HAND_CLEAR = 0.13 m`.
   Full animated steering arm poses beyond the held rest pose and 360° rigid fist
   sweep remain unproven.
5. **Planar size-to-distance scaling (`angular_size=(w0, h0, d0)`):** Replaces
   both `WHEEL_DISPLAY_SCALES` (`1.5..0.6`) and `WHEEL_DISPLAY_SMALL_SCALES`
   (`0.5, 0.4`) with `k(s) = alpha * (s / d0)`, where `d0 = dist(eye,
   wheel_display_centre)` preserves the wheel display's planar width/height-to-distance
   ratio at `alpha = 1.0` (a tilted source display on the wheel has slightly
   smaller true foreshortened angular extent, e.g. Audi R10 #2 `20.19°` vs
   `22.19°`). A descending 64-step scan (`alpha = 64/64 .. 1/64`) finds the
   largest feasible `alpha <= 1.0` without assuming monotonicity (where binary
   search can skip feasible islands when a larger pod pulls in nearer support).
6. **Level eye horizon, open-cockpit detection (`_is_open_cockpit`), and cabin
   forward bulkhead (`_cabin_front_z`):**
   - `Driver.exe` `0x005b6324..0x005b63a0` sets cockpit eye height `p434 = eye.y`
     with a level `0.0°` horizon (`y = 0`, `v = 0.5`; matching Forza
     `CCamCockpit::vt[29]`). Requiring `rays[:, 1] <= 0.0` and all 4 bezel
     corners `<= 0.0` replaces fitted `POD_BELOW_EYE = -0.05` and eliminates
     the two pods whose upper bezel poked above the road horizon
     (`MAZ_16_B09_09` `+2 mm`, `PEU_10_908_11` `+6 mm` -> `0/31`).
   - Casting `+y` from `eye` against opaque LOD-0 cockpit triangles partitions
     all 31 wheel-display cars 31/31 (12 open-cockpit LMP/FLM/Furai ->
     `POD_OPEN_PASSES`, 19 closed coupes -> `POD_CLOSED_PASSES`), preventing
     closed cars from perching halfway over the windscreen on exterior
     `a_pillar`/`hood` (known edge cases: transparent glass canopies and
     localized overhead roll bars directly above the single eye ray).
   - Replacing fitted `POD_MAX_RANGE = 1.1` m: closed-cockpit support already
     excludes exterior nose/bonnet sections, so deep dashboards (`NIS_12_Skyline_03`
     at `1.160 m`, `NIS_46_FairladyZ_05` at `1.129 m`) no longer hit an
     artificial 1.1 m cap; on open-cockpit cars (`cowl=True`), candidate centres
     are bounded to the cabin tub's own forward bulkhead (`-hits[:, 2] <=
     _cabin_front_z`, measuring `0.80..1.26 m` across all 12 open-cockpit cars
     vs outer nose `2.06..2.95 m`), and per-pixel cowl background filtering cuts
     at `hits · n <= s + POD_DEPTH` inside `_pod_quad_support`.
7. **Exact frustum-clipped dash depth, DSF 16-bit quantisation guards, and
   remaining design choices (`TODO(fit, #505)`):**
   - `forza2dsf.POSITION_SCALE = 4096` puts DSF's signed int16 vertex lattice
     at `DSF_POS_STEP = 1/4096 m` (`0.2441 mm`), with worst-case 3D rounding
     displacement `sqrt(3)/2 * DSF_POS_STEP` (`0.2115 mm`) per surface and
     two-surface closure `sqrt(3)/4096 = 0.4229 mm` (24-bit Z-buffer ULP at
     `1.1 m` with `n = 0.1604 m` is `0.00045 mm`). `POD_QUANT_GUARD =
     POD_BEZEL_INSET = WHEEL_DISPLAY_LIFT = 4 * DSF_POS_STEP` (`0.9766 mm >
     2 * sqrt(3)/4096`) and `POD_SCREEN_LIFT = 8 * DSF_POS_STEP` (`1.9531 mm`,
     strictly `4/4096` ahead of the bezel front face) replace fitted
     `POD_LIFT = 0.004`, `POD_BACK_EXTEND = 0.005`, and literal `-0.0008`.
   - Previously, `pod_display` placed the pod from 256×256 raster-centre samples
     alone, allowing sloped cowl/dash triangles between pixel centres to clip
     in front of the bezel on **11/31** cars (up to `17.7 mm` on `PAN_11_LMP_03`,
     `5.0 mm` on `AUD_14_R10_10` and `ACU_66_ARX02a_09`, `4.9 mm` on
     `NIS_12_Skyline_03`). `_exact_frustum_bounds` (using a 16×16 screen-tile
     index `_build_tile_grid` and Sutherland–Hodgman clipping `_clip_tris_frustum`
     against the 4 bezel pyramid planes) computes exact minimum axial depth
     `d_min` across all candidate-overlapping support triangles (placing the
     bezel front at `d_min - POD_QUANT_GUARD`) and exact maximum axial depth
     `d_max` across visible support triangles (ending the housing back at
     `d_max + POD_QUANT_GUARD`), reducing dash/cowl front-clipping from
     `11/31 -> 0/31` (exact bezel clearance `+0.95..+1.39 mm` across all 31
     cars).
   - Only 4 pure design choices not determined by DSF/Forza data stay unchanged
     and marked `TODO(fit, #505)`: `POD_BEZEL` (`0.006`), `POD_DEPTH` (`0.15`),
     `POD_COWL_SUPPORT` (`0.5`), and `POD_COWL_BASE_FRAC` (`0.25`).

**Posed hand sweep (#505, confirmed-static).**

The 50.6 mm measurement above describes a 177 mm vanilla rim. On a Forza
wheel, `arms.posed_arms` uses the same `fix_arm` pose for the 868 rasterized
triangles and the two hand hulls (104 right and 108 left vertices). Only
the hands turn rigidly in this model. The forearms and upper arms still
contribute their posed triangles to the rest-view depth buffer.

For each posed hand vertex `p` in Forza space, wheel centre `C` and unit
steering axis `a` towards the driver, `displays._hand_sweep` gives
`z = (p - C) · a` and `r = |(p - C) × a|`. Both are invariant under rotation
about the column. A triangle's radial distance is a convex function of its
barycentric weights, so its maximum occurs at a vertex. The wheel-plane
disc therefore uses `max(R, r_hand)`, where `R` is the car's rim radius and
`r_hand = max(r)`. Only a missing pose (`hands=False`) uses the old
`R + 50.6 mm` fallback.

**Depth check.** We also solved all 31 cars with the outer silhouette of the
full 360° rigid sweep, retaining each vertex's axial position. In a plane
one unit of axial depth from the eye, the circle at axial depth `d` projects
to a circle with centre `-eye_perp / d` and radius `r / |d|`, where
`eye_perp` is the driver's transverse offset from the column. At each axial
slice the furthest point of a hand hull lies on an edge. Along a projected
edge the circle centre and projected transverse vertex vector interpolate
linearly. For each ray, squared radius minus squared distance to the circle
centre is thus quadratic in edge fraction. Test the endpoints and any
interior maximum on the 624 hand edges, together with the rim disc.
The simpler wheel-plane mask selected **identical housing vertices on 31/31**
with the same camera, passes and size search. The masks can differ away
from those placements. This checks a rigid sweep at the solver eye, without
modelling hand release, regripping or moving forearms.

**Roster, millimetres.** Scanned 552 FM4 and 167 FH1 cached cockpit carbins
with the merged FM4 database and host-free cameras. Of 44 wheel displays,
13 also have dash displays. All 31 wheel-only pods placed clear of the HUD
before and after. Values below are rounded to 0.001 mm after solving.
The same 868 posed triangles went to the rasterizer on every car before
and after (bitwise comparison). On Ocean the median cost of posing and
computing the guard rose from 0.449 to 0.481 ms per wheel over 25
alternating passes of the 31 wheels.

| Car | R | r_hand | r_hand − R | min z | max z |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ACU_66_ARX02a_09` | 115.561 | 166.780 | 51.219 | -41.475 | 121.415 |
| `ACU_66_JHARX02a_09` | 115.561 | 166.780 | 51.219 | -41.475 | 121.415 |
| `AST_007_AMRLola_09` | 118.510 | 170.153 | 51.643 | -38.931 | 121.408 |
| `AST_009_AMROne_11` | 110.686 | 161.912 | 51.226 | -41.475 | 121.415 |
| `AST_6_AMRLola_11` | 118.510 | 170.153 | 51.643 | -38.931 | 121.408 |
| `AUD_14_R10_10` | 132.739 | 183.937 | 51.199 | -41.475 | 121.415 |
| `AUD_2_R10_08` | 132.739 | 183.937 | 51.199 | -41.475 | 121.415 |
| `AUD_2_R15TDI_09` | 124.386 | 175.594 | 51.208 | -41.475 | 121.415 |
| `AUD_2_R15_11` | 123.417 | 174.626 | 51.209 | -41.475 | 121.415 |
| `CHE_55_FLM09_10` | 123.448 | 175.179 | 51.731 | -38.067 | 121.123 |
| `CHE_89_FLM09_10` | 123.448 | 175.179 | 51.731 | -38.067 | 121.123 |
| `CHE_99_FLM09_10` | 123.448 | 175.179 | 51.731 | -38.067 | 121.123 |
| `HON_18_NSX_05` | 166.267 | 218.082 | 51.816 | -34.766 | 118.970 |
| `HON_33_Lola_11` | 123.876 | 175.577 | 51.702 | -38.389 | 121.243 |
| `LEX_1_SC430_10` | 146.159 | 197.952 | 51.793 | -37.066 | 120.660 |
| `MAS_MC12Corsa_08` | 169.054 | 220.810 | 51.756 | -37.635 | 120.939 |
| `MAZ_16_B09_09` | 121.284 | 173.033 | 51.749 | -37.853 | 121.035 |
| `MAZ_16_B09_10` | 121.284 | 173.033 | 51.749 | -37.853 | 121.035 |
| `MAZ_Furai_08` | 119.077 | 170.889 | 51.813 | -34.797 | 118.710 |
| `NIS_12_GTR_10` | 166.458 | 217.625 | 51.167 | -41.472 | 121.416 |
| `NIS_12_Skyline_03` | 164.511 | 216.326 | 51.815 | -36.405 | 120.277 |
| `NIS_23_GTR_08` | 166.458 | 217.625 | 51.167 | -41.472 | 121.416 |
| `NIS_24_GTR_08` | 168.057 | 219.223 | 51.166 | -41.475 | 121.415 |
| `NIS_3_FairladyZ_03` | 162.512 | 214.260 | 51.748 | -34.886 | 117.637 |
| `NIS_3_GTR_08` | 166.655 | 217.822 | 51.167 | -41.475 | 121.415 |
| `NIS_46_FairladyZ_05` | 163.161 | 214.874 | 51.713 | -34.903 | 117.111 |
| `PAN_11_LMP_03` | 160.677 | 212.469 | 51.792 | -37.040 | 120.642 |
| `PEU_10_908_11` | 118.214 | 169.764 | 51.550 | -39.604 | 121.544 |
| `PEU_9_908_09` | 118.256 | 169.806 | 51.550 | -39.604 | 121.544 |
| `TOY_25_SC430_08` | 146.159 | 197.952 | 51.793 | -37.066 | 120.660 |
| `TOY_6_SC430_08` | 146.159 | 197.952 | 51.793 | -37.066 | 120.660 |

Only `LEX_1_SC430_10` moves. Its old lower-left bezel corner falls in
pixel (147, 149) of the 256² search buffer. That pixel's centre ray crosses
the wheel plane 50.985 mm outside the rim, beyond the old guard and inside
the posed 51.793 mm overhang. The depth-preserving sweep also rejects
that sample. This predicts rejection by the solver's corner-pixel test.
It does not establish visible clipping in a straight-ahead view.
The replacement's closest tested
sample is 57.614 mm beyond the rim. The screen moves from right to left,
107.3 × 52.5 to 75.9 × 37.2 mm at 1.079 to 0.828 m from the eye
(`alpha` 26/64 to 24/64). Both Toyotas with the same steering geometry,
all GT-Rs, the Skyline, FLM09s, small LMP wheels and Panoz keep their
placements. Repeating the comparison for the alternate cache-only camera
travels on the R15 and Honda Lola also leaves both placements unchanged.

**Paired builds.** `out/base505` and `out/after505`, cache-only, one worker.
`out/rc/pod505` found only the Lexus changed (score 4.758 both ways, no
new findings). The added cockpit region changes in day and dark, with
cabin changes through the glass in rear three-quarter (6.4%), front
(4.9%) and front three-quarter (4.5%) views in day and day-lit.
`HON_33_Lola_11`, `NIS_12_GTR_10`, `PAN_11_LMP_03` and the non-pod
`MER_CL65AMG_10` have identical drawn data. The four housing dimensions
and support choices above and `dsf_dial_bezel` colour remain under #505.

**Confirmed-runtime, Lexus #1 SC430.** Ocean DriverEye with HUD, ID 1,
`ocean-20261227-040430` (before, shots 17/21/27) and
`ocean-20261227-041153` (after, shots 20/23/30). The single-car packages
used the same vehicle chunks as the five-car builds. At 0, 80 and 160 mph
the relocated display is visible left of the wheel, clear of the hand,
the hint text and the resource bar in the sampled frames.

**Translated camera survey (#505, `a2281db8`, offline).** Scanned the 719
cached cockpit carbins (552 FM4 including DLC and 167 FH1) with the merged
FM4 database. Of 44 steering-wheel displays, 13 also have dash displays.
All 31 wheel-only cars placed without the under-HUD fallback before and
after. Across the 719, default host-free handling gives 125/150/175/190/200/225
mm of travel on 5/111/344/4/254/1 cars respectively (including the host
fallback for Leaf and Roadster S without a stock combustion engine).
The 31 pods use 150/175/200 mm on 13/16/2 cars. All 31 have 70° to 100° FOV.

Reprojecting all four solver bezel corners at the parked and full-speed
eyes gives the following signed minimum viewport margins on the 1280×720
canvas. These five cars are limited horizontally at both aspects.

| FM4 car | Travel mm | Rest px, before → after | Speed px, before → after |
| --- | ---: | ---: | ---: |
| `AST_007_AMRLola_09` | 150 | 4.55 → 42.12 | −37.07 → 34.71 |
| `AST_6_AMRLola_11` | 150 | 0.20 → 40.28 | −45.72 → 31.56 |
| `HON_33_Lola_11` | 150 | 18.92 → 68.15 | −143.34 → 4.36 |
| `MAZ_16_B09_09` | 175 | 45.51 → 139.03 | −200.43 → 22.36 |
| `MAZ_16_B09_10` | 175 | 97.08 → 163.10 | −87.99 → 28.39 |

All five screens shrink. The other 26 placements including `PAN_11_LMP_03`
are identical. At both vanilla aspects, viewport crossings drop from 5 to
0 at speed and stay at 0 at rest. Minimum near clearance across the 31
rises from 12.16 to 35.66 mm. At 16:9 both old Mazda bezels hit the HUD
(2009 at `s = 1`, 2010 at `s = 0.9` despite two clear endpoints).
Both aspect sweeps now clear every HUD rectangle, with no 4:3 hit before.
The separate Enhanced 4:3 mod scales horizontal FOV to 52.5° through 75°
(213.904 mm near at rest). In both sets of placements it clips 19 screen
faces at rest and 15 at full speed. Re-solving with that extra projection
reduced the angular size on 23 cars and forced `AUD_2_R10_08` into the
under-HUD fallback, overlapping the vanilla 16:9 HUD at **both** endpoints.
The shipped solver therefore checks only the two vanilla projections.

**Cache-only build check.** `port_batch.common` calls `fm4_dlc.disable()`
in this mode. The merged database still supplies DLC car data, but
`handling_dsf.ranked_hosts` sees the disc-only default database. Travel
changes for 56/719 cars, including two pods. `AUD_2_R15_11` (200 → 175 mm)
keeps its placement. `HON_33_Lola_11` (150 → 175 mm) now needs a 20.2 × 19.8 mm
screen. At speed the solver bezel clears by 0.14 px (was −328.40 px),
the packed inset rim by 1.61 px and the live display by 28 px. The near
margin goes from −6.48 to +58.23 mm. The same five placements change and
all 31 clear both vanilla HUDs with either donor ranking.

**Confirmed-runtime, 16:9.** `AST_6_AMRLola_11` in DriverEye with HUD,
Ocean runs `ocean-20261226-222746` and `ocean-20261226-223507`, held at
0, 85 and 165 mph by the probe. At the highest setting the right edge of
the original readout runs off screen. The revised readout and both banks
of shift lights fit. At rest the smaller screen is visible in the same view.

**Earlier fixed-eye projection survey, 703 non-stub cockpits (production merged FM4/DLC DB; 44 with
`digital_gauge` on `steering_wheel`, 31 wheel-only requiring pods — including DLC
`AUD_2_R15_11` with its 5,500 rpm redline and speed+tach):**

| Metric (exact reprojection across 31 wheel-only cars, production DB) | Before #505 (`pre-#704`) | After #704 (`master`) | After follow-up (#505) |
| --- | ---: | ---: | ---: |
| Wheel-only pods placed | 29 / 31 | **31 / 31** | **31 / 31** |
| Placed `under_hud` flag | 6 | **0** | **0** |
| 16:9 viewport crossings (face / bezel) | 9 / 9 | **0 / 0** | **0 / 0** |
| Active near-plane crossings (`-z < 0.1604 m`) | 0 | **0** | **0** |
| Rest `70°` HUD intersections vs `HUD_RECTS` (face / bezel) | 18 / 19 | **0 / 0** | **0 / 0** |
| Dynamic speed-FOV (`70–100°`) HUD bezel crossings | 18 | 7 | **0** |
| Vanilla 4:3 (`70–100°` hFOV, `55.41–83.58°` vFOV) viewport / HUD crossings | 9 | 0 / 7 | **0 / 0** |
| Upper bezel above level eye horizon (`y > 0`) | 2 | 2 | **0** |
| Dash/cowl triangles clipping in front of bezel (`clear < 0`) | — | 11 (max `17.7 mm`) | **0** (`+0.95..+1.39 mm`) |
| DSF Enhanced 4:3 face crossings (`52.5°` / `60°` hFOV; open under #505) | 20 / 13 | 21 / 17 | **19 / 13** |
| Clear of 3D posed arms in all passes | fallback only (`POD_HAND_CLEAR` 13 cm disc) | **31 / 31** | **31 / 31** |
| Remaining `TODO(fit, #505)` constants in `displays.py` | 15+ | 8 | **4** |
| Non-wheel-display cars changed | — | **0** | **0** |

**Confirmed-runtime (VM 1 with `-Ui` live HUD, `-HoldMph '0,35,70'`, and `dsfcars.asi` `[hands]` + `[dash]`:**
`vm1-20261221-155858` before vs `vm1-20261221-160232` after on `NIS_12_GTR_10`, `AST_009_AMROne_11`, `PAN_11_LMP_03`, `AUD_14_R10_10`; plus earlier `#704` VM 2 runs `vm2-20261216-105057`..`-120212`**):**
- `AST_009_AMROne_11` (`observe-08..10` vs `observe-08..09`): pod grows `+66%` (`a=0.453 -> 0.750`) and rises cleanly above the Aston Martin brand badge at 0, 34, and 68 mph with zero overlap across the speed-FOV sweep.
- `AUD_14_R10_10` (`observe-19..20`): eliminates the `5.0 mm` silver-fender cut on the lower-right bezel corner and grows `+45%` (`a=0.344 -> 0.500`), cleanly above `~ HINT`, boost bar, and left hand.
- `PAN_11_LMP_03` (`observe-14..15`): eliminates the `17.7 mm` cowl slice on the right cowl and moves `+83%` larger (`a=0.188 -> 0.344`) onto the left cowl beside the mirror, cleanly above the cowl and `~ HINT`.
- `NIS_12_GTR_10` (`observe-03..05` vs `observe-03..04`): lifts to the right dash brow, cleanly clear of the Nissan brand badge, right hand, and A-pillar roll-cage bar across 0, 34, and 68 mph.
- Offline `render_compare diff` (`out/rc/pod-505`, 6 cars): all 5 wheel-display cars (`AST_009_AMROne_11` `2.425 -> 1.800`, `AUD_14_R10_10` `2.665 -> 2.420`, `PAN_11_LMP_03` `4.198 -> 4.148`, `NIS_12_GTR_10` `5.002 -> 5.002`, `NIS_12_Skyline_03` `2.750 -> 2.750`) changed strictly in cockpit/pod regions with 0 new issues (`AST_009` and `AUD_14` each cleared their `"covered by something Forza's hasn't"` finding); non-pod control `MER_CL65AMG_10` is byte-identical (`1 unchanged`).

DSF Enhanced's 4:3 mode with `FOVScaling=1` remains a separate case under
#505. Its horizontal FOV narrows to 52.5° at rest, compared with vanilla
4:3 at 70°. The fixed-eye survey above counts the resulting crossings.

## Cameras

Confirmed-static and confirmed-runtime. `cameraselection.lua` cycles `Normal`
(chase), `DriverEye` (cockpit), `Bonnet`, `Bumper`; `Driver.exe` `FUN_0065F640`
maps these to modes 1, 4, 9, 3. `FUN_0088DF80` mounts: `0x10`/`0x12` VO3D
`p327..329`, `0x11` `p300..302`, `0x13` `p394..396`, `0x14` head camera, `0x18`
`p535..537`, `0x19` `p549..551` (others: type-16 UPVH records, unused in
vanilla).

Measured in game (car frame origin = ground under model origin,
`ground = highest_hub_y - host p360`):

| Mode | Position over ground (+z forward) | Vanilla usage |
| --- | --- | --- |
| `Bonnet` | `(p535, p536 + 0.30, p537)` | 140 cars set `p536`/`p537` |
| `Bumper` | `(p327, p328 + 0.30, host_z + p329)` (0.78 m up) | None set |
| `Normal` | `p300..302` | Chase mount |
| `DriverEye` | `(marker47.x - p430, p431, -p432)` (model space) | Head camera |

**Bonnet camera fix (`convert/vehicle_cameras.py`):** Vanilla role-63 markers
sit on the windscreen centre line 57% up, with Bonnet at `marker + (0, 0.058, 0.085)`,
clearing the body below by 0.09–0.26 m (median 0.12 m). Leaving host `p535..537`
placed 5/40 ports inside the cabin (M3 E30, S65, S5S Raptor, Agera, LFA). The
converter ray-casts Forza `glassF` at centre/57% up, adds `(0, 0.058, 0.085)`,
and raises to >=0.09 m clearance above the body. 40-car survey: 5 blocked -> 0;
bonnet line median 17.5° (vanilla 16.3°; Bonnet looks 2° up globally). Logged
in-game cameras match to the millimetre.

**Interior draws only with head camera near the collision hull (#255,
confirmed-runtime):** FH1 Tour Bus (`BUS_TOUR_12`, host 246, DriverEye at
`z = 6.467`) drew no cockpit even though `IsInteriorLoaded` was true; MODL part
boxes had no effect. Moving only `p432` back to `z = 5.66` or expanding the
collision hull onto the Forza body (#276: radius `5.24 -> 7.43 m`, front
`4.94 -> 7.59 m`) restored the cockpit. Only the bus exceeded vanilla's furthest
eye (`z = 5.64`, ID 201).

## Driver's hands and the steering wheel

Confirmed-static and confirmed-runtime.

**What places the cockpit hands:** One rig for every car, posed in a `0xD8`-byte
per-player driver object (`FUN_005743E0`, pool `FUN_00573110`) from the steering
marker (`FUN_0088E310` role `0x2F`: position -> `spec+0x37E0`, column direction
-> `spec+0x37F0`):

- Anchor `A = marker + (0, p538, p559)` (`spec+0x34D8`/`spec+0x352C`,
  `spec + 0x2C70 + 4 * id`).
- Steering angle comes from animation state (`FUN_005756E0`, including fixed
  `±1.7456 rad` hand-over-hand lock); `FUN_00514150` builds the rotation about
  the column through `A`, copied by `FUN_00573E10`.

Perturbation experiments in game proved:

| Perturbation | Hands | Wheel |
| --- | --- | --- |
| Marker `y −10 cm` | Down 10 cm | Down 10 cm (hands stay on rim) |
| Hinge `y −10 cm` | Stay | Up 10 cm (hands below rim) |
| Marker quat / hinge axis `+20°` | No change at rest | No change at rest |
| `p538` / `p559` change | Move with `A` | Move with `A` (hands stay on rim) |

Thus hands sit at `A + H` and skinned wheel at `A + R(v - hinge)`. Vanilla cars
match by construction (146 cars: rim radius median `0.176 m`, column 24°, hinge
at `(0, 0.469, 0.428)` in seat frame). Forza's `CarAttribs.xml`
`DriverHandsOffset` is uniformly `wheel_centre + (0, -0.41, +0.42)`
(`DriverHandsScale = 1`, `Use10_2Animations = 0`) and unused.

The [current rules](#current-rules) cover the header pivot, geometry
fallback and hand parameters. The reported upside-down WRX wheel did
not reproduce in game. In matched side views the CL65's chase hands
matched vanilla host 279 (#68).

## The driver in the chase views

Confirmed-runtime. The full/exterior entries draw Forza's main-carbin
`steering_wheel`, which Forza models up to 17 cm away from the cockpit wheel
(Skyline 17 cm, S5S Raptor 15, Supra 10, 370Z 9, TT RS 8).

**Fix (`cockpit.align_main_wheel`, updated by #86):**

- `main_wheel_points` excludes `fm.ALPHA_TESTED` hub decals (which `cut_alpha_tested`
  turns into dense hub vertices that pulled fits inward on XKR-S, Camaro ZL1,
  M Coupe).
- `fit_rim_circle` fits a Kasa least-squares circle starting from the cockpit
  wheel's axis (avoiding coarse 16-sided rim drift on E36 M3 and column skew on
  Boss 429) and transforms the main wheel onto the cockpit wheel at Forza's size.
- Same-vehicle stub hosts (Express, F-350, Taurus SHO): `cockpit.host_wheel` fits the host
  interior's skinned wheel and aligns/skins the main wheel to it (Taurus SHO's
  main wheel uses `blur_lip`, which `CCarBodyModel` substitutes with `missing` -> flat dark trim,
  #431).
- Roster check (`ring_error` 16 angle bins, 555 cars): hub offset median
  `0.13 -> 0.04 cm`, worst `5.46 -> 0.84 cm`, >1 cm `13 -> 0`.
- *Note:* Aligning the main wheel pulled it off Forza's LOD-1 dash on >126 cars
  (#410/#429); resolved by drawing the LOD-0 cockpit cabin in exterior views
  ("Forza's LOD 0 is the lod0 carbin and the cockpit carbin").

## The driver's seat follows the wheel

Confirmed-runtime (PR #29; PR #16's hinge survey had only checked the cockpit
rig). Seat-marker perturbation runs on vanilla 147/136/124 proved the chase-view
full-body driver is one animated rig rooted at the role-10 seat marker — moving
the seat moves the hands with it (correcting an earlier misreading).

**Vanilla relation (`dsff driver_survey vanilla`):** On 138 of 147 vanilla cars,
the steering marker sits at `VANILLA_MARKER_FROM_SEAT = (0, 0.469, 0.428)` in
the seat marker's frame within 1 cm (within 2 cm on all except 202 and bus 243;
frame tilted by host seat tilt 0° or −5°). Placing the seat under the Forza eye
left hands up to 24.3 cm off the rim (Mustang Boss 429 10.5 cm; 468/562 cars >3
cm).

**Fix (`cockpit.patch_seats`, `seat_for_marker`, `roof_drop`, #509):**
Replaces PR #90's eye-fitted `seat_anchor` (`pr90_grips`, `grip_shift`,
`MAX_SEAT_SHIFT`, `MAX_HAND_ALONG`, `SEAT_FIT_TOLERANCE`, `SEAT_SCALE_RANGE`)
with DSF's own `seat_for_marker` relation on the steering marker (role `0x2F`,
last record), mirroring the passenger seat (role 11).

- **Occupant rig selection & measured head/crown geometry (confirmed-static + confirmed-runtime):**
  - **VSCT byte `+3` rig switch (`Driver.exe` `0x008DA1FD` -> `0x008DDFD9` ->
    switch at `0x00567FB9`, jump table `0x00568164`, static anim-set globals
    `0x01215458..0x01215464`):** `0` -> `DriverSport` (`0xE6305618`, 526 ports),
    `1`/`2` -> `DriverSaloon` (`0x452B5315`, 174 ports), `3` -> `DriverTruck`
    (`0xE828471E`, 1 port `BUS_TOUR_12`), `4` -> `DriverSport_t` (`0x4530568C`,
    20 ports including `TVR_Cerbera_98`, `MCL_F1_93`, `LAM_Miura`, `LAN_Stratos_74`).
  - Full-body male skeleton (`character_global.fchunk` `UPCB+0x4BE0` / `NONR+0x4C30`,
    60 joints): joint 5 `Head` inverse bind `q=(-0.49992, -0.50007, -0.50000, 0.50002)`,
    `t=(-1.61474, -0.00929, -0.00012)` -> bind position
    `(-0.00008, 1.61474, +0.00902)` (agrees with direct `skin[5]` to `0.003 mm`).
  - John Tanner's player mesh (`Challenges.sp` entry #0 `CHAR`,
    `john_tanner_gm.matxml`, 5,299 vertices, 1,990 rigid joint-5 vertices above
    `bind_j5.y`): bind crown `v[1665]` at `(-0.00009, 1.78613, +0.05472)`
    (`+17.14 cm` Y, `+4.57 cm` Z above `Head` bind).
  - Runtime seated poses (`dsfcars.asi [hands] debug=1`, runs
    `vm2-20261216-051712` and `vm2-20261216-064437`, exact 3D Qhull positive-Y
    upper convex hulls stored per rig in `cockpit/occupant.py`):
    - `DriverSport` (`E6305618`, n=15 across hosts 226/211/228): mean `Head`
      `(0.0007, 0.6648, -0.0823)`; posed mesh crown peak `(-0.0043, 0.83906, -0.0407)`,
      221-vertex 3D upper convex hull across all 15 idle poses; fists relative to
      `VANILLA_MARKER_FROM_SEAT` at `((0.1588, 0.1000, 0.0487), (-0.1583, 0.0994, 0.0492))`
      (`0.193 m` from `RIG_COLUMN = (0, 0.448, -0.894)`, `BODY_GRIP_OUT = 0.017 m`
      outside a vanilla `0.176 m` rim, matching `kBodyCircle`).
    - `DriverSaloon` (`452B5315`, n=6, host 136): mean `Head` `(-0.0004, 0.6715, -0.0742)`,
      complete posed mesh crown peak `(-0.0021, 0.84637, -0.0258)`, 157-vertex upper
      hull; mean fists differ from `DriverSport` by `1.07 mm` (left) and `1.09 mm` (right).
    - `DriverTruck` (`E828471E`, n=41 across `051712`+`064437`, host 246): mean
      `Head` `(0.0003, 0.7899, +0.0215)`, posed crown peak `(-0.0069, 0.96472, +0.0434)`,
      273-vertex upper hull; 9-and-3 fists `((0.2033, 0.0066, 0.0427), (-0.2023, 0.0060, 0.0421))`
      (`103.5 mm` from `DriverSport`, `0.205 m` from `RIG_COLUMN`).
    - `DriverSport_t` (`4530568C`, n=35 steady across hosts 126/215/217/224, run
      `vm2-20261216-064437`): static reclined pose for Reflections' lowest-roof
      supercars, `Head` `(0.0000, 0.6177, -0.1139)` (`-4.7 cm` lower and `-3.2 cm`
      further back than `DriverSport`), posed crown peak `(0.0000, 0.79170, -0.0792)`,
      139-vertex upper hull; fists `((0.1341, 0.1208, 0.0553), (-0.1452, 0.1053, 0.0462))`.
  - Vanilla fleet check (`dsff driver_survey vanilla`, per-rig upper hull): all
    143 closed vanilla cars clear their rig's posed head hull by at least
    `+5.5 cm` (car 205, median `+13.0 cm`, 5th pct `+7.1 cm`; 4 open-top).
- **Physical roof bound (`roof_drop`):** Pure `seat_for_marker` without a roof
  check poked Tanner's hair through the exterior roof in game (`vm2-20261216-045218`)
  on `BEN_7_Speed8_03` and `LAM_DiabloSV_97`, while `AUD_3_R18TDI_11`,
  `KOE_CCX_06`, `JOS_JT1_10` and `SUB_WRXSTi_11` were clean. `roof_drop` tests
  every vertex of the host rig's posed head upper convex hull (`crown_hull`,
  rotated by `seat_quat`, rejecting non-finite triangles) vertically against
  Forza's outer exterior body (`car.body` minus `MAIN_CABIN` at `opts.exterior_lod`,
  taking `max(ys)` above `head.y` so interior headliners/roll cages don't
  false-trigger). If no exterior triangle lies above the crown peak (`crown_hull[0]`),
  the car is open-top/open-cockpit (so rear roll hoops behind the head on open
  LMPs like `POR_16_RSSpyder_08` do not trigger a drop). Otherwise `seat.y`
  drops by `max(0, -min_clear)`, leaving `0.00 mm` penetration across all 1,990
  rigid head vertices × all logged poses against the clean exterior (`kind 2`
  LOD 1; the damageable full entry `kind 0` mask 4 draws coarse LOD 3, which
  facets `0.5–6.0 mm` lower on the 4 curved LMP/supercar roofs).
  Confirmed-runtime (`vm2-20261216-055055` vs before `vm2-20261216-034347` and
  pure `vm2-20261216-045218`): `BEN_7_Speed8_03`, `LAM_DiabloSV_97` and
  `AUD_3_R18TDI_11` have zero hair poking through the roof in left/right/front
  views with both hands cleanly on the steering wheel rim.
- **721-car roster survey (718 converted cockpits + 3 retained same-vehicle
  placeholder interiors, vs PR #90 `seat_anchor`, exact submitted per-rig code):**
  - 3 same-vehicle placeholder cockpits (`CHE_Express2500Cargo_05`,
    `FOR_F350SuperDuty_08`, `FOR_TaurusSHO_10`, all `DriverSaloon`) keep the
    host's vanilla interior (`cf = None` in `conversion.py`) and skip
    `patch_seats` (seat delta `0`).
  - Across the 718 converted cockpits (526 `DriverSport`, 171 `DriverSaloon`,
    20 `DriverSport_t`, 1 `DriverTruck`), 714 sit at exact `seat_for_marker`
    (modeled-wheel `turn_off == 0.00 cm`); only 4 trigger `roof_drop` (all
    `DriverSport`): `BEN_7_Speed8_03` (`1.835 cm`, rise `+5.86 -> +4.03 cm`,
    modeled-wheel `turn_off 1.803 cm`, `asi_move 9.23 cm`), `LAM_DiabloSV_97`
    (`1.281 cm`, `+5.37 -> +4.09 cm`, modeled-wheel `turn_off 1.211 cm`,
    `asi_move 5.73 cm`), `AUD_3_R18TDI_11` (`0.512 cm`, `+5.38 -> +4.87 cm`,
    modeled-wheel `turn_off 0.512 cm`, `asi_move 12.71 cm` from its narrow LMP1
    yoke), and `KOE_CC8_02` (`0.229 cm`, `+3.96 -> +3.73 cm`, modeled-wheel
    `turn_off 0.220 cm`, `asi_move 4.55 cm`). Lowest clear closed cars:
    `FER_F40Competizione_89` (`+0.77 cm`), `LOT_Esprit_02` (`DriverSaloon`,
    `+1.57 cm`), `TVR_Cerbera_98` (`DriverSport_t`, `+4.91 cm`).
  - Seat vertical delta (718 converted cockpits): 543 raised (median `+1.92 cm`,
    max `+5.89 cm` `JOS_JT1_10`), 166 lowered (median `-0.99 cm`, min `-4.89 cm`
    `CHE_BelAir_57`), 9 within `0.5 mm`; overall median `+1.38 cm`.
  - Modeled-wheel chase `steering_axle` across 718 converted cockpits (per-rig
    `BODY_GRIPS` + `BODY_GRIP_OUT`): modeled-wheel `turn_off` drops from median
    `1.81 cm` / p90 `4.91 cm` / max `6.000 cm` (`BEN_7_Speed8_03`) to `0.00 cm`
    on 714 cars (max `1.803 cm` on `BEN_7_Speed8_03`; built-archive fitted
    wheel measurements via `dsff steering_axle` differ slightly where the fitted
    main-carbin wheel centre shifts, e.g. `2.984 cm` on `AUD_3_R18TDI_11`);
    full-lock `asi_move` drops from median `4.64 cm` / p90 `9.82 cm` / 41 cars
    `>12 cm` to median `3.18 cm` / p90 `7.45 cm` / 13 cars `>12 cm` (max
    `26.80 cm` `BUS_TOUR_12`, down from `30.50 cm`).

## The steering wheel turns about its hub

Confirmed-static and confirmed-runtime (PR #90).

**Cause:** Any in-plane `hand_shift` moved the hinge off the hub, causing the
hub to orbit by `2 |shift| sin(angle / 2)` when turning (Buick Regal GNX: 3.2 cm
shift -> 4.5 cm swing at 90°).

**Why the game's grips aren't per-car data (Ghidra):** `FUN_005743E0` reads only
the steering marker (`spec+0x37E0/+0x37F0`), `p538`/`p559`, and the vehicle's
VSCT record (`FUN_0086C5B0`, keyed by spool ID): bytes `+0x18`/`+0x19` pick two
of 7 gear-shift animation hashes at `DAT_00F08024` (`2614F404`, `2614F404`,
`3715F405`, `2225FB4E`, `3109045A`, `41104D45`, `8AC4BCAD`; index 7 = 0), and
`+0x1A` sets a neutral-shift flag (`driver+0xCE`, 57 vanilla cars; checked in
`FUN_00574A10`/`FUN_00575150` against gear at `driver+0x58` from
`FUN_008AD7F0`). Per frame, `FUN_005756E0` queues hashes and named graph
parameters (`FUN_00575AF0(hash, float)`, e.g. `0x726F64CA`), handed by
`FUN_00573E10` to `FUN_0085E010` / `FUN_0085E180` (parameter table `+0x8C/+0x90`).
No parameter carries wheel size; grip radius is baked into the animation clips.

**Fix:** `hand_shift` moves the hinge and marker along the column only (so the
wheel turns about its hub). (`hand_wheel_scale` was later removed by PRs
#118/#126 below, and PR #90's `seat_anchor` was replaced by `seat_for_marker` +
`roof_drop` in #509.)

**`dsff steering_axle` roster survey:**

| Archive | Cockpit hub off turn line | >0.5 / 1 / 2 cm | Axis vs rim normal |
| --- | --- | --- | --- |
| Vanilla (146) | median 0.03 cm, p90 0.35 | 13 / 10 / 1 (School Bus) | median 0.4° |
| Before (`out/final4`, 573) | median 1.91 cm, p90 4.97, max 11.2 | 497 / 424 / 272 | median 0.2°, max 1.9° |
| After (hub-only, 573) | median 0.01 cm, p90 0.01 | 6 / 4 / 1 (culled-mesh refit) | median 0.2°, max 1.9° |

Confirmed-runtime at full lock on Buick Regal GNX (turns cleanly on its axle).

## Hands on Forza's rim

Issue #99, PR #118. Moves cockpit hands onto each car's unscaled Forza rim via
`dsfcars.asi [hands]` (`tools/asi/src/mod_hands.cpp`).

**Cockpit arms RE (confirmed-static):**

- Class vtable `0x00DE3D38`, ctor `FUN_00566F20` (`0x3A4` bytes). Character
  manager (`FUN_0055AF30`, `[engine+0x2A8]`) holds two at `+0x10` (one per local
  player). `FUN_0055A350` -> `FUN_005672B0` attaches to player vehicle (`+0x348`)
  with two models from `FUN_00559F50` selected by VSCT byte `+3` (`3` vs
  `0/1/2/4`): `+0x340` anim graph, `+0x344` drawn model.
- Each frame (only while `DriverEye` is active, caller `0x0087A695` in
  `FUN_0087A5D0` -> `FUN_005676B0`, `FUN_0087A6A0` -> `FUN_00566FD0`):
  - `FUN_005676B0` evaluates graph (`+0xD4`, skeleton `+0xD8`) via `FUN_008609C0`
    (call at `0x005676FF`) into global pose buffer `0x01214400` (64 × `0x20`-byte
    transforms: quat `(x, y, z, w)` + translation, already composed with inverse
    bind). `FUN_00BCA840` builds them from local pose; skeleton stores per joint
    `j` at `+0x54 + 0x70*j`: parent index, name hash (`FUN_00BC9340`:
    `byte[i % 4] += char[i]`), inverse bind at `+0x2C`.
  - Lerps steering matrix (`+0x44` prev, `+4` cur, written by `FUN_00573E10`)
    into `+0x360`; joint 1's rotation times that matrix turns the car's wheel
    (`FUN_00875A50`).
  - `FUN_00566FD0` counter-turns releasing arms (joints 24..45 by `+0x34C`,
    2..23 by `+0x350`) and draws via `FUN_0055FAE0` (the 4 `FUN_0055FAE0` sites
    `0x0055FF55`, `0x0056726D`, `0x00568C1E`, `0x00580536` never draw queued
    occupants). No arm IK exists in the exe (only ped feet `FUN_0057F5B0`).
- **Skeleton (confirmed-runtime, `[hands] debug=1`):** 46 joints rooted at wheel
  (`0` root, `1` wheel at `A`; `2` `RightHand` + 15 fingers -> `RightForearm` ->
  `RightForearmRoll` -> `RightArm` -> `RightArmRoll`/`RightElbow`/
  `RightShoulder`; `24` `LeftHand` mirror). Fists sit on a `0.177 m` circle
  about `A` (normal 26.6° up; left `(0.140, 0.099, 0.044)`, right
  `(-0.133, 0.105, 0.050)`, 52°/49° from top) at rest and full lock; only
  hand-over-hand leaves the circle (12.6 cm).

**Fix:** Converter writes unscaled rim into unused VO3D slots (`0x00F3E450`):
`p95` = radius, `p87` = centre offset from steering marker along column
(`cockpit.grip_params`). `mod_hands.cpp` wraps `0x005676FF`, moves each fist
onto the nearest rim point (capped at `max_move_mm`), solves 2-bone IK keeping
shoulder fixed and bend plane/bone lengths intact, and fades out hands >4 cm
from both circles (0 past 9 cm) and by release weights (`+0x34C`, `+0x350`).
`hand_wheel_scale` removed. Roster (570 cars): cockpit grips land at `0.0 cm`
(vs median 1.31 / worst 6.81 cm unscaled); confirmed-runtime on Regal GNX, Mini
65, ARX-01b.

## Hands in the chase views

Issue #117, PR #126. Extends `dsfcars.asi [hands]` to the full-body occupant
(chase/side views and AI drivers), removing chase-wheel scaling so both views
draw Forza's wheel at its true size.

**Full-body occupant RE (confirmed-static):**

- Pool in character manager `[[0x00FE7228]+0x2A8] + 0x8B540` (`FUN_0055A250` ->
  `FUN_0055B2D0`): `0x90` items of `0x39C` bytes from `+8`. `FUN_00567E60`
  initializes `+0x00`/`+0x40` seat marker matrix (`FUN_00561BF0`), `+0x360`
  vehicle, `+0x364` seat (`0` = driver), `+0x368` anim set (`DriverSport`,
  `DriverSport_t`, `DriverSaloon`, `DriverTruck`).
- `FUN_00569120` -> `FUN_00568590` (skips player occupant in cockpit modes 3, 4)
  -> `FUN_00573450`. With `+0x32B` set (queued batched path), `FUN_0055A230`
  allocates a `0x280`-byte slot (up to `0x80`/frame: `+0x144` char, `+0x40`
  world matrix, `+0x160` scale), and `FUN_0055ACE0` submits async worker task
  `FUN_005668B0` -> `FUN_005650A0` (waited on by `FUN_0055B090`).
- `FUN_005650A0` blends clips (`FUN_00861460`) and builds model-space + skin
  transforms via `FUN_00BCA840` at `0x005652FB` (and again at `0x00565910` after
  head look-at); uploaded as 3×4 rows (`FUN_00BC9C70`, `FUN_00BA9CE0`, const
  `0x00F40534`).
- Pose frame = seat marker's. 60-joint hip-rooted skeleton (`RightShoulder ->
  RightArm -> RightForeArm -> RightHand -> fingers`); some AI drivers use a
  16-joint skeleton without `Shoulder`.
- **Grips (confirmed-runtime):** Fists orbit `(0, 0.469, 0.428)` at `0.193 m`
  (1.7 cm outside a 0.176 m rim; truck set `0.206 m` at 9-and-3); hand-over-hand
  leaves by up to 15 cm.

**Fix (`mod_hands.cpp`, `cockpit.py`):**

- Hooks `0x005668D3` (`FUN_005650A0` call, storing slot in TLS) and both
  `FUN_00BCA840` calls (`0x005652FB`, `0x00565910`; skeleton cache locked for
  worker threads).
- For seat-0 occupants in cars carrying VO3D `p95`/`p87`, transforms rim into
  seat frame via inverse of `+0x00`, places each fist 1.7 cm outside the rim at
  the animation's angle about `(0, 0.469, 0.428)` (so hands track the hub even
  when `seat_anchor` is offset, without raising 415 seats), runs 2-bone IK about
  `RightArm`/`LeftArm` (works on 16-joint skeletons too), fades off-wheel hands
  (4..9 cm), and caps move at `max_move_mm = 120` (12 cm, covering tour bus
  11.6 cm at rest).
- Converter removes `chase_wheel_scale`, `hand_reach`, `HAND_FIT_TOLERANCE`,
  `WHEEL_SCALE_RANGE`; seats stayed at `seat_anchor` until #509 switched them to
  `seat_for_marker` + `roof_drop`.
- **Roster (573 cars):**

| State | Chase wheel | Hands at rest | While steering (up to ±105°) |
| --- | --- | --- | --- |
| Before (PR #90 / #118) | 157 scaled (0.85–1.3); differs from cockpit >5 mm on 106 | median 0.02 cm off scaled rim, p90 1.05, max 1.95 | turn about `seat_anchor` (median 1.9 cm off hub): off rim median 3.0 cm, p90 7.9, max 9.5 |
| After (#126) | Forza's size (matches cockpit) | on rim (`0.00 cm`) | on rim at animation's angle; move median 4.3 cm, p90 9.8; 27 cars exceed 12 cm cap at full lock (tour bus 23.8, Kenworth 15.7, LMP yokes 14–15) |

Confirmed-runtime on Regal, Mini, ARX-01b (and ahead-spawned AI Regal); open:
16-joint AI skeleton on a ported car not yet observed in traffic, moves >12 cm
cap short.

## Hosts with two steering markers

Issue #318 (confirmed-static; confirmed-runtime). Vanilla host 132 (Aston DB5)
has two role-`0x2F` markers (records 10 and 11, both `(0.326, 0.505, 0.078)`);
no other usable host does (243 RUF RT12 has a second one 3 m up and no hinge at
its first).

- `FUN_0088DF80` (`FUN_0088D3B0`) reads the **first** role-`0x2F` marker for the
  head camera.
- `FUN_0088E310` walks every record and overwrites `spec+0x37E0/+0x37F0` at each
  role-`0x2F` marker, so the **last** marker wins for wheel draw (`A`), hands
  and `dsfcars.asi [hands]`.

Patching only the first marker left host-132 ports' wheels/hands at the DB5's
LHD marker (up to 73.6 cm off on RHD cars). **Fix:** `HostCockpit.wheel_markers`
lists all role-`0x2F` markers and `patch_hierarchy` writes the hub/column to all
of them (`engine_marker` = last, read by `patch_seats`).

| Car (host 132) | Drive | `shift` before | `eye_off` before | Chase grips before (with ASI) | After (`shift`/`eye_off`/grips) |
| --- | --- | ---: | ---: | ---: | --- |
| `EAE_Speedster_12` | RHD | 73.6 cm | 67.3 cm | 56.1 cm | 0 / 0 / 0.0 cm |
| `AST_DBR1_58` | RHD | 69.6 cm | 59.7 cm | 48.2 cm | 0 / 0 / 0.0 cm |
| `AST_DB5Vantage_64` | RHD | 65.9 cm | 65.7 cm | 49.3 cm | 0 / 0 / 0.0 cm |
| `BMW_M635CSi_84` | LHD | 26.4 cm | 3.1 cm | 13.9 cm | 0 / 0 / 0.0 cm |
| `BMW_E36M3_97` | LHD | 23.2 cm | 2.5 cm | 11.1 cm | 0 / 0 / 1.0 cm |
| `BMW_MCoupe_02` | LHD | 13.1 cm | 0.0 cm | 1.2 cm | 0 / 0 / 0.5 cm |

Only those 6 cars (plus the 3 same-vehicle host stubs keeping vanilla `p538`/
`p559`) had `shift > 5 cm` across 573 cars. Confirmed-runtime on all 6.

## Forza's LOD 0 is the lod0 carbin and the cockpit carbin

Confirmed-static and confirmed-runtime (#429, #572). Forza's `<car>_lod0.carbin`
and `<car>_cockpit.carbin` (LOD 0 only on all 570 cars) form an exact disjoint
partition of the main carbin's LOD-1 sections: Forza draws the cockpit carbin as
its near exterior cabin, and main-carbin LOD 1 (765–2,791 tris) is only a far
stand-in.

**Chase cabin in exterior entry (`ConvertOptions.chase_cabin`, `cockpit/chase.py`,
`forza2dsf.conversion.build_exterior_with_cabin`):**

- The clean exterior (kind 2) draws the cockpit carbin's cabin (minus outside
  parts, upgrades, lamps, `glass*`/`lexan*`, and `dsf_*` pods) and skinned
  cockpit wheel instead of main-carbin LOD 1.
- Exterior cabin submodels reference the interior entry's local `_Interior` MACO
  (`renew_uids` maps all three entries together; confirmed-runtime across Shift
  zaps and garage spawns).
- **Interior atlas protected:** Planned for the head-culled cockpit alone (adding
  chase triangles shrank interior atlas scale on 17/555 cars, e.g. Panoz LMP
  `1.0 -> 0.25`). Uncovered chase triangles take flat mean-texel cells
  (`chase_flats`, `ChaseBinding`).
- **Whole cabin by default (#572):** Originally ring-culled from 12 eyes at
  5.8 m out / 1.7 m up (keeping 70–80%, leaving missing consoles/seats in free/
  cinematic cameras). Because the cull only guarded entry size, the exterior now
  draws the cockpit cabin **whole**, stepping down through
  `whole -> ring -> rear half -> LOD 1` before stepping down the exterior body
  whenever `ConvertOptions.exterior_check` (`port_car.check_entry`) trips:

| Engine / build limit in the #572 survey | Kind | With whole cabin (703 cars) |
| --- | --- | --- |
| NONR buffer (SSLP kind 2) | Hard (heap overflow, `spool-limits.md`) | `<= 0x6f0` of `0x1000` |
| 16-bit indices | Hard (per submodel) | `add_geometry` splits at 65,533 verts |
| DRSP children (1100) | Hard without `[archive]` | `<= 29` submodels (merged per material) |
| Draw queue (16384/frame) | Per frame | Same submodel count |
| Graphics pool 11 (4 MiB / 32768 nodes) | Render objects only | Unchanged |
| MDXN `0x2C0000` (`--mdxn-limit`) | Build cap | 5 cars over (max `0x2fa800`) |
| VEHC read `0x280000` (`STATIC_READ_BUFFER`) | Build check (a failed heap allocation returns the smaller static buffer, #578) | 63 cars over |

**703-car roster (#572):** 640 whole, 60 ring, 1 rear half (Jeep GC SRT8 09), 2
LOD 1 (Sport quattro 86, Country Squire 66 — both recovered LOD-1 bodies and
brake rotors). Median cabin triangles `30,157 -> 39,908`; exterior VEHC median
`0x1f4000 -> 0x23c000` (+276 KiB, +194 MB total); flat chase triangles on 86
cars (10,186 tris). VM frame times idle-host A/B: mean `17.2 -> 17.1 ms`, p95
`31.2 -> 32.4 ms`, peak private `1,144 -> 1,142 MB` (within noise).

**Kind-2 packing (#578).** The historical #572 counts above predate the
material and decal changes. See `spool-limits.md`, "Exterior cabin packing",
for the retry on rejected cabin levels, including variant costs and the
allocation failure path that rules out relying on larger heap reads.

### Window panels in the cabin

**Confirmed-static (#1205).** The main carbin's `interior` assembly can
include the outside surface between the roof and the window. In all four
FM4 F430GTs, LOD 1 `lexanF/window` ends at (0, 0.922, -0.596) m in the
middle. The two faces of `interior/body` (24 triangles each) continue to
the roof near (0, 1.017, -0.377). The cockpit cabin excludes the outside
of the A-pillars. Swapping cabins discarded the entire strip. The road
F430 has a 92-triangle `glassF/window` and no such strip.

Surveyed the five assemblies in `LOD1_CABIN` against the glass and Lexan
boundaries, including side and roof panes. Keeping paint would also take
seat, floor and steering-wheel parts and miss `misc` and `plastic2` panels.
The `interior` technique is the far cabin itself, including connected
headlining. A window edge alone is ambiguous, too. The Porsche #045 GT3
RSR and Dodge #126 Viper GTS-R have inside backing with the outside
already in the body assembly.

Follow the outside of each pane in `dsf_materials.WINDOW_SECTIONS`,
including the corresponding Lexan names. Cancel reverse edges at the
same coordinates across UV splits when the normals agree. A second
face looking inward has opposite normals. A continuous panel traverses
the open edge in reverse with normals agreeing with the pane. Either
mesh may subdivide the seam. Both ends of the shorter segment must lie
on the longer within the sum of the pools' 16-bit position step lengths
(`carbin._decode_pool`, as for active aero).

Two matching vertices alone can span a corner. On a curved rim, accept
a chord only when a coarser LOD of that pane explicitly draws the edge
between those same rim positions. The F430GT LOD 4 panel spans X from
−0.158 to +0.158 m. The pane adds a vertex at X = −0.113 m, about 0.6 mm
off the chord (the position bound is 0.12 mm). Its LOD 5 draws that
edge directly. The #91 Viper has the same split at X = ±0.217 m.

Check the centre of a candidate face along its outward normal against
the retained shell. This rejects the Delta hatch lining under the trunk
and the Taurus trim behind opaque side-window frit. Glass already fills
an opening. Floating overlays and the separate wing assembly cannot do
so. The #91 Viper's `liveryBadge` sits 4.65 mm above the underlying band
and the two lower frit normals intersect its wing at 287.3 and 287.4 mm.
Forza selects the wing separately from the body (the stock and upgrade
section families in `forza2dsf/materials.py`). Exclude this assembly from
the shell test independently of its distance.

Follow exact shared position edges among eligible draws, excluding the
distant cabin technique. The DBR9s retain 18 front and 12 rear triangles
and leave the two disconnected floor triangles behind. The #77 Impreza
retains 28 of 256. Joining across materials also keeps the McLarens'
32 black reverse faces and the Viper CC intake behind the rim (104
`body`, 96 more `misc`, 62 `matte_colors` per car). Preserve the source
subsection and triangle numbers for texture, decal and lamp bindings.
Intersect the damage panel assignments before collecting seam users.

Reject a component already present in the replacement cockpit. All five
Commodore VE race cars (#1, #8, #11, #33 and #88) have two 68-face side
ducts at LOD 1. Of those faces, 19 and 28 respectively match the
cockpit's `metal` triangles.
The attached 12 `misc` faces all match `solid`. On #1, LOD 2 shifts the
`matte_colors` vertices by 4.985–5.776 mm while retaining identical
renumbered triangle indices and both UV pairs at every corner. On all
five cars, both UV transforms also match exactly. Use the finer draw
for overlap only when exactly one LOD 1 draw of that material matches
those data. Repeated untextured inserts can be ambiguous.
A shared corner or edge alone does not identify a duplicate.

The 721-car survey (722 cached sources) found 17 affected LOD 1 cars.
The centre-spanning strips alone account for 733 faces on 13 cars.
The full perimeter adds rear frit on the #91 Viper (28), two Viper CC
intakes (299 each), and both side-window inserts on two Fairlady Zs
(64 each). Including both McLaren backs gives 1,551 faces.

Seven cars have bound LOD 1 `interior/liveryBadge` draws (#1213).
For each triangle centre compare the distance to the nearest surfaces
in the main carbin's exterior and cabin, excluding floating overlays.
Use LOD 1 as the support reference even for coarser badges. The C5-R
keeps the same badge positions at LOD 2 while changing the pane below
them. Unsigned distance works on both windings of the Astra lettering.
Count coincident supports within the two position grids as exterior.
On HKS the outer chrome and inner black surfaces differ in distance
by only 0.044 mm at one side marking, less than one 0.078 mm cabin step.

Of 194 triangles, 125 belong on the exterior. The C5-R has 23 on
front and rear Lexan, the HKS 18 on the windscreen and 16 on the sides,
and the #5 Astra 68 on the two rear side windows. Only the C5-R also
has a panel, giving 19 cars in total. All 65 on the three FLM09s sit
on the cabin's carbon fibre (within 4.16 mm), and all four Radical
triangles on the headrests (within 2.45 mm). The cockpit already carries
that artwork with different tessellation. Drawing the distant copies too
brightens the FLM09 emergency stickers and adds hidden Radical logos.

**Confirmed-runtime (#1205).** On each of the four F430GTs the clean
exterior went from 0 to 48 matching strip triangles, 24 per winding.
Along (0, 0.219, −0.095) in Forza coordinates the closest surface at the
strip face centres was at least 634 mm away before and at most 0.101 mm
away after. The 60 glass hits stayed within 0.105 mm (road car 92 within
0.130 mm). The in-game front camera shows the upper panel, including
the #89's Hankook lettering. The road F430's drawn data are identical.

### Cabin-mounted lamps

**Confirmed-static (#816).** Section names describe the assembly. The race
shader belongs to the subsection. In the 721-car install at `9e7c2aa0`, at
the exterior LOD in each report, 72 main carbins have an `interior` subsection
on `tail_light` or `tail_light2`. In both games the pixel shader reads the
brake register (`forza-lenses-re.md` §2). `TOY_Camry_07` already draws its
original cabin. The other 71 (63 FM4, 8 FH1, 31 make codes) lost 389 lamp
triangles when the whole section was replaced. The same filter lost a
24-triangle `reverse_light` bulb on `MAZ_RoadsterMazdaspeed_01`. The
`head_light` panel on the dashboard of `POR_54_911GT3Cup_11` has no glow
term in Forza. Treating that as an exterior headlight lit up the dashboard
white under mask 5 in a control build.

`chase.exterior_sections` keeps the original emitter subsections and their
vertex pools. `LampPlan.tri_lamp` uses (subsection identity, triangle index)
to supply semantic 9 byte 2, the UPVH light id plus one. Preserve the matching
optics too. The Camaro SS places four `detail_glass_red` triangles over its
four emitters, the Rampage Challenger has four `lights_glass` triangles and
the FR-S has a five-triangle `textured_reflector` behind the lamp. Plain
`reflector` also occurs on distant cabin trim, e.g. the Commodore race cars'
28 triangles at Forza z = -0.56 m with their stop lamp at +1.79 m. The S4
2000 and Camaro SS also have a cockpit `tail_light_lod0` in the same section.
Only the main carbin supplies the lamp in the chase view. The head view and
the original-cabin fallback keep their own geometry.

**Clearance.** The two carbins disagree on housing geometry. Projecting the
source triangles over the old exterior from directly behind (960×540, 6°
pitch, distance 1.6, rear audit box) put cockpit trim in front of all 394
visible TSX lamp pixels and all 176 HSV W427 pixels. Clearing only the path
to the host's rest chase eye still left both dark in the angled rear audit.
The TSX shelf crosses the horizontal path 117 mm behind the lamp. The
chase eye is 1.08 m above it and 4.33 m back.

For each emitting triangle, `chase_lamps` takes its convex hull with the
eye from VO3D p301 + p304 and p302 (Driver 1.04 `0x005b2c2f` and
`0x005af51b`, see `chase_camera`) and sweeps that hull parallel to the
longitudinal axis towards the corresponding end of the car. This includes
the straight path out at lamp height and the view from above. Each silhouette
edge sweeps out a plane. Clip only the replacement section against these
half-spaces, interpolating position, both UVs, normal and AO on its original
triangles. The lamp stays at the source coordinates. Body, glass and other
sections can still occlude it. The ring and rear-half fallbacks cull this
same mesh.

The horizontal path cuts a hole in the TSX parcel shelf if used alone.
Keep the shelf continuous before clipping. In side projection take the line
from the lower rear corner of the emitter bounds to the eye. A face wholly
behind the lamp and below that line clears the chase view. If its largest
projected area is on XZ (a shelf) and it intersects the swept volume, lower
its high vertices to the bottom of the lamp, including vertices at the same
position across UV and material seams. The XZ footprint stays intact. This
moved vertices on 19 cars, by at most 18.6 mm (DB9), 12.7 mm on the TSX.
The lamp itself never moves.

**Prediction and check.** The 2009 M5's four source triangles should survive
once each, bound to Brakes, even with the cockpit wheel and cabin. In
`lamp_audit`, check the three corners of each source stop triangle against
brake-responsive exterior triangles (mask 6 above mask 4), allowing half
a DSF position step (1/4096 m) and the placement report's four-decimal
rounding. Separately compare the brake-minus-running response at visible
source pixels through the layer stack. This catches a lamp too small to
move the whole-end score and distinguishes missing geometry from occlusion.

At installed IDs (`out/checked` against `9e7c2aa0`), all 389 stop triangles
and 24 reverse triangles (mask 36 above 4) went from zero matches to one
each. The Saab 9-3 Turbo X already had four other triangles on the same
brake entry. A bounds overlap alone missed its 24 lost triangles. No lamp
plan, host, exterior LOD or cabin level changed. Across those 72 cars MDXN
grew by 296 KiB total, median 2 KiB, maximum 14 KiB. The 911 GT3 Cup chunk
was byte-identical.

* In `out/audit-before` and `out/audit-checked` (400×225 rear, 168°, 7°,
  distance 1.6), `dead_cabin_lamp` went from 72 cars to none. Brake response
  went from 0 to 4,486 of 4,607 source pixels, with some response on all
  69 cars where the reference lit up. The GTO and Saab had no lit reference
  pixels in this view. The Mazda already showed reverse light on 8 of 10
  pixels from other geometry, and shows 7 of 10 with its own bulb present.
* In `out/checked-crops`, looking at the lamp from the host's chase eye, 68
  cars had source brake response. All 68 responded, on 91,295 of 93,033
  source pixels. The Integra and HSV W427 were hidden in Forza here, and
  the Saab had no isolated glow on these triangles. On the M5 2009 the
  rear 180°, 6°, distance 1.6 check at 1440×810 went from 0 to 860 pixels
  (red linear delta above 0.03, centre 180 pixels of the upper half), the
  same as the original-cabin control. M5 2009, E39, 2012 and Design drew
  4, 7, 2 and 2 restored stop triangles respectively.
* The Cygnet's lamp responds to braking but remains an FM4 combined tail
  (0x18, 62 mm above the sides) under the existing assignment rule (#512).
  The other 62 FM4 stop lamps use Brakes (0x02).

**Confirmed-runtime.** In the headless lights series, VM1
`vm1-20261220-134455` before and VM2 `vm2-20261220-140907` after, the
M5 2009, M5 2012 and TSX 2010 gain a red high stop under braking. Night
throttle and brake captures show the transition on all three. The daytime
2009 M5 shows it most clearly in the second brake capture. The TSX keeps
its shelf below the dark lamp recess. Both runs finished without a crash.

## Fitted-rule audit

Every rule, constant, threshold, offset, scale, clamp and placement heuristic of
`convert/cockpit/`, `digital_dash.py`, `dash_scene.py`, `steering_axle.py` and
`trim_art.py`, audited against `AGENTS.md` ("Rules come from data, never from
fitting"; 570 cockpit reports from 2026-11-01 build).

### Changed by this audit

| Rule | Was | Now | Source |
| --- | --- | --- | --- |
| Virtual dial scale (`displays.virtual_scale`) | speed: top speed × 1.05, >=120 mph; tach: redline + 250 rpm, >=6000 | first major mark >= top speed / redline | `p605` / `p42` stops (removed 2026-11-19 with virtual dials) |
| Virtual dial marks (`displays.mark_technique`) | dark marks above Rec. 601 luma 100 | higher WCAG 2 contrast ratio (crossover grey 114) | linearised sRGB relative luminance (removed 2026-11-19) |
| 180-degree dial (`displays.virtual_dial`) | chosen over 240 only when 15% larger; `0.12 r` under pivot | chosen when larger; `0.08 r` under pivot | hub (`0.08 r`) and resting needle (`0.035 r` half-width) |
| Forza needles kept clear by virtual display (`pod_display`) | `1.2 ×` needle length | needle length (sweep); gauge face already cleared | needle geometry |
| Outside parts' texels in cockpit atlas (`CockpitOptions`) | `nodamage_LOD0` lifted to 40, brightness 0.85, sat 0.55, alpha < 16 filled `(10, 10, 12)`, plain `(40, 40, 42)` | Texturing's exterior defaults | same Forza texels; lift/tone was tuned before `interior_LOD0` fix |
| Rest turn of a needle (`convert_interior`) | skipped under 0.25° | always applied | calibration's rest angle |
| Arms' grips (`hierarchy.hand_grips`, `ARMS_GRIPS`; `displays.rim_grips`) | vanilla median 0.176 m on 24° column, ±45° from screenshot | fists logged by `dsfcars.asi [hands] debug=1`: left `(0.140, 0.099, 0.044)`, right `(-0.133, 0.105, 0.050)` about `A`; 0.177 m, 52°/49° | confirmed-runtime (one of two `FUN_00559F50` arm sets) |
| Hinge shift along column (`hand_shift`) | capped at 12 cm | uncapped | bound 0/570 cars (max 8.9 cm, tour bus); no engine limit |

### #507 status on 2026-12-27

The original 570 reports, the later cache surveys and the current stock
roster cover different sets of cars. The following checks use the stock
selection from `port_batch plan --roster --cache-only` and `fh4 stock --all`.

- **Steering (confirmed-static).** All 708 real Xbox cockpits in the 721-car
  selection use the authored position and axis. The 10 stubs and 3 missing
  cockpits use promoted geometry in this replay. All 759 FH4 player scenes
  use geometry. Replaying `align_main_wheel` gave main radii
  `0.1014..0.2330 m` on Xbox and `0.1202..0.2231 m` on FH4, with maximum
  moves of `0.4114 m` and `0.0628 m` respectively. Neither roster had a
  rejection. The former `1.3 r + 5 cm` retry window was retired after the
  2026-12-26 cache audit. The header supplies the rotation line only.
  Replacing the rim selection with a radial gap shifted mean radius by
  up to +98 mm in the #507 audit, so the rim fraction remains fitted.
- **Materials (confirmed-static).** The fitted `cutout_colour` was retired
  by the kind-1 `FORZA_Decal_LOD1` alpha test (PR C below). Flat trims come
  from shader parameters, shared or car atlas texels and PWL-decoded
  `wood.xds`. Off-state displays evaluate to black and `FLAT_DEFAULT`
  follows the `missing` shader (PR B below, zero real fallback hits across
  1,480 cars in the #507 audit). The synthetic bezel remains under #505.
  The `blur*` body-model workaround was retired under #431.
  `INTERIOR_PAINT` covers all 145 painted vanilla interiors. The other two
  have no kind-1 paint. The six-copy gloss ceiling is retired (see
  “Kind-1 gloss budget” above).
- **Visibility.** The Xbox shell starts at visibility-culled LOD 1 (#1035).
  DriverEye offsets are decoded, but culling still reads template VO3D
  before post-conversion updates to `p542` and `p583`. That timing change
  remains separate (#507 P1).

### Remaining fits and issue history

| Rule | Value | Class | Why it stays | Issue |
| --- | --- | --- | --- | --- |
| `geometry.PARK_MID` | fuel/oil/water/temp/volt at `mid`, others at `min` | derived (#504) | replaced by `eval_gauge_ticks` + `parked_gauge_param` + `parked_needle` from FM4/FH1 XEX (`GasTankSize`, `FuelLoad=1.0`, idle intake `3.675 - 14.7 = -11.025 psi`, `GetMaxBoost`, `0 HP`, `MaxRotation × param`) | #504 |
| `POD_BEZEL` (6 mm), `POD_DEPTH` (15 cm), `POD_COWL_SUPPORT` (0.5), `POD_COWL_BASE_FRAC` (0.25), Enhanced 4:3 (`52.5°`/`60°` hFOV) | | design (TODO) | 4 pure housing/support design parameters not determined by DSF/Forza data, plus Enhanced 4:3 narrowed-FOV viewport crossings; projection (`DSF_HFOV_DEG` 70°, `DSF_SPEED_HFOV_DEG` 100°, `DSF_ASPECT` 16:9, active `DSF_NEAR_CLIP` 0.1604 m, vanilla 4:3 HUD normalisation `1/1280` & `1/720`), swept speed-FOV `HUD_RECTS` (`SDFF[0]` `SDF4`, incl. `~ HINT`), level `y <= 0` eye horizon (`p434 = eye.y`), cabin tub forward bulkhead `_cabin_front_z`, exact frustum-clipped dash depth + `4/4096` DSF int16 quantisation guards (`DSF_POS_STEP`), 3D IK arms (`cockpit/arms.py`, per-wheel radius from both posed fists), planar size-to-distance scaling, and open-cockpit detection derived (#505) | #505 |
| `VIRTUAL_MIN_AREA`, `VIRTUAL_MAX_TILT_DEG`, `VIRTUAL_MIN_SIGHT`, `FACE_FRONT_DEPTH`, `_touching_groups` 1 cm, `VIRTUAL_INSET`, dial proportions/colours | | removed 2026-11-19 | virtual dials removed | #505, #507 |
| Dash-scene clock & standalone race counters (`dash_scene.apply_state`): `TEXT_CLOCK` `"12:00"`, lap/place/lap-time defaults (blanked in DSF via `BLANK_TEXT`) | | fitted (TODO) | `g_fDigiData` holds rpm/speed/gear only (`FUN_00891670`); fuel, water/oil/oil-pressure bars & texts, external temp (°F/°C), odometer/trip (mi/km), G-accel and boost are now derived from FM4/FH1 XEX (`Undriven digital-dash readouts` above) | #506 |
| `LIT_DIFFERENCE`, `SEGMENT_*`, `STATIC_DETAIL`, `STATIC_SHARE`, `CELL_BLUR`, `CELL_SHOWN`, `EDGE_SHOWN`, `PIECE_SIZE`, `MAX_BAR_COLUMNS`, `PALETTE`, morphology radii on unsupported mixed tracks | | fitted (TODO) | 43 hand-keyframed MFD L-bars (`Tach_Dial` non-monotonic `position.x/y` jitter), 2 non-monotonic rotating `METER_TACH` (`fh1/KOE_Agera_11`, `fh1/VIP_Viper_13`), 2 2D `GEARED_RPM_PROGRESS_BAR` (`LAM_Reventon_08`, `LAM_ReventonRoadster_09`), and 2 FM4 `opacity+RGB` `METER_SHIFT_LIGHTS` (`WIE_GTMF5_10`/`11`) still use the sampled fallback (down from 102 `METER_TACH` + 3 `METER_SHIFT_LIGHTS`); strictly monotonic continuous-wipe tachometers (`#506` PR B, +45 `METER_TACH` scenes -> 60/115 native via `FORZA_DashboardWipe*` v3, plus 2 needle-only scenes skipping fallback), `_shown_box` legacy-only clipping, sRGB flag, `SHIFT_LIGHTS_REDLINE_FRAC = 0.9` + `frac > 1.0` `FLASH` trigger, `Dash.number()`, vfont curves/metrics, `BAR_LIT_FROM`/`BAR_MAX`, `NEEDLE_ASPECT`, undriven readouts, and Anark Xenos EDRAM blend/resolve (#813) are derived | #506 |
| `visibility.visible_triangles` `near_keep` 0.25 m, `tiny_slack` 3%, chase cull `tiny_slack` 0.5%, `CHASE_AZIMUTHS` 12 | | fitted (TODO) | rasteriser visibility guards. `CULL_OFFSETS` / `HEAD_OFFSETS` retain the sway and rearward samples (#507). Host-aware `cull_offsets` also samples parked right look (`0x005b8252..0x005b82a7`, #937) and steady-state speed advance `p542` (`0x005b6660..0x005b6792`, `0x005b8a3e..0x005b8b06`, #937). Per-host chase camera `chase_camera` (`p302`, `p301 + p304`) derived from `Driver.exe` `0x005b2c2f` / `0x005af51b` (#507) | #507 |
| `CockpitOptions.atlas_format`, `atlas_weights`, `headlights` | DXT1, interior weight 4, fixed Xbox lamps off | budget (TODO) | All 147 vanilla interior atlases use DXT5. GPCH 169 masks specular by diffuse alpha (#796). The 2026-12-16 survey found headlight sections on 147/703 cars, 28 with visible non-glass triangles. Seven projected fixed-lamp candidates still need verification. Pop-ups and FH4 follow separate paths. | #507 |
| `RIM_RADIUS_FRAC`, `COLUMN_DEPTH`, `WHEEL_DEPTH`, `MAIN_WHEEL_RADIUS`, `MAIN_WHEEL_MAX_MOVE` | 0.75, 0.30 m, 0.22 m, 0.08–0.30 m, 0.50 m | fitted (TODO) | The rim fraction and main-wheel plausibility bounds lack a derivation. The depth guards apply only to the geometry fallback (`fit_wheel_points`). | #507 |
| `steering_axle` `NEAR` 0.3, `TURN_DEG` 105 | | tooling | survey bounds only (chase grips now use `BODY_GRIPS`/`BODY_GRIP_OUT` and head uses `OCCUPANT_HEAD_ABOVE_SEAT`/`OCCUPANT_CROWN_CAP`, #509) | — |
| `trim_art` ART/GREY/DETAIL/METAL thresholds, `METAL_WORDS`, `ART_MIN_OPAQUE`, `KEEP_TRIM*`, seen-test views | | fitted / unknown | exterior-wide; depends on `dsf_materials` & shader RE | #508 |

### Derived or choice (kept)

- **DSF engine:** gauge ids 1/2, units 5000 rpm / 80 mph (`FUN_00891670`),
  `MPH_PER_MS` (`DAT_00DE2EB4`), `p605`/`p606`, gauge records (`GAUGE_RECORD_TYPE`
  18, `CLUSTER_ROLE` 185, `MAX_GAUGES` 7; `FUN_0088E310`), steering marker role
  `0x2F` first/last (`FUN_0088D3B0`, `FUN_0088E310`), `p538`/`p559`
  (`FUN_005743E0`), `p95`/`p87` (unused slots for ASI), `camera_params`
  (`FUN_0088DF80`), `g_fDigiData` slots, `DIGIT_PITCH` 23/256, `GEAR_PITCH` 1/7,
  `BAR_LIT_FROM` 0.5 (DXT5 4×4 block boundary `y = 256`), `BAR_MAX`
  `0.5 - 0.5 / 512` (half-texel wrap/f16 guard), `DDS_CAPS_SRGB` `0x8000`
  (`Driver.exe` `0xbc017e` -> `0xbc3b3c`, 14/14 vanilla `*_Digital_Dials`),
  `SPEED_SLOTS` 3, `GEAR_CHARS`, why wheel displays move (no
  skin input on digital program), cockpit camera projection (`DSF_HFOV_DEG` 70°
  `0x005b7a57`, `DSF_ASPECT` 16/9 `0x00de50b0`, active `DSF_NEAR_CLIP` 0.1604 m
  `0x005b8b0c` + `0x005aba02`), cockpit head motion (`visibility.cull_offsets` /
  `CULL_OFFSETS` / `previews.HEAD_OFFSETS`: G-force sway `[0x00f08c88]=0.10 m`,
  vertical scale `|1 + [0x00f08c94]| = 0.7 -> 0.07 m` at `0x005b84c2..0x005b8870`,
  retained rearward sampling distance `max(p542, p583)` up to `0.275 m` on host 286,
  host-specific right-look advance `p583` at `0x005b8252..0x005b82a7` (#937),
  steady-state speed-forward advance `p542` at `0x005b6660..0x005b6792` /
  `0x005b8a3e..0x005b8b06` / `0x008d4470` when `p542 > max(0.100, p583)` (#937),
  collision clamp `0x005b6c20` `x=0, y=±0.125, z=-0.30..+0.125`),
  per-host rest chase camera (`chase.chase_camera`: `p302` distance `4.70..18.50 m`
  med `5.88 m`, `p301 + p304` height `1.25..8.32 m` med `1.71 m`, `Driver.exe`
  `0x005b2c2f` `FUN_0088DF80(0x11)` & `0x005af51b` `FUN_0088E230(0x11)`; `0x005b2c97`
  subtracts up to `p600=1.0 m` at speed, and post-conversion `settle_wheels` shifts
  body-relative height by ~10–25 mm when both `p301` and `p304` are present, #507), swept speed-FOV `HUD_RECTS` (`GUI_SinglePlayer.fchunk`
  `SDFF[0]` `SDF4` incl. `~ HINT`, `DSF_SPEED_HFOV_DEG` 100° `0x005b7a57..0x005b89eb`,
  vanilla 4:3 HUD normalisation `1/1280` & `1/720` `0x008105cb..0x0081064a` /
  `0x0081259c..0x00812638`), level `y <= 0` eye horizon (`0x005b6324..0x005b63a0`),
  cabin forward bulkhead `_cabin_front_z`, exact frustum-clipped dash depth &
  `4/4096` int16 quantisation guards (`DSF_POS_STEP`, `POD_QUANT_GUARD`,
  `POD_SCREEN_LIFT`), cockpit arms 6-segment 3D hulls & `POD_WHEEL_CLEAR`
  0.0506 m (`character_global.fchunk` `UPCB+0x7e10` `skel_ica` +
  `tanner_in_car_arms` + `vm2-20261216-051712` + `mod_hands.cpp::fix_arm`, #505),
  planar size-to-distance scaling `k = alpha * s / d0`, and open-cockpit roof ray
  `_is_open_cockpit`.
- **Vanilla parts:** `INTERIOR_MASK` 64, `INTERIOR_MDXN_LIMIT` (`0x12D000`),
  `INTERIOR_PAINT` (`10122b9653b14e2a`, audited 145/147 vanilla kind-1 interiors;
  only `Fire_Truck` and `VW_Camper_1965` have no exterior paint in kind 1; #507),
  `INTERIOR_MIRROR` (`00128338d7fd1027` `GLOBAL_Chassis_Chrome`, 147/147 vanilla
  interiors on rearview/side mirror glass at `forza2dsf.CHROME_UV`; #507),
  `GLOBAL_LOD_Chrome` (`a012f01306d57a2a`, 99/147 vanilla interiors, used for
  outside & tiling cabin chrome; #507), glass/trim/chrome materials,
  needle strides 20/16, `DASHBOARD_INSTRUMENT` (`0x75FAD367`), Volt digital
  material (`e012cc80f0aa8829`) + stride 16, `VANILLA_MARKER_FROM_SEAT`
  (138/147), `RIG_COLUMN`, per-rig `OCCUPANT_RIGS` / `VSCT_RIG_MAP` (`0x00567FB9`
  switch) / `BODY_GRIPS` / `BODY_GRIP_OUT` / `crown_hull` (`Challenges.sp`
  `john_tanner_gm` + `UPCB+0x4BE0` (`NONR+0x4C30`) joint 5 + `vm2-20261216-051712` /
  `vm2-20261216-064437`, #509), mirrored passenger seat (133/146), hinge within
  5 cm of marker (max 5.4 mm).
- **Forza data:** cockpit cabin section allowlist (`forza_materials.COCKPIT_CABIN_SECTIONS` /
  `is_cockpit_cabin` / `is_cockpit_exterior`: 20-string `stristr` list in `FH1 0x82da03d0`
  at `0x82da069c..0x82da0a6c` and `FM4 0x828f9c30` at `0x828f9e0c..0x828fa1c4`, #443),
  needle sections/poses, tick tables, `SKIP_SECTIONS`
  (`cagerace`), upgrade bonnets, mirror techniques, derived flat cockpit colours
  (`geometry.derived_flat_colour`: `cockpit_mottled` FH1 `0xa8dd0`/FM4 `0x2c274`
  `CockpitPlasticPaintScale=0.35`, `cockpit_plastic` `0xa0f84` `0.50`,
  `cockpit_leather` `0xa2b14` `PaintScale=0.50`, `cockpit_metal` `0xa76f0`/`0x2b3a4`
  `PaintScale=0.002` (`cockpit_metal2` `0.010`), `cockpit_suede` `0xa41a0`/`0x28f3c`
  `DiffuseColorMultiply=1.0` × `lerp(MottleLight=0.52, MottleDark=0.05, PWL(clouds_s_LOD0.r)=0.40501713)`
  (Normal.xml overrides CTAB 0/1, fetch `0x810000FE` -> scale `0.659284`),
  `cockpit_bump_leather` `0xa48c4` `0.50`, `cockpit_bump_plastic` `0xa3924` `0.30`,
  `cockpit_cloth` `0xa8890` / `cockpit_solid` `0xaba4c` / `cockpit_stitching`
  `0xa321c`/`0x27ec0` `PaintScale=0.50`, `cockpit_bump_stitching` `0xa5148`/`0x29fb4`
  linear CTAB default `StitchColor=0.70` vs sRGB XML overrides, `cockpit_wood`
  `0xac154`/`0x2d740` `PaintScale=0.25` (per-car `ShaderSettings.xml` overrides on 38 cars) ×
  Xenos PWL linear mean of on-demand extracted `wood.xds` (`port_car.extract_wood`,
  `wood_source.json`, `Wood.xds`/`wood.xds` casing, fetch `dword0 & 0xFF == 0xFE`
  `Sign{X,Y,Z}=3` on `144/144` FM4/FH1 files; `3` cabin zips genuinely lacking `wood.xds`
  evaluate unbound `CockpitWoodSampler` `(0, 0, 0) * PaintScale = (0, 0, 0, 255)`; outside
  `wood` on `FH1/FER_F40_87` `a_pillar:wood` falls back to `missing` `(3, 3, 3, 255)`),
  `DISPLAY_COLOUR = (0, 0, 0, 255)` (`cockpit_digital_gauge` PS `FH1 0x9f250` / `FM4 0x25cdc`),
  `FLAT_DEFAULT = MISSING_BLACK_RGBA` `(3, 3, 3, 255)` (`missing` PS `FH1 0xf5490` / `FM4 0x1c9cc`),
  `cockpit_carbon_fiber`
  `0xaca1c`/`0x2e078` 0.05/0.10 and `cockpit_carbon_fiber{2,3}` `0xad508`/`0xadff4`
  0.20/0.30 (verified to `2.2e-16` with `xenos.Machine`: `carbonFiber.xds` `alpha >= 0.5`
  splits 2048/4096 pixels 50/50 between tangent `T` and bitangent `B`, direct diffuse
  uses `lerp(c1, c2, 0.5 + 0.5*(V·w))` while ambient uses `c1` alone; exact full-sphere
  projected-area L2 projection in DSF ClearDay lighting gives `CARBON_FIBER_MIX = 0.36585913`,
  `R² = 0.914`, matching explicit 8-azimuth × `{T, B}` `512×128` quadrature `0.365831`;
  exact per-technique lookup), `cockpit_unicolor_carbon_fiber` `0xaf7f0`/`0x2fa80` `0.10`,
  `cockpit_carbon_fiber_no_env` `0xb0194`/`0x30468` single linear CTAB `0.20`,
  `cockpit_headliner` `0xa9530`/`0x2ca5c` `0.24`, `black` `0x8adf4`/`0x1c9cc` `0.20`,
  `rubber_trim` `0x89034`/`0x1c1a0` `DiffuseColor=0.15`, `grille{1,2}{,_alpha}` `0xd7ae0`/`0xd803c`/
  `0xd8598`/`0xd8af4` `Shared.zip/grille{1,2}_alpha.xds` (`Grille{1,2}Sampler`, fetch `0x810000FE`
  Xenos PWL gamma; opaque mean `PWL(rgb)` and SRCALPHA `sqrt(lin)` cavity-composited mean
  `PWL(rgb) * alpha²`) × `GrilleColor=0.80`, overridden by per-car `ShaderSettings.xml`; #507), dash scene (`RT_W`,
  UIContract hashes, pose pivots), `speed_units` from labels,
  `SHIFT_LIGHTS_REDLINE_FRAC = 0.9` + `frac > 1.0` `FLASH` trigger (`FM4 0x82369a38`/`0x826373c8`,
  `FH1 0x826ae994`/`0x827d82b0`), `Dash.number()` 3-bit BGF key type tag
  `(top >> 3) & 7` (`FM4 0x82aa6df4..0x82aa6e1c`, `FH1 0x82f2683c..0x82f26864`), Xenos `vfont` `abs(x)` + `sign(x)`
  curves (`FM4 0x82216220`/`0x82215f00`/`0x822166c8`), `VFont` header metrics
  `header[0]/[1]/[9]/[10]/[12]` (`FM4 0x820058dc`/`0x8234c890`/`0x823555bc`),
  undriven digital-dash readouts (`SIM_BAR_MIDPOINT = 0.525`, `fuel = 1.0` ×
  `FLOAT_MAX_FUEL`, `DEFAULT_EXT_TEMP_F = 72.0` + `LIST_EXTERNAL_TEMP_UNITS`,
  `DEFAULT_ODOMETER_M = 1207008.0` + `LIST_SPEED_UNIT` `000750.0`/`001207.0` &
  trip `000.0`, `G_ACCEL_REST = 0.5`/`0.00`, `METER_BOOST`/`TEXT_BOOST` at 0.0,
  unwritten `TEXT_WATER_TEMP`/`TEXT_OIL_TEMP`/`TEXT_OIL_PRESSURE`; FM4/FH1
  `CDigitalGauge`),
  needle swatch
  `(252, 45, 8)`, unscaled Forza wheel size, `DEFAULT_EYE_OFFSET`
  `(0, 0.21, -0.51)` (`CameraSettings.ini`), all-7-zero override fallback
  (`CCamDriver::vt[28]`), `CarPartPositions[PartId=9]` anchor
  (`CCamDriver::vt[27]`) / `CDriverControls` hand midpoint,
  `CockpitWheelPosition/RotationOffset` (`SetSteeringWheelAngle` `0x823143f8` /
  `XMMatrixRotationX` `0x82363db0`), `SteeringWheelPositionLOD0` (`0x228`/`0x22C`)
  and `SteeringWheelAxisLOD0` (`0x238`/`0x23C`, `carbin.read_header_wheel_axis`,
  `header_wheel`, 708/708 non-stub Xbox stock cockpits, #507), level `p433..435`
  look-at (`Driver.exe` `0x005b6324` / Forza `CCamCockpit::vt[29]`).
- **Choices among Forza evidence:** header-less fallback `fit_wheel_points`
  (`rim_scatter`, `COLUMN_DEPTH`), main wheel without `ALPHA_TESTED` decals (#86), `is_stub`
  (`STUB_EXTENT`, `STUB_TRIANGLES`), shell windscreen/lid ray tests (`LID_RAYS`:
  0 vs >=6), `FACE_MAX_ANISOTROPY`/`FACE_MIN_DENSITY`, `COWL_SECTIONS` (#147),
  `NEEDLE_ASPECT` 4.0 (13/13 plain needles `>= 4.91` vs 159/159 covers/fans
  `<= 3.18`, #506).
- **Numeric:** iteration counts/tolerances (`CIRCLE_REFITS`, `CIRCLE_SETTLED`,
  `RIM_REFITS`, Jacobi sweeps), raster/search resolutions (`POD_RESOLUTION`,
  `POD_STEP`, `cull_resolution`, `RASTER_TILE`, `RPM_STEPS`, `SCALE`),
  `DECIMATE_LADDER`, layer z-offsets (`NEEDLE_LIFT`,
  `WHEEL_DISPLAY_LIFT`, `POD_LIFT`; #505/#506 ask for depth-precision bound;
  `PIECE_LIFT` and `DIGIT_LIFT` removed by #195's coplanar partition),
  `previews.py` / `cli.py`.

## Animated pop-up headlamps in cockpit view (#909)

Confirmed-static (Driver.exe 1.04 disassembly, 150-vehicle vanilla spool audit,
and 16 FH1 + 31 FM4 pop-up carbin audit); confirmed-runtime (paired headless VM2
runs `vm2-20261221-203143` before vs `vm2-20261221-203451` after on `MAZ_RX7_97`,
`MAZ_Miata_94`, `LAM_Countach_88`, `LAN_Stratos_74` with `DriverEye,DriverEye+lit,DriverEye`,
and 6-car `render_compare diff` in `out/rc/popup_cockpit` showing 0 drawn differently
at rest and `NIS_370Z_10` control unchanged).

**DSF kind-1 (`mask 0x40`) shares `g_PanelTransforms` with kind 0 and kind 2:**
- All three vehicle body renderers in `Driver.exe` 1.04 upload the exact same
  32 panel transforms (`g_PanelTransforms`, hash `[0x00F400F4] = 0x7493F1F9`,
  count `0x60` = 96 float4s) from the vehicle snapshot (`snapshot + 0x214`,
  count `0x20`) unconditionally before testing `mask == 0x40`:
  - `0x008A5C90` (called from `0x008A7725`) and `0x008A53D0` (called from
    `0x008A6D2F`) both call `0x008A5220` -> `0x008AA570` (`0x008AA588..0x008AA610`:
    32-panel transpose loop via `0x51E440`, `push 0x60; push eax; push 0xF400F4;
    call 0xBA9CE0`). `0x008A5319` (`cmp [esp+0x4c], 0x40`) only gates the
    shadow/light matrix calculation after `0x008AA647`, and `0x008A5E6F` /
    `0x008A5613` (`cmp [reg+0x184], 0x40`) only append the separate gauge-needle
    pass (`0x008A4660` / `0x008A4970`, `g_InstrumentTransforms`) after the main
    kind-1 draw (`0x00697F10` / `0x006C2000`).
  - `0x008A8A50` (called from `0x008A9201`) calls `0x008A8180`
    (`0x008A8198..0x008A8220`, uploading the same 32 `g_PanelTransforms`) before
    switching on mask (`0x008A8B4B`: `2 -> kind 2`, `0x40 -> kind 1`, else `0`).
- **Vanilla fleet audit (`out/vanilla/Install/dngvehicles.sp`):** 147/147
  non-trailer vanilla kind-1 interiors skin moving exterior panels directly in
  part 0 via vertex semantic 9 `(slot, model, light_id, 1)` across all kind-1
  materials (`_Interior`, `GLOBAL_Chassis_LOD1`, `GLOBAL_LOD_Chrome`,
  `GLOBAL_Chassis_Chrome`, `GLOBAL_Glass_LOD5`, `GLOBAL_Chassis_Simple`),
  including hood (role 4, 144 cars), boot (role 5, 132), doors (31/32), mirrors
  (40/41), spoilers (124, 35 cars), and independent role-0 panels (31 cars).
  Therefore kind-1 vertices skinned to a UPVH `POPUP_HEADLAMP` (`0x4C48`) slot
  animate automatically with `mod_popup_lamps.cpp` / `0x00876F20` without any
  engine or ASI change.

**Forza cockpit carbin audit (16 FH1 animated + 31 FM4 mesh-pair cars):**
- **31/31 FM4 mesh-pair cars** carry **0** `headlight*` sections in
  `<car>_cockpit.carbin` (cockpit support for FM4 mesh-pair cars awaits #122's
  FM4 exterior mesh-pair switching).
- **16/16 FH1 animated pop-up cars** carry their exact GR2-bound LOD-0 headlamp
  sections in `<car>_cockpit.carbin` (`headlightL`/`headlightR`,
  `BMW_M1_81` and `LAM_Countach_88` `headlight{L,R}down`, `PON_GTOJudge_69`
  `headlight{L,R}_Cover`), which `convert_interior` previously stripped via
  `LIGHT_SECTIONS` (`opts.headlights = False`) and never skinned in `s9`.
- **Sweep visibility (`POPUP_CULL_FRACS = (0.0, 0.25, 0.5, 0.75, 1.0)`):**
  - 3 hidden-grille-cover cars (`CHE_CamaroSS_69`, `DOD_ChargerRT_69`,
    `PON_GTOJudge_69`) have 0 visible triangles across all 5 poses and cull to
    0 triangles (0 bytes added to kind 1).
  - 13 pop-up cars expose 321..3,716 triangles in cockpit view (`MAZ_RX7_97`
    3,716, `FER_GTO_84` 3,431, `MAZ_Miata_94` 3,256, `LAN_Stratos_74` 3,245,
    `TOY_Sprinter_85` 3,141, `LAM_MiuraP400_67` 3,016, `LOT_ElanSprint_72`
    2,848, `BMW_M1_81` 2,654, `FER_F40_87` 1,769, `FER_355Challenge_95` 1,608,
    `LAM_Countach_88` 1,398, `LAM_DiabloSV_97` 1,300, `CHE_CorvetteStingray_67`
    321 — of which 191 triangles are only exposed mid-sweep as its 180° drum
    rolls over). 8 of those 13 had 0 non-glass triangles visible in the closed
    pose.
  - Matching UPVH `POPUP_HEADLAMP` records to `cf.static` section names uses
    Forza's GR2 bind pivots (`car.folder/animation`, float32 hinge roundtrip
    `< 1e-6 m`), because on `PON_GTOJudge_69` the stationary `headlightL/R`
    sections sit closer to the hinge pivot (`2.7 cm`) than the moving
    `headlightL/R_Cover` sections (`5.8 cm`).
  - Stowed pods sit inside the nose cavity (`sky_closed` median `0.000..0.031`
    on RX-7, F40, 355, Miata, Countach vs `sky_open` median `0.250..0.438`),
    so `_merge_popup_open_sky` takes `max(closed, open)` per vertex with open
    occluders.
  - All 16/16 FH1 animated pop-up cars build at 0 mm decimation with 0
    straddling triangles and pass full archive lint.

### FM4 `0x4C53` mesh-pair pop-up headlamps in cockpit view (#909)

Confirmed-static (`Driver.exe` 1.04 disassembly, 30-car FM4 carbin/atlas/lid
audit, 30-car FM4 + 16-car FH1 build & archive lint); confirmed-runtime (paired
headless VM1 runs `vm1-20261221-234332` before vs `vm1-20261221-234950` after on
`DET_Pantera_71`, `LOT_Esprit_02`, `FER_355Berlinetta_94`, `POR_914_70`, plus
FH1 `MAZ_RX7_97` control with `DriverEye,DriverEye+lit,DriverEye`, and 6-car
`render_compare diff` in `out/rc/popup-fm4-cockpit` showing 0 drawn differently
at rest and both controls `MAZ_RX7_97` / `NIS_370Z_10` byte-identical).

**Confirmed-static `Driver.exe` 1.04 kind-1 (`mask 0x40`) visibility-mask path:**
- `mod_popup_lamps.cpp` already hooks both `0x0087A8E0` snapshot copy call sites
  (`0x0087DAAF`, `0x0087DD36`) to swap `DOWN`/`UP` bits in
  `[vehicle + 0x850 + 0xA0..0xA7]`.
- `0x008A3F40` (called at `0x0087DB1A` and `0x008A2192`, clean/intact path) at
  `0x008A456B..0x008A4597` and `0x008A3820` (called at `0x008A44BD` and
  `0x008A4633`, damaged path) at `0x008A3D6E..0x008A3D9A` both compute full
  64-bit `1ULL << record.model` via `__allshl` (`0x00C28F60`, including
  `model = 32` in `edx` on hosts 146/175) against `[snapshot + 0xA0..0xA7]`,
  zeroing `g_PanelTransforms[record.slot]` via `0x0049A440` when clear.
- `0x008A21FF -> 0x008A64F0` copies those 32 matrices into `snapshot + 0x214`,
  which `0x008A5220 -> 0x008AA570` (`0x008A5526`, `0x008A5DDE`) and
  `0x008A8A50 -> 0x008A8180` (`0x008A91BC`) upload verbatim to
  `g_PanelTransforms` (`0x00F400F4`, count `0x60`) for kind-1 (`mask 0x40`)
  draws. No ASI change is needed.
- `car_render.py` also filters `hidden_models` (`vmask == 0`) on `kind == 1` to
  match `0x008A456B`/`0x008A3D6E` at rest.

**Forza data findings across all 30 FM4 `0x4C53` cars:**
- **No closed lids baked into `<car>_cockpit.carbin`:** Raycasting the top
  surface centre of every car's `<base>down` headlamp across all cockpit-carbin
  exterior sections (`hooda`, `a_pillar`) confirms 0/30 cars bake closed lids
  into `hooda`/`a_pillar` (only the headlamp bucket recess/frame sits 3–20 cm
  below `DOWN`, or nothing at all). Previously, the outer `shell` (LOD 5)
  already drew `DOWN` unskinned. Skinning `shell`'s `DOWN` sections to
  `(down_slot, down_model, 0, 1)` keeps rest appearance byte-for-byte identical
  while collapsing stowed lids cleanly when `Headlights == 1`.
- **Main-carbin vs `_LOD0` atlas packing differs:** Comparing main-carbin
  `nodamage.xds`/`Lights.xds` (`lod0=False`) against `nodamage_LOD0.xds` /
  `lights_LOD0.xds` (`lod0=True`) at `UP` UV footprints shows large packing
  mismatches (e.g. `ACU_NSX_97` `headlightLUp` `black` samples `(21.5, 23.3, 21.5)`
  on `nodamage.xds` vs white filler `(255, 255, 255)` on `nodamage_LOD0.xds`;
  `FER_355Berlinetta_94` `head_light` samples `(53, 58, 58)` on `Lights.xds` vs
  reddish `(143, 114, 114)` on `lights_LOD0.xds`; `POR_914_70` `head_light`
  differs by 58 RGB). Promoted LOD-1 `UP` sections therefore resolve through
  `_CockpitAtlasCache` virtual families `MAIN_NODAMAGE` (`nodamage*main`, so
  `fm.base_family == fm.NODAMAGE` preserves paint-through and gloss) and
  `MAIN_LIGHTS` (`lights#raw`, applying `PWL_TO_SRGB_LUT` while staying disjoint
  from cockpit `lights_LOD0`), added to the interior atlas only when kept `UP`
  geometry packs textured/swatch subsections on them.
- **Visibility culling & sky AO isolation:** Stationary cockpit culling runs
  without `UP` (so `UP` never occludes `hooda`/`a_pillar` at rest); `UP`
  culling runs against stationary cockpit + stationary shell with `DOWN`
  excluded; stationary/shell/chase sky AO uses stowed `cockpit_occluders`, and
  `UP` sky AO bakes against `swap_up_occluders` (`DOWN` excluded).

**30-car FM4 `0x4C53` kind-1 audit (`out/after-fm4-30`, all 30/30 archive-lint ok, 0 mm decimation, 0 straddling tris):**

| Car | Host | `DOWN (s,m)` | `UP (s,m)` | Kind-1 MDXN | Kept `UP` tris | `s9` `DOWN` tris | `s9` `UP` tris | Main `ND`/`LT` |
| --- | ---: | :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| ACU_NSX_97 | 227 | (18, 20) | (19, 27) | `0x429800` | 213 | 27 | 213 | Y / Y |
| BMW_850CSi_96 | 135 | (18, 20) | (19, 28) | `0x826800` | 337 | 88 | 337 | Y / Y |
| BMW_M1Design_81 | 205 | (15, 18) | (16, 25) | `0x462000` | 454 | 32 | 454 | N / Y |
| CHE_CamaroZ28_69 | 146 | (22, 25) | (23, 32) | `0x411800` | 0 | 34 | 0 | N / N |
| CHE_CorvetteGrandSport_96 | 161 | (17, 19) | (18, 26) | `0x807000` | 284 | 4 | 284 | N / N |
| CHE_CorvetteZ06_02 | 161 | (17, 19) | (18, 26) | `0x437800` | 233 | 72 | 233 | Y / Y |
| CHE_CorvetteZR1_70 | 161 | (17, 19) | (18, 26) | `0x441000` | 214 | 76 | 214 | N / Y |
| DET_Pantera_71 | 161 | (17, 19) | (18, 26) | `0x3ef000` | 593 | 48 | 593 | Y / Y |
| DOD_ChargerDaytona_69 | 175 | (21, 27) | (22, 32) | `0x46f800` | 130 | 64 | 130 | N / N |
| FER_355Berlinetta_94 | 125 | (18, 20) | (19, 26) | `0x828000` | 187 | 40 | 187 | N / Y |
| FER_512TR_91 | 135 | (18, 20) | (19, 28) | `0x419800` | 719 | 164 | 719 | Y / Y |
| HON_NSXR_92 | 227 | (18, 20) | (19, 27) | `0x428800` | 193 | 27 | 193 | Y / Y |
| JAG_XJ220_93 | 240 | (18, 20) | (19, 27) | `0x43f000` | 88 | 12 | 88 | N / N |
| LOT_EspritTurbo_80 | 195 | (15, 18) | (16, 23) | `0x420000` | 580 | 80 | 580 | N / Y |
| LOT_Esprit_02 | 151 | (17, 22) | (18, 28) | `0x434800` | 603 | 108 | 603 | N / Y |
| MAZ_RX7SpiritR_02 | 278 | (19, 22) | (20, 28) | `0x83e800` | 328 | 22 | 328 | Y / Y |
| MAZ_RX7_85 | 130 | (19, 21) | (20, 30) | `0x434000` | 369 | 64 | 369 | Y / Y |
| MAZ_RX7_90 | 278 | (19, 22) | (20, 28) | `0x436000` | 296 | 64 | 296 | Y / Y |
| MIT_Starion_88 | 278 | (19, 22) | (20, 28) | `0x43e000` | 370 | 80 | 370 | N / N |
| MRC_CougarEliminator_70 | 175 | (21, 27) | (22, 32) | `0x474800` | 0 | 0 | 0 | N / N |
| PON_FieroGT_88 | 171 | (18, 20) | (19, 29) | `0x421800` | 388 | 4 | 388 | N / Y |
| PON_TransAmGTA_87 | 238 | (19, 23) | (20, 30) | `0x41d800` | 665 | 22 | 663 | Y / Y |
| PON_TransAm_02 | 238 | (19, 23) | (20, 30) | `0x42d000` | 188 | 74 | 184 | N / N |
| POR_914_70 | 171 | (18, 20) | (19, 29) | `0x46e800` | 258 | 104 | 258 | Y / Y |
| POR_944Turbo_89 | 278 | (19, 22) | (20, 28) | `0x436800` | 404 | 12 | 404 | Y / N |
| TOY_2000GT_69 | 205 | (15, 18) | (16, 25) | `0x474000` | 504 | 6 | 504 | Y / Y |
| TOY_CelicaSupra_84 | 171 | (18, 20) | (19, 29) | `0x428800` | 467 | 44 | 467 | N / Y |
| TOY_MR2GT_95 | 278 | (19, 22) | (20, 28) | `0x41c800` | 295 | 84 | 295 | Y / Y |
| TOY_MR2SC_89 | 195 | (15, 18) | (16, 23) | `0x824000` | 472 | 14 | 472 | N / Y |
| TOY_Supra20GT_92 | 229 | (18, 20) | (19, 30) | `0x41c000` | 202 | 12 | 202 | Y / Y |

All 16/16 FH1 `0x4C48` cars (`out/after-fh1-16`) rebuild identically (0 mm
decimation, 0 straddling triangles, exact triangle-count match with PR #912).

## Outer shell: visibility-culled LOD 1 (#1035)

Confirmed-static across all 721 cached FH1+FM4 cars (697 non-stub measured, 13
stubs, 11 missing tick tables) and confirmed-runtime on VM 2
(`vm2-20261225-160658` before vs `vm2-20261225-161009` after).

- **Root cause:** Forza's `<car>_cockpit.carbin` (LOD 0) pairs with the
  exterior carbin's finest body (`<car>_lod0.carbin` / main-carbin LOD 1),
  never far-distance LOD 5 (~500 triangles for the whole body). Previously
  `CockpitOptions.shell_lod` defaulted to `5` (retired under #1035) only because
  `shell` was never visibility-culled; `shell_closes()` stepped finer on just
  26/697 cars (15 to LOD 1, 11 to LOD 4), leaving 671/697 at LOD 5. Across the
  697 non-stub cached cars, coarse LOD-5 shell chords intruded `>= 5 mm` in
  front of the `(cockpit LOD 0 + shell LOD 1)` DriverEye reference (`70°` hFOV,
  16:9) over `>= 1%` of the frame on **437/697 cars (63%)** and `>= 5%` on
  **153/697 cars (22%)** — slicing across gauges (`MER_300SLR_55` 2.1%,
  `RAD_SR8LM_10` 4.9%), front-fender louvers (`ACU_15/26/66_ARX01b_08`
  5.3–5.9%, `RAD_SR8LM_10`), windscreens and A-pillars (`PEU_10_908_11` 28.0%,
  `AST_007/6_AMRLola` 26.5%, `SUZ_1_SX4_11` 26.1%, `POR_17_962C_87` 17.1%,
  `FIA_595_68` 9.6%, `CHE_BelAir_57` 9.7%, `DOD_ChargerSRT8_06` 8.7%), and
  open-top cowls (`LOT_2Eleven_09` 5.0%, `LOT_Eleven_56` 4.1%).
- **Derived rules (`cockpit/interior.py`, `cockpit/visibility.py`):**
  1. **`shell_lod = 1` + head-eye visibility culling:** `_cull_shell` culls the
     LOD-1 shell against stationary uncropped cockpit sections (excluding
     animated pop-up headlamp lids, including FM4 `0x4C53` stowed `swap_down_set`
     lids which vanish when `Headlights == 1`, so pocket geometry behind stowed
     lids — e.g. 25 triangles on `FM4/MAZ_RX7_90` — is preserved) plus the
     stationary shell itself across `cull_offsets(vo3d_data)`. Across 697
     non-stub cars, culled LOD-1 shell drops from median `16,660` (p90 `18,599`,
     max `24,242`) to median `2,067` (p90 `3,577`, max `11,707`) triangles — a
     median delta of `+1,150` tris over unculled LOD 5 while saving up to
     `16,980` tris on cars that previously stepped to unculled LOD 1. When
     `DECIMATE_LADDER` runs (`cell > 0`), `decimate_section(..., lod=lod)`
     clusters the culled LOD-1 shell alongside the cockpit instead of falling
     back to chord-bridging LOD 5.
  2. **Forza LOD-0 cabin allowlist on `shell`:** When `cf.lod0_atlases` is
     true, `_shell_plan` excludes main-carbin sections matching
     `fm.is_cockpit_cabin` (`FH1 0x82da03d0` / `FM4 0x828f9c30`), which never
     appear in `<car>_lod0.carbin` — removing stray unskinned static
     `steering_wheel001` (5 cars: `FIA_500AbarthSS_10`,
     `FIA_ShowCase500AbarthSS_10`, `FOR_Coupe_40`, `POR_911GT2_95`,
     `POR_996GT3_04`) and duplicate main-carbin `seatL`/`seatR` (11 cars).
  3. **Merged exterior-view cabin `body:interior`:** When `cf.lod0_atlases` is
     true and main-carbin `interior` has `0` triangles at `lod`,
     `_strip_merged_cabin_shell` drops `body`'s low-poly `interior`-technique
     subsection (`1/721` cars: `FM4/POR_17_911GT3RSR_11`, `1,546` tris covering
     22.4% of DriverEye, absent from `POR_17_911GT3RSR_11_lod0.carbin`), while
     preserving legitimate exterior headrest/hatch `interior` subsections
     present in `_lod0.carbin` (`PAN_11_LMP_03`, `AST_DBR1_58`,
     `CHE_CorvetteZR1_09`).
  4. **Main-carbin atlas sampling for flat shell trims/badges:** `_collect_flat_colours`
     samples `atlases._main` (`nodamage.xds` / `Lights.xds`) for all flat shell
     subsections instead of cockpit `nodamage_LOD0.xds` (which landed
     `POR_911GT2_95` `body:weatherstrip` wipers on white `(255, 255, 255)`
     filler instead of `(3, 5, 6)` and fell back to `FLAT_DEFAULT` on shell
     badges). `derived_flat_colour` unwraps `fm.technique_source(sub.material)`
     for procedural trims and `fm.texel_scale`, and `CockpitBinding` routes
     non-paint/glass/chrome/skip shell subsections directly to `flat_map`
     instead of `Texturing.material()`, preventing `dsf_trim_grey~*` /
     `dsf_trim_gloss~*` subsections from colliding with cockpit `nodamage_LOD0`
     swatches (`POR_17_962C_87`, `MER_300SLR_55`, `DOD_ChargerSRT8_06`,
     `PEU_10_908_11`, `POR_17_911GT3RSR_11`).
- **Verification (11-car `out/before` vs `out/after`):** Kind 0 and kind 2 are
  byte-identical on all 11 cars; kind-1 MDXN grew by `+34..+150 KiB` (0 mm
  decimation, 11/11 lint ok). `render_compare run --entries interior` dropped
  to `0.00` on `POR_17_962C_87`, `FIA_595_68`, `PEU_10_908_11`, `POR_911GT2_95`,
  and `DOD_ChargerSRT8_06`, with zero exterior shell intrusions remaining on
  `MER_300SLR_55`, `RAD_SR8LM_10`, `ACU_15_ARX01b_08`, `POR_17_911GT3RSR_11`,
  `LOT_Eleven_56`, and `NIS_370Z_10`. Paired headless VM probe (`vm2-20261225-160658`
  vs `vm2-20261225-161009`) confirmed clean DriverEye view in game on
  `MER_300SLR_55`, `RAD_SR8LM_10`, `ACU_15_ARX01b_08`, `POR_17_962C_87`, and
  `FIA_595_68`.

## Risks and open questions

1. **Gauges:** DSF needles are linear, so uneven Forza dials are approximated
   (up to ~30° on Golf R / TT RS); Forza's own runtime rotates `_min` linearly
   by `MaxRotation × param` (`FM4 0x8236ff70`, `FH1 0x8245a890`) rather than
   interpolating `_mid`/`_max`. Tach reads >= idle (`p40`) even engine-off, as
   in vanilla.
2. **DXT1 interior atlas:** Confirmed-static across all 147 vanilla kind-1
   interiors: 147/147 `_Interior` textures are 512×512 DXT5 (the 9 DXT1
   textures in kind-1 entries are small digital-dial textures), and GPCH 169
   pass 0 PS multiplies `g_hSpecularIntensity` (`0.03`, power 24) by diffuse
   alpha `r2.w`. DXT1 forces full `0.03` specular across the cabin to save
   175 KiB toward `INTERIOR_MDXN_LIMIT` (`0x12D000`) (`TODO(fit, #507)`).
3. **Visibility culling:** `cull_offsets(vo3d)` covers `Driver.exe` 1.04's
   G-force head sway (`±0.10 m` X/Z, `±0.07 m` Y), parked full-right
   eye (`p583` forward, #937), and steady-state driving speed advance (`p542`
   forward when `p542 > max(0.100, p583)`, #937). Rearward samples still use
   `max(p542, p583)` (`CULL_OFFSETS` defaults to the 150-host max `0.275 m`).
   Look-back (`0x005b6420`, `p451..453`) jumps behind the cabin and is not included.
4. **Interior paint:** Samples `PAINT_TEXEL_UV` on `GLOBAL_Chassis_LOD1`, as
   vanilla interiors do (`lights.md`, "Paint").
5. **Right-hand drive:** Confirmed working in game (FG Falcon, host-132 ports
   after #318); head camera and hand rig accept negative `marker.x`.
6. **Interior door cards:** Left on the chassis record rather than skinned to
   door records (full-entry door cards follow Forza door parts, `damage.md`).
7. **Label cut-out colour:** Retired in `#507` PR C (`FORZA_Decal_LOD1` GPU
   `clip(t.a - 0.5)` in kind 1; see section below).
8. **Open issues:**
   #287 (HUD/pod sizing & Panoz LMP),
   #505–#508 (fitted-rule audit items), #547 (DSF Enhanced FOV scalar).

## Digital dash tracks: BGF action flags, shift lights, static nested sub-components, and mixed meters (#506 PR A)

Confirmed-static across all **416/416** cached FM4 + FH1 `.bgf` scenes (zero
shader ABI change to `FORZA_Dashboard` / `FORZA_Dashboard2K`):

1. **BGF slide reference `(u8 kind, u8 enabled, u16 index)` (`anark.parse_slides`, `dash_scene._build_slide_index`):**
   Each 4-byte entry in a BGF slide entry's reference list is big-endian `>BBH`
   `(kind, enabled, index)`, not `(u16 on, u16 track_index)`. Across all 19,124
   slide references in 416 cached `.bgf` files:
   - `kind == 0` (`0x0000`: 9,992; `0x0001`: 6,800): **16,792/16,792** index
     `bgf["tracks"][index]` with `tracks[index]["elem"] == entry["elem"]` (0
     mismatches, 0 OOB).
   - `kind == 1` (`0x0100`: 1,166; `0x0101`: 1,166): **2,332/2,332** index the
     flat action list of `bgf["events"]` (`events_elem == entry["elem"]` or
     `elems[events_elem].parent == entry["elem"]`, 0 mismatches, 0 OOB).
   Previously, `if on` treated `0x0100`/`0x0101` as enabled track indices,
   causing `IndexError` crashes on `fm4/NIS_32_R390GT1_98` and
   `fm4/POR_17_962C_87` (where `len(tracks) == 6` and event action indices reach
   `11`) and binding unrelated tracks on 100 scenes with events. Separating
   `kind == 0` into `entry["tracks"]` and `kind == 1` into `entry["actions"]`
   (raising `ValueError` on unexpected kinds, plus guarding `on == 1`) brings
   loadable scenes from **414/416 -> 416/416** (0 crashes).
2. **`METER_SHIFT_LIGHTS` exact native coverage `116 -> 117/119`:**
   - **Inactive slide entry (`fm4/SUZ_1_SX4_11`):** `Rectangle_RED2` has
     `active == 0` on `PROGRESS` and `active == 1` (with its transform) only on
     `FLASH`. Treating `active == 0` as constant `opacity = 0` on that slide and
     extracting its layer and foreground on its active slide (`FLASH`), while
     verifying non-opacity properties agree across active slides, moves
     `SUZ_1_SX4_11` onto native `FORZA_Dashboard` (`<= 1.60/255` max EDRAM diff
     across `0%..100%`, mid-ramp windows, and `flash_ms = 50, 125, 150`).
   - **Deferred (`fm4/WIE_GTMF5_10`, `fm4/WIE_GTMF5_11`):** Both animate
     `opacity` (`20 -> 70`, `0 -> 50`) alongside `diffuse.r/g/b` under FM4's
     squared-alpha EDRAM (`oC0.w = (tex.a * op)^2`), which is non-affine in
     linear EDRAM interpolation (`33.5..34.5/255` mid-ramp error). Both remain
     cleanly on fallback rather than shipping an approximation.
3. **Static-child nested `e.type == 7` sub-components & fixpoint partial extraction on mixed meters:**
   - **Static-child nested `e.type == 7` (`fm4/CHE_4_CorvetteZR1_11`,
     `fm4/POR_26_GT1_98`):** When a nested `e.type == 7` sub-component has 0
     active tracks on its active slide, scaling its parent `PROGRESS` curve by
     the descendant chain's constant static opacity preserves `parent_slide` and
     `tach_max` exactly (`<= 1.32/255` max EDRAM diff including mid-ramps),
     raising full-native `METER_TACH` from **13/115 -> 15/115**.
   - **Looping `mode == 0` nested `e.type == 7` flash shutters:** Rejected in
     `dash_tracks.py` rather than reusing `SHIFT_LIGHTS`'s `0.9 * redline`
     threshold (which differs from Forza's `METER_TACH` `parent_slide` RPM gate
     by `352..1,770 RPM`). Left for a future shader ABI carrying the parent RPM
     gate.
   - **Fixpoint partial LED extraction on mixed meters:** Opacity LEDs whose
     layer boxes have zero overlap with the remaining fallback's changed pixels
     across `digital_dash.RPM_STEPS` (iterated to a fixpoint so a dropped
     candidate can never overlap a kept layer) are extracted onto native
     `FORZA_Dashboard` while keeping `METER_TACH` off `layers.meters`. This
     moves **16 scenes** (`fm4/AUD_3_R18TDI_11`, `fm4/MCL_59_MP412C_11`,
     `fm4/MER_35_SLSAMG_11` [6 LEDs], `fm4/AST_009_AMROne_11`,
     `fm4/FER_62_F458_11`, 10 MFD cars, and `fh1/AST_V12Zagato_12`) onto exact
     native LEDs with **0 `bar_layer_overlaps`**, while leaving overlapping
     overlays (`HON_S2000_03`, `LEX_LFA_10`, `VIP_Viper_13`) on fallback.
   - **Dense EDRAM verification across all 19/19 newly moved/extracted scenes:**
     `<= 1.60/255` max EDRAM diff across `[0%, 25%, 50%, 75%, 90%, 95%, 100%]`,
     exact mid-ramp timestamps, and `flash_ms = 0, 125`.
   - **Remaining under `#506`:** looping `mode == 0` nested `e.type == 7` flash
     shutters (parent-RPM-gated shader ABI), FM4 squared-alpha `opacity + RGB`
     ramps (`WIE_GTMF5_10`/`11`), continuous-wipe transform/mask tachometers,
     2D `GEARED_RPM_PROGRESS_BAR`, and `TEXT_CLOCK`.

## Continuous-wipe digital tachometers (#506 PR B)

Confirmed-static across all **416/416** cached FM4 + FH1 `.bgf` scenes and
confirmed-runtime across 4 newly converted v3 wipe archetypes + 1 untouched v2
control in headless VM 1 runs (`vm1-20261226-162817` before vs
`vm1-20261226-222151` after-v3):

1. **Distinct `FORZA_DashboardWipe` / `FORZA_DashboardWipe2K` shaders &
   capability `archive.dash_shaders_v3` (`dash_shader.py`, `patch.h`, `dsfcar.py`):**
   - Existing `FORZA_Dashboard` (`0xF024A060`, `archive.dash_shaders_v1`) and
     `FORZA_Dashboard2K` (`0xF024A061`, `archive.dash_shaders_v2`) remain
     byte-for-byte unchanged for all non-wipe FM4/FH1/FH4 dashboards.
   - Cars with a `Track.wipe` layer bind distinct wipe shader variants
     `FORZA_DashboardWipe` (`0xF024A062`, 7,992 B) or `FORZA_DashboardWipe2K`
     (`0xF024A063`, 9,488 B), gated by capability `archive.dash_shaders_v3`
     so older ASIs (`v1`/`v2` only) reject wipe packages and SSIC injection
     cleanly appends the 2 new UIDs into pre-v3 archives (`20 -> 22` GPCHs).
   - Control-row byte 61 (`field(a, 61)`) selects the blend mode on wipe
     shaders: `< 0.25` (`0`) -> linear opacity, `0.25..0.75` (`128`) ->
     monotonic reveal-threshold wipe, `> 0.75` (`255`) -> FM4 squared opacity.
   - In wipe mode (`128`), `on.rgb` stores `sRGB(E_full^2)` (identical encoding
     to `base`, matching static pixels and reducing bright-end BC3 error), and
     `on.a` stores the 8-bit reveal threshold `t_act` in `[1..253] / 255`
     (`255 / 255` = static/never-lit, leaving a 2-step float32 safety margin so
     `w == 0` at `frac == 1.0`):
     `p = saturate(rpm / max(1, tach_max)) * (253.0 / 255.0)`,
     `w = saturate((p - on.a) * 255.0 + 1.0)`,
     `rgb += (sqrt(max(on.rgb, 0)) - rgb) * w`.
   - `digital_dash._live_rgb()` mirrors the byte-61 wipe math for offline
     previews, and `dash_tracks._guard_boxes()` disables guard expansion
     (`byte 60 = 0`) on wipe layers.
2. **`O(log N)` spatial-bisection extractor & strict `EDRAM_LSB` quantized
   threshold validation (`dash_tracks._wipe_layers`, `_validate_wipe_thresholds`):**
   - Evaluates unextracted `METER_TACH` elements (keeping static foreground and
     text matching `base_img`, excluding already-extracted DSF needles and
     opacity/colour layers) across `16` coarse intervals (tracking the last
     `< 0.5 -> >= 0.5` crossing per pixel) followed by `4` bisection levels
     (`256` bins quantized to 8-bit `q in [1..253]`, ~`32 RPM` step on an
     `8,000 RPM` tach).
   - **Post-refinement quantized shader validation (`_validate_wipe_thresholds`):**
     evaluates the actual quantized shader step
     `w = saturate((p - q/255) * 255 + 1)` across all 16 coarse frames and all
     ever-changing shown pixels (including returning pixels), using only the
     single hardware constant `EDRAM_LSB = 1.0` (1 quantization unit of Xbox
     360 `COLOR_FORMAT_8_8_8_8` `0x18280186`, #813):
     (a) overall mean quantized EDRAM error across all `(ever pixel, frame)`
     `< EDRAM_LSB` — rejects uniform gradual fades (`56.03125` on 0..255
     16-frame fade); (b) on every frame `k`, every off-edge pixel (strictly
     outside its own coarse transition step `k == bin_idx + 1` and the shader's
     centered ramp + quantization window `|p - (q - 0.5/255)| <= 1.5/255`,
     including all returning pixels in `ever & ~changed`) must satisfy
     `off_vals.max() <= EDRAM_LSB` and `off_vals.mean() < EDRAM_LSB` (with the
     off-edge pixel count as denominator) — rejects any single-frame transient
     or non-monotonic bounce regardless of pixel count.
   - **Pre-BC3 quantized threshold reconstruction across all 44 accepted wipe
     scenes:** overall mean error **`0.1818`** (median `0.1497`, max `0.7097`
     on `HON_S2000_03`); max single-pixel error at the 1-LSB transition ramp
     **`127.5`** (median `82.5`); off-edge mean **`0.000002`** (max
     `0.000057`), off-edge max **`1.0`** (`42/44` scenes `0.0`, `2/44` `1.0`).
   - **BC3 alpha-block encoding (`_filtered_wipe_tile`):** resizes `E_full` via
     Lanczos in `edram_to_srgb_u8` space, extends `t_act` smoothly across the
     tile via Jump Flooding Voronoi fill (`_voronoi_fill`) + bilinear resize,
     activates whole 4×4 BC3 blocks containing at least one unprotected
     1-texel-dilated changed texel (`dil & ~prot`), and clamps protected live
     digit/gear rects (`digs`) and sibling layer boxes to `255` (`w == 0`).
     Across all **44/44** accepted wipe scenes, **0** mixed 4×4 BC3 alpha
     blocks occur at either 512 or 2K (if a future scene shares a 4×4 block
     between a protected rect and adjacent wipe texels, protected texels remain
     `255` with zero bleed while adjacent wipe texels in that shared block
     incur 8-level BC3 alpha quantization against `255`).
3. **Scene-needle exclusion & `METER_TACH_MEMORY` cleanup (`dash_tracks.py`,
   `digital_dash.py`):**
   - Passing extracted DSF scene-needle element indices (`exclude`) into
     `extract_layers` skips turning needles already converted to `_Dials`
     geometry (`fh1/LEX_LFA_10` `Pivot`, `fh1/LR_RangeRover_12`,
     `fm4/DOD_ShelbyOmniGLHS_86`), unlocking `fh1/LEX_LFA_10`'s 3 nested
     static-child `e == 7` colour rings (`Green`/`Red`/`Red2`) as native
     opacity layers and letting pure-needle scenes skip the sampled fallback
     with 0 layers.
   - Removed `"METER_TACH_MEMORY"` from `digital_dash.RPM_METERS`: only 2
     scenes bind it (`fh1/LEX_LFA_10`, `fh1/VIP_Viper_13`), both peak-hold
     ghost needles with no DSF input channel in `FUN_00891670`. Removing it
     clears the last 3 `bar_layer_overlaps` on `fh1/LEX_LFA_10` (`3 -> 0`).
4. **416-scene FM4/FH1 offline survey (`e65e0f6c` before vs after):**
   - Full-native `METER_TACH`: **15/115 -> 60/115 (+45 scenes moved: 44 wipes
     + `LEX_LFA_10` opacity)**, plus **2** pure-needle scenes
     (`LR_RangeRover_12`, `DOD_ShelbyOmniGLHS_86`) cleanly skipping fallback:
     - Cluster 3 (`position.x` linear slide): **28/28** moved
     - Cluster 4 (`scale.x` / `scale.y` bars): **8/8** moved
     - Cluster 6 (radial wipes + UV scrolls): **7/9** moved (**5** radial +
       **2** UV-scroll)
     - Colour-ramp with looping flash (`fm4/MER_35_SLSAMG_11`): **1/1** moved
     - Opacity after needle exclusion (`fh1/LEX_LFA_10`): **1/1** moved
     - Cluster 5 (hand-keyframed MFD L-bars): **0/43** moved — in Forza's
       shared MFD L-bar `.bgf`, `Tach_Dial`'s hand-keyframed `position.x/y`
       oscillates backward (`-6 -> -3 -> 14 -> 10 -> 19 -> 14 -> 21`) behind
       `LCD_Mask`/`Mask1`, causing 20–88 EDRAM-level backward grazes and 4–88
       level returning corner flashes; all 43 stay cleanly on fallback under
       strict `EDRAM_LSB` monotonicity.
   - **0** BC3 control-block errors, **0** `bar_layer_overlaps`, **0** mixed
     4×4 BC3 alpha blocks at 512 & 2K across all 44 wipe scenes, **0** layout
     failures, and **0** regressions on existing FM4/FH1 and FH4
     (`test_fh4_gauge_layers`) `FORZA_Dashboard` cars.
   - Dense 8-point post-BC3 2K EDRAM mean error on changed tach pixels vs
     `dash_scene` reference: `PAG_ZondaR_10` `2.39`, `FER_62_F458_11` `2.91`,
     `LEX_LFA_10` `3.10`, `BMW_79_M3GT2_10` `3.61`, `AST_V12Zagato_12` `3.61`,
     `MAS_GranTurismoS_10` `4.04`, `ACU_66_ARX01b_08` `4.28`, `HON_S2000_03`
     `4.40`, `AST_Cygnet_11` `4.51`, `MER_35_SLSAMG_11` `7.71`.
5. **Paired 6-car v3 build, `render_compare diff`, and confirmed-runtime VM check:**
   - Built `out/after-v3/dngvehicles.sp` (6/6 lint clean) across
     `FER_F50GT_96@fh1` (ID 1, honest-fallback MFD L-bar), `HON_S2000_03@fh1`
     (ID 2, radial wipe), `ACU_66_ARX01b_08@fm4` (ID 3, linear slide),
     `BMW_79_M3GT2_10@fm4` (ID 4, scale + shift LEDs), `AST_V12Zagato_12@fh1`
     (ID 5, UV-scroll + live RPM text), and `POR_26_GT1_98@fm4` (ID 6,
     untouched native v2 control). Verified directly inside the built archive:
     SSIC carries all **22/22** custom GPCHs (`A060`–`A063`), IDs 2–5 bind
     `FORZA_DashboardWipe2K` (`0xF024A063`, `archive.dash_shaders_v3`), and
     IDs 1 & 6 remain on `FORZA_Dashboard2K` (`0xF024A061`,
     `archive.dash_shaders_v2`, with `FER_F50GT_96` byte-identical to
     `out/before-6` in `out/rc/dash-wipe-506-v3`).
   - **Confirmed-runtime (VM 1, 1600×900, `-DriveSeconds 8 -ShotSeconds 2`,
     `vm1-20261226-162817` before vs `vm1-20261226-222151` after-v3 with
     freshly built `out/asi/dsfcars.asi` advertising `archive.dash_shaders_v3`,
     `stage=finished`, `crashed=False`, 60 speed samples, top 153.3 mph):**
     All 4 v3 wipe cars sweep smoothly in DriverEye with crisp individual tick
     gaps, intact live speed/gear/RPM digits, and live shift lights
     (`HON_S2000_03` `observe-04`/`05` 79 -> 93 mph replacing the fused red
     smear with crisp separated radial ticks; `ACU_66_ARX01b_08`
     `observe-09`/`10`/`11` 176 -> 194 -> 131 mph with all 15 top shift-light
     LEDs lit; `BMW_79_M3GT2_10` `observe-16`/`17`/`18` with live top shift
     LEDs; `AST_V12Zagato_12` `observe-23`/`24` 6182 -> 5483 RPM), and
     untouched v2 control `POR_26_GT1_98` (`observe-28`/`29` 129 -> 159 mph)
     renders identically with zero regressions.
   - **Remaining under `#506`:** 43 hand-keyframed non-monotonic MFD L-bars
     (`Tach_Dial` `position.x/y` jitter), 2 non-monotonic rotating
     `METER_TACH` scenes (`fh1/KOE_Agera_11`, `fh1/VIP_Viper_13`), 2 2D
     `GEARED_RPM_PROGRESS_BAR` scenes (`LAM_Reventon_08`,
     `LAM_ReventonRoadster_09`), 2 FM4 squared-alpha `opacity + RGB` shift
     lights (`WIE_GTMF5_10`/`11`), looping `mode == 0` nested `e.type == 7`
     flash shutters (parent-RPM-gated shader ABI), and `TEXT_CLOCK` (`"12:00"`).

## Derived cockpit flat colours: `wood.xds` PWL decode, `DISPLAY_COLOUR`, and `FLAT_DEFAULT` (#507 PR B)

Confirmed-static across all **722** cached FM4 + FH1 cars (`shaders_v16.fxobj`,
`Shared.zip/textures.xml`, `Shared.zip/ShaderSettings/Normal.xml`, and all 148
car archives with cockpit `wood` subsections):

1. **On-demand `wood.xds` extraction (`port_car.extract_wood`, `WOOD_STAMP = "wood_source.json"`):**
   - Across 722 cached FM4/FH1 cars, **148** have non-empty `wood` subsections
     in `<car>_cockpit.carbin` (**0** in main `<car>.carbin`): **144** carry
     `wood.xds` (or capitalized `Wood.xds`) inside their Forza car archive
     (previously `0/148` extracted into `out/cache`, causing 100% to hit the
     fake brown `(84, 48, 26)` fallback — turning turned-aluminum, white
     rollcage, and dark Alcantara cabins brown), **3** cabin zips genuinely lack
     `wood.xds` (`FM4/MER_C32AMG_04` `interior:wood` 1,370 tris,
     `FM4/MIN_Clubman_11` `interior:wood` 66 tris, `FH1/VW_SciroccoR_11`
     `interior:wood` 81 tris), and **1** (`FH1/FER_F40_87` `a_pillar:wood`,
     3,956 tris) is an exterior cockpit section whose zip has no `wood.xds`.
   - `extract_wood` mirrors `badge2.xds` / `extract_brakes`: extracts both
     `wood.xds` and `Wood.xds` to canonical `wood.xds` under its own
     `wood_source.json` stamp (`game`, portable package basename, archive
     `path`, `check_files=True`) with zero full-roster cache invalidation and
     stale-`wood.xds` cleanup when a car's source changes to one lacking it.
2. **Exact Xenos PWL linear mean (`interior._load_wood_linear`, `geometry._procedural_flat_colour`):**
   - All **144/144** FM4/FH1 `wood.xds` headers set Xenos fetch constant
     `dword0` (`+0x1C` BE) to `0x810000FE`, `0x820000FE`, or `0x840000FE`
     (`dword0 & 0xFF == 0xFE`: `Sign{X,Y,Z} = 3 = GPUSIGN_GAMMA`, `SignW = 0`).
   - `_load_wood_linear` decodes each RGB channel with `Sign == 3` through
     `lamp_shaders._pwl_gamma_to_linear` (falling back to linear `byte / 255`
     for non-PWL `Sign == 0` channels) and averages in linear light before
     applying `cockpit_wood` `PaintScale / CABIN_BASE_PAINT_SCALE` (`0.25 / 0.50`
     default, overridden by per-car `ShaderSettings.xml` on 38 cars; `FH1 0xac154`,
     `FM4 0x2d740`). Across the 144 cars, exact linear PWL averaging fixes a
     median `12.0` / max `57.0` RGB channel error vs naive sRGB-byte averaging
     (e.g. `FM4/CHE_BelAir_57` `(84, 83, 84) -> (140, 140, 140)`,
     `FM4/DOD_2_ViperCC_08` `(64, 64, 64) -> (115, 115, 115)`). Resulting RGBs
     span `(11, 11, 11)` to `(255, 255, 255)` (e.g. `FM4/HYU_VelosterRMR_11`
     `(255, 255, 255)`, `FM4/SPY_Aileron_12` `(155, 164, 175)`, `FH1/AUD_R8GT_11`
     `(58, 58, 58)`, `FM4/ALF_GTA_65` `(178, 101, 57)`).
   - **Outside `wood` (`FH1/FER_F40_87` `a_pillar:wood`):** Forza's LOD-0
     remapper (`FH1 0x82da03d0`) leaves outside sections un-prefixed (`wood`),
     which does not exist in `shaders_v16.fxobj`, so Forza renders `missing`
     (`MISSING_BLACK_LINEAR = (0.001, 0.001, 0.001)` -> `(3, 3, 3, 255)`).
   - **3 missing-`wood.xds` cabin cars:** `Shared.zip/textures.xml` binds
     `CockpitWoodSampler` strictly to `%CARFOLDER%/wood.xds` with no shared
     fallback; an unbound Xenos sampler (`Type = 0`) returns `(0, 0, 0)`, so
     `cockpit_wood` evaluates `0 * PaintScale = (0, 0, 0, 255)` (retiring the
     fitted `(84, 48, 26, 255)` fallback from `FLAT_COCKPIT`).
3. **`DISPLAY_COLOUR`, `FLAT_DEFAULT`, and `dsf_dial_bezel`:**
   - `DISPLAY_COLOUR = (0, 0, 0, 255)`: `cockpit_digital_gauge` PS (`FH1 0x9f250`,
     `FM4 0x25cdc`) samples only `digitalGaugeSampler` (`DigitalGaugeTexture`
     cleared to `(0, 0, 0, 0)`) multiplied by `DigitalGaugeScale = 0.09` with no
     base colour in `interior_LOD0` (`11` cockpit no-BGF + `329` chase cars;
     retires `TODO(fit, #507)`).
   - `FLAT_DEFAULT = MISSING_BLACK_RGBA = (3, 3, 3, 255)`: matches `CCarBodyModel`
     `missing` PS (`FH1 0xf5490`, `FM4 0x1c9cc`; `0` real cockpit hits across 722
     cars; retires `TODO(fit, #507)`).
   - `dsf_dial_bezel` `(30, 30, 32, 255)` re-tagged from `#507` to `#505`
     (synthetic converter pod housing alongside `POD_BEZEL`).
4. **Paired 7-car build & `render_compare diff` (`out/before` `a9a3223e` vs `out/after` `cb93d82e`):**
   - `7/7` pass `port_car.run_lint` (`0` problems), `7/7` full entries (`k0`)
     byte-identical, `NIS_370Z_10` control `k0`/`k2` byte-identical and
     `renders_alike` (`0%` pixel diff).
   - `render_compare diff` (`out/rc/cockpit-flat-colours-507`): `7 changed
     (5 drawn differently, 2 alike), 0 unchanged`: `HYU_VelosterRMR_11`
     (`added rear3q 53%`, `dE 15.8`, white interior/rollcage), `FER_F40_87`
     (`trims cockpit 16%`, `dE 3.5`, black `a_pillar`/wipers), `SPY_Aileron_12`
     (`cockpit 10%`, `added rear3q 13%`, turned-aluminum dash), `AUD_R8GT_11`
     (`cockpit 10%`, dark Alcantara wheel/seats), `ALF_GTA_65` (`cockpit 4.6%`,
     `cabin 6.4%`, warm walnut wheel), `SAA_93TurboX_08` & `NIS_370Z_10` alike.

## Kind-1 `FORZA_Decal_LOD1` alpha-tested cockpit cutouts (`cutout_colour` retired, #507 PR C)

Confirmed-static and confirmed-runtime (`vm1-20261226-134348` vs `vm1-20261226-134704`):

1. **Why fitted `cutout_colour = (34, 34, 36, 0)` failed across the roster:**
   - Kind 1's `_Interior` atlas is DXT1 (no alpha channel), so `Texturing` previously
     replaced alpha-0 cutout texels with a fitted dark grey `(34, 34, 36, 0)` on
     `alpha_only` regions, leaving grey boxes over brushed-metal, light, or live-painted
     surfaces, and leaving shared UV rectangles (`interior:badge` sharing a region with
     opaque cabin trims, or `hooda`/`a_pillar` `emblem` / `stripe_badge`) completely
     unclipped without live garage paint.
2. **Engine, stride, skinning, and shader derivation (confirmed-static):**
   - **Stride-32 VXCK & passes:** `149/150` vanilla kind-1 interiors (100% of car hosts;
     only trailer `1123` lacks stride 32) carry a stride-32 `VXCK`, and `_Interior` MACOs
     define the same 6 `COLOUR_PASSES` + 2 `DEPTH` passes (`0xc41d2da4`, `0x55b3fefd`) as
     `FORZA_Decal_LOD1` (`GPCH 0xF024A041`) + `FORZA_DecalDepth` (`0xF024A044`).
   - **Skinning & lighting:** `FORZA_Decal_LOD1` transforms positions and normals by
     `g_PanelTransforms[(int)v.panel.x * 3]` (from `s9`, uploaded unconditionally for kind 1
     mask `0x40`, supporting `steering_wheel` rotation and animated pop-ups), and GPCH 169
     (`_Interior` PS) uses the identical PSSM + hemisphere ambient + directional diffuse
     equation as `FORZA_Decal_LOD1`. It draws opaque (`MODL extra = 5`, 0 transparent slots).
   - **Per-technique equations (`decals.cockpit_spec`):**
     - Outside sections (`hooda`, `a_pillar`, `mirrorL`/`R`, ...; `badge`, `badge2`,
       `emblem`, `stripe_badge`, `brake_badge`): reuse exterior `decals.spec(tech, settings)`,
       preserving live garage paint blend and clear-coat optics.
     - Cabin `badge` / `cockpit_badge` (`FH1 0xDB13C` / `FM4 0x3D050`): `PaintScale = 0.5`
       relative to `_Interior`'s `CABIN_BASE_PAINT_SCALE = 0.50` (`ink = PaintScale / 0.50`,
       default `1.0`), `clip = 0.5`. The Xbox pixel programs ignore the XML Phong
       fields (see "Cabin badge lighting" below).
     - Cabin `z_gauge_emissive_alpha` (`cockpit_gauge_emissive_alpha`, `Normal.xml`):
       `CockpitPlasticPaintScale = 1.0`, `CockpitSpecularAmount2 = 0.13`,
       `CockpitSpecularPower2 = 38.0`, `FresnelScalar = 0.0`, `clip = 0.5`.
   - **Packing, empty cutout culling, FH4, `ChaseCabin`, and mip shedding:**
     - `decals.plan_cockpit` packs each family (`interior`, `nodamage`, `badge2`,
       `MAIN_NODAMAGE`) at 1:1 into block-aligned DXT5 with `dwCaps |= 0x8000` (sRGB fetch);
       FM4/FH1 `.xds` sources convert Xenos PWL RGB to sRGB and copy mip-0 BC3 alpha blocks
       verbatim, while FH4 `fm.decoded_atlas` buffers pack directly as sRGB without double
       PWL conversion.
     - Exact conservative D3D9 bilinear `alpha >= 128` support (`paint_mask`) drops
       100%-transparent cutout subsections (e.g. `FOR_SVTRaptor_12` `hooda:stripe_badge`).
     - Routed subsections return `(fm.SKIP, None)` to `Texturing`, freeing `_Interior` atlas
       space and letting `ChaseBinding` fall through to `CockpitBinding`; `CockpitAtlasLayout`
       maps UVs dynamically from `raw_uv0` + `uv_transform` so lazily-culled `ChaseCabin`
       copies (`ensure_culled()`) work identically to unculled sections.
     - Installed under unused kind-1 UID namespaces `seed[3] ^ 0x74` (`TEXC`) and
       `seed[3] ^ 0x75` (`MACO`). On `mdxn_limit`/`read_limit` overflow, `decals.fit_cockpit`
       sheds kind-1 decal mips (keeping `>= 1` mip) before `DECIMATE_LADDER` decimates geometry.
3. **719-car FM4/FH1 offline survey (`0` errors, `0` regressions):**
   - `705/719` cockpit carbins have `COCKPIT_CUTOUT` subsections (`705` improved, `14` zero
     cutouts, `0` leftover non-tiling `ALPHA_TESTED` techniques outside `COCKPIT_CUTOUT`):
     - `692` cabin `badge` cars (`134,506` tris), `560` `steering_wheel` emblem/badge cars,
       `424` hood/A-pillar/mirror cutout cars (`377` with live garage paint blend: `376`
       `emblem` / `217,517` tris, `89` `badge` / `6,218` tris, `3` `stripe_badge` / `1,132`
       tris, `1` `badge2` / `62` tris), `98` `z_gauge_emissive_alpha` cars (`15,422` tris);
       `20` empty alpha-0 cutout subsections dropped across `17` cars.
   - Kind-1 decal DDS size across `705` cars: full mips median `340.1 KiB`, p90 `510.2 KiB`,
     max `1,700.2 KiB`; 1-mip shedding minimum median `4.1 KiB`, p90 `6.2 KiB`, max `20.2 KiB`.
4. **Paired 6-car fleet build, `render_compare diff`, and headless VM verification:**
   - Fleet (`out/before` `6d43dcdd` vs `out/after`): `AMC_Gremlin_73`, `FOR_SVTRaptor_12`,
     `TOY_6_Supra_05`, `PAG_17_ZondaGR_03`, `AUD_2_R10_08`, and untouched control
     `LOT_2Eleven_09`. `6/6` pass `port_car.run_lint` (`0` problems), `6/6` stay at `0 mm`
     decimation with whole cockpit cabin, and `LOT_2Eleven_09.chnk` is SHA-256 byte-identical.
   - `render_compare diff` (`out/rc/cockpit-decal-507`): `5 changed (2 drawn differently,
     3 alike), 1 unchanged`: `FOR_SVTRaptor_12` **`2.269 -> 1.802`** (`gauges cockpit day
     72%`, `dark 68%`, `cabin front3q day 4%`), `AMC_Gremlin_73` **`3.607 -> 3.455`**
     (`badges cockpit day 8%`, `dark 8%`), `TOY_6_Supra_05` (`3.744 -> 3.744`),
     `PAG_17_ZondaGR_03` (`0.613 -> 0.613`), `AUD_2_R10_08` (`0 -> 0`).
   - Headless VM (`vm1-20261226-134348` before vs `vm1-20261226-134704` after, `-Palette 1
     -DriveSeconds 3 -DriveKey Left`, 0 crashes across all 5 cars): confirmed crisp GPU
     alpha-test over live yellow hood paint (`AMC_Gremlin_73`), clean stalk/dash/hazard
     labels (`TOY_6_Supra_05`, `FOR_SVTRaptor_12`, `AUD_2_R10_08`), and clean `s9`
     steering-wheel rotation with zero z-fighting or skinning artifacts.

### Cabin badge lighting (#796, confirmed-static)

The LOD0 remapper (FH1 `0x82da03d0`, FM4 `0x828f9c30`) turns a cabin
`badge` into `cockpit_badge`. In the two `shaders_v16.fxobj` pixel programs
(FH1 `0xdb13c`, FM4 `0x3d050`), neither constant table binds
`SpecularAmount` or `SpecularPower`. The final lighting clauses (FH1
addresses 52 and 58, FM4 69 and 75 in `dsff fxobj --shader`) multiply
the interior texel by `PaintScale` and diffuse light, blend toward the
environment and apply fog. There is no Phong term. The powers earlier in
the programs use `LightmapPower` (FH1) or `ShadowDarkeningRamp` (FM4).
This corrects the `+ spec` in the `cockpit_badge` row of `forza-decal-re.md` §3.3.

Both programs fetch a static or dynamic cube (tf3 or tf2). The Fresnel
weight includes `reflectionScaler * FresnelScalar` (FH1 clause 31,
`c52.x * c124.x`, FM4 clause 9, `c52.x * c85.x`). Both games' car
`Shared.zip/ShaderSettings/Normal.xml` sets `FresnelScalar` to zero.
Two FM4 cars override it with nonzero values, `AMC_Gremlin_73` (0.251)
and `CHE_99_FLM09_10` (1.0). The converter still leaves reflection off.
The Phong result is independent of these overrides.

Against `8f6a99e9`, running `plan_cockpit(encode=False)` on the 721 Xbox
cars' LOD0 source sections, excluding the 13 main-carbin fallbacks from
the remap, changes 1,876 badge subsections on 691 cars after alpha culling.
1,874 on 690 cars lose a nonzero intensity. The two on `TOY_MR2SC_89`
already had zero intensity. In paired builds of `BMW_M5_12`,
`FOR_SVTRaptor_12` and `AMC_Gremlin_73`, all six kind-1 colour passes
per car changed only `g_v4DecalGloss` from `(0.0017, 20, 0, 0)` to
`(0, 1, 0, 0)`. Its first two components drive `intensity * pow(s, power)`.
The exterior mirror badge on control `BMW_M5E28_88` kept its highlight.

### DriverEye bonnet and co-moving accessory binding (#1303, confirmed-static)

Vanilla DSF binds kind-1 (DriverEye) bonnet geometry to the vehicle's UPVH
role-4 bonnet record (`dngvehicles.sp`, all 150 vehicles): **138/140** vanilla
vehicles with role-4 triangles in kind 2 also bind role 4 in kind 1 (`266`
`402/816` on `(17, 19)`, `147` `682/682` on `(17, 19)`, `234` `576/576` on
`(19, 21)`); the only two without role-4 triangles in kind 1 are cab-over
vehicles with no visible bonnet (`167` `City_Transit_Bus_2010`, `259`
`VW_Camper_1965`).

Previously `convert_interior` populated kind-1 `skin` only with `glass_skin`,
`popup_skin`, and `steering_wheel`, leaving all bonnet geometry and co-moving
bonnet accessories on the chassis `(0, 0)`.

- **759-car stock FH4 audit (`origin/master` `7a01325b`):** `729/759` player
  scenes have exterior `hooda` (`719` emitted directly to DriverEye `cabin`,
  `10` exterior/shell-only, `30` with no `hooda`). Among `driver=True` draws,
  `311` cars carry boned `LidSection` bonnet accessories in `cabin["body"]`
  (`hoodbadge`, `hoodlivery`, `hoodcustom`, `hoodvent`, `hoodemblem`,
  `hoodtrim`, `hooddiamond`, `hoodhoneycomb`, `tach`/`gaugeface`, etc.), `1`
  car (`BUI_GSX_70`) carries a boned hood-tach glass cover in
  `cabin["glass_glasstachcluster_fh4"]`, `4` cars (`ALF_GiuliaTZ2_65`,
  `EAE_Speedster_12`, `FER_F40Competizione_89`, `FOR_Supervan3_94`) carry
  boned passive bonnet side-marker covers in `cabin["light_cover"]`, and `55`
  of `73` un-boned candidate cars have `RootLidTracker` Voronoi-promoted
  bonnet accessories in `sections["body"]` with paired `driver=True` draws.
- **719-car Xbox (`FM4`/`FH1`) cockpit audit:** `695/719` keep `hooda` and
  `3/719` (`CHE_Chevelle_70`, `CHE_ElCaminoSS_70`, `CHR_GTX_71`) also keep
  `hooda_vent` under `forza2dsf.vanilla_sections`.
- **Derived rule (`fh4/parts.py`, `forza2dsf/conversion.py`,
  `cockpit/interior.py`):**
  1. `fh4/parts.py` forwards exterior `lid_bind` onto paired `driver` draws
     in `_DriverMeshes.add` and mirrors `RootLidTracker.bind(sections)`
     promotions onto their paired `cabin` subsections via
     `_DriverMeshes.sync_root_lids(sections)`.
  2. `conversion._interior_bonnet_binding(dmg, car)` resolves `dmg._first((4,))`
     (actual UPVH role-4 bonnet panel only, never falling back to role 37
     front structure) and, for FH4 scenes, collects the set of `(bone,
     transform)` keys uniquely owned by exterior `hooda` (matching
     `fh4.lid_accessories`, preserving swapped-bone cars like
     `LAM_LP6704SV_10`).
  3. `interior._add_cockpit_geometry` splits mixed `current_secs` /
     `current_shell` sections without renaming them so every `hood*` section
     and every FH4 `LidSection` with `lid_bind[0] == "hood"` in
     `bonnet_lid_owners` binds to `bonnet_skin`, while unrelated `body`,
     `light_cover`, `interior`, `steering_wheel`, door, and windscreen
     geometry keeps its own `s9`.
- **Paired verification (`7a01325b` vs branch):**
  - 6 FH4 host-free builds (`dsfcar.validate` 0 errors, kind 0 and kind 2
    byte-identical on all 6, intact DriverEye 800×450 renders `0` changed
    pixels on all 6): `BUI_GSX_70` `(15, 17)` `0 -> 7,148` tris (incl. `36`
    hood-tach glass cover tris; `7,084/7,084` kind-2 exact matches moved from
    `(0, 0)` to `(15, 17)`), `TAL_SunbeamLotus_79` `(15, 17)` `0 -> 814`,
    `CHE_NovaSS_69` `(14, 16)` `0 -> 5,582`, `ALF_GiuliaTZ2_65` `(14, 16)`
    `0 -> 1,651` (incl. `504` passive marker cover tris); controls
    `GMC_Vandura_83` (`0 -> 0`) and `KTM_Xbow_13` (`0 -> 0`) byte-identical
    across all three entries.
  - 3 Xbox host-free builds (`out/before-xbox-1303` vs `out/after-xbox-1303`,
    `0` lint errors): `CHE_Chevelle_70@fm4` `(16, 18)` `0 -> 6,425` tris
    (`hooda` + `hooda_vent`), `FOR_MustangBOSS429_70@fh1` `(15, 17)`
    `0 -> 1,405` tris (`hooda`), control `LOT_2Eleven_09@fh1` `0 -> 0`
    (unchanged). `render_compare diff` (`out/rc/xbox-1303`): `2 changed (0
    drawn differently, 2 alike), 1 unchanged` (`CHE_Chevelle_70` `0.999 ->
    0.999`, `FOR_MustangBOSS429_70` `3.458 -> 3.458`).

### DriverEye live-paint body artwork (#1356, confirmed-static)

Forza's Xbox 360 paint shaders (`body`, `body_2`, `body_3`, `cockpit_body`,
`headlight_paint`, `lights_body`; `forza-decal-re.md` §3.3 & §10, FM4 PS
`0x16600` / FH1 PS `0x7a3e8`) always sample `baseSampler` (`nodamage_LOD0.xds`
on LOD-0 cockpit sections, `nodamage.xds` on the retained main-carbin shell and
promoted swap sections, `lights_LOD0.xds` / `Lights.xds` for `lights_body`) and
blend `A = lerp(PaintColor * PaintScale, T.rgb, T.a)` underneath the live clear
coat. On non-`factory_livery` cars (`HasRaceLivery == 0` or multi-variant
`Combo_Colors.BaseTexture`, such as `fm4/PON_TransAm_73` with `nodamageredb`,
`fh1/PON_FirebirdTransAm_77`, `fh1/FOR_GT_05`, `fm4/CHE_CamaroZ28_69`,
`fh1/DOD_ChallengerSRT8392_12`, `fm4/SHE_Cobra427_65`), exterior kind 0/2
(`decals.plan`) routes every triangle whose conservative D3D9 bilinear footprint
touches `alpha > 0` (or whose `PaintScale != 1.0`) to `FORZA_Decal_Full` /
`FORZA_Decal_LOD1`, keeping strictly `alpha == 0` triangles on shared `PAINT`.
Previously `decals.plan_cockpit` routed `STOCK_PAINT` surfaces only when
`factory_livery=True`, sending all non-`factory_livery` kind-1 painted sections
(`hooda`, `a_pillar`, `mirrorL/R`, cabin `body`, and retained shell panels) to
flat `INTERIOR_PAINT` (`GLOBAL_Chassis_LOD1`) and dropping their hood birds,
racing stripes, woodgrain trim, and contrasting mirror/pillar/wing artwork.

- **721-car Xbox (`FM4` + `FH1`) offline audit (`ocean`, `0` errors; `148`
  `factory_livery=True`, `573` `factory_livery=False`):**
  - On `ocean`'s pre-#1358 cache, **237/573** non-`factory_livery` cars
    (**208** with `alpha >= 128`) gain body artwork in kind 1 (**150,218**
    selected triangles after head-view visibility culling):
    - Cockpit LOD-0 exterior sections (`a_pillar`, `hooda`, `mirrorL/R`,
      `hooda_vent`, `lexanLF/RF`): **158** cars, **132,004** triangles
      (`125,519` `alpha >= 128`).
    - Culled LOD-1 outer shell (`body`, `winga`, `trunk`, `bumperFa`, ...):
      **167** cars, **16,973** triangles (`15,855` `alpha >= 128`).
    - Cockpit LOD-0 cabin sections (`interior`/`seatL`/`seatR` `body` ->
      `cockpit_body`): **4** cars (`FOR_F350SuperDuty_08`, `GMC_YukonXL_01`,
      `VIP_Viper_13`, `SHE_Cobra427_65`), **1,241** triangles (`1,241`
      `alpha >= 128`).
    - Non-unit `PaintScale != 1.0` on non-`factory_livery` cars: **4** cars
      (`CHR_300_12` `body_3 0.5`, `FOR_Mustang_95` `hooda/body_3 0.27`,
      `HON_33_Lola_11` `body/body_2 0.3`, `WIE_GTMF5_11` `body_3 0.4`).
  - With #1358's sequence-1 factory sheets cached locally, `fm4/PON_TransAm_73`
    (`nodamageredb`, **393** culled cockpit + **3** shell tris) and
    `fh1/DOD_ChallengerSRT8392_12` (**389** cockpit + **118** shell tris) also
    gain factory hood/body artwork (**239** cars total).
  - Packed body-art DXT5 size across the 237 affected cars: median **8 KiB**,
    p90 **344 KiB**, max **5,440 KiB** (`fm4/CAD_CTSV_04`, 4 wrapping mirror
    triangles), only **4** cars above `1 MiB`.
  - **FH4:** Unaffected (**0/759** cars). FH4 primary paint uses `body_fh4`
    (solid colour without an Xbox `nodamage` alpha-blended decal sheet) and
    liveries/badges are separate draws; `plan_cockpit_decals` gates the Xbox
    body-art pass on `fm.decoded_atlas(folder) is None`.
- **Derived implementation (`cockpit/body_art.py`, `cockpit/interior.py`,
  `cockpit/chase.py`):**
  1. `body_art.plan_cockpit_decals` calls `decals.plan_cockpit(..., encode=False)`
     and, for non-`factory_livery` Xbox cars, adds `STOCK_PAINT` subsections on
     LOD-0 cockpit sections (exterior `STOCK_PAINT` plus cabin `body`/
     `cockpit_body`, matching FH1 `0x82da03d0` / FM4 `0x828f9c30`) and the
     retained main-carbin shell (`MAIN_NODAMAGE` kept separate from `NODAMAGE`),
     selecting triangles via `decals.paint_mask` (`alpha > 0` bilinear support)
     or all triangles when `PaintScale != 1.0`, with `decals.spec(...,
     factory_livery=False)` (`clip = -1.0`, live paint blend + live clear coat +
     `#804` ink transmission + `StripeColor`), then encodes every family once
     into 1:1 block-aligned DXT5 via `decals._pack_cockpit_family`.
  2. `CockpitBinding.sub_tri_materials` splits opaque (`clip < 0`) partial
     routes per triangle between `FORZA_Decal_LOD1` (`route.selected`) and
     `INTERIOR_PAINT` (`~route.selected`), keeping plain-paint triangles off
     kind 1's DXT5 texture while preserving `uv1` and `bonnet_skin` (`s9`) on
     both halves. `ChaseBinding` forwards `sub_tri_materials` (computing exact
     masks for lazily-culled `ring_sections`/`rear_sections` copies).
- **Paired verification (`origin/master` `14635561` vs branch):**
  - 8-car paired build (`out/before-8` vs `out/after-8`, `8/8` `upvh lint: ok`,
    `0 mm` decimation, `0` mips shed):
    - Unchanged controls `BMW_M5_12` and `FOR_SVTRaptor_12` are SHA-256
      byte-identical across all three VEHC entries (`k0`/`k1`/`k2`).
    - `PON_TransAm_73`, `PON_FirebirdTransAm_77`, `FOR_GT_05`,
      `CHE_CamaroZ28_69`, `DOD_ChallengerSRT8392_12` modify only `k1` (`k0`/`k2`
      byte-identical); `SHE_Cobra427_65` updates `k1` and `k2` (`ChaseCabin`
      `interior/body`).
    - `render_compare diff` (`out/rc/1356-diff`): **6 changed (6 drawn
      differently, 0 alike), 2 unchanged**:
      - `PON_TransAm_73`: score **`0.932 -> 0`** (`cockpit.day.body` contrast
        `2.15 -> 3.89` vs ref `6.03`, structure `0.057 -> 0.821`, `0` flags).
      - `PON_FirebirdTransAm_77`: score **`1.152 -> 0.523`** (eliminated
        cockpit body detail-loss flag; `body cockpit day 15%`, `dark 13%`).
      - `DOD_ChallengerSRT8392_12`: `body cockpit day 42%`, `dark 27%`.
      - `CHE_CamaroZ28_69`: `body cockpit day 42%` (`contrast 1.46 -> 1.77`).
      - `SHE_Cobra427_65`: `body cockpit day 27%`, `dark 26%` (twin white cowl
        and scoop stripes + rear chase cabin interior body).
      - `FOR_GT_05`: `body cockpit day 4%`, `dark 4%`.
  - Heaviest 4 roster cars (`out/heavy`: `CAD_CTSV_04`, `ACU_NSX_97`,
    `LOT_2Eleven_09`, `HON_33_Lola_11`): `4/4` `upvh lint: ok`, `0 mm`
    decimation, `0` mips shed; peak kind-1 `NONR` `0x2F0` (`<= 0x1000`), peak
    `MDXN` `0xA58800` / `VEHC` read `0xA5C000` (`10.36 MiB <= 32 MiB`, `0`
    budget overflows).

## Ray-trimmed windscreen rim for DriverEye cracks and shards (confirmed-static)

In-game Pass-B `-GlassLadder` tests showed zero visible DriverEye windscreen
cracks or shatter fringe on all 4 tested FH4 cars (`ACU_RSXTypeS_02`,
`MER_SLSAMG_11`, `FOR_SVTRaptor_12`, `FOR_14_FiestaGRC_17`) versus clear
full-rim shards on Vanilla 227. Static raycasting from `head_camera(upvh, vo3d)`
(`eye_dsf`) to kind-1 windscreen `shard_bright` triangles inside DriverEye FOV
(`|az| <= 35 deg`, `|el| <= 22 deg`) against kind-1 opaque geometry showed why:
FH4 ships opaque interior `black_glass`/`gls_limotint` ceramic frits
(`307/759` cars) 0.2–5 mm inward of the glass pinch-weld, plus thick
`Pillar`/`overheadconsole_a` headliners, `Dash`/`dashpad_a` cowls, and interior
windscreen banners extending `11–21 cm` past the visible daylight opening.
`InteriorGlass._overlay` (`convert/glass.py`) rooted donor cracks and shards on
the full outer pinch-weld `_Rim(pane)`, burying the 3–7 cm donor shard fringe
behind opaque `_Interior` geometry (FH4 `n = 22` windscreens: median `62.2%`
occluded, p90 `93.8%`, `9/22` with `0` visible upper shards `el > +2 deg`).

**Rule (pure ray geometry, zero fitted constants, zero per-car exceptions):**

- `cockpit/interior.py` (`_cockpit_occluder_tris`) collects all opaque static
  kind-1 triangles in DSF model space from the current cockpit LOD-0 and shell
  sections (excluding animated `steering_wheel`, `INTERIOR_GLASS`, skipped
  subsections, unselected `clip >= 0` decal triangles, and
  `Texturing._sub_dropped` alpha-cutout triangles) and passes `eye_dsf` +
  `occluders` via `Donors` into `glass.InteriorGlass`.
- For `slot == "windscreen"` (non-lamp) only, `glass._ray_trim_cells` lifts each
  occupied `_Pane` grid cell to the exact 3D glass surface (undoing `-LIFT *
  pane.out` so frits `< 2 mm` inward sit strictly at `t < 1.0`), prefilters
  occluders by 3D AABB + conservative 6-plane eye frustum (`vz.max > 0`), and
  excludes cells hit by an opaque triangle in `(1e-4, 1.0 - 1e-4)` via exact
  two-sided Möller–Trumbore matching `_accel.ray_hits_bvh` (`|det| >= 1e-12`,
  `u >= 0`, `v >= 0`, `u + v <= 1`, `_Interior` `D3DCULL_NONE`, with a
  pure-NumPy tile-binned fallback).
- Only `_Rim` (used by donor matching `_match` and overlay placement `_overlay`)
  is trimmed; the intact windscreen `surface` mesh stays full outer extent.
- Fail-closed fallback: invalid/non-finite inputs, missing `eye_dsf`/`occluders`,
  or `< MIN_WINDOW_AREA` (`0.02 m^2`) / 1D-degenerate visible cells fall back to
  the unculled `_Rim(pane)`.

**Verification (`ocean`, paired `--host-free` BEFORE `872a2f11` vs AFTER):**

- **FH4 (`24` built, `22` windscreens + `2` open-cockpit no-windscreen cars,
  including `4` Pass-B cars and `4` `banner_sheet` cars):** `shard_bright`
  occlusion median `62.2% -> 12.4%` (p90 `93.8% -> 23.8%`), visible upper shards
  (`el > +2 deg`) median `18 -> 130`, zero-upper-shard cars `9/22 -> 0/22`,
  `24/24` `dsfcar.validate` PASS. Spot-check after excluding `steering_wheel`:
  `ACU_RSXTypeS_02` `76.4% -> 1.8%` (`up 0 -> 11`), `MER_SLSAMG_11`
  `88.9% -> 14.8%` (`up 0 -> 146`), `FOR_SVTRaptor_12` `98.5% -> 22.4%`
  (`14.2%` static-only, `up 0 -> 50`, `cr_vis 31 -> 60`), `FOR_14_FiestaGRC_17`
  `73.9% -> 35.5%` (`up 0 -> 52`), `FER_FXX_05` `44.0% -> 18.4%` (`8.9%`
  static-only, `up 110 -> 162`, `cr_vis 26 -> 59`).
- **FM4 controls (`6` cars):** `6/6` `dsfcar.validate` PASS, `0/6` zero upper
  shards, `render_compare diff` `0 drawn differently` (intact glass surfaces
  unchanged); `FM4.ACU_NSX_97` spot-check after excluding `steering_wheel`:
  `37.7% -> 36.5%`, `up 146 -> 146`, `el [-10.2,+18.3] -> [-10.2,+18.3]`.
- **Runtime overhead (`n = 28` full windscreens on loaded `ocean`, `nice -n 19`):**
  `_ray_trim_cells` median `19.0 ms/car` (`min 10.4 ms`, `p90 23.0 ms`,
  `max 30.3 ms`); total 20-car FH4 fleet wall time `2m37s -> 2m34s`.

## DriverEye cowl / windshield-base visibility culling (confirmed-static)

DriverEye (`kind=1`, seen on `AUD_S1_15` where road asphalt showed between the
dash cowl and windshield base) lost visible cowl and wiper-tray geometry during
`cockpit.visibility.visible_triangles()` due to four confirmed-static bugs
(zero C++ ABI changes, zero fitted constants, zero per-car exceptions):

1. **Alpha-cutout techniques writing depth (`_NON_OCCLUDING_LOD0`):** Only
   `z_gauge_emissive_alpha` and `interior_banner.fh4` were excluded from the
   occlusion depth buffer. Expanding `_NON_OCCLUDING_LOD0` to all
   `forza_materials.ALPHA_TESTED` cutout techniques (`cockpit_badge`, `badge`,
   `badge2`, `emblem`, `stripe_badge`, `brake_badge`, `grille1_alpha`,
   `grille2_alpha`, `z_gauge_emissive_alpha`, ...), `forza_materials.CABIN_BADGES`
   (`cockpit_badge.fh4`), `fh4_emboss.EMBOSS_CUTOUT` (`cockpit_badge_emboss.fh4`),
   `badge.fh4`, `defrost_lines`, and `gauge_emissive_alpha` (with optional
   `cockpit_` prefix stripped) prevents alpha-0 cutout holes from deleting
   solid cowl/cabin surfaces behind them.
2. **Per-eye D3D9 `D3DCULL_CW` back-face culling:** Neither `_raster()` nor
   `dsff_visible_triangles_eye` culled back-facing triangles, so invisible
   single-sided back-faces wrote depth and culled front-facing cowl geometry
   behind them. Across FH4 (`AUD_S1_15`: `99.99%` of `83,693` tris), FH1
   (`ALF_8C_08`: `99.97%` of `74,020`), and FM4 (`ACU_NSX_97`: `99.98%` of
   `73,095`; `FER_355Berlinetta_94`: `99.97%` of `61,386`),
   `face_n = cross(p1 - p0, p2 - p0)` aligns with the outward vertex normal
   (`dot(face_n, vertex_normal) > 0`), preserved by `Placement`'s proper
   180° Y rotation. Under D3D9 `D3DCULL_CW` (`Driver.exe 0x00BBC491`, Forza
   `D3DRS_CULLMODE = 2`), a triangle is back-facing (or edge-on) from `eye` iff
   `dot(face_n, p0 - eye) >= 0`. Precomputing `face_n` once and passing
   `skip_eye = glass | back_facing` to both `_accel.visible_triangles_eye` and
   `_screen_parts` skips back-faces per eye with bit-for-bit native/Python
   parity while keeping any triangle front-facing from at least one eye.
3. **Detachable bonnet panels excluded from occluding stationary geometry
   (`_DETACHABLE_OCCLUDER_SECTIONS`):** Crushable/detachable exterior bonnet
   panels (`hooda`, `hood`, `hooda_vent`; 155 FH1 + 542 FM4 + FH4 cockpit
   carbins) deform, lift, or detach in-game. `visible_triangles()` now runs
   stationary sections without detachable bonnet panels in the depth buffer
   (Pass 1), then tests detachable bonnet panels against Pass-1 winning
   stationary occluders (bit-identical per-pixel stationary depth buffer) and
   themselves (Pass 2), so stationary cowl/engine-bay geometry behind the hood
   is never culled while unseen underside hood triangles still cull normally.
4. **Combined sway/collision-spring + speed-advance eye corners
   (`cull_offsets`):** `Driver.exe` 1.04 simultaneously sums vertical G-force
   sway (`+dy = +0.07 m`, `0x005b84c2`) / collision-spring bounce
   (`+p461 = +0.125 m` on `150/150` vanilla hosts, `0x005b6c20`) with forward
   speed advance (`-p542` Forza Z, `0x005b6660`). When `vo3d_data` sets
   `p542 > 0`, `cull_offsets()` appends `(0.0, dy, -p542)` and
   `(0.0, p461, -p542)` (leaving the 12-eye no-host `CULL_OFFSETS` unchanged).

**Verification (`ocean`, BEFORE `25df22a2` vs AFTER, `nice -n 19`):**

- **54-car FH4 + Xbox dense cowl ray-cast sweep** (`39` FH4 + `15` Xbox
  non-stub cockpits; `91 x 51` ray fan across `az in [-45, +45] deg`,
  `el in [-20, +5] deg` at `cf.eye`, `+0.07y`, `-0.20z`, `+0.12y - 0.15z`,
  single-sided `D3DCULL_CW` intact and `NO_HOOD`):
  - `AUD_S1_15`: `138 -> 0` intact (`14/26/27/71 -> 0/0/0/0`), `137 -> 0`
    `NO_HOOD` (`14/26/27/70 -> 0/0/0/0`), `tris 46,481 -> 43,852 (-2,629)`.
  - `NIS_SilviaSpecR_00`: `628 -> 0` intact, `633 -> 0` `NO_HOOD`,
    `tris 55,009 -> 49,791 (-5,218)`.
  - `LEX_ISF_09`: `27 -> 0` intact, `18 -> 0` `NO_HOOD`,
    `tris 50,032 -> 44,424 (-5,608)`.
  - `FER_F12_13`: `128 -> 0` intact, `259 -> 0` `NO_HOOD`,
    `tris 57,550 -> 49,324 (-8,226)`.
  - `FOR_14_FiestaGRC_17`: `14 -> 1` intact, `1 -> 0` `NO_HOOD`,
    `tris 54,942 -> 44,399 (-10,543)`.
  - Xbox: `fm4/ACU_NSX_97` `19 -> 0` intact / `220 -> 0` `NO_HOOD` (`-2,728`
    tris), `fm4/FER_355Berlinetta_94` `23 -> 0` / `103 -> 0` (`-4,159` tris),
    `fh1/ALF_8C_08` `97 -> 8` / `113 -> 18` (`-4,823` tris), `fh1/PON_GTOJudge_69`
    `10 -> 0` / `1,720 -> 0` (`-5,083` tris).
  - **54-car totals:** `cf.eye` intact `238 -> 0` (`-100.0%`, `9 -> 0` cars),
    `cf.eye` `NO_HOOD` `915 -> 0` (`-100.0%`, `25 -> 0` cars), `-0.20z` intact
    `238 -> 0` (`-100.0%`, `11 -> 0` cars), `+0.07y` intact `299 -> 3`
    (`-99.0%`), 4-eye sum intact `3,454 -> 19` (`-99.4%`, `51 -> 9` cars),
    4-eye sum `NO_HOOD` `11,531 -> 25` (`-99.8%`, `52 -> 7` cars).
  - **Triangles & runtime:** kept triangles dropped by median `-4,694`
    tris/car (`min -18,855`, `max +107`, total `-289,121` across 54 cars);
    `visible_triangles()` runtime median `416.0 -> 438.9 ms` (`+22.9 ms/car`,
    total `21.13 s -> 23.37 s`).
- **5 paired `--host-free` BEFORE (`25df22a2`) vs AFTER package builds:**
  `5/5` pass `dsfcar.validate == []`, `5/5` have `kind=0` 100% byte-identical,
  `3/3` FH4 cars (`AUD_S1_15` `k1 48,216 -> 45,587`, MDXN `0x692000 -> 0x67d000`;
  `LEX_ISF_09` `50,883 -> 45,245`, MDXN `0x4f4800 -> 0x4c9000`;
  `NIS_SilviaSpecR_00` `56,317 -> 51,090`, MDXN `0xa40800 -> 0xa74800`) have
  `kind=2` 100% byte-identical, and the `2` Xbox cars (`fh1/ALF_8C_08`
  `k1 52,412 -> 47,336`, MDXN `0x886800 -> 0x890800`; `fm4/ACU_NSX_97`
  `k1 50,624 -> 47,802`, MDXN `0x704000 -> 0x6f1800`) keep `k2.NONR`, `k2`
  triangle count (`73,491` / `74,697`), `k2.MDXN` size, and all exterior DRSP
  chunks byte-identical (updating only the single `ChaseCabin` stride-28 `VXCK`
  UV coordinates shared with kind-1's repacked `_Interior` atlas).


