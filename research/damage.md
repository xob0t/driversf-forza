# Damage: panels, crush morph, hinges

Updated: 2026-10-31

How vanilla DSF car bodies damage (static analysis of the vanilla archive and shared vehicle
shaders) and what `src/dsfforza/convert/damage/` builds for converted Forza cars. Evidence levels
follow `dngvehicles.md`. Hosts checked: Saloon 15 (ASYM Desanne, 266), Sports Car 06 (370Z, 227),
Saloon 03 (147), DriftCar 03 (229), Old 01 (130), Tanner (62), plus fleet surveys of all 150.
CLI: `uv run dsff damage panels|render|check`.

## The vertex shader (confirmed-static)

The archive's shared chunk (`SSIC`, root entry 450) holds the vehicle GPU programs: 87 `GPCH`
containers, each a D3DX `fx_2_0` effect (`GPUS`) with `vs_3_0`/`ps_3_0` shaders compiled with
debug info (`R:\Resources\Shaders\Uber2_0\Vehicles\Vehicles_Functions.hlsl`). Program 2 is the
depth pass and program 1 a colour pass; both execute:

```text
inputs  v0 position (int16 x4)      v1 texcoord1 = semantic 9 bytes 0, 1
        v2 texcoord4 = semantic 12 ("vec3DamagePos", half4)   v3 normal = semantic 5
consts  g_PanelTransforms[96]   (c0, 32 panels x 3 rows)
        g_v4PerPanelData[64]    (c96)

data          = g_v4PerPanelData[s9.byte1]
iScratch      = trunc(data.w * 0.1);  fDamageOffset = data.w - 10 * iScratch - 0.5
fDamage       = data.x - fDamageOffset * position.x          // UnpackData_VS::typeSpecificData
position'     = position + fDamage * (s12 - position)       // lerp to the crushed shape
angles        = s5 / 255 * 2pi - pi                          // all four bytes
(polar, az)   = angles.xy + fDamage * angles.zw              // damaged normal
normal        = (sin polar sin az, cos polar, sin polar cos az)
world         = g_PanelTransforms[3 * s9.byte0 .. +2] * position'   // per-panel 3x4 matrix
```

Per-vertex fields:

| Data | Meaning |
| --- | --- |
| s9 byte 0 | panel transform index = UPVH record `+0x34` ("slot"; records without one use 0, chassis). Swinging and detached panels move through it. |
| s9 byte 1 | panel data index = UPVH record `+0x2A` ("model"). Selects the panel's damage amount. |
| s9 byte 2 | lamp: light ID + 1 (`lights.py`). |
| s9 byte 3 | `1` on body vertices (wheel buffer: `0`, `1`, `2`). |
| s12 | fully crushed position (car space, `w = 1`). Equals rest position where uncrushed (~1/3 of vertices: glass, cabin, middle body). |
| s5 bytes 2, 3 | normal polar/azimuth angle deltas at full damage (`127`/`128` = 0). On the Desanne, reconstructed normals at `fDamage = 1` match the `s12` mesh within 2.0° median vs 10.7° undamaged (4,750 moved vertices). |

Damage is per panel and varies linearly across `x` (`data.x - offset * x`). `fDamage *
g_hDecalDamageScale` feeds the pixel shader, and `data.w` packs scratch amount next to the offset.

### Scratch and dent decal: UV1 (confirmed-static)

Program 1's pixel shader (`Vehicles_Functions.hlsl` lines 191–256) samples `g_samDecalNormalMap`
(`00122b6db3fa1227`, SSIC, 1024² DXT5: dent normals in RGB, scratch mask in alpha) and
`g_samDirtinessDecalMap` (`001251560b05e528`, 1024² DXT5 dirt) at `v0.zw` (semantic 8 components
2–3 = UV1 on 32-byte paint/lamp buffers). Where scratch alpha + per-vertex scratch
(`UnpackData_VS::fScratchOffset`) drops below 1, `fDecalTintMask` fades paint tint toward the
decal's green channel (bare metal), and dent normals feed lighting.

Vanilla UV1 unwraps each panel onto a fixed tile of the shared atlas (front bumper top-left, rear
bumper top-right, boot middle, bonnet right, sides/wings in three rows below; lamps on a small
broken-lamp blob tile; hidden faces and all paint above the waist on one clean texel near
`(0.98, 0.01)`; interior `GLOBAL_LOD_Chrome` tiles UV1 over `-4..5`).

Related shared shaders (disassembled):
- Trim (`GLOBAL_Chassis_Simple_LOD1`, SSIC program 41): `(ambient * sky + sun * N.L) * tex.R +
  specular * tex.G`.
- Paint (program 15): `tex.R * lerp(1, paint_colour, tex.B)` (`B = 0` outside paint blocks).

## Crush targets on vanilla cars (confirmed-static)

Fleet survey across all 150 vanilla vehicles (MODL part 0, full mask 4 and exterior mask 2):

| Metric | Full entry | Exterior |
| --- | --- | --- |
| front 10% of length: median dz / length | -0.060 (range -0.13 to 0) | -0.061 |
| rear 10%: median dz / length | +0.022 (0 to 0.069) | +0.023 |
| middle 20%: median displacement | 1 mm | 0 mm |
| vertices with `s12 = position` (median/car) | 36% | 38% |
| s9 pairs matching no record `(slot, model)` | <= 2.8% (0 on most) | <= 1.7% |

137 of 150 full entries push the nose back > 5 cm; the 3 without crush are trailers (123, 131,
289). On the Desanne, nose crushes back 0.42 m median (up to 0.62 m), bonnet buckles up 0.27 m,
tail moves forward 0.09 m (boot lid up to 0.39 m), doors dent a few cm, suspension rises 0.1–0.2 m,
and glass does not move.

## Panels: MODL parts and UPVH records (confirmed-static)

Part records (type 1) carry panel roles at `+0x0A` (DSF `+z` front, `+x` car left):

