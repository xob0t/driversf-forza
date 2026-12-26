# Vehicle model format (VEHC -> MDXN/NONR)

Updated: 2026-12-25

Decoded from `Saloon 15` (ASYM Desanne, spool ID 266, VEHC 3–5) with
`src/dsfforza/formats/vehicle_mesh.py` and verified across all 150 vanilla vehicles.
DSF's chunked MDXN differs from DPL's flat `MGX` blob read by DSCript. Every resource
is identified and referenced by a 64-bit UID (8 bytes, stored as-is).

## The three VEHC entries per vehicle (confirmed-static)

| Kind | Spool ID | Contents | MODL LOD masks |
| --- | --- | --- | --- |
| 0 | N | full car: 32 parts (body, doors, hood, bumpers, wheel…), 243 submodels, sound, handling, hierarchy, paint | 4, 8, 16, 1 |
| 1 | N+1000 | **interior**: cabin, seats, dashboard, steering wheel | 64 |
| 2 | N+2000 | clean **exterior**: one body plus movable parts, no separate damage parts | 2 |

Across the fleet, every kind-0 MODL uses masks `{1, 4, 8, 16}` and every kind-2 MODL uses
only mask `2`, with 3–9 non-empty parts (87 vehicles have 5, 54 have 6). The extra exterior
parts are the movable ones, linked via UPVH LOD links: on the Desanne, exterior part 1 is
rear suspension (UPVH record 63, role 190, full part 6), part 2 front suspension (record 31,
role 188, full part 21), part 3 gauge-cluster part (record 26, role 185), part 4 the wheel
(all four wheel records). Bumpers, bonnet and boot sit inside exterior part 0 and carry full
panel bindings (semantic 9) and crush targets (semantic 12), so the clean exterior deforms
and hinges like the full entry (`damage.md`).

SSLP slot capacities (35 / 2 / 2) match this: only the player's car (and possibly a Shift
target) loads interior and exterior (`VehicleLodSpooler.IsInteriorLoaded/IsExteriorLoaded`
are both true for a driven car). LOD masks `4/8/16` are detail levels, `1` shadow, `2`
exterior, `64` interior.

## Geometry (confirmed-static)

Inside `VEHC/MDXN/DRSP`:

```text
VXCK  vertex buffer
  VXHD  {u64 uid, u32 vertex_count, u32 stride}
  VXDP  u64[] UIDs of resources depending on it (submodels)
  VXDT  vertices, vertex_count * stride bytes
  VDCL  {u32 count, count x {u32 semantic, u32 components, u32 type, u32 name_hash}}
IXCK  index buffer
  IXHD  {u64 uid, u32 index_count, u32 index_size=2, u64 ?}
  IXDP  u64[] dependent UIDs
  IXDT  u16 indices, triangle lists
SBMC  submodel
  SBBH (0x48, v4) {u64 uid, u64 material_uid, u64 vertex_buffer_uid, u64 0,
                   u32 base_vertex, u8[12] 0, u64 index_buffer_uid,
                   u32 first_index, u32 index_count, u64 0}
                  (+0x18 is 0 in all 43,790 vanilla SBBHs; the engine
                  reads it as a second vertex stream UID, `upvh.md`)
MDID  u64[] all renderer resource UIDs in the package
```

VDCL element types:

| Type | Component |
| ---: | --- |
| 1 | int16 |
| 2 | uint8 |
| 6 | uint8 (packed normal/tangent) |
| 8 | float16 |

Semantics (in buffer order):
- **0 (position, 4 x int16):** `metres = int16 / 4096` (body buffer spans ±1.04 x ±0.76 x
  ±2.57 m on the Desanne, matching the MODL box). Body parts are stored in car space; the
  20-byte wheel buffer is centred on the origin (±0.13 m wide, 0.33 m radius).
  - **4th int16 = baked sky-light / AO term, 0–4096 = 0–1** (confirmed-static & runtime).
    Correlates 0.61 with `(1 + n_y) / 2` (mean w rises 0.06 facing down -> 0.34 sideways ->
    0.64 facing up, lower in wheel wells/under dash). Vanilla medians: full 0.45, exterior
    0.41, interior 0.21; needles and wheel-blur discs carry 4096. Zero leaves paint and
    cockpits near-black in game. `forza2dsf.vertex_sky` writes Forza's AO byte
    (`forza-materials.md`) times `0.25 + 0.55 * (1 + n_y) / 2` (converted medians 0.42–0.48
    exterior, 0.20–0.25 interior).
- **8 (2 or 4 x float16):** UV0, plus UV1 (damage scratch decal, `damage.md`) in 32-byte
  buffers. In the interior's stride-20 needle buffer, component 2 is the gauge ID.
- **9 (4 x uint8):** hierarchy binding `(UPVH record +0x34, record +0x2A, light index, 1)`,
  with `(0, 0, 0, 1)` for the chassis (`cockpit.md`, `damage.md`).
- **5 (4 x packed uint8):** normal polar/azimuth angles plus full-damage deltas (`damage.md`).
- **12 (4 x float16):** fully crushed position `(x, y, z, 1.0)`; shader draws
  `lerp(pos, s12, fDamage)` (`damage.md`). Equals rest position where uncrushed (~1/3 of
  vertices, glass, cabin).

### Exterior materials (confirmed-static)

Vanilla clean exterior entries use `_LOD1` shared materials (`GLOBAL_Chassis_LOD1`
`10122b9653b14e2a` in 149/150 vehicles, `GLOBAL_Chassis_Simple_LOD1` `10122b97…` in 149,
`GLOBAL_Glass_LOD1` `10122b99…` in 145, `GLOBAL_Tyre_LOD1` `10122b9b…` in 150). Program 26
(`_LOD1` paint) is program 27 without damage terms and with the same Fresnel. Converted
exteriors match vanilla via `forza2dsf.SHARED_EXTERIOR` (same strides and MODL flags).

## Glass

Confirmed-static unless noted.

- **Shared materials & texture:** `GLOBAL_Glass` (`001283369afd1027`), `GLOBAL_Glass_LOD1`
  (`10122b9953b14e2a`), and `GLOBAL_Glass_LOD5` (`0012cc8576953429`, interiors), MODL value
  7, stride 28. All three sample `g_texDiffuseMap` `00122b77dffa1227` (SSIC, DXT1, 512 x
  1024). `GLOBAL_Glass_LOD5` is much more reflective than exterior glass
  (`g_hReflectionAmount` 1.0, `g_hReflectionFresnelBias` -0.5, `g_hSpecularPower` 150 vs
  `GLOBAL_Glass` 0.25, -0.1, 1500; render states: `rs_alphablendenable` 1, `rs_zwriteenable` 0,
  `rs_cullmode` 0, `SortMode` 1).
- **UV bands:** 99.2% of 585,632 vanilla glass vertices keep UV0 `v <= 0.26`. The texture's
  four `v` bands encode damage states: `0–0.25` clean, `0.25–0.5` light cracks, `0.5–0.75`
  heavy cracks, `0.75–1` shattered with holes.
- **Shader band selection:** `GLOBAL_Glass` programs 47 & 50, `GLOBAL_Glass_LOD1` program
  55, and `GLOBAL_Glass_LOD5` programs 61 & 63 are damage-aware (programs 46, 49, 51, 52,
  60, 62 pass UV0 unchanged and read only s9 byte 0):
  ```text
  v'   = v + 0.25 * floor(g_v4PerPanelData[s9.byte1].y)   // crack state 0..3
  pos' = lerp(pos, s12, fDamage)
  ```
  The pixel shader `texkill`s texels with `blue < 0.01` (band-3 black regions become holes),
  scales diffuse by red, reflection/specular by green, and sets alpha to
  `max(blue, specular * green)`. Vertex shaders for programs 61/63 read position xyz only
  (sky term ignored), plus UV0, s9, normal (s5), and s12. What raises `.y` on the CPU side
  (including occasional spawn-time cracks seen on vanilla and converted cars alike) is
  untraced.

### Clean-band layout (v 0–0.25)

