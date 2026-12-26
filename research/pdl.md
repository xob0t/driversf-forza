# Collision shapes in the two vehicle formats

The converter generates both single-box panel rigid bodies / PDL collision boxes
(`tree.py`: pure-X OBB for tilted bonnets/boots/glass, exact AABB for other
panels, exact `mass = max(5, 20*V)`, exact cuboid inertia `m/3 * (ej^2 + ek^2)`,
exact `00BD5200` car-space radius) and host-free compound root collision hulls
(`hull.py`: 1–4 pure-X oriented boxes directly from Forza's structural exterior
shell and `Data_CarBody` ride height, replacing template 266's
`ROOT_HULL_266_PRIMS` and donor root-hull scaling on all standard `0x900` car
hosts). Only the rare (`~0.3%`) compound/cylinder/shared-model panel fallback
(`COLLISION_SCALE`) and special non-`0x900` trailer/ramp/cylinder donor roots
(`HULL_TRIM`) remain marked `TODO(fit, #903)`.

Run against the 721-car batch with the original car archives,
prepared databases and cache available.

```
uv run python tools/re/forza_hulls.py --work out/build/work --json out/hulls.json
uv run python tools/re/pdl_survey.py --work out/build/work --json out/pdl.json
```

## FH1 geometry (confirmed-static)

175 of 175 FH1 car archives have a root `physicsdefinition.bin`.
None of the 546 FM4 car archives selected by the batch has that member.
This says nothing about other FM4 resources. The exploratory notes in
carbin-garage, `docs/FH1_PHYSICSDEFINITION_BIN.md`, pointed to the tail.
The item stride and counts can be checked independently.

* Big-endian u32 at +0x84 counts a mixed list starting at +0x88. Tag 0
  is 22 bytes including the tag, then a u16 and four floats consistent
  with sphere flags, position and radius. Tag 2 has a u32 byte length
  followed by that many bytes. Each file has one tag 2. Tag 0 records
  can follow it, including three on FOR_GT_05 and six on SAL_S7_04.
  The list ends ten bytes before EOF, with `000000010000ffffffff` remaining.
* Offsets below are from the start of the tag 2 payload. It begins
  `02040000`, has an identity matrix at +0x10 and repeats its byte
  length at +0x64. Four u32 offsets at +0x50 lead to vertices, per-vertex
  data, edges and faces. Three bytes at +0x60 give V, E, F.
* Vertices are four floats (w = 0), edges are byte pairs of vertex indices.
  Each eight-byte face header gives a u32 offset to a cyclic byte list
  and a u8 vertex count. The reader checks Euler's V − E + F = 2, finite
  vertices, no repeated vertex per loop, full vertex coverage and equality
  of the directed face edges with the separate edge list taken once each
  way. All 175 pass. Counts are 8 vertices on two, 20 on nine, 24 on
  163 and 28 on one. Faces range from 6 to 26.

`MAXData.xml` has collision boxes and spheres on 720 ports. NIS_Leaf_11
is the exception. Its data cannot be assumed interchangeable with the
binary. For instance the Express XML has four spheres while the binary
has 30 tag 0 items. See also the mismatched sources in [wheels](wheels.md).

### Coordinate checks, measured in metres

The survey stores the raw mesh extrema at the first positive body LOD,
plus Data_CarBody fields in this order — wheelbase, front and rear outer
tracks, wheelbase centre z, pristine min xyz and max xyz. The hull spans
both axle z values (centre ± half wheelbase) on all 175. Hull width divided
by the larger outer track ranges from 0.877 to 1.093 (median 0.982).
Hull length divided by wheelbase ranges from 1.376 to 1.837 (median 1.631).
These are checks on units and axes only.

For each car take the larger absolute difference between corresponding
low and high z endpoints. Against the carbin this has median 123 mm as
stored and 95 mm with the carbin z axis reflected. Worst cases are 1,580
and 299 mm respectively. On SAL_S7_04 the hull spans −2.591 to 1.921 m,
the intact mesh −1.990 to 2.678 m and Data_CarBody −2.718 to 2.110 m.
There is no exact endpoint rule. The comparison cannot establish an
engine transform, collision margin, contact surface or which physics
systems consume these items. No runtime use in FH1 has been verified.

None of the 175 vertex sets is exactly eight corners at its component
minima or maxima. Even the bus has two bottom levels about 1 µm apart.
This tests only a single axis-aligned box. DSF supports compounds of
oriented boxes. The test says nothing about possible decompositions into
those compounds. An implementation would need evidence for the source
frame, how to select physical faces and preserve DSF ground clearance,
and a supported representation with verified handling and damage.
There is no demonstrated correspondence to individual DSF panel bodies.

## DSF ownership and loading (confirmed-static, PC 1.04)

The survey decodes and re-encodes each full UPVH with indices preserved,
requires identical bytes and checks every owned model against the offset
in record +0x20. All 150 vanilla and 721 ports pass. The order is reverse
preorder, relative to PDL +0x10. Spool 273 also has one unowned trailing
model, retained on round-trip. `00BD2230` resolves the low 24 bits of
the reference. See [hierarchy](hierarchy.md) for the table checks.

All 871 headers have type 26. At 0086BADF the loader calls 008908A0.
The gate at 00890E30 calls 008902C0 for type ≥ 26. That routine resolves
the root collision model from spec+0x489C and the first record at
00890529, stores it at spec+0x48A0 and passes the model offset at
spec+0x35F0 to 0088C820 at 0089059F. This is unconditional on this path.
00890258 also calls it for a subsequent offset change.