| Role | Records | Panel | Hinge |
| --- | ---: | --- | --- |
| 38 | 150 | chassis shell, s9 `(0, 0)` | none |
| 37 | 147 | front structure (inner wings, front panel), fixed (slot 0), own damage index | none |
| 8 | 401 | glass panels (windscreen, rear window, door glass) | none |
| 1 | 147 | steering wheel | column |
| 185 | 147 | gauge cluster (no geometry; parent of gauge records) | x |
| 31 / 32 | 144 / 147 | front doors `+x / -x` | vertical, limit 0 |
| 54 / 55 | 46 / 48 | rear doors `+x / -x` | vertical, limit 0 |
| 33 / 34 | 110 / 110 | front wings `+x / -x` | vertical, limit 0 |
| 4 | 140 | bonnet | x axis at rear edge, limit 0.5655, param 24 |
| 5 | 134 | boot lid | x axis at front edge, limit 0.5655, param 15 |
| 124 | 49 | hatch / spoiler (`y 0.45, z -0.87`) | mostly none |
| 35 / 36 | 139 / 126 | front / rear bumper | z axis through centre, limit 0.1257, param 4000 |
| 50 / 51 | 144 / 144 | headlights `+x / -x` | none |
| 40 / 41 | 143 / 134 | mirrors `+x / -x` (also UPVH mirror table) | none |
| 188 / 190 | 143 / 146 | front / rear suspension (struts, arms) | x axis at axle |
| 155 / 156 | 130 / 130 | front hubs (brake disc) `+x / -x` | at hub |
| 15 / 136 | 91 / 99 | exhausts `+x / -x` | none |
| 52 / 53 | 4 / 7 | side doors (Vista Cruiser 231 rear doors, Savana 198 / Vandura 200 side doors, fire truck 186 lockers; in `DOORS` since #209) | vertical, limit 0 |
| 0 | 209 | miscellaneous | — |

Structure (checked on Desanne 266, 227, 147, 229, 130, 62):
- **MODL part 0** is the intact car merged per material (Desanne: 8,027 vertices = sum of all
  non-wheel parts). Each panel's own MODL part references the same vertices with disjoint index
  ranges; parts 7, 8, 23, 25 on the Desanne have no record and duplicate part 1 (left empty on
  converted cars).
- **Rigid-body table (`bodies`, `0xB0`):** Stores panel CoM `c` as `pos = -(R^T c)` (bonnet/boot
  tilted), inertia, and mass (bumpers 12–20 kg, bonnet 15 kg, doors 8–9 kg, small parts 5 kg).
  Panel collision model (PDL, record `+0x20`) is one box in that body frame (half extents at
  `+0x50`). Bumper hinge pivots equal their body centres. Root collision model (5 boxes) is the
  car hull.
- **Exterior entry (`N+2000`):** Merged part 0 carries full `s9` bindings and crush targets so the
  driven car deforms and swings like the full entry. Extra parts are front/rear suspension
  (records 31, 63), a small gauge-record part, and the wheel, linked via UPVH LOD links.

## Hinge `(limit, param)` and panel body `mass` (`Driver.exe` 1.04, confirmed-static)

Exhaustive static RE of all readers of `spec+0x4868` / `obj+0xAB4` (`hinges`, stride `0x30`) and
`spec+0x4864` / `obj+0xAB0` (`bodies`, stride `0xB0`) in `Driver.exe` 1.04 (`0089A8E0`, `0089AAE0`,
`0089BC80`, `0089C330`, `0089B140`, `0089B790`, `0089D650`, `008716E0`, `0087EC50`, `0087E9E0`,
`0086FAF0`, `00BE6C50..00BE6E70`, `00BD1440`, `00BD14E0`, `00C1DF30`, `00C1E080`), checked against
all 2,616 hinges and 3,462 bodies across the 150 vanilla UPVHs:

### UPVH `hinges` (`+0x20` = `limit`, `+0x24` = `param`)

Only two functions read `hinge +0x20` (`limit`) and one reads `hinge +0x24` (`param`) — both
exclusively when a hinged damage panel enters damage state 3 (open / swinging, excluding roles
`0x75`/`0x78`):

- **`0089D0A4..0089D11B` (panel state-3 joint setup in `0089C330`):**
  1. Calls `0089A8E0(role, &k, &c, &aero, &rest_tol)` to load hardcoded per-role joint defaults:
     spring stiffness `k` (`+0x3BC`), viscous damping `c` (`+0x3C0`), aerodynamic wind coefficient
     `aero` (`+0x3B8`, used by `00C1DF30` when vehicle speed `> 10 m/s`), and joint tolerance
     (`+0x1C`).
  2. Calls `0089AAE0(role, flag=1, &lo, &hi, &init, &off)` to load hardcoded per-role angular stops
     in radians: lower limit `lo` (`+0x14`), upper limit `hi` (`+0x18`), initial angle `init`
     (`+0x08`), and rest-angle offset `off` (`+0x24`).
  3. Overwrites **`hi = hinge->limit`** (`+0x20`), clamps `init` to `[off + lo, off + hi]`
     (`0040A340`), and overwrites **`k = hinge->param`** (`+0x24`).
  4. In the joint solver `00C1E080..00C1E144` (mode `+0x3B4 == 1`), total hinge torque is:
     `τ = (θ - θ_rest) * k + ω * c + τ_aero`, where `k` is **`hinge->param` (return-spring
     stiffness, N·m/rad — NOT a break-off threshold)** and `τ_aero = sign(a) * a^2` from
     `00C1DF30`.
  5. For doors (`0087E9E0`: roles `31, 32, 52..57`), `0089D1AD` also applies an initial opening
     angular velocity `+2.0 rad/s` (`0086FAF0 -> 00BE8DC0 -> joint +0x0C`).
- **`0089BC80` (called by `008803D0`, e.g. `forceOpenPanels`):** reads `hinge->limit` (`+0x20`) in
  state 3 as `hi` and sets `angle = (hi - lo) * open_fraction + off + lo`.
- **`008716E0` (blow-off check):** reads `hinge +0x10` (`axis.x < 0`, rear-hinged lid) and joint
  `lo`/`hi`/`off`/`angle`; if `|angle - (lo + off)| >= 0.8 * |(hi - lo)|` for `0.2 s`, detaches
  the panel (`0089C330(..., state=4)`).
- **Steering wheel (`1`), wheels (`type 2`), suspension (`188, 190`), hubs (`155, 156`), gauges
  (`185`):** `limit` and `param` are never read at runtime (`00879406`, `0087A9DD`, `00873B39`,
  `008756D0`, `0087B2CC`, `0087C933` read only `pivot` and `axis`).

| Role (`0089AAE0` / `0089A8E0`) | `lo` (`+0x14`) | Engine `hi` | Vanilla `limit` (`+0x20`) | Engine `k` | Vanilla `param` (`+0x24`) | `c` / `aero` | Meaning |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `4` bonnet (140) | `-0.7697` (`-44.1°`) | `+0.5655` (`0.18π`) | `0.5655` (123/140) | `24.0` | `24.0` (140/140) | `1.0` / `2.0` | `76.5°` default arc; 17 exceptions are authored integer-degree arcs (`20°–45°`) from `-44.1°` |
| `5` boot (124) | `-0.7697` (`-44.1°`) | `+0.5655` (`0.18π`) | `0.5655` (112/124) | `15.0` | `15.0` (123/124) | `8.0` / `0.1` | `76.5°` arc; 11 limit exceptions are authored integer-degree arcs (`5°–90°`), `sid=144` has `k=150` |
| `31, 32, 52..55` doors (386) | `-0.7697` (`-44.1°`) | `+0.5655` | **`0.0` (386/386)** | `0.0` | **`0.0` (386/386)** | `9.0` / `1.5` | **`hi = 0.0` is the closed stop:** door swings strictly outward across `[-44.1°, 0°]` (`k=0` free-swinging) |
| `33, 34` wings (214) | `-0.0785` (`-4.5°`) | `+0.0785` | **`0.0` (214/214)** | `3000.0` | **`0.0` (214/214)** | `90.0` / `0.5` | Swings outward across `[-4.5°, 0°]` with `k=0` (`off = -0.7069`) |
| `35, 36` bumpers (260) | `-0.0314` (`-1.8°`) | `+0.1257` (`0.04π`) | `0.1257` (256/260) | `4000.0` | `4000.0` (260/260) | `90.0` / `0.1` | `9.0°` stiff arc (`off = -0.7540`); 4 exceptions are `30°` (`179`) and `5°` (`211, 212, 300`) |
| `0` misc (43) | `-0.7697` (`-44.1°`) | `-0.6283` (`-0.2π`) | `-0.6283` (31/43) | `20.0` | `20.0` (33/43) | `9.0` / `0.5` | `8.1°` default; 10 animated/fixed `(0, 0)`, 2 `15°` (`214`) |
| Other `type 1` (721) | — | `+0.5655` | `0.5655` (713/721) | `0.0` | `0.0` (721/721) | `9.0` / `1.5` | Exporter default `(0.18π, 0.0)`; `4` animated spoilers `124` use `(0, 0)` |
| `type 2` wheels (624) | — | — | `0.0` (624/624) | — | `0.0` (624/624) | — | Unread by runtime |

This resolves why doors with `limit = 0` swing wide: `0089AAE0` supplies `lo = -0.76969 rad`
(`-44.1°`), and `limit = 0.0` sets the upper stop at the shut line (`0°`) so doors never swing into
the cabin. `src/dsfforza/convert/damage/tree.py` exposes these confirmed-static defaults as
`HINGE_ROLE_DEFAULTS` / `hinge_defaults(role, record_type=1)`.

### UPVH `bodies` (`0xB0` bytes: transform, inertia, mass, damaged swap, pivot shift)

- **`+0x00..+0x3F` (`4×4` matrix):** car-to-body rigid transform `[R_body, 0; -(c @ R_body), 1]`
  read by `0089B140` (actor spawn), `00878A72` (`g_PanelTransforms`), `00880B2B` (impact hit test),
  and `0089C330` (hinge setup).
- **`+0x40..+0x4B` (`vec3 inertia`) & `+0x4C` (`f32 mass`):** passed directly to `00BD14E0`
  (principal inertia) and `00BD1440` (stores `1/mass` at actor `+0xD0` and `mass` at `+0x3B0`) by
  `0089B140` (`0089B3BB`/`0089B3CC`) and `0089B790` (`0089B7FC`/`0089B816`). On full detachment
  (state 4), `0089D650..0089D71C` overrides mass and inertia for roles `37` (front structure), `39`,
  and `14` to `1/3` of the vehicle's VO3D chassis mass and inertia (`spec +0x2960/+0x299C..+0x29A4`).
- **Exact vanilla mass formula (3,462 / 3,462 = 100.0000% exact to float32 precision, max relative
  error `0.0000%` across all 2,838 panels and 624 wheels):**
  `mass = max(5.0, 20.0 * sum(V_active))` (`20.0 kg/m³` uniform collision-volume density with a
  `5.0 kg` floor, where `V_box = 8 * ex * ey * ez` and `V_cyl = 2 * pi * r^2 * h`; `2,276` bodies
  hit the `5.0 kg` floor with `V <= 0.2500 m³` and `1,186` bodies have `mass / V ∈ [19.999997,
  20.000002]`). Exposed as `BODY_DENSITY`, `BODY_MIN_MASS`, `pdl_volume`, and `panel_body_mass` in
  `tree.py`.
- **`+0x50..+0x8F` & `+0x90..+0x9F`:** alternate/damaged `4×4` transform and `vec4(inertia, mass)`
  paired with record `+0x38` when panel state bit 6 is set (`0089B206`, `0089B367`, `0089B7C5`,
  `00878A79`, `00880B3A`). Identity / zero on `3,461 / 3,462` vanilla bodies; non-identity/non-zero
  only on `sid=273 rec=29` (left mirror, damaged `mass = 5.0`, `inertia = (0.031, 0.026, 0.028)`).
- **`+0xA0..+0xAF` (`vec4`):** car-space hinge-pivot damage shift read by `0087EC50` (called from
  `0089C929` and `0089C179`), offsetting the hinge pivot linearly by `(d0 + d1) / 2 * vec`. Zero on
  `3,439 / 3,462` vanilla bodies; non-zero on 23 bonnets, boots and headlights.

## Remaining untraced hypotheses

1. Detached panels draw from their own MODL part.
2. Glass crack state (confirmed-static): damage-aware glass programs (SSIC 47, 50, 55, 61, 63)
   shift UV0 by `0.25 * floor(g_v4PerPanelData[s9.byte1].y)` (`vehicle-model.md`, "Glass"); what
   writes `.y` on the CPU side is untraced.

## Converter pipeline (`src/dsfforza/convert/damage/`)

Enabled via `--damage` (`ConvertOptions.damage`, default in `port_batch.DEFAULT_PORT_OPTIONS`;
`--damage` includes hull mapping since #210, `--damage panels` omits hull). Lamp bytes (`s9`
byte 2) pass through untouched. Full-entry MDXN grows by `~0x1B000–0x20800` and exterior by
`~0x4800–0x7000`. Verified across all 137 usable vanilla hosts (`s9_pair` defaults to `(0, 0)` on
buffers without s9, e.g. hosts 173/184 interiors; `interior_uv1` reads VDCL offsets and skips
stride-20 needle buffers with VDCL name hash `0x75FAD367` `DASHBOARD_INSTRUMENT`).

### 1. Panel assignment, side splits, and lexan glazing

- **Named Forza sections (`section_rule`):**
  - `bumperF*` / `bumperFrameF*` -> front bumper (35); `bumperR*` / `bumperFrameR*` -> rear
    bumper (36) (keeping `bumperFrame*` on its bumper prevents frame poke-through on crush).
  - `hood*` -> bonnet (4); `trunk` -> boot lid (5, else 124).
  - `headlight*` / `glass?HL` / `lexan?HL`, `mirror*`, `exhaust*` -> record on their side only
    (never the opposite side; sections spanning both sides split per side; missing side borrows
    mirrored partner vertices for side test/crush/box; centred record e.g. host 278 exhaust takes
    either side; fallback chassis). Fixed floating/paired mirrors on S2000/RX-7 and paired
    headlights/exhausts across 7 of 8 affected testdrive cars (confirmed-runtime).
  - `glass<suffix>` and `lexan<suffix>` (`forza_materials.glass_name`, re-exported by `damage.host`;
    #411): `glassF`/`lexanF` ->
    front glass record (role 8), `glassR`/`lexanR` -> rear glass record (else hatch/boot/chassis
    majority), `glass*HL`/`lexan*HL` -> headlight record, `*TL` -> tail-lamp majority, side glass
    -> door or chassis. `forza2dsf.interior_glass_skin` shares this mapping. Before #411, 430
    lexan sections on 87 race cars went to `nearest` body panels, splitting 29 windscreens across
    chassis + front structure (up to 0.32 m crush and mismatched crack bands, e.g. Joss JT1,
    Apollo S, Speed 8); fixed and confirmed in game.
  - Mixed lamp sections use the end of each triangle before the headlight
    side test and the tail vote. See "Mixed lamp sections" below.
  - `interior`/seats/undercarriage -> chassis; steering wheel -> steering wheel record.
- **Body vote & smoothing (`nearest`, `smooth_labels`):** Remaining sections (`body`, skirts)
  vote by the 3 nearest host part-0 triangles in box-normalised coordinates (surface distance +
  `0.15 * normal_mismatch`; paint queries host paint first up to score `0.12`). Two area-weighted
  edge-neighbour majority passes smooth labels, and islands `< 0.08 m²` (or `<= 3` triangles
  `< 0.3 m²`) merge into their longest-edge neighbour. Reduced jagged door-skin islands across 40
  testdrive cars from 4,376 patches (46.5 m²) to 73 (13.4 m², 0–8 per car).
- **Side doors 52/53 (#209):** Roles 52/53 are members of `DOORS` / `SWINGS` / `BODY` (previously
  held as sills). Single-sided doors (GMC Savana 198 cargo doors on `CHE_Express2500Cargo_05`)
  qualify without an opposite-side partner. Confirmed in game on Express (198) and A4 Avant (231).

### 2. Crush targets, seam pinning, and normal deltas

- **Crush field:** Inverse-distance weighted average of the 6 nearest same-panel host vertices
  (box-normalised), scaled per axis by car size ratio (full entry uses host full field, exterior
  uses host exterior field). Normal deltas (`s5` bytes 2–3) measure area-weighted face normal
  rotation from intact to crushed mesh.
- **Seam pinning (`_seam_map`, `_border_motion`, `_pin_map`, `_pin_weight`):** Rigid-panel
  vertices (chassis, front structure, non-swinging doors/wings) within `SEAM_NEAR = 3 mm` of
  another rigid panel share one seam group. Any seam on body paint (single-skinned Forza shell),
  or on trim whose host border moves `< SEAM_STILL = 3 cm`, is pinned (`d = 0`), fading crush in
  via `smoothstep(dist / SEAM_REACH)` (`SEAM_REACH = 0.2 m`). Keeps seams shut under uneven
  real-crash panel damage `|fA - fB| * |d|`. Swinging/detaching panels remain unpinned.
  - **Survey (40 testdrive cars, LOD 1):** Paint seam separation under side-hit scenarios drops
    from 12–475 mm (15,394 openings > 1 cm) to 0.4–3.5 mm (0 openings > 1 cm); worst differential
    drops from 12–678 mm to 0.5–3.5 mm. Median rigid-panel mean crush is 72% of unpinned
    (41–100%). Confirmed in game with `-DamageSide` (`GameVehicleResource.applyDamage` takes
    car-space hit coordinates).

### 3. Decal UV1 and unscratched upper surfaces (#298)

Every 32-byte vertex (paint, lamps; plus interior outer shell via `DamagePlan.interior_uv1`)
samples host UV1 by closest point on the nearest host triangle (same panel+material -> same
panel+class -> any panel; normal-mismatch penalty; tiled UV1 outside `0..1` last resort).
`_split_seams` resolves triangles straddling host UV1 charts onto the majority chart (reduces
streaked paint area > 0.15 UV span from 2.4–6.2% to ~0.1%). Non-lamp Lights-material triangles
(`s9` byte 2 = 0) take paint UV1 rather than the broken-lamp tile.

**Scratches above the waist (#298):** Vanilla maps all paint above the waist (pillars, roof,
spoiler, tailgate band) onto a single clean texel near `(0.98, 0.01)` (e.g. 71% of host 239
chassis side paint). Treating one-texel host triangles as normal candidates (`Uv1Field.__init__`,
safe since `_split_seams` isolates charts) restores clean upper surfaces across all 573 cars:

| Paint share on scratch tiles (full / ext median, 573 cars) | Hosts | Before #298 | After #298 |
| --- | ---: | ---: | ---: |
| side paint on tiles | 59% / 67% | 96% / 87% | 80% / 80% |
| side paint above host's 98% tile height line | 0% / 0% | 8.7% / 6.8% | 1.7% / 1.5% |
| roof-facing paint on tiles | 53% / 51% | 97% / 82% | 55% / 54% |
| cars with > 5% side paint above line | — | 463 / 375 | 78 / 73 |
| cars with roof tiles > host + 20 pts | — | 503 / 388 | 33 / 36 |

Confirmed in game on Range Rover 2012, X6 M, Express, TT RS (and vanilla 239 confirmed bare-metal
door scrapes on dark paint are vanilla behaviour).

**Keeping non-lamp paint and decals off the broken-lamp shatter tile (#916, confirmed-static, confirmed-runtime):**
On SSIC `00122b6db3fa1227` (`1024x1024` DXT5), the dedicated bordered broken-lamp shatter tile
lies at `x = [631..694], y = [201..445]` (`u ∈ [0.6162, 0.6777], v ∈ [0.1963, 0.4346]`),
holding three solid broken-lamp blobs where both `B < 128` and `A < 128` (e.g. `B = 19, A = 18`).
Two things previously let non-lamp paint/decal triangles inherit UV1 from this tile:

1. `Uv1Field._keys` jumped from `("pc", pair, local)` straight to `("c", local)` with no
   `("m", material)` step, pooling shared paint (`10122b9653b14e2a` / `001283358afd1027`) with
   shared `GLOBAL_Chrome` (`00128338d7fd1027`, vanilla headlamp reflectors mapped onto the
   shatter blobs). Any synthetic panel with no host triangles of its own (e.g. pop-up headlamps)
   fell through to `("c", False)` and matched nearer headlamp reflectors.
2. 19 of 150 vanilla hosts also map fixed headlight housing paint (roles 50/51) onto the shatter
   tile (`1,028` / `1,197` triangles across all 150 hosts).

A 721-car roster survey found **119 / 721 cars** (4,603 exterior paint triangles) with paint
triangles on the shatter blobs — including 5 / 16 FH1 `0x4C48` pop-up cars (`MAZ_RX7_97` 138
ext / 63 full, `FER_355Challenge_95` 19 / 18, `LAM_DiabloSV_97`, `FER_F40_87`, `FER_GTO_84`)
and 16 / 30 FM4 `0x4C53` pop-up cars (`FER_512TR_91` 278 / 50, `LOT_Esprit_02`,
`DOD_ChargerDaytona_69`, `MAZ_RX7SpiritR_02` 142 / 89, etc.).

Fix (`src/dsfforza/convert/damage/uv.py`, `host_cache.py`, `plan.py`):
- Decode both blue and alpha channels of `00122b6db3fa1227` (`_decal_ba`) and exclude charts
  sampling a shatter blob (`B < 128` and `A < 128` inside `[631..694] × [201..445]`) from
  non-lamp groups (`pm`, `pc`, `m`, `c`) while keeping them in `lamp_p`/`lamp` and `all`.
  Across all 150 vanilla hosts this filters 5.31% of host triangles (`70,577 / 1,330,231`),
  and every host retains >= 378 clean paint triangles.
- Insert `("m", material)` before `("c", local)` in `Uv1Field._keys` (and remap `("m", ...)`
  UIDs in `host_cache._swap_uv1`), and resolve exterior local decals (`FORZA_Decal_*`) via
  `DamagePlan._paint_mat(f)` (`SHARED_EXTERIOR["paint"]` when present).
- On the 5-car test batch (`MAZ_RX7_97`, `FER_355Challenge_95`, `FER_512TR_91`,
  `MAZ_RX7SpiritR_02`, `POR_997Turbo_07`), non-lamp paint triangles on the shatter tile drop to
  **0 / 0** (ext / full) on all 5 cars while lit-lamp shatter triangles stay unchanged and
  `render_compare diff` (`out/rc/popup-decal-uv1`) reports `0 drawn differently, 5 alike`.
- Confirmed in game in paired headless VM runs `vm1-20261222-010800` (before) vs
  `vm1-20261222-011215` (after) on `MAZ_RX7_97`, `FER_355Challenge_95`, `FER_512TR_91`, and
  `MAZ_RX7SpiritR_02`.

### 4. MODL parts and UPVH patching

Each panel's triangles go into its own MODL part (masks 4, 8, 16) and merged per material into
part 0 (split if vertex span > 16 bits; exterior gets merged part 0 only; shadow LOD on chassis).
`patch_upvh` maps hinge pivots (centred hinges stay at `x = 0` only if Forza panel spans centre;
shifts > 0.35 m keep host), builds single-box panel rigid bodies and PDL boxes directly from
intact Forza panel vertices (pure-X min-area YZ OBB for tilted roles `4, 5, 8`, exact AABB for
other roles, `t_prim = 0`, `R_prim = I`, exact `mass = max(5, 20*V)`, exact cuboid inertia, exact
`00BD5200` radius; `pdl.md`), and retains donor-box scaling (`COLLISION_SCALE`, `TODO(fit, #903)`)
only as fallback for rare compound/cylinder/shared-model panels (`~0.3%`). Steering, gauges,
suspension, and hubs are left to cockpit/wheel converters.

### 5. Exposed inner geometry (`split_exposed`, `DamagePlan._expose`)

Forza has no modelled engine or luggage tub and bakes hidden trims dark (`TRIM_UV`, R 24).
`split_exposed` tags trim undersides of `hood*`/`trunk*` (facing away from nearest paint within
0.2 m) as `dsf_inner` (shared paint, inner-frame picture, sky 0.2) and hidden trim triangles in
four zones (5 cm height/depth maps; triangle joins the zone hiding >= 25% of its corners,
centroid, and 10 cm interior samples):

| Zone | Covering panel | Hidden condition | `EXPOSED_MAP` shared chassis atlas (`00122b73d1fa1227`) |
| --- | --- | --- | --- |
| `bay` | engine cover (`Data_Car.EnginePlacementID`: `trunk` if mid/rear-engined, else `hood`) | below cover | engine, subframe, inner wing, bulkhead, radiator |
| `boot` | opposite cover | below cover | boot tub (`u 0.42–0.495, v 0.17–0.30`), subframe below |
| `rear` | `bumperR*`, `bumperFrameR*` | 2 cm..0.6 m inward of skin | crash beam/rear panel (`u 0.31–0.50, v 0.35–0.53`), subframe, inner wing |
| `front` | `bumperF*`, `bumperFrameF*` | 2 cm..0.6 m inward of skin | radiator, beam, subframe, inner wing |

Projection boxes deepen covers by 0.55 m and bumpers by 0.6 m; facing-based sky: bay `0.62` up /
`0.35` side / `0.04` down; boot/bumper zones `0.40` up / `0.28` side / `0.08` down (vanilla
`0.09–0.41`). Bumper/exhaust/plate sections are excluded outside `bay`. Survey: new exposed zones
on 38/40 testdrive cars; confirmed in game under `removeAllPanels` on M5 and Skyline.

## Doors and wings as Forza parts

Confirmed-static and confirmed-runtime. Held-shut doors/wings (`DamagePlan.bound` using chassis
slot 0 with own `s9` byte 1) eliminated the 44–187 mm slits caused by host-layout patches swinging
across uncut Forza skins (`forceOpenPanels` swings `limit 0` doors/wings wide), but prevented
clean doors from opening.

Forza carbins have no separate door/wing sections (the vertex tail table holds packed 10:10:10
vectors, not part IDs), but `body` does not share vertex indices across real shut lines. Connected
components by shared vertex index isolate real doors and wings cleanly.

**Rule (`part_components`, `part_stats`, `part_relabel`, `part_spans`, `part_trim`):**
- Score each vertex-index connected component of `nearest`-rule sections by area-weighted panel
  labels.
- A door or wing (`SWINGS`) qualifies as a Forza part when the components it wins with >=
  `PART_SHARE` (60%) area total >= `PART_MIN_AREA` (0.15 m²) and >= 60% of its voted area, and
  its opposite-side partner also qualifies (unpaired side doors like Savana 52/53 qualify alone).
- Qualifying parts take those whole components (excluding stray components outside the largest
  component's length, e.g. S5S Raptor intake surround), plus sideways-facing side glass within
  door length and cabin-facing `interior` door cards within 0.2 m inward of the door skin.
- Qualifying parts keep their own transform slot (`DamagePlan.bound`) and swing/detach cleanly;
  non-qualifying doors/wings stay on chassis slot 0 with their own damage index.

**Survey (40 testdrive cars, LOD 1):** Swinging doors on 37 cars (held: M3 E30, 300 SL gullwings,
250 GTO single shell) and swinging wings on 25. Swinging panel border cutting a Forza surface
drops from 3.9–30.7 m/car to **0 m** on all 40 cars. Confirmed in game under `forceOpenPanels` /
`removeAllPanels` (S5S Raptor, M5, S2000).

### Coarse FH4 fender strips (#966, confirmed-static)

The Integra's `Fenders` paint draw splits the indices at the end of the
front arch. At each of LOD3 and LOD4, each side has a two-triangle
strip. One triangle votes for the wing and the other for the chassis.
The existing component vote and trim leave both on the chassis. Each
13-triangle `backfacingGeo` return meets eight wing edges and one edge
on that strip. The strip and wing share an exact edge in opposite
directions. See also [Fender backing](fh4-views.md#fender-backing-confirmed-static-966).

`assignment._assign_arch_strips` runs after `part_trim`, before publishing
the completed assignment to the host cache. Only a host-free level
coarser than the one that established the swinging wings can change.
Start with a paint-only return touching the chassis and one swinging
wing in one `body_fh4` subsection. Within that draw, group triangles
by whole edges at the original endpoint positions. Reject repeated
directed edges and zero-length edges. This leaves exactly one occurrence
in each direction for every interior edge. All contacts must belong to
one such group, entirely on the wing's side (Forza negative x for DSF
role 33, positive for 34), with no other owners.

Before moving the chassis triangles, check their edges and those of
every newly attached return against the rest of the level. Use the
packed SHORT4 position grid (4096 units/m) only to veto a split. A
shared edge on another panel, a previously unanimous piece becoming
mixed, or a return that would draw by borrowing contacts outside the
group cancels the move. The ordinary `Backing.owner` veto still applies.
Save the original draw partition in `box_votes` for the same reason
as lid accessories. The first full mask can be coarser than the clean
entry. Without those votes the Integra's wing pivots and the Astra's
collision data changed.

The [issue survey](https://github.com/xob0t/driversf-forza/issues/966#issuecomment-8184769878)
counted potential joins. Exact paint connectivity alone cannot establish
that the free edge of the lining is safe. In an intermediate experiment
the Integra gained 54 triangles at LOD2 but introduced eight packed
edges with different transform slots, two with different crush targets.
At LOD5 the 4C's strip meets a separate headlamp on each side. Keep
those boundaries, even when the paint contacts alone would agree.

Stock replay on Ocean, LOD1–5, 759 FH4 scenes and 722 Xbox cars.
Only the four rows below change. Counts are triangles across both sides.
The Peugeot also moves seven already drawn lining triangles with the
paint. No previously drawn lining disappears.

| FH4 car | Paint moved | New LOD3 | New LOD4 | Shared edges checked in full part 0 |
| --- | ---: | ---: | ---: | ---: |
| `ACU_IntegraR_01` | 8 | 26 | 26 | 96 |
| `NIS_SkylineGTR_93` | 4 | 0 | 5 | 17 |
| `PEU_207Super2000_07` | 10 | 0 | 6 | 36 |
| `VAU_Astra_12` | 2 | 5 | 5 | 16 |

Paired host-free fleet builds in `out/arch966` (logs and matched views).
Decode part 0 at masks 4, 8 and 16. Compare triangle multisets by
packed position and `s9` pair, then both endpoints of every shared
edge incident on an added or reassigned triangle. All 165 agree at
rest, after a −4.5° rotation about the packed wing pivot and axis,
and at full packed `s12`. All UPVH bytes agree before and after.
The wider seam check also compares old and new edges across the
whole level, including changes to pinning on unchanged owners.
No new split. The four controls (4C, F142, Prelude and RX-7) have
identical chunks. In the 1800 × 900 three-quarter render the Integra
fills the front arch behind the tyre. The side view still shows an
opening behind part of the wheel at LOD4. No runtime claim.

### Side panes crossing a door span (#1323)

Confirmed-static. A triangle in the rear side glass slot can meet a neighbour
at exactly the same positions and UVs and still show a different crack band.
The DSF glass vertex shader adds `0.25 * floor(g_v4PerPanelData[s9.byte1].y)`
to V (see [Glass](vehicle-model.md#glass)). A different `s9.byte0` can also
pull the neighbours apart when the door opens. The old assignment tested the
centroid of each triangle separately against a door span extended for trim.

The host-free Xbox path resolves conflicting votes before caching the
section membership. In a named side window (`glassLF/RF/LM/RM/LR/RR` or the
corresponding `lexan` section), group glass triangles by **shared edge** in
the packed DSF position grid (4096 units/m). DSF projects one UV frame for
this section, so duplicated source indices at a texture seam still meet.
A single common point leaves two panes independent.

Include the opaque ceramic border when it shares edges with a pane.
Forza places `black_glass` and `black_glass_breakable` in the glass group
in `Cars/shaders_v16.fxobj` (FH1 #34–46, FM4 #32–42). The converter maps
them to DSF trim to keep the border opaque. Only use the clear surface to
measure area and vote for the panel. Keep unrelated trim, badges, roof
glass, lamp covers and FH4 bone assignments separate.

For a split pane, compute its surface centroid from the triangle centroids
weighted by cross-product magnitude. A candidate swinging door must be on
that side and span the centre in Z. Use the unpadded bounds of the finest
Forza shut-line component from `_detect_doors_and_wings`. Consider all these
doors even where a coarse LOD has lost a shut line. Prefer the largest area
of existing votes if the centre falls over multiple doors. The left front
window of FM4 `BMW_M5_09` at LOD2 has 17 chassis votes and two rear-door
votes. Its centre at Z 0.141 m lies over the front door (−0.203 to
0.921 m). That front door also owns the pane at LOD1 and LOD3.

A sloping door can extend under the edge of a separate fixed window.
Identify each door's largest pane whose entire Z extent fits over its
skin. Keep a smaller split light on the chassis if it crosses the edge
of that skin and has chassis votes. This distinguishes the main pane
from an overhanging quarter light even when the centre alone lies inside.
The comparison uses the panes in the same LOD on the same door, including
panes from different named sections.

| Source | Smaller pane Z range (m) | Centroid Z (m) | Door Z range (m) | Clear areas, smaller and main (m²) |
| --- | --- | ---: | --- | --- |
| `TOY_Prius_11` LOD1 | 0.895 to 1.106 | 0.992 | −0.084 to 1.035 | 0.021 and 0.280 |
| `CHR_Cuda426_71` LOD1 | −0.823 to −0.444 | −0.600 | −0.607 to 0.817 | 0.059 and 0.317 |
| `AUD_R8GT_11` LOD1 | −0.390 to −0.164 | −0.274 | −0.308 to 1.027 | 0.043 and 0.294 |

The smaller panes above already have unanimous chassis votes at LOD2.
Stock Audi R8 V10 (139) keeps the four full-model and five exterior
triangles of the left rear quarter on transform 0, model 19. The left
door uses slot 8. Both stock Challengers (172, 173) also keep the quarter
on slot 0, separate from the front door on slot 9 or 10.

When no door covers the centre, retain the chassis if present, otherwise
the largest existing area vote. An already unanimous clear pane with its
edge-connected inserts keeps its owner. The original votes stay available
for mirror mounts, collision boxes and pivots, including when a subset of
the body reuses an assignment.

- FH1 `CHR_JeepGCSRT8_12` LOD1 left quarter light had five triangles on the
  door and 17 on the chassis. All 22 are fixed. Its separate 19-triangle
  door pane stays on the door.
- FM4 `TOY_Prius_11` LOD1 `glassLR` has **two** panes. The 16 triangles on
  the moving door stay there. Of the adjacent quarter light's 28 triangles,
  14 were on each panel. The complete quarter light now stays fixed.
- FH1 `TOY_RAV4Sport_04` LOD3 `glassLM` has a four-triangle door window
  and a two-triangle fixed insert. The old split two and two across the
  door window is gone. Both panes remain separate at LOD1 as well.

Stock check on 150 vanilla vehicles, full mask 4 and exterior mask 2.
For glass triangles entirely inside the rear side UV rectangle
(`u >= 0.67`, `0.125 <= v <= 0.25`), the two models contained a total of
13,716 shared edges across the fleet with matching positions and UVs.
Only four had differing panel data. All four are vertical borders on bus 167,
at the rear corners in the full model and at Z -1.041 m on the right side
in the exterior. Both sides use transform zero in every case.
Separately, the actual door and quarter records of
Range Rover Sport 239 had zero conflicting assignments across 38 full
and 80 exterior shared edges.

The offline survey compared `DamagePlan.assignment` before and after for all
available body LODs 1 through 5 on 722 cached sources (170 FH1 and 552 FM4).
Each LOD counts separately. Among 14,933 nonzero-area clear islands,
3,009 had multiple owners before and zero did afterwards. Including
edge-connected ceramic borders gives 14,913 components, with 3,260 split
before and zero afterwards. 28,246 clear and 4,773 border triangles
changed owners across 726 FH1 and 2,534 FM4 components. None moved to a
door on the opposite side.

The change affects 141 FH1 and 465 FM4 sources covering 605 distinct names.
The affected source counts by LOD are 308, 507, 277, 306 and 153 respectively.
378 changed at LOD1 or LOD3. A build selects a subset according to its budgets.
The contact sheets show both sides at the most affected LOD per car.
`out/revision-all-*.png` compares with master and `out/revision-delta-0.png`
covers the 119 cars changed by the review. The final change to the Hyundai's
LOD5 insert below leaves those views unchanged.

Twelve split front panes gained a door that was absent from their votes.
Seven were at LOD2 (Lancer Evo VI GSR, M5, CTS-V and Legacy B4 GT) and
five at LOD5 (Mazda 2, E63 AMG, Sentra and Liana). Another two clear
islands gained a new owner where the black border joins them to the main
pane of the Corvette ZR1 #4. The other 18 such bridges preserved the same
owners as the clear-only fix. No bridge joined two islands with different
unanimous votes.

An unbroken pane can still have the wrong owner (#1327). The right front
pane of `CHR_300C_08` at LOD2 stays on the chassis with all ten votes.
Its left counterpart moves with the door. Both move at LOD1 and LOD3.
On `HYU_ix20_11` the right rear quarter is fixed and the main pane moves
at LOD1 through LOD4. At LOD5 the main pane has all three votes on the
chassis. Using the geometry alone for the larger pane's support keeps
the two-triangle insert fixed there too. Confirmed in full mask 16 of
`out/review-ix20` at `fd5984d9`. All left windows at that LOD remain
unanimously assigned to the front door.

Other uncertain cases in the contact sheets and LOD comparisons follow.

- The front corner windows move on the Leaf (LOD1 and 3), SX4 and Leon
  Supercup (LOD1) where the large pane overhangs the rear of the door.
- Where there is no distinct painted upper door frame, rear quarter
  ownership remains uncertain on the M5 E28, Lancer Evo X GSR, S4, Leon
  Cupra, Insignia VXR, G8 GXP and Ceed. For example, the Lancer and
  Insignia have fixed inserts at LOD1 and unanimous door votes at LOD3.
- Disconnected black strips retain their separate votes in #1326;
  splits on the 599XX (LOD5), #8 TT R (1/2), #55 787B (1/4) and #12
  Skyline (1/3/4) are resolved below (#1330). Donor-based side-glass
  conversions have a separate report #1329.

### One panel per side pane across Xbox LODs (#1327)

Confirmed-static, including packed `s9`. The glass test in
`DamagePlan.assignment` uses `part_spans`, the centre bounds of the
largest **index-connected** component won by each door at the current
LOD. Simplification can separate its triangles or join them to adjacent
panels. A whole pane then gets the wrong unanimous vote, which the
split-surface rule above deliberately preserves.

Measurements with stock tyres, template 266 and the generated hierarchy.
Coordinates below are placed DSF metres. The glass normals still pass
the existing side test.

- FM4 `CHR_300C_08`, right front. The 24, 10 and 4 clear triangles
  span Z −0.2224 to 0.6618 at LODs 1, 2 and 3. Their absolute X normals
  range from 0.817 to 0.924, 0.854 to 0.916 and 0.878 to 0.917.
  The largest door-32 component shrinks from 96 faces spanning centroid
  Z −0.1702 to 0.9966 to **one face** out of 180 components, then five
  faces at 0.2088 to 0.6039. The single LOD2 centroid is at
  (−0.9099, −0.3928, 0.6263). Even with the existing 0.05 m trim
  margin, the foremost window centroid at 0.5419 misses. On the left
  the single centre at 0.0208 catches two votes, enough to invoke
  #1323. The finest skin box is −0.2003 to 0.9993 on both sides.
  Testing full Z containment would reject the main pane on both.
- FM4 `BMW_M5_09`. Each rear door wins a largest component of 151,
  16 and 55 faces at LODs 1, 2 and 3. The LOD2 components span just
  −0.2241 to −0.1496 and −0.2242 to −0.1480, against −1.1394 to
  −0.2224 at LOD1 and about −1.089 to −0.224 at LOD3. All 18 left
  and 19 right main-pane centres are behind −0.3625. Both quarters
  miss too. Minimum absolute X normal on the main panes is 0.842.
- FM4 `HYU_ix20_11`. The two 216-face rear door components at LOD1
  span −1.0471 to −0.1719. At LOD5 the only spans are 26 faces on 31
  stretching from −1.3916 to 1.7032, and two on 55 at −1.1864 to
  −1.0896. All three left main-window triangles therefore take 31,
  the three right triangles take 38. Minimum absolute X normal is
  0.939. Both quarters overhang the unpadded rear skin (−1.0718 to
  −0.0704), unlike the main panes (−0.8644 to −0.2000).

**Correspondence.** The finest body assignment already determines
which doors can swing, before any coarse level is assigned. For each
coarse connected pane, project the centres of its nondegenerate clear
triangles along X onto the finest clear glass on that side. A point is
strictly inside a YZ triangle when its three oriented edge cross products
all have the same nonzero sign. Ignore boundaries and misses. Accept a
single distinct owner across all hits, provided it is chassis or a
swinging door with a skin box. Otherwise keep the previous local
resolution. No match by section order or name is required. The FH1 LFA
rear quarter moves from `glassLM` to `glassLR` between LOD1 and LOD2.
Frit sharing a pane edge still travels with it. A disconnected opaque
sheet can cover the opening or the surround, so project its centres
onto complete assemblies. Save original box votes as in #1323.

**Upper frames.** None of the ten insert examples in #1327 has a
separate `door*` draw. Following packed edges through `body` joins
the trim at the main pane and the insert into one component, including
fixed bodywork. On the E28 the left quarter and main pane share six and
eight edges respectively with `rubber_trim` on role 38. The SX4 front
insert shares 16 with `black_glass` on 38, while the main pane touches
12 trim edges on 38 too. On the Leaf the insert touches seven painted
edges on wing 33 and four body edges on 38. At original vertex-index
seams the Lancer's main and quarter panes touch the same 21-face
`plastic2` component on 38. The Insignia's touch the same 20-face
`misc` component on 54 as well as separate fixed trim. On the Ceed
the quarter touches only fixed plastic and on the G8 only fixed
`black_glass`, but both main windows also touch only fixed trim.
These contacts alone cannot prove articulation. Preserve the finest assignment, including its
uncertainties. E28, Lancer Evo X GSR, Insignia VXR, S4 and Leon Cupra
rear quarters stay fixed. Ceed and G8 GXP rear quarters follow the
rear doors. SX4, Leaf and Leon Supercup front inserts follow the front
doors. These predictions assume the existing finest assignment is
correct. The physical attachment of these inserts remains open.

**Roster replay.** Compare `DamagePlan.assignment(car.body, lod)` at
`0ee5a18b` and the revision for 170 FH1 and 552 FM4 sources, all five
levels, both generated and donor 266 hierarchies. Of 11,894 nonzero
coarse clear components, 20 have no finest hit (16 Holden #88 Commodore
and four Cortina, all fixed). None hits competing owners. Differences
from the projected owner fall from 2,334 to 11. Those 11 map to
non-swinging 31 at LOD1 on #2 Monte Carlo SS and #1 Fusion. Both
records use transform zero via `DamagePlan.bound`. Leave their distinct
damage indices alone pending evidence for the correct crack state.

| Source LOD | Sources changed | Components | Clear triangles | Opaque triangles |
| --- | ---: | ---: | ---: | ---: |
| 1 | 0 | 0 | 0 | 0 |
| 2 | 320 | 743 | 10,823 | 1,424 |
| 3 | 45 | 82 | 856 | 112 |
| 4 | 109 | 221 | 1,597 | 571 |
| 5 | 488 | 1,285 | 3,936 | 457 |

563 sources change (130 FH1 and 433 FM4). No new split or opposite-side
binding. All 12 previously split opaque inserts from #1330 keep their
owners. Of 59 opaque-only components, eight previously unanimous ones
change. At LOD5 the #8 TT R left blank and both 458 Challenge blanks
become fixed, both Leaf front inserts move from rear to front doors,
and both #55 787B ten-face back sheets follow the outer windows. Their
Z extents match the 20/21-face LOD4 back sheets at 0.0408 to 0.6913.
One separate LOD4 left 787B surround triangle also joins the door.
All 10,699 roof-section triangles including the ZR1 hood window remain
unchanged, as do non-side sections and all donor assignments (#1329).

Reflecting each clear component across X and repeating the projection
against its own level gives 676 to 69 directed mismatches with one
opposite owner. The remaining five sources are the two rigid race cars
above and the tour bus, Express and DS4 with longitudinally different
left and right door boxes (#1354). The asymmetric Velosters account for
12 multi-owner projections. Another 52 have no opposite hit. A mirror
match is a diagnostic only.

**Prediction checked on packed geometry.** Forcing exterior LOD2,
mask 2 changes the Chrysler's ten right-front triangles from (0,0)
to (8,9) and the BMW's 18/19 rear main panes from (0,0) to (23,26)
and (21,24). At default full mask 16 the Hyundai's left/right rear
main panes change from (8,9)/(0,0) to (22,24)/(20,22), with both
quarters on (0,0). At full mask 4 the SX4 front inserts move with
their respective doors and the S4 and Leon Cupra rear quarters remain
on (0,0). See `out/measure.log`, `out/packed.log`, `out/finaldelta.csv`
and `out/sheets/final*.png` in the #1327 worktree.

### Legacy donor side panes (#1329)

Confirmed-static. The generated hierarchy already supplies door bounds
for #1323 and #1327. With a cloned hierarchy the converter skipped both
steps, so the trim span of each LOD decided the transform and crack index
of every triangle separately. A donor's own geometry is in a different
frame from the placed Forza door.

Use the actual `(slot, model)` pairs from `host_panels` after panel
allocation. Require a door in `DamagePlan.swinging` (the shut-line test
above), its own transform, a visible variant mask, a hinge and both
opening flags. See [UPVH](upvh.md) for the record fields at +0x34,
+0x32, +0x1C and +0x10. Driver.exe 1.04 checks bit 0 and a nonzero
axis in bits 16–21 for damage states 2/3. A zero hinge limit still
allows a door to open. Across 150 stock hierarchies 386 of 396 door
pairs qualify before the Forza shut-line test. Ten have no hinge,
including both rear doors of 281. Savana 198 has two separate role 53
pairs, (3,4) and (22,25), so a role alone cannot identify a door.

On the finest body LOD, take only the `nearest` triangles assigned
to each qualifying pair after `part_trim`. As in `part_spans`, select
the largest surface by area connected through vertex indices within
one section and pool. Its placed **corners** give the unpadded bounds.
This excludes cabin cards, glass and disconnected trim. Use the same
finest assignment even when the converter requests a coarse LOD first.
Run the existing pane and projection rules against those boxes. A held
panel can keep its own damage index on transform zero. Original box votes
still drive mirror mounts, collision and hinges.

**Packed prediction.** On donor 266 with stock tyres, the Jeep rear
skins span Z −1.1533 to −0.1400 m and the Prius −1.0759 to −0.0584 m.
The exterior LOD1 quarter lights should stay fixed. On each side the
Jeep moves 5 of 22 triangles and the Prius 14 of 28 to (0,0), keeping
all 19 and 16 main-pane triangles respectively on (23,26) left and
(21,24) right. RAV4 rear skins span −0.7703 to −0.1464 m. Full mask
4 (LOD3) puts all four main triangles on (21,24) left and (19,22)
right, previously two each, leaving the two-triangle insert fixed.
These are the packed pairs after allocation, which can differ from
the original donor numbering.

Across these cars, the 300C and the 370Z, part 0 exterior mask 2
and full masks 4/8/16 have 35 conflicting shared side-glass edges
before and zero after (matching packed positions and UVs). All five
keep identical glass positions and UVs and byte-identical UPVH and
VO3D. The 370Z has no swinging door here and its entire chunk matches.
See `out/packed.log`, `out/panes.jpg` and `out/rc/legacy-glass` in the
#1329 worktree.

**Roster replay.** Compare the retained box votes with the new assignments
through `DamagePlan.bound` on every nonzero-area side pane, including
opaque inserts, counting each available LOD separately. On 266, 2,309
of 14,968 components had multiple pairs before and zero after. Of 722
cached sources, 443 change (102 FH1, 341 FM4), covering 29,294 triangles
in 3,690 components. In 231 of those components the winning panel stays
held shut on slot zero with its own damage index.

Repeat on every twentieth source in sorted FH1 then FM4 order plus
the five builds and FH1 Express, 43 sources per donor. Among 877
components per donor, split counts were 96 (227), 94 (239), 45 (198),
45 (231), 85 (281), 64 (200) and 116 (271). All fall to zero. On 271,
21 splits differed only in the damage index. No changed component ends
on the opposite side or gains a nonzero slot outside the measured
opening doors. A hinge-less door can win a shut line and still split
the trim votes even without any eligible door skin (Vandura 200 role
53). Resolve such splits without projecting a moving surface. If the
area fallback selects that hinge-less slot, use the chassis instead.
See `out/records.log`, `out/summary.log` and `out/sheet-*.png`.

**Runtime check.** VM runs `vm1-20261229-165012` and
`vm1-20261229-165357` completed full damage, opening and removal on
the Jeep, Prius and RAV4. Both logs report `forceOpenPanels ok` and
`removeAllPanels ok` for each car. The snapshots capture different
stages, so the per-edge comparison above uses the packed meshes.

### Roof glazing (`glassT` / `lexanT`, #1328)

Confirmed-static. `section_rule` (`src/dsfforza/convert/damage/host.py`) previously routed
`glassT` and `lexanT` into the generic `glass*`/`window*` branch (`("majority", DOORS + (38,))`),
relying on `DamagePlan.assignment`'s `abs(normal[0]) >= 0.5` filter to keep flat roof faces off
opening doors. Any steep perimeter bevel, ceramic border, or sunroof latch/hinge face whose
normal crossed `|nx| >= 0.5` inside the front doors' Z-span was still bound to doors `31`/`32`
(or `54`/`55`), splitting one continuous sunroof across chassis and opening door transforms.

- **Vanilla DSF (150 vehicles, mask 4):** horizontal roof glazing (`ny > 0.90`, top 15% height)
  binds to chassis `38` (`(0, 0)`) on sunroof cars (`147` Cadillac CTS-V, `196` Ford Taurus SHO,
  `224` McLaren F1, `239` Range Rover Sport) or fixed slot-0 records (`238` Trans Am T-tops),
  never to opening doors.
- **Xbox roster (721 cached FH1 + FM4 cars, LODs 1–5):** 87 cars carry `glassT` (86) or `lexanT`
  (1, `fm4/SPY_C8LM85_10`): 6 FH1 dummy placeholder cubes (`glassT_LOD1`), 80 cars with
  roof/sunroof/T-top/cabin-partition glazing over the chassis (including `fh1/PAG_Huayra_12`,
  whose DSF door skins `31`/`32` stop at `y = 0.058 m` while the roof surround above `y = 0.30 m`
  is 100% chassis `38`, and LODs 2–5 already kept `glassT` 100% on chassis), and 1 hood-window
  counterexample (`fh1/CHE_CorvetteZR1_09`, whose `glassT` is the 94-triangle LOD1 supercharger
  window embedded in `hooda` role `4`; already bound to chassis `38` before #1328 and tracked
  separately in #1342). Zero of the 87 place a moving door window in `glassT` or `lexanT`. FH4
  never emits `glassT`/`lexanT` into exterior `car.body`, so 0 FH4 cars change.
- **Rule:** `section_rule` maps `glass_name(name) == "glasst"` (`glassT`, `lexanT`) to
  `("fixed", (38,))`, while preserving `self.independent` overrides and leaving all side-window
  sections (`glassLF/RF/LM/RM/LR/RR`, `lexan*`) untouched.
- **Full 721-car before/after replay (LODs 1–5):**
  - Host-free: **11 / 721 cars** change (`166` triangles total, `149 -> 0` cross-role shared
    edges), all strictly in `glassT`: `fm4/MAZ_RX7_85` LOD1 (`window` `20/108`, `misc` `4/48`),
    `fm4/HYU_TuscaniElisa_03` LOD3 (`window` `1/14`), `fh1/PAG_Huayra_12` LOD1 (`black_glass`
    `28/168`), `fh1/KOE_Agera_11` LOD3/4 (`black_glass` `1/52`, `2/42`),
    `fm4/DOD_RampageChallenger_11` LOD1 (`black_glass` `6/90`), `fm4/NIS_240SX_94` LOD1
    (`matte_colors` `12/34`), `fm4/PON_FieroGT_88` LOD1 (`black_glass` `20/136`, `plastic2`
    `64/144`), plus 4 FH1 placeholder `glassT_LOD1` cubes (`GMC_YukonXL_01`,
    `LAM_ReventonRoadster_09`, `TOY_CorollaDX_95`, `VOL_XC70_12`, `2/8` each). Zero side windows
    or other sections change on any car.
  - Donor-host (`266` Desanne, all 87 `glassT`/`lexanT` cars): **7 / 87 cars** change
    (`KOE_Agera_11`, `DOD_RampageChallenger_11`, `HYU_TuscaniElisa_03`, `NIS_240SX_94`, and 3
    FH1 placeholder cubes), all `doors -> 38` with `0` remaining split edges.
- **Paired build + `render_compare diff` (`out/before`, `out/after`, `out/rc/sunroof-1328`):**
  6 cars (`MAZ_RX7_85@fm4`, `HYU_TuscaniElisa_03@fm4`, `PAG_Huayra_12@fh1`,
  `PON_FieroGT_88@fm4`, plus untouched controls `MER_SLSAMG_11@fh1` and `NIS_370Z_10@fh1`) pass
  `upvh lint` (`6/6 ok`). Packed `dngvehicles.sp` matches the replay counts (`MAZ_RX7_85` ext m2
  `24` tris `31/32 -> 38`; `HYU_TuscaniElisa_03` full m4 `1` tri `31 -> 38`, also removing the
  stray sunroof vertex from door `31`'s UPVH box; `PAG_Huayra_12` ext m2 `28` tris;
  `PON_FieroGT_88` ext m2 `84` tris; controls `0` diffs, byte-identical UPVH/VO3D).
  `render_compare diff` reports `4 changed (0 drawn differently, 4 alike), 2 unchanged`.

### Lid-embedded `glassT` / `lexanT` (#1342)

Confirmed-static. While `section_rule` (`src/dsfforza/convert/damage/host.py`) keeps roof glazing
(`glassT` / `lexanT`) fixed on chassis `38` (#1328), `fh1/CHE_CorvetteZR1_09` places its
polycarbonate supercharger hood window in `glassT` (`glass`, LOD1: `94` tris, LOD2: `10`, LOD3: `8`,
LOD4: `8`, LOD5: `2`), sitting wholly inside `hooda` (role `4`) and sharing packed 4096-grid edges
with `hooda` across every LOD. Leaving it on chassis `38` left the hood window floating on the
chassis whenever `hooda` buckled, hinged open, or detached, in both exterior/full entries and
DriverEye (`kind 1`, where `glassT` is drawn in the exterior shell).

- **Xbox roster audit (all 722 cached FH1 + FM4 cars, LODs 1–5; 87 `glassT`/`lexanT` cars, note FM4
  has no `CHE_CorvetteZR1_09`):**
  - **Exclusively lid-embedded (`1` car):** `fh1/CHE_CorvetteZR1_09` `glassT` is a single
    packed-edge connected component sharing `26 / 12 / 10 / 10 / 4` packed 4096-grid edges (and
    `26 / 12 / 10 / 10 / 4` packed vertices) with `hooda` across LODs 1–5 and **zero** packed edges
    or vertices with `body`, `interior`, or any other non-lid section at every LOD.
  - **Rear cabin window abutting both fixed bulkhead and rear clamshell (`1` car):**
    `fh1/KOE_Agera_11` `glassT` has two components: a targa roof skylight (`c1`, `0` lid edges) and
    a rear cabin window behind the seats (`c0`, directly in front of `interior/tail_light` CHMSL and
    `body/frame` cabin bulkhead), which shares `14 / 8 / 6 / 4 / 0` packed edges with `trunk` AND
    `8 / 8 / 6 / 4 / 2` packed edges with `body` (plus `6` with `interior` at LOD1). Because it
    shares packed edges with non-lid chassis sections, it stays on chassis `38`.
  - **All other 85 `glassT`/`lexanT` cars** (79 roof/sunroof/T-top/cabin-partition cars including
    `fh1/PAG_Huayra_12`, `fm4/LAM_DiabloGTR_99`, `fm4/MAZ_RX7_85`, `fm4/HYU_TuscaniElisa_03`,
    `fm4/PON_FieroGT_88`, `fm4/SPY_C8LM85_10` + 6 FH1 placeholder cubes): `0` shared packed edges or
    vertices with any `hood*` or `trunk*` across all 5 LODs.
  - **`glassR`/`lexanR` check:** rear-window / decklid glass (246 lid-interacting cars, e.g.
    `fm4/aud_r8v10_10`, `fh1/CHE_CorvetteZR1_09`, hatchbacks) already routes to DSF's dedicated
    rear-glass record (`section_rule` -> `("glass", ("rear",))`), outside `#1342` scope.
- **Rule (`side_glass.bind_lid_glass`, called from `DamagePlan.assignment` for non-FH4 cars in both
  host-free and donor-host modes):**
  - For each packed-edge connected component (`POSITION_UNITS = 4096`) of a `glassT`/`lexanT`
    section (skipping sections explicitly bound in `plan.independent.sections`), if the component
    shares at least one packed 4096-grid edge with **exactly one** opening lid panel (`hood*`
    assigned to role `4` or `trunk*` assigned to role `5`, never a fallback role `37` front
    structure) and shares **zero** packed 4096-grid edges with any non-lid section (`body`,
    `interior`, etc.), rebind every triangle of that component to that lid panel via `_bind`
    (preserving `box_votes` so UPVH collision boxes and hinges are unchanged).
  - DriverEye (`kind 1`) follows automatically: `interior_glass_skin` reads
    `DamagePlan.assignment(car.body, lod)` for all `glass*`/`lexan*` sections and passes `glassT`'s
    bonnet `s9` into `shell_skin` and `InteriorGlass`.
- **Full 722-car before/after replay (LODs 1–5; 721 on `ocean` + `fm4/LAM_MiuraP400_67` locally):**
  - Host-free: **1 / 722 cars** change (`fh1/CHE_CorvetteZR1_09`: `glassT` `glass`, `122` tris total
    `38 -> 4`: LOD1 `94`, LOD2 `10`, LOD3 `8`, LOD4 `8`, LOD5 `2`). All 80 roof/sunroof/T-top/
    cabin-partition cars (including `fh1/KOE_Agera_11`) and 6 placeholder cubes stay 100% on
    chassis `38`.
  - Donor-host (`266` Desanne, all 87 `glassT`/`lexanT` cars): **1 / 87 cars** change (exact same
    `fh1/CHE_CorvetteZR1_09` `122` tris `38 -> 4` across LODs 1–5).
- **Paired build + `render_compare diff` (`out/before`, `out/after`, `out/rc/lid-glass-1342`):**
  5 cars (`CHE_CorvetteZR1_09@fh1` plus controls `KOE_Agera_11@fh1`, `MAZ_RX7_85@fm4`,
  `PAG_Huayra_12@fh1`, `NIS_370Z_10@fh1`) built with `--vehicle-buffer --damage --no-forza-sound`
  pass `upvh lint` (`5/5 ok`). `UPVH` and `VO3D` are byte-identical on all 5 cars; all 4 controls
  have byte-identical `.chnk` outputs; `CHE_CorvetteZR1_09` `.chnk` size delta is `0 B`. Packed
  `dngvehicles.sp` matches the replay across all three VEHC kinds: `full` part 0 masks `4/8/16`
  move `8/8/2` tris `(0, 0) -> (15, 17)` bonnet (and move those `8/8/2` tris from detached chassis
  part `1` into detached bonnet part `18`), `exterior` part 0 mask `2` moves `94` tris
  `(0, 0) -> (15, 17)`, and DriverEye `interior` (`kind 1`) part 0 mask `64` (`glasst/side_front`)
  moves `94` tris `(0, 0) -> (15, 17)`. `render_compare diff` reports
  `1 changed (0 drawn differently, 1 alike), 4 unchanged`.

The first seven cars at `1d875dce` and `b83cbf19` in `out/before` and
`out/review-after` used the same IDs and options
`--damage --vehicle-buffer --no-forza-sound`. The four packed masks (full 4, 8, 16 and exterior 2)
contained 1,987 glass triangles in the two side slots, counting every
triangle with `u >= 0.67`. Positions and UVs matched throughout.
277 triangle bindings changed and 117 shared edges with conflicting
records became zero. The Grand Cherokee, Prius and RAV4 account for
12, 73 and 6 changed triangles. The V12 Zagato had 182 more, including
the Lexan vent, and the ML63 AMG had four in mask 8 only. Both Range
Rovers stayed unchanged. The merged UPVH and VO3D payloads match byte
for byte on all seven cars. The original comparison in `out/rc/side-glass`
found no changed regions.

The review comparison at `e13247b3` and `b83cbf19` in `out/review-base`
and `out/review-after` used 14 cars with the same options. All UPVH and
VO3D entries still match. The Prius, Cuda and R8 GT changed 44, 34 and 16
clear-glass bindings. The M5, A4 Avant, Challenger SRT8, Peugeot 905 and
Corvette ZR1 #4 changed 26, 16, 36, 48 and 126 opaque bindings. The other
six chunks are byte-identical. The A4 and Corvette shrank by 4 KiB each.
The other sizes did not change. The five standard views in
`out/rc/side-glass-review` had zero changed regions.

At `--exterior-lod 2` (`out/review-lod2`), each M5 front window has all
19 triangles on the front door (left pair 10/11, right 8/9). The Corvette
has 33 and 16 clear triangles in two islands per side, joined by a black
Lexan border. Both islands use the door (left 9/10, right 8/9), matching
LODs 1, 3 and 4.

Confirmed-runtime. VM runs `vm1-20261228-211215` and `vm1-20261228-211451`
successfully applied `fullVisualDamage` then `forceOpenPanels` to IDs 2,
4 and 1. In the matching side view the Jeep's diagonal cut through the
fixed glass is gone (shot 03). The Prius rear quarter window is intact after
the same hit (09 and 14). The RAV4's exterior was already consistent
(16 and 21). Its full-model fix is visible in the packed triangle data.
The VM used the initial fix. The Jeep and RAV4 still match those chunks.
The Prius subsequently changed only at the front exterior windows.

### Disconnected opaque side-window inserts (#1330)

Confirmed-static. `#1326` (`src/dsfforza/convert/damage/side_glass.py`) only bound `black_glass` /
`black_glass_breakable` triangles when they shared a packed DSF edge (4096 units/m) with a clear
pane, leaving disconnected opaque-only components in named side-window sections with their raw
per-triangle span/normal votes.

- **Xbox roster audit (722 cached FH1 + FM4 cars, LODs 1–5):** Across all 722 sources (721 on
  `ocean` + `fm4/LAM_MiuraP400_67` locally), there are **59** disconnected opaque-only side-window
  components on 10 cars (`47` unanimous, **12 split** across door and chassis on 4 cars):
  - **Solid rear-quarter blanking panels (8 split components on 3 cars, physically chassis `38`):**
    `fh1/FER_599XX_10` LOD5 `glassRR` (`1/2` tris on door `32`, `cz = -1.029 m` vs door `32`
    `[-0.869, +0.464] m`, `0.0 mm` to chassis body vs `339–777 mm` to door `32`); `fm4/AUD_8_TTR_04`
    LOD1 & LOD2 `lexanLR` (`1/6` tris each on door `31`, `cz = -0.631 m` vs door `31`
    `[-0.522, +0.738] m`, `1.0–1.4 mm` to chassis vs `97–349 mm` to door `31`);
    `fm4/NIS_12_Skyline_03` LOD1 & LOD3 `lexanLR`/`lexanRR` (`3/18` and `1/6` per side) and LOD4
    `lexanLR` (`1/4`, `cz = -0.740..-0.738 m` vs door `[-0.622, +0.704] m`, `0.0 mm` to chassis vs
    median `280–399 mm` to door). All three are solid rear-quarter inserts bound to chassis `38` at
    their other LODs.
  - **Inner door-window surround (4 split components on 1 car, physically door `31`/`32`):**
    `fm4/MAZ_55_787B_91` LOD1 `lexanLF` (`3/18` tris on chassis `38`) & `lexanRF` (`3/4` on `38`)
    and LOD4 `lexanLF` (`10/20` on `38`) & `lexanRF` (`10/21` on `38`). Each is the inward-facing
    back sheet (`1.0–1.7 mm` behind the outer clear+frit door window, sharing its exact Z perimeter
    `[-0.080, +0.571] m`) whose steep roof-curved triangles fail `|nx| >= 0.5`. Because the outer
    door window's ceramic border reaches `1.1–1.7 mm` past the painted door skin's rear Z bound
    (`-0.0786 m` vs `-0.0803 m`), testing `crosses` against the door skin alone would misclassify
    these door surrounds as overhanging chassis quarter lights.
- **Rule (`side_glass._windows`, `side_glass.bind_panes`):**
  - Yield every packed-edge connected component of clear + `black_glass`/`black_glass_breakable`
    triangles. Components with clear triangles still vote strictly on their clear triangles;
    opaque-only components vote on their own triangles via the same `_owner` rule.
  - Only clear panes wholly inside a swinging door skin contribute to `supported[door]`, and each
    door's carried Z-extent is the union of its unpadded skin box and those supported clear+frit
    window assemblies. A split insert is forced to chassis by the overhanging-quarter-light rule
    only when it extends beyond that carried Z-extent (leaving all 150 clear overhanging quarter
    lights across the 722-car roster unchanged while keeping the 787B's inner door-window
    surrounds on doors `31`/`32`).
- **Full 722-car before/after replay (LODs 1–5):**
  - Split opaque side-window components drop **`12 -> 0`**; split clear components stay **`0 -> 0`**.
  - **4 / 722 cars** change (**38** `black_glass` triangles total; **0** clear triangles and **0**
    other-material triangles change anywhere): `fh1/FER_599XX_10` LOD5 `glassRR` (`1` tri `32->38`),
    `fm4/AUD_8_TTR_04` LOD1 & LOD2 `lexanLR` (`1` + `1` tri `31->38`), `fm4/MAZ_55_787B_91` LOD1
    `lexanLF`/`lexanRF` (`3` `38->31`, `3` `38->32`) & LOD4 `lexanLF`/`lexanRF` (`10` `38->31`,
    `10` `38->32`), `fm4/NIS_12_Skyline_03` LOD1 `lexanLR`/`lexanRR` (`3` `31->38`, `3` `32->38`),
    LOD3 `lexanLR`/`lexanRR` (`1` `31->38`, `1` `32->38`), and LOD4 `lexanLR` (`1` `31->38`).
- **Paired build + `render_compare diff` (`out/before`, `out/after`, `out/rc/opaque-side-glass-1330`):**
  6 cars (`FER_599XX_10@fh1`, `AUD_8_TTR_04@fm4`, `MAZ_55_787B_91@fm4`, `NIS_12_Skyline_03@fm4`,
  plus controls `NIS_370Z_10@fh1` and `MER_SLSAMG_11@fh1`) built with
  `--vehicle-buffer --damage --no-forza-sound` pass `upvh lint` (`6/6 ok`). `UPVH` and `VO3D` are
  byte-identical on all 6 cars; both controls have byte-identical `.chnk` outputs; packed `MODL`
  part-0 `s9` transitions match the replay exactly (`FER_599XX_10` full m16: `1` `32->38`;
  `AUD_8_TTR_04` ext m2: `1` `31->38`; `MAZ_55_787B_91` ext m2: `3` `38->31` + `3` `38->32`, full
  m8: `10` `38->31` + `10` `38->32`; `NIS_12_Skyline_03` ext m2: `3` `31->38` + `3` `32->38`, full
  m4: `1` `31->38` + `1` `32->38`, full m8: `1` `31->38`; `-4096 B` on Skyline, `0 B` delta on the
  other 5). `render_compare diff` reports `4 changed (0 drawn differently, 4 alike), 2 unchanged`.

### Non-glass trim and bezels inside Xbox side-glass sections (#1379)

Confirmed-static. In `DamagePlan.assignment`, every triangle of an Xbox `_SIDE_SECTIONS` mesh
(`glassLF`/`RF`/`LM`/`RM`/`LR`/`RR`, `lexan*`) — including non-glass trim, bezel, latch, scoop,
seal, and badge subsections (`chrome`, `chrome_2`, `matte_colors`, `plastic2`, `rubber_trim`,
`black`, `badge`, `liveryBadge`, `misc`, `body`) — is assigned individually by
`abs(normal[0]) >= 0.5` and `within_span(c, span[d])`. Because `side_glass.bind_panes` previously
processed only `fm.GLASS` and `black_glass` / `black_glass_breakable` subsections, curved trim rims
(whose upper/lower faces fail `|nx| >= 0.5`) and trim extending past coarse-LOD `part_spans` split
across shared edges between swinging doors and chassis `38`, or dropped unanimously onto chassis on
coarse LODs while their glazing pane stayed on the door.

- **Xbox roster audit (722 cached FH1 + FM4 cars, LODs 1–5, host-free and legacy donor `266`):**
  - **80 / 722** cars contain non-glass trim subsections inside `_SIDE_SECTIONS`, totalling
    **`1,686`** packed-edge connected trim components across LODs 1–5 (`237` split components across
    `191` split subsections in host-free, `102` / `72` at LOD1; `186` split components across `162`
    split subsections on donor `266`, `61` / `46` at LOD1).
  - **Edge cases verified across all 80 cars:**
    - *Fixed cowl/quarter trim inside the door Z-box:* `fm4/MER_SLRStirlingMoss_10` (`lexanLF/RF`
      `chrome` cowl wind-deflector bezels touch chassis `38` glazing despite lying inside door
      `31`/`32` Z-bounds); `fh1/FER_California_09` (`glassLR/RR` `plastic2` quarter weatherstrips)
      and `fm4/POR_23_911GT3Cup_11` / `POR_54_911GT3Cup_11` (`lexanLR` `black` quarter ducts) sit
      disconnected inside the door Z-box but project along X strictly onto chassis `38` clear
      quarter glass.
    - *Clear glazing before stray opaque strips:* `fm4/MAZ_55_787B_91` `lexanLF/RF` `matte_colors`
      door window frames share edges with a 4/10-triangle roof-curved `black_glass` strip left on
      chassis `38` while projecting along X directly onto the door's `has_clear` assembly (`31`/`32`).
    - *Fasteners on edge-resolved bezels:* `fm4/MAZ_16_B09_09` / `10` `lexanLF/RF` `misc` bolts sit
      disconnected on top of edge-resolved `matte_colors` bezels (`31`/`32`), including ahead of the
      painted door skin's `hi.z`.
    - *Glass-less side sections and placeholder cubes:* `fh1/DOD_ViperSRT10ACRX_12` `glassLF` holds
      a driver window safety net (`body`/`grille2`) with no glazing (coarse LODs project onto
      finest-LOD trim); `fh1/LAM_ReventonRoadster_09` `glassLR/RR` dummy cubes sit on `x = 0` and
      unify on chassis `38`; `fm4/HOL_1_CommodoreVE_11` LOD2 `lexanLM` `liveryBadge` packs 11
      disconnected body-side stickers spanning chassis and doors (every connected sticker unifies on
      its own panel with `0` shared-edge tears).
    - *Zero-area degenerate triangles:* `fh1/FER_FXX_05` `lexanLR/RR` `badge` (2 tris/side) and
      `fh1/DOD_ViperSRT10ACRX_12` LOD1 `glassLF` `body` (1 tri) have `area == 0` and are skipped.
- **Rule (`side_glass._bind_side_trim`, called from `bind_panes` after glazing panes resolve):**
  1. Group non-glass trim triangles per side-window section by shared packed 4096-grid edge
     (`_trim_components`), skipping zero-area components.
  2. **Pass 1 (glazing-anchored):** Resolve each component against the already-resolved glazing in
     order: (a) unique owner across shared packed edges with `has_clear` glazing in the same section
     (rejecting legacy hinge-less swinging doors `pair in plan.swinging and pair not in boxes`),
     (b) X-projection (`_projected_owner`) onto `has_clear` glazing (current LOD, then finest LOD,
     accepting only `plan.chassis` or `boxes`), (c) unique shared-edge owner with `has_clear == False`
     opaque-only glazing in the same section, (d) X-projection onto opaque-only glazing.
  3. **Pass 2 (disconnected trim):** Project remaining components onto already-resolved trim in the
     same section, then onto finest-LOD resolved trim when `lod != finest` (same `chassis`/`boxes`
     guard). If still unresolved and split (`> 1` owner), resolve via `_owner` with the `#1323` /
     `#1329` / `#1330` hinge-less door and overhanging-quarter-light guards. All rebindings go
     through `_bind`, preserving `box_votes`.
- **Full 722-car before/after replay (LODs 1–5; 0 errors):**
  - **Host-free (`722` cars):**
    - Pre-`#1364` (`9ee04f7d`): split nonzero-area trim components drop **`237 -> 0`** (LOD1:
      **`102 -> 0`**); split non-degenerate trim subsections drop **`188 -> 1`** (LOD1: **`71 -> 0`**;
      the sole remaining multi-owner subsection across all 722 cars × 5 LODs is
      `fm4/HOL_1_CommodoreVE_11` LOD2 `lexanLM` `liveryBadge`'s 11 disconnected stickers).
      **`53 / 722`** cars change (**`5,035`** trim triangles across LODs `{1: 41, 2: 40, 3: 21, 4: 16, 5: 8}`).
    - Post-`#1364` (`450649f3`, adding `fm4/LOT_Eleven_56` `lexanRM` `chrome_2` LOD1–4 `47` tris
      `38 -> 32`): split nonzero-area trim components drop **`241 -> 0`** (LOD1: **`103 -> 0`**);
      split non-degenerate trim subsections drop **`194 -> 1`** (LOD1: **`72 -> 0`**); **`55 / 722`**
      cars change (**`5,086`** trim triangles).
    - **`0`** clear/opaque glass diffs, **`0`** non-side-section diffs, **`0`** opposite-side bindings,
      **`0`** FH4 diffs (`bind_panes` runs only when `car.scene is None`).
  - **Legacy donor `266` (`722` cars):** split trim components drop **`186 -> 0`** (LOD1:
    **`61 -> 0`**); split non-degenerate trim subsections drop **`159 -> 1`** (LOD1: **`45 -> 0`**).
    **`39 / 722`** cars change (**`3,596`** trim triangles across LODs `{1: 26, 2: 36, 3: 18, 4: 19, 5: 14}`),
    **`0`** glass/other-section/opposite-side diffs.
  - **7 additional legacy donors (`80` trim cars, LODs 1–5):** split trim components drop to **`0`**
    on all 7 (`200`: `145 -> 0`, `281`: `199 -> 0`, `227`: `242 -> 0`, `239`: `189 -> 0`,
    `198`: `115 -> 0`, `231`: `164 -> 0`, `271`: `155 -> 0`), with `0` glass/other/opposite-side
    diffs and `0` promotions onto hinge-less doors.
- **Paired `--host-free` build + `render_compare diff` (`out/before` at `9ee04f7d`, `out/after`, `out/rc/side-trim-1379`):**
  7 cars (`MER_63_SauberC9_89@fm4`, `FER_365GTB4_68@fm4`, `SHE_Cobra427_65@fm4`,
  `MAZ_55_787B_91@fm4`, `FER_FXX_05@fh1`, plus controls `AUD_S4_00@fm4` and `NIS_370Z_10@fh1`)
  built with `--host-free --port "--vehicle-buffer --damage --no-forza-sound" --packages` pass
  `upvh lint` (`7/7 ok`). Both controls have byte-identical `.chnk`, `UPVH`, and `VO3D`; `VO3D` is
  byte-identical on all 7 cars and `UPVH` is byte-identical on 6/7 (`MER_63_SauberC9_89` door `32`
  box shifts `-1.34 mm` when `assign.box_votes` triggers `_restore_lid_boxes` at mask 4). Packed
  `MODL` part-0 shared-edge `s9` discontinuities on changed trim drop to **`0`** across every mask:
  - `MER_63_SauberC9_89`: ext m2 `160` tris (`38->32: 125, 38->31: 35`, split edges **`116 -> 0`**),
    full m4 `19` (`19 -> 0`), full m8 `19` (`19 -> 0`), full m16 `0` (`-8192 B` `.chnk`).
  - `FER_365GTB4_68`: ext m2 `110` tris (`38->31: 55, 38->32: 55`, **`86 -> 0`**), full m4 `57`
    (`45 -> 0`), full m8/m16 `0` (`0 B`).
  - `SHE_Cobra427_65`: ext m2 `26` tris (`8 -> 0`), full m4 `34` (`8 -> 0`), full m8 `30` (`8 -> 0`),
    full m16 `9` (`0 -> 0`, `-4096 B`).
  - `MAZ_55_787B_91`: ext m2 `138` tris (`38->31: 69, 38->32: 69`, **`22 -> 0`**), full m4 `19`
    (`8 -> 0`), full m8/m16 `0` (`-4096 B`).
  - `FER_FXX_05`: ext m2 `32` tris (`38->31: 16, 38->32: 16`, **`36 -> 0`**), full m4/m8/m16 `0` (`0 B`).
  - `render_compare diff` reports `5 changed (0 drawn differently, 5 alike), 2 unchanged`.

## Visible trims keep their trim

Confirmed-static and confirmed-runtime. Zone maps only tested geometry behind/below a cover or
bumper, misclassifying externally visible recessed panels (e.g. mid-engined `FER_355Challenge_95`
tail panel sitting below its `trunk` lip) into `bay`/`boot`/`front`/`rear` and stretching
engine-bay textures over them.

**Fix (`damage.split_exposed`, `_seen_zone_triangles`):**
1. After zone voting, zone triangles (not `inner` undersides) first run through
   `trim_art.seen_from_outside` (orthographic depth buffers of non-glass geometry at 2 cm pixels
   from 8 level, 8 at 35°, and 1 top-down view).
2. `seen_from_outside`'s 2 cm depth buffer and 3×3 hole fill alias fine slatted grilles (e.g.
   `FM4:FER_512TR_91`'s 9.3 mm horizontal rear slats with 19.3 mm gaps) into solid walls, leaving
   externally visible grille backings (`body/frame` at `z = 2.087`, normal `(0, 0, +1)` facing
   straight rear under `trunk`'s overhang) tagged as `bay-z` (`_RADIATOR`), and zone maps also
   assigned unoccluded trims behind fixed grilles or bumpers to `bay`/`boot`. Remaining
   non-downward (`not -y`) zone triangles therefore run through exact front-facing ray-triangle
   occlusion (`_ray_panel_visibility`: 7 interior barycentric probes per triangle across 33
   upper-hemisphere directions — 8 azimuths at 0°/18°/35°/65° plus top-down — against all
   non-glass/non-skip LOD triangles tagged with their covering panel). A triangle stays in its
   zone only when the zone's removable panel actually occludes it (`best_panel_dot > 0`) and no
   unobstructed intact view sees it more face-on (`best_miss_dot <= best_panel_dot`); if another
   removable panel occludes it and covers it in `zone_maps` (e.g. behind-bumper structure under an
   overhanging hood/trunk), it reassigns to that bumper zone, otherwise it returns to Forza trim.
3. `ZONE_SKIP` (`bumper*`, `exhaust*`, `numplate*`, `numberplate*`) now applies to `bay` as well
   as `boot`/`rear`/`front`: removable bumpers, bumper frames, exhausts and plates are not
   chassis engine-bay structure (previously `bumperFa/frame` on `BMW_M5_12`, `bumperRa/frame` on
   `FER_F40_87`, `bumperRa/matte_colors` on `FER_F50_95`, and `exhaust*` on `FER_355Challenge_95`
   and `FER_512TR_91` took `bay` tags).

**Roster survey (723 cached cars, disc + FM4 DLC, LOD 1; 0 errors):**
- Initial depth-buffer pass (573 disc cars): returned 577,066 triangles to trim (median
  3.7 m²/car, 34% of zone area).
- Exact ray-visibility + panel-occlusion + `ZONE_SKIP` pass (723 cars, before vs after `5584252d`):
  - 718 / 723 cars changed in at least one exposed zone (`644,343 -> 309,983` total exposed-zone
    triangles).
  - 675 / 723 cars return non-`-y` body/trim triangles to Forza trim (`97,736` tris / `2,100.2 m²`
    -> `76,019` tris / `1,940.8 m²`: `21,717` triangles / `159.4 m²` restored to trim while
    preserving `92.4%` of genuine cavity area; controls `BMW_M5_12` `4.19 -> 4.05 m²`,
    `NIS_SkylineGTRVspec_95` `4.25 -> 4.25 m²`, `NIS_SkylineGTRVSpecII_02` `4.57 -> 4.51 m²`).
  - 557 / 723 cars drop `bumper*`/`exhaust*`/`numplate*` from `bay` (`105,697 -> 0` triangles).
  - Per-zone totals: `bay 453,769 -> 171,695`, `boot 131,072 -> 67,692`, `rear 42,619 -> 44,209`,
    `front 16,883 -> 26,387` (behind-bumper structure reassigned out of `bay`/`boot`).
- **Confirmed-runtime (VM):** paired runs `vm1-20261219-170313` (before, `5584252d`) and
  `vm1-20261219-170602` (after) with `-Damage -DamagePanels -Views front` on `FER_512TR_91`,
  `CAD_Eldorado_59`, `FER_F50_95`, and `BMW_M5_12`. The diagonal grey triangles behind
  `FER_512TR_91`'s rear slats, the bright backing behind `CAD_Eldorado_59`'s rear grille, and
  `FER_F50_95`'s grey taillight surround backing disappear intact, while `CAD_Eldorado_59`'s
  detached hood bay / open boot tub, `BMW_M5_12`'s open boot, and `FER_512TR_91`'s detached
  rear-bumper beam remain intact and properly textured.

## Mirrors that hang beside the car (#187, #193, #269)

Confirmed-static and confirmed-runtime. Vanilla hangs 253/277 mirror records (roles 40/41) under
the door record; Forza mirrors frequently mount on the A-pillar sail or a held door, so the host
door swinging ajar carried the mirror off into mid-air (Devon GTX, Lancer Evo X, DBR9 under
bonnet).

**Fix (`DamagePlan._remount_mirrors`, `DamagePlan.plan_mirrors`, `move_subtree`, `move_subtrees_renumber`, `_blockers`, `_move_in_turn`):**
- Find the panel with the most mirror vertices within `MOUNT_TOUCH = 2 cm` (else nearest within
  `MOUNT_REACH = 6 cm`) and target the record whose transform slot draws it (`bound`).
- Move the mirror record and its marker (role 73/74) under that record (or under chassis if slot
  ordering forbids the target). Every vanilla hierarchy orders part transform slots (`+0x34`),
  panel-data indices (`+0x2A`), rigid bodies (`+0x1E`), and mirrors (`+0x27`) monotonically in
  record preorder (confirmed across all 150 vanilla UPVHs); violating part slot/index order
  crashes `forceOpenPanels`.
- **UPVH tree fields (`_tree_fields`, `upvh.md`, #201):** `move_subtree` recomputes three
  engine-checked fields (stale values crash `forceOpenPanels`/`fullVisualDamage` or drop child
  transforms):
  - `+0x0C` bit 0: record has a part child (all 10,959 vanilla records);
  - `+0x18` (and `+0x16` on non-final leaves): count of hinged records among self + ancestors whose
    subtree ends here (transform stack pop count; 10,956/10,959 vanilla records; 3 exceptions are
    headlights on hosts 210/217). Verified by `damage check`.
- **Door-glass blockers (#193):** On 8 hosts (129, 133, 146, 172, 175, 241, 258, 278; 22 roster
  cars), an unused role-8 door-glass record follows the mirror inside the door subtree.
  `_blockers`/`_move_in_turn` moves non-mirror, non-drawn sibling part subtrees after the mirror
  to the chassis first (last-to-first), then moves the mirror in order.
- **Cross-record renumbering (#269):** When Pass 1 (`_remount`) still leaves a mirror blocked
  (`kept: host parent`), `DamagePlan.plan_mirrors` runs right after `DamagePlan` / `bind_panels`
  (before `generated_lights`, `full_lod`, `exterior`, `interior_glass_skin`, `exhaust`, and
  `calipers.add_parts`), calling `move_subtrees_renumber` via `upvh_writer.Tree`. It inserts each
  blocked mirror subtree at the child position that minimizes crossed records (never splitting
  shared-`model` siblings), renumbers part `slot` (`+0x34`) and `model` (`+0x2A`) in strict
  preorder, reindexes `bodies` and `mirrors` (plus any carried `lights`/`attachments`) into strict
  preorder while preserving `hinges`/`markers`/`seats`/`lod_links`/`wheels` table indices, keeps
  PDL collision models in reverse record order, rebinds donor fields (`panel_binding.rebind_fields`),
  and updates pre-`DamagePlan` bindings (`_remap_panel_bindings`: brake calipers, steering wheel,
  section skins, active-aero bindings). When Pass 1 leaves no blocked mirrors, `plan_mirrors` is a
  no-op.

**Roster survey (723 cached FH1/FM4 cars including DLC, 0 errors):**
- Before `#269`: 238 cars with mirror moves/kept (433 Pass 1 moved mirrors), **3 kept mirrors on
  2 cars** (`BMW_15_LMR_99` host 232: `8,12 mirror -x` mounted on `0,0 chassis`; `RAD_SR8LM_10`
  host 248: `5,9 mirror -x` and `8,12 mirror +x` mounted on `14,19 front bumper`).
- After `#269`: **0 kept mirrors** across all 723 cars. Only those 2 cars change:
  - `BMW_15_LMR_99`: `-x` mirror moves `bonnet -> chassis`, renumbering 2 records (`8,12 -> 9,13`,
    `+x` mirror `9,13 -> 8,12`).
  - `RAD_SR8LM_10`: both mirrors move `front structure -> front bumper`, renumbering 11 records
    (`5,9 -> 13,18`, `8,12 -> 14,19`; front hubs `12,17 -> 10,15` and `13,18 -> 11,16`).
- **Confirmed-runtime (VM):** Paired runs `vm2-20261221-075801` (before) and `vm2-20261221-080148`
  (after) with `-Damage -DamagePanels -Views front,left,right,wheels,wheels+mph60` on
  `BMW_15_LMR_99`, `RAD_SR8LM_10`, and control `AST_DB9_05`. Zero crashes in `fullVisualDamage`,
  `forceOpenPanels`, and `removeAllPanels`; `BMW_15_LMR_99`'s `-x` mirror stays on the chassis
  when the bonnet and `+x` mirror detach; `RAD_SR8LM_10`'s both mirrors detach cleanly with the
  front bumper instead of floating in mid-air, and its front wheels and brake calipers on the
  renumbered hubs spin normally at 60 mph. Earlier `#187`/`#193` remounts confirmed in game across
  Devon GTX, Evo X, Civic, DBR9, DB9, Z4, 2-Eleven, Elise, Cougar.

## Collision hull (#210)

Confirmed-static and confirmed-runtime. The root PDL (5 boxes: bounding box flags 0 + lower body,
cabin, two deck slopes) previously stayed at host dimensions, causing long/short ports to collide
up to 1.5–2.65 m inside or outside their body (e.g. T440 on C5500, MC12 on Zonda).

**Rule (`DamageOptions.hull`, on by default; `--damage panels` disables):**
- Maps each root primitive centre and extents from host to Forza `trimmed_box` (`HULL_TRIM = 0.2%`
  per axis end, filtering stray roof vertices like Spark's 8 vertices +0.4 m above roof and 23
  race cars' 0.25–0.47 m outliers) and maps the chassis body/box like other panels.
- `_floor_collision` clamps any primitive corner falling below the host hull's bottom back up to
  the host bottom along its most vertical axis (preventing race cars like R8 LMS / Furai from
  dropping to 5.1–6.7 cm ground clearance below vanilla's 8.2 cm minimum; raises 214 roster cars
  by 2.6 cm median, up to 13.4 cm, giving >= 9.5 cm clearance, median 20 cm).

**In-game contact test (`ramtest.lua`, car-to-car contacts at 4 m/s, measured (predicted) m):**

| Car (host) | Front: host hull | Front: final | Rear: host hull | Rear: final |
| --- | --- | --- | --- | --- |
| MC12 (232) | 3.114 (3.171) | 3.472 (3.531) | 3.228 (3.234) | 3.623 (3.651) |
| Elan Sprint (129) | 2.713 (2.773) | 2.279 (2.337) | 2.868 (2.905) | 2.425 (2.462) |
| Spark (249) | 2.305 (2.366) | 2.675 (2.737) | 2.290 (2.333) | 2.441 (2.454) |
| T440 (197) | 5.362 (5.368) | 6.630 (6.649) | 5.484 (5.494) | 6.628 (6.691) |
| R10 (232) | 3.113 (3.171) | 3.126 (3.183) | 3.193 (3.234) | 3.286 (3.320) |

Contacts register 1–6 cm short of prediction across all cars/hulls, confirming root PDL drives
car-to-car contacts. Rest height (<= 0.2 mm), 0–60/braking handling, and 100 mph kerb crossing
(Furai) are unaffected; `gameVehicle.height` follows hull top. Roster (573 cars): body protrusion
> 0.25 m past hull drops from 73 front / 103 rear cars to 3 / 0.

### The other readers of glass names (issue #439, updated 2026-12-16)

`glass_name` moved to `forza_materials` (`damage.host` re-exports it). It is now
also used by the bonnet camera (`vehicle_cameras.forza_windscreen`), the glass
crack slots (`glass.slot_for`: the lookup goes through it, and groups keep the
section's own name), the lamp-cover check (`dsf_materials.lamp_cover`,
`WINDOW_SECTIONS`), the head lamp sections (`lights.HEAD_SECTION`), the
side-glass door count (`host_select._carbin_doors_from_car`) and render_compare's
window and lamp regions (`forza_render`).

Full-roster audit on master `d99e5b4d` (721 cached cars: 573 disc + 148 FM4 DLC;
**121 cars** have a `lexan*` section — 90 disc + 31 DLC):

| | Before | After |
| --- | --- | --- |
| Bonnet camera kept from the host (121 lexan cars; 90 disc) | 106 (82 disc) | 21 (17 disc) |
| Interior glass window groups (cockpit LOD 0, post-#608, host placement) | 925 | 448, on 106 cars (isolated `donors.fresh(None)` geometry survey: 481 -> 335 donor-matched) |
| Exterior glass triangles on another slot or UV (LOD 1, host placement) | | 23,442 of 70,566, on 103 cars |
| Lamps (function, side, triangles) | | unchanged on all 121 |
| Host pick from side-glass door count (`_carbin_doors_from_car`) | | 56 raw door hints changed (`None -> 2`); 1 effective host change (`HYU_VelosterRMR_11` DLC: host 127 -> 274; 0 of 90 disc) |

- **Bonnet camera:** 86 cars (65 disc + 21 DLC) now place it on their own
  windscreen (production host placement: median 0.174 m all / 0.197 m disc from
  the host's spot; max 0.988 m on disc for `TOY_3_GT1_99`, and 1.427 m on DLC
  `LOT_Eleven_56` whose asymmetric single-side aero screen touches `x = 0` at
  the rear edge, #714). Two cars trip
  `bonnet_position`'s blocked-ray guard (`above` within 2 m or `ahead` within
  1.5 m) and keep the host's camera (`kept: blocked`): `FOR_19_FGFalcon_11`
  (disc: `lexanF` holds all its glazing, hitting `above` 0.12 m and `ahead`
  0.21 m) and `AUD_3_R18TDI_11` (DLC `glassF` car with `lexanLHL`/`RHL`, hitting
  `body` `ahead` 0.29 m; the only `glassF` car of 614 across disc+DLC, 0 of 482
  disc). Of the 19 other lexan cars staying on the host's camera, 15 are open
  prototypes or small deflectors without a centre-line windscreen (12 disc +
  3 DLC: `AUD_2_R15_11`, `POR_16_RSSpyder_08`, `POR_7_RSSpyder_08`) and 4 are
  the GT-R GT500s whose `lexanF` has a 2 cm gap on `x = 0` (#450).
- **Lamp-cover and head-lamp checks:** no lexan window section holds
  `lights_glass`, and lexan head lamp covers hold no reflectors, so no car gains
  or loses a lamp.
- **Confirmed-runtime (VM):** paired runs `vm1-20261216-235616` (before) and
  `vm1-20261217-000114` (after) on `TOY_3_GT1_99`, `JOS_JT1_10`, `KOE_CCGT_08`,
  `HOL_88_CommodoreVE_11`, and `FOR_19_FGFalcon_11`. GT-One, JT1, CCGT, and
  Commodore VE #88 bonnet views move out of the roof/cabin/wiper onto clear
  forward views; FG Falcon #19 keeps host 189's camera unchanged; damaged lexan
  windscreens crack/shatter as one pane (removing the CCGT's floating mid-glass
  cockpit shards).

## Risks and open questions

1. **Panel-part assumptions:** Crush, swing, `removeAllPanels`, decals, and seams run clean in
   game, but untested edge cases in detached panel rendering could still exist.
2. **Rigid-panel compromises:** Non-part doors/wings stay on chassis slot 0 with pinned paint
   seams (median rigid crush -28%, max -59%), and their door cards stay on chassis (deep door
   dents can push skin into the card). Unpinned under-bonnet trim seams (wing/front structure)
   can still open under uneven damage like vanilla.
3. **Host-proportioned crush:** Crush fields map by bounding box, so cars with very different nose
   or tail proportions crush in host proportions.
4. **Interior outer shell:** Still uses `s12 = position` and chassis panels (`cockpit.md`).
5. **Detaching lamp panels:** Some shared light entries still use donor parents
   (`mixed-lights.md`, #146). The mesh assignment below is separate.
6. **Hull profile:** Mapped hull keeps the host's 5-box silhouette (e.g. cab-over truck on a
   bonneted host); wall impacts and hill crests untested.
7. **Coarse Forza under-structure:** Trims outside cover/bumper zones (or cars without
   `hood*`/`trunk*`/`bumper*`) keep `TRIM_UV`; single vertical Forza boot walls catch less sun
   than vanilla horizontal boot floors.
8. **Blocked mirror remounts (#269, resolved):** Resolved by `DamagePlan.plan_mirrors` /
   `move_subtrees_renumber` (`3 -> 0` kept mirrors across all 723 cached cars; see "Mirrors that
   hang beside the car").

## Mixed lamp sections (#842)

**Confirmed static.** On FH1 some sections hold both ends of the car.
For example the Express has 34 front and 24 rear faces in one LOD 5
`glassLHL` reverse draw. Its tail lenses at z = -2.614 m used to follow
the headlight records on the front structure. All 596 vanilla lights
directly under roles 50/51 have positive z.

Survey all 721 bodies at each positive source LOD. For each triangle
take the three DSF z coordinates (placement dz minus carbin z).
Select a headlamp cover containing a tail emitter at any level, or a
taillight housing containing a head emitter and its matching cover.
Use the emitter technique table in `lights.py`. This also identifies the
assembly on levels where the emitter is absent. The PT Cruiser loses
the tail technique on coarse glass. A reflector alone, as on the 1982
911 Turbo, gives no evidence for moving an assembly.

* On 4 cars, 2,540 triangles in headlamp covers are wholly behind the
  origin. These take the rear glass vote. Across all other headlamp
  sections, the only wholly rear faces have placeholder, body or black
  materials near the origin, including the SX4's coarse black geometry.
* On 18 cars, including those four, 34,061 triangles in tail assemblies
  are wholly forward. Use the normal left/right headlamp split for
  them. Vote only the remaining faces with their rear counterparts,
  using chassis when no host surface is in reach. Keep a face that
  touches or spans z = 0 on its authored end (24 Kenworth marker faces).
  Counts include all five source levels and are not per-frame costs.
* The remaining rear majority can differ by LOD. Focus ZX4, Taurus SHO
  and Beetle use mixed light plans after separating the two ends. The
  F350's mirror markers, Kenworth cab lights and tour bus side lamps
  still need a more specific mounting surface (#847). For instance the
  centre cab marker straddles both headlamp slots but retains a single
  chassis light entry. A complete split of the physical faces does not
  establish an independent light switch for each.

**Stock collision geometry.** Read the body centre as above and the
bounding radius from +8 of its PDL model. On 287 of 288 headlamp
records the whole bounding sphere is forward of the origin. The
remaining stock body (host 128, role 51) has centre z = 0.069 m, radius
2.015 m and a single box extending 1.949 m each way along z. Its visible
lens spans only 1.674 to 2.023 m. Applying the lens transform to this
body extrapolates past the opposite end of the lens. On the Prius the
new centre would be -0.745 m. Keep the unmodified body, inertia and
collision model when the headlight volume reaches behind the origin.
This also avoids extrapolating the same stock volume on 22 other ports.

**Confirmed runtime.** In the rear-only test at 1600 by 900
(`vm1-20261220-222257`, `vm1-20261220-222901`), compare running lamps
in 02b to the same state after a front hit in 03b. On the Express,
Durango and PT Cruiser the rear lenses pulled away from the body before
the split and stayed seated afterwards. Paint varies by spawn. The
second bus view cropped the lower pair. The paired frames check
displacement separately from the light-object tests in `mixed-lights.md`.

## Host-free front crumple scaling and decal UV1 seam splitting (#1316, #1317)

**Confirmed-static** across all 150 vanilla vehicles in
`out/vanilla/Install/dngvehicles.sp`, strict held-out LOO validation on all 146
non-266 crushable vanilla vehicles (`mesh_fields.run_loo()`), 722 cached Xbox
FH1+FM4 cars, and paired host-free FH4/Xbox package builds.

### 1. Front crumple scaling and under-hood engine-bay crush (#1316)

Measuring per-car OLS crush amplitudes across all 147 crushable vanilla vehicles
(140 with bonnets `role 4`, 139 with front bumpers `role 35`, 147 with front
structure `role 37`, 110 with front wings `33/34`) shows that total vehicle
length `L` and height `H` are **negatively** correlated with front crush
amplitudes because tall vans, buses, and trucks have large `L`/`H` and short
bonnets (`bL`), whereas panel length and front crumple depth
(`front_depth = hi.z - bonnet.lo.z`) predict front crush directly:

| Term | Old basis (`L` / `H`) | New basis (panel / `front_depth`) |
| --- | --- | --- |
| Bonnet `dy` (`role 4`, `N=140`) | `H`: `r = -0.268`, RMSE `143.5 mm` (`bL < 1.1 m`: `157.9 mm`, bias `+84.6 mm`) | `bL`: `r = +0.366`, RMSE **`90.8 mm`** (`bL < 1.1 m`: **`64.4 mm`**, bias `-24.5 mm`) |
| Bonnet `dz` (`role 4`, `N=140`) | `L`: `r = -0.102`, RMSE `194.9 mm` (`bL < 1.1 m`: `226.2 mm`, bias `+138.9 mm`) | `bL`: `r = +0.601`, RMSE **`125.1 mm`** (`bL < 1.1 m`: **`83.6 mm`**, bias **`+4.1 mm`**) |
| Front wings `dz` (`33/34`, `N=110`) | `L`: `r = +0.284`, RMSE `154.4 mm` | `wL`: `r = +0.699`, RMSE **`125.1 mm`** |
| Front bumper `dz` (`35`, `N=132` w/ bonnet) | `L`: `r = -0.153`, RMSE `160.2 mm` (`bL < 1.0 m`: `115.9 mm`, bias `+85.2 mm`) | `front_depth`: `r = +0.535`, RMSE **`107.2 mm`** (`bL < 1.0 m`: **`51.2 mm`**, bias **`+8.1 mm`**) |
| Front structure `dz` (`37`, `N=138` w/ bonnet) | `L`: `r = -0.211`, RMSE `197.9 mm` (`bL < 1.0 m`: `158.3 mm`, bias `+121.6 mm`) | `front_depth`: `r = +0.522`, RMSE **`136.1 mm`** (`bL < 1.0 m`: **`65.7 mm`**, bias `+21.6 mm`) |

On vanilla short-hood vans and cab-overs (`sid=200 GMC_Vandura_1983` `bL=0.47 m`,
`dz=-0.039 m`, bumper `-0.050 m`; `sid=249 Aston_Martin_Cygnet_2010` `bL=0.60 m`,
`dz=-0.078 m`, bumper `-0.097 m`; `sid=259 VW_Camper_1965` `bL=0.10 m`, bumper
`-0.006 m`; `sid=167 City_Transit_Bus_2010` `bL=0.02 m`, bumper `-0.066 m`;
`sid=201 Tour_Bus_2003` `bL=0`, bumper `-0.124 m`), front deformation scales
strictly with available crumple depth ahead of the cabin.

**Under-hood `role 38` engine bay:** In vanilla DSF, front inner structure
(radiator, core support, inner wings) sits on `role 37` (`146/147` cars; median
`dz / front_depth` along bonnet-local `zf = (z - bonnet.lo.z) / front_depth` is
`-0.007, -0.047, -0.111, -0.179, -0.228` across `zf` quintiles, uniform in `y`
below bonnet height and `0.000` above `pn.y = 0.35`). Only `40/140` vanilla cars
place `>= 5` `role 38` vertices inside the front 75% of the bonnet, almost all
near the firewall (`zf = 0.25..0.35`, `dz = 0`), while the two vanilla cars
putting nose/front-bay geometry on `role 38` (`sid=299 Nissan_370Z`, `270` verts
`zf=[0.77, 1.12]`, `med_dz = -0.214 m`; `sid=208 Jeep_Wrangler_1988`, `40` verts
`zf=[0.59, 1.19]`, `med_dz = -0.195 m`) crush `role 38` identically to `role 37`.
Previously, fitting `chassis_front_z` on vanilla `role 38` alone yielded
`-0.00301` (`-7 mm` on `fh4/GMC_Vandura_83`'s `28,121` Forzavista engine-bay
vertices and `-2 mm` on `fh4/TAL_SunbeamLotus_79`'s `41,849` engine-bay
vertices), causing the rigid engine bay to poke ~30 cm past the crushed grille.

**Derived rule (`src/dsfforza/convert/damage/mesh_fields.py`, `plan.py`):**
- `plan.py` exposes `host_free_layout.windscreen[0]` as `panel_boxes[8]`
  (`GLASS_ROLE`). `_front_crumple_zone()` clamps every front crumple zone
  strictly ahead of `cabin_z = max(mid_z, windscreen.hi.z)` (across 139
  normal bonnett-ed vanilla cars, `windscreen.hi.z` sits median `+0.130 m`
  forward of `bonnet.lo.z` because rear cowl ears along the A-pillars stay
  rigid):
  - Rear-mounted `role 4` engine lids (`bonnet.hi.z <= cabin_z + 1e-3`, e.g.
    vanilla `sid=259 VW_Camper_1965`) are rejected for front crush (predicted
    bumper crush `-864 -> -65.8 mm`, vs `-6 mm` measured).
  - Extended/clamshell bonnet boxes (`POR_997GT3RS_07`, `ACU_66_ARX02a_09`,
    `POR_550ASpyder_56`) clamp at `z_eff_min = max(bonnet.lo.z, cabin_z)`,
    bounding both `front_depth` and `bonnet_len` strictly ahead of the rigid
    windscreen (`0.0 mm` theoretical / `<= 0.98 mm` packed float16 ULP
    body-vs-windscreen separation).
  - Bonnet-less cab-overs use `max(windscreen.hi.z, door.hi.z)` whenever a
    front windscreen exists (`windscreen.hi.z > mid_z`), preventing mid-body
    passenger doors on buses (`BUS_TOUR_12`) from inflating `front_depth`;
    otherwise `door.hi.z` (if `> mid_z`) or the 140-car vanilla fleet medians
    (`_VANILLA_FRONT_DEPTH_FRAC = 0.3131`, `_VANILLA_BONNET_Y_REL = 0.653`).
- `bonnet_y` and `bonnet_z` scale with `bonnet_len = z_max - z_eff_min`;
  `wing_z` scales with `wing_len`; `front_z` (`35, 50, 51, 14`) scales with
  `front_depth`; and `front_struct_z` governs **both** `role 37` and front-zone
  `role 38` with
  `front_depth * clip((z - z_fmin) / front_depth, 0, 1)^1.5 * clip((hi.y - y) / (hi.y - y_fmax), 0, 1)`
  (reusing the existing `1.5` longitudinal crumple exponent from
  `_BONNET_Z_EXP` / `_WING_Z_EXP` / `_CHASSIS_Z_EXP`, `research/host-free-mesh.md`
  Part B.4, and removing the near-zero `chassis_front_z` term). Across all 146
  non-266 strict LOO folds, all 10 `CrushParams` coefficients stay within
  **`<= 1.81%`** of the full-fleet fit (`boot_z` `1.81%`, `wing_x` `1.79%`,
  max min-to-max fold spread `3.58%` on `wing_x`).
- **Strict held-out validation (`uv run python -m dsfforza.convert.damage.mesh_fields`):**
  - 146 non-266 crushable vanilla cars (strict LOO): **`85.8 / 95.7 mm`**
    median/mean 3D RMSE (improved from `90.1 / 114.4 mm`, `-18.7 mm` mean; vs
    `114.7 / 142.4 mm` Desanne `266` role-NN, `-25.2%` median / `-32.8%` mean,
    beats `266` on `111 / 146` cars).
  - Strict LMFO: **`85.9 / 95.7 mm`** (146 cars) | **`78.5 / 89.8 mm`** (48 pairs).
  - 48 vanilla/Forza pairs: strict LOO **`78.5 / 89.8 mm`** (beats `266` on
    `37 / 48` pairs), strict family-disjoint holdout **`79.3 / 90.3 mm`**
    (48-pair per-role LOO: `role 4` `93.5 mm`, `role 35` `112.6 mm`, `role 37`
    `74.0 mm`, `role 38` `38.8 mm`, `33/34` `80.8 mm`).

### 2. Per-triangle UV1 chart classification and seam splitting (#1317)

Across all 150 vanilla vehicles (`kind 0` mask 4), only **`644 / 177,150`
(`0.364%`)** all-`role 38` non-lit triangles (`s9.byte2 == 0` with in-unit
`UV1` in `[-0.01, 1.01]`; **`674 / 177,302` (`0.380%`)** without the unit-range
filter) have `UV1` span `> 0.20` (`0 / 1,405` on
`sid=259 VW_Camper_1965`, `0 / 733` on `sid=201 Tour_Bus_2003`, `0 / 1,132` on
`sid=227 Nissan_370Z_2009`, `16 / 1,290` on `sid=200 GMC_Vandura_1983`). Vanilla
achieves this by duplicating vertices along every UV1 chart boundary
(`split_seam_pos`: `108` on `sid=200 GMC_Vandura_1983`, `88` on `sid=198
GMC_Savana_2005`, `62` on `sid=259 VW_Camper_1965`, `48` on `sid=266 Desanne`,
`42` on `sid=227 370Z`), with upper van side walls (`tileY95 = 0.607` on
`sid=200`) and door window frames (`60–68%` clean-corner share on `31/32/54/55`)
placed cleanly on `DECAL_CLEAN_UV1 = (0.9836, 0.0119)`.

Previously, `mesh_fields.synthesize_decal_uv1()` routed `role 38` vertices
per-vertex (`y_rel <= 0.65 & |nx| > 0.4`) without splitting triangles across
chart boundaries, and `finish.py` skipped seam splitting in host-free mode. On
`fh4/GMC_Vandura_83`, large flat side-wall quads spanning `y_rel = 0.59..0.88`
(e.g. `tri 675`, `0.775 m²`) stretched linearly from `(0.584, 0.826)` to
`(0.983, 0.012)` — dragging `1,153 / 23,746` (`4.86%`, `12.07 m² = 23.4%` of
painted area) straight across `v = 0.12..0.40` where `001251560b05e528` has
`B = 255, G = 18..49` (solid scorch/burn) and producing sharp red/black cutouts.

**Derived rule (`mesh_fields.synthesize_decal_uv1_triangles`, `plan_uv.py`, `finish.py`):**
- Classify each 32-byte triangle as a whole face into one disjoint chart using
  its geometric outward face normal `(p1 - p0) x (p2 - p0)` (positive dot with
  stored outward normals on `22,255 / 22,258` paint tris on `GMC_Vandura_83`,
  median `+0.990`), centroid `y_rel`, `roles`, `is_plate`, and `is_lit_lamp`:
  - `role 38` with centroid `y_rel <= WAIST_Y_REL`: `CHART_CHASSIS_LEFT`
    (`fn.x > 0.4`) or `CHART_CHASSIS_RIGHT` (`fn.x < -0.4`), else `CHART_CLEAN`.
  - Door roles (`31, 32, 54, 55, 52, 53`) with centroid `y_rel > WAIST_Y_REL`:
    `CHART_CLEAN` (matching vanilla's clean upper window frames).
  - Lit lamps: only triangles with all 3 vertices `eligible_lit` enter
    `CHART_LIT_BASE + q`, preserving `0` non-lit shatter-tile leaks (#916).
- Duplicate vertices shared across multiple charts in `builder.buffers[32]`
  after `_write_normal_deltas` (preserving identical smooth normals across UV1
  seams and guarding `new - sub.base_vertex <= 0xFFFF`).

### 3. Roster survey & paired verification

- **1,505-car full-roster front-crush audit (`722` Xbox FH1+FM4 + `783` FH4,
  evaluated via `mesh_fields.synthesize_crush`):**
  - Front-crush body-vs-windscreen `s12.z` separation at windscreen vertices:
    **`0.000 mm` on all `1,505 / 1,505` cars** (`0` windscreen tears, `0`
    cabin crushes; `722 / 722` Xbox cars have `0.000 mm` total `ws_gap`, and
    all `783` FH4 cars have `0.000 mm` front-crush `ws_gap` — the only non-zero
    `s12.z` on coarse-LOD FH4 glass meshes comes from `chassis_rear_z` on
    merged traffic/canopy `glassF|glassR` rear windows behind `mid_z`).
  - Max `front_depth / L`: **`46.0%`** on Xbox (`fm4/MER_SLRStirlingMoss_10`)
    and **`48.3%`** on FH4 (`CAT_R500_13`); max `bL / L`: **`42.7%`** on Xbox
    (`fm4/MER_SLRStirlingMoss_10`) and **`43.9%`** on FH4 (`JAG_CType_53`).
  - Xbox 722-car before-vs-after (LOD 1): bonnet over-crush (`|dz| / bL > 40%`)
    drops **`26 -> 0`** cars (max `82.1%` on `fm4/GMC_Vandura_83` -> `30.8%`
    cap by `|bonnet_z| = 0.30817`); `role 38` cross-chart UV1 jumps
    (`dv > 0.20`) across `10,532,957` triangles drop
    **`1,907,140 (18.106%) -> 0 (0.000%)`** (`722 / 722` cars improved; total
    `span > 0.20` `18.162% -> 0.066%`, remaining triangles are wide single-chart
    planar quads).
- **Packed mask-4 verification on reviewer repro cars (`out/repro_after/dngvehicles.sp`,
  `5/5` `upvh lint ok`) and rebuilt FH4 targets (`out/after_v2/packages/*.dsfcar`,
  `2/2` `dsfcar.validate` ok, bit-identical intact `picture.dds`):**

| Car | `bL` (m) | Bonnet `dy` (m) | Bonnet `dz` (m) | Bumper `dz` (m) | `role 38` front `dz` (m) | Front `ws_gap` (mm) | `role 38` `dv > 0.20` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `BUS_TOUR_12@FH1` (cab-over bus) | `0.00` | `+0.000` | `+0.000` | `-0.047` | `-0.007` | **`0.24`** (was `1,859`) | `0 / 2,030` |
| `POR_997GT3RS_07@FM4` (extended hood) | `3.24` (`1.19` eff) | **`+0.229`** (was `+0.503`) | `-0.368` | `-0.319` | `-0.382` | **`0.24`** (was `471`) | `0 / 2,704` |
| `ACU_66_ARX02a_09@FM4` (clamshell) | `2.86` (`1.67` eff) | `+0.319` | `-0.513` | `+0.000` | `-0.121` | **`0.98`** | `0 / 2,060` |
| `POR_550ASpyder_56@FM4` (clamshell) | `1.98` (`1.09` eff) | `+0.207` | `-0.337` | `+0.000` | `-0.407` | **`0.49`** | `0 / 2,357` |
| `GMC_Vandura_83@FM4` | `0.45` | `+0.064` | `-0.139` | `-0.116` | `-0.159` | **`0.00`** | `0 / 3,915` |
| `fh4/GMC_Vandura_83` | `0.45` | `+0.278 -> +0.085` | `-0.370 -> -0.137` | `-0.309 -> -0.112` | `-0.014 -> -0.142` | **`0.00`** | `973 -> 0 / 23,746` |
| `fh4/TAL_SunbeamLotus_79` | `1.15` | `+0.189 -> +0.220` | `-0.281 -> -0.354` | `-0.235 -> -0.277` | `-0.011 -> -0.405` | **`0.00`** | `146 -> 0 / 5,413` |

- **5-car paired Xbox `port_batch` + `render_compare diff` (`out/rc/host-free-crush-uv1`):**
  `GMC_Vandura_83` (`FM4`), `CHE_Express2500Cargo_05` (`FH1`), `AST_Cygnet_11`
  (`FM4`), `BUS_TOUR_12` (`FH1`), and `NIS_370Z_10` (`FH1`) all pass archive
  merge & `upvh lint` (`5/5 ok`), and `render_compare diff` reports **`5 changed
  (0 drawn differently, 5 alike)`** (`0.000` score delta across all 5 cars at
  rest: `0 -> 0`, `1.936 -> 1.936`, `0.825 -> 0.825`, `3.679 -> 3.679`,
  `2.119 -> 2.119`).

## Coarse-LOD `part_spans` inheritance and single-proved rear doors (#1389)

*December 2026, confirmed-static across all 1,481 cars (`759` stock FH4 + `722`
cached Xbox FH1/FM4) and paired `--host-free` FH4 package builds.*

### Cause

`DamagePlan.assignment` decides which swinging doors and front wings qualify as
Forza shut-line parts (`self.swinging`) once at the finest LOD (`lod == finest`),
where the un-decimated mesh preserves shut lines and intact connected
components. Previously, however, `part_spans` recomputed each `rem_swing`
panel's bounding span from the single largest index-connected component at the
**current** coarse LOD (`lod != finest`).

Auditing all `1,481` cars across LODs `1–5` showed **`0` hijacks at LOD 1**
(all `72` FH4 and `15` Xbox LOD 1 non-paint winners are genuinely unpainted
carbon/trim/flare wings or doors dropping `0` paint triangles), while coarse
LODs `2–5` suffered three systemic failure modes:

1. **Oversized non-paint backing quads hijacking split coarse-LOD wings (`20`
   FH4 cars, `245` Xbox cars):** On `fh4/HOL_CommodoreVK_85` (host-free), at
   LODs `2–4` each painted front wing (`body_fh4`, `0.48 m²` intact at LOD 1,
   `z = [0.812, 2.099]`) splits into multiple components (`0.242 + 0.120 +
   0.055 m²`), so two root-owned `dsf_trim_art` inner door-backing quads
   (`0.427 m²` each, `2` tris at `z = [0.178, 0.494]`, `0%` overlap with LOD 1)
   win `part_spans` for roles `33`/`34` and cause `part_trim` to drop all
   painted wing triangles to chassis `38` (`2/2` at L2/L3, `2/56` at L4). Same
   pattern on `fh4/FOR_FocusRS_09` L2 `r=34` (`0.915 m²` `dsf_trim_art` at
   `z = [-0.290, 0.928]` drops `127/127` wing paint tris), `fh4/TVR_TuscanS_01`
   L2–L3 `r=33/34` (`dsf_trim_art` drops `88/89` and `71/77` paint tris), and
   `fh4/FER_117_599FD_18` L5 `r=33` (`0.258 m²` `cockpit_badge` drops `27/27`).
2. **Coarse-LOD component fragmentation & centroid shrinkage (`226` FH4 cars,
   `691` Xbox cars):** In Xbox LOD 2 carbin meshes (and LODs 3–5), decimation
   splits doors/wings into 1-triangle or narrow components, collapsing
   `part_spans` to a point (`0.03–0.05 m²`) and causing `part_trim` to discard
   up to `95%` of the door/wing skin (`fm4/FER_612_04` L2: `-1,725` paint tris;
   `fm4/SUB_LegacyB4GT_05` L2: `-1,260`; `fm4/LAM_MiuraP400_67` L2: right door
   collapsed to `6/139` paint tris; `fh4/MER_Unimog_17` L2–L4 wings).
3. **Coarse-LOD wrong-panel hijacks & whole-side shut-line merges:** A leaked
   front-door component hijacked rear door `55` on `fh4/AUD_RS6_09` L3–L4
   (`z = [-0.079, 0.739]` vs LOD 1 `[-1.129, -0.086]`), and L4–L5 decimation
   merged doors/wings into full-side shells (`z = [-2.09, +1.93]` on
   `fh4/MER_190E_90` L5, `z = [-1.98, +0.87]` on `fh4/SUB_WRXSTi_11` L5,
   `z = [-1.29, +1.53]` on `fm4/TOY_YarisS_08` L5) that previously set their own
   oversized `part_spans` and escaped `part_trim`.

### Derived rule (`parts.py`, `plan.py`)

Zero fitted constants and zero per-car exceptions:

- **`parts.part_spans(items, parts, *, ref=None)`, `DamagePlan._resolve_part_spans`,
  and `assignment._assign_cache_{get,put}`:**
  Measure each `rem_swing` panel's physical bounding span once at `lod == finest`,
  keyed by `(_field_token(self.full_field), tuple(id(s) for s in sections))`,
  persist it alongside the `dmg_assign` entry in `_host_cache` (inheriting its
  `geo_sig` invalidation and syncing `_finest_spans` on cache hits), and copy it
  across the fixed-section subset shortcut. At every coarser LOD (`lod != finest`),
  every `rem_swing` panel present in `items` inherits its finest-LOD physical span
  (`ref[lab]`) instead of recomputing from a decimated coarse component.
- **`plan.py` majority side-glass overlap tie-break:** When a side-glass
  triangle lies within `PART_MARGIN` of two adjacent doors at the B-pillar
  (`len(inside) > 1`), prefer the section's own majority panel
  (`pair if pair in inside else inside[0]`), preventing rear-door span overlap
  from stealing `glassLF`/`glassRF` triangles (fixes `fh4/BMW_X5M_11` LOD 1
  `12 -> 0` glass cross-role edges and keeps `fh4/BMW_M5E39_03` L3–L4 at `0`).
- **`plan.py` single-proved door exemption:** Update `proved_doors` from
  `fh4_doors.DOOR_ROLES` to `fh4_doors.ALL_DOOR_ROLES` so single-proved rear
  doors (`54`/`55`) match `hierarchy_gen` (`#1388`) when an unproved UPVH
  partner fails `found` (`0` diffs on the stock 759-car FH4 roster, verified on
  `AUD_RS7_13` and synthetic unit tests).

### Roster replay (`842f4034` vs after, 1,481 cars, LODs 1–5)

`0` errors, `0` UPVH invariant failures, `0` `door_tears_m` increases, and `0`
`swinging_roles` changes across all `1,481` cars (`759` FH4 + `721` Xbox on
`ocean` + `fm4/LAM_MiuraP400_67` locally):

- **FH4 (`759` stock cars):** `493` changed (`L1: 1`, `L2: 324`, `L3: 342`,
  `L4: 325`, `L5: 301`), `266` completely unchanged across all LODs. Net
  swinging paint triangles recovered: **`+15,039`** (`L2: +6,174`, `L3: +4,287`,
  `L4: +3,023`, `L5: +1,555`). `HOL_CommodoreVK_85` wings `33`/`34` recover:
  L1 unchanged (`2,747 / 2,377`), L2 `2/2 -> 227/166` (paint `0/0 -> 122/114`),
  L3 `2/2 -> 166/108` (paint `0/0 -> 91/73`), L4 `2/56 -> 69/81` (paint
  `0/44 -> 55/60`), L5 unchanged (`15/15`), `0.0 m` tears throughout.
- **Xbox (`722` cached cars):** `712` changed (`L1: 0`, `L2: 704`, `L3: 562`,
  `L4: 589`, `L5: 357`), `10` unchanged across all LODs. Net swinging paint
  triangles recovered: **`+242,803`** (`L2: +237,890`, `L3: +3,186`,
  `L4: +3,258`, `L5: -1,531` from trimming full-side merged L5 shells back to
  chassis `38`). `0` LOD 1 changes and `0` packed side-glass cross-role edge
  increases.
- **Paired `--host-free` FH4 packages (`/tmp/fix1389/paired_{before,after}`,
  `6` cars):** All `12` `.dsfcar` packages pass `dsfcar.validate` (`0` errors)
  with `0` mixed-pair triangles across masks `2, 4, 8, 16`. Both controls
  (`ACU_NSX_16`, `AUD_R8Plus_13`) have byte-identical `.chnk`, `car.sp`,
  `UPVH`, and `VO3D`. `HOL_CommodoreVK_85` recovers full mask 4 (`33/34`:
  `2/2 -> 175/108`) and full mask 8 (`2/56 -> 75/81`) with matching detached
  parts; `TVR_TuscanS_01` recovers full mask 4 (`12/9 -> 93/94`), mask 8
  (`4/6 -> 8/14`), and mask 16 (`4/4 -> 9/24`); `AUD_RS6_09` cleans rear door
  `55` on full mask 4 (`52 -> 77`) and mask 8 (`48 -> 55`); `FOR_FocusRS_09`
  recovers masks 4/8/16 (`134/138 -> 137/140`, `99/93 -> 102/95`,
  `18/14 -> 22/18`). No in-game test.

## Host-free crush geometry, tyre clearance, seams, front structure, and role-38 UV1

*December 2026, confirmed-static across all 150 vanilla vehicles
(`out/vanilla/Install/dngvehicles.sp`), strict held-out LOO on all 146 non-266
crushable vanilla vehicles (`mesh_fields.run_loo()`), full-roster before/after
replay across all `757` 4-wheel stock FH4 cars and `721` cached Xbox FH1/FM4
cars, and paired `--host-free` FH4 package builds.*

### 1. Decodable wheel-cylinder geometric tyre-clearance clamp (`mesh_fields.py`, `plan.py`)

`plan.py` exposes the car's exact rigid tyre cylinders (`wheel_hubs` roles
`27..30` with `front_tyre` / `rear_tyre` `(radius, width)`) as cylinder AABBs
on `self._hf_panel_boxes`. In `mesh_fields._clamp_to_wheel_cylinders`, every
moving non-exempt vertex (`WHEEL_CLAMP_EXEMPT_ROLES = {188, 189, 190, 191, 155,
156, 27, 28, 29, 30}`) starting outside a tyre cylinder is clamped at the exact
first ray-cylinder entry fraction `t_enter in [0, 1]` along the shader morph
segment `p0 + f * (s12 - p0)` (`Vehicles_Functions.hlsl`). Stopping at
`t_enter` preserves `0.0 mm` distortion on intact geometry (`disp == 0` or
`p0` already inside a cylinder) and mathematically guarantees `0.0 mm` tyre
penetration at every shader `fDamage in [0, 1]` and under any `seams.py`
pinning scale `w in [0, 1]`.

- **Full-roster tyre penetration (signed cylinder depth `min(hw - |x - hx|, r - r_yz)`):**
  - **FH4 (`757` 4-wheel cars):** `683 / 757` (`>= 50 mm`, `707 >= 5 mm`, med
    `203.2 mm`, max `398.7 mm`) -> **`0 / 757`** (`0.000 mm` med, `0.000 mm` max).
  - **Xbox (`721` cars):** `693 / 721` (`>= 50 mm`, `711 >= 5 mm`, med
    `221.7 mm`, max `341.7 mm`) -> **`0 / 721`** (`0.000 mm` med, `0.000 mm` max).

### 2. LOO-validated `s12` crush upgrades (authored domain, `mesh_fields.py`)

Three roster-wide basis upgrades fitted strictly by per-car median OLS
(`_sample_basis_slopes` / `fit_crush_params`, solving overlapping same-axis
supports via exact 2x2 OLS) and validated strictly held-out across all 146
non-266 crushable vanilla vehicles (`run_loo()`):

- **Bumper cheek `X`-tapering (`front_z`, `front_cheek_z`, `rear_z`,
  `rear_cheek_z`):** Vanilla `role 35` and `role 36` taper `|dz|` across
  `|x|/hw` quintiles `[1.005, 0.964, 0.864, 0.760, 0.606]` (front, med cheek/centre
  `0.628`) and `[1.015, 0.951, 0.801, 0.696, 0.492]` (rear, med `0.522`).
  Replacing uniform translation with `scale * (1 - xf^2)` (centre) +
  `scale * xf^2` (cheek), `xf = clip(|pn.x|, 0, 1)`, gives
  `front_z = -0.27472`, `front_cheek_z = -0.11394`, `rear_z = +0.03192`,
  `rear_cheek_z = +0.00092`.
- **Side-impact door inward denting (`door_x` on `31, 32, 54, 55, 52, 53`):**
  Vanilla doors dent inward in the lower skin belly (`+25.8..+30.2 mm` mean at
  mid-Z, 25–75% of lower door height) while keeping perimeter edges and window
  frames near `0`. Basis `-sx * W * sin^3(pi * zf) * sin^2(pi * yf)` below
  `WAIST_Y_REL = 0.65` vanishes identically with zero slope at hinge (`zf=1`),
  rear jamb (`zf=0`), sill (`yf=0`), and beltline/glass (`y >= y_waist`);
  `door_x = +0.01453` (`LOO = [+0.01449..+0.01457]`).
- **Kinematic lid-tilt `boot_y` projection (`cos_tilt = bl / hypot(bl, bh)`):**
  Scaling `boot_z` by `boot_len` degraded held-out LOO by `+4.06 mm`
  (`85.8 -> 89.9 mm`) because vertical tailgates (`bl = 0.06..0.15 m`) still
  crush forward in `+z` in vanilla (`+109..+329 mm`), so `boot_z` stays
  length-scaled (`0.02827`). Conversely, upward buckling `boot_y` correlates
  negatively with `H` (`r = -0.160`) and `bh` (`r = -0.269`); projecting
  `boot_y` by the hinged lid's horizontal slope cosine `bl / hypot(bl, bh)`
  strictly improves held-out LOO (`5 boot` `80.2 -> 77.4 mm` on 146,
  `71.4 -> 70.3 mm` on 48; `boot_y = +0.05695`) and eliminates vertical
  tailgate/van upward overshoot (`FOR_SVTRaptor_12` `85.0 -> 20.0 mm`,
  `FOR_TransitSSV_11` `96.3 -> 16.9 mm`, `ARM_GurkhaFF_14` `104.7 -> 32.0 mm`).

| Strict held-out metric (`mesh_fields.run_loo()`) | Baseline (`872a2f11`) | Upgraded `CrushParams` | Upgraded + Wheel Clamp |
| --- | ---: | ---: | ---: |
| 146 non-266 vanilla LOO med / mean | `85.8 / 95.7 mm` (`111/146` vs 266) | **`83.9 / 94.0 mm`** (`113/146` vs 266) | **`84.9 / 94.5 mm`** |
| 146 non-266 vanilla LMFO med / mean | `85.9 / 95.7 mm` | **`84.1 / 94.0 mm`** | — |
| 48 vanilla/Forza pairs LOO med / mean | `78.5 / 89.8 mm` (`37/48` vs 266) | **`75.6 / 87.8 mm`** (`37/48` vs 266) | **`76.5 / 88.5 mm`** |
| 48-pair family-disjoint holdout med / mean | `79.3 / 90.3 mm` | **`76.6 / 88.4 mm`** | — |
| `35` front bumper (146 / 48 med) | `117.1 / 112.6 mm` | **`107.0 / 98.0 mm`** | — |
| `36` rear bumper (146 / 48 med) | `109.2 / 109.4 mm` | **`99.6 / 95.3 mm`** | — |
| `5` boot (146 / 48 med) | `80.2 / 71.4 mm` | **`77.4 / 70.3 mm`** | — |
| `31/32/54/55` doors (146 / 48 med) | `14.1 / 13.4 mm` | **`13.3 / 12.7 mm`** | — |
| Non-lit `UV1` shatter-tile leaks | `0 / 749,540` | **`0 / 749,540`** | — |

### 3. Host-free `seams.py` border-motion table, `role 37` split, and `role 38/37` front/rear `UV1`

- **`seams.py` (`HOST_FREE_BORDER_MOTION`):** Measuring `_border_motion`
  (`SEAM_BORDER = 0.015`, `BODY` roles) across all 147 crushable vanilla
  vehicles in `out/vanilla/Install/dngvehicles.sp` (full mask 4; exterior mask
  2 agrees on every `FREE` vs `PIN` decision) yields exactly three moving rigid
  role pairs above `SEAM_STILL = 0.03 m`: `{33, 37}` (`0.1436 m`, `N=109`),
  `{34, 37}` (`0.1140 m`, `N=109`), and `{54, 55}` (`0.0766 m`, `N=7`); all
  other 19 measured rigid borders stay `<= 0.0290 m` (`PIN`). Returning
  `HOST_FREE_BORDER_MOTION` instead of `{}` in host-free mode keeps every body
  paint seam and still trim seam pinned while freeing under-bonnet
  wing/front-structure trim seams (`295 / 757` FH4 cars, `26,700` seams;
  `144 / 721` Xbox cars, `4,170` seams).
- **`plan_fields.py` (`_split_front_structure_tris`):** Across the 147 vanilla
  cars with `role 37`, `100.0%` (median and p25) of `role 37` vertices lie
  below bonnet top `y_fmax` and `89.4%` ahead of `_front_crumple_zone`'s
  `z_fmin`, giving `22.0%` mean (`16.7%` med) front-25% Z ownership on `role 37`
  vs `3.6%` mean (`0.1%` med) on `role 38`. Splitting `layout.panel_tris[38]`
  at `(cz >= z_fmin) & (cy <= y_fmax)` (preserving real per-triangle paint
  flags, without touching `hierarchy_gen.py`) moves FH4 front-25% Z ownership
  from `2.9% / 25.3%` (`37/38` mean) to **`24.8% / 3.2%`** (`18.8% / 0.1%` med)
  and Xbox from `0.7% / 32.2%` to **`18.1% / 14.9%`**.
- **`mesh_fields.py` (`role 38` & `role 37` front/rear `UV1`):** On vanilla
  shared paint (`PAINT_MATERIALS`), `40.2%` of low rear-facing `role 38`
  (`z_rel` p95 `0.064`) maps onto the rear bumper scratch tile (`36`) and
  `41.0%` of low front-facing `role 37` (`z_rel` p5 `0.947`) maps onto the
  front bumper scratch tile (`35`). Projecting low (`y_rel <= 0.65`,
  `|nx| <= 0.4`) front-end (`nz > 0.4`, `z_rel >= 0.70`) and rear-end
  (`nz < -0.4`, `z_rel <= 0.30`) `role 38/37` faces onto disjoint charts
  `CHART_CHASSIS_FRONT` (`DECAL_ROLE_TILES[35]`) and `CHART_CHASSIS_REAR`
  (`DECAL_ROLE_TILES[36]`, both `v <= 0.134 < 0.1963` shatter tile) raises low
  front/rear scratch coverage from `0 / 743` (`0.0%`) to **`743 / 743`**
  (`100.0%`) on FH4 and `0 / 714` to **`714 / 714`** on Xbox with **`0`**
  non-lit lamp-shatter tile leaks across all `1,478` cars.

### 4. Full-roster replay (`872a2f11` vs after, `757` FH4 + `721` Xbox, `0` errors)

| Metric | FH4 Before | FH4 After | Xbox Before | Xbox After |
| --- | ---: | ---: | ---: | ---: |
| Tyre poke `>= 50 mm` (cylinder depth) | `683 / 757` (med `203.2`, max `398.7 mm`) | **`0 / 757` (`0.0 mm` max)** | `693 / 721` (med `221.7`, max `341.7 mm`) | **`0 / 721` (`0.0 mm` max)** |
| Bumper `35` cheek tear (med / p90) | `203.2 / 314.1 mm` | **`121.2 / 212.0 mm`** (`-40.4%`) | `262.5 / 335.7 mm` | **`180.4 / 231.6 mm`** (`-31.3%`) |
| Door `31/32/54/55` max inward dent (med / p90) | `0.0 / 0.0 mm` | **`26.0 / 30.7 mm`** | `0.0 / 0.0 mm` | **`25.5 / 29.2 mm`** |
| Front-25% Z `role 37 / 38` mean | `2.9% / 25.3%` | **`24.8% / 3.2%`** | `0.7% / 32.2%` | **`18.1% / 14.9%`** |
| Cars with unpinned wing/front-struct trim seams | `0 / 757` | **`295 / 757`** (`26,700` seams) | `0 / 721` | **`144 / 721`** (`4,170` seams) |
| `role 38/37` low front/rear `UV1` covered | `0 / 743` (`0.0%`) | **`743 / 743`** (`100.0%`) | `0 / 714` (`0.0%`) | **`714 / 714`** (`100.0%`) |
| `UV1` non-lit shatter-tile leaks / errors | `0` / `0` | **`0` / `0`** | `0` / `0` | **`0` / `0`** |

### 5. Confirmed-runtime paired `--host-free` verification (`-Remote ocean`)

Four paired `--host-free` FH4 packages (`ACU_RSXTypeS_02` [320], `for_gt_05`
[321], `FOR_SVTRaptor_12` [322], `AUD_2_SportQuattro_86` [323]) built before
(`872a2f11`) and after all pass `upvh lint` (`4/4` before, `4/4` after) and
`dsfcar.validate` (`8/8`, `0` errors), with bit-identical intact `picture.dds`
(`4/4`). Live `-Damage -DamageSide -Views front,left -Palette 0` runs on
`ocean` (`stage=finished`, `crashed=False` on every run):

- **`320` (`ACU_RSXTypeS_02`) & `321` (`for_gt_05`):**
  `ocean-20261230-113215` (before) vs `ocean-20261230-113230` (after), plus
  vanilla `227` baseline + `320` in `ocean-20261230-110249-r0` (before) vs
  `ocean-20261230-110249` (after). Both cars show `0` front-tyre clipping
  (previously front fenders/bumpers sliced straight into the front tyres in
  `left` views), visibly tighter front bumper-fender cheek alignment, smooth
  lower-door inward denting with intact hinge/jamb/beltline seams, and rear
  `role 38` tail fascia scratches on `for_gt_05`.
- **`322` (`FOR_SVTRaptor_12`) & `323` (`AUD_2_SportQuattro_86`):**
  `ocean-20261230-113203` (before) vs `ocean-20261230-113149` (after).
  `FOR_SVTRaptor_12`'s vertical tailgate sits flush with the pickup bed top rail
  instead of shooting `85 mm` upward above the bed, with smooth lower-door denting
  and clear front wheel arch. `AUD_2_SportQuattro_86` shows `0` front-tyre
  penetration across its widebody front arch, lower-door inward denting, and
  visible rear `role 38` scratches across its bumperless lower tail fascia and
  rear corners.

## FH4 `PrimaryLights` panel mapping, per-panel `SecondaryLights` splitting, and bumper bay exclusions (Car-Damage P0 #3)

*December 2026, confirmed-static across all `1,480` cars (`759` stock FH4 + `721`
cached Xbox FH1/FM4) and confirmed-runtime on `ocean` (`-Remote ocean -Damage
-DamagePanels`).*

### Cause

Auditing all `759` stock player FH4 cars (`757` 4-wheel host-free + `2`
6-wheelers) at base `872a2f11` exposed three systemic FH4 panel-assignment
failures:

1. **Unmapped `PrimaryLights` inner bulbs, lenses, and fog lights:**
   `fh4/materials.py` (`PANELS`) mapped only `headlightl`/`headlightr` and
   `glasslhl`/`glassrhl` to `headlightL`/`headlightR`, routing every other
   `PrimaryLights` part (`headlightlbulbs` 566 cars, `headlightrbulbs` 559,
   `lenslhl` 257, `lensrhl` 253, `foglightl`/`r` 249/242, `glasslfl`/`rfl`
   216/212, `foglightlbulbs`/`rbulbs` 187/181, `lenslfl`/`rfl` 39/39, plus
   other sided headlight stems) to `"body"` (`role 38` chassis or front wing
   `33`/`34`). Across the roster, **`697 / 757` FH4 cars (`~1.20M` LOD 1
   tris)** routed `PrimaryLights` into `"body"`, causing **`591 / 757`
   (`78.1%`)** 4-wheel cars to fail single-panel light resolution in
   `generated_lights.py` (`mixed: retained donor parents`) and leaving inner
   headlight bulbs/reflectors floating in mid-air whenever `headlightL`/`R`
   (`50`/`51`) or `bumperFa` (`35`) crushed or detached (confirmed live on
   `ACU_RSXTypeS_02`).
2. **Unsided monolithic `"taillight"` section:** `fh4/materials.py` routed all
   `SecondaryLights` into one `"taillight"` section, which `damage/host.py`
   assigned by a single global majority vote across `(5, 38, 36)`. Cars with
   split taillights spanning `trunk` (`5`) + `chassis` (`38`) or `bumperRa`
   (`36`) + `chassis` (`38`) (`AUD_RS7_13`, `BMW_M4_14`, `ACU_NSX_16`,
   `FOR_MustangGT390_68`, `FOR_MustangGT_18`, `MCL_P1_13`, `QDA_VTech_77`) were
   forced onto a single panel, detaching quarter lamps with the trunk or
   leaving trunk-lid lamps floating in mid-air when the boot opened.
3. **Stationary bays attached to detachable bumpers:** `fh4/materials.py`
   excluded `part == "trunkbay"` only for `BumperR`, leaving `BumperF` frunk
   tubs (`BumperF/trunkbay*`, `92` cars including `LAM_Countach_88`,
   `BAC_Mono_14`, `ACU_NSX_16`) attached to `bumperFa` (`35`) and `BumperR`
   storage/engine bays (`BumperR/storagerbay`, `BumperR/enginebay`, `8` cars
   including `LAM_Countach_88`, `BMW_i8Roadster_19`, `HON_TrophyTruck_15`)
   attached to `bumperRa` (`36`).

### Derived rules (zero fitted constants, zero per-car exceptions)

- **`fh4/materials.py`:**
  - Add `headlightlbulbs`, `headlightrbulbs`, `lenslhl`, `lensrhl` to `PANELS`
    and add `_primary_headlight_section(part, attachment_path)` for all sided
    `PrimaryLights` headlight stems while keeping LEGO sticker labels
    (`glassl_label|glassr_label`) on `"body"` and preserving `mesh.py`'s
    pop-up headlight bone rules (`articulated=True` keeps `root`-bone headlight
    draws on `"body"` so stationary lamps never ride rotating pods).
  - Apply `_is_stationary_bay(part, attachment_path)` (`trunkbay`,
    `storagerbay`, `enginebay`) to both `BumperF` and `BumperR`, routing all
    `517` stationary bay entries across `511` cars to `"body"`.
  - **Split lids (`hoodlf`/`hoodrf`, `hoodl`/`hoodr`, `storagelr`/`storagerr`)
    intentionally kept out of `PANELS`:** Full 759-car census showed
    `QUA_Regalia_23` / `QUA_RegaliaTypeD_23` (`hoodlf`/`hoodrf`,
    `boneHoodLF`/`RF`) and `MOR_AeroGT_19` + 6 classics (`hoodl`/`hoodr`) are
    Z-axis butterfly bonnets while `JEE_WillysMB_45` uses `Hood/hoodl`/`hoodr`
    for hood latches; `GMC_Vandura_83`, `GMC_Vandura_Stories_83`, and
    `HUM_H1Alpha_06` use `Trunk/storagelr`/`storagerr` (`boneStorageL`/`R`) for
    vertically hinged barn doors carrying Vandura's rear glass, while
    `MCL_F1_93`, `MCL_F1GT_97`, and `BAC_Mono_14` use `Platform/storagelr`/
    `storagerr` for side lockers/badges. DSF has only single horizontal X-axis
    `hood` (`4`) and `trunk` (`5`) records, so keeping these out of `PANELS`
    avoids wrong-axis hinges, detached barn-door glass, and hijacked lockers.
- **`fh4/parts.py` (`_LightPanelTracker`, bound after `root_lids.bind` and
  `driver_meshes.sync_root_lids`):**
  - Splits `SecondaryLights` into `taillight_trunk`, `taillight_bumperR`, and
    `taillight_body` using Forza skeleton bones (`boneTrunk` / `trunk_bones` ->
    `taillight_trunk` only when a `"trunk"` section exists, preventing
    trunkless `MCL_P1_13` from mis-binding) and exact surface-area-weighted
    strict-Voronoi Euclidean point-to-triangle distance (`damage/uv._closest`,
    AABB-prefiltered over all assembly triangles with exact winning-point
    median distance tie-breaking) across atomic lamp assemblies. Component
    AABBs merge transitively across L/R naming buckets (`_secondary_merge_family`,
    merging unmirrored bulbs like `AUD_RS7_13` `taillightRBulbs_a` inside
    `taillightL` while keeping CHMSL, reverse, fog, and center lightbars
    distinct) and check multi-character suffixes (`rtl`, `ctl`, `cfl`, `crl`,
    `bctl`, `ltl`, `*bulbs`) before bare single-letter `l`/`r`/`c`. Finest-LOD
    anchors (including direct `boneTrunk` anchors) propagate to coarse LODs by
    max 3D AABB intersection volume.
  - Routes auxiliary `PrimaryLights` (`foglight*`, `glass*fl`, `lens*fl`,
    unsided `headlight`/`headlightcovers`) by Forza bone (`boneHood`/
    `hood_bones` -> `hooda`, `boneBumperF*` -> `bumperFa`, `boneRoof` ->
    `body`) and surface-area-weighted strict Voronoi proximity to `bumperFa`,
    `headlightL`/`R` (excluded when `has_clips=True` so pop-up pods stay
    clean), `hooda`, `frontlight_body_N` (ahead of wheelbase midpoint
    `axle_mid_z` from `hubs`), or `body` (at/behind `axle_mid_z`, e.g.
    `TG_TrackTor_18` rear work lights,
    `EXO_ExocetOffRoad_18`/`MER_ProjectEAT_17`/`pol_rzr1000_15` roof bars).
    Bilateral pipe-joined headlight sticker labels
    (`LEG_F40_19` `glassL_label_a_LODS0|glassR_label_a_LODS0`) are skipped by
    `_LightPanelTracker.record` so they stay on `"body"`. `BMW_M4_14`'s
    misnamed inner headlight `lenslfl`/`lensrfl` (0.1–3 mm from
    `headlightL`/`R` vs 43 mm from `bumperFa`) route naturally to `headlightL`/
    `R` with zero special cases.
- **`damage/host.py` (`section_rule`):**
  - Map `taillight_trunk` -> `("fixed", (5, 124, 38))`, `taillight_bumperr` ->
    `("fixed", (36, 38))`, `taillight_body` -> `("fixed", (38,))`, and
    `frontlight_body*` -> `("fixed", (37, 38))`. Legacy/Xbox `taillight*`
    rules remain untouched.
- **`generated_lights.py` (`_rebind_coarse_panel_orphans`,
  `_split_by_damage_panel`):**
  - Runs strictly for FH4 (`damage.car.scene is not None`), leaving Xbox
    unchanged. Rebinds coarse-LOD-only panel orphans (e.g. decimated LOD 3–5
    CHMSL triangles drifting off `x = 0` onto a side taillight) to the nearest
    compatible drawn lamp on their own panel, then splits genuine multi-panel
    FH4 lamp clusters (e.g. inner trunk + outer quarter taillights) into
    per-panel `Lamp` entries with exact per-panel centroids, areas, and
    normals, guarded by `<= MAX_LIGHTS` (`31`) and `_coincident_flares` probed
    after provisional `plan.set_daytime(...)` on copies (so split `HEAD` `0x01`
    lamps promoted to `HEAD_DAYTIME` `0x1D` cannot collide).

### Verification (`1,480`-car replay, `8`-car paired builds, `ocean` in-game)

- **Full `1,480`-car BEFORE (`872a2f11`) vs AFTER replay on `ocean` (`nice -n 19`):**
  - **Xbox (`721` cached FH1/FM4 cars):** **`0 / 721` diffs**, `0` errors
    (byte-identical `DamagePlan`, `LampPlan`, and `generated_lights` outputs).
  - **FH4 (`759` stock cars: `757` 4-wheel + `2` 6-wheel, `0` errors):**
    - `generated_lights` `mixed` fallback: **`591 -> 14 / 757`** (`-97.6%`;
      `clean`: **`144 -> 710`**, `preserved_front`: `24 -> 33`, **`0`
      `clean -> non-clean` regressions**). All `14` remaining `mixed` cars have
      a single LOD 1 panel role on their mixed lamp (`11` `body`-mesh front
      indicators/headlights whose coarse LODs cross fender/wing/chassis seams,
      `2` `MER_AMGGTR_17`/`MER_AMGGTR_RETAIL_17` coarse-LOD body indicator
      triangles bundled into the rear indicator, and `1` `KOE_Jesko_20`
      coarse-LOD reverse lamp crossing `taillight_trunk`/`taillight_bumperR`);
      none exceed `MAX_LIGHTS = 31` (`max = 19`) or trigger flare collisions.
    - `PrimaryLights` routed to `"body"` (`role 38`): **`697 -> 4 / 757` cars**
      (`-99.4%`; **`~1.20M -> 27,252` LOD 1 tris**). All `4` remaining cars
      are legitimate roof/rear bars (`EXO_ExocetOffRoad_18`,
      `MER_ProjectEAT_17`, `TG_TrackTor_18`, `pol_rzr1000_15`), plus
      `LEG_F40_19`'s `14`-tri bilateral `glassL_label|glassR_label` sticker
      kept intentionally on `"body"`. Auxiliary `PrimaryLights` Voronoi moves
      out of `body`: `bumperFa` `202` cars (`385,511` LOD 1 tris),
      `frontlight_body_*` `81` cars (`209,464` tris), `hooda` `14` cars
      (`41,660` tris), `headlightL`/`R` `16`/`12` cars (`5,112`/`5,384` tris
      in addition to direct `materials.py` mappings).
    - `SecondaryLights` splitting: BEFORE had `757 / 757` cars in one global
      `taillight` section; AFTER splits into `taillight_body` (`617` cars),
      `taillight_trunk` (`309` cars), and `taillight_bumperR` (`196` cars),
      with **`333 / 757` cars** cleanly spanning `>= 2` distinct damage panels.
    - Stationary bays on `bumperFa`/`bumperRa`: **`0` remaining** across all
      `757` cars (`92` `BumperF` frunk tubs + `8` `BumperR` bays moved off
      detachable bumpers; `517` entries across `511` cars safely on `body`).
- **8-car paired `--host-free` builds on `ocean` (`ACU_RSXTypeS_02`,
  `ACU_NSX_16`, `AUD_RS7_13`, `FOR_MustangGT390_68`, `FOR_MustangGT_18`,
  `LAM_Countach_88`, plus controls `MAZ_MX5_16`, `BMW_M4_14`):**
  - All `16 / 16` `.dsfcar` packages pass `dsfcar.validate == []`, `upvh lint`
    (`0 problem(s)`), `0` `Lights` atlas overlaps, `8 / 8` bit-identical
    `picture.dds`, and **`32 / 32` (`8 cars x {exterior, full} x {front,
    rear}`) bit-exact `0 / 255` pixel diff (`max = 0, mean = 0.0000`) under
    intact `DARK` lit-lamp rendering**.
  - All `8 / 8` AFTER cars (plus `LEG_F40_19`) resolve
    `light_generation.reason = None` with symmetric per-panel UPVH type-17
    parents (`AUD_RS7_13`: `{5: 4, 35: 2, 38: 6, 50: 3, 51: 3}` with zero
    phantom `role 36` bumper bulbs; `ACU_NSX_16`: `{5: 1, 38: 4, 50: 2, 51: 2}`
    with symmetric outer taillights + center lightbar on `body` and diffuser
    reflectors on `bumperR`; `MAZ_MX5_16`: `{35: 2, 36: 2, 38: 7, 50: 1, 51: 1}`
    with symmetric taillights on `body` and lower reverse lamps on `bumperR`;
    `BMW_M4_14`: `{5: 4, 38: 5, 50: 3, 51: 3}`; `FOR_MustangGT390_68`:
    `{35: 2, 36: 4, 50: 1, 51: 1}`; `LAM_Countach_88` preserves pop-up pods
    `{0: 2}` while routing bumper fogs to `35` and excluding both frunk
    `trunkbay` and `storagerbay`).
- **Confirmed-runtime (`-Remote ocean -Damage -DamagePanels`):**
  - `ACU_RSXTypeS_02` (ID `318`): BEFORE `ocean-20261230-110746` vs AFTER
    `ocean-20261230-112706` (`stage=finished crashed=False`). In BEFORE,
    removing panels left the inner chrome/grey headlight bulbs floating behind
    the missing headlights (`observe-48.png`) and the hatch CHMSL floating in
    the rear window opening (`observe-58.png`). In AFTER (`observe-38.png`,
    `observe-48.png`), both headlight bulb assemblies detach completely with
    `headlightL`/`R` (`50`/`51`) and the hatch CHMSL detaches with `trunk` (`5`).
  - `FOR_MustangGT390_68` (ID `319`): BEFORE `ocean-20261230-112943-r0` vs AFTER
    `ocean-20261230-112943` (`stage=finished crashed=False`). In BEFORE,
    removing panels left the two front grille fog lights floating in front of
    the radiator after `bumperFa` detached (`observe-40.png`) and left all six
    red taillight lenses floating on the black rear bulkhead while the detached
    red rear valance (`bumperRa`) lay empty on the road (`observe-54.png`). In
    AFTER (`observe-28.png`, `observe-42.png`), the front fog lights detach
    with `bumperFa` (`35`) and the rear taillights detach cleanly inside the
    rear valance (`36`), leaving both bays free of floating lamp geometry.

## FH4 active-aero skeleton ancestry and exact license-plate damage-panel binding (Car-Damage P0 #2A)

*December 2026, confirmed-static across all `759` stock player FH4 cars and `5`
cached Xbox FH1/FM4 controls, plus `9`-car paired `--host-free` `.dsfcar`
builds (`18 / 18` validated and `upvh lint == 0`).*

### Cause

1. **Active-aero `owner_role` inversions (`fh4_aero.py`):** `fh4_aero.groups`
   delegated directly to `active_aero._wing_owner` -> `_mount_role`
   (`MOUNT_TOUCH` vertex proximity), ignoring `_skeleton.gr2` bone ancestry and
   inverting `owner_role` on **`8 / 45`** rigid FH4 active-aero cars:
   - `5` `boneTrunk`-rigged active wings wrongly mounted on `chassis (38)`
     (`AUD_TTS_15`, `KOE_Jesko_20`, `LAM_Urus_12`, `POR_718CaymanGTS_18`,
     `POR_Cayenne_18`), causing wings to float when `trunk (5)` detached.
   - `3` `root`-rigged active wings on boned/animated `boneTrunk` cars wrongly
     mounted on `boot (5)` (`FER_LaFerrari_13`, `WM_LykanHyperSport_16`,
     `fer_fxxk_16`), causing opening/detaching the engine cover to rip off a
     chassis-mounted wing.
2. **Depth-map `"body"` hits overwriting explicit plate locator bones
   (`plates.py`):** `_locator_depth_and_surface` let a depth-map hit on `"body"`
   (a `body`-routed bezel, mesh, or tailgate trim behind the plate) overwrite an
   explicit non-root locator bone (`boneTrunk*` / `trunkSlaveTop` -> `"trunk"`,
   `boneBumperR*` -> `"bumperRa"`, `boneBumperF*` -> `"bumperFa"`), misrouting
   `9` `boneTrunk*` rear plates (`FER_F40_87`, `FOR_Bronco_75`,
   `FOR_HooniganRS200_86`, `HOL_HSVGTSMaloo_16`, `HON_CivicGRC_H4_16`,
   `LR_RangeRover_70`, `POR_996GT1_98`, `QUA_Regalia_23`,
   `QUA_RegaliaTypeD_23`) onto `"body"`. Conversely, stationary root-prefixed
   anchors (`root_boneTrunk` on `ALF_4C_14`) matched `"trunk" in low` in
   `_bone_section`.
3. **AABB `_box_dist2` tie-trap on `chassis (38)` (`damage/geometry.py`):**
   `plate_panel` resolved `kind == "majority"` plates (`body_plate_rear` ->
   `(36, 5, 38)`) by AABB `_box_dist2` against panel bounding boxes. Because
   `chassis (38)` spans the full car AABB (`_box_dist2(38) == 0.0`) and precedes
   `36`/`5` in UPVH order, `role 38` tied and beat `bumperRa (36)` and
   `trunk (5)` on every rear plate inside the car box.

### Derived rules (zero fitted constants, zero per-car exceptions)

- **`fh4_aero.py` (`prepare`, `_skeleton_mount_role`, `_wing_owner`):**
  Record `has_trunk_clip` (`Animations/trunk_open.gr2`) in `Fh4AeroPlan`. For
  non-124 structural owners, inspect `plan.skeleton` ancestry before calling
  `active_aero._mount_role`:
  - Any drawn moving wing bone descending from `boneTrunk` (case-insensitive)
    with a `trunk` section present -> `owner_role = 5` (if donor has role 5,
    else `38`).
  - Moving wing bones not descending from `boneTrunk` on a car whose trunk is
    explicitly boned (`boneTrunk` in `plan.skeleton.bones`) or animated
    (`has_trunk_clip`) -> `owner_role = 38`.
  - Un-boned and un-animated trunk -> fall back to `active_aero._mount_role`
    (`MOUNT_TOUCH`), keeping `POR_918Spyder_14` (`5`), `VW_Corrado_95` (`5`),
    and trunkless `MCL_P1*` (`38`) unchanged.
- **`plates.py` (`_bone_section`, `_locator_depth_and_surface`):**
  Treat `root`-prefixed bones (`root`, `root_boneTrunk`) as `"body"` in
  `_bone_section`. When backed within `OPENING`, if the depth-map hit is
  `"body"` and `_bone_section(bone)` maps to a non-body panel section present in
  the car's sections, keep that bone-proved surface while still snapping depth
  to the body behind the plate. Specific non-body panel hits (`bumperRa` on
  `ALF_4C_14`, `MCL_P1*`, `ROS_Q1_10`; `taillight_trunk` on `CHE_Corvette_53`)
  and absent sections (`FOR_BroncoBJ_75`) are never overwritten.
- **`damage/geometry.py` (`plate_panel`, `_assigned_panel_tris`,
  `_field_panel_tris`, `_point_to_tris_d2`):**
  Replace AABB `_box_dist2` tie-breaking with exact AABB-prefiltered Euclidean
  point-to-triangle distance (`damage/uv._closest`) averaged over the plate's
  centre and corners against each candidate panel's placed LOD-1 triangles from
  `self.car.body` + `self.assignment` (covering `trunk` role 5 and bumpers
  35/36, which host-free `HostField.tris` omits). Fall back to un-normalized
  `HostField.tris` only when every candidate panel has triangles (never mixing
  triangle distance against AABB `0.0`), and to `_box_dist2` when triangle
  geometry is absent or mocked.

### Verification (`759`-car FH4 + `5`-car Xbox replay and `9`-car paired builds)

- **Full `759`-car FH4 BEFORE (`72acff05`) vs AFTER replay (`ocean`, `nice -n 19`):**
  - **Rigid FH4 active aero (`45` cars):** exact `8` flips (`5` `38 -> 5`:
    `AUD_TTS_15`, `KOE_Jesko_20`, `LAM_Urus_12`, `POR_718CaymanGTS_18`,
    `POR_Cayenne_18`; `3` `5 -> 38`: `FER_LaFerrari_13`,
    `WM_LykanHyperSport_16`, `fer_fxxk_16`); controls `POR_918Spyder_14` (`5`),
    `VW_Corrado_95` (`5`), `MCL_P1_13` (`38`), `MCL_P1Owen_13` (`38`) unchanged.
  - **FH4 plates (`759` cars, `706` with stock locators):** `9` locator-bone
    reassignments (`body -> trunk`, `38 -> 5`) plus `30` exact triangle-distance
    reassignments (`23` `38 -> 36`, `7` `38 -> 5`), totalling **`39`** rear
    plates freed from `chassis (38)` (`23` -> `36`, `16` -> `5`) with **`0`**
    front-plate regressions and **`0`** fixed-body plate regressions
    (`AUD_2_SportQuattro_86` stays on `38`: plate `2.96 mm` from `body` vs
    `65.53 mm` from `trunk`; `DOD_ViperGTSACR_99` stays on `38`; `ALF_4C_14`,
    `FOR_SVTRaptor_12`, `ACU_RSXTypeS_02` stay on `36`).
  - **Xbox controls (`5` cars: `fh1/BUG_VeyronSS_11`, `fh1/AUD_R8GT_11`,
    `fh1/LAM_DiabloSV_97`, `fh1/NIS_370Z_10`, `fm4/POR_Panamera_10`):** **`0`**
    active-aero or plate regressions (`5 / 5` identical).
- **9-car paired `--host-free` `.dsfcar` builds (`AUD_TTS_15`,
  `POR_718CaymanGTS_18`, `FER_LaFerrari_13`, `AUD_2_SportQuattro_86`,
  `FER_F40_87`, `FOR_Bronco_75`, `ALF_4C_14`, `SHE_Cobra427_65`,
  `LAM_LP6704SV_10`):** `18 / 18` pass `dsfcar.validate == []` and `upvh lint`
  (`0 problem(s)`), `9 / 9` bit-identical `picture.dds`, with every active-aero
  UPVH parent role (`AUD_TTS_15` `38 -> 5`, `POR_718CaymanGTS_18` `38 -> 5`,
  `FER_LaFerrari_13` `5 -> 38`) and rear-plate `s9` panel role (`FER_F40_87`
  `38 -> 5`, `FOR_Bronco_75` `38 -> 5`, `SHE_Cobra427_65` `38 -> 5`,
  `LAM_LP6704SV_10` `38 -> 36`, `AUD_2_SportQuattro_86` `38`, `ALF_4C_14` `36`)
  verified in the packaged `car.sp`.

## Procedural recessed `GLOBAL_Chassis` inner core and wheel-well housings

*December 2026, confirmed-static on `out/vanilla/Install/dngvehicles.sp`, across
all `1,480` cars (`759` stock FH4 incl. both 6-wheelers + `721` cached Xbox
FH1/FM4), and across `10` paired BEFORE (`81e21c64`) vs AFTER builds (`7` FH4
incl. `HEN_Velociraptor6x6_18`, `2` Xbox `--host-free`, `1` Xbox `--legacy-host`)
with `dsfcar.validate == []` and `render_compare diff`.*

### Vanilla `GLOBAL_Chassis_Simple` baseline (confirmed-static)

Vanilla vehicles close their engine bays, bumper cavities, boot tubs, and wheel
wells using part 0's shared `GLOBAL_Chassis_Simple` (`TRIM = 0012833b12fe1027`
in `kind=0`, `TRIM_LOD1 = 10122b9753b14e2a` in `kind=2`, stride 28:
`pos + sky + uv0 + s9 + s5 + s12`) sampling SSIC `00122b73d1fa1227`
(`1024x512` DXT5, where blue is the paint mask and `B == 0` disables body-paint
tinting). Both `GLOBAL_Chassis_Simple` and `GLOBAL_Chassis_Simple_LOD1` carry
zero `rs_cullmode` overrides across all 6 colour passes, so `Driver.exe` 1.04
renders them **single-sided (`D3DCULL_CW`, `rs_cullmode = 2`, restored at
`0x00BBC491`)**. Measured `TRIM`/`TRIM_LOD1` part-0 triangle counts across 6
reference vanilla hosts in `dngvehicles.sp`:

| Vanilla host | `k2 m2` (exterior) | `k0 m4` (LOD1) | `k0 m8` (LOD2) | `k0 m16` (LOD3) |
| --- | ---: | ---: | ---: | ---: |
| 147 (`Saloon 03`) | `2,698` | `1,840` | `562` | `278` |
| 193 | `1,986` | `1,318` | `323` | `177` |
| 227 (`370Z`) | `1,691` | `1,085` | `394` | `162` |
| 229 (`DriftCar 03`) | `3,672` | `2,093` | `541` | `250` |
| 251 | `2,471` | `2,415` | `591` | `266` |
| 266 (`ASYM Desanne`) | `3,155` | `1,740` | `496` | `216` |

All 7 mechanical `UV0` rectangles used by `src/dsfforza/convert/damage/inner_core.py`
(matching `damage/exposed.py`) have verified `B_max == 0` on `00122b73d1fa1227`
(`tests/test_inner_core.py` checks this directly against `dngvehicles.sp`):

| Region | `UV0` rect `(u0, u1, v0, v1)` | Pixel box (`1024x512`) | `B_max` | `R_mean` / `G_mean` | Facing `sky` |
| --- | --- | --- | ---: | ---: | ---: |
| `radiator` (`+Z` / `-Z` front bulkhead, `r37`) | `(0.207, 0.300, 0.005, 0.135)` | `(212..307, 3..69)` | `0` | `50.2 / 27.7` | `0.28` |
| `firewall` (`+Z` cowl bulkhead, `r37`) | `(0.315, 0.495, 0.030, 0.330)` | `(323..506, 16..168)` | `0` | `31.0 / 11.9` | `0.30` |
| `bay_floor` (`+Y` front bay floor, `r37`) | `(0.216, 0.312, 0.356, 0.534)` | `(222..319, 183..273)` | `0` | `37.9 / 20.0` | `0.45` |
| `tub` (`+Y` frunk / boot / cradle floor) | `(0.420, 0.495, 0.170, 0.300)` | `(431..506, 88..153)` | `0` | `48.7 / 23.4` | `0.36` |
| `inner_wing` (`±X` bay aprons / outer arch cap / quarter walls) | `(0.095, 0.172, 0.100, 0.550)` | `(98..176, 52..281)` | `0` | `73.7 / 55.3` | `0.34 / 0.28 / 0.30` |
| `subframe` (curved arch liner, dark inboard arch wall, `-Y` underbody) | `(0.495, 0.598, 0.560, 0.875)` | `(507..612, 287..448)` | `0` | `38.3 / 26.8` | `0.18 / 0.04` |
| `beam` (`-Z` rear crash bulkhead, `r38`) | `(0.310, 0.500, 0.365, 0.530)` | `(318..512, 187..271)` | `0` | `42.5 / 21.9` | `0.28` |

### Derived geometry, wheel extraction, single-sided filtering, and continuous `f in [0, 1]` clamping

- **Hook points & caching (`plan.py`, `geometry.py`, `inner_core.py`):**
  `DamagePlan._inner_core_base_env` builds the vista-independent
  `CoreBaseEnvelope` (`outer_tris`, per-LOD `lod_occ_tris` and `lod_y_ceil`,
  shell grids, wheel enclosure, and `GRID_CELL`-voxel-deduplicated end-zone
  crush samples) **once per car**. `DamagePlan._inner_core_env_cache[with_vista]`
  computes only the lightweight `has_bay`/`y_bay_min` delta.
  `DamagePlan._inner_core_mesh_cache` is keyed by `(with_vista, fine, occ_lod)`
  and runs fine (`m2/m4`) and coarse (`m8/m16`) visibility independently against
  each mask's **actual `lod`** passed by `DamagePlan.full_lod` / `exterior`
  (e.g. `port_car.FULL_LADDER`: `4:3, 8:4, 16:5`, stepping down when size
  limits require) — zero coarse-to-fine cross-occlusion.
  `DamagePlan._inner_core_emit_cache` is keyed by
  `(with_vista, fine, occ_lod, field_key, front_pair, rear_pair)` so `mask=2`
  reuses `mask=4`'s clamped quantized buffers when they share the same LOD.
  `append_inner_core` runs right after `append_host_free_plates` and
  `vista.install`, never touching `kind=1` DriverEye or `mask=1` shadow entries.
- **FH4 scene/DB wheel extraction (4-wheel & 6-wheel, never donor UPVH):**
  For FH4 cars (`car.scene is not None`), `extract_wheels` derives all wheel
  cylinders directly from host-free boxes, `car.scene.dims`, or `fh4_gamedb.slt`
  stock `AxleLayout` + `car.wheel`/`car.scene.tyres` + `dmg.place` (including
  `middle_axle` 6-wheelers `HEN_Velociraptor6x6_18` and `MER_G63AMG6x6_14`),
  never falling back to an unpatched `--legacy-host` donor truck's UPVH hubs.
  All attribute reads guard against non-numeric/mock objects so bare
  `unittest.mock.Mock()` callers stay safe.
- **Conformal `0.05 m` shell grids, physical front-axle bay elevation, per-LOD `y_ceil`, and `front_struct_fh4` separation:**
  Finest-LOD placed outer-shell triangles (`roles {4, 5, 31..38, 52..55}`)
  rasterize `y_ceil` (1-cell open-boundary eroded), `y_canopy` (`outer ∪ glass`
  with 1-cell seam close), `z_front_inner` (clamped `0.020 m` behind front lamp
  buckets), `z_rear_inner` (clamped `0.020 m` ahead of rear lamp buckets), and
  `x_side_pos/neg` (outward `|n_x| > 0.25`). Whenever a mask's `occ_lod` is
  coarser than `finest_lod` (e.g. `lod=3/4/5`), `_lod_y_ceil` tightens `y_ceil`
  against upward-facing (`n_y > 0.25`) triangles of that exact `occ_lod` body
  mesh so coarse-LOD chord sag never exposes inner-core triangles above the
  intact body. Flat FH4 underbody/arch sections (`front_struct_fh4`) feed
  `y_floor` (restricted to lower/underbody samples below `y_ceil - 0.15 m` or
  `hub_y + 0.15 m` with downward/low normals, falling back to
  `max(box.lo.y, min_outer_y) + MARGIN_BOT` under hollow hood skins) and
  **never** mark `has_bay`; only genuine 3D `engine*` sections and `forzavista`
  `engine`/`enginebay`/`trunkbay` meshes (when `with_vista=True`) mark
  `has_bay`. Any front deck quad overlapping `has_bay` cells is capped strictly
  below `min(y_bay_min) - 0.015 m` (`0 / 33,615` = `0.00%` `+Y` V12 occlusion
  on `FER_F12_13`). Non-bay front bay cells use the car's own physical **front
  axle hub height** `clamp(h_y_front, y_bot, y_top)` (`_front_axle_hub_y`,
  falling back to `y_bot` when no front wheels exist — zero vanilla-distribution
  calibration or arbitrary height fractions), bounded laterally by the car's
  own front wheel-well inboard wall `x_well = min(_wheel_inboard_x(w))`
  (where `_wheel_inboard_x(w) = max(0.0, |h_x| - half_width - MARGIN_SIDE)`,
  derived directly from the car's tyre cylinder and `MARGIN_SIDE` with zero
  arbitrary inset ratios or floor caps) and rising linearly to `y_top` across
  the car's own outboard fender width `[x_well, x_outer]` (zero fixed
  apron-width constant); if a cell at
  `h_y_front` is exposed through an open front grille, a single conformal
  upper-tray fallback sits directly at `y_top = y_ceil - MARGIN_TOP` (capped at
  `min(y_bay_min) - 0.015 m` where `has_bay` overlaps), paired with a
  full-height (`y_bot..y_top`) front radiator bulkhead and dark `UV_SUBFRAME` +
  `SKY_ARCH_LINER (0.18)` inboard wheel-well walls down to `y_floor`. Rear boot
  tubs rest directly on `y_bot`.
- **5-condition physical `is_wheel_enclosed` invariant:** A wheel cylinder emits
  a curved arch drum (`theta in [0, π]`, clamped per station to local
  `x_side(y, z) - 0.030 m` and `y_floor(x, z) + 0.020 m`) iff all five physical
  checks hold (`|h_x| > hw + 0.10`, overhead fender crown, continuous
  `y_canopy` from `x = 0` to `h_x`, fore/aft outward fender wrap, and front
  axle `h_z > interior_front_z`). Matches `14 / 14` benchmark cars.
- **Pickup cargo-bed & mid-engine protection:** The rear boot tub floor emits
  only in `(x, z)` cells directly covered from above by an opaque upward-facing
  `trunk (5)` with horizontal span `dz >= 0.25 m`, `not has_bay`, and no glass
  engine cover above it (`0` cargo-bed triangles on `FOR_SVTRaptor_12`; mid-engine
  bays on `FER_355Berlinetta_94` and `for_gt_05` stay open from above).
- **Single-sided (`D3DCULL_CW`) per-LOD intact ray filter, exact `f = 0` triangle-interior vs `occ_tris` clearance, and underbody coupling:**
  Because DSF renders body panels and `GLOBAL_Chassis_Simple` single-sided
  (`D3DCULL_CW`), **both** candidates and occluders enforce front-facing
  single-sided hits (`dot(d, n_occ) > 1e-12`): the native fast path builds one
  `BodySkyBvh` per `occ_lod` on reversed occluders `occ_tris[:, [0, 2, 1]]`
  with `two_sided=False` (reused across pre-filter and post-clamp leak checks),
  and the pure-Python fallback uses `_ray_view_step_single_sided`. Both Step
  1/2 (`_batch_filter_meshes`) and the post-clamp quantized leak check
  (`_drop_post_clamp_leaks`) sample **10 barycentric probes per triangle**
  (centroid, 3 edge midpoints, 3 near-vertex corners, and 3 mid-centroid
  interior points) across all 31 directions (including exact zenith `(0, 1, 0)`)
  against the actual mask `occ_lod` occluders, excluding translucent lamp
  covers (`detail_glass_*`, `lights_gls_*`, `glass*`/`window*`). To catch
  curved-hood interior penetrations between sparse probes (such as `FER_F12_13`
  `m8` `lod=4` `3.34 mm` hood bow), `_drop_post_clamp_leaks` additionally runs
  two exact geometric checks on quantized `p0_q` against `occ_tris`:
  1. `_drop_exact_overhead_penetrations`: computes the exact 2D convex polygon
     intersection `proj_xz(C) ∩ proj_xz(O)` between every upward-facing core
     triangle and every AABB-overlapping exterior top-surface occluder, then
     clips it by one affine half-plane to the exact positive-penetration
     sub-polygon `P_+ = {(x, z) ∈ proj_xz(C) ∩ proj_xz(O) : y_C - y_O >= -1e-4}`.
     Detection of `P_+` is exact; exterior visibility masking over `P_+` uses
     multi-point `+Y` ray sampling across all vertices, all edge midpoints, the
     centroid, and half-centroid interior points of `P_+` (rejecting `C` if any
     probe is unoccluded from `+Y`; verified `0 px / 0.00 mm` at `480 px/m` on
     `FER_F12_13` `m8` and resistant to partially occluding micro-caps over the
     maximum vertex, though not an analytic continuous visibility proof against
     arbitrary adversarial micro-occluders).
  2. `_drop_exact_3d_piercings`: vectorized plane-crossing filter + exact 3D
     Möller interval triangle-triangle intersection (`_tri_tri_pierce_seg`),
     sampling 5 points (`t in {0.05, 0.25, 0.50, 0.75, 0.95}`) along the exact
     3D piercing segment `[s0, s1]` and dropping `C` if any sample is
     unoccluded on `C`'s `D3DCULL_CW` front-facing side.
  Underbody `-Y` triangles use identical diagonal ordering as their parent `+Y`
  deck quad and carry `underbody_of` parent links through both `_compact_mesh`
  and `_clean_quantized_tris` (`_drop_orphaned_underbody`), guaranteeing `0`
  orphaned underbody triangles.
- **Analytic continuous winding, `201`-fraction bracketed crush containment, and `101`-fraction full-triangle tyre clearance:**
  - **Analytic continuous winding (proven for all real `f in [0, 1]`):** For
    every quantized triangle moving linearly $v_i(f) = p_i + f\,d_i$, the
    normal cross product is quadratic $c(f) = c_0 + f\,c_1 + f^2\,c_2$, so
    $q(f) = c(f) \cdot c_0 = A f^2 + B f + C$ achieves its exact global minimum
    on $[0, 1]$ at $\{0, 1\}$ or $f^* = -B/(2A) \in (0, 1)$ when $A > 0$.
    `_tris_winding_bad_continuous` / `_tri_winding_ok_continuous` enforce
    $q_{\min} > 10^{-6} C$ and $\tfrac{1}{2}\|c(1)\| > 10^{-10}$ in both
    `_clean_quantized_tris` and `_try_pull_tri_p1`, analytically proving zero
    area collapse and zero winding reversal for every real $f \in [0, 1]$.
  - **Vertex containment across `201` fractions (`0.000, 0.005, ..., 1.000`):**
    `_dense_crushed_shells` builds `(101, n0, n1)` conservative outer-shell
    stacks carrying finite `f = 0` bounds into vacated `f > 0` cells
    (`_fill_vacated_arr`, eliminating `±inf` holes) and intersecting each
    actual `f`-crushed rasterization with linear `f = 0..1` interpolation.
    `_tighten_p1_once_dense` and `_validate_quantized_verts_dense` evaluate
    quantized `(p0_q, p1_q)` vertices across all **201 fractions** (all 101
    integer steps plus all 100 half-step midpoints `0.005..0.995`) against
    bracket-tightened adjacent slices (`min(slice[floor], slice[ceil])` for
    upper bounds and `max(slice[floor], slice[ceil])` for lower bounds,
    `_sample_dense_bracket`), eliminating half-step cell-crossing spikes (such
    as `FOR_SVTRaptor_12` `m8/m16` at `f = 0.055`). (Note: this is a discrete
    201-fraction vertex guarantee against conservative raster grids, not a
    continuous triangle-interior proof against non-convex raster steps.)
  - **Full-triangle tyre clearance across `101` fractions (`0.00..1.00`):**
    `_tri_x_slab_yz_d2` uses exact Sutherland-Hodgman X-slab clipping + 2D
    convex-polygon-to-hub squared distance against each real wheel cylinder
    padded by `4 mm` radial / `3 mm` axial (`_real_wheel_cyls`), tested at all
    101 fractions in `_filter_p0_valid_tris`, `_clean_quantized_tris`, and
    `_try_pull_tri_p1` before `_write_normal_deltas`.

### Verification (`1,480`-car sweep, detached-panel coverage, native vs pure-Python performance, and `10` paired builds)

- **Production `--host-free` `fh4.run` / `fh4 fleet` verification (exact `append_inner_core` counts, detached-panel single-sided `D3DCULL_CW` orthographic hood coverage, `480 px/m` intact hood clearance, & `FER_F12_13` V12 occlusion; `ocean`, `fh4.main(["stock", ..., "--host-free"])` + `fh4.run(..., previews=False, merged_archive=False)` / `fh4.main(["fleet", ..., "--host-free"])` with `port_car.FULL_LADDER` `m4: lod=3`, `m8: lod=4`, `m16: lod=5`, `m2: lod=1`, wheel settling, and packaged `car.sp` `part 0`):**
  - `FER_355Berlinetta_94`: `m4` `47.7% total (35.8% TRIM)` (`core_trim = 217`, total `TRIM = 281`), `m8` `54.3% total (41.0% TRIM)` (`core_trim = 172`, total `TRIM = 202`) (excluding wheel parts); `0 px (0.00 mm)` intact hood penetration at `480 px/m` on both `m4` and `m8`.
  - `FER_F12_13`: `m4` `98.0% total (27.4% TRIM)` (`core_trim = 192`, total `TRIM = 330`), `m8` `99.4% total (33.3% TRIM)` (`core_trim = 113`, total `TRIM = 201`), **`0 / 33,615 (0.00%)`** Forzavista V12 `+Y` occlusion, and **`0 px (0.00 mm)`** intact hood penetration at `480 px/m` on both `m4` and `m8` (eliminating the prior `30 px` / `3.34 mm` `m8` hood bow).
  - `for_gt_05`: production `fh4.run` (`--host-free`) emits `m4 (lod=3, with_vista=True)`: pre-clamp `73` front + `84` rear = `157` (identical independently vs cached after `m8`), final encoded **`30` front + `17` rear = `47`** (matching packaged `car.sp` `part 0` `core_trim = 47`, total `TRIM = 321`); `m8 (lod=4)`: **`11` front + `10` rear = `21`** (`core_trim = 21`, total `TRIM = 242`); `m16 (lod=5)`: **`13` front + `9` rear = `22`**; `m2 (lod=1, exterior, with_vista=True)`: **`24` front + `26` rear = `50`**. Packaged `car.sp` `part 0`: `m4` `98.6% total (26.7% TRIM)`, `m8` `14.5% total (5.7% TRIM)`, **`0 px (0.00 mm)`** intact hood penetration at `480 px/m` on both `m4` and `m8`. (In the standalone non-settled `DamagePlan` harness, `m4 (lod=3)` pre-clamp is `69` front + `89` rear = `158`, also identical independently vs cached, encoding `30` front + `31` rear = `61`.)
  - `ARI_Atom_13`: production `fh4.run` (`--host-free`, with wheel settling `-11.9 mm / -14.0 mm`) emits `m4 (lod=3)`: **`14` front + `0` rear = `14`** (matching packaged `car.sp` `part 0` `core_trim = 14`, total `TRIM = 26`); `m8 (lod=4)`: **`3` front + `0` rear = `3`** (`core_trim = 3`, total `TRIM = 15`); `m16 (lod=5)`: **`3` front + `0` rear = `3`**; `m2 (lod=1, exterior)`: **`9` front + `0` rear = `9`**. On packaged `car.sp` `part 0` (body only, excluding wheel/suspension parts), both `m4` and `m8` have **`0 px (0.00 mm)`** intact hood penetration at `480 px/m` and **`0 px`** at `400 px/m` `2°` elevation front view; across nine `320x240` orthographic views of `part 0`, `m8` has `0 px` on 7/9 views (`1 px` each on `front3qL` and `rear3qL` seen inside the open tubular frame), and `m4` has `0 px` on `top`/`rear`/`left` (`1–7 px` inside the open frame on front/3q/right). (In the standalone non-settled harness, `ARI_Atom_13` encodes `m4 = 5, m8 = 0, m16 = 0`.)
- **Per-LOD intact & crush invariants (`ocean`, `port_car.FULL_LADDER` LODs `4:3, 8:4, 16:5` + `--host-free`):**
  - `343_Warthog_15`, `ARI_Atom_13`, `FER_355Berlinetta_94`, `for_gt_05`, `FER_F12_13`, `FOR_SVTRaptor_12`, `ACU_RSXTypeS_02`, `fh1/ALF_8C_08`, `HEN_Velociraptor6x6_18`, `MER_G63AMG6x6_14`: **`0`** analytic continuous winding reversals across all real `f in [0, 1]`, **`0.00 / 0.00 / 0.00 mm`** ceiling / Z / lateral-X vertex violation across all `201` fractions (including all `100` half-step midpoints `0.005..0.995`), **`0.00 mm`** 101-fraction full-triangle tyre penetration, and **`0`** exact parent-link orphaned `-Y` underbody triangles.
- **Wall-clock performance (`ocean`, cold across all 4 masks `{4, 8, 16, 2}` at `port_car.FULL_LADDER` LODs `{4:3, 8:4, 16:5}`):**
  Measured separately with native `_accel` (`BodySkyBvh` loaded) vs pure-Python
  fallback (`DSFFORZA_NO_ACCEL=1`, `_accel.load() is None` asserted,
  `OPENBLAS_NUM_THREADS=1`):
  - **With native `_accel` (`BodySkyBvh`):** `671.3–2,085.7 ms/car` on 4-wheel
    cars (`fh1/ALF_8C_08` `671.3 ms`, `ACU_RSXTypeS_02` `1,223.8 ms`,
    `FER_F12_13` `1,325.1 ms`, `ARI_Atom_13` `1,417.4 ms`,
    `FER_355Berlinetta_94` `1,418.8 ms`, `for_gt_05` `1,575.9 ms`,
    `343_Warthog_15` `1,701.3 ms`, `FOR_SVTRaptor_12` `2,085.7 ms`; 6-wheelers
    `HEN_Velociraptor6x6_18` `2,281.0 ms`, `MER_G63AMG6x6_14` `2,290.8 ms`), of
    which the exact `f = 0` overhead `P_+` + 3D piercing checks take
    `9.0–63.1 ms` total across all 4 masks on 4-wheelers (`ARI_Atom_13`
    `9.0 ms`, `ACU_RSXTypeS_02` `10.7 ms`, `for_gt_05` `21.3 ms`, `FER_F12_13`
    `34.9 ms`, `FOR_SVTRaptor_12` `44.2 ms`, `FER_355Berlinetta_94` `45.5 ms`,
    `343_Warthog_15` `63.1 ms`).
  - **Pure-Python fallback (`DSFFORZA_NO_ACCEL=1`):** `8,957.0–10,019.0 ms/car`
    across all 4 masks (`ACU_RSXTypeS_02` `8,957.0 ms`,
    `FER_355Berlinetta_94` `10,019.0 ms`).
- **Full `1,480`-car roster sweep (`ocean`, `nice -n 19`, 24 workers, `393.6 s`, real `port_car.FULL_LADDER` LODs):**
  All `1,480 / 1,480` player cars evaluated (`759` stock FH4 **including both
  6-wheelers** `HEN_Velociraptor6x6_18` and `MER_G63AMG6x6_14` + `721` cached
  Xbox FH1/FM4; `24` non-player FH4 traffic zips skipped), **`0` car errors**:
  - **FH4 (`759` cars):** `m4` median `153` tris (`p90 = 227`, `max = 344`),
    `m8` median `109` (`max = 278`), **`q_bad = 0`**,
    **`analytic_rev = 0`** (analytic quadratic continuous winding across all
    real `f in [0, 1]`), **`orphan_u = 0`**,
    **`0 / 759`** full-triangle (surface + edges + vertices) tyre penetration
    across `101` fractions (`max = 0.00 mm`), **`0 / 759`** ceiling /
    front-rear Z / lateral X vertex poke-through across all `201` fractions
    (`101` integer steps + `100` half-step midpoints `0.005..0.995`,
    `max = 0.00 / 0.00 / 0.00 mm`).
  - **Xbox (`721` cars):** `m4` median `204` tris (`p90 = 266`, `max = 369`),
    `m8` median `124` (`max = 242`), **`q_bad = 0`**,
    **`analytic_rev = 0`**, **`orphan_u = 0`**,
    **`0 / 721`** full-triangle tyre penetration across `101` fractions
    (`max = 0.00 mm`), **`0 / 721`** ceiling / front-rear Z / lateral X
    vertex poke-through across all `201` fractions
    (`max = 0.00 / 0.00 / 0.00 mm`).
  - **6-wheelers:** `HEN_Velociraptor6x6_18` (`6` real hubs, `m4 = 163`,
    `m8 = 151`, `m16 = 165`, `enc = [True]*6`, `0.00 mm` 101-fraction
    full-triangle tyre & 201-fraction shell envelope, `q_bad = 0`,
    `analytic_rev = 0`, `orphan_u = 0`) and `MER_G63AMG6x6_14` (`6` real hubs,
    `m4 = 224`, `m8 = 153`, `m16 = 125`, `enc = [True]*6`, `0.00 mm`
    101-fraction full-triangle tyre & 201-fraction shell envelope, `q_bad = 0`,
    `analytic_rev = 0`, `orphan_u = 0`).
  - **Open-wheel / non-enclosed axles:** `92 / 1,480` cars (`71` FH4 + `21`
    Xbox) cleanly identified as non-enclosed on one or both axles, matching
    **`14 / 14`** benchmark cars and **`0`** cargo-bed cells on
    `FOR_SVTRaptor_12`.
- **10 paired BEFORE (`81e21c64`) vs AFTER builds (`7` FH4 incl. `HEN_Velociraptor6x6_18`, `2` Xbox `--host-free`, `1` Xbox `--legacy-host`):** All `20 / 20` packages pass `dsfcar.validate == []` and `upvh` lint (`0` problems), with `10 / 10` byte-identical `kind=1` DriverEye entries (`k1_eq=True`), `0` added `mask=1` shadow triangles, and `0` real-game (`D3DCULL_CW`) front/rear intact leaks on `FER_F12_13`, `for_gt_05`, `ACU_RSXTypeS_02`, `FOR_SVTRaptor_12`, `ARI_Atom_13` (`0 px` at `480 px/m` overhead and `400 px/m` `2°` front on `m4` and `m8`), `ACU_NSX_97`, and `ALF_8C_08` rear (`render_compare diff`: `ACU_NSX_97` `added side day 26%; trims side day 20%; trims front3q day 2%`, `ALF_8C_08 (leg)` `added side day 23%; trims side day 12%; added rear3q day 4%`, `ALF_8C_08 (hf)` `added side day 47%; trims side day 38%` plus `0 px` front-facing rear).

## Front engine-bay crush routing/clamping and detachable panel back-face linings

**Confirmed-static** across `7` paired FH4 `--host-free` builds, `2` paired
Xbox `--host-free` builds (`fh1/AUD_R8GT_11`, `fm4/ALF_BreraTi_09`), and a
`60`-car FH4 build + crush + timing survey on `ocean` (baseline `25df22a2`).

### 1. Front driving `engine*` routing (`damage/host.py`) and Forzavista front-bay `s12` clamping (`damage/inner_core.py`, `damage/geometry.py`)

- **Driving `engine*` sections (`host.section_rule`):** Routed to
  `("majority", (37, 38))` so front-half driving engine blocks bind to
  `FRONT_STRUCTURE` (`role 37`, fallback `38` if absent) and crush on frontal
  impact while mid/rear-engine sections stay on chassis (`role 38`).
- **Forzavista front-bay `s12` clamping (`inner_core.clamp_forzavista_crush`):**
  See [front bay crush routing and SLOD chrome](fh4-forzavista.md) for the
  `role 37`/`38` Z-centroid split and pure-metal SLOD chrome routing. Right
  after `vista.install(...)` in `DamagePlan.full_lod` (`mask == 4`) and
  `DamagePlan.exterior` (`mask == 2`), `clamp_forzavista_crush` clamps every
  newly installed `role 37` Forzavista submodel (tracked by monotonic `s.uid`,
  never `len()` slice or `id()`, so removing `self.coarse` never skips or
  aliases newly allocated submodels) against the cached `CoreEnvelope` /
  `_dense_crushed_shells` / `_crushed_shell_grids` bounds (`yc1_full`,
  `zf1_eff`, `x_side`, two-stage coarse-20 -> exact-100 slice dense
  containment over `f in {0.01..1.00}` comparing each slice `dense[k]` against
  `dense[0]` at the **same** `(px(f), py(f), pz(f))` cell and enforcing
  `z >= min(p0.z, env.z_front_firewall)` to eliminate discrete 5 cm cell-step
  `1/f` overshoot) and both raw and inflated front wheel cylinders
  (`mesh_fields._clamp_to_wheel_cylinders` plus float16 rounding back-off
  along `p1 -> p0`), leaving intact `p0` byte-identical and recomputing `s5`
  damage normal deltas via `_write_normal_deltas`. Clamped `s12` results are
  cached per `(field_key, raw_p0)` on `dmg._vista_clamp_cache` so `mask 2`
  reuses `mask 4` and only runs dense tightening on the delta vertices whose
  initial `p1` differs (cutting `AUD_S1_15` `mask 2` clamping from `1,090 ms`
  to `86.2 ms`).
- **Front tyre clearance & firewall containment:** `0.00 mm` newly entered
  raw and inflated front wheel-cylinder penetration at `f = 1` (after float16
  quantization), `0` vertices behind `min(p0.z, env.z_front_firewall)`, `0`
  vertices past rear bumper, and bounded `max(|p1 - p0|) <= 1.484 m` across
  all `7 / 7` paired FH4 cars (`AUD_S1_15`, `FER_355Berlinetta_94`,
  `FER_F12_13`, `for_gt_05`, `ACU_RSXTypeS_02`, `FOR_14_FiestaGRC_17`,
  `FOR_SVTRaptor_12`).

### 2. Single-sided detachable body-panel back-face linings (`damage/panel_backing.py`, `damage/geometry.py`)

Vanilla DSF (`dngvehicles.sp` hosts `266`, `227`, `189`, `139`, `251`, `150`)
explicitly authors inward-facing `GLOBAL_Chassis_Simple` (`TRIM`, stride 28,
`sky = 0.09`, verified `B == 0` dark mechanical `UV0` on `00122b73d1fa1227`)
linings on detachable exterior panels (`roles {4, 5, 31..36, 54, 55}`). Forza
body skins are frequently single-sided under `D3DCULL_CW`, making detached or
lifted panels transparent when viewed from behind.

- **Scope & hook points (`geometry.py`):** `append_panel_backfaces` runs right
  before `DamagePlan._merge(...)` in `full_lod` (`mask in {4, 8, 16}`) and
  `exterior` (`mask == 2`), never touching `kind = 1` DriverEye or `mask = 1`
  shadow entries.
- **Eligible panels & materials:** Restricted strictly to
  `BACKING_ROLES = frozenset({4, 5, 31, 32, 33, 34, 35, 36, 54, 55})` and
  opaque (`flag == 5`) structural body/trim materials (`PAINT`/`PAINT_LOD1`,
  `TRIM`/`TRIM_LOD1`, per-car `chassis`/`gloss<N>` via `GLOSS_PREFIX`),
  strictly excluding glass, lamps/emissive (`s9[2] > 0`), badges/decals/liveries,
  reflectors, mirrors, plates, wheels, chrome trim strips, `fh4_backing`,
  `vista`, and `inner_core` from emitting (while keeping `vista` liners and
  `fh4_backing` in each panel's opposing-triangle pool so already-lined
  hoods/trunks emit `0` redundant back-faces).
- **Exact geometric unbacked detection (`_find_unbacked_mask`):** Zero-fit
  inward ray-surface test casting from each candidate outer triangle centroid
  `c_T` along `-n_T` (`t > 1e-4` against the panel's existing opaque triangles,
  accelerated via C++ BVH4 `body_sky_bvh_create`/`ray_hits_bvh` with 20-step
  `t_max` bisection for ambiguous rays and exact vectorized Möller-Trumbore
  fallback). Skips `T` whenever the closest hit triangle `U` faces the
  opposite way (`dot(n_T, n_U) < 0` — pure geometric opposition, zero fitted
  distance or angle constants), eliminating `13–19.5%` double-emission behind
  deep `hoodliner`/`trunkliner` panels (`AUD_S1_15` `0 / 21` hood & `0 / 39`
  trunk; `FOR_14_FiestaGRC_17` `0 / 103` hood & `0 / 82` trunk).
- **Lockstep reversed-winding encoding (`_emit_backing_chunks`):** Reverses
  winding to `(i0, i2, i1)` with vertex normals `-normalize(cross(v1 - v0, v2 - v0))`
  so back-faces are 100% hardware back-face culled (`D3DCULL_CW`) from the
  front side (zero z-fighting), copies exact `(p0, s9, s12)` from outer
  vertices onto `TRIM` / `TRIM_LOD1` (stride 28, `sky = 0.09`, `UV_SUBFRAME`
  centre), recomputes `s5` damage normal deltas via `_write_normal_deltas`,
  chunks at `<= 65,535` vertices per submodel, and appends to `panel_subs[pair]`
  so both detachable per-panel MODL parts and merged `part 0` include the
  lining.

### Paired verification (`7` FH4 + `2` Xbox `--host-free` builds, baseline `25df22a2`)

All `18 / 18` packages pass `dsfcar.validate == []`, keep `kind = 1` DriverEye
byte-identical, and add `0` `mask = 1` shadow triangles. On Xbox,
`render_compare diff` reports **`2 changed (0 drawn differently, 2 alike),
0 unchanged`**. Detached-panel same-frame single-sided backside coverage
(`mask 4`, excluding `GLASS`) and inward-ray `role 4/5` double-emission behind
existing liners:

| Car | `dMDXN` `k0` / `k2` (B) | Back-face cov (`m4`, BEF -> AFT) | Emitted `m4` tris | Double-emit behind liner (`r4` / `r5`) |
| --- | ---: | --- | ---: | --- |
| `AUD_S1_15` (FH4) | `+129,024` / `+497,664` | `37.0% -> 92.6%` | `1,057` | `0 / 21` (`0%`) / `0 / 39` (`0%`) |
| `FER_355Berlinetta_94` (FH4) | `+71,680` / `+202,752` | `66.2% -> 97.1%` | `446` | `0 / 0` / `0 / 11` (`0%`) |
| `FER_F12_13` (FH4) | `+153,600` / `+714,752` | `47.9% -> 95.8%` | `1,089` | `0 / 13` (`0%`) / `0 / 3` (`0%`) |
| `for_gt_05` (FH4) | `+225,280` / `+575,488` | `54.7% -> 95.2%` | `2,171` | `0 / 343` (`0%`) / `2 / 296` (`0.7%`) |
| `ACU_RSXTypeS_02` (FH4) | `+292,864` / `+698,368` | `32.7% -> 96.8%` | `1,580` | `0 / 10` (`0%`) / `0 / 44` (`0%`) |
| `FOR_14_FiestaGRC_17` (FH4) | `+172,032` / `+583,680` | `50.0% -> 99.1%` | `1,297` | `0 / 103` (`0%`) / `0 / 82` (`0%`) |
| `FOR_SVTRaptor_12` (FH4) | `+387,072` / `+811,008` | `36.0% -> 96.6%` | `2,762` | `0 / 105` (`0%`) / `0 / 46` (`0%`) |
| `fh1/AUD_R8GT_11` (Xbox) | `+22,528` / `+22,528` | `86.0% -> 97.1%` | — | `0 / 0` / `0 / 6` (`0%`) |
| `fm4/ALF_BreraTi_09` (Xbox) | `+24,576` / `+71,680` | `82.5% -> 97.1%` | — | `0 / 5` (`0%`) / `0 / 0` |

### 60-car FH4 build, crush, tyre clearance, and timing survey (`ocean`, `16` workers, `110.4 s`)

Built `60` diverse stock `--host-free` FH4 player cars (the `7` named targets
plus `53` evenly spaced across all `707` stock player cars) end to end:

- **Validation & lint:** `60 / 60` OK (`0` errors, `upvh lint: ok`).
- **Front Forzavista `f = 1` containment (`51 / 60` cars with front bays):**
  - `verts < min(p0.z, env.z_front_firewall)`: **`0 / 51`** cars (`0` verts).
  - `past_rear` (`p1.z < rear_bumper_z`): **`0 / 51`** cars (`0` verts).
  - `f = 1` nose protrusion: **`0 / 51`** cars (`max = 0.00 mm`).
  - `max(|p1 - p0|)`: median `1.067 m`, `p90 = 1.281 m`, max `1.597 m`.
- **Front tyre cylinder clearance at `f = 1` (after float16 quantization):**
  **`0 / 51`** cars newly enter either the raw or inflated (`+TYRE_CLAMP_PAD`)
  front wheel cylinder (`0.00 mm` raw and `0.00 mm` inflated across all `51`
  front-vista cars; `FIA_DinoCoupe_69` and `ITA_Zerouno_18` halo vertices
  between raw and inflated cylinders also stop at `0.00 mm` raw penetration).
- **Panel backing (`m4`):** `60 / 60` cars emit back-faces (`m4` median
  `894` tris, max `2,762` tris — down `52%` from the `1,880`-tri centroid
  filter).
- **Wall-clock timing (`ocean`, 16 workers):** `clamp_forzavista_crush`
  `mask 4` (including the cached cold `CoreEnvelope` + `_dense_crushed_shells`
  build reused by `append_inner_core`) median `1,241.3 ms/car` (`p90 = 2,146.5 ms`,
  `max = 2,780.2 ms`), `mask 2` (delta-cached from `mask 4`) median
  **`113.3 ms/car`** (`p90 = 348.9 ms`, `max = 784.4 ms`);
  `append_panel_backfaces` (`m4 + m8 + m16 + m2` combined) median
  **`278.6 ms/car`** (`p90 = 715.9 ms`, `max = 2,383.1 ms` — `3.9×` faster
  than the `1,082.6 ms` spatial-hash pass).

## Front Wheel-Well, Behind-Fender Void Closure & `ID##_` Material Normalization (confirmed-static)

Diagnostic audits on `MER_XClass_18`, `FOR_SVTRaptor_12`, `JEE_Wrangler_12`,
`RAM_PowerWagon_17`, `AUD_S1_15`, and `FER_355Berlinetta_94` isolated four
independent geometric/naming defects that erased front wheel-well backing and
left a `252–339 mm` see-through void behind detached `fenderL` and below the
engine bay:

1. **Circular inboard wheel-well cavity exclusion from `x_side_*`
   (`inner_core.py:_inboard_wheelwell_side_mask`):** When outer panels
   (`fenderL`/`bumperF`) crush rearward or upward inside an enclosed front
   wheel-arch cutout, vacated `(y, z)` cells expose inboard chassis/frame rails
   (`role in {37, 38}`) sitting inboard of the tyre inner face
   (`sx * x < |w.hx| - w.half_width`), snapping `dense.x_side_pos` inward
   (e.g. `0.930 -> 0.523` on `MER_XClass_18`) and dropping up to `100%` of
   `arch_inboard_wall` (`32 -> 0`) and `41%` of `arch_drum`. Both
   `build_base_envelope` and `_dense_crushed_shells` now exclude only
   `role in {37, 38}` outward-facing samples strictly inboard of an enclosed
   wheel's tyre inner face (`sx * x < |w.hx| - w.half_width`) inside that
   wheel's circular arch opening
   (`(y - w.hy)^2 + (z - w.hz)^2 <= (_wheel_arch_radius(w, y_crown) + GRID_CELL)^2`
   and `y <= y_crown`). Exterior body/fender/hood/trunk/bumper panels
   (`role not in {37, 38}`) and open-wheelers (`enclosed == False`, e.g.
   `ARI_Atom_13`, `343_Warthog_15`) are never masked.
2. **Height-split front firewall grounded in the real footwell + `min(p0.z, ...)`
   crush bound (`inner_core.py:_compute_cabin_bulkheads`, `_front_firewall_z_arr`):**
   Pinning `z_front_firewall = max(ws_bound, interior_front_z + MARGIN_FIREWALL)`
   at all heights left a gap behind detached `fenderL` below the windscreen
   bottom (`ws_lo_y`) and falsely dropped rear wheel-arch vertices (`fw = 18`
   on `MER_XClass_18`, `fw = 22` on `RAM_PowerWagon_17`). Using global cabin
   `p98` alone for the lower firewall would cut through the frontmost 2% of
   interior vertices (the footwell/pedal box on `MER_XClass_18` and `AUD_S1_15`).
   `_compute_cabin_bulkheads` therefore computes `footwell_front_z` as the true
   maximum `z` of all lower interior points (`y < ws_lo_y - MARGIN_TOP`), and
   splits:
   - `z_front_firewall = max(interior_front_z, footwell_front_z) + MARGIN_FIREWALL`
     for `y < ws_lo_y - MARGIN_TOP` (strictly ahead of the actual footwell and
     pedals, derived from `parts.interior_pts` and `glassF` `parts.windscreen_pts`
     / `hf_boxes[8]`), and
   - `z_front_firewall_cowl = max(ws_bound, z_front_firewall)` at and above
     `ws_lo_y - MARGIN_TOP` (preserving windscreen sightlines).
   `_build_front_core` adds an explicit knot at `z_cowl`, caps deck, apron,
   and front wheel-well/outer-cap heights behind `z_cowl` at
   `ws_lo_y - MARGIN_TOP`, and emits the upper cowl step wall at the sampled
   `(z_ca, z_cb)` capped to `y_ceil_raw - MARGIN_TOP`. Every front-bay crush
   clamp helper (`_clamp_points_to_shell`, `_tighten_p1_once_dense`,
   `_clamp_vista_points_to_shell1`, `_tighten_vista_p1_dense`,
   `_retract_vista_out_of_wheels`) evaluates `_front_firewall_z_arr` at
   `np.maximum(p0[:, 1], crushed[:, 1])` so upward-buckling vertices never
   cross behind `z_front_firewall_cowl` at windscreen height, and every
   validator uses `min(p0.z, _front_firewall_z_arr(env, py))`.
3. **Full-height vertical `±X` side aprons anchored at `±x_well` & wheel-well
   floor/visibility rules (`inner_core.py:_emit_front_side_apron_col`,
   `_floor_y_at_well`, `_batch_filter_meshes`):**
   - Removed the horizontal `bay_y - MARGIN_BAY_FLOOR` cap from vertical `±X`
     side aprons (keeping it strictly on the horizontal `+Y` deck), anchored
     vertical side aprons on the continuous longitudinal wheel-well/bay wall
     (`col 2` / `col 6`, `±x_well`) instead of flaring outboard into fragile
     tapered/lifted bumper corners, conformed each vertical strip (`n_v = 3`
     fine / `2` coarse) to `_side_x_limit`, and coupled `in_tris` to `out_tris`
     via `underbody_of` unconditionally so no inward apron face floats after
     its outward twin is culled by intact visibility.
   - Restricted `_floor_y_at_well` in `_emit_front_side_apron_col` strictly to
     `z` slices within the front wheel-arch span (`|z - w.hz| <= r_well + GRID_CELL`),
     and made `_floor_y_at_well` always trust a finite local `y_floor(xin, z)`
     (never scanning across to low center axles/differentials/skidplates on
     high-clearance vehicles like `343_Warthog_15`, `FOR_SVTRaptor_12`, and
     `JEE_Wrangler_12`), scanning `[0..xin]` only when `y_floor(xin, z)` is
     missing (`inf`) and falling back to `max(car_lo, hub_y)` only when no
     finite floor exists at `z`.
   - Included steep overhead rays (`d_y > 0.85`) in `_batch_filter_meshes`'s
     `non_side_dirs` so vertical `(±1, 0, 0)` `is_arch` wheel-house walls are
     tested against top-down louver sightlines (eliminating `LAM_AventadorJ_12`
     rear louver leaks).
4. **`ID##_` material prefix normalization (`fh4_backing.py:_strip_id_prefix`):**
   Strips leading `^id\d+_` (case-insensitive) when matching `undercarriage*`,
   `frame`, `backfacinggeo`, and `RADIATOR_TOKENS` across `_mat_base`,
   `_return_source`, `_fender_shell`, `_free_fender_screens`,
   `_collect_kind_draws`, and `collect` (keeping raw `mat.name` for
   `model.backing_flags` lookup, and guarding `collect` with
   `fh4.role(kind, part, mat) is not None` so un-suppressed `ID##_backfacingGeo`
   is never double-drawn). Across all `731` player FH4 cars: `26` carry
   `ID##_undercarriage*` on `Fenders`, `3` carry `ID##_*radiator*` on
   `BumperF`, `34` carry `ID##_backfacingGeo`, and **`15` cars** immediately
   recover `962` stationary `front_struct_fh4` wheel-arch tub triangles
   (`0` cars lost); on `MER_XClass_18`, `ID09_undercarriage` is recognized and
   correctly rejected by the disjointness invariant because it shares vertices
   with the outer fender paint skin.

### Paired verification (`10` FH4 + `2` Xbox `--host-free` builds, baseline `e367fd6f`)

- **Package validation & lint:** `20 / 20` FH4 packages `dsfcar.validate == []`;
  `4 / 4` Xbox builds `upvh lint == 0 problems`.
- **Hard geometric invariants (`10 / 10` AFTER FH4 cars, `m4`):**
  - `201`-fraction outer-shell poke-through (`f = 0.00..1.00`): **`0.00 mm`**
    on all `10 / 10` cars.
  - Unfiltered exterior-panel poke-through at `f = 0.5` and `f = 1.0`:
    **`0.00 mm`** on all `10 / 10` cars.
  - `101`-fraction full-triangle tyre cylinder penetration: **`0`** triangles
    on all `10 / 10` cars.
  - Analytic continuous winding reversals over `f in [0, 1]`: **`0`** on all
    `10 / 10` cars.
  - Footwell / pedal-box intrusion (both procedural core and
    `clamp_forzavista_crush`): **`0`** vertices on all `10 / 10` cars.
  - Front core / wheel-well / outer-cap vertices above `ws_lo_y - MARGIN_TOP`
    behind `z_front_firewall_cowl`: **`0`** on all `10 / 10` cars.
- **Locked-camera shadow-free intact ClearDay exterior (`car_render`,
  `entry="full"`, `mask=4`, `6` views: `front`, `front3q`, `side`, `rear3q`,
  `rear`, `top`):** `0 px` intact exterior leaks on `343_Warthog_15`
  (`0/0/0/0/0/0`), `ARI_Atom_13` (`0/0/0/29*/0/0`, `*` = pre-existing nose core
  leak removed in AFTER), `LAM_AventadorJ_12` (`0/0/3/0/0/0`), `MER_XClass_18`
  (`0/3/193/11/0/0`, `top = 0 px`), `JEE_Wrangler_12` (`0/0/57/230*/218*/0`,
  `*` = hanging rear flaps removed in AFTER), `AUD_S1_15` (`0/1/71/0/0/0`),
  `for_gt_05` (`1*/0/68/0/0/0`), `RAM_PowerWagon_17` (`0/1/60/2/0/3*`),
  `FER_355Berlinetta_94` (`6/6/57/0/0/0`), `FOR_SVTRaptor_12` (`front = 0 px`,
  `rear = 0 px`).
- **Detached-panel see-through sky pixels (`hood + fenderL + fenderR + bumperF`
  removed, `mask 4`, `600×340` front-half side / 3/4 views) & front side-apron
  YZ area:**

| Car | `m4` tris | Side-apron YZ (`m²`) | Side sky px (BEF -> AFT) | 3/4 sky px (BEF -> AFT) |
| --- | ---: | ---: | ---: | ---: |
| `MER_XClass_18` | `252` | `1.249` (BEF `0.203`) | `2,487 -> 2,264` (`-9.0%`) | `4,313 -> 4,046` (`-6.2%`) |
| `RAM_PowerWagon_17` | `289` | `2.192` | `2,062 -> 1,891` (`-8.3%`) | `2,924 -> 2,895` (`-1.0%`) |
| `JEE_Wrangler_12` | `145` | `0.471` | `2,097 -> 2,058` (`-1.9%`) | `3,289 -> 3,262` (`-0.8%`) |
| `FER_355Berlinetta_94` | `332` | `1.068` (BEF `1.115`) | `2,543 -> 2,538` (`-0.2%`) | `5,651 -> 5,380` (`-4.8%`) |
| `FOR_SVTRaptor_12` | `120` | `1.195` (BEF `0.472`) | `1,167 -> 1,169` (`+0.2%`) | `2,018 -> 2,062` (`+2.2%`) |
| `AUD_S1_15` | `203` | `0.870` (BEF `0.535`) | `2,713 -> 2,816` (`+3.8%`) | `7,668 -> 7,566` (`-1.3%`) |
| `for_gt_05` | `70` | `0.408` | — | — |
| `LAM_AventadorJ_12` | `305` | `2.155` | — | — |
| `ARI_Atom_13` | `6` | `0.000` | — | — |
| `343_Warthog_15` | `149` | `0.090` | — | — |