| Region | Content | Used by |
| --- | --- | --- |
| u 0.12–1, v 0–0.125 | flat `(13, 233, 192)` | exterior windscreen and door glass |
| u 0.17–0.62, v 0.13–0.23 | rear-window defroster lines on flat colour | exterior rear window |
| u 0–0.12, v 0–0.06 | grey smear, mean `(57, 139, 90)` (alpha 0.35, reflective), same in bands 0–2, hole in band 3 | interior surface: 9% of triangles, 64–97% of area |
| u 0–0.12, v 0.06–0.125 & u 0.06–0.12, v 0.125–0.25 | flat black `(13, 0, 0)` (discarded in bands 0–2); band 3 dull smear (upper) & bright streaky shards `(94, 189, 173)` (lower) | interior rim shards (state 3 only): 66% of triangles, 3–34% of area |
| u 0–0.06, v 0.125–0.25 | dark red `(66, 0, 0)` (discarded in band 0); streaky (`blue ~170`) from v 0.18 down in band 1 and all band 2; black in band 3 | interior crack lines (rows 0.18–0.25 in states 1–2, 0.125–0.18 in state 2 only): 9% of triangles |

### Exterior panel slots and conversion

Vanilla maps each exterior window to its own slot so cracks and band-3 holes (72–84% hole,
100% in the middle, shattered rim) fit the frame:

| Slot | Band-0 rect (u, v) | Band-3 hole (u, v - 0.75) | Vanilla use |
| --- | --- | --- | --- |
| windscreen | 0.13–0.665, 0–0.125 | 0.18–0.64, 0.012–0.108 | windscreen (u along +x, v down) |
| side front | 0.67–1, 0–0.125 | 0.70–0.97, 0.014–0.107 | front door glass (u along -z), headlight covers |
| rear | 0.17–0.62, 0.125–0.25 | 0.16–0.63, 0.138–0.233 | rear window (u along ±x), defroster lines in band 0 |
| side rear | 0.67–1, 0.125–0.25 | 0.70–0.98, 0.137–0.237 | rear door and quarter glass |

**Converted exterior glass (`src/dsfforza/convert/glass.py`):** Each window is classified by
Forza section (`glassF`, `glassR`, `glassLF/RF`, `glassLM/RM/LR/RR`, `glassT`, lamp covers
by section or `glass`/`lights_glass` outside window sections, else facing/position) and
given planar UVs filling `glass.SLOTS` (windscreen `0.135–0.665, 0.006–0.122`; side front
`0.672–0.994, 0.006–0.122`; rear `0.17–0.62, 0.128–0.244`; side rear `0.672–0.994,
0.128–0.244`). Frames are computed from all of a section's glass triangles so per-panel
damage calls agree. `glass.check` (in `upvh.py lint` and `port_batch`) rejects exterior
glass outside `v 0–0.25` or straddling slots.

**Glass panel binding:** Vanilla binds windscreen `(0, 5)` (record 29, role 8), rear window
`(0, 20)` (record 61, role 8), door glass to doors, lamp glass to lamp records, and some
quarter/sunroof/hatch glass to chassis `(0, 0)` (63 vanilla vehicles, 19,222 triangles).
Converted glass binds to the chassis unless `--damage` (maps `glassF`/`glassR` to host
role-8 records, side glass to doors) or `--glass-links` (windscreen/rear only).

### Interior glass

Vanilla layout confirmed-static; converted result confirmed-runtime. Vanilla interiors
(150 surveyed: 237,817 of 240,822 triangles lie inside one block of the `u 0–0.125` strip;
143 interiors have crack+shard layers, 6 have no glass) build each window in three layers
bound to the window's panel record (`s12 = position` on windscreens, texture-only damage):

| Layer | Texture (u, v band 0) | Geometry | Visible in |
| --- | --- | --- | --- |
| surface (`smear`) | `0–0.125, 0–0.0625` (0.03–0.08 UV/m) | whole side/rear windows; windscreen only along top (~20%) and pillars, open centre | states 0–2 |
| `crack` | `0–0.0625, 0.125–0.25` (0.02 x 0.013 patches) | 3 mm wide fins in 2–6 cm segments rooted at rim (windscreen 0.75–1.7 m state 1 + 0.6–1.2 m state 2) | rows 0.18–0.25: states 1–2; 0.125–0.18: state 2 |
| `shard_dull` / `shard_bright` | `0–0.125, 0.0625–0.125` / `0.0625–0.125, 0.125–0.25` | jagged rim clusters (windscreen 600–900 slivers, doors 70–220) | state 3 |

Share of each 64-texel strip block surviving `texkill` (`blue >= 0.01`) by state:

| Block | u | v (band 0) | State 0 | State 1 | State 2 | State 3 |
| --- | --- | --- | --- | --- | --- | --- |
| surface (smear) | 0–0.125 | 0–0.0625 | 1.00 | 1.00 | 1.00 | 0.01 |
| shard_dull | 0–0.125 | 0.0625–0.125 | 0.04 | 0.03 | 0.04 | 0.96 |
| crack | 0–0.0625 | 0.125–0.25 | 0.01 | 0.55 | 1.00 | 0.00 |
| shard_bright | 0.0625–0.125 | 0.125–0.25 | 0.01 | 0.03 | 0.09 | 0.94 |

**Converter (`glass.InteriorGlass` when `glass_rect=INTERIOR_GLASS_RECT`):**
- **Surface:** Planar, isotropic UVs in `SMEAR_RECT` (`u 0.012–0.108, v 0.008–0.052`).
  Windscreens >= 0.3 m² cut out `WINDSCREEN_OPEN` (`s 0.06–0.94`, `t < 0.22`). Side glass
  behind the driver's eye uses exterior slots instead (below).
