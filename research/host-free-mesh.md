# Host-free vehicle mesh: licence plates, crush (`s12`), and decal (`UV1`)

Updated: 2026-12-26 (Part of #903)

Static analysis of `Driver.exe` PC 1.04, all 198 shared `SSIC` GPU programs
(`GPCH`), both shared damage/dirt textures (`00122b6db3fa1227`,
`001251560b05e528`), and all 150 vanilla vehicles in
`out/vanilla/Install/dngvehicles.sp`, plus held-out validation across all 146
non-template crushable vanilla cars and the 48 vanilla/Forza pairs
(`handling_dsf.PAIRS`).

Together, these findings eliminate the two remaining mesh-level donor
dependencies in `--host-free` mode (`research/host-free.md`):

1. **Licence plate donor geometry (`src/dsfforza/convert/plates.py`):**
   implemented in this PR (`standard_plates()`, `synthesize_plate_mesh()`,
   `plan(..., host=None)`, `apply(..., host=None)`, and `plates plan --host-free`).
2. **Crush displacement (`s12`) & decal (`UV1`) fields:** exact confirmed-static
   shader/engine formulas and zero-donor derivation designs ready for the next PR.

---

## Part A — Vanilla DSF licence plates and host-free plate generator

### Vanilla plate anatomy across all 150 vehicles (confirmed-static)

Survey of every full (`kind 0`, MODL part 0 mask 4) and exterior (`kind 2`,
part 0 mask 2) vehicle in `out/vanilla/Install/dngvehicles.sp` (150 vehicles;
130 carry front + rear plates, 11 rear only, 1 front only, 8 none — trailers,
trucks, buggies):

- **No `GLOBAL_Licence_Plate` material exists in DSF.** Every vanilla plate
  draws from the shared 1024×512 DXT1 chassis atlas `00122b73d1fa1227` (`SSIC`,
  root entry 450) at `PLATE_UV = (0.4929, 0.8867, 0.5986, 0.9971)` (texels
  `505..613 × 454..510`, 108×57 = 1.90:1, "SAN FRANCISCO / REFLECTIONS / DRV SF"):
  - **Full entry (`kind 0`):** `GLOBAL_Chassis` (`001283358afd1027`, **139 / 153**
    plate submodels, GPCH passes `[14, 15, 2, 16, 17, 18, 19, 7]`), with rare
    uses of `GLOBAL_LOD_Chrome` (`a012f01306d57a2a`, 9) and
    `GLOBAL_Chassis_Simple` (`0012833b12fe1027`, 5).
  - **Exterior entry (`kind 2`):** `GLOBAL_Chassis_LOD1` (`10122b9653b14e2a`,
    **140 / 148** submodels, GPCH passes `[26, 27, 10, 28, 29, 30, 31, 32]`),
    plus `GLOBAL_Chassis_Simple_LOD1` (6), `GLOBAL_Chassis_Chrome` (1), and
    `GLOBAL_Chassis` (1).
- **Exact vertex buffer layout:** **148 / 153** full and **142 / 148** exterior
  plate submodels use **stride 32** with VDCL
  `((0, 4, 1), (8, 4, 8), (9, 4, 2), (5, 4, 6), (12, 4, 8))` (the remaining 5
  full / 6 exterior are stride 28 `GLOBAL_Chassis_Simple*` without UV1):
  - `s0` (`4 × int16`): car-space position × `4096` and baked sky term
    `s0.w / 4096` (median **`0.477`**, p10 `0.100`, p90 `0.586`).
  - `s8` (`4 × float16`): `UV0` covering `PLATE_UV` (median bounds
    `u = [0.4929, 0.5986]`, `v = [0.8867, 0.9971]`, upright outward: `u` grows
    towards `+x` on front plates and `-x` on rear plates, `v` grows downward) +
    `UV1` on the clean unscratched corner on **100 / 148** submodels
    (1,086 vertices: median **`(0.9836, 0.0119)`**, range `u ∈ [0.9702, 0.9995]`,
    `v ∈ [0.0002, 0.0235]`), and on the underlying bumper/boot tile on 48 / 148.
  - `s9` (`4 × uint8`): `(slot, model, lamp=0, 1)` bound to the panel carrying
    the plate — front bumper role `35` (519 / 545 tris), rear bumper `36` (292),
    chassis `38` (152), boot lid `5` (120).
  - `s5` (`4 × uint8`): spherical outward normal + full-damage angle deltas
    (`(128, 128)` when uncrushed).
  - `s12` (`4 × float16`): crushed car-space position matching the surrounding
    panel (median `0.251 m`, p10 `0.066`, p90 `0.502`), `w = 1.0`.
- **Geometry:** **120 / 142** plated vanilla vehicles use flat quads only
  (median 2 triangles per end; 921 face tris vs 192 bevel tris across all 150
  vehicles). Only 22 / 142 (including Desanne `266/267/268`) add thin bevel/edge
  triangles.

### Plate dimensions and heights: why Desanne `266` is an extreme outlier

| Cohort | End | Count | Width median (IQR, range) m | Height median (IQR, range) m | Aspect median | `rel_y` median (IQR) |
| --- | --- | ---: | --- | --- | ---: | --- |
| **All 150 vanilla** | Front | 131 | **0.2598** (0.2568..0.2944, 0.232..0.355) | **0.1230** (0.1183..0.1331, 0.101..0.164) | 2.15 | **0.1988** (0.165..0.244) |
| **All 150 vanilla** | Rear | 141 | **0.2603** (0.2593..0.2925, 0.226..0.460) | **0.1221** (0.1169..0.1345, 0.101..0.230) | 2.17 | **0.3248** (0.250..0.430) |
| Passenger cars only | Front | 112 | **0.2598** | **0.1229** | 2.11 | **0.2007** |
| Passenger cars only | Rear | 121 | **0.2598** | **0.1213** | 2.14 | **0.3342** |
| **Desanne `266` (old `--host-free`)** | Front | 1 | **0.3555** (#1 widest of 150!) | 0.1335 | **2.66** | 0.2206 |
| **Desanne `266` (old `--host-free`)** | Rear | 1 | **0.3604** (5th widest of 150) | 0.1409 | **2.56** | **0.2013** (low) |

Over 60% of vanilla vehicles cluster tightly in `0.255..0.265 × 0.115..0.125 m`.
Under `--host-free`, reading `plates.host_plates(stream, full)` from template
`266` Desanne gave every car the single widest, most stretched front plate in the
entire vanilla game (`0.3555 × 0.1335 m`, aspect `2.66:1` vs the atlas's `1.90:1`
and fleet median `2.15:1`) plus an unusually low rear height prior (`0.201` vs
fleet median `0.325`).

### Host-free plate API (`src/dsfforza/convert/plates.py`)

Derived directly from the 150-car vanilla measurements above (zero reads from any
donor host `MODL`):

- **Shared resource constants:** `PLATE_MATERIAL_FULL`,
  `PLATE_MATERIAL_EXTERIOR`, `PLATE_ATLAS_TEXTURE`, `PLATE_STRIDE = 32`,
  `PLATE_VDCL`, `PLATE_CLEAN_UV1 = (0.9836, 0.0119)`,
  `STANDARD_PLATE_SIZE = {"front": (0.2598, 0.1230), "rear": (0.2603, 0.1221)}`,
  `STANDARD_PLATE_REL_Y = {"front": 0.1988, "rear": 0.3248}`,
  `STANDARD_PLATE_SKY = 0.477`.
- **`standard_plates(ends=("rear", "front")) -> HostPlates`:** synthesizes a
  donor-free `HostPlates` specification with `body_y = (0.0, 1.0)` and `tilt = 0.0`.
- **`plan(..., host=None)` and `apply(..., host=None)`:** automatically use
  `standard_plates()` when `host` is `None` (zero donor MODL reads), tagging
  `report["plates"][end]["host"]["spec"] = "standard"`.
- **`host_plates(stream, vehc, *, fallback_standard=False)`:** 100%
  backward-compatible by default (`fallback_standard=False`); when
  `fallback_standard=True`, fills any end absent from a donor host from
  `standard_plates()`.
- **`synthesize_plate_mesh(p, *, lod=None, exterior=False, s9=(0, 0, 0, 1), uv1=PLATE_CLEAN_UV1, sky=None, crush_positions=None, material=None) -> PlateMesh`:**
  directly emits packed DSF stride-32 `VXDT` vertex bytes + `uint16` CCW outward
  `IXDT` index bytes (`encode_vertices_batch`), matching vanilla's exact shader
  material UID, `PLATE_UV`, `PLATE_CLEAN_UV1`, spherical `s5` normals, and `s12`
  crush positions without touching any donor `MODL`.
- **CLI:** `uv run dsff plates plan <car_dir> --host-free [--png out.png]` runs
  end-to-end with zero reads from `dngvehicles.sp`.

### 721-car roster comparison (`host_plates` vs Desanne `266` vs `standard_plates()`)

Full-roster offline comparison across all **721 / 721** cached FH1 + FM4 cars
(`0` errors, `0` below-ground clips across all three runs; `plates_survey`
metrics on LOD 1):

| End / Metric | Per-car `host_plates` | Desanne `266` (old `--host-free`) | **`standard_plates()` (0-donor)** | `standard` vs `266` |
| --- | ---: | ---: | ---: | ---: |
| **Rear** placed | 686 | 695 | **694** | -1 |
| **Rear** `pocket` / `recess` / `flat` / `forza-mesh` | 472 / 106 / 26 / 12 (616) | 473 / 81 / 20 / 13 (587) | **473 / 111 / 30 / 13 (627)** | **+40 real faces** |
| **Rear** `host` fallback | 70 | 108 | **67** | **-41 (-38%)** |
| **Rear** floating | 15 | 27 | **16** | **-11 (-41%)** |
| **Rear** corner off > 3 cm | 33 | 54 | **34** | **-20 (-37%)** |
| **Rear** across sections | 38 | 48 | **37** | **-11 (-23%)** |
| **Rear** over a badge / over a lamp | 7 / 1 | 5 / 4 | **6 / 2** | +1 / **-2** |
| **Rear** median gap / median worst corner | 4.72 / 6.1 mm | 5.34 / 7.6 mm | **4.69 / 6.0 mm** | **-0.65 / -1.6 mm** |
| **Front** placed | 648 | 719 | **719** | 0 |
| **Front** `recess` / `flat` / `forza-mesh` | 71 / 120 / 11 (202) | 40 / 68 / 13 (121) | **86 / 154 / 13 (253)** | **+132 (+109%)** |
| **Front** `host` fallback | 446 | 598 | **466** | **-132 (-22%)** |
| **Front** floating / corner off > 3 cm | 50 / 146 | 70 / 176 | 71 / 184 | +1 / +8 |
| **Front** over a badge | 0 | 8 | **3** | **-5 (-63%)** |
| **Front** median gap / median worst corner | 6.45 / 11.1 mm | 6.42 / 11.4 mm | **6.50 / 10.5 mm** | +0.08 / **-0.9 mm** |
| Below ground (front / rear) | 0 / 0 | 0 / 0 | **0 / 0** | 0 |

Replacing Desanne `266`'s oversized `0.355 × 0.134 m` / `0.360 × 0.141 m` donor
plates with `standard_plates()` (`0.260 × 0.123 m` / `0.260 × 0.122 m`, changing
707 front and 687 rear plates relative to `266`) more than doubles real front
recess/flat matches (`121 -> 253`), cuts rear floating by 41% (`27 -> 16`) and
rear corners off > 3 cm by 37% (`54 -> 34`), and matches or beats per-car
vanilla hosts on rear median gap (`4.69` vs `4.72 mm`) and both front and rear
median worst-corner gap (`10.5` vs `11.1 mm`, `6.0` vs `6.1 mm`) — with zero
reads from any donor `MODL`. Default `host_plates(stream, vehc)` stays 100%
backward-compatible for legacy host-based builds.

---

## Part B — Static & data RE of crush displacement (`s12`)

### 1. GPU vertex shader maths (confirmed-static, all 198 SSIC `GPCH` programs)

All 198 `GPCH` effects in `SSIC` (root entry 450) were disassembled via
`tools/re/gpch.py dump`:

- **55 of 198** vertex shaders declare `dcl_texcoord4` (`s12`, `float16x4`,
  HLSL `vec3DamagePos`).
- **`s12.w` is unread everywhere (`0 / 198` shaders).** Every instruction
  touching `texcoord4` across all 55 vertex shaders masks out `.w`
  (`mad r0.xyz, r0, -1/4096, v4` or `mad r0.xzw, r2.xyyz, -r0.x, v4.xyyz`).
  Direct3D 9 provides `D3DDECLTYPE_FLOAT16_4` (no 3-component half-float type),
  so `s12.w` is alignment padding: across all **1,355,774** vertices in all 150
  vanilla vehicles (`kind 0` mask 4), **1,355,704 (99.995%)** store `s12.w = 1.0`
  (the remaining 70 are zero-padded `0.0`).
- **Exact deformation formula (`GPCH 15` `FA8980C7`, `Vehicles_Functions.hlsl:505–631`):**
  Let `p = s0.xyz / 4096.0`, `data = g_v4PerPanelData[s9.byte1]`:

```hlsl
// UnpackData_VS (Vehicles_Functions.hlsl:505-518)
float iScratchOffset = trunc(data.w * 0.1);             // signed truncation toward 0
float fDamageOffset  = (data.w - 10.0 * iScratchOffset) - 0.5;
float fScratchOffset = iScratchOffset * 0.01 - 0.5;

float fDamage  = data.x - fDamageOffset * p.x;          // linear left/right gradient in car-space x
float fScratch = 2.0 * frac(data.y) - fScratchOffset * p.x;
float o4_y     = fDamage * g_hDecalDamageScale;         // dent brightness shading scale -> PS
float o4_z     = 2.0 * (1.0 - fScratch);                // scratch/shatter reveal threshold -> PS

// CustomVertexTransform_VS (Vehicles_Functions.hlsl:559-602)
float3 p_crushed = p + fDamage * (s12.xyz - p);         // exact lerp(p, s12.xyz, fDamage)

float4 angles    = s5 * (2*pi / 255.0) - pi;            // s5 in [0..255] -> [-pi, +pi]
float2 phi_theta = wrap_pi(angles.xy + fDamage * angles.zw);
float3 n_crushed = float3(
    sin(phi_theta.x) * sin(phi_theta.y),
    cos(phi_theta.x),
    sin(phi_theta.x) * cos(phi_theta.y)
);

// Panel rigid transform (slot = s9.byte0, 3 rows per slot in c0..c95)
float3 vPositionL = mul(g_PanelTransforms[3 * s9.byte0 .. +2], float4(p_crushed, 1.0));
float3 vNormalL   = mul((float3x3)g_PanelTransforms[3 * s9.byte0 .. +2], n_crushed);
```

- Across all 198 vertex shaders, `g_v4PerPanelData` reads ONLY `.x` (55 hits),
  `.y` (116 hits), and `.w` (110 hits); **`.z` is never read (`0 / 198`)**.

### 2. CPU `g_v4PerPanelData[64]` construction (`Driver.exe` 1.04, confirmed-static)

`g_v4PerPanelData` (parameter hash `[0x00F40108]`, uploaded at `0x00594E99`,
`0x008A5A77`, `0x008A6324`, `0x008A8235`, `0x008A86FE`, `0x008AA2DE`,
`0x008AA61F`) is built each frame by **`0x008A3410`**:

1. **Damageable panels (`0x008A3517..0x008A367D`, `type != 2, 7`, `record+0x1E >= 0`):**
   - Computes global progression `t = (byte[state+0x600] & 3) * 0.25 + vehicle_damage * 0.25`
     (`0x008A34B7..0x008A34F9`).
   - From the panel's damage state struct `edx` (indexed by UPVH body index `+0x1E`):
     - `d_L = (1 - t) * [edx+0x00] + t * [edx+0x08]` (crush at `x = -1 m`)
     - `d_R = (1 - t) * [edx+0x04] + t * [edx+0x0C]` (crush at `x = +1 m`)
     - `s_L = [edx+0x10]`, `s_R = [edx+0x14]` (scratch at `x = ±1 m`)
     - `crack = byte[edx+0x18]` (integer `0..3` — **glass crack band**, resolving
       the previously untraced CPU writer noted in `damage.md` / `vehicle-model.md`!)
   - Packs into `g_v4PerPanelData[record +0x2A]` (`0x008A3608..0x008A3675`):
     - `.x = 0.5 * (d_R + d_L)`
     - `.y = 0.25 * (s_L + s_R) + float(crack)` (so `floor(.y) = crack`, `2 * frac(.y) = 0.5 * (s_L + s_R)`)
     - `.z = 0.0` (never written, zero-initialized at `0x008A3450`)
     - `.w = 10.0 * trunc((0.5 * (s_L - s_R) + 0.5) * 100.0) + (0.5 * (d_L - d_R) + 0.5)`
   - Thus in the vertex shader, `fDamage(-1) = d_L`, `fDamage(+1) = d_R`,
     `fScratch(-1) = s_L`, `fScratch(+1) = s_R`!
2. **Wheels (`0x008A368B..0x008A3727`, `type == 2` or `7`):** writes wheel
   spin/blur factor via `0x008AB060` into `.y`.
3. **Suspension vertex morphing (`0x008A3731..0x008A380C`, roles `188..191`):**
   - Maps `role - 188` (`lea eax, [eax*4 - 0x2F0]`, `0x2F0 / 4 = 188`) to left/right
     wheel compression floats `[esi + wheel*4 + 0x4B4]`, multiplies each by
     **`10.0f`** (`[0x00DD6588]`), and writes:
     - `.x = 0.5 * (10*c_L + 10*c_R)`
     - `.w = 0.5 * (10*c_L - 10*c_R) + 0.5`
   - **Exact physical derivation of vanilla suspension `s12.y`:** Because the
     engine scales wheel compression by `10.0`, setting `s12.y = pos.y + 0.10`
     on outboard suspension vertices yields `pos.y' = pos.y + (10 * c) * 0.10 = pos.y + c`
     — exact **1:1 vertical suspension travel**! Measured across all 133 vanilla
     vehicles with moved suspension vertices, `s12.y - pos.y` is literally
     **`+0.1001 m`** median (`p10 = +0.0996`, `p90 = +0.1006`, inboard chassis
     mounts at `0.000 m`).

### 3. Forza source check (confirmed-static)

FH1 and FM4 vehicle archives (`*.carbin`, `nodamage.xds`) ship **intact geometry
only**: there is no damaged carbin or per-vertex crush morph stream (section
tails in `carbin.py` hold packed 10:10:10 tangent/bitangent vectors). Forza
computes mesh deformation procedurally on the Xbox 360 at impact time. Therefore
DSF's `s12` target positions are an authored/procedural DSF visual-deformation
field, not a field readable from Forza files.

### 4. 150-car vanilla `s12` crush anatomy (confirmed-static)

Across all 147 crushable vanilla vehicles (3 trailers have zero crush):

| Role | Panel | Vertices | Moved (>5 mm) | Median `dx_in` (m) | Median `dy` (m) | Median `dz` (m) | Median `\|d\|` (m) | p90 / length |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `35` | Front bumper | 104,593 | 100.0% | +0.000 | -0.000 | **-0.303** | 0.308 | 0.080 |
| `50/51` | Headlights | 68,296 | 99.6% | +0.000 | +0.017 | **-0.281** | 0.286 | 0.062 |
| `37` | Front structure | 134,850 | 73.5% | +0.000 | +0.000 | **-0.158** | 0.160 | 0.065 |
| `4` | Bonnet | 62,711 | 96.4% | +0.000 | **+0.077** | **-0.086** | 0.219 | 0.075 |
| `33/34` | Front wings | 58,204 | 84.5% | **-0.011** (flare out) | +0.011 | **-0.053** | 0.094 | 0.057 |
| `36` | Rear bumper | 62,699 | 98.5% | +0.000 | -0.008 | **+0.121** | 0.136 | 0.039 |
| `5` | Boot lid | 58,785 | 81.0% | +0.000 | **+0.035** | **+0.073** | 0.117 | 0.035 |
| `124` | Hatch / spoiler | 9,341 | 84.2% | +0.000 | **+0.029** | **+0.071** | 0.104 | 0.033 |
| `15/136` | Exhausts | 13,964 | 82.8% | +0.000 | -0.004 | **+0.090** | 0.104 | 0.029 |
| `38` | Chassis shell | 444,836 | 37.3% | +0.000 | +0.000 | +0.000 | 0.001 | 0.024 |
| `31/32` | Front doors | 100,875 | 45.0% | +0.000 | +0.000 | +0.000 | 0.004 | 0.004 |
| `54/55` | Rear doors | 31,318 | 52.1% | +0.000 | +0.000 | +0.000 | 0.004 | 0.004 |
| `188/190` | Suspension | 48,685 | 76.2% | +0.000 | **+0.100** | +0.000 | 0.100 | 0.021 |
| `8` | Glass | 15,197 | 5.3% | 0.000 | 0.000 | 0.000 | **0.000** | 0.000 |
| `40/41` | Mirrors | 34,504 | 18.3% | 0.000 | 0.000 | 0.000 | **0.000** | 0.000 |
| `1, 155/156` | Steering, hubs | 29,682 | 3.8% | 0.000 | 0.000 | 0.000 | **0.000** | 0.000 |

Local longitudinal deformation profiles along hinged panels (`z_frac = 0` at
hinge/door seam -> `1` at free nose/tail lip, normalized by car height `H`,
length `L`, width `W`):

| Local `z_frac` bin | Bonnet (`4`) `dy/H`, `dz/L` | Boot (`5`) `dy/H`, `dz/L` | Front wings (`33/34`) `dx_in/W`, `dz/L` |
| --- | --- | --- | --- |
| `[0.0 .. 0.2]` (hinge/seam) | `+0.0066`, `+0.0000` | `-0.0001`, `+0.0001` | `+0.0001`, `-0.0001` |
| `[0.2 .. 0.4]` | `+0.0765`, `-0.0047` | `+0.0053`, `+0.0002` | `+0.0000`, `-0.0019` |
| `[0.4 .. 0.6]` (mid-arch) | **`+0.1660`**, `-0.0204` | `+0.0248`, `+0.0048` | **`-0.0243`**, `-0.0239` |
| `[0.6 .. 0.8]` | `+0.1295`, `-0.0414` | `+0.0290`, `+0.0104` | `-0.0241`, `-0.0424` |
| `[0.8 .. 1.0]` (nose/tail lip) | `+0.0560`, **`-0.0662`** | **`+0.0422`**, **`+0.0267`** | `-0.0158`, **`-0.0518`** |

### 5. Held-out validation & host-free `s12` derivation design

Testing a compact zero-donor role-aware analytical crush field directly against
Desanne `266` role-NN (what `--host-free` uses today via `_remap_donor_s9_by_role`)
and zero crush across **all 146 held-out crushable vanilla vehicles** and **all
48 vanilla/Forza pair vehicles**:

| Method | All 146 held-out vanilla cars (median / mean 3D RMSE) | 48 vanilla/Forza pairs (median / mean 3D RMSE) |
| --- | ---: | ---: |
| Zero crush (`s12 = pos`) | 165.0 mm / 166.6 mm | 168.3 mm / 169.4 mm |
| **Desanne `266` role-NN** (current `--host-free`) | 117.4 mm / 145.2 mm | 111.0 mm / 113.3 mm |
| **Role-aware analytical (0-donor)** | **90.3 mm / 113.8 mm (-23.1%)** | **80.1 mm / 92.3 mm (-27.8%)** |

Per-role median 3D RMSE on the 48 vanilla/Forza pairs (`Desanne 266` -> `0-donor analytical`):
- Front bumper `35`: `138.0 -> 111.1 mm` (`-26.9 mm`)
- Rear bumper `36`: `118.7 -> 104.4 mm` (`-14.3 mm`)
- Bonnet `4`: `149.6 -> 98.2 mm` (`-51.5 mm`)
- Boot `5`: `172.6 -> 68.9 mm` (`-103.7 mm`)
- Hatch/spoiler `124`: `161.0 -> 80.1 mm` (`-80.9 mm`)
- Front wings `33/34`: `118.9 / 103.4 -> 85.9 / 81.2 mm` (`-32.9 / -22.2 mm`)
- Headlights `50/51`: `133.3 / 123.3 -> 106.3 / 83.7 mm` (`-27.0 / -39.6 mm`)
- Front structure `37`: `96.7 -> 77.4 mm` (`-19.3 mm`)
- Chassis `38`: `55.4 -> 41.8 mm` (`-13.6 mm`)
- Doors `31/32/54/55`: `22.1 / 19.1 / 38.9 / 28.3 -> 12.9 / 12.1 / 12.3 / 8.6 mm`
- Glass `8`: `0.4 -> 0.5 mm`

**Implementation blueprint for the next PR (`damage/crush.py` or `damage/core.py`):**
1. Compute the car's AABB `(lo, hi)` (`size = (W, H, L)`, normalized `pn ∈ [-1, 1]^3`)
   directly from the Forza body vertices (zero donor reads).
2. Evaluate the per-role displacement `delta(pos, role)`:
   - `35, 50, 51, 14`: `dz = -0.064 * L`
   - `37`: `dz = -0.060 * L * clamp((pn.z - 0.35) / 0.65, 0, 1)`
   - `4` (bonnet, local `zf = (z - z_min) / (z_max - z_min)`): `dy = +0.160 * H * sin(pi * zf)`, `dz = -0.066 * L * zf^1.5`
   - `33, 34` (front wings, local `zf`): `dz = -0.052 * L * zf^1.5`, `dx = +sign(x) * 0.020 * W * sin(pi * zf)`
   - `36, 15, 136`: `dz = +0.028 * L`
   - `5, 124` (boot/hatch, local `zf = (z_max - z) / (z_max - z_min)`): `dy = +0.042 * H * zf^1.2`, `dz = +0.027 * L * zf^1.5`
   - `38` (chassis): `dz = (-0.045 * L * clamp((pn.z - 0.55) / 0.45, 0, 1)^1.5 + 0.024 * L * clamp((-pn.z - 0.60) / 0.40, 0, 1)^1.5) * clamp((0.35 - pn.y) / 0.65, 0, 1)`
   - `188, 190` (suspension, if present): `dy = +0.10` (`1 / 10.0` canceling `0x008A3746`)
   - `8, 1, 40, 41, 155, 156, 31, 32, 54, 55`: `delta = (0, 0, 0)` (zero crush on glass, mirrors, hubs, steering; doors keep `0` or optional 4 mm inward dent)
3. Pass the synthesized `delta` through the existing rigid-panel seam pinning
   (`_seam_map`, `_pin_map`, `_pin_weight`) so paint seams stay shut under uneven
   impact gradients, write `s12 = (pos + delta, 1.0)`, and compute `s5[2:4]`
   normal deltas directly from area-weighted face normal rotation between intact
   and crushed triangles (already implemented in `damage/core.py`).

---

## Part C — Static & data RE of decal / dirt / scorch `UV1`

### 1. GPU pixel shader maths (confirmed-static, `GPCH 15 4056BE55`)

All 32-byte paint/trim/lamp shaders (`44 / 198` PS sample `g_samDirtinessDecalMap`,
`34 / 198` sample `g_samDecalNormalMap`; stride-28 glass shaders have **no UV1**
and instead shift `UV0.y` by `0.25 * floor(data.y)`) sample two 1024×1024 DXT5
`SSIC` textures at `v0.zw = UV1` (`Vehicles_Functions.hlsl:191–256, 723–755`):

1. **`g_samDecalNormalMap` (`00122b6db3fa1227`)** — *note: despite its name, it
   encodes scalar dent shading, bare-metal albedo, and two-stage scratch/shatter
   thresholds rather than tangent-space normals:*
   ```hlsl
   float4 dec = tex2D(g_samDecalNormalMap, UV1);
   // v3.z = 2.0 * (1.0 - fScratch) in [0..2]:
   float fScratchDamageInv = (v3.z >= 1.0) ? v3.z : 1.0;
   float fAlphaTintMask    = (v3.z >= 1.0) ? 1.0 : saturate(dec.a + v3.z);
   float fBlueTintMask     = saturate(dec.b + fScratchDamageInv - 1.0); // = saturate(dec.b + max(v3.z - 1.0, 0.0))
   float fDecalTintMask    = min(fBlueTintMask, fAlphaTintMask);
   // Light scratches (fScratch in 0..0.5) reveal where dec.b < 2*fScratch;
   // deep scratches / broken-lamp shatter (fScratch in 0.5..1) reveal where dec.a < 2*fScratch - 1.

   float fColourShift = 1.0 + 2.0 * saturate(v3.y) * (dec.r - 0.5);   // dent crease shading
   float bareMetal    = lerp(dec.g, dec.g * fColourShift * diff.r, fDecalTintMask);
   albedo             = lerp(bareMetal, painted_albedo, fDecalTintMask);
   specularScale      = diff.g * fDecalTintMask * fColourShift;
   ```
2. **`g_samDirtinessDecalMap` (`001251560b05e528`)** controlled by
   `g_vecDirtinessDecalControl = c27`:
   ```hlsl
   float4 dirtTex = tex2D(g_samDirtinessDecalMap, UV1);
   // Road dust (brown-tan RGB = (0.24763, 0.20449, 0.15682)):
   float3 dirtCol  = dirtTex.r * float3(0.24763, 0.20449, 0.15682);
   float  dirtMask = saturate(c27.z - dirtTex.a);           // 1 = clean, 0 = dusty
   albedo = lerp(dirtCol, albedo, dirtMask);

   // Scorch / burn / rust (dark charred rust-brown RGB = (0.08, 0.02, 0.0)):
   float burnFactor = dirtTex.b * c27.y;
   albedo = lerp(albedo, dirtTex.g * float3(0.08, 0.02, 0.0), burnFactor);

   // Specular suppression from both dirt and burn:
   specularScale *= 1.0 - max(dirtTex.a * c27.w, burnFactor);
   ```

### 2. CPU `g_vecDirtinessDecalControl` construction (`Driver.exe` 1.04, confirmed-static)

At **`0x008AAAEA..0x008AAB66`** (parameter hash `[0x00F40118] = 0xD2C46D9F`,
uploaded at `0x00594C43`, `0x008A5B13`, `0x008A61F6`, `0x008A83E3`, `0x008AAB61`),
from per-vehicle dirt scalar `dirt = [eax+0]` (`0..2`) and burn/char scalar
`burn = [eax+4]` (`0..1`):

```c
g_vecDirtinessDecalControl = float4(
    dirt,                         // .x (unused in GPCH 15)
    burn,                         // .y -> scales dirtTex.b scorch/burn
    2.0f - dirt,                  // .z -> dirtMask = saturate((2 - dirt) - dirtTex.a); clean = 2.0
    clamp(5.0f * dirt, 0.0f, 1.0f)// .w -> scales dirtTex.a specular kill
);
```

On the **clean unscratched corner** `(u > 0.95, v < 0.05)` (`(0.9836, 0.0119)`):
- `00122b6db3fa1227` has `R ≈ 124` (`R - 0.5 ≈ 0`, zero dent shading), `A = 255`
  (zero deep scratch/shatter).
- `001251560b05e528` has `B = 0` (zero burn/scorch) and `A ≈ 2` (virtually zero dirt).

### 3. 150-car vanilla `UV1` layout: exact orthographic planar projection (`R² = 0.99–1.00`)

Fitting `u ~ a*x + b*y + c*z + d` and `v ~ a*x + b*y + c*z + d` across every
non-lit, non-clean-corner panel of all 150 vanilla vehicles proves that vanilla
`UV1` is a **pure orthographic planar box projection** onto fixed tiles of the
1024×1024 atlas (`R² = 0.99–1.00` on every single panel role!):

| Role | Panel | Clean-corner share | Atlas tile `u0..u1` | Atlas tile `v0..v1` | Planar `R²_u` / `R²_v` | Exact projection axes `(u, v)` |
| ---: | --- | ---: | --- | --- | ---: | --- |
| `35` | Front bumper | 19.3% | `0.043 .. 0.488` | `0.017 .. 0.134` | **0.99 / 1.00** | `(+x, -y)` (front view) |
| `36` | Rear bumper | 11.3% | `0.503 .. 0.922` | `0.024 .. 0.123` | **0.99 / 1.00** | `(-x, -y)` (rear view) |
| `4` | Bonnet | 35.2% | `0.748 .. 0.958` | `0.164 .. 0.432` | **1.00 / 1.00** | `(-z, +x)` (top-down) |
| `5 / 124` | Boot / hatch | 50–79% | `0.382 .. 0.536` | `0.241 .. 0.435` | **0.99 / 1.00** | `(+z, -x)` (top-down) |
| `33` | Left front wing (`+x`) | 23.8% | `0.045 .. 0.372` | `0.807 .. 0.955` | **1.00 / 1.00** | `(-z, -y)` (left profile, bottom strip) |
| `31` | Left front door (`+x`) | 67.4% | `0.370 .. 0.672` | `0.807 .. 0.948` | **1.00 / 1.00** | `(-z, -y)` (left profile, bottom strip) |
| `54` | Left rear door (`+x`) | 60.0% | `0.409 .. 0.914` | `0.635 .. 0.786` | **1.00 / 1.00** | `(-z, -y)` (middle side strip) |
| `34` | Right front wing (`-x`) | 23.2% | `0.039 .. 0.372` | `0.461 .. 0.597` | **1.00 / 1.00** | `(-z, +y)` (right profile, top side strip) |
| `32` | Right front door (`-x`) | 67.8% | `0.370 .. 0.673` | `0.477 .. 0.614` | **1.00 / 1.00** | `(-z, +y)` (right profile, top side strip) |
| `55` | Right rear door (`-x`) | 61.2% | `0.418 .. 0.731` | `0.478 .. 0.750` | **1.00 / 1.00** | `(-z, -y/+y)` (top or middle strip) |
| `38` | Chassis shell | 64.0% | Above waist (`y_rel > 0.65`, roof 87%, upper pillars 87%): **clean corner** `(0.9836, 0.0119)`. Below waist: left/right rear quarters & sills project onto the left (`v=0.807..0.955`, `-y`) / right (`v=0.461..0.614`, `+y`) side strips (`u = 0.045..0.940` from nose to tail). | — | — | Waist-gated side profile |
| `37` | Front structure | **100.0%** | Clean corner `(0.9836, 0.0119)` | — | — | Clean corner |
| `40/41` | Mirrors | **89.0%** | Clean corner `(0.9836, 0.0119)` | — | — | Clean corner |
| `s9.byte2 > 0` | Lit lamps | — | `0.626 .. 0.669` | `0.264 .. 0.423` | **1.00 / 1.00** | `(+x, -y)` on bordered broken-lamp shatter tile (`x=631..694, y=201..445`) |
| `8` | Glass | — | Stride 28 — **no UV1** | — | — | Uses `UV0.y + 0.25 * floor(data.y)` |

**Why right-side `v` runs `+y` while left-side `v` runs `-y`:** Measuring
`001251560b05e528` (`DirtinessDecalMap`) directly explains the opposite vertical
signs across the side strips:
- **Top side strip (`v = 0.46..0.61`, right side `-x`, `v ~ +y`):** upper-`v`
  half (`v = 0.46..0.53`) has mean road-dirt alpha **`A = 67.3`** (`B = 17.4`),
  while lower-`v` half (`v = 0.53..0.61`) drops to **`A = 16.4`** (`B = 55.3`) —
  the strip is authored inverted relative to the lower two strips.
- **Bottom side strip (`v = 0.81..0.96`, left side `+x`, `v ~ -y`):** upper-`v`
  half (`v = 0.81..0.88`) has **`A = 12.4`** (`B = 187.4`), rising to
  **`A = 58.3`** (`B = 95.4`) in the lower-`v` half (`v = 0.88..0.96`).
- **Middle side strip (`v = 0.63..0.79`, `v ~ -y`):** upper-`v` half `A = 28.5`,
  lower-`v` half `A = 53.7`.

Mapping right-side panels with `+y` (low `y` -> `v = 0.46`) and left-side /
middle panels with `-y` (low `y` -> `v = 0.96` / `0.79`) puts heavy road dirt
(`A ≈ 54..67`) along the lower sills/rockers near the ground on **both** sides
of the car and keeps the upper beltline clean (`A ≈ 12..16`).

### 4. Held-out validation & host-free `UV1` synthesis blueprint

Validating the pure zero-donor per-role planar projector across all **146
held-out vanilla vehicles** and **48 vanilla/Forza pairs**:

- **Broken-lamp shatter-tile leaks on non-lit vertices:** **`0 / 415,514 (0.000%)`**
  (structurally impossible by construction — resolves #916 completely in host-free
  mode without even needing a bitmap filter!).
- **Per-role UV1 MAE across all 146 vanilla cars (48 pairs in parentheses):**
  - Bonnet `4`: `|du| = 0.017, |dv| = 0.012` (`0.019, 0.013`)
  - Front bumper `35`: `|du| = 0.038, |dv| = 0.033` (`0.034, 0.031`)
  - Rear bumper `36`: `|du| = 0.051, |dv| = 0.017` (`0.040, 0.015`)
  - Boot `5`: `|du| = 0.042, |dv| = 0.016` (`0.042, 0.016`)
  - Front wings `33/34`: `|du| = 0.035 / 0.034, |dv| = 0.051 / 0.049`
  - Front doors `31/32`: `|du| = 0.028 / 0.030, |dv| = 0.057 / 0.061`

**Implementation blueprint for the next PR (`damage/uv_synth.py`):**
1. No donor `Uv1Field` lookup, no `Grid` nearest-triangle queries, and no
   `_split_seams` chart-repair hacks needed (each panel role maps smoothly and
   continuously inside its own single atlas tile, so triangles never straddle
   two charts!).
2. Route every stride-32 vertex strictly by `(is_lit_lamp, role, normal, y_rel)`:
   - If `s9.byte2 > 0` (lit lamp): project onto the bordered broken-lamp shatter
     tile `u ∈ [0.626, 0.669], v ∈ [0.264, 0.423]`.
   - Else if `role in (37, 40, 41, 1, 155, 156)` or `is_plate` or
     (`role == 38` and (`y_rel > 0.65` or `|nx| <= 0.4`)): assign
     `PLATE_CLEAN_UV1 = (0.9836, 0.0119)` (roof, pillars, upper cabin, underbody,
     front structure, mirrors, plates stay unscratched!).
   - Else project linearly from the panel's bounding box (or car's longitudinal
     `z_rel` for role-38 lower sides) into that role's exact atlas tile from the
     table above.
3. Combine with Part B's zero-donor `s12` + `s5` synthesis to remove
   `_remap_donor_s9_by_role` and all donor `MODL` vertex-buffer reads from
   `--host-free` mode completely.