0088C820 translates primitives and calls 00BD5200 at 0088C8E1, before
0088E310 and 0088F630 consume the result. 00BD4C10 aggregates bounds.
00BD1E90 skips primitive zero on compounds. The primitive size at +0x40
advances the iterator and 00BD4340 dispatches on the low byte of +0x44.
For a box of half extents e and row-vector rotation R, the projected
half extents are e × abs(R). Union the translated child bounds.
00BD5200 writes (hi − lo)/2 to the first primitive's +0x50 and hi minus
that half extent as the centre, with identity axes. It writes the length
of the half extent to model +8 at 00BD5346. This is the half-diagonal
of the AABB, independent of its distance from the model origin.

### Stored versus reconstructed root

The box-only comparison requires a flags-zero first primitive and
0x900 children. It excludes singletons and mixed kinds.

| Fleet | Comparable | Largest endpoint error | Largest absolute stored radius error against stored box |
| --- | ---: | ---: | ---: |
| Vanilla | 140/150 | 0.7153 µm | 0.158 µm |
| Ports | 721/721 | 95.573 mm | 949.382 mm |

110 vanilla roots and 704 ports contain five primitives. On 566 ports
the endpoint discrepancy exceeds 10 µm, with a child protruding by more
than 10 µm on 526. This reporting precision is above the largest vanilla
round-off. The Express has the largest endpoint error.