- **Cracks and shards:** Copied from the best-matching vanilla donor window
  (`glass.donor_library`, #459; previously host-only). Every triangle landing on the window
  is kept (no driver-eye visibility culling; rear windows keep their layers). Procedural
  shard generation was removed (#459: generated 17 mm comb teeth vs vanilla 3 mm irregular
  rim clusters).
- **Lexan pairing (#411):** Where a cockpit carbin names `glass<suffix>` and the body names
  `lexan<suffix>` (e.g. MC12), `interior_glass_skin` inherits the lexan panel binding.
- **Lint (`glass.check`):** Every interior triangle must lie inside one strip block (or one
  exterior slot), and any interior with surface glass must have crack/shard triangles unless
  no window qualifies (`port_batch.plain_glass`). In-game results: `cockpit.md`,
  "Cockpit glass damage".

### Broken glass moves in pieces

Confirmed-static (#459, #623). Across 150 vanilla interiors there are 130 distinct
windscreen sets and 5,789 pairs sharing >= 100 triangles (matched by UV triple) with median
move >= 5 mm. DSF transfers crack/shard geometry between cars as **rigid pieces** (connected
components of shared vertices, median 21 pieces per windscreen): shared vertices stay shared
(spread median 0.0, p99 1.1 mm) and piece rigid-fit residual is 2.4 mm median (p90 11 mm).
Moving triangles independently tore shared vertices apart (median 5.7, p90 29, p99 120 mm;
affected 2,406 of 2,424 windows on 683 roster cars) and fanned shards into spiky stars.

**Placement rule (`glass._pieces`, `glass._carry`):** Each piece's centroid moves to the
same direction from the window box centre (in units of box half-extents so corners map to
corners) and the same depth in metres inside the 2°-binned rim (`_Rim`), turning rigidly
with the direction change (shape residual 2.6 mm median, p90 15 mm; 0 torn vertices after
fix). Pieces whose depth passes a smaller window's centre are dropped.

**Vertex sharing (`PIECE_STEP`):** Interior int16 positions quantise to `1/4096 m` (0.24 mm,
`vehicle_mesh.POSITION_SCALE`). Tested on the 5,789 vanilla windscreen pairs:

| Corner pair on window A | Pairs | In-plane spread on B (p50 / p90 / p99) | > 5 mm apart on B |
| --- | --- | --- | --- |
| bit-identical | 7,409,923 | 0 / 0 / 0 mm | 0.2% |
| 1 step (0.24 mm) | 67,437 | 0 / 0.26 / 0.53 mm | 0.5% |
| 2 steps | 17,568 | 0 / 0.60 / 112 mm | 2.8% |
| 3 steps | 8,978 | 0 / 1.2 / 193 mm | 3.1% |
| <= 0.5 mm in plane only: crack over shard | 3,630 | 84 / 1,002 / 1,275 mm | 95% |
| same: crack over crack (3 mm normal sep) | 69,849 | 0.62 / 1.5 / 3.2 mm | 2.2% |
| same: shard over shard (3 mm normal sep) | 5,460,853 | 0.32 / 0.79 / 2.7 mm | 0.6% |

Two corners belong to the same vertex iff every coordinate differs by at most 1 int16 step
(`PIECE_STEP`, giving 4,654 pieces across 528 vanilla windows; planar tolerance wrongly
merged overlapping crack and shard layers).

### Crack and shard fins

Confirmed-static and confirmed-runtime (#625). Vanilla `crack` and `shard_bright` triangles
are **fins** standing nearly perpendicular to the glass (`|cos|` to window normal 0.02–0.35
median, standing 0–6 mm outward; `shard_bright` forms extruded slabs with consistent wall
height 3.0–5.2 mm per window and `shard_dull` as the flat bottom face, except on 147's
windscreen where `shard_dull` forms the walls). Flattening every vertex onto the converted
glass collapsed fin area by 5–10x (e.g. M5 crack 87.5 -> 13.9 cm², shard_bright 134.8 ->
23.0 cm²), rendering only faint outlines in game.

**Rule (`glass._fin_heights`):** Each host vertex keeps its outward height along the window
normal above the nearest corner it shares a triangle with (0 if that corner is not lower),
and is offset that far outward from the lifted surface. Verified against local-glass-normal
edge drop (> 45° edge, > 0.5 mm drop) across 140 vanilla interiors (518 windows, 541,737
crack + shard_bright vertices: 267,965 tops, 273,772 roots):

| Metric | Old 1 cm grid floor (58977a25) | Fin root (`_fin_heights`) |
| --- | --- | --- |
| off by > 0.5 mm | 237,201 (44%), p50 1.5 / p95 7.8 / max 170 mm | 5,651 (1.0%), p50 2.8 / p95 4.6 / max 24 mm |
| roots raised > 0.5 mm | 119,376 (p95 7.7 mm) | 2,954 (p50 2.5 / p95 4.0 mm) |
| tops left at 0 | 136 | 2,016 (0.75%, p50 3.1 / p95 4.8 mm) |
| height > 10 mm | 10,831 (wrapping windscreens) | 15 |

Remaining misses are narrow shard tips whose top edge is shorter than the wall height (at
most 33–45/window on 200/203/258 side glass) and rare corners far along steeply wrapping
pillars (error <= nearest-corner distance x glass tilt). Confirmed in game: restored frosted
clusters and thin grazing crack lines matching vanilla.

### Crack and shard normals

Confirmed-static (#625). Vanilla stores each crack/shard triangle's own winding normal in
semantic 5 (dot >= 0.9 with winding normal on 99.3% of crack, 97.9% of shard_dull, 94.0% of
shard_bright vertices across 144 interiors; on 147's windscreen two thirds of shard_dull
face inward). Overwriting them with the glass outward normal dropped agreement to 0.00–0.68.

**Rule (`glass._turn_normal`):** Preserve the host vertex normal, turning its components in
the host window frame with the piece into the converted window frame (flipping if frame
handedness differs; host triangles without normals fall back to winding normal). Agreement
rises to crack 0.87–0.98, shard_bright 0.55–0.97, shard_dull 0.57–0.95 (vanilla 0.57–1.00).

### Which vanilla window a converted window takes its set from

Confirmed-static and confirmed-runtime (#459, #628). Vanilla crack/shard sets belong to
individual windows, not cars: pairs sharing 80%+ windscreen triangles are copied interiors
(sharing rear 12/12, side 15/22 & 14/16), whereas pairs with an adapted windscreen set
(50–80% shared) share rear sets in only 8% (17/204) and side sets in 9–10%. No vanilla
interior reuses one set on two windows.

Presence across 150 vanilla interiors (147 with `cockpit.head_camera` eye z):

| Window | With set | Without set |
| --- | ---: | --- |
| windscreen | 143 | 0 (161's sole interior pane `(2, 2)` is its hardtop rear window; its exterior windscreen `(0, 6)` has no interior `GLOBAL_Glass_LOD5` mesh; 6 interiors have no glass) |
| rear window | 117 | 21 (10 smear-only, 11 exterior slot) |
| side glass reaching or ahead of eye z | 267 | 19 (18 passenger-side on 17 cars, 15 smear-only, 3 exterior slot) |
| side glass wholly behind eye z | 2 | 72 (66 exterior slot, 4 smear-only, 2 other) |
| single record holding both quarter lights | 1 | 39 |

Because Forza section names vary (`glassLM` is the door on cars with vent windows like V8
Vantage '77 and Barracuda '68: `glass*F` ahead of eye on 1,094/1,094, `glass*R` behind on
871/905, `glass*M` ahead on 133/280), eligibility uses eye position (`Donors.eye_z`).

**Rule (`glass.donor_library`, `glass.mismatch`, `InteriorGlass._kind`, `_match`):** All 527
single-pane vanilla donor windows (143 windscreen, 112 rear, 142 left side, 130 right side;
previously 113 rear / 129 right before #856, 141 windscreen / 115 rear before #855, and 117
rear / 141 left / 128 right before #775) form the donor pool. Each converted
windscreen, rear window, or side window whose front edge is at or ahead of `Donors.eye_z`
picks the donor of its kind/side minimising the RMS corner move
`sqrt(mean(|d|^2 + 2(1 - cos phi) * mean|r|^2))` relative to box centres (best pairs first,
each donor used at most once per car). Side glass behind the eye and roof glass take none.

**Overlay-only vanilla windows (`HostWindow._pane_tris`, `_build_host_window`, #856):** Across
all 150 vanilla interiors (682 `HostWindow`s), 9 `ov > 0` windows lack `"surface"` smear
triangles: 5 carry interior exterior-slot glass (`196 (8, 9)/(10, 11)`, `201 (0, 17)/(0, 19)/
(12, 18)`), 2 are overlay-only with no exterior glass (`231 (0, 0)` rear, `278 (7, 9)` side),
and 2 are overlay-only with exterior glass on the same panel record — vanilla Cobra `248`'s
right and left wind-wings (`(0, 4)`, 82 tris; `(0, 6)`, 101 tris; each 60 exterior tris on
`side_front`/`side_rear` with `ext_proj=(0.165, 0.061, 0.055)`). Because `host_windows()`
classified `HostWindow.sideways` on `self.tris` alone (perpendicular crack/shard fins) before
attaching `exterior`, `248 (0, 4)` (`int_proj=(0.0042, 0.0039, 0.0046)`, `az > ax`) entered
the `"rear"` donor pool framed along `x` with its 32 edge-strip exterior triangles kept
instead of the 34 pane triangles, and both `(0, 4)` and `(0, 6)` framed on normals skewed
`49.8°` and `37.5°` off the physical glass (`n=(±0.916, 0.299, 0.268)`). Building each
`HostWindow` with record-matched exterior glass before `host_kinds()` (probing overlay-only
windows from `ext`, restricted to the overlay's side of `x = 0` when one-sided so shared
multi-pane `(0, 0)` records stay isolated) and classifying/framing overlay-only windows from
`_pane_tris()` (`self.exterior` when interior surface is absent, else `self.tris`) moves
`248 (0, 4)` to `kind="side", side=-1` (`34/60` exterior pane tris, mirror-symmetric with
`(0, 6)` at `half=(0.140, 0.145)`), leaves all other 680 `HostWindow`s (525 donors) unchanged,
and preserves `0 / 215,734` identity-move drops across all 527 donors (pool `113 -> 112` rear,
`129 -> 130` right side). Roster survey (712 converted cached cockpits, 2,779 matched windows;
693 `lod0`, 2,699 windows): 28 windows across 22 cars change (18 donor changes on 17 cars plus
10 windows keeping `248 (0, 6)` with its un-skewed frame) — 2 rear windows leave `248 (0, 4)`
for genuine rear donors (`fh1/FOR_GT40_66` `glassr/rear` -> `125 (19, 21)`, `fm4/KOE_CCX_06`
`glassr/rear` -> `200 (20, 24)`), 13 right vent windows newly select `248 (0, 4)` (all
improving RMS by `-0.6..-18.1 mm`, e.g. `PLY_Barracuda_68` `23.5 -> 11.0 mm`, `BMW_30CSL_71`
`55.9 -> 39.0 mm`, `ALF_Spider_86` `18.1 -> 0.0 mm`), 1 left vent window newly selects
`248 (0, 6)` (`BEN_7_Speed8_03`), and `CHE_2_MonteCarloSS_11`'s left A-pillar/body panes
re-rank off `248 (0, 6)`. Confirmed in game via paired headless VM `-GlassLadder`
(`vm2-20261221-073353` before vs `vm2-20261221-073721` after on `FOR_GT40_66`, `KOE_CCX_06`,
`PLY_Barracuda_68`, `BMW_30CSL_71`, `BMW_M3E30_91`: `stage=finished, crashed=False`).

**Centreline-spanning forward-facing windscreen selection (`host_kinds`, `_spans_centre`, #855, #937):** Across all
150 vanilla interiors (144 with glass, 6 without), all 143 interior windscreens (`ov > 0`, `role=8`) span the car's `x = 0`
longitudinal centreline (`min(x) < 0 < max(x)`) and face forward (`normal.z >= +0.302`); `161 (2, 2)` (`ov=0`, `0.2774 m²`,
`x=[-0.45, +0.45]`, `z=[-1.01, -0.79]`, `normal=(0, +0.675, -0.738)`) is the removable hardtop's **rear** window (its
actual front windscreen is exterior `s9=(0, 6)`, `UPVH idx=16 role=8`, `0.5691 m²`, `z=[+0.06, +0.50]`, `normal=(0, +0.736, +0.677)`,
with no interior `GLOBAL_Glass_LOD5` mesh). Picking the frontmost non-sideways window by `centre[2]`
alone allowed one-sided `ov=0` glass pieces ahead of the windscreen — right headlight `216
(10, 12)` (`role=51`, `x=[-0.80, -0.47]`, `cz=+1.823`) and spotlight/mirror `302 (0, 0)`
(`role=38`, `x=[+0.79, +0.94]`, `cz=+0.711`) — to steal `kind="front"`, relegating the actual
windscreens `216 (0, 3)` (`cz=+0.835`, `ov=586`) and `302 (0, 9)` (`cz=+0.648`, `ov=1,061`)
into the `"rear"` donor pool, and mislabelled `161 (2, 2)` as `"front"`. Restricting `host_kinds()`'s
and `_donor_sets_for_car()`'s frontmost selection to forward-facing (`normal.z > 0`)
centreline-spanning windows (falling back to all forward-facing non-sideways windows if none span `x = 0`)
restores `216 (0, 3)` and `302 (0, 9)` to `kind="front"` (donor pool `141 -> 143` front,
`115 -> 113` rear; `0 / 215,734` identity-move drops across all 527 donors) and classifies
`161 (2, 2)` as `kind="rear"`, making `car=183` Mini Car 04 (`0.3587 m²`, `685` ov tris) the true
smallest vanilla front windscreen. Roster survey (712 converted cached cockpits, 2,779 matched
windows; 693 `lod0` non-stub, 2,699 windows): 9 cars / 9 windows change donor — 2 rear windows
leave `216 (0, 3)` for genuine rear donors (`fm4/HON_NSXR_92` `glassr/rear` -> `230 (0, 20)`,
`fm4/CHE_2_MonteCarloSS_11` `lexanr/rear` -> `192 (0, 23)`), and 7 windscreens switch from
`214 (0, 3)` onto `216 (0, 3)` (`fh1/AUD_A4Avant_04`, `fh1/FOR_FocusST_12`,
`fh1/LAM_LP6704SV_10`, `fm4/JAG_XJ220_93`, `fm4/LAM_MurcielagoLP640_07`,
`fm4/LAM_Murcielago_05`, `fm4/TOY_CelicaSSI_03`; RMS `-0.0..-1.2 mm`). `302 (0, 9)` is
identical in rim and pieces to `178 (0, 4)`, which wins ties by lower spool ID. Confirmed in
game via paired headless VM `-GlassLadder` (`vm1-20261221-062626` before vs
`vm1-20261221-062920` after on `HON_NSXR_92`, `CHE_2_MonteCarloSS_11`,
`LAM_MurcielagoLP640_07`, `TOY_CelicaSSI_03`: `stage=finished, crashed=False`).

**Steeply sloped vanilla side windows (`HostWindow.sideways`, `_sloped_side`, `_exterior_matches`,
#775):** Rotating a side window inward around `z` past 45° tumblehome trades `ax` for `ay`
while keeping `ax > az`, with every triangle on one side of `x = 0` (unlike wraparound
windscreens/rear windows, which span `x = 0`, and split rear barn doors on `200`, which face
aft with `az > ax`). Testing `_sideways(tris)` (`ax >= max(ay, az)`) alone misclassified
vanilla Countach `210`'s door windows (`(5, 6)` at `52.8°`, `294` overlay tris; `(7, 8)` at
`52.6°`, `648` tris) as `kind="rear", side=0` (and framed them along `x`), plus Diablo `211`
quarter lights (`(0, 19)`/`(0, 22)`, `48.4°`, `ov=0`). Extending `HostWindow.sideways` with
`_sloped_side` and accepting `_sideways([pts]) or ax > az` for side-window exterior triangles
in `host_windows` moves `210 (5, 6)`/`(7, 8)` to `kind="side", side=-1/+1` with all `20/20`
exterior triangles kept (and preserves `0 / 215,734` identity-move drops across all 527
donors). Roster survey (704 non-stub cockpits, 2,737 matched windows): 12 cars / 12 side
windows change donor — 9 switch onto Countach `210` doors (4 right -> `(5, 6)`, 5 left ->
`(7, 8)`, RMS `-1.0..-2.2 mm`) and 3 improve by `0.5–0.9 mm` from steeper-tumblehome exterior
triangles restored on `216 (6, 7)` and `272 (10, 10)`.

**Held-out validation** (vanilla windows ranking all other cars of same kind/side):

| Shared triangles | Windows | Partner ranked #1 (chance) | Partner median rank |
| --- | ---: | --- | --- |
| 80–100% (copied interior) | 150 | 85% (1.0%) | 0% |
| 50–80% (adapted set) | 245 | 15% (6.0%) | 6.4% |
| 30–50% | 299 | 9% (8.7%) | 11% |

**Roster survey** (3,955 windows across 692 cars, before = host-only, after = donor pool):

| Kind | Windows | With set before / after | New donor | Gain / lose | Dropped tris before / after |
| --- | ---: | --- | ---: | --- | --- |
| windscreen | 595 | 583 / 595 | 549 | +12 / 0 | 33,911 / 26,529 |
| rear window | 598 | 505 / 598 | 470 | +93 / 0 | 18,678 / 15,737 |
| side at/ahead of eye | 1,540 | 1,194 / 1,540 | 1,101 | +346 / 0 | 18,218 / 15,635 |
| side behind eye, roof | 1,222 | 27 / 0 | — | 0 / -27 | — |

On the 2,282 windows with sets before and after, median RMS move drops from 58 to 18 mm
(p90 197 -> 37 mm), dropped share from 5.7% to 4.1%, and triangles past window centre from
2,972 to 340. Confirmed in game without crashes across 5 test cars + vanilla donors.

### How far a set reaches past its window

Confirmed-static (#626). Vanilla rim shards are rooted at the edge and overhang the window
frame; measured in the window plane against the window's glass (interior smear + same-record
exterior glass; 516/527 donors have exterior glass, 11 lack it, and 2 have neither — `231 (0, 0)`
rear and `278 (7, 9)` side):

| Window | Triangles with corner past glass | Corner reach (p90 / p99 / max) | Centroid past glass |
| --- | --- | --- | --- |
| windscreen (141) | 25.0% | 5 / 37 / 126 mm | 6.5% |
| rear (116) | 24.7% | 5 / 24 / 71 mm | 6.2% |
| side (268) | 22.1% | 3 / 11 / 93 mm | 2.5% |

By layer: 34% of `shard_dull`, 18% of `shard_bright`, 10% of `crack` overhang. The old 1 cm
grid-cell inclusion test dropped 12,685 of 215,734 triangles even on the identity move.

**Rule (`InteriorGlass._place`, `HostWindow.glass`, `HostWindow.overhang`, `_Pane.past`):**
Keep a placed triangle when neither its corners nor its centroid reach further past the
converted glass than they reached past the donor's glass plus 1 grid cell (accounting for
half-cell rim quantisation on each window). `_Pane.lift` extends the glass plane for corners
> 3 cells outside.
- **Identity move (215,734 tris):** drops fall from 12,685 -> 0 on full interior frame, and
  16,441 -> 1,140 on glass-only pane with the old `frame[3]` rim, then **1,140 -> 0** (0 / 0 / 0
  across front / rear / side; `15,583 -> 0` at `1e-9 m` float-noise tolerance) once
  `HostWindow.rim` measures `HostWindow.glass` (#629, below).
- **Roster (2,733 windows, 691 cars):** dropped triangles fall for windscreens (26,529 ->
  12,229, median 4.9% -> 1.4%), rear (15,737 -> 6,264, 4.3% -> 0.5%), and side (15,635 ->
  8,001, 3.1% -> 0.0%). Overhang matches vanilla (p99 10–12 mm, max 114 mm).

### Donor rim measured on the window's glass

Confirmed-static and confirmed-runtime (#629). Measuring `HostWindow.rim` (and `DonorSet.rim`)
on `HostWindow.frame[3]` included the vanilla window's own overhanging crack/shard set and left
98 of 141 vanilla windscreens with an open-centre smear frame (`area < 60%` of
`HostWindow.glass`; e.g. donor `139`: `0.249 m²` vs `0.770 m²`), whereas a converted window's
rim `_Rim(pane)` is measured on its glass alone. Because the donor rim was inflated outward
around overhanging shards, `_carry` pulled rim-rooted shards inward into open glass (on own
glass across all 141 front donors: 68/141 shifted >= 20 mm, 25/141 >= 40 mm, absolute centroid
displacement p50 `19.5 mm`, p90 `50.3 mm`, max `80.0 mm` on car `179`; radial inward
displacement p50 `14.4 mm`, p90 `44.3 mm`, max `80.0 mm`; e.g. `MAZ_RX7_90` matching donor
`139`, pulling `piece[5]` 66.2 mm downward into open sky and `piece[0]` 32.6 mm above the
wipers).

**Rule (`HostWindow.rim`, `donor_library`, `DONOR_CACHE_VERSION = 2`):** Build `HostWindow.rim`
from `HostWindow.glass` (smear + same-record exterior glass; 516/527 donors have exterior glass,
falling back to `frame[3]` only when neither exists, on `231 (0, 0)` rear and `278 (7, 9)`
side) and pass each car's exterior VEHC entry into `host_windows` during `donor_library`'s cold
build as well as `load(car, s9)`.

- **Identity test (all 150 vanilla interiors, 527 single-pane donor windows, 215,734 tris onto
  own `HostWindow.glass`):** dropped triangles fall `1,140` (`542` front / `278` rear / `320`
  side) -> **`0 / 0 / 0`** (at `1e-9 m` float-noise tolerance: `15,583 -> 0`; literal `0.0`
  tolerance triggers IEEE rounding noise); front shard-piece max absolute centroid displacement
  falls `p50 19.5 / p90 50.3 / max 80.0 mm` (radial inward `14.4 / 44.3 / 80.0 mm`) ->
  **`0.0 mm`**.
- **Held-out check (all 527 vanilla windows, port-like target `HostWindow.glass`):**
  - Partner ranking (UV-multiset bands): 80–100% (`n = 386`, chance `6.1%`) top-1 rises
    `40.9% -> 45.3%` (median rank `1.44% -> 0.79%`); 50–80% (`n = 97`, chance `23.9%`)
    `33.0% -> 29.9%` (median rank `2.88% -> 2.88%`).
  - Leave-one-out placement (other 149 cars onto held-out `HostWindow.glass`): mismatch RMS
    falls `p50 14.9 -> 12.2 mm`, `p90 41.7 -> 40.5 mm`; per-window drop rate `p50 0.00% ->
    0.00%`, `p90 9.43% -> 9.23%` (total dropped `2.61% -> 2.98%` as shards sit at the true rim
    instead of pulled inward away from it).
- **Roster survey (710 cached cars, 2,750 windows using converter `Placement` `(-x, y, -z)` and
  `load_car` body filtering; verified 27/27 exact window & donor match across the 7 built cars;
  `frame[3]` rim -> `HostWindow.glass` rim):**
  1,041 windows (37.9%) change donor (`342/697` front, `240/609` rear, `459/1,444` side).
  - Windscreen shard inward pull (`donor_max_past - placed_max_past`): `p50 9.0 -> 4.1 mm`,
    `p90 40.5 -> 13.3 mm`, `max 76.0 -> 33.6 mm`, windows >= 20 mm **`242 -> 22`** (-91%);
    mismatch RMS `p50 21.9 -> 20.4 mm`, `p90 49.8 -> 49.5 mm`; dropped tris `3.03% -> 4.28%`.
  - Rear shard inward pull: `p50 7.5 -> 2.5 mm`, `p90 22.9 -> 12.0 mm`, `max 61.7 -> 36.3 mm`,
    windows >= 20 mm **`105 -> 21`** (-80%); mismatch RMS `p50 23.5 -> 23.6 mm`.
  - Side shard inward pull: `p50 0.9 -> 0.0 mm`, `p90 6.2 -> 3.6 mm`, `max 29.4 -> 17.1 mm`,
    windows >= 20 mm **`16 -> 0`** (-100%); mismatch RMS `p50 12.7 -> 12.4 mm`; dropped tris
    `3.29% -> 3.22%`.
  - Notable per-car regressions from donor re-ranking: `AST_Rapide_10` (`249 -> 135`, pull
    `0.0 -> 29.4 mm`), `HOL_HSVw427_09` (`143 -> 135`, pull `4.5 -> 30.6 mm`), and Citroën DS3
    (`CIT_DS3_11` / `CIT_DS3Racing_11`, `128 -> 179`, dropped `2/508 -> 121/689` while inward
    pull falls `38.5 -> 8.9 mm`).
- **In-game verification (`-Vm -GlassLadder`, `vm1-20261218-012600` before vs
  `vm1-20261218-013038` after):** `MAZ_RX7_90` (donor `139 -> 147`, pull `46.1 -> 2.1 mm`)
  and `FOR_Fiesta_09` (same donor `179 -> 179`, pull `74.7 -> 4.9 mm`) both root their top-right
  and bottom-cowl shards cleanly at the roofline and cowl instead of floating inward.
  `render_compare diff` on 7 cars (`MAZ_RX7_90`, `FOR_Fiesta_09`, `LAM_LP6704SV_10`,
  `AUD_R8GT_11`, `BMW_M5_12`, `MAZ_RX7_97`, `CHE_CamaroZL1_12`) shows changes exclusively in
  cockpit glass with `CHE_CamaroZL1_12` drawing identically.

### Side glass behind the driver's eye

Confirmed-static (#627). Across 111 vanilla side windows wholly behind the driver's eye
(147 interiors with head camera), most copy their exterior glass UV slot rather than using
smear rows:

| Texture region | One-pane record (74) | Two-sided record (37) |
| --- | ---: | ---: |
| exterior `side_rear` slot | 31 | 8 |
| exterior `side_front` slot | 27 | 10 |
| exterior `windscreen` slot | 8 | 2 |
| two exterior slots | — | 9 |
| smear only | 4 | 8 |
| crack and shard set (130's rear sides) | 2 | — |
| other | 2 | — |

On 48 of 95 slot-mapped windows every triangle UV triple matches the exterior entry on the
same panel record (on 20 more, some do); two-sided quarter-light records bind to chassis
`(0, 0)` (29/37 on slots).

**Rule (`InteriorGlass._window`, `_behind_eye`):** Side glass whose front edge lies behind
`Donors.eye_z` uses `SlotMapper.uv` (its exterior slot, u along -z, v down) instead of smear
rows, takes no crack/shard set, and uses the full entry's panel binding via
`interior_glass_skin` / `damage.section_rule`. Roster effect: 1,160 windows on 494 cars move
from smear to exterior slots (1,146 `side_rear`, 14 `side_front`; 824 chassis, 336 door).

## MODL: parts and LODs (confirmed-static)

In `VEHC/NONR/MODL`:

```text
header   {u32 part_count, u32 lod_count, u32 lod_table_offset, u32 0}
part     x part_count, 0x60 bytes each:
           f32 origin[3], pad, f32 axis_a[3], pad, f32 axis_b[3], pad, f32 axis_c[3], pad
           u64 part_uid, u32 lod_count, u32 lod_offset, u32[3] 0, u32 (5; 1 for empty parts)
lod      x lod_count, 16 bytes: {u32 mask, u32 submodel_count, u32 uid_list_offset, u32 extra_offset}
u64[]    submodel UIDs (all 243, in DRSP order)
u32[]    one value per submodel, meaning unknown
```

Part 0's UID equals the model UID in UPVH's AWHF header, and UPVH records name their MODL
parts by UID (32-bit halves swapped; `upvh.md`). Part UIDs are unique global keys across
the vanilla archive (6,139 in 450 entries) — clones must never reuse the host's (`upvh.md`).
Oriented boxes give part extents (e.g. Desanne part 0 = 5.14 x 2.08 x 1.51 m whole car;
parts 3, 5, 17, 19 = four doors; part 31 = wheel).

### Runtime use of MODL part boxes and unreferenced parts (confirmed-static)

Static analysis of `Driver.exe` 1.04 across `00493FC0` (`'MODL'` fourCC handler),
`004940C0`/`006A5A70` (load), `00494110`/`006A5210` (unload), `006A52B0` (per-part
init), and all **22 functions in `.text` that reference the global `Part*` table
`0x0113A1F8`** resolves both questions for host-free vehicle generation (#903):

1. **MODL part header fields (`0x60` bytes):**
   - `+0x00..+0x3F` (`vec4[4]` origin + 3 box axes; `w = (1, 0, 0, 0)` on 5,520/5,521
     vanilla parts): validated on load by `006A52B0` (`006A531D..006A58DD`), which
     checks each axis length against `1e-4` and orthogonalizes degenerate axes to
     `0.001` via `00483E90` (236 of 5,521 vanilla parts trigger this fallback).
   - `+0x50..+0x58` (`f32[3]`): LOD distance scale multipliers. Always `(0, 0, 0)` on
     disk (5,521/5,521 vanilla parts); `006A52DC..006A5318` overwrites `0.0f` to
     `1.0f` at load time, read by `006A5010` (`006A503D`).
   - `+0x5C` (`u32` trailer, `5` on 5,340 parts and `1` on 181 parts): bitfield flags
     (bit 0 = initialized; bits 2..5 set by `00697E40` from `00581AA7` on world props).
2. **MODL part oriented boxes (`+0x00..+0x3F`) are NOT read at runtime on vehicles:**
   - World props, characters, and map geometry (`00563A41`, `00581AF0`, `00590380`,
     `00592640`, `00593B70`, `00594570`, `00594800`, `00598110`, `006B7490`) copy
     `Part + 0x00..+0x3F` (`rep movsd` 16 dwords) and transform via `00BA13B0` for
     frustum culling (`006B6D20`).
   - Vehicles never take those paths:
     - Vehicle frustum submission (`008C7430`) builds the vehicle OBB from vehicle
       grid/bounds (`008CBE20 -> 008CBF40`) and single-radius bounds (`008CA4C0`,
       `[ecx+0x3D4]`), never from a MODL part.
     - Vehicle LOD selection (`0087A1A4` main vehicle, `0086C99C` detached panel)
       calls `006A5180` -> `006A5010` with `Part* = NULL` (`push 0` at `0087A190`
       and `0086C988`), skipping `Part + 0x50..+0x58` as well.
     - Vehicle part drawing (`008A51FE`, `008A5F4A`, `008A6406`, `008A8D6A`,
       `0086CA3E` -> `00697F10`, and `008A0B4B` direct) invokes renderer `vtable+0x18`
       (`006C0690` / `006C0DE0`), which reads **only** `Part + 0x48` (`lod_count`)
       and `Part + 0x4C` (`lod_ptr`), never `+0x00..+0x3F` or `+0x5C`.
   - Therefore, vehicle MODL part boxes only need to contain finite floats on load
     (and non-degenerate axes if avoiding the `006A52B0` fallback); they have zero
     runtime effect on vehicle culling, raycasts, damage, or LOD selection.
3. **Unreferenced `kind=0` MODL parts (620 parts across 150/150 vanilla cars) are
   100% unreachable dead exporter duplicates:**
   - `004940C0` -> `006A5A70` iterates the `MODL` part array once on load to
     register every UID via `00494390` into `0x0113A1F8`, and `00494110` ->
     `006A5210` iterates it once on unload to clear `0x0113A1F8`. No other code in
     `Driver.exe` 1.04 indexes a `MODL` chunk directly; every runtime consumer
     resolves parts strictly by 8-byte UID via `00494390` (vehicles draw UIDs only
     from UPVH record `+0x00` via `008A2490` mode 0 / `008907F0` / `008A8D41`,
     `lod_links` via `0088D140` / `008A2490` modes 1–2 / `008A4660` / `008A63AB`,
     `attachments` via `0089E478`, and one hardcoded UID `0x246EE7F618331200` at
     `008A197E`).
   - Across all 150 vanilla vehicles (`dngvehicles.sp`):
     - All **808 / 808** `kind=1` (`SID+2000`) exterior MODL parts match `UPVH`
       `lod_links` (32-bit halves swapped, per `008A6382..008A63AB`).
     - All **620 / 620** unreferenced `kind=0` MODL parts (4 per car on 140 cars —
       including Desanne 266 parts 7, 8, 23, 25 — and 6 per car on 10 six-wheel
       cars) match the car's role-38 chassis in exact OBB, LOD masks `(4, 8, 16, 1)`,
       submodel counts, vertex buffers, base vertices, and materials (with duplicated
       index slices), and their 8-byte UIDs appear **zero times** anywhere else in
       the vehicle's full or exterior entries (`620 / 620`).
   - A host-free MODL builder does not need to emit these unreferenced duplicate
     parts.

## Materials (confirmed-static)

```text
MACO  material
  MAHE  {u64 material_uid, u32 render_method_count, u32 0}
  MATX  source path, e.g. R:\Resources\Vehicles\Vehicles\ASYM_Desanne_2007_Civ\Textures\..._Chassis.matx
  MARC  x render_method_count
    MARH  (0x28) {u32 technique_hash, ..., u32 parameter_count}
    MARP  x n: {char name[32], u8 value[16], u32 type}
TEXC  texture
  UIDC  u64 texture_uid
  DXTC  a complete DDS file (DXT5 512x512 with 4 mip levels in Saloon 15)
```

MARP types: `1` float, `3` vec4, `9` texture UID (e.g. `g_texDiffuseMap` = TEXC's UIDC),
`10` sort mode, `11` render state (`rs_cullmode`), `16` sampler state (`ss_minfilter`…).
Common parameters: `g_hSpecularIntensity`, `g_hSpecularPower`, `g_shadowCastOffset`,
`g_shadowReceiveOffset`, `g_texDiffuseMap`, `g_vec4FinalTintColour`, `SortMode`.

**Shared materials (`SSIC/MDXN`, root entry 450):** 23 `GLOBAL_*` materials
(`GLOBAL_Chassis` `001283358afd1027`, `GLOBAL_Glass*`, `GLOBAL_Chassis_Chrome`,
`GLOBAL_Chassis_Simple` = trim, `GLOBAL_Tyre`, `GLOBAL_Mirror`, `GLOBAL_Wheel_Blur*`,
`GLOBAL_carbon_fibre*`, `GLOBAL_props*`), 11 textures, and 198 GPU programs. On Saloon 15,
165 of 243 submodels use shared materials and 78 use the car's two local materials.

## Paint (confirmed-static)

`NONR/SPSR`: `SPID` (vehicle ID) followed by shader parameter sets. In Saloon 15, set 0 has
10 palette entries of `g_vec4TintColour1_Alpha` and `g_vec3TintColour2`; other sets hold
`g_shadowDepthOffset` (`-0.004` on 144 of 150 vanilla vehicles; `-0.003`/`-0.0035` on 3 vans/cop
cars; `-0.009` on 3 buses/trucks) and `g_vec4WheelBlurColour`.

## Shadows (confirmed-static, confirmed-runtime)

Vehicle shadows in `Driver.exe` 1.04 come from the drawn vehicle mesh itself (the clean exterior
`kind 2` for the player car; `kind 0` mask `1` is the distant hull, not a shadow mesh —
`draw-distance.md`).

### PSSM sun direction and depth-pass maths (confirmed-static)

- **Sun & shadow direction:** Both the scene sun uniform `s_LightDirectionalDirection`
  (`0x0049D84B` -> `0x00498410`) and the PSSM shadow-split builder (`0x0049BF41` ->
  `0x00498440` -> `0x006ACBB0` -> `0x006AC8E0` -> `0x006AC3C0`) read the exact same light
  vector `[ecx + 0x4C8]` (both getters are `lea eax, [ecx + 0x4C8]; ret`) and normalize it via
  `0x0040B760` (`0x0049D855`, `0x006AC919`). In `ClearDay` (`ScriptsLuaScripts.fchunk`),
  `lighting.directionalLightDirection = (-1.25, -3.80, +3.00)` normalizes to
  `(-0.25, -0.76, +0.60)` (elevation `49.46°`, horizontal shift `0.855 m` per metre of height;
  matches `s_LightDirectionalDirection` in `paint-re.md`).
- **Cascade splits & pullback:** `0x006A94F7` splits the view frustum with Practical Split
  Scheme weights `0.25` log / `0.75` linear (`0x00DD6A18`, `0x00DD6968`). `0x006AC655`–
  `0x006AC74D` pulls the orthographic light camera back by a 20×20 city-wide height grid
  (`[shadow_mgr + 0..0x63F]`, default `75.0 m` at `0x0049C9FB`).
- **Front-face culling & `PC\DepthPass.hlsl`:** Disassembling vanilla depth/shadow programs
  (`0xC35EB493`/`0xE1AD7789`, `0xBAA9927E`/`0x84D72294`, `0xF3E5FCAB`, `0x3551B2FC`/`0x1F3B0CFE`)
  and surveying all 149 vanilla vehicles (648/648 local MACO shadow passes) plus all shared solid
  `GLOBAL_*` materials shows identical settings on both pass 2 (`0xC41D2DA4`, damaged) and pass 7
  (`0x55B3FEFD`, undamaged):
  - `rs_cullmode = 1` (`0x00E98600[1] = 3 = D3DCULL_CCW`, **front-face culling**): only
    back-facing triangles turned away from the sun (the car's downward-facing underside) write to
    the shadow map.
  - Vertex shader (`PC\DepthPass.hlsl:109`):
    `viewPos.z += (1.0 - viewPos.z) * g_shadowCastOffset` with `g_shadowCastOffset = -0.0005`
    (pushes shadow depth deeper away from the light proportionally to light-camera distance).
  - Pixel shader (`PC\DepthPass.hlsl:62, 137`): rescales `-v.z/v.w` into `[g_vDepthBounds.x, y]`,
    adds `g_vBiasSetting.x * (|ddx(z)| + |ddy(z)|) + g_vBiasSetting.y` (defaults `-0.0004` at
    `0x006ACF19`), and encodes to `R8G8B8A8`.

### Audi R10 shadow audit (`AUD_14_R10_10`, #156, confirmed-runtime)

Static inspection of `AUD_14_R10_10` (host `232`, `Pagani_Zonda_Cinque_2009`) confirms every
solid exterior material (`FORZA_Decal_*`, `FORZA_Trim_*`, `GLOBAL_Paint*`, `GLOBAL_Chassis*`)
carries the exact vanilla shadow passes, `rs_cullmode = 1`, and `g_shadowCastOffset = -0.0005`.
Mesh winding is 99.7% outward-consistent (438/438 rear-low triangles agree with vertex normals),
and both `kind 0` mask 4 (16,071 tris / 7,183 back-faces) and `kind 2` mask 2 (56,263 tris /
26,539 back-faces) produce 100.0% back-face ground coverage behind the rear diffuser at heading
`180°`.

In Forza's `aud_14_r10_10.carbin`, the central rear diffuser keel (`trunk/bottom` LOD 1 tris
28–31, `0.128 m²`, `ny = -0.998`) is a V-shaped downward wedge (`x ∈ [-0.226, +0.225]`,
`z ∈ [-2.196, -1.638]`) at `h = 8.09..9.49 cm` above ground with hollow space above it up to the
upward-facing engine cover (`h = 41 cm`, front-face culled). Removing back-faces below ~12 cm in
an offline shadow simulation reproduces the exact V-shaped lit patch from the historical `v0.1.2`
report (#156, luma `51.4` vs adjacent shadow `35.0`).

Across six headless VM runs on current `master` (comparing `AUD_14_R10_10` against vanilla `232`),
the V-shaped lit patch under the diffuser keel **no longer reproduces**, and every remaining lit
area matches exact ClearDay geometric sunlight:

| Run | Setting / Location | Headings / Views | Result under R10 keel vs shadow |
| --- | --- | --- | --- |
| `vm1-20261221-100120` | Highway, `3072²` | `h=0°` `chase`, `rear`, `right`, `left` | Sun from rear-left shines under open rear overhang (`h=8.1..27.9 cm`, up to `22 cm` forward); matches exact geometric projection. |
| `vm1-20261221-101608` | Highway, `3072²` | `h=0°/90°/180°` `chasehi`, `rear`, `exhaust` | Solid dark shadow under keel (`52.0` vs adjacent `62.0`, lit road `115.1`); only 3-slot wing gap lit. |
| `vm2-20261221-102443` | Highway, vanilla `1536²` | `h=0°/180°` `chasehi`, `rear`, `exhaust` | Solid dark shadow under keel (`51.0..63.7` vs left/right `52.6..70.8`, lit road `143`); 3-slot wing gap `[0.377, 0.063, 0.076, 0.079, 0.405]` matches ClearDay projection `[0.368, 0.090, 0.063, 0.088, 0.391]` within `2.7%`. |
| `vm1-20261221-103417` | Highway, vanilla `1536²` | `h=165°/180°/195°` `Normal` chase | Solid dark shadow under keel across all headings. |
| `vm1-20261221-104637` | Downtown SF (`377, 30, 2103`), `1536²` | `h=150°/180°/210°` `chasehi`, `rear` | Solid dark shadow under keel beside skyscrapers (`67.5` vs adjacent `69.4`, lit road `100.3`). |
| `vm1-20261221-105659` | Highway, `512²` | `h=180°` `chasehi`, `rear` | Solid dark shadow under keel even at 3× coarser texels. |

Two real geometric features explain the sunlit regions seen on the R10:
1. At `h = 0°` (the probe's first-car spawn spot), ClearDay light `(-0.25, -0.76, +0.60)` shines
   from rear-left forward beneath the open rear diffuser overhang (`h = 8.1..27.9 cm`), reaching
   `0.22 m` forward under the diffuser between the fins (which is why adding an internal floor
   plate above the diffuser in the earlier `02829d09` experiment changed nothing: `73.9 -> 74.6`).
   Vanilla `232` spawns at heading `21.4°` and has a closed low diffuser lip (`10.6 cm`), keeping
   its underside dark in the same views.
2. At `h = 180°`, sunlight passes through the open air between the low rear deck (`h = 41 cm`)
   and pylon-mounted rear wing (`h = 96 cm`), creating the 3-slot sunlit band `[   ] [ ] [   ]`
   matching the exact ClearDay geometric projection within `2.7%`.

## Character and occupant visibility culling (confirmed-static, confirmed-runtime)

Audited for issue #155 (historical `v0.1.2` report on 3440×1440 21:9 with DSF Enhanced
`[Ultrawide] FOVScaling=1`, where the driver disappeared at some chase-camera angles on
`AUD_14_R10_10` and `PAN_51_Esperante_05`).

### Submission and frustum-culling path (confirmed-static)

`Driver.exe` 1.04 submits all dynamic scene objects—vehicles (`0x008C7430`), vehicle occupants,
pedestrians, and ravens—to the same `SceneVisQueue::Submit` (`0x006B6D20`, on
`[[0x00FE7228] + 0x14] + 0x40`) during `0x0055AA10`:

| Type | Pool walk -> submitter | Callback / vtable | Batch -> per-item draw | Submitted OBB & LOD category (`0x006A5180`) |
| --- | --- | --- | --- | --- |
| Occupant | `0x0055B6E0` (stride `0x39C`) -> `0x00568220` | `0x00F07FA8` / `0x00DE3D78` | `0x00569100` -> `0x00568590` | Fixed **1.0 × 1.0 × 1.0 m** world-axis cube centered at `[occ + 0xB0]` (`±0.5 m` from `[0x00EC8638]`, `[0x00DD6414]`, flag `0x10`); category `4` (`Driver`), bypassed (forced mask `0xC`) for upgraded player occupants (`[occ + 0x328] != 0`) |
| Pedestrian | `0x0055B670` -> `0x00569650` | `0x00F07FBC` / `0x00DE3E34` | `0x00569A50` -> `0x005696B0` | Pedestrian's own `0x40`-byte OBB (`[ped + 0x34C]`, flag `0x10`); category `3` (`Pedestrian`) |
| Raven / flock | `0x0055B750` (stride `0x360`) -> `0x0056F470` | `0x00F07FE8` / `0x00DE3EBC` | `0x0056FAF0` -> `0x0056F730` | `1 × 2 × 1 m` (single) or `40 × 4 × 40 m` (flock) OBB; category `5` (`Raven`) |

Key findings from the engine code:

- **Occupant bounds never read vehicle geometry or MODL boxes:** `0x005683F0`–`0x00568536` builds
  the occupant's `1 m³` world-axis cube solely from `[occ + 0xB0]` (derived from the vehicle's
  UPVH driver-seat transform). Submission guards in `0x00568220` check only
  `[vehicle + 0x5D8] == 0`, `[occ + 0x38F] == 0` (driven by seat-draw bitmask `[vehicle + 0x5D4]`
  via `0x008DB070`), and either `is_player_vehicle` or vehicle LOD mask (`0x008CE130`) in
  `{2, 4, 8}` (or `{1, 16}` when `[occ + 0x328] != 0`). In `0x00568590`, drawing is skipped only
  when `vehicle == player_vehicle[view]` and camera mode (`0x005AB6D0`, `[cam + 0x1F0]`) is `3`
  or `4` (in-car/cockpit views).
- **No vehicle occlusion culling exists:** `0x0049BA00` extracts the 6 view-frustum planes
  (`0x0049A5A0` -> `0x00BA7640` -> `0x0069D590` -> `0x0069A470` -> `0x00B9F010`) from the exact
  camera `fov` (`0x005AB5C0`, `[cam + 0x1E0]`), `aspect` (`0x005AB640`, `[cam + 0x1E8]`), `near`
  (`0x005AB670`), and `far` (`0x005AB6A0`) used by D3D9 rendering. `0x006B8E10` -> `0x006B8150`
  dispatches dynamic culling (`0x006BA4A0` -> `0x006BA220`) **before** the static-world
  PVS/portal walk (`0x006B8267`–`0x006B85A1`, `0x00580xxx`). `0x006BA220` runs only a bitmask
  check (`0x006B62B0`), an OBB-vs-6-frustum-planes test (`0x00B9FBB0`), and an OBB-vs-frustum-
  edge separating-axis test (`0x00BA4D90` -> `0x00BA0CB0` -> `0x00BA5E90` -> `0x00BA4F40`).
  Vehicles never register occluders, so a ported car cannot occlude or cull its driver or nearby
  pedestrians.
- **Audit of all 45 `.text` readers of `DAT_00DD9A80` (`RVA 0x009D9A80`, `0.017453292` = pi/180):**
  Across 34 functions, **zero** readers sit in frustum extraction, `SceneVisQueue` culling,
  occupant submission/draw, or pedestrian submission/draw:
  - **19 camera-FOV sites** (redirected individually to a plugin FOV scalar by current
    `dsf_enhanced.asi`, leaving `RVA 0x009D9A80` at `0.017453` for all other readers):
    `0x005AF95B`, `0x005B4F10`, `0x005B4F78`, `0x005B5787`, `0x005B65F2`, `0x005B7A3C`,
    `0x005B8973`, `0x005CD679`, `0x005CE4FF`, `0x005CE5B0`, `0x005D0598`, `0x005D0623`,
    `0x005D06A7`, `0x005D072C`, `0x006604B6`, `0x007B1A32`, `0x007B44CD`, `0x007B4F02`,
    `0x007B50DD`.
  - **26 non-FOV sites** (formerly scaled `1.344×` by the legacy global patch; untouched in
    current `dsf_enhanced.asi`): 11 chase/rig camera orbit/deadzone/pitch angles (`0x005B5110`,
    `0x005B699C`, `0x005B6D68`, `0x005B7D29`, `0x005B8165`, `0x005B83E3`, `0x005B8A01`,
    `0x005BC848`, `0x005D3742`, `0x005D4622`, `0x005D61B2`), 10 gameplay/vehicle/foliage/math
    angles (`0x00487DD7`, `0x00487E71`, `0x00695CB4`, `0x007E3BF1`, `0x007E3C95`, `0x007E9CB1`,
    `0x008525DA`, `0x008A2631` gauge needle sweep, `0x008BE186` visual wheel steer,
    `0x00C578BD`), and 5 Wwise speaker azimuth angles (`0x00CC83B4`, `0x00CC83FA`, `0x00CC8550`,
    `0x00CC8898`, `0x00CC88D5`).
- **UPVH driver-seat markers (`role 10`):** In `out/test155/dngvehicles.sp`, `AUD_14_R10_10`
  (ID `1`, seat `(0.201, -0.489, 0.052)` vs host `232` `(0.318, -0.399, 0.121)`) and
  `PAN_51_Esperante_05` (ID `2`, seat `(0.398, -0.463, -0.489)`, identical to host `162`) both
  place Tanner's `1 m³` cube squarely inside the cabin.

### Chase-camera yaw sweep at 16:9 and 21:9 (confirmed-runtime)

Verified in headless VM runs comparing `AUD_14_R10_10` (ID `1`, host `232`) and
`PAN_51_Esperante_05` (ID `2`, host `162`) against their vanilla hosts across `Normal` chase
plus a full 360° yaw sweep (`y000..y330` every 30°, radius `4.5 m`, height `1.55 m`, matching
`game_camera.fov`):

| Run | Mode / Aspect / FOV | Cars & Views | Driver & Pedestrian Result |
| --- | --- | --- | --- |
| `vm1-20261221-112027` | 16:9 `1600×900`, `asp=1.7778`, `FOVScaling=1` (`fov=60.0°`) | `232, 1, 162, 2` × `chase` + yaw sweep | Tanner visible in every captured view; ports match vanilla hosts. |
| `vm2-20261221-112033` | 16:9 `1600×900`, `asp=1.7778`, `FOVScaling=0` (`fov=60.0°`) | `232, 1, 162, 2` × `chase` + yaw sweep | Tanner visible in every captured view; identical to `FOVScaling=1`. |
| `vm1-20261221-112545` | 21:9 `TargetAspect=2.388889`, `FOVScaling=1` (`0.017453 -> 0.023453`, `fov=80.63°`) | `232, 1, 162, 2` × 13 views (`52/52`) | **52/52 views show Tanner** across all 12 yaw angles (`y000..y330`) and `Normal` chase on both ports and both vanilla hosts; zero disappearances. |
| `vm2-20261221-112557` | 21:9 `TargetAspect=2.388889`, `FOVScaling=0` (`fov=60.0°`) | `232, 1, 162, 2` × 13 views (`52/52`) | **52/52 views show Tanner** across all 12 yaw angles and `Normal` chase; identical to `FOVScaling=1`. |
| `vm1-20261221-114138` | Downtown SF (`377, 30.3, 2103`), 21:9 `TargetAspect=2.388889`, `FOVScaling=1` (`fov=80.63°`) | `232, 1, 162, 2` × `chase`, `y000`, `y180` | **Tanner and surrounding sidewalk pedestrians remain visible in every view** on both ports and both vanilla hosts, including straight behind the Panoz (`chase` and `y000`). |

## Open

1. What raises `g_v4PerPanelData[s9.byte1].y` (glass crack state) on the CPU side, including
   at spawn.
2. Meaning of the per-submodel `u32` list after the UID list in `MODL`.
3. `MARH` fields besides the technique hash, and pass mapping per technique.