The last column compares two stored fields. Comparing the stored radius
with the half-diagonal **reconstructed from the children** instead
gives an excess on all 721 ports. It ranges from 2.381 mm on
`TVR_Sagaris_05` to 945.762 mm on `AST_009_DBR9_08` (3.575992
versus 2.630230 m). Independent
axis scaling of a rotated box and the converter's largest-axis radius
scaling need not preserve the original aggregate. Rewriting this cache
on disk would duplicate work already performed by the loader. The
contact tests in [damage](damage.md#collision-hull-210) establish that
the physical hull affects gameplay. A stale serialized aggregate alone
does not establish a gameplay difference.

### Loaded roots (confirmed-runtime)

The six-car build at be07871d in `out/pdl-before` passed archive lint.
In headless run `vm2-20261220-201659` an isolated diagnostic logger
read spec+0x48A0 during sound updates on four cars. Subtracting the
logged spec+0x35F0 shift from the first primitive centre recovers the
untranslated child union. Each centre and half extent component and
the radius agreed within 0.1 µm including printed precision.

| Port | Serialized radius (m) | Predicted from children (m) | Loaded (m) |
| --- | ---: | ---: | ---: |
| CHE_Express2500Cargo_05 | 3.04497433 | 2.94851016 | 2.94851017 |
| HON_CRXDelSol_95 | 2.18302131 | 2.09691850 | 2.09691858 |
| AST_009_DBR9_08 | 3.57599187 | 2.63022972 | 2.63022971 |
| ACU_TSX_10 | 2.66080451 | 2.54254038 | 2.54254031 |

The TSX controls for the case where the serialized box already agrees
with the union within 0.1 µm. Its stored radius still exceeds the
reconstructed radius by 118.264 mm. The other two build entries, BMW_X5M_11
and MER_A200Turbo_09, were not probed. The four intact, visual damage,
open and remove panel sequences completed without a crash. This
observes the existing loading path. No child shape or impact was changed.

### Panel comparison

For a unique type-1 (s9 transform, panel) pair with a body, a single
0x900 box and intact semantic-12 vertices in full part 0 mask 4,
transform each position by the stored inverse body frame then the
inverse primitive frame. Compare its per-axis bounds with ±half extent
in that frame. The median maximum face discrepancy is 7.09 mm on 2,751
vanilla panels and 78.97 mm on 10,876 port panels. No vanilla example
agrees within 10 µm on all faces (int16 vertex quantization accounts for
2–5 mm on tight panels such as mirrors, headlights, wings, glass,
exhausts, spoilers and rear doors, while artist-authored bonnets, boots
and open-frame doors omit lower lips or upper window frames by
20–73 mm median).

## PDL binary layout, primitive flags and runtime consumers (confirmed-static, PC 1.04)

Disassembly of `Driver.exe` 1.04 (`00BD1DE0..00BD2260`, `00BD4340`,
`00BD4C10`, `00BD5200`, `00BE90C0`, `00BF9E70`, `00BF9F30`, `00BCC340`,
`008954B0`, `008809F0`, `0089C330`, `0089D058`, `0089B790`, `00C007D0`)
and a full audit of all 3,612 bound + 1 damaged PDL models (4,236
primitives) across all 150 vanilla UPVHs decode every header and
primitive field.

### Model header (`0x10` bytes)

| Offset | Type | Meaning | Evidence |
| ---: | --- | --- | --- |
| `+0x00` | `u32` | `total_size` (`0x10 + primitives_size`) | `00BD2180`, `00BD21D0`; 3,612/3,612 vanilla |
| `+0x04` | `u32` | `primitives_size` (byte length of primitives) | `00BD1ED0`, `00BD2220`; 3,612/3,612 vanilla |
| `+0x08` | `f32` | `bounding_radius` (car-space AABB half-diagonal) | `00BD1FA0` (called by `00880BB1`), `00BD5346`, `00BD2210` |
| `+0x0C` | `u8` | `primitive_count` (when `> 1`, prim 0 is aggregate AABB and active count is `count - 1`) | `00BD1E94`, `00BD1F34`, `00BD5261` |
| `+0x0D` | `u8` | `model_flags` (bit 1 clears `0x20` on actor collision mask `0x25 -> 0x05`; bit 0 sets `0x10`) | `00BD1F90`, `00BD21F0`, `00C005D0`, `00C00CCC`; `0` on all 3,612 vanilla |
| `+0x0E..+0x0F` | `u16` | padding (`0` on all 3,612 vanilla) | static survey |

### Primitive record (`0x60` bytes for shapes `0..2`, variable for shape `3`)

| Offset | Type | Meaning | Evidence |
| ---: | --- | --- | --- |
| `+0x00..+0x3F` | `4×4 f32` | Row-vector local transform (`R` in rows 0..2, translation `t` in row 3, `w = 1`) | `00BD1E60`, `00BD2060`, `00408F70` |
| `+0x40` | `u32` | Byte size (`0x60` for shapes 0/1/2; variable for shape 3) | `00BD1DE0`, `00BD1E10`, `00BD1E20`; all 4,236 vanilla are `0x60` |
| `+0x44` | `u8` | **Shape type**: `0` = OBB box `(ex, ey, ez)`, `1` = Cylinder along **local Y** (`+0x50` half-length `h`, `+0x54` radius `r`, AABB extents `(r, h, r)`), `2` = Sphere (`+0x50` radius `r`, AABB `(r, r, r)`), `3` = Convex polyhedron (support query `00C06930`) | `00BD1E00`, `00BD4340` jump table `00BD4770` (`00BD4386`, `00BD4465`, `00BD4578`, `00BD45E9`) |
| `+0x45` | `u8` | **Collision surface material ID**: copied to contact struct `+0x38`/`+0x3C`/`+0x18`; indexes surface name table at `0x00F2F6D0` (`007D8CD8`) | `00BD1E80` (11 callers: `00BCC48B`, `00BE990A`, `00BE9D09`, `00BEA014`, `00BEA185`, `00BFA31B`) |
| `+0x46` | `u16` | **Collision bitflags** (see table below) | `00BD1E50` (11 callers), mutated at runtime by `00BD2090` |
| `+0x48..+0x4F` | `8 bytes` | Reserved (`0` on all 4,236 vanilla primitives) | static survey |
| `+0x50..+0x5F` | `4 f32` | Shape extents + `0.0` (`ew = 0.0` on all 4,236 vanilla) | `00BD4340`, `00BD4140` |

### Every primitive flag value across all 150 vanilla UPVHs (4,236 primitives)

| `+0x44` u32 | Count | Shape (`+0x44`) | Material (`+0x45` at `0x00F2F6D0`) | Flags (`+0x46`) | Vanilla occurrences & engine meaning |
| --- | ---: | --- | --- | --- | --- |
| `0x00000000` | 151 | `0` (box) | `0x00` (`Default`) | `0` | Compound aggregate `prim 0` (145 roots + 6 type-1 compound panels); skipped by `00BD1E90` |
| `0x00000900` | 3,438 | `0` (box) | `0x09` (`Car`) | `0` | Standard car body, chassis and panel boxes |
| `0x00000901` | 633 | `1` (cylinder) | `0x09` (`Car`) | `0` | 621 wheels, 8 open-wheel root cylinders (`292`, `293`), 4 spare/misc cylinders (`195`, `208`, `284`) |
| `0x00000A01` | 3 | `1` (cylinder) | `0x0A` (`Tyre`) | `0` | 3 wheels on box trailer `289` |
| `0x00001600` | 4 | `0` (box) | `0x16` (`CarRough`) | `0` | 4 deck/ramp boxes on car carrier `298` |
| `0x00020900` | 1 | `0` (box) | `0x09` (`Car`) | `0x0002` (bit 1) | Low drop-floor box on box trailer `289` (`y = -0.741`) |
| `0x00021600` | 2 | `0` (box) | `0x16` (`CarRough`) | `0x0002` (bit 1) | Lowered rear ramp on car carrier `298` (root prim 8 + rec 14 role 61) |
| `0x00040900` | 2 | `0` (box) | `0x09` (`Car`) | `0x0004` (bit 2) | Side walls on drive-in box trailer `289` (root prims 2–3) |
| `0x00080900` | 2 | `0` (box) | `0x09` (`Car`) | `0x0008` (bit 3) | Under-chassis boxes on trailer `123` (root prims 2–3) |

Decoded `+0x46` flag bits (`00BD1E50`):

- **Bit 0 (`0x0001`, word `0x00010000`) — disabled / non-collidable:** skipped
  in raycasts (`00BCC3D8`, `00BCC531`), prim-vs-prim (`00BE90CF`, `00BE90E4`),
  and world-mesh collision (`00BF9E87`, `00BF9F47`). Never set statically;
  toggled dynamically at runtime via `00BD2090` from `0089C582`/`0089C5FC`
  using UPVH record `+0x36` (`i16` byte offset in root PDL) and `+0x3C` (`u16`
  count, active on 17 vanilla records such as `298` rear ramp and `123`
  detachable frame) when a part detaches or reattaches.
- **Bit 1 (`0x0002`, word `0x00020000`) — ignore static world / static bodies:**
  skipped unconditionally in world-mesh collision (`00BF9E94`, `00BF9F58`) and
  against static bodies in prim-vs-prim (`00BE90FC`, `00BE9114`). Allows low
  ramps (`298`) and drop floors (`289`) to clear road geometry while still
  colliding with vehicles. Excluding bit-1 ramps, every vanilla root hull has
  solid ground clearance `>= 119.3 mm` (`sid=156`, median `216.1 mm`, max
  `567.8 mm` on `197`).
- **Bit 2 (`0x0004`, word `0x00040000`) — drive-in trailer wall:** checked only
  in vehicle-vs-vehicle contact handler `0089590B -> 00895C15..00895C99`,
  testing whether the colliding vehicle fits inside `(2.3, 2.0, 7.0)` m.
- **Bit 3 (`0x0008`, word `0x00080000`) — trailer under-run guard:** checked
  only in `0089591A -> 00895922..008959E3` / `00895F1B..00895FC8` (clamps
  contact response when contact normal dot exceeds `0.8`).

### Damaged PDL offset (`+0x38`) and `bodies +0x50`

UPVH record `+0x38` (`i32`) holds a damaged PDL model offset paired with the
second 4×4 matrix at `bodies +0x50` when panel state bit 6 is set (`00880B3A`,
`00885A21`, `0089B1CD`, `0089B7A0`, `0089C7CA`, `0089D635`). Across all 150
vanilla UPVHs, exactly one record uses `+0x38` and non-identity `bodies +0x50`:
spool `273` record `29` (role `41`, left mirror, intact `+0x20 = 1568`,
damaged `+0x38 = 2960`), which accounts for the single previously "unowned"
trailing model on `273`.

### Exact bounds, car-space exporter rule and cuboid inertia (100% vanilla fit)

Vanilla builds every PDL model in car space, executes `00BD5200` there (writing
`prim 0` with `R = I`, `pos = mid_car`, `ext = half_car`, and `radius = ||half_car||`),
and then transforms all primitives (including `prim 0`) into the body's local
frame via `R_body` (`bodies +0x00`, `R_prim_local = R_car @ R_body`,
`pos_local = pos_car @ R_body`). Inverting back to car space (`R_car = R_prim @ R_body.T`)
with cylinder extents `(r, h, r)` matches **all 3,612 / 3,612** bound vanilla
PDL models:

| Vanilla category | Count | Radius within `10 µm` | Max radius error | Compound `prim 0` match |
| --- | ---: | ---: | ---: | --- |
| Type 1 single-prim panels | 2,832 | 2,832 / 2,832 | `0.47 µm` | n/a |
| Type 1 compound panels | 6 | 6 / 6 | `1.25 µm` | 6 / 6 (`<= 1 µm` in car space) |
| Type 2 wheel cylinders | 624 | 624 / 624 | `0.18 µm` | n/a |
| Type 4 singleton roots | 5 | 5 / 5 | `0.47 µm` | n/a |
| Type 4 compound roots | 145 | 145 / 145 | `0.57 µm` | 145 / 145 (`<= 0.72 µm`) |

Single-box panel rigid-body inertia (`bodies +0x40`) matches the exact
solid-cuboid principal inertia `diag(R_prim^T * diag(m/3 * (ej^2 + ek^2)) * R_prim)`
on **2,738 / 2,738 (100.00%)** vanilla single-box panels (`< 2%`; 40 panels with
`R_prim != I` match to `0.000%` once rotated by `R_prim`).

### Runtime panel PDL consumers (why stale panel bounds matter in game)

Unlike the root hull (`spec+0x48A0`), which `0089059F -> 0088C820 -> 00BD5200`
recomputes on load, **type-1 panel PDL models are never passed through
`0088C820` or `00BD5200` on load**. Their serialized `radius` (`+0x08`) and
`prim 0` are read directly at runtime:

- **Impact-to-panel damage hit test (`008809F0`):** transforms the impact point
  into the panel's body frame, gates on `|impact_body - prim0.center|^2 < (radius + 0.35)^2`
  via `00880BB1 -> 00BD1FA0`, then checks exact point-to-primitive distance
  `< 0.35` via `00880C92 -> 00BD4960`.
- **Hinged & detached panel physics (`0089C330`, `0089D058`, `0089B140`, `0089B790`):**
  creates a physics actor of type `0x65` (`0089C683`), collision layer `13`
  (`0089C796`), and binds the panel PDL via `00BD01E0 -> 00C007D0`. In
  `00C00878`, actor type `0x65` dispatches to slot `0` (`00C00810`), computing
  the detached panel's broadphase AABB strictly from `prim 0` (`00BD1F10 -> 00BCCBE0`),
  while narrowphase contacts iterate active primitives (`00BD1E90..00BD1ED0`).
- **Root primary box & dimensions (`008905C3..0089074B`, `0088F154`, `0088FA0E`):**
  for root models with `< 6` active children, `008905C3` selects the largest
  half-diagonal child (`spec+0x48E8`) and its longest axis (`spec+0x4934`);
  `0088F154`/`0088FA0E` read `prim 0` half-extents (`00BD4140`).

### Converter fix (`rebuild_pdl_bounds` & `panel_box_inertia`, `#903`)

Previously, `_map_collision` and `_scale_collision` scaled `radius` by
`max(scale)` and scaled compound `prim 0` independently of rotated children,
while `_move_body` scaled inertia by `(sj^2 + sk^2) / 2`. Across the 721-car
build (`out/build/work`), this produced:

- **Root hulls (721):** `566 / 721` with `prim 0` drift `> 10 µm` (max `95.57 mm`);
  `721 / 721` with `radius` drift `> 10 µm` (median `80.89 mm`, max `+945.76 mm`
  on `AST_009_DBR9_08`).
- **Panel PDLs (13,413 total, 25 compounds):** `10,865 / 13,413` with stale
  `radius` (`9,906 > 10 mm`, `3,176 > 100 mm`, median `+37.5 mm`, max
  `+1,906.0 mm` on `FOR_F350SuperDuty_08` role 136 when shrinking along the long
  axis and growing along a thin axis inflated `radius` by `1.5 / 0.67 = 2.24x`);
  `25 / 25` compound panels with `prim 0` drift (median `193.3 mm`, max
  `725.9 mm`); `10,494 / 13,374` single-box panels with inertia error `> 2%`
  (median `11.5%`, p90 `40.8%`, max `200.6%`).

`src/dsfforza/convert/damage/tree.py` (`rebuild_pdl_bounds`, `panel_box_inertia`,
`_active_primitives`, `_solid_primitives`) and `plan.py` now:

1. Rebuild compound `prim 0` and car-space `radius` via exact `00BD4340` /
   `00BD4C10` / `00BD5200` rules on both root hulls and all resized panel PDLs.
2. Compute exact solid-cuboid principal inertia from the resized single-box PDL
   extents and mass.
3. Skip compound `prim 0` (`00BD1E90`) and `+0x46` bit-1 (`0x20000`) ramps in
   `_collision_bottom`/`_floor_collision`, using `00BD4340` cylinder/sphere
   extents.

**5-car verification (before vs after):**

| Car | Root `prim 0` | Root `radius` | Max panel `radius` | Max panel inertia |
| --- | ---: | ---: | ---: | ---: |
| `AST_009_DBR9_08` (race coupe) | `8.14 mm → 0.06 µm` | `945.76 mm → 0.01 µm` | `494.89 mm → 0.08 µm` | `64.19% → 0.000%` |
| `AUD_2_R15TDI_09` (LMP1 prototype) | `10.10 mm → 0.04 µm` | `35.66 mm → 0.10 µm` | `566.27 mm → 0.05 µm` | `128.84% → 0.000%` |
| `CHE_Express2500Cargo_05` (van) | `95.57 mm → 0.03 µm` | `96.46 mm → 0.02 µm` | `733.87 mm → 0.06 µm` | `187.90% → 0.000%` |
| `FOR_F350SuperDuty_08` (pickup) | `0.00 mm → 0.03 µm` | `67.16 mm → 0.08 µm` | `1,906.01 mm → 0.18 µm` | `200.06% → 0.000%` |
| `HON_CRXDelSol_95` (open-top targa) | `76.31 mm → 0.01 µm` | `86.10 mm → 0.08 µm` | `322.15 mm → 0.04 µm` | `36.30% → 0.000%` |

- **Offline render diff (`out/rc/pdl-bounds/diff.html`):** `0 drawn differently, 5 alike`
  (only UPVH `bodies` inertia floats and PDL `prim 0`/`radius` bytes change;
  UPVH lengths and all non-PDL/non-bodies tables and MODL/mesh/material data
  are byte-identical, and `Tree.decode().encode(preserve_indices=True)` passes
  on all 5 cars).
- **Confirmed-runtime (paired headless VM runs `vm2-20261225-170916` before vs
  `vm2-20261225-171208` after):** all 5 cars (`1..5`) loaded, passed 3 side
  `applyDamage` hits (`008809F0`), `fullVisualDamage`, `forceOpenPanels`, and
  `removeAllPanels` (`0089C330 -> 00BD01E0 -> 00C007D0`) with
  `stage=finished crashed=False` and rest height unchanged (`<= 0.1 mm`).

### Host-free single-box panel PDL generation (`#903`, confirmed-static)

Auditing all 2,832 single-primitive type-1 panels (`2,827` `0x900` boxes + `1`
`0x21600` ramp box + `4` `0x901` cylinders) across the 150 vanilla UPVHs against
their intact MODL part-0 vertices establishes the exact geometric rule vanilla's
exporter uses:

- **Primitive frame:** **2,832 / 2,832 (100%)** have `|t_prim| <= 0.1 mm`
  (the rigid-body origin IS the box centre, `bodies +0x30 = -(c @ R_body)`);
  `98.6%` have `R_prim == I` (only 41 exceptions).
- **Body orientation (`R_body`):** **100%** of tilted bonnets (`119 / 119`
  of 140), boots (`110 / 110` of 133), glass panels (`190 / 190` of 358),
  bumpers (`13 / 13` front, `18 / 18` rear) and spoilers (`8 / 8`) use a
  **pure X-axis pitch rotation** `Rx(theta)` (`|theta| <= 45°`, off-Rx error
  `< 0.01`). All doors (`291 / 291`), headlights (`280 / 280`), front
  structures (`147 / 147`) and chassis (`148 / 148`) are axis-aligned
  (`R_body = I`). Pure-X minimum-area 2D OBB in the YZ plane matches vanilla
  glass pitch to `0.65°` median (`p90 2.13°`) and bonnet/boot pitch to
  `3.3° / 3.9°` median.
- **Untrimmed intact bounds:** untrimmed min..max in the body frame matches
  tight vanilla panel faces to `2.8–5.6 mm` median (`headlights 2.8–3.1 mm`,
  `glass 4.0 mm`, `exhausts 3.9–4.2 mm`, `mirrors 4.5–4.8 mm`, `spoilers
  4.5 mm`, `rear doors 5.3 mm`, `wings 5.6 mm`; median extent ratios
  `1.000 ± 0.01`), strictly outperforming percentile trimming (`1%`/`2%`/`5%`)
  across all panel roles. Even flat zero-thickness glass panes (`10` vanilla
  panels with one extent `== 0.0`) still compute positive solid-cuboid inertia
  (`m/3 * (ej^2 + ek^2)`).
- **Exact body mass (`3,462 / 3,462 = 100.0000%` vanilla bodies):**
  `mass = max(5.0, 20.0 * sum(V_active))` (`damage.md`).

**48-pair validation (Forza vs matched vanilla car, Desanne 266 cross-host
vs direct host-free `panel_box_from_points`):**

| Panel role | N | Donor ctr / ext err (mm) | Direct ctr / ext err (mm) | Donor mass err | Direct mass err |
| --- | ---: | ---: | ---: | ---: | ---: |
| `4` bonnet (pure-X OBB) | 47 | `38.4 / 51.6` | **`28.8 / 23.4`** | `142.0%` | **`7.1%`** |
| `5` boot (pure-X OBB) | 46 | `112.8 / 82.2` | **`77.3 / 50.6`** | `64.8%` | **`8.5%`** |
| `33/34` front wings | 36 | `128.7 / 90.4` | **`105.2 / 77.0`** | `16.2%` | **`6.1%`** |
| `35` front bumper | 43 | `34.8 / 43.5` | `38.5 / 43.4` | `27.8%` | **`7.8%`** |
| `36` rear bumper | 40 | `40.2 / 63.4` | **`30.4 / 39.0`** | `73.1%` | **`7.0%`** |
| `37` front structure | 48 | `89.1 / 109.9` | **`77.7 / 81.4`** | `15.6%` | **`12.0%`** |
| `40/41` mirrors | 45/37 | `34.7 / 31.7` | **`33.7 / 15.3`** | `0.0%` | `0.0%` |
| `50/51` headlights | 47 | `53.9 / 47.1` | **`43.5 / 19.8`** | `0.0%` | `0.0%` |
| `54/55` rear doors | 8 | `31.6 / 58.3` | `41.7 / 40.4` | `18.6%` | **`12.7%`** |

On same-car 48-pair tilted panels, pure-X OBB vs AABB cuts bonnet extent error
from `83.1 mm → 23.1 mm` (pitch median error `1.30°`, mass error `72.3% → 6.8%`),
boot extent error `92.8 mm → 29.4 mm` (mass error `24.0% → 1.9%`), and glass
extent error `109.9 mm → 54.7 mm` (pitch median error `1.29°`, mass error
`9.5% → 0.0%`).

`tree.py` (`pure_x_obb`, `panel_box_from_points`, `write_single_box_panel`,
`panel_body_mass`) and `plan.py` (`_try_direct_panel_box`) now generate every
unique single-box `0x900` panel directly from its intact Forza vertices,
eliminating `COLLISION_SCALE`, donor `R_body`, donor `t_prim`, and donor mass
on `10,806 / 10,828` (`99.80%`) drawn panels across all `721 / 721` cars
(including host 128's oversized `role 51` box). Only `22` compound panels across
the 721-car roster retain the donor-scaling fallback (`COLLISION_SCALE`,
`TODO(fit, #903)`), updated with exact `panel_body_mass` and `rebuild_pdl_bounds`.
Across the 721-car baseline (`out/build/work`), direct panel boxes eliminate
`79.59 mm` median (`347.64 mm` p90, `3,778.42 mm` max) panel-to-mesh
discrepancy and `4,600 / 10,806` panels with `> 5%` mass error (`p90 = 49.74%`,
`max = 232.49%`).

**5-car verification (`26d7ed3b` before vs host-free single-box panels after):**

| Car | Panels | Mesh discrepancy (med / max) | Max panel `radius` err | Max mass err | Max inertia err |
| --- | ---: | ---: | ---: | ---: | ---: |
| `AST_009_DBR9_08` (race coupe) | 10 | `212.01 / 575.67 mm → 0.00 / 0.00 mm` | `0.06 µm` | `122.88% → 0.00%` | `0.000%` |
| `AUD_2_R15TDI_09` (LMP1 prototype) | 12 | `248.42 / 496.99 mm → 0.00 / 0.00 mm` | `0.06 µm` | `110.41% → 0.00%` | `0.000%` |
| `CHE_Express2500Cargo_05` (van) | 16 | `118.28 / 1,210.70 mm → 0.00 / 0.00 mm` | `0.10 µm` | `61.21% → 0.00%` | `0.000%` |
| `FOR_F350SuperDuty_08` (pickup) | 17 | `79.71 / 1,743.19 mm → 0.00 / 0.00 mm` | `0.09 µm` | `40.85% → 0.00%` | `0.000%` |
| `HON_CRXDelSol_95` (open-top targa) | 16 | `55.38 / 413.02 mm → 0.00 / 0.00 mm` | `0.03 µm` | `53.67% → 0.00%` | `0.000%` |

- **Offline render diff (`out/rc/host-free-panel-pdl/diff.html`):** `5 changed (0 drawn differently, 5 alike)` — zero visual regressions; `Tree.decode().encode(preserve_indices=True)` passes on all 5 cars.
- **Confirmed-runtime (paired headless VM runs `vm1-20261225-190256` before vs
  `vm1-20261225-191043` after):** all 5 cars (`1..5`) loaded, passed 3 side
  `applyDamage` hits (`008809F0`), `fullVisualDamage`, `forceOpenPanels`, and
  `removeAllPanels` with `stage=finished crashed=False`, clean detached/open
  panel physics (checked visually on `FOR_F350SuperDuty_08`, `HON_CRXDelSol_95`,
  and `CHE_Express2500Cargo_05`), and unchanged rest heights (`<= 0.1 mm`).

### Source coordinate comparison, 48-pair 4-box root hull analysis & remaining 22 compound panels (`#903`)

- **`MAXData.xml` BoundingBox vs `Data_CarBody` / carbin (573 cached cars: 170 FH1, 403 FM4):**
  `MAXData.xml` mirrors carbin Z (`-z_carbin`), excludes door mirrors
  (`median |dx| = 93–103 mm` vs `Data_CarBody` pristine width), sits near body
  bottom (`Y_lo` within `-7 mm` median of carbin body mesh, `+193–223 mm` above
  `Data_CarBody` tyre bottom), and differs from carbin Z endpoints by `105 mm`
  median (`292 mm` max). Neither `physicsdefinition.bin` (175/721 FH1-only) nor
  `MAXData.xml` provides per-panel boxes or a multi-box DSF compound layout.
- **Root compound hulls across 150 vanilla cars & 48 pairs (confirmed-static):**
  `110 / 150` vanilla roots are 4-active-box compounds, **110 / 110** using
  pure-X rotations (`off-Rx < 0.01`), and `104 / 110` sharing the exact `(2 AA,
  2 tilted)` silhouette anatomy: lower tub (box 0), flat roof (box 1), front
  windscreen slope (`+pitch`), and rear slope (`-pitch`). The remaining 40 span
  `1..9` active primitives (including `5` singletons, `13` 3-box pickups/wedges,
  bit-1 ramps, bit-2 drive-in walls, bit-3 under-run guards, and open-wheel
  cylinders). Disassembly of `Driver.exe 008905C3..0089074B` confirms that for
  any root model with `< 6` active primitives (`008905E2: cmp eax, 6`), the
  engine selects the largest half-diagonal primitive (`spec+0x48E8`) and stores
  its longest axis (`spec+0x4934`; `2 = Z` on every car tub).
- **48-pair geometric correspondence (`43 / 48` `(2 AA, 2 tilted)` 4-box pairs;
  `2 / 48` pickups `181`/`252` are 3-box with vertical cab back; `216` is 3-box;
  `214`/`228` have 1 or 3 tilted boxes):** comparing vanilla's 4 boxes directly
  against mirror/wing-free Forza intact body geometry shows the 4-box root
  silhouette tracks Forza geometry tightly rather than arbitrary noise:
  - Lower tub half-width vs Forza mirror-free body half-width: `med = -1.6 cm`
    (`p10..p90 = [-5.4, +1.1] cm`, `IQR = 2.9 cm`).
  - Lower tub top (`y_belt`) vs Forza `hood*` top: `med = -0.6 cm`
    (`IQR = 6.0 cm`); vs `glassF` bottom: `med = +1.8 cm` (`IQR = 7.1 cm`).
  - Roof top vs Forza mirror/wing-free body top: `med = -2.3 cm`
    (`IQR = 4.6 cm`), except cars with whip antennas in `body` (`PON_SolsticeGXP_09`
    `1.77 m` vs `1.24 m` roof, `CHE_Spark_11` `1.78 m`, `FOR_F350SuperDuty_08`
    `2.23 m` + integrated mirrors at `x = ±1.31 m`).
  - Windscreen ramp pitch vs Forza `glassF` pitch: `med = +0.99 deg`
    (`IQR = 2.28 deg`).
  - Lower tub floor clearance vs Forza `ride_height` (`Data_CarBody`):
    `med = +1.9 cm` (`p10..p90 = [-2.8, +5.3] cm`, `IQR = 4.4 cm`; 4-box fleet
    `min = 12.1 cm`, `p10 = 14.8 cm`, `med = 20.0 cm`; 150-car solid minimum
    `119.3 mm` on `sid=156`).
- **Prototype 3D IoU benchmark (48 pairs, 5 cm voxel grid):** a zero-parameter
  geometric 4-box silhouette builder (lower tub + flat roof + windscreen/rear
  ramps with `y_floor = max(sill, 119.3 mm)`) reaches **median 3D IoU `0.782`**
  (`mean 0.764`, `min 0.533`), beating donor-scaled Desanne `266` (`med 0.765`,
  `mean 0.762`, `min 0.531`) on **27 / 48 pairs** (e.g. `189 FOR_GT_05`
  `0.821` vs `0.738`, and automatic 3-box pickup layout on `181 DOD_RamSRT10_06`
  `0.693` vs `0.612`). Replacing `_map_collision`/`_floor_collision`/`HULL_TRIM`
  in production is left for a dedicated host-free root hull PR so it can (1)
  filter whip antennas and body-integrated mirrors geometrically without
  percentile trimming, (2) extend rear slopes past `glassR` on fastbacks/911s,
  (3) rewrite non-4-box donor roots cleanly via `upvh_writer.Tree`, and (4)
  share one builder between `plan.py` and `hierarchy_gen.py` with dedicated
  kerb/crest/rollover VM verification.
- **Remaining `22` compound panels (`25` total across 721 ports):** across all
  150 vanilla UPVHs, only `6` type-1 panels are compound (`205` rec 30 role 8
  glass, `243` rec 28 role 8 glass, `257` rec 22 role 8 glass, `221` rec 2 role
  38 chassis, plus trailer `123` recs 6 and 21 which never host ports). Across
  the 721-car roster, those 4 car hosts account for all 25 compound panel
  records (`11` on `205` glass, `9` on `221` chassis, `3` on `257` glass, `2`
  on `243` glass; `22` drawn). They already receive exact `panel_body_mass` and
  `rebuild_pdl_bounds` in `plan.py` and disappear under `--host-free-hierarchy`
  where every panel is single-box.

### Host-free compound root collision hull (`damage/hull.py`, `#903` Item 4c, confirmed-runtime)

`src/dsfforza/convert/damage/hull.py` replaces template `266`'s hardcoded
`ROOT_HULL_266_PRIMS` / `ROOT_HULL_266_BOX` in `hierarchy_gen.py` and donor
root-hull scaling (`_map_collision` / `_floor_collision` / `HULL_TRIM`) on all
standard `0x900` car hosts in `plan.py` (keeping `_map_collision` only for
special trailer ramps, drive-in walls, under-run guards, open-wheel cylinders,
and `+0x36` linked-primitive donor roots):

1. **Geometric structural shell filtering (zero percentile trimming):**
   - Excludes non-structural Forza sections by role (`interior`,
     `steering_wheel`, `cagerace`, `seat*`, `undercarriage*`, `mirror*`,
     `wing*`, `spoiler*`, `exhaust*`, `headlight*`, `taillight*`, lamp glass)
     and FH1 origin-dummy placeholder cubes (`max(size) < 0.25 m` near `x=0`).
   - Filters non-glass exterior sections (`body`, `bumper*`, `hood*`, `trunk*`,
     `skirt*`) by vertex-index connected-component surface area
     `>= 0.03 m²` (eliminates 100% of whip antennas and body-integrated mirror
     brackets `<= 0.020 m²` across all 721 cached cars, including
     `PON_SolsticeGXP_09`, `CHE_Spark_11`, `FOR_F350SuperDuty_08`,
     `CHE_BelAir_57`, `BMW_M1_81`, and `AST_009_DBR9_08`).
   - Computes lower-tub half-width from the solid lower-body flank (`y <= y_belt`)
     requiring longitudinal Z-span `>= 0.35 m` (strictly above wing mirror
     housings `<= 0.25 m` and below every wheel diameter `>= 0.50 m`), excluding
     welded mirror stubs such as `FOR_FocusZX4_05`.
2. **Exact 2D YZ triangle-envelope L1-optimal trapezoid decomposition:**
   - Ground clearance floor:
     `y_floor = max(y_shell_min, y_ground + max(0.1193, ride_height))` using
     `Data_CarBody` ride height and `Driver.exe`'s 150-car solid clearance
     minimum (`119.3 mm`, `sid=156`).
   - Beltline `y_belt` from Forza cowl (`glassF` bottom) and `hood*` top
     (falling back to side glass bottom).
   - Rasterizes the exact triangle-edge upper envelope `y_env(z)` along Z,
     bridges bimodal open-cockpit rollover peaks (`>= 75%` cabin height; open-top
     roadsters `SHE_Cobra427_65` / `MER_300SLR_55` have peaks at `0.89–1.00 * H`
     with `86–97%` valley fill, matching vanilla `sid=248`, whereas pickup bed
     rails `< 0.10 * H` and LMP1 wind deflectors `< 0.30 * H` produce `0%`
     fill), and solves the exact global L1-optimal trapezoid
     `(z_rb, z_rt, z_ft, z_fb)` via separable prefix sums.
   - Slopes steeper than `65°` (steepest passenger-car/SUV sloped box across all
     150 vanilla vehicles is `-64.77°` on `sid=150` SUV 02; the only steeper
     standard `0x900` compound is `sid=170` Van 02 at `-77.80°` / `+72.84°`) or
     shorter than `8 cm` horizontal run (`> 1.5x` the `5 cm` Z-envelope step;
     vanilla 4-box minimum `0.209 m`) are treated as vertical walls, emitting
     automatic 3-box pickups/vans (`FOR_F350SuperDuty_08`, `DOD_RamSRT10_06`,
     `CHE_Express2500Cargo_05`) and 2-box vertical-front buses/trucks
     (`BUS_TOUR_12`, `HUM_H1Alpha_06`).
   - Tilted box thickness equals the exact inscribed right-triangle altitude
     `0.5 * dy_cab * cos(theta)` (capped at the exact geometric floor bound
     `0.5 * (y_belt - y_floor) / cos(theta)` so `y_min >= y_floor`), and Box 0
     (lower tub) enforces `Driver.exe 008905C3..0089074B` (strictly largest
     half-diagonal, longest axis Z). Geometry-less synthetic `Box` and empty
     edge fallbacks use the measured 104-car vanilla 4-box medians
     (`belt_frac = 0.641`, `ex_cab / ex_tub = 0.708`, outer-face Z fractions
     `(0.006, 0.301, 0.551, 0.716)`).
   - Aggregate `prim 0` and car-space radius are written via `rebuild_pdl_bounds`
     (`00BD5200`); size changes (e.g. 4-box <-> 3-box) rewrite cleanly via
     `upvh_writer.Tree.encode(preserve_indices=True)`, shifting any trailing
     `+0x38` alternate PDL offset.

**48-pair 3D IoU benchmark (5 cm voxel grid, production `damage/hull.py` vs
template `266` scaled):**

| Method | Median IoU | Mean IoU | p10 IoU | Min IoU | Wins vs 266 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Template `266` scaled (`ROOT_HULL_266_PRIMS`) | `0.7945` | `0.7929` | `0.7397` | `0.5566` | — |
| **Host-free `damage/hull.py`** | **`0.8523`** | **`0.8520`** | **`0.7852`** | **`0.7465`** | **`39 / 48`** |

Selected pair gains: `252 FOR_F350SuperDuty_08` (`3/3` boxes) `0.557 → 0.804`
(`+0.247`), `181 DOD_RamSRT10_06` (`3/3`) `0.638 → 0.830` (`+0.193`),
`275 VW_SCIROCCOR_11` `0.737 → 0.889` (`+0.151`), `228 NIS_GTR_12`
`0.795 → 0.928` (`+0.133`), `182 DOD_VIPERSRT10ACR_08` `0.804 → 0.937`
(`+0.133`), `225 MCL_MP412C_11` `0.754 → 0.879` (`+0.125`), `189 FOR_GT_05`
`0.775 → 0.862` (`+0.087`).

**721-car cached roster audit (`721 / 721` FH1 + FM4 cars):**

- Box count distribution: `651` 4-box, `52` 3-box, `17` 2-box, `1` 1-box.
- `0 / 721` failures, `0 / 721` inverted/degenerate boxes, `0 / 721`
  `008905C3` lower-tub violations, `0 / 721` ground clearance violations
  (`< 119.3 mm`), `0 / 721` whip antennas remaining.
- Max `00BD5200` `prim 0` error: `0.115 µm`; max bounding radius error:
  `0.214 µm`.

**6-archetype `--host-free` build & confirmed-runtime verification
(`FOR_GT_05`, `FOR_F350SuperDuty_08`, `MER_300SLR_55`,
`CHE_Express2500Cargo_05`, `PON_SolsticeGXP_09`, `POR_911GT2_12`):**

- `6 / 6` pass archive lint and exact `Tree.decode/encode(preserve_indices=True)`
  round-trip (`3` active boxes on `FOR_F350SuperDuty_08` and
  `CHE_Express2500Cargo_05`, `4` active boxes on `FOR_GT_05`, `MER_300SLR_55`,
  `PON_SolsticeGXP_09`, and `POR_911GT2_12`; `00BD5200` `prim 0` error
  `0.000–0.082 µm`, radius error `0.025–0.105 µm`).
- **Offline render diff (`out/rc/host-free-root-hull/diff.html`, `50e0dc88`
  before vs host-free root hull after):** `6 changed (0 drawn differently,
  6 alike), 0 unchanged` — zero visual regressions.
- **Confirmed-runtime (`ocean` remote Wine + DXVK runs `ocean-20261226-030431`
  ids `1..2` with `-Damage -DamagePanels -DamageSide -DriveSeconds 4` and
  `ocean-20261226-031721` ids `3..6` with `-Damage -DamageSide
  -DriveSeconds 4`):** `6 / 6` `stage=finished crashed=False`, level rest
  matrices (`0.9998–1.0000` Y-up), clean road/kerb clearance on low supercars
  (`FOR_GT_05`, `POR_911GT2_12`), clean side-impact & full visual damage on
  all 6 cars, and clean panel open/remove physics.
